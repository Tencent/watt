"""Probe the connection used by tools, including the real transport error contracts."""
import io
import json
import urllib.error
import urllib.request
from unittest.mock import Mock

import pytest

from watt.core.waapi_compat import Capability, CapabilityRegistry
from watt.core.waapi_compat.probe import GET_FUNCTIONS, GET_INFO
from watt.core.wapi.connection_manager import WapiConnectionManager

TYPES = "ak.wwise.core.object.getTypes"
PROJECT = "ak.wwise.core.getProjectInfo"
PING = "ak.wwise.core.ping"


@pytest.mark.parametrize("transport", ["wamp", "http"])
def test_probe_does_not_count_failed_or_rewritten_calls(monkeypatch, transport):
    calls = []
    info = {"version": "2017.1.9", "projectPath": "Game.wproj"}
    if transport == "wamp":
        from autobahn.wamp import ApplicationError
        from waapi import WaapiClient, WaapiRequestFailed
        from watt.core.wapi.discovery import open_wamp_client

        def request(self, uri, *args, **kwargs):
            calls.append(uri)
            if uri == GET_INFO:
                return info
            raise WaapiRequestFailed(ApplicationError("wamp.error.no_such_procedure"))

        monkeypatch.setattr(WaapiClient, "__init__", lambda self, *a, **kw: setattr(self, "_decoupler", None))
        monkeypatch.setattr(WaapiClient, "call", request)
        client = open_wamp_client("ws://localhost/waapi")
    else:
        from watt.core.wapi.http_client import HttpWaapiClient

        def urlopen(request, **kwargs):
            uri = json.loads(request.data)["uri"]
            calls.append(uri)
            if uri == GET_INFO:
                return io.BytesIO(json.dumps(info).encode())
            raise urllib.error.HTTPError(request.full_url, 400, "Unsupported URI", {}, io.BytesIO())

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        client = HttpWaapiClient(verify=False)

    manager = WapiConnectionManager()
    monkeypatch.setattr(manager, "_create_waapi_client", lambda: client)
    assert manager.connect_and_wait(2)
    manager._thread_pool.shutdown(wait=True)  # Probing runs after the handshake.
    assert (manager.wwise_version_year, manager.wwise_version) == ("2017", "2017.1.9")
    snapshot = manager.capability_snapshot
    assert not snapshot.available_procedures
    assert calls == [GET_INFO, GET_INFO, TYPES, PROJECT, PING]
    caps = manager.get_capabilities()
    assert not any(caps.supports_procedure(uri) for uri in (GET_FUNCTIONS, TYPES, PROJECT, PING))
    assert caps.supports_procedure("ak.wwise.core.object.get")
    # The ordinary call path still provides compatibility for old Wwise.
    assert manager.client.call(PROJECT) == info
    assert calls[-1] == GET_INFO
    manager.shutdown()


def test_invalid_reflection_does_not_override_partial_probe_or_retry():
    manager = WapiConnectionManager()
    responses = {
        GET_INFO: {"version": "2025.1"},
        GET_FUNCTIONS: {"functions": [GET_INFO, "not a URI"]},
        TYPES: {"return": [{"type": "Sound"}]},
        PROJECT: {"error": "No project"},
        PING: {"isAvailable": False},  # A modal dialog does not make this URI unsupported.
    }
    client = Mock()
    client.call.side_effect = lambda uri, *a, **kw: responses[uri]
    manager._bind_client(client)
    snapshot = manager.probe_version_capabilities()
    assert [call.args[0] for call in client.call.call_args_list].count(GET_FUNCTIONS) == 1
    assert not snapshot.probe_complete
    assert snapshot.available_procedures == {TYPES, PING}
    assert snapshot.unavailable_procedures == {GET_FUNCTIONS, PROJECT}
    assert not manager.get_capabilities().supports_procedure(PROJECT)


def test_year_only_can_use_reflection_and_complete_list_wins():
    manager = WapiConnectionManager()
    client = Mock()
    client.call.side_effect = [{"version": "2017"}, {"functions": [GET_INFO, GET_FUNCTIONS]}]
    manager._bind_client(client)
    snapshot = manager.probe_version_capabilities()
    assert snapshot.probe_complete
    assert snapshot.available_procedures == {GET_INFO, GET_FUNCTIONS}
    assert client.call.call_count == 2
    assert not manager.get_capabilities().supports_procedure("ak.wwise.core.object.get")


@pytest.mark.parametrize("versions", [("2021", "2021.0.0"), ("2021.0.0", "2021")])
def test_version_cache_keeps_explicit_zero_distinct_from_unknown(versions):
    registry = CapabilityRegistry()
    for version in versions:
        assert registry.for_version(version).supports(Capability.WAQL) is (version == "2021")
