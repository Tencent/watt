"""Launch the standalone WATT Build Tool WebView window."""
from __future__ import annotations

import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        return

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def start_static_server() -> tuple[ThreadingHTTPServer, str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    return httpd, f"http://{host}:{port}/build_ui/static/index.html"


def _window_icon() -> str:
    from build_bundle import resolve_app_icon

    try:
        icon = resolve_app_icon(ROOT)
    except FileNotFoundError:
        return ""
    return str(icon) if icon.is_file() else ""


def main() -> int:
    try:
        import webview
    except ImportError:
        print("错误: GUI 模式需要 pywebview")
        print("请先安装锁定依赖: python -m pip install -r requirements.txt")
        print("或使用 --cli 参数进入命令行模式")
        return 1

    from build_ui.api import BuildApi

    httpd, url = start_static_server()
    api = BuildApi()
    icon = _window_icon()
    window = webview.create_window(
        title="WATT Build Tool",
        url=url,
        js_api=api,
        width=1180,
        height=780,
        min_size=(1024, 700),
        frameless=True,
        easy_drag=False,
        text_select=True,
        background_color="#1f1f1f",
    )
    api.attach_window(window)

    kwargs = {"debug": False}
    if icon:
        kwargs["icon"] = icon
    if sys.platform == "win32":
        kwargs["gui"] = "edgechromium"
    try:
        webview.start(**kwargs)
    except Exception as exc:
        if kwargs.get("gui"):
            print(f"edgechromium 后端失败，改用默认后端: {exc}")
            fallback = {"debug": False}
            if icon:
                fallback["icon"] = icon
            try:
                webview.start(**fallback)
                return 0
            except Exception as exc2:
                print("无法启动 WebView 窗口。")
                print("Windows 需要已安装 Microsoft Edge WebView2 Runtime。")
                print(f"原因: {exc2}")
                return 1
        print("无法启动 WebView 窗口。")
        print(f"原因: {exc}")
        return 1
    finally:
        httpd.shutdown()
    return 0
