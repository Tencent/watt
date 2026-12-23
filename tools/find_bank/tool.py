"""Find live Wwise objects by ShortID or map bank media to saved sources."""
from collections import Counter
from pathlib import Path
from typing import Optional, Callable, Any, Dict, List, Set

from watt.core.waapi_compat.naming import is_2025_or_newer, is_music_container_path
from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult

FIND_BANK_OBJECT_GET_TIMEOUT = 60.0


@register_tool(
    tool_id="find_bank",
    display_name='tool.find_bank.name',
    description='tool.find_bank.desc',
    help_key='tool.find_bank.help',
    category='find_test',
    order=303,
    icon="resources/icons/bank.svg",
    icon_theme_aware=True,
    translations={}
)
class FindBankTool(BaseTool):
    """Find Wwise objects by ShortID."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_contract_version = "1.3"
    _cli_supported_backends = ("waapi", "wwu")
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_mutates_project = False
    _cli_supports_targets = []
    _cli_can_export = True
    _cli_can_fix = True
    _BANK_FILES = {"project_file": ".wproj", "bank_file": ".bnk", "soundbanks_info": ".xml"}
    _BANK_COLUMNS = (
        "id", "status", "storage", "size", "evidence", "owner_name", "source_name", "reason",
        "audio_file", "language", "manifest_name", "source_short_id", "owner_guid", "source_guid", "owner_path",
        "candidates", "bank_name", "bank_id", "platform",
    )

    _GUI_SCOPES = [
        "all",
        "soundbank",
        "event",
        "actor_mixer",
        "music",
        "bus",
        "game_sync",
        "auxiliary",
    ]

    _SCOPE_LABEL_KEYS = {
        "all": "find_bank_scope_all",
        "soundbank": "find_bank_scope_soundbank",
        "event": "find_bank_scope_event",
        "actor_mixer": "find_bank_scope_actor_mixer",
        "music": "find_bank_scope_music",
        "bus": "find_bank_scope_bus",
        "game_sync": "find_bank_scope_game_sync",
        "auxiliary": "find_bank_scope_auxiliary",
    }

    _SCOPE_ROOTS = {
        "all": [
            "\\SoundBanks",
            "\\Events",
            "\\Actor-Mixer Hierarchy",
            "\\Interactive Music Hierarchy",
            "\\Master-Mixer Hierarchy",
            "\\Game Parameters",
            "\\Switches",
            "\\States",
            "\\Triggers",
            "\\Attenuations",
            "\\Effects",
            "\\Conversion Settings",
            "\\Audio Devices",
            "\\Modulators",
            "\\Virtual Acoustics",
        ],
        "soundbank": ["\\SoundBanks"],
        "event": ["\\Events"],
        "actor_mixer": ["\\Actor-Mixer Hierarchy"],
        "music": ["\\Interactive Music Hierarchy"],
        "bus": ["\\Master-Mixer Hierarchy"],
        "game_sync": ["\\Game Parameters", "\\Switches", "\\States", "\\Triggers"],
        "auxiliary": [
            "\\Attenuations",
            "\\Effects",
            "\\Conversion Settings",
            "\\Audio Devices",
            "\\Modulators",
            "\\Virtual Acoustics",
        ],
    }

    _SCOPE_TYPE_FILTERS = {
        "soundbank": {"SoundBank"},
        "event": {"Event"},
    }

    _SCOPE_ALIASES = {
        "all": "all",
        "all_objects": "all",
        "project": "all",
        "any": "all",
        "object": "all",
        "objects": "all",
        "soundbank": "soundbank",
        "soundbanks": "soundbank",
        "bank": "soundbank",
        "banks": "soundbank",
        "event": "event",
        "events": "event",
        "actor": "actor_mixer",
        "actors": "actor_mixer",
        "actor_mixer": "actor_mixer",
        "actormixer": "actor_mixer",
        "actor_mixer_hierarchy": "actor_mixer",
        "actor-mixer": "actor_mixer",
        "music": "music",
        "interactive_music": "music",
        "interactive_music_hierarchy": "music",
        "bus": "bus",
        "buses": "bus",
        "master_mixer": "bus",
        "master_mixer_hierarchy": "bus",
        "game_sync": "game_sync",
        "game_syncs": "game_sync",
        "game_sync_objects": "game_sync",
        "gamesync": "game_sync",
        "gamesyncs": "game_sync",
        "game_parameter": "game_sync",
        "game_parameters": "game_sync",
        "switch": "game_sync",
        "switches": "game_sync",
        "state": "game_sync",
        "states": "game_sync",
        "trigger": "game_sync",
        "triggers": "game_sync",
        "auxiliary": "auxiliary",
        "aux": "auxiliary",
        "technical": "auxiliary",
    }

    def __init__(self):
        super().__init__()

    def get_execute_button_text(self) -> str:
        """Get the text for the execute button"""
        return self.t('find_bank_select_in_wwise')

    def should_show_stop_button(self) -> bool:
        """ShortID lookup can scan large projects and should be cancellable."""
        return True

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"].pop("target", None)
        schema["properties"]["output"]["properties"] = {
            "all": {"type": "boolean", "description": "Return every row and the full plan.coverage in JSON."},
            "export_csv": {"type": "boolean", "description": "Export all WWU bank media rows to CSV."},
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Find Wwise objects by ShortID. "
                "For several IDs (including WEM reverse lookup), pass shortids in one tools run. "
                "Do not start one WATT process per ID. "
                "For bank media mapping use behavior.backend=wwu with project_file, bank_file and platform. "
                "This read-only mode accepts no ShortID query or Wwise selection."
            ),
            "properties": {
                "shortid": {
                    "type": "string",
                    "description": (
                        "Single ShortID. For more than one ID, use shortids instead of repeating tools run."
                    ),
                },
                "short_id": {
                    "type": "string",
                    "description": "Alias of shortid.",
                },
                "shortids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Batch ShortIDs in one WAAPI scan. Required execution mode for multiple "
                        "WEM/ShortID lookups: one tools run, not N processes."
                    ),
                },
                "object_scope": {
                    "type": "string",
                    "enum": list(self._SCOPE_ROOTS.keys()),
                    "default": "all",
                    "description": (
                        "Object scope: all, soundbank, event, actor_mixer, music, bus, game_sync, or auxiliary. "
                        "WEM reverse lookup should use actor_mixer (add music if needed), not all."
                    ),
                },
                "scope": {
                    "type": "string",
                    "description": (
                        "Alias of object_scope. Common aliases such as bank, events, actor, and switches are"
                        " accepted."
                    ),
                },
                "select_in_wwise": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Select all matched objects in Wwise. Requires behavior.apply_fix=true and write permission."
                    ),
                },
                "project_file": {"type": "string", "description": "WWU only. Saved Wwise .wproj file."},
                "bank_file": {"type": "string", "description": "WWU only. Generated .bnk to map to source objects."},
                "platform": {
                    "type": "string",
                    "minLength": 1,
                    "description": "WWU only. Platform name declared by the project for this bank.",
                },
                "soundbanks_info": {
                    "type": "string",
                    "description": "Optional WWU SoundbanksInfo.xml from the same platform.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "tool_params": {
                "shortids": ["725005890", "523468329"],
                "object_scope": "actor_mixer",
            }
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "To list IDs inside a local BNK use file_drop_detect mode=bank_preview with file_paths. "
            "Use one `tools run find_bank` with tool_params.shortids for online ShortID lookup. "
            "Do not spawn one WATT process per ID. Only online select_in_wwise requires --apply. "
            "For read-only bank mapping set behavior.backend=wwu and supply tool_params.project_file, "
            "bank_file, platform and optionally soundbanks_info. Set output.all=true for full plan.coverage."
        )

    def requires_cli_write_permission(self, params: Dict[str, Any]) -> str:
        tool_params = self._extract_tool_params(params)
        if bool(tool_params.get("select_in_wwise", False)):
            return "Selecting ShortID lookup results in Wwise changes the authoring UI selection."
        return ""

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or not isinstance(params.get("tool_params", {}), dict):
            return False, "behavior and tool_params must be JSON objects."
        backend = behavior.get("backend", "waapi")
        if backend not in self._cli_supported_backends:
            return False, "behavior.backend must be waapi or wwu."
        tool_params = self._extract_tool_params(params)
        bank_options = {*self._BANK_FILES, "platform"}
        if backend == "wwu":
            if (behavior.get("apply_fix", False) is not False or behavior.get("dry_run", True) is not True
                    or any(key in behavior for key in ("recover", "plan_id", "selected_ids"))):
                return False, "WWU bank mapping is read-only."
            if params.get("target"):
                return False, "WWU bank mapping uses tool_params.bank_file and does not accept target."
            unsupported = set(tool_params) - bank_options
            if unsupported:
                return False, f"Unsupported WWU bank mapping option: {', '.join(sorted(unsupported))}."
            for key, suffix in self._BANK_FILES.items():
                if key == "soundbanks_info" and key not in tool_params:
                    continue
                path = tool_params.get(key)
                if not isinstance(path, str) or Path(path).suffix.lower() != suffix or not Path(path).is_file():
                    return False, f"tool_params.{key} must point to an existing {suffix} file."
            platform = tool_params.get("platform")
            if not isinstance(platform, str) or not platform.strip():
                return False, "tool_params.platform must name the platform declared by the Wwise project."
            output = params.get("output", {})
            if not isinstance(output, dict) or not isinstance(output.get("export_csv", False), bool):
                return False, "output.export_csv must be a boolean."
            return True, ""
        if bank_options.intersection(tool_params):
            return False, "Bank media parameters require behavior.backend=wwu."
        shortids = self._extract_shortids(tool_params)
        if not shortids:
            return False, "tool_params.shortid or tool_params.shortids is required."
        for value in shortids:
            try:
                int(value)
            except (TypeError, ValueError):
                return False, "tool_params.shortid / shortids must be integer strings or numbers."
        scope = self._extract_scope(tool_params)
        if scope is None:
            allowed = ", ".join(self._SCOPE_ROOTS.keys())
            return False, f"tool_params.object_scope must be one of: {allowed}."
        select_in_wwise = tool_params.get("select_in_wwise", False)
        if not isinstance(select_in_wwise, bool):
            return False, "tool_params.select_in_wwise must be a boolean."
        if select_in_wwise and not behavior.get("apply_fix", False):
            return False, "tool_params.select_in_wwise requires behavior.apply_fix=true."
        return True, ""

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        """Map ``_param_input`` / ``_param_scope_combo`` and keep GUI select-in-Wwise."""
        shortid = ""
        if hasattr(self, "_param_input"):
            shortid = self._param_input.text().strip()
        elif page is not None and hasattr(page, "find_bank_input"):
            shortid = page.find_bank_input.text().strip()
        scope = "all"
        if hasattr(self, "_param_scope_combo"):
            index = self._param_scope_combo.currentIndex()
            if 0 <= index < len(self._GUI_SCOPES):
                scope = self._GUI_SCOPES[index]
        elif page is not None and hasattr(page, "find_bank_scope"):
            scope = self._normalize_scope(page.find_bank_scope.currentText()) or "all"
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "shortid": shortid,
                "object_scope": scope,
                "select_in_wwise": True,
            },
            "behavior": {"apply_fix": True},
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Dispatch both entry points without carrying a live selection into a saved scan."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        tool_params = self._extract_tool_params(params)
        page = context.page if context is not None and getattr(context, "interactive", False) else None
        if params.get("behavior", {}).get("backend") == "wwu":
            return self._map_bank(tool_params, params.get("output", {}), context, page)
        shortids = self._extract_shortids(tool_params)
        self.log("=" * 50, page)
        self.log(self.t('tool_title_format', self.t('find_bank_title')), page)
        self.log("=" * 50, page)
        shortid_ints = [int(value) for value in shortids]
        scope = self._extract_scope(tool_params) or "all"
        select_in_wwise = bool(tool_params.get("select_in_wwise", False))
        if select_in_wwise and context is not None and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "Selecting ShortID lookup results in Wwise changes the authoring UI selection."
            )
        return self._run_core(shortid_ints, scope=scope, page=page, select_in_wwise=select_in_wwise)

    def _map_bank(self, options, output, context, page) -> ToolResult:
        from ..bank_media import map_bank_media

        platform = options["platform"].strip()
        self.log(self.t("find_bank_media_scanning", options["bank_file"], platform), page)
        try:
            plan = map_bank_media(
                options["project_file"], options["bank_file"], platform,
                soundbanks_info=options.get("soundbanks_info"), cancelled=self.is_cancelled,
            )
        except InterruptedError:
            return ToolResult(False, self.t("task_cancelled"))
        except (ValueError, OSError, RuntimeError) as exc:
            return ToolResult(False, str(exc))
        if self.is_cancelled():
            return ToolResult(False, self.t("task_cancelled"))

        rows = plan["coverage"]
        counts = Counter(row["status"] for row in rows)
        message = self.t(
            "find_bank_media_summary", plan["bank_name"], plan["bank_id"], plan["platform"], len(rows),
            counts["matched"], counts["ambiguous"], counts["unresolved"], counts["conflict"],
        )
        if plan.get("evidence_scope") == "didx_only":
            message += " " + self.t("find_bank_media_didx_only")
        if plan["issues"]:
            message += " " + self.t("find_bank_media_issues", len(plan["issues"]))
        self.log(message, page)
        show_all = output.get("all") or output.get("output_all")
        for issue in plan["issues"] if show_all else plan["issues"][:50]:
            self.log(str(issue), page)
        for row in rows if show_all else rows[:50]:
            detail = " · ".join(str(row[key]) for key in ("owner_name", "source_name") if row.get(key))
            reason = self._media_label("reason", row.get("reason"))
            evidence = self._media_label("evidence", row.get("evidence"))
            self.log(f"  {row['id']} · {self._media_label('status', row['status'])}"
                     f" · {self._media_label('storage', row.get('storage'))}"
                     + "".join(f" · {value}" for value in (evidence, detail, reason) if value), page)
        if not show_all and len(rows) > 50:
            self.log(self.t("find_bank_media_more", len(rows) - 50), page)

        result = ToolResult(
            True, message, items=rows, plan=plan, can_fix=False, filename_base="BankMedia_Report",
            headers=[self.t("find_bank_media_" + key) for key in self._BANK_COLUMNS],
            row_func=lambda row: self._media_row(row, plan),
        )
        artifacts = getattr(context, "artifacts", None)
        if artifacts and rows and output.get("export_csv"):
            artifacts.write_csv(filename_base=result.filename_base, headers=result.headers,
                                items=rows, row_func=result.row_func)
        return result

    def _media_label(self, field, value):
        if not value:
            return ""
        if field == "reason" and value not in (
            "multiple_active_sources", "manifest_source_mismatch", "no_active_source_in_bank_scope",
        ):
            return value
        key = f"find_bank_media_{field}_{value}"
        label = self.t(key)
        return value if label == key else label

    def _media_row(self, row, plan):
        cells = []
        for key in self._BANK_COLUMNS:
            value = plan[key] if key in ("bank_name", "bank_id", "platform") else row.get(key)
            if key in ("status", "storage", "evidence", "reason"):
                value = self._media_label(key, value)
            if key == "source_name" and row["status"] != "matched":
                value = ""
            if key == "candidates":
                value = " | ".join(
                    " ".join(filter(None, (candidate.get("owner_name"), candidate.get("source_name"),
                                           candidate.get("source_guid"), candidate.get("language"),
                                           self._media_label("evidence", candidate.get("evidence")))))
                    for candidate in value or []
                )
            text = str(value) if value is not None else ""
            # The same cells feed the Web and CLI CSV exporters.
            cells.append("'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text)
        return cells

    def _shortid_from_gui_or_cli(self, page) -> str:
        cli_params = getattr(self, "_current_cli_tool_params", {})
        shortid = self._extract_shortid(cli_params) if isinstance(cli_params, dict) else ""
        if shortid:
            return shortid
        if hasattr(self, '_param_input'):
            return self._param_input.text().strip()
        if page is not None and hasattr(page, 'find_bank_input'):
            return page.find_bank_input.text().strip()
        return ""

    def _extract_shortid(self, tool_params: Dict[str, Any]) -> str:
        if tool_params.get("shortid") is not None:
            return str(tool_params.get("shortid", "")).strip()
        if tool_params.get("short_id") is not None:
            return str(tool_params.get("short_id", "")).strip()
        return ""

    def _extract_shortids(self, tool_params: Dict[str, Any]) -> List[str]:
        values: List[str] = []
        seen: Set[str] = set()

        def add(raw: Any) -> None:
            text = str(raw).strip()
            if not text or text in seen:
                return
            seen.add(text)
            values.append(text)

        single = self._extract_shortid(tool_params)
        if single:
            add(single)
        batch = tool_params.get("shortids")
        if batch is None:
            return values
        if not isinstance(batch, list):
            add(batch)
            return values
        for item in batch:
            add(item)
        return values

    def _scope_from_gui_or_cli(self, page) -> str:
        cli_params = getattr(self, "_current_cli_tool_params", {})
        if isinstance(cli_params, dict):
            scope = self._extract_scope(cli_params)
            if scope:
                return scope
        if hasattr(self, '_param_scope_combo'):
            index = self._param_scope_combo.currentIndex()
            if 0 <= index < len(self._GUI_SCOPES):
                return self._GUI_SCOPES[index]
        if page is not None and hasattr(page, 'find_bank_scope'):
            scope = self._normalize_scope(page.find_bank_scope.currentText())
            if scope:
                return scope
        return "all"

    def _extract_scope(self, tool_params: Dict[str, Any]) -> Optional[str]:
        raw_scope = tool_params.get("object_scope", tool_params.get("scope", "all"))
        return self._normalize_scope(raw_scope)

    def _normalize_scope(self, raw_scope: Any) -> Optional[str]:
        if raw_scope is None:
            return "all"
        normalized = str(raw_scope).strip().lower()
        if not normalized:
            return "all"
        normalized = normalized.replace(" ", "_").replace("-", "_")
        return self._SCOPE_ALIASES.get(normalized)

    def _scope_display_name(self, scope: str) -> str:
        return self.t(self._SCOPE_LABEL_KEYS.get(scope, "find_bank_scope_all"))

    def _run_core(
        self, shortid_ints: List[int], scope: str = "all", page=None, *, select_in_wwise: bool = False
    ) -> ToolResult:
        scope = self._normalize_scope(scope) or "all"
        scope_name = self._scope_display_name(scope)
        wanted = [item for item in shortid_ints if isinstance(item, int)]
        label = ", ".join(str(item) for item in wanted)
        if len(wanted) == 1:
            self.log(self.t('find_bank_searching', wanted[0]), page)
        else:
            self.log(self.t('find_bank_searching_batch', len(wanted)), page)
        self.log(self.t('find_bank_scope_selected', scope_name), page)
        self.log(self.t('find_bank_scanning'), page)

        if page is not None:
            page.found_soundbank_id = None
            page.found_shortid_object_ids = []

        matches = self._collect_matches_for_scope(set(wanted), scope, page)
        if self.is_cancelled():
            self.log(self.t('task_cancelled'), page)
            return self._result([], self.t('task_cancelled'))

        self.log(f"\n{'=' * 50}", page)
        if not matches:
            message = self.t('find_bank_not_found_msg', label, scope_name)
            self.log(message, page)
            return self._result([], message)

        matched_ids = {self._shortid_int(obj.get("shortId")) for obj in matches}
        matched_ids.discard(None)
        missing = [item for item in wanted if item not in matched_ids]

        self.log(self.t('find_bank_match_found', len(matches)), page)
        for index, obj in enumerate(matches, start=1):
            self.log(f"[{index}] {obj.get('name', '')} ({obj.get('type', '')})", page)
            self.log(f"Type: {obj.get('type', '')}", page)
            self.log(f"Name: {obj.get('name', '')}", page)
            self.log(f"Path: {obj.get('path', '')}", page)
            self.log(f"GUID: {obj.get('id', '')}", page)
            self.log(f"ShortID: {obj.get('shortId', '')}", page)
        if missing:
            missing_label = ", ".join(str(item) for item in missing)
            self.log(self.t('find_bank_missing', missing_label), page)

        if page is not None:
            page.found_shortid_object_ids = [obj.get('id') for obj in matches if obj.get('id')]
            page.found_soundbank_id = page.found_shortid_object_ids[0] if page.found_shortid_object_ids else None

        if len(wanted) == 1:
            message = self.t('find_bank_found', len(matches), wanted[0])
        else:
            message = self.t('find_bank_found_batch', len(matches), len(wanted) - len(missing), len(wanted))
        if missing:
            message = f"{message} {self.t('find_bank_missing', ', '.join(str(item) for item in missing))}"
        if select_in_wwise:
            selected = self._select_objects(matches, page)
            success = selected == len(matches)
            selection_message = (
                self.t('find_bank_select_success', selected) if success
                else self.t('find_bank_select_incomplete', selected, len(matches))
            )
            self.log(selection_message, page)
            return self._result(matches, f"{message} {selection_message}", success=success)
        return self._result(matches, message)

    def _collect_matches_for_scope(self, wanted: Set[int], scope: str, page) -> List[Dict[str, Any]]:
        from watt.tools.p4_asset_diff.wwise_lookup import scan_waapi_shortid_matches, shortid_roots

        roots = self._SCOPE_ROOTS.get(scope, self._SCOPE_ROOTS["all"])
        version = getattr(self._context, "wwise_version", None)
        roots = shortid_roots(roots, version)
        total_roots = max(1, len(roots))
        scanned = {"count": 0}

        def on_root(root: str) -> None:
            scanned["count"] += 1
            self.update_progress(scanned["count"], total_roots, page)
            self.log(self.t('find_bank_scanning_root', root), page)

        candidates = scan_waapi_shortid_matches(
            wanted,
            self._lookup_waapi_call,
            roots=roots,
            is_cancelled=self.is_cancelled,
            allow_unpaged_fallback=True,
            on_root=on_root,
        )
        objects: List[Dict[str, Any]] = []
        merged = is_2025_or_newer(version) and scope in {"actor_mixer", "music"}
        for short_id in wanted:
            for info in candidates.get(short_id, []):
                if merged:
                    music = (is_music_container_path(info.path) or info.object_type.startswith("Music")
                             or info.object_type in {"Segment", "Track"})
                    if music != (scope == "music"):
                        continue
                objects.append({
                    "id": info.guid,
                    "name": info.name,
                    "type": info.object_type,
                    "path": info.path,
                    "shortId": info.short_id,
                })
        objects = self._filter_objects_for_scope(objects, scope)
        return self._dedupe_objects(objects)

    def _lookup_waapi_call(self, procedure: str, args: dict, options: dict):
        return self.safe_call_waapi(
            procedure,
            args,
            options,
            timeout=FIND_BANK_OBJECT_GET_TIMEOUT,
        )

    def _shortid_int(self, value: Any) -> Optional[int]:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _filter_objects_for_scope(self, objects: List[Dict[str, Any]], scope: str) -> List[Dict[str, Any]]:
        allowed_types = self._SCOPE_TYPE_FILTERS.get(scope)
        if not allowed_types:
            return [obj for obj in objects if obj.get('shortId') is not None]
        return [obj for obj in objects if obj.get('type') in allowed_types and obj.get('shortId') is not None]

    def _dedupe_objects(self, objects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen_ids: Set[str] = set()
        unique: List[Dict[str, Any]] = []
        for obj in objects:
            object_id = str(obj.get('id', '')).strip()
            if object_id:
                if object_id in seen_ids:
                    continue
                seen_ids.add(object_id)
            unique.append(obj)
        return unique

    def _shortid_matches(self, value: Any, expected: int) -> bool:
        try:
            return int(value) == expected
        except (TypeError, ValueError):
            return False

    def _select_objects(self, objects: List[Dict[str, Any]], page) -> int:
        select_objects = [
            {
                "id": obj.get('id'),
                "@SelectionType": "selected"
            }
            for obj in objects
            if obj.get('id')
        ]
        selected = 0
        chunk_size = 500
        for start in range(0, len(select_objects), chunk_size):
            if self.is_cancelled():
                break
            chunk = select_objects[start:start + chunk_size]
            select_result = self.safe_call_waapi(
                "ak.wwise.ui.desktop.selectObjects",
                {"objects": chunk}
            )
            if select_result is not None:
                selected += len(chunk)
            self.update_progress(start + len(chunk), len(select_objects), page)
        self.update_progress(0, 0, page)
        return selected

    def _result(self, objects: List[Dict[str, Any]], message: str, *, success: bool = True) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=objects,
            headers=["Type", "Name", "Path", "GUID", "ShortID"],
            row_func=self._object_row,
            filename_base="ShortIDLookup_Report",
            can_fix=False,
        )

    def _object_row(self, obj: Dict[str, Any]) -> List[str]:
        return [
            str(obj.get('type', '')),
            str(obj.get('name', '')),
            str(obj.get('path', '')),
            str(obj.get('id', '')),
            str(obj.get('shortId', '')),
        ]

    def get_params_snapshot(self) -> dict:
        shortid = self._param_input.text().strip() if hasattr(self, '_param_input') else ""
        scope = "all"
        if hasattr(self, '_param_scope_combo'):
            index = self._param_scope_combo.currentIndex()
            if 0 <= index < len(self._GUI_SCOPES):
                scope = self._GUI_SCOPES[index]
        return {"shortid": shortid, "object_scope": scope}

    def apply_params_snapshot(self, params: dict) -> None:
        if not isinstance(params, dict):
            return
        if hasattr(self, '_param_input') and params.get("shortid") is not None:
            self._param_input.setText(str(params.get("shortid", "")))
        scope = self._extract_scope(params)
        if scope and hasattr(self, '_param_scope_combo') and scope in self._GUI_SCOPES:
            self._param_scope_combo.setCurrentIndex(self._GUI_SCOPES.index(scope))

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
