"""Guard each destructive WAAPI transition. A void RPC alone is never proof of an edit."""
from .batch import FIELDS, IncompleteRead, by_id, check_cancelled, object_key, query
from .live import children, direct, same_value


def _check_actions(tool, item, target):
    refs = item["event_refs"]
    if not refs:
        return
    rows = by_id(tool.safe_call_waapi, tool.is_cancelled, [ref["action_id"] for ref in refs],
                 ["id", "type", "parent", "@ActionType", "@Target"])
    for ref in refs:
        row = rows[object_key(ref["action_id"])]
        if (row.get("type") != "Action" or object_key(row.get("parent")) != object_key(ref["event_id"])
                or type(row.get("@ActionType")) is not int or row["@ActionType"] != ref["action_type"]
                or object_key(row.get("@Target")) != object_key(target)):
            raise IncompleteRead(f"Unexpected Action or Target: {ref['action_id']}")


def _check_object(row, original, parent, name):
    if (row.get("type") != original["type"] or object_key(row.get("parent")) != object_key(parent)
            or row.get("name") != name or row.get("path") != parent["path"] + "\\" + name):
        raise IncompleteRead(f"Unexpected parent, name or path: {original['id']}")


def _check_state(tool, item, *, prepared=False, moved=False, deleted=False):
    container, sound, parent = (item[key] for key in ("container", "child", "parent"))
    ids = [sound["id"]] if deleted else [container["id"], sound["id"]]
    fields = FIELDS + ["parent", "childrenCount", *item["accessors"]]
    rows = by_id(tool.safe_call_waapi, tool.is_cancelled, ids, fields)
    if not deleted:
        current = rows[object_key(container)]
        _check_object(current, container, parent, item["holding_name"] if prepared or moved else container["name"])
        if type(current.get("childrenCount")) is not int or current["childrenCount"] != (0 if moved else 1):
            raise IncompleteRead(f"Unexpected child count: {container['id']}")
        if current.get("@PlayMechanismLoop") is not False:
            raise IncompleteRead(f"Loop state changed: {container['id']}")
        if any(current.get(k) != v for k, v in item["source_fields"].items() if k.startswith("@")):
            raise IncompleteRead(f"Container properties changed: {container['id']}")
    actual = rows[object_key(sound)]
    _check_object(actual, sound, parent if moved else current, item["new_name"] if prepared or moved else sound["name"])
    if not prepared and not moved:
        if any(actual.get(k) != v for k, v in item["child_fields"].items() if k.startswith("@")):
            raise IncompleteRead(f"Sound properties changed: {sound['id']}")
        return
    for name, expected in item["expected_fields"].items():
        reference = name in tool.COPYABLE_REFERENCES
        value = direct(actual, name, reference=reference)
        if not same_value(expected, value, reference=reference):
            raise IncompleteRead(f"Sound readback mismatch: {sound['id']} {name}: {value!r} != {expected!r}")


def _check_interrupted_field(tool, item, step):
    """Record the last field's actual effect without resuming a destructive promotion."""
    guid = step["object"]
    reference = step["method"] == "setReference"
    name = step["reference" if reference else "property"]
    step.update(status="unverified", actual_value=None)
    try:
        rows = by_id(tool.safe_call_waapi, tool.is_cancelled, [guid], ["id", "@" + name])
        value = direct(rows[object_key(guid)], name, reference=reference)
    except Exception as exc:
        step["reason"] = f"readback_failed: {exc}"
        return
    if value is None:
        step["reason"] = "missing_or_ambiguous_value"
        return
    step["actual_value"] = value
    if same_value(step["value"], value, reference=reference):
        step.update(status="verified", verified_at="interrupted_field_readback")
        item["writes"] += 1
    else:
        step.update(status="failed", reason="readback_mismatch")


def _write(tool, item, method, args, delay):
    check_cancelled(tool.is_cancelled)
    item["stage"] = method
    step = dict(method=method, status="unconfirmed", **args)
    item["steps"].append(step)
    try:
        reply = tool.call_waapi("ak.wwise.core.object." + method, args, delay=delay)
        if (not isinstance(reply, dict) or "error" in reply
                or ("id" in reply and object_key(reply) != object_key(args["object"]))):
            raise IncompleteRead(f"{method} not acknowledged for {args['object']}: {reply!r}")
    except Exception as exc:
        step["write_error"] = f"{type(exc).__name__}: {exc}"
        if method in {"setProperty", "setReference"}:
            _check_interrupted_field(tool, item, step)
        raise
    step["status"] = "acknowledged"
    item["writes"] += 1


def _confirmed(item):
    for step in item["steps"]:
        if step["status"] == "acknowledged":
            step.update(status="verified", verified_at=item["stage"])


def promote(tool, item, delay):
    """Keep the old container until both the promoted Sound and all Actions are confirmed."""
    container, sound, parent = (item[key] for key in ("container", "child", "parent"))
    item.update(stage="preflight", writes=0, steps=[])
    _check_state(tool, item)
    _check_actions(tool, item, container)
    for record in item["merge_records"]:
        if record["decision"] != "apply":
            continue
        kind, name = record["field_type"], record["field_name"]
        _write(tool, item, "set" + kind, {
            "object": sound["id"], kind.lower(): name, "value": record["target_raw"],
        }, delay)
    # The original and promoted object cannot own the same sibling name.
    # Use a deterministic reserved name and reject Wwise's automatic suffixes.
    if item["holding_name"] != container["name"]:
        _write(tool, item, "setName", {"object": container["id"], "value": item["holding_name"]}, delay)
    if item["new_name"] != sound["name"]:
        _write(tool, item, "setName", {"object": sound["id"], "value": item["new_name"]}, delay)
    if item["writes"]:
        item["stage"] = "verify_properties_and_names"
        _check_state(tool, item, prepared=True)
        _confirmed(item)
    _write(tool, item, "move", {
        "object": sound["id"], "parent": parent["id"], "onNameConflict": "fail",
    }, delay)
    item["stage"] = "verify_move"
    _check_state(tool, item, moved=True)
    _confirmed(item)
    _check_actions(tool, item, container)
    for ref in item["event_refs"]:
        _write(tool, item, "setReference", {
            "object": ref["action_id"], "reference": "Target", "value": sound["id"],
        }, delay)

    item["stage"] = "verify_before_delete"
    _check_actions(tool, item, sound)
    _confirmed(item)
    if item["event_refs"]:
        _check_state(tool, item, moved=True)
    if query(tool.safe_call_waapi, tool.is_cancelled, {"id": [container["id"]]}, ["id"], "children"):
        raise IncompleteRead(f"Container still has children: {container['id']}")
    _write(tool, item, "delete", {"object": container["id"]}, delay)

    item["stage"] = "verify_delete"
    # 2017 can reject object.get for a deleted GUID. A complete parent inventory
    # distinguishes an absent container from a transport failure or partial read.
    key = object_key(parent)
    siblings = children(tool, {key: parent})[key]
    if object_key(container) in siblings or object_key(sound) not in siblings:
        raise IncompleteRead(f"Unconfirmed removal: {container['id']}")
    _check_state(tool, item, moved=True, deleted=True)
    _check_actions(tool, item, sound)
    _confirmed(item)
    item.update(status="verified", stage="verified")
