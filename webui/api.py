"""Python bridge exposed to the HTML shell."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import secrets
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from watt.core.app_paths import _local_base_dir, get_app_dir, get_executable_dir
from watt.core.notification.config import NotificationConfigManager
from watt.core.notification.service import NotificationService
from watt.tools.display_state import get_display_state
from watt.version import BUILD_TIME, VERSION
from watt.webui.catalog import (
    list_categories,
    load_shell_i18n,
    tool_ui_payload,
)
from watt.webui.preview import PreviewSession

_OPEN_URL_ALLOWLIST = frozenset()
_VERSION_ASSIGN = re.compile(r'^(VERSION|BUILD_TIME)\s*=\s*["\']([^"\']*)["\']', re.M)

_log = logging.getLogger(__name__)


def _version_info() -> tuple[str, str]:
    """Read VERSION / BUILD_TIME from the module, then from version.py on disk."""
    version = str(VERSION or "").strip()
    build_time = str(BUILD_TIME or "").strip()
    try:
        import watt.version as ver_mod

        version = str(getattr(ver_mod, "VERSION", version) or version).strip()
        build_time = str(getattr(ver_mod, "BUILD_TIME", build_time) or build_time).strip()
        src = Path(getattr(ver_mod, "__file__", "") or "")
        candidates = [src, src.with_suffix(".py"), get_app_dir() / "version.py"]
        seen: set[Path] = set()
        for path in candidates:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if resolved in seen or not resolved.is_file() or resolved.suffix != ".py":
                continue
            seen.add(resolved)
            text = resolved.read_text(encoding="utf-8")
            found = dict(_VERSION_ASSIGN.findall(text))
            if found.get("VERSION"):
                version = found["VERSION"].strip()
            if found.get("BUILD_TIME"):
                build_time = found["BUILD_TIME"].strip()
                break
    except (ImportError, OSError, ValueError, AttributeError):
        _log.debug("Build metadata is unavailable", exc_info=True)
    return version, build_time


def _parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a JSON object string; garbage or non-objects become ``{}``."""
    try:
        data = json.loads(raw or "{}")
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _native_hwnd(window) -> int:
    native = getattr(window, "native", None)
    handle = getattr(native, "Handle", None) if native is not None else None
    if handle is None:
        return 0
    if hasattr(handle, "ToInt64"):
        return int(handle.ToInt64())
    if hasattr(handle, "ToInt32"):
        return int(handle.ToInt32())
    try:
        return int(handle)
    except (TypeError, ValueError):
        return 0


def _apply_windows_topmost(hwnd: int, enabled: bool) -> None:
    """Set WS_EX_TOPMOST via SetWindowPos. Do not use Form.TopMost from the JS bridge thread."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_window_pos = user32.SetWindowPos
    set_window_pos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    set_window_pos.restype = wintypes.BOOL
    ok = set_window_pos(
        wintypes.HWND(hwnd),
        wintypes.HWND(-1 if enabled else -2),
        0,
        0,
        0,
        0,
        0x0001 | 0x0002 | 0x0010 | 0x0200,  # NOSIZE | NOMOVE | NOACTIVATE | NOOWNERZORDER
    )
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


_FILTER_PATTERN_RE = re.compile(r"^(.*?)\s*\(([^()]+)\)\s*$")


def _build_win32_filter(filters: tuple[str, ...]) -> str:
    """Convert pywebview-style filter labels into Win32 double-NUL filter pairs."""
    pairs: list[str] = []
    for raw in filters or ("All files (*.*)",):
        item = str(raw or "").strip()
        if not item:
            continue
        match = _FILTER_PATTERN_RE.match(item)
        pattern = match.group(2).strip() if match else "*.*"
        pairs.append(f"{item}\0{pattern}\0")
    if not pairs:
        pairs.append("All files (*.*)\0*.*\0")
    return "".join(pairs) + "\0"


def _win32_file_dialog(kind: str, filename: str, filters: tuple[str, ...]):
    """Native Win32 file open/save dialog used by ``--web`` mode without pywebview."""
    import ctypes
    from ctypes import wintypes

    empty = [] if kind == "open_many" else ""
    if sys.platform != "win32":
        return empty

    class _OPENFILENAMEW(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", ctypes.c_void_p),
            ("lpstrCustomFilter", ctypes.c_void_p),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", ctypes.c_void_p),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", ctypes.c_void_p),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", ctypes.c_ssize_t),
            ("lpfnHook", ctypes.c_void_p),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
    fn = comdlg32.GetSaveFileNameW if kind == "save" else comdlg32.GetOpenFileNameW
    fn.argtypes = [ctypes.POINTER(_OPENFILENAMEW)]
    fn.restype = wintypes.BOOL

    filter_buf = ctypes.create_unicode_buffer(_build_win32_filter(filters))
    buf_size = 65536 if kind == "open_many" else 4096
    initial = str(filename or "") if kind == "save" else ""
    file_buf = ctypes.create_unicode_buffer(initial, buf_size)
    def_ext = Path(initial).suffix.lstrip(".") if (kind == "save" and initial) else None

    ofn = _OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
    ofn.lpstrFilter = ctypes.addressof(filter_buf)
    ofn.nFilterIndex = 1
    ofn.lpstrFile = ctypes.addressof(file_buf)
    ofn.nMaxFile = buf_size
    ofn.lpstrDefExt = def_ext or None
    if kind == "save":
        ofn.Flags = 0x00000002 | 0x00000008 | 0x00000800 | 0x00080000
    else:
        flags = 0x00000008 | 0x00000800 | 0x00001000 | 0x00080000
        if kind == "open_many":
            flags |= 0x00000200
        ofn.Flags = flags

    if not fn(ctypes.byref(ofn)):
        return empty
    if kind == "open_many":
        parts: list[str] = []
        for segment in file_buf[:].split("\0"):
            if not segment:
                break
            parts.append(segment)
        if not parts:
            return []
        if len(parts) == 1:
            return [parts[0]]
        return [os.path.join(parts[0], name) for name in parts[1:]]
    return file_buf.value or ""


def _win32_browse_directory(title: str = "Select Folder") -> str:
    """Native Win32 folder picker used by ``--web`` mode without pywebview."""
    import ctypes
    from ctypes import wintypes

    if sys.platform != "win32":
        return ""

    class _BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ("hwndOwner", wintypes.HWND),
            ("pidlRoot", ctypes.c_void_p),
            ("pszDisplayName", ctypes.c_void_p),
            ("lpszTitle", wintypes.LPCWSTR),
            ("ulFlags", wintypes.UINT),
            ("lpfn", ctypes.c_void_p),
            ("lParam", ctypes.c_ssize_t),
            ("iImage", ctypes.c_int),
        ]

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(_BROWSEINFOW)]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL

    hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    need_uninit = hr in (0, 1)
    pidl = None
    try:
        display_buf = ctypes.create_unicode_buffer(260)
        bi = _BROWSEINFOW()
        bi.pszDisplayName = ctypes.addressof(display_buf)
        bi.lpszTitle = title
        bi.ulFlags = 0x0001 | 0x0010 | 0x0040  # RETURNONLYFSDIRS | EDITBOX | NEWDIALOGSTYLE
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(bi))
        if not pidl:
            return ""
        path_buf = ctypes.create_unicode_buffer(4096)
        if not shell32.SHGetPathFromIDListW(pidl, path_buf):
            return ""
        return path_buf.value or ""
    finally:
        if pidl:
            ole32.CoTaskMemFree(pidl)
        if need_uninit:
            ole32.CoUninitialize()


class ShellApi:
    def __init__(self, runtime=None) -> None:
        self._window = None
        self._shutdown_cb: Optional[Callable[[], None]] = None
        self._runtime = runtime
        self._on_top = False
        self._maximized = False
        self._drag_origin: Optional[tuple[int, int, int, int]] = None
        self._resize_origin: Optional[tuple[int, int, int, int, int, int, str]] = None
        self._engine = "WebView2 (system)" if sys.platform == "win32" else platform.system()
        self._min_w = 1024
        self._min_h = 700
        self._notification = (
            runtime.notification
            if runtime is not None and getattr(runtime, "notification", None) is not None
            else NotificationConfigManager()
        )
        self._drop_bound = False
        self._allowed_read_paths: set[str] = set()
        # Web tabs and native bridge calls can arrive on different threads.
        self._update_guard = threading.Lock()
        self._update_offer: Optional[tuple[str, str]] = None
        self._checking_update = False
        self._installing = False
        self._starting_task = False

    def _record_allowed_paths(self, paths: Any) -> None:
        items = [paths] if isinstance(paths, str) else list(paths or ())
        for raw in items:
            if not raw:
                continue
            try:
                resolved = os.path.normcase(str(Path(str(raw)).resolve()))
                self._allowed_read_paths.add(resolved)
            except OSError:
                pass

    def attach_window(self, window) -> None:
        if self._window is not None:
            return
        self._window = window
        if self._runtime is not None:
            self._runtime.attach_window(window)
        try:
            window.events.maximized += self._on_maximized
            window.events.restored += self._on_restored
            window.events.loaded += self._enable_native_file_drop
        except Exception:
            _log.debug("Window events are unavailable", exc_info=True)

    def set_web_mode(self, shutdown_cb: Callable[[], None]) -> None:
        """Bind browser-mode lifecycle callback (used by ``WATT --web``)."""
        self._shutdown_cb = shutdown_cb
        self._engine = "Browser (local HTTP)"

    def _on_maximized(self) -> None:
        self._maximized = True

    def _on_restored(self) -> None:
        self._maximized = False

    def _enable_native_file_drop(self, *args: Any) -> None:
        """Let WebView2 report real filesystem paths on OS file drops."""
        if self._runtime is not None and self._runtime.is_shutdown:
            return
        try:
            from webview.dom import _dnd_state

            _dnd_state["num_listeners"] = max(int(_dnd_state.get("num_listeners") or 0), 1)
        except Exception:
            _log.debug("Native file drop is unavailable", exc_info=True)
        if self._drop_bound or self._window is None:
            return
        try:
            from webview.dom import DOMEventHandler

            dom = getattr(self._window, "dom", None)
            body = getattr(dom, "body", None) if dom is not None else None
            if body is None:
                return
            body.on("drop", DOMEventHandler(self._on_native_file_drop, prevent_default=False))
            self._drop_bound = True
        except Exception as exc:
            if self._runtime is not None and self._runtime.is_shutdown:
                _log.debug("native file drop listener skipped during shutdown: %s", exc)
            else:
                _log.warning("native file drop listener failed: %s", exc)

    def _on_native_file_drop(self, event: Any = None) -> None:
        files = []
        if isinstance(event, dict):
            files = ((event.get("dataTransfer") or {}).get("files") or [])
        paths: list[str] = []
        for item in files:
            if not isinstance(item, dict):
                continue
            path = item.get("pywebviewFullPath") or item.get("path") or ""
            if path:
                paths.append(str(path))
        if not paths:
            paths = self.consume_dropped_paths()
        if paths:
            self._record_allowed_paths(paths)
        if paths and self._runtime is not None:
            self._runtime.push_event("files_dropped", paths)

    def consume_dropped_paths(self) -> list[str]:
        """Return native drop paths captured by WebView2, then clear the buffer."""
        try:
            from webview.dom import _dnd_state
        except Exception:
            return []
        items = list(_dnd_state.get("paths") or [])
        _dnd_state["paths"] = []
        paths: list[str] = []
        for item in items:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                paths.append(str(item[1]))
            elif isinstance(item, str) and item:
                paths.append(item)
        if paths:
            self._record_allowed_paths(paths)
        return paths

    def get_bootstrap(self, lang: str = "zh") -> dict[str, Any]:
        lang = "en" if str(lang or "zh").lower().startswith("en") else "zh"
        if self._runtime is not None:
            self._runtime.update_settings({"lang": lang})
        settings = self._runtime.settings() if self._runtime is not None else {}
        version, build_time = _version_info()
        return {
            "version": version,
            "build_time": build_time,
            "buildTime": build_time,
            "engine": self._engine,
            "platform": platform.platform(),
            "lang": lang,
            "i18n": load_shell_i18n(lang),
            "catalog": list_categories(lang),
            "categories": list_categories(lang),
            "plugins": list_categories(lang, include_disabled=True),
            "connection": self._status_payload(),
            "settings": settings,
            "notifications": self.get_notifications(),
            "on_top": self._on_top,
            "web_mode": self._shutdown_cb is not None,
            "prototype": False,
        }

    def open_url(self, url: str) -> dict[str, Any]:
        """Open an explicitly allowlisted HTTPS URL in the system browser."""
        raw = str(url or "").strip()
        if raw not in _OPEN_URL_ALLOWLIST or urlparse(raw).scheme != "https":
            return {"ok": False, "error": "url not allowed"}
        try:
            webbrowser.open(raw)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "url": raw}

    def get_about_meta(self) -> dict[str, str]:
        version, build_time = _version_info()
        return {"version": version, "build_time": build_time, "buildTime": build_time}

    def send_like(self, target: str = "app") -> dict[str, Any]:
        """Record a user like ("app" or a tool id) and report it anonymously.

        The record carries no personal data (event/target/version/ts only).
        Delivered synchronously (short timeout, bridge thread is off-UI) so
        the response can carry the total count for the UI toast.
        """
        from watt.core.feedback import send_like as report_like

        version, _build = _version_info()
        return report_like(str(target or "app"), version=version, wait=True)

    def get_like_state(self) -> dict[str, Any]:
        """Return locally remembered like targets and endpoint configuration."""
        from watt.core.feedback import get_liked_targets, resolve_endpoint

        return {
            "likes": get_liked_targets(),
            "configured": bool(resolve_endpoint()),
        }

    def get_catalog(self, lang: str = "zh") -> list[dict[str, Any]]:
        return list_categories(lang)

    def get_plugins(self, lang: str = "zh") -> list[dict[str, Any]]:
        return list_categories(lang, include_disabled=True)

    def get_platform_capabilities(self, lang: str = "zh") -> list[dict[str, Any]]:
        from watt.core.capabilities import list_platform_capabilities

        return list_platform_capabilities(lang)

    def get_i18n(self, lang: str = "zh") -> dict[str, str]:
        return load_shell_i18n(lang)

    def get_tool_ui(self, tool_id: str, lang: str = "zh") -> dict[str, Any]:
        return tool_ui_payload(str(tool_id or ""), lang)

    def load_tool_ui(self, tool_id: str, lang: str = "zh") -> dict[str, Any]:
        return tool_ui_payload(str(tool_id or ""), lang)

    def connect_wwise(self, port: Optional[int] = None) -> dict[str, Any]:
        if self._runtime is None:
            return self._fail("Runtime is not ready.")
        return self._runtime.connect_wwise(port=port)

    def scan_wwise_instances(self) -> dict[str, Any]:
        if self._runtime is None:
            return {"ok": False, "error": "Runtime is not ready.", "instances": []}
        return self._runtime.scan_wwise_instances()

    def set_waapi_auto(self) -> dict[str, Any]:
        if self._runtime is None:
            return {"ok": False, "error": "Runtime is not ready."}
        return self._runtime.set_waapi_auto()

    def disconnect_wwise(self) -> dict[str, Any]:
        if self._runtime is None:
            return self._status_payload()
        return self._runtime.disconnect_wwise()

    def get_connection(self) -> dict[str, Any]:
        return self._status_payload()

    def run_tool(self, tool_id: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if self._runtime is None:
            return {"ok": False, "error": "Runtime is not ready."}
        with self._update_guard:
            if self._installing or self._starting_task:
                return {"ok": False, "error": "WATT is busy."}
            self._starting_task = True
        try:
            return self._runtime.run_tool(str(tool_id or ""), params or {})
        finally:
            with self._update_guard:
                self._starting_task = False

    @staticmethod
    def _update_view(result: Any) -> dict[str, Any]:
        """Return display fields only. Never accept install paths or URLs from the UI."""
        if not isinstance(result, dict) or not isinstance(result.get("status"), str):
            return {"ok": False, "status": "error"}
        view = {"ok": result.get("ok") is True, "status": result["status"]}
        for key in ("current_version", "current_build", "latest_version", "latest_build", "build_id", "notes"):
            if isinstance(result.get(key), str):
                view[key] = result[key]
        return view

    @staticmethod
    def _new_update_result(result: dict[str, Any]) -> bool:
        # Browser origins use ephemeral ports. Persist a small receipt per local
        # installation so opening another tab or restarting won't repeat a notice.
        try:
            from watt.core.update_engine import atomic_write
            directory = _local_base_dir() / "WATT" / "updates" / "gui"
            directory.mkdir(parents=True, exist_ok=True)
            install = os.path.normcase(str(get_executable_dir()))
            receipt = directory / hashlib.sha256(install.encode()).hexdigest()
            fields = (result.get(k) for k in ("result_id", "status", "build_id", "current_build"))
            marker = hashlib.sha256(json.dumps(list(fields)).encode()).digest()
            if receipt.is_file():
                with receipt.open("rb") as stream:
                    if stream.read(len(marker) + 1) == marker:
                        return False
            atomic_write(receipt, marker)
        except OSError:
            pass  # A read-only profile shouldn't hide a failed update.
        return True

    def update_status(self) -> dict[str, Any]:
        try:
            from watt.core.updates import update_status
            raw = update_status()
            view = self._update_view(raw)
            if view["status"] in ("installed", "rolled_back", "error") and isinstance(raw, dict):
                with self._update_guard:
                    view["notify"] = self._new_update_result(raw)
            return view
        except Exception:
            return {"ok": False, "status": "error"}

    def check_update(self, force: bool = False) -> dict[str, Any]:
        if type(force) is not bool:
            return {"ok": False, "status": "error"}
        with self._update_guard:
            if self._checking_update or self._installing:
                return {"ok": False, "status": "busy"}
            self._checking_update = True
            self._update_offer = None
        try:
            from watt.core.updates import check_update
            view = self._update_view(check_update(force=force))
            if view["status"] == "available":
                if not (view["ok"] and view.get("build_id", "").strip() and view.get("latest_version", "").strip()):
                    return {"ok": False, "status": "error"}
                view["offer_id"] = secrets.token_urlsafe(24)
                with self._update_guard:
                    self._update_offer = (view["build_id"], view["offer_id"])
            return view
        except Exception:
            return {"ok": False, "status": "error"}
        finally:
            with self._update_guard:
                self._checking_update = False

    def request_install(self, build_id: str, confirmed: bool = False, offer_id: str = "") -> dict[str, Any]:
        with self._update_guard:
            if (confirmed is not True or not isinstance(build_id, str) or not isinstance(offer_id, str)
                    or self._update_offer != (build_id, offer_id)):
                return {"ok": False, "status": "expired"}
            if (self._checking_update or self._installing or self._starting_task
                    or self._runtime is None or self.is_tool_running() or getattr(self._runtime, "is_shutdown", False)):
                return {"ok": False, "status": "busy"}
            self._update_offer = None
            self._installing = True
        try:
            from watt.core.updates import request_install
            view = self._update_view(request_install(build_id, confirmed=True))
        except Exception:
            view = {"ok": False, "status": "error"}
        if not (view["ok"] and view["status"] == "pending"):
            with self._update_guard:
                self._installing = False
            if view["ok"] or view["status"] == "pending":
                return {"ok": False, "status": "error"}
            return view
        # Let the RPC reply reach the client before initiating normal GUI teardown.
        timer = threading.Timer(0.4, self._close_for_update)
        timer.daemon = True
        timer.start()
        return view

    def _close_for_update(self) -> None:
        if self._installing and not self.is_tool_running():
            self.close_window()

    def is_tool_running(self) -> bool:
        return self._runtime is not None and self._runtime.is_running()

    def stop_tool(self) -> dict[str, Any]:
        if self._runtime is None:
            return {"ok": False}
        return self._runtime.stop_tool()

    def dialog_respond(self, dialog_id: str, value: Any = None) -> bool:
        if self._runtime is None:
            return False
        return bool(self._runtime.dialog_respond(str(dialog_id), value))

    def get_pending_logs(self) -> list[str]:
        if self._runtime is None:
            return []
        return self._runtime.drain_logs()

    def save_settings(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        if self._runtime is None:
            return {}
        return self._runtime.update_settings(payload or {})

    def get_settings(self) -> dict[str, Any]:
        if self._runtime is None:
            return {}
        return self._runtime.settings()

    def get_cache_stats(self) -> dict[str, Any]:
        from watt.core.cache_budget import get_cache_usage

        try:
            return get_cache_usage()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def clear_cache(self) -> dict[str, Any]:
        from watt.core.cache_budget import clear_cache_dir

        if self._runtime is not None and hasattr(self._runtime, "is_running") and self._runtime.is_running():
            return {"ok": False, "error": "cannot clear cache while a tool is running"}
        try:
            return clear_cache_dir()
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_notifications(self) -> dict[str, Any]:
        self._notification.load()
        return self._notification.raw_config

    def save_notifications(self, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        try:
            self._notification.save({} if payload is None else payload)
        except (OSError, ValueError, TypeError) as exc:
            _log.warning("Could not save notification settings (%s)", type(exc).__name__)
            return {"ok": False, "saved": False, "error": "Could not save notification settings."}
        try:
            self._notification.apply_to_service(NotificationService.instance())
        except Exception as exc:
            _log.warning("Could not activate notification settings (%s)", type(exc).__name__)
            return {"ok": False, "saved": True, "error": "Notification settings saved but not applied."}
        return {**self._notification.raw_config, "ok": True, "saved": True}

    def test_notification(self, channel: str) -> dict[str, Any]:
        name_map = {"Bark": "Bark", "WeCom": "WeCom", "Webhook": "Custom Webhook"}
        provider = name_map.get(str(channel), str(channel))
        try:
            self._notification.apply_to_service(NotificationService.instance())
            ok = NotificationService.instance().send_test(provider)
            return {"ok": bool(ok)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_tool_enabled(self, tool_id: str, enabled: bool) -> dict[str, Any]:
        state = get_display_state()
        if not state.set_tool_enabled(str(tool_id), bool(enabled)):
            return {"ok": False, "enabled": state.is_tool_enabled(str(tool_id)),
                    "error": "Could not save the tool display settings."}
        lang = "zh"
        if self._runtime is not None:
            lang = self._runtime.settings().get("lang") or "zh"
        try:
            from watt.core.history import record_operation

            record_operation(
                kind="plugin",
                status="info",
                tool_id=str(tool_id or ""),
                message="enabled" if enabled else "disabled",
            )
        except Exception:
            _log.warning("Could not record plugin state change", exc_info=True)
        return {
            "ok": True,
            "tool_id": tool_id,
            "enabled": bool(enabled),
            "catalog": list_categories(lang),
            "plugins": list_categories(lang, include_disabled=True),
        }

    def import_plugin_zip(self) -> dict[str, Any]:
        path = self.pick_open_path("ZIP Files (*.zip)")
        if not path:
            return {"ok": False, "cancelled": True}
        from watt.tools.plugin_io import install_plugin_zip

        result = install_plugin_zip(path)
        lang = "zh"
        if self._runtime is not None:
            lang = self._runtime.settings().get("lang") or "zh"
        result["catalog"] = list_categories(lang)
        result["plugins"] = list_categories(lang, include_disabled=True)
        try:
            from watt.core.history import record_operation

            record_operation(
                kind="plugin",
                status="success" if result.get("ok") else "failed",
                tool_id=str(result.get("tool_id") or ""),
                message=Path(path).name,
                extra={"error": result.get("error") or ""} if not result.get("ok") else {},
            )
        except Exception:
            _log.warning("Could not record plugin import", exc_info=True)
        return result

    def pick_open_path(self, file_types: str = "All files (*.*)") -> str:
        return self._file_dialog("open", "", file_types)

    def pick_open_paths(self, file_types: str = "All files (*.*)") -> list[str]:
        result = self._file_dialog("open_many", "", file_types)
        if not result:
            return []
        if isinstance(result, str):
            return [result] if result else []
        return [str(item) for item in result if item]

    def pick_save_path(self, filename: str = "watt-log.txt", file_types: str = "Text Files (*.txt)") -> str:
        return self._file_dialog("save", filename, file_types)

    def pick_directory(self) -> str:
        if self._window is None:
            if self._shutdown_cb is not None and sys.platform == "win32":
                try:
                    return _win32_browse_directory()
                except Exception as exc:
                    _log.warning("native directory dialog failed: %s", exc)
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
        except Exception as exc:
            _log.warning("directory dialog failed: %s", exc)
            return ""
        if not result:
            return ""
        if isinstance(result, str):
            return result
        return str(result[0])

    def read_text_file(self, path: str) -> dict[str, Any]:
        """Read a local utf-8 / utf-8-sig text file (bounded to 5 MB; picker/drop allowlisted in live GUI)."""
        raw = str(path or "").strip().strip('"')
        if not raw or not os.path.isfile(raw):
            return {"ok": False, "error": "not a file"}
        file_path = Path(raw)
        try:
            resolved = file_path.resolve()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        if self._window is not None or self._shutdown_cb is not None:
            norm = os.path.normcase(str(resolved))
            if norm not in self._allowed_read_paths or resolved.suffix.lower() not in {".txt", ".csv"}:
                return {"ok": False, "error": "path not permitted"}
        try:
            if resolved.stat().st_size > 5 * 1024 * 1024:
                return {"ok": False, "error": "file too large"}
            with open(resolved, "r", encoding="utf-8-sig") as handle:
                content = handle.read()
        except UnicodeDecodeError:
            return {"ok": False, "error": "not utf-8 text"}
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": raw, "content": content}

    def save_log(self, content: str, filename: str = "watt-log.txt") -> dict[str, Any]:
        path = self.pick_save_path(filename, "Text Files (*.txt)")
        if not path:
            return {"ok": False, "cancelled": True}
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(content or "")
            return {"ok": True, "path": path}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def last_tool_result_json(self, run_id: Optional[int] = None) -> dict[str, Any]:
        """Return the last tool result as a JSON string (Edge js_api keeps lists)."""
        runtime = self._runtime
        payload_json = runtime.last_tool_result_json(run_id) if runtime is not None else None
        if not payload_json:
            return {"ok": False, "error": "no result"}
        return {"ok": True, "payload_json": payload_json}

    def activate_audio_row(self, run_id: int, index: int, action: str) -> dict[str, bool]:
        from .audio_query import activate_row
        try:
            return {"ok": activate_row(self._runtime, run_id, index, action)}
        except Exception:
            _log.warning("Audio result action unavailable", exc_info=True)
            return {"ok": False}

    def export_tool_result(self, run_id: Optional[int] = None, export_format: str = "") -> dict[str, Any]:
        """Save the complete result using the format selected for this run."""
        from watt.core.table_export import write_csv_file, write_xlsx_file

        runtime = self._runtime
        payload = runtime.last_tool_result(run_id) if runtime is not None else None
        if payload is None:
            return {"ok": False, "error": "no result"}
        if export_format == "manifest":
            if (type(run_id) is not int or payload.get("tool_id") != "smart_reference_copy"
                    or not payload.get("wizard_manifest")):
                return {"ok": False, "error": "No verified manifest for this run."}
            path = self.pick_save_path("ReferencePackage.json", "JSON (*.json)")
            if not path:
                return {"ok": False, "cancelled": True}
            if Path(path).suffix.lower() != ".json" or runtime.last_tool_result(run_id) is not payload:
                return {"ok": False, "error": "Choose a .json file for the current result."}
            try:
                text = json.dumps(payload["wizard_manifest"], ensure_ascii=False, indent=2)
                Path(path).write_text(text, encoding="utf-8")
                return {"ok": True, "path": path}
            except (OSError, TypeError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
        headers = [str(h) for h in (payload.get("headers") or [])]
        items = payload.get("items") or []
        filename = str(payload.get("filename_base") or "Report")
        xlsx = payload.get("tool_id") == "export_list" and payload.get("export_format") == "xlsx"
        if payload.get("tool_id") == "event_audio_query":
            xlsx = export_format == "xlsx"
        suffix = ".xlsx" if xlsx else ".csv"
        if not filename.lower().endswith(suffix):
            filename += suffix
        path = self.pick_save_path(filename, "Excel Files (*.xlsx)" if xlsx else "CSV Files (*.csv)")
        if not path:
            return {"ok": False, "cancelled": True}

        def row(item):
            if isinstance(item, dict):
                return [str(item.get(h, "")) for h in headers]
            if isinstance(item, (list, tuple)):
                return [str(cell) for cell in item]
            return [str(item)]

        try:
            write_table = write_xlsx_file if xlsx else write_csv_file
            write_table(path, headers, items, row)
            return {"ok": True, "path": path}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_history(self, filter_json: str = "{}") -> str:
        """Return a JSON string of ``{"ok": true, total, page, pages, items}``."""
        if self._runtime is None:
            return '{"ok": false}'
        try:
            from watt.core.history import get_history_store
            from watt.core.history.store import filter_query_kwargs

            raw = _parse_json_object(filter_json)
            result = get_history_store().query(**filter_query_kwargs(raw))
            return json.dumps({"ok": True, **result}, default=str, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    def get_history_detail(self, record_id: str = "") -> str:
        """Return a JSON string of ``{"ok": true, "item": {...}}`` or not-found."""
        if self._runtime is None:
            return '{"ok": false}'
        try:
            from watt.core.history import get_history_store

            item = get_history_store().get(str(record_id or ""))
            if item is None:
                return json.dumps({"ok": False, "error": "not found"}, ensure_ascii=False)
            return json.dumps({"ok": True, "item": item}, default=str, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    def get_history_stats(self) -> str:
        """Return a JSON string of ``{"ok": true, ...stats}``."""
        if self._runtime is None:
            return '{"ok": false}'
        try:
            from watt.core.history import get_history_store

            stats = get_history_store().stats()
            return json.dumps({"ok": True, **stats}, default=str, ensure_ascii=False)
        except Exception as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

    def clear_history(self) -> dict[str, Any]:
        if self._runtime is None:
            return {"ok": False, "error": "Runtime is not ready."}
        from watt.core.history import get_history_store
        from watt.core.history.store import HistoryClearError

        try:
            cleared = get_history_store().clear()
        except HistoryClearError as exc:
            return {"ok": False, "cleared": exc.cleared, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "cleared": 0, "error": str(exc)}
        return {"ok": True, "cleared": cleared}

    def export_history(self, filter_json: str = "{}") -> dict[str, Any]:
        """Export matching history rows as CSV via the native save dialog."""
        if self._runtime is None:
            return {"ok": False, "error": "Runtime is not ready."}
        try:
            from watt.core.history import get_history_store
            from watt.core.history.store import filter_query_kwargs

            raw = _parse_json_object(filter_json)
            kwargs = filter_query_kwargs(raw)
            kwargs.pop("page", None)
            kwargs.pop("page_size", None)
            store = get_history_store()
            result = store.query(page=1, page_size=100000, **kwargs)
            path = self.pick_save_path("watt-history.csv", "CSV Files (*.csv)")
            if not path:
                return {"ok": False, "cancelled": True}
            store.export_csv(path, records=result.get("items") or [])
            return {"ok": True, "path": path}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _preview(self, connection_id, command, *args, empty=None) -> dict[str, Any]:
        """A request and its response must belong to the page's original connection."""
        session = self._runtime.preview_session(connection_id) if self._runtime else None
        if session is not None:
            result = command(session, *args)
            if session.active:
                return result
        result = {"ok": False, "connected": False}
        if empty:
            result[empty] = []
        return result

    def preview_state(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.state, empty="objects")

    def preview_import_selected(self, z: float = 0.0, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.import_selected, z, empty="objects")

    def preview_add_object(
        self, event: str = "", z: float = 0.0, connection_id: Optional[int] = None
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.add_object, event, z)

    def preview_update_object(
        self,
        old_name: str,
        name: str,
        event: str = "",
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        connection_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.update_object, old_name, name, event, x, y, z)

    def preview_remove(self, name: str, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.remove, name)

    def preview_cleanup(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.cleanup, empty="objects")

    def preview_set_position(
        self, name: str, x: float, y: float, z: float = 0.0, connection_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.set_position, name, x, y, z)

    def preview_play(self, name: str, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.play, name)

    def preview_play_all(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.play_all)

    def preview_stop(self, name: str = "", connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.stop, name or None)

    def preview_stop_all(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.stop_all)

    def preview_events(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.events, empty="events")

    def preview_rtpcs(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.rtpcs, empty="rtpcs")

    def preview_switch_groups(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.switch_groups, empty="groups")

    def preview_set_rtpc(
        self, name: str, value: float, target: str = "", connection_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.set_rtpc, name, value, target)

    def preview_set_switch(
        self, group: str, state: str, target: str = "", connection_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.set_switch, group, state, target)

    def preview_start_path(
        self, name: str, points: Optional[list] = None, duration: float = 5.0,
        loop: bool = False, connection_id: Optional[int] = None,
    ) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.start_path, name, points or [], duration, loop)

    def preview_stop_path(self, connection_id: Optional[int] = None) -> dict[str, Any]:
        return self._preview(connection_id, PreviewSession.stop_path)

    def set_always_on_top(self, enabled: bool) -> bool:
        requested = bool(enabled)
        window = self._window
        if window is None:
            return self._on_top
        try:
            if sys.platform == "win32":
                hwnd = _native_hwnd(window)
                if not hwnd:
                    _log.warning("set_always_on_top: native hwnd unavailable")
                    return self._on_top
                _apply_windows_topmost(hwnd, requested)
                try:
                    window._Window__on_top = requested
                except (AttributeError, TypeError):
                    _log.debug("Could not cache the native topmost state", exc_info=True)
            else:
                window.on_top = requested
            self._on_top = requested
        except Exception as exc:
            _log.warning("set_always_on_top failed: %s", exc)
        return self._on_top

    def minimize_window(self) -> None:
        if self._window is not None:
            self._window.minimize()

    def minimize(self) -> None:
        self.minimize_window()

    def close_window(self) -> None:
        if self._window is not None:
            self._window.destroy()
        elif self._shutdown_cb is not None:
            timer = threading.Timer(0.15, self._shutdown_cb)
            timer.daemon = True
            timer.start()

    def close(self) -> None:
        self.close_window()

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
        except Exception as exc:
            _log.warning("toggle_maximize failed: %s", exc)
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
        except Exception as exc:
            _log.warning("begin_drag failed: %s", exc)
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
        except Exception as exc:
            _log.warning("begin_resize failed: %s", exc)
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

    def _file_types(self, file_types: Any) -> tuple[str, ...]:
        if isinstance(file_types, str):
            items = [file_types] if file_types.strip() else []
        elif isinstance(file_types, (list, tuple)):
            items = [str(item) for item in file_types if item]
        else:
            items = []
        valid: list[str] = []
        try:
            from webview.util import parse_file_type
        except Exception:
            parse_file_type = None
        for item in items:
            if parse_file_type is None:
                valid.append(item)
                continue
            try:
                parse_file_type(item)
                valid.append(item)
            except Exception:
                _log.warning("invalid file filter skipped: %s", item)
        if not valid:
            valid = ["All files (*.*)"]
        elif "All files (*.*)" not in valid:
            valid.append("All files (*.*)")
        return tuple(valid)

    def _file_dialog(self, kind: str, filename: str, file_types: Any):
        empty = [] if kind == "open_many" else ""
        if self._window is None:
            if self._shutdown_cb is not None and sys.platform == "win32":
                filters = self._file_types(file_types)
                try:
                    picked = _win32_file_dialog(kind, filename or "watt.txt", filters)
                except Exception as exc:
                    _log.warning("native file dialog failed: %s", exc)
                    return empty
                if not picked:
                    return empty
                if kind == "open_many":
                    self._record_allowed_paths(picked)
                    return picked
                if kind != "save":
                    self._record_allowed_paths(picked)
                return picked
            return empty
        try:
            import webview
        except ImportError:
            return empty
        file_dialog = getattr(webview, "FileDialog", None)
        save_flag = getattr(file_dialog, "SAVE", None) or getattr(webview, "SAVE_DIALOG", 10)
        open_flag = getattr(file_dialog, "OPEN", None) or getattr(webview, "OPEN_DIALOG", 20)
        filters = self._file_types(file_types)
        try:
            if kind == "save":
                result = self._window.create_file_dialog(
                    save_flag,
                    save_filename=filename or "watt.txt",
                    file_types=filters,
                )
            elif kind == "open_many":
                result = self._window.create_file_dialog(
                    open_flag,
                    allow_multiple=True,
                    file_types=filters,
                )
            else:
                result = self._window.create_file_dialog(
                    open_flag,
                    allow_multiple=False,
                    file_types=filters,
                )
        except Exception as exc:
            _log.warning("file dialog failed: %s", exc)
            return empty
        if not result:
            return empty
        if kind == "open_many":
            picked = [result] if isinstance(result, str) else [str(item) for item in result]
            self._record_allowed_paths(picked)
            return picked
        picked_one = result if isinstance(result, str) else str(result[0])
        if kind != "save":
            self._record_allowed_paths(picked_one)
        return picked_one

    def _status_payload(self) -> dict[str, Any]:
        if self._runtime is not None:
            return self._runtime.connection_payload()
        return {
            "ok": False,
            "connected": False,
            "project": "",
            "wwise": "",
            "message": "未连接 Wwise",
        }

    def _fail(self, message: str) -> dict[str, Any]:
        payload = self._status_payload()
        payload["ok"] = False
        payload["error"] = message
        payload["message"] = message
        return payload
