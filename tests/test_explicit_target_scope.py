"""GUI-compatible fallbacks must reject the same unverified roots as the CLI resolver."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.targeting import TargetResolver
from watt.tools.add_note.tool import AddNoteTool
from watt.tools.auto_group_sfx.tool import AutoGroupSfxTool
from watt.tools.base_tool import ToolContext
from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.check_empty_structures.tool import CheckEmptyStructuresTool
from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.clean_redundant.tool import CleanRedundantTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from watt.tools.threading import ToolExecutionError
from watt.tools.utils import ToolWaapiHelper
from watt.webui.api import ShellApi
from .test_gui_run_pilot import _runtime_stub


A, B, C = [
    {"id": f"{{A0000000-0000-0000-0000-{i:012d}}}", "type": "Sound", "name": f"Sound{i}",
     "path": rf"\Actor-Mixer Hierarchy\Main\Sound{i}"}
    for i in range(3)
]


def offline_tool(cls, response):
    tool = cls()
    tool.log = Mock()
    tool.safe_call_waapi = Mock(return_value=response)
    tool.call_waapi = Mock(side_effect=AssertionError("Unexpected second query or write"))
    tool.begin_undo_group = Mock(side_effect=AssertionError("Unverified scope cannot start an undo group"))
    return tool


@pytest.mark.parametrize("cls", [CheckConcurrencyTool, CheckEmptyStructuresTool, SmartReviewSuiteTool])
@pytest.mark.parametrize("target", [
    {"mode": "waql", "query": "$ from type Sound"},
    {"mode": "project", "root": r"\Actor-Mixer Hierarchy\Main"},
    {"mode": "selection"},
], ids=["waql", "subtree", "selection"])
@pytest.mark.parametrize("reply", ["empty", "error", "unavailable", "malformed"])
def test_web_scan_distinguishes_empty_scope_from_failed_waapi_query(cls, target, reply):
    """Exercise the real GUI tool and WAAPI adapter, faking only the transport and dialogs."""
    selection = target["mode"] == "selection"
    field = "objects" if selection else "return"
    response = {field: []}
    if reply == "error":
        response["error"] = "incomplete"
    elif reply == "malformed":
        response[field] = [{"type": "Sound"}]
    call = Mock(return_value=response, side_effect=OSError("disconnected") if reply == "unavailable" else None)
    client = SimpleNamespace(call=call)
    dialogs = Mock(interactive=True)
    tool = cls()
    tool.set_context(ToolContext(execution_mode="web", headless=True, dialog_manager=dialogs))
    tool.set_waapi_helper(ToolWaapiHelper(client, version_getter=lambda: "2023.1"))
    params = {"target": target}
    if cls is SmartReviewSuiteTool:
        # Exercise target resolution without a preliminary write-approval scope probe.
        params["tool_params"] = {"check_volume": False, "check_streaming": False}
    context = ToolExecutionContext.for_gui(tool.context, None, params, log=Mock(), is_cancelled=lambda: False)
    result = tool.run(params, context)

    assert result.success is (reply == "empty"), result.message
    assert not result.can_fix and not result.items
    if not result.success:
        dialogs.show_confirm_dialog.assert_not_called()
    call.assert_called_once()
    uri, args = call.call_args.args
    assert uri == ("ak.wwise.ui.getSelectedObjects" if selection else "ak.wwise.core.object.get")
    options = call.call_args.kwargs.get("options") or args["options"]
    assert options["return"] == ["id", "name", "type", "path"]
    if "root" in target:
        assert args["from"] == {"path": [target["root"]]}
        assert args["transform"] == [{"select": ["descendants"]}]
    if "query" in target:
        assert args["waql"] == target["query"]


@pytest.mark.parametrize("cls", [CheckConcurrencyTool, CheckEmptyStructuresTool, SmartReviewSuiteTool])
def test_web_worker_never_substitutes_selection_for_a_failed_explicit_query(cls):
    runtime = _runtime_stub()
    runtime._begin_tool_history = Mock()
    runtime.is_connected = lambda: True
    runtime.context._wwise_version_getter = lambda: "2023.1"
    call = Mock(return_value={"error": "failed", "return": []})
    runtime.manager.update_client(SimpleNamespace(call=call))
    tool = cls()
    runtime._tools[tool.tool_id] = tool
    query = "$ from type Sound"
    params = {"target": {"mode": "waql", "query": query}}
    if cls is SmartReviewSuiteTool:
        params["tool_params"] = {"check_volume": False, "check_streaming": False}
    try:
        assert ShellApi(runtime).run_tool(tool.tool_id, params)["ok"]
        runtime._worker_thread.join(timeout=3)
        assert runtime.events[-1] == ("tool_done", {"tool_id": tool.tool_id, "ok": False, "error": ""})
        call.assert_called_once()
        assert call.call_args.args[0] == "ak.wwise.core.object.get"
        assert call.call_args.args[1]["waql"] == query
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("cls", [CheckConcurrencyTool, CheckEmptyStructuresTool, SmartReviewSuiteTool])
def test_web_rejects_mixed_scope_before_connecting_or_starting_a_worker(cls):
    runtime = _runtime_stub()
    runtime.is_connected = Mock(return_value=True)
    runtime._begin_tool_history = Mock()
    tool = cls()
    runtime._tools[tool.tool_id] = tool
    try:
        params = {"target": {"mode": "project", "ids": [B["id"]]}}
        result = ShellApi(runtime).run_tool(tool.tool_id, params)
        assert not result["ok"] and "target.ids" in result["error"]
        runtime.is_connected.assert_not_called()
        runtime._begin_tool_history.assert_not_called()
        assert not runtime.is_running()
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("cls", [CheckConcurrencyTool, CheckEmptyStructuresTool, SmartReviewSuiteTool])
def test_cli_target_failure_is_not_retried_through_the_gui_path(cls):
    tool = offline_tool(cls, {"return": []})
    call = Mock(return_value={"error": "incomplete", "return": []})
    resolver = TargetResolver(lambda: SimpleNamespace(call=call), wwise_version_getter=lambda: "2023.1")
    tool.set_context(ToolContext(execution_mode="cli", headless=True, target_resolver=resolver))
    with pytest.raises(AgentError, match="TOOL_FAILED"):
        tool.run({"target": {"mode": "waql", "query": "$ from type Sound"}}, ToolExecutionContext())
    call.assert_called_once()
    tool.safe_call_waapi.assert_not_called()


def test_suite_missing_paths_cannot_widen_scope_when_the_children_query_fails():
    tool = offline_tool(SmartReviewSuiteTool, None)
    tool.safe_call_waapi.side_effect = [
        {"return": [{"id": "direct", "type": "Sound"}]},
        {"error": "failed", "return": []},
    ]
    result = tool.run({"target": {"mode": "project"}, "tool_params": {"include_selected": False}},
                      ToolExecutionContext())
    assert not result.success and not result.can_fix
    assert tool.safe_call_waapi.call_count == 2


@pytest.mark.parametrize("cls", (
    AddNoteTool, AutoGroupSfxTool, CheckBusTool, CheckConcurrencyTool, CheckEmptyStructuresTool,
    CheckLoudnessTool, CheckMonoTool, CheckPositioningTool, CheckStreamingTool, CheckVolumeTool,
    CleanRedundantTool, PlatformUnrandomizeTool, PropertyCopyTool, SmartReferenceCopyTool, SmartReviewSuiteTool,
))
@pytest.mark.parametrize("response", [
    {"return": [A]}, {"return": [A, B, A]}, {"return": [A, C]},
    {"return": [A, B], "error": "incomplete"},
], ids=("partial", "duplicate", "unexpected", "error"))
def test_incomplete_paths_stop_before_descendant_expansion_or_write(cls, response):
    tool = offline_tool(cls, response)
    caps = tool.get_cli_capabilities()
    params = caps["usage_example"]
    params["target"] = {"mode": "paths", "paths": [A["path"], B["path"]]}
    params["behavior"] = {"apply_fix": caps["can_fix"], "auto_export": False}
    context = ToolExecutionContext(headless=True, permission_policy=Mock())
    if cls is PlatformUnrandomizeTool:
        # Test the live root query without involving a saved project or platform selection.
        with pytest.raises(ValueError):
            tool._scan_target(params["target"], context, None)
    elif cls is SmartReferenceCopyTool:
        tool._build_scan_plan = Mock(side_effect=AssertionError("Unexpected copy scan"))
        with pytest.raises(ToolExecutionError):
            tool.run(params, context)
    else:
        result = tool.run(params, context)
        assert not result.success and not result.can_fix
    tool.safe_call_waapi.assert_called_once()
    tool.call_waapi.assert_not_called()
    tool.begin_undo_group.assert_not_called()


@pytest.mark.parametrize("cls", [CheckStreamingTool, SmartReferenceCopyTool])
@pytest.mark.parametrize("rows", [[A], [A, C], [A, B, A]])
def test_missing_or_wrong_guids_cannot_be_applied(cls, rows):
    tool = offline_tool(cls, {"return": rows})
    params = {"target": {"mode": "ids", "ids": [A["id"], B["id"]]}, "behavior": {"apply_fix": True}}
    context = ToolExecutionContext(headless=True, permission_policy=Mock())
    if cls is CheckStreamingTool:
        assert not tool.run(params, context).success
    else:
        tool._execute_copy = Mock(side_effect=AssertionError("Unexpected copy"))
        with pytest.raises(ToolExecutionError):
            tool.run(params, context)
    tool.safe_call_waapi.assert_called_once()


@pytest.mark.parametrize("target", [
    {"mode": "ids", "ids": [A["id"]]}, {"mode": "paths", "paths": [A["path"]]},
    {"mode": "waql", "query": "$ from type Event"}, {"mode": "project", "root": r"\Events\One"},
])
def test_cleanup_cannot_ignore_a_restricted_target_in_every_active_rule(target):
    tool = CheckEmptyStructuresTool()
    options = {"check_empty_structures": False, "check_empty_events": True, "event_scope": "project"}
    params = {"target": target, "tool_params": options}
    assert not tool.validate_params(params)[0]
    tool.apply_params_snapshot(options)
    assert not tool.validate_params({"target": target})[0]
    options.update(check_empty_structures=True, structure_scope="selection")
    assert tool.validate_params(params)[0]


@pytest.mark.parametrize("response", [
    {"return": [A, B]}, {"return": [B]}, {"return": [A], "error": "incomplete"},
])
def test_reference_copy_does_not_take_first_ambiguous_parent(response):
    tool = offline_tool(SmartReferenceCopyTool, response)
    with pytest.raises(ToolExecutionError):
        tool._get_object_by_path(A["path"])


def test_property_copy_does_not_collapse_different_paths_onto_one_guid_across_batches(monkeypatch):
    from watt.tools.property_copy import tool as module
    monkeypatch.setattr(module, "_OBJECT_BATCH", 1)
    tool = offline_tool(PropertyCopyTool, None)
    tool.safe_call_waapi.side_effect = [{"return": [A]}, {"return": [{**B, "id": A["id"]}]}]
    with pytest.raises(ValueError):
        tool._unique_targets({"mode": "paths", "paths": [A["path"], B["path"]]}, None)
