"""Collect Event Actions and check their references without losing unresolved targets."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from watt.core.waapi_compat.client import UNKNOWN_OBJECT_URIS, report_unknown_objects

from .threading import ToolExecutionError
from .wwu_request import canonical_guid


_OBJECT_GET = "ak.wwise.core.object.get"
_BATCH_SIZE = 200
ZERO_GUID = "{00000000-0000-0000-0000-000000000000}"

# The Wwise 2017 Action object reference lists these ActionType values as "All".
_GLOBAL_ACTIONS = {
    3: "StopAll", 6: "UnMuteAll", 8: "PauseAll", 10: "ResumeAll",
    15: "ResetBusVolumeAll", 17: "ResetVoiceVolumeAll", 19: "ResetPitchAll",
    28: "ResetLPFAll", 31: "ResetHPFAll", 33: "ResetBypassEffectAll", 37: "SeekAll",
}


def is_global_action(action_type) -> bool:
    """Only actions explicitly applying to all objects may omit the target."""
    if isinstance(action_type, str):
        if not action_type.isdecimal():
            return action_type.replace(" ", "") in _GLOBAL_ACTIONS.values()
        action_type = int(action_type)
    return type(action_type) is int and action_type in _GLOBAL_ACTIONS


def is_documented_action_type(kind) -> bool:
    """2017 SDK ActionType runs from 1 (Play) through 42 (Reset Playlist)."""
    if isinstance(kind, str):
        if not kind.isdecimal():
            return kind == "Play" or is_global_action(kind)
        kind = int(kind)
    return type(kind) is int and 1 <= kind <= 42


@dataclass
class ActionTarget:
    action: dict
    status: str
    target_id: str = ""
    target_name: str = ""
    obj: dict | None = None
    reason: str = ""


def _id(value) -> str:
    if isinstance(value, dict):
        value = value.get("id")
    return value.strip() if isinstance(value, str) else ""


def _rows(response):
    if isinstance(response, dict) and not response.get("error"):
        return response.get("return")
    return None


def collect_event_actions(
    events: Sequence[dict], call_waapi: Callable, is_cancelled: Callable, *, require_targets: bool = True,
) -> list[dict]:
    """Read direct children in batches, keeping the owning Event on every Action."""
    actions = []
    events_by_id = {_id(event).casefold(): event for event in events}
    if "" in events_by_id:
        raise ToolExecutionError("Could not retrieve Actions for an Event without an ID.", recoverable=True)

    def collect(batch):
        if is_cancelled():
            return
        ids = [_id(event) for event in batch]
        fields = ["id", "name", "type", "path"]

        def children(extra):
            result = call_waapi(_OBJECT_GET, {
                "from": {"id": ids}, "transform": [{"select": ["children"]}],
                "options": {"return": fields + extra},
            })
            return _rows(result)

        # Wwise 2017 rejects the entire request if it includes the bare Target accessor.
        extra = ["@Target", "@ActionType"] if require_targets else []
        if len(batch) > 1:
            extra.append("parent")
        rows = children(extra)
        if require_targets and not isinstance(rows, list) and not is_cancelled():
            rows = children(["@Target"])
        if extra and not isinstance(rows, list) and not is_cancelled():
            rows = children([])
        if is_cancelled():
            return
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or row.get("type") != "Action" or _id(row) in ("", ZERO_GUID)
            for row in rows
        ) or len({_id(row).casefold() for row in rows}) != len(rows):
            raise ToolExecutionError(f"Could not retrieve Action children of Event {ids[0]} from Wwise.",
                                     recoverable=True)

        by_path = {event["path"].casefold(): event for event in batch if event.get("path")}
        by_id = {_id(event).casefold(): event for event in batch}
        owned = []
        for action in rows:
            parent_id = _id(action.get("parent")).casefold()
            parent_path = (action.get("path") or "").rpartition("\\")[0].casefold()
            event = by_id.get(parent_id) if parent_id else by_path.get(parent_path)
            if not event and len(batch) > 1:
                # Older servers may omit both parent and path. Never guess an empty Event.
                for item in batch:
                    collect([item])
                return
            if not event and (parent_id or (parent_path and by_path)):
                raise ToolExecutionError(f"Could not retrieve the expected Action parent for Event {ids[0]}.",
                                         recoverable=True)
            event = event or batch[0]
            owned.append(dict(action, event_id=event["id"], event_name=event.get("name", "")))
        actions.extend(owned)

    unique = list(events_by_id.values())
    for start in range(0, len(unique), _BATCH_SIZE):
        if is_cancelled():
            return []
        collect(unique[start:start + _BATCH_SIZE])
    return actions


def resolve_action_targets(
    actions: Sequence[dict], call_waapi: Callable, is_cancelled: Callable,
) -> list[ActionTarget]:
    """Resolve unique IDs. A failed request never establishes a missing object."""
    targets = []
    ids = {}
    for action in actions:
        field = next((key for key in ("@Target", "@@Target", "Target") if key in action), None)
        ref = action.get(field)
        guid = _id(ref)
        name = ref.get("name", "") if isinstance(ref, dict) else ""
        if guid and isinstance(ref, str):
            try:
                guid = canonical_guid(guid)
            except ValueError:
                name, guid = guid, ""
        if guid.strip("{}").replace("-", "") == "0" * 32:
            guid = ""
        target = ActionTarget(action, "unknown", guid, name)
        if is_global_action(action.get("@ActionType")):
            if guid or name:
                target.reason = "unexpected_global_target"
                target.target_id = ""
            else:
                target.status = "no_target"
                target.reason = "no_explicit_target"
        elif guid:
            ids.setdefault(guid.casefold(), guid)
        else:
            target.reason = "target_id_unavailable"
        targets.append(target)

    resolved = {}

    def lookup(batch):
        if is_cancelled():
            return
        try:
            with report_unknown_objects():
                result = call_waapi(_OBJECT_GET, {
                    "from": {"id": batch}, "options": {"return": ["id", "name", "type", "path"]},
                })
        except Exception as exc:
            if is_cancelled() or str(exc) == "Operation cancelled":
                raise
            uri = getattr(exc, "uri", None) or getattr(exc, "error", None)
            if not isinstance(uri, str) or uri not in UNKNOWN_OBJECT_URIS:
                return
            if len(batch) == 1:
                resolved[batch[0].casefold()] = None
                return
            # Only an explicit unknown-object error warrants splitting a failed
            # request. A lock or a lost connection would otherwise cause 2N-1 calls.
            split = len(batch) // 2
            lookup(batch[:split])
            lookup(batch[split:])
            return

        rows = _rows(result)
        requested = {guid.casefold() for guid in batch}
        if isinstance(rows, list) and all(isinstance(row, dict) and _id(row).casefold() in requested
                                          for row in rows):
            for row in rows:
                resolved[_id(row).casefold()] = row
            if len(batch) == 1 and not rows:
                resolved[batch[0].casefold()] = None
            # A partial batch is insufficient evidence. Confirm the omitted IDs.
            missing = [guid for guid in batch if guid.casefold() not in resolved]
            if not missing:
                return
            if len(missing) < len(batch):
                lookup(missing)
                return

    unique = list(ids.values())
    for start in range(0, len(unique), _BATCH_SIZE):
        if is_cancelled():
            return []
        lookup(unique[start:start + _BATCH_SIZE])
    for target in targets:
        if not target.target_id:
            continue
        key = target.target_id.casefold()
        if key not in resolved:
            target.reason = "target_query_failed"
        elif resolved[key] is None:
            target.status = "dangling"
            target.reason = "target_not_found"
        else:
            target.status = "valid"
            target.obj = resolved[key]
            target.target_name = target.obj.get("name") or target.target_name
    return targets
