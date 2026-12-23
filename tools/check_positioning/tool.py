"""
Check Positioning Settings
"""
from xml.etree import ElementTree as ET
from typing import Optional, List, Dict, Callable, Any, Tuple

from watt.core.waapi_compat import resolve_property

from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult
from .. import live_properties as live, wwu_sound_properties
from ..wwu_profiles import project_schema
from ..wwu_request import validate_request


@register_tool(
    tool_id="check_positioning",
    display_name='tool.check_positioning.name',
    description='tool.check_positioning.desc',
    help_key='tool.check_positioning.help',
    category='smart_detect',
    order=101,
    icon="resources/icons/axes3d.svg",
    icon_theme_aware=True,
)
class CheckPositioningTool(BaseTool):
    """Check and fix 3D positioning settings"""

    _auto_fix_text_key = 'auto_fix_modify_config_by_standard'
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

    _MATCH_MODES = ("prefix", "suffix", "contains")
    # None accepts either 3D enum, choosing the target per object.
    _EXPECTED_VALUES = wwu_sound_properties.POSITION_TARGETS

    def __init__(self):
        super().__init__()
        self.needs_fix = []
        self.correct_list = []
    def reset(self):
        """Reset per-run state to avoid data leaking across executions."""
        super().reset()
        self.needs_fix = []
        self.correct_list = []

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        params = super().build_params_from_gui(page)
        match = ""
        if hasattr(self, "_param_content_edit") and self._param_content_edit is not None:
            match = self._param_content_edit.text().strip()
        match_idx = 1
        if hasattr(self, "_param_match_combo") and self._param_match_combo is not None:
            match_idx = int(self._param_match_combo.currentIndex())
        match_mode = self._MATCH_MODES[match_idx] if 0 <= match_idx < len(self._MATCH_MODES) else "suffix"
        check_override = True
        if hasattr(self, "_param_override_check") and self._param_override_check is not None:
            check_override = bool(self._param_override_check.isChecked())
        params["tool_params"] = {
            "match": match,
            "match_mode": match_mode,
            "expected": self._expected_from_gui(),
            "check_override": check_override,
        }
        return params

    def _expected_from_gui(self) -> str:
        """Keep the distinct 2018+ rules when WebUI supplies localized labels."""
        if not hasattr(self, "_param_pos_combo") or self._param_pos_combo is None:
            return "2D"
        pos_text = (self._param_pos_combo.currentText() or "").strip()
        for expected in self._EXPECTED_VALUES:
            if pos_text.upper() == expected or pos_text == self.t("check_positioning_pos_" + expected.lower()):
                return expected
        return pos_text  # Unknown choices must fail validation, never silently change the rule.

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the check in CLI/headless mode. Does not read GUI combo widgets."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        match = str(tool_params.get("match", "")).strip()
        match_mode = str(tool_params.get("match_mode", "suffix"))
        expected = str(tool_params.get("expected", "2D"))
        check_override = bool(tool_params.get("check_override", True))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        if behavior.get("backend") == "wwu":
            options = {"match": match, "match_mode": match_mode, "expected": expected, "check_override": check_override}
            return wwu_sound_properties.run(self, "check_positioning", params, context, options)
        expected_pos_type, is_modern_positioning = self._expected_pos_type(expected)
        if not is_modern_positioning and expected not in ("2D", "3D"):
            return ToolResult(False, f"tool_params.expected={expected} requires Wwise 2018 or later.")
        apply_fix = bool(behavior.get("apply_fix", False))

        if apply_fix and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool updates OverridePositioning and positioning type properties."
            )

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('check_positioning_title')), None)
        self.log("=" * 50, None)

        if not match:
            message = self.t('error_input_required', self.t('check_positioning_input_match'))
            self.log(message, None)
            return self._positioning_result(message, [], can_fix=False, success=False)

        match_type_text = {
            "prefix": self.t('check_positioning_match_prefix'),
            "suffix": self.t('check_positioning_match_suffix'),
            "contains": self.t('check_positioning_match_contains'),
        }.get(match_mode, match_mode)

        self.log(self.t('check_positioning_search_condition', match_type_text, match, expected), None)

        target = self._target_from_params(params, tool_params)
        try:
            selected = self._resolve_target_objects(target)
            live.check_scope(target, selected)
            self._print_selected(selected, None)
            all_matched = self._match_objects(selected, match_mode, match, None,
                                              expanded=target.get("mode") == "project")
        except (live.PropertyReadError, RuntimeError) as exc:
            return self._positioning_result(str(exc), [], can_fix=False, success=False)
        if self.is_cancelled():
            return self._positioning_result("Operation cancelled.", [], can_fix=False, success=False)
        if not selected:
            self.log(self.t('no_selection'), None)
            return self._positioning_result("No target objects found.", [], can_fix=False)

        if not all_matched:
            self.log(f"\n{self.t('no_match_found')}", None)
            return self._positioning_result("No matching objects found.", [], can_fix=False)

        self.log(f"\n{self.t('match_count', len(all_matched))}", None)
        return self._run_core(
            all_matched,
            expected_pos_type=expected_pos_type,
            is_modern_positioning=is_modern_positioning,
            check_override=check_override,
            expected_label=expected,
            apply_fix=apply_fix,
            page=None,
        )

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Check Positioning options. "
                "match is required for scans and fixes. Recovery takes only project_file. "
                "Several folders/objects: one tools run with target.ids or target.paths."
            ),
            "properties": {
                "project_file": {"type": "string", "description": "Verified saved .wproj for explicit WWU Sound IDs."},
                "match": {
                    "type": "string",
                    "description": "Required non-empty name pattern, for example _Local or _3D.",
                },
                "match_mode": {
                    "type": "string",
                    "enum": list(self._MATCH_MODES),
                    "default": "suffix",
                    "description": "How to apply tool_params.match against object names.",
                },
                "expected": {
                    "type": "string",
                    "enum": list(self._EXPECTED_VALUES),
                    "default": "2D",
                    "description": (
                        "Wwise 2017 supports 2D or 3D. On Wwise 2018+, 3D and 3D_POSITION mean Position (1), "
                        "3D_ORIENTATION means Position + Orientation (2), and 3D_ANY accepts either 1 or 2, "
                        "preserving orientation and upgrading 2D to Position."
                    ),
                },
                "check_override": {
                    "type": "boolean",
                    "default": True,
                    "description": "Require OverridePositioning to be enabled.",
                },
            },
            "additionalProperties": False,
        }
        schema["if"] = {"required": ["behavior"], "properties": {
            "behavior": {"required": ["recover"], "properties": {"recover": {"const": True}}}
        }}
        schema["else"] = {"required": ["tool_params"], "properties": {"tool_params": {"required": ["match"]}}}
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "match": "_Local",
                "match_mode": "suffix",
                "expected": "2D",
                "check_override": True,
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "tool_params.match is required for scans and fixes (for example _Local). "
            "Submit multiple folders as one online target list (not N processes). " + super().get_cli_write_recipe()
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        valid, error = validate_request(params, can_write=True)
        if not valid:
            return False, error
        behavior = params.get("behavior", {})
        if behavior.get("recover"):
            return True, ""
        if "selected_ids" in behavior:
            return False, "behavior.selected_ids is unsupported for positioning. Use target.ids."
        if not isinstance(behavior.get("apply_fix", False), bool):
            return False, "behavior.apply_fix must be a boolean."
        match = tool_params.get("match")
        if not isinstance(match, str) or not match.strip():
            return False, "tool_params.match is required and must be a non-empty string."
        match_mode = tool_params.get("match_mode", "suffix")
        if match_mode not in self._MATCH_MODES:
            return False, "tool_params.match_mode must be one of: prefix, suffix, contains."
        expected = tool_params.get("expected", "2D")
        if not isinstance(expected, str) or expected not in self._EXPECTED_VALUES:
            return False, "tool_params.expected must be one of " + ", ".join(self._EXPECTED_VALUES) + "."
        if behavior.get("backend") == "wwu" and expected not in ("2D", "3D"):
            try:
                schema = project_schema(ET.parse(tool_params["project_file"]).getroot())
            except (OSError, ValueError, ET.ParseError) as exc:
                return False, f"Cannot verify WWU tool_params.expected for this project: {exc}"
            if schema == "80":
                return False, "WWU tool_params.expected requires Wwise 2018 or later."
        if "check_override" in tool_params and not isinstance(tool_params["check_override"], bool):
            return False, "tool_params.check_override must be a boolean."
        return True, ""

    def _run_core(
        self,
        matched_objects: List[Dict],
        *,
        expected_pos_type: Optional[int],
        is_modern_positioning: bool,
        check_override: bool,
        expected_label: str,
        apply_fix: bool = False,
        page=None,
    ) -> ToolResult:
        """Check positioning on already-matched objects and optionally setProperty."""
        self.needs_fix = []
        self.correct_list = []
        try:
            self._check_positioning(
                matched_objects, expected_pos_type, is_modern_positioning, check_override, page
            )
        except live.PropertyReadError as exc:
            return self._positioning_result(str(exc), [], can_fix=False, success=False)
        if self.is_cancelled():
            return self._positioning_result(
                "Operation cancelled.", self.needs_fix, can_fix=False, success=False
            )

        self._log_positioning_results(page)
        self.update_progress(0, 0, page)

        self.verify_live_plan([matched_objects, self.needs_fix, self.correct_list, expected_pos_type,
                               is_modern_positioning, check_override])
        if not self.needs_fix:
            message = self.t('all_correct', len(self.correct_list))
            self.log(f"\n{message}", page)
            return self._positioning_result(message, [], can_fix=False)

        if not apply_fix:
            message = (
                f"Dry run: {len(self.needs_fix)} object(s) need positioning fixes "
                f"(expected {expected_label})."
            )
            return self._positioning_result(message, self.needs_fix, can_fix=True)

        fixed, failed = self._apply_positioning_fix(self.needs_fix, expected_pos_type, page)
        message = self.t('fix_complete', fixed, len(self.needs_fix))
        message, complete = live.apply_summary(self, message, self.needs_fix, fixed, failed)
        return self._positioning_result(message, self.needs_fix, can_fix=False, success=complete)

    def _expected_pos_type(self, expected: str) -> Tuple[Optional[int], bool]:
        return self._EXPECTED_VALUES[expected], self._is_modern_positioning()

    def _is_modern_positioning(self) -> bool:
        return self._context is not None and resolve_property(
            self._context.wwise_version, "PositioningType", positioning_mode="modern"
        ) == "3DSpatialization"

    def _match_objects(self, selected: List[Dict], match_type: str, match_content: str, page,
                       *, expanded=False) -> List[Dict]:
        """Match objects by name pattern"""
        def matches_name(name: str) -> bool:
            return wwu_sound_properties.name_matches(name, match_type, match_content)

        all_matched = []
        total_selected = max(1, len(selected))
        for idx, obj in enumerate(selected):
            if self.is_cancelled():
                self.log(self.t('task_cancelled'), page)
                return []

            self.update_progress(idx + 1, total_selected, page)

            if not isinstance(obj.get("name"), str):
                raise live.PropertyReadError(f"Missing name for {obj['id']}.")
            if matches_name(obj['name']):
                all_matched.append(obj)

            if expanded or obj.get("type") in ("Sound", "AudioFileSource", "SourcePlugin"):
                continue
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [obj['id']]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": ["id", "name", "type", "path"]}
                }
            )
            if self.is_cancelled():
                self.log(self.t('task_cancelled'), page)
                return []
            rows = result.get("return") if isinstance(result, dict) and "error" not in result else None
            if not isinstance(rows, list):
                raise live.PropertyReadError(f"Invalid descendants for {obj['id']}.")
            for child in rows:
                if not isinstance(child, dict) or not isinstance(child.get("name"), str):
                    raise live.PropertyReadError(f"Invalid descendant for {obj['id']}.")
                live.identity(child.get("id"))
                if matches_name(child["name"]):
                    all_matched.append(child)

        seen = set()
        all_matched = [o for o in all_matched if (key := live.identity(o['id'])) not in seen and not seen.add(key)]
        return all_matched

    def _positioning_properties(self, modern: bool) -> Tuple[str, str]:
        return (self._get_property_name('OverridePositioning'),
                '3DSpatialization' if modern else self._get_property_name('PositioningType'))

    def _check_positioning(self, objects: List[Dict], expected_pos_type: Optional[int],
                           is_modern_positioning: bool, check_override: bool, page):
        properties = self._positioning_properties(is_modern_positioning)
        allowed = (0, 1, 2) if is_modern_positioning else (0, 1)
        for obj, values in live.scan_properties(self, objects, properties, page):
            override, pos_type = (values[prop] for prop in properties)
            if type(override) not in (bool, int) or override not in (0, 1):
                raise live.PropertyReadError(f"{obj['id']}: invalid {properties[0]}={override!r}")
            if type(pos_type) is not int or pos_type not in allowed:
                raise live.PropertyReadError(f"{obj['id']}: invalid {properties[1]}={pos_type!r}")
            # 3D_ANY must preserve orientation when only the override needs a fix.
            target = expected_pos_type if expected_pos_type is not None else (pos_type or 1)
            item = {'obj': obj, 'override': override, 'pos_type': pos_type, 'target': target}
            if wwu_sound_properties.positioning_needs_fix(override, pos_type, target, check_override):
                self.needs_fix.append(item)
            else:
                self.correct_list.append(item)

    def _show_results(self, expected_pos_type: int, pos_text: str, check_override: bool, page):
        """Show check results and prompt for action"""
        all_objects = self.correct_list + self.needs_fix

        self._log_positioning_results(page)

        if not all_objects:
            return

        auto_fix = self.auto_fix

        def do_fix():
            self.log(f"\n{self.t('auto_fix_start')}", page)
            fixed, failed = self._apply_positioning_fix(self.needs_fix, expected_pos_type, page)
            self.log(f"\n{self.t('fix_complete', fixed, len(self.needs_fix))}", page)
            self.show_confirm_dialog(
                title=self.t('dialog_result_title', self.t('tool.check_positioning.name')),
                content=self.t('fix_result_msg', fixed, failed, len(self.needs_fix)),
                buttons=[{'key': 'ok', 'text': self.t('btn_confirm'), 'primary': True}],
                page=page
            )

        def do_export():
            headers = [
                self.t('check_positioning_header_name') if hasattr(self, 't') else 'Name',
                self.t('check_positioning_header_path') if hasattr(self, 't') else 'Path',
                'Status', 'OverridePositioning', 'PositioningType', 'Expected'
            ]

            self.show_csv_export_dialog(
                title=self.t('save_report'),
                default_filename="Positioning_Report",
                headers=headers,
                items=all_objects,
                row_func=lambda item: [
                    item['obj']['name'],
                    item['obj'].get('path', ''),
                    'Correct' if item in self.correct_list else 'Needs Fix',
                    str(item['override']),
                    str(item['pos_type']),
                    pos_text
                ],
                on_saved=lambda path: self.log(self.t('report_saved_to', path), page),
                on_cancelled=lambda: self.log(self.t('save_cancelled_msg'), page),
                page=page
            )

        if auto_fix:
            if self.needs_fix:
                do_fix()
            else:
                self.log(f"\n{self.t('all_correct', len(all_objects))}", page)
        else:
            override_issues = sum(1 for item in self.needs_fix if not item['override'])
            pos_type_issues = sum(1 for item in self.needs_fix if item['pos_type'] != expected_pos_type)

            if check_override:
                hint_msg = self.t(
                    'export_report_positioning', pos_text, override_issues, pos_type_issues, len(self.needs_fix)
                )
            else:
                hint_msg = self.t('export_report_positioning_no_override', pos_text, len(self.needs_fix))

            self.show_fix_or_export_dialog(
                title=self.t('dialog_result_title', self.t('tool.check_positioning.name')),
                content=hint_msg,
                items=self.needs_fix,
                item_formatter=lambda item: (
                    f"{item['obj']['name']} (Override={item['override']}, Type={item['pos_type']})"
                ),
                max_display=10,
                on_fix=do_fix if self.needs_fix else None,
                on_export=do_export,
                page=page,
            )

    def _log_positioning_results(self, page):
        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('config_correct', len(self.correct_list)), page)
        for item in self.correct_list:
            self._log_verbose(f"  [OK] {item['obj']['name']}", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('needs_fix', len(self.needs_fix)), page)
        for item in self.needs_fix:
            self.log(f"  [X] {item['obj']['name']} (Override={item['override']}, Type={item['pos_type']})", page)

    def _apply_positioning_fix(self, needs_fix: List[Dict], expected_pos_type: Optional[int], page) -> Tuple[int, int]:
        """Verify both direct properties after each batch and count each object once."""
        override, position = self._positioning_properties(self._is_modern_positioning())
        return live.apply_properties(
            self, needs_fix, lambda item: {override: True, position: item.get("target", expected_pos_type)},
            "Fix Positioning", page,
        )

    def _positioning_result(
        self,
        message: str,
        items: List[Dict],
        *,
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        applied = bool(items and "verification" in items[0])
        result = ToolResult(
            success=success,
            message=message,
            items=items,
            headers=[
                self.t('check_positioning_header_name'),
                self.t('check_positioning_header_path'),
                'Status',
                'OverridePositioning',
                '3DSpatialization' if self._is_modern_positioning() else 'PositioningType',
                'Target',
            ] + (["Readback", "Reason"] if applied else []),
            row_func=self._positioning_issue_row,
            filename_base="Positioning_Report",
            can_fix=can_fix,
        )
        return live.with_verification(result, items)

    def _positioning_issue_row(self, item: Dict) -> List[str]:
        row = [
            item['obj']['name'],
            item['obj'].get('path', ''),
            item.get("status", "Needs Fix"),
            str(item.get('override', '')),
            str(item.get('pos_type', '')),
            str(item.get('target', '')),
        ]
        if "verification" in item:
            readback = ", ".join(f"{d['property']}={d['actual_value']}" for d in item["verification"])
            row.extend([readback, item["reason"]])
        return row

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        from watt.tools.live_targets import resolve_live_targets
        return resolve_live_targets(self, target)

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
        """Log verbose message"""
        self.log(message, page)

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version"""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
