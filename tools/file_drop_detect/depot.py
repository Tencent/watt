"""Exact Perforce view queries and revalidation for confirmed WEM cleanup."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import re

from watt.core.bnk_unpack.engine import (
    P4Client, P4CommandError, ScanCancelled, _literal_depot_file,
    resolve_p4_executable, validate_p4_port, validate_p4_workspace_directory,
)
from ..utils import ToolResult


MAX_DEPOTS = 1000
MAX_CANDIDATES = 16
TIMEOUT = 10


def _literal(path):
    return _literal_depot_file(path) and not re.search(r'[?<>:|"&;\x60\ufffd\ud800-\udfff]', path)


def validate_where(values):
    if set(values) - {"mode", "depot_paths", "p4_workspace"}:
        return False, "p4_where accepts only depot_paths and an optional p4_workspace."
    paths = values.get("depot_paths")
    if (not isinstance(paths, list) or not 1 <= len(paths) <= MAX_DEPOTS
            or not all(_literal(p) for p in paths)):
        return False, f"Use 1 to {MAX_DEPOTS} exact //depot/file paths without selectors or wildcards."
    if "p4_workspace" in values:
        anchor = values["p4_workspace"]
        if (not isinstance(anchor, str) or not anchor or anchor != anchor.strip()
                or anchor.replace("\\", "/").startswith("//") or not Path(anchor).is_absolute()):
            return False, "p4_workspace must be an absolute local workspace directory."
        try:
            validate_p4_workspace_directory(anchor)
        except (P4CommandError, ValueError, OSError) as exc:
            return False, str(exc)
    return True, ""


def _batches(paths):
    # Leave room in the Windows command line for client, endpoint, executable and flags.
    batch, size = [], 0
    for path in dict.fromkeys(paths):
        length = len(path.encode("utf-16-le")) // 2 + 3
        if len(batch) == 50 or size + length > 24000:
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += length
    if batch:
        yield batch


def _candidate(depot, record, workspace):
    local = record.get("path", "")
    client_file = record.get("clientFile", "")
    candidate = {"path": local, "client_file": client_file}
    if "unmap" in record:
        return {**candidate, "status": "unmapped"}
    if (not os.path.isabs(local) or re.search(r"[\x00-\x1f\x7f\ufffd]", local)
            or os.path.basename(local).casefold() != os.path.basename(depot).casefold()):
        return {**candidate, "status": "invalid_mapping"}
    if workspace:
        # Match the client and host paths even if the file is not synced yet.
        root = Path(workspace["root"])
        expected = f"//{workspace['client']}/"
        if (not client_file.startswith(expected) or not _literal(client_file)
                or local.replace("\\", "/").startswith("//")):
            return {**candidate, "status": "invalid_mapping"}
        path = Path(local)
        relative = client_file[len(expected):]
        try:
            if path != root / relative or path.resolve() != path:
                return {**candidate, "status": "invalid_mapping"}
        except (RuntimeError, ValueError, OSError):
            return {**candidate, "status": "invalid_mapping"}
    return {**candidate, "status": "mapped"}


def _reverse(clients, fetch, cancelled, workspace):
    """Yield unique, in-workspace client-to-depot mappings only."""
    for batch in _batches(clients):
        if cancelled():
            raise ScanCancelled("P4 lookup cancelled.")
        reverse = defaultdict(list)
        for record in fetch(batch):
            key = record.get("clientFile")
            if record.get("code") == "error" or key not in batch:
                raise P4CommandError("Unexpected reverse P4 where response.")
            reverse[key].append(record)
        for client, rows in reverse.items():
            depot = rows[0].get("depotFile")
            if len(rows) == 1 and _literal(depot) and _candidate(depot, rows[0], workspace)["status"] == "mapped":
                yield client, depot, rows[0]["path"]


def _verify_remaps(candidates, fetch, cancelled, workspace):
    """Recheck the one remaining positive entry after explicit view exclusions."""
    by_client = defaultdict(list)
    for depot, records in candidates.items():
        if (1 < len(records) <= MAX_CANDIDATES and records[-1]["status"] == "mapped"
                and all(r["status"] == "unmapped" for r in records[:-1])):
            by_client[records[-1]["client_file"]].append(depot)
    clients = [client for client, owners in by_client.items() if len(owners) == 1]
    return {depot for client, depot, path in _reverse(clients, fetch, cancelled, workspace)
            if [depot] == by_client[client] and path == candidates[depot][-1]["path"]}


def _lookup(paths, fetch, cancelled, workspace=None):
    """Resolve exact requests, checking both one-to-many and many-to-one collisions."""
    candidates, failures, owners = defaultdict(list), {}, defaultdict(set)
    for batch in _batches(paths):
        if cancelled():
            raise ScanCancelled("P4 lookup cancelled.")
        try:
            records = fetch(batch)
            if any(record.get("code") == "error" or record.get("depotFile") not in batch
                   for record in records):
                raise P4CommandError("Unexpected or incomplete P4 where response.")
        except P4CommandError as exc:
            failures.update(dict.fromkeys(batch, str(exc)))
            continue
        for record in records:
            depot = record["depotFile"]
            candidate = _candidate(depot, record, workspace)
            candidates[depot].append(candidate)
            if candidate["status"] == "mapped":
                owners[os.path.normcase(os.path.normpath(candidate["path"]))].add(depot)
    # Interactive cleanup remains conservative even for a verified view remap.
    remaps = _verify_remaps(candidates, fetch, cancelled, workspace) if workspace else set()
    rows = []
    for index, depot in enumerate(paths):
        matches = candidates[depot]
        row = {"input_index": index, "depot_path": depot, "local_path": "",
               "candidates": matches[:MAX_CANDIDATES], "candidate_count": len(matches),
               "candidates_truncated": len(matches) > MAX_CANDIDATES}
        if depot in failures:
            row.update(status="query_failed", error=failures[depot])
        elif not matches:
            row.update(status="unmapped", reason="no_record")
        elif len(matches) != 1 and depot not in remaps:
            row.update(status="ambiguous", reason="multiple_records")
        elif matches[-1]["status"] != "mapped":
            status = matches[0]["status"]
            row.update(status=status, reason="excluded" if status == "unmapped" else "path_or_client_mismatch")
        else:
            local = matches[-1]["path"]
            if depot in remaps:
                row["reverse_verified"] = True
            if len(owners[os.path.normcase(os.path.normpath(local))]) > 1:
                row.update(status="ambiguous", reason="shared_destination")
            else:
                row.update(status="mapped", local_path=local)
        rows.append(row)
    return rows


def _workspace(info):
    name = info.get("clientName", "")
    raw_root = info.get("clientRoot", "")
    if (not re.fullmatch(r"[a-zA-Z0-9_.-]+", name) or name.startswith("-")
            or not raw_root or raw_root.replace("\\", "/").startswith("//")):
        raise P4CommandError("No unique, local P4 client.")
    return {"client": name, "root": validate_p4_workspace_directory(raw_root),
            "server": validate_p4_port(info.get("serverAddress", ""))}


def _bind(anchor, cancelled, expected=None):
    if cancelled():
        raise ScanCancelled("P4 lookup cancelled.")
    options = dict(cwd=validate_p4_workspace_directory(anchor), executable=resolve_p4_executable(),
                   timeout=TIMEOUT, is_cancelled=cancelled)
    if expected and options["executable"] != expected.executable:
        raise P4CommandError("P4 executable changed after preview.")
    probe = P4Client(**options)
    route = probe.configured_port()
    workspace = _workspace(probe.info())
    if anchor and not Path(options["cwd"]).is_relative_to(Path(workspace["root"])):
        raise P4CommandError("Anchor lies outside the detected P4 client root.")
    if not route and not workspace["server"]:
        raise P4CommandError("No P4 server binding.")
    pinned = P4Client(**options, port=route or workspace["server"], client_name=workspace["client"])
    if expected and (pinned.port != expected.port or pinned.client_name != expected.client
                     or workspace["root"] != expected.root or workspace["server"] != expected.server):
        raise P4CommandError("P4 client binding changed after preview.")
    return pinned, workspace


def _where(paths, pinned, workspace, cancelled):
    rows = _lookup(paths, lambda batch: pinned.records(["where", *batch]), cancelled, workspace)
    if _workspace(pinned.info()) != workspace:
        raise P4CommandError("P4 client binding changed during lookup.")
    return rows


@dataclass(frozen=True)
class _P4Target:
    """Identity of the exact P4 target displayed before a confirmation."""
    depot: str
    local: str
    executable: str
    port: str
    client: str
    root: str
    server: str


def _client_paths(paths, workspace):
    root = Path(workspace["root"])
    for path in paths:
        local = Path(path)
        if local.is_relative_to(root):
            client = f"//{workspace['client']}/{local.relative_to(root).as_posix()}"
            if _literal(client):
                yield client


def _gui_mappings(paths, cancelled, *, reverse=False, expected=None):
    """During cleanup require the local path to round-trip through the same view."""
    if not paths:
        return None, []
    try:
        pinned, workspace = _bind("", cancelled, expected)
        owners = {}
        if reverse:
            clients = _client_paths(paths, workspace)
            for _, depot, local in _reverse(clients, lambda batch: pinned.records(["where", *batch]),
                                            cancelled, workspace):
                if depot in owners:
                    raise P4CommandError("Multiple client files map to one depot file.")
                owners[depot] = local
            paths = list(owners)
        rows = _where(paths, pinned, workspace, cancelled)
        if any(row["status"] == "query_failed" for row in rows):
            return None, []
        return pinned, [
            _P4Target(row["depot_path"], row["local_path"], pinned.executable, pinned.port, **workspace)
            for row in rows if row["status"] == "mapped" and row["candidate_count"] == 1
            and (not reverse or owners[row["depot_path"]] == row["local_path"])
        ]
    except ScanCancelled as exc:
        raise InterruptedError("P4 lookup cancelled.") from exc
    except (P4CommandError, OSError, ValueError):
        # Local inspection and recycling remain available without Perforce.
        return None, []


def gui_where(entries, cancelled):
    paths = [p for entry in entries for p in entry["all_paths"] if _literal(p)]
    _, targets = _gui_mappings(paths, cancelled)
    return {target.depot: target for target in targets}


def cleanup_targets(items, cancelled):
    paths = [item["local_path"] for item in items if item.get("local_path")]
    expected = next((item["p4"] for item in items if item.get("p4")), None)
    pinned, targets = _gui_mappings(paths, cancelled, reverse=True, expected=expected)
    return pinned, {Path(target.local): target for target in targets}


def mark_for_delete(pinned, target, cancelled):
    """Use the literal depot name so a changed client view cannot redirect the write."""
    if cancelled():
        raise InterruptedError("P4 delete cancelled.")
    try:
        rows = pinned.records(["delete", "-k", target.depot])
    except ScanCancelled as exc:
        raise InterruptedError("P4 delete cancelled.") from exc
    if (len(rows) != 1 or rows[0].get("code") == "error"
            or rows[0].get("depotFile") != target.depot or rows[0].get("action") != "delete"):
        raise P4CommandError("P4 did not confirm the expected deletion.")


def resolve_paths(values, cancelled):
    paths = values["depot_paths"]
    try:
        pinned, workspace = _bind(values.get("p4_workspace", ""), cancelled)
        rows = _where(paths, pinned, workspace, cancelled)
    except ScanCancelled as exc:
        raise InterruptedError("P4 lookup cancelled.") from exc
    except (P4CommandError, OSError, ValueError) as exc:
        workspace = {}
        rows = [{"input_index": i, "depot_path": path, "local_path": "", "candidates": [],
                 "status": "query_failed", "error": str(exc)} for i, path in enumerate(paths)]
    counts = Counter(row["status"] for row in rows)
    plan = {"mode": "p4_where", "read_only": True, "workspace": workspace,
            "summary": {"inputs": len(rows), "unique_paths": len(set(paths)), **counts}}
    return ToolResult(not (counts["query_failed"] or counts["invalid_mapping"]),
                      f"P4 where: {counts['mapped']}/{len(rows)} unambiguous workspace paths.",
                      items=rows, plan=plan)
