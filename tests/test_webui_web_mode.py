# -*- coding: utf-8 -*-
"""Tests for ``WATT --web`` local browser HTTP/SSE bridge, auth, and lifecycle."""

from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from watt.agent import cli as cli_mod
from watt.agent.cli import (
    NO_OPEN_FLAG,
    WEB_FLAG,
    attach_console_for_cli,
    main as cli_main,
    resolve_startup_mode,
)
from watt.agent.errors import ExitCode
from watt.webui.api import ShellApi, _build_win32_filter
from watt.webui.runtime import WebRuntime
from watt.webui.server import WebEventBus, start_static_server


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def test_web_event_bus_fanout_and_close():
    bus = WebEventBus()
    q1 = bus.subscribe()
    q2 = bus.subscribe()
    bus.publish({"kind": "log", "message": "hello"})
    assert q1.get(timeout=1) == {"kind": "log", "message": "hello"}
    assert q2.get(timeout=1) == {"kind": "log", "message": "hello"}

    bus.unsubscribe(q2)
    bus.publish({"kind": "progress", "current": 2, "total": 5})
    assert q1.get(timeout=1) == {"kind": "progress", "current": 2, "total": 5}
    assert q2.empty()

    bus.close()
    assert q1.get(timeout=1) is None
    bus.publish({"kind": "log", "message": "ignored"})
    assert q1.empty()

    late = bus.subscribe()
    assert late.get(timeout=1) is None


def test_static_server_desktop_mode_disables_api_and_sse():
    httpd, url = start_static_server()
    try:
        port = urlsplit(url).port
        assert port is not None
        status, body = _http_request(
            port,
            "POST",
            "/api/get_about_meta",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert status == 404
        assert json.loads(body.decode("utf-8"))["ok"] is False

        sse_status, _ = _http_request(port, "GET", "/api/events")
        assert sse_status == 404
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_web_server_auth_host_disallowed_methods_and_allowlist(tmp_path: Path):
    stopped = threading.Event()
    api = ShellApi(runtime=None)
    api.set_web_mode(stopped.set)
    bus = WebEventBus()
    token = "test-secret-token-123"
    httpd, url = start_static_server(api=api, event_bus=bus, auth_token=token)
    try:
        port = urlsplit(url).port
        assert port is not None

        # Missing token -> 403
        st, _ = _http_request(
            port,
            "POST",
            "/api/get_about_meta",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        assert st == 403

        # Wrong token -> 403
        st, _ = _http_request(
            port,
            "POST",
            "/api/get_about_meta",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-WATT-Token": "wrong"},
        )
        assert st == 403

        # Forged Host header (DNS rebinding guard) -> 403
        st, _ = _http_request(
            port,
            "POST",
            "/api/get_about_meta",
            body=b"{}",
            headers={
                "Host": "evil.example:9999",
                "Content-Type": "application/json",
                "X-WATT-Token": token,
            },
        )
        assert st == 403

        # Private / desktop-only methods -> 404
        for blocked in ("_status_payload", "begin_drag", "attach_window", "set_web_mode"):
            st, _ = _http_request(
                port,
                "POST",
                f"/api/{blocked}",
                body=b"{}",
                headers={"Content-Type": "application/json", "X-WATT-Token": token},
            )
            assert st == 404, blocked

        # Valid get_bootstrap -> 200 with web_mode=True
        st, body = _http_request(
            port,
            "POST",
            "/api/get_bootstrap",
            body=json.dumps({"args": ["en"]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-WATT-Token": token},
        )
        assert st == 200
        payload = json.loads(body.decode("utf-8"))
        assert payload["ok"] is True
        assert payload["result"]["web_mode"] is True
        assert payload["result"]["engine"] == "Browser (local HTTP)"

        # read_text_file enforces allowlist in web mode too
        secret_txt = tmp_path / "unpicked.txt"
        secret_txt.write_text("hello", encoding="utf-8")
        st, body = _http_request(
            port,
            "POST",
            "/api/read_text_file",
            body=json.dumps({"args": [str(secret_txt)]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-WATT-Token": token},
        )
        assert st == 200
        read_res = json.loads(body.decode("utf-8"))["result"]
        assert read_res["ok"] is False
        assert read_res["error"] == "path not permitted"

        # close_window schedules shutdown callback
        st, _ = _http_request(
            port,
            "POST",
            "/api/close_window",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-WATT-Token": token},
        )
        assert st == 200
        assert stopped.wait(timeout=2.0)
    finally:
        bus.close()
        httpd.shutdown()
        httpd.server_close()


def test_web_server_sse_stream_and_shutdown():
    runtime = WebRuntime()
    api = ShellApi(runtime=runtime)
    bus = WebEventBus()
    runtime.attach_event_bus(bus)
    token = "sse-token-456"
    httpd, url = start_static_server(api=api, event_bus=bus, auth_token=token)
    try:
        port = urlsplit(url).port
        assert port is not None

        # Unauthorized SSE -> 403
        st, _ = _http_request(port, "GET", "/api/events?token=bad")
        assert st == 403

        received: list[str] = []
        ready = threading.Event()

        def _reader():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", f"/api/events?token={token}")
                resp = conn.getresponse()
                assert resp.status == 200
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    text = line.decode("utf-8").strip()
                    if text == ": connected":
                        ready.set()
                    if text:
                        received.append(text)
                    if text == "event: shutdown":
                        break
            finally:
                conn.close()

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()
        assert ready.wait(timeout=3.0)

        runtime.push_log("line-1")
        runtime.push_progress(3, 10)
        runtime.push_event("toast", {"type": "info", "content": "hi"})
        runtime.show_dialog({"id": "d1", "title": "Confirm"})
        time.sleep(0.05)
        bus.close()
        reader.join(timeout=3.0)
        assert not reader.is_alive()

        data_events = [
            json.loads(line[len("data: "):])
            for line in received
            if line.startswith("data: ")
        ]
        kinds = [ev.get("kind") for ev in data_events]
        assert kinds == ["log", "progress", "event", "dialog"]
        assert data_events[0]["message"] == "line-1"
        assert data_events[1] == {"kind": "progress", "current": 3, "total": 10}
        assert data_events[2]["name"] == "toast"
        assert data_events[3]["payload"]["id"] == "d1"
        assert "event: shutdown" in received
    finally:
        bus.close()
        runtime.shutdown()
        httpd.shutdown()
        httpd.server_close()


def test_resolve_startup_mode_and_invalid_web_flags(capfd):
    assert resolve_startup_mode([WEB_FLAG]) == "web"
    assert resolve_startup_mode([WEB_FLAG, NO_OPEN_FLAG]) == "web"
    assert resolve_startup_mode([NO_OPEN_FLAG, WEB_FLAG]) == "web"
    assert resolve_startup_mode([WEB_FLAG, "--unknown"]) == "cli"
    assert resolve_startup_mode([NO_OPEN_FLAG]) == "cli"

    code = cli_main([WEB_FLAG, "--unknown"])
    assert code == int(ExitCode.PARAM_ERROR)
    out = json.loads(capfd.readouterr().out)
    assert out["ok"] is False
    assert out["error"]["code"] == "PARAM_ERROR"
    assert "--web" in out["error"]["message"]


def test_attach_console_no_alloc_for_detached_web(monkeypatch):
    class _FakeK32:
        def __init__(self):
            self.attach_calls = 0
            self.alloc_calls = 0

        def GetStdHandle(self, _std):
            return 0

        def GetFileType(self, _handle):
            return 0

        def AttachConsole(self, _pid):
            self.attach_calls += 1
            return 0

        def AllocConsole(self):
            self.alloc_calls += 1
            return 1

    fake = _FakeK32()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cli_mod.os, "name", "nt")
    monkeypatch.setattr(cli_mod, "_kernel32", lambda: fake)
    attach_console_for_cli(allocate_if_missing=False)
    assert fake.attach_calls == 1
    assert fake.alloc_calls == 0


def test_build_win32_filter():
    raw = _build_win32_filter(("CSV Files (*.csv;*.tsv)", "All files (*.*)"))
    assert raw == "CSV Files (*.csv;*.tsv)\0*.csv;*.tsv\0All files (*.*)\0*.*\0\0"


@pytest.mark.parametrize("closed", [False, True])
def test_window_loaded_binds_drop_only_on_live_runtime(tmp_path, monkeypatch, closed):
    from unittest.mock import Mock
    from webview.window import Window
    from webview.dom import _dnd_state

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setitem(_dnd_state, "num_listeners", 0)
    runtime = WebRuntime()
    window = Window("test", "WATT", None)
    window.dom = Mock()
    api = ShellApi(runtime)
    api.attach_window(window)
    # pywebview runs the registered handlers in order on a worker thread.
    handled = threading.Event()
    window.events.loaded += handled.set
    try:
        if closed:
            runtime.shutdown()
        window.events.loaded.set()
        assert handled.wait(3)
        if closed:
            window.dom.body.on.assert_not_called()
            assert _dnd_state["num_listeners"] == 0
        else:
            window.dom.body.on.assert_called_once()
            assert window.dom.body.on.call_args.args[0] == "drop"
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("entry", ["watt.__main__", "watt.app_main"])
def test_web_startup_failure_keeps_stdout_for_json(tmp_path, entry):
    # Run the actual entry point and its uncaught exception hook in a fresh interpreter.
    script = f"""
from {entry} import main
from watt.webui import server
def fail_bind(*args, **kwargs):
    raise OSError("test bind failure")
server.start_static_server = fail_bind
main()
"""
    proc = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", script, "--web", "--no-open"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path), "WATT_INSTALLER_MODE": "0"},
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert proc.returncode != 0
    assert proc.stdout == ""
    assert "OSError: test bind failure" in proc.stderr
    if entry == "watt.app_main":
        log, = tmp_path.rglob("watt_crash.log")
        assert "test bind failure" in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("entry", ["watt", "watt.app_main"])
def test_live_subprocess_web_no_open_e2e(tmp_path, entry):
    repo_root = Path(__file__).resolve().parent.parent
    env = {**os.environ, "APPDATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path), "WATT_INSTALLER_MODE": "0"}
    proc = subprocess.Popen(
        [sys.executable, "-B", "-X", "utf8", "-m", entry, "--web", "--no-open"],
        cwd=str(repo_root),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline()
        assert line, f"no stdout from --web; stderr={proc.stderr.read() if proc.stderr else ''}"
        info = json.loads(line)
        assert info["ok"] is True
        assert info["mode"] == "web"
        assert info["browser_opened"] is False
        assert "#watt_token=" in info["url"]

        parsed = urlsplit(info["url"])
        port = parsed.port
        assert port is not None
        token = parsed.fragment.split("watt_token=", 1)[1]

        st, html = _http_request(port, "GET", parsed.path)
        assert st == 200
        assert b"WATT" in html

        st, body = _http_request(
            port,
            "POST",
            "/api/get_bootstrap",
            body=json.dumps({"args": ["zh"]}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-WATT-Token": token},
        )
        assert st == 200
        boot = json.loads(body.decode("utf-8"))
        assert boot["ok"] is True
        assert boot["result"]["web_mode"] is True
        assert len(boot["result"]["catalog"]) > 0

        st, _ = _http_request(
            port,
            "POST",
            "/api/close_window",
            body=b"{}",
            headers={"Content-Type": "application/json", "X-WATT-Token": token},
        )
        assert st == 200
        assert proc.wait(timeout=10) == 0
        assert not proc.stdout.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_rejected_posts_return_json_even_when_body_follows_headers():
    """Early errors must reach Windows clients before the server closes."""
    httpd, url = start_static_server(api=ShellApi(runtime=None), auth_token="fixture")
    try:
        for _ in range(12):
            for headers, expected in (({}, 403), ({"X-WATT-Token": "fixture"}, 404)):
                status, data = _http_request(urlsplit(url).port, "POST", "/api/attach_window",
                                             headers=headers, body=b" " * 8192 + b"{}")
                assert status == expected
                assert json.loads(data)["ok"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_retries_restricted_browser_port(monkeypatch):
    from types import SimpleNamespace
    from watt.webui import server

    closed = []
    real = server._WattHTTPServer
    def bind(*args, **kwargs):
        if not closed:
            return SimpleNamespace(server_port=5061, server_close=lambda: closed.append(5061))
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "_WattHTTPServer", bind)
    httpd, url = server.start_static_server()
    try:
        assert closed == [5061]
        assert urlsplit(url).port == httpd.server_port
        assert httpd.server_port not in server._RESTRICTED_HIGH_PORTS
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_event_bus_close_retries_if_reader_empties_the_queue(monkeypatch):
    bus = WebEventBus()
    sub = bus.subscribe()
    for _ in range(sub.maxsize):
        bus.publish({"kind": "progress"})
    original = sub.get_nowait

    def drain_before_get():
        while not sub.empty():
            original()
        return original()

    monkeypatch.setattr(sub, "get_nowait", drain_before_get)
    bus.close()
    assert original() is None
    assert bus.publish({"kind": "progress"}) == ()
    assert sub.empty()


def test_http_server_close_still_runs_after_shutdown_error():
    from unittest.mock import Mock

    from watt.webui.app import _close_http_server

    server = Mock()
    server.shutdown.side_effect = OSError("listener stopped")
    _close_http_server(server)
    server.server_close.assert_called_once_with()
