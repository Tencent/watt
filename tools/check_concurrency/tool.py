"""
Concurrency Limit Recursive Validation
并发限制递归回溯

Recursively traverses Actor-Mixer Hierarchy to find all Sound SFX objects,
then validates that each SFX has at least one parent with valid concurrency limit settings.
Reports SFX objects that have no concurrency limits in their entire ancestor chain.
"""
from typing import Optional, List, Dict, Callable, Any

from ..registry import register_tool as register_builtin_tool
from ..base_tool import BaseTool
from ..threading import ToolExecutionError
from ..utils import ToolResult
from ..live_properties import PropertyReadError, check_scope
from ..live_targets import query_live_targets
from ..wwu_request import validate_request


@register_builtin_tool(
    tool_id="check_concurrency",
    display_name='tool.check_concurrency.name',
    description='tool.check_concurrency.desc',
    help_key='tool.check_concurrency.help',
    category='smart_detect',
    order=109,
    icon="resources/icons/concurrency.svg",
    icon_theme_aware=True,
    translations={}
)
class CheckConcurrencyTool(BaseTool):
    """Check concurrency limit settings recursively"""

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

    _PROPERTY_BATCH_SIZE = 100
    # Unknown aliases invalidate the entire object.get on Wwise 2021.1+.
    # All nine tested builds declare MaxSoundPerInstance in WObjects.xml.
    _LIMIT_FIELDS = [
        "id", "@UseMaxSoundPerInstance", "@@UseMaxSoundPerInstance",
        "@MaxSoundPerInstance", "@@MaxSoundPerInstance",
    ]

    def _get_scope(self) -> str:
        """Get scan scope from parameter widget."""
        if hasattr(self, '_param_scope_combo'):
            return 'project' if self._param_scope_combo.currentIndex() == 0 else 'selection'
        return 'selection'

    def _query_hierarchy(self, source: Dict, relation: str) -> List[Dict]:
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": source,
                "transform": [{"select": [relation]}],
                "options": {"return": ["id", "name", "type", "path"]},
            },
        )
        if self.is_cancelled():
            return []
        rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not row.get("id") for row in rows
        ):
            raise ToolExecutionError(f"Could not read {relation} for {source}.", recoverable=True)
        return rows

    def _read_limit_batch(self, ids: List[str], properties: Dict[str, Dict]) -> None:
        """Resolve by GUID. Older projects may reject a batch containing one stale ID."""
        if self.is_cancelled():
            return
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {"from": {"id": ids}, "options": {"return": self._LIMIT_FIELDS}},
        )
        if self.is_cancelled():
            return
        rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
        pending = set(ids)
        if isinstance(rows, list):
            for row in rows:
                guid = row.get("id") if isinstance(row, dict) else None
                if not isinstance(guid, str) or guid not in pending:
                    raise ToolExecutionError("Unexpected object in concurrency property query.", recoverable=True)
                pending.remove(guid)
                properties[guid] = row

        if not pending:
            return
        if len(ids) == 1:
            raise ToolExecutionError(f"Could not read concurrency properties for {ids[0]}.", recoverable=True)
        if len(pending) < len(ids):
            self._read_limit_batch([guid for guid in ids if guid in pending], properties)
            return
        middle = len(ids) // 2
        self._read_limit_batch(ids[:middle], properties)
        self._read_limit_batch(ids[middle:], properties)

    def _read_ancestor_limits(self, sounds: List[Dict]) -> tuple[Dict[str, List[Dict]], Dict[str, Dict]]:
        # A combined WAAPI ancestors transform loses the link back to each Sound.
        # Keep chains separate and batch only the properties common to those chains.
        chains = {}
        unique_ids = {}
        for sound in sounds:
            if self.is_cancelled():
                return {}, {}
            guid = sound["id"]
            parents = self._query_hierarchy({"id": [guid]}, "ancestors")
            chain = [sound] + [parent for parent in parents if parent["id"] != guid]
            chains[guid] = chain
            for ancestor in chain:
                unique_ids[ancestor["id"]] = None

        ids = list(unique_ids)
        properties = {}
        for start in range(0, len(ids), self._PROPERTY_BATCH_SIZE):
            if self.is_cancelled():
                return {}, {}
            self._read_limit_batch(ids[start:start + self._PROPERTY_BATCH_SIZE], properties)
        return chains, properties

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        scope = self._get_scope()
        target = {"mode": "project"} if scope == "project" else {"mode": "selection"}
        if target["mode"] == "project":
            target["root"] = "\\Actor-Mixer Hierarchy"
        return {
            "target": target,
            "tool_params": {
                "scope": scope,
                "output_all": bool(self._context and self._context.output_all),
            },
            "behavior": {"apply_fix": bool(self.auto_fix)},
        }

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run concurrency validation in CLI/headless mode."""
        valid, error = self.validate_params(params)
        if not valid:
            return self._empty_result(error, success=False)
        tool_params = self._extract_tool_params(params)
        target = self._target_from_params(params, tool_params)
        output_all = bool(tool_params.get("output_all", False))
        if params.get("behavior", {}).get("backend") == "wwu":
            from ..wwu_review import review_hierarchy
            result = review_hierarchy(self, tool_params["project_file"], target["ids"])
            self.log(result.message, None)
            for row in result.plan.get("coverage", []):
                if row["status"] == "skipped":
                    self.log(f"  ? {row['guid']} {row['path']} ({row['reason']})", None)
                elif row["status"] == "issue" or output_all:
                    mark = "•" if row["status"] == "issue" else "✔"
                    self.log(f"{mark} {row['name']} - {row['path']}", None)
            if not getattr(context, "interactive", False):
                self._export_headless_result(result, params, context)
            return result

        self.log("=" * 50, None)
        self.log(self.t('tool_title_format', self.t('check_concurrency_title')), None)
        self.log("=" * 50, None)

        scope = "project" if target.get("mode") == "project" else "selection"
        try:
            selected = self._resolve_target_objects(target)
            if self.is_cancelled():
                return self._empty_result("Operation cancelled.", success=False)
            selected = check_scope(target, selected)
            if scope == "project":
                self.log(self.t('check_concurrency_scope_project_log'), None)
            elif not selected:
                self.log(self.t('no_selection'), None)
                return self._empty_result("No target objects found.")
            else:
                self._print_selected(selected, None)

            self.log("\n" + self.t('check_concurrency_scanning'), None)
            all_sfx = self._collect_all_sfx(scope, selected, tool_params.get("include_descendants", True))
        except (ToolExecutionError, PropertyReadError) as error:
            return self._empty_result(str(error), success=False)

        if self.is_cancelled():
            self.log(self.t('task_cancelled'), None)
            return self._empty_result("Operation cancelled.", success=False)

        if not all_sfx:
            self.log(self.t('no_soundsfx_found'), None)
            return self._empty_result("No Sound SFX objects found.")

        self.log(self.t('check_concurrency_found_sfx', len(all_sfx)), None)
        result = self._run_core(all_sfx, page=None, output_all=output_all)
        if not getattr(context, "interactive", False):
            self._export_headless_result(result, params, context)
        return result

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Check Concurrency options. "
                "Prefer selection or target.ids over project; a full Actor-Mixer walk is expensive. "
                "Multiple objects: one tools run, not N processes."
            ),
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "WWU only. Saved Wwise .wproj and explicit Sound target.ids.",
                },
                "include_descendants": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Include descendants online. WWU checks explicit Sound IDs only and defaults to false."
                    ),
                },
                "scope": {
                    "type": "string",
                    "enum": ["selection", "project"],
                    "default": "selection",
                    "description": (
                        "Legacy shortcut used only when target is omitted. "
                        "project walks the full Actor-Mixer Hierarchy and is expensive; "
                        "prefer selection or target.ids."
                    ),
                },
                "output_all": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Log Sound SFX objects that already have an inherited or explicit concurrency limit."
                    ),
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "scope": "selection",
                "output_all": False,
            },
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "Read-only. For WWU use project_file and explicit Sound target.ids without --apply. "
            "Prefer selection or target.ids over project (full Actor-Mixer walk). "
            "Multiple objects: one `tools run check_concurrency`, not N processes."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        valid, error = validate_request(params, can_write=False)
        if not valid:
            return False, error
        behavior = params.get("behavior", {})
        if behavior.get("backend") == "wwu":
            if "recover" in behavior or "live_plan_id" in behavior:
                return False, "WWU concurrency review is read-only."
            if "scope" in tool_params or tool_params.get("include_descendants", False):
                return False, "WWU concurrency review requires explicit Sound IDs without scope or descendants."
        if "include_descendants" in tool_params and not isinstance(tool_params["include_descendants"], bool):
            return False, "tool_params.include_descendants must be a boolean."
        scope = tool_params.get("scope")
        if scope is not None and scope not in ("selection", "project"):
            return False, "tool_params.scope must be either 'selection' or 'project'."
        if "output_all" in tool_params and not isinstance(tool_params["output_all"], bool):
            return False, "tool_params.output_all must be a boolean."
        return True, ""

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            scope = tool_params.get("scope", "selection")
            target = {"mode": "project"} if scope == "project" else {"mode": "selection"}
        target.setdefault("mode", "selection")
        if target.get("mode") == "project" and not target.get("root"):
            target["root"] = "\\Actor-Mixer Hierarchy"
        return target

    def _resolve_target_objects(self, target: Dict[str, Any]) -> List[Dict]:
        return query_live_targets(self, target)

    def _run_core(self, all_sfx: List[Dict], page=None, output_all: bool = False) -> ToolResult:
        self.log("\n" + self.t('check_concurrency_checking_ancestors'), page)

        sfx_without_limit = []
        sfx_with_limit = []
        try:
            chains, properties = self._read_ancestor_limits(all_sfx)
        except ToolExecutionError as error:
            self.update_progress(0, 0, page)
            return self._empty_result(str(error), success=False)

        total = len(all_sfx)
        for idx, sfx in enumerate(all_sfx):
            if self.is_cancelled():
                self.log(self.t('task_cancelled'), page)
                self.update_progress(0, 0, page)
                return self._empty_result("Operation cancelled.", success=False)

            self.update_progress(idx + 1, total, page)
            try:
                ancestors = self._describe_ancestors(chains[sfx["id"]], properties)
            except ToolExecutionError as error:
                self.update_progress(0, 0, page)
                return self._empty_result(str(error), success=False)
            has_limit = any(ancestor["limit_info"] for ancestor in ancestors)

            if has_limit:
                sfx_with_limit.append((sfx, ancestors))
            else:
                sfx_without_limit.append((sfx, ancestors))

        self.log("\n" + "=" * 50, page)

        if sfx_without_limit:
            self.log(self.t('check_concurrency_sfx_without_limit', len(sfx_without_limit)), page)
            for sfx, ancestors in sfx_without_limit:
                self.log(f"\n• {sfx.get('name', 'Unknown')} - {sfx.get('path', '')}", page)
                if ancestors and self.debug_mode:
                    self.log(self.t('check_concurrency_ancestor_chain'), page)
                    for ancestor in ancestors:
                        limit_info = ancestor.get('limit_info', '')
                        if limit_info:
                            self.log(
                                self.t('check_concurrency_has_limit', ancestor.get('name', 'Unknown'), limit_info),
                                page,
                            )
                        else:
                            self.log(self.t('check_concurrency_no_limit', ancestor.get('name', 'Unknown')), page)

        if sfx_with_limit and output_all:
            self.log(f"\n{self.t('check_concurrency_sfx_with_limit', len(sfx_with_limit))}", page)
            for sfx, ancestors in sfx_with_limit:
                self.log(f"✔ {sfx.get('name', 'Unknown')} - {sfx.get('path', '')}", page)
                if ancestors and self.debug_mode:
                    self.log(self.t('check_concurrency_ancestor_chain'), page)
                    for ancestor in ancestors:
                        limit_info = ancestor.get('limit_info', '')
                        if limit_info:
                            self.log(
                                self.t('check_concurrency_has_limit', ancestor.get('name', 'Unknown'), limit_info),
                                page,
                            )
                        else:
                            self.log(self.t('check_concurrency_no_limit', ancestor.get('name', 'Unknown')), page)

        self.log(self.t('check_concurrency_summary', len(sfx_without_limit), len(sfx_with_limit)), page)
        self.log("=" * 50, page)
        self.update_progress(0, 0, page)

        if not sfx_without_limit:
            self.log(f"\n{self.t('check_concurrency_no_issues')}", page)
            return self._empty_result(self.t('check_concurrency_no_issues'))

        items = self._build_report_items(sfx_without_limit)
        return ToolResult(
            success=True,
            message=f"Found {len(items)} Sound SFX object(s) without concurrency limits.",
            items=items,
            headers=self._concurrency_headers(),
            row_func=self._concurrency_row,
            filename_base="Concurrency_Check_Report",
            can_fix=False,
        )

    def _build_report_items(self, sfx_without_limit: List[tuple[Dict, List[Dict]]]) -> List[Dict]:
        items = []
        for sfx, ancestors in sfx_without_limit:
            ancestor_chain = " > ".join([
                f"{a.get('name', 'Unknown')} ({a.get('type', '')}){' [Limited]' if a.get('limit_info', '') else ''}"
                for a in ancestors
            ])
            items.append({
                'name': sfx.get('name', 'Unknown'),
                'path': sfx.get('path', ''),
                'id': sfx.get('id', ''),
                'ancestors': ancestor_chain,
                'ancestors_data': ancestors,
            })
        return items

    def _empty_result(self, message: str, success: bool = True) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=[],
            headers=self._concurrency_headers(),
            row_func=self._concurrency_row,
            filename_base="Concurrency_Check_Report",
            can_fix=False,
        )

    def _concurrency_headers(self) -> List[str]:
        return [
            self.t('check_concurrency_header_name'),
            self.t('check_concurrency_header_path'),
            self.t('check_concurrency_header_ancestors'),
        ]

    def _concurrency_row(self, item: Dict) -> List[str]:
        return [
            item.get('name', ''),
            item.get('path', ''),
            item.get('ancestors', ''),
        ]

    def _export_headless_result(self, result: ToolResult, params: Dict[str, Any], context) -> None:
        if not result.items:
            return
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        output = params.get("output", {}) if isinstance(params.get("output", {}), dict) else {}
        if not bool(behavior.get("auto_export", output.get("export_csv", True))):
            return

        # BaseTool.show_csv_export_dialog handles both GUI (file save dialog)
        # and headless (artifact write) paths uniformly.
        self.show_csv_export_dialog(
            title=self.t('export_report_concurrency', len(result.items)),
            default_filename=result.filename_base,
            headers=result.headers,
            items=result.items,
            row_func=result.row_func,
        )

    def _print_selected(self, objects: list, page):
        """Print selected objects information"""
        if not objects:
            return
        self.log(f"\n{self.t('selected_count', len(objects))}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... {self.t('and_more', len(objects) - 10)}", page)

    def _collect_all_sfx(self, scope: str, selected: List[Dict], include_descendants=True) -> List[Dict]:
        """Project targets already contain the full set of descendants."""
        sounds = {}
        for obj in selected:
            if self.is_cancelled():
                return []
            if obj.get("type") == "Sound":
                sounds.setdefault(obj["id"], obj)
            elif scope != "project" and include_descendants:
                for child in self._query_hierarchy({"id": [obj["id"]]}, "descendants"):
                    if child.get("type") == "Sound":
                        sounds.setdefault(child["id"], child)
        return list(sounds.values())

    @staticmethod
    def _describe_ancestors(chain: List[Dict], properties: Dict[str, Dict]) -> List[Dict]:
        """A numeric default of 50 is meaningful only when the limit flag is set."""
        ancestors = []
        for ancestor in chain:
            # Structural parents can be returned by WAAPI but carry no voice limits.
            if ancestor.get("type") in ("WorkUnit", "Folder", "PhysicalFolder", "Project"):
                continue
            values = properties[ancestor["id"]]
            direct = values.get("@UseMaxSoundPerInstance")
            resolved = values.get("@@UseMaxSoundPerInstance")
            flags = [value for value in (direct, resolved) if value is not None]
            if not flags or any(type(value) not in (bool, int) or value not in (0, 1) for value in flags):
                raise ToolExecutionError(f"Missing or invalid concurrency limit flag for {ancestor['id']}.",
                                         recoverable=True)
            info = ""
            if direct or resolved:
                prefix = "@" if direct else "@@"
                maximum = values.get(prefix + "MaxSoundPerInstance") or 50
                info = f"Max {maximum} instances"
                if not direct:
                    info += " (inherited)"
            ancestors.append({**ancestor, "limit_info": info})
        return ancestors

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        """Return callback function for handling results"""
        return None


def register_tool():
    """Register this tool with the tool manager"""
    return CheckConcurrencyTool()
