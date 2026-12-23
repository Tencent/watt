"""P4 history is a read-only, single-Bank metadata query, isolated from comparison state."""
import json
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.core.bnk_unpack.engine import P4AssetDiffError, P4Client, P4CommandError, ScanCancelled
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool


DEPOT = "//depot/音频/Android/Game Scene.bnk"
PARAMS = dict(mode="history", compare_mode="revisions", vcs="p4", depot_file=DEPOT)
POLICY = PermissionPolicy(allow_vcs=True, yes=True)
META = dict(
    depotFile=DEPOT, rev0="9", change0="818", time0="1704067200", user0="alice", action0="delete",
    desc0="=pending\n\n... rev4 903\nbug=100 BUG=100 story = 200  修复\n",
    rev1="7", change1="768", time1="1704050000", user1="Bob", action1="edit", desc1="Debug=65",
    **{"how1,0": "merge from", "file1,0": "//other/file.bnk", "erev1,0": "#99"},
)


def _client(*records, **kw):
    text = "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
    runner = Mock(return_value=CompletedProcess([], 0, text, ""))
    return P4Client(runner=runner, **kw), runner


def test_filelog_queries_only_the_literal_requested_bank_and_keeps_multiline_descriptions():
    client, runner = _client(META, dict(META, depotFile="//previous/file.bnk"))
    rows = client.filelog(DEPOT, 2)
    assert [row["rev"] for row in rows] == [9, 7]
    assert rows[0] == dict(
        depot_file=DEPOT, rev=9, change=818, date="2024-01-01T00:00:00Z", action="delete",
        user="alice", description=META["desc0"].strip(), tapd="bug=100 story=200", selectable=False,
    )
    assert rows[1]["selectable"] and not rows[1]["tapd"]
    assert runner.call_count == 1
    assert runner.call_args.args[0] == ["p4", "-ztag", "-Mj", "filelog", "-l", "-m", "2", DEPOT]
    assert not runner.call_args.kwargs["shell"]


@pytest.mark.parametrize("action", ["move/delete", "purge", "archive", "unknown"])
def test_unavailable_changes_stay_visible_but_unselectable(action):
    client, _ = _client(dict(META, action1=action))
    row = client.filelog(DEPOT)[1]
    assert row["action"] == action and not row["selectable"]


@pytest.mark.parametrize("updates", [
    {"rev1": "9"}, {"rev1": "10"}, {"rev3": "6"}, {"rev1": "1.0"}, {"rev1": 2**31},
    {"change1": "0"}, {"time0": "never"}, {"time0": "999999999999"}, {"action0": None},
    {"desc0": ["test"]}, {"user1": ""}, {"depotFile": DEPOT.lower()},
])
def test_incomplete_and_ambiguous_histories_are_not_selectable(updates):
    client, _ = _client(dict(META, **updates))
    with pytest.raises(P4CommandError):
        client.filelog(DEPOT)


@pytest.mark.parametrize("records,limit", [
    ([], 3), ([META], 1), ([META, META], 3), ([META, {"severity": 3, "data": "not permitted"}], 3),
])
def test_rejects_missing_oversize_and_partial_responses(records, limit):
    client, _ = _client(*records)
    with pytest.raises(P4CommandError):
        client.filelog(DEPOT, limit)


@pytest.mark.parametrize("params", [
    dict(depot_file="C:/Game.bnk"), dict(depot_file="//root/../Game.bnk"), dict(depot_file="//root/.../A.bnk"),
    dict(depot_file=DEPOT+"#7"), dict(depot_file="//root/*/Game.bnk"), dict(depot_file="//root/Scene.wem"),
    dict(depot_file="//root/a%2f.bnk"), dict(depot_file="//root/a@5.bnk"), dict(depot_file="///test.bnk"),
    dict(history_limit=True), dict(history_limit=0), dict(history_limit=201), dict(history_limit="10"),
])
def test_invalid_inputs_rejected_before_any_p4_command(params):
    client, runner = _client(META)
    with pytest.raises(P4AssetDiffError):
        client.filelog(params.get("depot_file", DEPOT), params.get("history_limit", 50))
    runner.assert_not_called()
    assert not P4AssetDiffTool().validate_params({"tool_params": {**PARAMS, **params}})[0]


@pytest.mark.parametrize("change", [
    dict(vcs="git"), dict(compare_mode="workspace"), dict(base_rev=1), dict(target_rev=3),
    dict(wwise_project="old.wproj"), dict(p4_port="test:1666"), dict(mode="scan", history_limit=10),
])
def test_history_must_not_mix_with_workspace_or_pair_parameters(monkeypatch, change):
    tool = P4AssetDiffTool()
    monkeypatch.setattr(tool, "_resolve_scan_client", Mock(side_effect=AssertionError("No access")))
    result = tool.run({"tool_params": {**PARAMS, **change}}, SimpleNamespace(permission_policy=POLICY))
    assert not result.success


def test_cancelled_history_queries_do_not_run_or_yield_partial_results():
    client, runner = _client(META, is_cancelled=lambda: True)
    with pytest.raises(ScanCancelled):
        client.filelog(DEPOT)
    runner.assert_not_called()
    client, _ = _client(META, is_cancelled=Mock(side_effect=[False, True]))
    with pytest.raises(ScanCancelled):
        client.filelog(DEPOT)


@pytest.mark.parametrize("policy", [PermissionPolicy(allow_vcs=True), PermissionPolicy(yes=True), None])
def test_cli_history_needs_explicit_vcs_permission(monkeypatch, policy):
    tool = P4AssetDiffTool()
    monkeypatch.setattr(tool, "_resolve_scan_client", Mock(side_effect=AssertionError("No access")))
    with pytest.raises(AgentError, match="allow-vcs"):
        tool.run({"tool_params": PARAMS}, SimpleNamespace(permission_policy=policy))


def test_history_cli_has_safe_csv_and_never_runs_an_analysis(monkeypatch):
    tool = P4AssetDiffTool()
    client, runner = _client(META)
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *a, **kw: client)
    monkeypatch.setattr(tool, "_scan", Mock(side_effect=AssertionError("No scan")))
    context = SimpleNamespace(permission_policy=POLICY, artifacts=Mock())
    result = tool.run({"tool_params": PARAMS, "output": {"export_csv": True}}, context)
    assert result.success and result.items[1]["rev"] == 7
    assert runner.call_args.args[0][-2:] == ["50", DEPOT]
    assert dict(zip(result.headers, result.row_func(result.items[0]))) == result.items[0]
    artifact = context.artifacts.write_csv.call_args.kwargs
    row = artifact["row_func"](result.items[0])
    assert row[result.headers.index("description")].startswith("'=pending")
    assert artifact["filename_base"] == "P4BankHistory"


def test_gui_history_has_a_dedicated_sink_and_preserves_comparison_and_input_identity(monkeypatch):
    tool = P4AssetDiffTool()
    context = SimpleNamespace(interactive=True)
    client, runner = _client(META)
    results = []
    tool._last_rows = previous = [{"asset": "previous.bnk"}]
    tool._history_sink = results.append
    tool._results_sink = Mock(side_effect=AssertionError("Do not replace comparisons"))

    def resolve(params, **kwargs):
        params.update(p4_port="other:1666", p4_client="discovered")
        return client

    monkeypatch.setattr(tool, "_resolve_scan_client", resolve)
    fields = dict(PARAMS, history_limit="10")
    result = tool.run({"tool_params": fields}, context)
    assert result.success
    assert results[0] == dict(rows=result.items, depot_file=DEPOT, p4_port="", p4_workspace="", p4_client="",
                              history_limit=10, success=True, message=result.message)
    runner.return_value = CompletedProcess([], 1, "", "P4 failure")
    for invalid in (fields, dict(fields, history_limit=999)):
        result = tool.run({"tool_params": invalid}, context)
        assert not result.success and not results[-1]["success"] and not results[-1]["rows"]
    assert tool._last_rows is previous and runner.call_count == 2


def test_history_through_cli_offline_runner(monkeypatch, tmp_path):
    from watt.agent import cli
    from watt.agent.runtime import AgentRuntime

    def unexpected(*args, **kwargs):
        pytest.fail("History queried Wwise")

    client, runner = _client(META)
    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    monkeypatch.setattr(P4AssetDiffTool, "_resolve_scan_client", lambda *args, **kw: client)
    args = cli.build_parser().parse_args([
        "tools", "run", "p4_asset_diff", "--params-json", json.dumps({"tool_params": PARAMS}),
        "--artifact-dir", str(tmp_path), "--allow-vcs", "--yes",
    ])
    code, payload = cli._run(args)
    assert code == 0, payload
    assert [row["rev"] for row in payload["items"]] == [9, 7]
    assert runner.call_count == 1
