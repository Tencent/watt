# -*- coding: utf-8 -*-
"""Running-instance scan and pinned-port connect plumbing."""

from __future__ import annotations

import base64
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from waapi import CannotConnectToWaapiException

from watt.core.wapi import discovery
from watt.core.wapi.connection_manager import WapiConnectionManager
from watt.core.wapi.discovery import WaapiSettings, WwiseInstance


# --- discovery.scan_wwise_instances -----------------------------------------


def test_scan_unions_candidates_and_sorts(monkeypatch):
    monkeypatch.setattr(
        discovery, "read_wwise_waapi_settings",
        lambda: WaapiSettings(enabled=True, wamp_port=8123, http_port=9123),
    )
    monkeypatch.setattr(discovery, "wwise_listen_ports", lambda: [8085, 8080])
    probed = []

    def fake_probe(host, port, timeout):
        probed.append(port)
        if port in (8080, 8085):
            return WwiseInstance(host=host, port=port, transport="wamp", project_name=f"P{port}")
        return None

    monkeypatch.setattr(discovery, "_probe_port", fake_probe)
    found = discovery.scan_wwise_instances(extra_ports=[8087])

    assert [item.port for item in found] == [8080, 8085]
    # Candidate set covers settings ports, defaults, increments, listen ports, extras.
    assert set(probed) == {8123, 9123, 8080, 8081, 8082, 8083, 8090, 8085, 8087}


def test_scan_returns_empty_when_no_candidates(monkeypatch):
    monkeypatch.setattr(discovery, "wwise_listen_ports", lambda: [])
    monkeypatch.setattr(discovery, "_unique_ports", lambda ports: [])
    assert discovery.scan_wwise_instances() == []


def test_scan_tolerates_probe_exceptions(monkeypatch):
    monkeypatch.setattr(
        discovery, "read_wwise_waapi_settings",
        lambda: WaapiSettings(enabled=True, wamp_port=8080, http_port=8090),
    )
    monkeypatch.setattr(discovery, "wwise_listen_ports", lambda: [])

    def boom(host, port, timeout):
        raise RuntimeError("probe crashed")

    monkeypatch.setattr(discovery, "_probe_port", boom)
    assert discovery.scan_wwise_instances() == []


# --- discovery._probe_port ---------------------------------------------------


def test_probe_port_skips_closed_tcp(monkeypatch):
    monkeypatch.setattr(discovery, "tcp_open", lambda *a, **k: False)
    assert discovery._probe_port("127.0.0.1", 8080, 0.5) is None


def test_probe_port_prefers_http_when_http_answers(monkeypatch):
    monkeypatch.setattr(discovery, "tcp_open", lambda *a, **k: True)
    monkeypatch.setattr(
        discovery, "probe_http_waapi",
        lambda host, port, timeout=0.8: {"version": {"displayName": "Wwise", "year": 2022}, "projectName": "Demo"},
    )
    monkeypatch.setattr(
        discovery, "_probe_wamp_instance",
        lambda *a, **k: pytest.fail("must not WAMP-probe an HTTP port"),
    )
    inst = discovery._probe_port("127.0.0.1", 8090, 0.5)
    assert inst is not None
    assert inst.transport == "http"
    assert inst.project_name == "Demo"
    assert "2022" in inst.wwise_version


def test_probe_port_falls_back_to_wamp(monkeypatch):
    monkeypatch.setattr(discovery, "tcp_open", lambda *a, **k: True)
    monkeypatch.setattr(discovery, "probe_http_waapi", lambda *a, **k: None)
    monkeypatch.setattr(discovery, "_accepts_wamp", lambda *a: True)
    monkeypatch.setattr(
        discovery,
        "_probe_wamp_instance",
        lambda host, port, timeout: WwiseInstance(host=host, port=port, transport="wamp", project_name="W"),
    )
    inst = discovery._probe_port("127.0.0.1", 8080, 0.5)
    assert inst is not None and inst.transport == "wamp" and inst.project_name == "W"


def test_info_to_instance_handles_missing_fields():
    inst = discovery._info_to_instance("127.0.0.1", 8080, "wamp", {})
    assert inst.project_name == "" and inst.wwise_version == ""
    payload = inst.as_dict()
    assert payload["port"] == 8080 and payload["transport"] == "wamp"


# --- discovery.open_waapi_client with explicit port --------------------------


def test_open_waapi_client_with_port_only_tries_that_port(monkeypatch):
    opened = []
    monkeypatch.setattr(discovery, "tcp_open", lambda host, port, timeout=0.25: port == 8085)
    monkeypatch.setattr(discovery, "probe_http_waapi", lambda *a, **k: None)
    monkeypatch.setattr(discovery, "_accepts_wamp", lambda *a: True)

    class _Client:
        transport = ""

        def disconnect(self):
            return None

    def fake_open(url):
        opened.append(url)
        return _Client()

    monkeypatch.setattr(discovery, "open_wamp_client", fake_open)
    monkeypatch.setattr(
        discovery, "read_wwise_waapi_settings",
        lambda: WaapiSettings(enabled=True, wamp_port=8080, http_port=8090),
    )
    client = discovery.open_waapi_client(port=8085)
    assert client is not None
    assert opened == ["ws://127.0.0.1:8085/waapi"]


def test_open_waapi_client_with_port_uses_http_when_port_is_http(monkeypatch):
    monkeypatch.setattr(discovery, "tcp_open", lambda *a, **k: True)
    monkeypatch.setattr(
        discovery, "probe_http_waapi",
        lambda host, port, timeout=0.8: {"version": {"displayName": "Wwise"}},
    )
    monkeypatch.setattr(
        discovery, "open_wamp_client",
        lambda url: pytest.fail("must not WAMP-handshake an HTTP port"),
    )
    made = []

    class _Http:
        transport = "http"

    monkeypatch.setattr(discovery, "open_http_client", lambda url: made.append(url) or _Http())
    client = discovery.open_waapi_client(port=8090)
    assert client.transport == "http"
    assert made == ["http://127.0.0.1:8090/waapi"]


@pytest.fixture
def local_endpoint(monkeypatch):
    """Model Wwise's POST 404 on pure WAMP and its busy HTTP startup."""
    state = SimpleNamespace(mode="busy", upgrades=0, sdk=[], ready=threading.Event())

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if state.mode == "busy":
                state.ready.wait(4)
                self.close_connection = True
                return
            if state.mode == "http":
                payload = b'{"version":{"year":2017}}'
                self.send_response(200)
            else:
                payload = b'{"message":"Not Found"}' if state.mode == "json404" else b"Not Found"
                self.send_response(404)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            state.upgrades += 1
            if (state.mode in ("404", "json404", "busy", "http")
                    or self.path != "/waapi"
                    or self.headers.get("Sec-WebSocket-Protocol") != "wamp.2.json"):
                self.send_error(404)
                return
            key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
            accept = base64.b64encode(hashlib.sha1(key.encode("ascii"), usedforsecurity=False).digest())
            self.send_response(101)
            self.send_header("Connection", "close" if state.mode == "close" else "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Accept", "wrong" if state.mode == "bad_key" else accept.decode())
            self.send_header("Sec-WebSocket-Protocol", "chat" if state.mode == "other" else "wamp.2.json")
            self.end_headers()
            self.close_connection = True

        def log_message(self, *_args):
            pass

    def new_client(url):
        state.sdk.append(url)
        return SimpleNamespace(call=lambda uri: {"projectName": "Sample"}, disconnect=lambda: None)

    monkeypatch.setattr(discovery, "open_wamp_client", new_client)
    monkeypatch.setattr(discovery, "wwise_listen_ports", lambda: pytest.fail("Pinned connection"))
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        state.host, state.port = server.server_address[:2]
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield state
        finally:
            state.ready.set()
            server.shutdown()
            thread.join(2)


def test_busy_http_does_not_launch_sdk_and_recovers_on_retry(local_endpoint):
    server = local_endpoint
    assert discovery._probe_port(server.host, server.port, 0.1) is None
    with pytest.raises(CannotConnectToWaapiException):
        discovery.open_waapi_client(port=server.port)
    server.mode = "http"
    server.ready.set()
    assert discovery._probe_port(server.host, server.port, 0.5).transport == "http"
    client = discovery.open_waapi_client(port=server.port)
    assert client.transport == "http"
    client.disconnect()
    assert not server.sdk


@pytest.mark.parametrize("mode", ["404", "json404", "bad_key", "other", "close"])
def test_only_confirmed_wamp_listeners_can_start_sdk(local_endpoint, mode):
    server = local_endpoint
    server.mode = mode
    assert discovery._probe_port(server.host, server.port, 0.5) is None
    with pytest.raises(CannotConnectToWaapiException):
        discovery.open_waapi_client(port=server.port)
    assert server.upgrades == 2
    assert not server.sdk


def test_post_404_with_valid_wamp_upgrade_still_connects(local_endpoint):
    server = local_endpoint
    server.mode = "wamp"
    inst = discovery._probe_port(server.host, server.port, 0.5)
    assert (inst.transport, inst.project_name) == ("wamp", "Sample")
    client = discovery.open_waapi_client(port=server.port)
    assert client.transport == "wamp"
    client.disconnect()
    assert server.upgrades == 2
    assert server.sdk == [f"ws://127.0.0.1:{server.port}/waapi"] * 2


# --- connection_manager preferred port ---------------------------------------


def test_set_preferred_port_validation():
    manager = WapiConnectionManager()
    assert manager.preferred_port is None
    manager.set_preferred_port(8085)
    assert manager.preferred_port == 8085
    manager.set_preferred_port("8091")
    assert manager.preferred_port == 8091
    manager.set_preferred_port(0)
    assert manager.preferred_port is None
    manager.set_preferred_port(70000)
    assert manager.preferred_port is None
    manager.set_preferred_port(8085)
    manager.set_preferred_port(None)
    assert manager.preferred_port is None


def test_open_waapi_client_dispatches_to_port_factory(monkeypatch):
    manager = WapiConnectionManager()
    manager.set_preferred_port(8085)
    calls = []

    def fake_factory(port):
        calls.append(port)
        return object()

    monkeypatch.setattr(WapiConnectionManager, "_create_waapi_client_for_port", staticmethod(fake_factory))
    monkeypatch.setattr(
        WapiConnectionManager, "_create_waapi_client",
        staticmethod(lambda: pytest.fail("auto discovery must not run when pinned")),
    )
    assert manager._open_waapi_client(1.0, manager.preferred_port) is not None
    assert calls == [8085]


def test_open_waapi_client_uses_auto_factory_when_unpinned(monkeypatch):
    manager = WapiConnectionManager()
    calls = []
    monkeypatch.setattr(
        WapiConnectionManager, "_create_waapi_client",
        staticmethod(lambda: calls.append("auto") or object()),
    )
    assert manager._open_waapi_client(1.0, manager.preferred_port) is not None
    assert calls == ["auto"]


def test_late_waapi_client_is_disconnected_after_timeout(monkeypatch):
    manager = WapiConnectionManager()
    ready = threading.Event()
    closed = threading.Event()

    def slow_open():
        ready.wait(3)
        return SimpleNamespace(disconnect=closed.set)

    monkeypatch.setattr(manager, "_create_waapi_client", slow_open)
    try:
        with pytest.raises(TimeoutError):
            manager._open_waapi_client(0.1, None)
    finally:
        ready.set()
    assert closed.wait(2)
    assert manager.client is None


# --- webui runtime / api passthrough -----------------------------------------


@pytest.mark.parametrize("explicit", [True, False])
def test_runtime_connect_with_or_without_explicit_port_uses_pinned_editor(monkeypatch, tmp_path, explicit):
    from watt.webui.runtime import WebRuntime

    monkeypatch.setenv("APPDATA", str(tmp_path))
    runtime = WebRuntime()
    manager = runtime._ensure_connection_manager()
    if not explicit:
        manager.set_preferred_port(8085)

    def unavailable(*, port):
        raise ConnectionError(f"offline {port}")

    monkeypatch.setattr(discovery, "open_waapi_client", unavailable)
    try:
        result = runtime.connect_wwise(port=8085) if explicit else runtime.connect_wwise()
        assert result == {"ok": False, "error": "offline 8085"}
        assert manager.preferred_port == 8085
    finally:
        runtime.shutdown()


def test_runtime_set_waapi_auto_clears_pin():
    from watt.webui.runtime import WebRuntime

    runtime = WebRuntime()
    manager = runtime._ensure_connection_manager()
    manager.set_preferred_port(8085)
    result = runtime.set_waapi_auto()
    assert result == {"ok": True, "preferred_port": None}
    assert manager.preferred_port is None


def test_runtime_scan_returns_dicts(monkeypatch):
    from watt.webui.runtime import WebRuntime

    monkeypatch.setattr(
        discovery, "scan_wwise_instances",
        lambda **kwargs: [
            WwiseInstance(host="127.0.0.1", port=8080, transport="wamp", project_name="A"),
            WwiseInstance(host="127.0.0.1", port=8081, transport="wamp", project_name="B"),
        ],
    )
    runtime = WebRuntime()
    result = runtime.scan_wwise_instances()
    assert result["ok"] is True
    assert [item["project_name"] for item in result["instances"]] == ["A", "B"]
    assert result["preferred_port"] is None


def test_api_connect_passes_port(monkeypatch):
    from watt.webui.api import ShellApi

    api = ShellApi.__new__(ShellApi)
    seen = []

    class _Runtime:
        def connect_wwise(self, port=None):
            seen.append(port)
            return {"ok": True}

    api._runtime = _Runtime()
    assert api.connect_wwise(8085)["ok"] is True
    assert seen == [8085]
