"""Persist WebUI session settings (language, theme, debug, WAAPI timing)."""
from __future__ import annotations

import json
import os
import secrets
import threading
from typing import Any

from watt.core.app_paths import get_user_config_file

_SETTINGS_LOCK = threading.RLock()

_FX_MODES = ("flow", "simple", "off")

_DEFAULT: dict[str, Any] = {
    "lang": "zh",
    "theme": "dark",
    "debug": False,
    "fx_mode": "simple",
    "no_fx": False,
    "waapi_delay": 0.0,
    "connect_timeout": 30,
    "likes": [],
    "feedback_endpoint": "",
}


def _path():
    return get_user_config_file("webui", "settings.json")


def _normalize_fx_mode(raw: dict[str, Any]) -> str:
    if "fx_mode" in raw:
        mode = str(raw.get("fx_mode") or "").strip().lower()
        if mode in _FX_MODES:
            return mode
        return "simple"
    return "off" if raw.get("no_fx") else "simple"


def _normalize(raw: dict[str, Any]) -> dict[str, Any]:
    incoming = dict(raw or {})
    data = dict(_DEFAULT)
    data.update(incoming)
    data["lang"] = "en" if str(data.get("lang", "zh")).lower().startswith("en") else "zh"
    data["theme"] = str(data.get("theme") or "dark")
    data["debug"] = bool(data.get("debug"))
    data["fx_mode"] = _normalize_fx_mode(incoming)
    data["no_fx"] = data["fx_mode"] == "off"
    try:
        data["waapi_delay"] = max(0.0, float(data.get("waapi_delay") or 0.0))
    except (TypeError, ValueError):
        data["waapi_delay"] = 0.0
    try:
        data["connect_timeout"] = max(5, min(120, int(data.get("connect_timeout") or 30)))
    except (TypeError, ValueError):
        data["connect_timeout"] = 30
    # Like feedback state: list of liked target ids ("app" or tool ids).
    likes = data.get("likes")
    if not isinstance(likes, list):
        likes = []
    data["likes"] = [str(x).strip().lower() for x in likes if isinstance(x, str)][:200]
    # Optional per-user override for the like-report endpoint (https only).
    # Legacy "feedback_webhook" values are migrated; display-name override removed.
    endpoint = str(data.get("feedback_endpoint") or data.get("feedback_webhook") or "").strip()
    data["feedback_endpoint"] = endpoint if endpoint.startswith("https://") else ""
    data.pop("feedback_webhook", None)
    data.pop("feedback_username", None)
    return data


def load_settings() -> dict[str, Any]:
    with _SETTINGS_LOCK:
        path = _path()
        raw: dict[str, Any] = {}
        try:
            if path.is_file():
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
        except Exception:
            raw = {}
        return _normalize(raw)


def save_settings(updates: dict[str, Any] | None = None) -> dict[str, Any]:
    with _SETTINGS_LOCK:
        data = _normalize({**load_settings(), **(updates or {})})
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return data
