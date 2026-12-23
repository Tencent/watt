# -*- coding: utf-8 -*-
"""Locate a packaged WATT.exe for frozen CLI subprocess tests.

Search order (first existing file wins):

1. ``WATT_E2E_EXE`` or ``WATT_EXE`` environment variable
2. ``dist/WATT.exe`` — PyInstaller onefile output (``WATT.spec``)
3. ``dist/WATT/WATT.exe`` — installer and ZIP onedir COLLECT output
4. ``release/WATT.exe`` — copied onefile binary
5. newest ``release/WATT_*.exe`` — legacy onefile target
   (``WATT_<version>.exe``; legacy ``*_Portable.exe`` still matches)

Inno Setup ``*_Installer.exe`` wrappers, Fluent-era builds, and ``*Setup*``
installers are ignored. Tests skip when nothing matches; do not build here.

Default ``pytest`` (no ``-m e2e`` and no explicit ``tests/e2e`` path) does not
collect this directory. After a pack: ``pytest -m e2e``.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_VARS = ("WATT_E2E_EXE", "WATT_EXE")
_PORTABLE_GLOB = "WATT_*.exe"
_SKIP_NAME_TOKENS = ("installer", "fluent", "setup")


def _markexpr_selects_e2e(markexpr: str) -> bool:
    expr = (markexpr or "").strip()
    if not expr:
        return False
    if not re.search(r"(?<![\w.])e2e(?![\w.])", expr):
        return False
    if re.search(r"\bnot\s*\(?\s*e2e\b", expr):
        return False
    return True


def _path_args_select_e2e(config) -> bool:
    for arg in config.args or []:
        text = str(arg).replace("\\", "/").lower()
        if "tests/e2e" in text or text.rstrip("/").endswith("/e2e"):
            return True
        if "test_frozen_cli" in text:
            return True
    return False


def _e2e_explicitly_requested(config) -> bool:
    markexpr = getattr(config.option, "markexpr", None) or ""
    return _markexpr_selects_e2e(markexpr) or _path_args_select_e2e(config)


def pytest_ignore_collect(collection_path, config):
    """Keep this directory out of the default suite (same idea as live tests)."""
    if _e2e_explicitly_requested(config):
        return False
    return True


def _env_exe() -> tuple[Path | None, str | None]:
    """Return (path, skip_reason). skip_reason is set when the env var is unusable."""
    for name in _ENV_VARS:
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return candidate.resolve(), None
        return None, f"{name}={raw!r} is set but is not a file"
    return None, None


def _is_cli_portable_name(name: str) -> bool:
    lowered = name.lower()
    return not any(token in lowered for token in _SKIP_NAME_TOKENS)


def _portable_exes(release_dir: Path) -> list[Path]:
    if not release_dir.is_dir():
        return []
    found = [
        path
        for path in release_dir.glob(_PORTABLE_GLOB)
        if path.is_file() and _is_cli_portable_name(path.name)
    ]
    found.sort(key=lambda item: item.stat().st_mtime, reverse=True)
    return found


def iter_watt_exe_candidates(root: Path | None = None) -> list[Path]:
    """Ordered candidate paths used by the frozen EXE harness."""
    root = REPO_ROOT if root is None else Path(root)
    dist = root / "dist"
    release = root / "release"
    ordered: list[Path] = [
        dist / "WATT.exe",
        dist / "WATT" / "WATT.exe",
        release / "WATT.exe",
    ]
    ordered.extend(_portable_exes(release))
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in ordered:
        resolved = path if path.is_absolute() else (root / path)
        try:
            key = resolved.resolve() if resolved.exists() else resolved
        except OSError:
            key = resolved
        if key in seen:
            continue
        seen.add(key)
        unique.append(resolved)
    return unique


def find_watt_exe(root: Path | None = None) -> Path | None:
    """Return the first existing frozen WATT CLI binary, or None."""
    env_path, env_error = _env_exe()
    if env_error:
        return None
    if env_path is not None:
        return env_path
    for candidate in iter_watt_exe_candidates(root):
        if candidate.is_file():
            return candidate.resolve()
    return None


def watt_exe_skip_reason(root: Path | None = None) -> str | None:
    """Human-readable skip text when no frozen EXE is available."""
    _env_path, env_error = _env_exe()
    if env_error:
        return env_error
    return (
        "WATT.exe not found (frozen E2E harness). "
        "Build with `python build_tool.py --cli --mode zip` for dist/WATT/WATT.exe. "
        "Or set WATT_E2E_EXE to the binary. "
        f"Looked under {REPO_ROOT if root is None else root}."
    )


@pytest.fixture(scope="session")
def watt_exe() -> Path:
    """Path to a packaged WATT.exe. Skips the harness when none is on disk."""
    path = find_watt_exe()
    if path is None:
        pytest.skip(watt_exe_skip_reason())
    return path
