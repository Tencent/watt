"""Panel actions authorize only the active button or a live, nested confirmation."""
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.file_drop_detect.tool import FileDropDetectTool
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from watt.tools.utils import ToolResult
from watt.webui.dialogs import WebDialogManager
from watt.webui.page_adapter import apply_params_to_tool
from .test_gui_run_pilot import _runtime_stub
from .test_webui_execution_history import _execute


SET = "ak.wwise.core.object.setProperty"
COMMAND = "ak.wwise.ui.commands.execute"
LOCATE = {"command": "FindInProjectExplorerSyncGroup1", "objects": ["a"]}
APPLY = {"mode": "apply", "checked_fields": ["property:Volume"],
         "snapshot": {"name": "reset", "source_type": "Sound", "properties": {"Volume": 0}}}


def _panel(tool, request):
    runtime = _runtime_stub()
    tool.set_context(runtime.context)
    apply_params_to_tool(tool, request, runtime)
    return runtime


@pytest.mark.parametrize("cls,mode,intent", [
    (PropertyCopyTool, "absorb", "settings"),
    (PropertyCopyTool, "save_snapshot", "settings"),
    (PropertyCopyTool, "delete_snapshot", "settings"),
    (PropertyCopyTool, "compare", "read"),
    (P4AssetDiffTool, "scan", "vcs_read"),
    (P4AssetDiffTool, "refresh", "vcs_read"),
    (P4AssetDiffTool, "export", "report"),
    (P4AssetDiffTool, "unpack", "read"),
    (P4AssetDiffTool, "locate", "locate"),
    (FileDropDetectTool, "single", "locate"),
    (FileDropDetectTool, "batch", "vcs_read"),
    (PlatformUnrandomizeTool, "refresh", "read"),
    (SmartReviewSuiteTool, "scan", "read"),
])
def test_nonwriting_panel_does_not_inherit_apply_or_vcs_permissions(cls, mode, intent):
    tool = cls()
    request = {"mode": mode, "auto_fix": True, "behavior": {"apply_fix": True},
               "tool_params": {"mode": "apply"}}
    runtime = _panel(tool, request)
    previous = PermissionPolicy(allow_write=True, allow_filesystem=True, allow_vcs=True, yes=True, dry_run=False)
    runtime.context._permission_policy = previous
    tool._waapi_helper = Mock()
    observed = []

    def run(params, context):
        policy = context.permission_policy
        observed.append((policy.intent, policy.can_mutate(), policy.can_write_files(), policy.allow_vcs))
        assert policy is runtime.context.permission_policy
        with pytest.raises(AgentError):
            tool.call_waapi(SET)
        with pytest.raises(AgentError):
            tool.begin_undo_group("blocked")
        with pytest.raises(PermissionError):
            tool.safe_call_waapi(COMMAND, {"command": "Other"})
        if intent != "locate":
            with pytest.raises(PermissionError):
                tool.safe_call_waapi(COMMAND, LOCATE)
        return ToolResult(True, "ok")

    tool.run = run
    record = _execute(runtime, tool, request)
    assert record["status"] == "success"
    assert observed == [(intent, False, False, intent == "vcs_read")]
    assert not tool._waapi_helper.mock_calls
    assert runtime.context.permission_policy is previous


@pytest.mark.parametrize("bad", [
    {"checked_fields": []}, {"checked_fields": "property:Volume"}, {"checked_fields": [None]},
    {"checked_fields": [""]}, {"snapshot": None}, {"mode": "compare"},
])
def test_malformed_or_stale_property_apply_is_blocked_before_invocation(bad):
    tool = PropertyCopyTool()
    request = {**APPLY, **bad}
    runtime = _panel(tool, request)
    tool._mode = "apply"  # stale widget must not override a different top-level button
    tool.run = Mock()
    result = _execute(runtime, tool, request)
    assert result["status"] == "failed"
    tool.run.assert_not_called()
    assert runtime.context.permission_policy is None


def test_property_apply_revokes_captured_client_even_when_run_raises():
    tool = PropertyCopyTool()
    runtime = _panel(tool, APPLY)
    client = Mock()
    runtime.context._connection_client_getter = lambda: client
    captured = []

    def run(params, context):
        captured.append(context.waapi_client)
        captured[0].call(SET, {})
        raise RuntimeError("connection closed")

    tool.run = run
    record = _execute(runtime, tool, APPLY)
    assert record["status"] == "failed" and record["extra"]["confirmed"]
    assert record["extra"]["panel_actions"] == ["apply"]
    assert runtime.context.permission_policy is None
    with pytest.raises(AgentError):
        captured[0].call(SET, {})
    client.call.assert_called_once_with(SET, {})


def test_review_releases_write_privilege_on_failure_and_blocks_replayed_confirmation():
    tool = SmartReviewSuiteTool()
    runtime = _panel(tool, {})
    transitions = []
    captured = []

    def run(params, context):
        policy = context.permission_policy
        captured.append(context)
        transitions.append(policy.can_mutate())

        def fix():
            with tool.confirmed_gui_action(context, "fix"):
                transitions.append(runtime.context.permission_policy.can_mutate())
                policy.require_write()
                raise RuntimeError("simulated failure")

        with pytest.raises(RuntimeError, match="simulated failure"):
            tool._execute_fix_task(fix, None)
        transitions.append(policy.can_mutate())
        with pytest.raises(PermissionError):
            with tool.confirmed_gui_action(context, "fix"):
                pytest.fail("confirmation replayed")
        return ToolResult(False, "simulated failure")

    tool.run = run
    record = _execute(runtime, tool, {})
    assert record["extra"]["panel_actions"] == ["scan", "fix"]
    assert transitions == [False, True, False]
    assert runtime.context.permission_policy is None
    with pytest.raises(PermissionError):
        with tool.confirmed_gui_action(captured[0], "fix"):
            pytest.fail("expired confirmation")


@pytest.mark.parametrize("choices,expected", [
    (["close"], []), (["trash", "close"], ["trash"]), (["trash", "p4_delete"], ["trash", "p4_delete"]),
])
def test_trash_and_p4_delete_have_distinct_nested_consent(choices, expected):
    tool = FileDropDetectTool()
    request = {"mode": "batch"}
    runtime = _panel(tool, request)
    item = dict(status="unreferenced", cleanup_verified=True, file_digest="hash", local_path="item.wem",
                platform="Android", language="SFX", path="item.wem", reason="")
    actions = []
    answers = iter(choices)
    tool.show_confirm_dialog = lambda **kwargs: kwargs["on_result"](next(answers))

    def trash(items, page, **kwargs):
        policy = runtime.context.permission_policy
        assert policy.can_write_files() and not policy.can_mutate()
        actions.append(policy.mode)
        tool._show_trash_result_dialog(1, 0, 0, ["item.wem"], items, page)
        assert policy.intent == "trash"

    def delete(items, page, **kwargs):
        policy = runtime.context.permission_policy
        assert not policy.can_write_files() and not policy.can_mutate()
        policy.require_intent("vcs_delete")
        actions.append(policy.mode)

    def run(params, context):
        with pytest.raises(PermissionError):
            with tool.confirmed_gui_action(context, "p4_delete"):
                pytest.fail("direct delete")
        tool._show_batch_result_dialog([], [item], [], 1, None)
        assert context.permission_policy.intent == "vcs_read"
        return ToolResult(True, "ok")

    tool.run = run
    tool._move_batch_wems_to_trash = trash
    tool._p4_mark_for_delete = delete
    record = _execute(runtime, tool, request)
    assert record["status"] == "success" and actions == expected
    assert record["extra"]["panel_actions"] == ["batch", *expected]
    assert runtime.context.permission_policy is None


@pytest.mark.parametrize("exists", [True, False])
def test_locate_finishes_on_the_worker_and_reports_verified_outcome(exists):
    guid = "{11111111-1111-1111-1111-111111111111}"
    request = {"mode": "locate", "wwise_guid": guid}
    tool = P4AssetDiffTool()
    runtime = _panel(tool, request)
    tool._waapi_helper = Mock()
    tool._waapi_helper.safe_call.side_effect = [
        {"return": [{"id": guid}] if exists else []}, None, {"objects": [{"id": guid}]},
    ]
    record = _execute(runtime, tool, request)
    assert record["status"] == ("success" if exists else "failed")
    assert tool._waapi_helper.safe_call.call_count == (3 if exists else 1)
    assert runtime.context.permission_policy is None


@pytest.mark.parametrize("reply", [
    "fix", {"choice": "fix"}, {"choice": "fix", "selected_ids": "1"},
    {"choice": "fix", "selected_ids": ["0"]},  # disabled row
    {"choice": "fix", "selected_ids": ["1", "501"]},  # beyond the full preview
    {"choice": "fix", "selected_ids": ["1", "1"]},
])
def test_selectable_confirmation_cannot_include_hidden_or_disabled_rows(reply):
    manager = WebDialogManager(_runtime_stub())
    manager._ask = Mock(return_value=reply)
    with pytest.raises(ValueError, match="visible preview"):
        manager.show_fix_or_export_dialog(items=list(range(501)), selectable=True, item_id=str,
                                          item_disabled=lambda value: value == 0)


def test_dialog_response_cannot_replace_first_choice_or_outlive_cancellation():
    runtime = _runtime_stub()
    dialog = runtime.dialog_manager
    seen = []

    def answer(payload):
        seen.append(payload["id"])
        assert dialog.respond(payload["id"], "cancel")
        assert not dialog.respond(payload["id"], "fix")

    runtime.show_dialog = answer
    assert dialog.show_fix_or_export_dialog() == "cancel"
    assert not dialog.respond(seen[0], "fix")
    runtime.show_dialog = lambda payload: seen.append(payload["id"])
    runtime._cancel = True
    assert dialog.show_fix_or_export_dialog() == "cancel"
    assert not dialog.respond(seen[-1], "fix")
