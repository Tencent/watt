"""The suite must never widen a selection or write a stale interactive preview."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.live_approval import StalePreview
from .test_cli_smart_review_suite import SOUND, _context, _ok_result, _params, _ready_tool


VOLUME = SOUND["id"] + "|Volume"
STREAM = SOUND["id"] + "|IsStreamingEnabled"
RULES = {"check_concurrency": False}
BAD_PICKS = [None, [], VOLUME, [1], [""], [["bad"]], [VOLUME, VOLUME],
             [VOLUME, "other|Volume"], [VOLUME, SOUND["id"] + "|smart_review_suite_rule_bus"]]


def _volume(value=-4):
    return _ok_result([{"obj": SOUND, "volume": value}])


def _stream(duration=6.001):
    return _ok_result([{"obj": SOUND, "duration": duration, "issue_type": "Streaming", "is_streaming": False}])


def _bus(override=False):
    return _ok_result([{"obj": SOUND, "bus_name": "Master Audio Bus", "override": override}])


@pytest.mark.parametrize("ids", BAD_PICKS)
def test_cli_invalid_row_selection_never_expands_to_all(ids):
    tool, writes, _ = _ready_tool()
    params = _params(apply_fix=True, tool_params=RULES)
    params["behavior"]["selected_ids"] = ids
    with patch.object(CheckVolumeTool, "_run_core", return_value=_volume()), \
            patch.object(CheckBusTool, "_run_core", return_value=_bus()), \
            patch.object(CheckStreamingTool, "_run_core", return_value=_stream()):
        result = tool.run(params, _context())
    assert not result.success and "selected_ids" in result.message and not writes
    assert not result.items and not (result.plan or {}).get("changes")
    tool.begin_undo_group.assert_not_called()


@pytest.mark.parametrize("location", ["top_level", "tool_params", "apply_fix"])
def test_misplaced_selection_or_non_boolean_apply_cannot_trigger_a_full_fix(location):
    tool, writes, _ = _ready_tool()
    params = _params(apply_fix=True, tool_params=dict(RULES))
    if location == "apply_fix":
        params["behavior"]["apply_fix"] = "false"
    else:
        target = params if location == "top_level" else params["tool_params"]
        target["selected_ids"] = [VOLUME]
    result = tool.run(params, _context())
    assert not result.success and "behavior." in result.message and not writes
    tool.begin_undo_group.assert_not_called()


def test_cli_applies_only_exact_preview_ids_even_on_same_sound():
    tool, _, _ = _ready_tool()
    tool.call_waapi = MagicMock(return_value={})
    tool.safe_call_waapi = MagicMock(return_value={"return": [{**SOUND, "@IsStreamingEnabled": True}]})
    params = _params(tool_params=RULES)
    with patch.object(CheckVolumeTool, "_run_core", return_value=_volume()), \
            patch.object(CheckBusTool, "_run_core", return_value=_bus()), \
            patch.object(CheckStreamingTool, "_run_core", return_value=_stream()):
        preview = tool.run(params, _context())
        rows = preview.plan["changes"]
        assert [row["row_id"] for row in rows] == [VOLUME, STREAM]
        params["behavior"]["selected_ids"] = [rows[1]["row_id"]]
        limited = tool.run(params, _context())
        assert limited.plan["changes"] == [rows[1]]
        params["behavior"]["apply_fix"] = True
        result = tool.run(params, _context())
    assert result.success and "1 verified out of 1" in result.message
    assert result.plan["changes"] == limited.plan["changes"]
    assert [item.status for item in result.items] == ["not_selected", "report_only", "verified"]
    tool.call_waapi.assert_called_once_with("ak.wwise.core.object.setProperty", {
        "object": SOUND["id"], "property": "IsStreamingEnabled", "value": True,
    })


def _interactive(tmp_path, ids, change="", action="fix"):
    tool, writes, _ = _ready_tool()
    params = _params(tool_params=dict(RULES))
    project = {"id": "P", "filePath": str(tmp_path / "Voice.wproj")}
    root = dict(SOUND)
    volume, bus, stream = _volume(), _bus(), _stream()
    callback = []
    policy = MagicMock()

    def read(uri, args):
        if uri.endswith("getSelectedObjects"):
            return {"objects": [root.copy()]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [project.copy()]}
        return {"return": [{**SOUND, "@Volume": 0}]}

    def confirm(**dialog):
        callback.append(dialog["on_" + action])
        assert not writes
        if change == "project":
            project["id"] = "another"
        elif change == "path":
            project["filePath"] = str(tmp_path / "other" / "Voice.wproj")
        elif change == "selection":
            root["id"] = "B"
        elif change == "descendant":
            tool._collect_review_objects.return_value = [SOUND, {**SOUND, "id": "B"}]
        elif change == "volume":
            volume.items[0]["volume"] = -2
        elif change == "fixed":
            volume.items.clear()
        elif change == "stream":
            stream.items[0]["duration"] = 6.002  # same display text, different source value
        elif change == "bus":
            bus.items[0]["override"] = True
        elif change == "failed_rule":
            bus.success = False
        elif change == "options":
            params["tool_params"]["check_bus"] = False
        elif change == "controls":
            tool.apply_params_snapshot({"bus_direct_only": True})
        elif change == "cancel":
            tool.cancel()
        if ids is None:
            callback[0]()
        else:
            callback[0](ids)

    tool.safe_call_waapi = read
    tool.show_confirm_dialog = MagicMock()
    tool.show_csv_export_dialog = MagicMock()
    tool.show_fix_or_export_dialog = confirm
    with patch.object(CheckVolumeTool, "_run_core", return_value=volume), \
            patch.object(CheckBusTool, "_run_core", return_value=bus), \
            patch.object(CheckStreamingTool, "_run_core", return_value=stream):
        result = tool.run(params, SimpleNamespace(interactive=True, permission_policy=policy))
    assert callback and tool._live_approval is None
    with pytest.raises(StalePreview):
        callback[0]([VOLUME])
    return tool, writes, policy, result


@pytest.mark.parametrize("action", ["fix", "export"])
@pytest.mark.parametrize("ids", BAD_PICKS)
def test_missing_empty_malformed_or_partial_gui_selection_is_rejected(tmp_path, ids, action):
    tool, writes, policy, result = _interactive(tmp_path, ids, action=action)
    assert not result.success and not writes
    policy.require_write.assert_not_called()
    tool.begin_undo_group.assert_not_called()
    tool.show_csv_export_dialog.assert_not_called()


@pytest.mark.parametrize("change", [
    "project", "path", "selection", "descendant", "volume", "fixed", "stream", "bus",
    "failed_rule", "options", "controls", "cancel", "",
])
def test_confirm_must_revalidate_project_scope_raw_values_and_every_rule(tmp_path, change):
    tool, writes, policy, result = _interactive(tmp_path, [VOLUME], change)
    success = not change
    assert result.success is success
    assert len(writes) == policy.require_write.call_count == tool.begin_undo_group.call_count == int(success)
    if success:
        assert tool._collect_review_objects.call_count == 2
        assert [row.status for row in result.items] == ["verified", "report_only", "not_selected"]
