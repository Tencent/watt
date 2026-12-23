# -*- coding: utf-8 -*-
"""HTTP POST client for Wwise Authoring API.

Wwise exposes two WAAPI transports: WAMP (default 8080) and HTTP POST
(default 8090). Wwise 2017 may start only the HTTP server. The official
``WaapiClient`` speaks WAMP only and will hang if pointed at the HTTP port.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Optional

from waapi import CannotConnectToWaapiException


class HttpWaapiError(RuntimeError):
    """WAAPI application error returned over HTTP."""

    def __init__(self, uri: str = "", message: str = "", details: Optional[dict] = None):
        self.uri = uri or ""
        self.message = message or ""
        self.details = details or {}
        text = f"{self.uri}: {self.message}".strip(": ")
        super().__init__(text or "WAAPI HTTP request failed")


class HttpWaapiClient:
    """Minimal WaapiClient-compatible wrapper around HTTP POST ``/waapi``."""

    transport = "http"

    def __init__(
        self,
        url: str = "http://127.0.0.1:8090/waapi",
        timeout: float = 10.0,
        verify: bool = True,
    ):
        self._url = url
        self._timeout = float(timeout)
        self._connected = True
        if verify:
            info = self.call("ak.wwise.core.getInfo")
            if not isinstance(info, dict) or not info:
                self._connected = False
                raise CannotConnectToWaapiException(f"Could not connect to {url}")

    def is_connected(self) -> bool:
        return self._connected

    def disconnect(self) -> bool:
        was_connected = self._connected
        self._connected = False
        return was_connected

    def subscribe(self, *_args, **_kwargs):
        raise RuntimeError("HTTP WAAPI does not support subscriptions")

    def call(self, uri: str, *args, **kwargs) -> Optional[dict]:
        if not self._connected:
            raise ConnectionError("WAAPI HTTP client is disconnected")

        payload_args, options, timeout = _merge_call_args(args, kwargs)
        body = {"uri": uri, "args": payload_args or {}, "options": options or {}}
        request = urllib.request.Request(
            self._url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self._timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise _http_error_to_exception(exc) from exc
        except urllib.error.URLError as exc:
            self._connected = False
            raise ConnectionError(f"WAAPI HTTP connection lost: {exc}") from exc
        except TimeoutError as exc:
            raise ConnectionError(f"WAAPI HTTP request timed out: {exc}") from exc

        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid WAAPI HTTP response: {exc}") from exc
        return parsed if isinstance(parsed, dict) else {"result": parsed}


def _merge_call_args(args: tuple, kwargs: dict) -> tuple[dict, Optional[dict], Optional[float]]:
    """Match WaapiClient.call: one dict positional arg is merged into kwargs."""
    merged: dict[str, Any] = {}
    if args and isinstance(args[0], dict):
        merged.update(args[0])
    merged.update(kwargs)
    timeout = merged.pop("timeout", None)
    options = merged.pop("options", None)
    if options is not None and not isinstance(options, dict):
        options = None
    try:
        timeout_value = float(timeout) if timeout is not None else None
    except (TypeError, ValueError):
        timeout_value = None
    return merged, options, timeout_value


def _http_error_to_exception(exc: urllib.error.HTTPError) -> Exception:
    raw = b""
    try:
        raw = exc.read() or b""
    except Exception:
        raw = b""
    payload: dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict):
                payload = parsed
        except Exception:
            payload = {}
    uri = str(payload.get("uri") or "")
    message = str(payload.get("message") or raw.decode("utf-8", errors="replace") or exc.reason)
    if uri or message:
        return HttpWaapiError(uri, message, payload.get("details") if isinstance(payload.get("details"), dict) else {})
    return ConnectionError(f"WAAPI HTTP error {exc.code}")
