"""
Check Bus Settings
"""
from typing import Optional, List, Dict, Callable, Any

from watt.core.waapi_compat import BUS_NAME_ALIASES_2025, is_2025_or_newer
from ..registry import register_tool
from ..base_tool import BaseTool
from ..live_properties import PropertyReadError, check_scope
from ..threading import ToolExecutionError
from ..utils import ToolResult
from ..wwu_request import validate_request


@register_tool(
    tool_id="check_bus",
    display_name='tool.check_bus.name',
    description='tool.check_bus.desc',
    help_key='tool.check_bus.help',
    category='smart_detect',
    order=105,
    icon="resources/icons/bus.svg",
    icon_theme_aware=True,
)
class CheckBusTool(BaseTool):
    """Check bus settings"""

    MASTER_AUDIO_BUS_ID = "{1514A4D8-1DA6-412A-A17E-75CA0C2149F3}"
    _PROPERTY_BATCH_SIZE = 100
    _TARGET_FIELDS = ["id", "name", "type", "path"]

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
        """Map ``_param_scope_combo`` to CLI ``scope`` / ``target.mode``."""
        options = self.get_params_snapshot()
        scope = options["scope"]
        return {
            "target": {"mode": "project" if scope == "project" else "selection"},
            "tool_params": {
                **options,
                "include_descendants": True,
            },
            "behavior": {"apply_fix": bool(self.auto_fix)},
        }

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the check in CLI/headless mode."""
        valid, error = self.validate_params(params)
        if not valid:
            return self._report(error, [], success=False)
        tool_params = self._extract_tool_params(params)
        include_descendants = bool(tool_params.get("include_descendants", True))
        direct_only = tool_params.get("bus_direct_only", False)
        target = self._target_from_params(params, tool_params)
        self._current_cli_target = target
        page = context.page if context is not None and getattr(context, "interactive", False) else None
        if params.get("behavior", {}).get("backend") == "wwu":
            from ..wwu_review import review_hierarchy
            result = review_hierarchy(self, tool_params["project_file"], target["ids"], direct_only=direct_only)
            if "summary" in result.plan:
                result.plan["summary"]["master"] = result.plan["summary"]["issues"]
            self.log(result.message, page)
            for row in result.plan.get("unverified", [])[:10]:
                self.log(f"  ? {row['guid']} {row['path']} ({row['reason']})", page)
            return result

        self.log("=" * 50, page)
        self.log(self.t('tool_title_format', self.t('check_bus_title')), page)
        self.log("=" * 50, page)

        if self.is_cancelled():
            return self._cancelled_result(page)
        try:
            all_objects = self._resolve_run_objects(target, include_descendants, context, page)
        except (ToolExecutionError, PropertyReadError) as exc:
            if self.is_cancelled():
                return self._cancelled_result(page)
            return self._scope_failure(str(exc), page)
        if self.is_cancelled():
            return self._cancelled_result(page)
        if not all_objects and target.get("mode") == "selection":
            return self._report(self.t('no_selection'), [])

        self.log(f"\n{self.t('found_count', len(all_objects), 'objects')}", page)
        return self._run_core(all_objects, page=page, direct_only=direct_only)

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Check Bus options.",
            "properties": {
                "project_file": {
                    "type": "string",
                    "description": "WWU only. Saved Wwise .wproj and explicit Sound target.ids.",
                },
                "bus_direct_only": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Skip inherited routes. By default all effective Master Audio Bus routes are reported."
                    ),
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
        valid, error = validate_request(params, can_write=False)
        if not valid:
            return False, error
        behavior = params.get("behavior", {})
        if behavior.get("backend") == "wwu":
            if "recover" in behavior or "live_plan_id" in behavior:
                return False, "WWU bus review is read-only."
            if "scope" in tool_params or tool_params.get("include_descendants", False):
                return False, "WWU bus review requires explicit Sound IDs without scope or descendants."
        if "bus_direct_only" in tool_params and not isinstance(tool_params["bus_direct_only"], bool):
            return False, "tool_params.bus_direct_only must be a boolean."
        if "include_descendants" in tool_params and not isinstance(tool_params["include_descendants"], bool):
            return False, "tool_params.include_descendants must be a boolean."
        scope = tool_params.get("scope")
        if scope is not None and scope not in ("selection", "project"):
            return False, "tool_params.scope must be either 'selection' or 'project'."
        return True, ""

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        target = dict(params["target"]) if isinstance(params.get("target"), dict) else {}
        mode = str(target.get("mode") or "")
        if mode in {"ids", "paths", "waql", "project"}:
            return target
        if tool_params.get("scope") == "project":
            return {"mode": "project"}
        if target:
            target.setdefault("mode", "selection")
            return target
        scope = tool_params.get("scope", "selection")
        return {"mode": "project" if scope == "project" else "selection"}

    @staticmethod
    def _key(guid):
        return guid.strip("{}").casefold() if isinstance(guid, str) and guid.strip() else ""

    def _normalize_objects(self, objects: List[Dict]) -> List[Dict]:
        if not isinstance(objects, list):
            raise ToolExecutionError("Invalid target query response.", recoverable=True)
        unique = {}
        for obj in objects:
            key = self._key(obj.get("id")) if isinstance(obj, dict) else ""
            if not key:
                raise ToolExecutionError("Missing object ID in target query.", recoverable=True)
            unique.setdefault(key, obj)
        return list(unique.values())

    def _query(self, args, *, selection=False):
        if self.is_cancelled():
            return None
        procedure = "ak.wwise.ui.getSelectedObjects" if selection else "ak.wwise.core.object.get"
        try:
            result = self.safe_call_waapi(procedure, args)
        except (RuntimeError, ValueError, OSError) as exc:
            if isinstance(exc, RuntimeError) and str(exc) == "Operation cancelled":
                self.cancel()
            raise ToolExecutionError(str(exc), recoverable=True) from exc
        if result is None:
            return None
        rows = (
            result.get("objects" if selection else "return")
            if isinstance(result, dict) and "error" not in result
            else None
        )
        if not isinstance(rows, list):
            raise ToolExecutionError("Invalid WAAPI response.", recoverable=True)
        return rows

    def _resolve_run_objects(self, target, include_descendants, context, page) -> List[Dict]:
        tool_ctx = getattr(context, "tool_context", None) or self._context
        resolver = getattr(tool_ctx, "target_resolver", None)
        mode = target.get("mode", "selection")
        options = {"return": self._TARGET_FIELDS}
        if mode == "project":
            self.log(self.t('check_bus_scope_project_log'), page)
        if mode == "ids":
            roots = []
            requested = target.get("ids")
            if not isinstance(requested, list) or not requested or any(not self._key(i) for i in requested):
                raise ToolExecutionError("Missing target ID.", recoverable=True)
            requested = list({self._key(i): i for i in requested}.values())
            for start in range(0, len(requested), self._PROPERTY_BATCH_SIZE):
                if self.is_cancelled():
                    return []
                ids = requested[start:start + self._PROPERTY_BATCH_SIZE]
                rows = (resolver.resolve({**target, "ids": ids}) if resolver else
                        self._query({"from": {"id": ids}, "options": options}))
                indexed = {self._key(obj["id"]): obj for obj in self._normalize_objects(rows)}
                if len(rows) != len(ids) or set(indexed) != {self._key(guid) for guid in ids}:
                    raise ToolExecutionError("WAAPI returned a different target ID set.", recoverable=True)
                roots.extend(indexed[self._key(guid)] for guid in ids)
        elif resolver:
            roots = resolver.resolve(target)
        elif mode == "project":
            roots = self._query({
                "from": {"path": [target.get("root") or "\\Actor-Mixer Hierarchy"]},
                "transform": [{"select": ["descendants"]}], "options": options,
            })
        elif mode == "selection":
            roots = self._query({"options": options}, selection=True)
        elif mode == "waql":
            roots = self._query({"waql": target.get("query") or target.get("waql"), "options": options})
        else:
            roots = self._query({"from": {"path": target.get("paths", [])}, "options": options})

        if mode == "paths":
            roots = check_scope(target, roots)
        roots = self._normalize_objects(roots)
        if mode == "selection":
            self._print_selected(roots, page)
        if not include_descendants or mode == "project":
            return roots

        # Preserve selected roots even when the shared CLI resolver supplied them.
        objects = list(roots)
        for start in range(0, len(roots), self._PROPERTY_BATCH_SIZE):
            if self.is_cancelled():
                break
            ids = [obj["id"] for obj in roots[start:start + self._PROPERTY_BATCH_SIZE]]
            children = self._query({
                "from": {"id": ids}, "transform": [{"select": ["descendants"]}], "options": options,
            })
            objects.extend(self._normalize_objects(children))
        return self._normalize_objects(objects)

    def _read_bus_batch(self, ids, bus_prop, override_prop):
        """Retry only a missing subset, or one legacy field set after a rejected request."""
        local = ["id", "path", "parent", f"@{bus_prop}", f"@{override_prop}"]
        fields = local + [f"@@{bus_prop}", f"@@{override_prop}"]
        pending = {self._key(guid): guid for guid in ids}
        data, errors = {}, {}
        for _ in range(2):
            if not pending or self.is_cancelled():
                break
            try:
                rows = self._query({"from": {"id": list(pending.values())}, "options": {"return": fields}})
            except ToolExecutionError as exc:
                errors.update(dict.fromkeys(pending, f"read_failed: {exc}"))
                break
            if self.is_cancelled():
                break
            if rows is None:
                fields = local
                continue
            current = {}
            for row in rows:
                key = self._key(row.get("id")) if isinstance(row, dict) else ""
                if not key or key not in pending:
                    errors.update(dict.fromkeys(pending, "unexpected_response_id"))
                    return data, errors
                if key in current:
                    errors[key] = "duplicate_response_id"
                current[key] = row
            for key, row in current.items():
                del pending[key]
                if key not in errors:
                    data[key] = row
            if not current:
                break
        for key in pending:
            errors.setdefault(key, "missing_response")
        return data, errors

    def _route(self, row, bus_prop, override_prop, direct_only):
        # The inherited @@OverrideOutput can describe an ancestor, not the local switch.
        flag = row.get(f"@{override_prop}")
        if flag is not None and (type(flag) not in (bool, int) or flag not in (0, 1)):
            raise ValueError("invalid_override")
        override = None if flag is None else bool(flag)
        root = "parent" in row and row["parent"] is None
        direct = override is True or root
        if direct_only and not direct:
            if override is False and row.get("parent"):
                return None, override
            raise ValueError("unknown_inheritance")

        # @OutputBus can be a stale local placeholder on inherited routes.
        effective = row.get(f"@@{bus_prop}")
        local = row.get(f"@{bus_prop}")
        bus = local if direct and local is not None else effective
        if isinstance(bus, dict):
            valid = any(isinstance(bus.get(k), str) and bus[k].strip() for k in ("id", "name", "path"))
        else:
            valid = isinstance(bus, str) and bus.strip()
        if not valid:
            raise ValueError("missing_output_bus" if direct else "missing_effective_output_bus")
        return bus, override

    def _run_core(self, all_objects: List[Dict], page=None, *, direct_only: bool = False) -> ToolResult:
        try:
            objects = self._normalize_objects(all_objects)
        except ToolExecutionError as exc:
            return self._scope_failure(str(exc), page)
        targets = [obj for obj in objects if obj.get("type") not in
                   {"AudioFileSource", "SourcePlugin", "WorkUnit", "PhysicalFolder", "Folder"}]
        bus_prop = self._get_property_name("OutputBus")
        override_prop = self._get_property_name("OverrideOutput")
        issues, unverified, correct = [], [], []
        inherited = 0
        total = len(targets)
        for start in range(0, total, self._PROPERTY_BATCH_SIZE):
            if self.is_cancelled():
                return self._cancelled_result(page)
            batch = targets[start:start + self._PROPERTY_BATCH_SIZE]
            data, errors = self._read_bus_batch([obj["id"] for obj in batch], bus_prop, override_prop)
            for obj in batch:
                if self.is_cancelled():
                    return self._cancelled_result(page)
                key = self._key(obj["id"])
                row = data.get(key, {})
                try:
                    if key in errors:
                        raise ValueError(errors[key])
                    bus, override = self._route(row, bus_prop, override_prop, direct_only)
                except ValueError as exc:
                    unverified.append({"guid": obj["id"], "path": obj.get("path", ""), "reason": str(exc)})
                    continue
                if bus is None:
                    inherited += 1
                    continue
                record = {"obj": obj, "path": row.get("path") or obj.get("path", ""),
                          "bus": bus, "bus_name": self._format_bus_value(bus), "override": override}
                (issues if self._is_master_audio_bus(bus) else correct).append(record)
            self.update_progress(start + len(batch), total, page)

        if self.is_cancelled():
            return self._cancelled_result(page)
        self.update_progress(0, 0, page)
        self._display_results(unverified, correct, issues, page)
        if unverified:
            message = self._text("check_bus_incomplete", "{} routed to Master Audio Bus, {} unverified. {}",
                                 len(issues), len(unverified), unverified[0]["guid"])
        elif issues:
            message = self._text("check_bus_master_bus", "Routed to Master Audio Bus: {}", len(issues))
        else:
            message = self.t("check_bus_no_issue")
        self.log(message, page)
        return self._report(message, issues, success=not unverified, plan={
            "backend": "waapi", "read_only": True, "unverified": unverified,
            "summary": {"targets": total, "correct": len(correct), "master": len(issues),
                        "inherited_skipped": inherited, "unverified": len(unverified)},
        })

    def _text(self, key, default, *args):
        message = self.t(key, *args)
        return default.format(*args) if message == key else message

    def _scope_failure(self, reason, page):
        message = self._text("check_bus_scope_failed", "Unverified target scope. {}", reason)
        self.log(message, page)
        self.update_progress(0, 0, page)
        return self._report(message, [], success=False)

    def _cancelled_result(self, page):
        message = self._text("task_cancelled", "Operation cancelled.")
        self.log(message, page)
        self.update_progress(0, 0, page)
        return self._report(message, [], success=False)

    def _report(self, message, issues, *, success=True, plan=None):
        return ToolResult(
            success=success,
            message=message,
            items=issues,
            headers=['Name', 'Path', 'Actual Bus', 'OverrideOutput'],
            row_func=self._issue_row,
            filename_base="OutputBus_Report",
            can_fix=False,
            plan=plan,
        )

    def _issue_row(self, item: Dict) -> List[str]:
        return [item['obj'].get('name', ''), item['path'], item.get('bus_name', ''), str(item['override'])]

    def _format_bus_value(self, value: Any) -> str:
        if value is None:
            return ''
        if isinstance(value, dict):
            return str(value.get('name') or value.get('path') or value.get('id') or value)
        return str(value)

    def _is_master_audio_bus(self, value: Any) -> bool:
        master_id = self.MASTER_AUDIO_BUS_ID.strip('{}').lower()
        if isinstance(value, dict):
            bus_id = str(value.get('id') or '').strip('{}').lower()
            bus_name = str(value.get('name', ''))
            bus_path = str(value.get('path', ''))
        else:
            bus_id = bus_name = ""
            bus_path = str(value)
        names = (bus_name, bus_path.rsplit('\\', 1)[-1])
        if master_id in (bus_id, bus_path.strip('{}').lower()) or 'Master Audio Bus' in names:
            return True
        # New projects use Main Audio Bus with the same built-in GUID. Only
        # use the new display name as fallback when the response has no ID.
        return (not bus_id and BUS_NAME_ALIASES_2025['Master Audio Bus'] in names
                and is_2025_or_newer(getattr(self._context, "wwise_version", None)))

    def _get_scope(self) -> str:
        """Get scan scope from parameter widget."""
        if hasattr(self, '_param_scope_combo'):
            return 'project' if self._param_scope_combo.currentIndex() == 0 else 'selection'
        return 'selection'

    def _display_results(self, unverified: List[Dict], correct_list: List[Dict], issues: List[Dict], page):
        """Display check results"""
        for item in unverified[:10]:
            self.log(f"  ? {item['guid']} {item['path']} ({item['reason']})", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_bus_correct', len(correct_list)), page)
        for item in correct_list[:10]:
            self.log(f"  [OK] {item['obj'].get('name', '')} -> Bus: {item.get('bus_name', '')}", page)

        self.log(f"\n{'=' * 50}", page)
        self.log(self.t('check_bus_master_bus', len(issues)), page)
        for item in issues:
            self.log(
                f"  [X] {item['obj'].get('name', '')} -> Bus: {item.get('bus_name', '')} (Override={item['override']})",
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

    # ---- Scheduled task support ----

    def supports_scheduled(self) -> bool:
        """Scheduled execution is currently disabled globally."""
        # SCHEDULER_DISABLED: keep this tool out of execution queue flows.
        return False

    def get_params_snapshot(self) -> dict:
        """Return current GUI parameters."""
        direct = getattr(self, "_param_bus_direct_only", None)
        return {"scope": self._get_scope(), "bus_direct_only": bool(direct and direct.isChecked())}

    def apply_params_snapshot(self, params: dict) -> None:
        """Restore GUI parameters."""
        if hasattr(self, '_param_scope_combo') and isinstance(params, dict):
            self._param_scope_combo.setCurrentIndex(0 if params.get("scope") == "project" else 1)
        if hasattr(self, "_param_bus_direct_only") and isinstance(params, dict):
            self._param_bus_direct_only.setChecked(params.get("bus_direct_only", False))
