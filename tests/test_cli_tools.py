# -*- coding: utf-8 -*-
"""Shared CLI contract harness: discovery, opt-in flags, GUI-only tools.

Per-tool schema/run coverage belongs in tests/test_cli_<tool_id>.py so parallel
migrations do not collide on this file.
"""

import pytest

from watt.agent.errors import AgentError, ExitCode
from watt.agent.permissions import APPLY_HINT, PermissionPolicy
from watt.agent.runtime import AgentRuntime
from watt.agent.runner import HeadlessToolRunner
from watt.tools.base_tool import BaseTool
from watt.tools.export_list.tool import ExportListTool
from watt.tools.sound_position_preview.tool import SoundPositionPreviewTool

SOUND_POSITION_PREVIEW_UNSUPPORTED_REASON = (
    "This is a real-time interactive preview tool and requires the GUI preview panel."
)


@pytest.fixture
def cli_runtime(tmp_path):
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "artifacts")
    try:
        yield runtime
    finally:
        runtime.close()


@pytest.fixture
def cli_runner(cli_runtime):
    return HeadlessToolRunner(cli_runtime)


def test_base_tool_cli_is_explicit_opt_in():
    assert BaseTool._cli_supported is False
    assert BaseTool._cli_mode == "unsupported"
    assert BaseTool._cli_migration_status == "not_started"
    assert BaseTool._cli_unsupported_reason
    assert BaseTool._cli_supports_targets == []

    class _OptOutTool(BaseTool):
        def execute(self, page):
            return None

    tool = _OptOutTool()
    assert tool.supports_cli() is False
    capabilities = tool.get_cli_capabilities()
    assert capabilities["cli_supported"] is False
    assert capabilities["cli_mode"] == "unsupported"
    assert capabilities["unsupported_reason"] == BaseTool._cli_unsupported_reason


def test_tools_list_cli_supported_matches_each_tool_class(cli_runtime, cli_runner):
    listed = {item["tool_id"]: item for item in cli_runner.list_tools()}
    registry = cli_runtime.manager.registry
    tool_ids = registry.get_tool_ids()
    assert listed.keys() == set(tool_ids)
    assert listed, "expected built-in tools to be registered"

    for tool_id in tool_ids:
        tool_cls = registry.get_tool_class(tool_id)
        assert tool_cls is not None, tool_id
        instance = tool_cls()
        expected = bool(instance.supports_cli())
        item = listed[tool_id]
        assert item["cli_supported"] is expected, tool_id
        assert item["cli_capabilities"]["cli_supported"] is expected, tool_id
        assert instance.get_cli_capabilities()["cli_supported"] is expected, tool_id


def test_all_advertised_cli_examples_pass_tool_validation(cli_runtime, cli_runner):
    for spec in cli_runner.list_tools():
        if not spec["cli_supported"]:
            continue
        tool_id = spec["tool_id"]
        tool = cli_runtime.manager.create_execution_tool(tool_id)
        valid, error = tool.validate_params(spec["cli_capabilities"]["usage_example"])
        assert valid, (tool_id, error)


def test_cli_recipes_disclose_local_snapshots_and_external_notifications(cli_runner):
    bank = cli_runner.describe_tool("bank_consistency_scan")["cli_capabilities"]
    assert bank["usage_example"]["tool_params"]["alert_on_anomaly"] is False
    assert "--allow-vcs --yes" in bank["write_recipe"]
    assert "alert_on_anomaly=true" in bank["write_recipe"]
    snapshot = cli_runner.describe_tool("property_copy")["cli_capabilities"]["write_recipe"]
    assert "snapshot_action=inspect" in snapshot
    assert "snapshot_action=create" in snapshot
    assert "snapshot_action=overwrite" in snapshot
    assert "expected_snapshot_version" in snapshot


def test_sound_position_preview_run_yields_tool_unsupported(cli_runner):
    with pytest.raises(AgentError) as excinfo:
        cli_runner.run_tool("sound_position_preview", {})
    error = excinfo.value
    assert error.code == "TOOL_UNSUPPORTED"
    assert error.exit_code == ExitCode.TOOL_UNSUPPORTED
    assert SOUND_POSITION_PREVIEW_UNSUPPORTED_REASON in error.message


def test_gui_only_tools_keep_unsupported_reasons(cli_runner):
    preview = cli_runner.describe_tool("sound_position_preview")
    assert preview["cli_supported"] is False
    assert preview["cli_capabilities"]["unsupported_reason"] == SOUND_POSITION_PREVIEW_UNSUPPORTED_REASON
    assert SoundPositionPreviewTool().get_cli_capabilities()["unsupported_reason"] == (
        SOUND_POSITION_PREVIEW_UNSUPPORTED_REASON
    )


@pytest.mark.parametrize("tool_id", ["file_drop_detect", "p4_asset_diff"])
def test_file_analysis_tools_are_read_only_and_run_offline(cli_runner, tool_id):
    described = cli_runner.describe_tool(tool_id)
    caps = described["cli_capabilities"]
    assert described["cli_supported"] and caps["read_only"]
    assert not (caps["mutates_project"] or caps["can_fix"] or caps["requires_wwise"] or caps["prefers_wwise"])
    if tool_id == "p4_asset_diff":
        assert caps["requires_vcs"]
        assert "--allow-vcs --yes" in described["cli_usage"]["command"]


def test_export_list_cli_supports_project_target_only(cli_runner):
    assert ExportListTool._cli_supports_targets == ["project"]
    described = cli_runner.describe_tool("export_list")
    assert described["cli_supported"] is True
    assert described["cli_capabilities"]["supports_targets"] == ["project"]

    for params in (
        {},
        {"target": {"mode": "selection"}},
        {"target": {"mode": "ids", "ids": ["{00000000-0000-0000-0000-000000000000}"]}},
        {"target": {"mode": "paths", "paths": ["\\Events"]}},
        {"target": {"mode": "waql", "query": "$ from type Event"}},
    ):
        with pytest.raises(AgentError) as excinfo:
            cli_runner.run_tool("export_list", params)
        error = excinfo.value
        assert error.code == "PARAM_ERROR"
        assert error.exit_code == ExitCode.PARAM_ERROR
        assert "does not support target mode" in error.message
        assert error.hint
        assert "tools describe" in error.hint


def test_describe_includes_cli_usage_and_write_recipe(cli_runner):
    described = cli_runner.describe_tool("check_loudness")
    assert described["cli_supported"] is True
    usage = described["cli_usage"]
    assert usage["params"]["target"]["mode"] in described["cli_capabilities"]["supports_targets"]
    assert "tools run check_loudness" in usage["command"]
    assert "--params-json" in usage["command"]
    assert "read-only" in described["cli_capabilities"]["write_recipe"].lower()
    assert described["cli_capabilities"]["usage_example"]["target"]["mode"]

    preview = cli_runner.describe_tool("sound_position_preview")
    assert preview["cli_usage"]["command"] is None
    assert SOUND_POSITION_PREVIEW_UNSUPPORTED_REASON in preview["cli_usage"]["write_recipe"]


def test_permission_denied_hint_points_to_apply():
    policy = PermissionPolicy()
    with pytest.raises(AgentError) as excinfo:
        policy.require_write("This mutates the Wwise project.")
    error = excinfo.value
    assert error.code == "PERMISSION_DENIED"
    assert error.hint == APPLY_HINT
    assert "--apply" in error.message


def test_unsupported_run_includes_hint(cli_runner):
    with pytest.raises(AgentError) as excinfo:
        cli_runner.run_tool("sound_position_preview", {})
    assert excinfo.value.hint
    assert "tools list" in excinfo.value.hint


def test_dry_run_result_message_appends_apply_hint():
    from watt.agent.cli import DRY_RUN_NOTE, annotate_dry_run_result

    data = annotate_dry_run_result({"message": "Found 3 issues."}, dry_run=True, can_mutate=True)
    assert data["dry_run"] is True
    assert DRY_RUN_NOTE in data["message"]
    unchanged = annotate_dry_run_result({"message": "OK"}, dry_run=True, can_mutate=False)
    assert "dry_run" not in unchanged
    applied = annotate_dry_run_result({"message": "Fixed."}, dry_run=False, can_mutate=True)
    assert "dry_run" not in applied


def test_doctor_reports_cli_version_and_tools_ready(cli_runtime, monkeypatch):
    from watt.version import VERSION

    monkeypatch.setattr(cli_runtime, "connect_waapi", lambda: False)
    data = cli_runtime.doctor()
    assert data["cli_version"] == VERSION
    assert data["tool_count"] >= 1
    assert data["tools_ready"] >= 1
    assert data["tools_ready"] <= data["tool_count"]


def test_list_and_describe_resolve_localized_tool_metadata(cli_runner):
    for row in cli_runner.list_tools():
        assert row["display_name"] and not str(row["display_name"]).startswith("tool.")
        assert row["description"] and not str(row["description"]).startswith("tool.")
    described = cli_runner.describe_tool("event_audio_query")
    assert described["display_name"] and not described["display_name"].startswith("tool.")
    assert described["description"] and not described["description"].startswith("tool.")


def test_overview_uses_official_watt_full_name():
    from watt.agent.cli import build_overview_payload, format_overview_text

    text = format_overview_text([])
    assert "Wwise Automation & Testing Tools" in text
    assert "Wwise Authoring Tool Toolkit" not in text
    assert "guide" in text
    payload = build_overview_payload([])
    assert "guide" in payload["commands"]
    assert payload["guide_command"].endswith("guide")


def test_cli_guide_command_plain_and_json(capfd):
    import json
    from watt.agent.cli import main as cli_main

    rc = cli_main(["guide"])
    assert rc == 0
    plain = capfd.readouterr().out
    assert "WATT v0.5.1 CLI Quick Reference" in plain
    assert "tools list --compact" in plain

    rc_json = cli_main(["guide", "--json"])
    assert rc_json == 0
    payload = json.loads(capfd.readouterr().out)
    assert payload["ok"] is True
    assert payload["command"] == "guide"
    assert "WATT_SKILL_COMPACT.md" in payload["path"]
    assert "WATT v0.5.1 CLI Quick Reference" in payload["content"]


def test_webview_storage_dir_is_isolated_from_cache(tmp_path, monkeypatch):
    import logging
    from watt.core import app_paths
    from watt.webui import app as webui_app

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("WATT_INSTALLER_MODE", "0")
    cache_dir = app_paths.get_cache_dir()
    wv_dir = app_paths.get_webview_data_dir()
    assert wv_dir.is_dir()
    assert wv_dir.name == "webview2"
    assert wv_dir != cache_dir and not wv_dir.is_relative_to(cache_dir)
    assert webui_app._resolve_webview_storage_path() == str(wv_dir)

    watt_log = logging.getLogger("watt")
    wv_log = logging.getLogger("pywebview")
    dummy_handler = logging.NullHandler()
    watt_log.addHandler(dummy_handler)
    try:
        webui_app._bridge_pywebview_logger()
        assert dummy_handler in wv_log.handlers
    finally:
        watt_log.removeHandler(dummy_handler)
        if dummy_handler in wv_log.handlers:
            wv_log.removeHandler(dummy_handler)


def test_universal_agent_integrate_install_respects_present_hosts_and_unmanaged_skills(tmp_path, monkeypatch):
    from watt.agent.cli import load_compact_guide
    from watt.agent.integrate import (
        MANAGED_MARKER,
        integrate_install,
        integrate_remove,
        integrate_status,
    )

    # Simulate a user machine that has WorkBuddy, Claude, and Cursor installed (but not Codex/Windsurf)
    (tmp_path / ".workbuddy").mkdir()
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".cursor" / "skills" / "watt").mkdir(parents=True)
    custom_cursor_skill = tmp_path / ".cursor" / "skills" / "watt" / "SKILL.md"
    custom_cursor_skill.write_text("# My handwritten custom WATT skill\n", encoding="utf-8")

    guide_text, _ = load_compact_guide()
    assert guide_text.startswith("---\n") and "name: watt" in guide_text

    fake_exe = tmp_path / "Programs" / "WATT" / "WATT.exe"
    res = integrate_install(guide_text, home=tmp_path, executable_path=fake_exe)
    installed_agents = {row["agent"] for row in res["installed"]}
    assert installed_agents == {"agents", "workbuddy", "claude"}
    assert [row["agent"] for row in res["skipped_unmanaged"]] == ["cursor"]
    assert "codex" in res["skipped_absent_hosts"]
    assert not (tmp_path / ".codex").exists()

    # Managed file keeps YAML frontmatter first, then managed marker + exact exe path
    wb_skill = (tmp_path / ".workbuddy" / "skills" / "watt" / "SKILL.md").read_text(encoding="utf-8")
    assert wb_skill.startswith("---\n")
    assert MANAGED_MARKER in wb_skill
    assert str(fake_exe) in wb_skill

    # Second run is idempotent (unchanged)
    res2 = integrate_install(guide_text, home=tmp_path, executable_path=fake_exe)
    assert res2["installed"] == [] and res2["updated"] == []
    assert {row["agent"] for row in res2["unchanged"]} == {"agents", "workbuddy", "claude"}

    # Status reports managed vs unmanaged accurately
    status = integrate_status(home=tmp_path)
    by_agent = {row["agent"]: row for row in status["targets"]}
    assert by_agent["agents"]["installed"] and by_agent["agents"]["managed"]
    assert by_agent["workbuddy"]["installed"] and by_agent["workbuddy"]["managed"]
    assert by_agent["cursor"]["installed"] and not by_agent["cursor"]["managed"]
    assert not by_agent["codex"]["installed"] and not by_agent["codex"]["host_present"]

    # Remove deletes ONLY managed files and preserves user's custom Cursor skill
    removed = integrate_remove(home=tmp_path)
    assert {row["agent"] for row in removed["removed"]} == {"agents", "workbuddy", "claude"}
    assert [row["agent"] for row in removed["skipped_unmanaged"]] == ["cursor"]
    assert not (tmp_path / ".workbuddy" / "skills" / "watt" / "SKILL.md").exists()
    assert custom_cursor_skill.read_text(encoding="utf-8") == "# My handwritten custom WATT skill\n"


def test_cli_integrate_command_status_and_install(tmp_path, monkeypatch, capfd):
    import json
    from watt.agent import integrate as integrate_mod
    from watt.agent.cli import main as cli_main

    monkeypatch.setattr(integrate_mod.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    (tmp_path / ".codebuddy").mkdir()

    assert cli_main(["integrate", "--status"]) == 0
    s0 = json.loads(capfd.readouterr().out)
    assert s0["ok"] is True and s0["installed_count"] == 0

    assert cli_main(["integrate", "--install"]) == 0
    s1 = json.loads(capfd.readouterr().out)
    assert s1["ok"] is True and s1["active_count"] == 2
    assert (tmp_path / ".agents" / "skills" / "watt" / "SKILL.md").is_file()
    assert (tmp_path / ".codebuddy" / "skills" / "watt" / "SKILL.md").is_file()

    assert cli_main(["integrate", "--remove"]) == 0
    s2 = json.loads(capfd.readouterr().out)
    assert s2["ok"] is True and len(s2["removed"]) == 2
