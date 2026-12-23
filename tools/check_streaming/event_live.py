"""Expand an Event selection and retain the Action behind each Sound."""
from ..event_targets import collect_event_actions, is_documented_action_type, resolve_action_targets
from ..live_properties import check_scope
from .planning import EvidenceError, object_key


def _events(tool, selected, expanded):
    events = {}
    for obj in selected:
        if tool.is_cancelled():
            raise InterruptedError("Operation cancelled.")
        if obj.get("type") == "Event":
            events[object_key(obj["id"])] = obj
        elif not expanded and obj.get("type") in {"Folder", "WorkUnit", "PhysicalFolder"}:
            result = tool.safe_call_waapi("ak.wwise.core.object.get", {
                "from": {"id": [obj["id"]]}, "transform": [{"select": ["descendants"]}],
                "options": {"return": ["id", "name", "type", "path"]},
            })
            rows = result.get("return") if isinstance(result, dict) else None
            if not isinstance(rows, list) or any(
                not isinstance(row, dict) or not row.get("id") or not row.get("type") for row in rows
            ):
                raise EvidenceError(f"event_descendants_query_failed: {obj['id']}")
            for row in rows:
                if row["type"] == "Event":
                    events[object_key(row["id"])] = row
        elif not expanded:
            raise EvidenceError(f"Expected an Event or Events folder: {obj.get('id')}")
    if not events:
        raise EvidenceError("No Events found in the selected scope.")
    return list(events.values())


def read_live_event_scope(tool, target, action_filter):
    if target["mode"] == "project":
        target = {"root": r"\Events", **target}
    selected = tool._resolve_target_objects(target)
    selected = check_scope(target, selected)
    events = _events(tool, selected, target["mode"] == "project")
    actions = collect_event_actions(events, tool.safe_call_waapi, tool.is_cancelled)
    if action_filter == "play":
        if any(not is_documented_action_type(action.get("@ActionType")) for action in actions):
            raise EvidenceError("ActionType unavailable. Cannot determine the Play scope.")
        actions = [action for action in actions if action["@ActionType"] in (1, "1", "Play")]
    targets = resolve_action_targets(actions, tool.call_waapi, tool.is_cancelled)
    sounds, by_target, references = {}, {}, []
    for ref in targets:
        if tool.is_cancelled():
            raise InterruptedError("Operation cancelled.")
        key = object_key(ref.target_id)
        if not is_documented_action_type(ref.action.get("@ActionType")):
            ref.status, ref.reason = "unknown", "unknown_action_type"
        if ref.status == "valid" and ref.obj and key not in by_target:
            children, failed = tool._find_sounds([ref.obj], None)
            if failed:
                by_target[key] = None
            else:
                by_target[key] = sorted(object_key(child["id"]) for child in children)
                for child in children:
                    sounds[object_key(child["id"])] = child
        sound_ids = by_target.get(key, []) if ref.status == "valid" else []
        action = ref.action
        references.append({
            "event_id": action["event_id"], "event_name": action["event_name"],
            "action_id": action.get("id", ""), "action_type": action.get("@ActionType"),
            "target_id": ref.target_id, "target_name": ref.target_name,
            "status": ref.status if sound_ids is not None else "unknown",
            "reason": ref.reason if sound_ids is not None else "descendants_query_failed",
            "sound_ids": sound_ids or [],
        })
    if tool.is_cancelled():
        raise InterruptedError("Operation cancelled.")
    return list(sounds.values()), {
        "event_count": len(events), "action_count": len(actions),
        "unique_target_count": len({object_key(ref.target_id) for ref in targets if ref.target_id}),
        "sound_count": len(sounds), "references": references,
    }
