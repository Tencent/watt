"""A desktop preview and its optional write share one operation record."""
import json
from unittest.mock import Mock

import pytest

from watt.core.history import get_history_store
from watt.tools.utils import ToolResult
from .test_gui_run_pilot import _runtime_stub, _ShellRenderMock


class _Writable(_ShellRenderMock):
    _cli_wwu_can_fix = True


def _execute(runtime, tool, params):
    runtime._begin_tool_history(tool, tool.tool_id, params)
    record_id = runtime._active_run["id"]
    runtime._execute_worker(tool, None, tool.tool_id, params)
    record = get_history_store().get(record_id)
    assert record and record["kind"] == "tool_run"
    return record


@pytest.mark.parametrize("outcome", ["committed", "recovered", "cancelled", "exception", "declined"])
def test_confirmed_wwu_history_uses_submitted_plan_and_actual_result(outcome):
    runtime, tool = _runtime_stub(), _Writable()
    runtime._window = object()
    runtime.dialog_manager.show_confirm_dialog = Mock(return_value="cancel" if outcome == "declined" else "apply")
    tool.tool_id = "check_streaming"
    tool.supports_cli.return_value = True
    tool.build_params_from_gui.return_value = {}
    params = {"target": {"mode": "ids", "ids": ["A"]}, "behavior": {"backend": "wwu"},
              "tool_params": {"project_file": "Test.wproj", "threshold": 7, "api_token": "redact-me"}}
    plan_id = "a" * 64
    preview = {"backend": "wwu", "plan_id": plan_id, "project_file": "Test.wproj",
               "changes": [{"guid": "A", "property": "IsStreamingEnabled", "scope": "global",
                            "old_value": False, "target_value": True}],
               "coverage": [{"guid": "A", "name": "Sound", "status": "needs_fix"}]}
    final = {"backend": "wwu", "transaction": {"status": "committed", "files": 1},
             "verification": {"changes_verified": 1, "remaining_changes": 0}}
    if outcome == "recovered":
        final = {"backend": "wwu", "transaction": {"status": "failed"},
                 "recovery": {"status": "rolled_back", "restored": ["Main.wwu"]}}

    def run(request, context):
        if not request["behavior"]["apply_fix"]:
            return ToolResult(True, "preview", plan=preview, can_fix=True)
        if outcome == "exception":
            raise RuntimeError("interrupted after confirmation")
        if outcome == "cancelled":
            runtime._cancel = True
        return ToolResult(outcome != "recovered", "finished apply", plan=final)

    tool.run.side_effect = run
    record = _execute(runtime, tool, params)
    applied = outcome != "declined"
    assert record["project"] == "Test"
    assert record["extra"]["confirmed"] is applied
    assert record["params"]["behavior"]["apply_fix"] is applied
    assert record["params"]["tool_params"]["api_token"] == "***"
    assert "redact-me" not in json.dumps(record)
    assert "plan_id" not in params["behavior"]
    if applied:
        assert record["params"]["behavior"]["plan_id"] == plan_id
    else:
        assert "plan_id" not in record["params"]["behavior"]
        assert tool.run.call_count == 1
    if outcome == "exception":
        assert "interrupted after confirmation" in record["message"]
        assert record["extra"]["tool_success"] is None and "plan" not in record["extra"]
    elif applied:
        assert record["extra"]["plan"] == final
        assert record["extra"]["tool_success"] is (outcome != "recovered")
    assert record["status"] == {"cancelled": "cancelled", "exception": "failed",
                                "recovered": "failed"}.get(outcome, "success")


def test_online_confirmation_records_selected_ids_and_retains_verification_overflow():
    runtime, tool = _runtime_stub(), _ShellRenderMock()
    runtime._window = object()
    runtime.dialog_manager.interactive = True
    runtime.dialog_manager.show_fix_or_export_dialog = Mock(return_value={"choice": "fix", "selected_ids": ["B"]})
    tool.tool_id = "check_volume"
    tool.supports_cli.return_value = True
    tool.build_params_from_gui.return_value = {"target": {"mode": "selection"}, "behavior": {"apply_fix": False}}
    verification = {"changes_verified": 301, "details": [{"guid": str(i), "token": "secret"} for i in range(301)]}
    undo = {"status": "failed", "message": "endGroup failed"}
    tool.run.side_effect = [
        ToolResult(True, "preview", items=["A", "B"], can_fix=True, selectable=True, id_func=str),
        ToolResult(False, "endGroup failed", plan={"backend": "waapi", "undo": undo, "verification": verification}),
    ]
    record = _execute(runtime, tool, {})
    assert record["status"] == "failed"
    assert record["params"]["behavior"] == {"apply_fix": True, "selected_ids": ["B"]}
    assert record["extra"]["plan"]["undo"] == undo
    saved = record["extra"]["plan"]["verification"]
    assert saved["changes_verified"] == saved["total_details"] == 301
    assert saved["truncated"] and len(saved["details"]) == 300
    assert len(verification["details"]) == 301 and verification["details"][0]["token"] == "secret"
    logfile = get_history_store().base_dir / record["log_file"]
    evidence = json.loads(logfile.read_text(encoding="utf-8").splitlines()[-1])
    assert evidence["verification"]["details"][-1] == {"guid": "300", "token": "***"}
    assert "secret" not in json.dumps(record)


def test_failed_deletions_are_distinct_from_the_undo_outcome():
    runtime, tool = _runtime_stub(), _ShellRenderMock()
    tool.tool_id = "check_empty_structures"
    tool.supports_cli.return_value = True
    tool.build_params_from_gui.return_value = {}
    plan = {"undo": {"status": "close_unconfirmed"},
            "deletions": [{"guid": "A", "status": "verified"}, {"guid": "B", "status": "failed"}]}
    tool.run.return_value = ToolResult(False, "partial deletion", plan=plan)
    record = _execute(runtime, tool, {"auto_fix": True})
    assert record["status"] == "failed" and record["params"]["behavior"]["apply_fix"]
    assert not record["extra"]["confirmed"]
    assert record["extra"]["plan"] == plan
