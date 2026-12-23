from types import SimpleNamespace

import pytest

from watt.agent.cli import apply_run_options, build_parser, load_params
from watt.agent.errors import AgentError
from watt.agent.request_validation import validate_scope
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tests.test_volume_waapi_readback import Faders


@pytest.mark.parametrize("flags,behavior", [
    (["--dry-run", "--apply"], {}), (["--apply", "--dry-run"], {}),
    (["--dry-run", "--no-dry-run"], {}), (["--no-dry-run", "--dry-run"], {}),
    (["--dry-run", "--yes", "--allow-write"], {"apply_fix": True, "dry_run": False}),
    (["--dry-run", "--yes", "--allow-filesystem"], {"apply_fix": True}),
])
def test_explicit_dry_run_can_never_authorize_writes(flags, behavior):
    args = build_parser().parse_args(["tools", "run", "check_volume", *flags])
    with pytest.raises(AgentError, match="PARAM_ERROR"):
        apply_run_options(args, {"behavior": behavior})


@pytest.mark.parametrize("target", [{"mode": "selection"}, {"mode": "ids", "ids": ["A"]},
                                    {"mode": "project", "root": "small branch"}])
def test_unreferenced_moves_reject_partial_targets_and_dry_run_before_connection(target):
    from watt.tools.scan_unreferenced.tool import ScanUnreferencedTool
    manager = SimpleNamespace(create_execution_tool=lambda _: ScanUnreferencedTool())
    parser = build_parser()
    for flags, scope in ((["--apply"], target), (["--allow-filesystem", "--yes"], {"mode": "project"})):
        args = parser.parse_args(["tools", "run", "scan_unreferenced", *flags])
        policy, params, _ = apply_run_options(args, {"target": scope, "behavior": {"apply_fix": True}})
        runner = HeadlessToolRunner(SimpleNamespace(manager=manager, permission_policy=policy))
        if policy.dry_run:
            assert not policy.can_write_files()
        with pytest.raises(AgentError, match="PARAM_ERROR|PERMISSION_DENIED"):
            runner.run_tool("scan_unreferenced", params, acquire_waapi_lock=lambda: pytest.fail("connected"))


@pytest.mark.parametrize("payload", [
    "", '{"behavior": {"selected_ids":["A"]}, "behavior":{}}',
    '{"target":{"mode":"ids","ids":["A"],"ids":["B"]}}',
])
def test_ambiguous_or_empty_params_do_not_fall_back_to_defaults(tmp_path, payload):
    file = tmp_path / "request.json"
    file.write_text(payload, encoding="utf8")
    for args in (SimpleNamespace(params=file), SimpleNamespace(params_json=payload)):
        with pytest.raises(AgentError, match="PARAM_ERROR"):
            load_params(args)


@pytest.mark.parametrize("bad", [
    {"behavior": []}, {"behavior": None}, {"behavior": {"apply_fix": "false"}},
    {"behavior": {"dry_run": 0}}, {"tool_params": None}, {"output": []}, {"target": False},
    {"selected_ids": ["A"]}, {"tool_params": {"selected_ids": ["A"]}},
    {"output": {"selected_ids": ["A"]}}, {"target": {"selected_ids": ["A"]}},
    {"behavior": {"selected_id": ["A"]}}, {"behavior": {"selected_ids": ["A", "A"]}},
    {"behavior": {"selected_ids": ["A", "{a}"]}}, {"tool_params": {"check_childreN": False}},
    {"target": {"ids": ["A"]}}, {"target": {"mode": "project", "ids": ["A"]}},
    {"target": {"mode": "ids", "ids": []}}, {"target": {"mode": "ids", "ids": [None]}},
    {"target": {"mode": "paths", "paths": "X"}}, {"target": {"mode": "project", "root": ""}},
    {"target": {"mode": "waql", "waql": "x", "query": "y"}},
])
@pytest.mark.parametrize("apply", [True, False])
def test_cli_invalid_selection_rejected_before_connect(bad, apply):
    faders = Faders(2)
    manager = SimpleNamespace(create_execution_tool=lambda _: faders.tool)
    runner = HeadlessToolRunner(SimpleNamespace(manager=manager))
    with pytest.raises(AgentError, match="PARAM_ERROR"):
        _, params, _ = apply_run_options(SimpleNamespace(apply=apply), bad)
        runner.run_tool("check_volume", params, acquire_waapi_lock=lambda: pytest.fail("connected"))
    assert not faders.reads and not faders.writes


def test_builtin_examples_and_selection_contract():
    runtime = AgentRuntime(connect_waapi=False)
    try:
        tools = HeadlessToolRunner(runtime).list_tools()
        assert any(t["tool_id"] == "check_volume" for t in tools)
        for entry in tools:
            if not entry["cli_supported"]:
                continue
            name = entry["tool_id"]
            tool = runtime.manager.create_execution_tool(name)
            validate_scope(tool, entry["cli_capabilities"]["usage_example"])
            picked = {"behavior": {"selected_ids": ["A"]}}
            if name in ("check_volume", "smart_review_suite"):
                validate_scope(tool, picked)
            else:
                with pytest.raises(AgentError, match="selected_ids"):
                    validate_scope(tool, picked)
    finally:
        runtime.close()
