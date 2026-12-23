# -*- coding: utf-8 -*-
"""CLI contract tests for Auto Group SFX."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.tools.auto_group_sfx.tool import AutoGroupSfxTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import ToolResult


class _Resolver:
    def __init__(self, objects):
        self.objects = list(objects)

    def resolve(self, target):
        return list(self.objects)


class _FakePolicy:
    def __init__(self):
        self.write_reasons = []
        self.filesystem_reasons = []

    def require_write(self, reason=""):
        self.write_reasons.append(reason)

    def require_filesystem(self, reason=""):
        self.filesystem_reasons.append(reason)


class _ToolContext:
    def __init__(self, objects):
        self.target_resolver = _Resolver(objects)


def _sound(obj_id, name):
    return {
        "id": obj_id,
        "name": name,
        "type": "Sound",
        "path": f"\\Actor-Mixer Hierarchy\\{name}",
    }


def _context(objects, policy=None):
    return ToolExecutionContext(
        tool_context=_ToolContext(objects),
        permission_policy=policy,
        headless=True,
        params={},
        target={"mode": "ids", "ids": [obj["id"] for obj in objects]},
    )


def _tool():
    tool = AutoGroupSfxTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    return tool


def test_supports_cli_native_ready():
    tool = AutoGroupSfxTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["mutates_project"] is True
    assert caps["can_fix"] is True
    assert "selection" in caps["supports_targets"]


def test_schema_includes_scope_and_auto_move():
    schema = AutoGroupSfxTool().get_param_schema()
    assert schema["properties"]["behavior"]["properties"]["backend"]["enum"] == ["waapi"]
    props = schema["properties"]["tool_params"]["properties"]
    assert props["scope"]["enum"] == [
        AutoGroupSfxTool.SCOPE_SELECTED,
        AutoGroupSfxTool.SCOPE_SELECTED_AND_DIRECT_CHILDREN,
        AutoGroupSfxTool.SCOPE_SELECTED_AND_DESCENDANTS,
    ]
    assert props["scope"]["default"] == AutoGroupSfxTool.SCOPE_SELECTED_AND_DESCENDANTS
    assert props["auto_move"]["type"] == "boolean"
    assert props["auto_move"]["default"] is False


def test_validate_params_rejects_invalid_scope_and_auto_move():
    tool = AutoGroupSfxTool()
    ok, error = tool.validate_params({"tool_params": {"scope": "everything"}})
    assert ok is False
    assert "scope" in error
    ok, error = tool.validate_params({"tool_params": {"auto_move": "yes"}})
    assert ok is False
    assert "auto_move" in error
    ok, error = tool.validate_params({"tool_params": {"scope": "selected", "auto_move": True}})
    assert ok is True


def test_dry_run_returns_group_plan_and_does_not_write():
    tool = _tool()
    writes = []
    tool._execute_grouping = lambda *args, **kwargs: writes.append(args) or (0, 0, 0)
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("execute must not run"))
    sounds = [
        _sound("a", "Footstep_01"),
        _sound("b", "Footstep_02"),
        _sound("c", "Impact_01"),
    ]
    tool._find_sounds = lambda selected, page, scope: sounds
    policy = _FakePolicy()

    result = tool.run(
        {
            "target": {"mode": "ids", "ids": ["a", "b", "c"]},
            "tool_params": {"scope": "selected_and_descendants", "auto_move": True},
            "behavior": {"apply_fix": False},
        },
        _context(sounds, policy),
    )

    assert result.success is True
    assert result.can_fix is True
    assert writes == []
    assert policy.write_reasons == []
    groups = {item["group"]: item for item in result.items}
    assert "Footstep" in groups
    assert groups["Footstep"]["members"] == ["Footstep_01", "Footstep_02"]
    assert "Impact_01" not in groups
    assert result.row_func(groups["Footstep"])[0] == "Footstep"


def test_apply_fix_requires_write_and_calls_grouping():
    tool = _tool()
    calls = []
    tool._execute_grouping = lambda groups, auto_move, page, **kwargs: calls.append((groups, auto_move, page)) or (
        1,
        0,
        2,
    )
    sounds = [_sound("a", "Footstep_01"), _sound("b", "Footstep_02")]
    tool._find_sounds = lambda selected, page, scope: sounds
    policy = _FakePolicy()

    result = tool.run(
        {
            "target": {"mode": "ids", "ids": ["a", "b"]},
            "tool_params": {"scope": "selected", "auto_move": True},
            "behavior": {"apply_fix": True},
        },
        _context(sounds, policy),
    )

    assert result.success is True
    assert policy.write_reasons
    assert len(calls) == 1
    groups, auto_move, page = calls[0]
    assert "Footstep" in groups
    assert auto_move is True
    assert page is None


class _LiveTree:
    """A small in-memory Wwise tree with independent mutation and readback faults."""

    def __init__(self, fault=""):
        self.fault = fault
        self.parent = {"id": "parent", "type": "ActorMixer", "name": "FX",
                       "path": r"\Actor-Mixer Hierarchy\FX", "childrenCount": 2}
        self.sounds = [self.child(key, "Footstep_0" + str(i)) for i, key in enumerate("ab", 1)]
        self.container = None
        self.moved = []
        self.writes = []
        self.queries = []
        self.undo = MagicMock()
        tool = self.tool = _tool()
        tool.safe_call_waapi = self.read
        tool.call_waapi = self.write
        tool.begin_undo_group = MagicMock(return_value=self.undo)

    def child(self, key, name, parent=None, kind="Sound"):
        parent = parent or self.parent
        return {"id": key, "name": name, "type": kind, "parent": {"id": parent["id"]},
                "path": parent["path"] + "\\" + name}

    def run(self, *, move=True):
        return self.tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": True},
                              "tool_params": {"scope": "selected", "auto_move": move}}, _context(self.sounds))

    def read(self, procedure, args):
        assert procedure.endswith("object.get")
        self.queries.append(deepcopy(args))
        if "path" in args["from"]:
            assert args["from"]["path"] == [self.parent["path"]]
            count = 3 if self.fault in {"missing_sibling", "collision", "reused"} else 2
            return {"return": [dict(self.parent, childrenCount=count)]}
        ids = args["from"]["id"]
        if ids == ["parent"]:
            assert args.get("transform") == [{"select": ["children"]}]
            children = deepcopy(self.sounds)
            if self.fault == "collision":
                children.append(self.child("old", "footstep", kind="RandomSequenceContainer"))
            if self.fault == "reused":
                children.append(self.child("group", "Older", kind="RandomSequenceContainer"))
            if self.fault == "stale_parent":
                children[1]["parent"]["id"] = "other"
            if self.fault == "read_failed":
                return None
            return {"return": children}
        if ids == ["a", "b"]:
            sounds = deepcopy(self.sounds)
            if self.fault == "stale_member":
                sounds[0]["parent"]["id"] = "moved"
            return {"return": sounds[::-1]}

        assert ids == ["group"]
        if "transform" in args:
            assert args["transform"] == [{"select": ["children"]}]
            if self.fault == "unreadable_moves":
                return None
            result = deepcopy(self.moved)
            if self.fault == "extra":
                result.append(self.child("extra", "Footstep_03", self.container))
            if self.fault == "changed_child":
                result[0]["parent"]["id"] = "other"
            return {"return": result[::-1]}
        assert "@RandomOrSequence" in args["options"]["return"]
        obj = deepcopy(self.container)
        obj["childrenCount"] = len(self.moved)
        if self.fault == "wrong_type":
            obj["type"] = "ActorMixer"
        if self.fault == "wrong_parent":
            obj["parent"]["id"] = "other"
        if self.fault == "not_random":
            obj["@RandomOrSequence"] = 0
        if self.fault == "wrong_name":
            obj["name"] = "AutoRenamed"
        if self.fault == "wrong_id":
            obj["id"] = "different"
        if self.fault == "not_empty":
            obj["childrenCount"] = 1
        if self.fault == "missing_container":
            return {"return": []}
        return {"return": [obj]}

    def write(self, procedure, args, delay=0):
        self.writes.append((procedure, args))
        assert delay > 0 and args["onNameConflict"] == "fail"
        if procedure.endswith("object.create"):
            assert args["parent"] == "parent" and args["@RandomOrSequence"] == 1
            if self.fault == "no_create":
                return None
            self.container = self.child("group", args["name"], kind=args["type"])
            self.container["@RandomOrSequence"] = 1
            return {"id": "group"}
        assert procedure.endswith("object.move") and args["parent"] == "group"
        key = args["object"]
        if key == "a":
            if self.fault == "rejected":
                raise RuntimeError("Move rejected")
            if self.fault == "silent":
                return {}
            if self.fault == "empty_response":
                return None
            if self.fault == "wrong_response":
                return {"id": "other"}
            if self.fault == "cancel":
                self.tool.cancel()
        sound = next(sound for sound in self.sounds if sound["id"] == key)
        self.moved.append(self.child(key, sound["name"], self.container))
        return {}


def test_failed_sound_move_is_excluded_from_moved_count():
    tree = _LiveTree("rejected")
    created, failed_groups, moved = tree.tool._execute_grouping(
        {"Footstep": tree.sounds}, auto_move=True, page=None)
    assert (created, failed_groups, moved) == (1, 1, 1)


@pytest.mark.parametrize("move", [False, True])
def test_create_is_verified_even_without_move(move):
    tree = _LiveTree()
    result = tree.run(move=move)
    assert result.success and not result.can_fix
    assert result.items[0]["container_id"] == "group"
    assert result.items[0]["parent_id"] == "parent"
    assert result.plan["created"] == 1 and result.plan["moved"] == (2 if move else 0)
    assert result.plan["failed_groups"] == 0
    assert len(tree.writes) == (3 if move else 1)
    tree.undo.end_group.assert_called_once()


@pytest.mark.parametrize("fault", ["collision", "missing_sibling", "stale_parent", "read_failed"])
def test_conflicting_or_unverified_siblings_prevent_all_mutations(fault):
    tree = _LiveTree(fault)
    result = tree.run()
    assert not result.success and result.plan["failed_groups"] == 1
    assert not tree.writes and result.plan["created"] == 0
    tree.tool.begin_undo_group.assert_not_called()


def test_direct_sound_preview_reports_an_unselected_sibling_collision():
    tree = _LiveTree("collision")
    result = tree.tool.run({"target": {"mode": "selection"}}, _context(tree.sounds))
    assert result.success and not result.can_fix
    assert result.items[0]["status"] == "conflict" and result.items[0]["reason"] == "existing_name"
    assert len(tree.queries) == 2 and not tree.writes


@pytest.mark.parametrize("mode", ["ids", "paths"])
def test_partial_target_resolution_prevents_creation(mode):
    tree = _LiveTree()
    requested = [sound["id" if mode == "ids" else "path"] for sound in tree.sounds] + ["missing"]
    result = tree.tool.run({"target": {"mode": mode, mode: requested}, "behavior": {"apply_fix": True}},
                           _context(tree.sounds))
    assert not result.success and not tree.writes


def test_nested_parents_with_identical_prefix_share_queries_but_never_mix_members():
    tree = _LiveTree()
    parent = dict(tree.parent, childrenCount=3)
    nested = dict(tree.child("nested", "Child", kind="ActorMixer"), childrenCount=2)
    pairs = {"parent": tree.sounds, "nested": [tree.child("c", "Footstep_01", nested),
                                              tree.child("d", "Footstep_02", nested)]}
    selected = tree.sounds + pairs["nested"]
    created = {}
    calls = []

    def read(procedure, args):
        calls.append(args)
        if "path" in args["from"]:
            return {"return": [nested, parent]}
        if "transform" in args:
            return {"return": [nested, *selected]}
        return {"return": list(created.values())[::-1]}

    def write(procedure, args, **kwargs):
        assert procedure.endswith("object.create")
        key = args["parent"] + "-group"
        owner = parent if args["parent"] == "parent" else nested
        created[key] = {**tree.child(key, "Footstep", owner, "RandomSequenceContainer"),
                        "@RandomOrSequence": 1, "childrenCount": 0}
        return {"id": key}

    tree.tool.safe_call_waapi = read
    tree.tool.call_waapi = write
    result = tree.tool.run({"behavior": {"apply_fix": True}}, _context(selected))
    assert result.success and result.plan["created"] == 2
    assert len(calls) == 3
    assert all(row["member_ids"] == [m["id"] for m in pairs[row["parent_id"]]] for row in result.items)
    assert {row["container_id"] for row in result.items} == {"parent-group", "nested-group"}


@pytest.mark.parametrize("fault", [
    "no_create", "reused", "wrong_type", "wrong_parent", "not_random", "wrong_name", "wrong_id",
    "not_empty", "missing_container", "stale_member",
])
def test_unverified_container_or_changed_member_never_receives_a_move(fault):
    tree = _LiveTree(fault)
    result = tree.run()
    assert not result.success and result.plan["failed_groups"] == 1
    assert result.plan["created"] == (1 if fault == "stale_member" else 0)
    assert result.plan["moved"] == 0 and len(tree.writes) == 1
    assert result.items[0]["reason"]


@pytest.mark.parametrize("fault", ["rejected", "silent", "empty_response", "wrong_response", "changed_child"])
def test_partial_moves_are_reported_by_identity(fault):
    tree = _LiveTree(fault)
    result = tree.run()
    assert not result.success and result.plan["failed_groups"] == 1
    assert result.plan["created"] == 1 and result.plan["moved"] == 1
    assert result.items[0]["status"] == "partial"
    assert result.items[0]["failed_ids"] == ["a"]
    assert result.items[0]["moved_ids"] == ["b"]


@pytest.mark.parametrize("fault,count", [("extra", 2), ("unreadable_moves", 0), ("cancel", 0)])
def test_incomplete_or_extra_children_and_cancellation_are_not_complete_success(fault, count):
    tree = _LiveTree(fault)
    result = tree.run()
    assert not result.success and result.plan["failed_groups"] == 1
    assert result.plan["moved"] == count
    if fault == "cancel":
        assert len(tree.writes) == 2
    tree.undo.end_group.assert_called_once()


def test_gui_confirmation_rejects_selection_or_option_drift():
    tree = _LiveTree()
    context = SimpleNamespace(interactive=True, tool_context=_ToolContext(tree.sounds))
    params = {"behavior": {"apply_fix": False}, "tool_params": {"auto_move": True}}
    result = tree.tool.run(params, context)
    assert result.can_fix and result.plan["plan_id"] == params["behavior"]["plan_id"]
    params["behavior"]["apply_fix"] = True
    params["tool_params"]["auto_move"] = False
    assert not tree.tool.run(params, context).success
    params["tool_params"]["auto_move"] = True
    context.tool_context.target_resolver.objects[0]["id"] = "replacement"
    assert not tree.tool.run(params, context).success
    assert not tree.writes


class _Combo:
    def __init__(self, index):
        self._index = index

    def currentIndex(self):
        return self._index


class _Check:
    def __init__(self, checked):
        self._checked = checked

    def isChecked(self):
        return self._checked


def test_build_params_from_gui_maps_target_scope_to_scope():
    tool = AutoGroupSfxTool()
    tool._param_target_scope = _Combo(1)
    tool._param_auto_move = _Check(True)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["scope"] == AutoGroupSfxTool.SCOPE_SELECTED_AND_DIRECT_CHILDREN
    assert params["tool_params"]["auto_move"] is True
    assert "target_scope" not in params["tool_params"]


def test_execute_delegates_to_run_and_returns_result():
    tool = _tool()
    seen = {}

    def fake_run(params, context):
        seen["interactive"] = getattr(context, "interactive", False)
        return ToolResult(success=True, message="from-run", items=[])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True
