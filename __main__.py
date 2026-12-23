"""
WATT - Package Entry Point
包入口点 - 支持 python -m watt 或直接运行此文件
"""
import sys
from pathlib import Path

# 支持直接运行此文件
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    """Dispatch to CLI, browser UI (``--web``), or desktop UI based on argv."""
    from watt.agent.cli import GUI_FLAG, NO_OPEN_FLAG, configure_cli_stdio, resolve_startup_mode

    argv = sys.argv[1:]
    mode = resolve_startup_mode(argv)
    if mode == "cli":
        from watt.agent.cli import main as cli_main
        return cli_main(argv)
    if mode == "web":
        configure_cli_stdio()
        from watt.webui.app import main_web
        return main_web(open_browser=NO_OPEN_FLAG not in argv)
    if argv == [GUI_FLAG]:
        sys.argv.pop(1)

    from watt.webui.app import main as webui_main
    return webui_main()


if __name__ == "__main__":
    result = main()
    if isinstance(result, int):
        raise SystemExit(result)
