# -*- coding: utf-8 -*-
"""Tests for the like-feedback pipeline (core/feedback.py + api bridge).

The like record is anonymous by design: event/target/version/ts only,
no username/hostname/IP client-side. The server side records the source
IP (and any gateway-injected identity headers) on its own.
"""
import json

import pytest

from watt.core import feedback
from watt.core.feedback import (
    build_like_payload,
    deliver_like,
    get_liked_targets,
    is_valid_target,
    mark_liked,
    resolve_endpoint,
    send_like,
)
from watt.webui.settings_store import _normalize


# ---------------------------------------------------------------- target rules


@pytest.mark.parametrize(
    "target,expected",
    [
        ("app", True),
        ("check_volume", True),
        ("p4-asset-diff", False),   # dash not allowed
        ("UPPER", False),           # only lowercase ids
        ("", False),
        ("x" * 65, False),
        ("a b", False),
        ("../../etc", False),
    ],
)
def test_is_valid_target(target, expected):
    assert is_valid_target(target) is expected


# ------------------------------------------------------------------ persistence


def test_normalize_likes_and_endpoint():
    data = _normalize({"likes": ["app", "APP", 5, None, "tool_x"], "feedback_endpoint": "http://insecure"})
    assert data["likes"] == ["app", "app", "tool_x"]
    assert data["feedback_endpoint"] == ""  # non-https rejected
    assert "feedback_webhook" not in data and "feedback_username" not in data

    data = _normalize({"feedback_endpoint": "https://feedback.example/watt/api/like"})
    assert data["feedback_endpoint"].startswith("https://")

    # legacy webhook key migrates to endpoint
    data = _normalize({"feedback_webhook": "https://old.example/hook"})
    assert data["feedback_endpoint"] == "https://old.example/hook"

    data = _normalize({})
    assert data["likes"] == []
    assert data["feedback_endpoint"] == ""


def test_mark_and_get_likes_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr("watt.webui.settings_store.get_user_config_file",
                        lambda *a, **k: tmp_path / "settings.json")
    assert mark_liked("app") is True
    assert get_liked_targets() == ["app"]
    # idempotent
    assert mark_liked("app") is True
    assert get_liked_targets() == ["app"]
    # invalid target rejected
    assert mark_liked("bad target!") is False
    assert get_liked_targets() == ["app"]


def test_public_build_has_no_default_remote_feedback_endpoint():
    assert feedback.DEFAULT_LIKE_ENDPOINT == ""


def test_resolve_endpoint_user_override_wins(monkeypatch, tmp_path):
    monkeypatch.setattr("watt.webui.settings_store.get_user_config_file",
                        lambda *a, **k: tmp_path / "settings.json")
    monkeypatch.setattr(feedback, "DEFAULT_LIKE_ENDPOINT", "https://default/hook")
    assert resolve_endpoint() == "https://default/hook"

    from watt.webui.settings_store import save_settings
    save_settings({"feedback_endpoint": "https://override/hook"})
    assert resolve_endpoint() == "https://override/hook"


# ------------------------------------------------------------------- payload


def test_build_like_payload_is_anonymous():
    payload = build_like_payload("app", "v4.0.1")
    assert payload["event"] == "like"
    assert payload["target"] == "app"
    assert payload["version"] == "v4.0.1"
    assert payload["ts"]
    # privacy invariants: no personal identifiers anywhere
    blob = json.dumps(payload).lower()
    for banned in ("user", "username", "hostname", "ip", "account"):
        assert banned not in blob, f"payload leaks field mentioning {banned}"


class _FakeResponse:
    def __init__(self, body, status=200):
        self._body = body.encode("utf-8")
        self.status = status

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_deliver_like_success_returns_count(monkeypatch):
    calls = []

    def fake_urlopen(req, timeout=0):
        calls.append(req)
        return _FakeResponse('{"ok": true, "count": 42}')

    monkeypatch.setattr(feedback, "urlopen", fake_urlopen)
    result = deliver_like("https://hook", {"event": "like"})
    assert result == {"ok": True, "count": 42}
    assert calls[0].get_header("Content-type") == "application/json"


def test_deliver_like_server_reject(monkeypatch):
    monkeypatch.setattr(feedback, "urlopen",
                        lambda req, timeout=0: _FakeResponse('{"ok": false}'))
    assert deliver_like("https://hook", {"event": "like"}) == {"ok": False, "count": None}


def test_deliver_like_network_error(monkeypatch):
    from urllib.error import URLError

    def boom(req, timeout=0):
        raise URLError("no route")

    monkeypatch.setattr(feedback, "urlopen", boom)
    assert deliver_like("https://hook", {"event": "like"}) == {"ok": False, "count": None}


# ------------------------------------------------------------------- send_like


def _isolate_settings(monkeypatch, tmp_path):
    monkeypatch.setattr("watt.webui.settings_store.get_user_config_file",
                        lambda *a, **k: tmp_path / "settings.json")


def test_send_like_without_endpoint_records_locally(monkeypatch, tmp_path):
    _isolate_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(feedback, "DEFAULT_LIKE_ENDPOINT", "")
    result = send_like("app", version="v4.0.0", wait=True)
    assert result["ok"] is True
    assert result["already"] is False
    assert result["configured"] is False
    assert get_liked_targets() == ["app"]

    result2 = send_like("app", wait=True)
    assert result2["already"] is True
    assert result2["ok"] is True


def test_send_like_with_endpoint_delivers_with_count(monkeypatch, tmp_path):
    _isolate_settings(monkeypatch, tmp_path)
    feedback._last_sent.clear()
    from watt.webui.settings_store import save_settings
    save_settings({"feedback_endpoint": "https://hook.example/watt/api/like"})

    sent = []

    def fake_urlopen(req, timeout=0):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _FakeResponse('{"ok": true, "count": 7}')

    monkeypatch.setattr(feedback, "urlopen", fake_urlopen)
    result = send_like("app", version="v4.0.0", wait=True)
    assert result["ok"] is True
    assert result["delivered"] is True
    assert result["count"] == 7
    assert len(sent) == 1
    assert sent[0]["event"] == "like"
    assert sent[0]["version"] == "v4.0.0"

    # throttled duplicate (reset likes to simulate a fresh re-like)
    save_settings({"likes": []})
    result2 = send_like("app", version="v4.0.0", wait=True)
    assert result2["ok"] is True
    assert "delivered" not in result2  # throttled, no new request
    assert len(sent) == 1


def test_send_like_invalid_target(monkeypatch, tmp_path):
    _isolate_settings(monkeypatch, tmp_path)
    result = send_like("../etc/passwd", wait=True)
    assert result["ok"] is False
    assert "error" in result
    assert get_liked_targets() == []


# ------------------------------------------------------------------- api bridge


def test_api_send_like_bridge(monkeypatch, tmp_path):
    from watt.webui.api import ShellApi

    _isolate_settings(monkeypatch, tmp_path)
    monkeypatch.setattr(feedback, "DEFAULT_LIKE_ENDPOINT", "")

    api = ShellApi(runtime=None)
    result = api.send_like("app")
    assert result["ok"] is True
    assert "user" not in result  # anonymous by design
    assert api.get_like_state()["likes"] == ["app"]
    assert api.get_like_state()["configured"] is False

    again = api.send_like("app")
    assert again["already"] is True


# --------------------------------------------------------------- open_url allowlist


def test_open_url_rejects_all_unlisted_targets(monkeypatch):
    from watt.webui import api as api_mod
    from watt.webui.api import ShellApi

    opened = []
    monkeypatch.setattr(api_mod.webbrowser, "open", opened.append)

    api = ShellApi(runtime=None)
    for url in (
        "https://evil.example/x",
        "javascript:alert(1)",
        "http://docs.example.org/x",
        "https://git.example.org/watt",
        "https://chat.example.org/join?id=example",
        "https://docs.example.org/sheet/abc",
    ):
        assert api.open_url(url)["ok"] is False
    assert opened == []


def test_open_url_opens_only_an_exact_configured_https_target(monkeypatch):
    from watt.webui import api as api_mod

    url = "https://docs.example.org/feedback"
    insecure = "http://docs.example.org/feedback"
    monkeypatch.setattr(api_mod, "_OPEN_URL_ALLOWLIST", {url, insecure})
    opened = []
    monkeypatch.setattr(api_mod.webbrowser, "open", opened.append)
    api = api_mod.ShellApi(runtime=None)
    assert api.open_url(url) == {"ok": True, "url": url}
    assert api.open_url(url + "/other")["ok"] is False
    assert api.open_url(insecure)["ok"] is False
    assert opened == [url]
