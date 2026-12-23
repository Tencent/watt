# -*- coding: utf-8 -*-
"""CLI contract tests for smart_review_suite. No Wwise connection."""
import wave
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.smart_review_suite.tool import ReviewIssue, SmartReviewSuiteTool
from watt.tools.utils import ToolResult
from watt.webui.page_adapter import apply_params_to_tool


SOUND = {
    "id": "obj-1",
    "name": "Boom",
    "type": "Sound",
    "path": "\\Actor-Mixer Hierarchy\\Boom",
}

SCHEMA_FIELDS = {
    "project_file",
    "check_volume",
    "check_bus",
    "bus_direct_only",
    "check_streaming",
    "check_concurrency",
    "include_selected",
    "include_children",
    "streaming_threshold",
    "check_zerolatency",
}


def _tool():
    tool = SmartReviewSuiteTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    return tool


def _context(policy=None):
    return SimpleNamespace(permission_policy=policy if policy is not None else MagicMock())


def _ok_result(items=None, can_fix=False, message="ok"):
    return ToolResult(
        success=True,
        message=message,
        items=list(items or []),
        headers=[],
        can_fix=can_fix,
    )


def _params(*, apply_fix=False, tool_params=None, target=None):
    return {
        "target": target or {"mode": "selection"},
        "behavior": {"apply_fix": apply_fix},
        "tool_params": tool_params if tool_params is not None else {},
    }


def _ready_tool(objects=None):
    tool = _tool()
    objects = list(objects if objects is not None else [SOUND])
    tool._resolve_target_objects = lambda target: list(objects)
    tool._collect_review_objects = MagicMock(return_value=list(objects))
    tool.begin_undo_group = MagicMock(return_value=None)
    tool._execute_fix = MagicMock(wraps=tool._execute_fix)
    writes = []

    def fake_call(procedure, args=None, **kwargs):
        writes.append(procedure)
        return {}

    tool.call_waapi = fake_call
    return tool, writes, objects


@pytest.mark.parametrize("paths_available", [True, False])
def test_project_children_only_preserves_scope_without_reexpanding_each_descendant(paths_available):
    tool = _tool()
    root = r"\Actor-Mixer Hierarchy\Scoped"
    folder = {"id": "parent", "type": "Folder", "path": root + r"\Branch"}
    nested = {**SOUND, "path": folder["path"] + r"\Boom"}
    direct = {**SOUND, "id": "direct", "path": root + r"\Direct"}
    if not paths_available:
        nested.pop("path")
    tool.safe_call_waapi = MagicMock(side_effect=[
        {"return": [folder, nested, direct]}, {"return": [folder, direct]},
    ])
    params = _params(target={"mode": "project", "root": root}, tool_params={
        "include_selected": False, "include_children": True, "check_bus": False,
        "check_streaming": False, "check_concurrency": False,
    })
    with patch.object(CheckVolumeTool, "_run_core", return_value=_ok_result()) as volume:
        result = tool.run(params, _context())
    assert result.success
    assert volume.call_args.args[0] == [nested]
    assert tool.safe_call_waapi.call_count == (1 if paths_available else 2)
    assert tool.safe_call_waapi.call_args.args[1]["from"] == {"path": [root]}


def test_supports_cli():
    tool = SmartReviewSuiteTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["contract_version"] == "1.0"
    assert caps["migration_status"] == "ready"
    assert caps["can_fix"] is True
    assert caps["mutates_project"] is True
    assert caps["read_only"] is False
    assert caps["can_export"] is True
    assert caps["supports_targets"] == ["selection", "project", "ids", "paths", "waql"]


def test_schema_tool_params_keys():
    schema = SmartReviewSuiteTool().get_param_schema()
    props = schema["properties"]["tool_params"]["properties"]
    assert set(props) == SCHEMA_FIELDS
    for name in SCHEMA_FIELDS:
        assert name not in schema["properties"]
    assert props["check_volume"]["default"] is True
    assert props["check_bus"]["default"] is True
    assert props["bus_direct_only"]["default"] is False
    assert props["check_streaming"]["default"] is True
    assert props["check_concurrency"]["default"] is True
    assert props["include_selected"]["default"] is True
    assert props["include_children"]["default"] is True
    assert props["streaming_threshold"]["default"] == 5
    assert props["check_zerolatency"]["default"] is True
    assert "target" in schema["properties"]
    assert "behavior" in schema["properties"]


def test_validate_params():
    tool = SmartReviewSuiteTool()
    ok, _msg = tool.validate_params({"tool_params": {}})
    assert ok is True
    ok, _msg = tool.validate_params({
        "tool_params": {
            "check_volume": True,
            "check_bus": False,
            "include_selected": True,
            "include_children": False,
            "streaming_threshold": 8,
            "check_zerolatency": False,
        }
    })
    assert ok is True
    ok, msg = tool.validate_params({
        "tool_params": {
            "check_volume": False,
            "check_bus": False,
            "check_streaming": False,
            "check_concurrency": False,
        }
    })
    assert ok is False
    assert "check_volume" in msg
    ok, msg = tool.validate_params({
        "tool_params": {"include_selected": False, "include_children": False},
    })
    assert ok is False
    assert "include_selected" in msg or "include_children" in msg
    ok, msg = tool.validate_params({"tool_params": {"check_volume": "yes"}})
    assert ok is False
    assert "check_volume" in msg
    ok, msg = tool.validate_params({"tool_params": {"bus_direct_only": "false"}})
    assert not ok and "bus_direct_only" in msg
    ok, msg = tool.validate_params({"tool_params": {"streaming_threshold": "5"}})
    assert ok is False
    assert "streaming_threshold" in msg
    ok, msg = tool.validate_params({"tool_params": {"streaming_threshold": True}})
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": {"streaming_threshold": -1}})
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": {"check_zerolatency": 1}})
    assert ok is False
    assert "check_zerolatency" in msg
    ok, msg = tool.validate_params("not-an-object")
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": []})
    assert ok is False


def test_suite_builds_real_streaming_issues_for_resolved_sounds(tmp_path):
    suite, writes, _ = _ready_tool()
    wav_file = tmp_path / "sound.wav"
    with wave.open(str(wav_file), "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(5 * 8000))

    def read(uri, args):
        assert uri == "ak.wwise.core.object.get" and args["from"] == {"id": [SOUND["id"]]}
        if args.get("transform") == [{"select": ["children"]}]:
            return {"return": [{"type": "AudioFileSource", "originalFilePath": str(wav_file)}]}
        return {"return": [{**SOUND, "@IsStreamingEnabled": True, "@IsZeroLatency": False}]}

    suite.safe_call_waapi = read
    result = suite.run(_params(tool_params={"check_volume": False, "check_bus": False, "check_streaming": True,
                                            "check_concurrency": False, "streaming_threshold": 5}), _context())
    assert result.success and result.can_fix and not writes
    assert [(item.obj["id"], item.fix_property, item.fix_value) for item in result.items] == [
        (SOUND["id"], "IsZeroLatency", True)
    ]


def test_apply_fix_false_reuses_cores_and_does_not_write():
    tool, writes, objects = _ready_tool()
    tool.execute = MagicMock(side_effect=AssertionError("execute() must not be used by CLI run()"))

    volume_items = [{"obj": SOUND, "volume": -6}]
    streaming_items = [{
        "obj": SOUND,
        "path": SOUND["path"],
        "duration": 10.0,
        "is_streaming": False,
        "issue_type": "Streaming",
    }]
    context = _context()

    with (
        patch.object(CheckVolumeTool, "_run_core", return_value=_ok_result(volume_items, can_fix=True)) as vol,
        patch.object(CheckBusTool, "_run_core", return_value=_ok_result()) as bus,
        patch.object(
            CheckStreamingTool, "_run_core", return_value=_ok_result(streaming_items, can_fix=True)
        ) as stream,
        patch.object(CheckConcurrencyTool, "_run_core", return_value=_ok_result()) as concurrency,
    ):
        result = tool.run(
            _params(
                apply_fix=False,
                tool_params={
                    "include_selected": True,
                    "include_children": False,
                    "streaming_threshold": 8,
                    "check_zerolatency": False,
                },
            ),
            context,
        )

    vol.assert_called_once()
    assert vol.call_args.args[0] == objects
    assert vol.call_args.kwargs["apply_fix"] is False
    assert vol.call_args.kwargs["page"] is None
    bus.assert_called_once()
    assert bus.call_args.kwargs.get("apply_fix", False) is False
    stream.assert_called_once()
    assert stream.call_args.args[0] == objects
    assert stream.call_args.kwargs["apply_fix"] is False
    assert stream.call_args.kwargs["threshold"] == 8
    assert stream.call_args.kwargs["check_zerolatency"] is False
    concurrency.assert_called_once()
    tool._collect_review_objects.assert_called_once_with(objects, True, False, None)
    tool._execute_fix.assert_not_called()
    tool.begin_undo_group.assert_not_called()
    assert writes == []
    context.permission_policy.require_write.assert_not_called()
    assert result.success is True
    assert result.can_fix is True
    assert result.filename_base == "Smart_Review_Report"
    assert len(result.items) == 2
    assert all(isinstance(item, ReviewIssue) for item in result.items)
    assert result.items[0].rule == "smart_review_suite_rule_volume"
    assert result.items[0].fixable is True
    assert result.items[1].rule == "smart_review_suite_rule_streaming"
    row = result.row_func(result.items[0])
    assert row[3] == "Boom"
    assert row[0] == "smart_review_suite_rule_volume"


def test_disabled_rules_skip_cores():
    tool, _writes, objects = _ready_tool()
    context = _context()

    with patch.object(CheckVolumeTool, "_run_core", return_value=_ok_result()) as vol, \
            patch.object(CheckBusTool, "_run_core", return_value=_ok_result()) as bus, \
            patch.object(CheckStreamingTool, "_run_core", return_value=_ok_result()) as stream, \
            patch.object(CheckConcurrencyTool, "_run_core", return_value=_ok_result()) as concurrency:
        result = tool.run(
            _params(tool_params={
                "check_volume": True,
                "check_bus": False,
                "check_streaming": False,
                "check_concurrency": False,
            }),
            context,
        )

    vol.assert_called_once()
    assert vol.call_args.args[0] == objects
    bus.assert_not_called()
    stream.assert_not_called()
    concurrency.assert_not_called()
    assert result.success is True
    assert result.items == []
    assert result.can_fix is False


def test_empty_target_does_not_call_cores():
    tool, writes, _objects = _ready_tool()
    tool._resolve_target_objects = lambda target: []
    context = _context()

    with patch.object(CheckVolumeTool, "_run_core") as vol, \
            patch.object(CheckBusTool, "_run_core") as bus, \
            patch.object(CheckStreamingTool, "_run_core") as stream, \
            patch.object(CheckConcurrencyTool, "_run_core") as concurrency:
        result = tool.run(_params(apply_fix=False), context)

    vol.assert_not_called()
    bus.assert_not_called()
    stream.assert_not_called()
    concurrency.assert_not_called()
    tool._collect_review_objects.assert_not_called()
    assert writes == []
    assert result.success is True
    assert result.items == []
    assert result.message == "No target objects found."


def test_apply_fix_true_without_write_permission_does_not_run_cores():
    tool, writes, _objects = _ready_tool()
    context = _context(PermissionPolicy(allow_write=False, yes=False, dry_run=True))

    with patch.object(CheckVolumeTool, "_run_core") as vol, \
            patch.object(CheckBusTool, "_run_core") as bus, \
            patch.object(CheckStreamingTool, "_run_core") as stream, \
            patch.object(CheckConcurrencyTool, "_run_core") as concurrency, \
            pytest.raises(AgentError) as exc_info:
        tool.run(_params(apply_fix=True), context)

    assert exc_info.value.code == "PERMISSION_DENIED"
    vol.assert_not_called()
    bus.assert_not_called()
    stream.assert_not_called()
    concurrency.assert_not_called()
    tool._collect_review_objects.assert_not_called()
    tool._execute_fix.assert_not_called()
    assert writes == []


def test_apply_fix_true_scans_before_writing_the_reported_issues():
    tool, writes, objects = _ready_tool()
    context = _context()
    volume_items = [{"obj": SOUND, "volume": -3}]
    tool.safe_call_waapi = MagicMock(return_value={"return": [{**SOUND, "@Volume": 0}]})

    with patch.object(CheckVolumeTool, "_run_core", return_value=_ok_result(volume_items)) as vol, \
            patch.object(CheckBusTool, "_run_core", return_value=_ok_result()) as bus, \
            patch.object(CheckStreamingTool, "_run_core", return_value=_ok_result()) as stream, \
            patch.object(CheckConcurrencyTool, "_run_core", return_value=_ok_result()) as concurrency:
        result = tool.run(_params(apply_fix=True), context)

    context.permission_policy.require_write.assert_called_once()
    vol.assert_called_once()
    assert vol.call_args.args[0] == objects
    assert vol.call_args.kwargs["apply_fix"] is False
    stream.assert_called_once()
    assert stream.call_args.kwargs["apply_fix"] is False
    bus.assert_called_once()
    concurrency.assert_called_once()
    tool._execute_fix.assert_called_once()
    assert writes == ["ak.wwise.core.object.setProperty"]
    assert result.success is True
    assert result.can_fix is False
    assert result.items[0].fixable is True
    assert "Applied suite fixes" in result.message
    assert result.plan["verification"]["verified"] == 1
    assert result.items[0].actual_value == 0 and result.items[0].status == "verified"


def test_gui_adapter_reads_panel_controls_and_keeps_confirmation():
    tool = _tool()
    controls = {
        "check_volume": False, "check_bus": True, "check_streaming": True, "bus_direct_only": True,
        "check_concurrency": False, "include_selected": False, "include_children": True,
        "streaming_threshold": 9, "check_zerolatency": False,
    }
    apply_params_to_tool(tool, {**controls, "auto_fix": True})
    tool.run = MagicMock(return_value=_ok_result())
    page = object()
    assert tool.execute(page) is tool.run.return_value
    params, context = tool.run.call_args.args
    assert params["tool_params"] == controls
    assert params["target"] == {"mode": "selection"}
    assert params["behavior"] == {"apply_fix": False}
    assert context.page is page and context.interactive is True


@pytest.mark.parametrize("choice", ["fix", "export", "cancel"])
def test_interactive_review_only_acts_on_selected_issue_rows(choice, tmp_path):
    tool, _, _ = _ready_tool()
    context = SimpleNamespace(
        interactive=True, page=object(), permission_policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False)
    )
    volume = _ok_result([{"obj": SOUND, "volume": -3}])
    stream = _ok_result([{"obj": SOUND, "duration": 8, "issue_type": "ZeroLatency"}])
    bus = _ok_result([{"obj": SOUND, "override": True, "bus_name": "Master Audio Bus"}])
    tool.call_waapi = MagicMock(return_value={})
    def read(uri, args):
        if uri.endswith("getSelectedObjects"):
            return {"objects": [SOUND]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "P", "filePath": str(tmp_path / "A.wproj")}]}
        return {"return": [{**SOUND, "@IsZeroLatency": True}]}

    tool.safe_call_waapi = read
    tool.show_confirm_dialog = MagicMock()
    tool.show_csv_export_dialog = MagicMock()

    def choose(**dialog):
        tool.call_waapi.assert_not_called()
        assert dialog["selectable"] is True
        assert [dialog["item_disabled"](issue) for issue in dialog["items"]] == [False, True, False]
        picked = [dialog["item_id"](dialog["items"][2])]
        if choice == "fix":
            dialog["on_fix"](picked)
        elif choice == "export":
            dialog["on_export"](picked)

    tool.show_fix_or_export_dialog = choose
    with patch.object(CheckVolumeTool, "_run_core", return_value=volume), \
            patch.object(CheckBusTool, "_run_core", return_value=bus), \
            patch.object(CheckStreamingTool, "_run_core", return_value=stream):
        result = tool.run(_params(apply_fix=True, tool_params={"check_concurrency": False}), context)
    assert result.success is True
    if choice == "fix":
        tool.call_waapi.assert_called_once_with("ak.wwise.core.object.setProperty", {
            "object": SOUND["id"], "property": "IsZeroLatency", "value": True,
        })
        tool.show_confirm_dialog.assert_called_once()
        assert result.can_fix is False
        assert [item.status for item in result.items] == ["not_selected", "report_only", "verified"]
        assert len(result.plan["changes"]) == len(result.plan["verification"]["details"]) == 1
    else:
        tool.call_waapi.assert_not_called()
        if choice == "export":
            export = tool.show_csv_export_dialog.call_args.kwargs
            assert [item.fix_property for item in export["items"]] == ["IsZeroLatency"]
            assert export["headers"] == result.headers
        else:
            tool.show_csv_export_dialog.assert_not_called()


@pytest.mark.parametrize("interactive", [True, False])
@pytest.mark.parametrize("direct_only", [None, False, True])
def test_suite_explicit_bus_scope_and_readonly_dialogs(interactive, direct_only):
    tool, writes, _ = _ready_tool()
    tool.safe_call_waapi = MagicMock(return_value={"return": [{
        **SOUND, "parent": {"id": "parent"}, "@OverrideOutput": False,
        "@OutputBus": "SFX", "@@OutputBus": "Master Audio Bus",
    }]})
    tool.show_confirm_dialog = MagicMock()
    result = tool.run(_params(tool_params={
        "check_volume": False, "check_concurrency": False, "check_streaming": False,
        **({} if direct_only is None else {"bus_direct_only": direct_only}),
    }), SimpleNamespace(interactive=interactive))
    assert result.success and not writes
    assert len(result.items) == (0 if direct_only else 1)
    assert tool.show_confirm_dialog.called == interactive


def test_cli_failed_apply_preserves_review_rows_and_reports_failure():
    tool, _, _ = _ready_tool()
    tool.call_waapi = MagicMock(side_effect=RuntimeError("Property rejected"))
    with patch.object(CheckVolumeTool, "_run_core", return_value=_ok_result([{"obj": SOUND, "volume": -3}])):
        result = tool.run(_params(apply_fix=True, tool_params={
            "check_bus": False, "check_streaming": False, "check_concurrency": False,
        }), _context())
    assert result.success is False
    assert [issue.obj["id"] for issue in result.items] == [SOUND["id"]]


def test_interactive_manual_only_review_can_export_without_offering_a_fix():
    tool, writes, _ = _ready_tool()
    tool.safe_call_waapi = MagicMock(return_value={"return": [{
        **SOUND, "@OverrideOutput": True, "@OutputBus": "Master Audio Bus",
    }]})
    tool.show_csv_export_dialog = MagicMock()
    def export(**dialog):
        assert [button["key"] for button in dialog["buttons"]] == ["export", "cancel"]
        dialog["on_result"]("export")

    tool.show_confirm_dialog = export
    result = tool.run(_params(tool_params={
        "check_volume": False, "check_streaming": False, "check_concurrency": False,
    }), SimpleNamespace(interactive=True))
    assert result.success and not result.can_fix
    assert writes == []
    assert tool.show_csv_export_dialog.call_args.kwargs["items"] == result.items


@pytest.mark.parametrize("target", [None, {"mode": "ids", "ids": [SOUND["id"]]},
                                    {"mode": "project", "root": r"\Actor-Mixer Hierarchy"}])
def test_web_worker_applies_only_after_suite_dialog_confirmation(monkeypatch, tmp_path, target):
    from watt.webui.runtime import WebRuntime

    runtime = WebRuntime()
    runtime.auto_fix = True
    runtime._window = object()
    tool = _tool()
    tool.set_context(runtime.context)
    controls = {"check_bus": False, "check_streaming": False, "check_concurrency": False, "include_children": False}
    apply_params_to_tool(tool, controls)

    def read(uri, args):
        if uri.endswith("getSelectedObjects"):
            assert target is None
            return {"objects": [SOUND]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "P", "filePath": str(tmp_path / "A.wproj")}]}
        if "type" in args["options"]["return"]:
            if target["mode"] == "project":
                assert args["from"] == {"path": [target["root"]]}
                assert args["transform"] == [{"select": ["descendants"]}]
            else:
                assert args["from"] == {"id": target["ids"]}
            return {"return": [SOUND]}
        return {"return": [{**SOUND, "@Volume": 0 if tool.call_waapi.called else -3}]}

    tool.safe_call_waapi = read
    tool.call_waapi = MagicMock(return_value={})
    tool.begin_undo_group = MagicMock(return_value=None)
    tool.execute = MagicMock(side_effect=AssertionError("Web worker must use run"))
    events = MagicMock()
    monkeypatch.setattr(runtime, "push_event", events)
    monkeypatch.setattr(runtime, "_notify_finished", MagicMock())
    monkeypatch.setattr(runtime.dialog_manager, "show_confirm_dialog", MagicMock(return_value="ok"))

    def confirm(**kwargs):
        tool.call_waapi.assert_not_called()
        return {"choice": "fix", "selected_ids": [kwargs["item_id"](kwargs["items"][0])]}

    monkeypatch.setattr(runtime.dialog_manager, "show_fix_or_export_dialog", confirm)
    request = {"auto_fix": True, **controls}
    if target:
        request["target"] = target
    runtime._execute_worker(tool, object(), tool.tool_id, request)
    tool.execute.assert_not_called()
    tool.call_waapi.assert_called_once_with("ak.wwise.core.object.setProperty", {
        "object": SOUND["id"], "property": "Volume", "value": 0,
    })
    assert events.call_args_list[-1].args == ("tool_done", {"tool_id": tool.tool_id, "ok": True, "error": ""})


def test_suite_verifies_each_selected_property_in_one_guid_batch(tmp_path):
    from watt.agent.schemas import serialize_tool_result

    objects = [{**SOUND, "id": f"obj-{i}"} for i in range(205)]
    tool, writes, _ = _ready_tool(objects)
    tool._get_property_name = lambda key: "IsZeroLantency" if key == "IsZeroLatency" else key
    volume = _ok_result([{"obj": obj, "volume": -3} for obj in objects])
    stream = _ok_result([{"obj": objects[0], "issue_type": kind} for kind in ("Streaming", "ZeroLatency")])
    reads = []

    def read(proc, args):
        assert proc.endswith("object.get")
        ids = args["from"]["id"]
        reads.append(ids)
        if objects[0]["id"] in ids:
            assert args["options"]["return"] == ["id", "@Volume", "@IsStreamingEnabled", "@IsZeroLantency"]
        return {"return": [
            {"id": guid.upper(), "@Volume": -2 if guid == "obj-1" else 0,
             "@IsStreamingEnabled": True, "@isZeroLantency": True}
            for guid in reversed(ids)
        ]}

    tool.safe_call_waapi = read
    with patch.object(CheckVolumeTool, "_run_core", return_value=volume), \
            patch.object(CheckStreamingTool, "_run_core", return_value=stream):
        result = tool.run(_params(apply_fix=True, tool_params={
            "check_bus": False, "check_concurrency": False,
        }), _context())
    assert not result.success and len(writes) == 207
    assert [len(ids) for ids in reads] == [200, 5]
    assert result.items[1].status == "failed" and result.items[1].actual_value == -2
    assert result.items[1].reason == "Volume readback_mismatch"
    assert result.items[-1].fix_property == "IsZeroLantency" and result.items[-1].status == "verified"
    evidence = result.plan["verification"]
    assert evidence["verified"] == evidence["changes_verified"] == 206
    assert evidence["failed"] == 1 and evidence["unverified"] == evidence["cancelled"] == 0
    assert [row["guid"] for row in evidence["details"]] == [issue.obj["id"] for issue in result.items]
    serialized = serialize_tool_result(result, item_limit=2)["plan"]["verification"]
    assert serialized["total_details"] == 207 and serialized["verified"] == 206


@pytest.mark.parametrize("reply, status", [
    (None, "unverified"), ({"return": []}, "unverified"),
    ({"return": [{"id": "other", "@Volume": 0}]}, "unverified"),
    ({"return": [{**SOUND, "@Volume": 0}] * 2}, "unverified"),
    ({"return": [{**SOUND, "@@Volume": 0}]}, "unverified"),
    ({"return": [{**SOUND, "@Volume": -3}]}, "failed"),
])
def test_suite_cannot_count_ambiguous_or_ineffective_write_as_success(reply, status):
    tool, writes, _ = _ready_tool()
    tool.safe_call_waapi = MagicMock(return_value=reply)
    issues = tool._issues_from_volume(_ok_result([{"obj": SOUND, "volume": -3}]))
    result = tool._execute_fix(issues, None)
    assert not result.success and len(writes) == 1 and result.items[0].status == status
    assert result.plan["verification"][status] == 1 and result.plan["verification"]["verified"] == 0
    assert result.row_func(result.items[0])[-3] == status


def test_suite_cancellation_keeps_unread_and_unattempted_changes_distinct():
    tool, _, _ = _ready_tool()
    tool.call_waapi = MagicMock(side_effect=lambda *_: tool.cancel() or {})
    tool.safe_call_waapi = MagicMock()
    undo = MagicMock()
    tool.begin_undo_group.return_value = undo
    issues = tool._issues_from_streaming(_ok_result([
        {"obj": SOUND, "issue_type": key} for key in ("Streaming", "ZeroLatency")]))
    result = tool._execute_fix(issues, None)
    assert not result.success and [item.status for item in result.items] == ["unverified", "cancelled"]
    assert result.plan["verification"]["unverified"] == result.plan["verification"]["cancelled"] == 1
    tool.call_waapi.assert_called_once()
    tool.safe_call_waapi.assert_not_called()
    undo.end_group.assert_called_once()


def test_suite_undo_failure_does_not_discard_verified_evidence():
    tool, _, _ = _ready_tool()
    undo = MagicMock()
    undo.end_group.side_effect = RuntimeError("undo failed")
    tool.begin_undo_group.return_value = undo
    tool.safe_call_waapi = MagicMock(return_value={"return": [{**SOUND, "@Volume": 0}]})
    issues = tool._issues_from_volume(_ok_result([{"obj": SOUND, "volume": -3}]))
    result = tool._execute_fix(issues, None)
    assert not result.success
    assert result.plan["verification"]["undo_error"] == "undo failed"
    assert result.plan["verification"]["verified"] == 1
    assert result.plan["undo"]["status"] == "close_unconfirmed"
    assert result.plan["undo"]["error"] == "undo failed"


def test_suite_rejects_partial_id_scope_before_any_rule_or_write():
    tool, writes, _ = _ready_tool()
    result = tool.run(_params(apply_fix=True, target={"mode": "ids", "ids": [SOUND["id"], "other"]}), _context())
    assert not result.success and not writes
    tool._collect_review_objects.assert_not_called()
    tool.begin_undo_group.assert_not_called()
