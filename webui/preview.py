"""Position preview commands bound to one Authoring connection."""
from __future__ import annotations

import random
import time
from typing import Any, Callable, Optional


class PreviewSession:
    """Own the engine, registrations and animation for exactly one borrowed client."""

    _IMPORT_TYPES = {
        "Sound",
        "ActorMixer",
        "RandomSequenceContainer",
        "SequenceContainer",
        "BlendContainer",
        "SwitchContainer",
        "Event",
    }

    def __init__(self, client, connection_id: int, push_event: Callable[[str, dict], None]):
        from watt.core.wapi.sound_engine import SoundEngineManager

        self.connection_id = connection_id
        self._engine = SoundEngineManager(client.scoped(lambda: self.active))
        self._push_event = push_event
        self._pos_push_ts: dict[str, float] = {}
        self._engine.error_occurred.connect(self._on_error)
        self._engine.position_updated.connect(self._on_position)

    @property
    def active(self) -> bool:
        return self._engine.has_client

    def detach(self) -> Callable[[Any], None]:
        return self._engine.detach()

    def _on_error(self, message: str) -> None:
        text = str(message or "").strip()
        if not self.active or not text:
            return
        waiting = "正在连接" in text or "请稍候" in text or "please wait" in text.lower()
        if waiting:
            return
        self._push_event("toast", {"type": "error", "title": "", "content": text})

    def _on_position(self, name: str, x: float, y: float, z: float) -> None:
        now = time.monotonic()
        if not self.active or now - self._pos_push_ts.get(name, 0.0) < 0.05:
            return
        self._pos_push_ts[name] = now
        self._push_event("pos-preview-pos", {
            "connection_id": self.connection_id, "name": name, "x": x, "y": y, "z": z,
        })

    @staticmethod
    def _object_payload(obj) -> dict[str, Any]:
        return {
            "name": obj.name,
            "event": obj.event or "",
            "x": obj.x,
            "y": obj.y,
            "z": obj.z,
            "orientation": obj.orientation,
            "is_playing": bool(obj.is_playing),
            "is_listener": obj.name == "Listener",
            "wwise_object_id": obj.wwise_object_id or "",
            "wwise_object_type": obj.wwise_object_type or "",
            "wwise_object_path": obj.wwise_object_path or "",
        }

    def _payload(self, **extra) -> dict[str, Any]:
        return {
            "ok": True,
            "connected": self.active,
            "objects": [self._object_payload(obj) for obj in self._engine.get_all_game_objects().values()],
            "animation_running": self._engine.is_animation_running(),
            **extra,
        }

    def state(self) -> dict[str, Any]:
        return self._payload(ok=self._engine.ensure_listener())

    @staticmethod
    def _initial_position(z):
        try:
            height = float(z)
        except (TypeError, ValueError):
            height = 0.0
        return random.uniform(-30, 30), random.uniform(-30, 30), height

    def import_selected(self, z: float = 0.0) -> dict[str, Any]:
        """Import selected Actor-Mixer hierarchy objects / Events from Wwise."""
        selected = self._engine.get_selected_objects()
        if not selected:
            return self._payload(imported=0, message="msg_no_selection")

        importable = [
            obj for obj in selected
            if obj.get("type") in self._IMPORT_TYPES and obj.get("name")
        ]
        if not importable:
            return self._payload(imported=0, message="msg_select_events_only")

        existing = set(self._engine.get_all_game_objects())
        imported = 0
        for obj in importable:
            name = str(obj.get("name") or "")
            if not name or name in existing:
                continue
            obj_type = str(obj.get("type") or "")
            event = name if obj_type == "Event" else ""
            if not self._engine.register_game_object(
                name,
                event=event,
                position=self._initial_position(z),
                wwise_object_id=str(obj.get("id") or ""),
                wwise_object_type=obj_type,
                wwise_object_path=str(obj.get("path") or ""),
            ):
                return self._payload(ok=False, imported=imported)
            imported += 1
            existing.add(name)

        message = "msg_objects_imported" if imported else "msg_no_valid_objects"
        return self._payload(imported=imported, message=message)

    def add_object(self, event: str = "", z: float = 0.0) -> dict[str, Any]:
        """Create a local game object (optionally bound to an Event)."""
        existing = self._engine.get_all_game_objects()
        index = len(existing) + 1
        name = f"Sound_{index}"
        while name in existing:
            index += 1
            name = f"Sound_{index}"

        position = self._initial_position(z)
        if not self._engine.register_game_object(name, event=str(event or ""), position=position):
            return {"ok": False, "error": f"failed to create {name}"}
        return self._payload(created=name)

    def update_object(
        self,
        old_name: str,
        name: str,
        event: str = "",
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
    ) -> dict[str, Any]:
        """Rename / re-bind Event / reposition an existing game object."""
        old_name = str(old_name or "")
        name = str(name or "").strip()
        event = str(event or "")
        obj = self._engine.get_game_object(old_name)
        if obj is None:
            return {"ok": False, "error": "msg_object_not_found"}
        if not name:
            return {"ok": False, "error": "msg_object_name_empty"}

        try:
            position = (float(x), float(y), float(z))
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid position"}

        if name != old_name:
            if self._engine.get_game_object(name) is not None:
                return {"ok": False, "error": "msg_object_exists"}
            if not self._engine.unregister_game_object(old_name) or not self._engine.register_game_object(
                name,
                event=event,
                position=position,
                wwise_object_id=obj.wwise_object_id,
                wwise_object_type=obj.wwise_object_type,
                wwise_object_path=obj.wwise_object_path,
            ):
                return {"ok": False, "error": "msg_object_not_found"}
            return self._payload(renamed=name)

        ok = self._engine.set_position(old_name, *position)
        if ok:
            obj.event = event
        return self._payload(ok=ok)

    def remove(self, name: str) -> dict[str, Any]:
        return self._payload(ok=self._engine.unregister_game_object(str(name or "")))

    def cleanup(self) -> dict[str, Any]:
        if not self._engine.unregister_all_objects():
            return self._payload(ok=False)
        self._pos_push_ts.clear()
        return self.state()

    def set_position(self, name: str, x: float, y: float, z: float = 0.0) -> dict[str, Any]:
        try:
            ok = bool(self._engine.set_position(str(name), float(x), float(y), float(z)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid position"}
        return {"ok": ok}

    def play(self, name: str) -> dict[str, Any]:
        """Toggle playback of one object (Event post or Transport audition)."""
        name = str(name or "")
        obj = self._engine.get_game_object(name)
        if obj is None:
            return {"ok": False, "error": "msg_object_not_found"}
        if obj.is_playing:
            return self.stop(name)
        if not obj.event and not obj.wwise_object_id:
            return {"ok": False, "error": "msg_no_event_bound"}
        return self._payload(ok=self._play_object(obj))

    def _play_object(self, obj) -> bool:
        if obj.event:
            return self._engine.post_event(obj.event, obj.name)
        return self._engine.play_wwise_object(obj.name)

    def play_all(self) -> dict[str, Any]:
        """Post/play every imported object once."""
        objects = self._engine.get_all_game_objects().values()
        ok = all(self._play_object(obj) for obj in objects if obj.event or obj.wwise_object_id)
        return self._payload(ok=ok)

    def stop(self, name: Optional[str] = None) -> dict[str, Any]:
        return self._payload(ok=self._engine.stop_sound(name or None))

    def stop_all(self) -> dict[str, Any]:
        """Stop path animation and every playing sound."""
        self._engine.stop_path_animation()
        return self._payload(ok=self._engine.stop_all_sounds())

    def events(self) -> dict[str, Any]:
        return {"ok": True, "events": self._engine.get_all_events()}

    def rtpcs(self) -> dict[str, Any]:
        return {"ok": True, "rtpcs": self._engine.get_all_rtpcs()}

    def switch_groups(self) -> dict[str, Any]:
        return {"ok": True, "groups": self._engine.get_all_switch_groups()}

    def set_rtpc(self, name: str, value: float, target: str = "") -> dict[str, Any]:
        target = str(target or "")
        try:
            ok = bool(self._engine.set_rtpc(str(name), float(value), target or None))
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid value"}
        return {"ok": ok}

    def set_switch(self, group: str, state: str, target: str = "") -> dict[str, Any]:
        """Set a Switch on one object, or on every object when target is empty."""
        names = (
            [str(target)] if target else [name for name in self._engine.get_all_game_objects() if name != "Listener"]
        )
        ok = all(self._engine.set_switch(str(group), str(state), name) for name in names)
        return {"ok": ok}

    def start_path(
        self,
        name: str,
        points: list,
        duration: float = 5.0,
        loop: bool = False,
    ) -> dict[str, Any]:
        from watt.core.wapi.sound_engine import PathPoint

        name = str(name or "")
        if self._engine.get_game_object(name) is None:
            return {"ok": False, "error": "msg_object_not_found"}
        path = []
        for point in points:
            try:
                path.append(
                    PathPoint(x=float(point[0]), y=float(point[1]), z=float(point[2] if len(point) > 2 else 0.0))
                )
            except (TypeError, ValueError, IndexError):
                continue
        if len(path) < 2:
            return {"ok": False, "error": "msg_need_two_points"}
        try:
            duration_value = max(0.1, float(duration))
        except (TypeError, ValueError):
            duration_value = 5.0
        ok = bool(self._engine.start_path_animation([(name, path)], duration_value, bool(loop)))
        return self._payload(ok=ok)

    def stop_path(self) -> dict[str, Any]:
        self._engine.stop_path_animation()
        return self._payload()
