"""A late result can include successful writes or a failed rollback."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent import cli, runner
from watt.agent.errors import AgentError, ExitCode
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.utils import ToolResult

from .test_cli_runner_contract import _ContractTool, _runtime


def _clock(monkeypatch):
    clock = Mock(return_value=0.0)
    monkeypatch.setattr(runner, "time", SimpleNamespace(perf_counter=clock))
    return clock


@pytest.mark.parametrize("status", ["committed", "rolled_back", "recovery_required"])
@pytest.mark.parametrize("all_items", [False, True])
def test_timeout_contains_transaction_and_verification_at_normal_cli_paths(tmp_path, monkeypatch, status, all_items):
    clock = _clock(monkeypatch)
    monkeypatch.setattr(runner, "DEFAULT_ITEM_LIMIT", 1)
    project = tmp_path / "game.wproj"
    project.touch()
    details = [{"guid": "a"}, {"guid": "b"}]
    plan = {"backend": "wwu", "transaction": {"status": status, "files": 2},
            "verification": {"changes_verified": 2, "details": details},
            "recovery": {"status": "rolled_back", "restored": ["Previous.wwu"]}}

    def late(tool, request, context):
        context.log("post-commit read-back")
        clock.return_value = 1.5
        return ToolResult(status == "committed", "finished late", items=details, plan=plan)

    monkeypatch.setattr(CheckStreamingTool, "run", late)
    params = {"target": {"mode": "ids", "ids": ["{11111111-1111-1111-1111-111111111111}"]},
              "tool_params": {"project_file": str(project)}, "timeout_sec": 1,
              "behavior": {"backend": "wwu", "plan_id": "a" * 64}, "output": {"all": all_items}}
    argv = ["tools", "run", "check_streaming", "--params-json", json.dumps(params), "--apply",
            "--artifact-dir", str(tmp_path)]
    code, payload = cli._run(cli.build_parser().parse_args(argv))
    assert code == ExitCode.TIMEOUT and payload["error"]["code"] == "TIMEOUT", payload
    assert payload["ok"] is payload["success"] is payload["dry_run"] is False
    assert payload["tool_success"] is (status == "committed")
    assert payload["error"]["recoverable"] is False and "retrying" in payload["error"]["hint"]
    assert payload["message"] == "finished late" and payload["run_id"] and payload["duration_ms"] == 1500
    assert payload["plan"]["transaction"] == plan["transaction"]
    assert payload["plan"]["recovery"] == plan["recovery"]
    assert payload["plan"]["verification"]["changes_verified"] == 2
    assert payload["items"] == payload["plan"]["verification"]["details"] == (details if all_items else details[:1])
    assert payload.get("items_truncated", False) is (not all_items)
    assert any("post-commit read-back" in line for line in payload["logs"])
    json.dumps(payload)


def test_late_read_without_result_preserves_artifacts_and_decisions(monkeypatch):
    clock = _clock(monkeypatch)
    runtime = _runtime(_ContractTool(run_impl=lambda *_: setattr(clock, "return_value", 2.0)), decisions=["abort"])
    runtime.artifacts.to_list = lambda: [{"path": "partial.csv"}]
    with pytest.raises(AgentError) as caught:
        runner.HeadlessToolRunner(runtime).run_tool("stub", {"timeout_sec": 1})
    error = caught.value
    assert error.code == "TIMEOUT" and error.recoverable
    assert error.result_data["tool_success"] is None and not error.result_data["success"]
    assert error.result_data["message"] == error.message
    assert error.result_data["artifacts"] == [{"path": "partial.csv"}]
    assert error.result_data["interaction_decisions"] == ["abort"]
