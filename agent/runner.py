"""Headless tool discovery and execution for WATT CLI/Agent mode."""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any, Callable

from watt.agent.actions import PermissionProbe, catalog, execution_backends, resolve
from watt.agent.details import compact, use_details, verify_review
from watt.agent.errors import AgentError, ExitCode
from watt.agent.guidance import describe_task, task_label
from watt.agent.request_validation import validate_envelope, validate_scope
from watt.agent.runtime import AgentRuntime
from watt.agent.schemas import DEFAULT_ITEM_LIMIT, serialize_tool_result, serialize_value
from watt.tools.execution_context import ToolExecutionContext, validate_execution_backend
from watt.tools.live_approval import LiveApproval, StalePreview, supports_live_plan
from watt.tools.threading import ToolExecutionError
from watt.tools.utils import ToolWaapiHelper

# Stable token when --apply / behavior.apply_fix is dropped because can_fix is false.
APPLY_IGNORED_REASON_CANNOT_FIX = "can_fix=false"


def _is_waapi_connection_lost(exc: BaseException) -> bool:
    """True when *exc* (or its cause chain) matches ToolWaapiHelper disconnect signals."""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if ToolWaapiHelper._is_connection_lost_error(current, current):
            return True
        debug = getattr(current, "debug_message", None)
        if isinstance(debug, str) and ToolWaapiHelper._is_connection_lost_error(current, debug):
            return True
        current = current.__cause__ or current.__context__
    return False


def _waapi_connect_failed(tool_id: str, exc: BaseException) -> AgentError:
    return AgentError(
        "WAAPI_CONNECT_FAILED",
        f"WAAPI connection lost while running '{tool_id}': {exc}",
        ExitCode.WAAPI_CONNECT_FAILED,
        recoverable=True,
        hint="Start Wwise Authoring with WAAPI enabled, then retry. `doctor` reports waapi_connected.",
    )


class HeadlessToolRunner:
    """Runs registered WATT tools without GUI pages."""

    def __init__(self, runtime: AgentRuntime):
        self.runtime = runtime

    def list_tools(self, *, compact: bool = False) -> list[dict[str, Any]]:
        """Return all registered tools with CLI support metadata."""
        registry = self.runtime.manager.registry
        tools: list[dict[str, Any]] = []
        for tool_id in registry.get_tool_ids():
            metadata = registry.get_metadata(tool_id)
            tool = self.runtime.manager.create_execution_tool(tool_id)
            capabilities = self._safe_capabilities(tool)
            raw_name = metadata.display_name if metadata else tool_id
            raw_desc = metadata.description if metadata else ""
            if compact:
                tools.append({
                    "tool_id": tool_id,
                    "display_name": self.runtime.translate(raw_name) if raw_name else tool_id,
                    "category": metadata.category if metadata else "general",
                    "order": metadata.order if metadata else 999,
                    "cli_supported": bool(capabilities.get("cli_supported", False)),
                    "task": task_label(tool_id) or self.runtime.translate(raw_desc),
                    "backends": execution_backends(capabilities),
                    "read_only": bool(capabilities.get("read_only", False)),
                    "can_fix": bool(capabilities.get("can_fix", False)),
                    "wwu_can_fix": bool(capabilities.get("wwu_can_fix", False)),
                    "supports_targets": list(capabilities.get("supports_targets") or []),
                })
            else:
                tools.append({
                    "tool_id": tool_id,
                    "display_name": self.runtime.translate(raw_name) if raw_name else tool_id,
                    "description": self.runtime.translate(raw_desc) if raw_desc else "",
                    "task": task_label(tool_id) or self.runtime.translate(raw_desc),
                    "backends": execution_backends(capabilities),
                    "category": metadata.category if metadata else "general",
                    "order": metadata.order if metadata else 999,
                    "source": metadata.source if metadata else "builtin",
                    "cli_supported": bool(capabilities.get("cli_supported", False)),
                    "cli_capabilities": capabilities,
                })
        tools.sort(key=lambda item: (item.get("category", ""), item.get("order", 999), item.get("tool_id", "")))
        if compact:
            for item in tools:
                item.pop("order", None)
        return tools

    @staticmethod
    def _summarize_tool_params(param_schema: dict[str, Any]) -> dict[str, Any]:
        tp = ((param_schema or {}).get("properties") or {}).get("tool_params")
        if not isinstance(tp, dict):
            return {}
        props = tp.get("properties") or {}
        required = set(tp.get("required") or [])
        summary: dict[str, Any] = {}
        for name, spec in props.items():
            if not isinstance(spec, dict):
                continue
            entry: dict[str, Any] = {}
            if "type" in spec:
                entry["type"] = spec["type"]
            if "enum" in spec:
                entry["enum"] = spec["enum"]
            if "default" in spec:
                entry["default"] = spec["default"]
            if name in required:
                entry["required"] = True
            summary[name] = entry
        return summary

    def describe_tool(
        self, tool_id: str, params: dict[str, Any] | None = None, *, compact: bool = False
    ) -> dict[str, Any]:
        """Return metadata, CLI capabilities, and parameter schema for one tool."""
        registry = self.runtime.manager.registry
        metadata = registry.get_metadata(tool_id)
        if not metadata:
            raise AgentError(
                "TOOL_NOT_FOUND",
                f"Tool '{tool_id}' is not registered.",
                ExitCode.TOOL_UNSUPPORTED,
                recoverable=False,
            )
        tool = self.runtime.manager.create_execution_tool(tool_id)
        if tool is None:
            raise AgentError(
                "TOOL_NOT_FOUND",
                f"Tool '{tool_id}' could not be instantiated.",
                ExitCode.TOOL_UNSUPPORTED,
                recoverable=False,
            )
        capabilities = self._safe_capabilities(tool)
        from watt.agent.cli import cli_prog, format_run_command

        example = capabilities.get("usage_example") or {}
        supported = bool(tool.supports_cli())
        contract = catalog(tool_id, capabilities, lambda p, probe: self._require_permissions_before_connection(
            tool_id, tool, p, capabilities, policy=probe))
        if params is not None:
            if not supported:
                raise AgentError("TOOL_UNSUPPORTED", "This tool requires the GUI.", ExitCode.TOOL_UNSUPPORTED)
            validate_envelope(params)
            params = verify_review(tool_id, params)
            params = {**params, "behavior": dict(params.get("behavior", {}))}
            probe = PermissionProbe()
            extra = self._preflight(tool_id, tool, params, capabilities, policy=probe)
            contract["resolved"] = {**resolve(tool_id, capabilities, params, probe), **extra}
        serialized_schema = serialize_value(tool.get_param_schema())
        command = (
            format_run_command(tool_id, example, requires_vcs=bool(capabilities.get("requires_vcs")))
            if supported else None
        )
        write_recipe = capabilities.get("write_recipe") or capabilities.get("unsupported_reason") or ""
        if compact:
            actions_brief = [
                {
                    "name": a.get("name"),
                    "backend": a.get("backend"),
                    "selector": a.get("selector"),
                    "scope": a.get("scope"),
                    "requires_wwise": a.get("requires_wwise"),
                    **({"approval": a["approval"]} if a.get("approval") else {}),
                    "operation": a.get("operation"),
                    "effects": a.get("effects"),
                    "flags": a.get("flags"),
                }
                for a in (contract.get("actions") or [])
                if isinstance(a, dict)
            ]
            compact_out: dict[str, Any] = {
                "tool_id": tool_id,
                "display_name": self.runtime.translate(metadata.display_name) if metadata.display_name else tool_id,
                "cli_supported": supported,
                "backends": execution_backends(capabilities),
                **describe_task(tool_id),
                "read_only": bool(capabilities.get("read_only", False)),
                "can_fix": bool(capabilities.get("can_fix", False)),
                "wwu_can_fix": bool(capabilities.get("wwu_can_fix", False)),
                "supports_targets": list(capabilities.get("supports_targets") or []),
                "write_recipe": write_recipe,
                "example_command": command,
                "example_params": example,
                "tool_params": self._summarize_tool_params(serialized_schema),
                "actions": actions_brief,
            }
            if "resolved" in contract:
                compact_out["resolved"] = contract["resolved"]
            return compact_out
        return {
            "action_contract": contract,
            "backends": execution_backends(capabilities),
            **describe_task(tool_id),
            "tool_id": tool_id,
            "display_name": self.runtime.translate(metadata.display_name) if metadata.display_name else tool_id,
            "description": self.runtime.translate(metadata.description) if metadata.description else "",
            "help_key": metadata.help_key,
            "category": metadata.category,
            "order": metadata.order,
            "author": metadata.author,
            "version": metadata.version,
            "source": metadata.source,
            "cli_supported": supported,
            "cli_capabilities": capabilities,
            "param_schema": serialized_schema,
            "cli_usage": {
                "command": command,
                "params": example,
                "write_recipe": write_recipe,
                "help": f"{cli_prog()} tools describe {tool_id}",
            },
        }

    def run_tool(
        self, tool_id: str, params: dict[str, Any] | None = None, *,
        acquire_waapi_lock: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a tool and return serialized result data."""
        params = {} if params is None else params
        if not isinstance(params, dict):
            raise AgentError(
                "PARAM_ERROR",
                "Tool params must be a JSON object.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
            )

        tool = self.runtime.manager.create_execution_tool(tool_id)
        if tool is None:
            raise AgentError(
                "TOOL_NOT_FOUND",
                f"Tool '{tool_id}' is not registered.",
                ExitCode.TOOL_UNSUPPORTED,
                recoverable=False,
            )

        capabilities = self._safe_capabilities(tool)
        if not tool.supports_cli():
            reason = capabilities.get("unsupported_reason") or "This tool does not support CLI execution."
            from watt.agent.cli import cli_prog

            raise AgentError(
                "TOOL_UNSUPPORTED",
                f"Tool '{tool_id}' does not support CLI execution. {reason}",
                ExitCode.TOOL_UNSUPPORTED,
                recoverable=False,
                hint=(
                    f"Use `{cli_prog()} tools list` and pick a tool with cli_supported=true, "
                    f"or open the desktop UI with `{cli_prog()} --gui`."
                ),
            )

        validate_envelope(params)
        params = verify_review(tool_id, params)
        run_meta = self._preflight(tool_id, tool, params, capabilities)

        requires_wwise = self._tool_requires_wwise(capabilities)
        backend = (params.get("behavior") or {}).get("backend")
        connection = getattr(tool, "requires_cli_connection", None)
        if callable(connection):
            requires_wwise = connection(params)
        if backend != "wwu" and (requires_wwise or capabilities.get("prefers_wwise")):
            # The CLI owns this lock until the runtime has closed its connection.
            if acquire_waapi_lock is not None:
                acquire_waapi_lock()
            connected = self.runtime.get_client() is not None or self.runtime.connect_waapi()
            if requires_wwise and not connected:
                raise AgentError(
                    "WAAPI_CONNECT_FAILED",
                    "Cannot connect to Wwise. Please ensure Wwise is running and WAAPI is enabled.",
                    ExitCode.WAAPI_CONNECT_FAILED,
                    recoverable=True,
                    hint="Start Wwise Authoring with WAAPI enabled, then retry. `doctor` reports waapi_connected.",
                )

        run_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}-{tool_id}-{uuid.uuid4().hex[:6]}"
        started = time.perf_counter()
        timeout_sec = self._timeout_seconds(params)
        deadline = started + timeout_sec if timeout_sec is not None else None

        def is_cancelled() -> bool:
            return bool(deadline is not None and time.perf_counter() >= deadline)

        setattr(tool, "_headless_cancel_checker", is_cancelled)
        if getattr(tool, "_waapi_helper", None):
            tool._waapi_helper.set_is_cancelled_callback(is_cancelled)

        context = ToolExecutionContext(
            tool_context=self.runtime.context,
            page=None,
            log=self.runtime.log,
            progress=None,
            is_cancelled=is_cancelled,
            params=params,
            target=params.get("target"),
            artifacts=self.runtime.artifacts,
            permission_policy=self.runtime.permission_policy,
            run_id=run_id,
            headless=True,
        )
        approval = None
        try:
            if supports_live_plan(tool_id, params):
                approval = tool._live_approval = LiveApproval.for_cli(tool, params)
            result = tool.run(params, context)
            # Capture the deadline at return, before report serialization or cleanup.
            timed_out = is_cancelled()
            if approval:
                approval.record(result)
        except StalePreview as exc:
            raise AgentError("STALE_PREVIEW", str(exc), ExitCode.TOOL_FAILED, recoverable=True,
                             hint="Run a new preview and inspect the changed scope before applying.") from exc
        except AgentError:
            raise
        except ToolExecutionError as exc:
            if _is_waapi_connection_lost(exc):
                raise _waapi_connect_failed(tool_id, exc) from exc
            raise AgentError(
                "TOOL_FAILED",
                exc.user_message,
                ExitCode.TOOL_FAILED,
                recoverable=exc.recoverable,
            ) from exc
        except Exception as exc:
            if _is_waapi_connection_lost(exc):
                raise _waapi_connect_failed(tool_id, exc) from exc
            raise
        finally:
            if approval:
                tool._live_approval = None
            setattr(tool, "_headless_cancel_checker", None)
            if getattr(tool, "_waapi_helper", None):
                tool._waapi_helper.set_is_cancelled_callback(None)

        duration_ms = int((time.perf_counter() - started) * 1000)
        # The suite keeps report-only and unchecked issues in its full report.
        # Match exact property row IDs, even when a Sound has several issues.
        picked = (params.get("behavior") or {}).get("selected_ids")
        selected = set(picked) if tool_id == "smart_review_suite" and picked else set()
        limit = self._item_limit(params)
        external = use_details(params, result, limit)
        data = serialize_tool_result(
            result, item_limit=None if external else limit,
            prefer_item=(lambda issue: tool._issue_row_id(issue) in selected) if selected else None,
        )
        if external:
            try:
                compact(data, tool_id, params, self.runtime.artifacts, run_id, timed_out=timed_out)
            except (OSError, TypeError, ValueError) as exc:
                # A mutation may have committed before reporting. Retain all
                # execution evidence and never suggest retrying the write.
                data["details_error"] = str(exc)
                if not params.get("behavior", {}).get("apply_fix"):
                    data["success"] = data["ok"] = False
                    data["message"] = "Could not save the complete preview. Inspect details_error."
                    for token in ("plan_id", "live_plan_id"):
                        data.get("plan", {}).pop(token, None)
        data["duration_ms"] = duration_ms
        data["run_id"] = run_id
        data["artifacts"] = self.runtime.artifacts.to_list()
        if getattr(self.runtime, "logs_truncated", False):
            data["logs_truncated"] = True
        if run_meta:
            data.update(run_meta)
        self._attach_interaction_decisions(data)
        if result is not None and not result.success:
            data["ok"] = False
        if backend == "wwu" or (data.get("plan") or {}).get("read_only"):
            data["dry_run"] = not bool((params.get("behavior") or {}).get("apply_fix"))
        else:
            from watt.agent.cli import annotate_dry_run_result

            policy = self.runtime.permission_policy
            can_mutate = bool(capabilities.get("can_fix") or capabilities.get("mutates_project"))
            annotate_dry_run_result(data, dry_run=bool(policy.dry_run), can_mutate=can_mutate)
        if timed_out:
            writing = bool((params.get("behavior") or {}).get("apply_fix"))
            message = (f"Tool '{tool_id}' exceeded timeout_sec={timeout_sec}. "
                       "Timeout is cooperative and depends on the tool checking is_cancelled.")
            data.update(ok=False, success=False, tool_success=data["success"] if result is not None else None)
            if result is None:
                data["message"] = message
            raise AgentError(
                "TIMEOUT", message, ExitCode.TIMEOUT, recoverable=not writing,
                hint=("Changes may already have been committed. Check the plan, verification and recovery "
                      "details before retrying." if writing else ""),
                result_data=data,
            )
        return data

    def _safe_capabilities(self, tool: Any) -> dict[str, Any]:
        if tool is None:
            return {"cli_supported": False, "unsupported_reason": "Tool could not be instantiated."}
        try:
            return serialize_value(tool.get_cli_capabilities())
        except Exception as exc:
            return {
                "cli_supported": False,
                "unsupported_reason": f"Failed to read CLI capabilities: {exc}",
            }

    def _tool_requires_wwise(self, capabilities: dict[str, Any]) -> bool:
        return bool(capabilities.get("requires_wwise", True))

    def _preflight(
        self, tool_id: str, tool: Any, params: dict[str, Any], capabilities: dict[str, Any], *, policy=None
    ) -> dict[str, Any]:
        validate_scope(tool, params)
        behavior = params.get("behavior", {})
        if "live_plan_id" in behavior:
            from re import fullmatch
            token = behavior["live_plan_id"]
            if (not isinstance(token, str) or not fullmatch("[0-9a-f]{64}", token)
                    or not supports_live_plan(tool_id, params) or not behavior.get("apply_fix")):
                raise AgentError("PARAM_ERROR", "behavior.live_plan_id requires a valid WAAPI preview ID and --apply.",
                                 ExitCode.PARAM_ERROR, recoverable=True)
        try:
            validate_execution_backend(params.get("behavior") or {}, capabilities)
        except ValueError as exc:
            raise AgentError("PARAM_ERROR", str(exc), ExitCode.PARAM_ERROR, recoverable=True) from exc
        self._validate_target_mode(tool_id, params, capabilities)
        extra = self._validate_apply_fix(tool_id, params, capabilities, mutate_runtime=(policy is None))
        self._timeout_seconds(params)

        is_valid, error_message = tool.validate_params(params)
        if not is_valid:
            from watt.agent.cli import cli_prog

            raise AgentError(
                "PARAM_ERROR",
                error_message or f"Invalid params for tool '{tool_id}'.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint=f"Inspect the schema with `{cli_prog()} tools describe {tool_id}`.",
            )

        self._require_permissions_before_connection(tool_id, tool, params, capabilities, policy=policy)
        return extra

    def _validate_target_mode(self, tool_id: str, params: dict[str, Any], capabilities: dict[str, Any]) -> None:
        target = params.get("target") or {"mode": "selection"}
        mode = str(target.get("mode") or "selection")
        supported = capabilities.get("supports_targets") or []
        if supported and mode not in supported:
            from watt.agent.cli import cli_prog

            raise AgentError(
                "PARAM_ERROR",
                f"Tool '{tool_id}' does not support target mode '{mode}'. Supported modes:"
                f" {', '.join(map(str, supported))}.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint=f"See `{cli_prog()} tools describe {tool_id}` for supports_targets.",
            )

    def _require_permissions_before_connection(
        self, tool_id: str, tool: Any, params: dict[str, Any], capabilities: dict[str, Any], *, policy=None
    ) -> None:
        if policy is None:
            policy = self.runtime.permission_policy
        if capabilities.get("requires_vcs"):
            policy.require_vcs(f"Tool '{tool_id}' reads version-control data.")
        require_actions = getattr(tool, "require_cli_action_permissions", None)
        if callable(require_actions):
            require_actions(params, policy)
        behavior = params.get("behavior") or {}
        apply_fix = bool(behavior.get("apply_fix", False))
        mutates_project = bool(capabilities.get("mutates_project", False))
        project_write = getattr(tool, "requires_cli_project_write", None)
        if callable(project_write):
            mutates_project = project_write(params)
        if apply_fix and (policy.dry_run or behavior.get("dry_run")):
            raise AgentError(
                "PERMISSION_DENIED",
                "Dry-run cannot execute writes. Review the request before using --apply.",
                ExitCode.PERMISSION_DENIED,
                recoverable=True,
            )
        if apply_fix and mutates_project:
            policy.require_write(f"Tool '{tool_id}' requested apply_fix and mutates the Wwise project.")

        if apply_fix and (behavior.get("backend") == "wwu" or getattr(type(tool), "_cli_requires_filesystem", False)):
            policy.require_filesystem(
                f"Tool '{tool_id}' requested apply_fix and writes to the filesystem."
            )

        if apply_fix and mutates_project:
            return

        requires_write = getattr(tool, "requires_cli_write_permission", None)
        reason = requires_write(params) if callable(requires_write) else ""
        if reason:
            policy.require_write(reason)

    def _validate_apply_fix(
        self,
        tool_id: str,
        params: dict[str, Any],
        capabilities: dict[str, Any],
        *,
        mutate_runtime: bool = True,
    ) -> dict[str, Any]:
        behavior = params.get("behavior") or {}
        apply_fix = bool(behavior.get("apply_fix", False))
        can_fix = bool(capabilities.get("can_fix", False))
        if apply_fix and not can_fix:
            behavior = dict(behavior)
            behavior["apply_fix"] = False
            behavior["dry_run"] = True
            params["behavior"] = behavior
            if mutate_runtime:
                if getattr(self.runtime, "dialog_manager", None) is not None:
                    self.runtime.dialog_manager.apply_fix = False
                current_policy = getattr(self.runtime, "permission_policy", None)
                from watt.agent.permissions import PermissionPolicy

                if isinstance(current_policy, PermissionPolicy):
                    confirmed = (
                        current_policy.yes
                        if current_policy.explicit_yes is None
                        else current_policy.explicit_yes
                    )
                    self.runtime.permission_policy = PermissionPolicy(
                        allow_write=False,
                        allow_filesystem=False,
                        allow_vcs=current_policy.allow_vcs,
                        allow_playback=current_policy.allow_playback,
                        yes=confirmed,
                        dry_run=True,
                        explicit_yes=current_policy.explicit_yes,
                    )
                    if getattr(self.runtime, "context", None) is not None:
                        self.runtime.context._permission_policy = self.runtime.permission_policy
            return {
                "apply_ignored": True,
                "apply_ignored_reason": APPLY_IGNORED_REASON_CANNOT_FIX,
            }
        return {}

    def _item_limit(self, params: dict[str, Any]) -> int | None:
        if self._wants_all_items(params):
            return None
        return DEFAULT_ITEM_LIMIT

    def _wants_all_items(self, params: dict[str, Any]) -> bool:
        output = params.get("output") if isinstance(params.get("output"), dict) else {}
        tool_params = params.get("tool_params") if isinstance(params.get("tool_params"), dict) else {}
        if output.get("all") is True or output.get("output_all") is True:
            return True
        if tool_params.get("output_all") is True:
            return True
        return params.get("output_all") is True

    def _attach_interaction_decisions(self, data: dict[str, Any]) -> None:
        manager = getattr(self.runtime, "dialog_manager", None)
        decisions = getattr(manager, "decisions", None) if manager is not None else None
        if isinstance(decisions, list):
            data["interaction_decisions"] = serialize_value(list(decisions))

    def _timeout_seconds(self, params: dict[str, Any]) -> float | None:
        value = params.get("timeout_sec")
        if value is None:
            return None
        try:
            timeout = float(value)
        except (TypeError, ValueError) as exc:
            raise AgentError(
                "PARAM_ERROR",
                "timeout_sec must be a positive number.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
            ) from exc
        if timeout <= 0:
            raise AgentError(
                "PARAM_ERROR",
                "timeout_sec must be a positive number.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
            )
        return timeout
