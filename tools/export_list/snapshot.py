"""Read the Event hierarchy and manual SoundBank definitions without modifying Wwise."""
from collections import defaultdict
from dataclasses import dataclass, field

from ..check_streaming.event_wwu import action_rows
from ..check_streaming.planning import EvidenceError
from ..check_streaming.wwu import resolve_unit
from ..wwu_index import ACTOR, BANKS, EVENTS, MUSIC, open_index


PAGE_SIZE = 500
BATCH_SIZE = 100
FIELDS = ["id", "type", "name", "path", "workunit"]
CONTAINERS = {"Folder", "WorkUnit", "PhysicalFolder"}


def key(value):
    if isinstance(value, dict):
        value = value.get("id")
    return value.strip("{}").casefold() if isinstance(value, str) else ""


def check(cancelled):
    if cancelled():
        raise InterruptedError("Operation cancelled.")


@dataclass
class Snapshot:
    objects: dict = field(default_factory=lambda: defaultdict(list))
    events: list = field(default_factory=list)
    banks: list = field(default_factory=list)
    issues: list = field(default_factory=list)
    index: dict = field(default_factory=dict)

    def add(self, row):
        if not key(row["id"]):
            raise ValueError(f"Missing object ID in {row.get('path')}.")
        self.objects[key(row["id"])].append(row)
        if row["type"] == "Event":
            self.events.append(row)

    def outside_ids(self):
        return {key(ref["object"]): ref["object"] for bank in self.banks for ref in bank["refs"]
                if key(ref["object"]) and key(ref["object"]) not in self.objects}


def _action(kind, target):
    if isinstance(target, dict):
        target = target.get("name") or target.get("id")
    label = str(kind if kind is not None else "Unknown")
    return f"{label}:{target}" if target else label


def _pages(call, root, fields, cancelled):
    offset = 0
    seen = set()
    while True:
        check(cancelled)
        response = call("ak.wwise.core.object.get", {
            "from": {"path": ["\\" + root]},
            "transform": [{"select": ["descendants"]}, {"range": [offset, PAGE_SIZE]}],
            "options": {"return": fields},
        })
        check(cancelled)
        rows = response.get("return") if isinstance(response, dict) else None
        if (not isinstance(rows, list) or len(rows) > PAGE_SIZE or
                any(not isinstance(row, dict) or not key(row.get("id")) or not row.get("type")
                    or (row["type"] in ("Event", "SoundBank") and not row.get("name")) for row in rows)):
            raise ValueError(f"Incomplete WAAPI query for {root} at offset {offset}.")
        if rows:
            first = key(rows[0]["id"])
            if first in seen:
                raise ValueError(f"Repeated WAAPI page for {root} at offset {offset}.")
            seen.add(first)
        yield from rows
        if len(rows) < PAGE_SIZE:
            break
        offset += len(rows)


def _online_ref(ref):
    if not isinstance(ref, dict):
        ref = {}
    filters = ref.get("filter")
    valid = isinstance(filters, list) and all(v in ("events", "structures", "media") for v in filters)
    guid = ref.get("object")
    return {"object": guid if isinstance(guid, str) else "", "exclude": False,
            "events": "events" in filters if valid else None}


def live_snapshot(call, actions, cancelled, progress):
    snapshot = Snapshot()
    grouped = defaultdict(list)
    fields = FIELDS + ["parent"] + (["childrenCount", "@ActionType", "@Target"] if actions else [])
    for obj in _pages(call, EVENTS, fields, cancelled):
        if obj["type"] == "Action":
            if actions:
                parent = key(obj.get("parent"))
                if not parent:
                    snapshot.issues.append(f"unresolved_action_parent {obj['id']}")
                else:
                    grouped[parent].append(_action(obj.get("@ActionType"), obj.get("@Target")))
        elif obj["type"] in CONTAINERS or obj["type"] == "Event":
            snapshot.add(obj)
    if actions:
        for event in snapshot.events:
            parts = grouped.pop(key(event["id"]), [])
            event["structure"] = " | ".join(parts)
            if event.get("childrenCount", len(parts)) != len(parts):
                event["action_issue"] = "action_count_mismatch"
        snapshot.issues.extend(f"unresolved_action_parent {guid}" for guid in grouped)

    snapshot.banks = [row for row in _pages(call, BANKS, FIELDS + ["notes"], cancelled)
                      if row["type"] == "SoundBank"]
    for pos, bank in enumerate(snapshot.banks, 1):
        check(cancelled)
        response = call("ak.wwise.core.soundbank.getInclusions", {"soundbank": bank["id"]})
        check(cancelled)
        refs = response.get("inclusions") if isinstance(response, dict) else None
        if not isinstance(refs, list):
            bank["issues"] = ["inclusions_unavailable"]
            refs = []
        bank["refs"] = [_online_ref(ref) for ref in refs]
        progress(pos, len(snapshot.banks))

    # Event, WorkUnit and Folder definitions already came from the paged hierarchy.
    missing = list(snapshot.outside_ids().values())
    for start in range(0, len(missing), BATCH_SIZE):
        check(cancelled)
        ids = missing[start:start + BATCH_SIZE]
        response = call("ak.wwise.core.object.get", {"from": {"id": ids}, "options": {"return": FIELDS}})
        check(cancelled)
        rows = response.get("return") if isinstance(response, dict) else None
        wanted = {key(guid) for guid in ids}
        if not isinstance(rows, list):
            continue  # A missing definition is reported against every referring bank below.
        for row in rows:
            if not isinstance(row, dict) or key(row.get("id")) not in wanted or not row.get("type"):
                raise ValueError("Unexpected object in inclusion lookup.")
            if (row.get("path") or "").casefold().startswith("\\events\\") or row["type"] == "Event":
                raise ValueError(f"Event tree changed during export: {row['id']}")
            snapshot.add({**row, "external": True})
    return snapshot


def _saved_refs(bank):
    for tag, exclude in (("ObjectInclusionList", False), ("ObjectExclusionList", True)):
        for ref in bank.findall(tag + "/*"):
            # Verified against 2017.1 getInclusions: 3=events+structures,
            # 6=structures+media, 4=media. Only bit 0 selects Events.
            mask = ref.get("Filter", "")
            includes_events = bool(int(mask) & 1) if len(mask) == 1 and mask in "01234567" else None
            yield {"object": ref.get("ID") if ref.tag == "ObjectRef" else "",
                   "unit": ref.get("WorkUnitID"), "exclude": exclude,
                   "events": includes_events}


def _definitions(index, section, cancelled, progress):
    units, links = index.units[section], index.links[section]
    for pos, (uid, unit) in enumerate(units.items(), 1):
        check(cancelled)
        progress(pos, len(units))
        problem = ""
        try:
            prefix, _ = resolve_unit(uid, index.path.parent, units, links, set(), set())
        except EvidenceError as exc:
            if str(exc) != "inconsistent_root_work_unit":
                raise
            # Preserve local GUID references in this file, but do not synthesize a
            # path or follow an ownership edge that conflicts with RootDocumentID.
            prefix, problem = "", f"{exc} {uid}"
        parent = unit.owner_id if unit.mode == "Nested" and not problem else ""
        stack = [(index.unit_root(section, uid), prefix, parent)]
        while stack:
            check(cancelled)
            node, path, parent = stack.pop()
            if node.tag == "WorkUnit" and node.get("PersistMode") == "Reference":
                if node.get("ID", "").upper() not in units:
                    raise ValueError(f"Unresolved nested Work Unit: {path}")
                continue
            row = {"id": node.get("ID"), "type": node.tag, "name": node.get("Name", ""),
                   "path": "" if problem else path, "workunit": uid, "parent": parent}
            if problem:
                row["path_issue"] = problem
            yield row, node
            if node.tag in CONTAINERS:
                stack.extend((child, path + "\\" + child.get("Name", ""), row["id"])
                             for child in reversed(node.findall("ChildrenList/*")))


def saved_snapshot(project, actions, cancelled, progress):
    snapshot = Snapshot()
    with open_index(project, [EVENTS, BANKS], cancelled) as index:
        for obj, node in _definitions(index, EVENTS, cancelled, progress):
            if obj["type"] == "WorkUnit" and obj.get("path_issue"):
                snapshot.issues.append(obj["path_issue"])
            if actions and obj["type"] == "Event":
                parts = []
                for action, _ in action_rows(node, "all"):
                    parts.append(_action(action["action_type"], action["target_name"] or action["target_id"]))
                    if action["status"] == "unknown" and action["reason"]:
                        obj["action_issue"] = action["reason"]
                obj["structure"] = " | ".join(parts)
            snapshot.add(obj)
        for obj, node in _definitions(index, BANKS, cancelled, progress):
            if obj["type"] == "SoundBank":
                obj.update(notes=node.findtext("Comment") or node.findtext("Notes") or "",
                           refs=list(_saved_refs(node)))
                snapshot.banks.append(obj)
        # Look up non-Event inclusions once, without expanding their audio descendants.
        outside = {guid.upper() for guid in snapshot.outside_ids().values() if isinstance(guid, str)}
        for section in (ACTOR, MUSIC):
            if not outside or section not in index.declared:
                continue
            index.refresh(section)
            for guid, matches in index.matches(section, outside).items():
                for uid, _, node in matches:
                    snapshot.add({"id": guid, "type": node.tag, "name": node.get("Name", ""),
                                  "workunit": uid, "external": True})
        snapshot.index = dict(index.stats)
    return snapshot
