"""Read-only Event → Action → Actor-Mixer scope for saved Wwise projects."""
from collections import defaultdict
from pathlib import Path, PureWindowsPath

from ..event_targets import ZERO_GUID, is_documented_action_type, is_global_action
from ..wwu_profiles import folder_name, project_schema
from ..wwu_index import ACTOR, EVENTS, open_index, use_index, work_unit_root
from ..wwu_request import canonical_guid
from . import wwu
from .planning import EvidenceError


def _folders(project, root, hierarchy):
    folders = set()
    for entry in project.findall("PhysicalFolderList/PhysicalFolder"):
        path = PureWindowsPath(entry.get("Path", ""))
        if path.parts and path.parts[0].casefold() == hierarchy.casefold():
            folder = wwu.relative_path(root, str(path))
            if not folder.is_dir():
                raise ValueError(f"Missing {hierarchy} directory: {folder}")
            folders.add(folder)
    if not folders:
        raise ValueError(f"No {hierarchy} directories declared in the project.")
    return sorted(folders)


def _event_roots(project, root, ids, cancelled, schema):
    """Keep only selected subtrees, plus lightweight links for nested Work Units."""
    units, links, matches = {}, defaultdict(list), defaultdict(list)
    event_definitions = defaultdict(int)
    for folder in _folders(project, root, "Events"):
        for path in sorted(folder.glob("*.wwu")):
            if cancelled():
                raise InterruptedError("Operation cancelled.")
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"Work Unit outside project: {path}")
            doc = wwu.read_xml(path, {})
            unit = doc.find("Events/WorkUnit")
            if (doc.tag != "WwiseDocument" or doc.get("Type") != "WorkUnit"
                    or doc.get("SchemaVersion") != schema or len(doc.findall("Events/WorkUnit")) != 1):
                raise ValueError(f"Unsupported Events Work Unit: {path}")
            uid = unit.get("ID", "").upper()
            if not uid or uid != doc.get("ID", "").upper() or uid in units:
                raise ValueError(f"Missing, inconsistent or duplicate Events Work Unit ID: {path}")
            units[uid] = wwu.Unit(unit.get("PersistMode"), unit.get("Name"), path,
                                  unit.get("OwnerID", "").upper(), doc.get("RootDocumentID", "").upper())
            stack = [(unit, "")]
            while stack:
                node, parent_id = stack.pop()
                guid = node.get("ID", "").upper()
                if node.tag == "WorkUnit" and node.get("PersistMode") == "Reference":
                    links[guid].append((uid, node.get("Name", ""), parent_id))
                    continue
                if guid in ids:
                    matches[guid].append((uid, node))
                if node.tag == "Event":
                    event_definitions[guid] += 1
                if node.tag in ("Folder", "WorkUnit"):
                    stack.extend((child, guid) for child in node.findall("ChildrenList/*"))

    for guid in sorted(ids):
        if len(matches[guid]) != 1:
            raise ValueError(f"Missing or ambiguous Event scope: {guid}")
        uid, node = matches[guid][0]
        if node.tag not in ("Event", "Folder", "WorkUnit"):
            raise ValueError(f"Unsupported Event scope: {guid}")
        wwu.resolve_unit(uid, root, units, links, set(), set())
        for event in _walk(node, EVENTS, root, units, links, cancelled, schema=schema):
            event_id = event.get("ID", "").upper()
            if event.tag != "Event" or event_definitions[event_id] != 1:
                raise EvidenceError(f"Missing or ambiguous Event definition: {event_id}")
            yield event


def _walk(node, hierarchy, root, units, links, cancelled, *, index=None, schema=None):
    """ObjectRef and ActiveSource are references, never ownership edges."""
    stack = [node]
    while stack:
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        current = stack.pop()
        if current.tag == "WorkUnit" and current.get("PersistMode") == "Reference":
            uid = current.get("ID", "").upper()
            if uid not in units:
                raise EvidenceError(f"missing_nested_work_unit: {uid}")
            wwu.resolve_unit(uid, root, units, links, set(), set())
            if index is None:
                doc = wwu.read_xml(units[uid].file, {})
                current = work_unit_root(doc, hierarchy, schema, units[uid].file)
            else:
                current = index.unit_root(hierarchy, uid)
            if current is None or current.get("ID", "").upper() != uid:
                raise EvidenceError(f"inconsistent_nested_work_unit: {uid}")
        if current.tag in ("Event", "Sound", "MusicTrack", "Track"):
            yield current
        else:
            stack.extend(reversed(current.findall("ChildrenList/*")))


def _action_type(action):
    props = action.findall("PropertyList/Property[@Name='ActionType']")
    # 2017.1.9 projects can declare a default of 0. Play requires an explicit 1.
    if len(props) != 1:
        return None
    prop = props[0]
    values = prop.findall("ValueList/Value")
    if values and (len(values) != 1 or values[0].attrib or "Value" in prop.attrib):
        return None
    value = (values[0].text if values else prop.get("Value")) or ""
    return int(value) if value.isdecimal() and is_documented_action_type(value) else None


def action_rows(event, action_filter):
    for action in event.findall("ChildrenList/Action"):
        kind = _action_type(action)
        if action_filter == "play":
            if kind is None:
                raise EvidenceError("ActionType unavailable. Cannot determine the Play scope.")
            if kind != 1:
                continue
        row = {
            "event_id": event.get("ID", "").upper(), "event_name": event.get("Name", ""),
            "action_id": action.get("ID", "").upper(), "action_type": kind,
            "target_id": "", "target_name": "", "status": "unknown", "reason": "", "sound_ids": [],
        }
        refs = action.findall("ReferenceList/Reference[@Name='Target']/ObjectRef")
        if len(refs) > 1:
            row["reason"] = "ambiguous_target"
        elif refs:
            row["target_name"] = refs[0].get("Name", "")
            try:
                guid = canonical_guid(refs[0].get("ID") or ZERO_GUID)
                if guid != ZERO_GUID:
                    row["target_id"] = guid
            except ValueError:
                row["reason"] = "invalid_target_id"
        if kind is None:
            row["reason"] = "unknown_action_type"
        elif not row["reason"] and is_global_action(kind):
            if row["target_id"] or row["target_name"]:
                row.update(target_id="", reason="unexpected_global_target")
            else:
                row.update(status="no_target", reason="no_explicit_target")
        elif not row["reason"] and not row["target_id"]:
            row["reason"] = "target_id_unavailable"
        yield row, refs[0].get("WorkUnitID", "").upper() if len(refs) == 1 else ""


def indexed_events(index, roots, cancelled):
    matches = index.matches(EVENTS, roots)
    units, links = index.units[EVENTS], index.links[EVENTS]
    selected = []
    for guid in sorted(roots):
        if len(matches[guid]) != 1:
            raise EvidenceError(f"Missing or ambiguous Event scope: {guid}")
        uid, _, node = matches[guid][0]
        if node.tag not in ("Event", "Folder", "WorkUnit"):
            raise EvidenceError(f"Unsupported Event scope: {guid}")
        wwu.resolve_unit(uid, index.path.parent, units, links, set(), set())
        selected.extend(_walk(node, EVENTS, index.path.parent, units, links, cancelled, index=index))
    duplicates = index.duplicate_ids(EVENTS, (n.get("ID", "").upper() for n in selected), "Event")
    if duplicates:
        raise EvidenceError(f"Missing or ambiguous Event definition: {min(duplicates)}")
    for event in selected:
        if event.tag != "Event":
            raise EvidenceError(f"Unexpected Event child: {event.tag}")
        yield event


def read_event_scope(project_file, ids, action_filter, cancelled, *, index=None):
    """Return unique Sound IDs and one evidence row per included Action."""
    if action_filter not in ("all", "play") or not ids:
        raise ValueError("Event scope requires IDs and action_filter=all or play.")
    path = Path(project_file).resolve()
    roots = {canonical_guid(value) for value in ids}
    if not use_index():
        index = None
        doc = wwu.read_xml(path, {})
        project = doc.find("ProjectInfo/Project")
        schema = project_schema(doc)
        event_nodes = _event_roots(project, path.parent, roots, cancelled, schema)
    elif index is None:
        with open_index(path, [ACTOR, EVENTS], cancelled) as shared:
            return read_event_scope(path, ids, action_filter, cancelled, index=shared)
    else:
        if index.path != path:
            raise ValueError("WWU index belongs to another project.")
        event_nodes = indexed_events(index, roots, cancelled)
    events, actions = set(), []
    for event in event_nodes:
        event_id = canonical_guid(event.get("ID", ""))
        if event_id not in events:
            events.add(event_id)
            actions.extend(action_rows(event, action_filter))
    if not events:
        raise EvidenceError("No Events found in the selected scope.")
    targets = {row["target_id"] for row, _ in actions if row["target_id"]}
    units, links, matches = {}, defaultdict(list), defaultdict(list)
    if index is not None:
        schema = index.schema
        units, links = index.units[ACTOR], index.links[ACTOR]
        matches = index.matches(ACTOR, targets)
    elif targets:
        for folder in _folders(project, path.parent, folder_name(ACTOR, schema)):
            wwu.index_folder(folder, path.parent, targets, units, links, matches, cancelled, {}, schema)

    resolved = {}
    sounds = set()
    for row, declared_unit in actions:
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        guid = row["target_id"]
        if not guid or row["reason"]:
            continue
        if not matches[guid]:
            if declared_unit in units:
                row.update(status="dangling", reason="target_not_found")
            else:
                row["reason"] = "target_work_unit_unavailable"
            continue
        if len(matches[guid]) != 1:
            row["reason"] = "duplicate_object_definition"
            continue
        uid, _, target = matches[guid][0]
        if declared_unit and uid != declared_unit:
            row["reason"] = "target_work_unit_mismatch"
            continue
        try:
            if guid not in resolved:
                wwu.resolve_unit(uid, path.parent, units, links, set(), set())
                nodes = _walk(target, ACTOR, path.parent, units, links, cancelled, index=index, schema=schema)
                resolved[guid] = sorted({canonical_guid(n.get("ID", "")) for n in nodes if n.tag == "Sound"})
            row.update(status="valid", target_name=target.get("Name", ""), sound_ids=resolved[guid])
            sounds.update(resolved[guid])
        except ValueError as error:
            row["reason"] = str(error)
    return sorted(sounds), {
        "event_count": len(events), "action_count": len(actions), "unique_target_count": len(targets),
        "sound_count": len(sounds), "references": [row for row, _ in actions],
    }
