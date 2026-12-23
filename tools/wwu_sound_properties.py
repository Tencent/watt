"""Read and patch global Wwise properties on explicitly selected Sounds."""
from collections import defaultdict
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from .check_streaming import wwu, wwu_apply
from .check_streaming.planning import EvidenceError
from .check_streaming.transaction import TransactionError
from .check_streaming.wwu_writer import indentation, insertion, locate_sounds
from .utils import ToolResult
from .wwu_request import canonical_guid
from . import wwu_sound_schema as schema_defs


SCALARS = {"Volume": "Real64", "Pitch": "int32", "Lowpass": "int16", "Highpass": "int16", "MakeUpGain": "Real64"}
TYPES = {spec.name: spec.xml_type for spec in schema_defs.SOUND_PROPERTY_LIST}
DEFAULTS = {spec.name: spec.default for spec in schema_defs.SOUND_PROPERTY_LIST}
POSITIONING = ("OverridePositioning", "PositioningType", "3DSpatialization")
POSITION_TARGETS = {"2D": 0, "3D": 1, "3D_POSITION": 1, "3D_ORIENTATION": 2, "3D_ANY": None}
_LINE_END = re.compile(rb"[ \t]*\r?\n")


def name_matches(name, mode, text):
    if mode == "prefix":
        return name.startswith(text)
    if mode == "suffix":
        return name.endswith(text)
    return text in name


def positioning_needs_fix(override, position, target, check_override):
    return position != target or (check_override and not override)


def _volume_attachments(prop):
    """Only the direct ValueList is the fader. Keep modulation subtrees opaque."""
    seen = set()
    for child in prop[1:]:
        if child.attrib or len(child) == 0 or child.tag in seen:
            return False
        seen.add(child.tag)
        if child.tag == "RTPCList":
            if any(item.tag != "RTPC" or not item.get("ID") for item in child):
                return False
        elif child.tag == "ModifierList":
            if any(item.tag != "ModifierInfo" or len(item) != 1 or item[0].tag != "Modifier"
                   or not item[0].get("ID") for item in child):
                return False
        else:
            return False
    return True


def _value(owner, name, *, shared=False, allow_modulation=True, schema=80):
    lists = owner.findall("PropertyList")
    nodes = owner.findall(f"PropertyList/Property[@Name='{name}']")
    if len(lists) > 1 or len(nodes) > 1:
        raise EvidenceError(f"ambiguous_property: {name}")
    if not nodes:
        return None
    spec = schema_defs.SPECS_BY_NAME.get(name)
    if spec is None:
        raise EvidenceError(f"unsupported_property: {name}")
    prop = nodes[0]
    if prop.get("Type") != spec.xml_type:
        raise EvidenceError(f"unsupported_property_type: {name}")
    if (prop.text or "").strip() or any((child.tail or "").strip() for child in prop):
        raise EvidenceError(f"unsupported_property_content: {name}")
    if not shared and not spec.linked:
        if set(prop.attrib) != {"Name", "Type", "Value"} or len(prop) > 0:
            kind = "positioning" if name in POSITIONING else "inline"
            raise EvidenceError(f"unsupported_{kind}_property: {name}")
        text = prop.get("Value")
    else:
        if any("Platform" in value.attrib for value in prop.iter("Value")):
            raise EvidenceError(f"platform_specific_property: {name}")
        can_mod = allow_modulation and not shared and (spec.allows_rtpc or spec.allows_modifier)
        extras = can_mod and _volume_attachments(prop)
        if (set(prop.attrib) != {"Name", "Type"} or len(prop) == 0 or (len(prop) != 1 and not extras)
                or prop[0].tag != "ValueList"
                or prop[0].attrib or len(prop[0]) != 1 or prop[0][0].tag != "Value"
                or prop[0][0].attrib or len(prop[0][0]) > 0):
            raise EvidenceError(f"unsupported_property_structure: {name}")
        if (prop[0].text or "").strip() or (prop[0][0].tail or "").strip():
            raise EvidenceError(f"unsupported_property_content: {name}")
        text = prop[0][0].text
    try:
        return schema_defs.parse_xml_value(spec, text, schema=schema)
    except ValueError as exc:
        raise EvidenceError(f"unsupported_property_value: {name}") from exc


def _properties(node, shared, names, *, allow_modulation=True, schema=80):
    props = node.find("PropertyList")
    if props is not None and ((props.text or "").strip() or any((p.tail or "").strip() for p in props)):
        raise EvidenceError("unsupported_property_list_text")
    if len(shared) != 1:
        raise EvidenceError("unsupported_sound_defaults")
    for name in names:
        spec = schema_defs.SPECS_BY_NAME.get(name)
        if spec is None:
            raise EvidenceError(f"unsupported_property: {name}")
        shared_val = _value(shared[0], name, shared=True, schema=schema)
        if shared_val is None or not schema_defs.values_equal(spec, shared_val, spec.default):
            raise EvidenceError("unsupported_sound_defaults")
    if node.find("StateInfo") is not None:
        raise EvidenceError("custom_state_settings")
    if "OverridePositioning" in names:
        linked = node.find("ReferenceList/Reference[@Name='Attenuation']")
        related = {"EnablePositioning", "EnablePanner", "DivergenceCenter", "3DPositionSource",
                   "DynamicPositioning", "Spatialization"}
        related.update(set(POSITIONING).difference(names))
        if (node.find("PositioningInfo") is not None or linked is not None
                or any(p.get("Name") in related for p in node.findall("PropertyList/Property"))):
            raise EvidenceError("custom_positioning_settings")
    values = {}
    for name in names:
        direct = _value(node, name, allow_modulation=allow_modulation, schema=schema)
        values[name] = DEFAULTS[name] if direct is None else direct
    return values


def scalar_values(node, shared, names):
    """Resolve saved faders only. Copying their modulation would need a separate plan."""
    props = node.find("PropertyList")
    if props is not None and (props.attrib or any(p.tag != "Property" or not p.get("Name") for p in props)):
        raise EvidenceError("unsupported_property_list")
    if any(name not in SCALARS for name in names):
        raise EvidenceError("unsupported_scalar_property")
    return _properties(node, shared, names, allow_modulation=False)


def property_values(node, shared, names, schema=80, *, allow_modulation=False):
    """Resolve any schema-verified Sound properties from a saved WWU Sound node."""
    props = node.find("PropertyList")
    if props is not None and (props.attrib or any(p.tag != "Property" or not p.get("Name") for p in props)):
        raise EvidenceError("unsupported_property_list")
    resolved = []
    for name in names:
        try:
            spec = schema_defs.resolve_spec(name, schema)
        except ValueError as exc:
            raise EvidenceError(str(exc)) from exc
        resolved.append(spec.name)
    return _properties(node, shared, resolved, allow_modulation=allow_modulation, schema=schema)


def inspect_sound_node(node, shared, schema=80, names=None):
    """Read-only inspection of a Sound node's properties, references, and Comment."""
    schema_int = int(schema)
    if names is None:
        explicit = [p.get("Name") for p in node.findall("PropertyList/Property") if p.get("Name")]
        core = ["Volume", "Pitch", "Lowpass", "Highpass", "MakeUpGain", "Inclusion", "InitialDelay",
                "Priority", "IsStreamingEnabled",
                "IsZeroLatency" if schema_int >= 110 else "IsZeroLantency",
                "OverridePositioning",
                "PositioningType" if schema_int == 80 else "3DSpatialization",
                "IsLoopingEnabled", "UseMaxSoundPerInstance", "MaxSoundPerInstance"]
        candidates = list(dict.fromkeys([*core, *explicit]))
    else:
        candidates = list(names)
    properties = {}
    unparsed = {}
    for raw_name in candidates:
        try:
            spec = schema_defs.resolve_spec(raw_name, schema_int)
        except ValueError:
            unparsed[raw_name] = "unsupported_in_schema"
            continue
        try:
            direct = _value(node, spec.name, allow_modulation=True, schema=schema_int)
            if direct is not None:
                properties[spec.name] = direct
            else:
                shared_default = None
                if shared and len(shared) == 1:
                    shared_default = _value(shared[0], spec.name, shared=True, schema=schema_int)
                properties[spec.name] = spec.default if shared_default is None else shared_default
        except EvidenceError as exc:
            unparsed[spec.name] = str(exc)
    references = {}
    for ref in node.findall("ReferenceList/Reference"):
        rname = ref.get("Name")
        obj_ref = ref.find("ObjectRef")
        if rname and obj_ref is not None:
            references[rname] = {
                "name": obj_ref.get("Name", ""),
                "id": obj_ref.get("ID", ""),
                "work_unit_id": obj_ref.get("WorkUnitID", ""),
            }
    comment_el = node.find("Comment")
    notes = (comment_el.text or "") if comment_el is not None else ""
    return {"properties": properties, "references": references, "notes": notes, "unparsed": unparsed}


def _snapshot(tool_id, project, ids, options, cancelled):
    inputs = {}
    root, nodes = wwu.read_sound_nodes(project, ids, cancelled, inputs=inputs)
    plan = plan_sound_properties(tool_id, project, root, nodes, options)
    return wwu_apply.bind_plan(tool_id + "-wwu-1", [], plan, inputs, ids)


def plan_sound_properties(tool_id, project, root, nodes, options):
    """Evaluate resolved Sound definitions without reloading their project or Work Units."""
    shared = root.findall("SharedValues/SharedPropertyList[@ClassName='Sound']")
    positioning = tool_id == "check_positioning"
    changes, coverage = [], []
    for fact, node in nodes:
        pos = "PositioningType" if fact.schema == "80" else "3DSpatialization"
        if positioning and pos == "PositioningType" and options["expected"] not in ("2D", "3D"):
            raise ValueError("WWU tool_params.expected requires Wwise 2018 or later.")
        names = ("OverridePositioning", pos) if positioning else ("Volume",)
        guid = fact.obj["id"]
        row = {"guid": guid, "name": fact.obj.get("name", ""), "path": fact.obj.get("path", ""),
               "work_unit": fact.work_unit, "properties": {}, "status": "skipped", "reason": fact.reason}
        coverage.append(row)
        if fact.reason or node is None:
            continue
        if positioning and not name_matches(row["name"], options["match_mode"], options["match"]):
            row["status"] = "not_matched"
            continue
        try:
            values = _properties(node, shared, names)
        except EvidenceError as exc:
            row["reason"] = str(exc)
            continue
        row["properties"] = values
        targets = {"Volume": 0.0}
        if positioning:
            expected = POSITION_TARGETS[options["expected"]]
            if expected is None:
                expected = values[pos] or 1
            needs_fix = positioning_needs_fix(values["OverridePositioning"], values[pos],
                                               expected, options["check_override"])
            # The live fixer enables the override whenever it corrects the position type.
            targets = {"OverridePositioning": True, pos: expected} if needs_fix else {}
        updated = {name: target for name, target in targets.items() if target != values[name]}
        row["status"] = "needs_fix" if updated else "correct"
        changes.extend({"guid": guid, "property": name, "scope": "global", "old_value": values[name],
                        "target_value": target} for name, target in updated.items())
    return {"backend": "wwu", "tool": tool_id, "scope": "global", "project_file": str(project),
            "options": options, "changes": changes, "coverage": coverage}


def _node_end(data, node):
    return node.open_end if node.self_closing else data.index(b">", node.close_start) + 1


def _remove(data, node):
    end = _node_end(data, node)
    if b"<!--" in data[node.start:end] or b"<?" in data[node.start:end]:
        raise ValueError("The property contains comments or instructions that must be preserved.")
    start = node.start
    prefix = indentation(data, start)
    line_break = _LINE_END.match(data, end)
    if prefix is not None and line_break:
        start -= len(prefix)
        end = line_break.end()
    return start, end, b""


def _property_lines(name, value):
    spec = schema_defs.SPECS_BY_NAME[name]
    opening = f'<Property Name="{name}" Type="{spec.xml_type}"'.encode("ascii")
    encoded = schema_defs.format_xml_value(spec, value)
    if not spec.linked:
        return [(0, opening + b' Value="' + encoded + b'"/>')]
    return [(0, opening + b">"), (1, b"<ValueList>"), (2, b"<Value>" + encoded + b"</Value>"),
            (1, b"</ValueList>"), (0, b"</Property>")]


def _edit_sound(data, sound, changes, newline, schema=80):
    groups = [n for n in sound.children if n.name == "PropertyList"]
    if len(groups) > 1:
        raise ValueError("Ambiguous Sound PropertyList.")
    group = groups[0] if groups else None
    props = group.children if group else []
    if group and (group.attrs or any(node.name != "Property" for node in props)):
        raise ValueError("Unsupported Sound PropertyList.")
    outer = indentation(data, sound.start) or b""
    inner = next((indentation(data, n.start) for n in sound.children if indentation(data, n.start)), None)
    step = inner[len(outer):] if inner and inner.startswith(outer) else b"\t"
    edits, removed, additions = [], [], {}
    for item in changes:
        name, target = item["property"], item["target_value"]
        spec = schema_defs.SPECS_BY_NAME.get(name)
        if spec is None:
            raise ValueError(f"Unsupported Sound property: {name}")
        existing = [node for node in props if node.attrs.get("Name") == name]
        if len(existing) > 1:
            raise ValueError(f"Ambiguous property: {name}")
        is_default = schema_defs.values_equal(spec, target, spec.default)
        if existing and spec.linked:
            node = existing[0]
            prop = ET.fromstring(data[node.start:_node_end(data, node)])
            wrapper = ET.Element("Sound")
            ET.SubElement(wrapper, "PropertyList").append(prop)
            current = _value(wrapper, name, schema=schema)
            if "old_value" in item and not schema_defs.values_equal(spec, current, item["old_value"]):
                raise ValueError(f"{name} changed before patching.")
            if is_default and len(node.children) == 1:
                removed.append(node)
            else:
                # Preserve any RTPC and modifier subtrees while updating the Value text.
                value = node.children[0].children[0]
                raw = data[value.open_end:value.close_start]
                if b"<" in raw or b"&" in raw or not raw.strip():
                    raise ValueError(f"Unsupported markup inside the {name} value.")
                edits.append((value.open_end, value.close_start, schema_defs.format_xml_value(spec, target)))
        elif is_default:
            if not existing:
                raise ValueError(f"Expected {name} with a non-default value.")
            removed.append(existing[0])
        elif not existing:
            additions[name] = _property_lines(name, target)
        else:
            node = existing[0]
            match = re.search(rb"""\sValue\s*=\s*(["'])([^"']*)\1""", data[node.start:node.open_end])
            if not match or not node.self_closing:
                raise ValueError(f"Unsupported inline attribute: {name}")
            if "old_value" in item:
                old_parsed = schema_defs.parse_xml_value(spec, match.group(2).decode("ascii"), schema=schema)
                if not schema_defs.values_equal(spec, old_parsed, item["old_value"]):
                    raise ValueError(f"{name} changed before patching.")
            edits.append((node.start + match.start(2), node.start + match.end(2),
                          schema_defs.format_xml_value(spec, target)))
    if removed and len(removed) == len(props) and not additions:
        # Retain a PropertyList that owns comments between otherwise removable properties.
        raw = data[group.start:_node_end(data, group)]
        if b"<!--" not in raw and b"<?" not in raw:
            return [_remove(data, group)]
    edits.extend(_remove(data, node) for node in removed)
    if not additions:
        return edits
    if group is None:
        lines = [(0, b"<PropertyList>")]
        lines.extend((depth + 1, text) for name in sorted(additions) for depth, text in additions[name])
        lines.append((0, b"</PropertyList>"))
        before = next((child for child in sound.children if child.name != "Comment"), None)
        edits.append(insertion(data, sound, before, lines, step, newline))
    else:
        inserts = defaultdict(list)
        for name in sorted(additions):
            offset = next((i for i, node in enumerate(props)
                           if node not in removed and node.attrs.get("Name", "") > name), None)
            inserts[offset].extend(additions[name])
        for offset, lines in inserts.items():
            before = props[offset] if offset is not None else None
            edits.append(insertion(data, group, before, lines, step, newline))
    return edits


def patch_work_unit(data, requested):
    root_el = ET.fromstring(data)
    schema = int(root_el.get("SchemaVersion") or 80)
    sounds = locate_sounds(data, requested)
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    edits = []
    for guid, changes in requested.items():
        edits.extend(_edit_sound(data, sounds[guid], changes, newline, schema=schema))
    chunks, last = [], 0
    for start, end, patch in sorted(edits):
        if start < last:
            raise ValueError("Overlapping Sound property edits.")
        chunks.extend((data[last:start], patch))
        last = end
    candidate = b"".join([*chunks, data[last:]])
    verified = set()
    for node in ET.fromstring(candidate).iter("Sound"):
        guid = node.get("ID", "").upper()
        if guid not in requested:
            continue
        if guid in verified:
            raise ValueError(f"Duplicate Sound in candidate: {guid}")
        for change in requested[guid]:
            name = change["property"]
            spec = schema_defs.SPECS_BY_NAME[name]
            value = _value(node, name, schema=schema)
            actual = spec.default if value is None else value
            if not schema_defs.values_equal(spec, actual, change["target_value"]):
                raise ValueError(f"Candidate value differs from plan: {guid} {name}")
        verified.add(guid)
    if verified != set(requested):
        raise ValueError("Missing Sound in candidate.")
    return candidate


def run(tool, tool_id, params, context, options, *, read_snapshot=_snapshot, patch=patch_work_unit):
    behavior = params["behavior"]
    writing = behavior.get("apply_fix", False)
    project = Path(params["tool_params"]["project_file"]).absolute()
    if writing:
        policy = getattr(context, "permission_policy", None)
        if policy is None:
            return ToolResult(False, "WWU writes require confirmed write and filesystem permissions.")
        policy.require_write("Apply the approved Sound properties to the saved project.")
        policy.require_filesystem("The WWU transaction writes files and its recovery journal.")
    try:
        if behavior.get("recover"):
            recovery = wwu_apply.recover(project)
            return ToolResult(True, f"WWU recovery: {recovery['status']} ({recovery['files']} files).",
                              plan={"backend": "wwu", "project_file": str(project), "recovery": recovery})
        ids = [canonical_guid(value) for value in params["target"]["ids"]]

        def snapshot():
            return read_snapshot(tool_id, project.resolve(), ids, options, tool.is_cancelled)

        result = (wwu_apply.apply(project, behavior["plan_id"], snapshot, tool.is_cancelled, patch=patch)
                  if writing else snapshot())
    except TransactionError as exc:
        return ToolResult(False, str(exc), plan=exc.as_plan(project))
    except (ValueError, RuntimeError, OSError) as exc:
        return ToolResult(False, str(exc))
    plan = result.plan
    changes = plan["changes"]
    coverage = {row["guid"]: row for row in plan["coverage"]}
    skipped = [row for row in coverage.values() if row["status"] == "skipped"]
    message = (f"Verified {len(changes)} property changes in {plan['verification']['work_units_written']} work units."
               if writing else f"WWU preview: {len(changes)} property changes.")
    message += f" Skipped Sounds: {len(skipped)}."
    items = [{**change, "name": coverage[change["guid"]]["name"], "status": "verified" if writing else "needs_fix"}
             for change in changes]
    items.extend(skipped)
    columns = ["name", "guid", "property", "old_value", "target_value", "status", "reason"]
    return ToolResult(
        True,
        message,
        items=items,
        headers=["Name", "GUID", "Property", "Old", "Target", "Status", "Reason"],
        row_func=lambda row: [str(row.get(key, "")) for key in columns],
        filename_base=tool_id,
        can_fix=bool(changes) and not writing,
        plan=plan,
    )
