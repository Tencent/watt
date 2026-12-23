# -*- coding: utf-8 -*-
"""Headless CLI WAAPI process lock."""

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from watt.agent import cli
from watt.agent.runtime import AgentRuntime
from watt.agent.waapi_lock import exclusive_cli_waapi_lock
from watt.tools.utils import ToolResult


def test_exclusive_cli_waapi_lock_queues_second_waiter(tmp_path):
    lock_path = tmp_path / "watt-waapi.lock"
    order = []
    held = threading.Event()
    release = threading.Event()

    def holder():
        with exclusive_cli_waapi_lock(path=lock_path, timeout=5, poll=0.05):
            order.append("hold")
            held.set()
            release.wait(5)
            order.append("release")

    def waiter():
        held.wait(5)
        with exclusive_cli_waapi_lock(path=lock_path, timeout=5, poll=0.05):
            order.append("wait")

    first = threading.Thread(target=holder)
    second = threading.Thread(target=waiter)
    first.start()
    second.start()
    assert held.wait(2)
    time.sleep(0.2)
    assert "wait" not in order
    release.set()
    first.join(5)
    second.join(5)
    assert order == ["hold", "release", "wait"]


def test_exclusive_cli_waapi_lock_times_out(tmp_path):
    lock_path = tmp_path / "watt-waapi.lock"
    release = threading.Event()

    def holder():
        with exclusive_cli_waapi_lock(path=lock_path, timeout=5, poll=0.05):
            release.wait(5)

    thread = threading.Thread(target=holder)
    thread.start()
    time.sleep(0.15)
    try:
        with pytest.raises(TimeoutError):
            with exclusive_cli_waapi_lock(path=lock_path, timeout=0.3, poll=0.05):
                pass
    finally:
        release.set()
        thread.join(5)


@pytest.mark.parametrize("tool_id", ["file_drop_detect", "p4_asset_diff"])
def test_cli_offline_analysis_runs_without_waapi_lock(tool_id, tmp_path, monkeypatch):
    from watt.tools.file_drop_detect.tool import FileDropDetectTool
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    def unexpected(*args):
        pytest.fail("Offline tool attempted to lock or connect to Wwise")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    for cls in (FileDropDetectTool, P4AssetDiffTool):
        monkeypatch.setattr(cls, "run", lambda *args: ToolResult(True, "offline"))
    params = {"file_path": "1.wem"} if tool_id == "file_drop_detect" else {"p4_workspace": str(tmp_path)}
    args = cli.build_parser().parse_args([
        "tools", "run", tool_id, "--params-json", json.dumps({"tool_params": params}),
        "--artifact-dir", str(tmp_path), "--allow-vcs", "--yes",
    ])
    code, payload = cli._run(args)
    assert code == 0, payload
    assert payload["message"] == "offline"


@pytest.mark.parametrize(
    ("tool_id", "backend", "apply", "accepted"),
    [
        ("check_streaming", "wwu", False, True),
        ("check_streaming", "wwu", True, False),
        ("check_streaming", "unknown", False, False),
        ("check_bus", "wwu", False, True),
        ("check_concurrency", "wwu", False, True),
        ("smart_review_suite", "wwu", False, True),
        ("check_bus", "wwu", True, False),
        ("check_concurrency", "wwu", True, False),
        ("smart_review_suite", "wwu", True, False),
        ("property_copy", "wwu", False, False),
    ],
)
def test_cli_backend_preflight_precedes_lock_and_connection(tool_id, backend, apply, accepted, tmp_path, monkeypatch):
    from watt.tools.check_streaming.tool import CheckStreamingTool
    from watt.tools.check_bus.tool import CheckBusTool
    from watt.tools.check_concurrency.tool import CheckConcurrencyTool
    from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool

    def unexpected(*args):
        pytest.fail("Offline or invalid request reached the WAAPI session")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    for cls in (CheckStreamingTool, CheckBusTool, CheckConcurrencyTool, SmartReviewSuiteTool):
        monkeypatch.setattr(cls, "run", lambda *args: ToolResult(True, "preview"))
    project = tmp_path / "Fixture.wproj"
    project.write_text('<WwiseDocument SchemaVersion="80"/>', encoding="utf-8")
    params = {
        "behavior": {"backend": backend},
        "target": {"mode": "ids", "ids": ["{ABB8246A-FC9E-4CAA-8424-50843ADFB497}"]},
        "tool_params": {"project_file": str(project)},
    }
    argv = ["tools", "run", tool_id, "--params-json", json.dumps(params), "--artifact-dir", str(tmp_path)]
    if apply:
        argv.append("--apply")
    code, result = cli._run(cli.build_parser().parse_args(argv))
    if accepted:
        assert code == 0, result
        assert result["dry_run"]
        assert "--apply" not in result["message"]
    else:
        assert code != 0
        assert result["error"]["code"] == "PARAM_ERROR"


@pytest.mark.parametrize("recovery", [False, True])
@pytest.mark.parametrize("tool_id", ["check_streaming", "check_volume", "check_positioning", "platform_unrandomize"])
def test_wwu_commit_and_recovery_require_file_permission_and_never_lock_waapi(tmp_path, monkeypatch, recovery, tool_id):
    from watt.tools.check_streaming.tool import CheckStreamingTool
    from watt.tools.check_volume.tool import CheckVolumeTool
    from watt.tools.check_positioning.tool import CheckPositioningTool
    from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool

    def unexpected(*args):
        pytest.fail("WWU mutation attempted to lock or connect to WAAPI")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    project = tmp_path / "Test.wproj"
    project.touch()
    behavior = {"backend": "wwu", "apply_fix": True}
    params = {"behavior": behavior, "tool_params": {"project_file": str(project)}}
    if recovery:
        behavior["recover"] = True
    else:
        behavior["plan_id"] = "a" * 64
        params["target"] = {"mode": "ids", "ids": ["{ABB8246A-FC9E-4CAA-8424-50843ADFB497}"]}
        if tool_id == "check_positioning":
            params["tool_params"]["match"] = "_Local"
        if tool_id == "platform_unrandomize":
            params["tool_params"]["platforms"] = ["Windows"]

    received = []
    def run(tool, request, context):
        assert context.permission_policy.can_mutate() and context.permission_policy.can_write_files()
        received.append(request)
        return ToolResult(True, "recovered" if recovery else "committed")

    cls = {"check_streaming": CheckStreamingTool, "check_volume": CheckVolumeTool,
           "check_positioning": CheckPositioningTool, "platform_unrandomize": PlatformUnrandomizeTool}[tool_id]
    monkeypatch.setattr(cls, "run", run)
    argv = ["tools", "run", tool_id, "--params-json", json.dumps(params), "--artifact-dir", str(tmp_path)]
    code, result = cli._run(cli.build_parser().parse_args([*argv, "--yes", "--allow-write", "--no-dry-run"]))
    assert code != 0 and result["error"]["code"] == "PERMISSION_DENIED", result
    assert not received
    code, result = cli._run(cli.build_parser().parse_args([*argv, "--apply"]))
    assert code == 0 and result["dry_run"] is False, result
    assert len(received) == 1 and received[0]["behavior"]["apply_fix"] is True
    if recovery:
        assert "target" not in received[0] and "plan_id" not in received[0]["behavior"]
    else:
        assert received[0]["behavior"]["plan_id"] == behavior["plan_id"]


@pytest.mark.parametrize("tool_id", ["check_mono", "check_loudness"])
def test_unapproved_audio_wwu_apply_is_rejected_before_connecting(tmp_path, monkeypatch, tool_id):
    from watt.tools.check_loudness.tool import CheckLoudnessTool
    from watt.tools.check_mono.tool import CheckMonoTool

    def unexpected(*args, **kwargs):
        pytest.fail("Unapproved WWU --apply reached the WAAPI session or tool implementation")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    cls = CheckMonoTool if tool_id == "check_mono" else CheckLoudnessTool
    monkeypatch.setattr(cls, "run", unexpected)
    (tmp_path / "Test.wproj").write_text("<WwiseDocument/>")
    params = {"behavior": {"backend": "wwu"}, "tool_params": {"project_file": str(tmp_path / "Test.wproj")},
              "target": {"mode": "ids", "ids": ["{ABB8246A-FC9E-4CAA-8424-50843ADFB497}"]}}
    argv = ["tools", "run", tool_id, "--params-json", json.dumps(params), "--artifact-dir", str(tmp_path), "--apply"]
    code, result = cli._run(cli.build_parser().parse_args(argv))
    assert code != 0 and result["error"]["code"] == "PARAM_ERROR"
    assert ("plan_id" if tool_id == "check_mono" else "read-only") in result["error"]["message"]


@pytest.mark.parametrize("command", ["doctor", "required", "preferred"])
def test_cli_holds_lock_from_before_connect_until_after_shutdown(command, tmp_path, monkeypatch):
    from watt.tools.check_streaming.tool import CheckStreamingTool

    events = []

    @contextmanager
    def lock():
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    def connect(runtime):
        events.append("connect")
        def read_scope(uri, *args, **kwargs):
            if uri.endswith("getSelectedObjects"):
                return {"objects": []}
            assert uri.endswith("object.get")
            return {"return": [{"id": "project", "filePath": str(tmp_path / "test.wproj")}]}

        runtime.connection_manager = SimpleNamespace(
            client=SimpleNamespace(call=read_scope), current_project_name="Test", wwise_version_year="2017",
            shutdown=lambda: events.append("shutdown"),
        )
        runtime.manager.update_client(runtime.connection_manager.client)
        return True

    def run(*args):
        events.append("run")
        return ToolResult(True, "online")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", lock)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", connect)
    monkeypatch.setattr(CheckStreamingTool, "run", run)
    if command == "preferred":
        monkeypatch.setattr(CheckStreamingTool, "_requires_wwise", False)
        monkeypatch.setattr(CheckStreamingTool, "_prefers_wwise", True)
    argv = ["doctor"] if command == "doctor" else ["tools", "run", "check_streaming", "--artifact-dir", str(tmp_path)]
    code, payload = cli._run(cli.build_parser().parse_args(argv))
    assert code == 0, payload
    expected = ["lock", "connect"] + ([] if command == "doctor" else ["run"]) + ["shutdown", "unlock"]
    assert events == expected
