# -*- coding: utf-8 -*-
"""Execute should try WAAPI before tools that can still run offline."""

from watt.webui.catalog import execute_connect_policy, tool_ui_payload
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_bus.tool import CheckBusTool
from watt.webui.runtime import WebRuntime


class _FakeTool:
    def __init__(self, *, requires=False, prefers=False):
        self.tool_id = "_test_connect"
        self._requires = requires
        self._prefers = prefers
        self.configured = 0

    def requires_wwise(self):
        return self._requires

    def prefers_wwise(self):
        return self._prefers

    def reset(self):
        return None

    def execute(self, page):
        return None

    def cancel(self):
        return None


def _runtime(monkeypatch, *, connected=False):
    runtime = WebRuntime()
    monkeypatch.setattr(runtime, "is_connected", lambda: connected)
    monkeypatch.setattr(
        runtime.manager, "configure_tool", lambda tool: setattr(tool, "configured", tool.configured + 1)
    )
    return runtime


def test_file_drop_detect_payload_prefers_wwise():
    payload = tool_ui_payload("file_drop_detect", "zh")
    assert payload["requires_wwise"] is False
    assert payload["prefers_wwise"] is True
    assert payload["offline_execute_modes"] == []


def test_prepare_wwise_requires_aborts_when_connect_fails(monkeypatch):
    runtime = _runtime(monkeypatch)
    monkeypatch.setattr(runtime, "connect_wwise", lambda: {"ok": False, "error": "no wwise"})
    tool = _FakeTool(requires=True)
    blocked = runtime._prepare_wwise_for_run(tool, "check_volume", {})
    assert blocked == {"ok": False, "error": "no wwise"}


def test_prepare_wwise_optional_continues_after_failed_connect(monkeypatch):
    runtime = _runtime(monkeypatch)
    calls = []
    monkeypatch.setattr(runtime, "connect_wwise", lambda: calls.append("connect") or {"ok": False, "error": "no wwise"})
    tool = _FakeTool(prefers=True)
    blocked = runtime._prepare_wwise_for_run(tool, "file_drop_detect", {"mode": "single"})
    assert blocked is None
    assert calls == ["connect"]
    logs = "\n".join(runtime.drain_logs())
    assert "auto_connecting" in logs or "正在自动连接" in logs or "Not connected" in logs
    assert "offline" in logs.lower() or "离线" in logs


def test_prepare_wwise_skips_second_handshake_after_frontend_try(monkeypatch):
    runtime = _runtime(monkeypatch)
    calls = []
    monkeypatch.setattr(runtime, "connect_wwise", lambda: calls.append("connect") or {"ok": False})
    tool = _FakeTool(prefers=True)
    blocked = runtime._prepare_wwise_for_run(
        tool,
        "file_drop_detect",
        {"mode": "single", "waapi_connect_tried": True},
    )
    assert blocked is None
    assert calls == []


def test_prepare_wwise_skips_pure_file_modes(monkeypatch):
    runtime = _runtime(monkeypatch)
    calls = []
    monkeypatch.setattr(runtime, "connect_wwise", lambda: calls.append("connect") or {"ok": False})
    tool = _FakeTool(prefers=True)
    assert runtime._prepare_wwise_for_run(tool, "p4_asset_diff", {"mode": "unpack"}) is None
    assert runtime._prepare_wwise_for_run(tool, "p4_asset_diff", {"mode": "export"}) is None
    assert calls == []


def test_prepare_wwise_configures_tool_when_connect_succeeds(monkeypatch):
    runtime = _runtime(monkeypatch)
    monkeypatch.setattr(runtime, "connect_wwise", lambda: {"ok": True, "connected": True})
    tool = _FakeTool(prefers=True)
    assert runtime._prepare_wwise_for_run(tool, "file_drop_detect", {"mode": "single"}) is None
    assert tool.configured == 1


def test_run_tool_starts_optional_tool_when_wwise_is_down(monkeypatch):
    runtime = _runtime(monkeypatch)
    tool = _FakeTool(prefers=True)
    monkeypatch.setattr(runtime, "_get_tool", lambda tool_id: tool)
    monkeypatch.setattr(runtime, "connect_wwise", lambda: {"ok": False, "error": "no wwise"})
    monkeypatch.setattr("watt.webui.runtime.apply_params_to_tool", lambda *args, **kwargs: None)
    result = runtime.run_tool("file_drop_detect", {"mode": "single"})
    assert result == {"ok": True, "started": True}
    runtime.stop_tool()


def test_run_tool_blocks_required_tool_when_wwise_is_down(monkeypatch):
    runtime = _runtime(monkeypatch)
    tool = _FakeTool(requires=True)
    monkeypatch.setattr(runtime, "_get_tool", lambda tool_id: tool)
    monkeypatch.setattr(runtime, "connect_wwise", lambda: {"ok": False, "error": "no wwise"})
    result = runtime.run_tool("check_volume", {})
    assert result["ok"] is False
    assert result["error"] == "no wwise"


def test_execute_connect_policy_covers_builtin_tools():
    assert execute_connect_policy("check_bus", "") == "require"
    assert execute_connect_policy("sound_position_preview", "") == "require"
    assert execute_connect_policy("file_drop_detect", "") == "try"
    assert execute_connect_policy("p4_asset_diff", "scan") == "try"
    assert execute_connect_policy("p4_asset_diff", "unpack") == "skip"


def test_wwu_preview_preserves_explicit_inputs_and_skips_gui_connect(monkeypatch):
    runtime = _runtime(monkeypatch)

    def unexpected(*args):
        raise AssertionError("Offline GUI preview tried to connect")

    monkeypatch.setattr(runtime, "connect_wwise", unexpected)
    tool = CheckStreamingTool()
    params = {
        "behavior": {"backend": "wwu", "apply_fix": False}, "auto_fix": False,
        "target": {"mode": "ids", "ids": ["{ABB8246A-FC9E-4CAA-8424-50843ADFB497}"]},
        "tool_params": {"project_file": "Test.wproj"}, "threshold": 4,
    }
    assert runtime._prepare_wwise_for_run(tool, "check_streaming", params) is None
    mapped = runtime._merged_cli_params(tool, None, params)
    assert mapped["target"] == params["target"]
    assert mapped["behavior"] == {"apply_fix": False, "backend": "wwu"}
    assert mapped["tool_params"]["project_file"] == "Test.wproj"
    assert mapped["tool_params"]["threshold"] == 4
    assert runtime._prepare_wwise_for_run(tool, "check_streaming", {**params, "auto_fix": True})["ok"] is False
    assert runtime._prepare_wwise_for_run(CheckBusTool(), "check_bus", params) is None
    from watt.tools.property_copy.tool import PropertyCopyTool
    assert runtime._prepare_wwise_for_run(PropertyCopyTool(), "property_copy", params) is None
    from watt.tools.auto_group_sfx.tool import AutoGroupSfxTool
    assert runtime._prepare_wwise_for_run(AutoGroupSfxTool(), "auto_group_sfx", params)["ok"] is False


def test_invalid_snapshot_never_launches_worker_or_keeps_busy_state(monkeypatch):
    runtime = _runtime(monkeypatch)
    starts = []
    monkeypatch.setattr(runtime, "_execute_worker", lambda *args: starts.append(args))

    def reject(_params):
        raise ValueError("invalid selection")

    for tool_id in ("p4_asset_diff", "plugin_with_params"):
        tool = _FakeTool()
        tool.tool_id = tool_id
        tool.apply_params_snapshot = reject
        monkeypatch.setattr(runtime, "_get_tool", lambda _id: tool)
        result = runtime.run_tool(tool_id, {"mode": "unpack"})
        assert not result["ok"] and "invalid selection" in result["error"]
        assert not runtime.is_running()
        assert runtime._current_tool is None
    assert not starts


def test_stop_reports_both_failed_callbacks_and_still_requests_cancellation(monkeypatch):
    runtime = _runtime(monkeypatch)
    runtime._running = True
    runtime._current_tool = _FakeTool()

    def fail_dialog():
        raise RuntimeError("dialog still open")

    def fail_tool():
        raise RuntimeError("tool still busy")

    monkeypatch.setattr(runtime.dialog_manager, "cancel_all", fail_dialog)
    monkeypatch.setattr(runtime._current_tool, "cancel", fail_tool)
    result = runtime.stop_tool()
    assert not result["ok"]
    assert "dialog still open" in result["error"] and "tool still busy" in result["error"]
    assert runtime.is_cancelled() and runtime.is_running()
    assert runtime.translate("task_cancelled") not in runtime.drain_logs()


def test_disconnect_failure_preserves_active_client_and_records_failure(monkeypatch):
    runtime = _runtime(monkeypatch, connected=True)
    updates, records = [], []

    class Manager:
        client = object()
        project_name = "Demo"
        connection_id = 10
        wwise_version_year = "2017"
        preferred_port = None

        def disconnect(self):
            raise RuntimeError("editor busy")

    runtime.connection_manager = Manager()
    monkeypatch.setattr(runtime.manager, "update_client", updates.append)
    monkeypatch.setattr(runtime, "_record_operation", lambda **kwargs: records.append(kwargs))
    result = runtime.disconnect_wwise()
    assert not result["ok"] and "editor busy" in result["error"]
    assert updates == [Manager.client]
    assert [row["status"] for row in records] == ["failed"]
