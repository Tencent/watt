"""CLI and suite regression tests for WAAPI concurrency scans."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool


def _sound(index):
    return {"id": f"sound-{index}", "name": f"Sound {index}", "type": "Sound"}


def _tool(tool_type=CheckConcurrencyTool):
    tool = tool_type()
    tool.log = Mock()
    tool.update_progress = Mock()
    return tool


def _params(target):
    return {
        "target": target,
        "tool_params": {"check_volume": False, "check_bus": False, "check_streaming": False},
        "behavior": {"auto_export": False},
    }


@pytest.mark.parametrize("tool_type", [CheckConcurrencyTool, SmartReviewSuiteTool])
def test_project_reads_each_ancestor_once_and_matches_out_of_order_rows(tool_type):
    tool = _tool(tool_type)
    root = r"\Actor-Mixer Hierarchy\Custom"
    sounds = [_sound(i) for i in range(16)]
    parents = [{"id": name, "type": "ActorMixer", "name": name} for name in ("shared", "other")]
    calls = []
    enabled = {"shared", "sound-8"}

    def read(uri, args):
        assert uri == "ak.wwise.core.object.get"
        calls.append(args)
        if args.get("transform") == [{"select": ["descendants"]}]:
            assert args["from"] == {"path": [root]}
            return {"return": parents + sounds + [sounds[0]]}
        ids = args["from"]["id"]
        if args.get("transform") == [{"select": ["ancestors"]}]:
            assert len(ids) == 1
            index = int(ids[0].split("-")[-1])
            return {"return": [parents[index // 8]]}
        assert len(ids) == len(set(ids)) == 18
        assert set(args["options"]["return"]) == {
            "id", "@UseMaxSoundPerInstance", "@@UseMaxSoundPerInstance",
            "@MaxSoundPerInstance", "@@MaxSoundPerInstance",
        }
        return {"return": [
            {"id": guid, "@UseMaxSoundPerInstance": guid in enabled,
             "@@UseMaxSoundPerInstance": guid == "sound-9", "@MaxSoundPerInstance": 50}
            for guid in reversed(ids)
        ]}

    tool.safe_call_waapi = read
    result = tool.run(_params({"mode": "project", "root": root}), SimpleNamespace())
    assert result.success
    assert len(calls) == 18  # resolve once, 16 ancestor chains, one property batch
    rows = [item.obj for item in result.items] if tool_type is SmartReviewSuiteTool else result.items
    assert [row["id"] for row in rows] == [f"sound-{i}" for i in range(10, 16)]
    assert all("limit_info" not in obj for obj in parents + sounds)
    if tool_type is CheckConcurrencyTool:
        assert result.items[0]["ancestors"] == "Sound 10 (Sound) > other (ActorMixer)"


def test_selection_scope_refreshes_parent_chain_and_limit_flags_between_runs():
    tool = _tool()
    sound = _sound(0)
    parent = {"id": "first", "name": "Parent", "type": "ActorMixer"}
    calls = []

    def read(uri, args):
        if uri == "ak.wwise.ui.getSelectedObjects":
            return {"objects": [sound, sound]}
        calls.append(args)
        if args.get("transform") == [{"select": ["ancestors"]}]:
            return {"return": [sound, dict(parent)]}
        assert "transform" not in args
        assert args["from"]["id"] == [sound["id"], parent["id"]]
        return {"return": [
            {"id": sound["id"], "@UseMaxSoundPerInstance": False},
            {"id": parent["id"], "@UseMaxSoundPerInstance": parent["id"] == "first"},
        ]}

    tool.safe_call_waapi = read
    first = tool.run(_params({"mode": "selection"}), SimpleNamespace())
    assert first.success and not first.items
    parent["id"] = "second"
    tool._resolve_target_objects = Mock(return_value=[sound])
    second = tool.run(_params({"mode": "ids", "ids": [sound["id"]]}), SimpleNamespace())
    assert second.success
    assert [obj["id"] for obj in second.items[0]["ancestors_data"]] == ["sound-0", "second"]
    assert len(calls) == 4


def test_property_batch_retries_only_missing_ids_and_splits_rejected_queries():
    tool = _tool()
    tool._PROPERTY_BATCH_SIZE = 3
    batches = []

    def read(uri, args):
        if args.get("transform"):
            return {"return": []}
        ids = args["from"]["id"]
        batches.append(ids)
        if len(ids) == 3:
            ids = ids[:1]
        elif len(ids) == 2:
            return None
        return {"return": [{"id": guid, "@UseMaxSoundPerInstance": False} for guid in ids]}

    tool.safe_call_waapi = read
    result = tool._run_core([_sound(i) for i in range(4)])
    assert result.success and len(result.items) == 4
    assert batches == [
        ["sound-0", "sound-1", "sound-2"], ["sound-1", "sound-2"],
        ["sound-1"], ["sound-2"], ["sound-3"],
    ]


def test_limits_above_the_project_scope_count_without_an_override_flag():
    tool = _tool()
    sound = _sound(0)
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [sound]},
        {"return": [
            {"id": "scope", "type": "RandomSequenceContainer"},
            {"id": "above", "type": "ActorMixer"},
            {"id": "work-unit", "type": "WorkUnit"},
        ]},
        {"return": [
            {"id": "work-unit"},
            {"id": "above", "@UseMaxSoundPerInstance": True, "@MaxSoundPerInstance": 1},
            {"id": "scope", "@UseMaxSoundPerInstance": False},
            {"id": sound["id"], "@@UseMaxSoundPerInstance": False},
        ]},
    ])
    result = tool.run(_params({"mode": "project", "root": r"\Actor-Mixer Hierarchy\Scope"}), SimpleNamespace())
    assert result.success and not result.items
    assert tool.safe_call_waapi.call_count == 3


@pytest.mark.parametrize("responses", [
    [None],
    [{"return": []}, None],
    [{"return": []}, {"return": []}],
    [{"return": []}, {"return": [{"id": "other"}]}],
    [{"return": []}, {"return": [{"id": "sound-0", "@MaxSoundPerInstance": 50}]}],
])
def test_unreadable_chain_or_properties_are_not_reported_as_unlimited(responses):
    tool = _tool()
    tool.safe_call_waapi = Mock(side_effect=responses)
    result = tool._run_core([_sound(0)])
    assert not result.success and not result.items
    assert tool.safe_call_waapi.call_count == len(responses)


def test_cancellation_during_batch_does_not_retry_or_report_issues():
    tool = _tool()
    cancelled = False
    tool.is_cancelled = lambda: cancelled

    def read(uri, args):
        nonlocal cancelled
        if args.get("transform"):
            return {"return": []}
        assert not cancelled
        cancelled = True
        return None

    tool.safe_call_waapi = read
    result = tool._run_core([_sound(0), _sound(1)])
    assert not result.success and not result.items
    assert "cancelled" in result.message
