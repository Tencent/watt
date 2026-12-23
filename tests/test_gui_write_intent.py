from unittest.mock import Mock

import pytest

from watt.tools.add_note.tool import AddNoteTool
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.utils import ToolResult
from watt.webui.page_adapter import WebPage, apply_params_to_tool
from .test_gui_run_pilot import _runtime_stub


@pytest.mark.parametrize("params", [
    {"behavior": []}, {"behavior": {"dry_run": True}}, {"selected_ids": ["A"]},
    {"behavior": {"selected_ids": ["A"]}}, {"tool_params": {"selected_ids": ["A"]}},
    {"behavior": {"live_plan_id": "a" * 64}},
])
def test_shell_cannot_silently_drop_restrictions(params):
    from watt.webui.runtime import WebRuntime
    error = WebRuntime()._prepare_wwise_for_run(CheckVolumeTool(), "check_volume", params)
    assert error["ok"] is False


def test_hidden_auto_fix_cannot_turn_note_preview_into_a_write():
    runtime = _runtime_stub()
    runtime.auto_fix = True
    assert runtime._merged_cli_params(CheckVolumeTool(), None, {"auto_fix": True})["behavior"]["apply_fix"]
    tool = AddNoteTool()
    tool.set_context(runtime.context)
    params = {"auto_fix": True, "content": "Test"}
    page = WebPage(runtime)
    apply_params_to_tool(tool, params, runtime, page)
    assert not tool.show_auto_fix()
    assert not runtime._merged_cli_params(tool, page, params)["behavior"]["apply_fix"]


@pytest.mark.parametrize("backend, auto_fix", [("waapi", True), ("waapi", False), ("wwu", False)])
def test_channel_read_failure_stops_before_scan_or_conversion(backend, auto_fix):
    runtime = _runtime_stub()
    runtime._running = True
    runtime.auto_fix = auto_fix
    tool = CheckMonoTool()
    tool.set_context(runtime.context)
    tool.run = Mock()
    original_policy = runtime.context.permission_policy
    page = WebPage(runtime)
    request = {"target_channels": "stereo", "convert_mode": "downmix",
               "behavior": {"backend": backend}, "auto_fix": auto_fix}
    apply_params_to_tool(tool, request, runtime, page)
    tool._param_target_channels.currentIndex = Mock(side_effect=RuntimeError("channel selector unavailable"))

    runtime._execute_worker(tool, page, tool.tool_id, request)

    tool.run.assert_not_called()
    event, result = runtime.events[-1]
    assert event == "tool_done" and not result["ok"] and "channel selector unavailable" in result["error"]
    assert not runtime.is_running() and runtime.context.permission_policy is original_policy
    assert runtime._last_tool_result is None


@pytest.mark.parametrize("snapshot", [None, [], {"tool_params": None}, {"tool_params": []}])
def test_invalid_gui_snapshot_cannot_authorize_default_values(snapshot):
    runtime = _runtime_stub()
    tool = CheckVolumeTool()
    tool.build_params_from_gui = Mock(return_value=snapshot)
    with pytest.raises(ValueError, match="check_volume"):
        runtime._merged_cli_params(tool, None, {"auto_fix": True})


@pytest.mark.parametrize("options", [{}, {"target_channels": 1}, {"target_channels": True}])
def test_wrong_or_missing_channel_setting_cannot_reverse_stereo_request(options):
    runtime = _runtime_stub()
    tool = CheckMonoTool()
    tool.build_params_from_gui = Mock(return_value={"tool_params": options})
    with pytest.raises(ValueError, match="target_channels"):
        runtime._merged_cli_params(tool, None, {"target_channels": "stereo", "auto_fix": True})


@pytest.mark.parametrize("label, count", [("mono", 1), ("stereo", 2)])
def test_channel_mapping_preserves_explicit_choice_and_rejects_conflicting_overrides(label, count):
    runtime = _runtime_stub()
    tool = CheckMonoTool()
    request = {"target_channels": label, "auto_fix": True, "convert_mode": "right"}
    apply_params_to_tool(tool, request, runtime)
    mapped = runtime._merged_cli_params(tool, None, request)
    assert mapped["tool_params"]["target_channels"] == count
    assert mapped["tool_params"]["convert_mode"] == "right"
    assert mapped["behavior"]["apply_fix"]
    request["tool_params"] = {"target_channels": 3 - count}
    with pytest.raises(ValueError, match="target_channels"):
        runtime._merged_cli_params(tool, None, request)


@pytest.mark.parametrize("fields", [
    {"target_channels": "mono", "channels": 2},
    {"target_channels": "stereo", "channels": 0},
    {"target_channels": 1, "channels": True},
    {"target_channels": "mono", "tool_params": {"channels": "stereo"}},
    {"tool_params": {"target_channels": 2, "channels": 1}},
    {"target_channels": "mono", "convert_mode": "right", "tool_params": {"convert_mode": "left"}},
])
def test_conflicting_channel_fields_cannot_authorize_conversion(fields):
    runtime = _runtime_stub()
    tool = CheckMonoTool()
    request = {**fields, "auto_fix": True}
    apply_params_to_tool(tool, request, runtime)
    with pytest.raises(ValueError, match="check_mono"):
        runtime._merged_cli_params(tool, None, request)


@pytest.mark.parametrize("fields, count", [
    ({"target_channels": "mono", "channels": 0}, 1),
    ({"target_channels": "stereo", "channels": 2}, 2),
    ({"channels": "stereo"}, 2),
    ({"tool_params": {"target_channels": 2}}, 2),
])
def test_consistent_channel_aliases_produce_one_canonical_value(fields, count):
    runtime = _runtime_stub()
    tool = CheckMonoTool()
    request = {**fields, "auto_fix": True}
    apply_params_to_tool(tool, request, runtime)
    mapped = runtime._merged_cli_params(tool, None, request)
    assert mapped["tool_params"]["target_channels"] == count and mapped["behavior"]["apply_fix"]
    assert "channels" not in mapped["tool_params"]


def test_mono_gui_default_is_for_preview_only():
    runtime = _runtime_stub()
    tool = CheckMonoTool()
    apply_params_to_tool(tool, {}, runtime)
    assert not runtime._merged_cli_params(tool, None, {})["behavior"]["apply_fix"]
    with pytest.raises(ValueError, match="target_channels"):
        runtime._merged_cli_params(tool, None, {"auto_fix": True})
    for fields in ({"channels": 0}, {"target_channels": 1}, {"tool_params": {"target_channels": 1}}):
        request = {**fields, "auto_fix": True}
        apply_params_to_tool(tool, request, runtime)
        mapped = runtime._merged_cli_params(tool, None, request)
        assert mapped["tool_params"]["target_channels"] == 1 and mapped["behavior"]["apply_fix"]


@pytest.mark.parametrize("mode, execute, allowed", [
    ("scan", False, False), ("scan", True, False), ("apply", False, False),
    ("apply", "true", False), ("apply", True, True),
])
def test_only_explicit_copy_action_has_write_permission(mode, execute, allowed):
    runtime = _runtime_stub()
    runtime.auto_fix = True
    runtime._window = object()
    runtime._offer_fix_or_export = Mock()
    tool = SmartReferenceCopyTool()
    tool.set_context(runtime.context)
    params = {"mode": mode, "execute_copy": execute, "auto_fix": True,
              "tool_params": {"execute_copy": True}}
    page = WebPage(runtime)
    apply_params_to_tool(tool, params, runtime, page)
    tool.run = Mock(return_value=ToolResult(True, "ok", can_fix=True))
    runtime._execute_worker(tool, page, tool.tool_id, params)
    mapped, context = tool.run.call_args.args
    assert mapped["behavior"]["apply_fix"] is allowed
    assert context.permission_policy.can_mutate() is allowed
    assert "execute_copy" not in mapped["tool_params"]
    runtime._offer_fix_or_export.assert_not_called()
