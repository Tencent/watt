"""Only the owner of a confirmed undo group can close it when work is cancelled."""
from types import SimpleNamespace

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.add_note.tool import AddNoteTool
from watt.tools.manager import _ClientAdapter
from watt.tools.utils import ToolUndoHelper, ToolWaapiHelper


BEGIN = "ak.wwise.core.undo.beginGroup"
END = "ak.wwise.core.undo.endGroup"
WRITE = "ak.wwise.core.object.setNotes"


class Client:
    def __init__(self, **responses):
        self.calls = []
        self.responses = responses

    def call(self, uri, args, **kwargs):
        self.calls.append((uri, args))
        reply = self.responses.get(uri, {})
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_cancel_without_group_never_touches_waapi():
    client = Client()
    helper = ToolWaapiHelper(client, is_cancelled_callback=lambda: True)
    undo = ToolUndoHelper(helper)
    undo.end_group()
    with pytest.raises(RuntimeError, match="cancelled"):
        undo.begin_group()
    undo.end_group()
    assert client.calls == []


def test_cancel_closes_only_owned_group_once_and_keeps_writes_blocked():
    client = Client()
    cancelled = False

    def callback():
        return cancelled

    helper = ToolWaapiHelper(client, is_cancelled_callback=callback, version_getter=lambda: "2017.1.9")
    owner = ToolUndoHelper(helper)
    owner.begin_group()
    cancelled = True
    ToolUndoHelper(helper).end_group()
    for uri in (WRITE, BEGIN, END, "ak.wwise.core.undo.cancelGroup"):
        with pytest.raises(RuntimeError, match="cancelled"):
            helper.call(uri, {})
    owner.end_group("Notes")
    owner.end_group("Repeated")
    assert helper.is_cancelled_callback is callback
    with pytest.raises(RuntimeError, match="cancelled"):
        helper.safe_call(WRITE, {})
    assert client.calls == [(BEGIN, {}), (END, {"displayName": "Notes"})]


def test_competing_group_cannot_consume_ownership():
    client = Client()
    helper = ToolWaapiHelper(client)
    first, second = ToolUndoHelper(helper), ToolUndoHelper(helper)
    first.begin_group()
    with pytest.raises(RuntimeError, match="already owns"):
        second.begin_group()
    second.end_group()
    with pytest.raises(RuntimeError, match="already owns"):
        helper.call(END, {})
    first.end_group()
    second.begin_group()
    first.end_group()
    second.end_group()
    assert [uri for uri, args in client.calls] == [BEGIN, END, BEGIN, END]


@pytest.mark.parametrize("reply", [None, {"error": "rejected"}, RuntimeError("network error")])
@pytest.mark.parametrize("procedure", [BEGIN, END])
def test_failed_group_rpc_is_visible_and_never_retried(procedure, reply):
    client = Client(**{procedure: reply})
    logs = []
    helper = ToolWaapiHelper(client, logger=logs.append)
    undo = ToolUndoHelper(helper)
    if procedure == END:
        undo.begin_group()
        helper.set_is_cancelled_callback(lambda: True)
    with pytest.raises(RuntimeError):
        undo.begin_group() if procedure == BEGIN else undo.end_group()
    undo.end_group()
    assert procedure in logs[-1]
    assert [uri for uri, args in client.calls] == ([BEGIN] if procedure == BEGIN else [BEGIN, END])


def test_permission_wrapper_renewal_is_safe_but_reconnection_does_not_close_someone_elses_group():
    original, replacement = Client(), Client()
    clients = [original]
    context = SimpleNamespace(permission_policy=PermissionPolicy())
    helper = ToolWaapiHelper(_ClientAdapter(clients, lambda: context))
    undo = ToolUndoHelper(helper)
    undo.begin_group()
    with pytest.raises(AgentError):
        helper.call(WRITE, {})
    undo.end_group()
    undo.begin_group()
    clients[0] = replacement
    helper.set_is_cancelled_callback(lambda: True)
    with pytest.raises(RuntimeError, match="connection changed"):
        undo.end_group()
    assert [uri for uri, args in original.calls] == [BEGIN, END, BEGIN]
    assert not replacement.calls


def test_cancel_during_batch_write_closes_group_without_extra_business_calls():
    tool = AddNoteTool()
    calls = []

    def call(uri, args, **kwargs):
        calls.append(uri)
        if uri.endswith("object.get"):
            return {"return": [{"id": key, "notes": ""} for key in args["from"]["id"]]}
        if uri == WRITE:
            tool.cancel()
        return {}

    helper = ToolWaapiHelper(SimpleNamespace(call=call), is_cancelled_callback=tool.is_cancelled)
    tool.set_waapi_helper(helper)
    result = tool.run({
        "target": {"mode": "ids", "ids": ["A", "B"]}, "tool_params": {"content": "test"},
        "behavior": {"apply_fix": True},
    }, None)
    assert not result.success and result.plan["summary"]["updated"] == 0
    assert calls[-3:] == [BEGIN, WRITE, END]
