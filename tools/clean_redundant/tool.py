"""
Clean Redundant Containers
"""
from typing import Optional, List, Dict, Callable, Any, Tuple

from watt.core.waapi_compat import normalize_response_field, normalize_year

from ..registry import register_tool
from ..base_tool import BaseTool
from ..live_properties import PropertyReadError, check_scope
from ..event_targets import ZERO_GUID, is_global_action
from ..utils import ToolResult, finish_undo_group, report_undo_failure
from . import live, live_apply
from .batch import (
    FIELDS, IncompleteRead, batches, by_id, check_cancelled,
    object_key, query, read_candidates, signatures,
)


@register_tool(
    tool_id="clean_redundant",
    display_name='tool.clean_redundant.name',
    description='tool.clean_redundant.desc',
    help_key='tool.clean_redundant.help',
    category='smart_batch',
    order=202,
    icon="resources/icons/trash.svg",
    icon_theme_aware=True,
)
class CleanRedundantTool(BaseTool):
    """Clean redundant containers that contain a single audio object."""

    _auto_fix_text_key = 'auto_fix_clean_by_standard'
    _cli_supported = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True

    CONTAINER_TYPES = {
        'RandomSequenceContainer',
        'SwitchContainer',
        'BlendContainer',
    }
    AUDIO_OBJECT_TYPES = {'Sound'}
    COPYABLE_PROPERTIES = [
        'Volume', 'VolumeOffset', 'Pitch', 'Lowpass', 'Highpass', 'MakeUpGain',
        'OverrideOutput', 'OutputBusVolume', 'OutputBusLowpass', 'OutputBusHighpass',
        'OverrideConversion', 'OverridePositioning', 'EnablePositioning',
        'PositioningType', '3DSpatialization', 'Spatialization', '3DPositionSource',
        'EnablePanner', 'DynamicPositioning', 'FollowListenerOrientation',
        'DivergenceCenter', 'IsLoopingEnabled', 'IsLoopingInfinite', 'LoopCount',
        'OverrideWavLoop', 'LoopBegin', 'LoopEnd', 'TrimBegin', 'TrimEnd',
        'FadeInDuration', 'FadeInShape', 'FadeOutDuration', 'FadeOutShape',
        'IsStreamingEnabled', 'IsZeroLatency', 'PreFetchLength',
        'UseMaxSoundPerInstance', 'IsMaxNumInstOverrideParent', 'MaxSoundPerInstance',
        'IgnoreParentMaxSoundInstance',
        'IsGlobalLimit', 'MaxReachedBehavior', 'OverLimitBehavior',
        'OverrideVirtualVoice', 'VirtualVoiceQueueBehavior', 'BelowThresholdBehavior',
        'OverridePriority', 'Priority', 'PriorityDistanceFactor', 'PriorityDistanceOffset',
        'EnableLoudnessNormalization', 'OverrideHdrEnvelope', 'HdrEnableEnvelope',
        'HdrEnvelope', 'HdrEnvelopeSensitivity', 'HdrActiveRange',
        'OverrideGameAuxSends', 'UseGameAuxSends', 'GameAuxSendVolume',
        'OverrideUserAuxSends', 'UserAuxSendVolume0', 'UserAuxSendVolume1',
        'UserAuxSendVolume2', 'UserAuxSendVolume3', 'OverrideEffect', 'BypassEffect',
        'BypassEffect0', 'BypassEffect1', 'BypassEffect2', 'BypassEffect3',
        'RenderEffect0', 'RenderEffect1', 'RenderEffect2', 'RenderEffect3',
    ]
    COPYABLE_REFERENCES = [
        'OutputBus', 'Conversion', 'Attenuation', 'UserAuxSend0',
        'UserAuxSend1', 'UserAuxSend2', 'UserAuxSend3',
        'Effect0', 'Effect1', 'Effect2', 'Effect3', 'MixerInput',
    ]
    PROPERTY_DEFAULTS = {
        'Volume': 0.0, 'VolumeOffset': 0.0, 'Pitch': 0.0,
        'Lowpass': 0.0, 'Highpass': 0.0, 'MakeUpGain': 0.0,
        'OutputBusVolume': 0.0, 'OutputBusLowpass': 0.0, 'OutputBusHighpass': 0.0,
        'EnablePositioning': False, 'EnablePanner': False, 'DynamicPositioning': False,
        'FollowListenerOrientation': False, 'DivergenceCenter': 0.0,
        'IsLoopingEnabled': False, 'IsLoopingInfinite': False, 'LoopCount': 1,
        'OverrideWavLoop': False, 'LoopBegin': 0, 'LoopEnd': 0,
        'TrimBegin': 0, 'TrimEnd': 0,
        'FadeInDuration': 0, 'FadeOutDuration': 0,
        'IsStreamingEnabled': False, 'IsZeroLatency': False,
        'PreFetchLength': 0,
        'UseMaxSoundPerInstance': False, 'IsMaxNumInstOverrideParent': False,
        'MaxSoundPerInstance': 50,
        'IgnoreParentMaxSoundInstance': False, 'IsGlobalLimit': False,
        'OverrideVirtualVoice': False, 'OverridePriority': False,
        'Priority': 50, 'PriorityDistanceFactor': 0.0, 'PriorityDistanceOffset': 0.0,
        'EnableLoudnessNormalization': False,
        'OverrideHdrEnvelope': False, 'HdrEnableEnvelope': False,
        'HdrEnvelopeSensitivity': 0.0, 'HdrActiveRange': 0.0,
        'OverrideGameAuxSends': False, 'UseGameAuxSends': False, 'GameAuxSendVolume': 0.0,
        'OverrideUserAuxSends': False,
        'UserAuxSendVolume0': 0.0, 'UserAuxSendVolume1': 0.0,
        'UserAuxSendVolume2': 0.0, 'UserAuxSendVolume3': 0.0,
        'OverrideEffect': False,
        'BypassEffect': False, 'BypassEffect0': False, 'BypassEffect1': False,
        'BypassEffect2': False, 'BypassEffect3': False,
        'RenderEffect0': False, 'RenderEffect1': False,
        'RenderEffect2': False, 'RenderEffect3': False,
    }
    OVERRIDE_GROUPS = {
        'OverrideOutput': {
            'properties': ['OutputBusVolume', 'OutputBusLowpass', 'OutputBusHighpass'],
            'references': ['OutputBus', 'MixerInput'],
        },
        'OverrideConversion': {
            'properties': [],
            'references': ['Conversion'],
        },
        'OverridePositioning': {
            'properties': [
                'EnablePositioning', 'PositioningType', '3DSpatialization', 'Spatialization',
                '3DPositionSource', 'EnablePanner', 'DynamicPositioning',
                'FollowListenerOrientation', 'DivergenceCenter'
            ],
            'references': ['Attenuation'],
        },
        'OverrideWavLoop': {
            'properties': ['LoopBegin', 'LoopEnd'],
            'references': [],
        },
        'UseMaxSoundPerInstance': {
            'guard': 'IsMaxNumInstOverrideParent',
            'strategy': 'strictest_playback_limit',
            'properties': [
                'IsMaxNumInstOverrideParent', 'MaxSoundPerInstance',
                'IgnoreParentMaxSoundInstance', 'IsGlobalLimit',
                'MaxReachedBehavior', 'OverLimitBehavior'
            ],
            'references': [],
        },
        'OverrideVirtualVoice': {
            'properties': ['VirtualVoiceQueueBehavior', 'BelowThresholdBehavior'],
            'references': [],
        },
        'OverridePriority': {
            'strategy': 'highest_priority',
            'properties': ['Priority', 'PriorityDistanceFactor', 'PriorityDistanceOffset'],
            'references': [],
        },
        'OverrideHdrEnvelope': {
            'properties': ['HdrEnableEnvelope', 'HdrEnvelope', 'HdrEnvelopeSensitivity', 'HdrActiveRange'],
            'references': [],
        },
        'OverrideGameAuxSends': {
            'properties': ['UseGameAuxSends', 'GameAuxSendVolume'],
            'references': [],
        },
        'OverrideUserAuxSends': {
            'properties': [
                'UserAuxSendVolume0', 'UserAuxSendVolume1',
                'UserAuxSendVolume2', 'UserAuxSendVolume3'
            ],
            'references': ['UserAuxSend0', 'UserAuxSend1', 'UserAuxSend2', 'UserAuxSend3'],
        },
        'OverrideEffect': {
            'properties': [
                'BypassEffect', 'BypassEffect0', 'BypassEffect1', 'BypassEffect2', 'BypassEffect3',
                'RenderEffect0', 'RenderEffect1', 'RenderEffect2', 'RenderEffect3'
            ],
            'references': ['Effect0', 'Effect1', 'Effect2', 'Effect3'],
        },
    }

    # Wwise 2017 returnExpression does not accept @/@@ accessors whose property
    # names start with a digit.  These fields exist in project XML, but querying
    # them through object.get produces ak.wwise.invalid_options such as
    # Document:'#/return/15'.
    UNSAFE_RETURN_ACCESSOR_FIELDS = {'3DSpatialization', '3DPositionSource'}
    _PROPERTY_REFERENCE_DISCOVERY_PROCEDURE = "ak.wwise.core.object.getPropertyAndReferenceNames"

    def __init__(self):
        super().__init__()
        self._property_reference_discovery_supported: Optional[bool] = None
        self._event_read_error = ""

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def get_cli_write_recipe(self):
        return ("Save the project before preview. Review plan.coverage for eligible single-Sound "
                "Random/Sequence containers and skipped dependencies. WAAPI verifies the promoted Sound and "
                "Play/Stop targets before deleting the empty container. Earlier edits can remain on failure. "
                "Inspect the report and undo the group in Wwise if needed. " + super().get_cli_write_recipe())

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Clean Redundant Containers options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": (
                        "WWU only. Saved .wproj from a supported build and explicit RandomSequenceContainer GUIDs."
                    ),
                },
                "rename_audio": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Rename the remaining audio object to match the container name before flattening."
                    ),
                },
                "apply_properties": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Transfer verified settings and references. Disabled skips containers requiring migration."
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
        if tool_params is None:
            tool_params = {}
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        if "rename_audio" in tool_params and not isinstance(tool_params["rename_audio"], bool):
            return False, "tool_params.rename_audio must be a boolean."
        if "apply_properties" in tool_params and not isinstance(tool_params["apply_properties"], bool):
            return False, "tool_params.apply_properties must be a boolean."
        if "behavior" in params or "project_file" in tool_params:
            from ..wwu_request import validate_request
            valid, error = validate_request(params, can_write=True)
            if not valid:
                return False, error
            if (params["behavior"].get("backend") == "wwu"
                    and set(tool_params) - {"project_file", "rename_audio", "apply_properties"}):
                return False, "Unknown saved cleanup option."
        return True, ""

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run redundant-container cleanup in CLI/headless mode.

        Dry-run rows come from `_build_report_rows`. This does not delegate to
        `execute()` (the default adapter would open GUI confirm dialogs).
        """
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        if params.get("behavior", {}).get("backend") == "wwu":
            from .offline import run
            return run(self, params, context)
        tool_params = self._extract_tool_params(params)
        rename_audio = bool(tool_params.get("rename_audio", False))
        apply_properties = bool(tool_params.get("apply_properties", False))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))

        if apply_fix and context and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool flattens redundant containers and may delete Wwise objects."
            )

        target = params.get("target") if isinstance(params.get("target"), dict) else {"mode": "selection"}
        target.setdefault("mode", "selection")
        self._current_cli_target = target
        try:
            check_cancelled(self.is_cancelled)
            target_objects = self._resolve_target_objects(target, context)
            if not isinstance(target_objects, list) or any(
                not isinstance(obj, dict) or not object_key(obj) or not obj.get("type") for obj in target_objects
            ):
                raise IncompleteRead("Missing target metadata.")
            if target.get("mode") in ("ids", "paths"):
                target_objects = check_scope(target, target_objects)
        except (IncompleteRead, PropertyReadError, RuntimeError, OSError) as exc:
            return self._scan_failed(exc, None)

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('clean_redundant_title')), None)
        self.log("=" * 50, None)
        if target_objects:
            self._print_selected(target_objects, None)

        return self._run_core(
            target_objects,
            rename_audio=rename_audio,
            apply_properties=apply_properties,
            apply_fix=apply_fix,
            page=None,
        )

    def _run_core(
        self,
        target_objects: List[Dict],
        *,
        rename_audio: bool,
        apply_properties: bool,
        apply_fix: bool,
        page,
    ) -> ToolResult:
        if self.is_cancelled():
            return self._scan_failed(InterruptedError("Operation cancelled."), page)
        if not target_objects:
            self.log(self.t('no_selection'), page)
            return self._cleanup_result("No target objects found.", [], can_fix=False)

        try:
            containers = self._find_containers(target_objects, page)
            self.log(self.t('clean_redundant_found_containers', len(containers)), page)
            single_child_list = self._find_redundant_containers(containers, page)
            check_cancelled(self.is_cancelled)
            if single_child_list:
                ids = {item["container"]["id"] for item in single_child_list}
                if not self._build_event_refs_cache(page, target_ids=ids):
                    raise IncompleteRead(self._event_read_error or "Failed to verify Event references.")
                for item in single_child_list:
                    item["event_refs"] = self._get_event_refs_for_object(item["container"]["id"])
                check_cancelled(self.is_cancelled)
        except (IncompleteRead, RuntimeError, OSError) as exc:
            return self._scan_failed(exc, page)
        finally:
            self._clear_event_refs_cache()
            self.update_progress(0, 0, page)

        if not single_child_list:
            self.log(self.t('clean_redundant_no_issue'), page)
            return self._cleanup_result("No redundant containers found.", [], can_fix=False)

        self.log(self.t('clean_redundant_match_count', len(single_child_list)), page)
        try:
            saved = live.prepare(self, single_child_list, rename_audio, apply_properties)
            check_cancelled(self.is_cancelled)
        except (ValueError, RuntimeError, OSError) as exc:
            return self._scan_failed(exc, page)

        rows = self._build_report_rows(single_child_list, rename_audio, apply_properties)
        self.verify_live_plan([single_child_list, rows])
        if self.is_cancelled():
            return self._scan_failed(InterruptedError("Operation cancelled."), page)

        ready = [item for item in single_child_list if item["status"] == "planned"]
        skipped = len(single_child_list) - len(ready)
        for item in single_child_list:
            self.log(f"{item['container']['name']}: {item['status']} {item['reason']}", page)
        if not apply_fix or not ready:
            message = f"{len(ready)} container(s) eligible for cleanup, {skipped} skipped."
            if not apply_fix:
                message = "Dry run: " + message
            self.log(message, page)
            return self._live_result(message, rows, single_child_list, can_fix=bool(ready))

        # The Event pass can take minutes. Recheck the approved scope after the
        # mandatory save, including 2017 evidence unavailable through WAAPI.
        try:
            if self._waapi_helper:
                self._ensure_project_saved_before_mutation("ak.wwise.core.undo.beginGroup")
            if saved is not None:
                from pathlib import Path
                from .dependencies import inventory
                if inventory(Path(self._context.project_file_path).resolve(), self.is_cancelled) != saved:
                    raise IncompleteRead("Saved dependencies changed. Preview the saved project again.")
            current = self._find_redundant_containers([item["container"] for item in ready], page)
            if signatures(current) != signatures(ready):
                raise IncompleteRead("Container hierarchy changed during scan.")
            live.check_names(self, ready)
            if any(item["status"] != "planned" for item in ready):
                raise IncompleteRead("Sibling names changed during scan.")
            check_cancelled(self.is_cancelled)
        except (RuntimeError, OSError, ValueError) as exc:
            return self._scan_failed(exc, page)
        cleaned, failed = self._execute_cleanup(ready, rename_audio, apply_properties, page)
        rows = self._build_report_rows(single_child_list, rename_audio, apply_properties)
        message = f"Cleanup: {cleaned} verified, {failed} failed, {skipped} skipped."
        if self.is_cancelled():
            message = f"Operation cancelled. {message}"
        return self._live_result(message, rows, single_child_list, can_fix=False,
                                 success=not self.is_cancelled() and cleaned == len(ready) and not failed)

    def _live_result(self, message, rows, items, **options):
        result = self._cleanup_result(message, rows, **options)
        result.plan = {"backend": "waapi", "coverage": [
            dict(guid=item["container"]["id"], sound_id=item["child"]["id"], new_name=item["new_name"],
                 parent_id=item["parent"]["id"], status=item["status"], reason=item["reason"],
                 actions=item["event_refs"], stage=item.get("stage", ""), writes=item.get("writes", 0),
                 steps=item.get("steps", []))
            for item in items
        ]}
        if undo := next((item["undo"] for item in items if "undo" in item), None):
            result.plan["undo"] = undo
            if undo["status"] == "close_unconfirmed":
                return report_undo_failure(result, result.plan)
        return result

    def _scan_failed(self, exc, page):
        if self.is_cancelled() or str(exc) == "Operation cancelled":
            message = self.t("task_cancelled")
            if message == "task_cancelled":
                message = "Operation cancelled."
        else:
            message = self.t("clean_redundant_unverified_scope", str(exc))
            if message == "clean_redundant_unverified_scope":
                message = f"Unverified cleanup scope. {exc}"
        self.log(message, page)
        self.update_progress(0, 0, page)
        return self._cleanup_result(message, [], can_fix=False, success=False)

    def _cleanup_result(
        self,
        message: str,
        items: List[Dict],
        *,
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=self._report_headers(),
            row_func=self._report_row,
            filename_base="RedundantContainer_Report",
            can_fix=can_fix,
        )

    def _report_headers(self) -> List[str]:
        return [
            self.t('clean_redundant_header_container'),
            self.t('clean_redundant_header_child'),
            self.t('clean_redundant_header_path'),
            self.t('clean_redundant_header_child_path'),
            self.t('clean_redundant_header_parent'),
            self.t('clean_redundant_header_event_refs'),
            self.t('clean_redundant_header_operation'),
            self.t('clean_redundant_header_field_type'),
            self.t('clean_redundant_header_field'),
            self.t('clean_redundant_header_container_value'),
            self.t('clean_redundant_header_child_value'),
            self.t('clean_redundant_header_target_value'),
            self.t('clean_redundant_header_decision'),
            self.t('clean_redundant_header_details'),
        ]

    def _report_row(self, row: Dict) -> List[str]:
        return [
            row.get('container_name', ''),
            row.get('child_name', ''),
            row.get('container_path', ''),
            row.get('child_path', ''),
            row.get('parent_path', ''),
            str(row.get('event_ref_count', 0)),
            row.get('operation', ''),
            row.get('field_type', ''),
            row.get('field_name', ''),
            row.get('container_value', ''),
            row.get('child_value', ''),
            row.get('target_value', ''),
            row.get('decision', ''),
            row.get('details', ''),
        ]

    def _resolve_target_objects(self, target: Dict[str, Any], context=None) -> List[Dict]:
        resolver = None
        if context is not None:
            tool_context = getattr(context, "tool_context", None)
            resolver = getattr(tool_context, "target_resolver", None) if tool_context else None
        if resolver is None and self._context:
            resolver = self._context.target_resolver
        mode = str(target.get("mode") or "selection")
        if resolver and mode == "ids":
            roots = []
            for ids in batches(target.get("ids") or []):
                check_cancelled(self.is_cancelled)
                part = resolver.resolve({**target, "ids": ids})
                if not isinstance(part, list) or {object_key(row) for row in part} != {object_key(i) for i in ids}:
                    raise IncompleteRead("Incomplete resolved target batch.")
                roots.extend(part)
            return roots
        if resolver:
            return resolver.resolve(target)
        if mode == "selection":
            result = self.safe_call_waapi("ak.wwise.ui.getSelectedObjects", {"options": {"return": FIELDS}})
            return result.get("objects") if isinstance(result, dict) and not result.get("error") else None
        if mode == "ids":
            return list(by_id(self.safe_call_waapi, self.is_cancelled, target.get("ids") or []).values())
        if mode == "paths":
            paths = target.get("paths") or []
            return query(self.safe_call_waapi, self.is_cancelled, {"path": paths})
        if mode == "waql":
            expression = str(target.get("query") or target.get("waql") or "").strip()
            if not expression:
                return []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get", {"waql": expression, "options": {"return": FIELDS}},
            )
            return result.get("return") if isinstance(result, dict) and not result.get("error") else None
        if mode == "project":
            root = target.get("root") or "\\Actor-Mixer Hierarchy"
            return query(self.safe_call_waapi, self.is_cancelled, {"path": [root]}, relation="descendants")
        return []

    def _find_containers(self, selected: List[Dict], page) -> List[Dict]:
        """A project target is already expanded by the shared resolver."""
        containers = {}

        def collect(objects):
            for obj in objects:
                if not isinstance(obj, dict) or not object_key(obj) or not obj.get("type"):
                    raise IncompleteRead("Missing object metadata in container scan.")
                if obj["type"] in self.CONTAINER_TYPES:
                    containers.setdefault(object_key(obj), obj)

        collect(selected)
        if (getattr(self, "_current_cli_target", None) or {}).get("mode") != "project":
            roots = list({object_key(obj): obj["id"] for obj in selected}.values())
            for ids in batches(roots):
                collect(query(self.safe_call_waapi, self.is_cancelled, {"id": ids}, relation="descendants"))
        return list(containers.values())

    def _find_random_containers(self, selected: List[Dict], page) -> List[Dict]:
        """Backward-compatible wrapper for older callers."""
        return self._find_containers(selected, page)

    def _find_redundant_containers(self, containers: List[Dict], page) -> List[Dict]:
        return read_candidates(containers, self.AUDIO_OBJECT_TYPES, self.safe_call_waapi,
                               self.is_cancelled, lambda i, total: self.update_progress(i, total, page))

    def _build_event_refs_cache(self, page, target_ids: Optional[set] = None, chunk_size: int = 500) -> bool:
        """Require complete Event children before redirecting any Action."""
        self.log(self.t("clean_redundant_building_event_cache"), page)
        self._clear_event_refs_cache()
        wanted = {object_key(guid): guid for guid in target_ids or ()}
        try:
            events = query(self.safe_call_waapi, self.is_cancelled, {"ofType": ["Event"]},
                           ["id", "name", "path", "childrenCount"])
            for event in events:
                check_cancelled(self.is_cancelled)
                count = event.get("childrenCount")
                guid = object_key(event)
                if (guid in self._events_by_id or not event.get("name")
                        or type(count) is not int or count < 0):
                    raise IncompleteRead(f"Incomplete Event metadata for {event['id']}.")
                self._events_by_id[guid] = event
            seen = set()
            pending = [event for event in events if event["childrenCount"]]
            done = 0
            for group in batches(pending, max(1, int(chunk_size or 500))):
                remaining = {object_key(event): event["childrenCount"] for event in group}
                actions = query(self.safe_call_waapi, self.is_cancelled,
                                {"id": [event["id"] for event in group]},
                                FIELDS + ["parent", "@Target", "@ActionType"], "children")
                for action in actions:
                    check_cancelled(self.is_cancelled)
                    parent = object_key(action.get("parent"))
                    guid = object_key(action)
                    if action.get("type") != "Action" or guid in seen or parent not in remaining:
                        raise IncompleteRead(f"Unexpected Event child {action['id']}.")
                    event = self._events_by_id[parent]
                    if (action.get("path") and event.get("path")
                            and action["path"].rpartition("\\")[0].casefold() != event["path"].casefold()):
                        raise IncompleteRead(f"Event parent mismatch for {action['id']}.")
                    seen.add(guid)
                    remaining[parent] -= 1
                    target = action.get("@Target")
                    target_key = object_key(target)
                    if any(key in action and object_key(action[key]) != target_key for key in ("@@Target", "Target")):
                        raise IncompleteRead(f"Conflicting Action Target for {action['id']}.")
                    # 2017 template Events may have explicit "(no object)" Play
                    # or Stop Actions. A missing accessor is not a null GUID.
                    if target_key == object_key(ZERO_GUID) and type(action.get("@ActionType")) is int:
                        continue
                    if not target_key:
                        if is_global_action(action.get("@ActionType")):
                            continue
                        raise IncompleteRead(f"Unverified Action Target for {action['id']}.")
                    if wanted and target_key not in wanted:
                        continue
                    target_id = wanted.get(target_key) or (target["id"] if isinstance(target, dict) else target)
                    self._event_refs_cache.setdefault(target_id, []).append({
                        "event_id": event["id"], "event_name": event["name"], "event_path": event.get("path", ""),
                        "action_id": action["id"], "action_name": action.get("name", ""),
                        "action_type": action.get("@ActionType"),
                    })
                if any(remaining.values()):
                    raise IncompleteRead("Event child count changed during scan.")
                done += len(group)
                self.update_progress(done, len(pending), page)
            check_cancelled(self.is_cancelled)
        except (IncompleteRead, RuntimeError, OSError) as exc:
            self.log(str(exc), page)
            self._clear_event_refs_cache()
            self._event_read_error = str(exc)
            return False
        finally:
            self.update_progress(0, 0, page)
        return True

    def _clear_event_refs_cache(self):
        """Clear event references cache"""
        self._event_refs_cache = {}
        self._events_by_id = {}
        self._event_read_error = ""

    def _get_event_refs_for_object(self, obj_id: str) -> List:
        """Get event references for an object from cache"""
        if hasattr(self, '_event_refs_cache') and self._event_refs_cache:
            return self._event_refs_cache.get(obj_id, [])
        return []

    def _export_only(self, single_child_list: List[Dict], rename_audio: bool, apply_properties: bool, page):
        """Export a detailed cleanup report."""
        rows = self._build_report_rows(single_child_list, rename_audio, apply_properties)

        self.show_csv_export_dialog(
            title=self.t('save_report'),
            default_filename="RedundantContainer_Report",
            headers=self._report_headers(),
            items=rows,
            row_func=self._report_row,
            on_saved=lambda path: self.log(self.t('report_saved_to', path), page),
            on_cancelled=lambda: self.log(self.t('save_cancelled_msg'), page),
            page=page
        )

    def _execute_cleanup(self, single_child_list, rename_audio, apply_properties, page):
        """Keep one undo group for the batch, including any partially applied steps."""
        delay = getattr(self._context, "waapi_delay", 0) or 0.05
        info = dict(name="Clean Redundant Containers", status="not_opened")
        for item in single_child_list:
            item["undo"] = info
        try:
            undo = self.begin_undo_group(info["name"])
        except Exception as exc:
            for item in single_child_list:
                item.update(status="failed", reason=f"beginGroup: {exc}")
            return 0, len(single_child_list)
        try:
            for index, item in enumerate(single_child_list, 1):
                if self.is_cancelled():
                    item.update(status="cancelled", reason="not_attempted")
                    continue
                self.update_progress(index, len(single_child_list), page)
                try:
                    live_apply.promote(self, item, delay)
                    self.log(f"Verified cleanup: {item['container']['name']}", page)
                except Exception as exc:
                    steps = item.get("steps")
                    unknown = steps and steps[-1]["status"] == "unverified"
                    item.update(status="unverified" if unknown else "failed", reason=f"{item['stage']}: {exc}")
                    self.log(f"Cleanup not confirmed: {item['container']['id']} {item['reason']}", page)
        finally:
            self.update_progress(0, 0, page)
            if undo:
                outcome = {}
                finish_undo_group(undo, info["name"], outcome)
                if "undo" not in outcome:
                    info["status"] = "closed"
                else:
                    info.update(outcome["undo"])
                    error = info["error"]
                    for item in single_child_list:
                        if item["status"] == "verified":
                            item["status"] = "unverified"
                        item["reason"] += f" endGroup: {error}"
                    self.log(f"Undo group closure not confirmed: {error}", page)

        verified = sum(i["status"] == "verified" for i in single_child_list)
        failed = sum(i["status"] in ("failed", "unverified") for i in single_child_list)
        return verified, failed

    def _build_smart_merge_plan(
        self, container: Dict, child: Dict, *, field_values=None, child_supported=None
    ) -> List[Dict]:
        """Build a smart-merge plan without mutating Wwise objects."""
        if field_values is None:
            container_values = self._read_fields(container['id'], self.COPYABLE_PROPERTIES, self.COPYABLE_REFERENCES)
            child_values = self._read_fields(child['id'], self.COPYABLE_PROPERTIES, self.COPYABLE_REFERENCES)
        else:
            container_values = field_values[object_key(container)]
            child_values = field_values[object_key(child)]
        child_supported_props, child_supported_refs = child_supported or self._get_property_reference_names(
            child['id'], child.get('type', ''))
        merge_records: List[Dict] = []
        handled_props = set()
        handled_refs = set()

        for override_prop, group in self.OVERRIDE_GROUPS.items():
            handled_props.add(override_prop)
            handled_props.update(group.get('properties', []))
            handled_refs.update(group.get('references', []))

            if not self._is_supported_field(override_prop, child_supported_props):
                continue
            if override_prop not in container_values:
                continue
            container_override = container_values.get(override_prop)
            if container_override is not True:
                continue
            guard_prop = group.get('guard')
            child_guard_enabled = guard_prop and child_values.get(guard_prop) is True
            child_override_enabled = (
                bool(child_guard_enabled) if guard_prop else child_values.get(override_prop) is True
            )

            self._add_property_merge_record(
                merge_records,
                override_prop,
                container_override,
                child_values.get(override_prop),
                child_values,
                child_supported_props,
                reason=f"Container override group is enabled; child override is not enabled or is default."
                if not child_override_enabled else
                f"Audio object {guard_prop or override_prop} is already enabled; keep its explicit group values.",
                allow_apply=not child_override_enabled
            )

            for prop_name in group.get('properties', []):
                self._add_group_property_merge_record(
                    merge_records,
                    prop_name,
                    container_values.get(prop_name),
                    child_values.get(prop_name),
                    child_values,
                    child_supported_props,
                    reason=f"Container {override_prop} is enabled; fill missing child group property only."
                    if not child_override_enabled else
                    f"Audio object {override_prop} is already enabled; keep its explicit group property.",
                    allow_apply=not child_override_enabled,
                    strategy=group.get('strategy')
                )

            for ref_name in group.get('references', []):
                self._add_reference_merge_record(
                    merge_records,
                    ref_name,
                    container_values.get(ref_name),
                    child_values.get(ref_name),
                    child_supported_refs,
                    reason=f"Container {override_prop} is enabled; fill missing child group reference only."
                    if not child_override_enabled else
                    f"Audio object {override_prop} is already enabled; keep its explicit group reference.",
                    allow_apply=not child_override_enabled,
                    container_id=container.get('id')
                )

        for prop_name in self.COPYABLE_PROPERTIES:
            if prop_name in handled_props:
                continue
            self._add_property_merge_record(
                merge_records,
                prop_name,
                container_values.get(prop_name),
                child_values.get(prop_name),
                child_values,
                child_supported_props,
                reason='Container has a meaningful value and the child is missing/default.'
            )

        for ref_name in self.COPYABLE_REFERENCES:
            if ref_name in handled_refs:
                continue
            self._add_reference_merge_record(
                merge_records,
                ref_name,
                container_values.get(ref_name),
                child_values.get(ref_name),
                child_supported_refs,
                reason='Container has a reference and the child has no explicit reference.',
                container_id=container.get('id')
            )

        return merge_records

    @staticmethod
    def _normalize_property_value(value: Any) -> Any:
        """Extract scalar value from WAAPI dict returns (e.g. enum properties)."""
        if isinstance(value, dict):
            # WAAPI may return enum properties as {"value": N, "name": "..."}
            scalar = value.get('value')
            if scalar is not None:
                return scalar
            # Fallback: try id/path for reference-like dicts that slipped in
            return value.get('id') or value.get('path')
        return value

    def _add_property_merge_record(
        self,
        merge_records: List[Dict],
        prop_name: str,
        container_value: Any,
        child_value: Any,
        child_values: Dict[str, Any],
        child_supported_props: Optional[set],
        reason: str,
        allow_apply: bool = True,
    ):
        """Append a property merge decision when the container value is relevant."""
        if not self._is_supported_field(prop_name, child_supported_props):
            return
        # Normalize dict returns from WAAPI (enum properties like PositioningType,
        # MaxReachedBehavior, etc. may return {"value": N, "name": "..."})
        container_value = self._normalize_property_value(container_value)
        child_value = self._normalize_property_value(child_value)
        if container_value is None or isinstance(container_value, dict):
            return
        if not self._has_meaningful_container_value(prop_name, container_value):
            return

        child_has_value = prop_name in child_values
        if child_has_value and self._values_equal(child_value, container_value):
            merge_records.append(self._make_merge_record(
                'Property', prop_name, container_value, child_value, container_value,
                'skip', 'Audio object already has the same value.'
            ))
            return

        if not allow_apply:
            merge_records.append(self._make_merge_record(
                'Property', prop_name, container_value, child_value, child_value,
                'conflict', reason
            ))
            return

        if not child_has_value or self._is_missing_or_default(prop_name, child_value):
            merge_records.append(self._make_merge_record(
                'Property', prop_name, container_value, child_value, container_value,
                'apply', reason
            ))
            return

        merge_records.append(self._make_merge_record(
            'Property', prop_name, container_value, child_value, child_value,
            'conflict', 'Audio object already has an explicit value; keep audio object value.'
        ))

    def _add_group_property_merge_record(
        self,
        merge_records: List[Dict],
        prop_name: str,
        container_value: Any,
        child_value: Any,
        child_values: Dict[str, Any],
        child_supported_props: Optional[set],
        reason: str,
        allow_apply: bool = True,
        strategy: Optional[str] = None,
    ):
        """Append a group property merge decision with optional domain-specific precedence."""
        if not allow_apply or strategy is None:
            self._add_property_merge_record(
                merge_records, prop_name, container_value, child_value, child_values,
                child_supported_props, reason, allow_apply=allow_apply
            )
            return

        if strategy == 'strictest_playback_limit':
            decision = self._playback_limit_merge_decision(prop_name, container_value, child_value)
        elif strategy == 'highest_priority':
            decision = self._priority_merge_decision(prop_name, container_value, child_value)
        else:
            decision = None

        if decision is None:
            self._add_property_merge_record(
                merge_records, prop_name, container_value, child_value, child_values,
                child_supported_props, reason, allow_apply=allow_apply
            )
            return

        target_value, decision_name, details = decision
        merge_records.append(self._make_merge_record(
            'Property', prop_name, container_value, child_value, target_value,
            decision_name, details
        ))

    def _add_reference_merge_record(
        self,
        merge_records: List[Dict],
        ref_name: str,
        container_value: Any,
        child_value: Any,
        child_supported_refs: Optional[set],
        reason: str,
        allow_apply: bool = True,
        container_id: Optional[str] = None,
    ):
        """Append a reference merge decision when the container reference is relevant."""
        if not self._is_supported_field(ref_name, child_supported_refs):
            return
        target = self._reference_target(container_value)
        if not target:
            return

        current_target = self._reference_target(child_value)
        if current_target == target:
            # The child already points to the same target as the container.
            # This value may be *inherited* from the container rather than
            # explicitly set on the child.  When the audio object is moved out
            # of the container, inherited references are lost.  To be safe,
            # explicitly set the reference so the value survives the move.
            if allow_apply:
                merge_records.append(self._make_merge_record(
                    'Reference', ref_name, container_value, child_value, target,
                    'apply',
                    'Container and audio object share the same reference target; '
                    'explicitly set on audio object to preserve after move.',
                    target_raw=target
                ))
            else:
                merge_records.append(self._make_merge_record(
                    'Reference', ref_name, container_value, child_value, target,
                    'skip', 'Audio object already points to the same reference.'
                ))
            return

        if not allow_apply:
            merge_records.append(self._make_merge_record(
                'Reference', ref_name, container_value, child_value, current_target,
                'conflict', reason
            ))
            return

        if not current_target:
            merge_records.append(self._make_merge_record(
                'Reference', ref_name, container_value, child_value, target,
                'apply', reason,
                target_raw=target
            ))
            return

        # current_target differs from container target.  This typically means the
        # audio object has an explicit reference we should keep as a conflict, but
        # there is one important exception: if the child's reference points to the
        # container object itself (e.g. a MixerInput referencing the container),
        # that reference will become dangling once the container is deleted.  In
        # that scenario we must apply the container's reference target instead.
        container_obj_id = container_id  # the id of the container being removed
        if container_obj_id and current_target == container_obj_id:
            merge_records.append(self._make_merge_record(
                'Reference', ref_name, container_value, child_value, target,
                'apply',
                'Audio object reference points to the container being removed; '
                'update to container reference target.',
                target_raw=target
            ))
            return

        merge_records.append(self._make_merge_record(
            'Reference', ref_name, container_value, child_value, current_target,
            'conflict', 'Audio object already has an explicit reference; keep audio object reference.'
        ))

    def _playback_limit_merge_decision(
        self, prop_name: str, container_value: Any, child_value: Any
    ) -> Optional[Tuple[Any, str, str]]:
        """Return the stricter playback-limit value when one side is safer."""
        if container_value is None or isinstance(container_value, dict):
            return None
        if prop_name == 'IsGlobalLimit':
            if container_value is True and child_value is not True:
                return (
                    container_value,
                    'apply',
                    'Container playback limit is global, which is stricter than per game object.',
                )
            if child_value is True:
                return child_value, 'skip', 'Audio object already uses the stricter global playback limit.'
            return None
        if prop_name == 'MaxSoundPerInstance':
            if not isinstance(container_value, (int, float)):
                return None
            if not isinstance(child_value, (int, float)) or self._is_missing_or_default(prop_name, child_value):
                return (
                    container_value,
                    'apply',
                    'Container has a stricter playback limit and child value is default/missing.',
                )
            if container_value < child_value:
                return container_value, 'apply', 'Container playback limit allows fewer instances, which is stricter.'
            if child_value <= container_value:
                return child_value, 'skip', 'Audio object playback limit is already equally or more strict.'
        return None

    def _priority_merge_decision(
        self, prop_name: str, container_value: Any, child_value: Any
    ) -> Optional[Tuple[Any, str, str]]:
        """Return the higher priority value when one side is better."""
        if prop_name != 'Priority':
            return None
        if not isinstance(container_value, (int, float)):
            return None
        if not isinstance(child_value, (int, float)) or self._is_missing_or_default(prop_name, child_value):
            return container_value, 'apply', 'Container has an explicit priority and child value is default/missing.'
        if container_value > child_value:
            return container_value, 'apply', 'Container priority is higher.'
        if child_value >= container_value:
            return child_value, 'skip', 'Audio object priority is already equally or more high.'
        return None

    def _make_merge_record(
        self,
        field_type: str,
        field_name: str,
        container_value: Any,
        child_value: Any,
        target_value: Any,
        decision: str,
        details: str,
        target_raw: Any = None,
    ) -> Dict[str, Any]:
        """Create one merge decision record for logging and CSV export."""
        return {
            'operation': 'Smart Merge',
            'field_type': field_type,
            'field_name': field_name,
            'container_value': self._format_report_value(container_value),
            'child_value': self._format_report_value(child_value),
            'target_value': self._format_report_value(target_value),
            'target_raw': target_value if target_raw is None else target_raw,
            'decision': decision,
            'details': details,
        }

    def _is_supported_field(self, field_name: str, supported_fields: Optional[set]) -> bool:
        """Return True when field support is unknown or explicitly listed."""
        return supported_fields is None or field_name in supported_fields

    def _has_meaningful_container_value(self, prop_name: str, value: Any) -> bool:
        """Return True when a container property should be considered for merge."""
        if value is None:
            return False
        if isinstance(value, bool):
            return value is True
        if isinstance(value, str):
            return value != ''
        default = self.PROPERTY_DEFAULTS.get(prop_name, None)
        if default is not None and self._values_equal(value, default):
            return False
        return True

    def _is_missing_or_default(self, prop_name: str, value: Any) -> bool:
        """Treat absent, empty, false, or known-default child values as mergeable gaps."""
        if value is None:
            return True
        if isinstance(value, bool):
            return value is False
        if isinstance(value, str):
            return value == ''
        default = self.PROPERTY_DEFAULTS.get(prop_name, None)
        if default is not None:
            return self._values_equal(value, default)
        return False

    def _build_report_rows(
        self, single_child_list: List[Dict], rename_audio: bool, apply_properties: bool
    ) -> List[Dict]:
        """Build detailed rows for the redundant-container CSV report."""
        rows: List[Dict] = []
        for item in single_child_list:
            container = item['container']
            child = item['child']
            parent = item.get('parent') or {}
            event_refs = item.get('event_refs', [])
            base = {
                'container_name': container.get('name', ''),
                'child_name': child.get('name', ''),
                'container_path': container.get('path', ''),
                'child_path': child.get('path', ''),
                'parent_path': parent.get('path', ''),
                'event_ref_count': len(event_refs),
                'guid': container['id'],
            }

            rows.append({
                **base,
                'operation': 'Candidate',
                'field_type': '',
                'field_name': '',
                'container_value': container.get('type', ''),
                'child_value': child.get('type', ''),
                'target_value': '',
                'decision': item.get('status', 'planned'),
                'details': item.get('reason') or item.get('stage') or 'Single Sound promotion.',
            })
            if item.get("status") == "skipped":
                continue

            if rename_audio:
                will_rename = child.get('name') != container.get('name')
                rows.append({
                    **base,
                    'operation': 'Rename Audio Object',
                    'field_type': 'Name',
                    'field_name': 'name',
                    'container_value': container.get('name', ''),
                    'child_value': child.get('name', ''),
                    'target_value': container.get('name', '') if will_rename else child.get('name', ''),
                    'decision': 'apply' if will_rename else 'skip',
                    'details': 'Rename is enabled.' if will_rename else 'Audio object already uses the container name.',
                })

            if apply_properties:
                merge_records = item.get('merge_records')
                if merge_records is None:
                    try:
                        merge_records = self._build_smart_merge_plan(container, child)
                    except Exception as e:
                        merge_records = [{
                            'operation': 'Smart Merge',
                            'field_type': '',
                            'field_name': '',
                            'container_value': '',
                            'child_value': '',
                            'target_value': '',
                            'decision': 'failed',
                            'details': f'Failed to build smart-merge plan: {e}',
                        }]

                visible_records = [
                    record for record in merge_records
                    if record.get('decision') in {'apply', 'applied', 'failed', 'conflict'}
                ]
                if visible_records:
                    for record in visible_records:
                        rows.append({**base, **record})
                else:
                    rows.append({
                        **base,
                        'operation': 'Smart Merge',
                        'field_type': '',
                        'field_name': '',
                        'container_value': '',
                        'child_value': '',
                        'target_value': '',
                        'decision': 'skip',
                        'details': 'No missing/default audio object properties or references need to be filled.',
                    })

            if event_refs:
                rows.append({
                    **base,
                    'operation': 'Update Event References',
                    'field_type': 'Reference',
                    'field_name': 'Action.Target',
                    'container_value': container.get('name', ''),
                    'child_value': child.get('name', ''),
                    'target_value': item.get('new_name', child.get('name', '')),
                    'decision': 'apply',
                    'details': self._format_event_refs(event_refs),
                })

            rows.append(
                {
                    **base,
                    'operation': 'Move/Delete Container',
                    'field_type': 'Hierarchy',
                    'field_name': 'parent',
                    'container_value': container.get('name', ''),
                    'child_value': child.get('name', ''),
                    'target_value': parent.get('name', ''),
                    'decision': 'apply' if parent else 'blocked',
                    'details': (
                        'Move audio object to the container parent, then delete the empty container.'
                        if parent
                        else 'No parent object was found; cleanup will be skipped.'
                    ),
                }
            )

        statuses = {item['container']['id']: item.get('status') for item in single_child_list}
        for row in rows:
            status = statuses[row['guid']]
            if status in ('verified', 'failed', 'cancelled', 'unverified') and row['decision'] == 'apply':
                row['decision'] = 'verified' if status == 'verified' else 'unverified'
        return rows

    def _format_event_refs(self, event_refs: List[Dict]) -> str:
        """Format Event references for one CSV cell."""
        names = []
        for ref in event_refs:
            event_name = ref.get('event_name', '')
            action_name = ref.get('action_name', '')
            names.append(f"{event_name}/{action_name}" if action_name else event_name)
        return '; '.join(name for name in names if name)

    def _format_report_value(self, value: Any) -> str:
        """Format WAAPI values into readable, CSV-safe strings."""
        if value is None:
            return ''
        if isinstance(value, dict):
            return value.get('name') or value.get('path') or value.get('id') or str(value)
        if isinstance(value, list):
            return '; '.join(self._format_report_value(v) for v in value)
        return str(value)

    def _read_field_batch(self, ids, prop_names, ref_names):
        field_names = [name for name in dict.fromkeys([*prop_names, *ref_names])
                       if self._can_use_waapi_accessor(name)]
        if not field_names:
            return {object_key(guid): {} for guid in ids}
        fields = ["id"] + [self._effective_value_accessor(name) for name in field_names]
        rows = by_id(self.safe_call_waapi, self.is_cancelled, ids, fields)
        data = {}
        for guid, row in rows.items():
            values = {}
            for name in field_names:
                found, value = self._extract_return_value(row, name)
                if found:
                    values[name] = value
            # Optional fields vary by object type, but both supported containers
            # and Sound expose Volume. Do not turn an empty response into defaults.
            if not values or ("Volume" in field_names and values.get("Volume") is None):
                raise IncompleteRead(f"Missing effective properties for {guid}.")
            data[guid] = values
        return data

    def _read_fields(self, obj_id: str, prop_names: List[str], ref_names: List[str]) -> Dict[str, Any]:
        return self._read_field_batch([obj_id], prop_names, ref_names)[object_key(obj_id)]

    def _can_use_waapi_accessor(self, field_name: str) -> bool:
        if not field_name or field_name in self.UNSAFE_RETURN_ACCESSOR_FIELDS:
            return False
        first = field_name[0]
        return (first == "_" or first.isalpha()) and all(ch == "_" or ch.isalnum() for ch in field_name)

    def _effective_value_accessor(self, field_name: str) -> str:
        return f"@@{field_name}"

    def _extract_return_value(self, obj_data: Dict[str, Any], field_name: str) -> Tuple[bool, Any]:
        """Extract field value returned as @@Field, @Field, or Field."""
        double_at_name = f"@@{field_name}"
        if double_at_name in obj_data:
            return True, obj_data.get(double_at_name)
        at_name = f"@{field_name}"
        if at_name in obj_data:
            return True, obj_data.get(at_name)
        if field_name in obj_data:
            return True, obj_data.get(field_name)
        return False, None

    def _reference_target(self, value: Any) -> Optional[str]:
        """Resolve a WAAPI reference value into an object id/path/name target."""
        if isinstance(value, dict):
            return value.get('id') or value.get('path') or value.get('name')
        if isinstance(value, str):
            return value
        return None

    def _values_equal(self, left: Any, right: Any) -> bool:
        """Compare WAAPI field values while tolerating equivalent reference dicts."""
        left_ref = self._reference_target(left)
        right_ref = self._reference_target(right)
        if left_ref is not None or right_ref is not None:
            return left_ref == right_ref
        return left == right

    def _get_property_reference_names(self, obj_id: str, obj_type: str) -> Tuple[Optional[set], Optional[set]]:
        """Discover property/reference names supported by an object when available."""
        procedure = self._PROPERTY_REFERENCE_DISCOVERY_PROCEDURE
        if self._property_reference_discovery_supported is False:
            return None, None
        if self._is_wwise_2017():
            self._property_reference_discovery_supported = False
            return None, None
        if self._is_waapi_procedure_marked_unsupported(procedure):
            self._property_reference_discovery_supported = False
            return None, None

        for object_ref in (obj_id, obj_type):
            if not object_ref:
                continue
            result = self.safe_call_waapi(procedure, {"object": object_ref})
            if self._is_waapi_procedure_marked_unsupported(procedure):
                self._property_reference_discovery_supported = False
                return None, None
            if not result:
                continue

            combined = result.get("return")
            if isinstance(combined, list) and combined and all(isinstance(n, str) and n for n in combined):
                supported = {normalize_response_field(n) for n in combined}
                self._property_reference_discovery_supported = True
                return supported, supported
            prop_names = (
                result.get('propertyName') or result.get('propertyNames') or
                result.get('properties') or result.get('property')
            )
            ref_names = (
                result.get('referenceName') or result.get('referenceNames') or
                result.get('references') or result.get('reference')
            )
            prop_set = {normalize_response_field(name) for name in prop_names} if isinstance(prop_names, list) else None
            ref_set = set(ref_names) if isinstance(ref_names, list) else None
            if prop_set is not None or ref_set is not None:
                self._property_reference_discovery_supported = True
                return prop_set, ref_set

        return None, None

    def _is_wwise_2017(self) -> bool:
        version = ''
        if self._context:
            try:
                version = self._context.wwise_version or ''
            except Exception:
                version = ''
        return normalize_year(version) in (None, 2017)

    def _is_waapi_procedure_marked_unsupported(self, procedure: str) -> bool:
        unsupported = getattr(self._waapi_helper, '_unsupported_procedures', None)
        return isinstance(unsupported, set) and procedure in unsupported

    def _show_confirm_dialog(self, single_child_list: List[Dict], rename_audio: bool, apply_properties: bool, page):
        """Show confirm dialog using BaseTool's generic dialog"""
        def do_fix():
            self._execute_cleanup(single_child_list, rename_audio, apply_properties, page)

        def do_export():
            self._export_only(single_child_list, rename_audio, apply_properties, page)

        # Use BaseTool's generic fix_or_export dialog
        self.show_fix_or_export_dialog(
            title=self.t('dialog_result_title', self.t('tool.clean_redundant.name')),
            content=self.t('clean_redundant_export_msg', len(single_child_list)),
            items=single_child_list,
            item_formatter=lambda item: f"{item['container']['name']} -> {item['child']['name']}",
            max_display=10,
            on_fix=do_fix,
            on_export=do_export,
            page=page
        )

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects"""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects)-10)}", page)

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
