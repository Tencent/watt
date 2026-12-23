"""Read-only Wwise Sound review shared by the suite, Bus and concurrency tools."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .check_streaming import wwu
from .check_streaming.planning import EvidenceError
from .utils import ToolResult
from .wwu_index import ACTOR, MIXER, WorkUnitIndex, open_index
from .wwu_profiles import actor_type
from .wwu_request import canonical_guid


@dataclass
class ReviewBatch:
    index: WorkUnitIndex
    ids: list
    rows: list
    inputs: dict
    chains: dict
    errors: dict
    defaults: dict = field(default_factory=dict)


def _collect_chains(index, rows, matches, ancestors):
    """Join nested Work Units through verified owner links, never by object name."""
    units = index.units[ACTOR]
    links = index.links[ACTOR]
    owners = set()
    for fact, node in rows:
        if index.cancelled():
            raise InterruptedError("Operation cancelled.")
        if node is None:
            continue
        uid = matches[fact.obj["id"]][0][0]
        # resolve_nodes already verified the whole link path and ruled out cycles.
        while units[uid].mode == "Nested":
            uid, _, owner = links[uid][0]
            owners.add(owner)
    found = index.matches(ACTOR, owners, ancestors=ancestors) if owners else {}
    chains, errors = {}, {}
    for fact, node in rows:
        if node is None:
            continue
        guid = fact.obj["id"]
        uid = matches[guid][0][0]
        chain = [node, *ancestors[node]]
        while units[uid].mode == "Nested":
            uid, _, owner = links[uid][0]
            if len(found[owner]) != 1 or found[owner][0][0] != uid:
                errors[guid] = "ambiguous_work_unit_owner"
                break
            parent = found[owner][0][2]
            chain.extend([parent, *ancestors[parent]])
        active = [n for n in chain if n.tag not in ("WorkUnit", "Folder")]
        if len({n.get("ID") for n in active}) != len(active) or any(
            n.tag not in (actor_type(index.schema), "RandomSequenceContainer", "SwitchContainer", "BlendContainer")
            or not n.get("ID")
            for n in active[1:]
        ):
            errors[guid] = "unsupported_audio_ancestor"
        chains[guid] = active
    return chains, errors


@contextmanager
def open_review(project_file, ids, cancelled, *, hierarchy=True):
    """One index refresh and one Sound lookup for every enabled rule."""
    path = Path(project_file).resolve()
    targets = sorted({canonical_guid(value) for value in ids})
    with open_index(path, [ACTOR], cancelled) as index:
        inputs, ancestors = {}, {}
        matches = index.matches(ACTOR, targets, ancestors=ancestors if hierarchy else None)
        rows = wwu.resolve_nodes(path, targets, cancelled, "Sound", index.units[ACTOR], index.links[ACTOR],
                                 matches, {path: index.project_hash, **index.digests()}, inputs, index.schema)
        chains, errors = _collect_chains(index, rows, matches, ancestors) if hierarchy else ({}, {})
        yield ReviewBatch(index, targets, rows, inputs, chains, errors)


def _property(node, name, *, shared=False):
    """Read only the two scalar encodings supported by the saved-project checks, rejecting per-platform values."""
    props = node.findall(f"PropertyList/Property[@Name='{name}']")
    if len(node.findall("PropertyList")) > 1 or len(props) > 1:
        raise EvidenceError(f"ambiguous_property: {name}")
    if not props:
        return None
    prop = props[0]
    if prop.get("Type") != ("int16" if name == "MaxSoundPerInstance" else "bool"):
        raise EvidenceError(f"unsupported_property_type: {name}")
    if (prop.text or "").strip() or any((child.tail or "").strip() for child in prop):
        raise EvidenceError(f"unsupported_property_content: {name}")
    if not shared and name == "OverrideOutput" and set(prop.attrib) == {"Name", "Type", "Value"} and len(prop) == 0:
        value = prop.get("Value")
    elif (set(prop.attrib) == {"Name", "Type"} and len(prop) == 1 and prop[0].tag == "ValueList"
          and not prop[0].attrib and len(prop[0]) == 1 and prop[0][0].tag == "Value"
          and not prop[0][0].attrib and len(prop[0][0]) == 0):
        value = prop[0][0].text
    else:
        raise EvidenceError(f"unsupported_or_platform_specific_property: {name}")
    if name == "MaxSoundPerInstance":
        if value and value.isdecimal() and len(value) <= 5 and 0 < int(value) <= 32767:
            return int(value)
    elif value in ("True", "False"):
        return value == "True"
    raise EvidenceError(f"unsupported_property_value: {name}")


def _setting(batch, node, name):
    value = _property(node, name)
    if value is None:
        key = node.tag, name
        if key not in batch.defaults:
            defaults = batch.index.project.findall(f"SharedValues/SharedPropertyList[@ClassName='{node.tag}']")
            batch.defaults[key] = _property(defaults[0], name, shared=True) if len(defaults) == 1 else None
        value = batch.defaults[key]
    if value is None:
        raise EvidenceError(f"unknown_default: {node.tag}.{name}")
    return value


def _bus_ref(batch, chain, direct_only):
    override = _setting(batch, chain[0], "OverrideOutput")
    if direct_only and not override:
        return None, False
    # An unselected local bus can still be serialized. Follow the nearest
    # active override, falling back only to the topmost audio object's route.
    owner = chain[0]
    if not override:
        for owner in chain[1:]:
            if owner is chain[-1] or _setting(batch, owner, "OverrideOutput"):
                break
    refs = owner.findall("ReferenceList/Reference[@Name='OutputBus']")
    if (len(owner.findall("ReferenceList")) != 1 or len(refs) != 1 or len(refs[0]) != 1
            or set(refs[0].attrib) != {"Name"} or refs[0][0].tag != "ObjectRef"
            or "Platform" in refs[0][0].attrib or len(refs[0][0]) > 0):
        raise EvidenceError("missing_or_ambiguous_output_bus")
    ref = refs[0][0]
    try:
        guid = canonical_guid(ref.get("ID", ""))
    except ValueError as exc:
        raise EvidenceError("invalid_output_bus_id") from exc
    return (guid, ref.get("WorkUnitID", "").upper(), owner.get("ID")), override


def _resolve_busses(batch, bus_ids):
    index = batch.index
    if not bus_ids:
        return {}
    if MIXER not in index.declared:
        return {}
    index.refresh(MIXER)
    matches = index.matches(MIXER, bus_ids)
    digests = index.digests()
    busses = {}
    for guid, hits in matches.items():
        if len(hits) != 1:
            continue
        uid, _, bus = hits[0]
        if bus.tag not in ("Bus", "AuxBus") or not bus.get("Name"):
            continue
        dependencies = set()
        try:
            wwu.resolve_unit(uid, index.path.parent, index.units[MIXER], index.links[MIXER], set(), dependencies)
        except EvidenceError:
            continue
        batch.inputs.update({str(p): digests[p] for p in dependencies})
        busses[guid] = (uid, {"id": guid, "name": bus.get("Name")})
    return busses


def _limits(tool, batch, chain):
    objects, properties = [], {}
    for node in chain:
        guid = node.get("ID")
        flag = _setting(batch, node, "UseMaxSoundPerInstance")
        props = {"@UseMaxSoundPerInstance": flag}
        if flag:
            props["@MaxSoundPerInstance"] = _setting(batch, node, "MaxSoundPerInstance")
        properties[guid] = props
        objects.append({"id": guid, "type": node.tag, "name": node.get("Name", "")})
    return tool._describe_ancestors(objects, properties)


def hierarchy_report(tool, batch, *, direct_only=False):
    """Produce the same issue items as the live tool, plus explicit coverage gaps."""
    bus = tool.tool_id == "check_bus"
    coverage, issues, routes = [], [], []
    for fact, _ in batch.rows:
        if tool.is_cancelled():
            raise InterruptedError("Operation cancelled.")
        obj = fact.obj
        guid = obj["id"]
        row = {"guid": guid, "path": obj.get("path", ""), "name": obj["name"], "work_unit": fact.work_unit,
               "status": "skipped", "reason": fact.reason or batch.errors.get(guid, "")}
        coverage.append(row)
        if row["reason"]:
            continue
        try:
            chain = batch.chains[guid]
            if bus:
                ref, override = _bus_ref(batch, chain, direct_only)
                row["override"] = override
                if ref is None:
                    row["status"] = "inherited_skipped"
                else:
                    routes.append((row, obj, ref))
            else:
                ancestors = _limits(tool, batch, chain)
                row["ancestors"] = ancestors
                row["status"] = "correct" if any(a["limit_info"] for a in ancestors) else "issue"
                if row["status"] == "issue":
                    issues.append((obj, ancestors))
        except EvidenceError as exc:
            row["reason"] = str(exc)

    if bus:
        busses = _resolve_busses(batch, {ref[0] for _, _, ref in routes})
        for row, obj, (bus_id, work_unit, owner) in routes:
            row.update(bus_id=bus_id, route_owner=owner)
            resolved = busses.get(bus_id)
            if not resolved or work_unit and resolved[0] != work_unit:
                row["reason"] = "unresolved_output_bus"
                continue
            value = resolved[1]
            row.update(bus_name=value["name"], status="issue" if tool._is_master_audio_bus(value) else "correct")
            if row["status"] == "issue":
                issues.append({"obj": obj, "path": obj["path"], "bus": value,
                               "bus_name": value["name"], "override": row["override"]})
    else:
        issues = tool._build_report_items(issues)

    counts = Counter(row["status"] for row in coverage)
    unverified = [row for row in coverage if row["status"] == "skipped"]
    summary = dict(targets=len(coverage), correct=counts["correct"], issues=len(issues),
                   inherited_skipped=counts["inherited_skipped"], skipped=len(unverified), unverified=len(unverified))
    plan = {"backend": "wwu", "read_only": True, "tool": tool.tool_id, "project_file": str(batch.index.path),
            "summary": summary, "coverage": coverage, "unverified": unverified, "changes": []}
    message = f"WWU {tool.tool_id}: {len(issues)} issues, {len(unverified)} unverified."
    if bus:
        return tool._report(message, issues, success=not unverified, plan=plan)
    result = tool._empty_result(message, success=not unverified)
    result.items, result.plan = issues, plan
    return result


def review_hierarchy(tool, project_file, ids, *, direct_only=False):
    try:
        with open_review(project_file, ids, tool.is_cancelled) as batch:
            return hierarchy_report(tool, batch, direct_only=direct_only)
    except (OSError, ValueError, RuntimeError) as exc:
        return ToolResult(False, str(exc), can_fix=False, plan={"backend": "wwu", "read_only": True})
