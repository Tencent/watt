"""
Smart Review Suite

Aggregates simple smart review checks into one workflow:
- Volume fader reset validation
- Output bus routing validation
- Streaming and Zero Latency validation
- Concurrency limit recursive validation
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from ..base_tool import BaseTool
from ..check_bus.tool import CheckBusTool
from ..check_concurrency.tool import CheckConcurrencyTool
from ..check_streaming.tool import CheckStreamingTool
from ..check_volume.tool import CheckVolumeTool
from ..live_approval import LiveApproval, StalePreview
from ..live_properties import (
    apply_properties,
    apply_summary,
    check_scope,
    identity,
    PropertyReadError,
    with_verification,
)
from ..live_targets import query_live_targets
from ..registry import register_tool
from ..utils import ToolResult
from ..wwu_request import validate_request

_RULE_PARAM_KEYS = ("check_volume", "check_bus", "check_streaming", "check_concurrency")
_BOOL_PARAM_KEYS = _RULE_PARAM_KEYS + (
    "bus_direct_only",
    "include_selected",
    "include_children",
    "check_zerolatency",
)


@dataclass
class ReviewIssue:
    """Unified issue model for smart review reports."""

    rule: str
    severity: str
    fixable: bool
    obj: Dict
    path: str
    current: str
    expected: str
    details: str
    fix_property: str = ""
    fix_value: object = None
    status: str = ""
    reason: str = ""
    actual_value: object = None
    old_value: object = None


@register_tool(
    tool_id="smart_review_suite",
    display_name="tool.smart_review_suite.name",
    description="tool.smart_review_suite.desc",
    help_key="tool.smart_review_suite.help",
    category="smart_detect",
    order=102,
    icon="resources/icons/review.svg",
    icon_theme_aware=True,
)
class SmartReviewSuiteTool(BaseTool):
    """Run several lightweight smart review checks in one pass."""

    # The tool has its own result dialog with a conservative fix button.
    _auto_fix_excluded = True
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = True
    _gui_uses_run = True
    _gui_renders_result = False  # GUI panel is the result surface (suite orchestration)

    def __init__(self):
        super().__init__()
        self._snapshot_params = {
            "check_volume": True,
            "check_bus": True,
            "bus_direct_only": False,
            "check_streaming": True,
            "check_concurrency": True,
            "include_selected": True,
            "include_children": True,
            "streaming_threshold": 5,
            "check_zerolatency": True,
        }

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        return {
            "tool_params": self._read_params(),
            "target": {"mode": "selection"},
            "behavior": {"apply_fix": False},
        }

    def execute(self, page) -> ToolResult:
        return self.run_from_gui(page)

    def _present_review(self, result: ToolResult, context, params, approval) -> ToolResult:
        """Offer actions on the exact issue rows from the completed scan."""
        page = getattr(context, "page", None)
        issues = result.items
        if not issues:
            self.show_confirm_dialog(
                title=self.t("dialog_result_title", self.t("tool.smart_review_suite.name")),
                content=result.message,
                buttons=[{"key": "ok", "text": self.t("btn_confirm"), "primary": True}],
                page=page,
            )
            return result

        fixable_issues = [issue for issue in issues if issue.fixable]
        allowed = {self._issue_row_id(issue) for issue in fixable_issues}

        def checked_rows(selected_ids):
            if (approval is None or self._live_approval is not approval or approval.applying
                    or not self._valid_row_ids(selected_ids) or len(allowed) != len(fixable_issues)
                    or not allowed.issuperset(selected_ids)):
                raise StalePreview()
            return list(selected_ids)

        def do_fix(selected_ids=None):
            nonlocal result
            picked = checked_rows(selected_ids)
            checked = {**params, "behavior": {**params.get("behavior", {}), "selected_ids": picked}}
            approval.confirm(checked, allowed)
            # Recompute all enabled rules under the read-only panel policy. A
            # changed scope, previously correct value or skipped rule invalidates
            # the entire preview, including when no issues remain.
            fresh = self._review(params, context)
            if not fresh.success or not approval.verified or self.is_cancelled():
                raise StalePreview()
            with self.confirmed_gui_action(context, "fix"):
                if getattr(context, "permission_policy", None):
                    context.permission_policy.require_write("Apply selected volume and streaming fixes.")
                result = self._execute_fix(fresh.items, page, selected_ids=picked)
            self.show_confirm_dialog(
                title=self.t("dialog_result_title", self.t("tool.smart_review_suite.name")),
                content=result.message,
                buttons=[{"key": "ok", "text": self.t("btn_confirm"), "primary": True}],
                page=page,
            )

        def do_export(selected_ids=None):
            picked = checked_rows(selected_ids) if fixable_issues else None
            self._export_issues(self._filter_issues_by_selection(issues, picked), page)

        content = self.t(
            "smart_review_suite_dialog_content",
            len(issues),
            len(fixable_issues),
            len(issues) - len(fixable_issues),
        )

        if fixable_issues:
            self.show_fix_or_export_dialog(
                title=self.t("dialog_result_title", self.t("tool.smart_review_suite.name")),
                content=content,
                items=issues,
                item_formatter=self._format_issue_preview,
                max_display=12,
                on_fix=do_fix,
                on_export=do_export,
                fix_button_text=self.t("smart_review_suite_fix_button"),
                selectable=True,
                item_id=self._issue_row_id,
                item_disabled=lambda issue: not issue.fixable,
                page=page,
            )
        else:
            self.show_confirm_dialog(
                title=self.t("dialog_result_title", self.t("tool.smart_review_suite.name")),
                content=content,
                items=issues,
                item_formatter=self._format_issue_preview,
                max_display=12,
                buttons=[
                    {"key": "export", "text": self.t("btn_export_only"), "primary": True, "width": 140},
                    {"key": "cancel", "text": self.t("btn_cancel"), "primary": False, "width": 80},
                ],
                on_result=lambda key: do_export() if key == "export" else None,
                page=page,
                paged_report=True,
            )

        return result

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Preview the enabled checks and revalidate interactive consent before writes."""
        valid, error = self.validate_params(params)
        behavior = params.get("behavior") if isinstance(params, dict) else None
        if isinstance(behavior, dict) and behavior.get("backend") == "wwu":
            if not valid:
                return ToolResult(False, error, plan={"backend": "wwu", "read_only": True})
            from .offline import review_saved
            return review_saved(self, params, context)
        if not valid:
            return self._suite_result(error, [], can_fix=False, success=False)
        if not getattr(context, "interactive", False):
            return self._review(params, context)
        if "selected_ids" in params.get("behavior", {}):
            return self._suite_result("Choose rows in the review dialog.", [], can_fix=False, success=False)
        rules = self._extract_tool_params(params)
        previous = self._live_approval
        try:
            approval = None
            if rules.get("check_volume", True) or rules.get("check_streaming", True):
                approval = self._live_approval = LiveApproval(self, params)
            result = self._review(params, context)
            if not result.success:
                return result
            return self._present_review(result, context, params, approval)
        except StalePreview as exc:
            self.log(str(exc), getattr(context, "page", None))
            return self._suite_result(str(exc), [], can_fix=False, success=False)
        finally:
            self._live_approval = previous

    def _review(self, params, context) -> ToolResult:
        interactive = bool(getattr(context, "interactive", False))
        page = getattr(context, "page", None)
        output = params.get("output") or {}
        output_all = bool(output.get("output_all") or output.get("all") or getattr(self._context, "output_all", False))
        tool_params = self._extract_tool_params(params)
        check_volume = bool(tool_params.get("check_volume", True))
        check_bus = bool(tool_params.get("check_bus", True))
        bus_direct_only = tool_params.get("bus_direct_only", False)
        check_streaming = bool(tool_params.get("check_streaming", True))
        check_concurrency = bool(tool_params.get("check_concurrency", True))
        include_selected = bool(tool_params.get("include_selected", True))
        include_children = bool(tool_params.get("include_children", True))
        streaming_threshold = float(tool_params.get("streaming_threshold", 5))
        check_zerolatency = bool(tool_params.get("check_zerolatency", True))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False)) and not interactive
        picked = behavior.get("selected_ids")

        if apply_fix and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool applies volume and streaming fixes in the Wwise project."
            )

        self.log("=" * 50, page)
        self.log(self.t("tool_title_format", self.t("smart_review_suite_title")), page)
        self.log("=" * 50, page)

        if not any((check_volume, check_bus, check_streaming, check_concurrency)):
            message = self.t("smart_review_suite_error_no_rule")
            self.log(message, page)
            return self._suite_result(message, [], can_fix=False, success=False)

        if not include_selected and not include_children:
            message = self.t("error_select_scope")
            self.log(message, page)
            return self._suite_result(message, [], can_fix=False, success=False)

        target = self._target_from_params(params, tool_params)
        try:
            selected = check_scope(target, self._resolve_target_objects(target))
        except PropertyReadError as exc:
            return self._suite_result(str(exc), [], can_fix=False, success=False)
        if self.is_cancelled():
            return self._suite_result("Operation cancelled.", [], can_fix=False, success=False)
        if not selected:
            if picked:
                return self._suite_result("No selected review rows remain.", [], can_fix=False, success=False)
            self.log(self.t("no_selection"), page)
            return self._suite_result("No target objects found.", [], can_fix=False)

        self._print_selected(selected, page)
        # Project resolution already returned every descendant of the root.
        # With "children only", exclude immediate children of that root: they
        # are selected objects but not descendants of another selected object.
        if target["mode"] == "project" and include_selected:
            all_objects = self._dedupe_objects(selected)
        elif target["mode"] == "project":
            if all(obj.get("path") for obj in selected):
                paths = {obj["path"] for obj in selected}
                descendants = [obj for obj in selected if obj["path"].rpartition("\\")[0] in paths]
            else:
                # A legacy response can omit paths. Only the first level needs querying.
                result = self.safe_call_waapi("ak.wwise.core.object.get", {
                    "from": {"path": [target.get("root") or "\\Actor-Mixer Hierarchy"]},
                    "transform": [{"select": ["children"]}],
                    "options": {"return": ["id"]},
                })
                rows = result.get("return") if isinstance(result, dict) and "error" not in result else None
                if not isinstance(rows, list) or any(not isinstance(row, dict) or not row.get("id") for row in rows):
                    return self._suite_result("Could not read project children.", [], can_fix=False, success=False)
                direct_ids = {row["id"] for row in rows}
                descendants = [obj for obj in selected if obj.get("id") not in direct_ids]
            all_objects = self._dedupe_objects(descendants)
        else:
            try:
                all_objects = self._collect_review_objects(selected, include_selected, include_children, page)
            except PropertyReadError as exc:
                return self._suite_result(str(exc), [], can_fix=False, success=False)
        if self.is_cancelled():
            self.log(self.t("task_cancelled"), page)
            return self._suite_result("Operation cancelled.", [], can_fix=False, success=False)

        self.log(f"\n{self.t('found_count', len(all_objects), 'objects')}", page)

        issues: List[ReviewIssue] = []
        sounds = self._filter_sounds(all_objects)
        evidence = {}

        if check_volume:
            self.log("\n" + self.t("smart_review_suite_running_volume"), page)
            volume_result = self._bind_check_tool(CheckVolumeTool())._run_core(
                all_objects,
                apply_fix=False,
                page=page,
            )
            issues.extend(self._issues_from_volume(volume_result))
            evidence["volume"] = [volume_result.items, volume_result.plan]
            failed = self._suite_core_failure(volume_result)
            if failed is not None:
                return failed

        if check_bus:
            self.log("\n" + self.t("smart_review_suite_running_bus"), page)
            bus_objects = [obj for obj in all_objects if obj.get("type") != "AudioFileSource"]
            bus_result = self._bind_check_tool(CheckBusTool())._run_core(
                bus_objects, page=page, direct_only=bus_direct_only,
            )
            issues.extend(self._issues_from_bus(bus_result))
            evidence["bus"] = [bus_result.items, bus_result.plan]
            failed = self._suite_core_failure(bus_result)
            if failed is not None:
                return failed

        if check_streaming:
            self.log("\n" + self.t("smart_review_suite_running_streaming"), page)
            streaming_result = self._bind_check_tool(CheckStreamingTool())._run_core(
                sounds,
                threshold=streaming_threshold,
                check_zerolatency=check_zerolatency,
                output_all=output_all,
                apply_fix=False,
                page=page,
            )
            issues.extend(self._issues_from_streaming(streaming_result))
            evidence["streaming"] = [streaming_result.items, streaming_result.plan]
            failed = self._suite_core_failure(streaming_result)
            if failed is not None:
                return failed

        if check_concurrency:
            self.log("\n" + self.t("smart_review_suite_running_concurrency"), page)
            concurrency_result = self._bind_check_tool(CheckConcurrencyTool())._run_core(
                sounds,
                page=page,
                output_all=output_all,
            )
            issues.extend(self._issues_from_concurrency(concurrency_result))
            evidence["concurrency"] = [concurrency_result.items, concurrency_result.plan]
            failed = self._suite_core_failure(concurrency_result)
            if failed is not None:
                return failed

        self.update_progress(0, 0, page)
        if self._live_approval is not None:
            self.verify_live_plan([selected, all_objects, self._read_params(), evidence, issues])
        if picked is not None:
            try:
                self._validate_selection(issues, picked)
            except ValueError as exc:
                return self._suite_result(str(exc), [], can_fix=False, success=False)
            picked_set = set(picked)
            for issue in issues:
                if issue.fixable and self._issue_row_id(issue) not in picked_set:
                    issue.status = "not_selected"
        if not issues:
            message = self.t("smart_review_suite_no_issues")
            self.log(f"\n{message}", page)
            return self._suite_result(message, [], can_fix=False)

        fixable_count = len(picked) if picked else sum(issue.fixable for issue in issues)
        if apply_fix:
            result = self._execute_fix(issues, page, selected_ids=picked)
            if result.success and fixable_count:
                verified = result.plan["verification"]["verified"]
                result.message = f"Applied suite fixes. {verified} verified out of {fixable_count} requested."
            return result

        if interactive:
            self._display_summary(issues, fixable_count, output_all, page)
            message = self.t(
                "smart_review_suite_summary_total", len(issues), fixable_count, len(issues) - fixable_count
            )
        else:
            message = f"Dry run: {len(issues)} smart review issue(s) found."
        return self._suite_result(message, issues, can_fix=bool(fixable_count))

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["behavior"]["properties"]["selected_ids"] = {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "uniqueItems": True,
            "description": (
                "WAAPI CLI only. Limit changes to exact row_id values from plan.changes. Omit for all eligible rows."
            ),
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Smart Review Suite options. "
                "Run all selected rules in one tools run; do not spawn one process per rule "
                "or per object (and do not fan out to the four individual check tools)."
            ),
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "WWU only. Saved .wproj from a verified Wwise build with explicit Sound GUIDs.",
                },
                "check_volume": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run Volume Fader Inspector.",
                },
                "check_bus": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run Bus Routing Auditor.",
                },
                "bus_direct_only": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Check only direct Master Audio Bus assignments. By default inherited routes are included."
                    ),
                },
                "check_streaming": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run Smart Streaming Auditor.",
                },
                "check_concurrency": {
                    "type": "boolean",
                    "default": True,
                    "description": "Run Concurrency Limit Recursive Validation.",
                },
                "include_selected": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include the resolved target objects themselves.",
                },
                "include_children": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Include descendants online. WWU checks explicit Sound IDs only and defaults to false."
                    ),
                },
                "streaming_threshold": {
                    "type": "number",
                    "default": 5,
                    "minimum": 0,
                    "maximum": 999,
                    "description": "Minimum WAV duration in seconds for the streaming check.",
                },
                "check_zerolatency": {
                    "type": "boolean",
                    "default": True,
                    "description": "Also require IsZeroLatency on sounds at or above the duration threshold.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_write_recipe(self) -> str:
        return (
            "Default is dry-run. WAAPI --apply writes volume and streaming fixes only. "
            "WWU preview needs project_file and explicit Sound target.ids. For --apply pass "
            "behavior.plan_id and the specific change row IDs in behavior.selected_ids. "
            "Run all selected rules in one `tools run smart_review_suite`. "
            "Do not spawn one process per rule, per object, or per individual check tool."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict):
            return False, "behavior must be a JSON object."
        saved = behavior.get("backend") == "wwu"
        checked = params
        if saved and behavior.get("apply_fix") and not behavior.get("recover"):
            if not self._valid_row_ids(behavior.get("selected_ids")):
                return False, "Choose explicit WWU review row IDs in behavior.selected_ids."
            checked = {**params, "behavior": {k: v for k, v in behavior.items() if k != "selected_ids"}}
        valid, error = validate_request(checked, can_write=True)
        if not valid:
            return False, error
        if behavior.get("backend") == "wwu":
            if behavior.get("recover") is False or "live_plan_id" in behavior:
                return False, "Only confirmed WWU plans or explicit recovery are supported."
            if not tool_params.get("include_selected", True) or tool_params.get("include_children", False):
                return (
                    False,
                    "WWU review requires explicit Sound IDs, include_selected=true and include_children=false.",
                )
        if "selected_ids" in params or "selected_ids" in tool_params:
            return False, "Set review rows only in behavior.selected_ids."
        if "apply_fix" in behavior and not isinstance(behavior["apply_fix"], bool):
            return False, "behavior.apply_fix must be a boolean."
        if "selected_ids" in behavior and not self._valid_row_ids(behavior["selected_ids"]):
            return False, "behavior.selected_ids must be a nonempty list of unique review row IDs."

        for key in _BOOL_PARAM_KEYS:
            if key in tool_params and not isinstance(tool_params[key], bool):
                return False, f"tool_params.{key} must be a boolean."

        threshold = tool_params.get("streaming_threshold")
        if "streaming_threshold" in tool_params:
            if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
                return False, "tool_params.streaming_threshold must be a number."
            if not 0 <= threshold <= 999:
                return False, "tool_params.streaming_threshold must be between 0 and 999 seconds."

        if not any(tool_params.get(key, True) for key in _RULE_PARAM_KEYS):
            return False, (
                "At least one of tool_params.check_volume, check_bus, "
                "check_streaming, or check_concurrency must be true."
            )
        if tool_params.get("include_selected", True) is False and tool_params.get("include_children", True) is False:
            return False, (
                "At least one of tool_params.include_selected or "
                "tool_params.include_children must be true."
            )
        return True, ""

    def _read_params(self) -> Dict:
        """Read UI parameters or restored scheduled parameters."""
        params = dict(self._snapshot_params)
        if hasattr(self, "_param_check_volume"):
            params.update(
                {
                    "check_volume": self._param_check_volume.isChecked(),
                    "check_bus": self._param_check_bus.isChecked(),
                    "bus_direct_only": self._param_bus_direct_only.isChecked(),
                    "check_streaming": self._param_check_streaming.isChecked(),
                    "check_concurrency": self._param_check_concurrency.isChecked(),
                    "include_selected": self._param_include_selected.isChecked(),
                    "include_children": self._param_include_children.isChecked(),
                    "streaming_threshold": self._param_streaming_threshold.value(),
                    "check_zerolatency": self._param_check_zerolatency.isChecked(),
                }
            )
        return params

    def _collect_review_objects(
        self,
        selected: List[Dict],
        include_selected: bool,
        include_children: bool,
        page,
    ) -> List[Dict]:
        """Collect selected objects and descendants for all checks."""
        all_objects = []
        if include_selected:
            all_objects.extend(selected)

        if include_children:
            total_selected = max(1, len(selected))
            for idx, obj in enumerate(selected):
                if self.is_cancelled():
                    self.update_progress(0, 0, page)
                    return []
                self.update_progress(idx + 1, total_selected, page)
                result = self.safe_call_waapi(
                    "ak.wwise.core.object.get",
                    {
                        "from": {"id": [obj["id"]]},
                        "transform": [{"select": ["descendants"]}],
                        "options": {"return": ["id", "name", "type", "path"]},
                    },
                )
                if self.is_cancelled():
                    self.update_progress(0, 0, page)
                    return []
                rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
                check_scope({}, rows)
                all_objects.extend(rows)

        return self._dedupe_objects(all_objects)

    @staticmethod
    def _issue_row_id(issue: "ReviewIssue") -> str:
        """Stable per-row id: object id + fixed property (one object may have
        both a Volume and a Streaming row in the same report)."""
        obj_id = str((issue.obj or {}).get("id") or "")
        return f"{obj_id}|{issue.fix_property or issue.rule}"

    @staticmethod
    def _valid_row_ids(values):
        return (isinstance(values, list) and bool(values)
                and all(isinstance(value, str) and value.strip() for value in values)
                and len(set(values)) == len(values))

    @classmethod
    def _validate_selection(cls, issues, selected_ids):
        allowed = [cls._issue_row_id(issue) for issue in issues if issue.fixable]
        if (not cls._valid_row_ids(selected_ids) or len(set(allowed)) != len(allowed)
                or not set(selected_ids).issubset(allowed)):
            raise ValueError("behavior.selected_ids includes a missing, duplicate or non-fixable review row.")

    @classmethod
    def _filter_issues_by_selection(
        cls,
        issues: List["ReviewIssue"],
        selected_ids: Optional[List[str]],
    ) -> List["ReviewIssue"]:
        """Keep only checked rows; None (legacy callers) keeps everything."""
        if selected_ids is None:
            return list(issues)
        picked = {str(value) for value in selected_ids}
        return [issue for issue in issues if cls._issue_row_id(issue) in picked]

    def _execute_fix(self, issues: List[ReviewIssue], page, selected_ids: Optional[List[str]] = None) -> ToolResult:
        """Fix safe auto-fix issues: volume, streaming and zero latency.

        ``selected_ids`` limits the fix to rows checked in the prompt.
        """
        if selected_ids is not None:
            self._validate_selection(issues, selected_ids)
        selected = self._filter_issues_by_selection([issue for issue in issues if issue.fixable], selected_ids)
        if not selected:
            return self._suite_result(self.t("smart_review_suite_no_fixable"), issues, can_fix=False)

        self.log("\n" + self.t("smart_review_suite_fix_start", len(selected)), page)
        # One issue per property, even when several issues share the same Sound.
        rows = [{"obj": issue.obj, "issue": issue} for issue in selected]
        fixed_count, failed_count = apply_properties(
            self, rows, lambda row: {row["issue"].fix_property: row["issue"].fix_value},
            "Smart Review Auto Fix", page,
        )
        for issue in issues:
            issue.status = "not_selected" if issue.fixable else "report_only"
        for row in rows:
            issue = row["issue"]
            issue.status = row["status"]
            issue.reason = row["reason"]
            issue.actual_value = row["verification"][0]["actual_value"]
        message = self.t("smart_review_suite_fix_result", fixed_count, len(selected))
        message, success = apply_summary(self, message, rows, fixed_count, failed_count)
        result = self._suite_result(message, issues, can_fix=False, success=success)
        result = with_verification(result, rows)
        self.log(result.message, page)
        return result

    def _export_issues(self, issues: List[ReviewIssue], page):
        """Export unified smart review report."""
        self.show_csv_export_dialog(
            title=self.t("save_report"),
            default_filename="Smart_Review_Report",
            headers=self._suite_headers(),
            items=issues,
            row_func=self._suite_issue_row,
            on_saved=lambda path: self.log(self.t("report_saved_to", path), page),
            on_cancelled=lambda: self.log(self.t("save_cancelled_msg"), page),
            page=page,
        )

    def _display_summary(self, issues: List[ReviewIssue], fixable_count: int, output_all: bool, page):
        self.log(self.t("smart_review_suite_summary_title"), page)
        self.log(
            self.t("smart_review_suite_summary_total", len(issues), fixable_count, len(issues) - fixable_count), page
        )
        display_count = len(issues) if output_all else min(len(issues), 20)
        self.log(self.t("smart_review_suite_issue_preview", display_count), page)
        for issue in issues[:display_count]:
            self.log(f"  [X] {self._format_issue_preview(issue)}", page)
        if len(issues) > display_count:
            self.log(f"  ... {self.t('and_more', len(issues) - display_count)}", page)

    def _format_issue_preview(self, issue: ReviewIssue) -> str:
        """Format one issue for dialogs and logs."""
        fixable = self.t("smart_review_suite_fixable") if issue.fixable else self.t("smart_review_suite_manual")
        return f"{issue.rule} | {issue.obj.get('name', '')} | {fixable}"

    def _filter_sounds(self, objects: List[Dict]) -> List[Dict]:
        """Return unique Sound objects from collected objects."""
        return self._dedupe_objects([obj for obj in objects if obj.get("type") == "Sound"])

    def _dedupe_objects(self, objects: List[Dict]) -> List[Dict]:
        """Remove duplicate objects by id while preserving order."""
        seen = set()
        result = []
        for obj in objects:
            obj_id = identity(obj.get("id"))
            if obj_id in seen:
                continue
            seen.add(obj_id)
            result.append(obj)
        return result

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects."""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects) - 10)}", page)

    def _bind_check_tool(self, tool: BaseTool) -> BaseTool:
        """Share this suite's WAAPI/runtime with a native check tool instance."""
        tool._context = self._context
        tool._waapi_helper = self._waapi_helper
        tool._logger = self._logger
        tool._progress_callback = self._progress_callback
        tool._headless_cancel_checker = getattr(self, "_headless_cancel_checker", None)
        tool.safe_call_waapi = self.safe_call_waapi
        tool.call_waapi = self.call_waapi
        tool.begin_undo_group = self.begin_undo_group
        tool.log = self.log
        tool.update_progress = self.update_progress
        tool.is_cancelled = self.is_cancelled
        return tool

    def _suite_core_failure(self, result: Optional[ToolResult]) -> Optional[ToolResult]:
        if self.is_cancelled():
            self.log(self.t("task_cancelled"), None)
            return self._suite_result("Operation cancelled.", [], can_fix=False, success=False)
        if result is not None and not result.success:
            return self._suite_result(result.message or "Check failed.", [], can_fix=False, success=False)
        return None

    def _issues_from_volume(self, result: ToolResult) -> List[ReviewIssue]:
        volume_prop = self._get_property_name("Volume")
        issues: List[ReviewIssue] = []
        for item in result.items or []:
            if not isinstance(item, dict):
                continue
            obj = item.get("obj") or {}
            volume = item.get("volume")
            issues.append(
                ReviewIssue(
                    rule=self.t("smart_review_suite_rule_volume"),
                    severity="Warning",
                    fixable=True,
                    obj=obj,
                    path=obj.get("path", ""),
                    current=f"Volume={volume}",
                    expected="Volume=0",
                    details=self.t("smart_review_suite_issue_volume", volume),
                    fix_property=volume_prop,
                    old_value=volume,
                    fix_value=0,
                )
            )
        return issues

    def _issues_from_bus(self, result: ToolResult) -> List[ReviewIssue]:
        issues: List[ReviewIssue] = []
        for item in result.items or []:
            if not isinstance(item, dict):
                continue
            obj = item.get("obj") or {}
            override = item.get("override", False)
            bus_name = item.get("bus_name") or item.get("bus") or ""
            reason = "OverrideOutput=True" if override else "OutputBus is Master Audio Bus"
            issues.append(
                ReviewIssue(
                    rule=self.t("smart_review_suite_rule_bus"),
                    severity="Warning",
                    fixable=False,
                    obj=obj,
                    path=item.get("path", obj.get("path", "")),
                    current=f"OutputBus={bus_name}, OverrideOutput={override}",
                    expected=self.t("smart_review_suite_expected_bus"),
                    details=self.t("smart_review_suite_issue_bus", reason),
                )
            )
        return issues

    def _issues_from_streaming(self, result: ToolResult) -> List[ReviewIssue]:
        streaming_prop = self._get_property_name("IsStreamingEnabled")
        zerolatency_prop = self._get_property_name("IsZeroLatency")
        issues: List[ReviewIssue] = []
        for item in result.items or []:
            if not isinstance(item, dict):
                continue
            obj = item.get("obj") or {}
            path = item.get("path", obj.get("path", ""))
            duration = item.get("duration")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                duration_text = f"{duration:.2f}"
            else:
                duration_text = "-"
            if item.get("issue_type") == "ZeroLatency":
                issues.append(
                    ReviewIssue(
                        rule=self.t("smart_review_suite_rule_zero_latency"),
                        severity="Warning",
                        fixable=True,
                        obj=obj,
                        path=path,
                        current=f"Duration={duration_text}s, IsZeroLatency={item.get('is_zerolatency')}",
                        expected="IsZeroLatency=True",
                        details=self.t("smart_review_suite_issue_zero_latency", duration_text),
                        fix_property=zerolatency_prop,
                        old_value=item.get("is_zerolatency"),
                        fix_value=True,
                    )
                )
                continue
            issues.append(
                ReviewIssue(
                    rule=self.t("smart_review_suite_rule_streaming"),
                    severity="Warning",
                    fixable=True,
                    obj=obj,
                    path=path,
                    current=f"Duration={duration_text}s, IsStreamingEnabled={item.get('is_streaming')}",
                    expected="IsStreamingEnabled=True",
                    details=self.t("smart_review_suite_issue_streaming", duration_text),
                    fix_property=streaming_prop,
                    old_value=item.get("is_streaming"),
                    fix_value=True,
                )
            )
        return issues

    def _issues_from_concurrency(self, result: ToolResult) -> List[ReviewIssue]:
        issues: List[ReviewIssue] = []
        for item in result.items or []:
            if not isinstance(item, dict):
                continue
            obj = {
                "id": item.get("id", ""),
                "name": item.get("name", ""),
                "type": "Sound",
                "path": item.get("path", ""),
            }
            issues.append(
                ReviewIssue(
                    rule=self.t("smart_review_suite_rule_concurrency"),
                    severity="Warning",
                    fixable=False,
                    obj=obj,
                    path=item.get("path", ""),
                    current=self.t("smart_review_suite_current_concurrency_none"),
                    expected=self.t("smart_review_suite_expected_concurrency"),
                    details=item.get("ancestors", ""),
                )
            )
        return issues

    def _suite_headers(self) -> List[str]:
        return [
            self.t("smart_review_suite_header_rule"),
            self.t("smart_review_suite_header_severity"),
            self.t("smart_review_suite_header_fixable"),
            self.t("smart_review_suite_header_name"),
            self.t("smart_review_suite_header_path"),
            self.t("smart_review_suite_header_type"),
            self.t("smart_review_suite_header_current"),
            self.t("smart_review_suite_header_expected"),
            self.t("smart_review_suite_header_details"),
            self.t("smart_review_suite_header_status"),
            self.t("smart_review_suite_header_actual"),
            self.t("smart_review_suite_header_reason"),
        ]

    def _suite_issue_row(self, issue: ReviewIssue) -> List[str]:
        return [
            issue.rule,
            issue.severity,
            self.t("smart_review_suite_yes") if issue.fixable else self.t("smart_review_suite_no"),
            issue.obj.get("name", ""),
            issue.path,
            issue.obj.get("type", ""),
            issue.current,
            issue.expected,
            issue.details,
            issue.status,
            "" if issue.actual_value is None else str(issue.actual_value),
            issue.reason,
        ]

    def _suite_result(
        self,
        message: str,
        items: List[ReviewIssue],
        *,
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=self._suite_headers(),
            row_func=self._suite_issue_row,
            filename_base="Smart_Review_Report",
            can_fix=can_fix,
            plan={"backend": "waapi", "changes": [
                {"guid": issue.obj["id"], "property": issue.fix_property, "target_value": issue.fix_value,
                 "row_id": self._issue_row_id(issue), "old_value": issue.old_value}
                for issue in items if issue.fixable and issue.status != "not_selected"
            ]},
        )

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        return query_live_targets(self, target)

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version."""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    def supports_scheduled(self) -> bool:
        """The suite can run headless and exports/fixes only after user interaction in UI mode."""
        return False

    def get_params_snapshot(self) -> dict:
        """Return current parameter values."""
        return dict(self._read_params())

    def apply_params_snapshot(self, params: dict) -> None:
        """Restore parameter values for future execution."""
        self._snapshot_params.update(params or {})
        if hasattr(self, "_param_check_volume"):
            self._param_check_volume.setChecked(self._snapshot_params.get("check_volume", True))
            self._param_check_bus.setChecked(self._snapshot_params.get("check_bus", True))
            self._param_bus_direct_only.setChecked(self._snapshot_params.get("bus_direct_only", False))
            self._param_check_streaming.setChecked(self._snapshot_params.get("check_streaming", True))
            self._param_check_concurrency.setChecked(self._snapshot_params.get("check_concurrency", True))
            self._param_include_selected.setChecked(self._snapshot_params.get("include_selected", True))
            self._param_include_children.setChecked(self._snapshot_params.get("include_children", True))
            self._param_streaming_threshold.setValue(self._snapshot_params.get("streaming_threshold", 5))
            self._param_check_zerolatency.setChecked(self._snapshot_params.get("check_zerolatency", True))

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
