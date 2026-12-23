"""
WATT - Application Entry Point Module
应用程序入口模块 - 包含应用初始化和启动逻辑
"""
from __future__ import annotations

import logging
import os
import sys
import traceback
from datetime import datetime

# Prefer the current checkout when executing from source. In a onefile
# build that parent is the system temp directory, outside the application.
if not __package__ and not getattr(sys, "frozen", False):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from watt.version import VERSION
from watt.core.app_paths import get_log_file

_log = logging.getLogger(__name__)


def handle_exception(exc_type, exc_value, exc_traceback):
    """全局异常处理器 - 捕获未处理的异常并写入崩溃日志"""
    # 忽略 KeyboardInterrupt
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    # 构建错误信息
    error_msg = ''.join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    # 写入崩溃日志（超过 2 MB 时自动截断保留尾部 512 KB，避免无限膨胀）
    crash_log_path = get_log_file('watt_crash.log')
    crash_log_text = str(crash_log_path)
    try:
        max_crash_bytes = 2 * 1024 * 1024
        keep_tail_bytes = 512 * 1024
        if crash_log_path.is_file() and crash_log_path.stat().st_size > max_crash_bytes:
            tail = crash_log_path.read_bytes()[-keep_tail_bytes:]
            crash_log_path.write_bytes(tail)
        with open(crash_log_path, 'a', encoding='utf-8') as f:
            f.write(f"\n{'='*60}\n")
            f.write(f"[{timestamp}] WATT CRASH REPORT\n")
            f.write(f"{'='*60}\n")
            f.write(f"Version: {VERSION}\n")
            f.write(f"Frozen: {getattr(sys, 'frozen', False)}\n")
            f.write(f"Executable: {sys.executable if getattr(sys, 'frozen', False) else __file__}\n")
            f.write(f"\n{error_msg}\n")
    except Exception as e:
        crash_log_text = f"Could not write {crash_log_text}: {e}"

    # --web reserves stdout for its startup JSON. Windowed builds may have no stderr.
    if sys.stderr is not None:
        print(f"[FATAL] Application crashed! {crash_log_text}\n{error_msg}", file=sys.stderr)

    sys.exit(1)


def resolve_startup_mode(argv: list[str] | None = None) -> str:
    """Return 'gui', 'web', or 'cli'. Windowed frozen builds use this to skip the GUI."""
    from watt.agent.cli import resolve_startup_mode as _resolve

    return _resolve(argv)


def _run_cli(argv: list[str]) -> int:
    from watt.agent.cli import attach_console_for_cli, configure_cli_stdio, main as cli_main

    if argv != ["update", "--refresh-cache"]:
        attach_console_for_cli()
    configure_cli_stdio()
    return cli_main(argv)


def _run_web(*, open_browser: bool = True) -> int:
    """Start WATT UI over localhost HTTP/SSE and open it in the system browser."""
    from watt.agent.cli import attach_console_for_cli, configure_cli_stdio

    attach_console_for_cli(allocate_if_missing=False)
    configure_cli_stdio()
    sys.excepthook = handle_exception
    from watt.webui.app import main_web

    return main_web(open_browser=open_browser)


def _run_gui():
    """Install GUI process hooks and start the WebView shell."""
    try:
        from watt.agent.cli import configure_cli_stdio

        configure_cli_stdio()
    except (ImportError, OSError, AttributeError, ValueError):
        _log.debug("GUI console stream setup unavailable", exc_info=True)
    sys.excepthook = handle_exception
    try:
        import ctypes
        myappid = 'WATT.Community.WwiseTools.1'
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except (ImportError, AttributeError, OSError, ValueError, TypeError):
        _log.debug("Windows application ID unavailable", exc_info=True)
    from watt.webui.app import main as webui_main
    return webui_main()


def main():
    """Dispatch to CLI, browser UI (``--web``), or desktop GUI (``--gui`` / double-click)."""
    from watt.agent.cli import GUI_FLAG, NO_OPEN_FLAG

    argv = sys.argv[1:]
    if argv[:1] == ["--internal-update-worker"] and getattr(sys, "frozen", False):
        from watt.core.updates import worker_main
        return worker_main(argv[1:])
    mode = resolve_startup_mode(argv)
    if mode == "cli":
        return _run_cli(argv)
    if mode == "web":
        return _run_web(open_browser=NO_OPEN_FLAG not in argv)
    if argv == [GUI_FLAG]:
        sys.argv.pop(1)
    return _run_gui()


if __name__ == "__main__":
    result = main()
    if isinstance(result, int):
        raise SystemExit(result)
