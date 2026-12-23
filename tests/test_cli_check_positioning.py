# -*- coding: utf-8 -*-
"""CLI contract tests for check_positioning. No Wwise connection."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.utils import ToolResult


SOUND = {
    "id": "obj-1",
    "name": "Footstep_3D",
    "type": "Sound",
    "path": "\\Actor-Mixer Hierarchy\\Footstep_3D",
}


def _tool():
    return CheckPositioningTool()


def _context():
    return SimpleNamespace(permission_policy=MagicMock())


def test_supports_cli():
    tool = _tool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["can_fix"] is True
    assert caps["mutates_project"] is True
    assert caps["read_only"] is False
    assert caps["supports_targets"] == ["selection", "project", "ids", "paths", "waql"]


def test_schema_tool_params_keys():
    schema = _tool().get_param_schema()
    tool_params = schema["properties"]["tool_params"]
    keys = set(tool_params["properties"])
    assert keys == {"project_file", "match", "match_mode", "expected", "check_override"}
    assert schema["else"]["properties"]["tool_params"]["required"] == ["match"]
    assert tool_params["properties"]["match_mode"]["enum"] == ["prefix", "suffix", "contains"]
    assert tool_params["properties"]["expected"]["enum"] == ["2D", "3D", "3D_POSITION", "3D_ORIENTATION", "3D_ANY"]


def test_validate_params():
    tool = _tool()
    ok, _msg = tool.validate_params({
        "tool_params": {
            "match": "3D",
            "match_mode": "contains",
            "expected": "3D",
            "check_override": True,
        }
    })
    assert ok is True
    ok, msg = tool.validate_params({"tool_params": {}})
    assert ok is False
    assert "match" in msg
    ok, msg = tool.validate_params({"tool_params": {"match": "   "}})
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": {"match": "3D", "match_mode": "regex"}})
    assert ok is False
    assert "match_mode" in msg
    ok, msg = tool.validate_params({"tool_params": {"match": "3D", "expected": "3d"}})
    assert ok is False
    assert "expected" in msg
    ok, msg = tool.validate_params({"tool_params": {"match": "3D", "check_override": "yes"}})
    assert ok is False
    assert "check_override" in msg
    ok, msg = tool.validate_params("not-an-object")
    assert ok is False
    ok, msg = tool.validate_params({"tool_params": []})
    assert ok is False


def test_apply_fix_false_does_not_write():
    tool = _tool()
    writes = []

    def fake_safe_call(procedure, args=None, **kwargs):
        args = args or {}
        transform = args.get("transform") or []
        select = transform[0].get("select") if transform else None
        if select == ["descendants"]:
            return {"return": []}
        return {
            "return": [{
                "id": SOUND["id"],
                "name": SOUND["name"],
                "path": SOUND["path"],
                "@OverridePositioning": False,
                "@PositioningType": 0,
            }]
        }

    def fake_call(procedure, args=None, **kwargs):
        writes.append(procedure)
        return {}

    tool.safe_call_waapi = fake_safe_call
    tool.call_waapi = fake_call
    tool.begin_undo_group = MagicMock(return_value=None)
    tool._resolve_target_objects = lambda target: [SOUND]

    context = _context()
    result = tool.run(
        {
            "target": {"mode": "selection"},
            "tool_params": {
                "match": "3D",
                "match_mode": "contains",
                "expected": "3D",
                "check_override": True,
            },
            "behavior": {"apply_fix": False},
        },
        context,
    )

    assert result.success is True
    assert result.items
    assert result.items[0]["pos_type"] == 0
    assert result.can_fix is True
    tool.begin_undo_group.assert_not_called()
    assert writes == []
    context.permission_policy.require_write.assert_not_called()
    assert "ak.wwise.core.object.setProperty" not in writes


class _Edit:
    def __init__(self, text):
        self._text = text

    def text(self):
        return self._text


class _Combo:
    def __init__(self, index, text=""):
        self._index = index
        self._text = text

    def currentIndex(self):
        return self._index

    def currentText(self):
        return self._text


class _Check:
    def __init__(self, checked):
        self._checked = checked

    def isChecked(self):
        return self._checked


def test_build_params_from_gui_maps_match_and_expected():
    tool = _tool()
    tool._param_content_edit = _Edit("  _Local  ")
    tool._param_match_combo = _Combo(0)
    tool._param_pos_combo = _Combo(0, "3D")
    tool._param_override_check = _Check(False)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["match"] == "_Local"
    assert params["tool_params"]["match_mode"] == "prefix"
    assert params["tool_params"]["expected"] == "3D"
    assert params["tool_params"]["check_override"] is False


def test_execute_delegates_to_run_and_returns_result():
    tool = _tool()
    seen = {}

    def fake_run(params, context):
        seen["interactive"] = getattr(context, "interactive", False)
        return ToolResult(success=True, message="from-run", items=[])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True


def test_cli_reports_failure_if_second_positioning_write_fails():
    tool = _tool()
    tool._resolve_target_objects = lambda target: [SOUND]
    tool.safe_call_waapi = MagicMock(return_value={
        "return": [{**SOUND, "@OverridePositioning": False, "@PositioningType": 0}]
    })
    tool.call_waapi = MagicMock(side_effect=[{}, RuntimeError("Write rejected")])
    result = tool.run({
        "tool_params": {"match": "3D", "expected": "3D"},
        "behavior": {"apply_fix": True},
    }, _context())
    assert result.success is False
    assert "Failed: 1." in result.message
