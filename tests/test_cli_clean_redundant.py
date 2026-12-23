# -*- coding: utf-8 -*-
"""CLI contract tests for Clean Redundant Containers."""

from watt.tools.clean_redundant.tool import CleanRedundantTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import ToolResult


class _Resolver:
    def __init__(self, objects):
        self.objects = list(objects)

    def resolve(self, target):
        return list(self.objects)


class _FakePolicy:
    def __init__(self):
        self.write_reasons = []

    def require_write(self, reason=""):
        self.write_reasons.append(reason)


class _ToolContext:
    def __init__(self, objects):
        self.target_resolver = _Resolver(objects)


def _container():
    return {
        "id": "container-1",
        "name": "Footstep",
        "type": "RandomSequenceContainer",
        "path": "\\Actor-Mixer Hierarchy\\SFX\\Footstep",
        "parent": {"id": "parent-1"},
    }


def _child():
    return {
        "id": "sound-1",
        "name": "Footstep_01",
        "type": "Sound",
        "path": "\\Actor-Mixer Hierarchy\\SFX\\Footstep\\Footstep_01",
        "parent": {"id": "container-1"},
    }


def _parent():
    return {
        "id": "parent-1",
        "name": "SFX",
        "type": "ActorMixer",
        "path": "\\Actor-Mixer Hierarchy\\SFX",
    }


def _redundant_item():
    return {
        "container": _container(),
        "child": _child(),
        "parent": _parent(),
        "event_refs": [],
        "name_differs": True,
    }


def _context(objects, policy=None):
    return ToolExecutionContext(
        tool_context=_ToolContext(objects),
        permission_policy=policy,
        headless=True,
        params={},
        target={"mode": "ids", "ids": [obj["id"] for obj in objects]},
    )


def _tool():
    tool = CleanRedundantTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    def read(uri, args):
        if "transform" in args:
            return {"return": [_container()]}
        if args["from"]["id"] == ["parent-1"]:
            return {"return": [dict(_parent(), childrenCount=1)]}
        return {"return": [{"id": key, "@Volume": 0, "@PlayMechanismLoop": False}
                           for key in args["from"]["id"]]}
    tool.safe_call_waapi = read
    return tool


def test_supports_cli_native_ready():
    tool = CleanRedundantTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["can_fix"] is True
    assert caps["mutates_project"] is True


def test_schema_includes_rename_and_apply_properties():
    schema = CleanRedundantTool().get_param_schema()
    props = schema["properties"]["tool_params"]["properties"]
    assert props["rename_audio"]["type"] == "boolean"
    assert props["rename_audio"]["default"] is False
    assert props["apply_properties"]["type"] == "boolean"
    assert props["apply_properties"]["default"] is False


def test_validate_params_rejects_non_bool_flags():
    tool = CleanRedundantTool()
    ok, error = tool.validate_params({"tool_params": {"rename_audio": 1}})
    assert ok is False
    assert "rename_audio" in error
    ok, error = tool.validate_params({"tool_params": {"apply_properties": "true"}})
    assert ok is False
    assert "apply_properties" in error
    ok, error = tool.validate_params({"tool_params": {"rename_audio": True, "apply_properties": False}})
    assert ok is True


def test_run_does_not_delegate_to_execute():
    tool = _tool()
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("default execute adapter must not run"))
    item = _redundant_item()
    tool._find_containers = lambda selected, page: [item["container"]]
    tool._build_event_refs_cache = lambda page, target_ids=None, chunk_size=500: True
    tool._clear_event_refs_cache = lambda: None
    tool._find_redundant_containers = lambda containers, page: [item]
    tool._execute_cleanup = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("cleanup must not run"))

    result = tool.run(
        {
            "target": {"mode": "ids", "ids": ["container-1"]},
            "tool_params": {"rename_audio": True, "apply_properties": False},
            "behavior": {"apply_fix": False},
        },
        _context([item["container"]]),
    )
    assert result.success is True


def test_dry_run_uses_build_report_rows_and_skips_cleanup():
    tool = _tool()
    item = _redundant_item()
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("execute must not run"))
    tool._find_containers = lambda selected, page: [item["container"]]
    tool._build_event_refs_cache = lambda page, target_ids=None, chunk_size=500: True
    tool._clear_event_refs_cache = lambda: None
    tool._find_redundant_containers = lambda containers, page: [item]
    cleanup_calls = []
    tool._execute_cleanup = lambda *args, **kwargs: cleanup_calls.append(args) or (0, 0)
    policy = _FakePolicy()

    result = tool.run(
        {
            "target": {"mode": "ids", "ids": ["container-1"]},
            "tool_params": {"rename_audio": True, "apply_properties": False},
            "behavior": {"apply_fix": False},
        },
        _context([item["container"]], policy),
    )

    assert result.success is True
    assert result.can_fix is True
    assert cleanup_calls == []
    assert policy.write_reasons == []
    operations = {row["operation"] for row in result.items}
    assert "Candidate" in operations
    assert "Move/Delete Container" in operations
    assert "Rename Audio Object" in operations
    move_row = next(row for row in result.items if row["operation"] == "Move/Delete Container")
    assert move_row["decision"] == "apply"
    assert move_row["target_value"] == "SFX"
    assert result.headers
    assert result.row_func(move_row)[0] == "Footstep"


def test_apply_fix_requires_write_and_calls_cleanup():
    tool = _tool()
    item = _redundant_item()
    tool._find_containers = lambda selected, page: [item["container"]]
    tool._build_event_refs_cache = lambda page, target_ids=None, chunk_size=500: True
    tool._clear_event_refs_cache = lambda: None
    tool._find_redundant_containers = lambda containers, page: [item]
    cleanup_calls = []
    tool._execute_cleanup = lambda items, rename_audio, apply_properties, page: cleanup_calls.append(
        (items, rename_audio, apply_properties, page)
    ) or (1, 0)
    policy = _FakePolicy()

    result = tool.run(
        {
            "target": {"mode": "ids", "ids": ["container-1"]},
            "tool_params": {"rename_audio": False, "apply_properties": True},
            "behavior": {"apply_fix": True},
        },
        _context([item["container"]], policy),
    )

    assert result.success is True
    assert policy.write_reasons
    assert len(cleanup_calls) == 1
    items, rename_audio, apply_properties, page = cleanup_calls[0]
    assert items[0]["container"]["id"] == "container-1"
    assert rename_audio is False
    assert apply_properties is True
    assert page is None


def test_execute_delegates_to_run_and_maps_auto_fix():
    tool = _tool()
    seen = {}

    def fake_run(params, context):
        seen["apply_fix"] = params.get("behavior", {}).get("apply_fix")
        seen["interactive"] = getattr(context, "interactive", False)
        seen["rename_audio"] = params.get("tool_params", {}).get("rename_audio")
        return ToolResult(success=True, message="from-run", items=[])

    class _Check:
        def __init__(self, checked):
            self._checked = checked

        def isChecked(self):
            return self._checked

    tool._param_rename_audio = _Check(True)
    tool._param_apply_properties = _Check(False)
    tool._context = type("Ctx", (), {"auto_fix": True, "permission_policy": None})()
    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True
    assert seen["apply_fix"] is True
    assert seen["rename_audio"] is True


def test_legacy_zero_latency_produces_one_merge_operation():
    tool = _tool()
    item = _redundant_item()
    def read_fields(obj_id, props, refs):
        # The WAAPI gateway exposes the original 2017 spelling and its logical key.
        enabled = obj_id == item["container"]["id"]
        return {"IsZeroLantency": enabled, "IsZeroLatency": enabled}

    tool._read_fields = read_fields
    records = tool._build_smart_merge_plan(item["container"], item["child"])
    assert [(r["field_name"], r["decision"]) for r in records] == [("IsZeroLatency", "apply")]
