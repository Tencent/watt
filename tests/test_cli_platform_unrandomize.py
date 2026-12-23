# -*- coding: utf-8 -*-
"""CLI contract tests for Platform Unrandomize."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.agent import cli
from watt.agent.runtime import AgentRuntime
from watt.tools.base_tool import ToolContext
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool, _ContainerPlan
from watt.webui.page_adapter import apply_params_to_tool


PROJECT_GUID = "{AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA}"
WINDOWS_GUID = "11111111-1111-1111-1111-111111111111"
CHILD_GUID = "33333333-3333-3333-3333-333333333333"
KEPT_GUID = "44444444-4444-4444-4444-444444444444"


class _BoomWidget:
    def __getattr__(self, name):
        raise AssertionError(f"CLI run must not use _param_widget.{name}")


class _Resolver:
    def __init__(self, objects):
        self.objects = list(objects)

    def resolve(self, target):
        return list(self.objects)


class _FakePolicy:
    def __init__(self):
        self.write_reasons = []
        self.filesystem_reasons = []

    def require_write(self, reason=""):
        self.write_reasons.append(reason)

    def require_filesystem(self, reason=""):
        self.filesystem_reasons.append(reason)


class _ToolContext:
    def __init__(self, objects, project_file=""):
        self.target_resolver = _Resolver(objects)
        self.project_file_path = project_file


def _write_wproj(tmp_path: Path) -> Path:
    path = tmp_path / "game.wproj"
    path.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<WwiseDocument Type="Project" SchemaVersion="80" WwiseVersion="v2017.1.9">
  <ProjectInfo><Project ID="{AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA}" Name="game">
    <Platforms>
      <Platform Name="Windows" ID="{11111111-1111-1111-1111-111111111111}"/>
      <Platform Name="Android" ID="{22222222-2222-2222-2222-222222222222}"/>
    </Platforms>
  </Project></ProjectInfo>
</WwiseDocument>
""",
        encoding="utf-8",
    )
    return path


def _plan():
    return _ContainerPlan(
        container_id="{55555555-5555-5555-5555-555555555555}",
        container_name="RandFoot",
        container_path="\\Actor-Mixer Hierarchy\\RandFoot",
        kept_child={"id": f"{{{KEPT_GUID}}}", "name": "Keep"},
        to_disable=[{"id": f"{{{CHILD_GUID}}}", "name": "Drop"}],
    )


def _context(objects, policy=None, project_file=""):
    return ToolExecutionContext(
        tool_context=_ToolContext(objects, project_file),
        permission_policy=policy,
        headless=True,
        params={},
        target={"mode": "ids", "ids": [obj.get("id") for obj in objects]},
    )


def _tool():
    tool = PlatformUnrandomizeTool()
    tool._param_widget = _BoomWidget()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    return tool


def test_supports_cli_native_ready():
    tool = PlatformUnrandomizeTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["can_fix"] is True
    assert caps["mutates_project"] is True
    assert caps["supports_targets"] == ["selection", "ids", "paths"]
    assert not caps.get("unsupported_reason")


def test_schema_requires_platforms_array():
    schema = PlatformUnrandomizeTool().get_param_schema()
    tool_params = schema["properties"]["tool_params"]
    assert schema["allOf"][0]["else"]["properties"]["tool_params"]["required"] == ["platforms"]
    assert schema["allOf"][0]["then"]["properties"]["tool_params"]["required"] == ["project_file"]
    assert tool_params["properties"]["platforms"]["type"] == "array"
    assert "project_file" in tool_params["properties"]


def test_validate_params_requires_non_empty_platform_strings():
    tool = PlatformUnrandomizeTool()
    ok, error = tool.validate_params({"tool_params": {}})
    assert ok is False
    assert "platforms" in error
    ok, error = tool.validate_params({"tool_params": {"platforms": []}})
    assert ok is False
    ok, error = tool.validate_params({"tool_params": {"platforms": ["  "]}})
    assert ok is False
    ok, error = tool.validate_params({"tool_params": {"platforms": ["Windows", "Android"]}})
    assert ok is True


def _request(path=None, platforms=None):
    params = {"target": {"mode": "ids", "ids": [_plan().container_id]},
              "tool_params": {"platforms": platforms or ["Windows", "Android"]},
              "behavior": {"apply_fix": False}}
    if path is not None:
        params["tool_params"]["project_file"] = str(path)
    return params


def _online(project, *, tool=None):
    tool = tool or _tool()
    plan = _plan()
    root = {"id": plan.container_id, "name": plan.container_name, "type": "RandomSequenceContainer",
            "path": plan.container_path}

    def read(procedure, args, options):
        assert procedure == "ak.wwise.core.object.get"
        if args["from"] == {"ofType": ["Project"]}:
            assert set(options["return"]) >= {"id", "filePath"}
            return {"return": [{"id": PROJECT_GUID, "filePath": str(project)}]}
        assert args["from"] == {"id": [plan.container_id]}
        if "transform" not in args:
            return {"return": [{"id": plan.container_id, "@RandomOrSequence": 1}]}
        if args["transform"] == [{"select": ["descendants"]}]:
            return {"return": []}
        assert args["transform"] == [{"select": ["children"]}]
        return {"return": [{**child, "type": "Sound"} for child in (plan.kept_child, *plan.to_disable)]}

    tool.safe_call_waapi = MagicMock(side_effect=read)
    tool.call_waapi = MagicMock(side_effect=AssertionError("No WAAPI mutation expected"))
    return tool, root


@pytest.mark.parametrize("explicit", [True, False])
def test_online_preview_offers_a_separate_wwu_request_and_never_applies(tmp_path, explicit):
    project = _write_wproj(tmp_path)
    tool, root = _online(project)
    policy = _FakePolicy()
    request = _request(project if explicit else None, [WINDOWS_GUID, "android"])
    result = tool.run(request, _context([root], policy, str(project)))

    assert result.success and not result.can_fix, result.message
    assert result.plan["read_only"] and result.plan["project_guid"] == PROJECT_GUID
    assert result.plan["backend"] == "waapi" and "plan_id" not in result.plan
    preview = result.plan["wwu_preview"]
    assert preview == {
        "target": request["target"],
        "behavior": {"backend": "wwu", "apply_fix": False},
        "tool_params": {"project_file": str(project), "platforms": ["Android", "Windows"]},
    }
    assert tool.validate_params(preview) == (True, "")
    assert not policy.write_reasons and not policy.filesystem_reasons
    tool.call_waapi.assert_not_called()
    assert len(result.items) == 1
    item = result.items[0]
    assert item["container_id"] == _plan().container_id
    assert item["container_path"] == _plan().container_path
    assert item["disabled_per_platform"] == {"Windows": 1, "Android": 1}
    assert result.row_func(item)[:3] == ["RandFoot", _plan().container_path, "Keep"]


@pytest.mark.parametrize("source", ["explicit", "context", "nested", "switched"])
def test_identical_guid_different_copy_never_produces_a_handoff(tmp_path, source):
    project = _write_wproj(tmp_path)
    (tmp_path/"copy").mkdir()
    copy = _write_wproj(tmp_path/"copy")
    tool, root = _online(project)
    context = _context([root], project_file=str(copy) if source == "nested" else "")
    if source == "context":
        context.project_file_path = str(copy)
    if source == "switched":
        tool._scan_plans = MagicMock(return_value=[_plan()])
        tool.safe_call_waapi.side_effect = [
            {"return": [{"id": PROJECT_GUID, "filePath": str(p)}]} for p in (project, copy)]
    result = tool.run(_request(copy if source == "explicit" else None), context)
    assert not result.success and not result.can_fix and not result.plan
    tool.call_waapi.assert_not_called()
    assert project.read_bytes() == copy.read_bytes()


@pytest.mark.parametrize("failure", ["wrong_guid", "no_guid", "no_path", "ambiguous", "offline", "disk_id", "nil"])
def test_missing_or_inconsistent_project_evidence_blocks_online_scan(tmp_path, failure):
    project = _write_wproj(tmp_path)
    tool, root = _online(project)
    row = {"id": PROJECT_GUID, "filePath": str(project)}
    if failure == "wrong_guid":
        row["id"] = KEPT_GUID
    elif failure == "no_guid":
        del row["id"]
    elif failure == "no_path":
        del row["filePath"]
    elif failure in ("disk_id", "nil"):
        other = "{00000000-0000-0000-0000-000000000000}" if failure == "nil" else ""
        project.write_text(project.read_text().replace(PROJECT_GUID, other))
        if other:
            row["id"] = other
    tool.safe_call_waapi.side_effect = None
    tool.safe_call_waapi.return_value = None if failure == "offline" else {
        "return": [row] * (2 if failure == "ambiguous" else 1)}
    tool._scan_plans = MagicMock()
    result = tool.run(_request(project), _context([root], project_file=str(project)))
    assert not result.success and not result.plan
    tool._scan_plans.assert_not_called()


@pytest.mark.parametrize("behavior,mode", [
    ({"apply_fix": True}, "scan"), ({"backend": "waapi", "apply_fix": True}, "scan"),
    ({"dry_run": False}, "scan"), ({"plan_id": "a"*64}, "scan"), ({"recover": True}, "scan"),
    ({"apply_fix": False}, "apply"),
])
def test_online_apply_rejected_even_with_write_permissions(tmp_path, behavior, mode):
    project = _write_wproj(tmp_path)
    tool, root = _online(project)
    params = _request(project)
    params["behavior"] = behavior
    params["tool_params"]["mode"] = mode
    valid, message = tool.validate_params(params)
    assert not valid and "behavior.backend=wwu" in message
    policy = _FakePolicy()
    result = tool.run(params, _context([root], policy))
    assert not result.success and not result.can_fix and "behavior.backend=wwu" in result.message
    assert not policy.write_reasons and not policy.filesystem_reasons
    tool.safe_call_waapi.assert_not_called()
    tool.call_waapi.assert_not_called()


@pytest.mark.parametrize("explicit", [False, True])
def test_cli_apply_without_wwu_fails_before_waapi_connection(tmp_path, monkeypatch, explicit):
    def unexpected(*args, **kwargs):
        pytest.fail("Online --apply reached the WAAPI connection or implementation")

    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", unexpected)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", unexpected)
    monkeypatch.setattr(PlatformUnrandomizeTool, "run", unexpected)
    request = _request()
    if explicit:
        request["behavior"]["backend"] = "waapi"
    argv = ["tools", "run", "platform_unrandomize", "--apply", "--params-json",
            json.dumps(request), "--artifact-dir", str(tmp_path)]
    code, result = cli._run(cli.build_parser().parse_args(argv))
    assert code != 0 and result["error"]["code"] == "PARAM_ERROR", result
    assert "behavior.backend=wwu" in result["error"]["message"]


def test_modern_project_retains_read_only_scan_without_unsupported_wwu_handoff(tmp_path):
    project = _write_wproj(tmp_path)
    project.write_text(project.read_text().replace("v2017.1.9", "v2022.1.0"))
    tool, root = _online(project)
    result = tool.run(_request(project), _context([root]))
    assert result.success and result.items and not result.can_fix
    assert result.plan["read_only"] and "wwu_preview" not in result.plan


@pytest.mark.parametrize("bad_platform", ["DoesNotExist", {"id": WINDOWS_GUID, "name": "Android"}])
def test_unresolved_or_stale_platform_is_an_error(tmp_path, bad_platform):
    project = _write_wproj(tmp_path)
    tool, root = _online(project)
    tool._scan_plans = MagicMock()
    result = tool.run(_request(project, ["Windows", bad_platform]), _context([root]))
    assert not result.success and not result.plan
    tool._scan_plans.assert_not_called()


@pytest.mark.parametrize("query", ["descendants", "mode", "children"])
def test_failed_waapi_read_does_not_claim_clean_scan(tmp_path, query):
    project = _write_wproj(tmp_path)
    tool, root = _online(project)
    original = tool.safe_call_waapi.side_effect

    def fail(procedure, args, options):
        if args.get("transform") == [{"select": [query]}]:
            return None
        if query == "mode" and "@RandomOrSequence" in options["return"]:
            return {"return": [{"id": root["id"]}]}
        return original(procedure, args, options)

    tool.safe_call_waapi.side_effect = fail
    result = tool.run(_request(project), _context([root]))
    assert not result.success and not result.plan


def test_panel_scan_does_not_offer_live_apply_even_with_old_cached_plan(tmp_path):
    project = _write_wproj(tmp_path)
    tool, root = _online(project, tool=PlatformUnrandomizeTool())
    policy = _FakePolicy()
    tool.set_context(ToolContext(target_resolver=_Resolver([root]), permission_policy=policy))
    tool.show_confirm_dialog = MagicMock()
    runtime = SimpleNamespace(push_event=MagicMock(), _platform_plans=[_plan()])
    params = {"mode": "scan", "platforms": [{"name": "Windows", "id": WINDOWS_GUID}],
              "project_file": str(project), "auto_fix": True}
    apply_params_to_tool(tool, params, runtime)
    result = tool.execute(None)
    assert result.success and not result.can_fix and result.plan["wwu_preview"]
    assert runtime._platform_plans[0].container_id == _plan().container_id
    runtime.push_event.assert_any_call("platform_plans", [{
        "container_name": "RandFoot", "container_path": _plan().container_path,
        "kept": "Keep", "disable_count": 1,
    }])
    tool.show_confirm_dialog.assert_not_called()
    apply_params_to_tool(tool, {**params, "mode": "apply"}, runtime)
    rejected = tool.execute(None)
    assert not rejected.success and not runtime._platform_plans
    tool.call_waapi.assert_not_called()
    assert not policy.write_reasons and not policy.filesystem_reasons


def test_panel_refresh_emits_verified_platforms_and_project_without_scanning(tmp_path):
    project = _write_wproj(tmp_path)
    tool, _ = _online(project, tool=PlatformUnrandomizeTool())
    tool.set_context(ToolContext(project_file_path_getter=lambda: str(project)))
    tool._scan_plans = MagicMock()
    runtime = SimpleNamespace(push_event=MagicMock())
    apply_params_to_tool(tool, {"mode": "refresh"}, runtime)
    assert tool.execute(None) is None
    runtime.push_event.assert_any_call("platform_platforms", [
        {"name": "Windows", "id": WINDOWS_GUID},
        {"name": "Android", "id": "22222222-2222-2222-2222-222222222222"},
    ])
    runtime.push_event.assert_any_call("platform_project_file", str(project))
    tool._scan_plans.assert_not_called()
