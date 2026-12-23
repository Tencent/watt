"""
Check and Reset Volume
"""
from typing import Optional, List, Dict, Callable, Any, Tuple

from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult
from .. import live_properties as live, wwu_sound_properties
from ..wwu_request import validate_request


@register_tool(
    tool_id="check_volume",
    display_name='tool.check_volume.name',
    description='tool.check_volume.desc',
    help_key='tool.check_volume.help',
    category='smart_detect',
    order=102,
    icon="resources/icons/fader.svg",
    icon_theme_aware=True,
)
class CheckVolumeTool(BaseTool):
    """Check and reset volume settings"""

    _auto_fix_text_key = 'check_volume_auto_reset'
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

    _VOLUME_HEADERS = ['Name', 'Path', 'Type', 'Volume', 'Status']

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the check in CLI/headless mode."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        check_selected = bool(tool_params.get("check_selected", True))
        check_children = bool(tool_params.get("check_children", True))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        if behavior.get("backend") == "wwu":
            return wwu_sound_properties.run(self, "check_volume", params, context,
                                            {"check_selected": True, "check_children": False})
        apply_fix = bool(behavior.get("apply_fix", False))
        selected_ids = self._selected_ids_from_behavior(behavior)

        if apply_fix and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool resets non-zero Volume properties to 0."
            )

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('check_volume_title')), None)
        self.log("=" * 50, None)

        if not check_selected and not check_children:
            message = self.t('error_select_scope')
            self.log(message, None)
            return self._volume_result(message, [], can_fix=False, success=False)

        target = self._target_from_params(params, tool_params)
        try:
            selected = self._resolve_target_objects(target)
            live.check_scope(target, selected)
        except (live.PropertyReadError, RuntimeError) as exc:
            return self._volume_result(str(exc), [], can_fix=False, success=False)
        if not selected:
            self.log(self.t('no_selection'), None)
            if selected_ids is not None:
                return self._volume_result("No eligible targets for behavior.selected_ids.", [],
                                           can_fix=False, success=False)
            return self._volume_result("No target objects found.", [], can_fix=False)

        self._print_selected(selected, None)
        try:
            if target.get("mode") == "project":
                from watt.tools.live_targets import nested_only
                all_objects = selected if check_selected else nested_only(selected)
            else:
                all_objects = self._collect_objects(selected, check_selected, check_children, None)
        except (live.PropertyReadError, RuntimeError) as exc:
            return self._volume_result(str(exc), [], can_fix=False, success=False)
        if all_objects is None:
            return self._volume_result("Operation cancelled.", [], can_fix=False, success=False)

        self.log(f"\n{self.t('found_count', len(all_objects), 'objects')}", None)
        return self._run_core(all_objects, apply_fix=apply_fix, page=None, selected_ids=selected_ids)

    @staticmethod
    def _selected_ids_from_behavior(behavior: Dict[str, Any]) -> Optional[set]:
        """Only omission selects all eligible rows."""
        if "selected_ids" not in behavior:
            return None
        raw = behavior["selected_ids"]
        if (not isinstance(raw, list) or not raw
                or any(not isinstance(value, str) or not value.strip().strip("{}") for value in raw)):
            raise ValueError("behavior.selected_ids must be a non-empty list of non-empty object IDs.")
        if len({live.identity(value.strip()) for value in raw}) != len(raw):
            raise ValueError("behavior.selected_ids contains duplicate object IDs.")
        return {value.strip() for value in raw}

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["behavior"]["properties"]["selected_ids"] = {
            "type": "array",
            "minItems": 1,
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1, "pattern": r"\S"},
            "description": "WAAPI only. Reset just these eligible object IDs. Omit to reset all eligible rows.",
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Check Volume options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "Saved .wproj from a verified Wwise build for explicit WWU Sound IDs.",
                },
                "check_selected": {
                    "type": "boolean",
                    "default": True,
                    "description": "Include the resolved target objects themselves.",
                },
                "check_children": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Include descendants online. WWU checks explicit Sounds only (defaults to false offline)."
                    ),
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
        if "selected_ids" in params or "selected_ids" in tool_params:
            return False, "Set checked rows only in behavior.selected_ids."
        if "check_selected" in tool_params and not isinstance(tool_params["check_selected"], bool):
            return False, "tool_params.check_selected must be a boolean."
        if "check_children" in tool_params and not isinstance(tool_params["check_children"], bool):
            return False, "tool_params.check_children must be a boolean."
        valid, error = validate_request(params, can_write=True)
        if not valid:
            return False, error
        if (params.get("behavior") or {}).get("backend") == "wwu":
            if not tool_params.get("check_selected", True) or tool_params.get("check_children", False):
                return (
                    False,
                    "WWU volume checks require explicit Sound IDs, check_selected=true and check_children=false.",
                )
            return True, ""
        behavior = params.get("behavior", {})
        if "apply_fix" in behavior and not isinstance(behavior["apply_fix"], bool):
            return False, "behavior.apply_fix must be a boolean."
        try:
            self._selected_ids_from_behavior(behavior)
        except ValueError as exc:
            return False, str(exc)
        check_selected = tool_params.get("check_selected", True)
        check_children = tool_params.get("check_children", True)
        if check_selected is False and check_children is False:
            return False, "At least one of tool_params.check_selected or tool_params.check_children must be true."
        return True, ""

    def _run_core(
        self, all_objects: List[Dict], *, apply_fix: bool = False, page=None, selected_ids: Optional[set] = None
    ) -> ToolResult:
        """Compare Volume on collected objects and optionally reset non-zero faders.

        ``selected_ids`` (object id set) limits the reset to checked rows from
        the result prompt; None resets every non-zero fader.
        """
        try:
            needs_reset, correct_list, volume_prop = self._scan_volumes(all_objects, page)
        except live.PropertyReadError as exc:
            self.update_progress(0, 0, page)
            return self._volume_result(str(exc), [], can_fix=False, success=False)
        if self.is_cancelled():
            return self._volume_result("Operation cancelled.", needs_reset, can_fix=False, success=False)

        self._display_results(needs_reset, correct_list, volume_prop, page)
        self.update_progress(0, 0, page)

        self.verify_live_plan([all_objects, needs_reset, correct_list])
        to_reset = needs_reset
        if selected_ids is not None:
            selected_ids = {live.identity(value) for value in selected_ids}
            to_reset = [row for row in needs_reset if live.identity(row["obj"]["id"]) in selected_ids]
            if (not selected_ids or len(to_reset) != len(selected_ids)
                    or {live.identity(row["obj"]["id"]) for row in to_reset} != selected_ids):
                return self._volume_result("Selected Volume rows changed or are outside the eligible scope.",
                                           [], can_fix=False, success=False)
            skipped = len(needs_reset) - len(to_reset)
            if skipped:
                self.log(self.t('check_volume_selection_filter', len(to_reset), skipped), page)
        if not apply_fix:
            message = (f"Dry run: {len(to_reset)} of {len(needs_reset)} non-zero Volume faders selected."
                       if needs_reset else self.t('check_volume_no_issue'))
            result = self._volume_result(message, to_reset, can_fix=bool(to_reset))
            result.plan = {
                "backend": "waapi", "scope": "current_platform",
                "coverage": [
                    {"guid": row["obj"]["id"], "status": status}
                    for group, status in ((needs_reset, "needs_fix"), (correct_list, "correct"))
                    for row in group
                ],
                "changes": [
                    {"guid": row["obj"]["id"], "property": "Volume", "old_value": row["volume"],
                     "target_value": 0.0, "scope": "current_platform"}
                    for row in to_reset
                ],
            }
            return result
        if not needs_reset:
            message = self.t('check_volume_no_issue')
            self.log(f"\n{message}", page)
            return self._volume_result(message, [], can_fix=False)

        reset_count, failed_count = self._apply_volume_reset(to_reset, volume_prop, page)
        message = self.t('check_volume_reset_complete', reset_count, len(to_reset))
        message, complete = live.apply_summary(self, message, to_reset, reset_count, failed_count)
        return self._volume_result(message, to_reset, can_fix=False, success=complete)

    def _collect_objects(
        self,
        selected: List[Dict],
        check_selected: bool,
        check_children: bool,
        page,
    ) -> Optional[List[Dict]]:
        """Collect selected objects and/or descendants. Returns None if cancelled."""
        all_objects: List[Dict] = []
        if check_selected:
            all_objects.extend(selected)

        if check_children:
            total_selected = max(1, len(selected))
            for idx, obj in enumerate(selected):
                if self.is_cancelled():
                    self.log(self.t('task_cancelled'), page)
                    self.update_progress(0, 0, page)
                    return None
                self.update_progress(idx + 1, total_selected, page)
                if obj.get("type") in ("Sound", "AudioFileSource", "SourcePlugin"):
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
                    self.update_progress(0, 0, page)
                    return None
                rows = result.get("return") if isinstance(result, dict) and "error" not in result else None
                if not isinstance(rows, list) or any(not isinstance(row, dict) or not row.get("id") for row in rows):
                    raise live.PropertyReadError(f"Unverified descendants for {obj['id']}.")
                all_objects.extend(rows)

        seen = set()
        return [o for o in all_objects if (key := live.identity(o.get("id"))) not in seen and not seen.add(key)]

    def _scan_volumes(self, all_objects: List[Dict], page) -> Tuple[List[Dict], List[Dict], str]:
        """Return (needs_reset, correct_list, volume_prop) for collected objects."""
        needs_reset = []
        correct_list = []
        volume_prop = self._get_property_name('Volume')
        for obj, values in live.scan_properties(self, all_objects, [volume_prop], page):
            volume = values[volume_prop]
            if type(volume) not in (int, float):
                raise live.PropertyReadError(f"{obj['id']}: invalid Volume value.")
            bucket = correct_list if volume == 0 else needs_reset
            bucket.append({"obj": obj, "volume": volume})
        return needs_reset, correct_list, volume_prop

    def _execute_fix(self, needs_reset: List[Dict], volume_prop: str, page):
        """Execute volume reset"""
        reset_count, failed_count = self._apply_volume_reset(needs_reset, volume_prop, page)

        self.show_confirm_dialog(
            title=self.t('dialog_result_title', self.t('tool.check_volume.name')),
            content=self.t('fix_result_msg', reset_count, failed_count, len(needs_reset)),
            buttons=[{'key': 'ok', 'text': self.t('btn_confirm'), 'primary': True}],
            page=page
        )

    def _apply_volume_reset(self, needs_reset: List[Dict], volume_prop: str, page) -> Tuple[int, int]:
        """Reset Volume to 0. Does not show GUI dialogs."""
        self.log(f"\n{self.t('auto_fix_start')}", page)
        return live.apply_properties(self, needs_reset, lambda item: {volume_prop: 0},
                                     "Reset Volume", page)

    def _volume_result(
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
            headers=self._VOLUME_HEADERS + (["Readback", "Reason"] if applied else []),
            row_func=self._volume_issue_row,
            filename_base="Volume_Report",
            can_fix=can_fix,
            selectable=can_fix,
            id_func=self._volume_item_id,
        )
        return live.with_verification(result, items)

    @staticmethod
    def _volume_item_id(item: Dict) -> str:
        obj = item.get('obj') if isinstance(item, dict) else None
        return str((obj or {}).get('id') or '')

    def _volume_issue_row(self, item: Dict) -> List[str]:
        row = [
            item['obj']['name'],
            item['obj'].get('path', ''),
            item['obj'].get('type', ''),
            str(item['volume']),
            item.get("status", "Needs Reset"),
        ]
        if "verification" in item:
            value = item["verification"][0]["actual_value"]
            row.extend(["-" if value is None else str(value), item["reason"]])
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

    def _display_results(self, needs_reset: List[Dict], correct_list: List[Dict], volume_prop: str, page):
        """Display check results"""
        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_volume_zero', len(correct_list)), page)
        for item in correct_list:
            self.log(f"  [OK] {item['obj']['name']} (Volume=0)", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_volume_non_zero', len(needs_reset)), page)
        for item in needs_reset:
            self.log(f"  [X] {item['obj']['name']} (Volume={item['volume']})", page)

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
