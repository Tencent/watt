# -*- coding: utf-8 -*-
"""
声音引擎管理器
封装 Wwise Sound Engine 相关的 WAAPI API

主要功能：
- 游戏对象注册/注销
- 位置设置与更新
- 事件播放
- RTPC控制
- Switch/State设置
- 持久连接管理（支持高频位置更新）
"""

from typing import Callable, Optional, Dict, List, Tuple, Any
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from itertools import count
import threading
import math

from watt.core.signals import Signal
from watt.core.timers import RepeatingTimer

try:
    from waapi import WaapiClient
except ImportError:
    WaapiClient = None


@dataclass
class GameObject:
    """游戏对象数据类"""
    name: str
    id: int = 0
    event: str = ""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    orientation: float = 270.0  # 朝向角度（度），默认向下
    is_playing: bool = False
    wwise_object_id: str = ""
    wwise_object_type: str = ""
    wwise_object_path: str = ""
    transport_id: Optional[int] = None
    transport_ref: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'id': self.id,
            'event': self.event,
            'x': self.x,
            'y': self.y,
            'z': self.z,
            'orientation': self.orientation,
            'is_playing': self.is_playing,
            'wwise_object_id': self.wwise_object_id,
            'wwise_object_type': self.wwise_object_type,
            'wwise_object_path': self.wwise_object_path,
            'transport_id': self.transport_id,
        }


@dataclass
class PathPoint:
    """路径点数据类"""
    x: float
    y: float
    z: float = 0.0
    duration: float = 1.0  # 从上一点到此点的持续时间（秒）

    def to_tuple(self) -> Tuple[float, float, float]:
        return (self.x, self.y, self.z)


class SoundEngineManager:
    """
    声音引擎管理器

    负责 Wwise Sound Engine 的游戏对象管理、位置控制、事件播放等操作。
    支持持久连接模式，适合高频位置更新场景（如路径动画）。

    Signals:
        object_registered: 游戏对象注册成功 (name, id)
        object_unregistered: 游戏对象注销成功 (name)
        position_updated: 位置更新成功 (name, x, y, z)
        event_posted: 事件播放成功 (name, event_name)
        sound_stopped: 声音停止 (name)
        error_occurred: 发生错误 (error_message)
        listener_ready: Listener已准备就绪
        persistent_connected: 持久连接已建立
        persistent_disconnected: 持久连接已断开
    """

    # 信号定义
    object_registered = Signal(str, int)     # name, id
    object_unregistered = Signal(str)        # name
    position_updated = Signal(str, float, float, float)  # name, x, y, z
    event_posted = Signal(str, str)          # name, event_name
    sound_stopped = Signal(str)              # name
    error_occurred = Signal(str)             # error_message
    listener_ready = Signal()                # Listener准备就绪
    persistent_connected = Signal()          # 持久连接建立
    persistent_disconnected = Signal()       # 持久连接断开
    request_connection = Signal()            # Request global connection manager to connect

    # 默认配置
    DEFAULT_OBJECT_ID_START = 100
    # Returning to an editor can overlap the previous session's remote cleanup.
    _ids = count(DEFAULT_OBJECT_ID_START)

    def __init__(self, client: Optional[WaapiClient] = None):
        super().__init__()
        self._connection_manager = None
        self._persistent_client = client
        self._game_objects: Dict[str, GameObject] = {}
        self._pending: set[str] = set()
        self._clearing = False

        # 路径动画
        self._animation_timer: Optional[RepeatingTimer] = None
        self._animation_path: List[Tuple[GameObject, List[PathPoint]]] = []
        self._animation_progress: float = 0.0
        self._animation_loop: bool = False
        self._animation_is_running: bool = False
        self._animation_gen: int = 0
        self._objects_lock = threading.Condition()

    @property
    def has_client(self) -> bool:
        return self._persistent_client is not None

    def set_connection_manager(self, manager) -> None:
        self._connection_manager = manager

    def get_persistent_client(self) -> Optional[WaapiClient]:
        """Only reuse a live global connection. The engine never owns a client."""
        with self._objects_lock:
            manager = self._connection_manager
            if self._persistent_client is None and manager and manager.is_connected:
                self._persistent_client = manager.client
            return self._persistent_client

    def release_persistent_connection(self) -> None:
        self.set_external_client(None)

    def set_external_client(self, client: Optional[WaapiClient]) -> None:
        """Object IDs, transports, and the listener all belong to one client."""
        with self._objects_lock:
            if client is not None and client is self._persistent_client:
                return
            self._reset_session(client)
        if client is None:
            self.persistent_disconnected.emit()
        else:
            self.persistent_connected.emit()

    def _reset_session(self, client):
        self.stop_path_animation()
        self._persistent_client = client
        # In-flight SDK calls retain the old registry and name reservations.
        self._game_objects = {}
        self._pending = set()
        self._objects_lock.notify_all()

    def _session(self, client=None):
        """Capture a matched client and object registry before any blocking SDK call."""
        with self._objects_lock:
            if self._clearing:
                return None, {}
            current = self.get_persistent_client()
            if client is not None and current is not None and client is not current:
                return None, {}
            return client or current, self._game_objects

    # ============ Listener 管理 ============

    def _extract_selected_objects_result(self, result: Any) -> List[Dict]:
        """Extract selected objects from both modern and legacy WAAPI result shapes."""
        if not result or not isinstance(result, dict):
            return []

        objects = result.get('objects')
        if objects is None:
            kwargs = result.get('kwargs')
            if isinstance(kwargs, dict):
                objects = kwargs.get('objects')

        return objects if isinstance(objects, list) else []

    def ensure_listener(self, client: Optional[WaapiClient] = None) -> bool:
        """Register one default listener for this preview session."""
        return self._ensure_listener(*self._session(client))

    def _ensure_listener(self, client, objects):
        if not client:
            return False
        return "Listener" in objects or self._register(
            client, objects, GameObject("Listener", orientation=0.0), ensure=True,
        )

    # ============ 游戏对象管理 ============

    def register_game_object(
        self,
        name: str,
        event: str = "",
        position: Tuple[float, float, float] = (0.0, 0.0, 0.0),
        orientation: float = 270.0,
        client: Optional[WaapiClient] = None,
        wwise_object_id: str = "",
        wwise_object_type: str = "",
        wwise_object_path: str = ""
    ) -> bool:
        """
        注册游戏对象

        Args:
            name: 游戏对象名称
            event: 关联的事件名称
            position: 初始位置 (x, y, z)
            orientation: 初始朝向（度）
            client: WAAPI 客户端
            wwise_object_id: Wwise 导入对象 GUID，用于 Transport 直接试听
            wwise_object_type: Wwise 导入对象类型
            wwise_object_path: Wwise 导入对象路径

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        if not self._ensure_listener(use_client, objects):
            return False
        obj = GameObject(
            name=name, event=event, x=position[0], y=position[1], z=position[2],
            orientation=orientation, wwise_object_id=str(wwise_object_id or ""),
            wwise_object_type=str(wwise_object_type or ""), wwise_object_path=str(wwise_object_path or ""),
        )
        return self._register(use_client, objects, obj)

    @contextmanager
    def _reserve_name(self, objects, name, *, wait=False):
        """Keep object and Transport ownership changes together across SDK calls."""
        with self._objects_lock:
            pending = self._pending
            if wait:
                self._objects_lock.wait_for(lambda: name not in pending)
            reserved = objects is self._game_objects and name not in pending
            if reserved:
                pending.add(name)
        try:
            yield reserved
        finally:
            if reserved:
                with self._objects_lock:
                    pending.remove(name)
                    self._objects_lock.notify_all()

    def _accepting(self, objects):
        return objects is self._game_objects and not self._clearing

    def _register(self, client, objects, obj, *, ensure=False):
        """Publish only a fully configured object."""
        name = obj.name
        with self._reserve_name(objects, name) as reserved:
            if ensure and not reserved:
                # Concurrent state requests share one registration. A detach wakes
                # waiters immediately, even if the old WAAPI call is still pending.
                with self._objects_lock:
                    self._objects_lock.wait_for(
                        lambda: not self._accepting(objects) or name not in self._pending, timeout=5.0,
                    )
                    return self._accepting(objects) and name in objects
            if not reserved or not self._accepting(objects):
                return False
            if name in objects:
                return ensure
            listener = objects.get("Listener")
            if name != "Listener" and listener is None:
                return False
            obj.id = next(self._ids)
            rollback = False
            try:
                client.call("ak.soundengine.registerGameObj", {
                    "gameObject": obj.id, "name": "Default_Listener" if name == "Listener" else name,
                })
                rollback = True
                if not self._accepting(objects):
                    return False
                if name == "Listener":
                    client.call("ak.soundengine.setDefaultListeners", {"listeners": [obj.id]})
                else:
                    client.call("ak.soundengine.setListeners", {"emitter": obj.id, "listeners": [listener.id]})
                    self._send_position(client, obj.id, obj.x, obj.y, obj.z, obj.orientation)
                with self._objects_lock:
                    if not self._accepting(objects):
                        return False
                    objects[name] = obj
                    rollback = False
            except Exception as exc:
                self.error_occurred.emit(f"注册游戏对象失败: {exc}")
                return False
            finally:
                if rollback and not self._accepting(objects):
                    # Clear and verified close both wait for this reservation.
                    # Never roll back directly on a potentially reused HTTP port.
                    objects[name] = obj
                elif rollback:
                    try:
                        client.call("ak.soundengine.unregisterGameObj", {"gameObject": obj.id})
                    except Exception as exc:
                        self.error_occurred.emit(f"Failed to roll back preview object {obj.id}: {exc}")
        if name == "Listener":
            self.listener_ready.emit()
        else:
            self.position_updated.emit(name, obj.x, obj.y, obj.z)
            self.object_registered.emit(name, obj.id)
        return True

    def unregister_game_object(
        self,
        name: str,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        注销游戏对象

        Args:
            name: 游戏对象名称
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        return bool(use_client) and self._unregister(use_client, objects, name)

    def _unregister(self, use_client, objects, name):
        with self._reserve_name(objects, name) as reserved:
            if not reserved:
                return False
            game_obj = objects.get(name)
            if game_obj is None:
                self.error_occurred.emit(f"游戏对象 '{name}' 不存在")
                return False

            try:
                self._stop_object(use_client, game_obj)
                if objects is not self._game_objects:
                    return False
                use_client.call("ak.soundengine.unregisterGameObj", {"gameObject": game_obj.id})
            except Exception as exc:
                self.error_occurred.emit(f"注销游戏对象失败: {exc}")
                return False
            with self._objects_lock:
                # An acknowledged removal also belongs to the old registry after a switch.
                del objects[name]
                if objects is not self._game_objects:
                    return False
                if self._animation_path:
                    self._animation_path = [(obj, path) for obj, path in self._animation_path if obj is not game_obj]
                    if not self._animation_path:
                        self.stop_path_animation()
        self.sound_stopped.emit(name)
        self.object_unregistered.emit(name)
        return True

    def unregister_all_objects(self, client: Optional[WaapiClient] = None) -> bool:
        """Stop accepting new work while clearing. Detach can still take over at any time."""
        with self._objects_lock:
            use_client, objects = self._session(client)
            if not use_client:
                return False
            self._clearing = True
            self.stop_path_animation()
            pending = self._pending
            self._objects_lock.wait_for(lambda: not pending)
            names = list(reversed(objects))  # The listener goes last.
        try:
            return all(self._unregister(use_client, objects, name) for name in names)
        finally:
            self._clearing = False

    def get_game_object(self, name: str) -> Optional[GameObject]:
        """获取游戏对象"""
        return self._game_objects.get(name)

    def get_all_game_objects(self) -> Dict[str, GameObject]:
        """获取所有游戏对象"""
        return self._game_objects.copy()

    # ============ 位置管理 ============

    def set_position(
        self,
        name: str,
        x: float,
        y: float,
        z: float,
        orientation: float = 270.0,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        设置游戏对象位置和朝向

        Listener is fixed at origin (like WAAPITools) — any attempt to
        move it is silently ignored.

        Args:
            name: 游戏对象名称
            x, y, z: 3D坐标
            orientation: 朝向角度（度），0度=向右，90度=向上，180度=向左，270度=向下
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        # Listener is immovable — always stays at origin
        if name == "Listener":
            return True

        use_client, objects = self._session(client)
        game_obj = objects.get(name)
        if game_obj is None:
            self.error_occurred.emit(f"游戏对象 '{name}' 不存在")
            return False
        if not use_client:
            return False

        return self._move_object(use_client, game_obj, x, y, z, orientation)

    def _move_object(self, client, game_obj, x, y, z, orientation=270.0):
        """A queued frame belongs to the original object, even if its name is reused."""
        name = game_obj.name
        if self._game_objects.get(name) is not game_obj:
            return False
        try:
            self._send_position(client, game_obj.id, x, y, z, orientation)
        except Exception as e:
            self.error_occurred.emit(f"设置位置失败: {str(e)}")
            return False
        with self._objects_lock:
            if self._game_objects.get(name) is not game_obj:
                return False
            game_obj.x, game_obj.y, game_obj.z = x, y, z
            game_obj.orientation = orientation
        self.position_updated.emit(name, x, y, z)
        return True

    @staticmethod
    def _send_position(client, obj_id, x, y, z, orientation):
        rad = math.radians(orientation)
        client.call("ak.soundengine.setPosition", {
            "gameObject": obj_id,
            "position": {
                "position": {"x": round(x, 2), "y": round(y, 2), "z": round(z, 2)},
                "orientationFront": {"x": round(math.cos(rad), 2), "y": round(math.sin(rad), 2), "z": 0.0},
                "orientationTop": {"x": 0.0, "y": 0.0, "z": 1.0},
            },
        })

    # ============ 事件播放 ============

    def post_event(
        self,
        event_name: str,
        game_object_name: str = None,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        播放事件

        Args:
            event_name: 事件名称
            game_object_name: 游戏对象名称，为 None 则使用全局
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        event_name = (event_name or "").strip()
        if not event_name:
            target_name = game_object_name or "Global"
            self.error_occurred.emit(f"游戏对象 '{target_name}' 未绑定可播放的 Event")
            return False

        use_client, objects = self._session(client)
        if not use_client:
            return False

        try:
            if game_object_name is None and not self._ensure_listener(use_client, objects):
                return False
            game_obj = objects.get("Listener" if game_object_name is None else game_object_name)
            if game_obj is None:
                return False
            result = use_client.call("ak.soundengine.postEvent", {
                "event": event_name,
                "gameObject": game_obj.id
            })
            if self._game_objects.get(game_obj.name) is not game_obj:
                return False
            # A successful post returns a positive playing ID. Zero means failure.
            playing_id = result.get("return") if isinstance(result, dict) else None
            if not isinstance(playing_id, int) or playing_id <= 0:
                self.error_occurred.emit(f"播放事件失败: {event_name}")
                return False
            if game_object_name is not None:
                game_obj.is_playing = True
                game_obj.event = event_name

            self.event_posted.emit(game_object_name or "Global", event_name)
            return True

        except Exception as e:
            self.error_occurred.emit(f"播放事件失败: {str(e)}")
            return False

    def _extract_transport_id(self, result: Any) -> Optional[int]:
        """Extract a Wwise Transport id from different WAAPI return shapes."""
        if result is None:
            return None

        if isinstance(result, int):
            return result

        if isinstance(result, str):
            try:
                return int(result)
            except ValueError:
                return None

        if isinstance(result, dict):
            for key in ('transportId', 'id'):
                value = result.get(key)
                extracted = self._extract_transport_id(value)
                if extracted is not None:
                    return extracted

            transport = result.get('transport')
            extracted = self._extract_transport_id(transport)
            if extracted is not None:
                return extracted

            for key in ('objects', 'return'):
                extracted = self._extract_transport_id(result.get(key))
                if extracted is not None:
                    return extracted

        if isinstance(result, (list, tuple)):
            for item in result:
                extracted = self._extract_transport_id(item)
                if extracted is not None:
                    return extracted

        return None

    def _extract_transport_ref(self, result: Any, transport_id: int) -> Any:
        """Return the Transport reference shape preferred by the current WAAPI result."""
        if isinstance(result, dict):
            transport = result.get('transport')
            if isinstance(transport, dict):
                return transport
            if 'id' in result and 'transportId' not in result:
                return {"id": transport_id}

        return transport_id

    def _execute_transport_action(
        self,
        client: WaapiClient,
        transport_ref: Any,
        action: str
    ) -> None:
        """Execute a Wwise Transport action with version-compatible argument shapes."""
        try:
            client.call("ak.wwise.core.transport.executeAction", {
                "transport": transport_ref,
                "action": action
            })
            return
        except Exception as first_error:
            error_text = str(first_error)
            if "invalid_arguments" not in error_text and "Invalid arguments" not in error_text:
                raise

            if isinstance(transport_ref, dict):
                fallback_ref = self._extract_transport_id(transport_ref)
                if fallback_ref is None:
                    raise first_error
            else:
                fallback_ref = {"id": transport_ref}

            client.call("ak.wwise.core.transport.executeAction", {
                "transport": fallback_ref,
                "action": action
            })

    def play_wwise_object(
        self,
        game_object_name: str,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        Directly audition an imported Wwise object through Wwise Transport.

        This is intended for Actor-Mixer hierarchy objects. It avoids choosing
        one arbitrary Event when the same object is referenced by multiple Events.

        Args:
            game_object_name: 本地游戏对象名称
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        if not use_client:
            return False
        with self._reserve_name(objects, game_object_name) as reserved:
            if not reserved:
                return False
            obj = objects.get(game_object_name)
            if obj is None:
                self.error_occurred.emit(f"游戏对象 '{game_object_name}' 不存在")
                return False
            object_id = (obj.wwise_object_id or "").strip()
            if not object_id:
                self.error_occurred.emit(f"游戏对象 '{game_object_name}' 没有可直接试听的 Wwise 对象引用")
                return False
            try:
                self._release_transport(use_client, obj)
                result = use_client.call("ak.wwise.core.transport.create", {"object": object_id})
                transport_id = self._extract_transport_id(result)
                if transport_id is None:
                    raise RuntimeError(f"Wwise Transport did not return a transport id: {result!r}")
                # Even a late create belongs to the original object. Retirement waits
                # for this reservation and releases the handle on the verified client.
                obj.transport_id = transport_id
                obj.transport_ref = self._extract_transport_ref(result, transport_id)
                if not self._accepting(objects):
                    return False
                try:
                    self._execute_transport_action(use_client, obj.transport_ref, "play")
                except Exception:
                    if self._accepting(objects):
                        self._release_transport(use_client, obj)
                    raise
                if not self._accepting(objects):
                    return False
                obj.is_playing = True
            except Exception as exc:
                self.error_occurred.emit(f"直接试听 Wwise 对象失败: {exc}")
                return False
        self.event_posted.emit(game_object_name, obj.wwise_object_type or "Wwise Object")
        return True

    def stop_sound(
        self,
        game_object_name: str = None,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        停止声音

        Args:
            game_object_name: 游戏对象名称，为 None 则停止所有声音
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        if not use_client:
            return False
        if game_object_name:
            obj = objects.get(game_object_name)
            if obj is None:
                self.error_occurred.emit(f"游戏对象 '{game_object_name}' 不存在")
                return False
            targets = [obj]
        else:
            targets = list(objects.values())

        ok = True
        for obj in targets:
            with self._reserve_name(objects, obj.name, wait=True) as reserved:
                if not reserved or objects.get(obj.name) is not obj:
                    ok = False
                    continue
                try:
                    self._stop_object(use_client, obj)
                except Exception as exc:
                    self.error_occurred.emit(f"停止声音失败: {exc}")
                    ok = False
        if ok:
            self.sound_stopped.emit(game_object_name or "All")
        return ok

    def _release_transport(self, client, obj):
        if obj.transport_id is None:
            return
        try:
            self._execute_transport_action(client, obj.transport_ref, "stop")
        except Exception as exc:
            # A failed or already stopped audition still owns a Transport.
            self.error_occurred.emit(f"Failed to stop transport {obj.transport_id}: {exc}")
        client.call("ak.wwise.core.transport.destroy", {"transport": obj.transport_id})
        obj.transport_id = obj.transport_ref = None
        obj.is_playing = False

    def _stop_object(self, client, obj):
        self._release_transport(client, obj)
        client.call("ak.soundengine.stopAll", {"gameObject": obj.id})
        obj.is_playing = False

    def stop_all_sounds(self, client: Optional[WaapiClient] = None) -> bool:
        """停止所有声音"""
        return self.stop_sound(None, client)

    # ============ RTPC 控制 ============

    def set_rtpc(
        self,
        rtpc_name: str,
        value: float,
        game_object_name: str = None,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        设置 RTPC 值

        Args:
            rtpc_name: RTPC 名称
            value: RTPC 值
            game_object_name: 游戏对象名称，为 None 则设置全局
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        if not use_client:
            return False

        try:
            kwargs = {
                "rtpc": rtpc_name,
                "value": float(value)
            }

            game_obj = objects.get(game_object_name)
            if game_object_name is not None and game_obj is None:
                return False
            if game_obj:
                kwargs["gameObject"] = game_obj.id

            use_client.call("ak.soundengine.setRTPCValue", kwargs)
            return True

        except Exception as e:
            self.error_occurred.emit(f"设置 RTPC 失败: {str(e)}")
            return False

    def reset_rtpc(
        self,
        rtpc_name: str,
        game_object_name: str = None,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        重置 RTPC 到默认值

        Args:
            rtpc_name: RTPC 名称
            game_object_name: 游戏对象名称
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        if not use_client:
            return False

        try:
            kwargs = {"rtpc": rtpc_name}

            game_obj = objects.get(game_object_name)
            if game_object_name is not None and game_obj is None:
                return False
            if game_obj:
                kwargs["gameObject"] = game_obj.id

            use_client.call("ak.soundengine.resetRTPCValue", kwargs)
            return True

        except Exception as e:
            self.error_occurred.emit(f"重置 RTPC 失败: {str(e)}")
            return False

    # ============ Switch 控制 ============

    def set_switch(
        self,
        switch_group: str,
        switch_state: str,
        game_object_name: str,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        设置 Switch 状态

        Args:
            switch_group: Switch 组名称
            switch_state: Switch 状态名称
            game_object_name: 游戏对象名称
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client, objects = self._session(client)
        game_obj = objects.get(game_object_name)
        if game_obj is None:
            self.error_occurred.emit(f"游戏对象 '{game_object_name}' 不存在")
            return False

        if not use_client:
            return False

        try:
            use_client.call("ak.soundengine.setSwitch", {
                "switchGroup": switch_group,
                "switchState": switch_state,
                "gameObject": game_obj.id
            })
            return objects is self._game_objects

        except Exception as e:
            self.error_occurred.emit(f"设置 Switch 失败: {str(e)}")
            return False

    # ============ State 控制 ============

    def set_state(
        self,
        state_group: str,
        state: str,
        client: Optional[WaapiClient] = None
    ) -> bool:
        """
        设置全局 State

        Args:
            state_group: State 组名称
            state: State 名称
            client: WAAPI 客户端

        Returns:
            bool: 是否成功
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return False

        try:
            use_client.call("ak.soundengine.setState", {
                "stateGroup": state_group,
                "state": state
            })
            return True

        except Exception as e:
            self.error_occurred.emit(f"设置 State 失败: {str(e)}")
            return False

    # ============ 路径动画 ============

    def start_path_animation(
        self,
        objects_and_paths: List[Tuple[str, List[PathPoint]]],
        total_duration: float,
        loop: bool = False,
        fps: int = 30
    ) -> bool:
        """
        启动路径动画

        Args:
            objects_and_paths: 游戏对象名称和路径点列表 [(name, path), ...]
            total_duration: 总持续时间（秒）
            loop: 是否循环
            fps: 更新帧率

        Returns:
            bool: 是否成功
        """
        if fps <= 0 or total_duration <= 0:
            self.error_occurred.emit("动画帧率和时长必须大于零")
            return False
        if not objects_and_paths:
            self.error_occurred.emit("路径动画至少需要一个游戏对象")
            return False

        objects = self.get_all_game_objects()
        for name, path in objects_and_paths:
            if name not in objects:
                self.error_occurred.emit(f"游戏对象 '{name}' 不存在")
                return False
            if len(path) < 2:
                self.error_occurred.emit("路径至少需要2个点")
                return False

        with self._objects_lock:
            if self._clearing or any(
                self._game_objects.get(name) is not objects[name] for name, _ in objects_and_paths
            ):
                return False
            self.stop_path_animation()
            tick_gen = self._animation_gen
            self._animation_path = [(objects[name], points) for name, points in objects_and_paths]
            self._animation_loop = loop
            self._animation_is_running = True
            self._animation_timer = RepeatingTimer(
                max(1, int(1000 / fps)), lambda: self._on_animation_tick(total_duration, tick_gen)
            )
            self._animation_timer.start()
        return True

    def _on_animation_tick(self, total_duration: float, tick_gen: int = 0) -> None:
        """动画定时器回调"""
        with self._objects_lock:
            if tick_gen != self._animation_gen or not self._animation_is_running:
                return
            self._animation_progress += self._animation_timer.interval() / (total_duration * 1000)
            if self._animation_progress >= 1.0:
                if not self._animation_loop:
                    self.stop_path_animation()
                    return
                self._animation_progress = 0.0
            path = self._animation_path
            progress = self._animation_progress
            client = self.get_persistent_client()
        for obj, points in path:
            position = self._interpolate_path(points, progress)
            if position and obj.name != "Listener":
                self._move_object(client, obj, *position)

    def _interpolate_path(
        self,
        path: List[PathPoint],
        progress: float
    ) -> Optional[Tuple[float, float, float]]:
        """
        根据进度计算路径上的位置

        Args:
            path: 路径点列表
            progress: 进度 (0.0 - 1.0)

        Returns:
            (x, y, z) 插值位置
        """
        if not path or len(path) < 2:
            return None

        # 计算总长度
        total_length = 0.0
        segments = []
        for i in range(len(path) - 1):
            dx = path[i + 1].x - path[i].x
            dy = path[i + 1].y - path[i].y
            dz = path[i + 1].z - path[i].z
            length = math.sqrt(dx * dx + dy * dy + dz * dz)
            segments.append(length)
            total_length += length

        if total_length == 0:
            return (path[0].x, path[0].y, path[0].z)

        # 根据进度找到对应线段
        target_length = progress * total_length
        current_length = 0.0

        for i, seg_length in enumerate(segments):
            if current_length + seg_length >= target_length:
                # 在这个线段内
                if seg_length == 0:
                    return (path[i].x, path[i].y, path[i].z)

                t = (target_length - current_length) / seg_length
                x = path[i].x + t * (path[i + 1].x - path[i].x)
                y = path[i].y + t * (path[i + 1].y - path[i].y)
                z = path[i].z + t * (path[i + 1].z - path[i].z)
                return (x, y, z)

            current_length += seg_length

        # 返回最后一个点
        return (path[-1].x, path[-1].y, path[-1].z)

    def stop_path_animation(self) -> None:
        """停止路径动画"""
        with self._objects_lock:
            self._animation_is_running = False
            self._animation_gen += 1
            timer = self._animation_timer
            self._animation_timer = None
            self._animation_path = []
            self._animation_progress = 0.0
        if timer:
            timer.stop()

    def is_animation_running(self) -> bool:
        """检查动画是否正在运行"""
        return self._animation_is_running

    # ============ Wwise 项目查询 ============

    def get_selected_objects(
        self,
        return_options: List[str] = None,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        获取 Wwise 中当前选中的对象

        Args:
            return_options: 返回字段列表，默认 ['id', 'name', 'type', 'path']
            client: WAAPI 客户端

        Returns:
            List[Dict]: 选中对象列表
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            if return_options is None:
                return_options = ['id', 'name', 'type', 'path']

            result = use_client.call("ak.wwise.ui.getSelectedObjects", {
                "options": {
                    "return": return_options
                }
            }, {})

            return self._extract_selected_objects_result(result)

        except Exception as e:
            self.error_occurred.emit(f"获取选中对象失败: {str(e)}")
            return []

    def get_all_switch_groups(
        self,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        获取所有 Switch Groups 及其下的 Switch

        Args:
            client: WAAPI 客户端

        Returns:
            List[Dict]: Switch Group 列表，每个包含 name, id, path, switches
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            # Query all SwitchGroups using from+ofType (WAQL not supported in Wwise 2017)
            result = use_client.call("ak.wwise.core.object.get", {
                "from": {"ofType": ["SwitchGroup"]},
                "options": {
                    "return": ['id', 'name', 'path']
                }
            })

            if not result or 'return' not in result:
                return []

            switch_groups = []
            for group in result['return']:
                group_info = {
                    'id': group.get('id'),
                    'name': group.get('name'),
                    'path': group.get('path'),
                    'switches': []
                }

                # Get all Switches under this group
                switches_result = use_client.call("ak.wwise.core.object.get", {
                    "from": {"id": [group['id']]},
                    "transform": [{"select": ['children']}],
                    "options": {
                        "return": ['id', 'name', 'path']
                    }
                })

                if switches_result and 'return' in switches_result:
                    for sw in switches_result['return']:
                        if sw.get('name'):  # 排除空名
                            group_info['switches'].append({
                                'id': sw.get('id'),
                                'name': sw.get('name'),
                                'path': sw.get('path')
                            })

                switch_groups.append(group_info)

            return switch_groups

        except Exception as e:
            self.error_occurred.emit(f"获取 Switch Groups 失败: {str(e)}")
            return []

    def get_all_rtpcs(
        self,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        获取所有 RTPC (Game Parameters) 及其范围

        Args:
            client: WAAPI 客户端

        Returns:
            List[Dict]: RTPC 列表，每个包含 name, id, path, min, max, default_value
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            # Query all GameParameters using from+ofType
            result = use_client.call("ak.wwise.core.object.get", {
                "from": {"ofType": ["GameParameter"]},
                "options": {
                    "return": ['id', 'name', 'path', '@Min', '@Max', '@DefaultValue']
                }
            })

            if not result or 'return' not in result:
                return []

            rtpcs = []
            for rtpc in result['return']:
                rtpcs.append({
                    'id': rtpc.get('id'),
                    'name': rtpc.get('name'),
                    'path': rtpc.get('path'),
                    'min': rtpc.get('@Min', 0.0),
                    'max': rtpc.get('@Max', 100.0),
                    'default_value': rtpc.get('@DefaultValue', 0.0)
                })

            return rtpcs

        except Exception as e:
            self.error_occurred.emit(f"获取 RTPCs 失败: {str(e)}")
            return []

    def get_all_state_groups(
        self,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        获取所有 State Groups 及其下的 State

        Args:
            client: WAAPI 客户端

        Returns:
            List[Dict]: State Group 列表，每个包含 name, id, path, states
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            # Query all StateGroups using from+ofType
            result = use_client.call("ak.wwise.core.object.get", {
                "from": {"ofType": ["StateGroup"]},
                "options": {
                    "return": ['id', 'name', 'path']
                }
            })

            if not result or 'return' not in result:
                return []

            state_groups = []
            for group in result['return']:
                group_info = {
                    'id': group.get('id'),
                    'name': group.get('name'),
                    'path': group.get('path'),
                    'states': []
                }

                # Get all States under this group
                states_result = use_client.call("ak.wwise.core.object.get", {
                    "from": {"id": [group['id']]},
                    "transform": [{"select": ['children']}],
                    "options": {
                        "return": ['id', 'name', 'path']
                    }
                })

                if states_result and 'return' in states_result:
                    for state in states_result['return']:
                        if state.get('name'):
                            group_info['states'].append({
                                'id': state.get('id'),
                                'name': state.get('name'),
                                'path': state.get('path')
                            })

                state_groups.append(group_info)

            return state_groups

        except Exception as e:
            self.error_occurred.emit(f"获取 State Groups 失败: {str(e)}")
            return []

    def get_all_events(
        self,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        获取所有 Event

        Args:
            client: WAAPI 客户端

        Returns:
            List[Dict]: Event 列表，每个包含 name, id, path
        """
        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            # Query all Events using from+ofType
            result = use_client.call("ak.wwise.core.object.get", {
                "from": {"ofType": ["Event"]},
                "options": {
                    "return": ['id', 'name', 'path']
                }
            })

            if not result or 'return' not in result:
                return []

            events = []
            for event in result['return']:
                if event.get('name'):
                    events.append({
                        'id': event.get('id'),
                        'name': event.get('name'),
                        'path': event.get('path')
                    })

            return events

        except Exception as e:
            self.error_occurred.emit(f"获取 Events 失败: {str(e)}")
            return []

    def find_events_for_object(
        self,
        object_id: str,
        client: Optional[WaapiClient] = None
    ) -> List[Dict]:
        """
        查找与指定对象关联的 Event

        Uses a two-pass approach with only 2 WAAPI calls total:
        1. Get all Events
        2. Get all Actions (children of Events) with @Target in one call
        Then match locally.

        Args:
            object_id: Wwise 对象 ID
            client: WAAPI 客户端

        Returns:
            List[Dict]: Event 列表
        """
        object_id = str(object_id or "").strip()
        if not object_id:
            return []

        use_client = client or self.get_persistent_client()
        if not use_client:
            return []

        try:
            # Step 1: Get all Events with their IDs
            events_result = use_client.call("ak.wwise.core.object.get", {
                "from": {"ofType": ["Event"]},
                "options": {
                    "return": ['id', 'name', 'path']
                }
            })

            if not events_result or 'return' not in events_result:
                return []

            events = events_result["return"]
            event_ids = [event["id"] for event in events]
            if not event_ids:
                return []

            # Step 2: Get all Actions (children of all Events) with @Target
            # in a single WAAPI call using from+id with all event IDs
            actions_result = use_client.call("ak.wwise.core.object.get", {
                "from": {"id": event_ids},
                "transform": [{"select": ["children"]}],
                "options": {
                    "return": ['id', 'path', '@Target', '@@Target', 'Target']
                }
            })

            if not actions_result or 'return' not in actions_result:
                return []

            # An Action belongs to its direct parent, even when Event names share a prefix.
            parents = set()
            for action in actions_result["return"]:
                target = action.get("@Target") or action.get("@@Target") or action.get("Target")
                target_id = target.get("id") if isinstance(target, dict) else target
                if str(target_id or "").strip() == object_id:
                    parents.add((action.get("path") or "").rpartition("\\")[0])

            return [
                {"id": event["id"], "name": event["name"], "path": event["path"]}
                for event in events if event.get("path") and event["path"] in parents
            ]
        except Exception as e:
            self.error_occurred.emit(f"查找关联 Event 失败: {str(e)}")
            return []

    # ============ 清理 ============

    def detach(self) -> Callable[[WaapiClient], None]:
        """Stop local work immediately and defer SDK calls until the owner checks identity."""
        with self._objects_lock:
            release = partial(self._release_objects, self._game_objects, self._pending)
            self._reset_session(None)
            return release

    def cleanup(self) -> None:
        """Release this engine's objects, leaving the shared client open."""
        with self._objects_lock:
            client = self._persistent_client
            release = self.detach()
        release(client)
        self.persistent_disconnected.emit()

    def _release_objects(self, objects, pending, client):
        """Drain the captured registry, never the next editor's live object list."""
        with self._objects_lock:
            # Let SDK replies finish publishing or rolling back before disconnect.
            self._objects_lock.wait_for(lambda: not pending)
            retired = list(objects.values())
            objects.clear()
        for obj in reversed(retired):
            try:
                self._stop_object(client, obj)
            except Exception as exc:
                self.error_occurred.emit(f"Failed to stop preview object {obj.id}: {exc}")
            try:
                client.call("ak.soundengine.unregisterGameObj", {"gameObject": obj.id})
            except Exception as exc:
                self.error_occurred.emit(f"注销游戏对象失败: {exc}")
