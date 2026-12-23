from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..base_tool import BaseTool
from ..live_properties import PropertyReadError, check_scope
from ..live_targets import query_live_targets
from ..registry import register_tool
from ..utils import ToolResult, finish_undo_group, report_undo_failure
from ..wwu_request import validate_request
from .models import EmptyIssue, ScanOptions
from .references import incoming_references, verify_current_references
from .scanners import EmptyAudioStructureScanner, EmptyEventScanner


@register_tool(
    tool_id="check_empty_structures",
    display_name="tool.check_empty_structures.name",
    description="tool.check_empty_structures.desc",
    help_key="tool.check_empty_structures.help",
    category="smart_detect",
    order=104,
    icon="resources/icons/empty_box.svg",
    icon_theme_aware=True,
)
class CheckEmptyStructuresTool(BaseTool):
    """Combined scanner and cleaner for empty audio structures and empty Events."""

    _auto_fix_excluded = False
    _auto_fix_text_key = 'auto_fix_clean_by_standard'
    _cli_supported = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_supported_backends = ("waapi", "wwu")
    _cli_can_export = True
    _cli_can_fix = True

    def __init__(self):
        super().__init__()
        self._snapshot_params = {
            "check_empty_structures": True,
            "check_empty_events": True,
            "structure_scope": "selection",
            "event_scope": "selection",
            "exclude_voice": True,
            "require_source": True,
            "require_existing_file": False,
            "include_work_units": False,
            "require_valid_action_target": True,
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        options = self._read_options()
        return {
            "target": {"mode": options.structure_scope},
            "tool_params": {
                "check_empty_structures": options.check_empty_structures,
                "check_empty_events": options.check_empty_events,
                "structure_scope": options.structure_scope,
                "event_scope": options.event_scope,
                "exclude_voice": options.exclude_voice,
                "require_source": options.require_source,
                "require_existing_file": options.require_existing_file,
                "include_work_units": options.include_work_units,
                "require_valid_action_target": options.require_valid_action_target,
            },
            "behavior": {"apply_fix": bool(self.auto_fix)},
        }

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the empty-structure scan in CLI/headless mode. Deletes only when apply_fix is true."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        target = self._target_from_params(params, tool_params)
        if target["mode"] == "project" and not target.get("root"):
            # An explicit whole-project request can use each scanner's own root.
            tool_params.setdefault("structure_scope", "project")
            tool_params.setdefault("event_scope", "project")
        options = self._options_from_tool_params(tool_params)
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        if behavior.get("backend") == "wwu":
            from .offline import review_saved
            return review_saved(self, tool_params["project_file"], target, options)
        apply_fix = bool(behavior.get("apply_fix", False))
        self._current_cli_target = target

        self.log("=" * 50, None)
        self.log(self.t("tool_title_format", self.t("check_empty_structures_title")), None)
        self.log("=" * 50, None)

        return self._run_core(options, target, apply_fix=apply_fix, context=context, page=None)

    def _run_core(
        self,
        options: ScanOptions,
        target: Dict[str, Any],
        *,
        apply_fix: bool,
        context,
        page=None,
    ) -> ToolResult:
        if not options.check_empty_structures and not options.check_empty_events:
            message = self.t("check_empty_structures_error_no_rule")
            self.log(message, page)
            return self._result(message, [], can_fix=False, success=False)

        if apply_fix and context and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool deletes empty Wwise structures and Events."
            )

        try:
            resolved = self._resolve_target_objects(target) if options.needs_selection else []
            resolved = check_scope(target, resolved)
        except PropertyReadError as error:
            return self._result(str(error), [], can_fix=False, success=False)
        issues, structure_stats, event_stats, aborted = self._collect_issues(
            options, page, get_selected=lambda: resolved
        )
        if aborted == "no_selection":
            self.log(self.t("no_selection"), page)
            return self._result("No target objects found.", [], can_fix=False)
        if aborted == "cancelled":
            self.log(self.t("task_cancelled"), page)
            return self._result("Operation cancelled.", issues, can_fix=False, success=False)

        self._classify_candidates(issues)
        eligible = [item for item in issues if item.verification == "planned"]
        unknown = event_stats.get("unverified_event_count", 0) + sum(
            item.verification == "unverified" for item in issues)
        protected = len(issues) - len(eligible)
        self._display_results(issues, structure_stats, event_stats, options, page)
        self.update_progress(0, 0, page)

        self.verify_live_plan([options, resolved, issues])
        outcome = {}
        if apply_fix and issues:
            deleted, failed = self._execute_cleanup(eligible, page, show_dialog=False, options=options, outcome=outcome)
            message = f"Deleted {deleted} empty object(s); {failed} failed."
            result = self._result(message, issues, can_fix=False, success=not (failed or protected or unknown))
        else:
            message = (self.t("check_empty_structures_eligibility", len(issues), len(eligible))
                       if issues else self.t("check_empty_structures_no_issues"))
            result = self._result(message, issues, can_fix=bool(eligible), success=not (apply_fix and unknown))
        if event_stats:
            result.plan = event_stats
            counts = event_stats.get("action_counts", {})
            if counts.get("unknown") or counts.get("dangling"):
                summary = self.t("check_empty_structures_target_summary", counts.get("dangling", 0),
                                 counts.get("unknown", 0))
                result.message = f"{result.message} {summary}" if issues else summary
        if protected:
            result.message += " " + self.t("check_empty_structures_preserved", protected)
        if issues:
            result.plan = {**(result.plan or {}), "eligible_count": len(eligible), "protected_count": protected,
                           "unverified_count": unknown, "deletions": [
                {"guid": item.object_id, "status": item.verification, "detail": item.verification_detail}
                for item in issues
            ]}
        return report_undo_failure(result, outcome)

    def _classify_candidates(self, issues):
        """The SFX filter is useful for diagnostics, never permission to delete a subtree."""
        candidates = []
        for item in issues:
            if item.object_type == "WorkUnit":
                reason = "work_unit"
            elif item.invalid_sound_count or item.valid_sfx_count:
                reason = "contains_sound"
            elif item.action_count:
                reason = "contains_action"
            elif item.verification != "planned":
                continue
            elif item.object_type not in EmptyAudioStructureScanner.DEFAULT_STRUCTURE_TYPES | {"Event"}:
                reason = "unsupported"
            else:
                candidates.append(item)
                continue
            item.verification = "protected"
            item.verification_detail = reason
        if not candidates:
            return
        try:
            incoming = incoming_references(self, candidates)
        except Exception as exc:
            for item in candidates:
                item.verification = "unverified"
                item.verification_detail = f"references_unverified: {exc}"
            return
        for item in candidates:
            if item.object_id in incoming:
                item.verification = "protected"
                item.verification_detail = f"incoming_reference: {incoming[item.object_id]}"

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        defaults = dict(self._snapshot_params)
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Empty structure and Event scan options. Defaults match the GUI snapshot. "
                "Both rules default to the selected targets. "
                "Several objects: one tools run, not N processes."
            ),
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "Saved .wproj for read-only WWU review. Use target.mode=project or target.ids.",
                },
                "check_empty_structures": {
                    "type": "boolean",
                    "default": defaults["check_empty_structures"],
                    "description": "Scan Actor-Mixer containers that have no valid Sound SFX in their subtree.",
                },
                "check_empty_events": {
                    "type": "boolean",
                    "default": defaults["check_empty_events"],
                    "description": "Scan Events that have no valid Action children.",
                },
                "structure_scope": {
                    "type": "string",
                    "enum": ["selection", "project"],
                    "default": defaults["structure_scope"],
                    "description": "Scope for empty audio structure scanning.",
                },
                "event_scope": {
                    "type": "string",
                    "enum": ["selection", "project"],
                    "default": defaults["event_scope"],
                    "description": (
                        "Scope for empty Event scanning. "
                        "Use project explicitly for the full Events tree."
                    ),
                },
                "exclude_voice": {
                    "type": "boolean",
                    "default": defaults["exclude_voice"],
                    "description": "Ignore Voice Sound objects when judging a structure as empty.",
                },
                "require_source": {
                    "type": "boolean",
                    "default": defaults["require_source"],
                    "description": "A Sound counts as valid SFX only when it has a Source child.",
                },
                "require_existing_file": {
                    "type": "boolean",
                    "default": defaults["require_existing_file"],
                    "description": "AudioFileSource counts only when the original WAV file exists on disk.",
                },
                "include_work_units": {
                    "type": "boolean",
                    "default": defaults["include_work_units"],
                    "description": "Include Work Unit objects in empty-structure scanning.",
                },
                "require_valid_action_target": {
                    "type": "boolean",
                    "default": defaults["require_valid_action_target"],
                    "description": (
                        "Check unique Action targets. Events with dangling Actions are report-only. "
                        "plan.coverage reports dangling and unverified references."
                    ),
                },
                "scope": {
                    "type": "string",
                    "enum": ["selection", "project"],
                    "description": "Legacy shortcut used only when target is omitted.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "check_empty_structures": True,
                "check_empty_events": True,
                "structure_scope": "selection",
                "event_scope": "selection",
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "Default is dry-run. WAAPI --apply deletes only verified, unreferenced leaves. "
            "WWU is read-only. Set tool_params.project_file and target.mode=project or explicit target.ids. "
            "event_scope defaults to selection. A whole-project target or event_scope=project scans all Events. "
            "Batch multiple objects in a single run."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        if not isinstance(params.get("tool_params", {}), dict):
            return False, "tool_params must be a JSON object."
        tool_params = self._extract_tool_params(params)
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or type(behavior.get("apply_fix", False)) is not bool:
            return False, "behavior.apply_fix must be a boolean."
        target = params.get("target", {})
        if not isinstance(target, dict) or target.get("mode", "selection") not in self._cli_supports_targets:
            return False, "Invalid target mode."

        bool_fields = (
            "check_empty_structures",
            "check_empty_events",
            "exclude_voice",
            "require_source",
            "require_existing_file",
            "include_work_units",
            "require_valid_action_target",
        )
        for field in bool_fields:
            if field in tool_params and not isinstance(tool_params[field], bool):
                return False, f"tool_params.{field} must be a boolean."

        for field in ("structure_scope", "event_scope", "scope", "scan_scope"):
            if field in tool_params and tool_params[field] not in ("selection", "project"):
                return False, f"tool_params.{field} must be either 'selection' or 'project'."

        options = self._options_from_tool_params(tool_params)
        if not options.check_empty_structures and not options.check_empty_events:
            return (
                False,
                "At least one of tool_params.check_empty_structures or tool_params.check_empty_events must be true.",
            )
        if behavior.get("backend") == "wwu":
            if "live_plan_id" in behavior:
                return False, "WWU is read-only. Remove behavior.live_plan_id."
            if target.get("mode") == "ids" and set(target) != {"mode", "ids"}:
                return False, "WWU target.ids must not be combined with other target fields."
            expected = "project" if target.get("mode") == "project" else "selection"
            for field in ("structure_scope", "event_scope", "scope", "scan_scope"):
                if tool_params.get(field, expected) != expected:
                    return False, f"WWU tool_params.{field} conflicts with the explicit target."
        elif not options.needs_selection and (target.get("mode") in ("ids", "paths", "waql") or target.get("root")):
            return False, "The enabled project scopes would ignore the explicit target."
        return validate_request(params, can_write=False, allow_project=True)

    def _options_from_tool_params(self, tool_params: Dict[str, Any]) -> ScanOptions:
        params = dict(self._snapshot_params)
        for key in ScanOptions.__dataclass_fields__:
            if key in tool_params:
                params[key] = tool_params[key]
        return ScanOptions(**params)

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            scope = tool_params.get("scope", "selection")
            target = {"mode": "project"} if scope == "project" else {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        return query_live_targets(self, target)

    def _collect_issues(
        self,
        options: ScanOptions,
        page,
        get_selected: Optional[Callable[[], List[Dict]]] = None,
    ) -> Tuple[List[EmptyIssue], Dict, Dict, str]:
        """Scan empty structures and/or Events. aborted is '', 'no_selection', or 'cancelled'."""
        get_selected = get_selected or self.get_selected_objects
        issues: List[EmptyIssue] = []
        structure_stats: Dict = {}
        event_stats: Dict = {}
        total_steps = int(options.check_empty_structures) + int(options.check_empty_events)
        completed_steps = 0

        if options.check_empty_structures:
            if options.structure_scope == "selection":
                selected = get_selected()
                if not selected:
                    return [], {}, {}, "no_selection"
                self._print_selected(selected, page)

            self.log("\n" + self.t("check_empty_structures_scanning_structures"), page)
            scanner = EmptyAudioStructureScanner(
                self.safe_call_waapi,
                get_selected,
                self._get_property_name,
                self.is_cancelled,
                lambda current, total: self.update_progress(current, total, page),
            )
            structure_issues, structure_stats = scanner.scan(options)
            if self.is_cancelled() or structure_stats.get("cancelled"):
                return issues, structure_stats, event_stats, "cancelled"
            issues.extend(structure_issues)
            completed_steps += 1
            self.update_progress(completed_steps, total_steps, page)

        if options.check_empty_events:
            if options.event_scope == "selection" and not get_selected():
                return issues, structure_stats, {}, "no_selection"

            self.log("\n" + self.t("check_empty_structures_scanning_events"), page)
            scanner = EmptyEventScanner(
                self.safe_call_waapi,
                get_selected,
                self.is_cancelled,
                lambda current, total: self.update_progress(current, total, page),
                target_lookup=self.call_waapi,
            )
            event_issues, event_stats = scanner.scan(options)
            if self.is_cancelled() or event_stats.get("cancelled"):
                return issues, structure_stats, event_stats, "cancelled"
            issues.extend(event_issues)
            completed_steps += 1
            self.update_progress(completed_steps, total_steps, page)

        return issues, structure_stats, event_stats, ""

    def _result(
        self,
        message: str,
        issues: List[EmptyIssue],
        *,
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=issues,
            headers=self._report_headers(),
            row_func=self._issue_row,
            filename_base="Empty_Structure_Event_Report",
            can_fix=can_fix,
        )

    def _report_headers(self) -> List[str]:
        return [
            self.t("check_empty_structures_header_issue_type"),
            self.t("check_empty_structures_header_name"),
            self.t("check_empty_structures_header_object_type"),
            self.t("check_empty_structures_header_path"),
            self.t("check_empty_structures_header_reason"),
            self.t("check_empty_structures_header_detail"),
            self.t("check_empty_structures_header_valid_sfx_count"),
            self.t("check_empty_structures_header_invalid_sound_count"),
            self.t("check_empty_structures_header_action_count"),
            self.t("check_empty_structures_header_status"),
            self.t("check_empty_structures_header_protection"),
        ]

    def _issue_row(self, issue: EmptyIssue) -> List[str]:
        return [
            self._issue_type_label(issue.issue_type),
            issue.object_name,
            issue.object_type,
            issue.object_path,
            issue.reason,
            issue.detail,
            str(issue.valid_sfx_count),
            str(issue.invalid_sound_count),
            str(issue.action_count),
            issue.verification,
            issue.verification_detail,
        ]

    def _read_options(self) -> ScanOptions:
        """Read UI parameters or restored scheduled parameters."""
        params = dict(self._snapshot_params)
        if hasattr(self, "_param_scan_scope"):
            scan_scope = "project" if self._param_scan_scope.currentIndex() == 0 else "selection"
            params.update(
                {
                    "check_empty_structures": True,
                    "check_empty_events": True,
                    "structure_scope": scan_scope,
                    "event_scope": scan_scope,
                    "exclude_voice": self._param_exclude_voice.isChecked(),
                    "require_source": True,
                    "require_existing_file": not self._param_ignore_missing_source_file.isChecked(),
                    "include_work_units": not self._param_exclude_work_units.isChecked(),
                    "require_valid_action_target": not self._param_ignore_invalid_action_target.isChecked(),
                }
            )
        return ScanOptions(**params)

    def _display_results(
        self, issues: List[EmptyIssue], structure_stats: Dict, event_stats: Dict, options: ScanOptions, page
    ):
        """Display grouped scan results."""
        structure_issues = [issue for issue in issues if issue.issue_type == "empty_audio_structure"]
        event_issues = [issue for issue in issues if issue.issue_type == "empty_event"]
        output_all = self._context.output_all if self._context else False

        self.log("\n" + "=" * 50, page)
        self.log(self.t("check_empty_structures_summary_title"), page)

        if options.check_empty_structures:
            self.log(
                self.t(
                    "check_empty_structures_structure_summary",
                    structure_stats.get("structure_count", 0),
                    structure_stats.get("valid_sfx_count", 0),
                    structure_stats.get("invalid_sound_count", 0),
                    len(structure_issues),
                ),
                page,
            )
        if options.check_empty_events:
            self.log(
                self.t(
                    "check_empty_structures_event_summary",
                    event_stats.get("event_count", 0),
                    event_stats.get("valid_event_count", 0),
                    len(event_issues),
                ),
                page,
            )
            counts = event_stats.get("action_counts", {})
            if event_stats.get("coverage"):
                self.log(self.t("check_empty_structures_target_summary", counts.get("dangling", 0),
                                counts.get("unknown", 0)), page)
                diagnostics = event_stats["coverage"]
                for row in diagnostics if output_all else diagnostics[:50]:
                    label = self.t("check_empty_structures_target_" + row["status"])
                    self.log(f"  [{label}] {row['event_name']} {row['event_id']} → "
                             f"{row['target_name']} {row['target_id']} ({row['reason']})", page)

        if output_all and structure_stats:
            self.log(
                self.t(
                    "check_empty_structures_audio_stats",
                    structure_stats.get("object_count", 0),
                    structure_stats.get("sound_count", 0),
                ),
                page,
            )

        self.log("\n" + self.t("check_empty_structures_empty_structure_count", len(structure_issues)), page)
        output_all = bool(self._context and self._context.output_all)
        struct_display = len(structure_issues) if output_all else min(len(structure_issues), 50)
        for issue in structure_issues[:struct_display]:
            self.log(
                f"  [{issue.verification}] {issue.object_name} ({issue.object_type}) -"
                f" {issue.object_path} {issue.verification_detail}",
                page,
            )
        if len(structure_issues) > struct_display:
            self.log(f"  ... {self.t('and_more', len(structure_issues) - struct_display)}", page)

        self.log("\n" + self.t("check_empty_structures_empty_event_count", len(event_issues)), page)
        event_display = len(event_issues) if output_all else min(len(event_issues), 50)
        for issue in event_issues[:event_display]:
            self.log(
                f"  [{issue.verification}] {issue.object_name} - {issue.object_path} {issue.verification_detail}",
                page,
            )
        if len(event_issues) > event_display:
            self.log(f"  ... {self.t('and_more', len(event_issues) - event_display)}", page)

        if not issues and not event_stats.get("coverage"):
            self.log("\n" + self.t("check_empty_structures_no_issues"), page)
        self.log("=" * 50, page)

    def _still_empty(self, issue: EmptyIssue, options: ScanOptions) -> bool:
        """Revalidate the exact object and its children using the original scan options."""
        if (issue.verification != "planned" or issue.action_count or issue.invalid_sound_count
                or issue.valid_sfx_count or issue.object_type == "WorkUnit"):
            return False
        result = self.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"id": [issue.object_id]},
            "options": {"return": ["id", "name", "type", "path", "childrenCount", "parent"]},
        })
        rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return False
        obj = rows[0]
        count = obj.get("childrenCount")
        parent = obj.get("parent")
        if not isinstance(parent, dict) or not isinstance(parent.get("id"), str) or not parent["id"]:
            return False
        issue.parent_id = parent["id"]
        if (obj.get("id") != issue.object_id or obj.get("type") != issue.object_type
                or not issue.object_path or obj.get("path") != issue.object_path
                or type(count) is not int or count != 0 or self.is_cancelled()):
            return False
        if issue.issue_type == "empty_event":
            if obj["type"] != "Event" or count != issue.action_count:
                return False
            scanner = EmptyEventScanner(self.safe_call_waapi, self.get_selected_objects, self.is_cancelled,
                                        target_lookup=self.call_waapi)
            current, _ = scanner.scan_events([obj], require_targets=bool(issue.action_count))
            return bool(current and current[0].action_targets == issue.action_targets)
        if issue.issue_type == "empty_audio_structure":
            scanner = EmptyAudioStructureScanner(self.safe_call_waapi, lambda: [obj], self._get_property_name,
                                                 self.is_cancelled)
            current, _ = scanner.scan(replace(options, structure_scope="selection"), recheck=True)
            # Planned child structures were handled first. A remaining empty child
            # could have been added after the scan, so do not delete it recursively.
            return (len(current) == 1 and current[0].object_id == issue.object_id
                    and current[0].invalid_sound_count <= issue.invalid_sound_count)
        return False

    def _verify_deletion(self, issue: EmptyIssue) -> None:
        # 2017 can reject queries for deleted GUIDs. Require a complete parent inventory.
        def read(fields, children=False):
            query = {"from": {"id": [issue.parent_id]}, "options": {"return": fields}}
            if children:
                query["transform"] = [{"select": ["children"]}]
            reply = self.safe_call_waapi("ak.wwise.core.object.get", query)
            rows = reply.get("return") if isinstance(reply, dict) and not reply.get("error") else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise RuntimeError("Missing deletion readback.")
            return rows

        parents = read(["id", "childrenCount"])
        if len(parents) != 1 or parents[0].get("id") != issue.parent_id:
            raise RuntimeError("Unexpected parent after deletion.")
        count = parents[0].get("childrenCount")
        siblings = read(["id", "parent"], children=True)
        ids = set()
        for sibling in siblings:
            uid, parent = sibling.get("id"), sibling.get("parent")
            if (not isinstance(uid, str) or not uid or not isinstance(parent, dict)
                    or parent.get("id") != issue.parent_id):
                raise RuntimeError("Invalid child in deletion readback.")
            ids.add(uid.casefold())
        if issue.object_id.casefold() in ids:
            issue.verification = "failed"
            raise RuntimeError("Object is still present after deletion.")
        if type(count) is not int or len(ids) != count or len(siblings) != count:
            raise RuntimeError("Incomplete deletion readback.")
        issue.verification = "verified"

    def _execute_cleanup(self, issues: List[EmptyIssue], page, show_dialog: bool = True,
                         *, options: Optional[ScanOptions] = None, outcome=None):
        """Delete detected empty structures and empty Events."""
        delete_list = self._build_delete_order([item for item in issues if item.verification == "planned"])
        total = len(delete_list)
        if total == 0:
            self.log(self.t("check_empty_structures_cleanup_no_targets"), page)
            return 0, 0

        self.log("\n" + self.t("check_empty_structures_cleanup_start", total), page)
        waapi_delay = self._context.waapi_delay if self._context and self._context.waapi_delay > 0 else 0.05
        deleted = 0
        protected_ancestors = set()
        changed_events = {}

        options = options or self._read_options()
        undo_helper = self.begin_undo_group("Clean Empty Structures and Events")
        try:
            for index, issue in enumerate(delete_list):
                if self.is_cancelled():
                    self.log(self.t("task_cancelled"), page)
                    break

                self.update_progress(index + 1, total, page)
                if not issue.object_id:
                    self.log(
                        self.t("check_empty_structures_cleanup_failed", issue.object_name, "Missing object id"), page
                    )
                    continue

                try:
                    if issue.object_path in protected_ancestors or not self._still_empty(issue, options):
                        key = ("check_empty_structures_event_changed" if issue.issue_type == "empty_event"
                               else "check_empty_structures_structure_changed")
                        raise RuntimeError(self.t(key))
                    verify_current_references(self, issue, changed_events, more=index + 1 < total)
                    if self.is_cancelled():
                        break
                    issue.verification = "unverified"
                    response = self.call_waapi(
                        "ak.wwise.core.object.delete",
                        {"object": issue.object_id},
                        delay=waapi_delay,
                    )
                    if (not isinstance(response, dict) or "error" in response
                            or response.get("id", issue.object_id) != issue.object_id):
                        raise RuntimeError("Wwise did not confirm object deletion.")
                    self._verify_deletion(issue)
                    if issue.work_unit_id in changed_events:
                        del changed_events[issue.work_unit_id][issue.object_id.upper()]
                    self.log(
                        self.t(
                            "check_empty_structures_cleanup_deleted",
                            self._issue_type_label(issue.issue_type),
                            issue.object_name,
                        ),
                        page,
                    )
                    deleted += 1
                except Exception as e:
                    if issue.verification == "planned":
                        issue.verification = "failed"
                    issue.verification_detail = str(e)
                    # A failed child must not be removed indirectly through an ancestor.
                    path = issue.object_path.rpartition("\\")[0]
                    while path:
                        protected_ancestors.add(path)
                        path = path.rpartition("\\")[0]
                    self.log(self.t("check_empty_structures_cleanup_failed", issue.object_name, e), page)
        finally:
            finish_undo_group(undo_helper, "Clean Empty Structures and Events", outcome)

        self.update_progress(0, 0, page)
        failed = total - deleted
        for issue in delete_list:
            if issue.verification == "planned":
                issue.verification = "cancelled" if self.is_cancelled() else "failed"
        self.log(self.t("check_empty_structures_cleanup_complete", deleted, failed, total), page)

        if show_dialog:
            self.show_confirm_dialog(
                title=self.t("dialog_result_title", self.t("tool.check_empty_structures.name")),
                content=self.t("fix_result_msg", deleted, failed, total),
                buttons=[{"key": "ok", "text": self.t("btn_confirm"), "primary": True}],
                page=page,
            )
        return deleted, failed

    def _build_delete_order(self, issues: List[EmptyIssue]) -> List[EmptyIssue]:
        """Return unique issues ordered from deepest path to shallowest path."""
        seen_ids = set()
        unique_issues: List[EmptyIssue] = []
        for issue in issues:
            if not issue.object_id or issue.object_id in seen_ids:
                continue
            seen_ids.add(issue.object_id)
            unique_issues.append(issue)

        return sorted(
            unique_issues,
            key=lambda issue: (issue.object_path.count("\\"), issue.issue_type == "empty_event"),
            reverse=True,
        )

    def _issue_type_label(self, issue_type: str) -> str:
        """Translate issue type for logs and CSV."""
        key = {
            "empty_audio_structure": "check_empty_structures_issue_type_structure",
            "empty_event": "check_empty_structures_issue_type_event",
        }.get(issue_type, issue_type)
        return self.t(key)

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects."""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects) - 10)}", page)

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version."""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    def supports_scheduled(self) -> bool:
        """Scheduled execution is currently disabled globally."""
        # SCHEDULER_DISABLED: keep this tool out of execution queue flows.
        return False

    def get_params_snapshot(self) -> dict:
        """Return current parameter values."""
        return dict(self._read_options().__dict__)

    def apply_params_snapshot(self, params: dict) -> None:
        """Restore parameter values."""
        self._snapshot_params.update(params or {})
        if hasattr(self, "_param_scan_scope"):
            options = ScanOptions(**self._snapshot_params)
            is_project_scope = options.structure_scope == "project" and options.event_scope == "project"
            self._param_scan_scope.setCurrentIndex(0 if is_project_scope else 1)
            self._param_exclude_voice.setChecked(options.exclude_voice)
            self._param_exclude_work_units.setChecked(not options.include_work_units)
            self._param_ignore_missing_source_file.setChecked(not options.require_existing_file)
            self._param_ignore_invalid_action_target.setChecked(not options.require_valid_action_target)

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
