# -*- coding: utf-8 -*-
"""HTTP WAAPI client and WAMP/HTTP discovery."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from waapi import CannotConnectToWaapiException

from watt.core.wapi.discovery import describe_waapi_client, open_waapi_client, read_wwise_waapi_settings
from watt.core.wapi.http_client import HttpWaapiClient, HttpWaapiError


class _WaapiHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        uri = body.get("uri")
        options = body.get("options") or {}
        if self.path != "/waapi":
            self._send(404, {"message": "not found"})
            return
        if uri == "ak.wwise.core.getInfo":
            self._send(200, {
                "displayName": "Wwise",
                "apiVersion": 1,
                "version": {"year": 2017, "displayName": "v2017.1.9"},
            })
            return
        if uri == "ak.wwise.core.object.get":
            assert options.get("return") == ["name", "filePath"]
            self._send(200, {
                "return": [{"name": "Demo", "filePath": r"C:\demo.wproj"}],
            })
            return
        self._send(500, {
            "uri": "ak.wwise.invalid_procedure_uri",
            "message": "The procedure URI is unknown.",
            "details": {},
        })

    def log_message(self, *_args):
        return

    def _send(self, status: int, payload: dict):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def http_waapi_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _WaapiHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}/waapi"
    finally:
        server.shutdown()
        server.server_close()


def test_describe_waapi_client_reports_http_and_wamp():
    http_client = HttpWaapiClient("http://127.0.0.1:8090/waapi", verify=False)
    assert describe_waapi_client(http_client) == {
        "transport": "http",
        "url": "http://127.0.0.1:8090/waapi",
    }

    class _Wamp:
        transport = "wamp"
        _url = "ws://127.0.0.1:8080/waapi"

    assert describe_waapi_client(_Wamp())["transport"] == "wamp"
    assert describe_waapi_client(None) == {"transport": "", "url": ""}


def test_http_client_call_merges_options_and_getinfo(http_waapi_url):
    client = HttpWaapiClient(http_waapi_url)
    try:
        info = client.call("ak.wwise.core.getInfo")
        assert info["version"]["year"] == 2017
        result = client.call(
            "ak.wwise.core.object.get",
            {"from": {"ofType": ["Project"]}},
            options={"return": ["name", "filePath"]},
        )
        assert result["return"][0]["name"] == "Demo"
    finally:
        client.disconnect()
        assert client.is_connected() is False


def test_http_client_raises_waapi_application_error(http_waapi_url):
    client = HttpWaapiClient(http_waapi_url, verify=False)
    with pytest.raises(HttpWaapiError, match="ak.wwise.invalid_procedure_uri"):
        client.call("ak.wwise.core.noSuchThing")


def test_discovery_uses_http_when_wamp_is_down(monkeypatch, http_waapi_url):
    port = int(http_waapi_url.rsplit(":", 1)[1].split("/")[0])
    wamp_calls = []

    monkeypatch.setattr(
        "watt.core.wapi.discovery.read_wwise_waapi_settings",
        lambda: type("S", (), {"enabled": True, "wamp_port": 8080, "http_port": port})(),
    )
    monkeypatch.setattr("watt.core.wapi.discovery.wwise_listen_ports", lambda: [port])
    monkeypatch.setattr(
        "watt.core.wapi.discovery.tcp_open",
        lambda host, p, timeout=0.25: int(p) == port,
    )
    monkeypatch.setattr(
        "watt.core.wapi.discovery.open_wamp_client",
        lambda url: wamp_calls.append(url) or (_ for _ in ()).throw(RuntimeError("should not WAMP")),
    )

    client = open_waapi_client("127.0.0.1")
    try:
        assert isinstance(client, HttpWaapiClient)
        assert client.transport == "http"
        assert wamp_calls == []
        assert client.call("ak.wwise.core.getInfo")["version"]["year"] == 2017
    finally:
        client.disconnect()


def test_discovery_never_wamps_an_http_port(monkeypatch):
    wamp_calls = []

    monkeypatch.setattr(
        "watt.core.wapi.discovery.read_wwise_waapi_settings",
        lambda: type("S", (), {"enabled": True, "wamp_port": 8090, "http_port": 8090})(),
    )
    monkeypatch.setattr("watt.core.wapi.discovery.wwise_listen_ports", lambda: [8090])
    monkeypatch.setattr("watt.core.wapi.discovery.tcp_open", lambda *a, **k: True)
    monkeypatch.setattr(
        "watt.core.wapi.discovery.probe_http_waapi",
        lambda host, port, timeout=0.8: {"version": {"year": 2017}},
    )
    monkeypatch.setattr(
        "watt.core.wapi.discovery.open_wamp_client",
        lambda url: wamp_calls.append(url) or (_ for _ in ()).throw(RuntimeError("hung")),
    )
    monkeypatch.setattr(
        "watt.core.wapi.discovery.open_http_client",
        lambda url: HttpWaapiClient(url, verify=False),
    )

    client = open_waapi_client()
    assert isinstance(client, HttpWaapiClient)
    assert wamp_calls == []


def test_discovery_error_mentions_both_transports(monkeypatch):
    monkeypatch.setattr(
        "watt.core.wapi.discovery.read_wwise_waapi_settings",
        lambda: type("S", (), {"enabled": True, "wamp_port": 8080, "http_port": 8090})(),
    )
    monkeypatch.setattr("watt.core.wapi.discovery.wwise_listen_ports", lambda: [])
    monkeypatch.setattr("watt.core.wapi.discovery.tcp_open", lambda *a, **k: False)
    monkeypatch.setattr("watt.core.wapi.discovery.probe_http_waapi", lambda *a, **k: None)

    with pytest.raises(CannotConnectToWaapiException, match="WAMP") as exc:
        open_waapi_client()
    assert "8080" in str(exc.value)
    assert "8090" in str(exc.value)


def test_read_wwise_settings_parses_enable_flag(tmp_path, monkeypatch):
    settings_dir = tmp_path / "Audiokinetic" / "Wwise"
    settings_dir.mkdir(parents=True)
    (settings_dir / "Wwise.wsettings").write_text(
        """<?xml version="1.0"?>
        <Property Name="Waapi\\EnableWaapi" Type="bool" Value="True"/>
        <Property Name="Waapi\\HttpPort" Type="int32" Value="18090"/>
        """,
        encoding="utf-8",
    )
    monkeypatch.setenv("APPDATA", str(tmp_path))

    settings = read_wwise_waapi_settings()
    assert settings.enabled is True
    assert settings.http_port == 18090
    assert settings.wamp_port == 8080
