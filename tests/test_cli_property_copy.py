# -*- coding: utf-8 -*-
"""CLI contract tests for property_copy (no live Wwise)."""

from unittest.mock import MagicMock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.property_copy.tool import PropertyCopyTool, PropertySnapshot, SnapshotStore

SOUND = {
    "id": "{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}",
    "name": "Gun",
    "type": "Sound",
    "path": "\\Actor-Mixer Hierarchy\\Default Work Unit\\Gun",
    "parent": None,
}

BUS_REF = {"id": "{bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb}", "name": "Master Audio Bus"}


class _FakeResolver:
    def __init__(self, objects):
        self.objects = list(objects)
        self.calls = []

    def resolve(self, target):
        self.calls.append(target)
        return list(self.objects)


class _FakeToolContext:
    def __init__(self, resolver):
        self.target_resolver = resolver


def _snapshot():
    return PropertySnapshot(
        name="GunShot",
        source_name="Gun",
        source_type="Sound",
        source_id=SOUND["id"],
        source_path=SOUND["path"],
        properties={"Volume": -6.0, "Pitch": 0},
        references={"OutputBus": BUS_REF},
    )


def _make_tool(tmp_path, objects=None, *, allow_write=False):
    objects = objects if objects is not None else [SOUND]
    tool = PropertyCopyTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool._snapshot_store = SnapshotStore(tmp_path / "property_snapshots.json")
    writes = []
    live = {obj["id"]: {"Volume": -3.0, "Pitch": 0, "OutputBus": BUS_REF} for obj in objects}

    def fake_call(procedure, args=None, **kwargs):
        writes.append((procedure, args or {}))
        if procedure.endswith(("setProperty", "setReference")):
            live[args["object"]][args.get("property") or args["reference"]] = args["value"]
        return {}

    def fake_safe(procedure, args=None, **kwargs):
        writes.append((procedure, args or {}))
        if procedure == "ak.wwise.ui.getSelectedObjects":
            return {"objects": list(objects)}
        if procedure == "ak.wwise.core.object.get":
            fields = args["options"]["return"]
            return {"return": [
                {"id": guid, **{f: live[guid][f.lstrip("@")] for f in fields if f.lstrip("@") in live[guid]}}
                for guid in reversed(args["from"]["id"])
            ]}
        return {}

    tool.call_waapi = fake_call
    tool.safe_call_waapi = fake_safe
    tool.begin_undo_group = MagicMock(return_value=None)
    tool._discover_copyable_fields = lambda *args, **kwargs: (
        ["Volume", "Pitch"],
        ["OutputBus"],
    )
    resolver = _FakeResolver(objects)
    policy = PermissionPolicy(
        allow_write=allow_write,
        allow_filesystem=allow_write,
        yes=allow_write,
        dry_run=not allow_write,
    )
    context = ToolExecutionContext(
        tool_context=_FakeToolContext(resolver),
        page=None,
        permission_policy=policy,
        headless=True,
    )
    return tool, context, resolver, writes


def _params(mode, *, apply_fix=False, snapshot_name="GunShot", fields=None, field_filter=None, target=None):
    tool_params = {"mode": mode}
    if snapshot_name is not None:
        tool_params["snapshot_name"] = snapshot_name
    if fields is not None:
        tool_params["fields"] = fields
    if field_filter is not None:
        tool_params["field_filter"] = field_filter
    return {
        "target": target or {"mode": "selection"},
        "behavior": {"apply_fix": apply_fix},
        "tool_params": tool_params,
    }


def _write_procedures(writes):
    return [procedure for procedure, _args in writes]


def test_supports_cli_and_native_capabilities():
    tool = PropertyCopyTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["contract_version"] == "1.0"
    assert caps["migration_status"] == "ready"
    assert caps["read_only"] is False
    assert caps["mutates_project"] is True
    assert caps["can_fix"] is True
    assert caps["can_export"] is True
    assert caps["supports_targets"] == ["selection", "ids", "paths"]
    assert not caps.get("unsupported_reason")


def test_param_schema_has_tool_params_mode():
    schema = PropertyCopyTool().get_param_schema()
    tool_params = schema["properties"]["tool_params"]
    assert "mode" in tool_params["properties"]
    assert tool_params["properties"]["mode"]["enum"] == [
        "absorb",
        "compare",
        "apply",
        "snapshot_info",
        "set",
        "inspect",
    ]
    assert "mode" in tool_params["required"]
    assert "snapshot_name" in tool_params["properties"]
    assert "fields" in tool_params["properties"]
    assert "field_filter" in tool_params["properties"]


def test_validate_params_requires_mode_and_rejects_unprefixed_fields():
    tool = PropertyCopyTool()
    ok, message = tool.validate_params({})
    assert ok is False
    assert "mode" in message

    ok, message = tool.validate_params({"tool_params": {"mode": "compare"}})
    assert ok is False
    assert "snapshot_name" in message

    ok, message = tool.validate_params({"tool_params": {"mode": "apply", "snapshot_name": "GunShot"}})
    assert ok is False
    assert "fields" in message

    ok, message = tool.validate_params({
        "tool_params": {"mode": "apply", "snapshot_name": "GunShot", "fields": ["Volume"]},
    })
    assert ok is False
    assert "property:Name" in message or "reference:Name" in message

    ok, message = tool.validate_params({
        "tool_params": {
            "mode": "apply",
            "snapshot_name": "GunShot",
            "fields": ["property:Volume", "reference:OutputBus"],
        },
    })
    assert ok is True
    assert message == ""

    ok, message = tool.validate_params({
        "tool_params": {"mode": "apply", "snapshot_name": "GunShot", "field_filter": "all"},
    })
    assert ok is True

    ok, message = tool.validate_params({"tool_params": {"mode": "absorb"}})
    assert ok is True


def test_requires_write_only_for_apply_with_apply_fix():
    tool = PropertyCopyTool()
    assert tool.requires_cli_write_permission(_params("compare")) == ""
    assert tool.requires_cli_write_permission(_params("absorb")) == ""
    assert tool.requires_cli_write_permission(_params("apply", fields=["property:Volume"])) == ""
    reason = tool.requires_cli_write_permission(
        _params("apply", apply_fix=True, fields=["property:Volume"])
    )
    assert reason


def test_compare_does_not_call_set_property(tmp_path):
    tool, context, resolver, writes = _make_tool(tmp_path)
    tool._snapshot_store.put(_snapshot())
    result = tool.run(
        _params("compare", fields=["property:Volume"], target={"mode": "ids", "ids": [SOUND["id"]]}),
        context,
    )
    assert resolver.calls == [{"mode": "ids", "ids": [SOUND["id"]]}]
    assert "ak.wwise.core.object.setProperty" not in _write_procedures(writes)
    assert "ak.wwise.core.object.setReference" not in _write_procedures(writes)
    assert "ak.wwise.ui.getSelectedObjects" not in _write_procedures(writes)
    assert result.success is True
    assert result.filename_base == "PropertyCopy_Compare"
    assert result.items
    item = result.items[0]
    assert item["field"] == "property:Volume"
    assert "snapshot_value" in item
    assert "current_value" in item
    assert "diff" in item
    assert item["diff"] is True


def test_absorb_does_not_call_set_property(tmp_path):
    tool, context, _resolver, writes = _make_tool(tmp_path)
    result = tool.run(_params("absorb", snapshot_name="FromGun"), context)
    assert "ak.wwise.core.object.setProperty" not in _write_procedures(writes)
    assert "ak.wwise.core.object.setReference" not in _write_procedures(writes)
    assert result.success is True
    assert result.items[0]["snapshot_name"] == "FromGun"
    assert result.items[0]["field_count"] >= 1
    assert tool._snapshot_store.get("FromGun") is None
    assert not tool._snapshot_store.path.exists()
    assert result.plan["persisted"] is False
    assert result.plan["snapshot"]["properties"]["Volume"] == -3.0
    assert result.plan["snapshot"]["references"]["OutputBus"] == BUS_REF
    assert "snapshot_action=create" in result.plan["migration"]


def test_apply_without_apply_fix_does_not_set_property(tmp_path):
    tool, context, _resolver, writes = _make_tool(tmp_path)
    tool._snapshot_store.put(_snapshot())
    result = tool.run(
        _params("apply", apply_fix=False, fields=["property:Volume", "reference:OutputBus"]),
        context,
    )
    assert "ak.wwise.core.object.setProperty" not in _write_procedures(writes)
    assert "ak.wwise.core.object.setReference" not in _write_procedures(writes)
    tool.begin_undo_group.assert_not_called()
    assert result.success is True
    assert result.can_fix is True
    statuses = {item["status"] for item in result.items}
    assert "would_apply" in statuses
    assert "ok" not in statuses


def test_apply_with_apply_fix_requires_write(tmp_path):
    tool, context, _resolver, writes = _make_tool(tmp_path, allow_write=False)
    tool._snapshot_store.put(_snapshot())
    with pytest.raises(AgentError) as exc:
        tool.run(
            _params("apply", apply_fix=True, fields=["property:Volume"]),
            context,
        )
    assert exc.value.code == "PERMISSION_DENIED"
    assert "ak.wwise.core.object.setProperty" not in _write_procedures(writes)
    tool.begin_undo_group.assert_not_called()


def test_apply_with_apply_fix_writes_inside_undo_group(tmp_path):
    tool, context, _resolver, writes = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    ended = []

    class Undo:
        def end_group(self, name):
            ended.append(name)

    tool.begin_undo_group = MagicMock(return_value=Undo())
    result = tool.run(
        _params("apply", apply_fix=True, fields=["property:Volume"]),
        context,
    )
    assert "ak.wwise.core.object.setProperty" in _write_procedures(writes)
    assert ended == ["Property Copy Apply"]
    assert result.success is True
    assert result.can_fix is False
    assert result.items[0]["status"] == "ok"


def test_cli_mixed_apply_marks_failed_field_and_unsuccessful_run(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    original = tool.call_waapi

    def reject_reference(procedure, args):
        if procedure.endswith("setReference"):
            raise RuntimeError("Reference rejected")
        return original(procedure, args)

    tool.call_waapi = reject_reference
    result = tool.run(
        _params("apply", apply_fix=True, fields=["property:Volume", "reference:OutputBus"]),
        context,
    )
    assert result.success is False
    assert [item["status"] for item in result.items] == ["ok", "fail"]
    assert "1 field(s); 1 failed" in result.message


def test_modern_discovery_and_values_match_legacy_snapshot_key():
    tool = PropertyCopyTool()
    tool._get_property_reference_names = MagicMock(return_value=({"IsZeroLatency"}, set()))
    props, _ = tool._discover_copyable_fields(SOUND["id"], "Sound")
    assert props == ["IsZeroLantency"]

    tool.safe_call_waapi = MagicMock(return_value={"return": [{"id": SOUND["id"], "@@IsZeroLatency": False}]})
    values, _ = tool._read_object_fields(SOUND["id"], props, [])
    assert values == {"IsZeroLantency": False}


def test_gui_execute_delegates_to_shared_run(tmp_path):
    tool, _, _, _ = _make_tool(tmp_path)
    tool.run = MagicMock(wraps=tool.run)
    result = tool.execute(None)
    params, context = tool.run.call_args.args
    assert params["tool_params"] == {"mode": "absorb"}
    assert context.interactive
    assert result.items[0]["source_id"] == SOUND["id"]


def test_cli_compare_uses_named_snapshot_and_all_targets(tmp_path):
    second = {**SOUND, "id": "other", "name": "Other"}
    tool, context, _, _ = _make_tool(tmp_path, [SOUND, second])
    tool._snapshot_store.put(_snapshot())
    params = _params("compare", fields=["property:Volume"])
    params["tool_params"]["snapshot"] = {"properties": {"Volume": 99}}
    result = tool.run(params, context)
    assert result.success
    assert [(item["object_id"], item["snapshot_value"]) for item in result.items] == [
        (SOUND["id"], "-6.0"), ("other", "-6.0"),
    ]
