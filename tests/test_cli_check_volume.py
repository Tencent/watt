# -*- coding: utf-8 -*-
"""CLI contract tests for check_volume. No Wwise connection."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.utils import ToolResult


SOUND = {"id": "obj-1", "name": "Boom", "type": "Sound", "path": "\\Actor-Mixer Hierarchy\\Boom"}


def _tool():
    return CheckVolumeTool()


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
    keys = set(schema["properties"]["tool_params"]["properties"])
    assert keys == {"project_file", "check_selected", "check_children"}


def test_validate_params():
    tool = _tool()
    ok, _msg = tool.validate_params({"tool_params": {}})
    assert ok is True
    ok, _msg = tool.validate_params({"tool_params": {"check_selected": True, "check_children": False}})
    assert ok is True
    ok, msg = tool.validate_params({"tool_params": {"check_selected": "yes"}})
    assert ok is False
    assert "check_selected" in msg
    ok, msg = tool.validate_params({"tool_params": {"check_children": 1}})
    assert ok is False
    assert "check_children" in msg
    ok, msg = tool.validate_params({"tool_params": {"check_selected": False, "check_children": False}})
    assert ok is False
    assert "check_selected" in msg or "check_children" in msg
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
                "type": SOUND["type"],
                "@Volume": -6,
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
            "tool_params": {"check_selected": True, "check_children": False},
            "behavior": {"apply_fix": False},
        },
        context,
    )

    assert result.success is True
    assert result.items
    assert result.items[0]["volume"] == -6
    assert result.can_fix is True
    tool.begin_undo_group.assert_not_called()
    assert writes == []
    context.permission_policy.require_write.assert_not_called()
    assert "ak.wwise.core.object.setProperty" not in writes


def test_execute_delegates_to_run_and_returns_result():
    tool = _tool()
    seen = {}

    def fake_run(params, context):
        seen["apply_fix"] = params.get("behavior", {}).get("apply_fix")
        seen["interactive"] = getattr(context, "interactive", False)
        seen["target"] = params.get("target")
        return ToolResult(success=True, message="from-run", items=[{"volume": -3}])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert result.items == [{"volume": -3}]
    assert seen["interactive"] is True
    assert seen["target"] == {"mode": "selection"}
    assert seen["apply_fix"] is False


def test_cli_reports_unsuccessful_volume_write():
    tool = _tool()
    tool._resolve_target_objects = lambda target: [SOUND]
    tool.safe_call_waapi = MagicMock(return_value={"return": [{**SOUND, "@Volume": -6}]})
    tool.call_waapi = MagicMock(side_effect=RuntimeError("Write rejected"))
    result = tool.run({
        "tool_params": {"check_selected": True, "check_children": False},
        "behavior": {"apply_fix": True},
    }, _context())
    assert result.success is False
    assert "Failed: 1." in result.message
