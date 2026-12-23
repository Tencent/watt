"""The shell and custom panels must surface an unconfirmed group even after cancellation."""
from unittest.mock import Mock

import pytest

from watt.tools.utils import ToolResult, finish_undo_group, report_undo_failure

from .test_gui_run_pilot import _SharedPanelMock, _ShellRenderMock, _runtime_stub
from .test_webui_execution_history import _execute


@pytest.mark.parametrize("panel", [False, True])
@pytest.mark.parametrize("cancelled", [False, True])
def test_group_close_error_reaches_the_desktop_and_history(panel, cancelled):
    runtime = _runtime_stub()
    runtime._notify_finished = Mock()
    tool = _SharedPanelMock() if panel else _ShellRenderMock()
    tool.tool_id = "property_copy" if panel else "check_volume"
    tool.supports_cli.return_value = True
    fields = ["property:Volume"]
    request = {"mode": "apply", "checked_fields": fields} if panel else {"auto_fix": True}
    tool.build_params_from_gui.return_value = {
        "tool_params": ({"mode": "apply", "snapshot": "baseline", "fields": fields,
                         "field_filter": "explicit"} if panel else {}),
        "behavior": {"apply_fix": True},
    }
    result = ToolResult(True, "1 verified", items=[{"GUID": "a"}], headers=["GUID"],
                        row_func=lambda row: [row["GUID"]], plan={"verification": {"verified": 1}})

    def write(params, context):
        runtime._cancel = cancelled
        undo = Mock()
        undo.end_group.side_effect = RuntimeError("lost confirmation")
        finish_undo_group(undo, "Volume", result.plan)
        return report_undo_failure(result, result.plan)

    tool.run.side_effect = write
    record = _execute(runtime, tool, request)
    assert record["status"] == ("cancelled" if cancelled else "failed")
    assert record["extra"]["plan"] == result.plan
    assert record["extra"]["tool_success"] is False
    assert "endGroup" in result.message and "lost confirmation" in record["message"]
    assert [event["content"] for name, event in runtime.events if name == "toast"
            and event["type"] == "error"] == [result.message]
    done = dict(runtime.events)["tool_done"]
    assert not done["ok"] and done["error"] == result.message
    runtime._notify_finished.assert_called_once_with(tool.tool_id, result.message)
    if not panel:
        modal = dict(runtime.events)["tool_result"]
        assert modal["message"] == result.message and not modal["can_fix"] and not modal["success"]
