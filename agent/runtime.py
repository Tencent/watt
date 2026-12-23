"""Headless runtime bootstrap for WATT CLI/Agent commands."""

from __future__ import annotations

import locale
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from watt.agent.artifacts import ArtifactManager
from watt.agent.dialogs import HeadlessDialogManager
from watt.agent.errors import AgentError, ExitCode
from watt.agent.permissions import PermissionPolicy
from watt.agent.targeting import TargetResolver
from watt.core.app_paths import get_user_data_dir
from watt.tools.manager import ToolManager
from watt.tools.runtime_context import WwiseToolRuntime

_log = logging.getLogger(__name__)

LOG_HEAD_KEEP = 500
LOG_TAIL_KEEP = 1500
DEFAULT_CONNECT_TIMEOUT = 20
_CONNECT_RETRY_SLICE = 5.0
_CONNECT_RETRY_BACKOFF = 0.4
_CONNECT_RETRY_BACKOFF_MAX = 1.6


class _BoundedLogBuffer(list):
    """List that keeps the first HEAD entries plus the most recent TAIL entries."""

    def __init__(self, head: int, tail: int, on_truncate: Callable[[], None]):
        super().__init__()
        self._head = head
        self._tail = tail
        self._on_truncate = on_truncate

    def append(self, message: Any) -> None:
        super().append(str(message))
        self._trim()

    def extend(self, iterable: Iterable[Any]) -> None:
        super().extend(str(item) for item in iterable)
        self._trim()

    def insert(self, index: int, message: Any) -> None:
        super().insert(index, str(message))
        self._trim()

    def __iadd__(self, other):
        super().__iadd__(other)
        self._trim()
        return self

    def _trim(self) -> None:
        overflow = len(self) - (self._head + self._tail)
        if overflow <= 0:
            return
        self._on_truncate()
        del self[self._head : self._head + overflow]


def _windows_ui_language() -> str:
    """Best-effort Windows UI language without deprecated locale APIs."""
    try:
        import ctypes

        lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
        primary = lang_id & 0xFF
        if primary == 0x04:
            return "zh"
        if primary == 0x09:
            return "en"
    except (ImportError, AttributeError, TypeError, OSError, ValueError):
        _log.debug("Windows UI language unavailable", exc_info=True)
    return ""


def _detect_cli_language() -> str:
    """Return ``zh`` or ``en`` from the process locale, defaulting to English."""
    candidates: list[str] = []
    for key in ("LANG", "LC_ALL", "LANGUAGE"):
        value = os.environ.get(key)
        if value:
            candidates.append(value)
    try:
        loc = locale.getlocale()[0]
        if loc:
            candidates.append(loc)
    except (locale.Error, ValueError, OSError, TypeError):
        _log.debug("Locale unavailable", exc_info=True)
    if os.name == "nt":
        win_lang = _windows_ui_language()
        if win_lang:
            candidates.append(win_lang)
    for raw in candidates:
        lowered = str(raw).replace("-", "_").lower()
        if lowered.startswith("zh"):
            return "zh"
        if lowered.startswith("en"):
            return "en"
    return "en"


class HeadlessLogEmitter:
    """Minimal Qt-signal-compatible emitter for CLI logs."""

    def __init__(self, callback):
        self._callback = callback

    def emit(self, message: str, page=None) -> None:
        self._callback(str(message))


class AgentRuntime(WwiseToolRuntime):
    """Owns shared dependencies required by headless tool execution."""

    LOG_HEAD_KEEP = LOG_HEAD_KEEP
    LOG_TAIL_KEEP = LOG_TAIL_KEEP

    def __init__(
        self,
        *,
        connect_waapi: bool = False,
        connect_timeout: int = DEFAULT_CONNECT_TIMEOUT,
        artifact_dir: str | Path | None = None,
        permission_policy: PermissionPolicy | None = None,
        auto_export: bool = True,
        apply_fix: bool = False,
    ):
        self.connect_timeout = connect_timeout
        self.permission_policy = permission_policy or PermissionPolicy()
        self.connection_manager = None
        self.logs_truncated = False
        self.logs: list[str] = _BoundedLogBuffer(
            head=LOG_HEAD_KEEP,
            tail=LOG_TAIL_KEEP,
            on_truncate=self._mark_logs_truncated,
        )
        self._init_language()
        artifact_path = (
            Path(artifact_dir) if artifact_dir else get_user_data_dir() / "agent_artifacts"
        )
        self.artifacts = ArtifactManager(artifact_path, managed_directory=not artifact_dir)
        self.dialog_manager = HeadlessDialogManager(auto_export=auto_export, apply_fix=apply_fix)
        self.dialog_manager.set_artifact_manager(self.artifacts)
        self.target_resolver = TargetResolver(
            self.get_client,
            logger=self.log,
            wwise_version_getter=self.get_wwise_version,
        )

        self.context = self.build_tool_context(
            execution_mode="cli",
            translator=self.translate,
            dialog_manager=self.dialog_manager,
            connection_lost_handler=self._handle_tool_connection_lost,
            artifact_manager=self.artifacts,
            permission_policy=self.permission_policy,
            target_resolver=self.target_resolver,
        )
        self.manager = ToolManager(
            context=self.context,
            client=None,
            log_emitter=HeadlessLogEmitter(self.log),
            progress_emitter=None,
        )

        if connect_waapi:
            self.connect_waapi()
        else:
            self.manager.initialize()

    def _mark_logs_truncated(self) -> None:
        self.logs_truncated = True

    def _init_language(self) -> None:
        """Load CLI language so ``translate()`` returns human text, not raw keys."""
        try:
            from watt.i18n import set_language

            set_language(_detect_cli_language())
        except Exception:
            _log.debug("CLI translation data unavailable", exc_info=True)

    def translate(self, key: str, *args: Any) -> str:
        """Best-effort translator for CLI mode.

        Language is initialized in ``_init_language``. If the i18n stack is
        unavailable, this fallback returns the key (optionally formatted).
        """
        try:
            from watt.i18n import get_text

            text = get_text(key)
        except Exception:
            text = key
        if args:
            try:
                return text.format(*args)
            except Exception:
                return text
        return text

    def log(self, message: str) -> None:
        self.logs.append(str(message))

    def _ensure_connection_manager(self):
        """Import and create the WAAPI connection manager only when needed."""
        if self.connection_manager is not None:
            return self.connection_manager
        # Invalid pins must not fall through to discovery of another project.
        port = os.environ.get("WATT_WAAPI_PORT")
        if port is not None and not (
            1 <= len(port) <= 5 and port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535
        ):
            raise AgentError(
                "PARAM_ERROR", "WATT_WAAPI_PORT must be a decimal port from 1 to 65535.",
                ExitCode.PARAM_ERROR, recoverable=True,
                hint="Set the intended local WAAPI port or unset WATT_WAAPI_PORT for automatic discovery.",
            )
        try:
            from watt.core.wapi.connection_manager import WapiConnectionManager
        except ModuleNotFoundError as exc:
            if exc.name == "waapi":
                self.log("WAAPI Python package is not installed.")
                return None
            raise

        manager = WapiConnectionManager()
        if port is not None:
            manager.set_preferred_port(int(port))
        self.connection_manager = manager
        try:
            self.connection_manager.connection_lost.connect(self._on_connection_lost)
        except Exception:
            _log.warning("Cannot attach the connection loss handler", exc_info=True)
        return self.connection_manager

    def _handle_tool_connection_lost(self, reason: str = "") -> None:
        if self.connection_manager is not None:
            self.connection_manager.handle_connection_lost(reason)

    def _on_connection_lost(self, reason: str = "") -> None:
        self.manager.update_client(None)
        self.log(f"WAAPI connection lost: {reason}")

    def connect_waapi(self) -> bool:
        """Connect to Wwise and update ToolManager's client reference."""
        connection_manager = self._ensure_connection_manager()
        if connection_manager is None:
            self.manager.update_client(None)
            self.manager.initialize()
            return False
        connected = self._connect_waapi_with_retry(connection_manager)
        self.manager.update_client(connection_manager.client if connected else None)
        self.manager.initialize()
        return connected

    def _connect_waapi_with_retry(self, connection_manager) -> bool:
        """Retry connect_and_wait with backoff until connect_timeout is exhausted."""
        budget = max(0.1, float(self.connect_timeout or 0))
        deadline = time.monotonic() + budget
        delay = _CONNECT_RETRY_BACKOFF
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if remaining <= delay:
                attempt = remaining
            else:
                attempt = min(_CONNECT_RETRY_SLICE, remaining)
            if connection_manager.connect_and_wait(timeout=max(0.1, attempt)):
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, _CONNECT_RETRY_BACKOFF_MAX)

    def doctor(self) -> dict:
        """Return basic runtime and WAAPI status."""
        from watt.version import VERSION

        connected = self.connect_waapi()
        tool_ids = self.manager.registry.get_tool_ids()
        tools_ready = 0
        for tool_id in tool_ids:
            cls = self.manager.registry.get_tool_class(tool_id)
            if cls is not None and getattr(cls, "_cli_supported", False):
                tools_ready += 1
        return {
            "cli_version": VERSION,
            "waapi_connected": connected,
            "project_name": self.get_project_name() if connected else "",
            "wwise_version": self.get_wwise_version() if connected else "",
            "tool_count": len(tool_ids),
            "tools_ready": tools_ready,
        }

    def close(self) -> None:
        try:
            if self.connection_manager is None:
                return
            shutdown = getattr(self.connection_manager, "shutdown", None)
            if callable(shutdown):
                shutdown()
            else:
                self.connection_manager.disconnect()
        except Exception:
            _log.warning("Cannot close the CLI connection", exc_info=True)
