"""
Batch Update Object Notes
"""
from collections import Counter
import hashlib
import json
import re
from typing import Optional, List, Dict, Any, Callable

from ..registry import register_tool
from ..base_tool import BaseTool
from ..live_properties import check_scope, write_once
from ..utils import ToolResult, finish_undo_group, report_undo_failure


_BATCH = 200
_FIELDS = ["id", "name", "type", "path"]


def _key(guid):
    return guid.strip().strip("{}").casefold() if isinstance(guid, str) else ""


def _batches(rows):
    for start in range(0, len(rows), _BATCH):
        yield rows[start:start + _BATCH]


@register_tool(
    tool_id="add_note",
    display_name='tool.add_note.name',
    description='tool.add_note.desc',
    help_key='tool.add_note.help',
    category='smart_batch',
    order=201,
    icon="resources/icons/note.svg",
    icon_theme_aware=True,
)
class AddNoteTool(BaseTool):
    """Batch update object notes"""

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

    def __init__(self):
        super().__init__()
        self.objects_to_update = []
        self._content = ""
        self._position_text = ""
        self._scope_text = ""
        self._page = None

    def reset(self):
        """Reset per-run state to prevent cross-execution leakage.

        Called automatically by ToolManager / TaskCoordinator before each run.
        Clears all mutable results from the previous execution.
        """
        super().reset()
        self.objects_to_update = []
        self._content = ""
        self._position_text = ""
        self._scope_text = ""
        self._page = None

    def get_params_snapshot(self) -> dict:
        """Return the current parameter values as a serializable dict.

        Supports the Scheduled Task Runner (PlanRunner) by capturing the
        UI widget state so it can be restored before a scheduled execution.

        Returns:
            dict with keys 'content', 'is_prefix' and 'include_descendants'
        """
        content = ""
        is_prefix = True
        include_descendants = False
        if hasattr(self, '_param_content') and self._param_content is not None:
            content = self._param_content.text()
        if hasattr(self, '_param_position') and self._param_position is not None:
            is_prefix = self._param_position.currentIndex() == 0
        if hasattr(self, '_param_scope') and self._param_scope is not None:
            include_descendants = self._param_scope.currentIndex() == 1
        return {
            "content": content,
            "is_prefix": is_prefix,
            "include_descendants": include_descendants,
        }

    def apply_params_snapshot(self, params: dict) -> None:
        """Restore parameters from a snapshot dict.

        Called by PlanRunner before executing a scheduled step.
        Updates the UI widgets so that execute() reads the correct values.

        Args:
            params: dict with 'content' (str), 'is_prefix' (bool),
                and 'include_descendants' (bool)
        """
        if hasattr(self, '_param_content') and self._param_content is not None:
            self._param_content.setText(params.get("content", ""))
        if hasattr(self, '_param_position') and self._param_position is not None:
            self._param_position.setCurrentIndex(0 if params.get("is_prefix", True) else 1)
        if hasattr(self, '_param_scope') and self._param_scope is not None:
            self._param_scope.setCurrentIndex(1 if params.get("include_descendants", False) else 0)

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        snapshot = self.get_params_snapshot()
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "content": snapshot.get("content", ""),
                "is_prefix": bool(snapshot.get("is_prefix", True)),
                "include_descendants": bool(snapshot.get("include_descendants", False)),
            },
            "behavior": {"apply_fix": bool(self.auto_fix)},
        }

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["behavior"]["properties"]["plan_id"] = {
            "type": "string", "pattern": "^[0-9a-f]{64}$",
            "description": "Preview fingerprint. Required for WWU --apply, optional online.",
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Batch note update options. "
                "Several objects: one tools run with target.ids or target.paths. "
                "Do not start one WATT process per object."
            ),
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "WWU only. Saved .wproj from a verified Wwise build for explicit Sound GUIDs.",
                },
                "content": {
                    "type": "string",
                    "description": "Non-empty text to add to object Notes. Whitespace is preserved.",
                },
                "is_prefix": {
                    "type": "boolean",
                    "default": True,
                    "description": "Add content at the beginning of Notes when true; otherwise append at the end.",
                },
                "include_descendants": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include descendants of target objects.",
                },
            },
            "anyOf": [{"required": ["content"]}, {"required": ["project_file"]}],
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
                "content": "type=WPN; ",
                "is_prefix": True,
                "include_descendants": False,
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "Default is dry-run. Add --apply to write Notes. Pass the preview's plan.plan_id as "
            "behavior.plan_id to require the same targets and Notes. "
            "WWU requires explicit Sound GUIDs, project_file and no descendants. Close the project "
            "before WWU --apply and supply behavior.plan_id with write and filesystem permissions. "
            "Multiple objects: one `tools run add_note` with target.ids or target.paths. "
            "Do not spawn one WATT process per object."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or not isinstance(params.get("tool_params", {}), dict):
            return False, "tool_params and behavior must be JSON objects."
        tool_params = self._extract_tool_params(params)
        if behavior.get("backend") == "wwu":
            from ..wwu_request import validate_request

            valid, error = validate_request(params, can_write=True)
            if not valid or behavior.get("recover"):
                return valid, error
            if tool_params.get("include_descendants"):
                return False, "WWU Notes require explicit Sound IDs without descendants."
        elif behavior.get("backend", "waapi") != "waapi" or "project_file" in tool_params or "recover" in behavior:
            return False, "Use behavior.backend=wwu for a saved project or recovery."
        content = tool_params.get("content", "")
        if not isinstance(content, str) or not content.strip():
            return False, "tool_params.content is required and must be a non-empty string."
        if "is_prefix" in tool_params and not isinstance(tool_params["is_prefix"], bool):
            return False, "tool_params.is_prefix must be a boolean."
        if "include_descendants" in tool_params and not isinstance(tool_params["include_descendants"], bool):
            return False, "tool_params.include_descendants must be a boolean."
        if "apply_fix" in behavior and not isinstance(behavior["apply_fix"], bool):
            return False, "behavior.apply_fix must be a boolean."
        if "plan_id" in behavior and (
                not isinstance(behavior["plan_id"], str) or not re.fullmatch("[0-9a-f]{64}", behavior["plan_id"])):
            return False, "behavior.plan_id must be a preview SHA-256."
        return True, ""

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Use the same note preview and verified writes in the GUI and CLI."""
        self.objects_to_update = []
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        content = tool_params.get("content", "")
        is_prefix = bool(tool_params.get("is_prefix", True))
        include_descendants = bool(tool_params.get("include_descendants", False))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))
        if behavior.get("backend") == "wwu":
            from ..wwu_sound_properties import run
            from .offline import patch_notes, snapshot

            return run(self, "add_note", params, context, {"content": content, "is_prefix": is_prefix},
                       read_snapshot=snapshot, patch=patch_notes)

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('add_note_title')), None)
        self.log("=" * 50, None)

        if not isinstance(content, str) or not content.strip():
            message = self.t('error_input_required', self.t('add_note_input_content'))
            self.log(message, None)
            return self._result(message, [], can_fix=False, success=False)

        valid, error = self.validate_params(params)
        if not valid or self.is_cancelled():
            return self._result(error or self.t("task_cancelled"), [], can_fix=False, success=False)

        if apply_fix and getattr(context, "permission_policy", None):
            context.permission_policy.require_write("This tool updates Wwise object Notes.")

        target = params.get("target") if isinstance(params.get("target"), dict) else {"mode": "selection"}
        try:
            roots = self._resolve_target_objects(target, context)
            if target.get("mode") == "paths":
                roots = check_scope(target, roots)
            target_objects = self._dedupe_objects(roots)
            if include_descendants and target.get("mode") != "project":
                target_objects = self._collect_target_objects(target_objects, page=None)
        except (ValueError, RuntimeError) as exc:
            return self._result(str(exc), [], can_fix=False, success=False)

        if self.is_cancelled() or not target_objects:
            key = "task_cancelled" if self.is_cancelled() else "no_selection"
            return self._result(self.t(key), [], can_fix=False, success=False)
        self._print_selected(target_objects, None)

        result = self._run_core(
            target_objects,
            content=content,
            is_prefix=is_prefix,
            include_descendants=include_descendants,
            apply_fix=apply_fix,
            approved=behavior.get("plan_id"),
            page=None,
        )
        if getattr(context, "interactive", False) and result.can_fix:
            # The GUI repeats these parameters after confirmation, potentially with a new selection.
            params.setdefault("behavior", {})["plan_id"] = result.plan["plan_id"]
        return result

    def _run_core(
        self,
        target_objects: List[Dict],
        *,
        content: str,
        is_prefix: bool,
        include_descendants: bool,
        apply_fix: bool,
        page,
        approved=None,
    ) -> ToolResult:
        position_text = self.t('add_note_add_prefix') if is_prefix else self.t('add_note_add_suffix')
        scope_text = (
            self.t('add_note_scope_selected_descendants')
            if include_descendants
            else self.t('add_note_scope_selected')
        )
        self.log(self.t('add_note_adding', scope_text, position_text, content), page)
        self.log(f"\n{self.t('found_count', len(target_objects), self.t('add_note_target_objects'))}", page)

        coverage = self._scan_objects(target_objects, content, is_prefix, page)
        self._content = content
        self._position_text = position_text
        self._scope_text = scope_text
        items = [row for row in coverage if row["status"] != "skipped"]
        planned = [row for row in items if row["status"] == "planned"]
        complete = len(planned) == len(items) and not self.is_cancelled()
        plan = {"backend": "waapi", "coverage": coverage}
        self.verify_live_plan(plan)
        stale = False
        if complete:
            binding = sorted((_key(r["id"]), r["current_note"], r["new_note"]) for r in coverage)
            project = getattr(self._context, "project_file_path", "") or ""
            preview = json.dumps([str(project), binding], ensure_ascii=False).encode("utf-8")
            plan["plan_id"] = hashlib.sha256(preview).hexdigest()
            stale = apply_fix and approved is not None and plan["plan_id"] != approved
            if stale:
                items = coverage
                for row in items:
                    row.update(status="conflict", reason="preview_changed", updated=False)
            else:
                self.objects_to_update = planned
                if apply_fix and planned:
                    self._apply_updates(planned, page, outcome=plan)
        else:
            for row in planned:
                row.update(status="blocked", reason="incomplete_preview")

        if apply_fix:
            for row in items:
                row.setdefault("updated", False)
        counts = Counter(row["status"] for row in coverage)
        statuses = ("planned", "skipped", "updated", "conflict", "failed", "cancelled", "blocked", "unverified")
        plan["summary"] = {"targets": len(coverage), **{key: counts[key] for key in statuses}}
        stopped = counts["cancelled"] + counts["blocked"] + counts["unverified"]
        success = not (self.is_cancelled() or counts["failed"] or counts["conflict"] or stopped)
        message = self.t("add_note_summary", len(coverage), counts["planned"], counts["updated"],
                         counts["skipped"], counts["conflict"], counts["failed"], stopped)
        if self.is_cancelled():
            message = self.t("task_cancelled") + " " + message
        elif stale:
            message = self.t("add_note_preview_changed") + " " + message
        self.log(message, page)
        result = self._result(message, items, can_fix=bool(success and planned and not apply_fix), success=success)
        result.plan = plan
        return report_undo_failure(result, plan)

    def _apply_updates(self, updates: List[Dict], page, *, outcome=None) -> None:
        """Reject the entire set before mutation on ambiguity. Count only verified writes."""
        for row in updates:
            row["updated"] = False
        live, errors = self._read_notes(updates)
        for row in updates:
            key = _key(row["id"])
            if key in errors:
                row.update(status="failed", reason="precheck_" + errors[key])
            elif key in live and live[key]["notes"] != row["current_note"]:
                row.update(status="conflict", reason="notes_changed", actual_note=live[key]["notes"])
        if self.is_cancelled() or any(r["status"] != "planned" for r in updates):
            for row in updates:
                if row["status"] == "planned":
                    row.update(status="cancelled" if self.is_cancelled() else "blocked", reason="precheck_stopped")
            return

        undo = self.begin_undo_group("Add Object Notes")
        try:
            for i, row in enumerate(updates, 1):
                if self.is_cancelled():
                    break
                self.update_progress(i, len(updates), page)
                write_once(self, "ak.wwise.core.object.setNotes",
                           {"object": row["id"], "value": row["new_note"]}, row)
                row.update(status="unverified", reason="readback_pending")
        finally:
            finish_undo_group(undo, "Add Object Notes", outcome)
            self.update_progress(0, 0, page)

        attempted = [r for r in updates if r["status"] == "unverified"]
        live, errors = self._read_notes(attempted)
        for row in updates:
            key = _key(row["id"])
            if row["status"] == "planned":
                row.update(status="cancelled", reason="not_written")
            elif key in errors:
                row.update(status="unverified", reason="readback_" + errors[key])
            elif key in live:
                row["actual_note"] = live[key]["notes"]
                if row["actual_note"] == row["new_note"]:
                    row.update(status="updated", reason="", updated=True)
                else:
                    row.update(status="failed", reason="readback_mismatch")
            elif row["status"] == "unverified":
                row["reason"] = "cancelled_before_readback"

    def _result(self, message: str, items: List[Dict], *, can_fix: bool, success: bool = True) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=[
                self.t('add_note_header_name'),
                self.t('add_note_header_type'),
                self.t('add_note_header_path'),
                self.t('add_note_header_current_note'),
                self.t('add_note_header_new_note'),
                "GUID", self.t("add_note_header_status"), self.t("add_note_header_reason"),
                self.t("add_note_header_actual_note"),
            ],
            row_func=self._row,
            filename_base="ObjectNotes_Report",
            can_fix=can_fix,
        )

    def _row(self, obj: Dict) -> List[str]:
        return [
            obj['name'],
            obj.get('type', ''),
            obj['path'],
            obj["current_note"] or "", obj["new_note"] or "",
            obj["id"], obj["status"], obj["reason"], obj.get("actual_note", ""),
        ]

    def _dedupe_objects(self, objects: List[Dict]) -> List[Dict]:
        unique = {}
        for obj in objects:
            key = _key(obj.get("id")) if isinstance(obj, dict) else ""
            if not key:
                raise ValueError(self.t("add_note_incomplete_targets"))
            unique.setdefault(key, obj)
        return list(unique.values())

    def _resolve_target_objects(self, target: Dict[str, Any], context=None) -> List[Dict]:
        # An explicit GUID batch can fetch metadata and Notes in a single request.
        if target.get("mode") == "ids":
            ids = target.get("ids")
            if not isinstance(ids, list) or not ids:
                raise ValueError(self.t("add_note_incomplete_targets"))
            return [{"id": guid} for guid in ids]
        resolver = None
        if context is not None:
            tool_context = getattr(context, "tool_context", None)
            resolver = getattr(tool_context, "target_resolver", None) if tool_context else None
        if resolver is None and self._context:
            resolver = self._context.target_resolver
        if resolver:
            return resolver.resolve(target) or []

        mode = str(target.get("mode") or "selection")
        if mode == "selection":
            return self.get_selected_objects()
        if mode == "paths":
            paths = target.get("paths") or []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"path": paths}, "options": {"return": ["id", "name", "type", "path"]}},
            )
            return result.get("return", []) if isinstance(result, dict) and "error" not in result else []
        if mode == "waql":
            query = str(target.get("query") or target.get("waql") or "").strip()
            if not query:
                return []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"waql": query, "options": {"return": ["id", "name", "type", "path"]}},
            )
            return result.get("return", []) if result else []
        if mode == "project":
            root = target.get("root") or "\\Actor-Mixer Hierarchy"
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"path": [root]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": ["id", "name", "type", "path"]},
                },
            )
            return result.get("return", []) if result else []
        return []

    def _collect_target_objects(self, selected: List[Dict], page) -> List[Dict]:
        targets = list(selected)
        self.log(self.t("add_note_descendant_search", len(selected)), page)
        for batch in _batches(selected):
            if self.is_cancelled():
                break
            response = self.safe_call_waapi("ak.wwise.core.object.get", {
                "from": {"id": [row["id"] for row in batch]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": _FIELDS},
            })
            rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
            if not isinstance(rows, list):
                raise ValueError(self.t("add_note_incomplete_targets"))
            targets.extend(rows)
        return self._dedupe_objects(targets)

    def _read_notes(self, objects, page=None):
        """Wwise 2017 object.get returns unordered rows. Missing notes are not empty Notes."""
        live, errors = {}, {}
        for batch in _batches(objects):
            if self.is_cancelled():
                break
            self.update_progress(len(live) + len(errors), len(objects), page)
            ids = [obj["id"] for obj in batch]
            expected = {_key(guid) for guid in ids}
            try:
                response = self.safe_call_waapi("ak.wwise.core.object.get", {
                    "from": {"id": ids}, "options": {"return": [*_FIELDS, "notes"]},
                })
            except (RuntimeError, OSError):
                if self.is_cancelled():
                    break
                response = None
            rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
            if not isinstance(rows, list):
                errors.update(dict.fromkeys(expected, "query_failed"))
                continue
            found = {}
            for row in rows:
                key = _key(row.get("id")) if isinstance(row, dict) else ""
                if key not in expected or key in found:
                    errors.update(dict.fromkeys(expected, "unexpected_or_duplicate_id"))
                    break
                found[key] = row
            else:
                for key in expected:
                    if key not in found:
                        errors[key] = "missing_id"
                    elif not isinstance(found[key].get("notes"), str):
                        errors[key] = "missing_notes"
                    else:
                        live[key] = found[key]
        self.update_progress(0, 0, page)
        return live, errors

    def _scan_objects(self, objects: List[Dict], content: str, is_prefix: bool, page) -> List[Dict]:
        live, errors = self._read_notes(objects, page)
        coverage = []
        for obj in objects:
            key = _key(obj["id"])
            data = live.get(key, {})
            row = {field: data.get(field, obj.get(field, "")) for field in _FIELDS}
            row.update(current_note=None, new_note=None, reason="")
            if key in errors:
                row.update(status="failed", reason=errors[key])
            elif self.is_cancelled() or not data:
                row.update(status="cancelled", reason="scan_cancelled")
            else:
                note = data["notes"]
                if content in note:
                    row.update(status="skipped", current_note=note, new_note=note, reason="already_present")
                else:
                    row.update(status="planned", current_note=note,
                               new_note=content + note if is_prefix else note + content)
            coverage.append(row)
        return coverage

    def _show_confirm_dialog(self, page):
        """Show confirm dialog using BaseTool's generic dialog mechanism"""
        # Store page for later use
        self._page = page

        # Build dialog title and content
        title = self.t('dialog_result_title', self.t('tool.add_note.name'))
        content = self.t(
            'add_note_export_msg',
            len(self.objects_to_update),
            self._scope_text,
            self._position_text,
            self._content,
        )

        # Use BaseTool's generic fix_or_export dialog with custom button text for this tool
        # This tool uses "Execute" instead of "Fix" button
        self.show_fix_or_export_dialog(
            title=title,
            content=content,
            items=self.objects_to_update,
            item_formatter=lambda obj: f"{obj['name']} ({obj.get('type', '')})",
            max_display=10,
            on_fix=lambda: self.execute_update(page),
            on_export=lambda: self.export_report(page),
            page=page,
            fix_button_text=self.t('btn_execute')  # Use "Execute" instead of "Fix"
        )

    def export_report(self, page) -> None:
        """Export detailed report using BaseTool's generic CSV export"""
        report = self._result("", self.objects_to_update, can_fix=False)
        self.show_csv_export_dialog(
            title=self.t('save_report'),
            default_filename=report.filename_base,
            headers=report.headers,
            items=report.items,
            row_func=report.row_func,
            on_saved=lambda path: self.log(self.t('report_saved_to', path), page),
            on_cancelled=lambda: self.log(self.t('save_cancelled_msg'), page),
            page=page
        )

    def execute_update(self, page) -> None:
        """Execute the actual update operation"""
        self._apply_updates(self.objects_to_update, page)

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects"""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects)-10)}", page)

    def _log_verbose(self, message: str, page):
        """Log verbose message (currently just normal log)"""
        self.log(message, page)

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        """Get callback for handling result"""
        return None  # Dialog is shown in execute method
