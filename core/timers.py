# -*- coding: utf-8 -*-
"""
Threading-based timers for the WebView/Agent runtime.

- Single-shot: use ``threading.Timer`` directly (start/cancel).
- Repeating: ``RepeatingTimer(interval_ms, callback)`` with start/stop and
  an ``interval()`` accessor.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

_logger = logging.getLogger(__name__)


class RepeatingTimer:
    """A repeating timer backed by a daemon thread.

    The callback fires every ``interval_ms`` milliseconds until ``stop()``
    is called. Callback exceptions are logged and do not stop the timer.
    """

    def __init__(self, interval_ms: int, callback: Callable[[], None]):
        self._interval_ms = int(interval_ms)
        self._callback = callback
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._stop_event.set()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start firing (no-op if already actively running)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set():
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                daemon=True,
                name="WATTRepeatingTimer",
            )
            self._thread.start()

    def _run(self, stop_event: threading.Event) -> None:
        interval_s = self._interval_ms / 1000.0
        while not stop_event.wait(interval_s):
            try:
                self._callback()
            except Exception:
                _logger.exception("RepeatingTimer callback raised")

    def stop(self) -> None:
        """Stop firing. Returns immediately (does not join the thread)."""
        with self._lock:
            self._stop_event.set()

    def interval(self) -> int:
        """Return the interval in milliseconds (QTimer-compatible)."""
        return self._interval_ms

    def is_running(self) -> bool:
        with self._lock:
            return (
                self._thread is not None
                and self._thread.is_alive()
                and not self._stop_event.is_set()
            )
