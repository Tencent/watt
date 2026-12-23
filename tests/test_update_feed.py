"""Update checks with no network, installed applications, user cache or real subprocesses."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock
from urllib import request

import pytest

from watt.core import update_feed as feed


def _release(**changes):
    version = changes.get("version", "v0.5.1")
    return {
        "schema": 1, "channel": "community", "version": version,
        "build_time": "2026-12-23 18:30", "build_id": "202612231830",
        "url": f"{feed.ORIGIN}/download/{version}/WATT_{version}.zip",
        "notes": "支持本地检查。", "sha256": "ad" * 32, "size": 40000000, **changes,
    }


def _response(doc=None, *, status=200, url=None, headers=None):
    raw = doc if isinstance(doc, bytes) else json.dumps(doc or _release()).encode("utf-8")
    response = BytesIO(raw)
    response.status = status
    response.headers = headers if headers is not None else {"Content-Length": str(len(raw))}
    response.geturl = lambda: url or feed._manifest()
    return response


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("WATT_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("WATT_AUTO_UPDATE_CHECK", "1")
    monkeypatch.setattr(feed, "sys", SimpleNamespace(frozen=True, executable=str(tmp_path / "WATT.exe")))
    monkeypatch.setattr(feed, "VERSION", "v0.5")
    monkeypatch.setattr(feed, "BUILD_TIME", "2026-12-21 08:30")
    # Stat timestamps are real, so the frozen check time must not precede file creation.
    clock = Mock(return_value=int(feed.time.time()) + 10)
    monkeypatch.setattr(feed, "time", SimpleNamespace(time=clock, strptime=feed.time.strptime))
    opener = Mock()
    opener.open.side_effect = lambda *a, **kw: _response()
    factory = Mock(return_value=opener)
    monkeypatch.setattr(request, "build_opener", factory)
    spawn = Mock()
    monkeypatch.setattr(feed.subprocess, "Popen", spawn)
    return SimpleNamespace(open=opener.open, factory=factory, spawn=spawn, clock=clock)


@pytest.mark.parametrize("value", [None, "", "0", "true"])
def test_background_checks_require_explicit_opt_in(lab, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("WATT_AUTO_UPDATE_CHECK")
    else:
        monkeypatch.setenv("WATT_AUTO_UPDATE_CHECK", value)
    assert feed.automatic_notice() is None
    assert feed.check_update()["status"] == "disabled"
    lab.factory.assert_not_called()
    lab.spawn.assert_not_called()
    assert not feed._directory().exists()
    assert feed.check_update(force=True)["status"] == "available"
    lab.open.assert_called_once()
    assert feed.automatic_notice() is None
    lab.spawn.assert_not_called()


def test_cached_notice_and_manual_refresh(lab, tmp_path):
    first = feed.check_update()
    assert first["status"] == "available" and first["notes"] == _release()["notes"]
    assert first["current_version"] == "v0.5" and first["latest_version"] == "v0.5.1"
    assert feed._directory().is_relative_to(tmp_path / "WATT")
    assert feed.check_update() == first
    notice = feed.automatic_notice()
    assert notice["build_id"] == first["build_id"] and not notice["notes"]
    lab.spawn.assert_not_called()
    lab.open.assert_called_once()
    lab.clock.return_value += 86401
    assert feed.check_update() == first and lab.open.call_count == 2
    assert feed.check_update(force=True) == first and lab.open.call_count == 3


@pytest.mark.parametrize("version,build,expected", [
    ("v0.5", "2026-12-21 08:30", "current"),
    ("v0.6", "2026-12-21 08:30", "current"),
    ("v0.6", "2026-12-20 12:30", "local_newer"),
    ("v0.4", "2026-12-24 09:30", "local_newer"),
    ("v0.5.0", "2026-12-21 08:31", "available"),
    ("v0.6", "2026-12-23 18:30", "available"),
])
def test_version_and_build_time_both_prevent_downgrades(lab, version, build, expected):
    build_id = "".join(c for c in build if c.isdigit())
    doc = _release(version=version, build_time=build, build_id=build_id)
    lab.open.side_effect = lambda *a, **kw: _response(doc)
    assert feed.check_update()["status"] == expected
    if expected != "available":
        assert feed.automatic_notice() is None
        with pytest.raises(ValueError):
            feed.get_verified_release(build_id)


def test_install_rechecks_a_fresh_matching_manifest_only(lab):
    first = feed.check_update()
    changed = _release(build_time="2026-12-24 17:40", build_id="202612241740")
    lab.open.side_effect = [_response(changed), OSError("offline"), _response(changed)]
    with pytest.raises(ValueError):
        feed.get_verified_release(first["build_id"])
    with pytest.raises(OSError):
        feed.get_verified_release(first["build_id"])
    assert feed.get_verified_release(changed["build_id"]) == changed
    assert lab.open.call_count == 4


@pytest.mark.parametrize("override", [
    {"schema": True}, {"schema": 1.0}, {"schema": 2}, {"channel": "beta"},
    {"version": "v0.05"}, {"version": "v0.6-beta"}, {"version": 5},
    {"build_id": "202612231831"}, {"build_id": 202612231830},
    {"build_time": "2026-02-30 18:30", "build_id": "202602301830"},
    {"build_time": "2026-12-23 18:30:00"}, {"notes": "a" * 2001}, {"notes": "\u202eremote"},
    {"notes": ["untrusted"]}, {"size": 0}, {"size": -1}, {"size": True}, {"size": 2**40},
    {"sha256": "0" * 63}, {"sha256": "z" * 64}, {"command": "arbitrary"},
    {"url": "https://example.invalid/download/v0.5.1/WATT_v0.5.1.zip"},
    {"url": "https://github.com/Tencent/watt/releases/download/v0.5.2/WATT_v0.5.1.zip"},
])
def test_reject_bad_release_fields(lab, override):
    lab.open.side_effect = [_response(_release(**override))]
    result = feed.check_update()
    assert not result["ok"] and result["status"] == "error" and not result["notes"]
    assert feed.automatic_notice() is None


@pytest.mark.parametrize("response", [
    lambda: _response(b'{"schema":1,"schema":1}'),
    lambda: _response(b"\xff"), lambda: _response(b"[" * 5000),
    lambda: _response(b" " * 33000, headers={}), lambda: _response(headers={"Content-Length": "123"}),
    lambda: _response(headers={"Content-Encoding": "gzip"}),
    lambda: _response(status=302), lambda: _response(status=206),
    lambda: _response(url="https://example.invalid/redirect"),
])
def test_reject_redirects_malformed_and_oversize_responses(lab, response):
    reply = response()
    lab.open.side_effect = [reply]
    assert feed.check_update()["status"] == "error"
    assert reply.closed


def test_opener_pins_the_release_path_and_refuses_other_origins(lab, monkeypatch):
    monkeypatch.setenv("WATT_UPDATE_ORIGIN", "http://example.invalid")
    url = _release()["url"]
    for invalid in (url + "#fragment", url + "?part=1", url.replace("https://", "http://"),
                    url.replace("v0.5.1/", "v0.5.1/../"), url.replace(".com/", ".com@host/")):
        with pytest.raises(ValueError):
            feed.open_release_url(invalid)
    lab.open.assert_not_called()
    lab.open.side_effect = [_response(url=url)]
    with feed.open_release_url(url, timeout=7) as response:
        assert response.geturl() == url
    assert lab.open.call_args.args[0].full_url == url
    assert lab.open.call_args.kwargs["timeout"] == 7
    handler = lab.factory.call_args.args[0]
    assert isinstance(handler, request.HTTPRedirectHandler)
    assert handler.redirect_request(None, None, 302, "", {}, "https://example.invalid") is None


@pytest.mark.parametrize("host", [
    "release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com",
])
def test_github_release_redirect_chain(lab, host):
    root = "https://github.com/Tencent/watt/releases"
    tagged = f"{root}/download/v0.5.1/latest.json"
    asset = f"https://{host}/github-production-release-asset/123/abc?sig=test%2F123&se=123"
    assert feed._manifest() == f"{root}/latest/download/latest.json"
    assert feed._archive("v0.5.1") == f"{root}/download/v0.5.1/WATT_v0.5.1.zip"
    for initial in [feed._manifest(), feed._archive("v0.5.1")]:
        lab.open.side_effect = [_response(url=asset)]
        with feed.open_release_url(initial) as reply:
            assert reply.geturl() == asset
        handler = lab.factory.call_args.args[0]
        req = lab.open.call_args.args[0]
        intermediate = handler.redirect_request(req, None, 302, "", {}, tagged)
        if initial == feed._manifest():
            assert intermediate.full_url == tagged
            req = intermediate
        else:
            assert intermediate is None
        assert handler.redirect_request(req, None, 302, "", {}, asset).full_url == asset
    with pytest.raises(ValueError):
        feed.open_release_url(asset)


@pytest.mark.parametrize("destination", [
    "https://github.com/Other/watt/releases/download/v0.5.1/latest.json",
    "https://github.com/Tencent/watt/releases/download/v0.5.1/other.json",
    "https://github.com/Tencent/watt/releases/download/beta/latest.json",
    "https://github.com/Tencent/watt/releases/download/v0.5.1/latest.json?x=1",
    "http://release-assets.githubusercontent.com/github-production-release-asset/123/abc",
    "https://release-assets.githubusercontent.com.example.invalid/github-production-release-asset/123/abc",
    "https://release-assets.githubusercontent.com@github.com/github-production-release-asset/123/abc",
    "https://release-assets.githubusercontent.com:8443/github-production-release-asset/123/abc",
    "https://raw.githubusercontent.com/Tencent/watt/main/latest.json",
    "https://objects.githubusercontent.com/non-release/file",
])
def test_refuse_untrusted_redirect_before_following_and_on_final_response(lab, destination):
    reply = _response(url=destination)
    lab.open.side_effect = [reply]
    assert feed.check_update(force=True)["status"] == "error"
    assert reply.closed
    handler = lab.factory.call_args.args[0]
    req = lab.open.call_args.args[0]
    assert handler.redirect_request(req, None, 302, "", {}, destination) is None


def test_distinct_cache_for_each_local_build(lab, monkeypatch):
    keys = {feed._directory()}
    for field, value in [("VERSION", "v0.5.0"), ("BUILD_TIME", "2026-12-22 08:30")]:
        monkeypatch.setattr(feed, field, value)
        keys.add(feed._directory())
    assert len(keys) == 3
    assert feed.check_update()["status"] == "available"
    assert lab.open.call_args.args[0].full_url == "https://github.com/Tencent/watt/releases/latest/download/latest.json"


def test_offline_backoff_does_not_reuse_a_prior_approval(lab):
    assert feed.check_update()["status"] == "available"
    lab.open.side_effect = [OSError("network unavailable"), _response()]
    assert not feed.check_update(force=True)["ok"]
    assert feed.check_update()["status"] == "offline"
    assert feed.automatic_notice() is None
    lab.spawn.assert_not_called()
    assert lab.open.call_count == 2
    lab.clock.return_value += 901
    assert feed.check_update()["status"] == "available"


@pytest.mark.parametrize("damage", ["truncated", "future", "forged"])
def test_cache_is_untrusted_and_recovers_after_a_fresh_check(lab, damage):
    assert feed.check_update()["status"] == "available"
    path = feed._directory() / "feed.json"
    doc = json.loads(path.read_bytes())
    if damage == "future":
        doc["at"] = 10 ** 400
    if damage == "forged":
        doc["release"]["url"] = "https://example.invalid/untrusted.zip"
    path.write_text("{" if damage == "truncated" else json.dumps(doc), encoding="utf8")
    assert feed.automatic_notice() is None and lab.spawn.call_count == 1
    assert lab.open.call_count == 1
    assert feed.check_update()["status"] == "available" and lab.open.call_count == 2
    assert feed.automatic_notice()["latest_version"] == "v0.5.1"


def test_spawn_failure_is_silent_and_throttled(lab):
    lab.spawn.side_effect = OSError("offline")
    assert feed.automatic_notice() is None
    assert feed.automatic_notice() is None
    assert lab.spawn.call_count == 1
    lab.open.assert_not_called()


def test_disabled_and_source_runs_do_not_check_automatically(lab, monkeypatch):
    monkeypatch.setenv("WATT_NO_UPDATE_CHECK", "1")
    assert feed.check_update()["status"] == "disabled" and feed.automatic_notice() is None
    monkeypatch.delenv("WATT_NO_UPDATE_CHECK")
    monkeypatch.setattr(feed.sys, "frozen", False)
    assert feed.check_update()["status"] == "disabled" and feed.automatic_notice() is None
    lab.open.assert_not_called()
    lab.spawn.assert_not_called()
    assert feed.check_update(force=True)["status"] == "available"


def test_concurrent_stale_cli_checks_only_start_one_detached_process(lab):
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(lambda _: feed.automatic_notice(), range(16))) == [None] * 16
    lab.open.assert_not_called()
    assert lab.spawn.call_count == 1
    args, options = lab.spawn.call_args
    assert args == ([feed.sys.executable, "update", "--refresh-cache"],)
    assert all(options[stream] == feed.subprocess.DEVNULL for stream in ("stdin", "stdout", "stderr"))
    assert options["close_fds"] and options["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    if os.name == "nt":
        assert options["creationflags"] == feed.subprocess.CREATE_NO_WINDOW
    # The background command must be able to refresh despite the spawn throttle.
    assert feed.check_update()["status"] == "available"
    assert feed.automatic_notice()["status"] == "available"
    assert lab.spawn.call_count == 1
