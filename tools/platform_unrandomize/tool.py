"""Preview random containers over WAAPI. Apply only an approved, saved WWU plan."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

from ..base_tool import BaseTool
from ..live_properties import check_scope
from ..registry import register_tool
from ..utils import ToolResult
from ..wwu_profiles import project_schema
from ..wwu_request import canonical_guid, validate_request
from ..check_streaming.transaction import TransactionError
from ..check_streaming.wwu_apply import recover
from . import offline


# Wwise represents Random vs Sequence as a single int property:
#   0 = Sequence
#   1 = Random
# This is true for both Wwise 2017 and 2022+ (validated against the sample
# project's RandomOrSequence value of 1 for Random mode).
RANDOM_MODE_VALUE = 1
RANDOM_OR_SEQUENCE_PROPERTY = "RandomOrSequence"

CONTAINER_TYPE_RANDOM_SEQUENCE = "RandomSequenceContainer"


class _ContainerPlan:
    """An online candidate. The WWU preview independently resolves saved children and Inclusion."""

    __slots__ = ("container_id", "container_name", "container_path", "kept_child", "to_disable")

    def __init__(
        self,
        container_id: str,
        container_name: str,
        container_path: str,
        kept_child: Dict[str, Any],
        to_disable: List[Dict[str, Any]],
    ):
        self.container_id = container_id
        self.container_name = container_name
        self.container_path = container_path
        self.kept_child = kept_child
        self.to_disable = to_disable


# ---------------------------------------------------------------------------
# Param widget
# ---------------------------------------------------------------------------

@register_tool(
    tool_id="platform_unrandomize",
    display_name="tool.platform_unrandomize.name",
    description="tool.platform_unrandomize.desc",
    help_key="tool.platform_unrandomize.help",
    category="smart_batch",
    order=206,
    icon="resources/icons/unrandom.svg",
    icon_theme_aware=True,
)
class PlatformUnrandomizeTool(BaseTool):
    """Per-platform unrandomization of Random-mode RandomSequenceContainers."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_supports_targets = ["selection", "ids", "paths"]
    _cli_can_export = True
    _cli_can_fix = True
    _cli_requires_filesystem = True
    _gui_uses_run = True
    _gui_renders_result = False  # GUI panel is the result surface (platform preview)

    # The live panel only refreshes platforms and scans the Wwise selection.
    def has_custom_button_row(self) -> bool:
        return True

    def hide_default_execute_button(self) -> bool:
        return True

    def __init__(self):
        super().__init__()
        self._param_widget: Optional[Any] = None

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        panel = self._param_widget
        mode = getattr(panel, "mode", "scan")
        return {
            "target": {"mode": "selection"},
            "tool_params": {
                "mode": mode,
                "platforms": panel.get_selected_platforms() if panel else [],
                "project_file": panel.get_project_file_path() if panel else "",
            },
            "behavior": {"apply_fix": False},
        }

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "WAAPI previews only. For approved writes use behavior.backend=wwu. "
                "Pass every target platform and every container in one tools run. "
                "Do not start one WATT process per platform or per container."
            ),
            "properties": {
                "platforms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": (
                        "Target platform names or GUIDs. Required. "
                        "Batch all platforms in one tools run, not N processes."
                    ),
                },
                "project_file": {
                    "type": "string",
                    "description": (
                        "WAAPI verifies the connected .wproj path and GUID. WWU requires an explicit saved .wproj."
                    ),
                },
            },
            "additionalProperties": False,
        }
        schema["allOf"] = [{"if": {"required": ["behavior"], "properties": {
            "behavior": {"required": ["recover"], "properties": {"recover": {"const": True}}}}},
            "then": {"properties": {"tool_params": {"required": ["project_file"]}}},
            "else": {"properties": {"tool_params": {"required": ["platforms"]}}}}]
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {
                "mode": "ids",
                "ids": [
                    "{00000000-0000-0000-0000-000000000001}",
                    "{00000000-0000-0000-0000-000000000002}",
                ],
            },
            "tool_params": {
                "platforms": ["Windows", "Android"],
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "WAAPI is read-only. Run a scan first and use plan.wwu_preview as the next request. "
            "Pass all platforms in tool_params.platforms and all containers in one target.ids. "
            "Do not spawn one WATT process per platform or container. Save and close the Wwise project. "
            "Run the WWU preview (behavior.backend=wwu) with explicit RandomSequenceContainer GUIDs. "
            "Check the exact Sound Inclusion changes, then pass its plan.plan_id as behavior.plan_id with --apply. "
            "Recover using behavior.backend=wwu, behavior.recover=true, tool_params.project_file and --apply."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or behavior.get("backend", "waapi") not in self._cli_supported_backends:
            return False, "behavior.backend must be waapi or wwu."
        if behavior.get("backend") == "wwu":
            valid, error = validate_request(params, can_write=True)
            if not valid or behavior.get("recover"):
                return valid, error.replace("Sound GUIDs", "RandomSequenceContainer GUIDs")
            if tool_params.get("mode", "scan") != "scan":
                return False, "Offline platform writes require an approved plan and --apply."
        elif not self._online_scan_allowed(behavior, tool_params):
            return False, self._online_write_error()
        platforms = tool_params.get("platforms")
        if not isinstance(platforms, list) or not platforms:
            return False, "tool_params.platforms must be a non-empty array of platform names or GUIDs."
        for index, value in enumerate(platforms):
            if not isinstance(value, str) or not value.strip():
                return False, f"tool_params.platforms[{index}] must be a non-empty string."
        project_file = tool_params.get("project_file")
        if project_file is not None and not isinstance(project_file, str):
            return False, "tool_params.project_file must be a string."
        return True, ""

    @staticmethod
    def _online_scan_allowed(behavior, options, *, panel=False):
        modes = ("scan", "refresh") if panel else ("scan",)
        return (behavior.get("backend", "waapi") == "waapi" and behavior.get("apply_fix", False) is False
                and behavior.get("dry_run", True) is True and "plan_id" not in behavior and "recover" not in behavior
                and options.get("mode", "scan") in modes)

    @staticmethod
    def _online_write_error():
        return ("WAAPI is read-only. Save and close the project, preview with behavior.backend=wwu, "
                "then pass that preview's plan.plan_id as behavior.plan_id with --apply.")

    def run(self, params: Dict[str, Any], context) -> Optional[ToolResult]:
        """Discover containers online. A fresh WWU preview is the only write authority."""
        if not isinstance(params, dict) or not isinstance(params.get("behavior", {}), dict):
            return ToolResult(False, "Params and behavior must be JSON objects.")
        behavior = params.get("behavior", {})
        if behavior.get("backend") == "wwu":
            return self._run_wwu(params, context)

        interactive = bool(getattr(context, "interactive", False))
        page = context.page if interactive else None
        panel = self._param_widget if interactive else None
        if panel is not None:
            panel.plans_ready.emit([])
        options = params.get("tool_params", {})
        if not isinstance(options, dict):
            return ToolResult(False, "tool_params must be a JSON object.")
        mode = options.get("mode", "scan")
        if not self._online_scan_allowed(behavior, options, panel=panel is not None):
            return ToolResult(False, self._online_write_error())

        try:
            path, guid, document = self._connected_project(options, context)
            project = document.find("ProjectInfo/Project")
            if panel is not None:
                panel.project_file_detected.emit(str(path))
            if mode == "refresh":
                offline.platform_names(project, [])  # Reject ambiguous saved platform names and GUIDs.
                rows = [{"name": p.get("Name"), "id": canonical_guid(p.get("ID")).strip("{}")}
                        for p in project.findall("Platforms/Platform")]
                if not rows:
                    raise ValueError(self.t("platform_unrandomize_no_platforms"))
                panel.platforms_loaded.emit(rows)
                self.log(self.t("platform_unrandomize_platforms_loaded", len(rows)), page)
                return None

            names = self._selected_platforms(project, options.get("platforms"))
            target = dict(params.get("target") or {})
            target.setdefault("mode", "selection")
            self._current_cli_target = target
            plans, summary = self._scan_target(target, context, page)
            if self.is_cancelled():
                raise InterruptedError(self.t("platform_unrandomize_cancelled"))
            # The user can switch projects while WAAPI is enumerating a large hierarchy.
            current, current_guid, current_doc = self._connected_project(options, context)
            if (
                (current, current_guid) != (path, guid)
                or current_doc.attrib != document.attrib
                or self._selected_platforms(current_doc.find("ProjectInfo/Project"), options["platforms"]) != names
            ):
                raise ValueError(self.t("platform_unrandomize_project_changed"))
            plan = {"backend": "waapi", "read_only": True, "project_file": str(path),
                    "project_guid": guid, "platforms": names}
            if plans:
                try:
                    project_schema(document)
                except ValueError:
                    summary += " " + self.t("platform_unrandomize_online_only")
                else:
                    plan["wwu_preview"] = {
                        "target": {"mode": "ids", "ids": [canonical_guid(p.container_id) for p in plans]},
                        "tool_params": {"project_file": str(path), "platforms": names},
                        "behavior": {"backend": "wwu", "apply_fix": False},
                    }
                    summary += " " + self.t("platform_unrandomize_next_wwu")
        except (OSError, ValueError, RuntimeError, TypeError, ET.ParseError) as exc:
            if panel is not None and mode == "refresh":
                panel.platforms_loaded.emit([])
            self.log(str(exc), page)
            return ToolResult(False, str(exc))

        if panel is not None:
            panel.plans_ready.emit(plans)
        self.log(summary, page)
        return ToolResult(True, summary, items=self._preview_items(plans, names), plan=plan,
                          headers=self._preview_headers(), row_func=self._preview_row,
                          filename_base="PlatformUnrandomize_Report", can_fix=False)

    def _connected_project(self, options, context):
        """Never treat a cached context path or user-supplied path as evidence of a live project."""
        response = self.safe_call_waapi("ak.wwise.core.object.get", {"from": {"ofType": ["Project"]}},
                                        {"return": ["id", "filePath"]})
        rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ValueError(self.t("platform_unrandomize_project_unverified"))
        row = rows[0]
        raw = row.get("filePath")
        if not isinstance(raw, str) or not Path(raw).is_absolute() or Path(raw).suffix.lower() != ".wproj":
            raise ValueError(self.t("platform_unrandomize_project_unverified"))
        path = Path(raw).resolve()
        if not path.is_file() or not path.samefile(raw):
            raise ValueError(self.t("platform_unrandomize_project_unverified"))
        tool_context = getattr(context, "tool_context", None) or self._context
        for requested in (options.get("project_file"), getattr(context, "project_file_path", ""),
                          getattr(tool_context, "project_file_path", "")):
            if not requested:
                continue
            candidate = Path(str(requested).strip().strip('"')).expanduser()
            if candidate.resolve() != path or not candidate.samefile(path):
                raise ValueError(self.t("platform_unrandomize_project_mismatch") + f" {requested} / {path}")

        doc = ET.parse(path).getroot()
        projects = doc.findall("ProjectInfo/Project")
        if doc.tag != "WwiseDocument" or doc.get("Type") != "Project" or len(projects) != 1:
            raise ValueError(self.t("platform_unrandomize_project_unverified"))
        try:
            guid = canonical_guid(row.get("id"))
            saved_guid = canonical_guid(projects[0].get("ID"))
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError(self.t("platform_unrandomize_project_unverified")) from exc
        if guid != saved_guid or guid == "{00000000-0000-0000-0000-000000000000}":
            raise ValueError(self.t("platform_unrandomize_project_mismatch") + f" {guid} / {saved_guid}")
        return path, guid, doc

    def _selected_platforms(self, project, selected):
        if not isinstance(selected, list) or not selected:
            raise ValueError(self.t("platform_unrandomize_no_platforms_selected"))
        requested = []
        for item in selected:
            if isinstance(item, dict):
                # A cached check box from a different project must not match by name alone.
                name, guid = item.get("name"), item.get("id")
                if name and guid:
                    if not isinstance(name, str) or not isinstance(guid, str):
                        raise ValueError(self.t("platform_unrandomize_project_changed"))
                    if offline.platform_names(project, [name])[1] != offline.platform_names(project, [guid])[1]:
                        raise ValueError(self.t("platform_unrandomize_project_changed"))
                item = guid or name
            if not isinstance(item, str) or not item.strip():
                raise ValueError(self.t("platform_unrandomize_no_platforms_selected"))
            requested.append(item)
        return offline.platform_names(project, requested)[1]

    def _query_objects(self, source, *, relation=None, fields=("id", "name", "type", "path")):
        args = {"from": source}
        if relation:
            args["transform"] = [{"select": [relation]}]
        response = self.safe_call_waapi("ak.wwise.core.object.get", args, {"return": list(fields)})
        rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not row.get("id")
                                             or ("type" in fields and not row.get("type")) for row in rows):
            raise ValueError(self.t("platform_unrandomize_incomplete_scan") + f" {source}")
        return rows

    def _resolve_target_objects(self, target: Dict[str, Any], context=None) -> List[Dict[str, Any]]:
        resolver = None
        if context is not None:
            tool_context = getattr(context, "tool_context", None)
            resolver = getattr(tool_context, "target_resolver", None) if tool_context else None
        if resolver is None and self._context:
            resolver = self._context.target_resolver
        if resolver:
            return resolver.resolve(target) or []

        mode = str(target.get("mode") or "selection")
        if mode == "selection":
            return self.get_selected_objects()
        if mode == "ids":
            return self._query_objects({"id": target.get("ids") or []})
        if mode == "paths":
            return self._query_objects({"path": target.get("paths") or []})
        raise ValueError("Expected target.mode=selection, ids or paths.")

    def _scan_plans(self, roots: List[Dict[str, Any]], page) -> List[_ContainerPlan]:
        containers = self._collect_random_containers(roots, page)
        plans: List[_ContainerPlan] = []
        for container in containers:
            if self.is_cancelled():
                self.log(self.t("platform_unrandomize_cancelled"), page)
                break
            plan = self._build_plan_for_container(container, page)
            if plan is not None:
                plans.append(plan)
        return plans

    def _preview_items(self, plans: List[_ContainerPlan], platform_names: List[str]) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        for plan in plans:
            disable_count = len(plan.to_disable)
            per_platform = {name: disable_count for name in platform_names}
            disabled_text = ", ".join(
                self.t("platform_unrandomize_preview_disabled_format", name, disable_count)
                for name in platform_names
            )
            items.append({
                "container_id": plan.container_id,
                "container_name": plan.container_name,
                "container_path": plan.container_path,
                "kept_child": (plan.kept_child or {}).get("name") or "",
                "disable_count": disable_count,
                "disabled_per_platform": per_platform,
                "disabled_text": disabled_text,
            })
        return items

    def _preview_headers(self) -> List[str]:
        return [
            self.t("platform_unrandomize_preview_col_container"),
            self.t("platform_unrandomize_preview_col_path"),
            self.t("platform_unrandomize_preview_col_kept"),
            self.t("platform_unrandomize_preview_col_disabled_count"),
        ]

    def _run_wwu(self, params, context):
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        behavior, options = params["behavior"], params["tool_params"]
        project = Path(options["project_file"]).absolute()
        writing = behavior.get("apply_fix", False)
        if writing:
            policy = getattr(context, "permission_policy", None)
            if policy is None:
                return ToolResult(False, "WWU writes require confirmed write and filesystem permissions.")
            policy.require_write("This tool edits platform-specific Sound Inclusion values.")
            policy.require_filesystem("The WWU transaction writes files and its recovery journal.")
        try:
            if behavior.get("recover"):
                report = recover(project)
                return ToolResult(True, f"WWU recovery: {report['status']} ({report['files']} files).",
                                  plan={"backend": "wwu", "project_file": str(project), "recovery": report})
            ids = [canonical_guid(guid) for guid in params["target"]["ids"]]

            def load():
                return offline.read_plan(project.resolve(), ids, options["platforms"], self.is_cancelled)

            snap = offline.apply(project, behavior["plan_id"], load, self.is_cancelled) if writing else load()
        except TransactionError as exc:
            return ToolResult(False, str(exc), plan=exc.as_plan(project))
        except (OSError, ValueError) as exc:
            return ToolResult(False, str(exc))
        plan = snap.plan
        count = len(plan["changes"])
        skipped = sum(row["status"] == "skipped" or bool(row.get("skipped_platforms")) for row in plan["coverage"])
        message = (self.t("platform_unrandomize_offline_verified", count, plan["verification"]["work_units_written"])
                   if writing else self.t("platform_unrandomize_offline_preview", count, skipped))
        self.log(message)
        return ToolResult(True, message, items=plan["coverage"], plan=plan, can_fix=bool(count) and not writing,
                          headers=["GUID", "Name", "Container", "Status", "Skipped platforms", "Reason"],
                          row_func=lambda row: [row["guid"], row["name"], row.get("container_name", ""), row["status"],
                                                ", ".join(row.get("skipped_platforms", [])), row["reason"]],
                          filename_base="PlatformUnrandomize_Report")

    def _preview_row(self, item: Dict[str, Any]) -> List[str]:
        return [
            item.get("container_name", ""),
            item.get("container_path", ""),
            item.get("kept_child", ""),
            item.get("disabled_text", ""),
        ]

    def _scan_target(self, target, context, page) -> Tuple[List[_ContainerPlan], str]:
        if target["mode"] == "ids":
            target = {**target, "ids": [canonical_guid(key) for key in target.get("ids") or []]}
        roots = self._resolve_target_objects(target, context)
        if target["mode"] in ("ids", "paths"):
            roots = check_scope(target, roots)
        if not roots:
            return [], self.t("platform_unrandomize_no_selection")
        self.log(self.t("platform_unrandomize_scanning", len(roots)), page)
        plans = self._scan_plans(roots, page)
        if self.is_cancelled():
            return [], self.t("platform_unrandomize_cancelled")
        summary = self.t("platform_unrandomize_scanned_summary", len(plans))
        return plans, summary if plans else self.t("platform_unrandomize_scan_zero")

    # ------------------------------------------------------------------
    # Scan helpers
    # ------------------------------------------------------------------

    def _collect_random_containers(
        self,
        roots: List[Dict[str, Any]],
        page,
    ) -> List[Dict[str, Any]]:
        """Recursively collect Random-mode RandomSequenceContainer descendants.

        Strategy: for each root, ask Wwise for descendants of the matching type
        in one call; for the root itself, check by type and add it if eligible.
        """
        seen_ids: set[str] = set()
        result: List[Dict[str, Any]] = []

        for root in roots:
            if self.is_cancelled():
                return result
            # 1) Root itself, if it's a RandomSequenceContainer.
            if root.get("type") == CONTAINER_TYPE_RANDOM_SEQUENCE:
                rid = root.get("id")
                if rid and rid not in seen_ids:
                    seen_ids.add(rid)
                    result.append(root)
            # 2) All descendants in one query, filtered by type in Python
            #    (WAQL-style "where" transforms are not supported in Wwise 2017).
            for obj in self._query_objects({"id": [root["id"]]}, relation="descendants"):
                # Filter by type in Python instead of WAQL
                if obj.get("type") != CONTAINER_TYPE_RANDOM_SEQUENCE:
                    continue
                oid = obj.get("id")
                if oid and oid not in seen_ids:
                    seen_ids.add(oid)
                    result.append(obj)

        # Filter to Random mode only (RandomOrSequence == 1).
        random_only: List[Dict[str, Any]] = []
        for obj in result:
            if self.is_cancelled():
                return random_only
            if self._is_random_mode(obj):
                random_only.append(obj)
        return random_only

    def _is_random_mode(self, container: Dict[str, Any]) -> bool:
        """Return True if RandomOrSequence == 1 (Random)."""
        cid = container["id"]
        rows = self._query_objects({"id": [cid]}, fields=("id", f"@{RANDOM_OR_SEQUENCE_PROPERTY}"))
        if len(rows) != 1 or canonical_guid(rows[0]["id"]) != canonical_guid(cid):
            raise ValueError(self.t("platform_unrandomize_incomplete_scan") + f" {cid}")
        row = rows[0]
        # Wwise returns the value either at "@RandomOrSequence" or under the bare name.
        value = row.get(f"@{RANDOM_OR_SEQUENCE_PROPERTY}")
        if value is None:
            value = row.get(RANDOM_OR_SEQUENCE_PROPERTY)
        if value not in (0, 1, "0", "1"):
            raise ValueError(self.t("platform_unrandomize_incomplete_scan") + f" {cid}.RandomOrSequence")
        return int(value) == RANDOM_MODE_VALUE

    def _build_plan_for_container(
        self,
        container: Dict[str, Any],
        page,
    ) -> Optional[_ContainerPlan]:
        """Read children, pick index 0 as kept, the rest become disable targets."""
        t = self.t
        cid = container["id"]
        cname = container.get("name") or cid
        cpath = container.get("path") or ""

        children = self._query_objects({"id": [cid]}, relation="children")
        if not children:
            self.log(t("platform_unrandomize_container_no_children", cname), page)
            return None
        if len(children) <= 1:
            self.log(t("platform_unrandomize_container_one_child", cname), page)
            return None

        kept = children[0]
        to_disable = list(children[1:])
        return _ContainerPlan(
            container_id=cid,
            container_name=cname,
            container_path=cpath,
            kept_child=kept,
            to_disable=to_disable,
        )
