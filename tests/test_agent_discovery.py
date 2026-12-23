"""Discovery should lead to the same task and permissions on every CLI surface."""
from contextlib import closing
import csv
import json
import os
from pathlib import Path

import pytest

from watt.agent import cli
from watt.agent.errors import ExitCode
from watt.agent.guidance import EVIDENCE, TASKS, describe_task, explain_failure
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime

from .test_cli_bank_preview import _bank, _params
from .test_export_list_inclusions import project as export_project


STANDALONE = {"file_drop_detect", "bank_consistency_scan", "p4_asset_diff"}


def test_installed_skill_uses_single_commands_with_exact_path_and_result_files(tmp_path):
    from watt.agent.integrate import render_managed_skill

    path = tmp_path / "Audio $Lab's Tools" / "WATT.exe"
    guide, _ = cli.load_compact_guide()
    installed = render_managed_skill(guide, executable_path=path)
    literal = str(path).replace("'", "''")
    lines = [line for line in installed.splitlines() if line.startswith("& ")]
    assert len(lines) == 3
    for action in ("list", "describe", "run"):
        command, = [line for line in lines if line.startswith(f"& '{literal}' tools {action} ")]
        assert " --result-file " in command
        assert "$exe" not in command and "|" not in command
    for action in ("check", "install", "status"):
        assert f"& '{literal}' update --{action} " in installed
    assert "--install --yes --build-id ID --result-file" in installed
    assert "& 'WATT.exe' " not in installed


def _invoke(capfd, *args, expected=ExitCode.SUCCESS):
    code = cli.main(list(args))
    raw = capfd.readouterr().out
    result = json.loads(raw)
    assert code == result["exit_code"] == expected, result
    assert result["ok"] is (expected == ExitCode.SUCCESS)
    if "--compact" in args:
        assert len(raw.splitlines()) == 1
    return result


def test_discovery_routes_match_across_list_overview_and_describe(tmp_path, capfd):
    overview = {row["tool_id"]: row for row in _invoke(capfd, "--json")["tools"]}
    short = {row["tool_id"]: row for row in _invoke(capfd, "tools", "list", "--compact")["tools"]}
    with closing(AgentRuntime(connect_waapi=False, artifact_dir=tmp_path)) as runtime:
        runner = HeadlessToolRunner(runtime)
        full = {row["tool_id"]: row for row in runner.list_tools() if row["source"] == "builtin"}
        assert len(full) == 23
        assert full.keys() == TASKS.keys() == EVIDENCE.keys()
        for key, row in full.items():
            detail = runner.describe_tool(key)
            brief = runner.describe_tool(key, compact=True)
            guidance = detail["guidance"]
            assert guidance == brief["guidance"]
            assert all(guidance[field].strip() for field in ("use", "route", "avoid", "verify")), key
            assert guidance["verify"] == EVIDENCE[key]
            assert row["task"] == short[key]["task"] == overview[key]["task"] == guidance["use"]
            assert "guidance" not in short[key] and "examples" not in short[key]
            expected = ["waapi", "wwu"]
            if key in STANDALONE:
                expected = ["standalone"]
            elif key == "auto_group_sfx":
                expected = ["waapi"]
            elif key == "sound_position_preview":
                expected = []
            for surface in (row, short[key], overview[key], detail, brief):
                assert surface["backends"] == expected, key
                assert surface["cli_supported"] is bool(expected), key
            actions = detail["action_contract"]["actions"]
            assert {action["backend"] for action in actions} == set(expected), key
            assert len(brief["actions"]) == len(actions)
            for action, summary in zip(actions, brief["actions"]):
                for field in ("name", "backend", "operation", "selector", "scope", "requires_wwise", "flags", "effects"):
                    assert action[field] == summary[field], (key, field)
                assert action.get("approval", {}) == summary.get("approval", {})
                if action["backend"] in {"standalone", "wwu"}:
                    assert not action["requires_wwise"], key


def test_wrong_bank_route_reports_standalone_alternative_without_running_it(capfd, tmp_path):
    bad = {"behavior": {"backend": "wwu"}, "tool_params": {"bank_file": "Weather.bnk"}}
    result = _invoke(capfd, "tools", "run", "find_bank", "--params-json", json.dumps(bad),
                     "--artifact-dir", str(tmp_path), expected=ExitCode.PARAM_ERROR)
    error = result["error"]
    assert error["code"] == "PARAM_ERROR" and "project_file" in error["message"]
    alternative = error["guidance"]["alternative"]
    assert alternative["tool_id"] == "file_drop_detect"
    assert alternative["params"]["tool_params"]["mode"] == "bank_preview"
    _invoke(capfd, "tools", "describe", alternative["tool_id"], "--compact",
            "--params-json", json.dumps(alternative["params"]))
    assert "behavior" not in alternative["params"]
    assert result["tool_id"] == "find_bank" and "run_id" not in result


def test_guidance_preserves_failures_and_respects_scope():
    for key in TASKS:
        payload = {"error": {"code": "TOOL_FAILED", "recoverable": True, "message": "failed"}}
        explain_failure(payload, key)
        assert payload["error"]["message"] == "failed"
        advice = payload["error"]["guidance"]
        assert advice["route"] == TASKS[key]["route"]
        assert advice["avoid"] == TASKS[key]["avoid"]
        assert ("alternative" in advice) == (key == "find_bank")
    assert describe_task("user_plugin") == {}
    for key, code, recoverable in (
        ("user_plugin", "PARAM_ERROR", True),
        ("find_bank", "PARAM_ERROR", False),
        ("find_bank", "PERMISSION_DENIED", True),
    ):
        payload = {"error": {"code": code, "recoverable": recoverable}}
        explain_failure(payload, key)
        assert "guidance" not in payload["error"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_utf8_params_accept_non_ascii_paths_and_keep_duplicate_key_protection(capfd, tmp_path, encoding):
    request = tmp_path / "检查 参数.json"
    params = {"tool_params": {"mode": "bank_preview", "file_paths": ["测试 目录/天气.bnk"]}}
    request.write_text(json.dumps(params, ensure_ascii=False), encoding=encoding)
    args = ["tools", "describe", "file_drop_detect", "--compact", "--params", str(request)]
    assert cli.load_params(cli.build_parser().parse_args(args)) == params
    action = _invoke(capfd, *args)["resolved"]
    assert action["name"] == "bank_preview" and action["backend"] == "standalone"
    request.write_text('{"tool_params":{"mode":"bank_preview","mode":"single"}}', encoding=encoding)
    result = _invoke(capfd, *args, expected=ExitCode.PARAM_ERROR)
    assert "Duplicate parameter" in result["error"]["message"]


def test_bad_inline_json_suggests_file_and_apply_never_prompts_for_rerouting(capfd):
    args = ["tools", "run", "find_bank", "--params-json", "{tool_params: {}}"]
    error = _invoke(capfd, *args, expected=ExitCode.PARAM_ERROR)["error"]
    assert "--params request.json" in error["hint"]
    assert "guidance" in error
    applied = _invoke(capfd, *args, "--apply", expected=ExitCode.PARAM_ERROR)["error"]
    assert "guidance" not in applied


@pytest.mark.parametrize("command", ["list", "describe", "run"])
def test_result_file_matches_stdout_for_discovery_and_real_preview(command, tmp_path, capfd):
    bank = _bank(tmp_path / "海港 音频.bnk", 713)
    request = tmp_path / "检查 参数.json"
    request.write_text(json.dumps(_params([bank]), ensure_ascii=False), encoding="utf-8-sig")
    destination = tmp_path / "完整 结果.json"
    args = ["tools", command, "--result-file", str(destination)]
    if command != "list":
        args.extend(["file_drop_detect", "--params", str(request)])
    if command != "run":
        args.append("--compact")
    else:
        args.extend(["--artifact-dir", str(tmp_path / "reports")])
    result = _invoke(capfd, *args)
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    assert len(destination.read_text(encoding="utf-8").splitlines()) > 1
    if command == "run":
        assert result["review_hint"] == EVIDENCE["file_drop_detect"]
        assert result["dry_run"] and result["plan"]["coverage"][0]["header"]["BankId"] == 713
    elif command == "describe":
        assert result["guidance"]["verify"] == EVIDENCE["file_drop_detect"]
        assert result["resolved"]["name"] == "bank_preview"
    else:
        assert {tool["tool_id"] for tool in result["tools"]} >= TASKS.keys()


@pytest.mark.parametrize("location", ["reply", "flag", "request"])
def test_report_beside_reply_with_explicit_overrides_and_no_pruning(tmp_path, capfd, location, export_project):
    destination = tmp_path / "回包.json"
    expected = tmp_path if location == "reply" else tmp_path / location
    expected.mkdir(exist_ok=True)
    previous = expected / "old user document.csv"
    previous.write_bytes(b"keep")
    os.utime(previous, (1000, 1000))
    request = {
        "behavior": {"backend": "wwu"},
        "target": {"mode": "project"},
        "tool_params": {"project_file": str(export_project), "export_type": "events", "format": "csv"},
    }
    if location == "request":
        request["output"] = {"artifact_dir": str(expected)}
    flags = ["--artifact-dir", str(tmp_path / "flag")] if location != "reply" else []
    result = _invoke(capfd, "tools", "run", "export_list", "--params-json", json.dumps(request),
                     "--result-file", str(destination), *flags)
    report, = [Path(a["path"]) for a in result["artifacts"] if a["type"] == "csv"]
    assert report.parent == expected and previous.read_bytes() == b"keep"
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    with report.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    headers = result["headers"]
    assert rows == [headers, *[[item[h] for h in headers] for item in result["items"]]]
    assert len(rows) > 1


@pytest.mark.parametrize("malformed", [False, True])
def test_result_file_contains_error_and_guidance_even_when_tool_fails(tmp_path, capfd, malformed):
    destination = tmp_path / "失败.json"
    request = "{" if malformed else json.dumps(_params([tmp_path / "absent.bnk"]))
    code = ExitCode.PARAM_ERROR if malformed else ExitCode.TOOL_FAILED
    result = _invoke(capfd, "tools", "run", "file_drop_detect", "--params-json", request,
                     "--result-file", str(destination), "--artifact-dir", str(tmp_path), expected=code)
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    assert result["error"]["guidance"]["route"] == TASKS["file_drop_detect"]["route"]
    assert "review_hint" not in result


@pytest.mark.parametrize("name", ["existing.json", "same-as-request.json", "unsafe.txt", "missing/parent.json",
                                  "stream:alias.json"])
def test_result_file_refused_before_dispatch_and_never_overwritten(name, tmp_path, capfd, monkeypatch):
    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("An invalid output path must prevent dispatch, even with --apply")

    monkeypatch.setattr(cli, "_run", unexpected_dispatch)
    request = tmp_path / "same-as-request.json"
    request.write_bytes(b"{}")
    original = tmp_path / "existing.json"
    original.write_bytes(b"previous evidence")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    result = _invoke(capfd, "tools", "run", "property_copy", "--apply", "--params", str(request),
                     "--result-file", str(tmp_path / name), expected=ExitCode.PARAM_ERROR)
    assert "--result-file" in result["error"]["message"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
