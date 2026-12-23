import hashlib
import json
from pathlib import Path

import pytest

from watt.agent import details
from watt.agent.artifacts import ArtifactManager
from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.tools.utils import ToolResult
from .test_cli_runner_contract import _ContractTool, _runtime


def _fixture(tmp_path, *, mode="artifact", extra=None, policy=None):
    plan = {
        "live_plan_id": "a" * 64, "backend": "waapi",
        "changes": [{"row_id": "A", "value": 2}, {"row_id": "B", "value": 0}],
        "manifest": {"packages": [{"name": "声音"}]}, "generated_objects": [{"id": "ID"}],
        "media": [{"name": "a.wav"}], "wizard": {"groups": [{"name": "g"}]},
        "summary": {"total": 1, "large": ["omitted"]},
        **(extra or {}),
    }
    tool = _ContractTool(can_fix=True, mutates_project=True,
                         run_impl=lambda p, c: ToolResult(True, "ok", items=[{"note": "A\nB"}], plan=plan))
    runtime = _runtime(tool, policy=policy)
    runtime.artifacts = ArtifactManager(tmp_path)
    runner = HeadlessToolRunner(runtime)
    params = {"tool_params": {"key": 42}, "output": {"details": mode}}
    return runner, params, tool


def _preview(tmp_path):
    runner, params, tool = _fixture(tmp_path, policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False))
    data = runner.run_tool("example", params)
    request = dict(params, review=data["details"]["review"],
                   behavior={"apply_fix": True, "live_plan_id": "a" * 64})
    return runner, tool, request, data


def test_compact_output_keeps_complete_indexed_details(tmp_path):
    _, _, request, data = _preview(tmp_path)
    assert data["summary"]["items"] == 1 and data["items"] == []
    assert "live_plan_id" not in data["plan"]
    assert data["plan"]["summary"] == {"total": 1}
    review = request["review"]
    raw = Path(review["path"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == review["sha256"] == data["artifacts"][0]["sha256"]
    header, *rows, footer = [json.loads(line) for line in raw.splitlines()]
    assert header["approval"]["value"] == request["behavior"]["live_plan_id"]
    assert len(rows) == footer["rows"] == data["details"]["rows"]
    assert [r["line"] for r in rows] == list(range(2, len(rows) + 2))
    values = {r["path"]: r["value"] for r in rows}
    assert values["/plan/manifest/packages/0"] == {"name": "声音"}
    assert values["/plan/wizard/groups/0"] == {"name": "g"}
    assert values["/items/0"] == {"note": "A\nB"}
    assert details.verify_review("example", request) == {k: v for k, v in request.items() if k != "review"}


@pytest.mark.parametrize("damage", [
    "missing", "truncated", "duplicate", "changed", "token", "target", "tool", "request", "extra", "bad_sha",
])
def test_invalid_review_never_reaches_tool(tmp_path, damage):
    runner, tool, request, _ = _preview(tmp_path)
    receipt = request["review"]
    path = Path(receipt["path"])
    lines = path.read_bytes().splitlines(keepends=True)
    if damage == "missing":
        lines.pop(2)
    elif damage == "truncated":
        lines[-1] = lines[-1][:-1]
    elif damage == "duplicate":
        lines.insert(2, lines[1])
    elif damage == "changed":
        lines[2] = lines[2].replace(b'"value":2', b'"value":3')
        assert b'"value":3' in lines[2]
    elif damage == "extra":
        lines.append(b"{}\n")
    elif damage == "bad_sha":
        receipt["sha256"] = "0" * 64
    elif damage == "token":
        request["behavior"]["live_plan_id"] = "b" * 64
    elif damage == "target":
        request["target"] = {"mode": "project"}
    elif damage == "request":
        request["tool_params"]["key"] = 43
    raw = b"".join(lines)
    path.write_bytes(raw)
    if damage != "bad_sha":
        receipt["sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(AgentError) as exc:
        runner.run_tool("other" if damage == "tool" else "example", request)
    assert exc.value.code == "INVALID_REVIEW"
    assert len(tool.run_calls) == 1


@pytest.mark.parametrize("extra", [
    {"unverified": [{"why": "missing"}]}, {"coverage": [{"complete": False}]},
    {"truncated": True}, {"changes": [{"row_id": "x"}, {"row_id": "x"}]}, {"live_plan_id": None},
])
def test_incomplete_reports_are_diagnostic_only(tmp_path, extra):
    runner, params, _ = _fixture(tmp_path, extra=extra)
    data = runner.run_tool("example", params)
    assert not data["details"]["reviewable"] and "review" not in data["details"]


def test_automatic_offload_and_inline_override(tmp_path):
    runner, params, _ = _fixture(tmp_path, mode="auto", extra={"media": ["x" * details.AUTO_BYTES]})
    compact = runner.run_tool("example", params)
    assert compact["plan"]["counts"]["media"] == 1
    assert len(json.dumps(compact)) < 4096
    inline = runner.run_tool("example", {"output": {"all": True}})
    assert len(inline["plan"]["media"][0]) == details.AUTO_BYTES and "details" not in inline


@pytest.mark.parametrize("options", [{"details": "wrong"}, {"details": "artifact", "all": True}])
def test_invalid_options_fail_before_run(tmp_path, options):
    runner, _, tool = _fixture(tmp_path)
    with pytest.raises(AgentError):
        runner.run_tool("example", {"output": options})
    assert not tool.run_calls


def test_export_failure_retains_post_write_evidence(tmp_path, monkeypatch):
    runner, params, _ = _fixture(tmp_path, policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False))
    def fail(*args):
        raise OSError("full")
    monkeypatch.setattr(runner.runtime.artifacts, "make_path", fail)
    preview = runner.run_tool("example", params)
    assert not preview["success"] and "live_plan_id" not in preview["plan"]
    result = runner.run_tool("example", dict(params, behavior={"apply_fix": True}))
    assert result["success"] and result["details_error"] == "full"
    assert result["plan"]["changes"][0]["row_id"] == "A"


def test_can_only_narrow_to_known_change_ids(tmp_path):
    _, _, request, _ = _preview(tmp_path)
    request["behavior"]["selected_ids"] = ["A"]
    assert "review" not in details.verify_review("example", request)
    request["behavior"]["selected_ids"] = ["unknown"]
    with pytest.raises(AgentError, match="Unreviewed change ID"):
        details.verify_review("example", request)


def test_review_preserves_important_status_counts(tmp_path):
    runner, params, _ = _fixture(tmp_path, extra={
        "transaction": {"status": "rolled_back"}, "recovery": {"status": "completed", "restored": ["a"]},
        "verification": {"changes_verified": 2, "details": [{"verified": True}]}})
    info = runner.run_tool("example", params)["plan"]
    assert info["transaction"]["status"] == "rolled_back"
    assert info["verification"] == {"changes_verified": 2}
    assert info["recovery"] == {"status": "completed"}
