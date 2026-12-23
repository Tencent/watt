# -*- coding: utf-8 -*-
"""Platform capability registry and static tool-use detector.

Detection signatures live on each capability so the catalog and plugin-manager
UI share one list. The detector scans tool.py, its relative sibling imports
and ui/index.html. Dynamic getattr(self, "show_csv_export_dialog") is
intentionally not detected — call the public method directly.
"""
from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from watt.core.app_paths import get_app_dir

PathLike = Union[str, Path]

_CLASS_ATTR_RE = re.compile(r'\bclass\s*=\s*["\']([^"\']+)["\']', re.I)
_ID_ATTR_RE = re.compile(r'\bid\s*=\s*["\']([^"\']+)["\']', re.I)
_ACTION_ATTR_RE = re.compile(
    r'\bdata-tool-action\s*=\s*["\']([^"\']+)["\']', re.I
)
_PAGE_ADAPTER_EQ_RE = re.compile(
    r"""tool_id\s*==\s*['"]([^'"]+)['"]"""
)


@dataclass(frozen=True)
class Capability:
    """One platform capability and how to detect that a tool uses it."""

    id: str
    layer: str
    status: str
    python_entry: str
    js_entry: str
    python_calls: tuple[str, ...] = ()
    html_classes: tuple[str, ...] = ()
    html_ids: tuple[str, ...] = ()
    html_actions: tuple[str, ...] = ()
    always: bool = False
    detect_i18n: bool = False
    detect_cli: bool = False
    detect_plugin: bool = False
    detect_page_adapter: bool = False
    detect_any_html_action: bool = False
    show_tag: bool = True


# Detection signatures are the source of truth (not a second checklist).
# Plugin-manager copy is human-readable i18n; public API names live only here.
# persist.named_store keeps SnapshotStore as an alias of NamedStore.
CAPABILITIES: tuple[Capability, ...] = (
    # Public: BaseTool.safe_call_waapi, begin_undo_group, get_selected_objects.
    Capability(
        id="waapi.session",
        layer="waapi",
        status="available",
        python_entry="BaseTool.safe_call_waapi",
        js_entry="",
        python_calls=(
            "safe_call_waapi",
            "begin_undo_group",
            "get_selected_objects",
            "resolve_live_targets",
        ),
        show_tag=False,
    ),
    # Public: watt.core.bnk_unpack.preview_bank / summarize_bank / NativeBankSemanticBackend.
    Capability(
        id="bnk.semantic",
        layer="bnk",
        status="available",
        python_entry="preview_bank",
        js_entry="",
        python_calls=(
            "preview_bank",
            "summarize_bank",
            "NativeBankSemanticBackend",
            "WwiseBankBackend",
        ),
    ),
    # Public: watt.core.vcs_revision.resolve_scan_backend / RevisionClientAdapter.
    Capability(
        id="vcs.revision",
        layer="vcs",
        status="available",
        python_entry="resolve_scan_backend",
        js_entry="",
        python_calls=(
            "resolve_scan_backend",
            "RevisionClientAdapter",
            "P4RevisionBackend",
            "SvnRevisionBackend",
            "GitRevisionBackend",
            "detect_file_backends",
        ),
    ),
    # Public: watt.core.audio_utils (WAV channels / duration / RMS / mono).
    Capability(
        id="audio.wav",
        layer="audio",
        status="available",
        python_entry="get_wav_duration",
        js_entry="",
        python_calls=(
            "get_wav_duration",
            "get_wav_channels",
            "get_wav_rms",
            "convert_wav_to_mono",
        ),
    ),
    # Public: BaseTool.show_csv_export_dialog / show_xlsx_export_dialog /
    # show_table_export_dialog; writers in watt.core.table_export.
    # `_cli_can_export = True` covers GUI/CLI run() tools that export via
    # ToolResult instead of calling the dialog from execute().
    Capability(
        id="export.table",
        layer="export",
        status="available",
        python_entry="BaseTool.show_csv_export_dialog",
        js_entry="",
        python_calls=(
            "show_csv_export_dialog",
            "show_xlsx_export_dialog",
            "show_table_export_dialog",
            "write_xlsx",
            "_cli_can_export",
        ),
    ),
    # Public: BaseTool.show_confirm_dialog, show_fix_or_export_dialog,
    # show_yes_no, show_info_bar.
    Capability(
        id="dialog.decision",
        layer="dialog",
        status="available",
        python_entry="BaseTool.show_confirm_dialog",
        js_entry="",
        python_calls=(
            "show_confirm_dialog",
            "show_fix_or_export_dialog",
            "show_yes_no",
            "show_info_bar",
        ),
        show_tag=False,
    ),
    # Public: BaseTool.show_save_file_dialog; ShellApi.read_text_file,
    # pick_open_paths. #drop-batch marks batch path import.
    Capability(
        id="files.io",
        layer="files",
        status="available",
        python_entry="ShellApi.read_text_file",
        js_entry="",
        python_calls=(
            "show_save_file_dialog",
            "read_text_file",
            "pick_open_paths",
        ),
        html_ids=("drop-batch",),
    ),
    # Public JS: renderPreviewTable. HTML .preview-table, or #platform-plans
    # (platform_unrandomize injects the table from JS).
    Capability(
        id="ui.preview_table",
        layer="ui",
        status="available",
        python_entry="",
        js_entry="renderPreviewTable",
        html_classes=("preview-table",),
        html_ids=("platform-plans",),
    ),
    # Public: watt.core.named_store.NamedStore (SnapshotStore is a wrapper).
    Capability(
        id="persist.named_store",
        layer="persist",
        status="available",
        python_entry="NamedStore",
        js_entry="",
        python_calls=("NamedStore", "SnapshotStore"),
    ),
    # Public: BaseTool.execute / log / progress; shell wattOnLog.
    Capability(
        id="runtime.chrome",
        layer="runtime",
        status="available",
        python_entry="BaseTool.execute",
        js_entry="wattOnLog",
        always=True,
        show_tag=False,
    ),
    # Public: tools/<id>/i18n/zh.json (and en.json).
    Capability(
        id="i18n.packs",
        layer="i18n",
        status="available",
        python_entry="i18n/zh.json",
        js_entry="",
        detect_i18n=True,
        show_tag=False,
    ),
    # Public: page_adapter tool_id branch and data-tool-action → wattOnEvent.
    Capability(
        id="events.panel",
        layer="events",
        status="available",
        python_entry="page_adapter",
        js_entry="wattOnEvent",
        detect_page_adapter=True,
        detect_any_html_action=True,
        show_tag=False,
    ),
    # Public: class _cli_supported = True → get_cli_capabilities.
    Capability(
        id="cli.describe",
        layer="cli",
        status="available",
        python_entry="get_cli_capabilities",
        js_entry="",
        detect_cli=True,
    ),
    # Public: panel control data-tool-action="apply".
    Capability(
        id="ui.apply_gate",
        layer="ui",
        status="available",
        python_entry="",
        js_entry="",
        html_actions=("apply",),
        show_tag=False,
    ),
    # Public: ToolRegistry.import_user_plugin (ZIP install / enable).
    Capability(
        id="plugin.lifecycle",
        layer="plugin",
        status="available",
        python_entry="ToolRegistry.import_user_plugin",
        js_entry="",
        detect_plugin=True,
    ),
)

CAPABILITY_IDS: tuple[str, ...] = tuple(cap.id for cap in CAPABILITIES)

_detect_cache: dict[tuple[Any, ...], tuple[str, ...]] = {}
_page_adapter_cache: dict[str, Any] = {"mtime": None, "ids": frozenset()}


def _norm_lang(lang: str) -> str:
    return "en" if str(lang or "zh").lower().startswith("en") else "zh"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime if path.is_file() else 0.0
    except OSError:
        return 0.0


def _is_true_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _assign_targets(stmt: ast.AST) -> Iterable[ast.AST]:
    if isinstance(stmt, ast.Assign):
        return stmt.targets
    if isinstance(stmt, ast.AnnAssign):
        return (stmt.target,)
    return ()


def _assign_value(stmt: ast.AST) -> Optional[ast.AST]:
    if isinstance(stmt, ast.Assign):
        return stmt.value
    if isinstance(stmt, ast.AnnAssign):
        return stmt.value
    return None


def _module_features(source: str) -> tuple[set[str], set[str]]:
    names: set[str] = set()
    siblings: set[str] = set()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return names, siblings
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
        elif isinstance(node, ast.ClassDef):
            names.add(node.name)
            for stmt in node.body:
                value = _assign_value(stmt)
                if value is None or not _is_true_constant(value):
                    continue
                for target in _assign_targets(stmt):
                    if isinstance(target, ast.Name):
                        names.add(target.id)
        elif isinstance(node, ast.FunctionDef):
            names.add(node.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module:
                siblings.add(node.module)
            else:
                siblings.update(alias.name for alias in node.names)
    return names, siblings


def python_symbols(source: str) -> set[str]:
    """Return call/class names plus class-body True flags from Python source."""
    names, _ = _module_features(source)
    return names


def _tool_python_symbols(modules: dict[str, Path]) -> set[str]:
    names: set[str] = set()
    pending = {"tool"} & modules.keys()
    visited: set[str] = set()
    while pending:
        module = pending.pop()
        visited.add(module)
        symbols, imports = _module_features(_read_text(modules[module]))
        names.update(symbols)
        pending.update((imports & modules.keys()) - visited)
    return names


def html_features(source: str) -> tuple[set[str], set[str], set[str]]:
    """Return (classes, ids, data-tool-action values) from a panel HTML string."""
    classes: set[str] = set()
    ids: set[str] = set()
    actions: set[str] = set()
    for match in _CLASS_ATTR_RE.finditer(source):
        for token in match.group(1).split():
            if token:
                classes.add(token)
    for match in _ID_ATTR_RE.finditer(source):
        token = match.group(1).strip()
        if token:
            ids.add(token)
    for match in _ACTION_ATTR_RE.finditer(source):
        token = match.group(1).strip()
        if token:
            actions.add(token)
    return classes, ids, actions


def _page_adapter_path() -> Path:
    return get_app_dir() / "webui" / "page_adapter.py"


def page_adapter_tool_ids() -> frozenset[str]:
    """Tool ids that have an explicit page_adapter branch."""
    path = _page_adapter_path()
    mtime = _mtime(path)
    if _page_adapter_cache["mtime"] == mtime:
        return _page_adapter_cache["ids"]
    text = _read_text(path)
    ids = frozenset(_PAGE_ADAPTER_EQ_RE.findall(text))
    _page_adapter_cache["mtime"] = mtime
    _page_adapter_cache["ids"] = ids
    return ids


def _tool_root(tool_id: str, plugin_path: PathLike | None) -> Path:
    if plugin_path:
        return Path(plugin_path)
    return get_app_dir() / "tools" / str(tool_id)


def detect_tool_capabilities(
    tool_id: str,
    *,
    plugin_path: PathLike | None = None,
    source: str = "",
) -> list[str]:
    """Return sorted capability ids used by *tool_id*.

    Builtin tools are read from ``tools/<id>/``. User plugins pass
    ``plugin_path`` (ToolMetadata.plugin_path) and ``source="user_plugin"``.
    Results are cached in-process by path mtimes.
    """
    tool_id = str(tool_id or "")
    root = _tool_root(tool_id, plugin_path)
    modules = {path.stem: path for path in root.glob("*.py")}
    html_path = root / "ui" / "index.html"
    i18n_path = root / "i18n" / "zh.json"
    adapter_path = _page_adapter_path()
    cache_key = (
        tool_id,
        str(root),
        source or "",
        tuple(sorted((name, _mtime(path)) for name, path in modules.items())),
        _mtime(html_path),
        _mtime(i18n_path),
        _mtime(adapter_path),
    )
    cached = _detect_cache.get(cache_key)
    if cached is not None:
        return list(cached)

    py_names = _tool_python_symbols(modules)
    classes, html_ids, actions = html_features(_read_text(html_path))
    has_i18n = i18n_path.is_file()
    in_adapter = tool_id in page_adapter_tool_ids()
    is_plugin = source == "user_plugin"

    used: list[str] = []
    for cap in CAPABILITIES:
        if cap.always:
            used.append(cap.id)
            continue
        if cap.detect_plugin and is_plugin:
            used.append(cap.id)
            continue
        if cap.detect_i18n and has_i18n:
            used.append(cap.id)
            continue
        if cap.detect_cli and "_cli_supported" in py_names:
            used.append(cap.id)
            continue
        matched = False
        if cap.python_calls and py_names.intersection(cap.python_calls):
            matched = True
        elif cap.html_classes and classes.intersection(cap.html_classes):
            matched = True
        elif cap.html_ids and html_ids.intersection(cap.html_ids):
            matched = True
        elif cap.html_actions and actions.intersection(cap.html_actions):
            matched = True
        elif cap.detect_page_adapter and in_adapter:
            matched = True
        elif cap.detect_any_html_action and actions:
            matched = True
        if matched:
            used.append(cap.id)

    ordered = tuple(sorted(dict.fromkeys(used)))
    _detect_cache[cache_key] = ordered
    return list(ordered)


def list_platform_capabilities(lang: str = "zh") -> list[dict[str, Any]]:
    """Return the capability registry with i18n name/summary for the plugin page."""
    lang = _norm_lang(lang)
    pack = _read_json(get_app_dir() / "webui" / "i18n" / f"{lang}.json")
    result: list[dict[str, Any]] = []
    for cap in CAPABILITIES:
        result.append(
            {
                "id": cap.id,
                "layer": cap.layer,
                "status": cap.status,
                "name": str(pack.get(f"cap.{cap.id}.name") or cap.id),
                "summary": str(pack.get(f"cap.{cap.id}.summary") or ""),
                "python": cap.python_entry,
                "js": cap.js_entry,
                "show_tag": cap.show_tag,
            }
        )
    return result
