"""Read-only Event ⇄ audio tracing shared by CLI and WebUI."""
from contextlib import nullcontext
from pathlib import Path

from ..base_tool import BaseTool
from ..registry import register_tool
from ..utils import ToolResult

MAX_INPUTS = 500
MAX_ROWS = 10000
_COLUMNS = (
    "input", "match_kind", "event_name", "action_type", "target_name", "sound_name",
    "source_name", "language", "wav_path", "positioning", "attenuation_name",
    "minimum_distance", "minimum_volume", "source_duration", "trim_begin", "trim_end",
    "actual_duration", "bank_names", "bank_status", "status_codes", "event_id",
    "sound_id", "source_id",
)


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = " | ".join(map(str, value))
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return str(value)


def _match_kind(query):
    if query.kind == "event" and query.display != query.value:
        return "ue_name"
    return query.kind


@register_tool(
    tool_id="event_audio_query", display_name="tool.event_audio_query.name",
    description="tool.event_audio_query.desc", help_key="tool.event_audio_query.help",
    category="find_test", order=306, icon="resources/icons/audio-lines.svg",
    icon_theme_aware=True, translations={},
)
class EventAudioQueryTool(BaseTool):
    _auto_fix_excluded = True
    _cli_supported = _cli_can_export = _gui_uses_run = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_supported_backends = ("waapi", "wwu")

    def execute(self, page):
        return self.run_from_gui(page)

    def get_cli_usage_example(self):
        return {"tool_params": {"inputs": ["Play_Step", "/Game/Audio/Play_Step.Play_Step"]}}

    def get_cli_write_recipe(self):
        return "Read-only. Batch inputs in one call. For WWU use behavior.backend=wwu and tool_params.project_file."

    def get_param_schema(self):
        schema = super().get_param_schema()
        props = schema["properties"]
        props.pop("target", None)
        props["tool_params"] = {
            "type": "object", "required": ["inputs"], "additionalProperties": False,
            "properties": {
                "inputs": {"type": "array", "minItems": 1, "maxItems": MAX_INPUTS,
                           "items": {"type": "string", "minLength": 1, "maxLength": 32767},
                           "description": "Event names or GUIDs, WAV paths, UE /Game paths or .uasset paths. "
                                          "One value per item. UE names are hints only. See plan.coverage for gaps."},
                "project_file": {"type": "string", "description": "Saved .wproj for the WWU backend only."},
            },
        }
        return schema

    def validate_params(self, params):
        if not isinstance(params, dict) or params.get("target"):
            return False, "Use tool_params.inputs without a target."
        behavior, opts = params.get("behavior", {}), params.get("tool_params", {})
        if not isinstance(behavior, dict) or not isinstance(opts, dict):
            return False, "Expected behavior and tool_params objects."
        if (behavior.get("apply_fix", False) is not False or behavior.get("dry_run", True) is not True
                or {"recover", "plan_id", "live_plan_id", "selected_ids"} & behavior.keys()):
            return False, "Event audio queries are read-only."
        backend = behavior.get("backend", "waapi")
        if backend not in self._cli_supported_backends or opts.keys() - {"inputs", "project_file"}:
            return False, "Unsupported backend or query option."
        values = opts.get("inputs")
        if (not isinstance(values, list) or not 1 <= len(values) <= MAX_INPUTS or any(
                not isinstance(v, str) or not v.strip() or len(v) > 32767
                or any(c in v for c in "\x00\r\n") for v in values)):
            return False, f"Provide 1–{MAX_INPUTS} single-line strings in tool_params.inputs."
        if backend == "wwu":
            path = opts.get("project_file")
            if not isinstance(path, str) or Path(path).suffix.lower() != ".wproj" or not Path(path).is_file():
                return False, "WWU queries need an existing tool_params.project_file (.wproj)."
        elif "project_file" in opts:
            return False, "project_file requires behavior.backend=wwu."
        return True, ""

    def run(self, params, context):
        from .core import EventAudioQueryEngine, parse_query_input
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        opts = params["tool_params"]
        backend = params.get("behavior", {}).get("backend", "waapi")
        parsed = []
        for value in opts["inputs"]:
            try:
                parsed.append(parse_query_input(value))
            except (ValueError, OSError):
                parsed.append(None)
        try:
            if backend == "wwu":
                from .offline import OfflineQueryEngine
                project = str(Path(opts["project_file"]).resolve())
                manager = OfflineQueryEngine(project, is_cancelled=self.is_cancelled)
            else:
                project = getattr(self._context, "project_file_path", "")
                manager = nullcontext(EventAudioQueryEngine(
                    self.safe_call_waapi, wwise_version=getattr(self._context, "wwise_version", ""),
                    is_cancelled=self.is_cancelled))
            with manager as engine:
                if backend == "waapi":
                    engine.prepare([q for q in parsed if q])
                rows, coverage = self._trace(engine, opts["inputs"], parsed, backend)
        except InterruptedError:
            return ToolResult(False, self.t("task_cancelled"))
        except (ValueError, RuntimeError, OSError) as exc:
            return ToolResult(False, str(exc))
        if self.is_cancelled():
            return ToolResult(False, self.t("task_cancelled"))
        plan = {"read_only": True, "backend": backend, "project_file": project, "coverage": coverage,
                "row_limit": MAX_ROWS, "truncated": any("truncated" in x["status_codes"] for x in coverage)}
        links = sum(x["matches"] for x in coverage)
        review = sum(bool(x["status_codes"]) for x in coverage)
        message = self.t("event_audio_query_summary", len(coverage), links, review)
        # Keep CLI object IDs, lists and numbers independent of UI locale and export formatting.
        interactive = bool(getattr(context, "interactive", False))
        if interactive:
            headers = self.t("event_audio_query_columns").split("|")
            if len(headers) != len(_COLUMNS):
                headers = list(_COLUMNS)
        else:
            headers = list(dict.fromkeys([*_COLUMNS, "input_index", *(k for row in rows for k in row)]))

        def values(row):
            if interactive:
                return [_cell(row.get(k)) for k in _COLUMNS]
            return [row.get(k) for k in headers]

        return ToolResult(
            not any("query_failed" in x["status_codes"] or "invalid_input" in x["status_codes"] for x in coverage),
            message, items=rows, headers=headers, row_func=values,
            filename_base="EventAudioQuery", plan=plan,
        )

    def _trace(self, engine, raw_values, parsed, backend):
        from .core import QueryBackendError
        rows, coverage, cache = [], [], {}
        exhausted = False
        for i, (raw, query) in enumerate(zip(raw_values, parsed)):
            if self.is_cancelled():
                raise InterruptedError
            # Reserve one row even for each unprocessed input. Never silently lose a tail.
            budget = MAX_ROWS - len(rows) - (len(raw_values) - i - 1)
            info = {"input": raw, "input_index": i, "match_kind": _match_kind(query) if query else "invalid"}
            flags, found = [], []
            if not query:
                flags.append("invalid_input")
            elif exhausted:
                flags.append("truncated")
            else:
                key = (query.kind, query.value)
                try:
                    if key not in cache:
                        result = engine.query(query) if backend == "wwu" else engine.query(raw)[1]
                        cache[key] = result
                    found = cache[key]
                    if not found:
                        flags.append("not_found")
                    if len(found) > budget:
                        flags.append("truncated")
                        exhausted = True
                        found = found[:budget]
                except QueryBackendError:
                    flags.append("query_failed")
            if info["match_kind"] == "ue_name":
                flags.append("ue_name_inferred")
            combined = dict.fromkeys(flags)
            for item in found or [{}]:
                codes = list(dict.fromkeys([*item.get("status_codes", []), *flags]))
                combined.update(dict.fromkeys(codes))
                rows.append({**item, **info, "status_codes": codes})
            coverage.append({**info, "matches": len(found), "status_codes": list(combined)})
        return rows, coverage
