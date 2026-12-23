"""Read-only evidence for an online promotion. Never edit the saved Work Units."""
from collections import Counter, defaultdict
from math import isclose, isfinite
from pathlib import Path

from watt.core.waapi_compat import normalize_response_field, normalize_year

from ..unwrap_single_child import offline as writer
from ..wwu_index import _xml
from ..wwu_request import canonical_guid
from . import offline
from .batch import BATCH_SIZE, FIELDS, IncompleteRead, batches, by_id, check_cancelled, object_key, query

PARENTS = {"ActorMixer", "PropertyContainer", "Folder", "WorkUnit"}


def same_value(left, right, *, reference=False):
    if reference:
        return bool(object_key(left)) and object_key(left) == object_key(right)
    if type(left) is bool or type(right) is bool:
        return left is right
    return (type(left) in (float, int) and type(right) in (float, int)
            and isfinite(left) and isfinite(right) and isclose(left, right, rel_tol=1e-7, abs_tol=1e-7))


def direct(row, name, *, reference=False):
    values = [v for key, v in row.items() if normalize_response_field(key) == "@" + name]
    if not reference:
        values = [v.get("value") if isinstance(v, dict) else v for v in values]
    if not values or any(not same_value(v, values[0], reference=reference) for v in values):
        return None
    return values[0]


def children(tool, parents):
    """Check completeness using each parent's own count. Compare identities, never row order."""
    result = defaultdict(dict)
    for group in batches(list(parents.values())):
        ids = [parent["id"] for parent in group]
        metadata = by_id(tool.safe_call_waapi, tool.is_cancelled, ids, FIELDS + ["childrenCount"])
        for parent in group:
            current = metadata[object_key(parent)]
            if (any(current.get(k) != parent[k] for k in ("type", "name", "path"))
                    or type(current.get("childrenCount")) is not int):
                raise IncompleteRead(f"Invalid parent metadata: {parent['id']}")
        for child in query(tool.safe_call_waapi, tool.is_cancelled, {"id": ids}, FIELDS + ["parent"], "children"):
            key, owner = object_key(child), object_key(child.get("parent"))
            if (owner not in metadata or key in result[owner] or not child.get("name")
                    or child.get("path") != metadata[owner]["path"] + "\\" + child["name"]):
                raise IncompleteRead(f"Invalid sibling: {child['id']}")
            result[owner][key] = child
        for owner, parent in metadata.items():
            if parent["childrenCount"] != len(result[owner]):
                raise IncompleteRead(f"Child count changed: {owner}")
    return result


def check_names(tool, items):
    owners = {object_key(item["parent"]): item["parent"] for item in items}
    siblings = children(tool, owners)
    planned = Counter((object_key(i["parent"]), i["new_name"].casefold()) for i in items)
    for item in items:
        container = item["container"]
        parent = object_key(item["parent"])
        original = siblings[parent].get(object_key(container))
        if not original or original.get("type") != container["type"] or original["name"] != container["name"]:
            raise IncompleteRead(f"Container no longer under expected parent: {container['id']}")
        name = item["new_name"].casefold()
        holding = container["name"]
        if holding.casefold() == name:
            holding = "_WATT_" + object_key(container).replace("-", "")
        item["holding_name"] = holding
        if planned[parent, name] != 1 or planned[parent, holding.casefold()] or any(
                key != object_key(container) and child["name"].casefold() in {name, holding.casefold()}
                for key, child in siblings[parent].items()):
            item.update(status="skipped", reason="sibling_name_conflict")


def action_signature(refs):
    return sorted((object_key(r["action_id"]), object_key(r["event_id"]), str(r["action_type"])) for r in refs)


def _saved_values(node, row):
    """Only scalar and external-reference edits can be expressed as WAAPI calls."""
    if node.find("Comment") is not None or node.find("PositioningInfo") is not None:
        raise ValueError("use_wwu_for_comment_or_positioning")
    props, refs = {}, {}
    for prop in node.findall("PropertyList/Property"):
        name = prop.get("Name")
        if prop.find("ModifierList") is not None:
            raise ValueError(f"use_wwu_for_randomizer:{name}")
        value = prop.get("Value", prop.findtext("ValueList/Value"))
        if value in ("True", "False"):
            props[name] = value == "True"
        else:
            props[name] = float(value)
    for ref in node.findall("ReferenceList/Reference"):
        name = ref.get("Name")
        if name not in row["reference_names"]:
            continue
        target = ref.find("ObjectRef")
        if target is None:
            raise ValueError(f"use_wwu_for_custom_reference:{name}")
        refs[name] = canonical_guid(target.get("ID", ""))
    if props.keys() != set(row["property_names"]) or refs.keys() != set(row["reference_names"]):
        raise ValueError("incomplete_saved_properties")
    # 2017 accepts these inactive values and even echoes them before move.
    # Reparenting then resets them to the destination's inherited positioning.
    # Enabling the override to force persistence would change playback.
    positioning = writer.OVERRIDE_GROUPS["OverridePositioning"]
    if (props.get("OverridePositioning") is not True
            and (props.keys() & set(positioning["properties"]) or refs.keys() & set(positioning["references"]))):
        raise ValueError("use_wwu_for_inactive_positioning")
    return props, refs


def _saved_evidence(tool, items, rename, merge):
    """2017 WAAPI cannot expose randomizer XML, owned objects or all incoming references."""
    path = getattr(tool._context, "project_file_path", "")
    if not tool._is_wwise_2017():
        return None
    if not path:
        if getattr(tool._context, "wwise_version", ""):
            raise IncompleteRead("Cannot verify saved 2017 dependencies without the connected project path.")
        return None
    ids = [canonical_guid(i["container"]["id"]) for i in items]
    try:
        snapshot = offline.snapshot(Path(path).resolve(), ids, dict(rename_audio=rename, apply_properties=merge),
                                    tool.is_cancelled)
    except writer.UnwrapError as exc:
        raise IncompleteRead(str(exc)) from exc
    rows = {object_key(row["guid"]): row for row in snapshot.plan["coverage"]}
    nodes = {}
    for file, (raw, _) in snapshot.facts[0].items():
        for node in _xml(raw, file).iter(writer.CONTAINER):
            key = object_key(node.get("ID"))
            if key in rows:
                nodes[key] = node
    for item in items:
        container = item["container"]
        key = object_key(container)
        row = rows[key]
        item["saved_plan_id"] = snapshot.plan["plan_id"]
        if row["status"] != "needs_fix":
            item.update(status="skipped", reason=row["reason"])
        elif (object_key(row["sound_id"]) != object_key(item["child"])
              or object_key(row["parent_id"]) != object_key(item["parent"])
              or row["name"] != container["name"] or row["sound_name"] != item["child"]["name"]
              or action_signature(row["actions"]) != action_signature(item["event_refs"])):
            item.update(status="skipped", reason="live_saved_identity_mismatch")
        else:
            try:
                props, refs = _saved_values(nodes[key], row)
                item["saved_properties"] = props
                item["saved_references"] = refs
            except ValueError as exc:
                item.update(status="skipped", reason=str(exc))
    return snapshot.inputs


def _saved_records(tool, item, container, child):
    records = []
    for kind, fields in [("Property", item["saved_properties"]), ("Reference", item["saved_references"])]:
        for name, expected in fields.items():
            reference = kind == "Reference"
            value = direct(container, name, reference=reference)
            previous = direct(child, name, reference=reference)
            if not same_value(expected, value, reference=reference) or (previous is None and not reference):
                raise ValueError(f"incomplete_or_stale_property:{name}")
            if previous is None:
                raise ValueError(f"unverified_child_reference:{name}")
            if same_value(previous, value, reference=reference):
                continue
            target = expected if reference else value
            records.append(tool._make_merge_record(kind, name, value, previous, target, "apply",
                                                   "Promote saved local value to Sound."))
    return records


def prepare(tool, items, rename, merge):
    # The server need not preserve request order between preview and apply.
    items.sort(key=lambda item: object_key(item["container"]))
    for item in items:
        container = item["container"]
        item["event_refs"].sort(key=lambda r: object_key(r["action_id"]))
        item.update(status="planned", reason="", merge_records=[],
                    new_name=container["name"] if rename else item["child"]["name"])
        if container["type"] != writer.CONTAINER or item["parent"]["type"] not in PARENTS:
            item.update(status="skipped", reason="unsupported_hierarchy")
        elif any(type(ref["action_type"]) is not int or ref["action_type"] not in (1, 2)
                 for ref in item["event_refs"]):
            item.update(status="skipped", reason="unsupported_action_type")
    candidates = [item for item in items if item["status"] == "planned"]
    if not candidates:
        return None
    saved = _saved_evidence(tool, candidates, rename, merge)
    candidates = [item for item in candidates if item["status"] == "planned"]
    check_names(tool, candidates)
    supported, child_supported = None, None
    if candidates and (normalize_year(getattr(tool._context, "wwise_version", None)) or 0) >= 2021:
        # These builds reject the entire query for even one unknown accessor.
        # Only RandomSequenceContainer -> Sound is eligible. Discover both
        # schemas once per plan, then retain container-only fields (loop etc.).
        first = candidates[0]
        supported = set()
        for role in ("container", "child"):
            obj = first[role]
            props, refs = tool._get_property_reference_names(obj["id"], "")
            if not props or "Volume" not in props or refs is None:
                raise IncompleteRead(f"Cannot establish supported fields for {obj['type']}.")
            supported.update(props | refs)
            if role == "child":
                child_supported = props, refs
    for group in batches(candidates, BATCH_SIZE // 2):
        check_cancelled(tool.is_cancelled)
        ids = [item[role]["id"] for item in group for role in ("container", "child")]
        names = ["Volume", "PlayMechanismLoop"]
        if saved is not None:
            for item in group:
                names.extend(item["saved_properties"])
                names.extend(item["saved_references"])
        else:
            names.extend(n for n in tool.COPYABLE_PROPERTIES + tool.COPYABLE_REFERENCES
                         if supported is None or n in supported)
        fields = ["id", *("@" + key for key in dict.fromkeys(names) if tool._can_use_waapi_accessor(key))]
        raw = by_id(tool.safe_call_waapi, tool.is_cancelled, ids, fields)
        for item in group:
            check_cancelled(tool.is_cancelled)
            source, target = (raw[object_key(item[role])] for role in ("container", "child"))
            if not all(type(direct(row, "Volume")) in (int, float) for row in (source, target)):
                raise IncompleteRead("Missing local Volume for container or Sound.")
            if item["status"] != "planned":
                continue
            loop = direct(source, "PlayMechanismLoop")
            if loop is not False:
                item.update(status="skipped", reason="looping_or_unknown_playback")
                continue
            item["source_fields"] = source
            item["child_fields"] = target
            item["accessors"] = fields[1:]
            try:
                if saved is not None:
                    records = _saved_records(tool, item, source, target)
                else:
                    values = {}
                    for row in (source, target):
                        fields_read = {}
                        for key, value in row.items():
                            if not key.startswith("@") or key.startswith("@@"):
                                continue
                            field = normalize_response_field(key)[1:]
                            if field in fields_read and fields_read[field] != value:
                                raise ValueError(f"conflicting_property:{field}")
                            fields_read[field] = value
                        values[object_key(row)] = fields_read
                    # Two equal nonzero additive fields are still a conflict.
                    # Keeping just one would change the resulting level or pitch.
                    for field in writer.ADDITIVE:
                        if direct(target, field) not in (None, 0) and direct(source, field) not in (None, 0):
                            raise ValueError(f"conflicting_additive_property:{field}")
                    records = tool._build_smart_merge_plan(item["container"], item["child"], field_values=values,
                                                           child_supported=child_supported)
                if any(r["decision"] == "conflict" for r in records):
                    raise ValueError("property_conflict")
                if not merge and any(r["decision"] == "apply" for r in records):
                    raise ValueError("property_migration_required")
                item["merge_records"] = records
                item["expected_fields"] = {"Volume": direct(target, "Volume"),
                                           **item.get("saved_properties", {}), **item.get("saved_references", {})}
                item["expected_fields"].update({r["field_name"]: r["target_raw"] for r in records
                                                if r["decision"] == "apply"})
            except ValueError as exc:
                item.update(status="skipped", reason=str(exc))
    return saved
