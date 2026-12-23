# -*- coding: utf-8 -*-
"""Shared PyInstaller inputs for the WATT directory and onefile builds.

WATT.spec imports this module so the committed spec and build_tool.py cannot
drift. Runtime file reads (tool.py capability detection, WebView static files,
i18n) look under sys._MEIPASS, so those trees must be
collected as datas — not only as Python modules in the PYZ archive.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent
RUNTIME_PACKAGES = ("core", "webui", "tools", "i18n", "utils", "agent")

ICON_CANDIDATES = (
    "WATTv3.ico",
    "webui/static/WATTv3.ico",
    "webui/static/watt.ico",
    "watt.ico",
)

# Product runtime dependencies. Build-only packages are kept separate so the
# runtime inventory and downstream package metadata cannot confuse the two.
PRODUCT_PIP_DEPS: Tuple[Tuple[str, str], ...] = (
    ("pywebview", "pywebview"),
    ("pythonnet", "pythonnet"),
    ("waapi-client", "waapi-client"),
    ("soundfile", "soundfile"),
    ("numpy", "numpy"),
    ("send2trash", "Send2Trash"),
    ("psutil", "psutil"),
    ("comtypes", "comtypes"),
)

BUILD_PIP_DEPS: Tuple[Tuple[str, str], ...] = (
    ("pyinstaller", "PyInstaller"),
)

LICENSE_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md")
DATA_TREES = ("tools", "webui", "i18n")
COMPACT_GUIDE = "docs/WATT_SKILL_COMPACT.md"
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".git"}
SKIP_FILE_EXTS = {".pyc", ".pyo", ".log", ".pyz", ".xlsx"}
SKIP_LOCAL_FILES = {
    "user_prefs.json", "smartsheet_record_ids.json", "property_snapshots.json.lock",
    "property_snapshots.json", "display_state.json",
    "schedules.json", "notification.json", "readme.md", "readme.txt",
}

_QT_DROP = (
    "pyside6",
    "qt6",
    "shiboken",
    "opengl32sw",
    "libegl",
    "libglesv2",
    "d3dcompiler",
)
_OTHER_DROP = (
    "pillow.libs",
    "/site-packages/pil/",
    "/pil/",
    "cython",
    "/lxml",
    "pygments",
    "jinja2",
)

EXE_BEGIN = "# --- begin exe ---"
EXE_END = "# --- end exe ---"

INSTALLER_EXE_BLOCK = f"""{EXE_BEGIN}
exe = EXE(
    pyz, a.scripts, [],
    name='WATT',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)

coll = COLLECT(
    exe, a.binaries, a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='WATT',
)
{EXE_END}
"""

EXCLUDES = [
    "PySide6",
    "shiboken6",
    "PyQt5",
    "PyQt6",
    "matplotlib",
    "scipy",
    "pandas",
    "numba",
    "ipython",
    "jupyter",
    "Cocoa",
    "AppKit",
    "Foundation",
    "CoreFoundation",
    "CoreGraphics",
    "gio",
    "glib",
    "gobject",
    "gtk",
    "PyGObject",
    "cairo",
    "pango",
    "PyObjCTools",
    "objc",
    "PyObjC",
    "ctypes.macholib",
    "qt_material",
    "qfluentwidgets",
    "qframelesswindow",
    "PIL",
    "Pillow",
    "Cython",
    "pytest",
    "_pytest",
    "pygments",
    "lxml",
    "bs4",
    "beautifulsoup4",
    "jinja2",
    "click",
    "markupsafe",
    "PyInstaller",
    "setuptools",
    "pkg_resources",
    "librosa",
    "sklearn",
    "cv2",
    "webview.platforms.cocoa",
    "webview.platforms.gtk",
    "webview.platforms.qt",
    "webview.platforms.android",
]


def package_source(staging: str) -> Path:
    """Give a renamed checkout the import name watt without relying on a sibling repo."""
    if PROJECT_ROOT.name == "watt":
        return PROJECT_ROOT
    package = Path(staging) / "watt"
    package.mkdir()
    for src in PROJECT_ROOT.glob("*.py"):
        shutil.copyfile(src, package / src.name)
    for name in RUNTIME_PACKAGES:
        for src in (PROJECT_ROOT / name).rglob("*.py"):
            target = package / src.relative_to(PROJECT_ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
    return package


def ensure_import_path(root: Optional[Path] = None) -> Path:
    """Make `import watt` work when this repo folder is the watt package."""
    root = Path(root or PROJECT_ROOT).resolve()
    # PyInstaller stages the package as <temp>/watt. Its parent must win
    # over both the checkout shim and any other watt on the import path.
    here = str(root.parent if root.name == "watt" else root)
    if not sys.path or sys.path[0] != here:
        sys.path.insert(0, here)
    return root


def resolve_app_icon(root: Optional[Path] = None) -> Path:
    """Return the first existing application icon."""
    root = Path(root or PROJECT_ROOT)
    for rel in ICON_CANDIDATES:
        path = root / rel
        if path.is_file():
            return path
    raise FileNotFoundError(
        "No application icon found. Expected one of: " + ", ".join(ICON_CANDIDATES)
    )


def discover_tool_modules(root: Optional[Path] = None) -> List[str]:
    """Return tool package names (directories under tools/ with __init__.py)."""
    tools_dir = Path(root or PROJECT_ROOT) / "tools"
    names: List[str] = []
    if not tools_dir.is_dir():
        return names
    for item in sorted(tools_dir.iterdir()):
        if not item.is_dir() or item.name.startswith("_"):
            continue
        if (item / "__init__.py").is_file():
            names.append(item.name)
    return names


def _iter_tree_files(root: Path, rel_tree: str) -> Iterable[Tuple[Path, str]]:
    base = root / rel_tree
    if not base.exists():
        return
    if base.is_file():
        dest = str(Path(rel_tree).parent).replace("\\", "/")
        yield base, dest if dest != "." else "."
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name not in SKIP_DIR_NAMES]
        dest = os.path.relpath(dirpath, root).replace("\\", "/")
        if dest == ".":
            dest = "."
        for name in filenames:
            if name.lower() in SKIP_LOCAL_FILES or os.path.splitext(name)[1].lower() in SKIP_FILE_EXTS:
                continue
            yield Path(dirpath) / name, dest


def collect_project_datas(root: Optional[Path] = None) -> List[Tuple[str, str]]:
    """Filesystem resources copied into sys._MEIPASS for the frozen app."""
    root = Path(root or PROJECT_ROOT)
    datas: List[Tuple[str, str]] = []
    seen = set()

    def add(src: Path, dest: str) -> None:
        if not src.is_file():
            return
        dest = dest.replace("\\", "/") or "."
        key = (os.path.normcase(str(src.resolve())), dest.lower())
        if key in seen:
            return
        seen.add(key)
        datas.append((str(src), dest))

    try:
        icon = resolve_app_icon(root)
        add(icon, ".")
    except FileNotFoundError:
        pass

    for name in LICENSE_FILES:
        add(root / name, ".")
    add(root / COMPACT_GUIDE, "docs")
    optional = (
        root / "Design" / "WATT_Translucent.png",
        root / "webui" / "static" / "watt.png",
    )
    for path in optional:
        if path.is_file():
            dest = str(path.parent.relative_to(root)).replace("\\", "/")
            add(path, dest)

    for tree in DATA_TREES:
        for src, dest in _iter_tree_files(root, tree):
            add(src, dest)

    return datas


def collect_datas(root: Optional[Path] = None) -> List[Tuple[str, str]]:
    """Project datas plus third-party data files needed at runtime."""
    datas = collect_project_datas(root)
    from PyInstaller.utils.hooks import collect_data_files

    # The Windows WebView host needs the .NET loader. A failed hook must
    # abort packaging before an incomplete distribution is marked successful.
    for package in ("webview", "clr_loader", "pythonnet"):
        datas += collect_data_files(package)
    return datas


def collect_binaries() -> list:
    from PyInstaller.utils.hooks import collect_dynamic_libs

    binaries = []
    for package in ("clr_loader", "pythonnet"):
        binaries += collect_dynamic_libs(package)
    return binaries


def collect_hiddenimports(root: Optional[Path] = None) -> List[str]:
    """Modules that PyInstaller cannot see from static imports alone."""
    ensure_import_path(root)
    from PyInstaller.utils.hooks import collect_submodules

    hidden: List[str] = [
        "watt",
        "watt.config",
        "watt.version",
        "watt.agent",
        "webview",
        "webview.platforms",
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        "bottle",
        "proxy_tools",
        "typing_extensions",
        "waapi",
        "pythonnet",
        "clr_loader",
        "clr",
        "soundfile",
        "_soundfile",
        "numpy",
        "numpy._core",
        "send2trash",
        "comtypes",
        "psutil",
        "numpy._pytesttester",
        "argparse",
        "configparser",
        "http.server",
        "logging",
        "pkgutil",
        "shlex",
        "socketserver",
        "sqlite3",
        "urllib",
        "webbrowser",
        "xml.etree.ElementTree",
        "zipfile",
    ]
    hidden += collect_submodules("tkinter")
    for name in RUNTIME_PACKAGES:
        hidden += collect_submodules(f"watt.{name}")

    for name in discover_tool_modules(root):
        hidden.append(f"watt.tools.{name}")
        hidden.append(f"watt.tools.{name}.tool")
        hidden += collect_submodules(f"watt.tools.{name}")

    # Keep Windows WebView2 only; other pywebview backends stay excluded.
    filtered: List[str] = []
    seen = set()
    drop_tokens = (
        "webview.platforms.cocoa",
        "webview.platforms.gtk",
        "webview.platforms.qt",
        "webview.platforms.android",
    )
    for item in hidden:
        if item in seen or any(item == token or item.startswith(token + ".") for token in drop_tokens):
            continue
        seen.add(item)
        filtered.append(item)
    return filtered


def collect_excludes() -> List[str]:
    return list(EXCLUDES)


def _toc_blob(entry) -> str:
    return "/".join(str(x).replace("\\", "/") for x in entry[:2]).lower()


def keep_toc(entry) -> bool:
    """Drop Qt / test leftovers that a transitive import might still pull in."""
    blob = _toc_blob(entry)
    if any(token in blob for token in _QT_DROP):
        return False
    # numpy._pytesttester is imported by numpy._core at startup.
    if "pytest" in blob and "numpy" not in blob:
        return False
    if any(token in blob for token in _OTHER_DROP):
        return False
    return True


def validate_bundle(root: Optional[Path] = None) -> List[str]:
    """Return human-readable problems that would break a 0.5 build."""
    root = Path(root or PROJECT_ROOT)
    errors: List[str] = []

    if not (root / "app_main.py").is_file():
        errors.append("app_main.py is missing")
    try:
        resolve_app_icon(root)
    except FileNotFoundError as exc:
        errors.append(str(exc))

    required = (
        *LICENSE_FILES,
        COMPACT_GUIDE,
        "webui/static/index.html",
        "webui/static/watt.css",
        "webui/static/shell.js",
        "webui/static/watt.png",
        "webui/i18n/zh.json",
        "webui/i18n/en.json",
        "i18n/zh/common.json",
        "i18n/en/common.json",
        "tools/display_config.json",
    )
    for rel in required:
        if not (root / rel).is_file():
            errors.append(f"required resource missing: {rel}")

    tools = discover_tool_modules(root)
    if not tools:
        errors.append("no tool packages discovered under tools/")
    missing_py = [name for name in tools if not (root / "tools" / name / "tool.py").is_file()]
    if missing_py:
        errors.append("tool.py missing for: " + ", ".join(missing_py))
    missing_ui = [
        name
        for name in tools
        if not (root / "tools" / name / "ui" / "index.html").is_file()
    ]
    if missing_ui:
        errors.append("tools/*/ui/index.html missing for: " + ", ".join(missing_ui))

    bundled_src = {
        os.path.relpath(src, root).replace("\\", "/")
        for src, _dest in collect_project_datas(root)
    }
    for name in tools:
        rel = f"tools/{name}/tool.py"
        if rel not in bundled_src:
            errors.append(f"datas would omit {rel}")

    return errors


def render_installer_spec(portable_spec: str) -> str:
    """Turn the committed onefile spec into an onedir spec for Inno Setup."""
    begin = portable_spec.find(EXE_BEGIN)
    end = portable_spec.find(EXE_END)
    if begin < 0 or end < 0:
        raise ValueError("WATT.spec is missing '# --- begin exe ---' / '# --- end exe ---' markers")
    end += len(EXE_END)
    return portable_spec[:begin] + INSTALLER_EXE_BLOCK + portable_spec[end:]
