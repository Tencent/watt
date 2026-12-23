# -*- coding: utf-8 -*-
"""Package B CLI runner contract: truncation, apply_ignored, run_id, disconnect, timeout, FS preflight."""

from __future__ import annotations

import re
import time
from types import SimpleNamespace

import pytest

from watt.agent.errors import AgentError, ExitCode
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import APPLY_IGNORED_REASON_CANNOT_FIX, HeadlessToolRunner
from watt.agent.schemas import DEFAULT_ITEM_LIMIT, serialize_tool_result
from watt.tools.threading import ToolExecutionError
from watt.tools.utils import ToolResult


class _ContractTool:
    _cli_requires_filesystem = False

    def __init__(
        self,
        *,
        can_fix=False,
        mutates_project=False,
        items=None,
        run_impl=None,
        requires_wwise=False,
    ):
        self._can_fix = can_fix
        self._mutates_project = mutates_project
        self._items = list(items or [])
        self._run_impl = run_impl
        self._requires_wwise = requires_wwise
        self.run_calls = []
        self._waapi_helper = None

    def supports_cli(self):
        return True

    def get_cli_capabilities(self):
        return {
            "cli_supported": True,
            "requires_wwise": self._requires_wwise,
            "prefers_wwise": False,
            "can_fix": self._can_fix,
            "mutates_project": self._mutates_project,
            "supports_targets": ["selection", "project"],
        }

    def validate_params(self, params):
        return True, ""

    def run(self, params, context):
        self.run_calls.append(params)
        if self._run_impl is not None:
            return self._run_impl(params, context)
        return ToolResult(True, "ok", items=list(self._items))


class _FilesystemTool(_ContractTool):
    _cli_requires_filesystem = True


class _VcsTool(_ContractTool):
    def get_cli_capabilities(self):
        return {**super().get_cli_capabilities(), "requires_vcs": True}


class _FakeArtifacts:
    def to_list(self):
        return []


def _runtime(tool, *, policy=None, decisions=None, apply_fix=False):
    runtime = SimpleNamespace(
        permission_policy=policy or PermissionPolicy(),
        logs=[],
        artifacts=_FakeArtifacts(),
        dialog_manager=SimpleNamespace(decisions=list(decisions or []), apply_fix=apply_fix),
        context=None,
        manager=SimpleNamespace(),
    )
    runtime.log = lambda message: runtime.logs.append(str(message))
    runtime.get_client = lambda: None
    runtime.connect_waapi = lambda: False
    runtime.manager.create_execution_tool = lambda tool_id, params=None: tool
    return runtime


def _runner(tool, **kwargs):
    return HeadlessToolRunner(_runtime(tool, **kwargs))


def test_serialize_tool_result_defaults_to_5000_and_flags_truncation():
    assert DEFAULT_ITEM_LIMIT == 5000
    result = ToolResult(True, "ok", items=list(range(DEFAULT_ITEM_LIMIT + 1)))
    data = serialize_tool_result(result)
    assert data["items_truncated"] is True
    assert data["total_items"] == DEFAULT_ITEM_LIMIT + 1
    assert len(data["items"]) == DEFAULT_ITEM_LIMIT
    assert data["summary"]["items"] == DEFAULT_ITEM_LIMIT + 1


def test_serialize_tool_result_unbounded_when_item_limit_none():
    result = ToolResult(True, "ok", items=list(range(8)))
    data = serialize_tool_result(result, item_limit=None)
    assert "items_truncated" not in data
    assert "total_items" not in data
    assert data["items"] == list(range(8))


def test_serialize_tool_result_exact_limit_is_not_truncated():
    result = ToolResult(True, "ok", items=list(range(3)))
    data = serialize_tool_result(result, item_limit=3)
    assert "items_truncated" not in data
    assert len(data["items"]) == 3


def test_runner_truncates_items_and_honors_output_all(monkeypatch):
    monkeypatch.setattr("watt.agent.runner.DEFAULT_ITEM_LIMIT", 2)
    items = [{"n": i} for i in range(5)]
    tool = _ContractTool(items=items)

    capped = _runner(tool).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert capped["items_truncated"] is True
    assert capped["total_items"] == 5
    assert len(capped["items"]) == 2

    tool_all = _ContractTool(items=items)
    unbounded = _runner(tool_all).run_tool(
        "contract_stub",
        {"target": {"mode": "selection"}, "output": {"all": True}},
    )
    assert "items_truncated" not in unbounded
    assert len(unbounded["items"]) == 5

    tool_alias = _ContractTool(items=items)
    via_tool_params = _runner(tool_alias).run_tool(
        "contract_stub",
        {"target": {"mode": "selection"}, "tool_params": {"output_all": True}},
    )
    assert "items_truncated" not in via_tool_params
    assert len(via_tool_params["items"]) == 5


def test_plan_sections_obey_output_limit_without_changing_the_original():
    plan = {"backend": "wwu", "changes": [{"id": i} for i in range(3)], "coverage": [{"id": 1}]}
    result = ToolResult(True, "Preview", plan=plan)
    limited = serialize_tool_result(result, item_limit=2)["plan"]
    assert limited == {**plan, "changes": plan["changes"][:2], "truncated": True, "total_changes": 3}
    assert len(plan["changes"]) == 3
    assert serialize_tool_result(result, item_limit=None)["plan"] == plan


def test_file_and_readback_details_obey_limit_without_losing_aggregates():
    files = [{"path": "a.wwu"}, {"path": "b.wwu"}]
    details = [{"guid": i} for i in range(3)]
    verification = {"changes_verified": 3, "failed": 0, "details": details}
    plan = {"files": files, "verification": verification}
    result = ToolResult(True, "Applied", plan=plan)
    limited = serialize_tool_result(result, item_limit=1)["plan"]
    assert limited == {
        "files": files[:1], "total_files": 2, "truncated": True,
        "verification": {**verification, "details": details[:1], "total_details": 3},
    }
    assert len(plan["verification"]["details"]) == 3 and "total_details" not in verification
    assert len(plan["files"]) == 2
    assert serialize_tool_result(result, item_limit=None)["plan"] == plan


def test_event_references_obey_item_limit_without_modifying_the_full_plan():
    refs = [{"action_id": i, "sound_ids": ["a", "b"]} for i in range(3)]
    plan = {"event_scope": {"references": refs, "action_count": 3}}
    result = ToolResult(True, "Event scope", plan=plan)
    limited = serialize_tool_result(result, item_limit=1)["plan"]
    assert limited["truncated"]
    assert limited["event_scope"] == {"action_count": 3, "references": [
        {"action_id": 0, "sound_ids": ["a"], "total_sound_ids": 2}
    ]}
    assert len(refs) == 3 and refs[0]["sound_ids"] == ["a", "b"]
    assert serialize_tool_result(result, item_limit=None)["plan"] == plan


def test_apply_ignored_is_machine_readable_on_result():
    tool = _ContractTool(can_fix=False)
    data = _runner(tool).run_tool(
        "contract_stub",
        {"target": {"mode": "selection"}, "behavior": {"apply_fix": True}},
    )
    assert data["apply_ignored"] is True
    assert data["apply_ignored_reason"] == APPLY_IGNORED_REASON_CANNOT_FIX
    assert APPLY_IGNORED_REASON_CANNOT_FIX == "can_fix=false"
    assert tool.run_calls[0]["behavior"]["apply_fix"] is False


def test_apply_fix_kept_when_can_fix():
    tool = _ContractTool(can_fix=True)
    data = _runner(tool, policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False)).run_tool(
        "contract_stub",
        {"target": {"mode": "selection"}, "behavior": {"apply_fix": True}},
    )
    assert "apply_ignored" not in data
    assert tool.run_calls[0]["behavior"]["apply_fix"] is True


def test_interaction_decisions_copied_from_dialog_manager():
    recorded = [{"dialog": "confirm", "choice": "no", "reason": "headless-auto"}]
    tool = _ContractTool()
    runtime = _runtime(tool, decisions=recorded)
    data = HeadlessToolRunner(runtime).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert data["interaction_decisions"] == recorded
    runtime.dialog_manager.decisions.append({"dialog": "later", "choice": "yes", "reason": "after"})
    assert data["interaction_decisions"] == recorded


def test_interaction_decisions_empty_list_is_still_copied():
    data = _runner(_ContractTool()).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert data["interaction_decisions"] == []


def test_logs_truncated_copied_onto_payload_when_runtime_flag_set():
    runtime = _runtime(_ContractTool())
    runtime.logs_truncated = True
    data = HeadlessToolRunner(runtime).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert data["logs_truncated"] is True


def test_logs_truncated_omitted_when_buffer_did_not_overflow():
    data = _runner(_ContractTool()).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert "logs_truncated" not in data


def test_run_id_includes_microseconds_and_unique_suffix():
    runner = _runner(_ContractTool())
    first = runner.run_tool("contract_stub", {"target": {"mode": "selection"}})["run_id"]
    second = runner.run_tool("contract_stub", {"target": {"mode": "selection"}})["run_id"]
    assert first != second
    pattern = re.compile(r"^\d{8}-\d{6}-\d{6}-contract_stub-[0-9a-f]{6}$")
    assert pattern.match(first), first
    assert pattern.match(second), second


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("socket closed"),
        RuntimeError("Wwise API not connected"),
        ToolExecutionError("WAAPI connection lost", debug_message="connection reset"),
    ],
)
def test_connection_lost_maps_to_waapi_connect_failed(exc):
    def boom(params, context):
        raise exc

    tool = _ContractTool(run_impl=boom)
    with pytest.raises(AgentError) as caught:
        _runner(tool).run_tool("contract_stub", {"target": {"mode": "selection"}})
    error = caught.value
    assert error.code == "WAAPI_CONNECT_FAILED"
    assert error.exit_code == ExitCode.WAAPI_CONNECT_FAILED
    assert error.recoverable is True


def test_unrelated_exception_is_not_mapped_to_waapi_connect_failed():
    def boom(params, context):
        raise ValueError("bad row")

    tool = _ContractTool(run_impl=boom)
    with pytest.raises(ValueError, match="bad row"):
        _runner(tool).run_tool("contract_stub", {"target": {"mode": "selection"}})


def test_timeout_message_states_cooperative_is_cancelled():
    def wait_for_cancel(params, context):
        while not context.is_cancelled():
            time.sleep(0.005)
        return ToolResult(True, "late")

    tool = _ContractTool(run_impl=wait_for_cancel)
    with pytest.raises(AgentError) as caught:
        _runner(tool).run_tool(
            "contract_stub",
            {"target": {"mode": "selection"}, "timeout_sec": 0.05},
        )
    error = caught.value
    assert error.code == "TIMEOUT"
    assert error.exit_code == ExitCode.TIMEOUT
    assert "cooperative" in error.message.lower()
    assert "is_cancelled" in error.message


def test_filesystem_preflight_blocks_apply_before_run():
    tool = _FilesystemTool(can_fix=True)
    with pytest.raises(AgentError) as caught:
        _runner(tool).run_tool(
            "contract_stub",
            {"target": {"mode": "selection"}, "behavior": {"apply_fix": True}},
        )
    error = caught.value
    assert error.code == "PERMISSION_DENIED"
    assert error.exit_code == ExitCode.PERMISSION_DENIED
    assert tool.run_calls == []


def test_read_only_vcs_permission_is_checked_before_connecting():
    tool = _VcsTool(requires_wwise=True)
    runner = _runner(tool, policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False))
    runner.runtime.connect_waapi = lambda: pytest.fail("must check VCS permission before connecting")
    with pytest.raises(AgentError, match="--allow-vcs") as error:
        runner.run_tool("contract_stub", {"behavior": {"apply_fix": True}})
    assert error.value.exit_code == ExitCode.PERMISSION_DENIED
    assert not tool.run_calls

    allowed = _runner(_VcsTool(), policy=PermissionPolicy(allow_vcs=True, yes=True))
    assert allowed.run_tool("contract_stub", {})["success"]


def test_filesystem_preflight_allows_scan_without_apply():
    tool = _FilesystemTool()
    data = _runner(tool).run_tool("contract_stub", {"target": {"mode": "selection"}})
    assert data["success"] is True
    assert len(tool.run_calls) == 1


def test_filesystem_preflight_allows_apply_when_authorized():
    tool = _FilesystemTool(can_fix=True)
    policy = PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False, allow_write=True)
    data = _runner(tool, policy=policy).run_tool(
        "contract_stub",
        {"target": {"mode": "selection"}, "behavior": {"apply_fix": True}},
    )
    assert data["success"] is True
    assert len(tool.run_calls) == 1
    assert "apply_ignored" not in data
