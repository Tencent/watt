"""pywebview js_api for the standalone WATT build-tool window."""
from __future__ import annotations

import json
import logging
import os
import threading
import webbrowser
from datetime import datetime
from typing import Any, Optional

from build_tool import (
    APP_EXE_NAME,
    HELP_CONTENT,
    BuildConfig,
    BuildCore,
    BuildHistory,
    BuildLogger,
    detect_build_path,
    find_inno_setup_path,
    path_status,
    preview_output_file,
    project_root,
    read_project_version,
    resolve_build_dir,
    resolve_output_dir,
)

_log = logging.getLogger(__name__)


class BuildApi:
    def __init__(self) -> None:
        self._window = None
        self._project_dir = project_root()
        self._config = BuildConfig(self._project_dir)
        self._eval_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._running = False
        self._core: Optional[BuildCore] = None
        self._plain_logs: list[str] = []
        self._maximized = False
        self._drag_origin: Optional[tuple[int, int, int, int]] = None
        self._resize_origin: Optional[tuple[int, int, int, int, int, int, str]] = None
        self._min_w = 1024
        self._min_h = 700
        self._hydrate_paths()

    def attach_window(self, window) -> None:
        self._window = window
        try:
            window.events.maximized += self._on_maximized
            window.events.restored += self._on_restored
        except Exception:
            _log.debug("Build window events unavailable", exc_info=True)

    def _on_maximized(self) -> None:
        self._maximized = True

    def _on_restored(self) -> None:
        self._maximized = False

    def _hydrate_paths(self) -> None:
        if not str(self._config.get("build_path") or "").strip():
            detected = detect_build_path(self._project_dir)
            if detected:
                self._config.config["build_path"] = detected

    def get_state(self) -> dict[str, Any]:
        cfg = dict(self._config.config)
        source = resolve_build_dir(self._project_dir, cfg.get("build_path"))
        inno = find_inno_setup_path(cfg.get("inno_setup_path") or "")
        return {
            "config": cfg,
            "project_dir": source,
            "project_version": read_project_version(source),
            "preview": preview_output_file(source, cfg),
            "build_path_status": path_status("build", cfg.get("build_path") or "", self._project_dir),
            "output_path_status": path_status("output", cfg.get("output_path") or "", source),
            "inno": {"found": bool(inno), "path": inno or ""},
            "history": BuildHistory(self._project_dir).history[:20],
            "running": self._running,
            "app_name": APP_EXE_NAME,
        }

    def get_help(self) -> str:
        return HELP_CONTENT

    def save_config(self, payload: Optional[dict] = None) -> dict[str, Any]:
        self._apply_config(payload or {})
        return self.get_state()

    def start_build(self, payload: Optional[dict] = None) -> dict[str, Any]:
        with self._run_lock:
            if self._running:
                return {"ok": False, "error": "already running"}
            self._apply_config(payload or {})
            self._running = True
            self._plain_logs = []
            thread = threading.Thread(target=self._run_build, daemon=True)
            thread.start()
        return {"ok": True}

    def stop_build(self) -> dict[str, Any]:
        core = self._core
        if core is not None:
            core.request_stop()
            self._push_log("warning", "正在停止构建...")
        return {"ok": True}

    def pick_directory(self, kind: str = "output") -> str:
        path = self._folder_dialog()
        if not path:
            return ""
        if kind == "build":
            self._config.set("build_path", path)
        elif kind == "output":
            self._config.set("output_path", path)
        return path

    def pick_inno_exe(self) -> str:
        path = self._file_dialog("open", "", "Inno Setup (*.exe)", "All files (*.*)")
        if path:
            self._config.set("inno_setup_path", path)
        return path or ""

    def export_log(self) -> dict[str, Any]:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = self._file_dialog("save", f"build_log_{stamp}.txt", "Text Files (*.txt)")
        if not path:
            return {"ok": False, "cancelled": True}
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(self._plain_logs))
            return {"ok": True, "path": path}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}

    def open_output(self) -> dict[str, Any]:
        source = resolve_build_dir(self._project_dir, self._config.get("build_path"))
        folder = resolve_output_dir(source, self._config.get("output_path") or "")
        if not os.path.isdir(folder):
            return {"ok": False, "error": f"输出目录不存在:\n{folder}\n\n请先执行构建"}
        try:
            os.startfile(folder)  # type: ignore[attr-defined]
        except AttributeError:
            webbrowser.open(folder)
        return {"ok": True, "path": folder}

    def open_url(self, url: str) -> bool:
        text = str(url or "").strip()
        if not text.startswith(("http://", "https://")):
            return False
        webbrowser.open(text)
        return True

    def minimize_window(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def close_window(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def toggle_maximize(self) -> bool:
        if self._window is None:
            return False
        try:
            if self._maximized:
                self._window.restore()
                self._maximized = False
            else:
                self._window.maximize()
                self._maximized = True
        except Exception:
            _log.warning("Could not change the build window state", exc_info=True)
        return self._maximized

    def is_maximized(self) -> bool:
        return self._maximized

    def begin_drag(self, screen_x: float, screen_y: float) -> bool:
        if self._window is None or self._maximized:
            return False
        try:
            self._drag_origin = (
                int(self._window.x),
                int(self._window.y),
                int(screen_x),
                int(screen_y),
            )
            return True
        except Exception:
            self._drag_origin = None
            return False

    def drag_to(self, screen_x: float, screen_y: float) -> None:
        if self._window is None or self._drag_origin is None:
            return
        x0, y0, sx0, sy0 = self._drag_origin
        try:
            self._window.move(x0 + int(screen_x) - sx0, y0 + int(screen_y) - sy0)
        except Exception:
            self._drag_origin = None

    def end_drag(self) -> None:
        self._drag_origin = None

    def begin_resize(self, edge: str, screen_x: float, screen_y: float) -> bool:
        if self._window is None or self._maximized:
            return False
        edge = str(edge or "")
        if edge not in {"n", "s", "e", "w", "ne", "nw", "se", "sw"}:
            return False
        try:
            self._resize_origin = (
                int(self._window.x),
                int(self._window.y),
                int(self._window.width),
                int(self._window.height),
                int(screen_x),
                int(screen_y),
                edge,
            )
            return True
        except Exception:
            self._resize_origin = None
            return False

    def resize_to(self, screen_x: float, screen_y: float) -> None:
        if self._window is None or self._resize_origin is None:
            return
        x, y, w, h, sx0, sy0, edge = self._resize_origin
        dx = int(screen_x) - sx0
        dy = int(screen_y) - sy0
        nw, nh = w, h
        if "e" in edge:
            nw = max(self._min_w, w + dx)
        if "s" in edge:
            nh = max(self._min_h, h + dy)
        if "w" in edge:
            nw = max(self._min_w, w - dx)
        if "n" in edge:
            nh = max(self._min_h, h - dy)
        nx = x + (w - nw) if "w" in edge else x
        ny = y + (h - nh) if "n" in edge else y
        try:
            self._window.resize(nw, nh)
            if "w" in edge or "n" in edge:
                self._window.move(nx, ny)
        except Exception:
            self._resize_origin = None

    def end_resize(self) -> None:
        self._resize_origin = None

    def _apply_config(self, payload: dict) -> None:
        mapping = {
            "clean_build": lambda v: bool(v),
            "verify_build": lambda v: bool(v),
            "generate_report": lambda v: bool(v),
            "custom_version": lambda v: str(v or "").strip(),
            "keep_history": lambda v: max(1, min(50, int(v or 10))),
            "build_path": lambda v: str(v or "").strip(),
            "output_path": lambda v: str(v or "").strip(),
            "build_mode": lambda v: v if v in ("installer", "zip", "portable") else "installer",
            "inno_setup_path": lambda v: str(v or "").strip(),
        }
        for key, coerce in mapping.items():
            if key in payload:
                try:
                    self._config.set(key, coerce(payload[key]))
                except (TypeError, ValueError):
                    pass
        self._config.save()

    def _run_build(self) -> None:
        logger = BuildLogger(use_color=False)
        logger.add_callback(self._on_log)
        core = BuildCore(self._project_dir, self._config, logger)
        self._core = core
        started = datetime.now()
        self._push_log("info", "=" * 50)
        self._push_log("info", "  WATT Build Tool v0.5")
        self._push_log("info", f"  开始时间: {started.strftime('%Y-%m-%d %H:%M:%S')}")
        self._push_log("info", "=" * 50)
        success, message, output_file = False, "构建未开始", None
        try:
            success, message, output_file = core.build(self._on_progress)
            if self._config.get("generate_report") and output_file:
                core.generate_report(output_file, success, message)
        except Exception as exc:
            success, message, output_file = False, str(exc), None
            self._push_log("error", message)
        elapsed = str(datetime.now() - started).split(".")[0]
        self._push_log("info", "")
        self._push_log("info", "=" * 50)
        self._push_log("info", f"  构建结束 - 耗时: {elapsed}")
        self._push_log("info", "=" * 50)
        with self._run_lock:
            self._running = False
            self._core = None
        self._eval(
            "window.wattOnBuildDone && window.wattOnBuildDone("
            + json.dumps({
                "success": success,
                "message": message,
                "output_file": output_file or "",
                "elapsed": elapsed,
            }, ensure_ascii=False)
            + ")"
        )

    def _on_log(self, level: str, message: str, timestamp) -> None:
        self._push_log(level, message, timestamp)

    def _push_log(self, level: str, message: str, timestamp=None) -> None:
        stamp = timestamp or datetime.now()
        line = f"[{stamp.strftime('%H:%M:%S')}] {message}"
        self._plain_logs.append(line)
        self._eval(
            "window.wattOnBuildLog && window.wattOnBuildLog("
            + json.dumps({"level": level, "message": message}, ensure_ascii=False)
            + ")"
        )

    def _on_progress(self, value: int) -> None:
        self._eval(f"window.wattOnBuildProgress && window.wattOnBuildProgress({int(value)})")

    def _eval(self, script: str) -> None:
        window = self._window
        if window is None:
            return
        try:
            with self._eval_lock:
                window.evaluate_js(script)
        except Exception:
            _log.debug("Build window no longer accepts scripts", exc_info=True)

    def _folder_dialog(self) -> str:
        if self._window is None:
            return ""
        try:
            import webview
        except ImportError:
            return ""
        file_dialog = getattr(webview, "FileDialog", None)
        folder_flag = (
            getattr(file_dialog, "FOLDER", None)
            or getattr(file_dialog, "DIRECTORY", None)
            or getattr(webview, "FOLDER_DIALOG", None)
            or getattr(webview, "DIRECTORY_DIALOG", 30)
        )
        try:
            result = self._window.create_file_dialog(folder_flag)
        except Exception:
            return ""
        if not result:
            return ""
        if isinstance(result, str):
            return result
        return str(result[0])

    def _file_dialog(self, kind: str, filename: str, *filters: str) -> str:
        if self._window is None:
            return ""
        try:
            import webview
        except ImportError:
            return ""
        file_dialog = getattr(webview, "FileDialog", None)
        save_flag = getattr(file_dialog, "SAVE", None) or getattr(webview, "SAVE_DIALOG", 10)
        open_flag = getattr(file_dialog, "OPEN", None) or getattr(webview, "OPEN_DIALOG", 20)
        try:
            if kind == "save":
                result = self._window.create_file_dialog(
                    save_flag,
                    save_filename=filename or "build-log.txt",
                    file_types=filters,
                )
            else:
                result = self._window.create_file_dialog(open_flag, file_types=filters)
        except Exception:
            return ""
        if not result:
            return ""
        if isinstance(result, str):
            return result
        return str(result[0])
