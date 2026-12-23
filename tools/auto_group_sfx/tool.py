"""
Auto Group SFX
"""
import hashlib
import json
import re
from collections import defaultdict
from typing import Optional, List, Dict, Callable, Any

from ..registry import register_tool
from ..base_tool import BaseTool
from ..live_properties import check_scope
from ..utils import ToolResult, finish_undo_group, report_undo_failure


_FIELDS = ["id", "name", "type", "path", "parent"]
_CONTAINER = "RandomSequenceContainer"
_NUMBERED = re.compile(r"^(.+?)_(\d+)$")


def _id(obj):
    key = obj.get("id") if isinstance(obj, dict) else obj
    if (not isinstance(key, str) or not key.strip() or "\\" in key or "/" in key
            or key.strip("{}").replace("-", "") == "0" * 32):
        return ""
    return key.strip("{}").casefold()


def _parent_path(obj):
    path = obj.get("path") or ""
    return path.rpartition("\\")[0]


def _chunks(items, size=200):
    for index in range(0, len(items), size):
        yield items[index:index + size]


@register_tool(
    tool_id="auto_group_sfx",
    display_name='tool.auto_group_sfx.name',
    description='tool.auto_group_sfx.desc',
    help_key='tool.auto_group_sfx.help',
    category='smart_batch',
    order=203,
    icon="resources/icons/group.svg",
    icon_theme_aware=True,
    translations={}
)
class AutoGroupSfxTool(BaseTool):
    """Auto group SFX by name prefix"""

    SCOPE_SELECTED = "selected"
    SCOPE_SELECTED_AND_DIRECT_CHILDREN = "selected_and_direct_children"
    SCOPE_SELECTED_AND_DESCENDANTS = "selected_and_descendants"
    _TARGET_SCOPE_OPTIONS = (
        (SCOPE_SELECTED, "auto_group_sfx_scope_selected"),
        (SCOPE_SELECTED_AND_DIRECT_CHILDREN, "auto_group_sfx_scope_selected_children"),
        (SCOPE_SELECTED_AND_DESCENDANTS, "auto_group_sfx_scope_selected_descendants"),
    )
    _DEFAULT_TARGET_SCOPE = SCOPE_SELECTED_AND_DESCENDANTS

    _auto_fix_text_key = 'auto_group_sfx_auto_execute_group_move'
    _cli_supported = True
    _cli_supported_backends = ("waapi",)
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = True
    _VALID_SCOPES = {
        SCOPE_SELECTED,
        SCOPE_SELECTED_AND_DIRECT_CHILDREN,
        SCOPE_SELECTED_AND_DESCENDANTS,
    }

    def __init__(self):
        super().__init__()

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        params = super().build_params_from_gui(page)
        auto_move = False
        if hasattr(self, "_param_auto_move") and self._param_auto_move is not None:
            auto_move = bool(self._param_auto_move.isChecked())
        params["tool_params"] = {
            "scope": self._read_target_scope(),
            "auto_move": auto_move,
        }
        return params

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["behavior"]["properties"]["plan_id"] = {
            "type": "string", "pattern": "^[0-9a-f]{64}$",
            "description": "Optional fingerprint of the approved grouping preview.",
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Auto Group SFX options. "
                "Default scope is selected_and_descendants (includes nested mixers). "
                "Multiple mixers or Sounds: one tools run with target.ids, not N processes."
            ),
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": [
                        self.SCOPE_SELECTED,
                        self.SCOPE_SELECTED_AND_DIRECT_CHILDREN,
                        self.SCOPE_SELECTED_AND_DESCENDANTS,
                    ],
                    "default": self._DEFAULT_TARGET_SCOPE,
                    "description": (
                        "Which Sound objects to group relative to the resolved targets. "
                        "Default selected_and_descendants includes nested Actor-Mixers. "
                        "Use selected_and_direct_children to skip nested mixers."
                    ),
                },
                "auto_move": {
                    "type": "boolean",
                    "default": False,
                    "description": "Move same-parent Sound variants into verified new Random Containers.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_write_recipe(self) -> str:
        return (
            "Default is dry-run. --apply creates Random Containers "
            "(and moves Sounds when auto_move is true). "
            "Default scope is selected_and_descendants (includes nested mixers). "
            "Groups stay within one parent. Existing names are protected. "
            "Pass behavior.plan_id from preview to reject changed groups. "
            "Multiple mixers/sounds: one `tools run auto_group_sfx` with target.ids."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params", {})
        if tool_params is None:
            tool_params = {}
        if not isinstance(tool_params, dict):
            return False, "tool_params must be a JSON object."
        scope = tool_params.get("scope")
        if scope is not None and (not isinstance(scope, str) or scope not in self._VALID_SCOPES):
            allowed = ", ".join(sorted(self._VALID_SCOPES))
            return False, f"tool_params.scope must be one of: {allowed}."
        if "auto_move" in tool_params and not isinstance(tool_params["auto_move"], bool):
            return False, "tool_params.auto_move must be a boolean."
        behavior = params.get("behavior", {})
        if not isinstance(behavior, dict) or not isinstance(behavior.get("apply_fix", False), bool):
            return False, "behavior.apply_fix must be a boolean."
        if behavior.get("backend", "waapi") != "waapi":
            return False, "auto_group_sfx requires WAAPI."
        if not isinstance(params.get("target", {}), dict):
            return False, "target must be a JSON object."
        if "plan_id" in behavior and (
                not isinstance(behavior["plan_id"], str) or not re.fullmatch("[0-9a-f]{64}", behavior["plan_id"])):
            return False, "behavior.plan_id must be a preview SHA-256."
        return True, ""

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        valid, error = self.validate_params(params)
        if not valid or self.is_cancelled():
            return self._group_result(error or self.t("task_cancelled"), [], can_fix=False, success=False)
        tool_params = self._extract_tool_params(params)
        scope = tool_params.get("scope") or self._DEFAULT_TARGET_SCOPE
        auto_move = bool(tool_params.get("auto_move", False))
        behavior = params.get("behavior", {})
        apply_fix = behavior.get("apply_fix", False)
        if apply_fix and context and getattr(context, "permission_policy", None):
            context.permission_policy.require_write(
                "This tool creates Random Containers and may move Sound objects."
            )

        target = dict(params.get("target") or {"mode": "selection"})
        self._current_cli_target = target
        try:
            selected = self._resolve_target_objects(target, context)
            self._check_cancelled()
            if target.get("mode") in ("ids", "paths"):
                selected = check_scope(target, selected)
            self._print_selected(selected, None)
            # The project resolver already returned the complete descendant tree.
            if target.get("mode") == "project":
                scope = self.SCOPE_SELECTED
            sounds = self._find_sounds(selected, None, scope)
            self._check_cancelled()
        except (ValueError, RuntimeError, OSError) as exc:
            return self._group_result(str(exc), [], can_fix=False, success=False)

        groups = self._groups_ready_to_create(self._group_sounds_by_prefix(sounds, None), None)
        items = self._group_plan_items(groups)
        # Directly selected Sounds may hide a conflicting, unselected sibling.
        # A project or an expanded Mixer already supplied that sibling set.
        if target.get("mode") != "project" and (not apply_fix or "plan_id" in behavior):
            incomplete = {_parent_path(sound) for sound in sounds if sound.get("_direct")}
            candidates = [row for row in items if row["parent_path"] in incomplete and row["status"] == "planned"]
            try:
                for batch in _chunks(candidates):
                    self._preflight(batch)
            except (ValueError, RuntimeError, OSError) as exc:
                return self._group_result(str(exc), items, can_fix=False, success=False)
            if any(row["status"] == "failed" for row in candidates):
                return self._group_result(self.t("auto_group_sfx_stale"), items, can_fix=False, success=False)
        binding = sorted((row["target_path"], _id(row["parent_id"]), row["status"],
                          sorted(zip(row["member_ids"], row["member_paths"]))) for row in items)
        project = getattr(self._context, "project_file_path", "") or ""
        digest = hashlib.sha256(json.dumps([str(project), auto_move, binding]).encode("utf-8")).hexdigest()
        plan = {"plan_id": digest, "auto_move": auto_move, "groups": len(items)}
        self.verify_live_plan(plan)
        if apply_fix and behavior.get("plan_id", digest) != digest:
            return self._group_result(self.t("auto_group_sfx_stale"), items, can_fix=False, success=False, plan=plan)
        if not items:
            message = self.t("auto_group_sfx_no_groups" if sounds else "auto_group_sfx_no_sound")
            self.log(message, None)
            return self._group_result(message, [], can_fix=False, plan=plan)

        conflict_count = sum(item["status"] == "conflict" for item in items)
        if not apply_fix:
            if getattr(context, "interactive", False):
                # The GUI repeats the same params after its confirmation prompt.
                params.setdefault("behavior", {})["plan_id"] = digest
            message = self.t("auto_group_sfx_preview").format(len(items) - conflict_count, conflict_count)
            self.log(message, None)
            return self._group_result(message, items, can_fix=len(items) > conflict_count, plan=plan)

        created, failed, moved = self._execute_grouping(groups, auto_move, None, outcome=plan)
        plan.update(created=created, failed_groups=failed, moved=moved)
        message = self.t("auto_group_sfx_summary").format(created, moved, failed)
        if self.is_cancelled():
            message = self.t("task_cancelled") + " · " + message
        self.log(message, None)
        result = self._group_result(
            message, items, can_fix=False, success=not failed and not self.is_cancelled(), plan=plan
        )
        return report_undo_failure(result, plan)

    def _check_cancelled(self):
        if self.is_cancelled():
            raise InterruptedError(self.t("task_cancelled"))

    def _groups_ready_to_create(self, groups, page):
        """A prefix may have independent groups under multiple parents."""
        ready = {}
        targets = {}
        for prefix, candidates in groups.items():
            by_parent = defaultdict(list)
            bare = set()
            for sound in candidates:
                if _NUMBERED.fullmatch(sound["name"]):
                    by_parent[_parent_path(sound).casefold()].append(sound)
                elif sound["name"].casefold() == prefix.casefold():
                    bare.add(_parent_path(sound).casefold())
            for members in by_parent.values():
                if len(members) < 2:
                    continue
                parent = _parent_path(members[0])
                parent_ids = {_id(m.get("parent")) for m in members if _id(m.get("parent"))}
                parent_ref = next((m["parent"] for m in members if _id(m.get("parent"))), "")
                names = [m["name"] for m in members]
                reason = ""
                if not parent or len(parent_ids) > 1 or len(set(n.casefold() for n in names)) != len(names):
                    reason = "ambiguous_parent_or_members"
                if parent.casefold() in bare or any(m.get("_name_conflict") for m in members):
                    reason = "existing_name"
                row = {
                    "group": prefix, "parent_path": parent, "target_path": parent + "\\" + prefix,
                    "parent_id": parent_ref["id"] if isinstance(parent_ref, dict) else parent_ref,
                    "member_count": len(members), "members": names,
                    "member_ids": [s["id"] for s in members], "member_paths": [s.get("path", "") for s in members],
                    "status": "conflict" if reason else "planned", "reason": reason,
                    "container_id": "", "created": False, "moved_ids": [], "failed_ids": [],
                }
                key = row["target_path"].casefold()
                if key in targets:
                    row.update(status="conflict", reason="duplicate_destination")
                    targets[key].update(status="conflict", reason="duplicate_destination")
                targets[key] = row
                ready.setdefault(prefix, []).append(row)
        return ready

    @staticmethod
    def _group_plan_items(groups):
        return [row for group in groups.values() for row in group]

    def _group_result(self, message, items, *, can_fix, success=True, plan=None):
        return ToolResult(
            success=success, message=message, items=items, plan=plan,
            headers=["Group", "Member Count", "Members", "Destination", "Status", "Moved", "Reason"],
            row_func=self._group_row, filename_base="AutoGroupSFX_Report", can_fix=can_fix,
        )

    def _group_row(self, item: Dict) -> List[str]:
        return [
            item.get("group", ""), str(item.get("member_count", 0)), ", ".join(item.get("members") or []),
            item.get("target_path", ""), item.get("status", ""), str(len(item.get("moved_ids", []))),
            item.get("reason", ""),
        ]

    def _resolve_target_objects(self, target: Dict[str, Any], context=None) -> List[Dict]:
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
            return self._read({"id": target.get("ids") or []}, _FIELDS)
        if mode == "paths":
            return self._read({"path": target.get("paths") or []}, _FIELDS)
        if mode == "waql":
            query = str(target.get("query") or target.get("waql") or "").strip()
            if not query:
                return []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"waql": query, "options": {"return": ["id", "name", "type", "path"]}},
            )
            return result.get("return", []) if result else []
        if mode == "project":
            root = target.get("root") or "\\Actor-Mixer Hierarchy"
            return self._read({"path": [root]}, _FIELDS, "descendants")
        return []

    def _read_target_scope(self) -> str:
        """Read selected target scope from the parameter widget."""
        if hasattr(self, '_param_target_scope'):
            index = self._param_target_scope.currentIndex()
            if 0 <= index < len(self._TARGET_SCOPE_OPTIONS):
                return self._TARGET_SCOPE_OPTIONS[index][0]
        return self._DEFAULT_TARGET_SCOPE

    def _read(self, source, fields, selector=None):
        self._check_cancelled()
        args = {"from": source, "options": {"return": fields}}
        if selector:
            args["transform"] = [{"select": [selector]}]
        result = self.safe_call_waapi("ak.wwise.core.object.get", args)
        self._check_cancelled()
        rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not _id(row) for row in rows):
            raise ValueError("Incomplete WAAPI object.get response")
        return rows

    def _find_sounds(
        self, selected: List[Dict], page, target_scope: str = SCOPE_SELECTED_AND_DESCENDANTS,
    ) -> List[Dict]:
        """Expand independent roots in batches. Sound objects cannot contain other Sounds."""
        objects = {}
        roots = []
        for obj in selected:
            self._check_cancelled()
            key = _id(obj)
            if not key:
                raise ValueError("Missing target ID")
            if key in objects:
                if objects[key].get("path") != obj.get("path"):
                    raise ValueError(f"Conflicting paths for {key}")
                continue
            objects[key] = obj
            if target_scope != self.SCOPE_SELECTED and obj.get("type") != "Sound":
                roots.append(obj)
        selector = "children" if target_scope == self.SCOPE_SELECTED_AND_DIRECT_CHILDREN else "descendants"
        if selector == "descendants" and roots:
            paths = {obj["path"].casefold() for obj in roots if obj.get("path")}

            def covered(obj):
                parent = _parent_path(obj).casefold()
                while parent:
                    if parent in paths:
                        return True
                    parent = parent.rpartition("\\")[0]
                return False

            roots = [obj for obj in roots if not covered(obj)]
        direct_sounds = {key for key, obj in objects.items() if obj.get("type") == "Sound"}
        for i, batch in enumerate(_chunks(roots)):
            ids = [obj["id"] for obj in batch]
            for child in self._read({"id": ids}, _FIELDS, selector):
                key = _id(child)
                if key in objects and objects[key].get("path") != child.get("path"):
                    raise ValueError(f"Object moved during lookup: {child['id']}")
                objects[key] = child
                direct_sounds.discard(key)
            self.update_progress(min((i + 1) * 200, len(roots)), len(roots), page)

        by_path = {obj["path"].casefold(): obj for obj in objects.values() if obj.get("path")}
        sounds = []
        for obj in objects.values():
            if obj.get("type") != "Sound":
                continue
            name = obj.get("name")
            if not name:
                raise ValueError(f"Missing Sound name: {obj['id']}")
            sound = dict(obj)
            if _id(obj) in direct_sounds:
                sound["_direct"] = True
            parent = _parent_path(obj)
            owner = by_path.get(parent.casefold(), {})
            if not _id(obj.get("parent")) and owner:
                sound["parent"] = {"id": owner["id"]}
            match = _NUMBERED.fullmatch(name)
            if match:
                prefix = match.group(1)
                if ((parent + "\\" + prefix).casefold() in by_path or
                        (owner.get("type") == _CONTAINER and owner.get("name", "").casefold() == prefix.casefold())):
                    sound["_name_conflict"] = True
            sounds.append(sound)
        return sounds

    def _group_sounds_by_prefix(self, sounds: List[Dict], page) -> Dict[str, List[Dict]]:
        groups = {}
        for sound in sounds:
            name = sound.get("name", "")
            match = _NUMBERED.fullmatch(name)
            prefix = match.group(1) if match else name
            groups.setdefault(prefix, []).append(sound)
        return groups

    def _preflight(self, rows):
        """Verify complete sibling sets before creating anything in these parents."""
        paths = list(dict.fromkeys(row["parent_path"] for row in rows))
        parents = {}
        for parent in self._read({"path": paths}, ["id", "type", "name", "path", "childrenCount"]):
            path = parent.get("path")
            if path not in paths or path in parents:
                raise ValueError(f"Ambiguous parent: {path}")
            parents[path] = parent
        ids = [p["id"] for p in parents.values()]
        children = self._read({"id": ids}, _FIELDS, "children") if ids else []
        by_parent = defaultdict(dict)
        names = set()
        parent_ids = {_id(parent) for parent in parents.values()}
        if len(parent_ids) != len(parents):
            raise ValueError("Ambiguous parent IDs")
        seen_children = set()
        for child in children:
            parent_id = _id(child.get("parent"))
            key = _id(child)
            if parent_id not in parent_ids or key in seen_children or not child.get("name") or not child.get("path"):
                raise ValueError(f"Ambiguous sibling: {child['id']}")
            seen_children.add(key)
            by_parent[parent_id][key] = child
            names.add((parent_id, child["name"].casefold()))
        for row in rows:
            parent = parents.get(row["parent_path"], {})
            pid = _id(parent)
            siblings = by_parent[pid]
            if (not pid or (row["parent_id"] and _id(row["parent_id"]) != pid)
                    or type(parent.get("childrenCount")) is not int or parent["childrenCount"] != len(siblings)):
                row.update(status="failed", reason="unverified_parent")
                continue
            row["parent_id"] = parent["id"]
            if (pid, row["group"].casefold()) in names or (
                parent.get("type") == _CONTAINER and parent.get("name", "").casefold() == row["group"].casefold()
            ):
                row.update(status="conflict", reason="existing_name")
                continue
            for key, name, path in zip(row["member_ids"], row["members"], row["member_paths"]):
                sound = siblings.get(_id(key), {})
                if not self._same_sound(row, sound, name, path):
                    row.update(status="failed", reason=f"changed_sound {key}")
                    break
        return parent_ids | seen_children

    def _verified_containers(self, rows, *, empty):
        """Check actual identity and random mode, including the 2017 property accessor."""
        if not rows:
            return []
        fields = _FIELDS + ["childrenCount", "@RandomOrSequence"]
        ids = [row["container_id"] for row in rows]
        found = self._read({"id": ids}, fields)
        objects = {_id(obj): obj for obj in found}
        if len(objects) != len(found) or objects.keys() - {_id(key) for key in ids}:
            raise ValueError("Unexpected or repeated container IDs")
        verified = []
        for row in rows:
            obj = objects.get(_id(row["container_id"]), {})
            mode = obj.get("@RandomOrSequence", obj.get("RandomOrSequence"))
            count = obj.get("childrenCount")
            if (obj.get("type") != _CONTAINER or obj.get("name") != row["group"]
                    or obj.get("path") != row["target_path"] or _id(obj.get("parent")) != _id(row["parent_id"])
                    or str(mode) != "1" or type(count) is not int or count < 0 or (empty and count)):
                row.update(status="failed", reason="unverified_container")
                continue
            row.update(created=True, status="created")
            verified.append((row, count))
        return verified

    def _verify_moves(self, rows):
        confirmed = self._verified_containers(rows, empty=False)
        if not confirmed:
            return
        ids = [row["container_id"] for row, _ in confirmed]
        actual = defaultdict(dict)
        seen = set()
        parents = {_id(value) for value in ids}
        expected = {_id(key) for row, _ in confirmed for key in row["member_ids"]}
        for child in self._read({"id": ids}, _FIELDS, "children"):
            key, parent = _id(child), _id(child.get("parent"))
            if key in seen or (parent not in parents and key not in expected):
                raise ValueError(f"Unexpected or duplicate child {child['id']}")
            seen.add(key)
            if parent in parents:
                actual[parent][key] = child
        for row, count in confirmed:
            children = actual[_id(row["container_id"])]
            for key, name in zip(row["member_ids"], row["members"]):
                obj = children.get(_id(key), {})
                if (key not in row["failed_ids"] and obj.get("type") == "Sound" and obj.get("name") == name
                        and obj.get("path") == row["target_path"] + "\\" + name):
                    row["moved_ids"].append(key)
                elif key not in row["failed_ids"]:
                    row["failed_ids"].append(key)
            extra = children.keys() - {_id(key) for key in row["member_ids"]}
            if extra or count != len(children) or row["failed_ids"]:
                row.update(status="partial", reason=(f"unverified_moves {row['failed_ids']} extra {sorted(extra)} "
                                                    f"children {len(children)}/{count}"))
            else:
                row["status"] = "moved"

    def _apply_batch(self, rows, occupied, auto_move, delay, page):
        pending = []
        for row in rows:
            if row["status"] != "planned":
                continue
            self._check_cancelled()
            try:
                created = self.call_waapi("ak.wwise.core.object.create", {
                    "parent": row["parent_id"], "type": _CONTAINER, "name": row["group"],
                    "@RandomOrSequence": 1, "onNameConflict": "fail",
                }, delay=delay)
                if (not isinstance(created, dict) or created.get("error") or not _id(created)
                        or _id(created) in occupied):
                    raise ValueError("Missing or reused container ID")
                occupied.add(_id(created))
                row["container_id"] = created["id"]
                pending.append(row)
            except Exception as exc:
                row.update(status="failed", reason=str(exc))
                self._check_cancelled()

        confirmed = [row for row, _ in self._verified_containers(pending, empty=True)]
        if not auto_move or not confirmed:
            return

        # Creating a batch may take seconds on 2017. Recheck all member identities
        # before moving them, even if the original parent snapshot looked valid.
        ids = [key for row in confirmed for key in row["member_ids"]]
        members = {}
        for batch in _chunks(ids):
            requested = {_id(key) for key in batch}
            for sound in self._read({"id": batch}, _FIELDS):
                key = _id(sound)
                if key in members or key not in requested:
                    raise ValueError(f"Ambiguous Sound {key}")
                members[key] = sound
        moved = []
        for row in confirmed:
            if any(not self._same_sound(row, members.get(_id(key), {}), name, path)
                   for key, name, path in zip(row["member_ids"], row["members"], row["member_paths"])):
                row.update(status="failed", reason="sound_changed_before_move")
                continue
            moved.append(row)
            for key in row["member_ids"]:
                self._check_cancelled()
                try:
                    response = self.call_waapi("ak.wwise.core.object.move", {
                        "object": key, "parent": row["container_id"], "onNameConflict": "fail",
                    }, delay=delay)
                    if (not isinstance(response, dict) or response.get("error")
                            or ("id" in response and _id(response) != _id(key))):
                        raise ValueError(f"Move rejected for {key}")
                except Exception as exc:
                    row["failed_ids"].append(key)
                    self.log(f"  {key} · {exc}", page)
                    self._check_cancelled()
        self._verify_moves(moved)

    @staticmethod
    def _same_sound(row, sound, name, path):
        return (sound.get("type") == "Sound" and sound.get("name") == name
                and sound.get("path") == path and _parent_path(sound) == row["parent_path"]
                and _id(sound.get("parent")) == _id(row["parent_id"]))

    def _execute_grouping(self, groups_to_create: Dict, auto_move: bool, page, *, outcome=None):
        rows = self._group_plan_items(groups_to_create)
        if rows and rows[0].get("type") == "Sound":
            rows = self._group_plan_items(self._groups_ready_to_create(self._group_sounds_by_prefix(rows, page), page))
        ready = [row for row in rows if row["status"] == "planned"]
        delay = getattr(self._context, "waapi_delay", 0) or 0.1
        undo = None
        try:
            for start, batch in enumerate(_chunks(ready)):
                if self.is_cancelled():
                    break
                try:
                    occupied = self._preflight(batch)
                    if any(row["status"] == "planned" for row in batch):
                        self._check_cancelled()
                        if undo is None:
                            undo = self.begin_undo_group("Auto Group SFX")
                        self._apply_batch(batch, occupied, auto_move, delay, page)
                except (RuntimeError, OSError, ValueError) as exc:
                    for item in batch:
                        if item["status"] in ("planned", "created"):
                            item.update(status="failed", reason=str(exc))
                self.update_progress(min((start + 1) * 200, len(ready)), len(ready), page)
        finally:
            self.update_progress(0, 0, page)
            finish_undo_group(undo, "Auto Group SFX", outcome)
        created = moved = failed = 0
        for item in rows:
            if item["status"] == "planned":
                item.update(status="cancelled", reason=self.t("task_cancelled"))
            created += int(item["created"])
            moved += len(item["moved_ids"])
            if item["status"] not in ("created", "moved"):
                failed += 1
                self.log(f"  {item['target_path']} · {item['status']} · {item['reason']}", page)
        return created, failed, moved

    def _print_selected(self, objects: List[Dict], page):
        """Print selected objects"""
        if not objects:
            return
        self.log(f"\nSelected: {len(objects)}:", page)
        for obj in objects[:10]:
            self.log(f"  - {obj.get('name', '')} ({obj.get('type', '')})", page)
        if len(objects) > 10:
            self.log(f"  ... and {len(objects)-10} more", page)

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
