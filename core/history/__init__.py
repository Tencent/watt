# -*- coding: utf-8 -*-
"""Operation history: persistent JSONL log of tool runs and shell events."""
from __future__ import annotations

import threading
from typing import Any, Optional

from .store import HistoryStore, sanitize_params

__all__ = [
    "HistoryStore",
    "get_history_store",
    "record_operation",
    "sanitize_params",
]

_store: Optional[HistoryStore] = None
_store_lock = threading.Lock()


def get_history_store() -> HistoryStore:
    """Return the process-wide history store (user-data ``history/`` dir)."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = HistoryStore()
    return _store


def record_operation(**fields: Any) -> dict[str, Any]:
    """Append one operation record and return the stored object (with id/ts)."""
    return get_history_store().append(fields)
