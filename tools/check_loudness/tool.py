"""
Check Loudness
"""
from typing import Optional, List, Dict, Callable, Any

from ..audio_source_scan import live_sources, saved_sources, measure_sources
from ..wwu_request import canonical_guid, validate_request
from . import report
from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult


@register_tool(
    tool_id="check_loudness",
    display_name='tool.check_loudness.name',
    description='tool.check_loudness.desc',
    help_key='tool.check_loudness.help',
    category='smart_detect',
    order=108,
    icon="resources/icons/meter.svg",
    icon_theme_aware=True
)
class CheckLoudnessTool(BaseTool):
    """Check audio loudness"""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_mutates_project = False
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = False

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        threshold = -6
        if hasattr(self, "_param_threshold"):
            threshold = self._param_threshold.value()
        elif page is not None and hasattr(page, "check_loudness_threshold"):
            threshold = page.check_loudness_threshold.value()
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "threshold": self._normalize_threshold(threshold),
                "include_descendants": True,
            },
            "behavior": {"apply_fix": bool(self.auto_fix)},
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def get_cli_usage_example(self):
        return {"target": {"mode": "selection"}, "tool_params": {"mode": "rms", "threshold": -6}}

    def get_cli_write_recipe(self):
        return ("Read-only project access. Default RMS only reports issues. Use mode=loudness for all sources, "
                "static for additive estimates, or render with one Event GUID, confirm_playback=true "
                "and --allow-playback to capture 1-30 seconds of the local Wwise process tree.")

    def require_cli_action_permissions(self, params, policy):
        if self._extract_tool_params(params).get("mode") == "render":
            policy.require_playback("This mode auditions one Event and captures the Wwise process output.")

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the check in CLI/headless mode."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        threshold = self._normalize_threshold(float(tool_params.get("threshold", -6)))
        include_descendants = bool(tool_params.get("include_descendants", True))
        target = self._target_from_params(params, tool_params)
        page = context.page if context is not None and getattr(context, "interactive", False) else None

        mode = tool_params.get("mode", "rms")
        interactive = bool(getattr(context, "interactive", False))
        if mode == "render":
            return report.capture(self, tool_params, canonical_guid(target["ids"][0]), context)

        self.log("=" * 50, page)
        self.log(self.t('tool_title_format', self.t('check_loudness_title')), page)
        self.log("=" * 50, page)
        if mode == "rms":
            self.log(self.t('check_loudness_threshold', threshold), page)

        if (params.get("behavior") or {}).get("backend") == "wwu":
            project = tool_params["project_file"]
            ids = target["ids"]
            if mode != "rms":
                return report.scan_files(self, tool_params, len(set(ids)), page, interactive, ids=ids)
            try:
                return self._run_core(saved_sources(project, ids, self.is_cancelled), len(set(ids)),
                                      threshold, page, project_file=project)
            except (ValueError, OSError) as exc:
                return ToolResult(False, str(exc))

        try:
            target_objects = self._resolve_target_objects(target)
        except ValueError as exc:
            return ToolResult(False, str(exc))
        if not target_objects:
            self.log(self.t('no_selection'), page)
            return ToolResult(
                success=True,
                message="No target objects found.",
                items=[],
                headers=[self.t('check_loudness_header_name'), 'RMS(dBFS)', 'Path', 'Status'],
                row_func=self._loudness_issue_row,
                filename_base="Loudness_Report",
                can_fix=False,
            )

        self._print_selected(target_objects, page)
        try:
            sounds = self._find_sounds(target_objects, page,
                                       include_descendants=include_descendants and target["mode"] != "project")
        except (InterruptedError, ValueError) as exc:
            return ToolResult(False, str(exc))
        if not sounds:
            self.log(self.t('check_loudness_no_sound'), page)
            return ToolResult(
                success=True,
                message="No Sound objects found in target scope.",
                items=[],
                headers=[self.t('check_loudness_header_name'), 'RMS(dBFS)', 'Path', 'Status'],
                row_func=self._loudness_issue_row,
                filename_base="Loudness_Report",
                can_fix=False,
            )

        self.log(self.t('check_loudness_found_sounds', len(sounds)), page)
        if mode != "rms":
            return report.scan_files(
                self, tool_params, len(sounds), page, interactive, groups=live_sources(self, sounds)
            )
        return self._run_core(live_sources(self, sounds), len(sounds), threshold, page=page)

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Check Loudness options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "Saved Wwise project for a read-only source scan.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["rms", "loudness", "static", "render"],
                    "default": "rms",
                    "description": "RMS issues, measured WAV, dry gain estimate, or explicit online Event capture.",
                },
                **{
                    key + "_threshold": {"type": "number", "default": default, "minimum": -999, "maximum": 0}
                    for key, default in report.DEFAULTS.items()
                },
                "platform": {"type": "string", "description": "Saved project platform name for static estimates."},
                "capture_seconds": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 30,
                    "description": "Render only. Defaults to 5 seconds.",
                },
                "confirm_playback": {
                    "type": "boolean",
                    "description": "Render only. One Event ID and --allow-playback required.",
                },
                "threshold": {
                    "type": "number",
                    "default": -6,
                    "minimum": -999,
                    "maximum": 0,
                    "description": (
                        "RMS dBFS threshold. Must be non-positive, for example -6. Sounds with RMS greater than this"
                        " value are reported."
                    ),
                },
                "include_descendants": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include descendant Sound objects of the resolved targets.",
                },
                "scope": {
                    "type": "string",
                    "enum": ["selection", "project"],
                    "default": "selection",
                    "description": "Legacy shortcut used only when target is omitted.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", self._extract_tool_params(params))
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        mode = tool_params.get("mode", "rms")
        if mode not in ("rms", "loudness", "static", "render"):
            return False, "Unknown loudness mode."
        if "platform" in tool_params and (
                mode != "static" or "project_file" not in tool_params or not isinstance(tool_params["platform"], str)
                or not tool_params["platform"].strip()):
            return False, "platform requires a WWU static estimate and a non-empty platform name."
        for key in report.DEFAULTS:
            field = key + "_threshold"
            if field in tool_params:
                value = tool_params[field]
                if type(value) not in (int, float) or not -999 <= value <= 0:
                    return False, f"{field} must be a number between -999 and 0."
        if mode == "render":
            target = params.get("target")
            behavior = params.get("behavior", {})
            if (not isinstance(behavior, dict) or behavior.get("backend", "waapi") != "waapi"
                    or behavior.get("apply_fix") or tool_params.get("confirm_playback") is not True
                    or not isinstance(target, dict) or target.get("mode") != "ids"
                    or not isinstance(target.get("ids"), list) or len(target["ids"]) != 1):
                return False, "Online render needs confirm_playback=true and one explicit Event GUID."
            try:
                canonical_guid(target["ids"][0])
            except (ValueError, TypeError, AttributeError):
                return False, "Invalid Event GUID."
            duration = tool_params.get("capture_seconds", 5)
            if type(duration) not in (int, float) or not 1 <= duration <= 30:
                return False, "capture_seconds must be between 1 and 30."
        elif {"capture_seconds", "confirm_playback"} & tool_params.keys():
            return False, "Playback options are exclusive to render mode."
        threshold = tool_params.get("threshold")
        if "threshold" in tool_params:
            if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
                return False, "tool_params.threshold must be a number."
            if not -999 <= threshold <= 0:
                return False, "tool_params.threshold must be between -999 and 0 dBFS."
        if "include_descendants" in tool_params and not isinstance(tool_params["include_descendants"], bool):
            return False, "tool_params.include_descendants must be a boolean."
        scope = tool_params.get("scope")
        if scope is not None and scope not in ("selection", "project"):
            return False, "tool_params.scope must be either 'selection' or 'project'."
        return validate_request(params, can_write=False)

    def _normalize_threshold(self, threshold: float) -> float:
        """Normalize legacy positive threshold values to non-positive dBFS."""
        threshold = float(threshold)
        if threshold > 0:
            return -threshold
        return threshold

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {}
        mode = str(target.get("mode") or "")
        if mode in {"ids", "paths", "waql", "project"}:
            return target
        if tool_params.get("scope") == "project":
            return {"mode": "project"}
        if target:
            target.setdefault("mode", "selection")
            return target
        scope = tool_params.get("scope", "selection")
        return {"mode": "project"} if scope == "project" else {"mode": "selection"}

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        from watt.tools.live_targets import resolve_live_targets
        return resolve_live_targets(self, target)

    def _run_core(self, groups, total, threshold, page=None, *, project_file=None) -> ToolResult:
        """Measure each source using the same RMS rule for WAAPI and saved Work Units."""
        from ...core.audio_utils import get_wav_rms

        scan = measure_sources(
            self,
            groups,
            total,
            page,
            lambda path: get_wav_rms(path, is_cancelled=self.is_cancelled),
            "rms",
            lambda rms: rms <= threshold,
        )
        issues = scan.mismatched + scan.skipped
        if scan.cancelled:
            message = "Operation cancelled."
        else:
            self._display_results(scan.matched, scan.mismatched, scan.skipped, threshold, page)
            message = f"Found {len(issues)} loudness issue(s)." if issues else "No loudness issues found."

        return ToolResult(
            success=not scan.cancelled,
            message=message,
            items=issues,
            headers=[self.t('check_loudness_header_name'), 'RMS(dBFS)', 'Path', 'Status'],
            row_func=self._loudness_issue_row,
            filename_base="Loudness_Report",
            can_fix=False,
            plan=scan.plan(project_file, threshold=threshold),
        )

    def _loudness_issue_row(self, item: Dict) -> List[str]:
        return [
            item['obj']['name'],
            f"{item['rms']:.1f}" if 'rms' in item else '-',
            item.get('filepath') or item['obj'].get('path', ''),
            'Above Threshold' if 'rms' in item else item.get('reason') or 'No Source',
        ]

    def _find_sounds(self, selected: List[Dict], page, include_descendants=True) -> List[Dict]:
        from watt.tools.live_targets import sounds
        return sounds(self, selected, include_descendants, page)

    def _display_results(self, below_threshold: List[Dict], above_threshold: List[Dict],
                        no_source_list: List[Dict], threshold: float, page):
        """Display check results"""
        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_loudness_below', threshold, len(below_threshold)), page)
        for item in below_threshold:
            self.log(f"  ✓ {item['obj']['name']} ({item['rms']:.1f} dBFS)", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_loudness_above', threshold, len(above_threshold)), page)
        for item in above_threshold:
            self.log(f"  ✗ {item['obj']['name']} ({item['rms']:.1f} dBFS)", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_loudness_no_source', len(no_source_list)), page)
        for item in no_source_list:
            self.log(f"  ? {item['obj']['name']} ({item.get('filepath') or '-'}, {item.get('reason')})", page)

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects"""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects)-10)}", page)

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version"""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
