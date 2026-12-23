"""
Check Streaming Settings
"""
from pathlib import Path
from typing import Optional, List, Dict, Callable, Any, Tuple

from watt.core.waapi_compat import normalize_response_field

from ..registry import register_tool
from ..base_tool import BaseTool
from ..live_properties import PropertyReadError, check_scope, write_once
from ..utils import ToolResult, finish_undo_group, report_undo_failure
from ..threading import ToolExecutionError
from ..wwu_request import validate_request
from .planning import (
    EvidenceError, SoundFact, STREAMING, ZERO_LATENCY, canonical_guid, longest_source,
    object_key, plan_streaming,
)
from . import wwu_apply
from .transaction import TransactionError


_LIVE_BATCH_SIZE = 200


def _streaming_value(row, name):
    """Accept only unambiguous direct properties, including raw 2017 aliases."""
    values = [value for key, value in row.items() if normalize_response_field(key) == "@" + name]
    if not values:
        return None, "missing_property"
    if any(type(value) not in (bool, int) or value not in (0, 1) for value in values):
        return None, "invalid_property"
    if len(set(values)) != 1:
        return None, "conflicting_property"
    return bool(values[0]), ""


@register_tool(
    tool_id="check_streaming",
    display_name='tool.check_streaming.name',
    description='tool.check_streaming.desc',
    help_key='tool.check_streaming.help',
    category='smart_detect',
    order=104,
    icon="resources/icons/stream.svg",
    icon_theme_aware=True,
)
class CheckStreamingTool(BaseTool):
    """Check streaming settings"""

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

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        params = super().build_params_from_gui(page)
        tool_params = params.setdefault("tool_params", {})
        tool_params["output_all"] = bool(self._context and self._context.output_all)
        return params

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Preview the saved project or check and optionally fix the open project."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        threshold = float(tool_params.get("threshold", 5))
        check_zerolatency = bool(tool_params.get("check_zerolatency", True))
        output_all = bool(tool_params.get("output_all", False))
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))
        backend = behavior.get("backend", "waapi")

        policy = getattr(context, "permission_policy", None)
        if apply_fix and backend == "wwu" and policy is None:
            return ToolResult(False, "WWU writes require confirmed write and filesystem permissions.")
        if apply_fix and policy:
            policy.require_write(
                "This tool sets IsStreamingEnabled / IsZeroLatency on Sound objects."
            )
            if backend == "wwu":
                policy.require_filesystem("The WWU transaction writes project files and its recovery journal.")

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('check_streaming_title')), None)
        self.log("=" * 50, None)
        self.log(self.t('check_streaming_threshold', threshold), None)
        self.log(self.t("check_streaming_scope_" + backend), None)
        if check_zerolatency:
            self.log(self.t('check_streaming_check_zerolatency'), None)

        target = self._target_from_params(params, tool_params)
        options = dict(threshold=threshold, check_zerolatency=check_zerolatency,
                       output_all=output_all, apply_fix=apply_fix)
        event_actions = tool_params.get("event_actions", "off")
        if event_actions != "off":
            return self._preview_events(target, tool_params, event_actions, backend, options)
        if backend == "wwu":
            # Give the transaction the supplied path so its link checks see the full path.
            project = Path(tool_params["project_file"]).absolute()
            try:
                if behavior.get("recover"):
                    recovery = wwu_apply.recover(project)
                    message = f"WWU recovery: {recovery['status']} ({recovery['files']} files)."
                    return ToolResult(True, message, plan={"backend": "wwu", "project_file": str(project),
                                                           "recovery": recovery})
                ids = [canonical_guid(v) for v in target["ids"]]

                def snapshot():
                    return wwu_apply.read_snapshot(
                        project.resolve(), ids, threshold, check_zerolatency, self.is_cancelled
                    )

                preview = (wwu_apply.apply(project, behavior["plan_id"], snapshot, self.is_cancelled)
                           if apply_fix else snapshot())
            except TransactionError as error:
                return ToolResult(False, str(error), plan=error.as_plan(project))
            except (OSError, ValueError, RuntimeError) as error:
                return ToolResult(False, str(error))
            result = self._run_plan(preview.plan, preview.facts, output_all, False, None)
            result.plan = preview.plan
            if apply_fix:
                verification = preview.plan["verification"]
                result.success = True
                result.can_fix = False
                result.message = self.t("check_streaming_wwu_verified", verification["changes_verified"],
                                        verification["work_units_written"])
                self.log(result.message, None)
            return result

        try:
            selected = self._resolve_target_objects(target)
            selected = check_scope(target, selected, allow_missing_ids=not apply_fix)
        except (EvidenceError, PropertyReadError) as error:
            return ToolResult(False, str(error))
        self._print_selected(selected, None)
        sounds, unreadable = self._find_sounds(selected, None)
        self.log(f"\n{self.t('found_count', len(sounds), 'Sound')}", None)
        if target["mode"] == "ids":
            resolved = {object_key(obj["id"]) for obj in selected}
            for guid in dict.fromkeys(object_key(v) for v in target.get("ids", [])):
                if guid not in resolved:
                    unreadable.append(SoundFact({"id": guid, "name": guid}, reason="object_not_found"))
        return self._run_core(sounds, skipped=unreadable, **options)

    def _preview_events(self, target, tool_params, event_actions, backend, options):
        """Follow references for diagnosis only. Writing uses the explicit Sound workflow."""
        try:
            if backend == "wwu":
                from ..wwu_index import ACTOR, EVENTS, open_index
                from .event_wwu import read_event_scope
                from .wwu import read_wwu_facts

                project = Path(tool_params["project_file"]).absolute()
                with open_index(project, [ACTOR, EVENTS], self.is_cancelled) as index:
                    ids, scope = read_event_scope(project, target["ids"], event_actions, self.is_cancelled, index=index)
                    facts = read_wwu_facts(project, ids, options["check_zerolatency"], self.is_cancelled,
                                           index=index) if ids else []
                result = self._evaluate(facts, backend=backend, project_file=str(project), **options)
                result.plan["index"] = index.stats
            else:
                from .event_live import read_live_event_scope

                sounds, scope = read_live_event_scope(self, target, event_actions)
                result = self._run_core(sounds, **options)
        except (EvidenceError, ToolExecutionError, OSError, ValueError, RuntimeError) as exc:
            return ToolResult(False, str(exc))
        result.can_fix = False
        scope["filter"] = event_actions
        result.plan["event_scope"] = scope
        result.plan["read_only"] = True
        unresolved = [ref for ref in scope["references"] if ref["status"] in {"unknown", "dangling"}]
        summary = self.t("check_streaming_event_summary", scope["event_count"], scope["action_count"],
                         scope["unique_target_count"], scope["sound_count"], len(unresolved))
        self.log(summary, None)
        for ref in unresolved:
            self.log(f"{ref['event_name']} → {ref['target_name']} {ref['target_id']} ({ref['reason']})", None)
        result.message = f"{summary} {result.message}"
        return result

    def get_cli_write_recipe(self) -> str:
        return ("Event scopes (event_actions=all or play) are read-only on both backends. "
                "Review plan.event_scope.references, then preview explicit Sound IDs with event_actions=off. "
                + super().get_cli_write_recipe())

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Check Streaming options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": (
                        "Saved .wproj from a verified Wwise build. Supply Sound GUIDs or, in Event mode, Event or"
                        " folder GUIDs."
                    ),
                },
                "event_actions": {
                    "type": "string",
                    "enum": ["off", "all", "play"],
                    "default": "off",
                    "description": (
                        "Read-only Event scope. Follow all Action targets or only Play from Events and folders."
                    ),
                },
                "threshold": {
                    "type": "number",
                    "default": 5,
                    "minimum": 0,
                    "maximum": 999,
                    "description": "Minimum WAV duration in seconds. Sounds shorter than this are skipped.",
                },
                "check_zerolatency": {
                    "type": "boolean",
                    "default": True,
                    "description": "Also require IsZeroLatency on sounds at or above the duration threshold.",
                },
                "output_all": {
                    "type": "boolean",
                    "default": False,
                    "description": "Log correctly configured sounds as well as issues.",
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
        if "threshold" in tool_params:
            threshold = tool_params["threshold"]
            if not isinstance(threshold, (int, float)) or isinstance(threshold, bool):
                return False, "tool_params.threshold must be a number."
            if not 0 <= threshold <= 999:
                return False, "tool_params.threshold must be between 0 and 999 seconds."
        if "check_zerolatency" in tool_params and not isinstance(tool_params["check_zerolatency"], bool):
            return False, "tool_params.check_zerolatency must be a boolean."
        if "output_all" in tool_params and not isinstance(tool_params["output_all"], bool):
            return False, "tool_params.output_all must be a boolean."
        event_actions = tool_params.get("event_actions", "off")
        if event_actions not in ("off", "all", "play"):
            return False, "tool_params.event_actions must be off, all or play."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict):
            return False, "behavior must be a JSON object."
        if event_actions != "off" and (behavior.get("apply_fix") or behavior.get("dry_run") is False
                                       or "recover" in behavior or "plan_id" in behavior):
            return False, "Event scope is read-only. Preview explicit Sound GUIDs before applying changes."
        return validate_request(params, can_write=True)

    def _run_core(self, sounds: List[Dict], *, threshold: float, check_zerolatency: bool = True,
                  output_all: bool = False, apply_fix: bool = False, page=None, skipped=()) -> ToolResult:
        """Check an already resolved list of Sounds, including calls from Smart Review Suite."""
        facts = self._read_live_facts(sounds, check_zerolatency, page)
        facts.extend(skipped)
        return self._evaluate(
            facts,
            backend="waapi",
            project_file=getattr(self._context, "project_file_path", "") or "",
            threshold=threshold,
            check_zerolatency=check_zerolatency,
            output_all=output_all,
            apply_fix=apply_fix,
            page=page,
        )

    def _evaluate(
        self, facts, *, backend, project_file, threshold, check_zerolatency, output_all, apply_fix, page=None
    ):
        plan = plan_streaming(facts, threshold=threshold, check_zerolatency=check_zerolatency,
                              backend=backend, project_file=project_file)
        result = self._run_plan(plan, facts, output_all, apply_fix, page)
        result.plan = plan
        return report_undo_failure(result, plan)

    def _run_plan(self, plan, facts, output_all, apply_fix, page):
        check_zerolatency = plan["check_zerolatency"]
        by_guid = {object_key(fact.obj["id"]): fact for fact in facts}
        groups = {"skipped": [], "below_threshold": [], "correct": []}
        changes = {STREAMING: [], ZERO_LATENCY: []}
        for row in plan["coverage"]:
            if row["status"] in groups:
                groups[row["status"]].append({"obj": by_guid[row["guid"]].obj, **row})
        for change in plan["changes"]:
            fact = by_guid[change["guid"]]
            name = change["property"]
            attribute = "is_streaming" if name == STREAMING else "is_zerolatency"
            changes[name].append({"obj": fact.obj, "duration": fact.duration, "path": fact.obj.get("path", ""),
                                  attribute: change["old_value"]})

        needs_streaming = changes[STREAMING]
        needs_latency = changes[ZERO_LATENCY]
        issues = self._combine_issues(needs_streaming, needs_latency, check_zerolatency)
        if self.is_cancelled():
            return self._streaming_result("Operation cancelled.", issues, check_zerolatency,
                                          can_fix=False, success=False)
        self._display_results(groups["skipped"], groups["below_threshold"], groups["correct"],
                              needs_streaming, needs_latency, plan["threshold"], check_zerolatency,
                              output_all, page)
        self.update_progress(0, 0, page)
        self.verify_live_plan(plan)
        if not issues:
            if groups["skipped"]:
                message = self.t("check_streaming_no_changes_skipped", len(groups["skipped"]))
            elif not facts:
                message = "No Sound objects found in target scope."
            else:
                message = self.t("check_streaming_no_issue")
            return self._streaming_result(message, [], check_zerolatency, can_fix=False)

        if not apply_fix:
            message = f"Dry run: {len(issues)} streaming configuration issue(s)."
            return self._streaming_result(message, issues, check_zerolatency, can_fix=True)

        verification = plan["verification"] = {}
        total_fixed, total_failed = self._apply_streaming_fix(
            needs_streaming, needs_latency, self._get_property_name(STREAMING),
            self._get_property_name(ZERO_LATENCY), check_zerolatency, page,
            verification=verification, outcome=plan,
        )
        for issue, detail in zip(issues, verification["details"]):
            issue.update(detail)
        # The table groups issues by property. Keep the evidence in dry-run order.
        by_change = {(d["guid"], d["property"]): d for d in verification["details"]}
        verification["details"] = [by_change[c["guid"], c["property"]] for c in plan["changes"]]
        message = self.t("check_streaming_fix_result", total_fixed, total_failed, len(issues))
        if verification["unverified"]:
            message += " " + self.t("check_streaming_unverified", verification["unverified"])
        cancelled = self.is_cancelled() or verification["cancelled"] > 0
        if cancelled:
            message = f"{self.t('task_cancelled').strip()} {message}"
        self.log(message, page)
        return self._streaming_result(message, issues, check_zerolatency, can_fix=False,
                                      success=not cancelled and total_fixed == len(issues))

    def _read_live_facts(self, sounds, check_zerolatency, page):
        from ..audio_source_scan import batch_live_data

        required = (STREAMING, ZERO_LATENCY) if check_zerolatency else (STREAMING,)
        fields = ["id", "name", "path", *("@" + self._get_property_name(p) for p in required)]
        filepath_prop = self._get_property_name("originalFilePath")
        facts = []
        batch_size = _LIVE_BATCH_SIZE
        for index, sound in enumerate(sounds):
            if self.is_cancelled():
                break
            if index % batch_size == 0:
                try:
                    batch, _ = batch_live_data(self, sounds[index:index + batch_size], fields, filepath_prop)
                except InterruptedError:
                    break
            self.update_progress(index + 1, len(sounds), page)
            fact = SoundFact(sound.copy())
            facts.append(fact)
            key = object_key(sound["id"])
            data, sources = batch.get(key, (None, None))
            if data is None:
                response = self.safe_call_waapi(
                    "ak.wwise.core.object.get", {"from": {"id": [sound["id"]]}, "options": {"return": fields}}
                )
                rows = response.get("return") if isinstance(response, dict) else None
                if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                        or object_key(rows[0].get("id", "")) != key):
                    fact.reason = "object_read_failed"
                    continue
                data = rows[0]
            fact.obj.update({key: data[key] for key in ("name", "path") if key in data})
            for name in required:
                value, reason = _streaming_value(data, name)
                if value is not None:
                    fact.properties[name] = value
                elif reason != "missing_property":
                    fact.reason = f"{reason}: {name}"
            try:
                fact.duration = (self._duration_from_sources(sources) if sources is not None
                                 else self._get_sound_duration(sound["id"], filepath_prop, page))
            except EvidenceError as error:
                fact.reason = str(error)
        return facts

    def _find_sounds(self, selected: List[Dict], page) -> Tuple[List[Dict], List[SoundFact]]:
        """Keep incomplete descendant queries visible alongside any resolved Sounds."""
        sounds = []
        unreadable = {}
        for obj in selected:
            if obj.get('type') == 'Sound':
                sounds.append(obj)
                continue

            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [obj['id']]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": ["id", "name", "type", "path"]}
                }
            )
            descendants = result.get("return") if isinstance(result, dict) else None
            if not isinstance(descendants, list) or any(not isinstance(o, dict) or not o.get("type")
                                                        or not o.get("id") for o in descendants):
                unreadable[object_key(obj["id"])] = SoundFact(obj, reason="descendants_query_failed")
                continue
            sounds.extend(child for child in descendants if child.get("type") == "Sound")

        unique = {}
        for sound in sounds:
            unique.setdefault(object_key(sound["id"]), sound)
        return list(unique.values()), list(unreadable.values())

    def _get_sound_duration(self, sound_id: str, filepath_prop: str, page) -> float:
        """Read all WAV sources. A partial maximum cannot establish the Sound's duration."""
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {"from": {"id": [sound_id]}, "transform": [{"select": ["children"]}],
             "options": {"return": ["id", "type", "name", filepath_prop]}},
        )
        if not isinstance(result, dict) or not isinstance(result.get("return"), list):
            raise EvidenceError("source_query_failed")
        return self._duration_from_sources(result["return"])

    @staticmethod
    def _duration_from_sources(sources):
        if any(not isinstance(source, dict) or not source.get("type") for source in sources):
            raise EvidenceError("source_query_failed")
        if any(source.get("type") == "SourcePlugin" for source in sources):
            raise EvidenceError("plugin_source")
        return longest_source(source.get("originalFilePath") for source in sources
                              if source.get("type") == "AudioFileSource")

    def _execute_fix(self, needs_fix_streaming: List[Dict], needs_fix_zerolatency: List[Dict],
                    streaming_prop: str, zerolatency_prop: str, check_zerolatency: bool, page):
        """Execute fix for streaming settings"""
        verification = {}
        total_fixed, total_failed = self._apply_streaming_fix(
            needs_fix_streaming, needs_fix_zerolatency,
            streaming_prop, zerolatency_prop, check_zerolatency, page,
            verification=verification,
        )

        all_issues = self._combine_issues(needs_fix_streaming, needs_fix_zerolatency, check_zerolatency)
        total_issues = len(all_issues)

        message = self.t('check_streaming_fix_result', total_fixed, total_failed, total_issues)
        if verification["unverified"]:
            message += " " + self.t("check_streaming_unverified", verification["unverified"])
        self.show_confirm_dialog(
            title=self.t('dialog_result_title', self.t('tool.check_streaming.name')),
            content=message,
            buttons=[{'key': 'ok', 'text': self.t('btn_confirm'), 'primary': True}],
            page=page
        )

    def _apply_streaming_fix(
        self,
        needs_fix_streaming: List[Dict],
        needs_fix_zerolatency: List[Dict],
        streaming_prop: str,
        zerolatency_prop: str,
        check_zerolatency: bool,
        page,
        *,
        verification=None,
        outcome=None,
    ) -> Tuple[int, int]:
        """Verify each attempted write on its Sound, including calls with lost replies."""
        self.log(f"\n{self.t('check_streaming_start_fix')}", page)
        properties = [(STREAMING, streaming_prop, needs_fix_streaming)]
        if check_zerolatency:
            properties.append((ZERO_LATENCY, zerolatency_prop, needs_fix_zerolatency))
        fields = ["id", *("@" + wire for _, wire, _ in properties)]
        # Preserve _combine_issues order in the report, but read both properties
        # together and bound the number of unverified writes on cancellation.
        details = []
        grouped = {}
        for name, wire, items in properties:
            for item in items:
                obj = item["obj"]
                guid = object_key(obj["id"])
                detail = dict(guid=guid, property=name, status="cancelled",
                              reason="cancelled_before_write", actual_value=None)
                details.append(detail)
                grouped.setdefault(guid, []).append((obj, wire, detail))

        keys = list(grouped)
        attempted = 0
        undo_helper = self.begin_undo_group("Fix Streaming Settings")
        try:
            for start in range(0, len(keys), _LIVE_BATCH_SIZE):
                if self.is_cancelled():
                    break
                pending = []
                batch = (op for key in keys[start:start + _LIVE_BATCH_SIZE] for op in grouped[key])
                for obj, wire, detail in batch:
                    if self.is_cancelled():
                        break
                    self.update_progress(attempted + 1, len(details), page)
                    if self.is_cancelled():
                        break
                    attempted += 1
                    write_once(self, "ak.wwise.core.object.setProperty", {
                        "object": obj["id"], "property": wire, "value": True,
                    }, detail)
                    pending.append((obj, detail))
                if pending:
                    self._verify_streaming_batch(pending, fields, page)
        finally:
            finish_undo_group(undo_helper, "Fix Streaming Settings", outcome)

        fixed = sum(d["status"] == "verified" for d in details)
        failed = sum(d["status"] == "failed" for d in details)
        if verification is not None:
            verification.update(changes_verified=fixed, failed=failed, cancelled=len(details) - attempted,
                                unverified=attempted - fixed - failed, details=details)
        return fixed, failed

    def _verify_streaming_batch(self, pending, fields, page):
        ids = {detail["guid"]: obj["id"] for obj, detail in pending}
        rows = {key: [] for key in ids}
        failure = "cancelled_before_readback"
        if not self.is_cancelled():
            try:
                result = self.safe_call_waapi("ak.wwise.core.object.get", {
                    "from": {"id": list(ids.values())}, "options": {"return": fields},
                })
                if not isinstance(result, dict) or "error" in result or not isinstance(result.get("return"), list):
                    raise ValueError("invalid object.get response")
                for row in result["return"]:
                    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                        raise ValueError("invalid object.get row")
                    key = object_key(row["id"])
                    if key not in rows:
                        raise ValueError(f"unexpected Sound: {key}")
                    rows[key].append(row)
                failure = ""
            except Exception as exc:
                failure = f"readback_failed: {exc}"
            if self.is_cancelled():
                failure = "cancelled_during_readback"

        for obj, detail in pending:
            matches = rows[detail["guid"]]
            actual, reason = None, failure
            if not reason:
                if len(matches) != 1:
                    reason = "duplicate_sound" if matches else "missing_sound"
                else:
                    actual, reason = _streaming_value(matches[0], detail["property"])
                    if actual is False:
                        reason = "readback_mismatch"
            if actual is True:
                detail.update(status="verified", reason="", actual_value=True)
                self.log(self.t("fixed_item", f"{obj['name']} ({detail['property']})"), page)
            else:
                detail.update(status="unverified" if actual is None else "failed",
                              reason=reason, actual_value=actual)
                self.log(self.t("fix_failed", obj["name"], f"{detail['property']}: {reason}"), page)

    def _combine_issues(
        self,
        needs_fix_streaming: List[Dict],
        needs_fix_zerolatency: List[Dict],
        check_zerolatency: bool,
    ) -> List[Dict]:
        issues = []
        for item in needs_fix_streaming:
            issues.append({**item, 'issue_type': 'Streaming'})
        if check_zerolatency:
            for item in needs_fix_zerolatency:
                issues.append({**item, 'issue_type': 'ZeroLatency'})
        return issues

    def _streaming_result(
        self,
        message: str,
        items: List[Dict],
        check_zerolatency: bool,
        *,
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        headers = ["Name", "Path", "Duration(s)"]
        if check_zerolatency:
            headers.append("Issue Type")
        headers.append("IsStreamingEnabled")
        if check_zerolatency:
            headers.append("IsZeroLatency")
        readback = bool(items and "actual_value" in items[0])
        if readback:
            headers.extend(["Status", "Readback", "Reason"])

        def row_func(item: Dict) -> List[str]:
            row = [item["obj"]["name"], item.get("path", ""), self._format_duration(item.get("duration"))]
            if check_zerolatency:
                row.append(item.get("issue_type", ""))
            row.append(str(item.get("is_streaming", "-")))
            if check_zerolatency:
                row.append(str(item.get("is_zerolatency", "-")))
            if readback:
                actual = item["actual_value"]
                row.extend([item["status"], "-" if actual is None else str(actual), item["reason"]])
            return row

        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=headers,
            row_func=row_func,
            filename_base="Streaming_Report",
            can_fix=can_fix,
        )

    def _format_duration(self, duration) -> str:
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            return f"{duration:.2f}"
        return '-'

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        if self._context and self._context.target_resolver:
            from watt.agent.targeting import TargetResolver
            resolver = self._context.target_resolver
            # Streaming previews preserve a separate object_not_found coverage
            # row for each missing ID. Writes require the complete set in run().
            if isinstance(resolver, TargetResolver):
                return resolver.resolve(target, allow_missing_ids=True)
            return resolver.resolve(target)

        mode = str(target.get("mode") or "selection")
        uri = "ak.wwise.core.object.get"
        field = "return"
        if mode == "selection":
            uri = "ak.wwise.ui.getSelectedObjects"
            field = "objects"
            args = {}
        elif mode == "ids":
            args = {"from": {"id": target.get("ids") or []}}
        elif mode == "paths":
            args = {"from": {"path": target.get("paths") or []}}
        elif mode == "waql":
            query = str(target.get("query") or target.get("waql") or "").strip()
            if not query:
                raise EvidenceError("target.query is required for a WAQL target.")
            args = {"waql": query}
        elif mode == "project":
            args = {"from": {"path": [target.get("root") or "\\Actor-Mixer Hierarchy"]},
                    "transform": [{"select": ["descendants"]}]}
        else:
            raise EvidenceError(f"Unsupported target mode: {mode}")
        args["options"] = {"return": ["id", "name", "type", "path"]}
        result = self.safe_call_waapi(uri, args)
        rows = result.get(field) if isinstance(result, dict) and "error" not in result else None
        if not isinstance(rows, list) or any(not isinstance(o, dict) or not o.get("id")
                                             or not o.get("type") for o in rows):
            raise EvidenceError(f"target_query_failed: {mode} ({uri})")
        return rows

    def _display_results(self, no_duration_list: List[Dict], short_sounds_list: List[Dict],
                        correct_list: List[Dict], needs_fix_streaming: List[Dict],
                        needs_fix_zerolatency: List[Dict], threshold: float,
                        check_zerolatency: bool, output_all: bool, page):
        """Display check results"""
        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_streaming_skipped', len(no_duration_list)), page)
        if no_duration_list:
            for item in no_duration_list:
                self.log(f"  ? {item['obj']['name']} ({item['reason']})", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_streaming_short_audio', threshold, len(short_sounds_list)), page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_streaming_correct_config', threshold, len(correct_list)), page)
        if output_all and correct_list:
            for item in correct_list:
                self.log(f"  [OK] {item['obj']['name']} ({item['duration']:.1f}s)", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_streaming_needs_streaming', len(needs_fix_streaming)), page)
        if output_all and needs_fix_streaming:
            for item in needs_fix_streaming:
                self.log(
                    self.t('check_streaming_streaming_issue', item['obj']['name'], f"{item['duration']:.1f}"), page
                )

        if check_zerolatency:
            self.log(f"\n{'=' * 50}", page)
            self.log(self.t('check_streaming_needs_zerolatency', len(needs_fix_zerolatency)), page)
            if output_all and needs_fix_zerolatency:
                for item in needs_fix_zerolatency:
                    self.log(
                        self.t('check_streaming_zerolatency_issue', item['obj']['name'], f"{item['duration']:.1f}"),
                        page,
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

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version"""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
