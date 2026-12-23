"""Launch the WebView2 product shell."""
from __future__ import annotations

import json
import logging
import os
import secrets
import signal
import sys
import threading
import webbrowser
from pathlib import Path

from watt.core.app_paths import get_app_dir, get_webview_data_dir

_log = logging.getLogger(__name__)
_WEBVIEW_LOAD_WATCHDOG_SEC = 15.0


def _window_icon() -> str:
    """Taskbar / window icon: original white-background ICO, not the in-app translucent mark."""
    root = get_app_dir()
    for rel in (
        Path("WATTv3.ico"),
        Path("webui") / "static" / "WATTv3.ico",
        Path("watt.ico"),
        Path("webui") / "static" / "watt.ico",
    ):
        path = root / rel
        if path.is_file():
            return str(path)
    return ""


def _bridge_pywebview_logger() -> None:
    """Forward pywebview warnings/errors into WATT's active file/console handlers."""
    watt_logger = logging.getLogger("watt")
    wv_logger = logging.getLogger("pywebview")
    if not watt_logger.handlers:
        return
    existing = set(wv_logger.handlers)
    for handler in watt_logger.handlers:
        if handler not in existing:
            wv_logger.addHandler(handler)
    if wv_logger.level == logging.NOTSET or wv_logger.level > logging.WARNING:
        wv_logger.setLevel(logging.WARNING)
    wv_logger.propagate = False


def _resolve_webview_storage_path() -> str:
    """Return a persistent per-app WebView2 profile folder, or empty on failure."""
    try:
        return str(get_webview_data_dir())
    except OSError as exc:
        _log.warning("Failed to prepare dedicated WebView2 storage directory: %s", exc)
        return ""


def _ensure_webview():
    try:
        import webview
        return webview
    except ImportError:
        if getattr(sys, "frozen", False):
            raise RuntimeError("Bundled pywebview runtime is unavailable.")
        raise RuntimeError("Install the desktop dependencies with python -m pip install -r requirements.txt")


def _close_http_server(httpd) -> None:
    for action in ("shutdown", "server_close"):
        try:
            getattr(httpd, action)()
        except Exception:
            _log.warning("HTTP server %s failed", action, exc_info=True)


def main() -> int:
    try:
        webview = _ensure_webview()
    except RuntimeError as exc:
        print(exc)
        return 1

    from watt.utils import setup_default_logging
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime
    from watt.webui.server import start_static_server

    setup_default_logging(console=True, file=True, debug_mode=False)
    _bridge_pywebview_logger()

    httpd, url = start_static_server()
    runtime = WebRuntime()
    api = ShellApi(runtime)
    icon = _window_icon()
    storage_path = _resolve_webview_storage_path()
    window = webview.create_window(
        title="WATT — Wwise Automation & Testing Tools",
        url=url,
        js_api=api,
        width=1280,
        height=840,
        min_size=(1024, 700),
        frameless=True,
        easy_drag=False,
        text_select=True,
        background_color="#1f1f1f",
    )
    api.attach_window(window)
    runtime.attach_window(window)

    load_watchdog_cancelled = threading.Event()

    def _on_load_timeout():
        if load_watchdog_cancelled.is_set():
            return
        _log.warning(
            "WebView2 UI did not finish loading within %.0fs (url=%s, storage_path=%s). "
            "If the window stays solid dark (#1f1f1f), an external process-hooking sandbox "
            "or security policy may be blocking msedgewebview2.exe child processes; "
            "try launching WATT directly from Explorer, or use `WATT --web` to open in your system browser.",
            _WEBVIEW_LOAD_WATCHDOG_SEC,
            url,
            storage_path or "<default>",
        )

    load_watchdog = threading.Timer(_WEBVIEW_LOAD_WATCHDOG_SEC, _on_load_timeout)
    load_watchdog.daemon = True

    def _cancel_watchdog(*_args):
        load_watchdog_cancelled.set()
        load_watchdog.cancel()

    def _on_window_closing(*_args):
        _cancel_watchdog()
        runtime.shutdown()

    try:
        window.events.loaded += _cancel_watchdog
        window.events.closing += _on_window_closing
        window.events.closed += _on_window_closing
    except Exception:
        _log.warning("Window lifecycle hooks are unavailable", exc_info=True)

    kwargs = {"debug": False, "private_mode": False}
    if storage_path:
        kwargs["storage_path"] = storage_path
    if icon:
        kwargs["icon"] = icon
    if sys.platform == "win32":
        kwargs["gui"] = "edgechromium"
    load_watchdog.start()
    try:
        webview.start(**kwargs)
    except Exception as exc:
        if kwargs.get("gui"):
            _log.warning("edgechromium backend failed, falling back to default: %s", exc)
            print(f"edgechromium 后端失败，改用默认后端: {exc}")
            fallback = {"debug": False, "private_mode": False}
            if storage_path:
                fallback["storage_path"] = storage_path
            if icon:
                fallback["icon"] = icon
            try:
                webview.start(**fallback)
                return 0
            except Exception as exc2:
                _log.error("WebView fallback startup failed: %s", exc2)
                print("无法启动 WebView 窗口。")
                print("Windows 需要已安装 Microsoft Edge WebView2 Runtime。")
                print(f"原因: {exc2}")
                return 1
        _log.error("WebView startup failed: %s", exc)
        print("无法启动 WebView 窗口。")
        print(f"原因: {exc}")
        return 1
    finally:
        _cancel_watchdog()
        runtime.shutdown()
        _close_http_server(httpd)
    return 0


def main_web(*, open_browser: bool = True) -> int:
    """Serve the full WATT UI over localhost HTTP/SSE and open it in the system browser."""
    from watt.utils import setup_default_logging
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime
    from watt.webui.server import WebEventBus, start_static_server

    setup_default_logging(console=False, file=True, debug_mode=False)

    runtime = WebRuntime()
    api = ShellApi(runtime)
    event_bus = WebEventBus()
    token = secrets.token_urlsafe(32)
    stop_event = threading.Event()

    runtime.attach_event_bus(event_bus)
    api.set_web_mode(stop_event.set)
    httpd, url = start_static_server(api=api, event_bus=event_bus, auth_token=token)
    launch_url = f"{url}#watt_token={token}"

    browser_opened = False
    if open_browser:
        try:
            browser_opened = bool(webbrowser.open(launch_url))
        except Exception as exc:
            _log.warning("Failed to open browser for WATT --web: %s", exc)

    _log.info(
        "WATT web UI listening on %s (pid=%s, browser_opened=%s)",
        url,
        os.getpid(),
        browser_opened,
    )

    payload = {
        "ok": True,
        "mode": "web",
        "url": launch_url,
        "pid": os.getpid(),
        "browser_opened": browser_opened,
    }
    stream = sys.__stdout__ if sys.__stdout__ is not None else sys.stdout
    if stream is not None:
        try:
            stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
            stream.flush()
        except (OSError, ValueError):
            _log.warning("Could not report the web server address", exc_info=True)

    prev_handlers: list[tuple[int, object]] = []
    if threading.current_thread() is threading.main_thread():
        def _handle_stop(_signum, _frame):
            stop_event.set()

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                prev_handlers.append((sig, signal.getsignal(sig)))
                signal.signal(sig, _handle_stop)
            except (ValueError, OSError, RuntimeError, TypeError):
                _log.debug("Stop handler is unavailable", exc_info=True)

    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=0.5)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        for sig, prev in prev_handlers:
            try:
                signal.signal(sig, prev)
            except (ValueError, OSError, RuntimeError, TypeError):
                _log.debug("Could not restore the previous signal handler", exc_info=True)
        try:
            event_bus.close()
        except Exception:
            _log.warning("Could not close the event bus", exc_info=True)
        runtime.shutdown()
        _close_http_server(httpd)
    return 0
