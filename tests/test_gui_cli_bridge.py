# -*- coding: utf-8 -*-
"""Phase 0 GUI/CLI bridge contracts: params mapping and ToolResult rendering."""

from watt.tools.base_tool import BaseTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import ToolResult
from watt.webui.runtime import WebRuntime


class _FakeValue:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value


class _FakeCheck:
    def __init__(self, checked):
        self._checked = checked

    def isChecked(self):
        return self._checked


class _DummyTool(BaseTool):
    def __init__(self):
        super().__init__(tool_id="dummy_bridge", display_name="dummy", description="dummy")

    def execute(self, page):
        return None


class _RuntimeStub:
    def __init__(self, *, auto_fix=False, output_all=False):
        self.auto_fix = auto_fix
        self.output_all = output_all
        self.events = []
        self._last_tool_result = None
        self._result_seq = 0

    def push_event(self, name, payload=None):
        self.events.append((name, payload))

    def last_tool_result(self, run_id=None):
        payload = self._last_tool_result
        if not payload or not payload.get("items"):
            return None
        if run_id is not None and payload.get("run_id") != run_id:
            return None
        return payload


def test_build_params_from_gui_reads_param_widgets():
    tool = _DummyTool()
    tool._param_threshold = _FakeValue(12)
    tool._param_enabled = _FakeCheck(True)
    tool._param_label = "plain"

    params = tool.build_params_from_gui(None)

    assert params["target"] == {"mode": "selection"}
    assert params["behavior"]["apply_fix"] is False
    assert params["tool_params"]["threshold"] == 12
    assert params["tool_params"]["enabled"] is True
    assert params["tool_params"]["label"] == "plain"


def test_build_cli_params_maps_auto_fix_and_leftover_keys():
    stub = _RuntimeStub()
    out = WebRuntime._build_cli_params(
        stub,
        _DummyTool(),
        {
            "auto_fix": True,
            "output_all": True,
            "auto_clear": True,
            "waapi_connect_tried": True,
            "mode": "single",
            "timeout_sec": 30,
            "threshold": 12,
            "scope": "project",
        },
    )

    assert out["behavior"]["apply_fix"] is True
    assert out["output"]["all"] is True
    assert out["output"]["output_all"] is True
    assert out["target"] == {"mode": "selection"}
    assert out["tool_params"] == {"threshold": 12, "scope": "project"}
    assert "auto_fix" not in out["tool_params"]
    assert "auto_clear" not in out["tool_params"]
    assert "mode" not in out["tool_params"]


def test_build_cli_params_overlays_existing_tool_params_and_target():
    stub = _RuntimeStub(auto_fix=True, output_all=True)
    out = WebRuntime._build_cli_params(
        stub,
        _DummyTool(),
        {
            "target": {"mode": "project"},
            "tool_params": {"threshold": 1, "keep": True},
            "threshold": 9,
        },
    )

    assert out["target"] == {"mode": "project"}
    assert out["tool_params"]["threshold"] == 9
    assert out["tool_params"]["keep"] is True
    assert out["behavior"]["apply_fix"] is True
    assert out["output"]["all"] is True


def test_render_tool_result_pushes_tool_result_event():
    stub = _RuntimeStub()
    tool = _DummyTool()
    result = ToolResult(
        success=True,
        message="Found 2 issues",
        items=[{"name": "A", "issue": "x"}, {"name": "B", "issue": "y"}],
        headers=["Name", "Issue"],
        row_func=lambda item: [item["name"], item["issue"]],
        can_fix=True,
        filename_base="volume_check",
    )

    WebRuntime._render_tool_result(stub, tool, result)

    assert len(stub.events) == 1
    name, payload = stub.events[0]
    assert name == "tool_result"
    assert payload["tool_id"] == "dummy_bridge"
    assert payload["success"] is True
    assert payload["message"] == "Found 2 issues"
    assert payload["headers"] == ["Name", "Issue"]
    assert payload["items"] == [
        {"Name": "A", "Issue": "x"},
        {"Name": "B", "Issue": "y"},
    ]
    assert payload["can_fix"] is True
    assert payload["filename_base"] == "volume_check"
    assert payload["run_id"] == 1
    assert "payload_json" in payload
    stored = WebRuntime.last_tool_result(stub)
    assert stored is not None
    assert stored["items"] == payload["items"]
    assert stored["run_id"] == 1
    assert WebRuntime.last_tool_result(stub, run_id=1) == stored
    assert WebRuntime.last_tool_result(stub, run_id=999) is None
    dumped = WebRuntime.last_tool_result_json(stub)
    assert dumped
    assert '"Name"' in dumped


def test_last_tool_result_json_api_returns_string():
    from watt.webui.api import ShellApi

    stub = _RuntimeStub()
    stub._last_tool_result = {
        "run_id": 3,
        "headers": ["Name"],
        "items": [{"Name": "A"}],
    }
    stub.last_tool_result_json = lambda run_id=None: WebRuntime.last_tool_result_json(stub, run_id)
    api = ShellApi.__new__(ShellApi)
    api._runtime = stub

    res = ShellApi.last_tool_result_json(api, run_id=3)
    assert res["ok"] is True
    assert '"A"' in res["payload_json"]
    assert ShellApi.last_tool_result_json(api, run_id=999)["ok"] is False


def test_export_tool_result_writes_csv(tmp_path):
    import csv

    from watt.webui.api import ShellApi

    stub = _RuntimeStub()
    stub._last_tool_result = {
        "run_id": 7,
        "headers": ["Name", "Issue"],
        "items": [{"Name": "A", "Issue": "x"}, {"Name": "B", "Issue": "y"}],
        "filename_base": "volume_check",
    }
    api = ShellApi.__new__(ShellApi)
    api._runtime = stub
    target = tmp_path / "out.csv"
    api.pick_save_path = lambda filename, file_types: str(target)

    res = ShellApi.export_tool_result(api, run_id=7)

    assert res["ok"] is True
    with open(target, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows == [["Name", "Issue"], ["A", "x"], ["B", "y"]]

    assert ShellApi.export_tool_result(api, run_id=999)["ok"] is False
    stub._last_tool_result = None
    assert ShellApi.export_tool_result(api)["ok"] is False


def test_render_tool_result_skips_none():
    stub = _RuntimeStub()
    WebRuntime._render_tool_result(stub, _DummyTool(), None)
    assert stub.events == []


def test_tool_execution_context_stores_interactive_flag():
    assert ToolExecutionContext().interactive is False
    assert ToolExecutionContext(interactive=True).interactive is True
    assert ToolExecutionContext(headless=True).interactive is False


def test_gui_renders_result_defaults_true_on_base_tool():
    assert BaseTool._gui_renders_result is True
    assert _DummyTool._gui_renders_result is True
    assert _DummyTool()._gui_renders_result is True
