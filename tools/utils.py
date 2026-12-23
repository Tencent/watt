"""
Tool utilities for WATT - Common functions shared by all tools
"""
from typing import Callable, Any, List, Optional

from watt.core.waapi_compat.client import CompatWaapiClient
from watt.core.waapi_compat.procedures import WaapiPreparationError, invoke_client

from .client_guard import PermissionAwareClientProxy
from .threading import _debug_print


_UNDO_BEGIN = "ak.wwise.core.undo.beginGroup"
_UNDO_END = "ak.wwise.core.undo.endGroup"
_UNDO_CANCEL = "ak.wwise.core.undo.cancelGroup"


class ToolWaapiHelper:
    """Helper class for WAAPI operations with thread-safety"""

    def __init__(
        self,
        waapi_manager,
        logger: Optional[Callable[[str], None]] = None,
        is_cancelled_callback: Optional[Callable[[], bool]] = None,
        on_error: Optional[Callable[[str, str], None]] = None,
        on_connection_lost: Optional[Callable[[str], None]] = None,
        version_getter: Optional[Callable[[], Any]] = None,
    ):
        """
        Initialize WAAPI helper

        Args:
            waapi_manager: WaapiManager instance or WaapiClient instance
                           If it has get_waapi() method, it's treated as manager
                           Otherwise, it's treated as a direct WaapiClient
            logger: Optional logger callback for logging messages
            is_cancelled_callback: Optional callback to check if operation was cancelled
            on_error: Optional error callback(key: str, level: str) for notifying
                      upper layers about errors (e.g. Wwise locked). Replaces the
                      previous pattern of reaching up to the window directly.
            on_connection_lost: Optional callback(reason: str) for notifying the
                      connection manager when a tool call detects a stale WAAPI
                      socket.
        """
        import threading

        self.waapi_manager = waapi_manager
        self.logger = logger
        self.is_cancelled_callback = is_cancelled_callback
        self._on_error = on_error  # injected callback — no window reference needed
        self._on_connection_lost = on_connection_lost
        self._version_getter = version_getter
        # Check if waapi_manager has get_waapi() method (manager pattern)
        self._is_manager = hasattr(waapi_manager, 'get_waapi')
        # Thread lock for WAAPI call synchronization
        self._lock = threading.Lock()
        self._active_undo = None  # (opaque owner token, original connection), protected by _lock
        # Cache unsupported procedures (invalid_procedure_uri) to avoid repeated noisy calls
        self._unsupported_procedures: set[str] = set()
        self._logged_unsupported_procedures: set[str] = set()

    def set_logger(self, logger: Callable[[str], None]):
        """Set the logger callback"""
        self.logger = logger

    def set_is_cancelled_callback(self, callback: Callable[[], bool]):
        """Set the is_cancelled callback for responsive cancellation"""
        _debug_print(f"[ToolWaapiHelper.set_is_cancelled_callback] Setting callback: {callback}")
        self.is_cancelled_callback = callback

    def _is_cancelled(self) -> bool:
        """Check if the operation was cancelled"""
        if self.is_cancelled_callback:
            result = self.is_cancelled_callback()
            if result:
                _debug_print(f"[ToolWaapiHelper._is_cancelled] Cancellation detected!")
            return result
        return False

    def _acquire_lock_with_cancel_check(self, timeout: float = 0.1) -> bool:
        """Acquire lock with periodic cancellation check

        Args:
            timeout: Maximum time to wait for lock per attempt

        Returns:
            True if lock acquired, False if cancelled
        """
        while True:
            if self._is_cancelled():
                return False
            if self._lock.acquire(timeout=timeout):
                return True
        # Never reached, but for safety
        return False

    def _get_client(self):
        """Get the WAAPI client"""
        if self._is_manager:
            return self.waapi_manager.get_waapi()
        else:
            # Direct WaapiClient
            return self.waapi_manager

    def is_connected(self) -> bool:
        """Return whether a WAAPI client is currently available."""
        try:
            return self._get_client() is not None
        except Exception:
            return False

    def call(
        self,
        procedure: str,
        args: dict = None,
        options: dict = None,
        delay: float = 0.0,
        raise_on_locked: bool = False,
        timeout: float = None,
    ):
        """
        Make a thread-safe WAAPI call with error handling and cancellation support

        Args:
            procedure: WAAPI procedure name
            args: Procedure arguments
            options: Procedure options
            delay: Optional delay before call
            raise_on_locked: Raise RuntimeError instead of returning None when Wwise is locked
            timeout: Optional per-call timeout in seconds (HTTP WAAPI only)

        Returns:
            WAAPI response or None on error/cancellation

        Raises:
            RuntimeError: If operation was cancelled, or if Wwise is locked and raise_on_locked is True
        """
        return self._call(procedure, args, options, delay, raise_on_locked, timeout)

    def _call(self, procedure, args, options, delay=0.0, raise_on_locked=False, timeout=None, *, undo_token=None):
        import time

        # A cancelled task may close only the group it opened. Never change the
        # cancellation callback shared with other tools or exempt raw endGroup calls.
        closing = procedure == _UNDO_END and undo_token is not None

        # Check cancellation before starting
        if not closing and self._is_cancelled():
            _debug_print(f"[ToolWaapiHelper.call] Cancelled before call: {procedure}")
            raise RuntimeError("Operation cancelled")

        if delay > 0:
            time.sleep(delay)
            # Check cancellation after delay
            if self._is_cancelled():
                _debug_print(f"[ToolWaapiHelper.call] Cancelled after delay: {procedure}")
                raise RuntimeError("Operation cancelled")

        # Acquire lock with cancellation check
        if closing:
            self._lock.acquire()
        elif not self._acquire_lock_with_cancel_check():
            _debug_print(f"[ToolWaapiHelper.call] Cancelled during lock wait: {procedure}")
            raise RuntimeError("Operation cancelled")

        try:
            # Final cancellation check before WAAPI call
            if not closing and self._is_cancelled():
                _debug_print(f"[ToolWaapiHelper.call] Cancelled before WAAPI call: {procedure}")
                raise RuntimeError("Operation cancelled")

            if closing:
                if self._active_undo is None or self._active_undo[0] is not undo_token:
                    raise RuntimeError("This operation does not own an open undo group.")
                # A failed reply does not prove that Wwise left the group open.
                # Consume ownership once so a retry cannot close another group.
                _, original_client = self._active_undo
                self._active_undo = None
            elif procedure in {_UNDO_BEGIN, _UNDO_END, _UNDO_CANCEL} and self._active_undo is not None:
                raise RuntimeError("Another operation already owns an open undo group.")

            client = self._get_client()
            if not client:
                raise RuntimeError("Wwise API not connected")

            # ToolManager may issue a fresh permission proxy on every lookup.
            # Compare identity only. All calls still go through the current proxy.
            if undo_token is not None:
                connection = client._client if isinstance(client, PermissionAwareClientProxy) else client
                if closing and connection is not original_client:
                    raise RuntimeError("Wwise connection changed while an undo group was open.")
            if not isinstance(client, CompatWaapiClient):
                client = CompatWaapiClient(client, self._version_getter)
            original_args = args or {}
            version, adapted = client.prepare_call(procedure, original_args, options)
            if undo_token is not None and adapted.uri != procedure:
                raise RuntimeError("Unexpected undo procedure substitution.")
            procedure = adapted.uri
            if procedure in self._unsupported_procedures:
                return None
            for note in adapted.downgrades:
                _debug_print(f"[ToolWaapiHelper] {note}")
            for note in adapted.warnings:
                if self.logger:
                    self.logger(f"[Warning] {note}")
                else:
                    _debug_print(f"[ToolWaapiHelper] warning: {note}")
            result = client.call_prepared(version, adapted, original_args, timeout)
            if (
                procedure == _UNDO_BEGIN
                and undo_token is not None
                and isinstance(result, dict)
                and "error" not in result
            ):
                self._active_undo = (undo_token, connection)
            return result
        except RuntimeError:
            # Re-raise cancellation errors
            raise
        except Exception as e:
            error_str = str(e)
            # Detect Wwise exclusive-lock error and notify via injected callback
            if 'ak.wwise.locked' in error_str or 'exclusive lock' in error_str.lower():
                if self._on_error:
                    self._on_error('wwise_locked_error', 'warning')
                elif self.logger:
                    self.logger(f"[Warning] Wwise exclusive lock detected in {procedure}")
                if raise_on_locked:
                    raise RuntimeError(f"Wwise exclusive lock detected in {procedure}") from e
                # Return None silently — do not raise
                return None

            # Unknown procedure: cache and silence repeated calls
            if 'ak.wwise.invalid_procedure_uri' in error_str or 'invalid_procedure_uri' in error_str:
                self._unsupported_procedures.add(procedure)
                if self.logger and procedure not in self._logged_unsupported_procedures:
                    self.logger(f"[Warning] WAAPI procedure unsupported, disable for this session: {procedure}")
                    self._logged_unsupported_procedures.add(procedure)
                return None

            if self._is_connection_lost_error(e) and self._on_connection_lost:
                self._on_connection_lost(error_str)

            # 其他错误记录日志并抛出
            error_msg = f"WAAPI error in {procedure}: {str(e)}"
            if self.logger:
                self.logger(error_msg)
            raise

        finally:
            self._lock.release()

    _invoke_client = staticmethod(invoke_client)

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

    def safe_call(
        self, procedure: str, args: dict = None, options: dict = None, delay: float = 0.0, timeout: float = None
    ):
        """
        Make a WAAPI call without raising exceptions

        Args:
            procedure: WAAPI procedure name
            args: Procedure arguments
            options: Procedure options
            delay: Optional delay before call
            timeout: Optional per-call timeout in seconds (HTTP WAAPI only)

        Returns:
            WAAPI response or None on error

        Raises:
            RuntimeError: Cancellation or a request rejected before dispatch
        """
        try:
            return self.call(procedure, args, options, delay, timeout=timeout)
        except WaapiPreparationError:
            raise
        except RuntimeError as e:
            if str(e) == "Operation cancelled":
                # Re-raise cancellation errors to propagate cancellation
                _debug_print(f"[ToolWaapiHelper.safe_call] RuntimeError re-raised for {procedure}: {e}")
                raise
            _debug_print(f"[ToolWaapiHelper.safe_call] RuntimeError suppressed for {procedure}: {e}")
            if self.logger:
                self.logger(f"WAAPI safe call skipped in {procedure}: {e}")
            return None
        except Exception as e:
            _debug_print(f"[ToolWaapiHelper.safe_call] Exception suppressed for {procedure}: {type(e).__name__}: {e}")
            return None


class ToolUndoHelper:
    """Helper class for Wwise undo operations"""

    def __init__(self, waapi_helper: ToolWaapiHelper, logger: Optional[Callable[[str], None]] = None):
        """
        Initialize undo helper

        Args:
            waapi_helper: ToolWaapiHelper instance
            logger: Optional logger callback for logging messages
        """
        self.waapi_helper = waapi_helper
        self.logger = logger or waapi_helper.logger
        self._token = None

    def _request(self, procedure, args, token):
        try:
            result = self.waapi_helper._call(procedure, args, {}, raise_on_locked=True, undo_token=token)
            if not isinstance(result, dict) or "error" in result:
                raise RuntimeError(f"{procedure} did not confirm success: {result!r}")
        except Exception as exc:
            if self.logger:
                self.logger(f"Failed to complete {procedure}: {exc}")
            raise

    def begin_group(self, display_name: str = "WATT Tool Operation"):
        """Acquire ownership only when Wwise acknowledges beginGroup."""
        token = object()
        self._request(_UNDO_BEGIN, {}, token)
        self._token = token

    def end_group(self, display_name: str = "WATT Tool Operation"):
        """End a successfully opened group once, including during cancellation."""
        token, self._token = self._token, None
        if token is not None:
            self._request(_UNDO_END, {"displayName": display_name}, token)

    def __enter__(self):
        """Context manager entry"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        self.end_group()


def finish_undo_group(helper, display_name, outcome):
    """Close once. Let the caller finish read-back before reporting an unconfirmed close."""
    if helper is None:
        return
    try:
        helper.end_group(display_name)
    except Exception as exc:
        if outcome is None:
            # A caller without a report must still see the exception.
            raise
        outcome["undo"] = {"status": "close_unconfirmed", "name": display_name,
                           "operation": _UNDO_END, "error": str(exc) or type(exc).__name__}


def report_undo_failure(result, outcome):
    """Keep verified rows and counts, but never present a failed endGroup as success."""
    failure = outcome.get("undo")
    if failure:
        result.success = False
        result.can_fix = False
        result.plan = {**(result.plan or {}), "undo": failure}
        result.message = (f"{result.message} Wwise undo.endGroup was not confirmed ({failure['error']}). "
                          "Check the changes before retrying.")
    return result


class ToolResult:
    """Tool execution result"""

    def __init__(
        self,
        success: bool,
        message: str,
        items: Optional[List[Any]] = None,
        headers: Optional[List[str]] = None,
        row_func: Optional[Callable[[Any], List[str]]] = None,
        filename_base: str = "Report",
        can_fix: bool = False,
        fix_callback: Optional[Callable] = None,
        selectable: bool = False,
        id_func: Optional[Callable[[Any], str]] = None,
        plan: Optional[dict] = None,
    ):
        self.success = success
        self.message = message
        self.items = items or []
        self.headers = headers or []
        self.row_func = row_func or (lambda x: [])
        self.filename_base = filename_base
        self.can_fix = can_fix
        self.fix_callback = fix_callback
        # When True, the fix/export prompt renders checkboxes and only the
        # checked rows are applied. ``id_func`` maps an item to its stable id.
        self.selectable = selectable
        self.id_func = id_func
        self.plan = plan

    def has_items(self) -> bool:
        """Check if result has items to export"""
        return len(self.items) > 0
