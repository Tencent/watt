"""Localhost static server plus optional authenticated HTTP/SSE bridge for ``--web`` mode."""
from __future__ import annotations

import hmac
import json
import posixpath
import queue
import re
import socket
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from watt.core.app_paths import get_app_dir, get_user_plugin_dir

_WATT_ROOT = get_app_dir().resolve()
_SEGMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_:-]*$")
_METHOD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_ALLOWED_STATIC_PREFIXES = (
    "/webui/static/",
    "/webui/i18n/",
    "/i18n/",
)
_ALLOWED_TOOL_SUBDIRS = frozenset({"ui", "i18n", "resources"})
_ALLOWED_EXTS = frozenset({
    ".html", ".css", ".js", ".json", ".svg", ".png", ".ico",
    ".woff", ".woff2", ".ttf", ".jpg", ".jpeg", ".webp",
})
_WEB_DISALLOWED_METHODS = frozenset({
    "attach_window",
    "set_web_mode",
    "begin_drag",
    "drag_to",
    "end_drag",
    "begin_resize",
    "resize_to",
    "end_resize",
    "set_always_on_top",
    "minimize_window",
    "minimize",
    "toggle_maximize",
    "is_maximized",
})
_RESTRICTED_HIGH_PORTS = frozenset({
    1719, 1720, 1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566,
    6665, 6666, 6667, 6668, 6669, 6697, 10080,
})
_MAX_RPC_BODY_BYTES = 16 * 1024 * 1024


class WebEventBus:
    """Thread-safe fan-out bus pushing runtime log/progress/event/dialog payloads to SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[dict[str, Any] | None]] = set()
        self._closed = False

    def subscribe(self) -> queue.Queue[dict[str, Any] | None]:
        sub: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1000)
        with self._lock:
            if self._closed:
                sub.put_nowait(None)
            else:
                self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def has_subscribers(self, recipients: tuple | None = None) -> bool:
        """Check whether any original recipient is still connected."""
        with self._lock:
            if recipients is None:
                return bool(self._subscribers)
            return not self._subscribers.isdisjoint(recipients)

    @staticmethod
    def _enqueue(sub, event) -> None:
        # The bus lock serializes producers, including close. Consumers can
        # drain the queue after Full, in which case the retry is still needed.
        try:
            sub.put_nowait(event)
        except queue.Full:
            try:
                sub.get_nowait()
            except queue.Empty:
                pass
            sub.put_nowait(event)

    def publish(self, event: dict[str, Any]) -> tuple:
        with self._lock:
            subscribers = tuple(self._subscribers)
            for sub in subscribers:
                self._enqueue(sub, event)
            return subscribers

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for sub in self._subscribers:
                self._enqueue(sub, None)
            self._subscribers.clear()


def _resolve_allowed_static_path(raw_url_path: str) -> Path | None:
    """Map an allowlisted URL path to a regular file under WATT or user plugins."""
    decoded = unquote(urlsplit(raw_url_path).path)
    if "\\" in decoded or "\x00" in decoded:
        return None
    normalized = posixpath.normpath(decoded)
    if not normalized.startswith("/") or "/../" in normalized or normalized.endswith("/.."):
        return None

    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return None

    target: Path | None = None
    root: Path | None = None

    if normalized == "/tools/display_config.json":
        root = _WATT_ROOT
        target = _WATT_ROOT / "tools" / "display_config.json"
    elif any(normalized.startswith(prefix) for prefix in _ALLOWED_STATIC_PREFIXES):
        root = _WATT_ROOT
        target = _WATT_ROOT.joinpath(*parts)
    elif (
        len(parts) >= 4
        and parts[0] == "tools"
        and _SEGMENT_RE.fullmatch(parts[1])
        and parts[2] in _ALLOWED_TOOL_SUBDIRS
    ):
        root = (_WATT_ROOT / "tools").resolve()
        target = root.joinpath(*parts[1:])
    elif (
        len(parts) >= 4
        and parts[0] == "user-plugins"
        and _SEGMENT_RE.fullmatch(parts[1])
        and parts[2] in _ALLOWED_TOOL_SUBDIRS
    ):
        try:
            root = get_user_plugin_dir().resolve()
            target = root.joinpath(*parts[1:])
        except OSError:
            return None
    else:
        return None

    if target is None or root is None:
        return None
    if target.suffix.lower() not in _ALLOWED_EXTS:
        return None
    try:
        resolved = target.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        return resolved
    except OSError:
        return None


class _WattHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, server_address, RequestHandlerClass, *, api=None, event_bus=None, auth_token: str = ""):
        self.watt_api = api
        self.watt_event_bus = event_bus
        self.watt_auth_token = auth_token
        super().__init__(server_address, RequestHandlerClass)


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(_WATT_ROOT), **kwargs)

    def handle_one_request(self) -> None:
        # Chrome can abandon a speculative connection before sending a request.
        self.raw_requestline = b""
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError):
            if self.raw_requestline:
                raise
            self.close_connection = True

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return

    def _valid_host(self) -> bool:
        host_header = (self.headers.get("Host") or "").strip().lower()
        if not host_header:
            return True
        port = self.server.server_port
        return host_header in {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}

    def _check_token(self, provided: str) -> bool:
        expected = getattr(self.server, "watt_auth_token", "") or ""
        if not expected or not provided:
            return False
        return hmac.compare_digest(provided, expected)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def list_directory(self, path):  # noqa: D401
        self.send_error(403, "Directory listing is disabled")
        return None

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/api/events":
            self._handle_sse(parsed.query)
            return
        super().do_GET()

    def _reject_post(self, status: int, payload: dict[str, Any]) -> None:
        """Send the rejection first, then discard a bounded pending request body.

        Closing with unread POST bytes can reset a Windows loopback connection
        before the client sees its HTTP error. Never decode or dispatch this data.
        """
        self.close_connection = True
        self._send_json(status, payload)
        try:
            length = int(self.headers.get("Content-Length") or "0")
            if 0 < length <= 65536:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.2)
                self.rfile.read(length)
        except (OSError, ValueError):
            pass

    def do_POST(self) -> None:
        if not self._valid_host():
            self._reject_post(403, {"ok": False, "error": "Forbidden host"})
            return
        api = getattr(self.server, "watt_api", None)
        if api is None:
            self._reject_post(404, {"ok": False, "error": "API bridge disabled"})
            return
        token = (self.headers.get("X-WATT-Token") or "").strip()
        if not self._check_token(token):
            self._reject_post(403, {"ok": False, "error": "Unauthorized"})
            return

        parsed = urlsplit(self.path)
        prefix = "/api/"
        if not parsed.path.startswith(prefix):
            self._reject_post(404, {"ok": False, "error": "Not found"})
            return
        method_name = parsed.path[len(prefix):]
        if (
            not _METHOD_RE.fullmatch(method_name)
            or method_name.startswith("_")
            or method_name in _WEB_DISALLOWED_METHODS
        ):
            self._reject_post(404, {"ok": False, "error": f"Unknown API method: {method_name}"})
            return
        method = getattr(api, method_name, None)
        if not callable(method):
            self._reject_post(404, {"ok": False, "error": f"Unknown API method: {method_name}"})
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._reject_post(400, {"ok": False, "error": "Invalid Content-Length"})
            return
        if length < 0 or length > _MAX_RPC_BODY_BYTES:
            self._reject_post(413, {"ok": False, "error": "Payload too large"})
            return
        raw_body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception:
            self._send_json(400, {"ok": False, "error": "Invalid JSON body"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"ok": False, "error": "JSON body must be an object"})
            return
        args = payload.get("args", [])
        if not isinstance(args, list):
            self._send_json(400, {"ok": False, "error": "'args' must be a list"})
            return

        try:
            result = method(*args)
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": str(exc)})
            return
        self._send_json(200, {"ok": True, "result": result})

    def _handle_sse(self, raw_query: str) -> None:
        if not self._valid_host():
            self.send_error(403, "Forbidden host")
            return
        bus = getattr(self.server, "watt_event_bus", None)
        if bus is None:
            self.send_error(404, "Event stream disabled")
            return
        params = parse_qs(raw_query, keep_blank_values=False)
        token = (params.get("token") or [""])[0].strip()
        if not self._check_token(token):
            self.send_error(403, "Unauthorized")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        sub = bus.subscribe()
        try:
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    item = sub.get(timeout=15.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    self.wfile.write(b"event: shutdown\ndata: {}\n\n")
                    self.wfile.flush()
                    break
                encoded = json.dumps(item, ensure_ascii=False, default=str).encode("utf-8")
                self.wfile.write(b"data: " + encoded + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            pass
        finally:
            bus.unsubscribe(sub)

    def send_head(self):
        if not self._valid_host():
            self.send_error(403, "Forbidden host")
            return None
        resolved = _resolve_allowed_static_path(self.path)
        if resolved is None:
            self.send_error(404, "Not found")
            return None
        try:
            handle = resolved.open("rb")
        except OSError:
            self.send_error(404, "Not found")
            return None
        try:
            stat = resolved.stat()
            ctype = self.guess_type(str(resolved))
            self.send_response(200)
            self.send_header("Content-type", ctype)
            self.send_header("Content-Length", str(stat.st_size))
            self.end_headers()
            return handle
        except Exception:
            handle.close()
            raise

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()


def start_static_server(
    *,
    api=None,
    event_bus: WebEventBus | None = None,
    auth_token: str = "",
) -> tuple[ThreadingHTTPServer, str]:
    # Some Windows configurations allocate ephemeral SIP, X11 or IRC ports.
    # Chromium (including WebView2) refuses to navigate to them even on loopback.
    for _ in range(16):
        httpd = _WattHTTPServer(
            ("127.0.0.1", 0),
            _Handler,
            api=api,
            event_bus=event_bus,
            auth_token=auth_token,
        )
        if httpd.server_port not in _RESTRICTED_HIGH_PORTS:
            break
        httpd.server_close()
    else:
        raise OSError("No browser-compatible loopback port available")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    return httpd, f"http://{host}:{port}/webui/static/index.html"
