# -*- coding: utf-8 -*-
"""
WAAPI 连接管理器
负责 Wwise Authoring API 的连接、断开和状态管理
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, Callable, Tuple
from urllib.parse import urlsplit

from waapi import WaapiClient, CannotConnectToWaapiException

from watt.core.signals import Signal
from watt.core.waapi_compat import (
    CapabilitySnapshot,
    VersionCapabilities,
    WwiseVersion,
    get_default_registry,
    parse_version as compat_parse_version,
    probe_capabilities,
)
from watt.utils import get_logger

# 获取日志管理器
_logger = get_logger()


@dataclass
class _Attempt:
    """Only the current attempt can publish a client and wake its waiters."""
    port: Optional[int]
    timeout: float
    retry: bool = False
    auto: bool = False
    previous: Any = None
    done: threading.Event = field(default_factory=threading.Event)
    client: Any = None
    error: str = ""


class WapiConnectionManager:
    """WAAPI连接管理器 - 统一管理所有Wwise连接相关操作"""

    # 信号定义
    connect_started = Signal()  # 连接开始（用于 UI 立即更新状态）
    connect_success = Signal(str, str, str)  # 连接成功：(项目名称, Wwise年份, Wwise完整版本)
    connect_failed = Signal(str)   # 连接失败：错误信息
    connection_status_changed = Signal(bool)  # 连接状态变化：是否已连接
    project_name_changed = Signal(str)  # 项目名称变化：项目名称
    connection_progress = Signal(str)  # 连接进度信息：进度文本
    auto_connect_done = Signal(bool)  # 自动连接完成：是否成功
    connection_lost = Signal(str)  # 连接意外丢失：原因

    # safe_call 相关信号（P0 重构：解耦 UI 依赖）
    waapi_call_error = Signal(str, str, str)  # WAAPI 调用错误：(error_type, title_key, message_key)
    waapi_call_debug = Signal(str)  # WAAPI 调用调试日志

    def __init__(self):
        """初始化连接管理器"""
        super().__init__()

        # 连接状态
        self.client: Optional[WaapiClient] = None
        self.is_connected: bool = False
        self.current_project_name: str = ""
        self.current_project_file_path: str = ""
        self.wwise_version: str = ""
        self.wwise_version_year: str = ""
        self.waapi_transport: str = ""
        self.waapi_endpoint: str = ""
        self._project_identity = None
        self.connection_id = 0
        self._on_detach = None
        self._client_cleanup = {}
        # 归一化后的完整版本信息与运行时能力快照（全版本适配层）
        self.wwise_version_info: WwiseVersion = compat_parse_version(None)
        self.capability_snapshot: Optional[CapabilitySnapshot] = None
        # 实例选择器固定的 WAAPI 端口；None 表示自动发现
        self._preferred_port: Optional[int] = None

        # 连接配置
        self.connect_timeout: float = 10
        self._attempt: Optional[_Attempt] = None
        self._state_lock = threading.RLock()

        # 自动连接任务缓存
        self._pending_task: Optional[Tuple[Callable, Any]] = None

        # Thread pool for connection tasks
        self._thread_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="WATTConnect"
        )

        # safe_call 状态（P0 重构）
        self._last_waapi_locked: bool = False

    def connect(self, timeout: Optional[float] = None) -> bool:
        """Retry while Authoring starts up, within the requested time budget."""
        return self.connect_with_result(timeout, retry=True)[0] is not None

    def connect_and_wait(self, timeout: Optional[float] = None) -> bool:
        """Wait for one connection attempt. The CLI manages its own retry budget."""
        return self.connect_with_result(timeout)[0] is not None

    def connect_with_result(
        self, timeout: Optional[float] = None, *, port=None, retry=False
    ) -> Tuple[Optional[WaapiClient], str]:
        """Return this attempt's client and error without waiting for UI subscribers."""
        budget = self.connect_timeout if timeout is None else timeout
        attempt, started = self._start_connection(budget, port=port, retry=retry)
        if not attempt.done.wait(budget):
            if not started:
                return None, "连接超时"
            self._fail_connection(attempt, "连接超时", defer_notification=True)
        return (attempt.client if attempt.client is self.client else None), attempt.error

    def connect_async(self) -> None:
        self._start_connection(self.connect_timeout)

    def auto_connect_and_execute(self, task_callback: Callable, task_context: Any = None) -> None:
        self._start_connection(self.connect_timeout, task=(task_callback, task_context))

    def _start_connection(self, timeout: float, *, port=None, retry=False, task=None) -> Tuple[_Attempt, bool]:
        with self._state_lock:
            detached = port is not None and self._pin_port(port)
            if task:
                self._pending_task = task
            if self._attempt is not None:
                if task:
                    self._attempt.auto = True
                return self._attempt, False
            attempt = self._attempt = _Attempt(self._preferred_port, timeout, retry=retry, auto=bool(task))
            if self.is_connected:
                attempt.previous = self.client
                if attempt.port is not None and urlsplit(self.waapi_endpoint).port != attempt.port:
                    self._detach_client()
                    detached = True
            self._thread_pool.submit(self._connect_worker, attempt, detached)
        return attempt, True

    @staticmethod
    def _create_waapi_client():
        """Open WAMP, or HTTP POST when Wwise 2017 (or others) only expose 8090."""
        from watt.core.wapi.discovery import open_waapi_client

        return open_waapi_client()

    @staticmethod
    def _create_waapi_client_for_port(port: int):
        """Open a client pinned to one WAAPI port (instance picker choice)."""
        from watt.core.wapi.discovery import open_waapi_client

        return open_waapi_client(port=int(port))

    @property
    def preferred_port(self) -> Optional[int]:
        return self._preferred_port

    def set_preferred_port(self, port: Optional[int]) -> None:
        """Pin later connect attempts to one WAAPI port; None restores auto discovery."""
        with self._state_lock:
            detached = self._pin_port(port)
        if detached:
            self.connection_status_changed.emit(False)

    def _pin_port(self, port: Optional[int]) -> bool:
        """Under the state lock, invalidate any attempt targeting a different endpoint."""
        try:
            value = int(port) if port is not None else 0
        except (TypeError, ValueError):
            return False
        self._preferred_port = value if 0 < value <= 65535 else None
        if self._attempt and self._attempt.port != self._preferred_port:
            return self._cancel_attempt()
        return False

    def _compat_version(self) -> Any:
        """已识别的版本；握手完成前返回空串，调用保持原样。"""
        info = self.wwise_version_info
        if info is not None and getattr(info, "is_known", False):
            return info
        return self.wwise_version or self.wwise_version_year or ""

    def _bind_client(self, client: Any) -> None:
        """挂上版本适配。重复绑定不会套两层。"""
        if client is None:
            self.client = None
            return
        from watt.core.wapi.compat_client import CompatWaapiClient

        if isinstance(client, CompatWaapiClient):
            self.client = client
            return
        self.client = CompatWaapiClient(client, self._compat_version)

    def _open_waapi_client(self, timeout: float, port: Optional[int]):
        """Create a WaapiClient with a hard timeout so a hung handshake cannot block forever."""
        timeout = max(0.1, float(timeout))
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="WATTWaapiOpen")
        if port is None:
            future = executor.submit(self._create_waapi_client)
        else:
            future = executor.submit(self._create_waapi_client_for_port, port)
        try:
            return future.result(timeout=timeout)
        except FuturesTimeoutError:
            if not future.cancel():
                # A running factory may still return an SDK client with live
                # worker threads. It no longer belongs to this connection.
                future.add_done_callback(self._discard_late_client)
            raise
        finally:
            executor.shutdown(wait=False)

    @staticmethod
    def _discard_late_client(future) -> None:
        try:
            future.result().disconnect()
        except Exception as exc:
            _logger.debug(f"WAAPI connection completed after timeout: {exc}")

    def _connect_worker(self, attempt: _Attempt, detached: bool) -> None:
        """Include health probes in the budget. Close retired clients off the caller's thread."""
        deadline = time.monotonic() + attempt.timeout
        previous = attempt.previous
        try:
            if detached and self.client is None:
                self.connection_status_changed.emit(False)
            if self._attempt is not attempt:
                return
            if previous is not None and self.client is previous:
                error = self._connection_error(previous, probe=True)
                if time.monotonic() >= deadline:
                    self._fail_connection(attempt, "连接超时")
                    return
                with self._state_lock:
                    if self._attempt is not attempt:
                        return
                    if error:
                        self._detach_client()
                    else:
                        attempt.client = previous
                        self._attempt = None
                        attempt.done.set()
                if not error:
                    if attempt.auto:
                        self.execute_pending_task()
                    return
                self.connection_status_changed.emit(False)
                if self._attempt is not attempt:
                    return
                self.connection_lost.emit(error)
            if self._attempt is attempt and not attempt.auto:
                self.connect_started.emit()
            self._open_project(attempt, deadline)
        finally:
            if previous is not None and attempt.client is not previous:
                self._close_client(previous)

    def _open_project(self, attempt: _Attempt, deadline: float) -> None:
        """Keep the candidate private until the endpoint and project are known."""
        from watt.core.wapi.discovery import describe_waapi_client

        remaining = attempt.timeout
        if attempt.previous is not None:
            remaining = deadline - time.monotonic()
        error = "连接超时"
        while remaining > 0 and self._attempt is attempt:
            client = None
            try:
                client = self._open_waapi_client(remaining, attempt.port)
                if self._attempt is not attempt:
                    return
                endpoint = describe_waapi_client(client)
                if attempt.port is not None and urlsplit(endpoint["url"]).port != attempt.port:
                    error = "WAAPI 端口与所选实例不符"
                    break
                project = self._get_project_info(client)
                if time.monotonic() >= deadline:
                    error = "连接超时"
                    break
                if project:
                    self._update_connection_state(attempt, client, endpoint, project)
                    return
                error = "无法获取项目信息"
            except (CannotConnectToWaapiException, OSError) as exc:
                error = "连接超时" if isinstance(exc, FuturesTimeoutError) else str(exc)
            except Exception as exc:
                error = str(exc)
                break
            finally:
                if client is not None and attempt.client is None:
                    self._close_client(client)
            if not attempt.retry:
                break
            attempt.done.wait(min(0.5, deadline - time.monotonic()))
            remaining = deadline - time.monotonic()

        self._fail_connection(attempt, error)

    def _fail_connection(self, attempt: _Attempt, error: str, *, defer_notification=False) -> None:
        with self._state_lock:
            if self._attempt is not attempt:
                return
            attempt.error = error
            detached = self._cancel_attempt()
            if defer_notification:
                # The waiting caller exhausted its time budget. Only run subscribers on workers.
                self._thread_pool.submit(self._notify_failure, attempt, detached)
                return
        self._notify_failure(attempt, detached)

    def _notify_failure(self, attempt: _Attempt, detached: bool) -> None:
        if self.client is not None:
            return
        if detached:
            self.connection_status_changed.emit(False)
        if attempt.auto:
            self.auto_connect_done.emit(False)
        self.connect_failed.emit(attempt.error)

    def execute_pending_task(self) -> None:
        """执行缓存的待执行任务

        异步执行，避免在调用方栈上重入。
        """
        if self._pending_task:
            task_callback, task_context = self._pending_task
            self._pending_task = None

            threading.Timer(0, lambda: task_callback(task_context)).start()

    def check_connection_alive(self, probe: bool = False) -> bool:
        """Return whether the current WAAPI client still appears usable.

        Args:
            probe: Verify Authoring and project identity at user-triggered
                operation boundaries, not as a periodic heartbeat.
        """
        client = self.client
        if client is None:
            if self.is_connected:
                self._mark_connection_lost("WAAPI client missing")
            return False
        error = self._connection_error(client, probe)
        if client is not self.client:
            return False
        if error:
            self._mark_connection_lost(error)
        return not error

    def _connection_error(self, client, probe: bool) -> str:
        """Inspect only the given client. A late reply must not clear a newer connection."""
        try:
            connected = getattr(client, "is_connected", None)
            if callable(connected) and not connected():
                return "WAAPI client session closed"
            if probe:
                identity = self._project_identity
                info = client.call("ak.wwise.core.getInfo")
                if identity and self._read_project(client, info) != identity:
                    return "Wwise 实例或工程已变更"
        except Exception as exc:
            if not self._is_wwise_locked_error(exc):
                return str(exc) or type(exc).__name__
        return ""

    def handle_connection_lost(self, reason: str = "") -> None:
        """Public callback for tool-layer WAAPI connection-loss reports."""
        self._mark_connection_lost(reason)

    def _detach_client(self):
        """Clear published state under the state lock, without waiting for SDK calls."""
        client, self.client = self.client, None
        self.is_connected = False
        if self._on_detach is not None:
            # Invalidate local state immediately. Only _close_client may run SDK cleanup.
            detach, self._on_detach = self._on_detach, None
            self._client_cleanup[client] = (self._project_identity, detach())
        self.current_project_name = ""
        self.current_project_file_path = ""
        self.wwise_version = ""
        self.wwise_version_year = ""
        self.waapi_transport = ""
        self.waapi_endpoint = ""
        self._project_identity = None
        self.wwise_version_info = compat_parse_version(None)
        self.capability_snapshot = None
        return client

    def on_client_detach(self, client, connection_id: int, detach: Callable[[], Callable[[Any], None]]) -> bool:
        """Bind a nonblocking local detach that returns the project's remote cleanup."""
        with self._state_lock:
            if client is not self.client or connection_id != self.connection_id:
                return False
            self._on_detach = detach
            return True

    def _close_client(self, client):
        with self._state_lock:
            pending = self._client_cleanup.pop(client, None)
        if pending:
            identity, cleanup = pending
            try:
                # HTTP is stateless. Never send old object IDs to a replacement process.
                info = client.call("ak.wwise.core.getInfo")
                if identity == self._read_project(client, info):
                    cleanup(client)
            except Exception as exc:
                _logger.debug(f"WAAPI project cleanup skipped: {exc}")
        try:
            client.disconnect()
        except Exception as exc:
            _logger.debug(f"WAAPI disconnect failed: {exc}")

    def _clear_connection(self) -> bool:
        with self._state_lock:
            if self._cancel_attempt():
                return True
            had_connection = self.is_connected or self.client is not None
            client = self._detach_client()
        if client is not None:
            self._close_client(client)
        return had_connection

    def _mark_connection_lost(self, reason: str = "") -> None:
        """Clear stale WAAPI state after an unexpected connection loss."""
        had_connection = self._clear_connection()
        if had_connection:
            message = reason or "WAAPI connection lost"
            _logger.warning(f"WAAPI connection lost: {message}")
            self.connection_status_changed.emit(False)
            self.connection_lost.emit(message)
            self.connection_progress.emit("WAAPI 连接已丢失")

    def _is_wwise_locked_error(self, error: Exception | str) -> bool:
        error_str = str(error)
        return 'ak.wwise.locked' in error_str or 'exclusive lock' in error_str.lower()

    def _is_connection_lost_error(self, error: Exception | str) -> bool:
        if isinstance(error, (ConnectionError, OSError, EOFError, BrokenPipeError)):
            return True
        error_str = str(error).lower()
        markers = (
            "connection lost",
            "connection closed",
            "connection reset",
            "connection aborted",
            "cannot connect",
            "not connected",
            "socket closed",
            "websocket",
            "transport closed",
            "broken pipe",
        )
        return any(marker in error_str for marker in markers)

    # ============ 断开连接方法 ============

    def disconnect(self) -> None:
        """断开与 Wwise 的连接"""
        if self._clear_connection():
            self.connection_status_changed.emit(False)
        self.connection_progress.emit("已断开连接")

    def cancel_connecting(self) -> None:
        """Detach the worker. A late candidate closes itself without publishing."""
        with self._state_lock:
            detached = self._cancel_attempt()
        if detached:
            self.connection_status_changed.emit(False)

    def _cancel_attempt(self) -> bool:
        """Under the state lock, wake waiters and leave cleanup to the worker."""
        attempt, self._attempt = self._attempt, None
        if attempt is None:
            return False
        detached = attempt.previous is not None and self.client is attempt.previous
        if detached:
            self._detach_client()
        self._pending_task = None
        attempt.done.set()
        return detached

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """Cancel pending connections and disconnect without waiting on a handshake."""
        self._signals_blocked = True
        self._clear_connection()
        # Even queued workers own a previous client. Let them run their finally block.
        self._thread_pool.shutdown(wait=False)

    # ============ 内部辅助方法 ============

    def _update_connection_state(self, attempt: _Attempt, client, endpoint, project_info) -> None:
        with self._state_lock:
            if self._attempt is not attempt:
                return
            self._bind_client(client)
            self._project_identity = project_info["identity"]
            self.connection_id += 1
            self.current_project_name = project_info["name"]
            self.current_project_file_path = project_info["filePath"]
            self.wwise_version_info = project_info["version_info"]
            self.wwise_version_year = project_info["year"]
            self.wwise_version = project_info["version"]
            self.waapi_transport = endpoint["transport"]
            self.waapi_endpoint = endpoint["url"]
            self.is_connected = True
            attempt.client = self.client
            self._attempt = None
            attempt.done.set()
        # Subscribers can switch projects or disconnect synchronously.
        events = [
            (self.connection_status_changed, (True,)),
            (self.project_name_changed, (project_info["name"],)),
            (self.connect_success, (project_info["name"], project_info["year"], project_info["version"])),
        ]
        if attempt.auto:
            events.append((self.auto_connect_done, (True,)))
        for signal, args in events:
            if self.client is not attempt.client:
                return
            signal.emit(*args)
        if self.client is not attempt.client:
            return
        _logger.info(
            "WAAPI connected via %s %s (project=%s, wwise=%s)",
            endpoint["transport"].upper() or "?", endpoint["url"] or "?",
            project_info["name"], project_info["version"] or project_info["year"],
        )

        # 连接状态与信号已落地后再做一次 best-effort 能力探测：
        # 探测仅作收尾，全程容错，失败只写调试日志，绝不改变「已连接」结果，
        # 也不阻塞上面的连接成功信号。
        try:
            self._probe_client(attempt.client, project_info["version_info"])
        except Exception as e:
            _logger.debug(f"WAAPI capability probe skipped: {e}")

    # ============ 全版本能力 / 探测方法 ============

    def get_capabilities(self) -> VersionCapabilities:
        """返回当前连接版本的能力视图（融合运行时探测快照）。

        优先使用归一化后的 :attr:`wwise_version_info`；版本未知时退回
        连接层记录的年份 / 完整版本字符串。探测快照可用时注入真实 URI 集合。
        任何异常都退化为静态能力矩阵，保证调用方永不因能力查询中断。
        """
        version = self._compat_version()
        try:
            return get_default_registry().for_version(version, probe=self.capability_snapshot)
        except Exception as e:
            _logger.debug(f"Capability query fell back to static matrix: {e}")
            return get_default_registry().for_version(version)

    def probe_version_capabilities(self) -> CapabilitySnapshot:
        """连接后对 WAAPI 做一次 best-effort 能力探测。

        直接复用适配层的 :func:`probe_capabilities`（内部对 getInfo /
        getFunctions 逐步 try/except）。HTTP 客户端的部分 URI（如
        subscribe/getFunctions）可能抛错，这里再包一层，确保探测失败
        既不影响连接，也始终返回一个可用的 :class:`CapabilitySnapshot`。
        """
        return self._probe_client(self.client, self._compat_version())

    def _probe_client(self, client, declared) -> CapabilitySnapshot:
        snapshot: Optional[CapabilitySnapshot] = None
        if client is not None:
            try:
                snapshot = probe_capabilities(client, declared_version=declared)
            except Exception as e:
                _logger.debug(f"WAAPI capability probe failed: {e}")

        if snapshot is None:
            try:
                snapshot = CapabilitySnapshot(
                    version=compat_parse_version(declared, source="declared")
                )
            except Exception:
                snapshot = CapabilitySnapshot(version=compat_parse_version(None))

        with self._state_lock:
            if self.client is client:
                self.capability_snapshot = snapshot
                if snapshot.version.is_known and not self.wwise_version_info.is_known:
                    self.wwise_version_info = snapshot.version
        return snapshot

    @staticmethod
    def _read_project(client, info):
        """Identify both the Authoring process and the open project across WAAPI versions."""
        info = info or {}
        name, path = info.get("projectName"), info.get("projectPath")
        if not path:
            try:
                result = client.call(
                    "ak.wwise.core.object.get",
                    {"from": {"ofType": ["Project"]}},
                    options={"return": ["name", "filePath"]},
                )
            except Exception as exc:
                if not name:
                    raise
                _logger.debug(f"Project path unavailable: {exc}")
            else:
                if result and result.get("return"):
                    project = result["return"][0]
                    name, path = name or project.get("name"), project.get("filePath")
        return info.get("sessionId"), info.get("processId"), name or "", path or ""

    def _get_project_info(self, client=None) -> Optional[Dict[str, Any]]:
        """Read project metadata without publishing a partially connected client."""
        if client is None:
            client = self.client
        if not client:
            return None

        info = None
        try:
            info = client.call("ak.wwise.core.getInfo")
        except Exception as e:
            _logger.debug(f"getInfo failed while fetching project info: {e}")

        identity = self._read_project(client, info)
        _, _, project_name, project_file_path = identity
        if not project_name and not project_file_path:
            return None

        version = self._version_from_info(info)
        if not version.is_known:
            # Project discovery may finish before getInfo is ready during startup.
            try:
                version = self._version_from_info(client.call("ak.wwise.core.getInfo"))
            except Exception as exc:
                _logger.debug(f"WAAPI version unavailable: {exc}")
        year = str(version.year) if version.is_known else ""
        return {
            "identity": identity,
            "name": project_name,
            "filePath": project_file_path,
            "version": version.display_name or year,
            "year": year,
            "version_info": version,
        }

    @staticmethod
    def _version_from_info(result) -> WwiseVersion:
        # 用全版本适配层统一解析：version 对象/字符串、顶层平铺
        # year/major、displayName / apiVersion 兜底都覆盖。
        parsed: WwiseVersion = compat_parse_version(None, source="getInfo")
        if isinstance(result, dict):
            version_field = result.get("version")
            if isinstance(version_field, (dict, str)):
                candidate = compat_parse_version(version_field, source="getInfo.version")
                if candidate.is_known:
                    parsed = candidate
            if not parsed.is_known:
                flat_keys = ("year", "major", "minor", "patch", "build", "displayName", "name")
                flat = {k: result[k] for k in flat_keys if result.get(k) is not None}
                if flat:
                    candidate = compat_parse_version(flat, source="getInfo.flat")
                    if candidate.is_known:
                        parsed = candidate
            if not parsed.is_known:
                for key in ("displayName", "name", "versionName", "apiVersion"):
                    value = result.get(key)
                    if value in (None, ""):
                        continue
                    candidate = compat_parse_version(str(value), source=f"getInfo.{key}")
                    if candidate.is_known:
                        parsed = candidate
                        break
        elif result:
            parsed = compat_parse_version(result, source="getInfo")

        return parsed

    def _parse_wwise_version(self, version_str: str) -> Tuple[str, str]:
        """
        解析 Wwise 版本字符串

        Args:
            version_str: 版本字符串，如 "2022.1.0.7985"

        Returns:
            tuple: (年份, 完整版本号)
        """
        if not version_str:
            return ('', '')

        if '.' in version_str:
            year = version_str.split('.')[0]
            if year.isdigit() and len(year) == 4:
                return (year, version_str)

        return ('', version_str)

    # ============ 查询方法 ============

    def get_project_info(self) -> Optional[Dict[str, Any]]:
        """
        获取当前连接的项目信息

        Returns:
            dict: 项目信息字典
            None: 未连接或获取失败
        """
        if not self.is_connected:
            return None

        project = self._get_project_info()
        if project:
            project.pop("version_info")
            project.pop("identity")
        return project

    def is_wwise_locked(self) -> bool:
        """
        检查 Wwise 是否被锁定（正在执行操作）

        Returns:
            bool: True=锁定中，False=空闲
        """
        if not self.is_connected or not self.client:
            return False

        try:
            # 尝试获取项目信息来判断是否锁定
            result = self.client.call("ak.wwise.core.getInfo", {}, timeout=1)
            return result is None
        except Exception:
            return True  # 如果调用失败，认为是锁定状态

    # ============ 属性访问器 ============

    @property
    def connected(self) -> bool:
        """连接状态属性（只读）"""
        return self.is_connected

    @property
    def project_name(self) -> str:
        """当前项目名称属性（只读）"""
        return self.current_project_name

    @property
    def last_waapi_locked(self) -> bool:
        """最近一次 safe_call 是否因独占锁失败（只读）"""
        return self._last_waapi_locked

    # ============ WAAPI 调用方法 ============

    def safe_call(self, method: str, args: dict = None,
                  options: dict = None) -> Optional[Any]:
        """
        安全的 WAAPI 调用包装，检测独占锁错误并发送信号

        Args:
            method: WAAPI 方法名
            args: 方法参数
            options: 选项参数

        Returns:
            调用结果，独占锁错误返回 None

        Raises:
            Exception: 非独占锁相关的其他异常
        """
        self._last_waapi_locked = False

        if self.is_connected and not self.check_connection_alive(probe=False):
            self.waapi_call_error.emit(
                'error',
                'waapi_not_connected',
                'waapi_not_connected_detail'
            )
            return None

        if not self.client:
            self.waapi_call_error.emit(
                'error',
                'waapi_not_connected',
                'waapi_not_connected_detail'
            )
            return None

        try:
            if options:
                result = self.client.call(method, args or {}, options=options)
            elif args:
                result = self.client.call(method, args)
            else:
                result = self.client.call(method)

            # 发送调试日志信号
            self.waapi_call_debug.emit(f"WAAPI: {method} | args={args} | options={options}")
            return result

        except Exception as e:
            error_str = str(e)
            # 检测独占锁错误
            if self._is_wwise_locked_error(e):
                self._last_waapi_locked = True
                self.waapi_call_error.emit(
                    'warning',
                    'wwise_locked_error',
                    'wwise_locked_error_detail'
                )
                return None
            if self._is_connection_lost_error(e):
                self._mark_connection_lost(error_str)
            # 其他错误继续抛出
            raise

    # ============ 版本解析方法 ============

    def parse_version(self, year: str) -> Tuple[str, str]:
        """
        根据 Wwise 年份解析版本信息

        Args:
            year: Wwise 版本年份，如 '2022'

        Returns:
            tuple: (detected_version, display_name)
                   detected_version: '2017'、'2019' 或 '2022'（用于属性映射）
                   display_name: 完整版本号（如果有）
        """
        if not year:
            return ('2017', '')  # 默认使用 2017 属性映射

        try:
            year_int = int(year)
            if year_int >= 2022:
                detected_version = '2022'
            elif year_int >= 2019:
                detected_version = '2019'
            else:
                detected_version = '2017'

            return (detected_version, year)
        except ValueError:
            return ('2017', year)

    def parse_version_ex(self, year: str) -> WwiseVersion:
        """把年份 / 版本字符串解析为完整的 :class:`WwiseVersion`。

        与旧的 :meth:`parse_version`（只返回属性映射档位）互补，供新代码
        查询能力矩阵、生成诊断报告等使用；无法识别时返回未知版本，不抛异常。
        """
        return compat_parse_version(year, source="connection_manager")
