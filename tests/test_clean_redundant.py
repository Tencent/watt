# -*- coding: utf-8 -*-
"""Tests for redundant container smart merge behavior."""

import pytest

from watt.tools.clean_redundant.tool import CleanRedundantTool
from watt.tools.clean_redundant import live_apply
from watt.tools.clean_redundant.batch import IncompleteRead


class _DummyPage:
    pass


def test_event_refs_cache_filters_targets_and_reports_progress():
    tool = CleanRedundantTool()
    progress = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        source = (args or {}).get("from", {})
        if source.get("ofType") == ["Event"]:
            return {"return": [
                {"id": "event-1", "name": "Play_A", "path": "\\Events\\Play_A", "childrenCount": 1},
                {"id": "event-2", "name": "Play_B", "path": "\\Events\\Play_B", "childrenCount": 1},
            ]}
        event_ids = source.get("id") or []
        actions = []
        if "event-1" in event_ids:
            actions.append({"id": "action-1", "name": "Play", "type": "Action", "parent": {"id": "event-1"},
                            "path": "\\Events\\Play_A\\Play", "@Target": {"id": "target-1"}, "@ActionType": 1})
        if "event-2" in event_ids:
            actions.append({"id": "action-2", "name": "Play", "type": "Action", "parent": {"id": "event-2"},
                            "path": "\\Events\\Play_B\\Play", "@Target": {"id": "other-target"}})
        return {"return": actions}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda current, total, page=None: progress.append((current, total))
    tool.log = lambda *args, **kwargs: None

    assert tool._build_event_refs_cache(_DummyPage(), target_ids={"target-1"}, chunk_size=1) is True
    assert tool._event_refs_cache == {
        "target-1": [{
            "event_id": "event-1",
            "event_name": "Play_A",
            "event_path": "\\Events\\Play_A",
            "action_id": "action-1",
            "action_name": "Play",
            "action_type": 1,
        }]
    }
    assert progress


def test_event_refs_cache_stops_when_cancelled_after_events_query():
    tool = CleanRedundantTool()
    cancelled = {"value": False}

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        cancelled["value"] = True
        return {"return": [{"id": "event-1", "name": "Play_A", "path": "\\Events\\Play_A"}]}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None
    tool.is_cancelled = lambda: cancelled["value"]

    assert tool._build_event_refs_cache(_DummyPage(), target_ids={"target-1"}, chunk_size=1) is False
    assert tool._event_refs_cache == {}
    assert tool._events_by_id == {}


def test_event_refs_cache_aborts_when_action_target_query_fails():
    tool = CleanRedundantTool()
    calls = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        calls.append((procedure, args))
        source = (args or {}).get("from", {})
        if source.get("ofType") == ["Event"]:
            return {"return": [{"id": "event-1", "name": "Play_A", "path": "\\Events\\Play_A", "childrenCount": 1}]}
        return_fields = (args or {}).get("options", {}).get("return") or []
        if "@Target" in return_fields:
            return None
        return {"return": [{"id": "action-1", "name": "Play", "path": "\\Events\\Play_A\\Play"}]}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None

    assert tool._build_event_refs_cache(_DummyPage(), target_ids={"target-1"}, chunk_size=1) is False
    assert tool._event_refs_cache == {}
    assert any(
        {"id", "parent", "@Target"} <= set((args or {}).get("options", {}).get("return", []))
        for _, args in calls
    )


@pytest.mark.parametrize(("reply", "ok"), [(None, False), ({}, False), ({"return": []}, True)])
def test_event_refs_cache_requires_a_successful_event_query(reply, ok):
    tool = CleanRedundantTool()
    tool.safe_call_waapi = lambda *args: reply
    assert tool._build_event_refs_cache(None) is ok


def test_event_refs_cache_allows_valid_empty_action_result():
    tool = CleanRedundantTool()

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        source = (args or {}).get("from", {})
        if source.get("ofType") == ["Event"]:
            return {"return": [{"id": "event-1", "name": "Play_A", "path": "\\Events\\Play_A", "childrenCount": 0}]}
        return {"return": []}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda *args, **kwargs: None

    assert tool._build_event_refs_cache(_DummyPage(), target_ids={"target-1"}, chunk_size=1) is True
    assert tool._event_refs_cache == {}


def test_read_fields_uses_wwise_2017_effective_value_accessors():
    tool = CleanRedundantTool()
    calls = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        calls.append(args)
        return {"return": [{"id": "object-id", "@@Volume": -3, "@@OutputBus": {"id": "bus-1"}}]}

    tool.safe_call_waapi = fake_safe_call

    values = tool._read_fields("object-id", ["Volume"], ["OutputBus"])

    assert values == {"Volume": -3, "OutputBus": {"id": "bus-1"}}
    first_return = calls[0]["options"]["return"]
    assert "@@Volume" in first_return
    assert "@@OutputBus" in first_return
    assert "Volume" not in first_return
    assert "OutputBus" not in first_return


def test_read_fields_skips_digit_leading_wwise_2017_accessors():
    tool = CleanRedundantTool()
    calls = []

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        calls.append(args)
        return {"return": [{"id": "object-id", "@@Volume": -3}]}

    tool.safe_call_waapi = fake_safe_call

    values = tool._read_fields("object-id", ["Volume", "3DSpatialization", "3DPositionSource"], [])

    assert values == {"Volume": -3}
    first_return = calls[0]["options"]["return"]
    assert "@@Volume" in first_return
    assert "@@3DSpatialization" not in first_return
    assert "@@3DPositionSource" not in first_return


def test_property_reference_discovery_is_disabled_for_wwise_2017():
    tool = CleanRedundantTool()
    calls = []

    class Context:
        wwise_version = "2017.1.9"

    tool._context = Context()
    tool.safe_call_waapi = lambda *args, **kwargs: calls.append(args) or {"propertyNames": ["Volume"]}

    assert tool._get_property_reference_names("object-id", "Sound") == (None, None)
    assert calls == []


@pytest.mark.parametrize("reply", [None, {"error": "locked"}, {"id": "wrong-child"}])
def test_unconfirmed_move_is_never_replayed_or_marked_verified(reply):
    tool = CleanRedundantTool()
    calls = []

    def fake_call(procedure, args=None, options=None, delay=0.0):
        calls.append((procedure, args))
        return reply if len(calls) == 1 else {}

    tool.call_waapi = fake_call
    item = {"steps": [], "writes": 0}
    args = {"object": "child", "parent": "parent", "onNameConflict": "fail"}
    with pytest.raises(IncompleteRead, match="move not acknowledged"):
        live_apply._write(tool, item, "move", args, 0)
    assert calls == [("ak.wwise.core.object.move", args)]
    assert item["writes"] == 0 and item["steps"][0]["status"] == "unconfirmed"


def _record_by_name(records, field_name):
    for record in records:
        if record.get("field_name") == field_name:
            return record
    raise AssertionError(f"No merge record for {field_name}")


def test_max_sound_per_instance_inactive_default_is_mergeable():
    tool = CleanRedundantTool()

    assert tool._is_missing_or_default("MaxSoundPerInstance", 50) is True


def _install_playback_limit_fakes(tool, child_values, container_values=None):
    if container_values is None:
        container_values = {
            "IsMaxNumInstOverrideParent": True,
            "UseMaxSoundPerInstance": True,
            "MaxSoundPerInstance": 3,
            "IsGlobalLimit": True,
        }

    def fake_read_fields(obj_id, prop_names, ref_names):
        if obj_id == "container-id":
            return container_values
        return child_values

    tool._read_fields = fake_read_fields
    tool._get_property_reference_names = lambda obj_id, obj_type: (
        {
            "IsMaxNumInstOverrideParent",
            "UseMaxSoundPerInstance",
            "MaxSoundPerInstance",
            "IsGlobalLimit",
        },
        set(),
    )


def test_playback_limit_group_is_applied_from_container_to_default_child():
    tool = CleanRedundantTool()
    _install_playback_limit_fakes(
        tool,
        {
            "IsMaxNumInstOverrideParent": False,
            "UseMaxSoundPerInstance": False,
            "MaxSoundPerInstance": 50,
            "IsGlobalLimit": False,
        },
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    assert _record_by_name(records, "IsMaxNumInstOverrideParent")["decision"] == "apply"
    assert _record_by_name(records, "UseMaxSoundPerInstance")["decision"] == "apply"
    assert _record_by_name(records, "MaxSoundPerInstance")["decision"] == "apply"
    assert _record_by_name(records, "MaxSoundPerInstance")["target_raw"] == 3
    assert _record_by_name(records, "IsGlobalLimit")["decision"] == "apply"


def test_playback_limit_group_keeps_child_explicit_override():
    tool = CleanRedundantTool()
    _install_playback_limit_fakes(
        tool,
        {
            "IsMaxNumInstOverrideParent": True,
            "UseMaxSoundPerInstance": False,
            "MaxSoundPerInstance": 50,
            "IsGlobalLimit": False,
        },
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    assert _record_by_name(records, "UseMaxSoundPerInstance")["decision"] == "conflict"
    assert _record_by_name(records, "MaxSoundPerInstance")["decision"] == "conflict"


def test_playback_limit_group_prefers_stricter_container_limit():
    tool = CleanRedundantTool()
    _install_playback_limit_fakes(
        tool,
        {
            "IsMaxNumInstOverrideParent": False,
            "UseMaxSoundPerInstance": True,
            "MaxSoundPerInstance": 10,
            "IsGlobalLimit": False,
        },
        {
            "IsMaxNumInstOverrideParent": True,
            "UseMaxSoundPerInstance": True,
            "MaxSoundPerInstance": 3,
            "IsGlobalLimit": True,
        },
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    assert _record_by_name(records, "IsGlobalLimit")["decision"] == "apply"
    assert _record_by_name(records, "MaxSoundPerInstance")["decision"] == "apply"
    assert _record_by_name(records, "MaxSoundPerInstance")["target_raw"] == 3


def test_priority_group_prefers_higher_container_priority():
    tool = CleanRedundantTool()

    def fake_read_fields(obj_id, prop_names, ref_names):
        if obj_id == "container-id":
            return {"OverridePriority": True, "Priority": 80}
        return {"OverridePriority": False, "Priority": 50}

    tool._read_fields = fake_read_fields
    tool._get_property_reference_names = lambda obj_id, obj_type: (
        {"OverridePriority", "Priority"},
        set(),
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    assert _record_by_name(records, "OverridePriority")["decision"] == "apply"
    assert _record_by_name(records, "Priority")["decision"] == "apply"
    assert _record_by_name(records, "Priority")["target_raw"] == 80


def test_priority_group_keeps_higher_child_priority():
    tool = CleanRedundantTool()

    def fake_read_fields(obj_id, prop_names, ref_names):
        if obj_id == "container-id":
            return {"OverridePriority": True, "Priority": 60}
        return {"OverridePriority": False, "Priority": 90}

    tool._read_fields = fake_read_fields
    tool._get_property_reference_names = lambda obj_id, obj_type: (
        {"OverridePriority", "Priority"},
        set(),
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    assert _record_by_name(records, "OverridePriority")["decision"] == "apply"
    assert _record_by_name(records, "Priority")["decision"] == "skip"
    assert _record_by_name(records, "Priority")["target_raw"] == 90


# ---------- Tests for inherited reference handling (Bug 3 fix) ----------

def _install_reference_fakes(tool, container_ref_value, child_ref_value, container_id="container-id"):
    """Install fakes for _build_smart_merge_plan with OutputBus reference."""

    def fake_read_fields(obj_id, prop_names, ref_names):
        if obj_id == container_id:
            return {
                "OverrideOutput": True,
                "OutputBus": container_ref_value,
            }
        return {
            "OverrideOutput": False,
            "OutputBus": child_ref_value,
        }

    tool._read_fields = fake_read_fields
    tool._get_property_reference_names = lambda obj_id, obj_type: (
        {"OverrideOutput"},
        {"OutputBus"},
    )


def test_same_reference_target_is_applied_to_preserve_inherited_value():
    """When child and container point to the same target, the child's value may be
    inherited from the container.  After the child is moved out of the container,
    the inherited reference would be lost.  The merge plan should 'apply' the
    reference explicitly so the value survives the move."""
    tool = CleanRedundantTool()
    _install_reference_fakes(
        tool,
        container_ref_value={"id": "bus-1", "name": "SFX_Bus"},
        child_ref_value={"id": "bus-1", "name": "SFX_Bus"},
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    rec = _record_by_name(records, "OutputBus")
    assert rec["decision"] == "apply"
    assert rec["target_raw"] == "bus-1"


def test_reference_pointing_to_container_is_applied():
    """If the child's reference target is the container object itself (e.g. a
    MixerInput referencing the container), that reference will dangle once the
    container is deleted.  The merge plan should 'apply' the container's
    reference target instead."""
    tool = CleanRedundantTool()
    _install_reference_fakes(
        tool,
        container_ref_value={"id": "real-target-id", "name": "RealTarget"},
        child_ref_value={"id": "container-id", "name": "Container"},
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    rec = _record_by_name(records, "OutputBus")
    assert rec["decision"] == "apply"
    assert rec["target_raw"] == "real-target-id"


def test_explicit_different_reference_is_conflict():
    """If the child has a genuinely different reference target (not the container
    itself), the merge plan should mark it as a conflict and keep the child's
    explicit reference."""
    tool = CleanRedundantTool()
    _install_reference_fakes(
        tool,
        container_ref_value={"id": "sfx-bus-id", "name": "SFX_Bus"},
        child_ref_value={"id": "music-bus-id", "name": "Music_Bus"},
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    rec = _record_by_name(records, "OutputBus")
    assert rec["decision"] == "conflict"


def test_missing_child_reference_is_applied():
    """When the child has no reference value but the container does, the merge
    plan should 'apply' the container reference to fill the gap."""
    tool = CleanRedundantTool()
    _install_reference_fakes(
        tool,
        container_ref_value={"id": "bus-1", "name": "SFX_Bus"},
        child_ref_value=None,
    )

    records = tool._build_smart_merge_plan(
        {"id": "container-id", "type": "RandomSequenceContainer"},
        {"id": "child-id", "type": "Sound"},
    )

    rec = _record_by_name(records, "OutputBus")
    assert rec["decision"] == "apply"
    assert rec["target_raw"] == "bus-1"
