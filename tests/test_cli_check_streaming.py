# -*- coding: utf-8 -*-
"""CLI contract tests for check_streaming. No Wwise connection."""
import json
import wave
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.check_streaming import tool as streaming_mod
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.utils import ToolResult


SOUND = {"id": "obj-1", "name": "Music", "type": "Sound", "path": "\\Actor-Mixer Hierarchy\\Music"}


def _tool():
    return CheckStreamingTool()


def _context():
    return SimpleNamespace(permission_policy=MagicMock())


def test_supports_cli():
    tool = _tool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["can_fix"] is True
    assert caps["mutates_project"] is True
    assert caps["read_only"] is False
    assert caps["supports_targets"] == ["selection", "project", "ids", "paths", "waql"]


def test_schema_tool_params_keys():
    schema = _tool().get_param_schema()
    keys = set(schema["properties"]["tool_params"]["properties"])
    assert keys == {"threshold", "check_zerolatency", "output_all", "project_file", "event_actions"}
    props = schema["properties"]["tool_params"]["properties"]
    assert props["threshold"]["default"] == 5
    assert props["check_zerolatency"]["default"] is True
    assert props["output_all"]["default"] is False
    assert props["event_actions"]["default"] == "off"


@pytest.mark.parametrize("mode,action_count", [("all", 3), ("play", 2)])
def test_event_folder_follows_shared_targets_once_and_retains_dangling_actions(mode, action_count):
    tool = _tool()
    folder = {"id": "folder", "type": "Folder", "name": "Folder"}
    event = {"id": "event", "type": "Event", "name": "PlayMusic"}
    tool._resolve_target_objects = lambda target: [folder]
    tool._get_sound_duration = MagicMock(return_value=10.0)
    actions = [{"id": f"action-{i}", "type": "Action", "@ActionType": kind,
                "@Target": {"id": target}, "parent": {"id": event["id"]}}
               for i, (kind, target) in enumerate([(1, SOUND["id"]), (2, SOUND["id"]), (1, "missing")])]

    def query(uri, args):
        assert uri == "ak.wwise.core.object.get"
        ids = args["from"]["id"]
        if ids == ["folder"]:
            return {"return": [event]}
        if ids == ["event"]:
            return {"return": actions}
        if ids == ["missing"]:
            return {"return": []}
        assert SOUND["id"] in ids
        return {"return": [dict(SOUND, **{"@IsStreamingEnabled": False, "@IsZeroLatency": True})]}

    tool.safe_call_waapi = tool.call_waapi = query
    context = _context()
    params = {"target": {"mode": "ids", "ids": ["folder"]}, "tool_params": {"event_actions": mode}}
    result = tool.run(params, context)
    assert result.success and not result.can_fix and result.plan["read_only"]
    scope = result.plan["event_scope"]
    assert scope["filter"] == mode and scope["action_count"] == action_count
    assert scope["event_count"] == scope["sound_count"] == 1 and scope["unique_target_count"] == 2
    assert scope["references"][-1]["status"] == "dangling"
    assert scope["references"][0]["sound_ids"] == [SOUND["id"]]
    assert len(result.plan["changes"]) == 1
    tool._get_sound_duration.assert_called_once()
    assert not tool.run(dict(params, behavior={"apply_fix": True}), context).success
    context.permission_policy.require_write.assert_not_called()
    actions[0]["@ActionType"] = 0
    result = tool.run(params, context)
    if mode == "play":
        assert not result.success and "ActionType" in result.message
    else:
        assert result.plan["event_scope"]["references"][0]["status"] == "unknown"


@pytest.mark.parametrize("failure", [None, "missing_source", "bad_parent", "duplicate"])
def test_batched_streaming_verifies_source_count_and_parent_before_taking_maximum(monkeypatch, failure):
    tool = _tool()
    sounds = [dict(SOUND, id="A"), dict(SOUND, id="B")]
    sources = [{"id": str(i), "parent": {"id": parent}, "originalFilePath": str(duration),
                "type": "AudioFileSource"} for i, (parent, duration) in enumerate([("A", 2), ("B", 1), ("A", 8)])]
    monkeypatch.setattr("watt.tools.check_streaming.planning.get_wav_duration", float)
    requests = []

    def query(uri, args):
        ids = args["from"]["id"]
        requests.append(ids)
        if not args.get("transform"):
            return {"return": [{"id": key, "childrenCount": 2 if key == "A" else 1,
                                "@IsStreamingEnabled": False} for key in reversed(ids)]}
        rows = [s for s in sources if s["parent"]["id"] in ids]
        if len(ids) > 1:
            if failure == "missing_source":
                rows.pop()
            elif failure == "bad_parent":
                rows[-1] = dict(rows[-1], parent=None)
            elif failure == "duplicate":
                rows[-1] = rows[0]
        return {"return": rows}

    tool.safe_call_waapi = query
    result = tool._run_core(sounds, threshold=5, check_zerolatency=False)
    assert [row["duration"] for row in result.plan["coverage"]] == [8, 1]
    assert [change["guid"] for change in result.plan["changes"]] == ["A"]
    assert len(requests) == {None: 2, "missing_source": 4, "bad_parent": 6, "duplicate": 6}[failure]


def test_validate_params():
    tool = _tool()
    ok, _msg = tool.validate_params({"tool_params": {}})
    assert ok is True
    ok, _msg = tool.validate_params({
        "tool_params": {"threshold": 5, "check_zerolatency": True, "output_all": False}
    })
    assert ok is True
    ok, msg = tool.validate_params({"tool_params": {"threshold": "5"}})
    assert ok is False
    assert "threshold" in msg
    ok, msg = tool.validate_params({"tool_params": {"threshold": True}})
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": {"threshold": -1}})
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": {"check_zerolatency": "yes"}})
    assert ok is False
    assert "check_zerolatency" in msg
    ok, msg = tool.validate_params({"tool_params": {"output_all": 1}})
    assert ok is False
    assert "output_all" in msg
    ok, msg = tool.validate_params("not-an-object")
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": []})
    assert ok is False


def test_apply_fix_false_does_not_write():
    tool = _tool()
    writes = []

    def fake_safe_call(procedure, args=None, **kwargs):
        args = args or {}
        transform = args.get("transform") or []
        select = transform[0].get("select") if transform else None
        if select in (["descendants"], ["children"]):
            return {"return": []}
        return {
            "return": [{
                "id": SOUND["id"],
                "name": SOUND["name"],
                "path": SOUND["path"],
                "@IsStreamingEnabled": False,
                "@IsZeroLatency": False,
            }]
        }

    def fake_call(procedure, args=None, **kwargs):
        writes.append(procedure)
        return {}

    tool.safe_call_waapi = fake_safe_call
    tool.call_waapi = fake_call
    tool.begin_undo_group = MagicMock(return_value=None)
    tool._resolve_target_objects = lambda target: [SOUND]
    tool._get_sound_duration = lambda sound_id, filepath_prop, page: 10.0

    context = _context()
    result = tool.run(
        {
            "target": {"mode": "selection"},
            "tool_params": {"threshold": 5, "check_zerolatency": True, "output_all": False},
            "behavior": {"apply_fix": False},
        },
        context,
    )

    assert result.success is True
    assert result.items
    assert any(item.get("issue_type") == "Streaming" for item in result.items)
    assert result.can_fix is True
    tool.begin_undo_group.assert_not_called()
    assert writes == []
    context.permission_policy.require_write.assert_not_called()
    assert "ak.wwise.core.object.setProperty" not in writes


def test_build_params_from_gui_includes_output_all():
    tool = _tool()
    tool._context = SimpleNamespace(output_all=True, auto_fix=False)
    tool._param_threshold = SimpleNamespace(value=lambda: 8)
    tool._param_check_zerolatency = SimpleNamespace(isChecked=lambda: False)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["threshold"] == 8
    assert params["tool_params"]["check_zerolatency"] is False
    assert params["tool_params"]["output_all"] is True
    assert params["behavior"]["apply_fix"] is False


def test_fix_result_copy_says_modified_not_created():
    i18n_dir = Path(streaming_mod.__file__).parent / "i18n"
    zh = json.loads((i18n_dir / "zh.json").read_text(encoding="utf-8"))
    en = json.loads((i18n_dir / "en.json").read_text(encoding="utf-8"))
    assert "修改" in zh["check_streaming_fix_result"]
    assert "创建" not in zh["check_streaming_fix_result"]
    assert "modified" in en["check_streaming_fix_result"].lower()
    assert "created" not in en["check_streaming_fix_result"].lower()
    source = Path(streaming_mod.__file__).read_text(encoding="utf-8")
    assert "check_streaming_fix_result" in source
    assert "fix_result_msg" not in source


def test_execute_delegates_to_run_and_returns_result():
    tool = _tool()
    seen = {}

    def fake_run(params, context):
        seen["interactive"] = getattr(context, "interactive", False)
        return ToolResult(success=True, message="from-run", items=[])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True


@pytest.mark.parametrize(
    "version, latency_property, file_accessor, file_response, reject_latency",
    [
        ("2017.1", "IsZeroLantency", "sound:originalWavFilePath", "sound_originalWavFilePath", False),
        ("2017.1", "IsZeroLantency", "sound:originalWavFilePath", "sound_originalWavFilePath", True),
        ("2017.1", "IsZeroLantency", "sound:originalWavFilePath", "sound_originalWavFilePath", "noop"),
        ("2019.2", "IsZeroLantency", "sound:originalWavFilePath", "sound:originalWavFilePath", False),
        ("2022.1", "IsZeroLatency", "originalFilePath", "originalFilePath", False),
    ],
)
def test_cli_streaming_round_trip(
    tmp_path, monkeypatch, version, latency_property, file_accessor, file_response, reject_latency
):
    monkeypatch.setattr("watt.agent.runtime._detect_cli_language", lambda: "en")
    wav_path = tmp_path / "music.wav"
    with wave.open(str(wav_path), "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(6 * 8000))

    properties = {"IsStreamingEnabled": False, latency_property: False}
    writes = []

    def waapi_call(uri, args, options=None):
        if uri == "ak.wwise.ui.getSelectedObjects":
            return {"objects": [SOUND]}
        if uri == "ak.wwise.core.object.get":
            if args["from"].get("ofType") == ["Project"]:
                return {"return": [{"id": "project", "filePath": str(tmp_path / "test.wproj")}]}
            assert args["from"] == {"id": [SOUND["id"]]}
            fields = (options or args["options"])["return"]
            if args.get("transform") == [{"select": ["descendants"]}]:
                return {"return": []}
            if args.get("transform") == [{"select": ["children"]}]:
                assert file_accessor in fields
                return {"return": [{"type": "AudioFileSource", file_response: str(wav_path)}]}
            attributes = {f"@{key}": value for key, value in properties.items()}
            assert attributes.keys() <= set(fields)
            return {"return": [{**SOUND, **attributes}]}
        if uri == "ak.wwise.core.object.setProperty":
            writes.append(args.copy())
            name = args["property"]
            if name == latency_property and reject_latency == "noop":
                return {}
            if name not in properties or (name == latency_property and reject_latency):
                return None
            properties[name] = args["value"]
            return {}
        assert uri in {
            "ak.wwise.core.project.save",
            "ak.wwise.core.undo.beginGroup",
            "ak.wwise.core.undo.endGroup",
        }
        return {}

    client = SimpleNamespace(call=waapi_call)

    def run_cli(apply_fix):
        policy = PermissionPolicy(allow_write=apply_fix, yes=apply_fix, dry_run=not apply_fix)
        with closing(AgentRuntime(artifact_dir=tmp_path / "artifacts", permission_policy=policy)) as runtime:
            runtime.connection_manager = SimpleNamespace(
                client=client, wwise_version=version, wwise_version_year=version.split(".")[0],
                disconnect=lambda: None,
            )
            runtime.manager.update_client(client)
            return HeadlessToolRunner(runtime).run_tool(
                "check_streaming", {"behavior": {"apply_fix": apply_fix}}
            )

    preview = run_cli(False)
    assert preview["dry_run"] and preview["success"]
    assert preview["plan"]["scope"] == "current_platform"
    assert {change["scope"] for change in preview["plan"]["changes"]} == {"current_platform"}
    assert [row["Issue Type"] for row in preview["items"]] == ["Streaming", "ZeroLatency"]
    assert writes == []

    applied = run_cli(True)
    assert writes == [
        {"object": SOUND["id"], "property": name, "value": True} for name in properties
    ]
    assert applied["success"] is (not reject_latency)
    verification = applied["plan"]["verification"]
    assert verification["changes_verified"] == (1 if reject_latency else 2)
    assert verification["failed"] == int(bool(reject_latency))
    assert verification["cancelled"] == 0
    assert [item["Status"] for item in applied["items"]] == [
        "verified", "failed" if reject_latency else "verified",
    ]
    if reject_latency == "noop":
        assert verification["details"][1] == {
            "guid": SOUND["id"], "property": "IsZeroLatency", "status": "failed",
            "reason": "readback_mismatch", "actual_value": False,
        }
        assert applied["items"][1]["Readback"] == "False"
        assert applied["items"][1]["Reason"] == "readback_mismatch"
    if reject_latency:
        assert applied["ok"] is False
        assert "1 modified, 1 failed, total 2" in applied["message"]
    else:
        assert "2 modified, 0 failed, total 2" in applied["message"]

    rescan = run_cli(False)
    assert rescan["success"]
    assert [row["Issue Type"] for row in rescan["items"]] == (["ZeroLatency"] if reject_latency else [])
    assert len(writes) == 2


@pytest.mark.parametrize("zero", [False, True])
@pytest.mark.parametrize("readback", [False, True])
def test_streaming_report_columns_follow_plan_and_readback(zero, readback):
    item = {
        "obj": {"name": "Sample"}, "path": "Root", "duration": 1.75,
        "is_streaming": True, "is_zerolatency": False, "issue_type": "Streaming",
    }
    if readback:
        item.update(actual_value=False, status="failed", reason="mismatch")
    result = CheckStreamingTool()._streaming_result("summary", [item], zero, can_fix=False)
    expected = {"Name": "Sample", "Path": "Root", "Duration(s)": "1.75"}
    if zero:
        expected["Issue Type"] = "Streaming"
    expected["IsStreamingEnabled"] = "True"
    if zero:
        expected["IsZeroLatency"] = "False"
    if readback:
        expected.update(Status="failed", Readback="False", Reason="mismatch")
    assert result.headers == list(expected)
    assert result.row_func(item) == list(expected.values())
