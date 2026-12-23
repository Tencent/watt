from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.tests.test_volume_waapi_readback import Faders
from watt.tools.live_approval import LiveApproval


@pytest.fixture
def scan(tmp_path):
    faders = Faders(2)
    tool = faders.tool
    project = {"id": "P", "filePath": str(tmp_path / "original.wproj")}

    def read(uri, args):
        if args["from"].get("ofType"):
            return {"return": [project.copy()]}
        return faders.read(uri, args)

    tool.safe_call_waapi = read
    runtime = SimpleNamespace(manager=SimpleNamespace(create_execution_tool=lambda name: tool),
                              permission_policy=PermissionPolicy(allow_write=True, dry_run=False, yes=True),
                              get_client=lambda: object(), context=Mock(), log=Mock(),
                              artifacts=SimpleNamespace(to_list=lambda: []))
    runner = HeadlessToolRunner(runtime)
    params = {"target": {"mode": "ids", "ids": list(faders.levels)}, "tool_params": {"check_children": False}}

    def execute(**behavior):
        return runner.run_tool("check_volume", {**params, "behavior": behavior})

    return faders, project, params, execute


@pytest.mark.parametrize("change", ["project", "copy", "params", "scope", "value", "tampered"])
def test_changed_approval_cannot_write(scan, change, tmp_path):
    faders, project, params, execute = scan
    token = execute()["plan"]["live_plan_id"]
    if change == "project":
        project["id"] = "other"
    if change == "copy":
        project["filePath"] = str(tmp_path / "copy.wproj")
    if change == "params":
        params["tool_params"]["check_selected"] = True
    if change == "scope":
        params["target"]["ids"].reverse()
    if change == "value":
        faders.levels[next(iter(faders.levels))] = -2
    if change == "tampered":
        token = "0" * 64
    with pytest.raises(AgentError, match="STALE_PREVIEW"):
        execute(apply_fix=True, live_plan_id=token)
    assert not faders.writes and faders.tool._live_approval is None


def test_failed_subset_preview_cannot_issue_an_approval(scan):
    faders, _, _, execute = scan
    result = execute(selected_ids=["unknown"])
    assert not result["success"] and not result.get("items")
    assert "--apply" not in result["message"]
    assert not (result.get("plan") or {}).get("live_plan_id")
    assert not faders.writes


def test_gui_evidence_matches_cli_and_authorized_subset_is_never_broadened(scan):
    faders, _, params, execute = scan
    a, b = faders.levels
    approval = faders.tool._live_approval = LiveApproval(faders.tool, params)
    try:
        result = faders.tool.run(params, faders.context)
        approval.record(result)
    finally:
        faders.tool._live_approval = None
    full = execute()["plan"]["live_plan_id"]
    assert full == result.plan["live_plan_id"]
    narrow = execute(selected_ids=[a])["plan"]["live_plan_id"]
    assert narrow != full
    for keys in ({}, {"selected_ids": [b]}, {"selected_ids": [a, b]}):
        with pytest.raises(AgentError, match="STALE_PREVIEW"):
            execute(apply_fix=True, live_plan_id=narrow, **keys)
    assert not faders.writes
    assert execute(apply_fix=True, live_plan_id=full, selected_ids=[b])["success"]
    assert faders.writes == [b]


@pytest.mark.parametrize("behavior", [
    {"live_plan_id": "a" * 64}, {"live_plan_id": 1, "apply_fix": True},
    {"live_plan_id": "", "apply_fix": True},
    {"backend": "wwu", "apply_fix": True, "live_plan_id": "1" * 64},
])
def test_invalid_live_fingerprints_fail_before_read(scan, behavior):
    faders, _, _, execute = scan
    with pytest.raises(AgentError, match="PARAM_ERROR"):
        execute(**behavior)
    assert not faders.reads and not faders.writes
