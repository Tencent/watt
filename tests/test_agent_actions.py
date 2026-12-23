"""Agent action descriptions share permission gates with real execution."""
import json

import pytest

from watt.agent import cli
from watt.agent.errors import AgentError
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime


@pytest.fixture
def runner(tmp_path, monkeypatch):
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    monkeypatch.setattr(runtime, "connect_waapi", lambda: pytest.fail("discovery must stay offline"))
    try:
        yield HeadlessToolRunner(runtime)
    finally:
        runtime.close()


def test_all_builtin_examples_resolve_without_execution(runner):
    for spec in runner.list_tools():
        key, caps = spec["tool_id"], spec["cli_capabilities"]
        if not spec["cli_supported"]:
            assert runner.describe_tool(key)["action_contract"]["actions"] == []
            continue
        contract = runner.describe_tool(key, caps["usage_example"])["action_contract"]
        assert contract["version"] == 1
        assert contract["resolved"] in contract["actions"], key
        assert {a["backend"] for a in contract["actions"]} == set(caps.get("supported_backends") or ["standalone"])
        for action in contract["actions"]:
            assert action["scope"]
            if action["backend"] == "wwu" and action["operation"] == "apply":
                assert "filesystem" in action["permissions"]
                assert action["recovery"] != "none"
                if action["name"] != "recover":
                    assert "behavior.plan_id" in action["approval"]["required"]


@pytest.mark.parametrize("key,params,gate,effect", [
    ("check_loudness", {"target": {"mode": "ids", "ids": ["{11111111-1111-1111-1111-111111111111}"]},
                        "tool_params": {"mode": "render", "confirm_playback": True}}, "playback", "capture_wav"),
    ("bank_consistency_scan", {"tool_params": {"root_path": ".", "alert_on_anomaly": True}},
     "notification", "external_notification"),
    ("find_bank", {"behavior": {"apply_fix": True}, "tool_params": {"shortids": ["8"], "select_in_wwise": True}},
     "write", "ui_selection"),
    ("scan_unreferenced", {"behavior": {"apply_fix": True}}, "filesystem", "move_originals"),
])
def test_requested_effects_match_runtime_permission_denials(runner, key, params, gate, effect):
    resolved = runner.describe_tool(key, params)["action_contract"]["resolved"]
    assert resolved["permissions"] == [gate]
    assert effect in resolved["effects"]
    if key == "scan_unreferenced":
        assert resolved["scope"] == "all_originals"
    with pytest.raises(AgentError) as exc:
        runner.run_tool(key, params)
    assert exc.value.code == "PERMISSION_DENIED"


def test_recovery_and_selections_are_different_from_ordinary_apply(runner):
    actions = runner.describe_tool("smart_review_suite")["action_contract"]["actions"]
    apply, restore = [a for a in actions if a["backend"] == "wwu" and a["operation"] == "apply"]
    assert apply["approval"]["required"] == ["behavior.plan_id", "behavior.selected_ids"]
    assert apply["permissions"] == ["filesystem", "write"]
    assert restore["approval"] == {}
    assert restore["scope"] == "project_transaction"
    assert restore["effects"] == ["restore_files"]


def test_describe_cli_for_apply_does_not_call_run_or_connect(monkeypatch):
    monkeypatch.setattr(HeadlessToolRunner, "run_tool", lambda *a, **kw: pytest.fail("execution"))
    monkeypatch.setattr(AgentRuntime, "connect_waapi", lambda *a: pytest.fail("connection"))
    args = cli.build_parser().parse_args([
        "tools", "describe", "find_bank", "--for-apply", "--params-json",
        json.dumps({"tool_params": {"shortids": ["8"], "select_in_wwise": True}})])
    status, result = cli._run(args)
    assert status == 0, result
    assert result["action_contract"]["resolved"]["flags"] == ["--apply"]


def test_rejects_invalid_request_before_describing_it(runner):
    with pytest.raises(AgentError) as exc:
        runner.describe_tool("check_loudness", {"tool_params": {"mode": "render"}})
    assert exc.value.code == "PARAM_ERROR"


def test_snapshot_effects_and_version_requirement(runner):
    def action(mode, **values):
        return runner.describe_tool("property_copy", {
            "tool_params": {"mode": mode, "snapshot_name": "demo", **values},
            "behavior": {"apply_fix": "snapshot_action" in values},
        })["action_contract"]["resolved"]

    local = action("snapshot_info")
    assert not local["requires_wwise"] and local["reads"] == ["local_snapshot"]
    assert action("absorb")["effects"] == []
    assert action("absorb", snapshot_action="create")["permissions"] == ["filesystem"]
    replace = action("absorb", snapshot_action="overwrite", expected_snapshot_version="f"*64)
    assert replace["approval"]["required"] == ["tool_params.expected_snapshot_version"]
    assert replace["effects"] == ["local_snapshot_overwrite"]


def test_bank_detail_action_needs_no_services(runner):
    req = {"tool_params": {"mode": "bank_preview", "file_paths": ["D:/Local/Audio.bnk"]}}
    action = runner.describe_tool("file_drop_detect", req)["action_contract"]["resolved"]
    assert action["scope"] == "local_bank_files"
    assert not action["requires_wwise"] and not action["permissions"] and not action["effects"]


def test_where_has_explicit_permission_gate_without_waapi(runner):
    request = {"tool_params": {"mode": "p4_where", "depot_paths": ["//depot/Audio/Music.bnk"]}}
    action = runner.describe_tool("file_drop_detect", request)["action_contract"]["resolved"]
    assert action["flags"] == ["--allow-vcs", "--yes"]
    assert not action["requires_wwise"] and not action["effects"]
    with pytest.raises(AgentError) as error:
        runner.run_tool("file_drop_detect", request)
    assert error.value.code == "PERMISSION_DENIED"
