"""Evidence required before an empty-object candidate may be deleted."""
from collections import Counter
import hashlib
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from ..event_targets import is_global_action
from ..wwu_request import canonical_guid


def _objects(tool, source, fields, select=None):
    if tool.is_cancelled():
        raise InterruptedError("Cancelled during reference checks.")
    args = {"from": source, "options": {"return": fields}}
    if select:
        args["transform"] = [{"select": [select]}]
    reply = tool.safe_call_waapi("ak.wwise.core.object.get", args)
    rows = reply.get("return") if isinstance(reply, dict) and "error" not in reply else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
                                         or not row["id"].strip() for row in rows):
        raise ValueError(f"Unverified {select or source} response.")
    if len({row["id"].casefold() for row in rows}) != len(rows):
        raise ValueError(f"Duplicate IDs in {select or source} response.")
    return rows


def _files(tool):
    project, = _objects(tool, {"ofType": ["Project"]}, ["id", "filePath"])
    path = Path(project["filePath"])
    if (not path.is_absolute() or path.suffix.lower() != ".wproj" or path.resolve() != path
            or not path.is_file()):
        raise ValueError("Unconfirmed Wwise project path.")
    files = {path: canonical_guid(project["id"])}
    units = _objects(tool, {"ofType": ["WorkUnit"]}, ["id", "filePath", "workunit:type", "workunit:isDirty"])
    for row in units:
        if row.get("workunit:isDirty") is not False:
            raise ValueError("Cannot verify incoming references in an unsaved Work Unit.")
        kind = row.get("workunit:type")
        if kind == "folder":
            continue
        unit = Path(row["filePath"])
        if (kind not in ("rootFile", "nestedFile") or not unit.is_relative_to(path.parent)
                or unit.suffix.lower() != ".wwu" or unit in files or unit.resolve() != unit):
            raise ValueError(f"Unconfirmed Work Unit: {unit}")
        files[unit] = canonical_guid(row["id"])
    # A truncated ofType reply must not silently drop an Event or Bank.
    for hierarchy in ("Events", "SoundBanks", "Actor-Mixer Hierarchy"):
        directory = path.parent / hierarchy
        if not directory.is_dir() or any(p not in files for p in directory.rglob("*.wwu")):
            raise ValueError(f"Incomplete Work Unit inventory for {hierarchy}.")
    if len(files) <= 1:
        raise ValueError("Missing Work Units.")
    return files, _unit_identity(units)


def _unit_identity(units):
    values = sorted(canonical_guid(row["id"]) for row in units)
    return hashlib.sha256("".join(values).encode("ascii")).hexdigest()


def _actions(tool, wanted):
    events = _objects(tool, {"ofType": ["Event"]}, ["id", "childrenCount"])
    actions = _objects(tool, {"ofType": ["Action"]}, ["id", "parent", "@ActionType", "@Target"])
    counts, incoming = Counter(), {}
    for row in actions:
        counts[canonical_guid(row["parent"]["id"])] += 1
        target = row.get("@Target")
        if target is None and is_global_action(row.get("@ActionType")):
            continue
        guid = canonical_guid(target["id"])
        if guid in wanted:
            incoming[guid] = "Action " + row["id"]
    for event in events:
        count = event.get("childrenCount")
        if type(count) is not int or count != counts.pop(canonical_guid(event["id"]), 0):
            raise ValueError("Incomplete live Action inventory.")
    if counts:
        raise ValueError("Missing live Event owners.")
    return incoming


def _saved_references(tool, candidates):
    # 2017 rejects referencesTo. Query every loaded Work Unit's live dirty
    # state before and after reading the snapshot. This includes bank references
    # without a separate getInclusions call for every SoundBank.
    files, identity = _files(tool)
    project = next(iter(files))
    wanted = {canonical_guid(row.object_id): row for row in candidates}
    incoming = _actions(tool, wanted)
    keys = {guid.encode("ascii"): guid for guid in wanted}
    defined, fingerprints = set(), {}
    for path, owner in files.items():
        if tool.is_cancelled():
            raise InterruptedError("Cancelled during reference checks.")
        before = path.stat()
        raw = path.read_bytes()
        data = raw.upper()
        fingerprints[path] = (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        if (b"\0" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data
                or owner.encode("ascii") not in data[:4096] or b"<WWISEDOCUMENT" not in data[:512]):
            raise ValueError(f"Unverified Wwise document: {path}")
        mentions = Counter(keys[m] for m in re.findall(rb"\{[A-F0-9-]{36}\}", data) if m in keys)
        if not mentions:
            continue
        doc = ET.fromstring(raw)
        for guid in mentions:
            item = wanted[guid]
            definitions = [node for node in doc.iter(item.object_type) if node.get("ID", "").upper() == guid]
            if definitions:
                if guid in defined or len(definitions) != 1:
                    raise ValueError("Ambiguous object definition.")
                if path == project or doc.get("ID", "").upper() != owner:
                    raise ValueError("Unexpected definition owner.")
                item.work_unit_id = owner
                item.inventory = identity
                defined.add(guid)
            if mentions[guid] > len(definitions):
                incoming.setdefault(guid, str(path.relative_to(project.parent)))
    if defined != set(wanted) or (files, identity) != _files(tool):
        raise ValueError("Project or object inventory changed during reference checks.")
    for path, expected in fingerprints.items():
        stat = path.stat()
        if (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != expected:
            raise ValueError("A Work Unit changed during reference checks.")
    return {row.object_id: incoming[key] for key, row in wanted.items() if key in incoming}


def _recheck_event_unit(tool, owner, item):
    """A previous verified leaf deletion dirtied this unit. Read its current edges."""
    root, = _objects(tool, {"id": [owner]}, ["id", "type", "childrenCount"])
    if canonical_guid(root["id"]) != owner or root.get("type") != "WorkUnit":
        raise ValueError("Unconfirmed Event Work Unit.")
    rows = _objects(tool, {"id": [owner]},
                    ["id", "type", "name", "parent", "childrenCount", "@Target", "@ActionType"], "descendants")
    counts = Counter()
    for row in rows:
        counts[canonical_guid(row["parent"]["id"])] += 1
        if row.get("type") == "Action":
            if row.get("@Target") is None and is_global_action(row.get("@ActionType")):
                continue
            if canonical_guid(row["@Target"]["id"]) == canonical_guid(item.object_id):
                raise ValueError("New incoming Action.")
        elif row.get("type") not in {"Event", "Folder", "WorkUnit"}:
            raise ValueError("Unknown Event Work Unit child.")
    for row in [root, *rows]:
        size = row.get("childrenCount")
        if type(size) is not int or size != counts.pop(canonical_guid(row["id"]), 0):
            raise ValueError("Incomplete Event Work Unit.")
    if counts:
        raise ValueError("Missing Event Work Unit owner.")
    # Child counts have been independently verified. Omitting the counts here
    # allows precisely the count reductions caused by our own leaf removals.
    return {canonical_guid(row["id"]): (row["type"], row["name"], canonical_guid(row["parent"]["id"]),
                                      row.get("@ActionType"), row.get("@Target")) for row in rows}


def verify_current_references(tool, item, changed_events, *, more=False):
    if getattr(tool._context, "wwise_version", None) == "2017":
        # A prior deletion can dirty the same work unit as an unrelated edit.
        # Do not save it implicitly or assume the dirty flag belongs to us.
        rows = _objects(tool, {"ofType": ["WorkUnit"]}, ["id", "workunit:isDirty"])
        if not rows or _unit_identity(rows) != item.inventory:
            raise ValueError("Candidate Work Unit is no longer loaded.")
        dirty = {row["id"].upper() for row in rows if row.get("workunit:isDirty") is True}
        if (not dirty.issubset(changed_events)
                or any(type(row.get("workunit:isDirty")) is not bool for row in rows)):
            raise ValueError("Unverified Work Unit changes. Save deliberately and preview again.")
        for owner, expected in changed_events.items():
            if owner not in dirty or _recheck_event_unit(tool, owner, item) != expected:
                raise ValueError("The Event Work Unit changed outside this cleanup.")
        if more and item.object_type == "Event" and item.work_unit_id not in changed_events:
            changed_events[item.work_unit_id] = _recheck_event_unit(tool, item.work_unit_id, item)
        if (
            item.work_unit_id in changed_events
            and canonical_guid(item.object_id) not in changed_events[item.work_unit_id]
        ):
            raise ValueError("Missing Event in verified Work Unit.")
    elif _objects(tool, {"id": [item.object_id]}, ["id"], "referencesTo"):
        raise ValueError("New incoming reference.")


def incoming_references(tool, candidates):
    if getattr(tool._context, "wwise_version", None) == "2017":
        return _saved_references(tool, candidates)
    incoming = {}
    # An inclusion is not necessarily exposed as an ordinary object reference.
    wanted = {item.object_id.casefold(): item.object_id for item in candidates}
    for bank in _objects(tool, {"ofType": ["SoundBank"]}, ["id"]):
        if tool.is_cancelled():
            raise InterruptedError("Cancelled during SoundBank checks.")
        result = tool.safe_call_waapi("ak.wwise.core.soundbank.getInclusions", {"soundbank": bank["id"]})
        refs = result.get("inclusions") if isinstance(result, dict) and "error" not in result else None
        if not isinstance(refs, list):
            raise ValueError("Incomplete SoundBank reference inventory.")
        for ref in refs:
            guid = canonical_guid(ref["object"]).casefold()
            if guid in wanted:
                incoming[wanted[guid]] = "SoundBank " + bank["id"]
    for item in candidates:
        rows = _objects(tool, {"id": [item.object_id]}, ["id"], "referencesTo")
        if rows:
            incoming[item.object_id] = rows[0]["id"]
    return incoming
