# -*- coding: utf-8 -*-
"""Discover a usable WAAPI endpoint (WAMP first, HTTP POST fallback)."""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from waapi import CannotConnectToWaapiException, WaapiClient, WaapiRequestFailed

from watt.core.waapi_compat.client import should_report_unknown_object
from watt.core.wapi.http_client import HttpWaapiClient
from watt.utils import get_logger

_logger = get_logger()

DEFAULT_HOST = "127.0.0.1"
DEFAULT_WAMP_PORT = 8080
DEFAULT_HTTP_PORT = 8090
_CREATE_NO_WINDOW = 0x08000000


@dataclass(frozen=True)
class WaapiSettings:
    enabled: Optional[bool] = None
    wamp_port: int = DEFAULT_WAMP_PORT
    http_port: int = DEFAULT_HTTP_PORT


def tcp_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def read_wwise_waapi_settings() -> WaapiSettings:
    path = Path(os.environ.get("APPDATA", "")) / "Audiokinetic" / "Wwise" / "Wwise.wsettings"
    if not path.is_file():
        return WaapiSettings()
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return WaapiSettings()

    enabled = _xml_bool(text, r"Waapi\\EnableWaapi")
    return WaapiSettings(
        enabled=enabled,
        wamp_port=_xml_int(text, r"Waapi\\WampPort", DEFAULT_WAMP_PORT),
        http_port=_xml_int(text, r"Waapi\\HttpPort", DEFAULT_HTTP_PORT),
    )


def wwise_listen_ports() -> list[int]:
    """Best-effort local TCP ports currently owned by Wwise.exe."""
    pids = _wwise_pids()
    if not pids:
        return []
    try:
        output = subprocess.check_output(
            ["netstat", "-ano", "-p", "tcp"],
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception:
        return []

    ports: list[int] = []
    seen: set[int] = set()
    for line in (output or "").splitlines():
        cols = line.split()
        if len(cols) < 5 or "LISTENING" not in cols:
            continue
        if cols[-1] not in pids:
            continue
        try:
            port = int(cols[1].rsplit(":", 1)[-1])
        except (TypeError, ValueError):
            continue
        if port not in seen:
            seen.add(port)
            ports.append(port)
    return ports


def probe_http_waapi(host: str, port: int, timeout: float = 0.8) -> Optional[dict]:
    """Return getInfo JSON if ``port`` speaks HTTP WAAPI, else None.

    Must not be used as a WAMP probe: pointing WaapiClient at an HTTP port hangs.
    """
    conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
    body = json.dumps(
        {"uri": "ak.wwise.core.getInfo", "args": {}, "options": {}}
    ).encode("utf-8")
    try:
        conn.request("POST", "/waapi", body, {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status not in (200, 422, 500):
                return None
            parsed = json.loads(response.read())
            if response.status != 200:
                if isinstance(parsed, dict) and (parsed.get("uri") or parsed.get("message")):
                    return {"_http_error": parsed}
                return None
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()
    if isinstance(parsed, dict) and (
        "version" in parsed or parsed.get("displayName") == "Wwise" or "apiVersion" in parsed
    ):
        return parsed
    return None


def _accepts_wamp(host: str, port: int, timeout: float) -> bool:
    """Confirm the WebSocket subprotocol before starting any SDK threads.

    Wwise 2017/2022/2024 WAMP listeners return 404 to a POST. A busy HTTP
    listener can also reject a WebSocket upgrade, which hangs the SDK.
    """
    key = base64.b64encode(os.urandom(16))
    expected = base64.b64encode(hashlib.sha1(
        key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11", usedforsecurity=False
    ).digest()).decode("ascii")
    conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
    try:
        conn.request("GET", "/waapi", headers={
            "Connection": "Upgrade", "Upgrade": "websocket",
            "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": key,
            "Sec-WebSocket-Protocol": "wamp.2.json",
        })
        with conn.getresponse() as response:
            connection = response.getheader("Connection", "").lower().split(",")
            if (response.status != 101
                    or "upgrade" not in (token.strip() for token in connection)
                    or response.getheader("Upgrade", "").lower() != "websocket"
                    or response.getheader("Sec-WebSocket-Accept") != expected
                    or response.getheader("Sec-WebSocket-Protocol") != "wamp.2.json"):
                return False
            # RFC 6455: masked client Close frame with an empty payload.
            if conn.sock:
                conn.sock.sendall(b"\x88\x80" + os.urandom(4))
            return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def _probe_transport(
    host: str, port: int, timeout: float, *, allow_wamp: bool
) -> Optional[tuple[str, dict]]:
    if not tcp_open(host, port):
        return None
    deadline = time.monotonic() + timeout
    info = probe_http_waapi(host, port, timeout=timeout)
    if info is not None:
        return "http", info
    remaining = deadline - time.monotonic()
    if allow_wamp and remaining > 0 and _accepts_wamp(host, port, remaining):
        return "wamp", {}
    return None


class _WampClient(WaapiClient):
    """Preserve errors for sound engine commands and scoped object lookups."""

    def call(self, _uri, *args, **kwargs):
        try:
            return super().call(_uri, *args, **kwargs)
        except WaapiRequestFailed as exc:
            if _uri.startswith("ak.soundengine.") or should_report_unknown_object(_uri, exc.uri):
                raise
            return None

    def subscribe(self, *args, **kwargs):
        try:
            return super().subscribe(*args, **kwargs)
        except WaapiRequestFailed:
            return None


def open_wamp_client(url: str) -> WaapiClient:
    # The SDK worker copies this option during connection, before any requests arrive.
    return _WampClient(url, allow_exception=True)


# --- Running-instance scan ---------------------------------------------------

#: Extra ports probed above the configured/default WAMP port. When several
#: Wwise editors run side by side, later instances take incrementing ports.
SCAN_EXTRA_WAMP_PORTS = 3
#: Per-port probe budget (seconds) for the WAMP handshake + getInfo call.
SCAN_PROBE_TIMEOUT = 2.0


@dataclass(frozen=True)
class WwiseInstance:
    """One running Wwise editor that answers WAAPI on ``port``."""

    host: str
    port: int
    transport: str  # "wamp" | "http"
    project_name: str = ""
    project_path: str = ""
    wwise_version: str = ""

    def as_dict(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "transport": self.transport,
            "project_name": self.project_name,
            "project_path": self.project_path,
            "wwise_version": self.wwise_version,
        }


def _info_to_instance(host: str, port: int, transport: str, info: dict) -> WwiseInstance:
    version = info.get("version") or {}
    if isinstance(version, dict):
        version_text = str(version.get("displayName") or version.get("name") or "")
        year = version.get("year")
        if year and str(year) not in version_text:
            version_text = f"{version_text} {year}".strip()
    else:
        version_text = str(version or "")
    return WwiseInstance(
        host=host,
        port=int(port),
        transport=transport,
        project_name=str(info.get("projectName") or info.get("project_name") or ""),
        project_path=str(info.get("projectPath") or info.get("project_path") or ""),
        wwise_version=version_text,
    )


def _probe_wamp_instance(host: str, port: int, timeout: float) -> Optional[WwiseInstance]:
    """Connect WAMP on ``port`` and read getInfo; None when it is not WAAPI."""
    client = None
    try:
        client = open_wamp_client(f"ws://{host}:{int(port)}/waapi")
    except Exception:
        return None
    try:
        info = client.call("ak.wwise.core.getInfo") or {}
        if not isinstance(info, dict):
            info = {}
        return _info_to_instance(host, port, "wamp", info)
    except Exception:
        # The handshake succeeded but getInfo failed — still a live instance.
        return WwiseInstance(host=host, port=int(port), transport="wamp")
    finally:
        try:
            if client is not None:
                client.disconnect()
        except Exception as exc:
            _logger.debug(f"WAMP probe disconnect failed: {exc}")


def _probe_port(host: str, port: int, timeout: float) -> Optional[WwiseInstance]:
    """Identify the WAAPI flavour on one open TCP port."""
    result = _probe_transport(host, port, min(0.8, timeout), allow_wamp=True)
    if result is None:
        return None
    transport, info = result
    if transport == "wamp":
        return _probe_wamp_instance(host, port, timeout)
    return _info_to_instance(host, port, transport, info)


def scan_wwise_instances(
    host: str = DEFAULT_HOST,
    probe_timeout: float = SCAN_PROBE_TIMEOUT,
    extra_ports: Optional[Iterable[int]] = None,
) -> list[WwiseInstance]:
    """Probe local WAAPI ports and list every running Wwise instance found.

    Candidates come from the user preferences port, the default WAMP/HTTP
    ports plus a small incrementing range (multi-instance editors), the ports
    Wwise.exe currently listens on, and any caller-provided extras.
    """
    settings = read_wwise_waapi_settings()
    incrementing = range(DEFAULT_WAMP_PORT + 1, DEFAULT_WAMP_PORT + 1 + SCAN_EXTRA_WAMP_PORTS)
    candidates = _unique_ports((
        settings.wamp_port,
        DEFAULT_WAMP_PORT,
        *incrementing,
        settings.http_port,
        DEFAULT_HTTP_PORT,
        *wwise_listen_ports(),
        *(extra_ports or ()),
    ))
    if not candidates:
        return []

    found: list[WwiseInstance] = []
    executor = ThreadPoolExecutor(
        max_workers=min(8, len(candidates)), thread_name_prefix="WATTWaapiScan"
    )
    try:
        futures = {
            executor.submit(_probe_port, host, port, probe_timeout): port
            for port in candidates
        }
        for future, port in futures.items():
            try:
                instance = future.result(timeout=probe_timeout + 1.0)
            except (FuturesTimeoutError, Exception):
                continue
            if instance is not None:
                found.append(instance)
    finally:
        executor.shutdown(wait=False)
    found.sort(key=lambda item: item.port)
    return found


def open_http_client(url: str) -> HttpWaapiClient:
    return HttpWaapiClient(url)


def describe_waapi_client(client) -> dict:
    """Return transport/url for UI logs. Safe for both WAMP and HTTP clients."""
    if client is None:
        return {"transport": "", "url": ""}
    url = str(getattr(client, "_url", "") or getattr(client, "url", "") or "")
    transport = str(getattr(client, "transport", "") or "").lower()
    if not transport:
        transport = "http" if url.startswith("http") else "wamp"
    if not url:
        url = (
            f"http://{DEFAULT_HOST}:{DEFAULT_HTTP_PORT}/waapi"
            if transport == "http"
            else f"ws://{DEFAULT_HOST}:{DEFAULT_WAMP_PORT}/waapi"
        )
    return {"transport": transport, "url": url}


def open_waapi_client(host: str = DEFAULT_HOST, port: Optional[int] = None):
    """Open WAMP if possible, otherwise HTTP POST. Never WAMP-handshake HTTP ports.

    When ``port`` is given (instance picker), only that port is tried: WAMP
    first, HTTP POST when the port answers the HTTP probe instead.
    """
    settings = read_wwise_waapi_settings()
    if port is not None:
        wamp_ports = _unique_ports((port,))
        http_ports = _unique_ports((port,))
    else:
        wamp_ports = _unique_ports((settings.wamp_port, DEFAULT_WAMP_PORT))
        http_ports = _unique_ports((settings.http_port, DEFAULT_HTTP_PORT, *wwise_listen_ports()))

    http_hits: list[int] = []
    last_wamp_error = ""
    for port in _unique_ports((*wamp_ports, *http_ports)):
        result = _probe_transport(host, port, 0.8, allow_wamp=port in wamp_ports)
        if result is None:
            continue
        if result[0] == "http":
            http_hits.append(port)
            continue
        url = f"ws://{host}:{port}/waapi"
        try:
            client = open_wamp_client(url)
            client.transport = "wamp"
            _logger.info(f"Connected to WAAPI via WAMP {url}")
            return client
        except Exception as exc:
            last_wamp_error = str(exc)
            _logger.debug(f"WAMP handshake failed on {url}: {exc}")

    for port in _unique_ports((*http_ports, *wamp_ports)):
        if port not in http_hits:
            continue
        url = f"http://{host}:{port}/waapi"
        try:
            client = open_http_client(url)
            _logger.info(
                f"Connected to WAAPI via HTTP {url} "
                f"(WAMP {host}:{wamp_ports[0]} not available)"
            )
            return client
        except Exception as exc:
            _logger.debug(f"HTTP WAAPI failed on {url}: {exc}")

    raise CannotConnectToWaapiException(_format_connect_error(
        host, wamp_ports, http_ports, http_hits, last_wamp_error, settings
    ))


def _format_connect_error(
    host: str,
    wamp_ports: list[int],
    http_ports: list[int],
    http_hits: list[int],
    last_wamp_error: str,
    settings: WaapiSettings,
) -> str:
    wamp = ",".join(str(p) for p in wamp_ports)
    http = ",".join(str(p) for p in _unique_ports(http_ports))
    enabled = settings.enabled
    enabled_text = "已启用" if enabled is True else ("未启用" if enabled is False else "未知")
    detail = last_wamp_error or "WAMP 端口未监听"
    extra = ""
    if enabled is True and not http_hits:
        extra = (
            " Wwise 用户偏好里 WAAPI 已打开，但本机没有可用的 WAMP/HTTP 服务；"
            "请重启 Wwise 后再连。"
        )
    return (
        f"无法连接 WAAPI（{detail}）。"
        f"已探测 WAMP {host}:{wamp} 与 HTTP {host}:{http}；"
        f"用户偏好 EnableWaapi={enabled_text}。"
        f"{extra}"
        "请确认 Wwise 已启动、工程已打开，并在 Project > User Preferences 启用 WAAPI。"
    )


def _unique_ports(ports: Iterable[int]) -> list[int]:
    seen: set[int] = set()
    result: list[int] = []
    for port in ports:
        try:
            value = int(port)
        except (TypeError, ValueError):
            continue
        if value <= 0 or value > 65535 or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _wwise_pids() -> set[str]:
    if os.name != "nt":
        return set()
    try:
        output = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq Wwise.exe", "/FO", "CSV", "/NH"],
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
    except Exception:
        return set()
    pids: set[str] = set()
    for line in (output or "").splitlines():
        parts = [part.strip().strip('"') for part in line.split(",")]
        if len(parts) >= 2 and parts[0].lower() == "wwise.exe" and parts[1].isdigit():
            pids.add(parts[1])
    return pids


def _xml_int(text: str, name: str, default: int) -> int:
    match = re.search(
        rf'<Property Name="{name}" Type="[^"]+" Value="([^"]*)"',
        text,
    )
    if not match:
        return default
    try:
        return int(match.group(1))
    except ValueError:
        return default


def _xml_bool(text: str, name: str) -> Optional[bool]:
    match = re.search(
        rf'<Property Name="{name}" Type="[^"]+" Value="([^"]*)"',
        text,
    )
    if not match:
        return None
    return match.group(1).strip().lower() in {"true", "1", "yes"}
