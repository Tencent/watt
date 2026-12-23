# -*- coding: utf-8 -*-
"""把任意 WAAPI 客户端包一层，使每次 call 都经过版本适配。

WAMP 的 ``WaapiClient`` 和 HTTP 客户端都会从这里出去。版本还没从
``getInfo`` 解析出来时原样转发，避免握手阶段被误降级。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import logging
import threading
from typing import Any, Callable, Optional

from .procedures import (
    READ_ONLY_PROCEDURES, AdaptedCall, WaapiPreparationError, adapt_call,
    call_with_alias_fallback, check_property_version, invoke_client,
)
from .response import normalize_response_object
from .version import WwiseVersion, parse_version


_log = logging.getLogger(__name__)

UNKNOWN_OBJECT_URIS = frozenset({
    "ak.wwise.query.unknown_object", "ak.wwise.unknown_object", "ak.wwise.object_not_found",
})
_report_unknown_object = ContextVar("waapi_report_unknown_object", default=False)


@contextmanager
def report_unknown_objects():
    """Opt a synchronous lookup into precise WAMP errors without changing other callers."""
    token = _report_unknown_object.set(True)
    try:
        yield
    finally:
        _report_unknown_object.reset(token)


def should_report_unknown_object(procedure: str, error_uri: str) -> bool:
    return (_report_unknown_object.get() and procedure == "ak.wwise.core.object.get"
            and error_uri in UNKNOWN_OBJECT_URIS)


class CompatWaapiClient:
    """转发到内部客户端，并按当前 Wwise 版本改写调用与响应字段。"""

    def __init__(self, inner: Any, version_getter: Optional[Callable[[], Any]]):
        self._inner = inner
        self._version_getter = version_getter
        self._lock = threading.RLock()
        self._active: Optional[Callable[[], bool]] = None

    def scoped(self, active: Callable[[], bool]) -> CompatWaapiClient:
        """Share the SDK queue but limit this caller to the lifetime of its session."""
        client = CompatWaapiClient(self._inner, self._version_getter)
        client._lock = self._lock
        client._active = active
        return client

    @property
    def inner(self) -> Any:
        return self._inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def disconnect(self) -> Any:
        with self._lock:
            return self._inner.disconnect()

    def call(self, uri: str, *args: Any, **kwargs: Any) -> Any:
        payload, options, timeout = _split_call(args, kwargs)
        version, adapted = self.prepare_call(uri, payload, options)
        return self.call_prepared(version, adapted, payload, timeout)

    def prepare_call(self, uri: str, payload: dict, options: Optional[dict]) -> tuple[WwiseVersion, AdaptedCall]:
        """Prepare once so tools can cache the effective URI before sending."""
        version = parse_version(None)
        try:
            if self._version_getter is not None:
                version = parse_version(self._version_getter())
            if version.is_known:
                return version, adapt_call(version, uri, payload, options)
            check_property_version(uri, payload)
        except WaapiPreparationError:
            raise
        except Exception as exc:
            if uri not in READ_ONLY_PROCEDURES:
                raise WaapiPreparationError(
                    f"{uri} not sent. Wwise version adaptation failed ({type(exc).__name__})."
                ) from exc
            _log.warning("WAAPI read %s using original arguments after %s", uri, type(exc).__name__)
        return version, AdaptedCall(uri, payload, options or {})

    def call_prepared(self, version: WwiseVersion, adapted: AdaptedCall, original_args: dict,
                      timeout: Optional[float]) -> Any:
        def send(candidate):
            # The owner can retire this session while a call is waiting in the queue.
            if self._active is not None and not self._active():
                raise ConnectionError("WAAPI session closed")
            return invoke_client(self._inner, adapted.uri, candidate, adapted.options, timeout)

        with self._lock:
            result = call_with_alias_fallback(send, version, adapted.uri, original_args, adapted.args)
        if isinstance(result, dict):
            try:
                return normalize_response_object(result)
            except Exception:
                return result
        return result


def call_probe(client: Any, uri: str) -> Any:
    """Serialize probes with normal calls, but never substitute a fallback URI."""
    if isinstance(client, CompatWaapiClient):
        with client._lock:
            return client.inner.call(uri)
    return client.call(uri)


def _split_call(args: tuple, kwargs: dict) -> tuple[dict, Optional[dict], Optional[float]]:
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
