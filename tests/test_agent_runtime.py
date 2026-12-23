# -*- coding: utf-8 -*-
"""Package C: AgentRuntime logs/artifacts/i18n and HeadlessDialogManager decisions."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.dialogs import HeadlessDialogManager
from watt.agent.errors import AgentError, ExitCode
from watt.agent.runtime import LOG_HEAD_KEEP, LOG_TAIL_KEEP, AgentRuntime
from watt.core.app_paths import get_user_data_dir


@pytest.fixture
def runtime(tmp_path):
    rt = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    try:
        yield rt
    finally:
        rt.close()


def _assert_decision(record: dict, dialog: str, choice: str) -> None:
    assert set(record) == {"dialog", "choice", "reason"}
    assert record["dialog"] == dialog
    assert record["choice"] == choice
    assert isinstance(record["reason"], str) and record["reason"]


def test_log_api_appends(runtime):
    assert runtime.logs_truncated is False
    runtime.log("hello")
    assert runtime.logs[-1] == "hello"


@pytest.mark.parametrize("value", ["", " ", "0", "65536", "19181 ", "+1", "1e3", "81_80", "８０", "1" * 5000])
def test_invalid_cli_port_cannot_fall_back_to_discovery(runtime, monkeypatch, value):
    monkeypatch.setenv("WATT_WAAPI_PORT", value)
    with pytest.raises(AgentError) as exc:
        runtime.connect_waapi()
    assert exc.value.exit_code == ExitCode.PARAM_ERROR and "WATT_WAAPI_PORT" in exc.value.message
    assert runtime.connection_manager is None


@pytest.mark.parametrize("port", [1, 19181, 65535])
def test_cli_port_limits_all_connection_attempts_to_one_endpoint(runtime, monkeypatch, port):
    from watt.core.wapi import discovery

    monkeypatch.setenv("WATT_WAAPI_PORT", str(port))
    probes = []
    monkeypatch.setattr(discovery, "wwise_listen_ports", lambda: pytest.fail("Auto discovery was not requested"))
    monkeypatch.setattr(discovery, "tcp_open", lambda host, number: probes.append((host, number)) or False)
    runtime.connect_timeout = 0.1
    assert not runtime.connect_waapi()
    assert probes and set(probes) == {("127.0.0.1", port)}


def test_cli_port_is_optional_and_only_used_when_connecting(runtime, monkeypatch):
    monkeypatch.delenv("WATT_WAAPI_PORT", raising=False)
    assert runtime._ensure_connection_manager().preferred_port is None


def test_cli_and_web_contexts_follow_the_active_connection(runtime, monkeypatch):
    from watt.webui.runtime import WebRuntime

    monkeypatch.setattr("watt.webui.runtime.load_settings", lambda: {"lang": "en"})
    monkeypatch.setattr("watt.webui.runtime.NotificationConfigManager", Mock)
    web = WebRuntime()
    for host in (runtime, web):
        assert host.context.connection_client is None
        assert host.context.project_name == "Wwise"
        assert host.context.wwise_version == ""
        assert host.context.get_property_name("IsZeroLatency") == "IsZeroLatency"

    for year, expected_property in (("2017", "IsZeroLantency"), ("2022", "IsZeroLatency")):
        capabilities = object()
        client = Mock()
        client.call.return_value = {"year": year}
        connection = SimpleNamespace(
            client=client, current_project_name=f"Test{year}", current_project_file_path=f"{year}.wproj",
            wwise_version_year=year, get_capabilities=lambda: capabilities, handle_connection_lost=Mock(),
            shutdown=lambda: None,
        )
        for host in (runtime, web):
            host.connection_manager = connection
            ctx = host.context
            assert ctx.wwise_version == year
            assert ctx.get_property_name("IsZeroLatency") == expected_property
            assert ctx.get_property_name("CustomPluginProperty") == "CustomPluginProperty"
            assert ctx.project_name == connection.current_project_name
            assert ctx.project_file_path == connection.current_project_file_path
            assert ctx.capabilities is capabilities
            assert ctx.connection_client.call("ak.wwise.core.getInfo") == {"year": year}
            ctx.connection_lost_handler("test")
        assert connection.handle_connection_lost.call_count == 2
        assert web.context.connection_client is client
        with pytest.raises(AgentError) as error:
            runtime.context.connection_client.call("ak.wwise.core.object.setProperty")
        assert error.value.code == "PERMISSION_DENIED"

    assert runtime.context.artifact_manager is runtime.artifacts
    assert runtime.context.target_resolver is runtime.target_resolver
    web.auto_fix = web.output_all = True
    assert web.context.auto_fix and web.context.output_all


def test_logs_keep_first_500_and_last_1500(runtime):
    total = LOG_HEAD_KEEP + LOG_TAIL_KEEP + 500
    for index in range(total):
        runtime.log(f"n{index}")
    assert runtime.logs_truncated is True
    assert len(runtime.logs) == LOG_HEAD_KEEP + LOG_TAIL_KEEP
    assert runtime.logs[:LOG_HEAD_KEEP] == [f"n{i}" for i in range(LOG_HEAD_KEEP)]
    dropped_until = total - LOG_TAIL_KEEP
    assert runtime.logs[-LOG_TAIL_KEEP:] == [f"n{i}" for i in range(dropped_until, total)]


def test_logs_not_truncated_at_capacity(runtime):
    for index in range(LOG_HEAD_KEEP + LOG_TAIL_KEEP):
        runtime.log(f"m{index}")
    assert runtime.logs_truncated is False
    assert len(runtime.logs) == LOG_HEAD_KEEP + LOG_TAIL_KEEP
    runtime.log("overflow")
    assert runtime.logs_truncated is True
    assert runtime.logs[0] == "m0"
    assert runtime.logs[LOG_HEAD_KEEP - 1] == f"m{LOG_HEAD_KEEP - 1}"
    assert runtime.logs[-1] == "overflow"


def test_default_artifact_dir_is_user_data_agent_artifacts(monkeypatch, tmp_path):
    data_dir = tmp_path / "user-data"
    data_dir.mkdir()
    monkeypatch.setattr("watt.agent.runtime.get_user_data_dir", lambda: data_dir)
    runtime = AgentRuntime(connect_waapi=False)
    try:
        assert runtime.artifacts.base_dir == data_dir / "agent_artifacts"
    finally:
        runtime.close()


def test_default_artifact_dir_matches_app_paths():
    runtime = AgentRuntime(connect_waapi=False)
    try:
        assert runtime.artifacts.base_dir == get_user_data_dir() / "agent_artifacts"
    finally:
        runtime.close()


def test_explicit_artifact_dir_wins(tmp_path):
    custom = tmp_path / "custom-artifacts"
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=custom)
    try:
        assert runtime.artifacts.base_dir == custom
    finally:
        runtime.close()


def test_tool_context_execution_mode_is_cli(runtime):
    assert runtime.context.execution_mode == "cli"
    assert runtime.context.headless is True


def test_translate_returns_human_text_not_raw_key(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.agent.runtime._detect_cli_language", lambda: "en")
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    try:
        text = runtime.translate("btn_confirm")
        assert text == "OK"
        assert text != "btn_confirm"
    finally:
        runtime.close()


def test_translate_zh_returns_human_text(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.agent.runtime._detect_cli_language", lambda: "zh")
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    try:
        assert runtime.translate("btn_confirm") == "确认"
    finally:
        runtime.close()


def test_runtime_init_survives_i18n_set_language_failure(tmp_path, monkeypatch):
    def boom(_lang):
        raise RuntimeError("i18n unavailable")

    monkeypatch.setattr("watt.i18n.set_language", boom)
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    try:
        assert runtime.context.execution_mode == "cli"
    finally:
        runtime.close()


def test_translate_falls_back_to_key_when_i18n_fails(runtime, monkeypatch):
    def boom(_key, *args, **kwargs):
        raise RuntimeError("i18n down")

    monkeypatch.setattr("watt.i18n.get_text", boom)
    assert runtime.translate("btn_confirm") == "btn_confirm"


def test_confirm_dialog_records_cancel():
    mgr = HeadlessDialogManager()
    assert mgr.show_confirm_dialog("Title", "Body") is False
    assert len(mgr.decisions) == 1
    _assert_decision(mgr.decisions[0], "confirm", "cancel")


def test_fix_or_export_records_fix_when_apply_fix():
    mgr = HeadlessDialogManager(apply_fix=True)
    assert mgr.show_fix_or_export_dialog() == "fix"
    _assert_decision(mgr.decisions[0], "fix_or_export", "fix")


def test_fix_or_export_records_export_when_auto_export():
    mgr = HeadlessDialogManager(auto_export=True, apply_fix=False)
    assert mgr.show_fix_or_export_dialog() == "export"
    _assert_decision(mgr.decisions[0], "fix_or_export", "export")


def test_fix_or_export_records_interaction_required():
    mgr = HeadlessDialogManager(auto_export=False, apply_fix=False)
    with pytest.raises(AgentError) as excinfo:
        mgr.show_fix_or_export_dialog()
    assert excinfo.value.code == "INTERACTION_REQUIRED"
    assert excinfo.value.exit_code == ExitCode.INTERACTION_REQUIRED
    _assert_decision(mgr.decisions[0], "fix_or_export", "interaction_required")


def test_csv_export_records_artifact(tmp_path):
    from watt.agent.artifacts import ArtifactManager

    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(ArtifactManager(tmp_path))
    saved = []
    mgr.show_csv_export_dialog(
        title="Export",
        default_filename="Report",
        headers=["Name"],
        items=["alpha"],
        row_func=lambda item: [item],
        on_saved=saved.append,
    )
    assert saved and Path(saved[0]).is_file()
    _assert_decision(mgr.decisions[-1], "csv_export", "artifact")
    assert not any(item["choice"] == "warning" for item in mgr.decisions)


def test_xlsx_export_records_artifact(tmp_path):
    from watt.agent.artifacts import ArtifactManager

    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(ArtifactManager(tmp_path))
    mgr.show_xlsx_export_dialog(
        title="Export",
        default_filename="EventList",
        headers=["Name"],
        items=[{"name": "Play_SFX"}],
        row_func=lambda row: [row["name"]],
    )
    _assert_decision(mgr.decisions[-1], "xlsx_export", "artifact")


def test_save_file_dialog_records_artifact(tmp_path):
    from watt.agent.artifacts import ArtifactManager

    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(ArtifactManager(tmp_path))
    path = mgr.show_save_file_dialog("Save Excel", "EventList.xlsx", "Excel Files (*.xlsx)")
    assert path
    _assert_decision(mgr.decisions[0], "save_file", "artifact")
    assert path in mgr.decisions[0]["reason"]


def test_normalize_prefers_kwargs_over_positional():
    mgr = HeadlessDialogManager()
    export = mgr._normalize_csv_export_args(
        "PosTitle",
        "PosFile",
        ["PosHeader"],
        ["pos-item"],
        title="KwTitle",
        default_filename="KwFile",
        headers=["KwHeader"],
        items=["kw-item"],
        row_func=lambda item: [item],
    )
    assert export["title"] == "KwTitle"
    assert export["filename_base"] == "KwFile"
    assert export["headers"] == ["KwHeader"]
    assert export["items"] == ["kw-item"]
    warning = [item for item in mgr.decisions if item["choice"] == "warning"]
    assert warning
    assert "overlap" in warning[0]["reason"]


def test_normalize_positional_current_signature_fallback():
    mgr = HeadlessDialogManager()
    export = mgr._normalize_csv_export_args(
        "Export",
        "Report",
        ["Name"],
        ["alpha"],
        lambda item: [item],
    )
    assert export["title"] == "Export"
    assert export["filename_base"] == "Report"
    assert export["headers"] == ["Name"]
    assert export["items"] == ["alpha"]
    assert not any(item["choice"] == "warning" for item in mgr.decisions)


def test_normalize_legacy_positional_records_warning():
    mgr = HeadlessDialogManager()
    export = mgr._normalize_csv_export_args(
        "Export",
        ["alpha"],
        ["Name"],
        lambda item: [item],
        "Report",
        "check_mono",
    )
    assert export["title"] == "Export"
    assert export["filename_base"] == "Report"
    assert export["headers"] == ["Name"]
    assert export["items"] == ["alpha"]
    assert export["tool_name"] == "check_mono"
    warning = [item for item in mgr.decisions if item["choice"] == "warning"]
    assert warning
    assert "legacy" in warning[0]["reason"]


def test_normalize_ambiguous_positional_keeps_kwargs():
    mgr = HeadlessDialogManager()
    export = mgr._normalize_csv_export_args(
        ["not-a-title"],
        ["also-wrong"],
        title="Export",
        default_filename="Report",
        headers=["Name"],
        items=["ok"],
        row_func=lambda item: [item],
    )
    assert export["title"] == "Export"
    assert export["filename_base"] == "Report"
    assert export["items"] == ["ok"]
    warning = [item for item in mgr.decisions if item["choice"] == "warning"]
    assert warning
    assert "ambiguous" in warning[0]["reason"]


def test_connect_waapi_retries_until_success(monkeypatch, tmp_path):
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts", connect_timeout=20)
    attempts = []
    client = object()

    class _FakeManager:
        def __init__(self):
            self.client = None

        def connect_and_wait(self, timeout=None):
            attempts.append(timeout)
            if len(attempts) < 2:
                return False
            self.client = client
            return True

        def shutdown(self):
            pass

    runtime.connection_manager = _FakeManager()
    monkeypatch.setattr("watt.agent.runtime.time.sleep", lambda _seconds: None)
    try:
        assert runtime.connect_waapi() is True
        assert len(attempts) == 2
        assert runtime.get_client() is client
    finally:
        runtime.close()


def test_close_calls_connection_manager_shutdown(tmp_path):
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    called = []

    class _FakeManager:
        def shutdown(self):
            called.append("shutdown")

        def disconnect(self):
            called.append("disconnect")

    runtime.connection_manager = _FakeManager()
    runtime.close()
    assert called == ["shutdown"]
