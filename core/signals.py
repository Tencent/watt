# -*- coding: utf-8 -*-
"""
Minimal synchronous signal/slot implementation.

Provides the small signal surface used by the WebView/Agent runtime:

    class Foo:
        finished = Signal(bool, str)

    foo = Foo()
    foo.finished.connect(slot)
    foo.finished.emit(True, "done")
    foo.finished.disconnect(slot)

Semantics:
- Delivery is always a synchronous direct call in the emitter's thread;
  the WebView UI receives updates via runtime.push_event instead.
- ``connect()`` accepts and ignores an optional second positional argument
  for compatibility with existing call sites.
- ``emit()`` is suppressed when the owner object sets ``_signals_blocked``
  to True.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, List


class _BoundSignal:
    """Per-instance bound signal holding the connected slots."""

    __slots__ = ("_owner", "_slots", "_lock")

    def __init__(self, owner: Any):
        self._owner = owner
        self._slots: List[Callable] = []
        self._lock = threading.Lock()

    def connect(self, slot: Callable, _connection_type: Any = None) -> None:
        if not callable(slot):
            raise TypeError(f"connect() expected a callable, got {type(slot)!r}")
        with self._lock:
            if slot not in self._slots:
                self._slots.append(slot)

    def disconnect(self, slot: Callable) -> None:
        with self._lock:
            try:
                self._slots.remove(slot)
            except ValueError:
                pass

    def emit(self, *args: Any) -> None:
        if getattr(self._owner, "_signals_blocked", False):
            return
        with self._lock:
            slots = list(self._slots)
        for slot in slots:
            slot(*args)


class Signal:
    """Descriptor declaring a signal as a class attribute.

    The constructor accepts (and ignores) the declared argument types,
    using the ``Signal(type, ...)`` declaration style.
    """

    def __init__(self, *types: Any, **kwargs: Any):
        self._name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    def __get__(self, instance: Any, owner: type = None) -> _BoundSignal:
        if instance is None:
            return self
        key = f"__signal_{self._name}"
        bound = instance.__dict__.get(key)
        if bound is None:
            bound = _BoundSignal(instance)
            instance.__dict__[key] = bound
        return bound
