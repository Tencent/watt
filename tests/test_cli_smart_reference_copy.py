# -*- coding: utf-8 -*-
"""CLI contract tests for smart_reference_copy (no live Wwise)."""

from unittest.mock import MagicMock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.smart_reference_copy.tool import (
    CopyParams,
    CopyReportRow,
    ScanPlan,
    SmartReferenceCopyTool,
)
from watt.tools.threading import ToolExecutionError

ACTOR_OBJECT = {
    "id": "{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}",
    "name": "SFX",
    "type": "ActorMixer",
    "path": "\\Actor-Mixer Hierarchy\\Default Work Unit\\SFX",
}

SCHEMA_FIELDS = (
    "actor_parent_path",
    "event_parent_path",
    "bank_parent_path",
    "search",
    "replace",
)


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


def _scan_plan(source=None):
    obj = source or ACTOR_OBJECT
    return ScanPlan(
        roots=[obj],
        source_objects=[obj],
        selection_category="actor",
        object_by_id={obj["id"]: obj},
    )


@pytest.mark.parametrize("version", ["2025.1.13.9318", "2026.1.5.9357"])
def test_containers_scan_and_destination_resolve_to_native_paths(version):
    from watt.tools.base_tool import ToolContext

    tool = SmartReferenceCopyTool()
    tool._context = ToolContext(wwise_version_getter=lambda: version)
    selected = dict(ACTOR_OBJECT, path=r"\Containers\Default Work Unit\SFX", type="PropertyContainer")
    tool.safe_call_waapi = MagicMock(return_value={"return": [selected]})
    assert tool._resolve_cli_source_objects({"mode": "paths", "paths": [selected["path"]]}, None) == [selected]
    with pytest.raises(ToolExecutionError):
        tool._resolve_cli_source_objects({"mode": "paths", "paths": [r"\Containers\Other"]}, None)
    assert tool._classify_selection([selected]) == "actor"
    params = tool._copy_params_from_mapping({"actor_parent_path": r"\Actor-Mixer Hierarchy\Copy"}, execute_copy=False)
    assert params.actor_parent_path == r"\Containers\Copy"
    tool._get_object_by_path = lambda path: {"id": "copy", "path": path}
    tool._last_plan = _scan_plan(selected)
    assert tool._validate_target_paths(params, None) == {r"\Containers\Copy": "copy"}
    with pytest.raises(ToolExecutionError):
        tool._classify_selection([dict(selected, path=r"\ContainersExtra\Other")])


def _preview_row():
    return CopyReportRow(
        item_type="ActorMixer",
        source_name="SFX",
        source_path=ACTOR_OBJECT["path"],
        target_name="SFX",
        target_path="\\Actor-Mixer Hierarchy\\Copy\\SFX",
        status="Preview",
        detail="preview",
        category="objects",
    )


def _copied_row():
    return CopyReportRow(
        item_type="Actor-Mixer Root",
        source_name="SFX",
        source_path=ACTOR_OBJECT["path"],
        target_name="SFX",
        target_path="\\Actor-Mixer Hierarchy\\Copy\\SFX",
        status="Copied",
        detail="copied",
        category="objects",
    )


def _make_tool(objects=None, *, allow_write=False):
    objects = objects if objects is not None else [ACTOR_OBJECT]
    tool = SmartReferenceCopyTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    plan = _scan_plan(objects[0] if objects else ACTOR_OBJECT)
    tool._build_scan_plan = MagicMock(return_value=plan)
    tool._build_preview_rows = MagicMock(return_value=[_preview_row()])
    tool._execute_copy = MagicMock(return_value=[_copied_row()])
    tool._validate_target_paths = MagicMock()
    resolver = _FakeResolver(objects)
    policy = PermissionPolicy(
        allow_write=allow_write,
        yes=allow_write,
        dry_run=not allow_write,
    )
    context = ToolExecutionContext(
        tool_context=_FakeToolContext(resolver),
        page=None,
        permission_policy=policy,
        headless=True,
    )
    return tool, context, resolver, plan


def _params(*, apply_fix=False, target=None, tool_params=None):
    payload = {
        "target": target or {"mode": "selection"},
        "behavior": {"apply_fix": apply_fix},
        "tool_params": tool_params or {
            "actor_parent_path": "\\Actor-Mixer Hierarchy\\Copy",
            "event_parent_path": "\\Events\\Copy",
            "bank_parent_path": "\\SoundBanks\\Copy",
            "search": "Old",
            "replace": "New",
        },
    }
    return payload


def test_supports_cli_and_native_capabilities():
    tool = SmartReferenceCopyTool()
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


def test_param_schema_fields_live_under_tool_params():
    schema = SmartReferenceCopyTool().get_param_schema()
    properties = schema["properties"]
    tool_params = properties["tool_params"]["properties"]
    for name in SCHEMA_FIELDS:
        assert name in tool_params
        assert tool_params[name]["type"] == "string"
        assert name not in properties
    assert "execute_copy" not in tool_params
    assert "execute_copy" not in properties
    assert "target" in properties
    assert "behavior" in properties


def test_validate_params_accepts_string_tool_params():
    tool = SmartReferenceCopyTool()
    ok, message = tool.validate_params(_params())
    assert ok is True
    assert message == ""
    ok, message = tool.validate_params({})
    assert ok is True
    assert message == ""


def test_validate_params_rejects_bad_types():
    tool = SmartReferenceCopyTool()
    ok, message = tool.validate_params("not-an-object")
    assert ok is False
    assert "JSON object" in message

    ok, message = tool.validate_params({"tool_params": ["actor_parent_path"]})
    assert ok is False
    assert message == "tool_params must be a JSON object."

    ok, message = tool.validate_params({
        "tool_params": {"actor_parent_path": 123},
    })
    assert ok is False
    assert message == "tool_params.actor_parent_path must be a string."


def test_apply_fix_false_scans_plan_and_does_not_copy():
    tool, context, resolver, plan = _make_tool()
    params = _params(apply_fix=False, target={"mode": "ids", "ids": [ACTOR_OBJECT["id"]]})

    result = tool.run(params, context)

    assert resolver.calls == [{"mode": "ids", "ids": [ACTOR_OBJECT["id"]]}]
    tool._build_scan_plan.assert_called_once_with([ACTOR_OBJECT], "actor", page=None)
    tool._build_preview_rows.assert_called_once()
    tool._execute_copy.assert_not_called()
    tool._validate_target_paths.assert_not_called()
    assert result.success is True
    assert result.can_fix is True
    assert result.filename_base == "SmartReferenceCopyPreview"
    assert result.items[0].status == "Preview"
    assert result.headers == tool._result_headers()
    assert result.row_func(result.items[0]) == [
        "ActorMixer",
        "SFX",
        ACTOR_OBJECT["path"],
        "SFX",
        "\\Actor-Mixer Hierarchy\\Copy\\SFX",
        "Preview",
        "preview",
    ]
    assert tool._last_plan is plan


def test_apply_with_failed_copy_row_is_unsuccessful():
    tool, context, _, _ = _make_tool(allow_write=True)
    failed = tool._failed_row("Actor-Mixer Root", ACTOR_OBJECT, "Copy failed")
    tool._execute_copy.return_value = [_copied_row(), failed]
    result = tool.run(_params(apply_fix=True), context)
    assert result.success is False
    assert result.items[-1].detail == "Copy failed"


def test_apply_fix_true_copies_after_scan_with_write_permission():
    tool, context, resolver, plan = _make_tool(allow_write=True)
    params = _params(apply_fix=True, target={"mode": "paths", "paths": [ACTOR_OBJECT["path"]]})

    result = tool.run(params, context)

    assert resolver.calls == [{"mode": "paths", "paths": [ACTOR_OBJECT["path"]]}]
    tool._build_scan_plan.assert_called_once()
    tool._validate_target_paths.assert_called_once()
    tool._execute_copy.assert_called_once()
    copy_plan, copy_params, page = tool._execute_copy.call_args.args
    assert copy_plan is plan
    assert isinstance(copy_params, CopyParams)
    assert copy_params.execute_copy is True
    assert copy_params.actor_parent_path == "\\Actor-Mixer Hierarchy\\Copy"
    assert copy_params.search == "Old"
    assert copy_params.replace == "New"
    assert page is None
    assert result.success is True
    assert result.can_fix is False
    assert result.filename_base == "SmartReferenceCopyReport"
    assert result.items[0].status == "Copied"


def test_apply_fix_true_without_write_permission_does_not_copy():
    tool, context, _resolver, _plan = _make_tool(allow_write=False)
    params = _params(apply_fix=True)

    with pytest.raises(AgentError) as exc_info:
        tool.run(params, context)

    assert exc_info.value.code == "PERMISSION_DENIED"
    tool._build_scan_plan.assert_not_called()
    tool._execute_copy.assert_not_called()
    tool._validate_target_paths.assert_not_called()


def test_run_raises_when_target_resolves_empty():
    tool, context, _resolver, _plan = _make_tool(objects=[])

    with pytest.raises(ToolExecutionError) as exc_info:
        tool.run(_params(apply_fix=False), context)

    assert exc_info.value.recoverable is True
    tool._build_scan_plan.assert_not_called()
    tool._execute_copy.assert_not_called()


def test_gui_execute_delegates_to_run_preview(tmp_path):
    tool = SmartReferenceCopyTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool._read_params = lambda: CopyParams(execute_copy=False)
    tool.safe_call_waapi = lambda *a: {"return": [{"id": "P", "filePath": str(tmp_path / "A.wproj")}]}
    tool._resolve_cli_source_objects = lambda target, context: [ACTOR_OBJECT]
    plan = _scan_plan()
    tool._build_scan_plan = MagicMock(return_value=plan)
    tool._build_preview_rows = MagicMock(return_value=[_preview_row()])
    tool._execute_copy = MagicMock()
    tool._emit_scan_results = MagicMock()
    tool._log_plan_summary = MagicMock()

    result = tool.execute(None)

    tool._build_scan_plan.assert_called_once()
    tool._execute_copy.assert_not_called()
    assert result.filename_base == "SmartReferenceCopyPreview"
    assert result.can_fix is True
    assert result.items[0].status == "Preview"


def test_gui_execute_apply_refuses_plan_without_scan_evidence():
    tool = SmartReferenceCopyTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool._last_plan = _scan_plan()
    tool._read_params = lambda: CopyParams(
        execute_copy=True,
        actor_parent_path="\\Actor-Mixer Hierarchy\\Copy",
        event_parent_path="\\Events\\Copy",
        bank_parent_path="\\SoundBanks\\Copy",
    )
    tool._resolve_cli_source_objects = MagicMock(
        side_effect=AssertionError("interactive apply should reuse last plan")
    )
    tool._build_scan_plan = MagicMock(
        side_effect=AssertionError("interactive apply should reuse last plan")
    )
    tool._build_preview_rows = MagicMock(return_value=[_preview_row()])
    tool._emit_scan_results = MagicMock()
    tool._validate_target_paths = MagicMock()
    tool._execute_copy = MagicMock(return_value=[_copied_row()])
    tool._log_report_rows = MagicMock()

    result = tool.execute(None)

    assert not result.success
    tool._execute_copy.assert_not_called()
