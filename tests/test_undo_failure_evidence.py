"""A failed undo-group close must not discard evidence or lead to a second close attempt."""
from unittest.mock import Mock

import pytest

from watt.agent.schemas import serialize_tool_result
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import finish_undo_group

from .test_cli_add_note import Notes
from .test_cli_auto_group_sfx import _LiveTree
from .test_cli_check_empty_structures import _issue, _tool_with_issues
from .test_cli_property_copy import BUS_REF, SOUND, _make_tool, _params, _snapshot
from .test_streaming_waapi_readback import _apply, _id, _tool


def assert_close_failed(result):
    assert not result.success and not result.can_fix
    assert "endGroup" in result.message
    assert result.plan["undo"]["operation"] == "ak.wwise.core.undo.endGroup"
    assert result.plan["undo"]["status"] == "close_unconfirmed"
    assert result.plan["undo"]["error"]
    payload = serialize_tool_result(result)
    assert not payload["success"] and payload["plan"]["undo"] == result.plan["undo"]
    assert len(payload["items"]) == len(result.items)


@pytest.mark.parametrize("reply", [None, {"error": "locked"}, RuntimeError("connection lost")])
def test_notes_end_failure_allows_readback_and_preserves_actual_changes(reply):
    class FailingNotes(Notes):
        def call(self, uri, args, **kwargs):
            result = super().call(uri, args, **kwargs)
            if uri.endswith("undo.endGroup"):
                if isinstance(reply, Exception):
                    raise reply
                return reply
            return result

    api = FailingNotes()
    result = api.run(apply=True)
    assert_close_failed(result)
    assert api.mutations.count("endGroup") == 1 and len(api.writes) == 2
    assert result.plan["summary"]["updated"] == 2
    assert all(row["actual_note"] == row["new_note"] for row in result.items)


def test_cancelled_write_keeps_unverified_ids_when_the_group_cannot_close():
    class CancelledNotes(Notes):
        def call(self, uri, args, **kwargs):
            result = super().call(uri, args, **kwargs)
            if uri.endswith("setNotes"):
                self.tool.cancel()
            if uri.endswith("endGroup"):
                return None
            return result

    api = CancelledNotes()
    result = api.run(apply=True)
    assert_close_failed(result)
    assert api.mutations[-3:] == ["beginGroup", "setNotes", "endGroup"]
    assert [(row["id"], row["status"]) for row in result.items] == [
        (api.ids[0], "unverified"), (api.ids[1], "cancelled"),
    ]


def test_streaming_keeps_both_successful_and_failed_field_readbacks():
    tool = _tool()
    tool.begin_undo_group.return_value.end_group.side_effect = RuntimeError("end unavailable")
    tool.safe_call_waapi.return_value = {"return": [{
        "id": _id(0), "@IsStreamingEnabled": True, "@IsZeroLantency": False,
    }]}
    result = _apply(tool)
    assert_close_failed(result)
    verification = result.plan["verification"]
    assert verification["changes_verified"] == verification["failed"] == 1
    assert {item["status"] for item in verification["details"]} == {"verified", "failed"}


@pytest.mark.parametrize("kind,field_count", [("volume", 1), ("positioning", 2)])
def test_live_properties_expose_undo_separately_and_keep_the_previous_error_field(kind, field_count):
    from .test_positioning_waapi_readback import Positions
    from .test_volume_waapi_readback import Faders

    api = Positions(version="2017.1") if kind == "positioning" else Faders()
    undo = api.tool.begin_undo_group.return_value
    undo.end_group.side_effect = RuntimeError("end unavailable")
    result = api.run()
    assert_close_failed(result)
    assert result.plan["verification"]["changes_verified"] == field_count
    assert result.plan["verification"]["undo_error"] == result.plan["undo"]["error"] == "end unavailable"
    undo.end_group.assert_called_once()


def test_cleanup_keeps_unconfirmed_steps_and_the_group_error():
    from .test_clean_redundant_live import Authoring

    api = Authoring()
    undo = api.tool.begin_undo_group.return_value
    undo.end_group.side_effect = RuntimeError("end unavailable")
    result = api.run()
    assert_close_failed(result)
    row = result.plan["coverage"][0]
    assert row["status"] == "unverified" and row["writes"] and row["steps"]
    assert result.plan["undo"]["error"] in row["reason"]
    undo.end_group.assert_called_once()


def test_grouping_keeps_verification_counts():
    tree = _LiveTree()
    tree.undo.end_group.side_effect = RuntimeError("end unavailable")
    result = tree.run(move=True)
    assert_close_failed(result)
    assert result.plan["created"] == 1 and result.plan["moved"] == 2
    assert result.items[0]["container_id"] == "group" and len(tree.writes) == 3
    tree.undo.end_group.assert_called_once()


def test_deletion_still_reports_verified_absence():
    tool = _tool_with_issues([_issue()])
    tool.begin_undo_group = Mock()
    tool.begin_undo_group.return_value.end_group.side_effect = RuntimeError("end unavailable")
    tool.call_waapi = Mock(return_value={})
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert_close_failed(result)
    assert result.plan["deletions"][0]["status"] == "verified"
    tool.call_waapi.assert_called_once()
    tool.begin_undo_group.return_value.end_group.assert_called_once()


def test_property_copy_verifies_the_actual_reference_after_close_failure(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.begin_undo_group = Mock()
    tool.begin_undo_group.return_value.end_group.side_effect = RuntimeError("end unavailable")
    tool.call_waapi = Mock(return_value={})
    tool.safe_call_waapi = Mock(return_value={"return": [{
        "id": SOUND["id"], "@@OutputBus": BUS_REF, "@OutputBus": BUS_REF,
    }]})
    result = tool.run(_params("apply", fields=["reference:OutputBus"], apply_fix=True), context)
    assert_close_failed(result)
    assert result.items[0]["status"] == "ok"
    tool.call_waapi.assert_called_once()
    tool.begin_undo_group.return_value.end_group.assert_called_once()


def test_smart_reference_copy_keeps_the_verified_guids(monkeypatch):
    from .test_smart_reference_copy_verification import NEW_BANK, NEW_EVENT, _Authoring

    monkeypatch.setenv("WATT_SRC_FLAT_COPY", "1")
    authoring = _Authoring()
    authoring.undo.end_group.side_effect = RuntimeError("end unavailable")
    result = authoring.run()
    assert_close_failed(result)
    assert [row.target_id for row in result.items] == [NEW_EVENT, NEW_BANK]
    assert [row.status for row in result.items] == ["Copied", "Copied"]
    authoring.undo.end_group.assert_called_once()


def test_caller_without_result_container_still_gets_the_error():
    undo = Mock()
    undo.end_group.side_effect = RuntimeError("end unavailable")
    with pytest.raises(RuntimeError, match="end unavailable"):
        finish_undo_group(undo, "test", None)
    undo.end_group.assert_called_once()
