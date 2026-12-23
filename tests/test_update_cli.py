"""CLI update consent, target binding, cache notices and JSON transport. No network or installer."""
import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

import watt.core
from watt.agent import cli
from watt.agent.errors import ExitCode
from watt.version import VERSION

from .test_cli_bank_preview import _bank, _params


BUILD = "202701020930"
AVAILABLE = {"ok": True, "status": "available", "current_version": "v0.5.1",
             "latest_version": "v0.5.2", "build_id": BUILD, "notes": "体验改进"}


@pytest.fixture
def updates(monkeypatch):
    stub = ModuleType("watt.core.updates")
    stub.automatic_notice = Mock(return_value=AVAILABLE)
    stub.check_update = Mock(return_value=AVAILABLE)
    stub.check_target = Mock(return_value=AVAILABLE)
    stub.request_install = Mock(return_value={"ok": True, "status": "pending", "build_id": BUILD})
    stub.update_status = Mock(return_value={"ok": True, "status": "installed", "build_id": BUILD})
    monkeypatch.setattr(watt.core, "updates", stub, raising=False)
    monkeypatch.setitem(sys.modules, "watt.core.updates", stub)
    return stub


def invoke(capfd, *args, expected=ExitCode.SUCCESS):
    code = cli.main(list(args))
    result = json.loads(capfd.readouterr().out)
    assert code == result["exit_code"] == expected, result
    assert result["ok"] is (expected == ExitCode.SUCCESS)
    return result


def test_background_refresh_does_not_claim_the_foreground_console(monkeypatch):
    from watt import app_main

    attach = Mock()
    dispatch = Mock(return_value=0)
    monkeypatch.setattr(cli, "attach_console_for_cli", attach)
    monkeypatch.setattr(cli, "configure_cli_stdio", Mock())
    monkeypatch.setattr(cli, "main", dispatch)
    monkeypatch.setattr(sys, "argv", ["WATT.exe", "update", "--refresh-cache"])
    assert app_main.main() == 0
    dispatch.assert_called_once_with(["update", "--refresh-cache"])
    attach.assert_not_called()
    monkeypatch.setattr(sys, "argv", ["WATT.exe", "update", "--check"])
    assert app_main.main() == 0
    attach.assert_called_once_with()


def test_private_worker_only_runs_from_packaged_entry(monkeypatch, updates):
    from watt import app_main

    updates.worker_main = Mock(return_value=7)
    normal = Mock(return_value=2)
    monkeypatch.setattr(app_main, "_run_cli", normal)
    args = ["--internal-update-worker", "target", "ticket"]
    monkeypatch.setattr(sys, "argv", ["WATT.exe", *args])
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert app_main.main() == 2
    normal.assert_called_once_with(args)
    updates.worker_main.assert_not_called()
    monkeypatch.setattr(sys, "frozen", True)
    assert app_main.main() == 7
    updates.worker_main.assert_called_once_with(args[1:])
    normal.assert_called_once()


@pytest.mark.parametrize("option", ["--check", "--refresh-cache"])
def test_explicit_check_and_cache_refresh_never_start_another_refresh(capfd, tmp_path, updates, option):
    destination = tmp_path / "版本 回包.json"
    result = invoke(capfd, "update", option, "--result-file", str(destination))
    updates.check_update.assert_called_once_with(force=option == "--check")
    assert result["command"] == "update" and "update" not in result
    assert result["status"] == "available" and result["build_id"] == BUILD
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    updates.automatic_notice.assert_not_called()
    updates.request_install.assert_not_called()


@pytest.mark.parametrize("args,expected", [
    (["--install"], ExitCode.PERMISSION_DENIED),
    (["--install", "--yes"], ExitCode.PERMISSION_DENIED),
    (["--install", "--build-id", BUILD], ExitCode.PERMISSION_DENIED),
    (["--install", "--yes", "--build-id", ""], ExitCode.PARAM_ERROR),
    (["--install", "--yes", "--build-id", BUILD, "--build-id", "other"], ExitCode.PARAM_ERROR),
    (["--check", "--yes"], ExitCode.PARAM_ERROR),
    (["--status", "--build-id", BUILD], ExitCode.PARAM_ERROR),
    (["--status", "--target-dir", "old"], ExitCode.PARAM_ERROR),
    (["--refresh-cache", "--target-dir", "old"], ExitCode.PARAM_ERROR),
    (["--check", "--target-dir", "  "], ExitCode.PARAM_ERROR),
    (["--check", "--target-dir", "old", "--target-dir", "other"], ExitCode.PARAM_ERROR),
])
def test_ambiguous_or_unconfirmed_requests_never_dispatch(capfd, updates, args, expected):
    result = invoke(capfd, "update", *args, expected=expected)
    assert result["error"]["code"] == expected.name
    for action in (updates.automatic_notice, updates.check_update, updates.request_install,
                   updates.check_target, updates.update_status):
        action.assert_not_called()


@pytest.mark.parametrize("args", [["--install", "--y", "--build-id", BUILD], ["--check", "--install"], []])
def test_no_abbreviated_authorization_or_ambiguous_mode(capfd, updates, args):
    with pytest.raises(SystemExit) as caught:
        cli.main(["update", *args])
    assert caught.value.code == ExitCode.PARAM_ERROR
    assert json.loads(capfd.readouterr().out)["error"]["code"] == "PARAM_ERROR"
    updates.request_install.assert_not_called()


def test_install_uses_exact_confirmed_id_and_requires_status_check(capfd, updates, tmp_path):
    destination = tmp_path / "install.json"
    args = ["update", "--install", "--yes", "--build-id", BUILD, "--result-file", str(destination)]
    result = invoke(capfd, *args)
    assert result["status"] == "pending" and result["build_id"] == BUILD
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    invoke(capfd, *args, expected=ExitCode.PARAM_ERROR)
    updates.request_install.assert_called_once_with(BUILD, confirmed=True)
    assert invoke(capfd, "update", "--status")["status"] == "installed"
    updates.update_status.assert_called_once_with()
    updates.check_update.assert_not_called()
    updates.automatic_notice.assert_not_called()


@pytest.mark.parametrize("status", ["installed", "rolled_back", "error"])
def test_first_upgrade_preserves_exact_older_install_directory(capfd, updates, tmp_path, status):
    target = str(tmp_path / "旧版本 WATT")
    checked = invoke(capfd, "update", "--check", "--target-dir", target)
    assert checked["build_id"] == BUILD
    updates.check_target.assert_called_once_with(target)
    ok = status == "installed"
    updates.request_install.return_value = {"ok": ok, "status": status, "build_id": BUILD}
    result = invoke(capfd, "update", "--install", "--target-dir", target, "--yes", "--build-id", BUILD,
                    expected=ExitCode.SUCCESS if ok else ExitCode.TOOL_FAILED)
    updates.request_install.assert_called_once_with(BUILD, confirmed=True, target_dir=target)
    assert result["status"] == status and result["build_id"] == BUILD
    updates.check_update.assert_not_called()
    updates.automatic_notice.assert_not_called()


def test_stale_install_failure_preserves_status_with_no_automatic_retry(capfd, tmp_path, updates):
    updates.request_install.return_value = {"ok": False, "status": "error", "message": "build changed"}
    destination = tmp_path / "stale.json"
    result = invoke(capfd, "update", "--install", "--yes", "--build-id", "old",
                    "--result-file", str(destination), expected=ExitCode.TOOL_FAILED)
    updates.request_install.assert_called_once_with("old", confirmed=True)
    assert result["status"] == "error" and result["error"]["message"] == "build changed"
    assert not result["error"]["recoverable"]
    assert json.loads(destination.read_text(encoding="utf-8")) == result
    updates.automatic_notice.assert_not_called()


def test_successful_json_commands_can_show_notices_without_waiting_for_a_check(capfd, tmp_path, updates):
    bank = _bank(tmp_path / "海港.bnk", 731)
    reply = tmp_path / "reply.json"
    for args in (["--json"], ["guide", "--json"], ["tools", "list", "--compact"],
                 ["tools", "describe", "find_bank", "--compact"]):
        assert invoke(capfd, *args)["update"] == AVAILABLE
    result = invoke(capfd, "tools", "run", "file_drop_detect", "--params-json", json.dumps(_params([bank])),
                    "--result-file", str(reply))
    assert result["plan"]["coverage"][0]["header"]["BankId"] == 731
    assert json.loads(reply.read_text(encoding="utf-8"))["update"] == result["update"] == AVAILABLE
    assert updates.automatic_notice.call_count == 5
    updates.check_update.assert_not_called()
    updates.request_install.assert_not_called()


@pytest.mark.parametrize("notice", [None, {"ok": True, "status": "current"}, {"ok": False, "status": "offline"},
                                    {**AVAILABLE, "notes": {1, 2}}, OSError("cache unavailable")])
def test_bad_cache_or_no_update_keeps_original_success(capfd, updates, notice):
    def read_cache():
        print("background diagnostic")
        if isinstance(notice, Exception):
            raise notice
        return notice

    updates.automatic_notice.side_effect = read_cache
    result = invoke(capfd, "tools", "describe", "check_volume", "--compact")
    assert result["tool_id"] == "check_volume" and "update" not in result
    assert "update" not in invoke(capfd, "--json")
    updates.check_update.assert_not_called()


def test_text_help_version_guide_and_errors_exclude_notices(capfd, updates):
    assert cli.main(["--version"]) == 0
    assert capfd.readouterr().out.strip() == VERSION
    for args in (["guide"], ["--help"]):
        assert cli.main(args) == 0
        assert "WATT" in capfd.readouterr().out
    with pytest.raises(SystemExit) as help_exit:
        cli.main(["update", "--help"])
    assert help_exit.value.code == 0
    text = capfd.readouterr().out
    assert "--refresh-cache" not in text and "--build-id" in text
    failure = invoke(capfd, "tools", "run", "find_bank", "--params-json", "{", expected=ExitCode.PARAM_ERROR)
    assert "update" not in failure
    updates.automatic_notice.assert_not_called()
