"""Close the saved-project dependency set before deleting a container GUID."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PureWindowsPath
import re
from xml.parsers import expat

from ..check_streaming import transaction, wwu
from ..wwu_index import ACTOR, EVENTS, Unit, _objects, _read, _xml
from ..wwu_profiles import folder_name, project_schema
from ..wwu_request import canonical_guid


_GUID = re.compile(r"\{?[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}?")
_GUID_BYTES = re.compile(_GUID.pattern.encode())


def identity(node):
    return canonical_guid(node.get("ID", ""))


def _folders(project, root):
    """Include the physical folders of *all* hierarchies, including SoundBanks."""
    folders = set()
    for entry in root.findall("ProjectInfo/Project/PhysicalFolderList/PhysicalFolder"):
        rel = PureWindowsPath(entry.get("Path", ""))
        if not rel.parts or rel.anchor or ".." in rel.parts or any(":" in part for part in rel.parts):
            raise ValueError(f"Invalid physical folder: {rel}")
        path = project.parent.joinpath(*rel.parts)
        transaction._directories(path)
        if path.resolve() != path:
            raise ValueError(f"Aliased physical folder: {path}")
        folders.add(path)
    actor_root = folder_name(ACTOR, root.get("SchemaVersion"))
    if not {project.parent / actor_root, project.parent / EVENTS}.issubset(folders):
        raise ValueError("Cleanup requires both Actor-Mixer and Events physical folders.")
    # Omitted hierarchies can own references too. Only look under project
    # hierarchies, never caches, Originals or arbitrary adjacent projects.
    for hierarchy in ("SoundBanks", "Interactive Music Hierarchy", "Soundcaster Sessions",
                      "Dynamic Dialogue", "Mixing Sessions"):
        path = project.parent / hierarchy
        if path.is_dir() and path not in folders:
            raise ValueError(f"Undeclared physical folder: {path}")
    return folders


def inventory(project, cancelled, visit=None):
    """Re-enumerate files on every pass, so additions and removals invalidate approval."""
    transaction._regular(project)
    data, digest = _read(project)
    doc = _xml(data, project)
    folders = _folders(project, doc)
    inputs = {str(project): digest}
    if visit:
        visit(project, data, doc)
    pending = sorted({project.parent / f.relative_to(project.parent).parts[0] for f in folders})
    visited = set()
    while pending:
        folder = pending.pop()
        visited.add(folder)
        transaction._directories(folder)
        for path in sorted(folder.iterdir()):
            if cancelled():
                raise InterruptedError("Cleanup cancelled.")
            if path.is_dir():
                if path.name.casefold() not in {".svn", ".git"}:
                    pending.append(path)
                continue
            if path.suffix.casefold() != ".wwu":
                continue
            if folder not in folders:
                raise ValueError(f"Undeclared Work Unit folder: {path}")
            transaction._regular(path)
            raw, inputs[str(path)] = _read(path)
            if visit:
                visit(path, raw, None)
    if not folders.issubset(visited):
        raise ValueError("A declared project folder disappeared during cleanup.")
    return inputs


def _actions(doc):
    """Only Play and Stop targets on ordinary Event actions are migrated."""
    targets = {}
    stack = list(doc.findall("Events/WorkUnit"))
    while stack:
        obj = stack.pop()
        if obj.tag in ("WorkUnit", "Folder"):
            stack.extend(obj.findall("ChildrenList/*"))
        if obj.tag != "Event":
            continue
        for action in obj.findall("ChildrenList/Action"):
            refs = action.findall("ReferenceList/Reference[@Name='Target']")
            types = action.findall("PropertyList/Property[@Name='ActionType']")
            if (len(refs) != 1 or len(refs[0]) != 1 or refs[0][0].tag != "ObjectRef"
                    or len(types) != 1 or types[0].get("Value") not in ("1", "2") or len(types[0]) > 0):
                continue
            targets[refs[0][0]] = (obj, action, types[0].get("Value"))
    return targets


def _validate_xml(raw, path):
    # No tree needed for files without any relevant GUID. Reject alternate
    # encodings and entity declarations that could hide a reference.
    if b"\x00" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError(f"Unsupported Work Unit encoding or declaration: {path}")
    try:
        expat.ParserCreate("utf-8").Parse(raw, True)
    except expat.ExpatError as error:
        raise ValueError(f"Invalid Work Unit {path}: {error}") from error


def inspect(project, rows, cancelled):
    """Find every use of either the deleted container or the potentially renamed child."""
    keys = {}
    for row in rows.values():
        if row["status"] != "needs_fix":
            continue
        for key in (row["guid"], row["sound_id"]):
            if key in keys:
                raise ValueError(f"Competing definitions or shared child: {key}")
            keys[key] = row
    needles = {key.strip("{}").encode() for key in keys}
    action_ids = set()
    definitions = defaultdict(int)
    units, links, affected = {}, defaultdict(list), set()
    schema = None

    def visit(path, data, doc):
        nonlocal schema
        if path == project:
            schema = project_schema(doc)
        section = path.relative_to(project.parent).parts[0]
        relevant = b"&#" in data or any(
            match[0].strip(b"{}").upper() in needles for match in _GUID_BYTES.finditer(data))
        if doc is None:
            if b"\x00" in data:
                raise ValueError(f"Unsupported WWU encoding: {path}")
            if section != EVENTS and not relevant:
                _validate_xml(data, path)
                return
            doc = _xml(data, path)
            if doc.tag != "WwiseDocument" or doc.get("Type") != "WorkUnit" or doc.get("SchemaVersion") != schema:
                raise ValueError(f"Unknown Work Unit format: {path}")
        if section == EVENTS:
            roots = doc.findall("Events/WorkUnit")
            uid = identity(doc)
            if len(roots) != 1 or uid in units or identity(roots[0]) != uid:
                raise ValueError(f"Missing or duplicate Events Work Unit: {path}")
            unit = roots[0]
            units[uid] = Unit(unit.get("PersistMode", ""), unit.get("Name", ""), path,
                              unit.get("OwnerID", "").upper(), doc.get("RootDocumentID", "").upper())
            for _, key, suffix, owner, link in _objects(unit):
                if link:
                    links[key].append((uid, suffix, owner))
            if not relevant:
                return
        events = _actions(doc) if section == EVENTS else {}
        for node in doc.iter():
            for field, value in (*node.items(), ("text", node.text), ("tail", node.tail)):
                if not value or len(value) < 36:
                    continue
                for match in _GUID.finditer(value):
                    key = canonical_guid(match[0])
                    row = keys.get(key)
                    if not row:
                        continue
                    is_id = field == "ID" and value.upper() == key
                    if is_id and str(path) == row["work_unit"] and node.tag == (
                            "Sound" if key == row["sound_id"] else "RandomSequenceContainer"):
                        definitions[key] += 1
                        continue
                    if (is_id and key == row["guid"] and node in events
                            and node.get("WorkUnitID", "").upper() == row["unit_id"]
                            and node.get("Name") == row["name"]):
                        event, action, kind = events[node]
                        action_id = identity(action)
                        if action_id in action_ids:
                            raise ValueError(f"Duplicate Action GUID: {action_id}")
                        action_ids.add(action_id)
                        row["actions"].append(dict(action_id=action_id, event_id=identity(event),
                                                   event_name=event.get("Name", ""), action_type=kind,
                                                   work_unit=str(path), old_target=key,
                                                   new_target=row["sound_id"]))
                        affected.add(identity(doc))
                        continue
                    row["blocked_references"].append(dict(work_unit=str(path), guid=key,
                                                          element=node.tag, field=field,
                                                          name=node.get("Name", "")))

    inputs = inventory(project, cancelled, visit)
    for uid in affected:
        wwu.resolve_unit(uid, project.parent, units, links, set(), set())
    for key, row in keys.items():
        if definitions[key] != 1:
            raise ValueError(f"Expected exactly one saved definition: {key}")
        if row["blocked_references"]:
            row.update(status="skipped", reason="unsupported_reference")
    return inputs
