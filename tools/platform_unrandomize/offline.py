"""Plan platform Inclusion overrides for direct Sound children in saved Work Units."""
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

from ..check_streaming.planning import EvidenceError
from ..check_streaming.wwu import read_object_nodes, read_sound_nodes
from ..wwu_index import ACTOR, open_index, use_index
from ..check_streaming.wwu_apply import apply_saved_plan, bind_plan
from ..check_streaming.wwu_writer import indentation, insertion, locate_sounds
from ..wwu_request import canonical_guid


CONTAINER = "RandomSequenceContainer"


def platform_names(project, requested):
    by_name, by_id = {}, {}
    for node in project.findall("Platforms/Platform"):
        name = node.get("Name", "")
        guid = canonical_guid(node.get("ID", ""))
        if not name or name.casefold() in by_name or guid in by_id:
            raise ValueError("Invalid or ambiguous project platform definitions.")
        by_name[name.casefold()] = by_id[guid] = name
    selected = set()
    for value in requested:
        name = by_name.get(value.strip().casefold())
        if not name:
            try:
                name = by_id.get(canonical_guid(value.strip()))
            except ValueError:
                pass
        if not name:
            raise ValueError(f"Unknown project platform: {value}")
        selected.add(name)
    return sorted(by_name.values()), sorted(selected)


def _values(owner, name, scalar_type, allowed, platforms=()):
    lists = owner.findall("PropertyList")
    nodes = owner.findall(f"PropertyList/Property[@Name='{name}']")
    if len(lists) > 1 or len(nodes) > 1:
        raise EvidenceError(f"ambiguous_property: {name}")
    if lists and (lists[0].attrib or (lists[0].text or "").strip()
                  or any(p.tag != "Property" or (p.tail or "").strip() for p in lists[0])):
        raise EvidenceError("unsupported_property_list")
    if not nodes:
        return {}
    prop = nodes[0]
    if ((prop.text or "").strip() or any((child.tail or "").strip() for child in prop)):
        raise EvidenceError(f"unsupported_property_content: {name}")
    if name == "RandomOrSequence" and set(prop.attrib) == {"Name", "Type", "Value"}:
        if prop.get("Type") != scalar_type or len(prop) > 0 or prop.get("Value") not in allowed:
            raise EvidenceError(f"unsupported_property_value: {name}")
        return {None: allowed[prop.get("Value")]}
    if (prop.attrib != {"Name": name, "Type": scalar_type} or len(prop) != 1
            or prop[0].tag != "ValueList" or prop[0].attrib or len(prop[0]) == 0):
        raise EvidenceError(f"unsupported_property: {name}")
    result = {}
    if (prop[0].text or "").strip():
        raise EvidenceError(f"unsupported_property_content: {name}")
    for val in prop[0]:
        key = val.get("Platform")
        if (
            val.tag != "Value"
            or len(val) > 0
            or (val.attrib and (set(val.attrib) != {"Platform"} or key not in platforms))
            or val.text not in allowed
            or key in result
            or (val.tail or "").strip()
        ):
            raise EvidenceError(f"unsupported_property_value: {name}")
        result[key] = allowed[val.text]
    return result


def _default(project, kind, name, scalar_type, allowed):
    owners = project.findall(f"SharedValues/SharedPropertyList[@ClassName='{kind}']")
    if len(owners) == 1:
        values = _values(owners[0], name, scalar_type, allowed)
        if None in values:
            return values[None]
    raise ValueError(f"Missing or ambiguous project default for {kind}.{name}")


def _simple_children(node, default_random):
    mode = _values(node, "RandomOrSequence", "int16", {"0": 0, "1": 1})
    if mode.get(None, default_random) != 1:
        raise EvidenceError("sequence_container")
    if node.find("Playlist") is not None or node.find("StateInfo") is not None:
        raise EvidenceError("custom_playlist_or_states")
    groups = node.findall("ChildrenList")
    if len(groups) != 1 or len(groups[0]) < 2:
        raise EvidenceError("requires_at_least_two_children")
    ids = []
    for child in groups[0]:
        if child.tag != "Sound" or child.get("PersistMode") or child.get("ID") is None:
            raise EvidenceError("requires_direct_sound_children_in_one_work_unit")
        if (child.find("StateInfo") is not None or len(child.findall("ChildrenList")) > 1
                or any(n.tag not in ("AudioFileSource", "SourcePlugin") for n in child.findall("ChildrenList/*"))):
            raise EvidenceError("unsupported_sound_children_or_states")
        try:
            ids.append(canonical_guid(child.get("ID")))
        except ValueError:
            raise EvidenceError("invalid_child_guid") from None
    if len(set(ids)) != len(ids):
        raise EvidenceError("duplicate_child_guid")
    return ids


def _container_coverage(parent, child_ids, sounds, platforms, selected, default_inclusion):
    rows = []
    for index, guid in enumerate(child_ids):
        child, node = sounds[guid]
        if node is None or child.work_unit != parent.work_unit:
            raise EvidenceError(child.reason or "requires_direct_sound_children_in_one_work_unit")
        values = _values(node, "Inclusion", "bool", {"False": False, "True": True}, platforms)
        base = values.get(None, default_inclusion)
        rows.append({"guid": guid, "name": child.obj["name"], "path": child.obj["path"],
                     "work_unit": child.work_unit, "container_guid": parent.obj["id"],
                     "container_name": parent.obj["name"], "kept_child": index == 0,
                     "inclusion": {p: values.get(p, base) for p in platforms}})
    blocked = [p for p in selected if not rows[0]["inclusion"][p]]
    changes = []
    for row in rows:
        needed = [p for p in selected if p not in blocked and row["inclusion"][p] and not row["kept_child"]]
        row["skipped_platforms"] = blocked
        row["reason"] = "kept_child_excluded" if blocked else ""
        if len(blocked) == len(selected):
            row["status"] = "skipped"
        elif row["kept_child"]:
            row["status"] = "kept"
        else:
            row["status"] = "needs_fix" if needed else "correct"
        changes.extend({"guid": row["guid"], "property": "Inclusion", "scope": "platform", "platform": p,
                        "old_value": True, "target_value": False} for p in needed)
    return rows, changes


def read_plan(project_path, ids, requested, cancelled, *, index=None):
    if index is None and use_index():
        with open_index(project_path, [ACTOR], cancelled) as shared:
            return read_plan(project_path, ids, requested, cancelled, index=shared)
    inputs = {}
    project, containers = read_object_nodes(project_path, ids, cancelled, object_type=CONTAINER, inputs=inputs,
                                            index=index)
    platforms, selected = platform_names(project, requested)
    default_random = _default(project, CONTAINER, "RandomOrSequence", "int16", {"0": 0, "1": 1})
    default_inclusion = _default(project, "Sound", "Inclusion", "bool", {"False": False, "True": True})
    children_by_container = {}
    for fact, node in containers:
        if node is not None:
            try:
                children_by_container[fact.obj["id"]] = _simple_children(node, default_random)
            except EvidenceError as exc:
                fact.reason = str(exc)
    children = {guid for guids in children_by_container.values() for guid in guids}
    sounds = {}
    if children:
        child_inputs = {}
        _, records = read_sound_nodes(project_path, children, cancelled, inputs=child_inputs, index=index)
        if any(path in inputs and inputs[path] != value for path, value in child_inputs.items()):
            raise ValueError("Project inputs changed while resolving container children.")
        inputs.update(child_inputs)
        sounds = {fact.obj["id"]: (fact, node) for fact, node in records}
    coverage, changes = [], []
    for fact, _ in containers:
        guid = fact.obj["id"]
        if not fact.reason:
            try:
                rows, operations = _container_coverage(fact, children_by_container[guid], sounds, platforms,
                                                       selected, default_inclusion)
                coverage.extend(rows)
                changes.extend(operations)
                continue
            except EvidenceError as exc:
                fact.reason = str(exc)
        coverage.append({"guid": guid, "name": fact.obj.get("name", guid), "path": fact.obj.get("path", ""),
                         "work_unit": fact.work_unit, "status": "skipped", "reason": fact.reason})
    plan = {"backend": "wwu", "scope": "platform", "project_file": str(project_path.resolve()),
            "platforms": selected, "coverage": coverage, "changes": changes}
    return bind_plan("platform_unrandomize-wwu-1", [], plan, inputs, ids)


def _override_edits(data, sound, platforms):
    props = next((c for c in sound.children if c.name == "PropertyList"), None)
    entries = [p for p in props.children if p.name == "Property"] if props else []
    existing = next((p for p in entries if p.attrs.get("Name") == "Inclusion"), None)
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    base = indentation(data, sound.start) or b""
    indent = next((indentation(data, c.start) for c in sound.children if indentation(data, c.start)), b"")
    step = indent[len(base):] if indent.startswith(base) and len(indent) > len(base) else b"\t"
    edits, lines = [], []
    values = existing.children[0] if existing else None
    for p in platforms:
        value = next((v for v in values.children if v.attrs.get("Platform") == p), None) if values else None
        if value:
            if data[value.open_end:value.close_start] != b"True":
                raise ValueError(f"Expected a simple explicit True for {p}")
            edits.append((value.open_end, value.close_start, b"False"))
        else:
            lines.append((0, f"<Value Platform={quoteattr(p)}>False</Value>".encode("utf-8")))
    if not lines:
        return edits
    if values:
        edits.append(insertion(data, values, None, lines, step, newline))
        return edits
    lines = [(0, b'<Property Name="Inclusion" Type="bool">'), (1, b"<ValueList>"),
             *((2, text) for _, text in lines), (1, b"</ValueList>"), (0, b"</Property>")]
    if props:
        before = next((p for p in entries if p.attrs.get("Name", "") > "Inclusion"), None)
        edits.append(insertion(data, props, before, lines, step, newline))
    else:
        lines = [(0, b"<PropertyList>"), *((d + 1, text) for d, text in lines), (0, b"</PropertyList>")]
        before = next((c for c in sound.children if c.name != "Comment"), None)
        edits.append(insertion(data, sound, before, lines, step, newline))
    return edits


def _stored_values(data, requested, by_guid):
    values = {}
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid Inclusion candidate XML: {exc}") from exc
    for node in root.iter("Sound"):
        guid = node.get("ID", "").upper()
        if guid in requested:
            values[guid] = _values(node, "Inclusion", "bool", {"False": False, "True": True},
                                   by_guid[guid]["inclusion"])
    return values


def _candidates(snapshot):
    by_guid = {row["guid"]: row for row in snapshot.plan["coverage"]}
    by_file = defaultdict(lambda: defaultdict(list))
    for change in snapshot.plan["changes"]:
        row = by_guid[change["guid"]]
        by_file[Path(row["work_unit"])][row["guid"]].append(change["platform"])
    candidates = {}
    for path, requested in by_file.items():
        data = path.read_bytes()
        edits = []
        for guid, sound in locate_sounds(data, requested).items():
            edits.extend(_override_edits(data, sound, requested[guid]))
        end = 0
        parts = []
        for start, stop, replacement in sorted(edits):
            if start < end:
                raise ValueError("Overlapping Inclusion edits.")
            parts.extend((data[end:start], replacement))
            end = stop
        candidate = b"".join([*parts, data[end:]])
        # Compare the complete stored map, including absent overrides and any global value.
        expected = _stored_values(data, requested, by_guid)
        for guid, platforms in requested.items():
            expected[guid].update(dict.fromkeys(platforms, False))
        if _stored_values(candidate, requested, by_guid) != expected:
            raise ValueError(f"Inclusion candidate did not verify for {path}")
        candidates[path] = (data, candidate)
    return candidates


def _verify_result(baseline, actual):
    expected = deepcopy(baseline.plan["coverage"])
    expected_rows = {r["guid"]: r for r in expected}
    for change in baseline.plan["changes"]:
        row = expected_rows[change["guid"]]
        row["inclusion"][change["platform"]] = False
        row["status"] = "correct"
    if actual.plan["changes"] or actual.plan["coverage"] != expected:
        raise ValueError("Inclusion read-back differs from the approved plan.")


def apply(project, plan_id, load, cancelled):
    return apply_saved_plan(project, plan_id, load, _candidates, _verify_result, cancelled)
