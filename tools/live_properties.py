"""Batch direct-property reads and verify WAAPI writes against the requested GUIDs."""
from collections import Counter
import math

from watt.agent.errors import AgentError
from watt.core.waapi_compat import normalize_response_field

from .live_approval import StalePreview
from .utils import finish_undo_group, report_undo_failure


BATCH_SIZE = 200


class PropertyReadError(ValueError):
    """An incomplete scope or ambiguous value cannot authorize a property change."""


def identity(value):
    if not isinstance(value, str) or not value.strip().strip("{}"):
        raise PropertyReadError(f"Invalid object ID: {value!r}")
    return value.strip().strip("{}").casefold()


def check_scope(target, objects, *, allow_missing_ids=False):
    """Verify explicit roots and return them in request order for stable preview IDs."""
    if not isinstance(objects, list) or any(not isinstance(o, dict) for o in objects):
        raise PropertyReadError("Invalid target response.")
    received = [identity(o.get("id")) for o in objects]
    mode = target.get("mode")
    if mode not in ("ids", "paths"):
        return objects
    values = target.get(mode)
    if (not isinstance(values, list) or not values
            or any(not isinstance(v, str) or not v.strip() for v in values)):
        raise PropertyReadError(f"Invalid target.{mode}.")
    ids = dict(zip(received, objects))
    if len(ids) != len(received):
        raise PropertyReadError("Duplicate target ID.")
    if mode == "ids":
        requested = dict.fromkeys(identity(guid) for guid in values)
        if not ids.keys() <= requested.keys() or (not allow_missing_ids and len(ids) != len(requested)):
            raise PropertyReadError("Missing, duplicate or unexpected target ID.")
        return [ids[key] for key in requested if key in ids]
    paths = [o.get("path") for o in objects]
    if any(not isinstance(path, str) or not path.strip() for path in paths):
        raise PropertyReadError("Missing target path.")
    by_path = {path.casefold(): row for path, row in zip(paths, objects)}
    requested = dict.fromkeys(path.casefold() for path in values)
    if len(paths) != len(requested) or by_path.keys() != requested.keys():
        raise PropertyReadError("Missing, duplicate or unexpected target path.")
    return [by_path[key] for key in requested]


def _query(tool, ids, names):
    """Associate each row by GUID. A malformed response never implies a default."""
    try:
        result = tool.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"id": list(ids.values())},
            "options": {"return": ["id", *("@" + name for name in names)]},
        })
    except Exception as exc:
        raise PropertyReadError(f"object.get failed: {exc}") from exc
    if tool.is_cancelled():
        raise PropertyReadError("Operation cancelled.")
    rows = result.get("return") if isinstance(result, dict) and "error" not in result else None
    if not isinstance(rows, list):
        raise PropertyReadError("Invalid object.get response.")
    indexed, errors = {}, {}
    for row in rows:
        key = identity(row.get("id") if isinstance(row, dict) else None)
        if key not in ids:
            raise PropertyReadError(f"Unexpected object ID: {row['id']}")
        if key in indexed:
            errors[key] = "duplicate_object"
        indexed[key] = row
    for key in ids.keys() - indexed.keys():
        errors[key] = "missing_object"
    return indexed, errors


def _value(row, field):
    name = normalize_response_field("@" + field)
    matches = [value for key, value in row.items() if normalize_response_field(key) == name]
    if not matches:
        raise PropertyReadError(f"missing_property: {field}")
    value = matches[0]
    if any(type(v) is not type(value) or v != value for v in matches[1:]):
        raise PropertyReadError(f"conflicting_property: {field}")
    if type(value) not in (bool, int, float) or (type(value) is float and not math.isfinite(value)):
        raise PropertyReadError(f"invalid_property: {field}")
    return value


def scan_properties(tool, objects, names, page):
    """Read whole batches before yielding. Ignore non-property nodes in a mixed hierarchy."""
    for start in range(0, len(objects), BATCH_SIZE):
        if tool.is_cancelled():
            raise PropertyReadError("Operation cancelled.")
        batch = objects[start:start + BATCH_SIZE]
        ids = {identity(obj.get("id")): obj["id"] for obj in batch}
        rows, errors = _query(tool, ids, names)
        if errors:
            key = next(iter(errors))
            raise PropertyReadError(f"{errors[key]}: {ids[key]}")
        for obj in batch:
            row = rows[identity(obj["id"])]
            if (obj.get("type") in {"WorkUnit", "Folder", "AudioFileSource", "Event", "Action", "SourcePlugin"}
                    and not any(k.startswith("@") for k in row)):
                continue
            try:
                values = {name: _value(row, name) for name in names}
            except PropertyReadError as exc:
                raise PropertyReadError(f"{obj['id']}: {exc}") from exc
            yield obj, values
        tool.update_progress(start + len(batch), len(objects), page)


def _matches(expected, actual):
    if type(expected) is bool:
        return type(actual) in (bool, int) and actual in (0, 1) and bool(actual) == expected
    return type(actual) in (float, int) and actual == expected


def _readback(tool, pending):
    ids = {identity(d["guid"]): d["guid"] for d in pending}
    fields = list(dict.fromkeys(d["property"] for d in pending))
    try:
        if tool.is_cancelled():
            raise PropertyReadError("cancelled_before_readback")
        rows, errors = _query(tool, ids, fields)
    except PropertyReadError as exc:
        for detail in pending:
            detail["reason"] = str(exc)
        return
    for detail in pending:
        key = identity(detail["guid"])
        if key in errors:
            detail["reason"] = errors[key]
            continue
        try:
            value = _value(rows[key], detail["property"])
        except PropertyReadError as exc:
            detail["reason"] = str(exc)
            continue
        detail["actual_value"] = value
        if _matches(detail["target_value"], value):
            detail.update(status="verified", reason="")
        else:
            detail.update(status="failed", reason="readback_mismatch")


def write_once(tool, procedure, args, detail):
    """Keep the RPC outcome separate from the subsequent check of the actual value.

    Even a timeout or error response can follow an applied change in Wwise.
    Callers must enqueue every attempted field for readback, never resend it.
    """
    try:
        reply = tool.call_waapi(procedure, args)
    except (AgentError, PermissionError, StalePreview):
        # Local authorization checks stop the operation before dispatch.
        raise
    except Exception as exc:
        detail["write_error"] = f"{type(exc).__name__}: {exc}"
    else:
        if isinstance(reply, dict) and "error" not in reply:
            return True
        detail["write_error"] = f"{procedure} returned {reply!r}"
    return False


def _write_item(tool, item, pending):
    rejected = False
    for detail in item["verification"]:
        if tool.is_cancelled():
            break
        if rejected:
            detail.update(status="failed", reason="prior_write_failed")
            continue
        rejected = not write_once(tool, "ak.wwise.core.object.setProperty", {
            "object": detail["guid"], "property": detail["property"], "value": detail["target_value"],
        }, detail)
        detail.update(status="unverified", reason="readback_pending")
        pending.append(detail)


def verification(items):
    """Top-level counts refer to report rows. Field details preserve partial updates."""
    counts = Counter(item["status"] for item in items)
    details = [detail for item in items for detail in item["verification"]]
    summary = {key: counts[key] for key in ("verified", "failed", "unverified", "cancelled")}
    summary.update(changes_verified=sum(d["status"] == "verified" for d in details), details=details)
    if items and items[0].get("undo_error"):
        summary["undo_error"] = items[0]["undo_error"]
    return summary


def with_verification(result, items):
    """Preserve the field-level evidence and expose group closure independently."""
    if not items or "verification" not in items[0]:
        return result
    result.plan = {**(result.plan or {}), "backend": "waapi", "verification": verification(items)}
    return report_undo_failure(result, items[0])


def apply_summary(tool, message, items, verified, failed):
    counts = Counter(item.get("status") for item in items)
    if failed:
        message += f" Failed: {failed}."
    if counts["unverified"]:
        message += f" Unverified: {counts['unverified']}."
    cancelled = tool.is_cancelled() or counts["cancelled"] > 0
    if cancelled:
        message += f" Cancelled: {counts['cancelled']}."
    undo_error = items[0].get("undo_error") if items else None
    return message, bool(not cancelled and not undo_error and not failed and verified == len(items))


def apply_properties(tool, items, changes, group_name, page):
    """Write one bounded group of objects at a time and return verified / failed row counts."""
    by_id = {}
    for item in items:
        guid = item["obj"]["id"]
        by_id.setdefault(identity(guid), []).append(item)
        item["verification"] = [
            dict(guid=guid, property=name, target_value=target, actual_value=None,
                 status="cancelled", reason="not_written")
            for name, target in changes(item).items()
        ]
        if not item["verification"]:
            raise ValueError("Expected at least one property change per row.")
    keys = list(by_id)
    undo = None
    try:
        if items and not tool.is_cancelled():
            undo = tool.begin_undo_group(group_name)
        completed = 0
        for start in range(0, len(keys), BATCH_SIZE):
            if tool.is_cancelled():
                break
            pending = []
            for key in keys[start:start + BATCH_SIZE]:
                for item in by_id[key]:
                    if tool.is_cancelled():
                        break
                    completed += 1
                    tool.update_progress(completed, len(items), page)
                    _write_item(tool, item, pending)
                if tool.is_cancelled():
                    break
            if pending:
                _readback(tool, pending)
    finally:
        if undo:
            finish_undo_group(undo, group_name, items[0])
            if "undo" in items[0]:
                # Retain verification.undo_error for existing consumers.
                items[0]["undo_error"] = items[0]["undo"]["error"]
        tool.update_progress(0, 0, page)

    for item in items:
        details = item["verification"]
        states = {d["status"] for d in details}
        # Unknown effects need inspection even when a dependent field was skipped.
        item["status"] = next(s for s in ("unverified", "failed", "cancelled", "verified") if s in states)
        item["reason"] = ", ".join(f"{d['property']} {d['reason']}" for d in details if d["reason"])
        name = item["obj"].get("name", item["obj"]["id"])
        if item["status"] == "verified":
            tool.log(tool.t("fixed_item", name), page)
        elif item["status"] != "cancelled":
            tool.log(tool.t("fix_failed", name, item["reason"]), page)
    return sum(i["status"] == "verified" for i in items), sum(i["status"] == "failed" for i in items)
