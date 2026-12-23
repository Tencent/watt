# -*- coding: utf-8 -*-
"""
Centralized runtime paths for WATT.

Application resources are read from the package or PyInstaller bundle. Runtime
configuration/data/plugins use the user's roaming directory for both WATT Community
deployments. Only legacy installations carrying the marker use the application
directory so their existing data and recovery journals remain discoverable.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Union

APP_NAME = "WATT"
INSTALLER_MODE_MARKER = "WATT_INSTALLER_MODE"
PathLike = Union[str, os.PathLike]


def _ensure_dir(path: Path) -> Path:
    """Create *path* if needed and return it."""
    path.mkdir(parents=True, exist_ok=True)
    return path


def _roaming_base_dir() -> Path:
    """Return the OS-specific roaming config base directory."""
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        if base:
            return Path(base)
        return Path.home() / "AppData" / "Roaming"

    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base)
    return Path.home() / ".config"


def _local_base_dir() -> Path:
    """Return the OS-specific local data/cache base directory."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base)
        return Path.home() / "AppData" / "Local"

    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base)
    return Path.home() / ".local" / "state"


def get_app_dir() -> Path:
    """Return the package directory in development, or the bundle root when frozen."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parents[1]


def get_executable_dir() -> Path:
    """Return the executable directory when frozen, or the package directory in development."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def is_installer_mode() -> bool:
    """Return True when running from a WATT installer deployment."""
    if os.environ.get("WATT_INSTALLER_MODE") == "1":
        return True
    if not getattr(sys, "frozen", False):
        return False
    return (get_executable_dir() / INSTALLER_MODE_MARKER).is_file()


def get_runtime_root_dir() -> Path:
    """Return the writable root for installer-managed runtime files."""
    return get_executable_dir()


def get_resource_dir() -> Path:
    """Return the read-only application resource directory."""
    return get_app_dir()


def get_user_config_dir() -> Path:
    """Return the writable configuration directory."""
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "config")
    return _ensure_dir(_roaming_base_dir() / APP_NAME / "config")


def get_user_data_dir() -> Path:
    """Return the writable application data directory."""
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "data")
    return _ensure_dir(_roaming_base_dir() / APP_NAME / "data")


def get_user_plugin_dir() -> Path:
    """Return the writable plugin installation directory."""
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "watt_plugins")
    return _ensure_dir(_roaming_base_dir() / APP_NAME / "plugins")


def get_log_dir() -> Path:
    """Return the writable log directory."""
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "logs")
    return _ensure_dir(_local_base_dir() / APP_NAME / "logs")


def get_cache_dir() -> Path:
    """Return the writable cache directory."""
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "cache")
    return _ensure_dir(_local_base_dir() / APP_NAME / "cache")


def get_webview_data_dir() -> Path:
    """Return the dedicated writable WebView2 user-data directory.

    Kept separate from ``get_cache_dir()`` so WATT's cache-clearing UI and LRU
    budget never race against locked Edge WebView2 profile files while the GUI
    is open, and separate from ``%TEMP%`` / shared ``EBWebView`` directories.
    """
    if is_installer_mode():
        return _ensure_dir(get_runtime_root_dir() / "webview2")
    return _ensure_dir(_local_base_dir() / APP_NAME / "webview2")


def get_user_config_file(*parts: PathLike) -> Path:
    """Return a file path under the user configuration directory."""
    return get_user_config_dir().joinpath(*map(Path, parts))


def get_user_data_file(*parts: PathLike) -> Path:
    """Return a file path under the user data directory."""
    return get_user_data_dir().joinpath(*map(Path, parts))


def get_log_file(name: str) -> Path:
    """Return a file path under the log directory."""
    return get_log_dir() / name


def get_legacy_package_file(*parts: PathLike) -> Path:
    """Return a legacy file path relative to the application resource root.

    Frozen builds store bundled files under ``sys._MEIPASS`` (same as
    :func:`get_app_dir`), not next to the PYZ module path.
    """
    return get_app_dir().joinpath(*map(Path, parts))


def migrate_file_once(new_path: PathLike, legacy_path: PathLike) -> Path:
    """Copy a legacy runtime file to its new location if the new file is absent.

    The legacy file is intentionally left in place so the migration is safe and
    reversible.  Missing legacy files and copy failures are non-fatal.
    """
    new_path = Path(new_path)
    legacy_path = Path(legacy_path)
    if new_path.exists() or not legacy_path.is_file():
        return new_path

    try:
        new_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_path, new_path)
    except (OSError, shutil.Error):
        logging.getLogger(__name__).warning("Could not migrate legacy settings, original file retained", exc_info=True)
    return new_path
