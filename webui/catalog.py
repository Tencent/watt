"""Read tool metadata without constructing Qt widgets."""
from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

from watt.core.app_paths import get_app_dir, get_user_plugin_dir
from watt.core.capabilities import detect_tool_capabilities
from watt.tools.display_state import get_display_state

_WATT_ROOT = get_app_dir()
_VALID_TOOL_ID_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_:-]*$")

HIDE_EXECUTE = {
    "property_copy",
    "smart_reference_copy",
    "platform_unrandomize",
    "file_drop_detect",
    "sound_position_preview",
    "p4_asset_diff",
}

AUTO_FIX_EXCLUDED = {
    "event_audio_query",
    "property_copy",
    "smart_reference_copy",
    "platform_unrandomize",
    "file_drop_detect",
    "sound_position_preview",
    "p4_asset_diff",
    "add_note",
    "export_list",
    "find_bank",
    "check_bus",
    "check_loudness",
    "check_concurrency",
    "smart_review_suite",
}

# Tools that own their panel and hide the shared output log (has_custom_output).
HIDE_LOG = {
    "sound_position_preview",
}

# Tools that can finish without a live WAAPI session. Execute still tries to
# connect so WAAPI lookups work; a failed handshake does not abort the run.
OPTIONAL_WWISE = {
    "file_drop_detect",
    "p4_asset_diff",
    "bank_consistency_scan",
}

# Pure local-file modes: do not handshake WAAPI (no 30s wait when Wwise is down).
OFFLINE_EXECUTE_MODES = {
    "p4_asset_diff": frozenset({"export", "unpack"}),
    "bank_consistency_scan": frozenset({"directory", "p4"}),
}


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _norm_lang(lang: str) -> str:
    return "en" if str(lang or "zh").lower().startswith("en") else "zh"


def _resolve_tool_dir(tool_id: str) -> tuple[Optional[Path], bool]:
    """Resolve *tool_id* to ``(directory, is_user_plugin)``, blocking path traversal."""
    tid = str(tool_id or "").strip()
    if not tid or not _VALID_TOOL_ID_RE.fullmatch(tid):
        return None, False
    source, plugin_path = _tool_source_and_path(tid)
    if source == "user_plugin" and plugin_path:
        try:
            candidate = Path(plugin_path).resolve()
            plugin_root = get_user_plugin_dir().resolve()
            if candidate.is_dir() and candidate.is_relative_to(plugin_root):
                return candidate, True
        except OSError:
            return None, False
    builtin_root = (_WATT_ROOT / "tools").resolve()
    try:
        candidate = (builtin_root / tid).resolve()
        if candidate.is_relative_to(builtin_root):
            return candidate, False
    except OSError:
        return None, False
    return None, False


def load_tool_i18n(tool_id: str, lang: str = "zh") -> dict[str, str]:
    lang = _norm_lang(lang)
    tool_dir, _ = _resolve_tool_dir(tool_id)
    if tool_dir is None:
        return {}
    zh = _read_json(tool_dir / "i18n" / "zh.json")
    if lang == "zh":
        return {str(k): str(v) for k, v in zh.items()}
    en = _read_json(tool_dir / "i18n" / "en.json")
    merged = dict(zh)
    for key, value in en.items():
        if str(value).strip():
            merged[key] = value
    return {str(k): str(v) for k, v in merged.items()}


def _tool_name(tool_id: str, key: str, lang: str = "zh") -> str:
    return load_tool_i18n(tool_id, lang).get(key) or tool_id


def _find_icon(tool_id: str) -> str:
    tool_dir, is_user_plugin = _resolve_tool_dir(tool_id)
    if tool_dir is None:
        return ""
    icons = tool_dir / "resources" / "icons"
    if not icons.is_dir():
        return ""
    for pattern in ("*.svg", "*.png"):
        matches = sorted(icons.glob(pattern))
        if matches:
            if is_user_plugin:
                return f"/user-plugins/{tool_dir.name}/resources/icons/{matches[0].name}"
            return f"/tools/{tool_id}/resources/icons/{matches[0].name}"
    return ""


def _live_tool(tool_id: str):
    try:
        from watt.tools.registry import get_registry
        return get_registry().get(tool_id)
    except Exception:
        return None


def _hide_log(tool_id: str) -> bool:
    tool = _live_tool(tool_id)
    if tool is not None and hasattr(tool, "has_custom_output"):
        return bool(tool.has_custom_output())
    return tool_id in HIDE_LOG


def _auto_fix_text(tool_id: str, pack: dict[str, str], lang: str) -> str:
    tool = _live_tool(tool_id)
    key = "auto_fix"
    if tool is not None:
        key = getattr(type(tool), "_auto_fix_text_key", "auto_fix") or "auto_fix"
    if pack.get(key):
        return pack[key]
    from watt.i18n import get_text
    text = get_text(key, lang)
    return text if text != key else pack.get("auto_fix") or ""


def _execute_text(tool_id: str, lang: str) -> str:
    tool = _live_tool(tool_id)
    if tool is not None and hasattr(tool, "get_execute_button_text"):
        try:
            text = tool.get_execute_button_text()
            if text:
                return text
        except Exception:
            logging.getLogger(__name__).debug("Plugin has no usable execute label", exc_info=True)
    from watt.i18n import get_text
    text = get_text("execute", lang)
    return text if text != "execute" else ""


def _show_auto_fix(tool_id: str) -> bool:
    tool = _live_tool(tool_id)
    if tool is not None and hasattr(tool, "show_auto_fix"):
        return bool(tool.show_auto_fix())
    return tool_id not in AUTO_FIX_EXCLUDED


def _requires_wwise(tool_id: str) -> bool:
    tool = _live_tool(tool_id)
    if tool is not None and hasattr(tool, "requires_wwise"):
        return bool(tool.requires_wwise())
    return tool_id not in OPTIONAL_WWISE


def _prefers_wwise(tool_id: str) -> bool:
    tool = _live_tool(tool_id)
    if tool is not None and hasattr(tool, "prefers_wwise"):
        return bool(tool.prefers_wwise())
    return tool_id in OPTIONAL_WWISE


def _offline_execute_modes(tool_id: str) -> list[str]:
    return sorted(OFFLINE_EXECUTE_MODES.get(tool_id) or ())


def execute_connect_policy(
    tool_id: str,
    mode: str = "",
    *,
    requires_wwise: Optional[bool] = None,
    prefers_wwise: Optional[bool] = None,
) -> str:
    """How Execute should treat WAAPI: ``require``, ``try``, or ``skip``."""
    mode = str(mode or "").strip().lower()
    if mode in OFFLINE_EXECUTE_MODES.get(tool_id, ()):
        return "skip"
    if requires_wwise is None:
        requires_wwise = _requires_wwise(tool_id)
    if prefers_wwise is None:
        prefers_wwise = _prefers_wwise(tool_id)
    if requires_wwise:
        return "require"
    if prefers_wwise:
        return "try"
    return "skip"


def _tool_source_and_path(tool_id: str) -> tuple[str, str]:
    try:
        from watt.tools.registry import get_registry

        meta = get_registry().get_metadata(tool_id)
    except Exception:
        return "", ""
    if meta is None:
        return "", ""
    return str(getattr(meta, "source", "") or ""), str(getattr(meta, "plugin_path", "") or "")


def _tool_entry(tool_id: str, lang: str, enabled: bool, order: int) -> dict[str, Any]:
    pack = load_tool_i18n(tool_id, lang)
    source, plugin_path = _tool_source_and_path(tool_id)
    tool_dir, _ = _resolve_tool_dir(tool_id)
    try:
        used = detect_tool_capabilities(tool_id, source=source, plugin_path=plugin_path)
    except Exception:
        used = ["runtime.chrome"]
    # Comma-separated: pywebview on Edge often turns nested lists into empty objects.
    uses_csv = ",".join(str(item) for item in used if item)
    return {
        "tool_id": tool_id,
        "id": tool_id,
        "name": pack.get(f"tool.{tool_id}.name") or tool_id,
        "description": pack.get(f"tool.{tool_id}.desc") or "",
        "help": pack.get(f"tool.{tool_id}.help") or pack.get(f"tool.{tool_id}.desc") or "",
        "icon": _find_icon(tool_id),
        "has_web_ui": bool(tool_dir is not None and (tool_dir / "ui" / "index.html").is_file()),
        "source": source or "builtin",
        "hide_execute": tool_id in HIDE_EXECUTE,
        "hide_log": _hide_log(tool_id),
        "show_auto_fix": _show_auto_fix(tool_id),
        "requires_wwise": _requires_wwise(tool_id),
        "prefers_wwise": _prefers_wwise(tool_id),
        "offline_execute_modes": _offline_execute_modes(tool_id),
        "enabled": enabled,
        "order": order,
        "uses": uses_csv,
        "uses_csv": uses_csv,
    }


def list_categories(lang: str = "zh", include_disabled: bool = False) -> list[dict[str, Any]]:
    lang = _norm_lang(lang)
    config = _read_json(_WATT_ROOT / "tools" / "display_config.json")
    labels = _read_json(_WATT_ROOT / "i18n" / lang / "categories.json")
    if not labels:
        labels = _read_json(_WATT_ROOT / "i18n" / "zh" / "categories.json")
    categories_cfg = dict(config.get("categories") or {})
    orders = config.get("tool_orders") or {}
    mapping = dict(config.get("tool_categories") or {})
    hidden = set(config.get("hidden_tools") or [])
    state = get_display_state()

    grouped: dict[str, list[dict[str, Any]]] = {cid: [] for cid in categories_cfg}
    seen_tools: set[str] = set()
    for tool_id, category_id in mapping.items():
        if tool_id in hidden:
            continue
        seen_tools.add(tool_id)
        enabled = state.is_tool_enabled(tool_id)
        if not include_disabled and not enabled:
            continue
        grouped.setdefault(category_id, []).append(
            _tool_entry(tool_id, lang, enabled, int(orders.get(tool_id, 999)))
        )

    # Merge registered third-party user plugins into the WebUI catalog.
    try:
        from watt.tools.registry import get_registry

        registry_meta = get_registry().get_all_metadata()
    except Exception:
        registry_meta = {}
    for tool_id, meta in sorted(registry_meta.items()):
        if tool_id in seen_tools or tool_id in hidden:
            continue
        if getattr(meta, "source", "") != "user_plugin":
            continue
        enabled = state.is_tool_enabled(tool_id)
        if not include_disabled and not enabled:
            continue
        cat_id = getattr(meta, "category", "") or "user_plugins"
        if cat_id not in categories_cfg:
            categories_cfg[cat_id] = {
                "display_name": "category_user_plugins",
                "order": 900,
            }
            labels.setdefault(
                "category_user_plugins",
                "Third-Party Plugins" if lang == "en" else "第三方插件",
            )
        grouped.setdefault(cat_id, []).append(
            _tool_entry(tool_id, lang, enabled, int(orders.get(tool_id, 999)))
        )

    result = []
    for category_id, meta in sorted(
        categories_cfg.items(), key=lambda item: int(item[1].get("order", 100))
    ):
        tools = sorted(grouped.get(category_id) or [], key=lambda t: t["order"])
        if not tools:
            continue
        result.append(
            {
                "id": category_id,
                "name": labels.get(meta.get("display_name"), category_id),
                "tools": tools,
            }
        )
    return result


def list_all_tools(lang: str = "zh") -> list[dict[str, Any]]:
    cats = list_categories(lang, include_disabled=True)
    tools: list[dict[str, Any]] = []
    for cat in cats:
        for tool in cat.get("tools") or []:
            item = dict(tool)
            item["category"] = cat["id"]
            item["category_name"] = cat["name"]
            tools.append(item)
    return tools


def load_shell_i18n(lang: str = "zh") -> dict[str, str]:
    lang = _norm_lang(lang)
    merged: dict[str, str] = {}
    i18n_dir = _WATT_ROOT / "i18n" / lang
    if i18n_dir.is_dir():
        for path in sorted(i18n_dir.glob("*.json")):
            merged.update({str(k): str(v) for k, v in _read_json(path).items()})
    extra = _read_json(_WATT_ROOT / "webui" / "i18n" / f"{lang}.json")
    merged.update({str(k): str(v) for k, v in extra.items()})
    return merged


def load_tool_html(tool_id: str) -> str:
    tool_dir, _ = _resolve_tool_dir(tool_id)
    if tool_dir is not None:
        path = tool_dir / "ui" / "index.html"
        if path.is_file():
            return path.read_text(encoding="utf-8")
    desc = html.escape(_tool_name(tool_id, f"tool.{tool_id}.desc"))
    return (
        f'<div class="fallback-panel">'
        f'<p style="color:var(--text-2);font-size:12.5px;line-height:1.7">{desc}</p>'
        f'<div class="field"><label data-i18n="scope">作用范围</label>'
        f'<select data-param="scope"><option value="selected" data-i18n="scope_selected">当前选中的对象</option>'
        f'<option value="descendants" data-i18n="scope_children">选中的对象及其子对象</option></select></div>'
        f"</div>"
    )


def tool_ui_payload(tool_id: str, lang: str = "zh") -> dict[str, Any]:
    pack = load_tool_i18n(tool_id, lang)
    tool = _live_tool(tool_id)
    return {
        "tool_id": tool_id,
        "supports_wwu": "wwu" in getattr(type(tool), "_cli_supported_backends", ()),
        "wwu_can_fix": bool(getattr(type(tool), "_cli_wwu_can_fix", False)),
        "html": load_tool_html(tool_id),
        "i18n": pack,
        "help": pack.get(f"tool.{tool_id}.help") or pack.get(f"tool.{tool_id}.desc") or "",
        "hide_execute": tool_id in HIDE_EXECUTE,
        "hide_log": _hide_log(tool_id),
        "show_auto_fix": _show_auto_fix(tool_id),
        "requires_wwise": _requires_wwise(tool_id),
        "prefers_wwise": _prefers_wwise(tool_id),
        "offline_execute_modes": _offline_execute_modes(tool_id),
        "auto_fix_text": _auto_fix_text(tool_id, pack, lang),
        "execute_text": _execute_text(tool_id, lang),
    }
