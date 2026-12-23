"""Check Mono Audio Files."""
from collections import Counter
from pathlib import Path
from typing import Optional, List, Dict, Callable, Any

from ..audio_source_scan import live_sources, measure_sources
from ..check_streaming.planning import object_key
from ..wwu_request import validate_request
from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult


@register_tool(
    tool_id="check_mono",
    display_name='tool.check_mono.name',
    description='tool.check_mono.desc',
    help_key='tool.check_mono.help',
    category='smart_detect',
    order=107,
    icon="resources/icons/speaker.svg",
    icon_theme_aware=True,
)
class CheckMonoTool(BaseTool):
    """Check and convert mono/stereo audio"""

    _auto_fix_text_key = 'check_mono_auto_convert_by_standard'
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = False
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = True
    _cli_requires_filesystem = True

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        params = super().build_params_from_gui(page)
        channels_idx = 0
        if hasattr(self, "_param_target_channels") and self._param_target_channels is not None:
            channels_idx = int(self._param_target_channels.currentIndex())
        mode_idx = 0
        if hasattr(self, "_param_convert_mode") and self._param_convert_mode is not None:
            mode_idx = int(self._param_convert_mode.currentIndex())
        modes = ["downmix", "left", "right"]
        params["tool_params"] = {
            "target_channels": 1 if channels_idx == 0 else 2,
            "convert_mode": modes[mode_idx] if 0 <= mode_idx < len(modes) else "downmix",
            "include_descendants": True,
        }
        return params

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the channel check in CLI/headless mode. Fix converts WAV files, not the Wwise project."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        target_channels = int(tool_params.get("target_channels", 1))
        convert_mode = str(tool_params.get("convert_mode", "downmix"))
        include_descendants = bool(tool_params.get("include_descendants", True))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))
        target = self._target_from_params(params, tool_params)
        self._current_cli_target = target
        if tool_params.get("recover_wav") and behavior.get("backend") != "wwu":
            from .recovery import run_recovery
            try:
                return run_recovery(self, params, context)
            except (OSError, ValueError) as exc:
                return ToolResult(False, str(exc))

        target_label = self.t('check_mono_target_mono') if target_channels == 1 else self.t('check_mono_target_stereo')
        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('check_mono_title')), None)
        self.log("=" * 50, None)

        if behavior.get("backend") == "wwu":
            from ..check_streaming.transaction import TransactionError
            from .offline import saved_session
            result = None
            try:
                with saved_session(params, context, self.is_cancelled) as session:
                    if tool_params.get("recover_wav"):
                        result = session.recover()
                    else:
                        result = self._run_core(session.sources(), len(set(session.ids)),
                                                target_channels=target_channels, convert_mode=convert_mode,
                                                target_label=target_label, apply_fix=apply_fix, context=context,
                                                page=None, offline=session)
                return result
            except (ValueError, OSError, TransactionError) as exc:
                # A closing inventory check can detect the very edit that
                # caused rollback. Retain each outcome and backup location.
                if apply_fix and result is not None:
                    result.success = False
                    result.message += f" Final saved-project verification failed. {exc}"
                    return result
                return ToolResult(False, str(exc))

        try:
            target_objects = self._resolve_target_objects(target)
        except ValueError as exc:
            return self._result(str(exc), [], can_fix=False, success=False)
        if target["mode"] == "ids" and {object_key(g) for g in target.get("ids", [])} != {
            object_key(row.get("id")) for row in target_objects
        }:
            return self._result("Incomplete target ID response.", [], can_fix=False, success=False)
        if not target_objects:
            self.log(self.t('no_selection'), None)
            return self._result("No target objects found.", [], can_fix=False)

        self._print_selected(target_objects, None)
        try:
            # Project resolution already returned the hierarchy's descendants.
            sounds = self._find_sounds(target_objects, include_descendants and target["mode"] != "project")
        except (InterruptedError, ValueError) as exc:
            return self._result(str(exc), [], can_fix=False, success=False)
        if not sounds:
            self.log(f"\n{self.t('no_found', 'Sound')}", None)
            return self._result("No Sound objects found in target scope.", [], can_fix=False)

        self.log(self.t('check_mono_found_sounds', len(sounds)), None)
        return self._run_core(
            live_sources(self, sounds), len(sounds),
            target_channels=target_channels,
            convert_mode=convert_mode,
            target_label=target_label,
            apply_fix=apply_fix,
            context=context,
            page=None,
        )

    def get_cli_write_recipe(self) -> str:
        return ("Convert WAV originals to mono once per file and keep backups. For WWU use project_file, "
                "explicit target.ids for every owning Sound and a closed project. Preview and supply "
                "behavior.plan_id (WAAPI uses behavior.live_plan_id) with --apply. For an interrupted "
                "batch set tool_params.recover_wav=true and only project_file for WWU. List pending Sound "
                "IDs with target.mode=project, then preview exactly those target.ids and approve as above.")

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["behavior"]["properties"].pop("recover", None)
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Check Mono options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "Saved Wwise project. Offline conversion edits only WAV originals.",
                },
                "recover_wav": {
                    "type": "boolean",
                    "description": (
                        "Recover a pending WAV conversion. List Sound IDs with target.mode=project. Preview all"
                        " listed target.ids, then use behavior.plan_id (WWU) or behavior.live_plan_id (WAAPI) with"
                        " --apply."
                    ),
                },
                "target_channels": {
                    "type": "integer",
                    "enum": [1, 2],
                    "default": 1,
                    "description": (
                        "Expected channel count. 1 = mono, 2 = stereo. Only conversion to mono is supported."
                    ),
                },
                "convert_mode": {
                    "type": "string",
                    "enum": ["downmix", "left", "right"],
                    "default": "downmix",
                    "description": (
                        "Convert each distinct supported PCM/float WAV once. Keep a verified .bak beside each"
                        " original. Unknown metadata blocks the batch."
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
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        if "recover_wav" in tool_params and type(tool_params["recover_wav"]) is not bool:
            return False, "tool_params.recover_wav must be a boolean."
        offline = isinstance(params.get("behavior"), dict) and params["behavior"].get("backend") == "wwu"
        if tool_params.get("recover_wav") and not offline:
            target, behavior = params.get("target"), params.get("behavior", {})
            if (not isinstance(target, dict) or not isinstance(behavior, dict)
                    or behavior.get("backend", "waapi") != "waapi" or set(tool_params) != {"recover_wav"}
                    or "selected_ids" in behavior or "recover" in behavior or "plan_id" in behavior):
                return False, "WAV recovery requires WAAPI, an explicit target and only tool_params.recover_wav."
            if target == {"mode": "project"} and not behavior.get("apply_fix"):
                return True, ""
            if (target.get("mode") != "ids" or set(target) != {"mode", "ids"}
                    or not isinstance(target.get("ids"), list) or not target["ids"]
                    or any(not isinstance(key, str) or not key.strip() for key in target["ids"])):
                return False, "WAV recovery needs the exact pending Sound IDs. List them with target.mode=project."
            if behavior.get("apply_fix") and not behavior.get("live_plan_id"):
                return False, "Preview WAV recovery first and supply behavior.live_plan_id with --apply."
            return True, ""
        target_channels = tool_params.get("target_channels")
        if "target_channels" in tool_params:
            if (
                isinstance(target_channels, bool)
                or not isinstance(target_channels, int)
                or target_channels not in (1, 2)
            ):
                return False, "tool_params.target_channels must be 1 or 2."
        convert_mode = tool_params.get("convert_mode")
        if "convert_mode" in tool_params and convert_mode not in ("downmix", "left", "right"):
            return False, "tool_params.convert_mode must be one of: downmix, left, right."
        if "include_descendants" in tool_params and not isinstance(tool_params["include_descendants"], bool):
            return False, "tool_params.include_descendants must be a boolean."
        scope = tool_params.get("scope")
        if scope is not None and scope not in {"selection", "project"}:
            return False, "tool_params.scope must be either 'selection' or 'project'."
        if offline:
            from .offline import validate_offline
            return validate_offline(params)
        return validate_request(params, can_write=False)

    def _run_core(
        self,
        source_groups,
        total: int,
        *,
        target_channels: int,
        convert_mode: str,
        target_label: str,
        apply_fix: bool,
        context,
        page,
        offline=None,
    ) -> ToolResult:
        from watt.core.audio_utils import get_wav_channels
        scan = measure_sources(self, source_groups, total, page, lambda path: get_wav_channels(path) or None,
                               "channels", lambda channels: channels == target_channels)
        plan = scan.plan(
            offline.refs.path if offline else None, target_channels=target_channels, convert_mode=convert_mode
        )
        issues = scan.mismatched + scan.skipped
        if scan.cancelled:
            return self._result("Operation cancelled.", issues, can_fix=False, success=False, plan=plan)

        self._display_results(scan.matched, scan.mismatched, scan.skipped, target_label, page)
        if offline and scan.mismatched:
            from .impact import describe_impact
            plan["impact"] = describe_impact(offline.refs, plan["coverage"])
        if apply_fix and target_channels != 1 and issues:
            return self._result(
                "Only conversion to mono is supported.", issues, can_fix=False, success=False, plan=plan
            )
        convertible_list = [item for item in scan.mismatched if item['channels'] > 1]
        can_convert_to_mono = target_channels == 1 and bool(convertible_list)
        if apply_fix and offline and not can_convert_to_mono:
            return self._result(
                "No eligible WAVs remain. Preview again.", issues, can_fix=False, success=False, plan=plan
            )
        if apply_fix and not offline and target_channels == 1:
            policy = getattr(context, "permission_policy", None)
            if policy is None:
                return self._result("Filesystem permission required.", issues, can_fix=False, success=False, plan=plan)
            policy.require_filesystem("This tool converts WAV files on disk.")
        files = []
        if can_convert_to_mono:
            try:
                files = self._conversion_files(convertible_list)
            except InterruptedError:
                return self._result("Operation cancelled.", issues, can_fix=False, success=False, plan=plan)
            plan["files"] = files
            if offline:
                offline.prepare_conversion(plan)
        blocked = [row for row in files if row["status"] == "blocked"]
        incomplete = [row for row in scan.skipped if row["reason"] not in ("plugin_source", "no_audio_sources")]
        if target_channels == 1 and (blocked or incomplete):
            reason = (blocked or incomplete)[0]["reason"]
            message = (
                f"Conversion blocked. {len(blocked)} unsupported file(s), {len(incomplete)} unreadable source(s)."
                f" {reason}"
            )
            self.log(message, page)
            return self._result(message, issues, can_fix=False, success=not apply_fix, plan=plan)

        project = None
        if offline and can_convert_to_mono:
            offline.bind(plan)
            project = offline.project
        elif apply_fix and can_convert_to_mono and (self._waapi_helper or self._live_approval):
            from .recovery import current_project
            try:
                project = current_project(self)
            except ValueError as exc:
                return self._result(str(exc), issues, can_fix=False, success=False, plan=plan)
        if not offline and target_channels == 1:
            # A cache hit during confirmation does not change the approved operation.
            self.verify_live_plan({key: value for key, value in plan.items() if key != "wav_cache"})
        if apply_fix and can_convert_to_mono:
            from watt.core.mono_wav import convert_batch

            self.log(self.t("check_mono_start_convert", convert_mode), page)
            try:
                convert_batch(files, convert_mode, self.is_cancelled, project=project,
                              verify_project=offline.verify_project if offline else None)
            except Exception as exc:
                for row in files:
                    if row["status"] == "planned":
                        row.update(status="aborted", reason=str(exc))
                counts = Counter(row["status"] for row in files)
                message = (f"Conversion stopped. {counts['failed']} failed, {counts['rolled_back']} rolled back, "
                           f"{counts['cancelled'] + counts['aborted']} cancelled or aborted, "
                           f"{counts['manual_recovery']} need manual recovery. {exc}")
                success = False
            else:
                message = f"Converted {len(files)} WAV file(s) for {len(convertible_list)} source(s), 0 failed."
                self.log(self.t("check_mono_reimport_hint"), page)
                success = True
            plan["conversion_summary"] = dict(Counter(row["status"] for row in files))
            coverage = [r for r in plan["coverage"] if r["status"] == "mismatched"]
            for row in files:
                for link in row["sources"]:
                    convertible_list[link["index"]]["reason"] = row["status"]
                    coverage[link["index"]]["conversion"] = row["status"]
                self.log(f"{row['filepath']}: {row['status']} {row.get('reason', '')} {row.get('backup', '')}", page)
            return self._result(message, issues, can_fix=False, success=success, plan=plan)

        if files:
            message = (
                f"{len(convertible_list)} source(s) refer to {len(files)} WAV file(s) to convert. Backups will be"
                " kept beside the originals."
            )
        elif issues:
            message = f"Found {len(issues)} channel issue(s)."
        else:
            message = "No channel issues found."
        if "impact" in plan:
            summary = plan["impact"]["summary"]
            message += (
                f" {summary['shared_files']} shared WAV file(s), {summary['outside_owners']} "
                "owner(s) outside the selected Sound IDs. See plan.impact for possible Event and Bank references."
            )
        return self._result(message, issues, can_fix=can_convert_to_mono, plan=plan)

    def _result(self, message: str, items: List[Dict], *, can_fix: bool, success: bool = True, plan=None) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=self._report_headers(),
            row_func=self._issue_row,
            filename_base="ChannelCheck_Report",
            can_fix=can_fix,
            plan=plan,
        )

    def _report_headers(self) -> List[str]:
        return [
            self.t('check_mono_header_name'),
            self.t('check_mono_header_channels'),
            self.t('check_mono_header_path'),
            self.t('check_mono_header_status'),
        ]

    def _issue_row(self, item: Dict) -> List[str]:
        return [item['obj']['name'], str(item.get('channels', '-')),
                item.get('filepath') or item['obj'].get('path', ''), item.get('reason') or 'mismatched']

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            scope = tool_params.get("scope", "selection")
            target = {"mode": "project"} if scope == "project" else {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        from watt.tools.live_targets import resolve_live_targets
        return resolve_live_targets(self, target)

    def _find_sounds(self, selected: List[Dict], include_descendants: bool = True) -> List[Dict]:
        from watt.tools.live_targets import sounds
        return sounds(self, selected, include_descendants)

    def _conversion_files(self, sources):
        """One physical write per file, retaining each Sound and AudioFileSource."""
        from watt.core.mono_wav import inspect_wav

        files = {}
        for index, item in enumerate(sources):
            if self.is_cancelled():
                raise InterruptedError("Operation cancelled.")
            path = Path(item["filepath"])
            key = path
            try:
                if path.is_symlink():
                    raise ValueError("Refusing to replace a WAV symlink.")
                path = path.resolve()
                info = path.stat()
                key = (info.st_dev, info.st_ino) if info.st_ino else path
                if key not in files:
                    record = inspect_wav(path, self.is_cancelled)
                    files[key] = dict(record, status="planned", sources=[])
                if files[key].get("channels", item["channels"]) != item["channels"]:
                    raise ValueError("WAV channel count changed during scan.")
            except InterruptedError:
                raise
            except Exception as exc:
                files.setdefault(key, dict(filepath=str(path), sources=[])).update(status="blocked", reason=str(exc))
            row = files[key]
            if row["status"] == "blocked":
                item["reason"] = row["reason"]
            row["sources"].append(dict(index=index, sound_guid=object_key(item["obj"]["id"]),
                                       source_guid=item["source_guid"]))
        return list(files.values())

    def _display_results(self, matched_list: List[Dict], mismatched_list: List[Dict],
                         no_source_list: List[Dict], target_label: str, page):
        """Display check results"""
        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_mono_matched', target_label, len(matched_list)), page)
        for item in matched_list:
            self.log(self.t('check_mono_matched_item', item['obj']['name'], item['channels']), page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_mono_mismatched', target_label, len(mismatched_list)), page)
        for item in mismatched_list:
            self.log(self.t('check_mono_mismatched_item', item['obj']['name'], item['channels']), page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_mono_no_source', len(no_source_list)), page)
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
