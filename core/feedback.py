# -*- coding: utf-8 -*-
"""
Feedback (like) reporting.

Stores likes locally by default. If a distributor configures an HTTPS
endpoint, clicking the like button posts one anonymous record containing
ONLY: event type, like target, app version, timestamp. No username, hostname,
IP, or Wwise data is collected client-side; a remote server still sees normal
connection metadata such as the source IP.

Privacy / compliance rules baked into this module:
    - Report only: event, target, version, timestamp.
    - Nothing is sent unless the user clicks the button (no silent telemetry).
    - The endpoint is read-mostly; abuse impact is limited to inflated counts.

Endpoint resolution (first non-empty wins):
    1. settings store key "feedback_endpoint"  (per-user override, for testing)
    2. DEFAULT_LIKE_ENDPOINT below              (baked in at release time)
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_log = logging.getLogger(__name__)

# --- Configuration -----------------------------------------------------------

#: No default remote endpoint in the public build. Likes remain local unless
#: a distributor deliberately configures its own HTTPS endpoint.
DEFAULT_LIKE_ENDPOINT = ""

#: In-process throttle: same target is reported at most once per window.
THROTTLE_SECONDS = 60

#: Delivery timeout (seconds). Like posting is a best-effort, low-latency call.
LIKE_TIMEOUT_SECONDS = 4

#: Hard cap of remembered like targets (per-user, local settings).
MAX_LIKES_REMEMBERED = 200

#: Valid like targets: "app" or a tool id.
_RE_TARGET = re.compile(r"^[a-z0-9_]{1,64}$")

# --- Helpers -----------------------------------------------------------------


def is_valid_target(target: str) -> bool:
    """True if *target* looks like a safe like target id (strict, no folding)."""
    return bool(_RE_TARGET.match(str(target or "").strip()))


def _settings() -> dict[str, Any]:
    """Load webui settings without importing the whole webui package."""
    try:
        from watt.webui.settings_store import load_settings

        return load_settings()
    except Exception:
        return {}


def resolve_endpoint() -> str:
    """Resolve the like endpoint URL (user override wins over baked-in)."""
    raw = _settings()
    for key in ("feedback_endpoint", "feedback_webhook"):  # webhook = legacy key
        url = str(raw.get(key) or "").strip()
        if url.startswith("https://"):
            return url
    return DEFAULT_LIKE_ENDPOINT if DEFAULT_LIKE_ENDPOINT.startswith("https://") else ""


def get_liked_targets() -> list[str]:
    """Return locally remembered like targets (normalized)."""
    raw = _settings().get("likes")
    if not isinstance(raw, list):
        return []
    seen: list[str] = []
    for item in raw:
        value = str(item or "").strip().lower()
        if is_valid_target(value) and value not in seen:
            seen.append(value)
    return seen


def mark_liked(target: str) -> bool:
    """Persist *target* into the local likes list. Returns False if invalid."""
    target = str(target or "").strip().lower()
    if not is_valid_target(target):
        return False
    liked = get_liked_targets()
    if target in liked:
        return True
    liked.append(target)
    try:
        from watt.webui.settings_store import save_settings

        save_settings({"likes": liked[-MAX_LIKES_REMEMBERED:]})
        return True
    except Exception:
        _log.exception("Failed to persist like state for %s", target)
        return False


def build_like_payload(target: str, version: str) -> dict[str, Any]:
    """Build the anonymous like payload (no personal data, ever)."""
    return {
        "event": "like",
        "target": target,
        "version": version or "unknown",
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def deliver_like(
    endpoint: str, payload: dict[str, Any], timeout: int = LIKE_TIMEOUT_SECONDS
) -> dict[str, Any]:
    """POST one like record synchronously.

    Returns {"ok": bool, "count": int|None} — count comes from the server
    response when provided (total likes so far, used for the UI toast).
    """
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(endpoint, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                _log.error("Like endpoint HTTP %s", resp.status)
                return {"ok": False, "count": None}
            body = json.loads(resp.read().decode("utf-8") or "{}")
            if body.get("ok"):
                return {"ok": True, "count": body.get("count")}
            _log.warning("Like endpoint rejected: %s", body)
            return {"ok": False, "count": None}
    except HTTPError as exc:
        _log.error("Like endpoint HTTP error %s: %s", exc.code, exc.reason)
        return {"ok": False, "count": None}
    except (URLError, OSError, ValueError) as exc:
        _log.error("Like endpoint network error: %s", exc)
        return {"ok": False, "count": None}


# --- Throttle ----------------------------------------------------------------

_last_sent: dict[str, float] = {}
_throttle_lock = threading.Lock()


def _throttled(target: str) -> bool:
    """Record a send attempt; True if still inside the throttle window."""
    now = time.monotonic()
    with _throttle_lock:
        last = _last_sent.get(target, 0.0)
        if now - last < THROTTLE_SECONDS:
            return True
        _last_sent[target] = now
        return False


# --- Public API --------------------------------------------------------------


def send_like(target: str = "app", version: str = "", wait: bool = False) -> dict[str, Any]:
    """Report one like event.

    Args:
        target: Like target id, "app" or a tool id.
        version: App version included in the record.
        wait: When True, deliver synchronously (used by the API bridge and
            tests — the pywebview bridge call already runs off the UI thread
            and the timeout is short). Fire-and-forget otherwise.

    Returns:
        dict with keys: ok, already, configured [, count, delivered].
    """
    target = str(target or "").strip().lower()
    result: dict[str, Any] = {"ok": False, "already": False, "configured": False}
    if not is_valid_target(target):
        result["error"] = "invalid target"
        return result
    if target in get_liked_targets():
        result["already"] = True
        result["ok"] = True
        return result

    endpoint = resolve_endpoint()
    result["configured"] = bool(endpoint)
    if not mark_liked(target):
        result["error"] = "persist failed"
        return result
    result["ok"] = True

    if not endpoint:
        # Not configured yet: keep the local state, skip remote delivery.
        _log.info("Like recorded locally for %s (endpoint not configured)", target)
        return result

    payload = build_like_payload(target, version)

    def _worker() -> None:
        if _throttled(target):
            _log.info("Like delivery for %s throttled", target)
            return
        try:
            deliver_like(endpoint, payload)
        except Exception:
            _log.exception("Like delivery failed for %s", target)

    if wait:
        if not _throttled(target):
            delivery = deliver_like(endpoint, payload)
            result["delivered"] = delivery["ok"]
            if delivery["count"] is not None:
                result["count"] = delivery["count"]
    else:
        threading.Thread(target=_worker, name="WATTLike", daemon=True).start()
    return result
