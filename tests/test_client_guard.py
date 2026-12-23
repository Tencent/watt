# -*- coding: utf-8 -*-
"""Permission proxy, CLI execution_mode gating, and native run() contract."""

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.base_tool import BaseTool, ToolContext
from watt.tools.client_guard import PermissionAwareClientProxy, wrap_waapi_client
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.manager import ToolManager
from watt.tools.utils import ToolWaapiHelper


WRITE_PROCEDURE = "ak.wwise.core.object.setProperty"
READ_PROCEDURE = "ak.wwise.core.object.get"
PLAYBACK_PROCEDURE = "ak.soundengine.postEvent"
SAVE_PROCEDURE = "ak.wwise.core.project.save"


class _FakeClient:
    def __init__(self):
        self.calls = []
        self.subs = []
        self.tag = "raw"

    def call(self, procedure, *args, **kwargs):
        self.calls.append((procedure, args, kwargs))
        return {"procedure": procedure, "ok": True}

    def subscribe(self, procedure, *args, **kwargs):
        self.subs.append((procedure, args, kwargs))
        return {"unsub": True}

    def disconnect(self):
        return True


class _AdapterTool(BaseTool):
    """Uses BaseTool.run (no native override)."""

    def execute(self, page):
        return None


class _NativeCliTool(BaseTool):
    _cli_supported = True

    def execute(self, page):
        return None

    def run(self, params, context):
        return None


class _DeclaredWithoutRun(BaseTool):
    _cli_supported = True

    def execute(self, page):
        return None


def _translator(key, *args):
    return key if not args else key.format(*args)


def _context(*, execution_mode="gui", policy=None, client=None, headless=False):
    return ToolContext(
        translator=_translator,
        headless=headless,
        execution_mode=execution_mode,
        permission_policy=policy,
        connection_client_getter=(lambda: client) if client is not None else None,
    )


def test_wrap_returns_raw_client_when_policy_is_none():
    client = _FakeClient()
    assert wrap_waapi_client(client, None) is client
    assert wrap_waapi_client(None, PermissionPolicy()) is None


def test_proxy_blocks_write_call_without_permission():
    client = _FakeClient()
    proxy = wrap_waapi_client(client, PermissionPolicy())
    assert isinstance(proxy, PermissionAwareClientProxy)

    with pytest.raises(AgentError) as excinfo:
        proxy.call(WRITE_PROCEDURE, {"object": "{id}"})
    assert excinfo.value.code == "PERMISSION_DENIED"
    assert client.calls == []

    result = proxy.call(READ_PROCEDURE, {"from": {"id": ["{id}"]}})
    assert result["ok"] is True
    assert client.calls == [(READ_PROCEDURE, ({"from": {"id": ["{id}"]}},), {})]


def test_proxy_blocks_playback_subscribe_without_permission():
    client = _FakeClient()
    proxy = wrap_waapi_client(client, PermissionPolicy())

    with pytest.raises(AgentError) as excinfo:
        proxy.subscribe(PLAYBACK_PROCEDURE, lambda *_: None)
    assert excinfo.value.code == "PERMISSION_DENIED"
    assert client.subs == []

    allowed = wrap_waapi_client(client, PermissionPolicy(allow_playback=True))
    allowed.subscribe(PLAYBACK_PROCEDURE, lambda *_: None)
    assert client.subs[0][0] == PLAYBACK_PROCEDURE


def test_proxy_allows_write_when_policy_grants_it():
    client = _FakeClient()
    policy = PermissionPolicy(allow_write=True, yes=True, dry_run=False)
    proxy = wrap_waapi_client(client, policy)
    assert proxy.call(WRITE_PROCEDURE)["ok"] is True
    assert proxy.call(SAVE_PROCEDURE)["ok"] is True
    assert [item[0] for item in client.calls] == [WRITE_PROCEDURE, SAVE_PROCEDURE]


def test_proxy_forwards_attributes():
    client = _FakeClient()
    proxy = wrap_waapi_client(client, PermissionPolicy())
    assert proxy.tag == "raw"
    assert proxy.disconnect() is True
    proxy.tag = "updated"
    assert client.tag == "updated"


def test_tool_context_returns_proxy_when_policy_present():
    client = _FakeClient()
    ctx = _context(execution_mode="cli", policy=PermissionPolicy(), client=client, headless=True)
    wrapped = ctx.connection_client
    assert isinstance(wrapped, PermissionAwareClientProxy)
    with pytest.raises(AgentError) as excinfo:
        wrapped.call(WRITE_PROCEDURE)
    assert excinfo.value.code == "PERMISSION_DENIED"

    exec_ctx = ToolExecutionContext(tool_context=ctx, permission_policy=ctx.permission_policy)
    assert exec_ctx.waapi_client is not client
    with pytest.raises(AgentError):
        exec_ctx.waapi_client.call(WRITE_PROCEDURE)


def test_webui_without_policy_passes_through_raw_client():
    client = _FakeClient()
    ctx = _context(execution_mode="web", policy=None, client=client, headless=True)
    assert ctx.connection_client is client
    assert client.call(WRITE_PROCEDURE)["ok"] is True

    exec_ctx = ToolExecutionContext(tool_context=ctx, headless=True)
    assert exec_ctx.waapi_client is client


def test_unacknowledged_save_blocks_mutation_and_allows_retry():
    tool = _AdapterTool()
    calls = []

    class Client:
        def call(self, procedure, args):
            calls.append(procedure)
            return None if len(calls) == 1 else {}

    tool._waapi_helper = ToolWaapiHelper(Client())
    with pytest.raises(RuntimeError, match="pre_mutation_save_failed"):
        tool.call_waapi(WRITE_PROCEDURE)
    assert calls == [SAVE_PROCEDURE]
    assert tool.call_waapi(WRITE_PROCEDURE) == {}
    assert calls == [SAVE_PROCEDURE, SAVE_PROCEDURE, WRITE_PROCEDURE]


def test_manager_adapter_wraps_client_when_policy_present():
    client = _FakeClient()
    ctx = _context(execution_mode="cli", policy=PermissionPolicy(), client=client, headless=True)
    manager = ToolManager(context=ctx, client=client)
    wrapped = manager._client_adapter.get_waapi()
    assert isinstance(wrapped, PermissionAwareClientProxy)
    with pytest.raises(AgentError) as excinfo:
        wrapped.call(WRITE_PROCEDURE)
    assert excinfo.value.code == "PERMISSION_DENIED"


def test_manager_adapter_passthrough_without_policy():
    client = _FakeClient()
    ctx = _context(execution_mode="web", policy=None, client=client, headless=True)
    manager = ToolManager(context=ctx, client=client)
    assert manager._client_adapter.get_waapi() is client


def test_require_cli_permission_uses_execution_mode_not_headless():
    tool = _AdapterTool()
    denying = PermissionPolicy()

    web_ctx = _context(execution_mode="web", policy=denying, client=_FakeClient(), headless=True)
    tool.set_context(web_ctx)
    tool._require_cli_permission_for_waapi(WRITE_PROCEDURE)

    gui_ctx = _context(execution_mode="gui", policy=denying, client=_FakeClient(), headless=False)
    tool.set_context(gui_ctx)
    tool._require_cli_permission_for_waapi(WRITE_PROCEDURE)

    cli_ctx = _context(execution_mode="cli", policy=denying, client=_FakeClient(), headless=True)
    tool.set_context(cli_ctx)
    with pytest.raises(AgentError) as excinfo:
        tool._require_cli_permission_for_waapi(WRITE_PROCEDURE)
    assert excinfo.value.code == "PERMISSION_DENIED"


def test_default_run_adapter_apply_fix_gated_on_cli_mode():
    tool = _AdapterTool()
    denying = PermissionPolicy()
    params = {"behavior": {"apply_fix": True}}

    web_ctx = _context(execution_mode="web", policy=denying, headless=True)
    tool.set_context(web_ctx)
    web_exec = ToolExecutionContext(
        tool_context=web_ctx, permission_policy=denying, headless=True,
    )
    assert tool.run(params, web_exec) is None

    cli_ctx = _context(execution_mode="cli", policy=denying, headless=True)
    tool.set_context(cli_ctx)
    cli_exec = ToolExecutionContext(
        tool_context=cli_ctx, permission_policy=denying, headless=True,
    )
    with pytest.raises(AgentError) as excinfo:
        tool.run(params, cli_exec)
    assert excinfo.value.code == "PERMISSION_DENIED"


def test_supports_cli_requires_native_run_override():
    flagged = _DeclaredWithoutRun()
    assert flagged.supports_cli() is False
    capabilities = flagged.get_cli_capabilities()
    assert capabilities["cli_supported"] is False
    assert capabilities["cli_mode"] == "unsupported"
    assert capabilities["unsupported_reason"] == BaseTool._cli_native_run_required_reason
    assert "run()" in capabilities["unsupported_reason"]
    assert flagged.get_cli_write_recipe() == BaseTool._cli_native_run_required_reason

    native = _NativeCliTool()
    assert native.supports_cli() is True
    assert native.get_cli_capabilities()["cli_supported"] is True
    assert native.get_cli_capabilities()["unsupported_reason"] == ""

    opted_out = _AdapterTool()
    assert opted_out.supports_cli() is False
    assert opted_out.get_cli_capabilities()["unsupported_reason"] == BaseTool._cli_unsupported_reason
