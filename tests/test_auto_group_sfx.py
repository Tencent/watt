# -*- coding: utf-8 -*-
"""Tests for random object smart grouping target scopes."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from watt.tools.auto_group_sfx.tool import AutoGroupSfxTool


class _DummyPage:
    pass


def _sound(obj_id, name="Sfx_01"):
    return {"id": obj_id, "name": name, "type": "Sound", "path": f"\\Actor-Mixer Hierarchy\\{name}"}


def _actor_mixer(obj_id="mixer-1", name="Mixer"):
    return {"id": obj_id, "name": name, "type": "ActorMixer", "path": f"\\Actor-Mixer Hierarchy\\{name}"}


def test_selected_scope_only_uses_selected_sound_objects():
    tool = AutoGroupSfxTool()
    calls = []
    tool.safe_call_waapi = lambda *args, **kwargs: calls.append((args, kwargs)) or {
        "return": [_sound("child-1", "Child_01")]
    }
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None

    sounds = tool._find_sounds(
        [_sound("selected-1", "Selected_01"), _actor_mixer()],
        _DummyPage(),
        AutoGroupSfxTool.SCOPE_SELECTED,
    )

    assert [sound["id"] for sound in sounds] == ["selected-1"]
    assert calls == []


def test_direct_children_scope_queries_children_only():
    tool = AutoGroupSfxTool()
    calls = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        calls.append((procedure, args))
        return {"return": [_sound("child-1", "Child_01")]}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None

    sounds = tool._find_sounds([_actor_mixer()], _DummyPage(), AutoGroupSfxTool.SCOPE_SELECTED_AND_DIRECT_CHILDREN)

    assert [sound["id"] for sound in sounds] == ["child-1"]
    assert calls[0][1]["transform"] == [{"select": ["children"]}]


def test_descendants_scope_queries_all_descendants_by_default():
    tool = AutoGroupSfxTool()
    calls = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        calls.append((procedure, args))
        return {"return": [_sound("nested-1", "Nested_01")]}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None

    sounds = tool._find_sounds([_actor_mixer()], _DummyPage())

    assert [sound["id"] for sound in sounds] == ["nested-1"]
    assert calls[0][1]["transform"] == [{"select": ["descendants"]}]


def test_group_sounds_only_strips_numeric_suffix():
    tool = AutoGroupSfxTool()

    groups = tool._group_sounds_by_prefix([
        _sound("a", "Footstep_01"),
        _sound("b", "Footstep_02"),
        _sound("c", "Footstep_A"),
    ], _DummyPage())

    assert [sound["id"] for sound in groups["Footstep"]] == ["a", "b"]
    assert [sound["id"] for sound in groups["Footstep_A"]] == ["c"]


def _member(parent, index):
    name = f"Hit_{index:02d}"
    return {"id": f"{parent['id']}-{index}", "type": "Sound", "name": name,
            "path": parent["path"] + "\\" + name, "parent": {"id": parent["id"]}}


def _project(objects):
    tool = AutoGroupSfxTool()
    resolver = MagicMock()
    resolver.resolve.return_value = objects
    context = SimpleNamespace(tool_context=SimpleNamespace(target_resolver=resolver))
    tool.safe_call_waapi = MagicMock(side_effect=AssertionError("Project descendants were expanded again"))
    tool.call_waapi = MagicMock(side_effect=AssertionError("Unexpected mutation"))
    result = tool.run({"target": {"mode": "project"}}, context)
    resolver.resolve.assert_called_once()
    tool.safe_call_waapi.assert_not_called()
    return result


def test_project_does_not_reexpand_or_mix_parents_for_the_same_prefix():
    a, b = _actor_mixer("a", "A"), _actor_mixer("b", "B")
    objects = [a, b, _member(a, 1), _member(b, 2)]
    assert not _project(objects).items
    objects.extend([_member(a, 3), _member(b, 4)])
    result = _project(objects)
    assert result.success and result.can_fix and len(result.items) == 2
    assert {row["parent_id"]: row["member_ids"] for row in result.items} == {
        "a": ["a-1", "a-3"], "b": ["b-2", "b-4"]}
    assert {row["target_path"] for row in result.items} == {a["path"] + r"\Hit", b["path"] + r"\Hit"}
    assert result.plan["plan_id"] == _project(objects[::-1]).plan["plan_id"]


def test_project_preview_protects_existing_name_and_already_grouped_sounds():
    a = _actor_mixer("a", "A")
    existing = dict(_member(a, 3), type="RandomSequenceContainer", name="Hit", path=a["path"] + r"\Hit")
    result = _project([a, existing, _member(a, 1), _member(a, 2), _member(existing, 3), _member(existing, 4)])
    assert not result.can_fix and len(result.items) == 2
    assert all(row["status"] == "conflict" and row["reason"] == "existing_name" for row in result.items)
    bare = dict(existing, type="Sound")
    result = _project([a, bare, _member(a, 1), _member(a, 2)])
    assert not result.can_fix and result.items[0]["member_count"] == 2
    assert bare["id"] not in result.items[0]["member_ids"]


def test_descendant_expansion_deduplicates_nested_roots_only_for_recursive_scope():
    tool = AutoGroupSfxTool()
    a = _actor_mixer("a", "A")
    ab = _actor_mixer("ab", "AB")
    nested = _actor_mixer("nested", r"A\Nested")
    selected = [a, ab, nested, a, _member(a, 2)]
    tool.safe_call_waapi = MagicMock(return_value={"return": [_member(a, 2), _member(nested, 1)]})
    result = tool._find_sounds(selected, None)
    assert [obj["id"] for obj in result] == ["a-2", "nested-1"]
    tool.safe_call_waapi.assert_called_once()
    assert tool.safe_call_waapi.call_args.args[1]["from"]["id"] == ["a", "ab"]
    tool._find_sounds(selected, None, tool.SCOPE_SELECTED_AND_DIRECT_CHILDREN)
    assert tool.safe_call_waapi.call_args.args[1]["from"]["id"] == ["a", "ab", "nested"]


def test_over_200_independent_roots_use_bounded_batches_and_no_sound_scans():
    tool = AutoGroupSfxTool()
    tool.safe_call_waapi = MagicMock(return_value={"return": []})
    roots = [_actor_mixer(str(i), f"group{i}") for i in range(405)]
    tool._find_sounds(roots + [_member(roots[0], 1)], None)
    assert [len(call.args[1]["from"]["id"]) for call in tool.safe_call_waapi.call_args_list] == [200, 200, 5]


def test_failed_expansion_is_not_reported_as_empty_scope_or_a_success():
    tool = AutoGroupSfxTool()
    tool.get_selected_objects = lambda: [_actor_mixer()]
    tool.safe_call_waapi = MagicMock(return_value=None)
    tool.call_waapi = MagicMock()
    result = tool.run({"behavior": {"apply_fix": True}}, None)
    assert not result.success and not result.can_fix
    tool.call_waapi.assert_not_called()
