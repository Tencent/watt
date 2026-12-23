"""Compact CLI reports and optional binding to the complete reviewed JSONL file."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .errors import AgentError, ExitCode
from .request_validation import unique_object

FORMAT = "watt.review.v1"
AUTO_BYTES = 512 * 1024
SHA = re.compile(r"[0-9a-f]{64}")
# Only transport choices and approval tokens may change after preview.
_TRANSIENT = {"plan_id", "live_plan_id", "apply_fix", "dry_run", "auto_export", "selected_ids"}


def _encode(row):
    return (json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _request_digest(key, params):
    behavior = {k: v for k, v in params.get("behavior", {}).items() if k not in _TRANSIENT}
    return hashlib.sha256(_encode([key, params.get("target"), params.get("tool_params"), behavior])).hexdigest()


def use_details(params, result, limit):
    mode = params.get("output", {}).get("details", "auto")
    if mode != "auto":
        return mode == "artifact"
    # Keep existing tabular caps. Automatically offload plans containing
    # potentially unbounded packages, mappings and template analysis.
    plan = getattr(result, "plan", None)
    if limit is None or not plan or not set(plan).intersection({
        "manifest", "wizard", "media", "mapping", "generated_objects", "operations", "shared_media", "media_ids"
    }):
        return False
    if any(isinstance(rows, list) and len(rows) > limit for rows in plan.values()):
        return True
    # Stop counting as soon as the threshold is reached. Avoid constructing a
    # second full JSON string just to decide whether to write the first one.
    size = 0
    for chunk in json.JSONEncoder(ensure_ascii=False, default=str).iterencode(plan):
        size += len(chunk.encode("utf-8"))
        if size > AUTO_BYTES:
            return True
    return False


def _fields(path, value):
    """JSON Pointer locations. Retain the complete row, including nested fields."""
    if isinstance(value, dict) and value and path.count("/") < 3:
        for key in sorted(value):
            part = key.replace("~", "~0").replace("/", "~1")
            yield from _fields(f"{path}/{part}", value[key])
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            yield f"{path}/{index}", item
    else:
        yield path, value


def _blocked(value):
    if isinstance(value, list):
        return any(_blocked(v) for v in value)
    if isinstance(value, dict):
        for key, field in value.items():
            if key in ("truncated", "fields_truncated", "incomplete", "unverified", "cancelled", "failed") and field:
                return True
            if key == "complete" and field is False:
                return True
            if _blocked(field):
                return True
    return False


def _approval(data, params):
    plan = data.get("plan", {})
    behavior = params.get("behavior", {})
    token = "plan_id" if behavior.get("backend") == "wwu" else "live_plan_id"
    value = plan.get(token)
    if (not data["success"] or behavior.get("apply_fix") or not isinstance(value, str)
            or not SHA.fullmatch(value) or _blocked(plan)):
        return None
    rows = [c["row_id"] for c in (plan.get("changes") or []) if isinstance(c, dict) and "row_id" in c]
    if any(not isinstance(v, str) or not v.strip() for v in rows) or len(set(rows)) != len(rows):
        return None
    return {"field": token, "value": value, "selected_ids": behavior.get("selected_ids")}


def _write(handle, header, data):
    total, body = hashlib.sha256(), hashlib.sha256()

    def emit(record):
        raw = _encode(record)
        handle.write(raw)
        total.update(raw)
        return raw

    emit(header)
    size = 0
    for key in ("plan", "items", "headers"):
        if key in data:
            for pointer, value in _fields("/" + key, data[key]):
                size += 1
                body.update(emit({"line": size + 1, "path": pointer, "value": value}))
    emit({"rows": size, "body_sha256": body.hexdigest()})
    return size, total.hexdigest()


def compact(data, key, params, artifacts, run_id, *, timed_out=False):
    plan = data.get("plan", {})
    binding = None if timed_out else _approval(data, params)
    header = {"format": FORMAT, "tool_id": key, "request_sha256": _request_digest(key, params),
              "approval": binding}
    path = artifacts.make_path(run_id, ".jsonl").absolute()
    with path.open("xb") as handle:
        try:
            count, digest = _write(handle, header, data)
        except Exception:
            handle.close()
            path.unlink(missing_ok=True)
            raise
    artifacts.add(artifact_type="details", path=path, sha256=digest, rows=count, format=FORMAT)
    result = {k: plan[k] for k in ("tool", "backend", "mode", "read_only", "transaction") if k in plan}
    for field in ("verification", "recovery"):
        if isinstance(plan.get(field), dict):
            result[field] = {k: v for k, v in plan[field].items() if isinstance(v, (bool, float, int, str))}
    if isinstance(plan.get("summary"), dict):
        result["summary"] = {k: v for k, v in plan["summary"].items() if isinstance(v, (bool, float, int))}
    result["counts"] = {k: len(v) for k, v in plan.items() if isinstance(v, (dict, list))}
    result["details_external"] = True
    data.update(plan=result, items=[], details={"path": str(path), "sha256": digest, "rows": count,
                "format": FORMAT, "reviewable": bool(binding)})
    if binding:
        data["details"]["review"] = {"path": str(path), "sha256": digest}


def _check_file(path, digest, key, params):
    behavior = params["behavior"]
    total, body = hashlib.sha256(), hashlib.sha256()
    paths, ids = set(), set()
    with path.open("rb") as stream:
        def read():
            line = stream.readline()
            if not line.endswith(b"\n"):
                raise ValueError("Incomplete review")
            total.update(line)
            item = json.loads(line, object_pairs_hook=unique_object)
            if not isinstance(item, dict):
                raise ValueError("Invalid review record")
            return item, line

        header, _ = read()
        token = "plan_id" if behavior.get("backend") == "wwu" else "live_plan_id"
        binding = header.get("approval")
        if (
            header.get("format") != FORMAT
            or header.get("tool_id") != key
            or header.get("request_sha256") != _request_digest(key, params)
            or not isinstance(binding, dict)
            or binding.get("field") != token
            or not SHA.fullmatch(str(binding.get("value", "")))
            or behavior.get(token) != binding["value"]
            or (binding.get("selected_ids") is not None and binding["selected_ids"] != behavior.get("selected_ids"))
        ):
            raise ValueError("Review does not match the request and approval")
        while True:
            row, raw = read()
            if set(row) == {"rows", "body_sha256"}:
                break
            pointer = row.get("path")
            if (set(row) != {"path", "line", "value"} or row.get("line") != len(paths) + 2
                    or not isinstance(pointer, str) or pointer in paths):
                raise ValueError("Invalid or duplicate review row")
            paths.add(pointer)
            value = row["value"]
            if pointer.startswith("/plan/changes/") and isinstance(value, dict) and "row_id" in value:
                if value["row_id"] in ids:
                    raise ValueError("Duplicate change ID")
                ids.add(value["row_id"])
            if pointer.startswith("/plan/") and _blocked({pointer.split("/")[-1]: value}):
                raise ValueError("Incomplete evidence")
            if pointer == "/plan/" + token and value != binding["value"]:
                raise ValueError("Conflicting approval")
            body.update(raw)
        if ids and not ids.issuperset(behavior.get("selected_ids") or []):
            raise ValueError("Unreviewed change ID")
        if ("/plan/" + token not in paths or row["rows"] != len(paths) or stream.read(1)
                or row["body_sha256"] != body.hexdigest() or total.hexdigest() != digest):
            raise ValueError("Incomplete or changed review file")


def verify_review(key, params):
    """Validate receipts without ever importing commands, rows or authorization from a file."""
    if "review" not in params:
        return params
    receipt = params["review"]
    try:
        if (not params.get("behavior", {}).get("apply_fix") or not isinstance(receipt, dict)
                or set(receipt) != {"path", "sha256"} or not isinstance(receipt["path"], str)
                or not isinstance(receipt["sha256"], str) or not SHA.fullmatch(receipt["sha256"])):
            raise ValueError("Expected review.path and review.sha256 with an approved apply request")
        path = Path(receipt["path"])
        if (not path.is_absolute() or path.suffix != ".jsonl" or path.as_posix().startswith("//")
                or not path.is_file() or path.resolve() != path):
            raise ValueError("Use an absolute local WATT JSONL file")
        _check_file(path, receipt["sha256"], key, params)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, RuntimeError) as exc:
        raise AgentError("INVALID_REVIEW", f"Review rejected: {exc}", ExitCode.PARAM_ERROR,
                         recoverable=True, hint="Generate and inspect a fresh complete preview.") from exc
    return {k: v for k, v in params.items() if k != "review"}
