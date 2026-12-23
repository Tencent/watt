"""
Smart Reference Structure Copy
"""
from __future__ import annotations

import os as _os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from watt.core.waapi_compat import normalize_object_path, normalize_year

from ..base_tool import BaseTool
from ..event_targets import ZERO_GUID
from ..live_approval import LiveApproval, StalePreview
from ..live_properties import PropertyReadError, check_scope
from ..registry import register_tool
from ..threading import ToolExecutionError
from ..utils import ToolResult, finish_undo_group, report_undo_failure
from .verification import (
    ACTION_PROPERTIES,
    action_signature,
    guid,
    inclusion_signature,
    verify_actions,
    verify_inclusions,
)


# Wwise 2017 on large projects: every mutation triggers a full UI tree
# refresh.  Without pacing, hundreds of back-to-back writes push Wwise into
# an exclusive lock and can crash it.  CLI sets waapi_delay to 0.0, so this
# tool enforces its own floor regardless of context.  Set WATT_SRC_WRITE_DELAY
# env var to override (seconds).  Set to 0 to disable.
def _write_delay() -> float:
    try:
        return max(0.0, float(_os.environ.get("WATT_SRC_WRITE_DELAY", "0.08")))
    except (TypeError, ValueError):
        return 0.08


@dataclass
class CopyParams:
    actor_parent_path: str = ""
    event_parent_path: str = ""
    bank_parent_path: str = ""
    search: str = ""
    replace: str = ""
    execute_copy: bool = False
    flat_copy: bool = False


@dataclass
class ScanPlan:
    roots: List[Dict[str, Any]] = field(default_factory=list)
    source_objects: List[Dict[str, Any]] = field(default_factory=list)
    related_events: List[Dict[str, Any]] = field(default_factory=list)
    event_actions: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    related_banks: List[Dict[str, Any]] = field(default_factory=list)
    bank_inclusions: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    object_by_id: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    event_by_id: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    bank_by_id: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    inclusion_object_by_id: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    selection_category: str = "actor"  # "actor" | "events" | "banks"
    bank_names: Set[str] = field(default_factory=set)

    def reserved_names(self) -> Set[Tuple[str, str, str]]:
        # SoundBanks can conflict across folders. Each pass needs fresh reservations.
        return {("", "SoundBank", name.casefold()) for name in self.bank_names}

    @property
    def source_object_ids(self) -> Set[str]:
        return set(self.object_by_id.keys())

    @property
    def related_event_ids(self) -> Set[str]:
        return set(self.event_by_id.keys())

    @property
    def related_bank_ids(self) -> Set[str]:
        return set(self.bank_by_id.keys())


@dataclass
class CopyReportRow:
    item_type: str
    source_name: str
    source_path: str
    target_name: str
    target_path: str
    status: str
    detail: str = ""
    category: str = ""
    source_id: str = ""
    target_id: str = ""


@register_tool(
    tool_id="smart_reference_copy",
    display_name="tool.smart_reference_copy.name",
    description="tool.smart_reference_copy.desc",
    help_key="tool.smart_reference_copy.help",
    category="smart_batch",
    order=205,
    icon="resources/icons/refcopy.svg",
    icon_theme_aware=True,
)
class SmartReferenceCopyTool(BaseTool):
    """Copy selected Actor-Mixer objects with referencing Events and SoundBanks."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_can_fix = True
    _cli_can_export = True
    _cli_supports_targets = ["selection", "ids", "paths"]
    _CLI_TOOL_PARAM_STRINGS = (
        "actor_parent_path",
        "event_parent_path",
        "bank_parent_path",
        "search",
        "replace",
    )

    ACTOR_ROOT = "\\Actor-Mixer Hierarchy"
    EVENTS_ROOT = "\\Events"
    SOUNDBANKS_ROOT = "\\SoundBanks"
    RETURN_FIELDS = ["id", "name", "type", "path", "parent"]
    ACTION_RETURN_FIELDS = [
        "id", "name", "type", "path",
        "@ActionType", "@Target", *ACTION_PROPERTIES,
    ]

    def __init__(self):
        super().__init__()
        self._last_plan: Optional[ScanPlan] = None
        self._last_rows: List[CopyReportRow] = []
        self._scan_approval: Optional[LiveApproval] = None
        self._source_ids: Set[str] = set()
        self._param_widget: Optional[Any] = None
        self._apply_pending: bool = False
        self._execute_pending: bool = False

    def reset(self):
        super().reset()
        # Keep the source evidence across Get Targets / Execute Copy. The latter
        # must re-read the original GUIDs even if a destination is now selected.
        self._last_rows = []
        self._execute_pending = self._apply_pending
        self._apply_pending = False

    def _write_waapi(self, procedure: str, args: dict = None, options: dict = None):
        """Mutating WAAPI call with enforced pacing for Wwise 2017 large projects.

        CLI runtime sets waapi_delay=0.0; back-to-back writes there can lock
        and crash Wwise 2017.  A per-call sleep gives the UI tree time to
        refresh.  Override tempo with WATT_SRC_WRITE_DELAY env var.
        """
        self._check_cancelled()
        try:
            return self.call_waapi(procedure, args, options, delay=_write_delay())
        except Exception as exc:
            # The WAMP client can raise transport-specific exceptions. Keep
            # permission errors intact and report failed writes with their row.
            if getattr(exc, "code", None) == "PERMISSION_DENIED":
                raise
            raise ToolExecutionError(f"{procedure}: {exc}", recoverable=True) from exc

    def _check_cancelled(self):
        if self.is_cancelled():
            raise InterruptedError("Operation cancelled")

    def has_custom_button_row(self) -> bool:
        return True

    def has_custom_output(self) -> bool:
        return False

    def hide_default_execute_button(self) -> bool:
        return True

    def get_params_snapshot(self) -> dict:
        params = self._read_params()
        return params.__dict__.copy()

    def apply_params_snapshot(self, params: dict) -> None:
        if self._param_widget is not None:
            self._param_widget.actor_parent_edit.setText(params.get("actor_parent_path", ""))
            self._param_widget.event_parent_edit.setText(params.get("event_parent_path", ""))
            self._param_widget.bank_parent_edit.setText(params.get("bank_parent_path", ""))
            self._param_widget.search_edit.setText(params.get("search", ""))
            self._param_widget.replace_edit.setText(params.get("replace", ""))
            self._param_widget._update_copy_button_state()
        self._execute_pending = bool(params.get("execute_copy", False))

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Smart Reference Structure Copy options. "
                "Sources must be one category (Actor-Mixer, Events, or SoundBanks). "
                "Pass multiple source ids in one tools run; do not start one WATT process per object."
            ),
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": (
                        "WWU only. Saved project from a verified Wwise build. Specify roots in target.ids."
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["scan", "analyze", "generate", "clone", "wizard"],
                    "description": (
                        "WWU scan/analyze are read-only. Prepare a template-based recording plan with wizard, "
                        "preview a recording manifest with generate, "
                        "or copy explicit Actor, Event and Bank scopes with clone."
                    ),
                },
                "inputs": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 500,
                    "items": {"type": "string"},
                    "description": "Wizard. Local WAV or CSV paths, or UE names for review only.",
                },
                "name": {"type": "string", "description": "New recording package name."},
                "target_dir": {"type": "string", "description": "Relative Bank targetdir for a new Bank."},
                "event_policy": {
                    "type": "string",
                    "enum": ["per_group", "per_sound"],
                    "description": "Require this Event grouping in the reference.",
                },
                "template_sound": {"type": "string", "description": "Template Sound GUID to disambiguate variants."},
                "template_container": {"type": "string", "description": "Template random container GUID."},
                "template_event": {
                    "type": "string",
                    "description": (
                        "Template Play Event GUID to disambiguate multiple Play Events targeting the same template."
                    ),
                },
                "bank": {"type": "string", "description": "Template SoundBank GUID."},
                "event_folder": {"type": "string", "description": "Template Event folder GUID."},
                "reuse_bank": {"type": "string", "description": "Append manual folder inclusion to this Bank GUID."},
                **{
                    role + "_parent": {"type": "string", "description": "Destination GUID or full Wwise path."}
                    for role in ("actor", "event", "bank")
                },
                "manifest_file": {"type": "string", "description": "Absolute path to the generate manifest."},
                "actor_unit": {"type": "string", "description": "New Actor Work Unit for clone or wizard."},
                "event_unit": {"type": "string", "description": "New Event Work Unit for clone or wizard."},
                "bank_unit": {"type": "string", "description": "New Bank Work Unit for clone or wizard."},
                "bank_scope": {
                    "type": "string",
                    "enum": ["direct", "folders"],
                    "description": (
                        "WWU only. Reverse Bank lookup matches direct links by default. "
                        "Use folders to also inspect links to ancestor folders."
                    ),
                },
                "event_scope_ids": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string"},
                    "description": (
                        "WWU Actor source only. Explicit Events or Event directories replace reverse lookup."
                    ),
                },
                "bank_scope_ids": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string"},
                    "description": "WWU Actor source only. Explicit Banks or Bank directories replace bank_scope.",
                },
                "actor_parent_path": {
                    "type": "string",
                    "default": "",
                    "description": (
                        "Destination parent path under Actor-Mixer Hierarchy (Containers since Wwise 2025.1)."
                    ),
                },
                "event_parent_path": {
                    "type": "string",
                    "default": "",
                    "description": "Destination parent path under Events for copied Events.",
                },
                "bank_parent_path": {
                    "type": "string",
                    "default": "",
                    "description": "Destination parent path under SoundBanks for copied SoundBanks.",
                },
                "search": {
                    "type": "string",
                    "default": "",
                    "description": "Optional substring to replace in copied object names.",
                },
                "replace": {
                    "type": "string",
                    "default": "",
                    "description": "Replacement text used with search when renaming copied objects.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {
                "mode": "ids",
                "ids": [
                    "{00000000-0000-0000-0000-000000000001}",
                    "{00000000-0000-0000-0000-000000000002}",
                ],
            },
            "tool_params": {
                "actor_parent_path": "\\Actor-Mixer Hierarchy\\Default Work Unit",
                "event_parent_path": "\\Events\\Default Work Unit",
                "bank_parent_path": "\\SoundBanks\\Default Work Unit",
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "Default is dry-run plan. --apply copies objects, Events, and SoundBanks. "
            "Sources must be one category. "
            "Multiple sources: one `tools run smart_reference_copy` with target.ids. "
            "Do not spawn one WATT process per object. "
            "WWU scan and analyze are read-only. Supply project_file and explicit target.ids. "
            "For WWU wizard, generate or clone preview the entire package, then provide behavior.plan_id and --apply."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        if "tool_params" in params and not isinstance(params.get("tool_params"), dict):
            return False, "tool_params must be a JSON object."
        tool_params = self._extract_tool_params(params)
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict):
            return False, "behavior must be a JSON object."
        if behavior.get("backend") == "wwu":
            if behavior.get("recover") or tool_params.get("mode") in ("generate", "clone", "wizard"):
                from .package import validate_package
                return validate_package(params)
            from .offline import validate_saved
            return validate_saved(params)
        from .recordings import WIZARD_OPTIONS
        if (
            WIZARD_OPTIONS & tool_params.keys()
            or behavior.get("backend", "waapi") != "waapi"
            or tool_params.get("mode") in ("analyze", "generate", "clone", "wizard")
            or {"manifest_file", "actor_unit", "event_unit", "bank_unit"} & tool_params.keys()
            or {"plan_id", "recover"} & behavior.keys()
            or {"project_file", "bank_scope", "bank_scope_ids", "event_scope_ids"} & tool_params.keys()
        ):
            return False, "Saved-project options require behavior.backend=wwu."
        for name in self._CLI_TOOL_PARAM_STRINGS:
            if name in tool_params and not isinstance(tool_params[name], str):
                return False, f"tool_params.{name} must be a string."
        return True, ""

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        """Read the composite ``_param_widget`` into CLI tool_params."""
        copy_params = self._read_params()
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "actor_parent_path": copy_params.actor_parent_path,
                "event_parent_path": copy_params.event_parent_path,
                "bank_parent_path": copy_params.bank_parent_path,
                "search": copy_params.search,
                "replace": copy_params.replace,
            },
            "behavior": {"apply_fix": bool(copy_params.execute_copy)},
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Scan a copy plan or execute the copy in CLI/headless mode."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        if params.get("behavior", {}).get("backend") == "wwu":
            if params["behavior"].get("recover") or params["tool_params"].get("mode") in (
                "generate",
                "clone",
                "wizard",
            ):
                from .package import run_package
                return run_package(self, params, context)
            from .offline import review_saved
            return review_saved(self, params)
        tool_params = self._extract_tool_params(params)
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(
            behavior.get("apply_fix", False) or tool_params.get("execute_copy", False)
        )
        copy_params = self._copy_params_from_mapping(tool_params, execute_copy=apply_fix)
        page = context.page if context is not None and getattr(context, "interactive", False) else None
        interactive = bool(context is not None and getattr(context, "interactive", False))

        self.log("=" * 50, page)
        self.log(self.t("tool_title_format", self.t("tool.smart_reference_copy.name")), page)
        self.log("=" * 50, page)

        if apply_fix and context is not None and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool copies Actor-Mixer objects, Events, and SoundBanks."
            )

        target = self._current_cli_target = self._cli_target_from_params(params)
        if apply_fix and interactive:
            try:
                plan = self._confirm_gui_copy(params, copy_params, context)
            except StalePreview:
                message = self.t("smart_reference_copy_stale_preview")
                self.log(message, page)
                return ToolResult(success=False, message=message)
            if plan is None:
                return ToolResult(success=False, message=self.t("task_cancelled"))
        else:
            self._scan_approval = self._last_plan = None
            self._source_ids = set()
            scan = LiveApproval(self, self._source_scope(target)) if interactive else None
            selected = self._resolve_cli_source_objects(target, context)
            if not selected:
                raise ToolExecutionError(
                    user_message=self.t("smart_reference_copy_error_no_selection"),
                    debug_message="smart_reference_copy: no target objects",
                    recoverable=True,
                )

            if interactive:
                selected = self._source_headers(selected)
            category = self._classify_selection(selected)
            roots = self._dedupe_nested_roots(selected)
            plan = self._build_scan_plan(roots, category, page=page)
            self._last_plan = plan
            self._log_plan_summary(plan, copy_params, page)

        if not apply_fix or self._live_approval is not None:
            preview_rows = self._build_preview_rows(plan, copy_params)
        if not interactive and self._live_approval is not None:
            # Source-only scans may omit a destination. Only a complete preview
            # can authorize a later copy, including resolved parent GUIDs.
            complete = ((not plan.source_objects or copy_params.actor_parent_path)
                        and (not plan.related_events or copy_params.event_parent_path)
                        and (not plan.related_banks or copy_params.bank_parent_path))
            if complete or apply_fix:
                parents = self._validate_target_paths(copy_params, page)
                self.verify_live_plan([selected, plan, parents, preview_rows])
        if not apply_fix:
            if interactive:
                if self.is_cancelled() or selected != self._source_headers(
                    self._resolve_cli_source_objects(target, context)
                ):
                    raise StalePreview()
                scan.check([selected, plan], ())
                self._source_ids = {obj["id"] for obj in selected}
                self._scan_approval = scan
            self._last_rows = preview_rows
            self._emit_scan_results(plan, copy_params, preview_rows)
            return ToolResult(
                success=True,
                message=self.t(
                    "smart_reference_copy_preview_message",
                    len(plan.source_objects),
                    len(plan.related_events),
                    len(plan.related_banks),
                ),
                items=preview_rows,
                headers=self._result_headers(),
                row_func=self._row_to_export,
                filename_base="SmartReferenceCopyPreview",
                can_fix=True,
            )

        if not interactive and self._live_approval is None:
            self._validate_target_paths(copy_params, page)
        outcome = {}
        rows = self._execute_copy(plan, copy_params, page, outcome=outcome)
        self._last_rows = rows
        self._log_report_rows(rows, page)
        failed = sum(row.status == "Failed" for row in rows)
        cancelled = self.is_cancelled()
        message = (self.t("smart_reference_copy_partial_failure", failed, len(rows))
                   if failed else self.t("smart_reference_copy_done", len(rows)))
        result = ToolResult(
            success=failed == 0 and not cancelled,
            message=self.t("task_cancelled") if cancelled else message,
            items=rows,
            headers=self._result_headers(),
            row_func=self._row_to_export,
            filename_base="SmartReferenceCopyReport",
            can_fix=False,
        )
        return report_undo_failure(result, outcome)

    @staticmethod
    def _source_scope(target):
        # The Wwise selection may move to a destination while filling in paths.
        # Bind the original source set separately from that temporary selection.
        return {"target": {"mode": "project"}, "tool_params": {"source": target}, "behavior": {}}

    @staticmethod
    def _source_headers(rows):
        if (not rows or any(not isinstance(row, dict) or not row.get("id") or not row.get("path") for row in rows)
                or len({row["id"] for row in rows}) != len(rows)):
            raise StalePreview()
        headers = [{k: row.get(k) for k in ("id", "name", "type", "path")} for row in rows]
        return sorted(headers, key=lambda row: row["id"])

    def _confirm_gui_copy(self, params, copy_params, context) -> Optional[ScanPlan]:
        scan, plan = self._scan_approval, self._last_plan
        if not scan or not plan or not self._source_ids:
            raise StalePreview()
        page = context.page
        target = self._cli_target_from_params(params)
        scan.confirm(self._source_scope(target), ())
        approval = LiveApproval(self, params)
        parents = self._validate_target_paths(copy_params, page)
        picked = self._source_headers(self._resolve_cli_source_objects(target, context))
        if {obj["id"] for obj in picked} != self._source_ids and not (
            target.get("mode") == "selection" and len(picked) == 1
            and parents.get(picked[0]["path"]) == picked[0]["id"]
        ):
            raise StalePreview()

        # Users may set destinations and rename rules after Get Targets. Show
        # the complete resolved mapping before accepting these new parameters.
        preview = self._build_preview_rows(plan, copy_params)
        if not preview or self.is_cancelled():
            raise StalePreview()
        approval.check([picked, parents, copy_params, preview], ())
        self._emit_scan_results(plan, copy_params, preview)
        choices = []
        self.show_confirm_dialog(
            title=self.t("smart_reference_copy_execute"),
            content=self.t("smart_reference_copy_confirm", len(preview)),
            items=preview, max_display=len(preview), page=page, on_result=choices.append,
            item_formatter=lambda row: f"{row.item_type} · {row.source_path} → {row.target_path}",
        )
        if choices != ["confirm"] or self.is_cancelled():
            return None
        approval.confirm(params, ())
        # For Event and SoundBank sources, plan.roots contains *derived* Actor
        # roots. Rebuild from the exact original selection to catch new links.
        sources = self._get_objects_by_ids(self._source_ids, self.RETURN_FIELDS)
        headers = self._source_headers(sources.values())
        fresh = self._build_scan_plan(self._dedupe_nested_roots(headers), self._classify_selection(headers), page)
        scan.check([headers, fresh], ())
        current = self._source_headers(self._resolve_cli_source_objects(target, context))
        approval.check([current, self._validate_target_paths(copy_params, page),
                        copy_params, self._build_preview_rows(fresh, copy_params)], ())
        if self.is_cancelled():
            return None
        # A partially completed copy must never be retried from the old scan.
        self._scan_approval = None
        self._last_plan = fresh
        return fresh

    def _copy_params_from_mapping(self, snapshot: Dict[str, Any], *, execute_copy: bool) -> CopyParams:
        return CopyParams(
            actor_parent_path=normalize_object_path(
                getattr(self._context, "wwise_version", ""), str(snapshot.get("actor_parent_path", "") or "").strip()
            ),
            event_parent_path=str(snapshot.get("event_parent_path", "") or "").strip(),
            bank_parent_path=str(snapshot.get("bank_parent_path", "") or "").strip(),
            search=str(snapshot.get("search", "") or ""),
            replace=str(snapshot.get("replace", "") or ""),
            execute_copy=bool(execute_copy),
            flat_copy=_os.environ.get("WATT_SRC_FLAT_COPY", "").strip() in {"1", "true", "True", "yes"},
        )

    def _cli_target_from_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_cli_source_objects(self, target: Dict[str, Any], context) -> List[Dict[str, Any]]:
        resolver = None
        if context is not None:
            tool_ctx = getattr(context, "tool_context", None)
            if tool_ctx is not None:
                resolver = getattr(tool_ctx, "target_resolver", None)
        if resolver is None and self._context is not None:
            resolver = self._context.target_resolver
        rows = (
            list(resolver.resolve(target) or [])
            if resolver is not None
            else self._resolve_target_objects_fallback(target)
        )
        if target.get("mode") in ("ids", "paths"):
            try:
                return check_scope(target, rows)
            except PropertyReadError as exc:
                raise ToolExecutionError(str(exc), recoverable=True) from exc
        return rows

    def _resolve_target_objects_fallback(self, target: Dict[str, Any]) -> List[Dict[str, Any]]:
        mode = str(target.get("mode") or "selection")
        if mode == "selection":
            return self.get_selected_objects()
        if mode == "ids":
            ids = target.get("ids") or []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"id": ids}, "options": {"return": self.RETURN_FIELDS}},
            )
            return result.get("return", []) if isinstance(result, dict) and "error" not in result else []
        if mode == "paths":
            paths = target.get("paths") or []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"path": paths}, "options": {"return": self.RETURN_FIELDS}},
            )
            return result.get("return", []) if isinstance(result, dict) and "error" not in result else []
        return []

    def _read_params(self) -> CopyParams:
        if self._param_widget is not None:
            return CopyParams(
                actor_parent_path=self._param_widget.actor_parent_edit.text().strip(),
                event_parent_path=self._param_widget.event_parent_edit.text().strip(),
                bank_parent_path=self._param_widget.bank_parent_edit.text().strip(),
                search=self._param_widget.search_edit.text(),
                replace=self._param_widget.replace_edit.text(),
                execute_copy=self._execute_pending,
            )

        snapshot = getattr(self, "_current_cli_tool_params", {}) or {}
        return CopyParams(
            actor_parent_path=str(snapshot.get("actor_parent_path", "")).strip(),
            event_parent_path=str(snapshot.get("event_parent_path", "")).strip(),
            bank_parent_path=str(snapshot.get("bank_parent_path", "")).strip(),
            search=str(snapshot.get("search", "")),
            replace=str(snapshot.get("replace", "")),
            execute_copy=bool(snapshot.get("execute_copy", self._execute_pending)),
        )

    @property
    def _actor_root(self) -> str:
        return normalize_object_path(getattr(self._context, "wwise_version", ""), self.ACTOR_ROOT)

    def _classify_selection(self, selected: List[Dict[str, Any]]) -> str:
        """Determine the single category (actor/events/banks) of selected items.

        Mixed-category selections are rejected so each scan can produce a
        complete reference structure for one starting point.
        """
        categories: Set[str] = set()
        invalid: List[str] = []
        actor_root = self._actor_root
        for obj in selected:
            path = obj.get("path", "") or ""
            label = path or obj.get("name", "")
            if path == actor_root or path.startswith(actor_root + "\\"):
                categories.add("actor")
            elif path == self.EVENTS_ROOT or path.startswith(self.EVENTS_ROOT + "\\"):
                categories.add("events")
            elif path == self.SOUNDBANKS_ROOT or path.startswith(self.SOUNDBANKS_ROOT + "\\"):
                categories.add("banks")
            else:
                invalid.append(label)

        if invalid:
            raise ToolExecutionError(
                user_message=self.t("smart_reference_copy_error_invalid_selection", ", ".join(invalid[:5])),
                debug_message=f"smart_reference_copy: invalid selection {invalid}",
                recoverable=True,
            )
        if len(categories) > 1:
            raise ToolExecutionError(
                user_message=self.t("smart_reference_copy_error_mixed_selection"),
                debug_message=f"smart_reference_copy: mixed categories {categories}",
                recoverable=True,
            )
        return next(iter(categories), "actor")

    def _dedupe_nested_roots(self, selected: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        ordered = sorted(selected, key=lambda item: item.get("path", ""))
        roots: List[Dict[str, Any]] = []
        root_paths: List[str] = []
        for obj in ordered:
            path = obj.get("path", "")
            nested = any(path == root_path or path.startswith(root_path + "\\") for root_path in root_paths)
            if nested:
                continue
            roots.append(obj)
            root_paths.append(path)
        return roots

    def _build_scan_plan(self, roots: List[Dict[str, Any]], category: str, page) -> ScanPlan:
        plan = ScanPlan(roots=roots, selection_category=category)
        self.log(self.t("smart_reference_copy_scanning_roots", len(roots)), page)
        if category == "actor":
            self._collect_source_objects(plan, page)
            self._collect_related_events(plan, page)
            self._collect_related_banks(plan, page)
        elif category == "events":
            events = self._expand_to_leaves(roots, {"Event"})
            self._populate_events_from_objects(plan, events, page)
            actor_roots = self._derive_actor_roots(plan, extra_actor_objs=[])
            plan.roots = actor_roots
            if actor_roots:
                self._collect_source_objects(plan, page)
            self._collect_related_banks(plan, page)
        elif category == "banks":
            banks = self._expand_to_leaves(roots, {"SoundBank"})
            if banks:
                self._bank_inventory(plan)
            self._populate_banks_from_objects(plan, banks, page)
            events, direct_actor_objs = self._classify_bank_inclusions(plan)
            self._populate_events_from_objects(plan, events, page)
            actor_roots = self._derive_actor_roots(plan, extra_actor_objs=direct_actor_objs)
            plan.roots = actor_roots
            if actor_roots:
                self._collect_source_objects(plan, page)
        return plan

    def _expand_to_leaves(
        self,
        roots: List[Dict[str, Any]],
        leaf_types: Set[str],
    ) -> List[Dict[str, Any]]:
        """Walk each selection root downward and return its leaf objects of `leaf_types`.

        If a selected item is already of a leaf type it is kept as-is; folders,
        work units and similar containers are expanded via descendants.
        """
        leaves: Dict[str, Dict[str, Any]] = {}
        for obj in roots:
            obj_id = obj.get("id")
            if not obj_id:
                continue
            if obj.get("type", "") in leaf_types:
                leaves[obj_id] = obj
                continue
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [obj_id]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": self.RETURN_FIELDS},
                },
            )
            if not isinstance(result, dict) or result.get("error") or not isinstance(result.get("return"), list):
                raise ToolExecutionError(f"Could not read descendants of {obj_id}", recoverable=True)
            for child in result["return"]:
                child_id = child.get("id")
                if child_id and child.get("type", "") in leaf_types:
                    leaves[child_id] = child
        return list(leaves.values())

    def _populate_events_from_objects(
        self,
        plan: ScanPlan,
        events: List[Dict[str, Any]],
        page,
    ) -> None:
        total = len(events)
        if total == 0:
            return
        self.log(self.t("smart_reference_copy_loading_event_actions", total), page)
        plan.event_by_id = {event["id"]: event for event in events}
        plan.event_actions = self._source_actions_by_owner(events, page)

        plan.related_events = sorted(plan.event_by_id.values(), key=lambda item: item.get("path", ""))
        self.update_progress(0, 0, page)
        self.log(self.t("smart_reference_copy_found_events", len(plan.related_events)), page)

    def _populate_banks_from_objects(
        self,
        plan: ScanPlan,
        banks: List[Dict[str, Any]],
        page,
    ) -> None:
        total = len(banks)
        if total == 0:
            return
        self.log(self.t("smart_reference_copy_loading_bank_inclusions", total), page)
        inclusion_ids: Set[str] = set()
        for index, bank in enumerate(banks, start=1):
            if self.is_cancelled():
                raise RuntimeError("Operation cancelled")
            self.update_progress(index, total, page)
            bank_id = bank.get("id")
            if not bank_id or bank_id in plan.bank_by_id:
                continue
            plan.bank_by_id[bank_id] = bank
            inclusions = self._get_bank_inclusions(bank_id)
            plan.bank_inclusions[bank_id] = inclusions
            for inc in inclusions:
                obj_id = inc.get("object")
                if obj_id:
                    inclusion_ids.add(obj_id)
        plan.inclusion_object_by_id = self._get_objects_by_ids(inclusion_ids, self.RETURN_FIELDS)
        plan.related_banks = sorted(plan.bank_by_id.values(), key=lambda item: item.get("path", ""))
        self.update_progress(0, 0, page)
        self.log(self.t("smart_reference_copy_found_banks", len(plan.related_banks)), page)

    def _classify_bank_inclusions(
        self, plan: ScanPlan
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Split bank inclusions into events (with folders expanded) and direct actor objects."""
        events: List[Dict[str, Any]] = []
        actor_objs: List[Dict[str, Any]] = []
        event_folder_objs: List[Dict[str, Any]] = []
        actor_root = self._actor_root
        for obj in plan.inclusion_object_by_id.values():
            path = obj.get("path", "") or ""
            obj_type = obj.get("type", "")
            if obj_type == "Event":
                events.append(obj)
            elif path == self.EVENTS_ROOT or path.startswith(self.EVENTS_ROOT + "\\"):
                event_folder_objs.append(obj)
            elif path == actor_root or path.startswith(actor_root + "\\"):
                actor_objs.append(obj)
        if event_folder_objs:
            events.extend(self._expand_to_leaves(event_folder_objs, {"Event"}))
        return events, actor_objs

    def _derive_actor_roots(
        self,
        plan: ScanPlan,
        extra_actor_objs: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        target_ids: Set[str] = set()
        for actions in plan.event_actions.values():
            for action in actions:
                tid = self._extract_ref_id(action.get("@Target"))
                if tid and tid != ZERO_GUID:
                    target_ids.add(tid)
        target_objs = self._get_objects_by_ids(target_ids, self.RETURN_FIELDS)
        actor_root = self._actor_root
        candidates: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        for obj in target_objs.values():
            obj_id = obj.get("id")
            path = obj.get("path", "") or ""
            if not obj_id or obj_id in seen_ids:
                continue
            if path == actor_root or path.startswith(actor_root + "\\"):
                candidates.append(obj)
                seen_ids.add(obj_id)
        for obj in extra_actor_objs:
            obj_id = obj.get("id")
            if obj_id and obj_id not in seen_ids:
                candidates.append(obj)
                seen_ids.add(obj_id)
        return self._dedupe_nested_roots(candidates)

    def _collect_source_objects(self, plan: ScanPlan, page) -> None:
        by_id: Dict[str, Dict[str, Any]] = {}
        for index, root in enumerate(plan.roots, start=1):
            if self.is_cancelled():
                raise RuntimeError("Operation cancelled")
            self.update_progress(index, len(plan.roots), page)
            root_id = root.get("id")
            if not root_id:
                continue
            root_info = self._get_object_by_id(root_id, self.RETURN_FIELDS) or root
            by_id[root_id] = root_info
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [root_id]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": self.RETURN_FIELDS},
                },
            )
            if not isinstance(result, dict) or result.get("error") or not isinstance(result.get("return"), list):
                raise ToolExecutionError(f"Could not read source children of {root_id}", recoverable=True)
            for child in result["return"]:
                child_id = child.get("id")
                if child_id:
                    by_id[child_id] = child
        plan.object_by_id = by_id
        plan.source_objects = sorted(by_id.values(), key=lambda item: item.get("path", ""))
        self.update_progress(0, 0, page)
        self.log(self.t("smart_reference_copy_found_objects", len(plan.source_objects)), page)

    def _collect_related_events(self, plan: ScanPlan, page) -> None:
        self.log(self.t("smart_reference_copy_scanning_events"), page)
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"path": [self.EVENTS_ROOT]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": self.RETURN_FIELDS},
            },
        )
        if not isinstance(result, dict) or result.get("error") or not isinstance(result.get("return"), list):
            raise ToolExecutionError("Could not read Events", recoverable=True)
        events = [item for item in result["return"] if item.get("type") == "Event"]
        source_ids = {guid(key) for key in plan.object_by_id}

        actions_by_event = self._source_actions_by_owner(events, page)

        for event in events:
            event_id = event.get("id")
            actions = actions_by_event.get(event_id, [])
            for action in actions:
                target_id = self._extract_ref_id(action.get("@Target"))
                if target_id and target_id != ZERO_GUID and guid(target_id) in source_ids:
                    plan.event_by_id[event_id] = event
                    plan.event_actions[event_id] = actions
                    break
        plan.related_events = sorted(plan.event_by_id.values(), key=lambda item: item.get("path", ""))
        self.update_progress(0, 0, page)
        self.log(self.t("smart_reference_copy_found_events", len(plan.related_events)), page)

    def _bank_inventory(self, plan: ScanPlan) -> List[Dict[str, Any]]:
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"path": [self.SOUNDBANKS_ROOT]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": self.RETURN_FIELDS},
            },
        )
        if not isinstance(result, dict) or result.get("error") or not isinstance(result.get("return"), list):
            raise ToolExecutionError("Could not read SoundBanks", recoverable=True)
        banks = [item for item in result["return"] if item.get("type") == "SoundBank"]
        for bank in banks:
            if not isinstance(bank.get("name"), str) or not bank["name"]:
                raise ToolExecutionError("Incomplete SoundBank name inventory", recoverable=True)
            plan.bank_names.add(bank["name"])
        return banks

    def _collect_related_banks(self, plan: ScanPlan, page) -> None:
        self.log(self.t("smart_reference_copy_scanning_banks"), page)
        banks = self._bank_inventory(plan)
        source_ids = plan.source_object_ids
        event_ids = plan.related_event_ids
        source_paths = [item.get("path", "") for item in plan.source_objects if item.get("path")]
        event_paths = [item.get("path", "") for item in plan.related_events if item.get("path")]
        all_bank_inclusions: Dict[str, List[Dict[str, Any]]] = {}
        inclusion_ids: Set[str] = set()
        total = len(banks)

        for index, bank in enumerate(banks, start=1):
            if self.is_cancelled():
                raise RuntimeError("Operation cancelled")
            self.update_progress(index, total, page)
            inclusions = self._get_bank_inclusions(bank.get("id", ""))
            all_bank_inclusions[bank.get("id", "")] = inclusions
            for inc in inclusions:
                obj_id = inc.get("object", "")
                if obj_id:
                    inclusion_ids.add(obj_id)

        inclusion_info = self._get_objects_by_ids(inclusion_ids, self.RETURN_FIELDS)
        plan.inclusion_object_by_id = inclusion_info
        for bank in banks:
            bank_id = bank.get("id", "")
            inclusions = all_bank_inclusions.get(bank_id, [])
            related = False
            for inc in inclusions:
                obj_id = inc.get("object", "")
                obj_path = inclusion_info.get(obj_id, {}).get("path", "")
                if (
                    obj_id in event_ids
                    or obj_id in source_ids
                    or self._is_ancestor_path(obj_path, event_paths)
                    or self._is_ancestor_path(obj_path, source_paths)
                ):
                    related = True
                    break
            if related:
                plan.bank_by_id[bank_id] = bank
                plan.bank_inclusions[bank_id] = inclusions

        plan.related_banks = sorted(plan.bank_by_id.values(), key=lambda item: item.get("path", ""))
        self.update_progress(0, 0, page)
        self.log(self.t("smart_reference_copy_found_banks", len(plan.related_banks)), page)

    def _get_object_by_id(self, object_id: str, return_fields: List[str]) -> Optional[Dict[str, Any]]:
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"id": [object_id]},
                "options": {"return": return_fields},
            },
        )
        items = result.get("return") if isinstance(result, dict) and not result.get("error") else None
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            return None
        try:
            return items[0] if guid(items[0]) == guid(object_id) else None
        except ValueError:
            return None

    def _get_objects_by_ids(self, object_ids: Set[str], return_fields: List[str]) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        aliases = {}
        for key in object_ids:
            aliases.setdefault(guid(key), []).append(key)
        for chunk in self._chunks(list(aliases), 100):
            self._check_cancelled()
            response = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": chunk},
                    "options": {"return": return_fields},
                },
            )
            missing = set(chunk)
            self._check_cancelled()
            found = response.get("return") if isinstance(response, dict) and not response.get("error") else None
            if not isinstance(found, list):
                raise ToolExecutionError(f"Unverified references {chunk}", recoverable=True)
            for obj in found:
                key = guid(obj)
                if key not in missing:
                    raise ToolExecutionError(f"Unexpected reference {key}", recoverable=True)
                missing.remove(key)
                for alias in aliases[key]:
                    result[alias] = obj
            if missing:
                raise ToolExecutionError(f"Unverified references {sorted(missing)}", recoverable=True)
        return result

    def _source_actions_by_owner(self, events, page):
        """Keep all source properties, and never translate a failed read into an empty Event."""
        result = {event["id"]: [] for event in events}
        seen = set()
        for i, batch in enumerate(self._chunks(list(result), 200)):
            self._check_cancelled()
            self.update_progress(min((i + 1) * 200, len(result)), len(result), page)
            owners = {guid(key): key for key in batch}
            response = self.safe_call_waapi("ak.wwise.core.object.get", {
                "from": {"id": batch}, "transform": [{"select": ["children"]}],
                "options": {"return": self.ACTION_RETURN_FIELDS + ["parent"]},
            })
            self._check_cancelled()
            actions = response.get("return") if isinstance(response, dict) and not response.get("error") else None
            if not isinstance(actions, list):
                raise ToolExecutionError(f"Unable to read Actions for Event {batch[0]}", recoverable=True)
            for action in actions:
                key = guid(action)
                parent = guid(action.get("parent"))
                if action.get("type") != "Action" or parent not in owners or key in seen:
                    raise ToolExecutionError(f"Ambiguous Action {key} for Event {parent}", recoverable=True)
                seen.add(key)
                result[owners[parent]].append(action)
        return result

    def _get_bank_inclusions(self, bank_id: str) -> List[Dict[str, Any]]:
        guid(bank_id)
        self._check_cancelled()
        result = self.safe_call_waapi(
            "ak.wwise.core.soundbank.getInclusions",
            {"soundbank": bank_id},
        )
        self._check_cancelled()
        items = result.get("inclusions") if isinstance(result, dict) and not result.get("error") else None
        try:
            inclusion_signature(items)
        except ValueError as exc:
            raise ToolExecutionError(f"SoundBank {bank_id} · {exc}", recoverable=True) from exc
        return items

    def _build_preview_rows(self, plan: ScanPlan, params: CopyParams) -> List[CopyReportRow]:
        rows: List[CopyReportRow] = []
        actor_parent = params.actor_parent_path or self.t("smart_reference_copy_target_not_set")
        event_parent = params.event_parent_path or self.t("smart_reference_copy_target_not_set")
        bank_parent = params.bank_parent_path or self.t("smart_reference_copy_target_not_set")
        reserved_names = plan.reserved_names()
        actor_root_target_names = self._build_actor_root_target_names(plan, params, reserved_names)
        event_folder_target_paths = self._build_event_folder_target_paths(plan, params)
        bank_folder_target_paths = self._build_bank_folder_target_paths(plan, params)

        for obj in plan.source_objects:
            target_name, target_path = self._actor_preview_target(
                obj,
                plan,
                params,
                actor_parent,
                actor_root_target_names,
            )
            rows.append(CopyReportRow(
                item_type=obj.get("type", "Actor-Mixer Object"),
                source_name=obj.get("name", ""),
                source_path=obj.get("path", ""),
                target_name=target_name,
                target_path=target_path,
                status="Preview",
                detail=self.t("smart_reference_copy_preview_actor_detail"),
                category="objects",
            ))

        rows.extend(self._folder_preview_rows(event_folder_target_paths, "events"))
        for event in plan.related_events:
            target_parent_path = self._map_event_parent_path(event.get("path", ""), params, event_folder_target_paths)
            preview_parent = target_parent_path or event_parent
            desired_name = self._apply_name_rule(event.get("name", ""), params)
            if params.event_parent_path and self._get_object_by_path(preview_parent):
                target_name = self._make_unique_child_name(
                    preview_parent,
                    desired_name,
                    event.get("type", ""),
                    reserved=reserved_names,
                )
            else:
                target_name = desired_name
            rows.append(CopyReportRow(
                item_type="Event",
                source_name=event.get("name", ""),
                source_path=event.get("path", ""),
                target_name=target_name,
                target_path=self._join_path(preview_parent, target_name),
                status="Preview",
                detail=self._event_preview_detail(plan, event),
                category="events",
            ))

        rows.extend(self._folder_preview_rows(bank_folder_target_paths, "banks"))
        for bank in plan.related_banks:
            target_parent_path = self._map_bank_parent_path(bank.get("path", ""), params, bank_folder_target_paths)
            target_name = self._make_unique_child_name(
                target_parent_path,
                self._apply_name_rule(bank.get("name", ""), params),
                bank.get("type", ""),
                reserved=reserved_names,
            )
            rows.append(CopyReportRow(
                item_type="SoundBank",
                source_name=bank.get("name", ""),
                source_path=bank.get("path", ""),
                target_name=target_name,
                target_path=self._join_path(target_parent_path or bank_parent, target_name),
                status="Preview",
                detail=self._bank_preview_detail(plan, bank),
                category="banks",
            ))

        return rows

    def _folder_preview_rows(self, folder_target_paths: Dict[str, str], category: str) -> List[CopyReportRow]:
        rows: List[CopyReportRow] = []
        for source_path, target_path in folder_target_paths.items():
            rows.append(CopyReportRow(
                item_type="Folder",
                source_name=self._path_leaf(source_path),
                source_path=source_path,
                target_name=self._path_leaf(target_path),
                target_path=target_path,
                status="Preview",
                detail=self.t("smart_reference_copy_folder_detail"),
                category=category,
            ))
        return rows

    def _event_preview_detail(self, plan: ScanPlan, event: Dict[str, Any]) -> str:
        redirect_count = 0
        external_count = 0
        for action in plan.event_actions.get(event.get("id"), []):
            target_id = self._extract_ref_id(action.get("@Target"))
            if not target_id:
                continue
            if target_id in plan.source_object_ids:
                redirect_count += 1
            else:
                external_count += 1
        return self.t("smart_reference_copy_event_detail", redirect_count, external_count)

    def _bank_preview_detail(self, plan: ScanPlan, bank: Dict[str, Any]) -> str:
        redirect_count = 0
        keep_count = 0
        for inc in plan.bank_inclusions.get(bank.get("id"), []):
            obj_id = inc.get("object", "")
            if self._should_redirect_bank_inclusion(plan, obj_id):
                redirect_count += 1
            else:
                keep_count += 1
        return self.t("smart_reference_copy_bank_detail", redirect_count, keep_count)

    def _log_plan_summary(self, plan: ScanPlan, params: CopyParams, page) -> None:
        self.log(self.t("smart_reference_copy_summary_roots", len(plan.roots)), page)
        self.log(self.t("smart_reference_copy_summary_objects", len(plan.source_objects)), page)
        self.log(self.t("smart_reference_copy_summary_events", len(plan.related_events)), page)
        self.log(self.t("smart_reference_copy_summary_banks", len(plan.related_banks)), page)
        mode = (
            self.t("smart_reference_copy_mode_execute")
            if params.execute_copy
            else self.t("smart_reference_copy_mode_preview")
        )
        self.log(self.t("smart_reference_copy_current_mode", mode), page)
        if not params.execute_copy:
            self.log(self.t("smart_reference_copy_preview_hint"), page)

    def _log_report_rows(self, rows: List[CopyReportRow], page) -> None:
        output_all = bool(self._context and self._context.output_all)
        if not output_all:
            rows = [row for row in rows if row.status == "Failed"]
        if not rows:
            return
        self.log(self.t("smart_reference_copy_log_items_title", len(rows)), page)
        for row in rows:
            self.log(
                self.t(
                    "smart_reference_copy_log_item",
                    row.item_type,
                    row.source_name,
                    row.source_path,
                    row.target_name,
                    row.target_path,
                    row.status,
                ) + f" · {row.detail}",
                page,
            )

    def _validate_target_paths(self, params: CopyParams, page) -> Dict[str, str]:
        plan = self._last_plan
        need_actor = bool(plan and plan.source_objects)
        need_event = bool(plan and plan.related_events)
        need_bank = bool(plan and plan.related_banks)

        if need_actor and not params.actor_parent_path:
            raise ToolExecutionError(
                user_message=self.t("smart_reference_copy_error_actor_target_required"),
                debug_message="smart_reference_copy: actor target path empty",
                recoverable=True,
            )
        if need_event and not params.event_parent_path:
            raise ToolExecutionError(
                user_message=self.t("smart_reference_copy_error_event_target_required"),
                debug_message="smart_reference_copy: event target path empty",
                recoverable=True,
            )
        if need_bank and not params.bank_parent_path:
            raise ToolExecutionError(
                user_message=self.t("smart_reference_copy_error_bank_target_required"),
                debug_message="smart_reference_copy: bank target path empty",
                recoverable=True,
            )

        checks = []
        if need_actor:
            checks.append((params.actor_parent_path, self._actor_root))
        if need_event:
            checks.append((params.event_parent_path, self.EVENTS_ROOT))
        if need_bank:
            checks.append((params.bank_parent_path, self.SOUNDBANKS_ROOT))

        parents = {}
        for path, root in checks:
            if path != root and not path.startswith(root + "\\"):
                raise ToolExecutionError(
                    user_message=self.t("smart_reference_copy_error_target_root", path, root),
                    debug_message=f"smart_reference_copy: target path {path} not under {root}",
                    recoverable=True,
                )
            obj = self._get_object_by_path(path)
            if not obj or obj.get("path") != path or not obj.get("id"):
                raise ToolExecutionError(
                    user_message=self.t("smart_reference_copy_error_target_missing", path),
                    debug_message=f"smart_reference_copy: target path missing {path}",
                    recoverable=True,
                )
            parents[path] = obj["id"]
        self.log(self.t("smart_reference_copy_targets_valid"), page)
        return parents

    def _get_object_by_path(self, path: str) -> Optional[Dict[str, Any]]:
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"path": [path]},
                "options": {"return": self.RETURN_FIELDS},
            },
        )
        items = result.get("return") if isinstance(result, dict) and "error" not in result else None
        if result is None or items == []:
            # A new nested Event folder may not exist until the copy starts.
            return None
        try:
            return check_scope({"mode": "paths", "paths": [path]}, items)[0]
        except PropertyReadError as error:
            raise ToolExecutionError(f"Unverified copy destination {path}: {error}", recoverable=True) from error

    def _execute_copy(self, plan: ScanPlan, params: CopyParams, page, *, outcome=None) -> List[CopyReportRow]:
        rows: List[CopyReportRow] = []
        object_id_map: Dict[str, str] = {}
        event_id_map: Dict[str, str] = {}
        event_path_id_map: Dict[str, str] = {}
        bank_id_map: Dict[str, str] = {}
        reserved_names = plan.reserved_names()
        undo = None
        try:
            self._check_cancelled()
            event_folder_target_paths = self._build_event_folder_target_paths(plan, params)
            bank_folder_target_paths = self._build_bank_folder_target_paths(plan, params)
            self._check_cancelled()
            undo = self.begin_undo_group(self.t("tool.smart_reference_copy.name"))
            self.log(self.t("smart_reference_copy_copying_objects"), page)
            self._copy_actor_roots(plan, params, object_id_map, rows, page, reserved_names)

            self._check_cancelled()
            self.log(self.t("smart_reference_copy_copying_events"), page)
            self._copy_folder_rows(event_folder_target_paths, params.event_parent_path, rows, "events")
            self._copy_events(
                plan,
                params,
                object_id_map,
                event_id_map,
                event_path_id_map,
                rows,
                page,
                reserved_names,
                event_folder_target_paths,
            )

            self._check_cancelled()
            self.log(self.t("smart_reference_copy_copying_banks"), page)
            self._copy_folder_rows(bank_folder_target_paths, params.bank_parent_path, rows, "banks")
            self._copy_banks(
                plan,
                params,
                object_id_map,
                event_id_map,
                event_path_id_map,
                bank_id_map,
                rows,
                page,
                reserved_names,
                event_folder_target_paths,
                bank_folder_target_paths,
            )
        except (InterruptedError, RuntimeError, ValueError, ToolExecutionError) as exc:
            # Preserve already verified rows and identify unfinished work, including
            # copies that were created before cancellation interrupted readback.
            reason = self.t("task_cancelled") if self.is_cancelled() else str(exc)
            finished = {(row.item_type, row.source_path) for row in rows}
            for kind, objects in (("Actor-Mixer Root", plan.roots), ("Event", plan.related_events),
                                  ("SoundBank", plan.related_banks)):
                for source in objects:
                    if (kind, source.get("path", "")) not in finished:
                        rows.append(self._failed_row(kind, source, reason))
            if not any(row.status == "Failed" for row in rows):
                rows.append(self._failed_row("Copy", {}, reason))
        finally:
            finish_undo_group(undo, self.t("tool.smart_reference_copy.name"), outcome)
            self.update_progress(0, 0, page)
        if not (outcome or {}).get("undo") and not any(row.status == "Failed" for row in rows):
            self.log(self.t("smart_reference_copy_finished"), page)
        return rows

    def _copy_folder_rows(
        self,
        folder_target_paths: Dict[str, str],
        existing_root_path: str,
        rows: List[CopyReportRow],
        category: str,
    ) -> None:
        for source_path, target_path in folder_target_paths.items():
            ensured_path = self._ensure_folder_path(target_path, existing_root_path)
            rows.append(CopyReportRow(
                item_type="Folder",
                source_name=self._path_leaf(source_path),
                source_path=source_path,
                target_name=self._path_leaf(ensured_path),
                target_path=ensured_path,
                status="Copied",
                detail=self.t("smart_reference_copy_folder_detail"),
                category=category,
            ))

    def _copy_actor_roots(
        self,
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
        rows: List[CopyReportRow],
        page,
        reserved_names: Set[Tuple[str, str, str]],
    ) -> None:
        total = len(plan.roots)
        occupied = {guid(item) for item in plan.source_objects}
        if total:
            self._protect_existing(params.actor_parent_path, occupied, set())
        for index, root in enumerate(plan.roots, start=1):
            if self.is_cancelled():
                raise RuntimeError("Operation cancelled")
            self.update_progress(index, total, page)
            new_root = self._write_waapi(
                "ak.wwise.core.object.copy",
                {
                    "object": root["id"],
                    "parent": params.actor_parent_path,
                    "onNameConflict": "rename",
                },
            )
            if not new_root or not new_root.get("id"):
                rows.append(
                    self._failed_row("Actor-Mixer Root", root, self.t("smart_reference_copy_error_copy_failed"))
                )
                continue
            new_root_id = new_root["id"]
            if guid(new_root) in occupied:
                rows.append(self._failed_row("Actor-Mixer Root", root, f"Reused Actor ID {new_root_id}"))
                continue
            occupied.add(guid(new_root))
            new_root = self._get_object_by_id(new_root_id, self.RETURN_FIELDS)
            if (not new_root or guid(new_root) != guid(new_root_id) or new_root.get("type") != root.get("type")
                    or self._parent_path(new_root.get("path", "")) != params.actor_parent_path):
                rows.append(self._failed_row("Actor-Mixer Root", root, f"Unverified Actor {new_root_id}"))
                continue
            target_name = self._make_unique_child_name(
                params.actor_parent_path,
                self._apply_name_rule(root.get("name", ""), params),
                root.get("type", ""),
                exclude_id=new_root_id,
                reserved=reserved_names,
            )
            row = CopyReportRow(
                item_type="Actor-Mixer Root",
                source_id=root["id"],
                target_id=new_root_id,
                source_name=root.get("name", ""),
                source_path=root.get("path", ""),
                target_name=target_name,
                target_path=new_root.get("path", ""),
                status="Failed",
                category="objects",
            )
            rows.append(row)
            try:
                if target_name != new_root.get("name"):
                    if not self._rename_object(new_root_id, target_name):
                        raise ValueError(f"Actor rename failed {new_root_id} → {target_name}")
                    new_root = self._get_object_by_id(new_root_id, self.RETURN_FIELDS)
                    if (not new_root or new_root.get("name") != target_name
                            or self._parent_path(new_root.get("path", "")) != params.actor_parent_path):
                        raise ValueError(f"Unverified Actor rename {new_root_id} → {target_name}")
                    row.target_path = new_root["path"]
                # Do not expose any part of the mapping to Events or Banks until
                # the entire copied hierarchy, including renamed children, is verified.
                mapped = {}
                self._map_copied_subtree(root, new_root, plan, mapped)
                self._rename_copied_actor_descendants(root, plan, params, mapped)
                self._check_cancelled()
                object_id_map.update(mapped)
                row.status = "Copied"
                row.detail = self.t("smart_reference_copy_mapped_objects", len(mapped))
            except (InterruptedError, RuntimeError, ValueError, ToolExecutionError) as exc:
                self._unverified(row, exc)
                raise

    def _map_copied_subtree(
        self,
        source_root: Dict[str, Any],
        new_root: Dict[str, Any],
        plan: ScanPlan,
        object_id_map: Dict[str, str],
    ) -> None:
        source_root_path = source_root.get("path", "")
        new_root_path = new_root.get("path", "")
        mapped = {source_root["id"]: new_root["id"]}

        source_desc = [obj for obj in plan.source_objects if obj.get("path", "").startswith(source_root_path + "\\")]
        new_desc_result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"id": [new_root["id"]]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": self.RETURN_FIELDS},
            },
        )
        children = (new_desc_result.get("return") if isinstance(new_desc_result, dict)
                    and not new_desc_result.get("error") else None)
        if not isinstance(children, list):
            raise ValueError(f"Unverified Actor descendants {new_root['id']}")
        occupied = {guid(obj) for obj in plan.source_objects} | {guid(new_root)}
        new_by_rel = {}
        for obj in children:
            if not isinstance(obj, dict) or guid(obj) in occupied:
                raise ValueError(f"Reused or invalid Actor descendant {obj}")
            occupied.add(guid(obj))
            rel = self._relative_path(obj.get("path", ""), new_root_path)
            key = (rel, obj.get("type"))
            if key in new_by_rel:
                raise ValueError(f"Ambiguous Actor copy {obj.get('path')}")
            new_by_rel[key] = obj

        for source in source_desc:
            rel = self._relative_path(source.get("path", ""), source_root_path)
            target = new_by_rel.get((rel, source.get("type")))
            if not target or guid(target) == guid(source):
                raise ValueError(f"Missing Actor copy {source['id']}")
            mapped[source["id"]] = target["id"]
        object_id_map.update(mapped)

    def _rename_copied_actor_descendants(
        self,
        source_root: Dict[str, Any],
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
    ) -> None:
        source_root_path = source_root.get("path", "")
        source_desc = [
            obj for obj in plan.source_objects
            if obj.get("path", "").startswith(source_root_path + "\\")
        ]
        source_desc.sort(key=lambda item: item.get("path", "").count("\\"))
        # Track which (parent_id, type) buckets already have a desired name,
        # so when search/replace would map two siblings to the same name we
        # disambiguate the second one instead of letting setName fail silently.
        per_parent_used: Dict[Tuple[str, str], Set[str]] = {}
        parents = {source_root_path: guid(source_root)}
        parents.update({obj["path"]: guid(obj) for obj in source_desc})
        mapped = {guid(key): guid(value) for key, value in object_id_map.items()}
        for source in source_desc:
            self._check_cancelled()
            source_id = source.get("id", "")
            target_id = object_id_map.get(source_id, "")
            desired_name = self._apply_name_rule(source.get("name", ""), params)
            if desired_name == source.get("name", ""):
                continue
            detail = f"Actor child {source_id} → {target_id or '?'} ({desired_name!r})"
            if not target_id or not desired_name:
                raise ValueError(f"Invalid rename target: {detail}")
            target_obj = self._get_object_by_id(target_id, self.RETURN_FIELDS) or {}
            target_parent_id = self._extract_ref_id(target_obj.get("parent")) or ""
            object_type = target_obj.get("type")
            source_parent = self._extract_ref_id(source.get("parent"))
            parent = guid(source_parent) if source_parent else parents.get(self._parent_path(source["path"]))
            if (not target_parent_id or object_type != source.get("type")
                    or mapped.get(parent) != guid(target_parent_id)):
                raise ValueError(f"Unverified rename target: {detail}")
            bucket_key = (target_parent_id, object_type)
            used_names = per_parent_used.setdefault(bucket_key, set())
            unique_name = desired_name
            suffix = 2
            while unique_name in used_names:
                unique_name = f"{desired_name}_{suffix}"
                suffix += 1
            if not self._rename_object(target_id, unique_name):
                raise ValueError(f"Rename failed or unverified: {detail}, expected {unique_name!r}")
            used_names.add(unique_name)

    def _unverified(self, row, error):
        row.status = "Failed"
        row.detail = f"{self.t('smart_reference_copy_unverified')} · {row.source_id} → {row.target_id or '?'} · {error}"
        if self.is_cancelled() or isinstance(error, InterruptedError) or str(error) == "Operation cancelled":
            raise InterruptedError("Operation cancelled") from error

    def _prepare_actions(self, actions, source_objects, object_map):
        """Compute and validate all references before creating the first Action."""
        if not isinstance(actions, list):
            raise ValueError("Source Event actions unavailable")
        prepared = []
        redirects = external = 0
        legacy = normalize_year(getattr(self._context, "wwise_version", "")) in (2017, 2018, 2019)
        for source in actions:
            kind, target, properties = action_signature(source)
            args = {"@ActionType": kind}
            if target:
                if target in object_map:
                    mapped = guid(object_map[target])
                    if mapped in source_objects:
                        raise ValueError(f"Invalid copied Actor {mapped}")
                    target = mapped
                    redirects += 1
                elif target in source_objects:
                    raise ValueError(f"Missing copied Actor {target}")
                else:
                    external += 1
                args["@Target"] = target
            # 2017–2019 expose zero-valued defaults on Play and Stop that object.create
            # may reject after creating the Action. Other types can have different
            # defaults. Always check every observed property after creation.
            args.update((key, value) for key, value in properties
                        if not (legacy and kind in (1, 2) and value == 0))
            prepared.append((args, (kind, target, properties)))
        return prepared, redirects, external

    def _create_action(self, event_id, args, page):
        try:
            return guid(self._write_waapi("ak.wwise.core.object.create", {
                "parent": event_id, "type": "Action", "name": "", **args,
            }))
        except (ValueError, RuntimeError, OSError, ToolExecutionError) as exc:
            # A failed reply is not proof that the Action was never created.
            # Never retry a non-idempotent create. Surface any observed children.
            observed = "?"
            if not self.is_cancelled():
                try:
                    children = self._source_actions_by_owner([{"id": event_id}], page)[event_id]
                    observed = str([guid(child) for child in children])
                except Exception as diagnostic:
                    observed = f"? (readback failed: {type(diagnostic).__name__})"
            warning = self.t("smart_reference_copy_partial_action")
            raise ValueError(f"{warning} Event {event_id}, Actions {observed}. {exc}") from exc

    def _event_headers(self, ids):
        """Confirm Event identity and cardinality independently of a children result."""
        self._check_cancelled()
        response = self.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"id": ids}, "options": {"return": ["id", "type", "name", "path", "childrenCount"]},
        })
        self._check_cancelled()
        found = response.get("return") if isinstance(response, dict) and not response.get("error") else None
        if not isinstance(found, list):
            raise ValueError(f"Unable to read Events {ids}")
        wanted = {guid(key) for key in ids}
        result = {}
        for obj in found:
            key = guid(obj)
            if key not in wanted or key in result or obj.get("type") != "Event":
                raise ValueError(f"Unexpected Event {key}")
            result[key] = obj
        return result

    def _copy_events(
        self,
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
        event_id_map: Dict[str, str],
        event_path_id_map: Dict[str, str],
        rows: List[CopyReportRow],
        page,
        reserved_names: Set[Tuple[str, str, str]],
        event_folder_target_paths: Dict[str, str],
    ) -> None:
        """2017 cannot copy Events. Capture each object.create GUID for batched readback."""
        object_map = {guid(key): value for key, value in object_id_map.items()}
        sources = {guid(key) for key in plan.object_by_id} | {guid(item) for item in plan.source_objects}
        occupied = {guid(event) for event in plan.related_events}
        occupied.update(guid(action) for actions in plan.event_actions.values() for action in actions)
        scanned_parents = set()
        total = len(plan.related_events)
        for offset, batch in enumerate(self._chunks(plan.related_events, 200)):
            headers = self._event_headers([event["id"] for event in batch])
            source_actions = self._source_actions_by_owner(batch, page)
            pending = {}
            for index, event in enumerate(batch, 1):
                self._check_cancelled()
                self.update_progress(offset * 200 + index, total, page)
                row = self._failed_row("Event", event, self.t("smart_reference_copy_pending"))
                rows.append(row)
                try:
                    actions = plan.event_actions.get(event["id"])
                    prepared, redirects, external = self._prepare_actions(actions, sources, object_map)
                    source = headers.get(guid(event), {})
                    if source.get("childrenCount") != len(actions) or source.get("path") != event.get("path"):
                        raise ValueError(f"Source Event changed or incomplete {row.source_id}")
                    verify_actions({guid(a): action_signature(a) for a in actions}, source_actions[event["id"]])
                    parent = self._ensure_event_target_parent(event["path"], params, event_folder_target_paths)
                    self._protect_existing(parent, occupied, scanned_parents)
                    row.target_name = self._make_unique_child_name(
                        parent, self._apply_name_rule(event.get("name", ""), params), "Event", reserved=reserved_names)
                    row.target_path = self._join_path(parent, row.target_name)
                    created = self._write_waapi("ak.wwise.core.object.create", {
                        "parent": parent, "type": "Event", "name": row.target_name, "onNameConflict": "fail",
                    })
                    new_id = guid(created)
                    if new_id in occupied:
                        raise ValueError(f"Reused Event ID {new_id}")
                    occupied.add(new_id)
                    row.target_id = new_id
                    row.detail = f"{self.t('smart_reference_copy_pending')} · {row.source_id} → {new_id}"
                    expected = {}
                    for args, signature in prepared:
                        self._check_cancelled()
                        key = self._create_action(new_id, args, page)
                        if key in occupied:
                            raise ValueError(f"Reused Action ID {key}")
                        occupied.add(key)
                        expected[key] = signature
                    pending[new_id] = (row, expected, redirects, external)
                except (ValueError, RuntimeError, OSError, ToolExecutionError) as exc:
                    self._unverified(row, exc)
            if not pending:
                continue
            try:
                actual = self._event_headers(list(pending))
                actions = self._source_actions_by_owner(list(actual.values()), page)
                self._check_cancelled()
                by_event = {guid(key): children for key, children in actions.items()}
            except (ValueError, RuntimeError, OSError, ToolExecutionError) as exc:
                for row, *_ in pending.values():
                    self._unverified(row, exc)
                continue
            for key, (row, expected, redirects, external) in pending.items():
                self._check_cancelled()
                try:
                    obj = actual.get(key, {})
                    if obj.get("path") != row.target_path or obj.get("name") != row.target_name:
                        raise ValueError(f"Unexpected Event path {obj.get('path')}")
                    verify_actions(expected, by_event[key])
                    if obj.get("childrenCount") != len(expected):
                        raise ValueError(f"Unexpected Action count {obj.get('childrenCount')}")
                except ValueError as exc:
                    self._unverified(row, exc)
                    continue
                event_id_map[row.source_id] = key
                event_path_id_map[row.source_path] = key
                row.status = "Copied"
                row.detail = self.t("smart_reference_copy_event_copied_detail", redirects, external, key)

    def _copy_banks(
        self,
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
        event_id_map: Dict[str, str],
        event_path_id_map: Dict[str, str],
        bank_id_map: Dict[str, str],
        rows: List[CopyReportRow],
        page,
        reserved_names: Set[Tuple[str, str, str]],
        event_folder_target_paths: Dict[str, str],
        bank_folder_target_paths: Dict[str, str],
    ) -> None:
        total = len(plan.related_banks)
        occupied = {guid(bank) for bank in plan.related_banks}
        scanned_parents = set()
        actors = {guid(obj): "" for obj in plan.source_objects}
        actors.update({guid(key): target for key, target in object_id_map.items()})
        events = {guid(obj): "" for obj in plan.related_events}
        events.update({guid(key): target for key, target in event_id_map.items()})
        for index, bank in enumerate(plan.related_banks, start=1):
            self._check_cancelled()
            self.update_progress(index, total, page)
            row = self._failed_row("SoundBank", bank, self.t("smart_reference_copy_pending"))
            rows.append(row)
            try:
                original = plan.bank_inclusions.get(bank["id"])
                before = inclusion_signature(original)
                inclusions, redirects, kept = self._remap_bank_inclusions(
                    original, plan, params, actors, events, event_path_id_map, event_folder_target_paths)
                expected = inclusion_signature(inclusions)
                parent = self._ensure_bank_target_parent(bank["path"], params, bank_folder_target_paths)
                self._protect_existing(parent, occupied, scanned_parents)
                new = self._write_waapi("ak.wwise.core.object.copy", {
                    "object": bank["id"], "parent": parent, "onNameConflict": "rename",
                })
                new_id = guid(new)
                if new_id in occupied:
                    raise ValueError(f"Reused SoundBank ID {new_id}")
                occupied.add(new_id)
                row.target_id = new_id
                self._check_cancelled()
                obj = self._get_object_by_id(new_id, self.RETURN_FIELDS)
                if (not obj or guid(obj) != new_id or obj.get("type") != "SoundBank"
                        or self._parent_path(obj.get("path", "")) != parent):
                    raise ValueError(f"Unexpected copied SoundBank {new_id}")
                row.target_name = self._make_unique_child_name(
                    parent, self._apply_name_rule(bank.get("name", ""), params), "SoundBank",
                    exclude_id=new_id, reserved=reserved_names)
                row.target_path = self._join_path(parent, row.target_name)
                if row.target_name != obj.get("name") and not self._rename_object(new_id, row.target_name):
                    raise ValueError(f"SoundBank rename failed {new_id}")

                # A copied Bank may initially contain the original references or
                # be empty. Never replace a changed or unreadable inclusion list.
                current = self._get_bank_inclusions(new_id)
                if current:
                    verify_inclusions(before, current)
                elif before:
                    verify_inclusions(before, self._get_bank_inclusions(bank["id"]))
                if inclusion_signature(current) != expected:
                    self._check_cancelled()
                    response = self._write_waapi("ak.wwise.core.soundbank.setInclusions", {
                        "soundbank": new_id, "operation": "replace", "inclusions": inclusions,
                    })
                    if not isinstance(response, dict) or response.get("error"):
                        raise ValueError("setInclusions returned no valid response")
                    self._check_cancelled()
                    verify_inclusions(expected, self._get_bank_inclusions(new_id))
                self._check_cancelled()
                bank_id_map[bank["id"]] = new_id
                row.status = "Copied"
                row.detail = self.t("smart_reference_copy_bank_copied_detail", redirects, kept) + f" {new_id}"
            except (ValueError, RuntimeError, OSError, ToolExecutionError) as exc:
                self._unverified(row, exc)

    def _protect_existing(self, parent, occupied, scanned_parents):
        if parent in scanned_parents:
            return
        self._check_cancelled()
        response = self.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"path": [parent]}, "transform": [{"select": ["children"]}],
            "options": {"return": ["id"]},
        })
        self._check_cancelled()
        children = response.get("return") if isinstance(response, dict) and not response.get("error") else None
        if not isinstance(children, list):
            raise ValueError(f"Could not verify existing children of {parent}")
        occupied.update(guid(child) for child in children)
        scanned_parents.add(parent)

    def _remap_bank_inclusions(
        self,
        inclusions: List[Dict[str, Any]],
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
        event_id_map: Dict[str, str],
        event_path_id_map: Dict[str, str],
        event_folder_target_paths: Dict[str, str],
    ) -> Tuple[List[Dict[str, Any]], int, int]:
        result = []
        redirect_count = 0
        keep_count = 0
        emitted: Set[Tuple[str, Tuple[str, ...]]] = set()
        for inc in inclusions:
            obj_id = inc.get("object", "")
            mapped_ids = self._resolve_bank_inclusion_targets(
                obj_id,
                plan,
                params,
                object_id_map,
                event_id_map,
                event_path_id_map,
                event_folder_target_paths,
            )
            if mapped_ids != [obj_id]:
                redirect_count += 1
            else:
                keep_count += 1
            filters = tuple(inc.get("filter", []))
            for mapped_id in mapped_ids:
                key = (guid(mapped_id), tuple(sorted(filters)))
                if key in emitted:
                    raise ValueError(f"Ambiguous duplicate inclusion {key}")
                emitted.add(key)
                result.append({
                    "object": mapped_id,
                    "filter": list(filters),
                })
        return result, redirect_count, keep_count

    def _resolve_bank_inclusion_targets(
        self,
        obj_id: str,
        plan: ScanPlan,
        params: CopyParams,
        object_id_map: Dict[str, str],
        event_id_map: Dict[str, str],
        event_path_id_map: Dict[str, str],
        event_folder_target_paths: Dict[str, str],
    ) -> List[str]:
        key = guid(obj_id)
        for mapped in (event_id_map, object_id_map):
            if key in mapped:
                if not mapped[key] or guid(mapped[key]) == key:
                    raise ValueError(f"Missing verified copy of inclusion {obj_id}")
                return [mapped[key]]

        inclusion_obj = plan.inclusion_object_by_id.get(obj_id, {})
        inclusion_path = inclusion_obj.get("path", "")
        if not inclusion_path:
            return [obj_id]

        if inclusion_path in event_path_id_map:
            raise ValueError(f"Inclusion path refers to a different GUID {obj_id}")

        covered = [event for event in plan.related_events
                   if self._is_ancestor_path(inclusion_path, [event.get("path", "")])]
        if any(not event_id_map.get(guid(event)) for event in covered):
            raise ValueError(f"Unverified Events in inclusion {obj_id}")
        if covered and params.flat_copy:
            return [event_id_map[guid(event)] for event in covered]

        new_event_folder_paths = self._map_event_inclusion_folder_paths(inclusion_path, plan, event_folder_target_paths)
        if new_event_folder_paths:
            target_ids = []
            for folder_path in new_event_folder_paths:
                target = self._get_object_by_path(folder_path)
                if not target or target.get("type") != "Folder" or target.get("path") != folder_path:
                    raise ValueError(f"Missing copied inclusion folder {folder_path}")
                target_ids.append(guid(target))
            return target_ids
        if covered:
            raise ValueError(f"Unresolved Event folder inclusion {obj_id}")

        return [obj_id]

    def _map_event_inclusion_folder_paths(
        self,
        inclusion_path: str,
        plan: ScanPlan,
        event_folder_target_paths: Dict[str, str],
    ) -> List[str]:
        if not inclusion_path.startswith(self.EVENTS_ROOT):
            return []

        target_paths = []
        for event in plan.related_events:
            event_path = event.get("path", "")
            if not event_path or not self._is_ancestor_path(inclusion_path, [event_path]):
                continue
            source_parent_path = self._event_source_parent_path(event_path)
            target_path = event_folder_target_paths.get(source_parent_path, "")
            if target_path and target_path not in target_paths:
                target_paths.append(target_path)
        return target_paths

    def _should_redirect_bank_inclusion(self, plan: ScanPlan, obj_id: str) -> bool:
        if obj_id in plan.source_object_ids or obj_id in plan.related_event_ids:
            return True

        inclusion_path = plan.inclusion_object_by_id.get(obj_id, {}).get("path", "")
        event_paths = [event.get("path", "") for event in plan.related_events if event.get("path")]
        return self._is_ancestor_path(inclusion_path, event_paths)

    def _make_unique_child_name(
        self,
        parent_path: str,
        desired_name: str,
        object_type: str,
        exclude_id: str = "",
        reserved: Optional[Set[Tuple[str, str, str]]] = None,
    ) -> str:
        base_name = desired_name or "Copy"
        index = 0
        while True:
            suffix = "" if index == 0 else ("_Copy" if index == 1 else f"_Copy_{index}")
            candidate = base_name + suffix
            if self._is_child_name_available(parent_path, candidate, object_type, exclude_id, reserved):
                if reserved is not None:
                    reserved.add((parent_path, object_type, candidate))
                    if object_type == "SoundBank":
                        reserved.add(("", object_type, candidate.casefold()))
                return candidate
            index += 1

    def _is_child_name_available(
        self,
        parent_path: str,
        name: str,
        object_type: str,
        exclude_id: str = "",
        reserved: Optional[Set[Tuple[str, str, str]]] = None,
    ) -> bool:
        if reserved is not None and (parent_path, object_type, name) in reserved:
            return False
        if object_type == "SoundBank" and reserved is not None and ("", object_type, name.casefold()) in reserved:
            return False
        return not self._find_existing_child_id(parent_path, name, object_type, exclude_id)

    def _find_existing_child_id(
        self,
        parent_path: str,
        name: str,
        object_type: str,
        exclude_id: str = "",
    ) -> str:
        if not parent_path or not name:
            return ""
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"path": [parent_path]},
                "transform": [{"select": ["children"]}],
                "options": {"return": ["id", "name", "type"]},
            },
        )
        for child in result.get("return", []) if result else []:
            child_id = child.get("id", "")
            if child_id.casefold() == exclude_id.casefold():
                continue
            if child.get("name") == name and (not object_type or child.get("type") == object_type):
                return child_id
        return ""

    def _rename_object(self, object_id: str, new_name: str) -> bool:
        """Rename a Wwise object via setName.

        A successful setName returns an empty response. Read back the name to
        verify that Wwise applied it as requested (e.g. after a name collision).
        """
        if not object_id or not new_name:
            return False
        try:
            reply = self._write_waapi(
                "ak.wwise.core.object.setName",
                {
                    "object": object_id,
                    "value": new_name,
                },
            )
            if not isinstance(reply, dict) or reply.get("error"):
                raise ValueError(f"setName rejected for {object_id}: {reply}")
        except Exception as exc:
            self.log(
                self.t(
                    "smart_reference_copy_warning_rename_failed",
                    new_name,
                    str(exc),
                ),
                None,
            )
            return False
        if self.is_cancelled():
            return False
        refreshed = self._get_object_by_id(object_id, self.RETURN_FIELDS)
        actual_name = (refreshed or {}).get("name", "")
        if self.is_cancelled() or actual_name != new_name:
            self.log(
                self.t(
                    "smart_reference_copy_warning_rename_no_effect",
                    actual_name or "?",
                    new_name,
                ),
                None,
            )
            return False
        return True

    def _failed_row(self, item_type: str, source: Dict[str, Any], detail: str) -> CopyReportRow:
        return CopyReportRow(
            item_type=item_type,
            source_id=source.get("id", ""),
            source_name=source.get("name", ""),
            source_path=source.get("path", ""),
            target_name="",
            target_path="",
            status="Failed",
            detail=detail,
        )

    def _apply_name_rule(self, name: str, params: CopyParams) -> str:
        new_name = name or ""
        if params.search:
            new_name = new_name.replace(params.search, params.replace)
        return new_name

    def _emit_scan_results(
        self,
        plan: ScanPlan,
        params: CopyParams,
        preview_rows: Optional[List[CopyReportRow]] = None,
    ) -> None:
        if self._param_widget is None:
            return
        if preview_rows is None:
            preview_rows = self._build_preview_rows(plan, params)
        payload = {
            "objects": [
                self._preview_row_to_table_row(row)
                for row in preview_rows
                if self._row_category(row) == "objects"
            ],
            "events": [
                self._preview_row_to_table_row(row)
                for row in preview_rows
                if self._row_category(row) == "events"
            ],
            "banks": [
                self._preview_row_to_table_row(row)
                for row in preview_rows
                if self._row_category(row) == "banks"
            ],
        }
        self._param_widget.scan_results_ready.emit(payload)

    def _row_category(self, row: CopyReportRow) -> str:
        if row.category:
            return row.category
        if row.item_type == "Event":
            return "events"
        if row.item_type == "SoundBank":
            return "banks"
        return "objects"

    def _preview_row_to_table_row(self, row: CopyReportRow) -> Dict[str, str]:
        return {
            "name": row.source_name,
            "type": row.item_type,
            "source_path": row.source_path,
            "target_path": row.target_path,
        }

    def _make_actor_table_row(
        self,
        obj: Dict[str, Any],
        plan: ScanPlan,
        params: CopyParams,
        actor_parent: str,
    ) -> Dict[str, str]:
        root_target_names = self._build_actor_root_target_names(plan, params, set())
        _target_name, target_path = self._actor_preview_target(obj, plan, params, actor_parent, root_target_names)
        return {
            "name": obj.get("name", ""),
            "type": obj.get("type", ""),
            "source_path": obj.get("path", ""),
            "target_path": target_path,
        }

    def _build_actor_root_target_names(
        self,
        plan: ScanPlan,
        params: CopyParams,
        reserved_names: Set[Tuple[str, str, str]],
    ) -> Dict[str, str]:
        root_target_names: Dict[str, str] = {}
        for root in plan.roots:
            root_path = root.get("path", "")
            if not root_path:
                continue
            root_target_names[root_path] = self._make_unique_child_name(
                params.actor_parent_path,
                self._apply_name_rule(root.get("name", ""), params),
                root.get("type", ""),
                reserved=reserved_names,
            )
        return root_target_names

    def _actor_preview_target(
        self,
        obj: Dict[str, Any],
        plan: ScanPlan,
        params: CopyParams,
        actor_parent: str,
        root_target_names: Dict[str, str],
    ) -> Tuple[str, str]:
        source_path = obj.get("path", "")
        target_name = self._apply_name_rule(obj.get("name", ""), params)
        for root in plan.roots:
            root_path = root.get("path", "")
            if not root_path:
                continue
            root_target_name = root_target_names.get(root_path) or self._apply_name_rule(root.get("name", ""), params)
            root_target_path = self._join_path(actor_parent, root_target_name)
            if source_path == root_path:
                return root_target_name, root_target_path
            prefix = root_path + "\\"
            if source_path.startswith(prefix):
                relative_parts = source_path[len(prefix):].split("\\")
                if relative_parts:
                    relative_parts[-1] = target_name
                return target_name, self._join_path(root_target_path, "\\".join(relative_parts))
        return target_name, self._join_path(actor_parent, target_name)

    def _make_table_row(self, obj: Dict[str, Any], parent_path: str, params: CopyParams) -> Dict[str, str]:
        target_name = self._apply_name_rule(obj.get("name", ""), params)
        return {
            "name": obj.get("name", ""),
            "type": obj.get("type", ""),
            "source_path": obj.get("path", ""),
            "target_path": self._join_path(parent_path or self.t("smart_reference_copy_target_not_set"), target_name),
        }

    def _fill_target_path_from_selection(self, target: str) -> None:
        if self._param_widget is None:
            return
        if self._waapi_helper is not None and not self._waapi_helper.is_connected():
            self.show_info_bar(
                "warning",
                self.t("tool.smart_reference_copy.name"),
                self.t("smart_reference_copy_error_waapi_not_connected"),
            )
            return

        selected = self.get_selected_objects()
        if not selected:
            self.show_info_bar(
                "warning",
                self.t("tool.smart_reference_copy.name"),
                self.t("smart_reference_copy_error_no_path_selection"),
            )
            return

        selected_path = selected[0].get("path", "")
        expected_root = {
            "actor": self._actor_root,
            "event": self.EVENTS_ROOT,
            "bank": self.SOUNDBANKS_ROOT,
        }.get(target, "")
        if selected_path != expected_root and not selected_path.startswith(expected_root + "\\"):
            self.show_info_bar(
                "warning",
                self.t("tool.smart_reference_copy.name"),
                self.t("smart_reference_copy_error_path_selection_root", expected_root),
            )
            return

        edit_map = {
            "actor": self._param_widget.actor_parent_edit,
            "event": self._param_widget.event_parent_edit,
            "bank": self._param_widget.bank_parent_edit,
        }
        edit = edit_map.get(target)
        if edit is not None:
            edit.setText(selected_path)

    def _extract_ref_id(self, ref: Any) -> str:
        if isinstance(ref, dict):
            return ref.get("id", "")
        if isinstance(ref, str):
            return ref
        return ""

    def _parent_path(self, path: str) -> str:
        if not path or "\\" not in path.strip("\\"):
            return ""
        return path.rsplit("\\", 1)[0]

    def _path_segments(self, path: str) -> List[str]:
        return [part for part in path.strip("\\").split("\\") if part]

    def _path_leaf(self, path: str) -> str:
        segments = self._path_segments(path)
        return segments[-1] if segments else ""

    def _event_source_parent_path(self, event_path: str) -> str:
        parent_path = self._parent_path(event_path)
        if not parent_path or parent_path == self.EVENTS_ROOT:
            return ""
        return parent_path

    def _source_event_parent_name(self, source_parent_path: str) -> str:
        source_parent = self._get_object_by_path(source_parent_path) if source_parent_path else None
        source_name = source_parent.get("name", "") if source_parent else ""
        if source_name:
            return source_name
        segments = self._path_segments(source_parent_path)
        return segments[-1] if segments else "EventFolder"

    def _build_event_folder_target_paths(self, plan: ScanPlan, params: CopyParams) -> Dict[str, str]:
        result: Dict[str, str] = {}
        if params.flat_copy:
            return result
        reserved: Set[Tuple[str, str, str]] = set()
        parent_paths = sorted({
            self._event_source_parent_path(event.get("path", ""))
            for event in plan.related_events
            if self._event_source_parent_path(event.get("path", ""))
        })
        for source_parent_path in parent_paths:
            desired_name = self._apply_name_rule(self._source_event_parent_name(source_parent_path), params)
            target_name = self._make_unique_child_name(
                params.event_parent_path,
                desired_name,
                "Folder",
                reserved=reserved,
            )
            result[source_parent_path] = self._join_path(params.event_parent_path, target_name)
        return result

    def _map_event_parent_path(
        self,
        event_path: str,
        params: CopyParams,
        event_folder_target_paths: Dict[str, str],
    ) -> str:
        source_parent_path = self._event_source_parent_path(event_path)
        if not source_parent_path:
            return params.event_parent_path
        return event_folder_target_paths.get(source_parent_path, params.event_parent_path)

    def _bank_source_parent_path(self, bank_path: str) -> str:
        parent_path = self._parent_path(bank_path)
        if not parent_path or parent_path == self.SOUNDBANKS_ROOT:
            return ""
        return parent_path

    def _source_bank_parent_name(self, source_parent_path: str) -> str:
        source_parent = self._get_object_by_path(source_parent_path) if source_parent_path else None
        source_name = source_parent.get("name", "") if source_parent else ""
        return source_name or self._path_leaf(source_parent_path) or "SoundBankFolder"

    def _build_bank_folder_target_paths(self, plan: ScanPlan, params: CopyParams) -> Dict[str, str]:
        result: Dict[str, str] = {}
        if params.flat_copy:
            return result
        reserved: Set[Tuple[str, str, str]] = set()
        parent_paths = sorted({
            self._bank_source_parent_path(bank.get("path", ""))
            for bank in plan.related_banks
            if self._bank_source_parent_path(bank.get("path", ""))
        })
        for source_parent_path in parent_paths:
            desired_name = self._apply_name_rule(self._source_bank_parent_name(source_parent_path), params)
            target_name = self._make_unique_child_name(
                params.bank_parent_path,
                desired_name,
                "Folder",
                reserved=reserved,
            )
            result[source_parent_path] = self._join_path(params.bank_parent_path, target_name)
        return result

    def _map_bank_parent_path(
        self,
        bank_path: str,
        params: CopyParams,
        bank_folder_target_paths: Dict[str, str],
    ) -> str:
        source_parent_path = self._bank_source_parent_path(bank_path)
        if not source_parent_path:
            return params.bank_parent_path
        return bank_folder_target_paths.get(source_parent_path, params.bank_parent_path)

    def _ensure_bank_target_parent(
        self,
        bank_path: str,
        params: CopyParams,
        bank_folder_target_paths: Dict[str, str],
    ) -> str:
        target_parent_path = self._map_bank_parent_path(bank_path, params, bank_folder_target_paths)
        return self._ensure_folder_path(target_parent_path, params.bank_parent_path)

    def _ensure_event_target_parent(
        self,
        event_path: str,
        params: CopyParams,
        event_folder_target_paths: Dict[str, str],
    ) -> str:
        target_parent_path = self._map_event_parent_path(event_path, params, event_folder_target_paths)
        return self._ensure_folder_path(target_parent_path, params.event_parent_path)

    def _ensure_folder_path(self, target_path: str, existing_root_path: str) -> str:
        if not target_path or target_path == existing_root_path:
            return target_path or existing_root_path
        if not target_path.startswith(existing_root_path.rstrip("\\") + "\\"):
            return target_path

        current_path = existing_root_path.rstrip("\\")
        relative = self._relative_path(target_path, existing_root_path)
        for segment in self._path_segments(relative):
            current_path = self._join_path(current_path, segment)
            if self._get_object_by_path(current_path):
                continue
            parent_path = self._parent_path(current_path)
            created = self._write_waapi(
                "ak.wwise.core.object.create",
                {
                    "parent": parent_path,
                    "type": "Folder",
                    "name": segment,
                    "onNameConflict": "merge",
                },
            )
            if not created or not created.get("id"):
                existing = self._get_object_by_path(current_path)
                if not existing:
                    raise RuntimeError(f"Failed to create Event folder: {current_path}")
        return target_path

    def _relative_path(self, path: str, root_path: str) -> str:
        if not path or not root_path:
            return path
        if path == root_path:
            return ""
        prefix = root_path + "\\"
        if path.startswith(prefix):
            return path[len(prefix):]
        return path

    def _is_ancestor_path(self, candidate_path: str, descendant_paths: List[str]) -> bool:
        if not candidate_path:
            return False
        prefix = candidate_path.rstrip("\\") + "\\"
        return any(path == candidate_path or path.startswith(prefix) for path in descendant_paths)

    def _join_path(self, parent: str, name: str) -> str:
        if not parent:
            return name
        return parent.rstrip("\\") + "\\" + name

    def _chunks(self, items: List[str], size: int):
        for index in range(0, len(items), size):
            yield items[index:index + size]

    def _result_headers(self) -> List[str]:
        return [
            self.t("smart_reference_copy_header_type"),
            self.t("smart_reference_copy_header_source_name"),
            self.t("smart_reference_copy_header_source_path"),
            self.t("smart_reference_copy_header_target_name"),
            self.t("smart_reference_copy_header_target_path"),
            self.t("smart_reference_copy_header_status"),
            self.t("smart_reference_copy_header_detail"),
        ]

    def _row_to_export(self, row: CopyReportRow) -> List[str]:
        return [
            row.item_type,
            row.source_name,
            row.source_path,
            row.target_name,
            row.target_path,
            row.status,
            row.detail,
        ]
