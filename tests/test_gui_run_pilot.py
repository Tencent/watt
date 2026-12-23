# -*- coding: utf-8 -*-
"""Web worker routing for shared results, custom panels and legacy tools."""

from unittest.mock import MagicMock

import pytest

from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.export_list.tool import ExportListTool
from watt.tools.file_drop_detect.tool import FileDropDetectTool
from watt.tools.find_bank.tool import FindBankTool
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.scan_unreferenced.tool import ScanUnreferencedTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from watt.tools.utils import ToolResult
from watt.webui.page_adapter import apply_params_to_tool
from watt.webui.runtime import WebRuntime


class _ShellRenderMock(MagicMock):
    _gui_renders_result = True


class _CustomPanelMock(MagicMock):
    _gui_renders_result = False


class _SharedPanelMock(_CustomPanelMock):
    _gui_uses_run = True


class _FakeCombo:
    def __init__(self, index):
        self._index = index

    def currentIndex(self):
        return self._index


class _FakeValue:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value

    def text(self):
        return str(self._value)


def _runtime_stub():
    runtime = WebRuntime()
    runtime.push_log = lambda message: None
    runtime.push_progress = lambda current, total: None
    runtime._notify_finished = lambda tool_id, error: None
    runtime.events = []

    def capture(name, payload=None):
        runtime.events.append((name, payload))

    runtime.push_event = capture
    return runtime


def test_gui_uses_run_path_follows_predicate_not_allowlist():
    volume = CheckVolumeTool()
    assert getattr(type(volume), "_gui_renders_result", True) is True
    assert volume.supports_cli() is True
    assert WebRuntime._gui_uses_run_path(volume) is True

    for panel_type in (
        FileDropDetectTool, P4AssetDiffTool, PropertyCopyTool, PlatformUnrandomizeTool, SmartReviewSuiteTool,
    ):
        panel = panel_type()
        assert panel._gui_renders_result is False
        assert panel.supports_cli() is True
        assert WebRuntime._gui_uses_run_path(panel) is True


def test_check_bus_build_params_maps_scope_combo():
    tool = CheckBusTool()
    tool._param_scope_combo = _FakeCombo(0)
    params = tool.build_params_from_gui(None)
    assert params["target"]["mode"] == "project"
    assert params["tool_params"]["scope"] == "project"
    assert params["tool_params"]["include_descendants"] is True

    tool._param_scope_combo = _FakeCombo(1)
    params = tool.build_params_from_gui(None)
    assert params["target"]["mode"] == "selection"
    assert params["tool_params"]["scope"] == "selection"


def test_check_bus_target_from_params_honors_scope_when_target_is_default_selection():
    tool = CheckBusTool()
    target = tool._target_from_params(
        {"target": {"mode": "selection"}, "tool_params": {"scope": "project"}},
        {"scope": "project"},
    )
    assert target == {"mode": "project"}
    target = tool._target_from_params(
        {"target": {"mode": "paths", "paths": ["\\Actor-Mixer Hierarchy"]}},
        {"scope": "project"},
    )
    assert target["mode"] == "paths"


def test_check_bus_execute_is_thin_wrapper_returning_tool_result():
    tool = CheckBusTool()
    tool._param_scope_combo = _FakeCombo(1)
    captured = {}

    def fake_run(params, context):
        captured["params"] = params
        captured["context"] = context
        return ToolResult(success=True, message="ok", items=[], headers=["Name"])

    tool.run = fake_run
    result = tool.execute(None)
    assert isinstance(result, ToolResult)
    assert result.message == "ok"
    assert captured["params"]["tool_params"]["scope"] == "selection"
    assert captured["context"].interactive is True
    assert captured["context"].headless is True
    assert captured["context"].permission_policy is None


def test_find_bank_gui_params_force_select_in_wwise():
    tool = FindBankTool()
    tool._param_input = _FakeValue("12345")
    tool._param_scope_combo = _FakeCombo(1)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["shortid"] == "12345"
    assert params["tool_params"]["object_scope"] == "soundbank"
    assert params["tool_params"]["select_in_wwise"] is True
    assert params["behavior"]["apply_fix"] is True


def test_find_bank_wwu_panel_never_inherits_online_inputs_or_authoring_permissions(tmp_path, monkeypatch):
    runtime = _runtime_stub()
    tool = FindBankTool()
    page = MagicMock()
    project, bank = tmp_path / "Game.wproj", tmp_path / "UI.bnk"
    project.touch()
    bank.touch()
    options = {"project_file": str(project), "bank_file": str(bank), "platform": "Android"}
    params = {
        "shortid": "12345", "scope": "soundbank", "auto_fix": False, "target": {},
        "tool_params": options, "behavior": {"backend": "wwu", "apply_fix": False},
    }
    runtime.connect_wwise = MagicMock(side_effect=AssertionError("WWU mode connected to Wwise"))
    assert runtime._prepare_wwise_for_run(tool, "find_bank", params) is None
    runtime.connect_wwise.assert_not_called()
    apply_params_to_tool(tool, params, runtime, page)
    assert tool.build_params_from_gui(page)["tool_params"]["select_in_wwise"]
    mapped = runtime._merged_cli_params(tool, page, params)
    assert mapped["tool_params"] == options and "target" not in mapped
    assert mapped["behavior"] == {"backend": "wwu", "apply_fix": False}
    assert tool.validate_params(mapped) == (True, "")
    mapper = MagicMock(return_value={
        "backend": "wwu", "read_only": True, "bank_name": "UI", "bank_id": 42, "platform": "Android",
        "coverage": [{"id": 88, "status": "unresolved", "size": 0, "reason": "no_match", "storage": "unknown"}],
        "issues": [],
    })
    monkeypatch.setattr("watt.tools.bank_media.map_bank_media", mapper)
    runtime.dialog_manager.show_confirm_dialog = MagicMock()
    runtime._execute_worker(tool, page, "find_bank", params)
    mapper.assert_called_once()
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    assert runtime.last_tool_result()["filename_base"] == "BankMedia_Report"
    assert not runtime.last_tool_result()["can_fix"]
    assert "no_match" in runtime.last_tool_result()["items"][0].values()
    assert runtime._prepare_wwise_for_run(tool, "find_bank", {**params, "auto_fix": True})["ok"] is False
    assert runtime._prepare_wwise_for_run(
        tool, "find_bank", {**params, "behavior": {"backend": "wwu", "apply_fix": True}},
    )["ok"] is False


def test_wwu_bank_media_export_includes_rows_beyond_cli_preview_limit():
    from watt.agent.schemas import DEFAULT_ITEM_LIMIT

    runtime = _runtime_stub()
    result = ToolResult(True, "ok", items=list(range(DEFAULT_ITEM_LIMIT + 2)),
                        headers=["Media ID"], row_func=lambda value: [value], plan={"backend": "wwu"})
    runtime._render_tool_result(FindBankTool(), result)
    assert runtime.last_tool_result()["items"][-1]["Media ID"] == DEFAULT_ITEM_LIMIT + 1


def test_export_list_gui_params_map_format_alias():
    tool = ExportListTool()
    tool._param_export_type = _FakeCombo(1)
    tool._param_export_format = _FakeCombo(1)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["export_type"] == "soundbanks"
    assert params["tool_params"]["format"] == "xlsx"
    assert params["target"]["mode"] == "project"


def test_execute_worker_shell_render_calls_run_and_renders():
    runtime = _runtime_stub()
    result = ToolResult(
        success=True,
        message="Found 1 issue",
        items=[{"name": "A", "issue": "x"}],
        headers=["Name", "Issue"],
        row_func=lambda item: [item["name"], item["issue"]],
        can_fix=False,
        filename_base="Volume_Report",
    )
    tool = _ShellRenderMock()
    tool.tool_id = "check_volume"
    tool.supports_cli.return_value = True
    tool.run.return_value = result
    tool.build_params_from_gui.return_value = {
        "target": {"mode": "selection"},
        "tool_params": {"check_selected": True},
        "behavior": {"apply_fix": False},
    }

    runtime._execute_worker(tool, MagicMock(), "check_volume", {"check_selected": True})

    tool.execute.assert_not_called()
    tool.run.assert_called_once()
    args, _kwargs = tool.run.call_args
    cli_params, context = args
    assert cli_params["tool_params"]["check_selected"] is True
    assert context.interactive is True
    policy = context.permission_policy
    assert policy is not None
    assert policy.dry_run is True
    assert policy.can_mutate() is False
    assert policy.can_write_files() is False
    assert runtime.context.permission_policy is None
    assert context.is_cancelled() is False
    runtime._cancel = True
    assert context.is_cancelled() is True
    names = [name for name, _payload in runtime.events]
    assert "tool_result" in names
    assert "tool_done" in names


def test_execute_worker_apply_fix_grants_write_policy():
    runtime = _runtime_stub()
    tool = _ShellRenderMock()
    tool.tool_id = "check_volume"
    tool.supports_cli.return_value = True
    tool.run.return_value = ToolResult(success=True, message="fixed", items=[], headers=[])
    tool.build_params_from_gui.return_value = {
        "target": {"mode": "selection"},
        "tool_params": {},
        "behavior": {"apply_fix": True},
    }

    runtime._execute_worker(tool, MagicMock(), "check_volume", {"auto_fix": True})

    args, _kwargs = tool.run.call_args
    _cli_params, context = args
    policy = context.permission_policy
    assert policy is not None
    assert policy.dry_run is False
    assert policy.can_mutate() is True
    assert policy.can_write_files() is True
    assert runtime.context.permission_policy is None


def test_execute_worker_custom_panel_keeps_execute():
    runtime = _runtime_stub()
    tool = _CustomPanelMock()
    tool.tool_id = "legacy_custom_panel"
    tool.supports_cli.return_value = True
    tool.execute.return_value = None

    runtime._execute_worker(tool, MagicMock(), tool.tool_id, {})

    tool.execute.assert_called_once()
    tool.run.assert_not_called()
    names = [name for name, _payload in runtime.events]
    assert "tool_done" in names
    assert "tool_result" not in names


def test_custom_panel_can_share_run_and_keep_its_own_results_and_consent():
    runtime = _runtime_stub()
    page = MagicMock()
    tool = _SharedPanelMock()
    tool.supports_cli.return_value = True
    params = {"tool_params": {"mode": "compare"}, "behavior": {"apply_fix": False}}
    tool.build_params_from_gui.return_value = params
    tool.run.return_value = ToolResult(success=True, message="Compared", items=[{"field": "Volume"}], can_fix=True)
    runtime._offer_fix_or_export = MagicMock()
    runtime._execute_worker(tool, page, "custom_panel", {"auto_fix": True})

    passed, context = tool.run.call_args.args
    assert passed == params
    assert context.page is page and context.interactive
    assert not context.permission_policy.can_mutate()
    assert runtime.context.permission_policy is None
    tool.execute.assert_not_called()
    runtime._offer_fix_or_export.assert_not_called()
    assert [event for event, _ in runtime.events] == ["tool_done"]


def test_execute_worker_no_cli_keeps_execute():
    runtime = _runtime_stub()
    tool = _ShellRenderMock()
    tool.tool_id = "sound_position_preview"
    tool.supports_cli.return_value = False
    tool.execute.return_value = None

    runtime._execute_worker(tool, MagicMock(), "sound_position_preview", {})

    tool.execute.assert_called_once()
    tool.run.assert_not_called()
    names = [name for name, _payload in runtime.events]
    assert "tool_done" in names
    assert "tool_result" not in names


def test_execute_worker_fix_dialog_reruns_with_apply():
    runtime = _runtime_stub()
    runtime._window = object()
    runtime.dialog_manager.show_fix_or_export_dialog = lambda **_kwargs: "fix"
    runtime.dialog_manager.interactive = True

    scan = ToolResult(
        success=True,
        message="Dry run: 2 group(s) would be created.",
        items=[{"group": "Vo_Attack", "member_count": 4}],
        headers=["Group", "Member Count"],
        row_func=lambda item: [item["group"], str(item["member_count"])],
        can_fix=True,
        filename_base="AutoGroupSFX_Report",
    )
    applied = ToolResult(
        success=True,
        message="Created 2 group(s).",
        items=[{"group": "Vo_Attack", "member_count": 4}],
        headers=["Group", "Member Count"],
        row_func=lambda item: [item["group"], str(item["member_count"])],
        can_fix=False,
        filename_base="AutoGroupSFX_Report",
    )
    tool = _ShellRenderMock()
    tool.tool_id = "auto_group_sfx"
    tool.supports_cli.return_value = True
    tool.run.side_effect = [scan, applied]
    tool.build_params_from_gui.return_value = {
        "target": {"mode": "selection"},
        "tool_params": {"scope": "selected_and_descendants", "auto_move": False},
        "behavior": {"apply_fix": False},
    }

    runtime._execute_worker(tool, MagicMock(), "auto_group_sfx", {})

    assert tool.run.call_count == 2
    first_params, first_ctx = tool.run.call_args_list[0].args
    second_params, second_ctx = tool.run.call_args_list[1].args
    assert first_params["behavior"]["apply_fix"] is False
    assert first_ctx.permission_policy.dry_run is True
    assert second_params["behavior"]["apply_fix"] is True
    assert second_ctx.permission_policy.dry_run is False
    assert second_ctx.permission_policy.can_mutate() is True
    assert runtime.context.permission_policy is None
    assert runtime.auto_fix is False
    names = [name for name, _payload in runtime.events]
    assert names.count("tool_result") == 2
    assert "tool_done" in names


def test_execute_worker_skips_fix_dialog_without_window():
    runtime = _runtime_stub()
    assert runtime._window is None
    result = ToolResult(
        success=True,
        message="Dry run: 1 group(s) would be created.",
        items=[{"group": "Vo_Attack", "member_count": 2}],
        headers=["Group"],
        row_func=lambda item: [item["group"]],
        can_fix=True,
    )
    tool = _ShellRenderMock()
    tool.tool_id = "auto_group_sfx"
    tool.supports_cli.return_value = True
    tool.run.return_value = result
    tool.build_params_from_gui.return_value = {
        "target": {"mode": "selection"},
        "tool_params": {},
        "behavior": {"apply_fix": False},
    }

    runtime._execute_worker(tool, MagicMock(), "auto_group_sfx", {})

    tool.run.assert_called_once()
    assert tool.run.call_args.args[0]["behavior"]["apply_fix"] is False


@pytest.mark.parametrize("answer", ["apply", "cancel", {"choice": "apply", "selected_ids": ["0"]}])
def test_wwu_confirmation_shows_full_plan_and_replays_only_the_confirmed_inputs(answer):
    class WritableTool(_ShellRenderMock):
        _cli_wwu_can_fix = True

    runtime = _runtime_stub()
    runtime._window = object()
    runtime.auto_fix = True
    tool = WritableTool()
    tool.tool_id = "check_streaming"
    tool.build_params_from_gui.return_value = {"target": {"mode": "selection"}, "behavior": {"apply_fix": True}}
    ids = [str(i) for i in range(13)]
    request = {
        "target": {"mode": "ids", "ids": ids}, "tool_params": {"project_file": "Demo.wproj", "threshold": 7},
        "behavior": {"backend": "wwu"}, "auto_fix": False,
    }
    plan_id = "b" * 64
    plan = {
        "plan_id": plan_id,
        "backend": "wwu",
        "project_file": "Demo.wproj",
        "changes": [
            {"guid": i, "property": "IsZeroLatency", "scope": "global", "old_value": False, "target_value": True}
            for i in ids[:-1]
        ],
        "coverage": [{"guid": i, "name": "Sound" + i, "status": "needs_fix"} for i in ids[:-1]]
        + [{"guid": ids[-1], "name": "Last", "status": "skipped", "reason": "plugin_source"}],
    }
    plan["changes"][0].update(property="Volume", old_value=-3.5, target_value=0)
    plan["changes"][1].update(
        property="Inclusion", scope="platform", platform="Windows", old_value=True, target_value=False
    )
    plan["coverage"][1].update(container_name="Footsteps", container_guid="{container-guid}")
    preview = ToolResult(True, "preview", items=plan["changes"], headers=["guid"],
                         row_func=lambda row: [row["guid"]], can_fix=True, plan=plan)
    tool.run.side_effect = [preview, ToolResult(True, "applied")]

    def respond(**dialog):
        assert dialog["max_display"] == len(dialog["items"]) == len(ids)
        assert plan_id in dialog["content"] and "Demo.wproj" in dialog["content"]
        assert "plugin_source" in dialog["items"][-1] and "True" in dialog["items"][-2]
        assert "-3.5 → 0" in dialog["items"][0]
        assert "Footsteps {container-guid}" in dialog["items"][1]
        assert "platform Windows" in dialog["items"][1] and "True → False" in dialog["items"][1]
        assert not dialog.get("selectable")
        tool.build_params_from_gui.return_value["target"] = {"mode": "ids", "ids": ["other"]}
        return answer

    runtime.dialog_manager.show_confirm_dialog = MagicMock(side_effect=respond)
    runtime._execute_worker(tool, MagicMock(), "check_streaming", request)
    runtime.dialog_manager.show_confirm_dialog.assert_called_once()
    first, context = tool.run.call_args_list[0].args
    assert first["behavior"] == {"backend": "wwu", "apply_fix": False} and context.permission_policy.dry_run
    if answer == "apply":
        assert tool.run.call_count == 2
        approved, context = tool.run.call_args_list[1].args
        assert approved["behavior"] == {"backend": "wwu", "apply_fix": True, "plan_id": plan_id}
        assert approved["target"] == request["target"] and approved["tool_params"] == request["tool_params"]
        assert context.permission_policy.can_mutate() and context.permission_policy.can_write_files()
    else:
        assert tool.run.call_count == 1
        assert not runtime._last_tool_result["can_fix"]


def test_wwu_shell_maps_specific_options_for_each_tool():
    runtime = _runtime_stub()
    runtime.auto_fix = True
    for cls, fields, offline_options, wanted in (
        (CheckVolumeTool, {"check_selected": False, "check_children": True},
         {"check_selected": True, "check_children": False}, {"check_selected": True, "check_children": False}),
        (CheckPositioningTool, {"content": "_Loop", "match": "suffix", "pos": "2d", "check_override": False},
         {"expected": "3D"}, {"match": "_Loop", "match_mode": "suffix", "expected": "3D", "check_override": False}),
        (CheckMonoTool, {"target_channels": "stereo", "convert_mode": "left"}, {"include_descendants": False},
         {"target_channels": 2, "include_descendants": False}),
        (PlatformUnrandomizeTool, {"platforms": [], "project_file": "Old.wproj"},
         {"platforms": ["Windows", "Android High"]}, {"platforms": ["Windows", "Android High"]}),
    ):
        tool = cls()
        params = {**fields, "behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": ["A"]},
                  "tool_params": {"project_file": "Copy.wproj", **offline_options}}
        apply_params_to_tool(tool, params, runtime, None)
        mapped = runtime._merged_cli_params(tool, None, params)
        assert mapped["behavior"] == {"apply_fix": False, "backend": "wwu"}
        assert mapped["target"] == params["target"]
        assert mapped["tool_params"]["project_file"] == "Copy.wproj"
        assert {k: mapped["tool_params"][k] for k in wanted} == wanted
        assert "pos" not in mapped["tool_params"] and "content" not in mapped["tool_params"]
        if cls is PlatformUnrandomizeTool:
            assert "mode" not in mapped["tool_params"]


def test_read_only_wwu_result_never_offers_shell_apply():
    runtime = _runtime_stub()
    runtime._window = object()
    result = ToolResult(True, "detected", headers=["file"], items=[{"file": "a.wav"}], can_fix=True,
                        plan={"backend": "wwu", "plan_id": "bad", "changes": [{"file": "a.wav"}]})
    runtime.dialog_manager.show_confirm_dialog = MagicMock()
    assert runtime._review_wwu_plan(CheckMonoTool(), result, {}, None) is result
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    assert not runtime._last_tool_result["can_fix"]


@pytest.mark.parametrize("backend", ["waapi", "wwu"])
def test_event_preview_in_gui_overrides_global_auto_fix(backend):
    runtime = _runtime_stub()
    tool = CheckStreamingTool()
    params = {"behavior": {"backend": backend}, "auto_fix": True, "event_actions": "play",
              "target": {"mode": "ids", "ids": ["EventFolder"]}}
    if backend == "wwu":
        params["tool_params"] = {"project_file": "Copy.wproj"}
    apply_params_to_tool(tool, params, runtime, None)
    mapped = runtime._merged_cli_params(tool, None, params)
    assert mapped["behavior"] == {"backend": backend, "apply_fix": False}
    assert mapped["tool_params"]["event_actions"] == "play"
    assert mapped["target"] == params["target"]


def test_saved_cleanup_always_previews_explicit_containers_with_selected_options():
    from watt.tools.clean_redundant.tool import CleanRedundantTool

    runtime = _runtime_stub()
    tool = CleanRedundantTool()
    params = {"behavior": {"backend": "wwu"}, "auto_fix": True,
              "rename_audio": True, "apply_properties": True,
              "target": {"mode": "ids", "ids": ["Container"]},
              "tool_params": {"project_file": "Copy.wproj"}}
    apply_params_to_tool(tool, params, runtime, None)
    assert runtime._gui_uses_run_path(tool)
    mapped = runtime._merged_cli_params(tool, None, params)
    assert mapped["behavior"] == {"apply_fix": False, "backend": "wwu"}
    assert mapped["target"] == params["target"]
    assert mapped["tool_params"] == {"project_file": "Copy.wproj", "rename_audio": True, "apply_properties": True}


def test_gui_wwu_unreferenced_scan_needs_only_a_project():
    runtime = _runtime_stub()
    tool = ScanUnreferencedTool()
    params = {"behavior": {"backend": "wwu"}, "auto_fix": True, "target": {"mode": "project"},
              "tool_params": {"project_file": "Copy.wproj"}}
    apply_params_to_tool(tool, params, runtime, None)
    mapped = runtime._merged_cli_params(tool, None, params)
    assert mapped["behavior"] == {"backend": "wwu", "apply_fix": False}
    assert mapped["tool_params"] == params["tool_params"]
    assert mapped["target"] == params["target"]


def test_panel_close_failure_cannot_leave_permissions_or_running_state(monkeypatch):
    from watt.tools.panel_actions import PanelPolicy

    runtime = _runtime_stub()
    tool = _SharedPanelMock()
    runtime._current_tool = tool
    runtime._running = True
    tool.supports_cli.return_value = True
    tool.build_params_from_gui.return_value = {"tool_params": {"mode": "compare"}, "behavior": {}}
    tool.run.return_value = ToolResult(True, "Compared")
    close = PanelPolicy.close

    def fail_after_close(policy):
        close(policy)
        raise RuntimeError("panel cleanup failed")

    monkeypatch.setattr(PanelPolicy, "close", fail_after_close)
    runtime._execute_worker(tool, MagicMock(), "property_copy", {"mode": "compare"})
    assert runtime.context.permission_policy is None
    assert tool._headless_cancel_checker is None
    assert not runtime.is_running() and runtime._current_tool is None
    done, = [payload for name, payload in runtime.events if name == "tool_done"]
    assert not done["ok"] and "panel cleanup failed" in done["error"]


def test_failed_tool_notifies_failure_and_releases_worker_when_logging_fails():
    runtime = _runtime_stub()
    tool = _CustomPanelMock()
    runtime._current_tool = tool
    runtime._running = True
    tool.supports_cli.return_value = False
    tool.execute.return_value = ToolResult(False, "write unverified")
    runtime._notify_finished = MagicMock()
    runtime.push_progress = MagicMock(side_effect=RuntimeError("window closed"))
    runtime._execute_worker(tool, MagicMock(), "plugin", {})
    assert not runtime.is_running() and runtime._current_tool is None
    runtime._notify_finished.assert_called_once_with("plugin", "write unverified")
    done, = [payload for name, payload in runtime.events if name == "tool_done"]
    assert not done["ok"]
