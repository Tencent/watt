"""
Export Lists (Events and SoundBanks)
"""
from pathlib import Path
from typing import Optional, List, Dict, Callable, Any

from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult
from .relations import build_reports
from .snapshot import live_snapshot, saved_snapshot


@register_tool(
    tool_id="export_list",
    display_name='tool.export_list.name',
    description='tool.export_list.desc',
    help_key='tool.export_list.help',
    category='find_test',
    order=301,
    icon="resources/icons/export.svg",
    icon_theme_aware=True,
)
class ExportListTool(BaseTool):
    """Export Event and SoundBank lists to CSV or XLSX."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_mutates_project = False
    # Always scans the full Events / SoundBanks trees; selection is not applied.
    _cli_supports_targets = ["project"]
    _cli_can_export = True
    _cli_can_fix = False

    def __init__(self):
        super().__init__()
        self.export_type = 'events'
        self.export_format = 'csv'

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        """Map export type/format combos onto CLI ``tool_params.format``."""
        export_type = self.export_type or "events"
        export_format = self.export_format or "csv"
        if hasattr(self, "_param_export_type"):
            export_type = "soundbanks" if self._param_export_type.currentIndex() == 1 else "events"
        elif page is not None:
            combo = getattr(page, "export_combo", None) or getattr(page, "export_list_export", None)
            if combo is not None:
                export_type = "soundbanks" if combo.currentIndex() == 1 else "events"
        if hasattr(self, "_param_export_format"):
            export_format = "xlsx" if self._param_export_format.currentIndex() == 1 else "csv"
        return {
            "target": {"mode": "project"},
            "tool_params": {
                "export_type": export_type,
                "format": export_format,
            },
            "behavior": {"apply_fix": False},
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        export_type = str(tool_params.get("export_type", "events")).strip().lower()
        export_format = str(
            tool_params.get("format") or tool_params.get("export_format") or "csv"
        ).strip().lower()
        page = context.page if context is not None and getattr(context, "interactive", False) else None
        save = not bool(context is not None and getattr(context, "interactive", False))

        self.export_type = export_type
        self.export_format = export_format

        project = tool_params.get("project_file")
        return self._export(page, save, export_type == "events", project)

    def get_cli_write_recipe(self) -> str:
        return ("Read-only export with target.mode=project. Select behavior.backend=wwu and "
                "tool_params.project_file for the saved project, including object exclusions.")

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Export list options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "Saved Wwise .wproj for a read-only WWU export.",
                },
                "export_type": {
                    "type": "string",
                    "enum": ["events", "soundbanks"],
                    "default": "events",
                    "description": "Which list to export.",
                },
                "format": {
                    "type": "string",
                    "enum": ["csv", "xlsx"],
                    "default": "csv",
                    "description": "Artifact format to write in headless mode.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or behavior.get("backend", "waapi") not in self._cli_supported_backends:
            return False, "behavior.backend must be waapi or wwu."
        if behavior.get("backend") == "wwu":
            if (behavior.get("apply_fix") or behavior.get("dry_run") is False
                    or "recover" in behavior or "plan_id" in behavior):
                return False, "WWU export is read-only."
            project = tool_params.get("project_file")
            if not isinstance(project, str) or Path(project).suffix.lower() != ".wproj" or not Path(project).is_file():
                return False, "WWU export requires tool_params.project_file pointing to an existing .wproj."
        elif "project_file" in tool_params:
            return False, "project_file requires behavior.backend=wwu."
        export_type = tool_params.get("export_type")
        if export_type is not None and export_type not in {"events", "soundbanks"}:
            return False, "tool_params.export_type must be either 'events' or 'soundbanks'."
        export_format = tool_params.get("format")
        if export_format is not None and export_format not in {"csv", "xlsx"}:
            return False, "tool_params.format must be either 'csv' or 'xlsx'."
        return True, ""

    def export_events(self, page, *, save: bool = True):
        return self._export(page, save, True, None)

    def export_soundbanks(self, page, *, save: bool = True):
        return self._export(page, save, False, None)

    def _export(self, page, save, events, project):
        self.log(self.t("tool_title_format", self.t("tool.export_list.name")), page)
        self.log(self.t("export_list_analyzing_refs" if events else "export_list_analyzing"), page)

        def progress(current, total):
            self.update_progress(current, total, page)

        try:
            if project:
                snapshot = saved_snapshot(project, events, self.is_cancelled, progress)
            else:
                snapshot = live_snapshot(self.safe_call_waapi, events, self.is_cancelled, progress)
            event_rows, bank_rows, issues = build_reports(snapshot, self.is_cancelled)
        except (OSError, RuntimeError, ValueError) as exc:
            message = self.t("task_cancelled") if self.is_cancelled() or isinstance(exc, InterruptedError) else str(exc)
            self.log(message, page)
            return ToolResult(False, message)
        finally:
            self.update_progress(0, 0, page)

        exclusions = self.t("export_list_saved_exclusions" if project else "export_list_live_exclusions")
        unreferenced = 0
        for row in event_rows:
            if self.is_cancelled():
                return ToolResult(False, self.t("task_cancelled"))
            if row["has_banks"] is None:
                row["banks"] = self.t("export_list_unresolved")
            elif not row["has_banks"]:
                if row["excluded_banks"]:
                    row["banks"] = self.t("export_list_excluded")
                else:
                    row["banks"] = self.t("export_list_unreferenced")
                    unreferenced += 1
        if events:
            rows = sorted(event_rows, key=lambda row: row["name"])
            columns = ["name", "path", "structure", "banks", "id", "work_unit",
                       "direct_banks", "indirect_banks", "via", "excluded_banks"]
            filename, row_func = "EventList", self._event_row
            summary = self.t("export_list_stats_events", len(rows), unreferenced)
        else:
            rows = sorted(bank_rows, key=lambda row: row["bank"]["name"])
            columns = ["bank_name", "bank_path", "notes", "inclusion_count", "inclusions", "id",
                       "work_unit", "direct_events", "indirect_events", "excluded_events"]
            filename, row_func = "SoundBankList", self._soundbank_row
            summary = self.t("export_list_stats_soundbanks", len(rows))

        headers = [self.t("export_list_header_" + name)
                   for name in columns + ["cross_work_units", "exclusions", "issues"]]
        unresolved = sum(row["has_banks"] is None for row in event_rows)
        if issues or unresolved:
            summary += " " + self.t("export_list_incomplete", unresolved, len(issues))
        for row in rows:
            row["exclusions"] = exclusions
        if self.is_cancelled():
            return ToolResult(False, self.t("task_cancelled"))
        if save and rows:
            self._save_export_dialog(rows, headers, row_func, filename, lambda msg: self.log(msg, page))
        self.log(summary, page)
        self.log(exclusions, page)
        for reason in issues[:10]:
            self.log(f"  ? {reason}", page)
        plan = {"backend": "wwu" if project else "waapi", "read_only": True,
                "exclusions_checked": bool(project), "issues": issues,
                "summary": {"events": len(event_rows), "soundbanks": len(bank_rows),
                            "unreferenced": unreferenced, "unresolved": unresolved,
                            "direct": sum(len(row["direct_banks"]) for row in event_rows),
                            "indirect": sum(len(row["indirect_banks"]) for row in event_rows),
                            "excluded": sum(len(row["excluded_banks"]) for row in event_rows),
                            "cross_work_units": sum(len(row["cross_work_units"]) for row in event_rows)}}
        if project:
            plan.update(project_file=str(Path(project).resolve()), index=snapshot.index)
        return ToolResult(True, summary, items=rows, headers=headers, row_func=row_func,
                          filename_base=filename, can_fix=False, plan=plan)

    def _event_row(self, row: Dict) -> List[str]:
        return [
            row["name"], row["path"], row["structure"], row["banks"], row["id"], row["work_unit"],
            ", ".join(row["direct_banks"]), ", ".join(row["indirect_banks"]), " | ".join(row["via"]),
            ", ".join(row["excluded_banks"]), " | ".join(row["cross_work_units"]), row["exclusions"],
            " | ".join(row["issues"]),
        ]

    def _soundbank_row(self, item: Dict) -> List[str]:
        bank = item["bank"]
        unit = bank.get("workunit") or ""
        return [
            bank["name"], bank.get("path", ""), bank.get("notes", ""), str(len(item["inclusions"])),
            ", ".join(item["inclusions"]), bank["id"], unit.get("id", "") if isinstance(unit, dict) else unit,
            ", ".join(item["direct_events"]), ", ".join(item["indirect_events"]),
            ", ".join(item["excluded_events"]), " | ".join(item["cross_work_units"]), item["exclusions"],
            " | ".join(item["issues"]),
        ]

    def _save_export_dialog(self, data, headers, row_func, filename_base, log_func, stats_func=None):
        parent = self._context.dialog_parent if self._context else None
        page = getattr(parent, '_current_running_page', None)

        def on_saved(filepath):
            log_func(self.t('report_saved_to', filepath))
            if stats_func:
                stats_func()

        def on_cancelled():
            log_func(self.t('save_cancelled_msg'))

        if self.export_format == 'xlsx':
            self._save_xlsx_dialog(
                data=data,
                headers=headers,
                row_func=row_func,
                filename_base=filename_base,
                on_saved=on_saved,
                on_cancelled=on_cancelled,
            )
            return

        self.show_csv_export_dialog(
            title=self.t('save_report'),
            default_filename=filename_base,
            headers=headers,
            items=data,
            row_func=row_func,
            on_saved=on_saved,
            on_cancelled=on_cancelled,
            page=page
        )

    def _save_xlsx_dialog(self, data, headers, row_func, filename_base, on_saved=None, on_cancelled=None):
        self.show_xlsx_export_dialog(
            title=self.t("save_report"),
            default_filename=filename_base or "EventList",
            headers=headers,
            items=data,
            row_func=row_func,
            on_saved=on_saved,
            on_cancelled=on_cancelled,
        )

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
