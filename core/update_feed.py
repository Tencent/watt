"""Small, advisory update cache. A cached reply never authorizes an installation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from watt.agent.waapi_lock import exclusive_cli_waapi_lock as _file_lock
from watt.core.app_paths import _local_base_dir
from watt.core.update_origin import ORIGIN
from watt.version import BUILD_TIME, VERSION


_VERSION = r"v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:\.(0|[1-9][0-9]{0,5}))?"
_FIELDS = {"schema", "channel", "version", "build_time", "build_id", "notes", "url", "sha256", "size"}
_MAX_BYTES = 32 * 1024
_TTL = 24 * 60 * 60
_RETRY = 15 * 60
_MESSAGES = {
    "available": "发现可用更新。",
    "current": "当前已是最新构建。",
    "local_newer": "本机构建较新，已跳过更新。",
    "offline": "暂时无法连接更新服务，可继续使用当前版本。",
    "error": "无法验证更新信息，已保留当前版本。",
    "disabled": "自动更新检查已关闭。",
}


def _version(value):
    match = re.fullmatch(_VERSION, value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Invalid WATT version")
    return tuple(map(int, match.groups("0")))


def _build_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", value):
        raise ValueError("Invalid WATT build time")
    time.strptime(value, "%Y-%m-%d %H:%M")
    return re.sub(r"[^0-9]", "", value)


def _manifest():
    return f"{ORIGIN}/latest/download/latest.json"


def _archive(version):
    return f"{ORIGIN}/download/{version}/WATT_{version}.zip"


def _allowed_destination(initial, url):
    """Permit GitHub's tagged manifest and signed release-asset links only."""
    from urllib.parse import urlsplit

    if not isinstance(url, str) or re.search(r"[\x00-\x20\\#]", url):
        return False
    destination = urlsplit(url)
    if destination.scheme != "https":
        return False
    if destination.netloc == "github.com":
        if url == initial:
            return True
        # GitHub resolves /latest/download/ to a concrete /download/<tag>/ URL.
        return initial == _manifest() and bool(re.fullmatch(
            re.escape(ORIGIN) + rf"/download/{_VERSION}/latest\.json", url))
    return (destination.netloc in {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
                                   "github-releases.githubusercontent.com"}
            and destination.path.startswith("/github-production-release-asset/")
            and all(part not in ("", ".", "..") for part in destination.path.split("/")[1:]))


def open_release_url(url: str, *, timeout: float = 4):
    """Pin the original request and validate each redirect before following it."""
    from urllib import request, error

    if url != _manifest():
        version = url.split("/")[-2] if "/" in url else ""
        _version(version)
        if url != _archive(version):
            raise ValueError("Invalid WATT release URL")

    class ReleaseRedirects(request.HTTPRedirectHandler):
        max_redirections = 5

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not _allowed_destination(url, newurl):
                return None
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    req = request.Request(url, headers={"Cache-Control": "no-cache", "Accept-Encoding": "identity"})
    try:
        response = request.build_opener(ReleaseRedirects()).open(req, timeout=timeout)
    except error.HTTPError as exc:
        exc.close()
        if 300 <= exc.code < 400:
            raise ValueError("Unexpected WATT release redirect") from exc
        raise
    try:
        if (response.status != 200 or not _allowed_destination(url, response.geturl())
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError("Unexpected WATT update response")
    except Exception:
        response.close()
        raise
    return response


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return obj


def _decode(raw):
    if len(raw) > _MAX_BYTES:
        raise ValueError("WATT update JSON too large")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)


def _validate(doc):
    if (not isinstance(doc, dict) or doc.keys() != _FIELDS or type(doc["schema"]) is not int
            or doc["schema"] != 1 or doc["channel"] != "community"
            or type(doc["size"]) is not int or not 0 < doc["size"] <= 1024 ** 3
            or not all(isinstance(doc[k], str) for k in _FIELDS - {"schema", "size"})):
        raise ValueError("Invalid WATT release schema")
    _version(doc["version"])
    if (doc["build_id"] != _build_id(doc["build_time"]) or doc["url"] != _archive(doc["version"])
            or not re.fullmatch("[0-9a-fA-F]{64}", doc["sha256"])
            or len(doc["notes"]) > 2000
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", doc["notes"])):
        raise ValueError("Invalid WATT release fields")
    return doc


def _fetch():
    with open_release_url(_manifest(), timeout=3) as response:
        length = response.headers.get("Content-Length")
        if length is not None and not 0 < int(length) <= _MAX_BYTES:
            raise ValueError("Invalid manifest size")
        raw = response.read(_MAX_BYTES + 1)
        if length is not None and len(raw) != int(length):
            raise ValueError("Incomplete manifest")
    return _validate(_decode(raw))


def _status(doc):
    latest, local = _version(doc["version"]), _version(VERSION)
    current_id = _build_id(BUILD_TIME)
    if latest < local or doc["build_id"] < current_id:
        return "local_newer"
    return "available" if doc["build_id"] > current_id else "current"


def get_verified_release(build_id: str) -> dict:
    """Fetch independently of the display cache, even on an earlier successful check."""
    if not isinstance(build_id, str) or not re.fullmatch("[0-9]{12}", build_id):
        raise ValueError("Invalid requested WATT build")
    doc = _fetch()
    if doc["build_id"] != build_id or _status(doc) != "available":
        raise ValueError("WATT release has changed or is no longer an upgrade. Check again.")
    return doc


def _reply(status, doc=None):
    doc = doc or {}
    return {
        "ok": status not in {"offline", "error"}, "status": status, "message": _MESSAGES[status],
        "current_version": VERSION, "current_build": BUILD_TIME, "latest_version": doc.get("version", ""),
        "latest_build": doc.get("build_time", ""), "build_id": doc.get("build_id", ""),
        "notes": doc.get("notes", ""), "size": doc.get("size", 0),
    }


def _directory():
    key = hashlib.sha256(f"{ORIGIN}|{VERSION}|{BUILD_TIME}".encode()).hexdigest()[:24]
    root = Path(os.environ["LOCALAPPDATA"]) if os.environ.get("LOCALAPPDATA") else _local_base_dir()
    return root / "WATT" / "updates" / key


def _cached(directory):
    try:
        with (directory / "feed.json").open("rb") as stream:
            cache = _decode(stream.read(_MAX_BYTES + 1))
        if not isinstance(cache, dict) or type(cache.get("at")) is not int:
            return None
        age = int(time.time()) - cache["at"]
        status = cache["status"]
        if status in ("offline", "error"):
            return _reply(status) if 0 <= age < _RETRY else None
        if status == "ok" and 0 <= age < _TTL:
            doc = _validate(cache["release"])
            return _reply(_status(doc), doc)
    except (OSError, KeyError, ValueError, RecursionError):
        pass
    return None


def _save(directory, status, doc):
    data = {"at": int(time.time()), "status": status, "release": doc}
    stream = tempfile.NamedTemporaryFile(dir=directory, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(json.dumps(data, ensure_ascii=False).encode("utf8"))
        tmp.replace(directory / "feed.json")
    finally:
        tmp.unlink(missing_ok=True)


def _automatic_enabled():
    return (getattr(sys, "frozen", False)
            and os.environ.get("WATT_AUTO_UPDATE_CHECK") == "1"
            and os.environ.get("WATT_NO_UPDATE_CHECK") != "1"
            and re.fullmatch(_VERSION, VERSION))


def _refresh(directory):
    from http.client import HTTPException

    doc = None
    try:
        doc = _fetch()
        reply = _reply(_status(doc), doc)
    except (OSError, HTTPException):
        reply = _reply("offline")
    except (ValueError, RecursionError):
        reply = _reply("error")
    if directory is not None:
        try:
            _save(directory, "ok" if reply["ok"] else reply["status"], doc)
        except OSError:
            pass
    return reply


def check_update(force=False) -> dict:
    """For GUI workers and refresh-only CLI commands. Ordinary CLI startup never calls this."""
    if not force and not _automatic_enabled():
        return _reply("disabled")
    directory = _directory()
    if not force and (hit := _cached(directory)):
        return hit
    try:
        with _file_lock(path=directory / "refresh.lock", timeout=4 if force else 0.5):
            if not force and (hit := _cached(directory)):
                return hit
            return _refresh(directory)
    except OSError:
        return _refresh(None) if force else _reply("offline")


def _schedule(directory):
    executable = Path(sys.executable)
    if executable.name.lower() != "watt.exe" or not executable.is_absolute():
        return
    with _file_lock(path=directory / "refresh.lock", timeout=0):
        if _cached(directory):
            return
        stamp = directory / "scheduled"
        if stamp.exists() and 0 <= time.time() - stamp.stat().st_mtime < _RETRY:
            return
        stamp.touch()
        # A fresh PyInstaller environment keeps the child independent of parent cleanup.
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        subprocess.Popen(
            [str(executable), "update", "--refresh-cache"], cwd=executable.parent, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, **kwargs,
        )


def automatic_notice() -> dict | None:
    """Cache-only foreground path. Never emit remote release text or wait for network I/O."""
    if not _automatic_enabled():
        return None
    try:
        directory = _directory()
        hit = _cached(directory)
        if hit is None:
            _schedule(directory)
        elif hit["status"] == "available":
            return {**hit, "notes": ""}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None
