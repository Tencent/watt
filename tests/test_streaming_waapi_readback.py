"""Offline WAAPI readback tests. No editor, save, or filesystem writes."""
from unittest.mock import Mock
from uuid import UUID

import pytest

from watt.core.waapi_compat import normalize_response_object
from watt.tools.check_streaming.planning import STREAMING, ZERO_LATENCY, SoundFact
from watt.tools.check_streaming.tool import CheckStreamingTool


def _id(index):
    return "{" + str(UUID(int=0xABC000 + index)).upper() + "}"


def _tool():
    tool = CheckStreamingTool()
    tool._get_property_name = lambda name: "IsZeroLantency" if name == ZERO_LATENCY else name
    tool._display_results = Mock()
    tool.update_progress = Mock()
    tool.begin_undo_group = Mock()
    tool.call_waapi = Mock(return_value={})
    tool.safe_call_waapi = Mock()
    return tool


def _apply(tool, count=1, latency=True):
    facts = [SoundFact({"id": _id(index), "name": f"Music{index}"}, duration=8,
                       properties={STREAMING: False, ZERO_LATENCY: False}) for index in range(count)]
    result = tool._evaluate(facts, backend="waapi", project_file="", threshold=5,
                            check_zerolatency=latency, output_all=False, apply_fix=True)
    tool.begin_undo_group.assert_called_once_with("Fix Streaming Settings")
    tool.begin_undo_group.return_value.end_group.assert_called_once_with("Fix Streaming Settings")
    return result


def test_readback_batches_unique_sounds_and_matches_unordered_guid_rows():
    tool = _tool()

    def read(_uri, args):
        ids = args["from"]["id"]
        return {"return": [
            {"id": key[1:-1].lower(), "@IsStreamingEnabled": 1, "@IsZeroLantency": key != _id(203)}
            for key in reversed(ids)
        ]}

    tool.safe_call_waapi.side_effect = read
    result = _apply(tool, count=205)
    assert not result.success
    assert tool.call_waapi.call_count == 410
    assert {call.args[1]["property"] for call in tool.call_waapi.call_args_list} == {
        "IsStreamingEnabled", "IsZeroLantency",
    }
    requests = tool.safe_call_waapi.call_args_list
    assert [call.args[1]["from"]["id"] for call in requests] == [
        [_id(i) for i in range(200)], [_id(i) for i in range(200, 205)],
    ]
    for call in requests:
        assert call.args[0] == "ak.wwise.core.object.get"
        assert call.args[1]["options"]["return"] == ["id", "@IsStreamingEnabled", "@IsZeroLantency"]
    report = result.plan["verification"]
    assert report["changes_verified"] == 409
    assert report["failed"] == 1
    assert [(d["guid"], d["property"]) for d in report["details"]] == [
        (c["guid"], c["property"]) for c in result.plan["changes"]
    ]
    assert result.items[203]["status"] == "verified" and result.items[408]["status"] == "failed"
    assert [d for d in report["details"] if d["status"] != "verified"] == [{
        "guid": _id(203), "property": ZERO_LATENCY, "status": "failed",
        "reason": "readback_mismatch", "actual_value": False,
    }]


@pytest.mark.parametrize("fields,reason", [
    ({"@IsZeroLantency": True}, ""),
    ({"@isZeroLantency": 1}, ""),
    ({"@IsZeroLatency": 1, "@IsZeroLantency": True}, ""),
    ({"@IsZeroLatency": 0}, "readback_mismatch"),
    ({"@@IsZeroLatency": True, "IsZeroLatency": True}, "missing_property"),
    ({"@IsZeroLantency": False, "@IsZeroLatency": True}, "conflicting_property"),
    ({"@IsZeroLatency": True, "@IsZeroLantency": False}, "conflicting_property"),
    (normalize_response_object({"@IsZeroLantency": False, "@IsZeroLatency": True}), "conflicting_property"),
    ({"@IsZeroLatency": "true"}, "invalid_property"),
    ({"@IsZeroLatency": 1.0}, "invalid_property"),
    ({"@IsZeroLatency": 2}, "invalid_property"),
    ({"@IsZeroLatency": True, "@IsZeroLantency": None}, "invalid_property"),
])
def test_only_unambiguous_direct_boolean_is_verified(fields, reason):
    tool = _tool()
    row = {"id": _id(0), "@IsStreamingEnabled": True, **fields}
    tool.safe_call_waapi.return_value = {"return": [row]}
    result = _apply(tool)
    assert result.success is (not reason)
    stream, latency = result.plan["verification"]["details"]
    assert stream["status"] == "verified"
    assert latency["reason"] == reason
    assert latency["status"] == ("failed" if reason == "readback_mismatch" else "unverified" if reason else "verified")
    assert latency["actual_value"] is (False if reason == "readback_mismatch" else None if reason else True)


@pytest.mark.parametrize("response", [
    None, {}, {"return": {}}, {"return": [None]}, {"return": [{"id": []}]},
    {"return": [{"id": _id(0), "@IsStreamingEnabled": True}, {"id": _id(1)}]},
    {"error": "stale", "return": [{"id": _id(0), "@IsStreamingEnabled": True}]},
    RuntimeError("simulated timeout"),
])
def test_invalid_readback_does_not_count_as_modified(response):
    tool = _tool()
    tool.safe_call_waapi.side_effect = [response]
    result = _apply(tool, latency=False)
    assert not result.success
    assert tool.safe_call_waapi.call_args.args[1]["options"]["return"] == ["id", "@IsStreamingEnabled"]
    report = result.plan["verification"]
    assert report["changes_verified"] == report["failed"] == 0 and report["unverified"] == 1
    assert report["details"][0]["reason"].startswith("readback_failed:")


def test_duplicate_missing_and_rejected_rows_are_not_verified():
    tool = _tool()
    tool.call_waapi.side_effect = [{}, {}, {}, None, {"error": "failed"}, RuntimeError("failed")]
    tool.safe_call_waapi.return_value = {"return": [
        {"id": _id(0), "@IsStreamingEnabled": True},
        {"id": _id(1), "@IsStreamingEnabled": True},
        {"id": _id(1).lower(), "@IsStreamingEnabled": True},
    ]}
    result = _apply(tool, count=6, latency=False)
    assert not result.success
    assert tool.safe_call_waapi.call_args.args[1]["from"]["id"] == [_id(i) for i in range(6)]
    report = result.plan["verification"]
    assert report["changes_verified"] == 1 and report["failed"] == 0 and report["unverified"] == 5
    assert [d["reason"].split(":")[0] for d in report["details"]] == [
        "", "duplicate_sound", "missing_sound", "missing_sound", "missing_sound", "missing_sound",
    ]
    assert all(detail["write_error"] for detail in report["details"][3:])


def test_mixed_lost_replies_are_checked_against_live_2017_properties_without_retry():
    tool = _tool()
    tool.call_waapi.side_effect = [None, TimeoutError("lost latency"), {"error": "rpc"}, {}]
    tool.safe_call_waapi.return_value = {"return": [
        {"id": _id(1), "@IsStreamingEnabled": False, "@IsZeroLantency": True},
        {"id": _id(0), "@IsStreamingEnabled": True, "@IsZeroLantency": True},
    ]}
    result = _apply(tool, count=2)
    assert not result.success and tool.call_waapi.call_count == 4
    tool.safe_call_waapi.assert_called_once()
    report = result.plan["verification"]
    assert report["changes_verified"] == 3 and report["failed"] == 1 and report["unverified"] == 0
    stream, latency, rejected, normal = report["details"]
    assert stream["actual_value"] is True and "None" in stream["write_error"]
    assert latency["actual_value"] is True and "lost latency" in latency["write_error"]
    assert rejected["reason"] == "readback_mismatch" and "rpc" in rejected["write_error"]
    assert "write_error" not in normal


def test_cancel_stops_writes_leaves_completed_batch_verified_and_closes_undo():
    tool = _tool()
    tool.is_cancelled = lambda: tool.call_waapi.call_count >= 201
    tool.safe_call_waapi.return_value = {"return": [
        {"id": _id(i), "@IsStreamingEnabled": True} for i in range(200)
    ]}
    result = _apply(tool, count=204, latency=False)
    assert not result.success
    assert tool.call_waapi.call_count == 201
    assert tool.safe_call_waapi.call_count == 1
    report = result.plan["verification"]
    assert report["changes_verified"] == 200 and report["unverified"] == 1 and report["cancelled"] == 3
    assert report["failed"] == 0
    assert report["details"][200]["reason"] == "cancelled_before_readback"
    assert all(d["status"] == "cancelled" for d in report["details"][201:])


def test_cancel_during_readback_never_reports_success_or_retries():
    tool = _tool()
    tool.is_cancelled = lambda: tool.safe_call_waapi.called
    tool.safe_call_waapi.return_value = {"return": [{"id": _id(0), "@IsStreamingEnabled": True}]}
    result = _apply(tool, latency=False)
    assert not result.success
    tool.safe_call_waapi.assert_called_once()
    report = result.plan["verification"]
    assert report["changes_verified"] == report["failed"] == 0 and report["unverified"] == 1
    assert report["details"][0]["reason"] == "cancelled_during_readback"


@pytest.mark.parametrize("fields,expected", [
    ({"@IsZeroLantency": 0}, "needs_fix"),
    ({"@IsZeroLantency": 0, "@IsZeroLatency": True}, "skipped"),
])
def test_preview_uses_same_alias_rules_without_readback_or_writes(fields, expected):
    tool = _tool()
    tool._get_sound_duration = Mock(return_value=7)
    sound = {"id": _id(0), "name": "Music"}
    tool.safe_call_waapi.return_value = {"return": [{**sound, "@IsStreamingEnabled": True, **fields}]}
    result = tool._run_core([sound], threshold=5)
    assert result.plan["coverage"][0]["status"] == expected
    assert "verification" not in result.plan
    if expected == "skipped":
        assert result.plan["coverage"][0]["reason"] == "conflicting_property: IsZeroLatency"
    tool.safe_call_waapi.assert_called_once()
    tool.call_waapi.assert_not_called()
    tool.begin_undo_group.assert_not_called()
