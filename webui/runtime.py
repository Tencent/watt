"""Headless-but-interactive runtime for the WebView product shell."""
from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from contextlib import ExitStack
from copy import copy
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from watt.core.history import get_history_store, record_operation
from watt.core.notification.config import NotificationConfigManager
from watt.core.notification.service import NotificationService
from watt.i18n import get_text, set_language
from watt.tools.execution_context import ToolExecutionContext, validate_execution_backend
from watt.tools.live_approval import LiveApproval, StalePreview
from watt.tools.manager import ToolManager
from watt.tools.panel_actions import PanelPolicy
from watt.tools.runtime_context import WwiseToolRuntime
from watt.tools.utils import ToolResult
from watt.webui.dialogs import WebDialogManager
from watt.webui.page_adapter import WebPage, apply_params_to_tool
from watt.webui.preview import PreviewSession
from watt.webui.settings_store import load_settings, save_settings


_log = logging.getLogger(__name__)


def _try_ui_step(description, callback, *args) -> None:
    """Best-effort UI and shutdown callbacks must not suppress the next cleanup."""
    try:
        callback(*args)
    except Exception:
        _log.warning("Could not %s", description, exc_info=True)


def _shell_result_preview(payload: dict[str, Any]) -> dict[str, Any]:
    """Bound large reports to the visible rows (RESULT_TABLE_LIMIT in shell.js)."""
    preview = dict(payload)
    preview.pop("wizard_manifest", None)
    items = payload["items"]
    preview.update(item_count=len(items), items=items[:300])
    return preview


class _Emitter:
    def __init__(self, callback):
        self._callback = callback

    def emit(self, *args: Any) -> None:
        self._callback(*args)


class WebRuntime(WwiseToolRuntime):
    """Owns WAAPI connection, tool manager, settings, and JS event push."""

    def __init__(self) -> None:
        self._window = None
        self._event_bus = None
        self._settings = load_settings()
        set_language(self._settings["lang"])
        self.auto_fix = False
        self.output_all = False
        self._cancel = False
        self._running = False
        self._run_lock = threading.Lock()
        self._worker_thread: Optional[threading.Thread] = None
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._current_tool = None
        self._tools: dict[str, Any] = {}
        self._log_lock = threading.Lock()
        self._eval_lock = threading.Lock()
        self._pending_logs: list[str] = []
        self._active_run: Optional[dict[str, Any]] = None
        self.connection_manager = None
        self._preview: Optional[PreviewSession] = None
        self._preview_lock = threading.Lock()
        self._last_tool_result: Optional[dict[str, Any]] = None
        self._result_seq = 0
        self.dialog_manager = WebDialogManager(self)
        self.notification = NotificationConfigManager()
        try:
            self.notification.apply_to_service(NotificationService.instance())
        except Exception:
            _log.warning("Could not apply notification settings", exc_info=True)

        self.context = self.build_tool_context(
            execution_mode="web",
            translator=self.translate,
            dialog_manager=self.dialog_manager,
            connection_lost_handler=self._handle_tool_connection_lost,
            info_bar_emitter=_Emitter(self._on_info_bar),
            debug_mode_getter=lambda: bool(self._settings.get("debug")),
            output_all_getter=lambda: self.output_all,
            auto_fix_getter=lambda: self.auto_fix,
            waapi_delay_getter=lambda: float(self._settings.get("waapi_delay") or 0.0),
        )
        self.manager = ToolManager(
            context=self.context,
            client=None,
            log_emitter=_Emitter(self._on_tool_log),
            progress_emitter=_Emitter(self._on_tool_progress),
            info_bar_emitter=_Emitter(self._on_info_bar),
        )
        self.manager.initialize()

    def attach_window(self, window) -> None:
        self._window = window

    def attach_event_bus(self, event_bus) -> None:
        self._event_bus = event_bus

    @property
    def is_shutdown(self) -> bool:
        return self._shutdown_done

    def can_prompt(self, recipients: tuple | None = None) -> bool:
        bus = self._event_bus
        if recipients is None and self._window is not None:
            return True
        return bus is not None and bus.has_subscribers(recipients)

    def shutdown(self) -> None:
        """Idempotent graceful teardown called on window close / app exit."""
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True

        self._window = None
        bus = self._event_bus
        self._event_bus = None
        if bus is not None:
            _try_ui_step("close event bus", bus.close)
        self._cancel = True
        _try_ui_step("cancel dialogs", self.dialog_manager.cancel_all)
        tool = self._current_tool
        if tool is not None:
            _try_ui_step("cancel tool", tool.cancel)
        worker = self._worker_thread
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            _try_ui_step("join worker", worker.join, 2.0)
        if self.connection_manager is not None:
            _try_ui_step("close Wwise connection", self.connection_manager.shutdown)
        _try_ui_step("stop notifications", lambda: NotificationService.instance().shutdown())
        if hasattr(self.manager, "dispose"):
            _try_ui_step("dispose tools", self.manager.dispose)

    def translate(self, key: str, *args: Any) -> str:
        try:
            text = get_text(key)
        except Exception:
            text = key
        if args:
            try:
                return text.format(*args)
            except Exception:
                return text
        return text

    def settings(self) -> dict[str, Any]:
        return dict(self._settings)

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        self._settings = save_settings(updates)
        set_language(self._settings["lang"])
        keys = sorted(str(key) for key in (updates or {}))
        self._record_operation(
            kind="settings",
            status="info",
            message=", ".join(keys) if keys else "settings",
            extra={"keys": keys},
        )
        return dict(self._settings)

    def is_connected(self) -> bool:
        manager = self.connection_manager
        if manager is None:
            return False
        return bool(manager.check_connection_alive(probe=False))

    def is_cancelled(self) -> bool:
        return self._cancel

    def is_running(self) -> bool:
        return self._running

    def _ensure_connection_manager(self):
        if self.connection_manager is not None:
            return self.connection_manager
        from watt.core.wapi.connection_manager import WapiConnectionManager

        self.connection_manager = WapiConnectionManager()
        try:
            self.connection_manager.connection_lost.connect(self._on_connection_lost)
        except Exception:
            _log.warning("Connection loss notifications could not be attached", exc_info=True)
        return self.connection_manager

    def connect_wwise(self, port: Optional[int] = None) -> dict[str, Any]:
        manager = self._ensure_connection_manager()
        timeout = int(self._settings.get("connect_timeout") or 30)
        try:
            client, error = manager.connect_with_result(timeout, port=port)
        except Exception as exc:
            client, error = None, str(exc)
        self.manager.update_client(manager.client)
        if client is not None:
            payload = self.connection_payload(client)
            if not payload["ok"]:
                return payload
            self.push_event("wwise_connection", payload)
            transport = str(payload.get("transport") or "").upper() or "?"
            endpoint = payload.get("endpoint") or ""
            self.push_log(self.translate("connect_transport_log", transport, endpoint))
            self._record_operation(
                kind="connect",
                status="success",
                project=payload.get("project") or "",
                message=f"{transport} {endpoint}",
                extra={"transport": transport, "endpoint": endpoint},
            )
            return payload
        fail_message = error or "连接失败，请确认 Wwise 已启动并启用 WAAPI"
        self._record_operation(kind="connect", status="failed", message=fail_message)
        return {
            "ok": False,
            "error": fail_message,
        }

    def scan_wwise_instances(self) -> dict[str, Any]:
        """Probe local WAAPI ports and list running Wwise editors."""
        from watt.core.wapi.discovery import scan_wwise_instances

        manager = self._ensure_connection_manager()
        try:
            instances = scan_wwise_instances()
        except Exception as exc:
            return {"ok": False, "error": str(exc), "instances": []}
        return {
            "ok": True,
            "instances": [item.as_dict() for item in instances],
            "preferred_port": manager.preferred_port,
        }

    def set_waapi_auto(self) -> dict[str, Any]:
        """Clear the pinned WAAPI port so connects auto-discover again."""
        manager = self._ensure_connection_manager()
        manager.set_preferred_port(None)
        return {"ok": True, "preferred_port": None}

    def disconnect_wwise(self) -> dict[str, Any]:
        project = ""
        try:
            if self.is_connected():
                project = self.get_project_name()
        except Exception:
            _log.debug("Project name unavailable during disconnect", exc_info=True)
        if self.connection_manager is not None:
            try:
                self.connection_manager.disconnect()
            except Exception as exc:
                # A disconnect hook can fail before or after releasing the client.
                self.manager.update_client(self.get_client())
                error = str(exc) or type(exc).__name__
                self._record_operation(kind="disconnect", status="failed", project=project, message=error)
                if self.get_client() is None:
                    self.push_event("wwise_connection", self.connection_payload())
                return {"ok": False, "error": error}
        self.manager.update_client(None)
        self._record_operation(kind="disconnect", status="info", project=project)
        payload = self.connection_payload()
        self.push_event("wwise_connection", payload)
        return payload

    def connection_payload(self, client=None) -> dict[str, Any]:
        if client is None:
            client = self.get_client()
        connected = client is self.get_client() and self.is_connected()
        selected = self.selected_objects() if connected else []
        manager = self.connection_manager
        transport = ""
        endpoint = ""
        if connected and manager is not None:
            transport = str(getattr(manager, "waapi_transport", "") or "")
            endpoint = str(getattr(manager, "waapi_endpoint", "") or "")
        payload = {
            "ok": connected,
            "connected": connected,
            "connection_id": manager.connection_id if connected and manager else None,
            "project": self.get_project_name() if connected else "",
            "wwise": self.get_wwise_version() if connected else "",
            "wwise_version": self.get_wwise_version() if connected else "",
            "transport": transport,
            "endpoint": endpoint,
            "selected": selected,
            "preferred_port": manager.preferred_port if manager is not None else None,
            "message": "已连接" if connected else "未连接 Wwise",
        }
        # Selection queries can finish after another request changes editors.
        if client is not self.get_client():
            return {"ok": False, "connected": False, "selected": [], "error": "Wwise 连接已变更"}
        return payload

    def selected_objects(self) -> list[dict[str, Any]]:
        client = self.get_client()
        if not client:
            return []
        try:
            result = client.call(
                "ak.wwise.ui.getSelectedObjects",
                {"options": {"return": ["id", "name", "path", "type"]}},
            )
            if isinstance(result, dict):
                return list(result.get("objects") or [])
        except Exception:
            _log.debug("Wwise selection unavailable", exc_info=True)
        return []

    def run_tool(self, tool_id: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        with self._run_lock:
            if self._running:
                return {"ok": False, "error": "already running"}
            self._running = True
        started = False
        try:
            tool = self._get_tool(tool_id)
            if tool is None:
                return {"ok": False, "error": f"unknown tool: {tool_id}"}
            params = dict(params or {})
            blocked = self._prepare_wwise_for_run(tool, tool_id, params)
            if blocked is not None:
                return blocked
            show_auto_fix = getattr(tool, "show_auto_fix", None)
            self.auto_fix = callable(show_auto_fix) and show_auto_fix() is True and params.get("auto_fix") is True
            params["auto_fix"] = self.auto_fix
            self.output_all = bool(params.get("output_all"))
            self._cancel = False
            tool.reset()
            page = WebPage(self)
            page.auto_clear_switch.setChecked(bool(params.get("auto_clear", True)))
            try:
                apply_params_to_tool(tool, params, self, page)
            except Exception as exc:
                # Plugins may reject a snapshot. Never run with the previous settings.
                return {"ok": False, "error": f"{tool_id}: {str(exc) or type(exc).__name__}"}
            self._current_tool = tool
            thread = threading.Thread(
                target=self._execute_worker,
                args=(tool, page, tool_id, params),
                daemon=True,
                name=f"watt-tool-{tool_id}",
            )
            self._worker_thread = thread
            self._begin_tool_history(tool, tool_id, params)
            thread.start()
            started = True
            return {"ok": True, "started": True}
        finally:
            if not started:
                with self._run_lock:
                    self._running = False

    def _prepare_wwise_for_run(
        self, tool: Any, tool_id: str, params: dict[str, Any]
    ) -> Optional[dict[str, Any]]:
        """Connect before execute. Return an error payload to abort, else None."""
        from watt.agent.errors import AgentError
        from watt.agent.request_validation import validate_target
        from watt.webui.catalog import execute_connect_policy

        already_tried = bool(params.pop("waapi_connect_tried", False))
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict):
            return {"ok": False, "error": "behavior must be an object."}
        if "target" in params:
            try:
                validate_target(params["target"])
            except AgentError as exc:
                return {"ok": False, "error": exc.message}
        # Only the worker can construct a checked-row request or replay a plan.
        # Browser requests must not discard a caller's restriction when mapping widgets.
        if (set(behavior) - {"backend", "apply_fix"} or behavior.get("apply_fix", False) is not False
                or any(key in params for key in ("selected_ids", "dry_run", "plan_id", "live_plan_id"))
                or not isinstance(params.get("tool_params", {}), dict)
                or "selected_ids" in params.get("tool_params", {})):
            return {"ok": False, "error": "Unsupported GUI restrictions. Choose targets and confirm in the preview."}
        if "backend" in behavior:
            try:
                validate_execution_backend(behavior, tool.get_cli_capabilities())
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if behavior["backend"] == "wwu":
                if params.get("auto_fix") or behavior.get("apply_fix") or behavior.get("recover"):
                    return {"ok": False, "error": self.translate("wwu_confirm_required")}
                return None
        if tool_id == "p4_asset_diff" and params.get("compare_mode") == "revisions":
            if params.get("mode", "scan") not in ("scan", "export", "history"):
                return {"ok": False, "error": tool.t("p4_asset_diff_history_actions")}
            return None
        requires_wwise = True
        checker = getattr(tool, "requires_wwise", None)
        if callable(checker):
            requires_wwise = bool(checker())
        prefers = False
        prefer_fn = getattr(tool, "prefers_wwise", None)
        if callable(prefer_fn):
            prefers = bool(prefer_fn())
        policy = execute_connect_policy(
            tool_id,
            str(params.get("mode") or ""),
            requires_wwise=requires_wwise,
            prefers_wwise=prefers,
        )
        if policy == "skip" or self.is_connected():
            return None
        if already_tried and policy == "try":
            return None
        self.push_log(self.translate("auto_connecting_log"))
        result = self.connect_wwise()
        if result.get("ok"):
            self.manager.configure_tool(tool)
            return None
        if policy == "require":
            return {
                "ok": False,
                "error": result.get("error") or "not connected",
            }
        self.push_log(self.translate("waapi_optional_fallback"))
        return None

    def stop_tool(self) -> dict[str, Any]:
        was_running = self._running
        self._cancel = True
        tool = self._current_tool
        errors = []
        try:
            self.dialog_manager.cancel_all()
        except Exception as exc:
            errors.append(f"dialog: {str(exc) or type(exc).__name__}")
        if tool is not None:
            try:
                tool.cancel()
            except Exception as exc:
                errors.append(f"tool: {str(exc) or type(exc).__name__}")
        if errors:
            error = " / ".join(errors)
            self.push_log(f"[Error] {error}\n")
            return {"ok": False, "error": error}
        if was_running:
            self.push_log(self.translate("cancelling_task"))
        return {"ok": True}

    def _tool_display_name(self, tool: Any, tool_id: str) -> str:
        name_key = getattr(tool, "name_key", "") or ""
        if name_key and hasattr(tool, "t"):
            try:
                return str(tool.t(name_key) or tool_id)
            except Exception:
                _log.debug("Tool display name fallback", exc_info=True)
        if name_key:
            return self.translate(name_key)
        return tool_id

    def _format_finish_log(self, tool_name: str, success: bool, message: str, elapsed: float) -> str:
        timestamp = datetime.now().strftime("%H:%M:%S")
        key = "task_log_success" if success else "task_log_failed"
        template = self.translate(key)
        try:
            if success:
                return template.format(
                    timestamp=timestamp, tool_name=tool_name, message=message, elapsed=elapsed
                )
            return template.format(timestamp=timestamp, tool_name=tool_name, message=message)
        except Exception:
            if success:
                return f"[{timestamp}] ✓ [{tool_name}] Task completed: {message} (elapsed: {elapsed:.1f}s)"
            return f"[{timestamp}] ✗ [{tool_name}] Task failed: {message}"

    @staticmethod
    def _gui_uses_run_path(tool: Any) -> bool:
        """Custom panels opt in separately from the shared result renderer."""
        return tool.supports_cli() and (
            getattr(type(tool), "_gui_renders_result", True) or
            getattr(type(tool), "_gui_uses_run", False)
        )

    @staticmethod
    def _gui_permission_policy(apply_fix: bool, *, allow_playback: bool = True):
        """GUI policy: interactive consent replaces CLI flags.

        Writes and filesystem access are allowed only when the run is not a
        dry-run (Auto Fix checked / apply_fix true). The loudness tool receives
        playback permission only for the Event approved in its current dialog.
        """
        from watt.agent.permissions import PermissionPolicy

        return PermissionPolicy(
            allow_write=True,
            allow_filesystem=True,
            allow_vcs=False,
            allow_playback=allow_playback,
            yes=True,
            dry_run=not apply_fix,
        )

    def _execute_worker(self, tool: Any, page: WebPage, tool_id: str, params: Optional[dict[str, Any]] = None) -> None:
        self._last_tool_result = None
        started = time.monotonic()
        request = params or {}
        result = None
        success, message, error = False, "Tool execution interrupted", ""
        try:
            result = self._run_gui_tool(tool, page, tool_id, request)
            success, message, error = self._worker_outcome(result)
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            message = f"Tool execution error: {error}"
            _try_ui_step("log tool error", self.push_log, f"[Error] Tool {tool_id}: {error}")
            if self._settings.get("debug"):
                _try_ui_step("log traceback", self.push_log, traceback.format_exc())
        finally:
            elapsed = max(0.0, time.monotonic() - started)
            try:
                _try_ui_step("log completion", self._log_completion, tool, tool_id, success, message, elapsed)
                _try_ui_step("reset progress", self.push_progress, 0, 0)
                self._finish_tool_history(success, error, message, elapsed)
                if tool_id == "platform_unrandomize":
                    _try_ui_step("publish platform preview", self._publish_platform_preview, request, result, success)
            finally:
                with self._run_lock:
                    self._current_tool = None
                    self._running = False
                done = {"tool_id": tool_id, "ok": success and not error, "error": error}
                _try_ui_step("publish completion", self.push_event, "tool_done", done)
                self._notify_finished(tool_id, error or ("" if success else message))

    def _log_completion(self, tool, tool_id, success, message, elapsed):
        name = self._tool_display_name(tool, tool_id)
        self.push_log(self._format_finish_log(name, success, message, elapsed))

    def _worker_outcome(self, result) -> tuple[bool, str, str]:
        plan = getattr(result, "plan", None)
        undo = plan.get("undo") if isinstance(plan, dict) else None
        if isinstance(undo, dict) and undo.get("status") == "close_unconfirmed":
            error = str(result.message or "Undo group close unconfirmed.")
            _try_ui_step(
                "publish undo error", self.push_event, "toast", {"type": "error", "title": "", "content": error}
            )
            return False, error, error
        if self._cancel:
            return False, "Task cancelled by user", ""
        success = bool(getattr(result, "success", True))
        fallback = "Task completed successfully" if success else "Task failed"
        return success, str(getattr(result, "message", "") or fallback), ""

    def _run_gui_tool(self, tool, page, tool_id, request):
        offline = (request.get("behavior") or {}).get("backend") == "wwu"
        if not offline and not self._gui_uses_run_path(tool):
            return tool.execute(page)

        # Each cleanup runs even if a plugin hook or another cleanup fails.
        with ExitStack() as cleanup:
            cleanup.callback(setattr, self.context, "_permission_policy", self.context.permission_policy)
            shell_renders = offline or getattr(type(tool), "_gui_renders_result", True)
            confirmed = offer_fix = False
            if shell_renders:
                params = self._merged_cli_params(tool, page, request)
                if tool_id == "check_loudness":
                    confirmed = self._prepare_playback(tool, params, page)
                    if confirmed is None:
                        return ToolResult(False, tool.t("check_loudness_cancelled"))
                else:
                    self.context._permission_policy = self._gui_permission_policy(bool(params["behavior"]["apply_fix"]))
                offer_fix = self._prepare_fix_offer(tool, tool_id, params, offline, cleanup)
            else:
                params = self._prepare_panel(tool, page, tool_id, request, cleanup)

            cleanup.callback(setattr, tool, "_headless_cancel_checker", None)
            tool._headless_cancel_checker = self.is_cancelled
            context = ToolExecutionContext.for_gui(
                self.context, page, params, log=self.push_log, is_cancelled=self.is_cancelled,
            )
            result = self._invoke_tool(tool, params, context, confirmed=confirmed)
            if tool_id == "file_drop_detect" and getattr(result, "success", False):
                self._publish_audio_inputs(result)
            if not shell_renders:
                return result
            if params["behavior"].get("backend") == "wwu":
                return self._review_wwu_plan(tool, result, params, page)
            self._render_tool_result(tool, result, offer_fix=offer_fix)
            if offer_fix:
                return self._offer_fix_or_export(tool, result, params, page)
            return result

    def _prepare_playback(self, tool, params, page) -> Optional[bool]:
        """None indicates a declined prompt. Only an explicit confirmation permits playback."""
        from .loudness import confirm_playback

        render = params["tool_params"].get("mode") == "render"
        if render:
            if not confirm_playback(self, tool, params, page):
                return None
            params["tool_params"]["confirm_playback"] = True
        self.context._permission_policy = self._gui_permission_policy(False, allow_playback=render)
        return render

    def _prepare_fix_offer(self, tool, tool_id, params, offline, cleanup):
        # Decide before scanning. A late connection cannot authorize an unbound preview.
        if offline or params["behavior"]["apply_fix"] or tool_id == "smart_reference_copy" or not self.can_prompt():
            return False
        event_actions = tool_id == "check_streaming" and params["tool_params"].get("event_actions", "off") != "off"
        if getattr(type(tool), "_cli_can_fix", False) and tool_id != "find_bank" and not event_actions:
            tool._live_approval = LiveApproval(tool, params)
            cleanup.callback(setattr, tool, "_live_approval", None)
        return True

    def _prepare_panel(self, tool, page, tool_id, request, cleanup):
        params = tool.build_params_from_gui(page)
        if tool_id == "smart_review_suite" and "target" in request:
            # Preserve explicit scope without importing the caller's write flags.
            params["target"] = request["target"]
            params["tool_params"].update(request.get("tool_params", {}))
        elif tool_id == "platform_unrandomize":
            # Let the read-only tool reject explicit write flags.
            params["behavior"].update(request.get("behavior") or {})
        policy = PanelPolicy(tool_id, request, params)
        cleanup.callback(self._close_panel, policy)
        self.context._permission_policy = policy
        return params

    def _close_panel(self, policy):
        policy.close()
        if self._active_run is not None:
            actions = list(policy.actions)
            self._active_run["panel_actions"] = actions
            self._active_run["confirmed"] = len(actions) > 1 or actions == ["apply"]

    def _publish_audio_inputs(self, result):
        from .audio_query import event_inputs

        plan = getattr(result, "plan", None) or {}
        if plan.get("backend") == "wwu" and plan.get("project_file"):
            self.push_event("audio_query_inputs", {
                "inputs": event_inputs(result.items or []),
                "project_file": plan["project_file"], "bank_file": plan.get("bank_file", ""),
            })

    def _publish_platform_preview(self, request, result, success):
        if (request.get("behavior") or {}).get("backend") == "wwu":
            return
        plan = getattr(result, "plan", None) or {}
        preview = None
        if (
            success
            and plan.get("backend") == "waapi"
            and plan.get("read_only")
            and request.get("mode", "scan") == "scan"
        ):
            preview = plan.get("wwu_preview")
        self.push_event("platform_wwu_preview", {
            "request_id": request.get("platform_request_id"), "preview": preview or {},
        })

    def _merged_cli_params(self, tool: Any, page: WebPage, params: Optional[dict[str, Any]]) -> dict[str, Any]:
        """Prefer shell ``_build_cli_params``, then fill GUI-only keys from widgets."""
        params = dict(params or {})
        cli_params = self._build_cli_params(tool, params)
        if tool.tool_id == "check_loudness":
            # Never replay a browser/history confirmation. Explicit mode requests
            # carry their own thresholds and must not inherit the legacy RMS widget.
            options = cli_params["tool_params"]
            options.pop("confirm_playback", None)
            if options.get("mode") != "render":
                options.setdefault("include_descendants", cli_params["behavior"].get("backend") != "wwu")
            cli_params["behavior"]["apply_fix"] = False
            return cli_params
        if tool.tool_id == "event_audio_query":
            # Query inputs are self-contained and never inherit a selected object or a fix flag.
            cli_params.pop("target", None)
            cli_params["behavior"]["apply_fix"] = False
            cli_params["behavior"].setdefault("backend", "waapi")
            return cli_params
        # Custom panels normally build their own online actions. The offline panel
        # supplies a complete request and must not import cached online scan state.
        bank_mapping = getattr(tool, "tool_id", "") == "find_bank"
        if cli_params["behavior"].get("backend") == "wwu" and (
            bank_mapping or not getattr(type(tool), "_gui_renders_result", True)
            or tool.tool_id in ("smart_reference_copy", "check_empty_structures")
            or (tool.tool_id == "check_mono" and (params.get("tool_params") or {}).get("recover_wav"))
        ):
            cli_params["behavior"]["apply_fix"] = False
            cli_params["tool_params"] = dict(params.get("tool_params") or {})
            if tool.tool_id == "check_empty_structures":
                rules = tool.build_params_from_gui(page)["tool_params"]
                rules.pop("structure_scope", None)
                rules.pop("event_scope", None)
                cli_params["tool_params"] = {**rules, **cli_params["tool_params"]}
            if tool.tool_id == "smart_review_suite":
                # Keep the user's rule switches. Saved Sound IDs define the
                # scope independently of the online selection/children controls.
                rules = tool.build_params_from_gui(page)["tool_params"]
                cli_params["tool_params"] = {
                    **rules, **cli_params["tool_params"], "include_selected": True, "include_children": False,
                }
            if bank_mapping and not params.get("target"):
                cli_params.pop("target", None)
            return cli_params
        # A failed widget read must reach the worker's error handler before it
        # can authorize a write using defaults in place of the user's choices.
        builder = getattr(tool, "build_params_from_gui", None)
        gui_params = builder(page) if callable(builder) else {}
        if not isinstance(gui_params, dict) or not isinstance(gui_params.get("tool_params", {}), dict):
            raise ValueError(f"{tool.tool_id}: invalid GUI parameters.")
        gui_tool_params = {
            key: value for key, value in gui_params.get("tool_params", {}).items() if self._is_cli_json_value(value)
        }
        cli_tool_params = dict(cli_params.get("tool_params") or {})
        if getattr(tool, "tool_id", "") == "check_positioning" and "content" in params:
            # The shell's "match" field is the match mode, whereas the CLI's
            # "match" is the name text. The widget adapter has mapped both.
            for field in ("match", "content", "pos"):
                cli_tool_params.pop(field, None)
        if tool.tool_id == "check_mono":
            if params.get("target_channels") in ("mono", "stereo"):
                cli_tool_params.pop("target_channels")  # Keep the numeric widget value and verify it below.
            if cli_params["behavior"].get("backend") == "wwu":
                gui_tool_params["include_descendants"] = False
        if getattr(tool, "tool_id", "") == "add_note":
            cli_tool_params.pop("position", None)  # Mapped to is_prefix by the adapter.
            cli_tool_params.pop("scope", None)
            if cli_params["behavior"].get("backend") == "wwu":
                # The online scope dropdown must not expand explicitly listed Sounds.
                gui_tool_params["include_descendants"] = False
        if getattr(tool, "tool_id", "") == "export_list":
            cli_tool_params.pop("export_format", None)  # The adapter emits format.
        if (tool.tool_id in ("check_bus", "check_concurrency")
                and cli_params["behavior"].get("backend") == "wwu"):
            # Scope widgets refer to the editor. Explicit offline options are
            # merged below and still undergo the tool's strict validation.
            for source in (gui_tool_params, cli_tool_params):
                source.pop("scope", None)
                source.pop("include_descendants", None)
        tool_params = {**gui_tool_params, **cli_tool_params, **(params.get("tool_params") or {})}

        cli_target = cli_params.get("target") if isinstance(cli_params.get("target"), dict) else {"mode": "selection"}
        gui_target = gui_params.get("target") if isinstance(gui_params.get("target"), dict) else {}
        if isinstance(params.get("target"), dict):
            target = dict(cli_target)
        elif gui_target.get("mode"):
            target = {**cli_target, **gui_target}
        else:
            target = dict(cli_target)

        cli_fix = bool((cli_params.get("behavior") or {}).get("apply_fix"))
        gui_fix = bool((gui_params.get("behavior") or {}).get("apply_fix"))
        tool_id = getattr(tool, "tool_id", "")
        if tool_id == "scan_unreferenced" and "target" not in params:
            target = {"mode": "project"}
        if tool_id == "smart_reference_copy":
            # A scan must never inherit write access from a previous tool,
            # stale widgets, or a nested execute_copy parameter.
            apply_fix = params.get("mode") == "apply" and params.get("execute_copy") is True
            tool_params.pop("execute_copy", None)
        elif tool_id == "find_bank":
            apply_fix = gui_fix and tool_params.get("select_in_wwise") is True
        else:
            show_auto_fix = getattr(tool, "show_auto_fix", None)
            apply_fix = bool(callable(show_auto_fix) and show_auto_fix() and (cli_fix or gui_fix))
        event_preview = getattr(tool, "tool_id", "") == "check_streaming" and tool_params.get("event_actions") in (
            "all",
            "play",
        )
        if cli_params["behavior"].get("backend") == "wwu" or event_preview:
            # Public shell requests always enter the WWU preview. Only its confirmation can commit.
            apply_fix = False
        if tool_id == "check_mono":
            self._check_channel_choice(params, gui_tool_params, apply_fix)
            tool_params.pop("channels", None)  # The legacy selector is now represented by target_channels.

        return {
            "target": target,
            "tool_params": tool_params,
            "behavior": {**cli_params["behavior"], "apply_fix": apply_fix},
            "output": cli_params.get("output") or {},
        }

    @staticmethod
    def _check_channel_choice(params, gui_tool_params, apply_fix):
        nested = params.get("tool_params") or {}
        if ("convert_mode" in params and "convert_mode" in nested
                and params["convert_mode"] != nested["convert_mode"]):
            raise ValueError("check_mono: conflicting convert_mode values.")

        has_widget_input = "target_channels" in params or "channels" in params
        if not has_widget_input and "target_channels" not in nested:
            if apply_fix or "channels" in nested:
                raise ValueError("check_mono: select target_channels before enabling automatic conversion.")
            return

        def channel_count(value, *, legacy=False):
            if legacy and type(value) is int and value == 0:
                return 1  # Legacy zero-based mono control.
            if value in ("mono", "stereo"):
                return 1 if value == "mono" else 2
            return value

        # A nested-only CLI request has no corresponding widget selection.
        values = [gui_tool_params.get("target_channels")] if has_widget_input else []
        if "target_channels" in params:
            values.append(channel_count(params["target_channels"]))
        if "target_channels" in nested:
            values.append(nested["target_channels"])
        for fields in (params, nested):
            if "channels" in fields:
                values.append(channel_count(fields["channels"], legacy=True))
        if any(type(value) is not int or value not in (1, 2) or value != values[0] for value in values):
            raise ValueError("check_mono: invalid or conflicting target_channels. Select the channel count again.")

    @staticmethod
    def _is_cli_json_value(value: Any) -> bool:
        if value is None or isinstance(value, (str, int, float, bool)):
            return True
        if isinstance(value, list):
            return all(WebRuntime._is_cli_json_value(item) for item in value)
        if isinstance(value, dict):
            return all(isinstance(key, str) and WebRuntime._is_cli_json_value(item) for key, item in value.items())
        return False

    def _build_cli_params(self, tool: Any, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Map Web shell flat params to the CLI ``{target, tool_params, behavior, output}`` shape.

        Called from ``_execute_worker`` for ``_gui_renders_result`` tools. ``tool`` is
        accepted so callers can read schema/capabilities without a signature change.
        """
        params = dict(params or {})
        reserved = {
            "auto_fix",
            "output_all",
            "auto_clear",
            "waapi_connect_tried",
            "mode",
            "target",
            "tool_params",
            "behavior",
            "output",
            "timeout_sec",
        }

        apply_fix = params.get("auto_fix")
        if apply_fix is None:
            apply_fix = self.auto_fix

        output_all = params.get("output_all")
        if output_all is None:
            output_all = self.output_all

        raw_target = params.get("target")
        target = dict(raw_target) if isinstance(raw_target, dict) else {"mode": "selection"}

        tool_params: dict[str, Any] = {}
        existing_tool_params = params.get("tool_params")
        if isinstance(existing_tool_params, dict):
            tool_params.update(existing_tool_params)
        for key, value in params.items():
            if key in reserved:
                continue
            tool_params[key] = value

        behavior = {"apply_fix": bool(apply_fix)}
        if "backend" in (params.get("behavior") or {}):
            behavior["backend"] = params["behavior"]["backend"]

        return {
            "target": target,
            "tool_params": tool_params,
            "behavior": behavior,
            "output": {"all": bool(output_all), "output_all": bool(output_all)},
        }

    def _render_tool_result(self, tool: Any, result: Any, *, offer_fix: bool = True) -> None:
        """Push a ToolResult to the Web shell as a ``tool_result`` event.

        Called from ``_execute_worker`` for ``_gui_renders_result`` tools.
        Uses a dedicated event name so legacy dialogs stay unchanged.
        """
        if result is None:
            return
        offline = (getattr(result, "plan", None) or {}).get("backend") == "wwu"
        if offline:
            from .wwu_review import report_table
            result = report_table(tool.tool_id, result)
        items = getattr(result, "items", None) or []
        headers = getattr(result, "headers", None) or []
        # Suppress the report modal while the worker owns confirmation.
        can_fix = offer_fix and bool(getattr(result, "can_fix", False))
        if not items or not (can_fix or headers):
            return

        from watt.agent.schemas import serialize_table_row

        # Keep all rows for export. Only the browser preview is size limited.
        tool_id = getattr(tool, "tool_id", None)
        if tool_id == "check_loudness":
            from .loudness import localize_report
            result = copy(result)
            localize_report(tool, result)
        self._result_seq += 1
        payload = {
            "run_id": self._result_seq,
            "tool_id": tool_id,
            "success": bool(result.success),
            "message": result.message,
            "headers": list(result.headers),
            "items": [serialize_table_row(result, item) for item in items],
            "can_fix": can_fix,
            "filename_base": getattr(result, "filename_base", None) or "Report",
        }
        if tool_id == "export_list":
            payload["export_format"] = getattr(tool, "export_format", "csv")
        if tool_id in ("event_audio_query", "find_bank"):
            from .audio_query import report_links
            payload.update(report_links(tool_id, items, getattr(result, "plan", None) or {}))
        if offline and tool_id == "smart_reference_copy" and isinstance(result.plan.get("wizard"), dict):
            from itertools import islice
            from .reference_wizard import choices, has_manifest
            payload["wizard_choices"] = list(islice(choices(result.plan), 100))
            if result.success and has_manifest(result.plan):
                payload["has_manifest"] = True
                payload["wizard_manifest"] = result.plan["manifest"]
        # A historical report can only be viewed or exported, even if the live preview was fixable.
        self._last_tool_result = {**payload, "can_fix": False}
        event = _shell_result_preview(payload)
        event["payload_json"] = json.dumps(event, default=str)
        self.push_event("tool_result", event)

    def last_tool_result(self, run_id: Optional[int] = None) -> Optional[dict[str, Any]]:
        """Most recent rendered ``tool_result`` payload (for shell export).

        When ``run_id`` is given, only return the payload if it matches —
        prevents exporting a newer result than the one the user is viewing.
        """
        payload = self._last_tool_result
        if not payload or not payload.get("items"):
            return None
        if run_id is not None and payload.get("run_id") != run_id:
            return None
        return payload

    def last_tool_result_json(self, run_id: Optional[int] = None) -> Optional[str]:
        """JSON string of ``last_tool_result`` so Edge js_api keeps nested lists."""
        payload = self.last_tool_result(run_id)
        if not payload:
            return None
        return json.dumps(_shell_result_preview(payload), default=str)

    def _review_wwu_plan(self, tool: Any, result: Any, cli_params: dict[str, Any], page: Any) -> Any:
        """Show every planned file edit before submitting the exact preview with its plan ID."""
        plan = getattr(result, "plan", None) or {}
        if (self.can_prompt() and getattr(type(tool), "_cli_wwu_can_fix", False)
                and plan.get("backend") == "wwu" and result.success and result.can_fix
                and plan.get("plan_id") and plan.get("project_file") and not plan.get("truncated")
                and not self.is_cancelled()):
            from .wwu_review import confirm_plan
            confirmed, selected = confirm_plan(self, tool.tool_id, plan, page)
            if confirmed and not self.is_cancelled():
                approved = {**cli_params, "behavior": {**cli_params["behavior"], "plan_id": plan["plan_id"]}}
                return self._rerun_with_apply(tool, approved, page, selected_ids=selected)
        self._render_tool_result(tool, result, offer_fix=False)
        return result

    def _offer_fix_or_export(self, tool: Any, result: Any, cli_params: dict[str, Any], page: Any) -> Any:
        """Apply or export only from the current worker's confirmation dialog."""
        if result is None or not self.can_prompt():
            return result
        if not result.success or not bool(getattr(result, "can_fix", False)):
            return result
        items = getattr(result, "items", None) or []
        if not items:
            return result
        manager = self.dialog_manager
        if manager is None or not getattr(manager, "interactive", False):
            return result
        if not hasattr(manager, "show_fix_or_export_dialog"):
            return result

        row_func = getattr(result, "row_func", None)

        def format_item(item: Any) -> str:
            if callable(row_func):
                try:
                    cells = row_func(item)
                    if isinstance(cells, (list, tuple)):
                        return " | ".join(str(cell) for cell in cells if str(cell))
                except Exception:
                    _log.debug("Cannot format the plugin result row", exc_info=True)
            if isinstance(item, dict):
                for key in ("name", "group", "path", "id"):
                    value = item.get(key)
                    if value:
                        return str(value)
            return str(item)

        tool_name = self._tool_display_name(tool, str(getattr(tool, "tool_id", "") or ""))
        selectable = bool(getattr(result, "selectable", False))
        id_func = getattr(result, "id_func", None)
        dialog_kwargs: dict[str, Any] = dict(
            title=self.translate("dialog_result_title", tool_name),
            content=str(getattr(result, "message", "") or ""),
            items=list(items),
            item_formatter=format_item,
            max_display=10,
            page=page,
        )
        if selectable and callable(id_func):
            dialog_kwargs["selectable"] = True
            dialog_kwargs["item_id"] = id_func
        choice = manager.show_fix_or_export_dialog(**dialog_kwargs)
        selected_ids: Optional[list[str]] = None
        if isinstance(choice, dict):
            raw_ids = choice.get("selected_ids")
            if isinstance(raw_ids, (list, tuple)):
                selected_ids = [str(value) for value in raw_ids]
            choice = str(choice.get("choice") or "cancel")
        else:
            choice = str(choice or "cancel")
        if self._cancel or self.is_cancelled():
            return result
        if selected_ids is not None and not selected_ids:
            # 勾选模式下用户清空了所有行：视为放弃修复/导出
            return result
        if choice == "export" and hasattr(manager, "show_csv_export_dialog"):
            export_items = list(items)
            if selected_ids is not None and callable(id_func):
                picked = set(selected_ids)
                export_items = [
                    item for item in export_items
                    if self._item_matches_selection(item, id_func, picked)
                ]
            manager.show_csv_export_dialog(
                title=self.translate("save_report"),
                default_filename=getattr(result, "filename_base", None) or "Report",
                headers=list(getattr(result, "headers", None) or []),
                items=export_items,
                row_func=row_func,
                page=page,
            )
            return result
        if choice != "fix":
            return result
        approval = getattr(tool, "_live_approval", None)
        if isinstance(approval, LiveApproval):
            allowed = {str(id_func(row)) for row in items} if selectable and callable(id_func) else set()
            checked = {**cli_params, "behavior": {**cli_params["behavior"], "selected_ids": selected_ids}}
            approval.confirm(checked, allowed)
        return self._rerun_with_apply(tool, cli_params, page, selected_ids=selected_ids)

    @staticmethod
    def _item_matches_selection(item: Any, id_func: Any, picked: set[str]) -> bool:
        try:
            return str(id_func(item)) in picked
        except Exception:
            return False

    def _rerun_with_apply(
        self, tool: Any, cli_params: dict[str, Any], page: Any, selected_ids: Optional[list[str]] = None
    ) -> Any:
        """Re-run the same CLI params with apply_fix so the confirmed plan is written."""
        apply_params = dict(cli_params or {})
        behavior = dict(apply_params.get("behavior") or {})
        behavior["apply_fix"] = True
        if selected_ids is not None:
            behavior["selected_ids"] = list(selected_ids)
        apply_params["behavior"] = behavior
        approval = getattr(tool, "_live_approval", None)
        if isinstance(approval, LiveApproval):
            approval.params = apply_params
        policy = self._gui_permission_policy(True)
        previous_policy = getattr(self.context, "_permission_policy", None)
        previous_auto_fix = self.auto_fix
        self.auto_fix = True
        self.context._permission_policy = policy
        try:
            context = ToolExecutionContext.for_gui(
                self.context, page, apply_params, log=self.push_log, is_cancelled=self.is_cancelled,
            )
            applied = self._invoke_tool(tool, apply_params, context, confirmed=True)
            if isinstance(approval, LiveApproval) and not approval.verified and getattr(applied, "success", False):
                raise StalePreview()
            if behavior.get("backend") == "wwu":
                self._render_tool_result(tool, applied, offer_fix=False)
            else:
                self._render_tool_result(tool, applied)
            return applied
        finally:
            self.auto_fix = previous_auto_fix
            self.context._permission_policy = previous_policy

    def _get_tool(self, tool_id: str):
        if tool_id in self._tools:
            tool = self._tools[tool_id]
            self.manager.configure_tool(tool)
            return tool
        tool = self.manager.create_execution_tool(tool_id)
        if tool is not None:
            self._tools[tool_id] = tool
        return tool

    def _notify_finished(self, tool_id: str, error: str) -> None:
        if not self.notification.enabled:
            return
        try:
            service = NotificationService.instance()
            title = f"WATT · {tool_id}"
            content = error or "Finished"
            if self.notification.verbose:
                with self._log_lock:
                    tail = "\n".join(self._pending_logs[-20:])
                content = f"{content}\n{tail}"
            service.send(title, content)
        except Exception:
            _log.warning("Could not send the completion notification", exc_info=True)

    def _record_operation(self, **fields: Any) -> None:
        try:
            record_operation(**fields)
        except Exception:
            _log.warning("Could not record the operation", exc_info=True)

    def _invoke_tool(self, tool, params, context, *, confirmed=False):
        """Capture the request actually invoked, including an approved second run."""
        # Only the worker owns the current operation. Logging can append to its
        # separate lines list concurrently, and embedded callers may omit history.
        active = getattr(self, "_active_run", None)
        if active is not None:
            # Clear the preview before dispatch so a thrown apply cannot inherit its success.
            active["result"] = None
            active["confirmed"] = confirmed
            try:
                active["params"] = get_history_store().sanitize_params(params)
            except Exception:
                active["params"] = {}
        result = tool.run(params, context)
        approval = getattr(tool, "_live_approval", None)
        if isinstance(approval, LiveApproval):
            approval.record(result)
        if active is not None:
            active["result"] = result
        return result

    @staticmethod
    def _history_outcome(active, store, lines):
        """Keep the history index compact and put overflow evidence in the per-run log."""
        if "confirmed" not in active:
            return {}
        result = active.get("result")
        extra = {"confirmed": active["confirmed"], "tool_success": getattr(result, "success", None),
                 "items": len(getattr(result, "items", None) or [])}
        if "panel_actions" in active:
            extra["panel_actions"] = active["panel_actions"]
        plan = getattr(result, "plan", None)
        if not isinstance(plan, dict):
            return extra
        keys = ("backend", "project_file", "plan_id", "transaction", "recovery", "verification",
                "undo", "summary", "conversion_summary", "deletions", "created", "moved", "failed_groups")
        evidence = store.sanitize_params({key: plan[key] for key in keys if key in plan})
        verification = evidence.get("verification") or {}
        for section, key in ((verification, "details"), (evidence, "deletions")):
            rows = section.get(key) if isinstance(section, dict) else None
            if isinstance(rows, list) and len(rows) > 300:
                full = {"verification": section} if key == "details" else {key: rows}
                lines.append(json.dumps(full, ensure_ascii=False, default=str))
                section.update({f"total_{key}": len(rows), key: rows[:300], "truncated": True})
        extra["plan"] = evidence
        return extra

    def _begin_tool_history(self, tool: Any, tool_id: str, params: dict[str, Any]) -> None:
        try:
            store = get_history_store()
            if (params.get("behavior") or {}).get("backend") == "wwu":
                project = Path((params.get("tool_params") or {}).get("project_file") or "").stem
            else:
                project = self.get_project_name() if self.is_connected() else ""
            with self._log_lock:
                self._active_run = {
                    "id": store.make_id(),
                    "tool_id": tool_id,
                    "tool_name": self._tool_display_name(tool, tool_id),
                    "project": project,
                    "params": store.sanitize_params(params),
                    "started": time.time(),
                    "lines": [],
                }
        except Exception:
            _log.warning("Could not begin tool history", exc_info=True)
            with self._log_lock:
                self._active_run = None

    def _finish_tool_history(
        self, success: bool, error: str, message: str, elapsed: float
    ) -> None:
        try:
            with self._log_lock:
                active = self._active_run
                self._active_run = None
            if not active:
                return
            store = get_history_store()
            lines = [str(line) for line in (active.get("lines") or [])]
            extra = self._history_outcome(active, store, lines)
            record_id = str(active.get("id") or "")
            log_file = store.write_log(record_id, lines) if record_id else ""
            if self._cancel:
                status = "cancelled"
            elif success and not error:
                status = "success"
            else:
                status = "failed"
            store.append(
                {
                    "id": record_id,
                    "ts": active.get("started"),
                    "ts_end": time.time(),
                    "kind": "tool_run",
                    "tool_id": active.get("tool_id") or "",
                    "tool_name": active.get("tool_name") or "",
                    "project": active.get("project") or "",
                    "params": active.get("params") or {},
                    "status": status,
                    "message": message or error,
                    "elapsed": elapsed,
                    "log_file": log_file,
                    "log_lines": len(lines),
                    "extra": extra,
                }
            )
        except Exception:
            _log.warning("Could not finish tool history", exc_info=True)

    def _publish_bus(self, payload: dict[str, Any]) -> None:
        bus = self._event_bus
        if bus is None:
            return
        try:
            bus.publish(payload)
        except Exception:
            _log.debug("Web event could not be delivered", exc_info=True)

    def push_log(self, message: str) -> None:
        text = str(message)
        with self._log_lock:
            self._pending_logs.append(text)
            if len(self._pending_logs) > 4000:
                self._pending_logs = self._pending_logs[-2000:]
            active = self._active_run
            if active is not None:
                lines = active.setdefault("lines", [])
                lines.append(text)
                if len(lines) > 2000:
                    active["lines"] = lines[-2000:]
        self._eval(f"window.wattOnLog && window.wattOnLog({json.dumps(text)})")
        self._publish_bus({"kind": "log", "message": text})

    def drain_logs(self) -> list[str]:
        with self._log_lock:
            lines = list(self._pending_logs)
            self._pending_logs.clear()
            return lines

    def push_progress(self, current: int, total: int) -> None:
        self._eval(
            f"window.wattOnProgress && window.wattOnProgress({int(current)}, {int(total)})"
        )
        self._publish_bus({"kind": "progress", "current": int(current), "total": int(total)})

    def push_event(self, name: str, payload: Any = None) -> None:
        self._eval(
            f"window.wattOnEvent && window.wattOnEvent({json.dumps(name)}, {json.dumps(payload, default=str)})"
        )
        self._publish_bus({"kind": "event", "name": name, "payload": payload})

    def show_dialog(self, payload: dict[str, Any]) -> tuple | None:
        """Return the SSE recipients, or None for a native WebView dialog."""
        if self._window is not None:
            self._eval(f"window.wattOnDialog && window.wattOnDialog({json.dumps(payload, default=str)})")
            return None
        bus = self._event_bus
        return bus.publish({"kind": "dialog", "payload": payload}) if bus is not None else ()

    def dialog_respond(self, dialog_id: str, value: Any) -> bool:
        return self.dialog_manager.respond(str(dialog_id), value)

    def _on_tool_log(self, message: str, page=None) -> None:
        self.push_log(message)

    def _on_tool_progress(self, current: int, total: int, page=None) -> None:
        self.push_progress(current, total)

    def _on_info_bar(self, *args: Any) -> None:
        bar_type = args[0] if args else "info"
        title = args[1] if len(args) > 1 else ""
        content = args[2] if len(args) > 2 else ""
        self.push_event("toast", {"type": bar_type, "title": title, "content": content})

    def _handle_tool_connection_lost(self, reason: str = "") -> None:
        """Report a lost WAAPI connection to the manager so it can notify the UI."""
        manager = self.connection_manager
        if manager is not None:
            manager.handle_connection_lost(reason)
            return
        self._on_connection_lost(reason)

    def _on_connection_lost(self, reason: str = "") -> None:
        self.manager.update_client(None)
        self.push_log(self.translate("waapi_connection_lost_log", str(reason or "")[:100]))
        self.push_event("connection_lost", {"reason": str(reason or "")})

    def _eval(self, script: str) -> None:
        window = self._window
        if window is None:
            return
        try:
            with self._eval_lock:
                # run_js injects the statement as-is. evaluate_js wraps it in
                # eval("...") + stringify, which Edge can fail on nested payloads.
                run_js = getattr(window, "run_js", None)
                if callable(run_js):
                    run_js(script)
                else:
                    window.evaluate_js(script)
        except Exception:
            _log.debug("Window script could not be delivered", exc_info=True)

    def preview_session(self, connection_id: Optional[int] = None) -> Optional[PreviewSession]:
        """Bind once before dispatch. Never hold the lock across a WAAPI call."""
        if not self.is_connected():
            return None
        with self._preview_lock:
            if self._shutdown_done:
                return None
            if self._preview is None or not self._preview.active:
                manager = self.connection_manager
                client = manager.client
                if client is None:
                    return None
                session = PreviewSession(client, manager.connection_id, self.push_event)
                if not manager.on_client_detach(client, session.connection_id, session.detach):
                    return None
                self._preview = session
            if connection_id is not None and connection_id != self._preview.connection_id:
                return None
            return self._preview
