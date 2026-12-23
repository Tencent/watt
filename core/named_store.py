# -*- coding: utf-8 -*-
"""JSON-backed store of named items.

Persists items as a JSON list of dicts produced by ``to_dict``. When
``list_key`` is set, the file is an object wrapping that list
(e.g. ``{"snapshots": [...]}``) so existing on-disk formats stay compatible.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar, Union

T = TypeVar("T")
PathLike = Union[str, Path]


class NamedStore:
    """Named item store with load/save/names/get/put/delete/all."""

    def __init__(
        self,
        path: PathLike,
        *,
        to_dict: Callable[[T], dict],
        from_dict: Callable[[dict], T],
        name_of: Optional[Callable[[T], str]] = None,
        list_key: Optional[str] = None,
    ):
        self.path = Path(path)
        self._to_dict = to_dict
        self._from_dict = from_dict
        self._name_of = name_of or (lambda item: str(getattr(item, "name")))
        self._list_key = list_key
        self._lock = threading.RLock()
        self._items: Dict[str, T] = {}
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                if not self.path.exists():
                    self._items = {}
                    return
                data = json.loads(self.path.read_text(encoding="utf-8"))
                raw = self._extract_list(data)
                items: Dict[str, T] = {}
                for entry in raw:
                    if not isinstance(entry, dict):
                        continue
                    obj = self._from_dict(entry)
                    items[self._name_of(obj)] = obj
                self._items = items
            except OSError:
                if not self._items:
                    self._items = {}
            except Exception:
                self._items = {}

    def save(self) -> None:
        with self._lock:
            tmp: Optional[Path] = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                payload: Any = [self._to_dict(item) for item in self._items.values()]
                if self._list_key:
                    payload = {self._list_key: payload}
                text = json.dumps(payload, indent=2, ensure_ascii=False)
                tmp = self.path.parent / f".{self.path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                with tmp.open("w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                tmp.replace(self.path)
            except Exception:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass

    def names(self) -> List[str]:
        return list(self._items.keys())

    def get(self, name: str) -> Optional[T]:
        return self._items.get(name)

    def put(self, item: T) -> None:
        self._items[self._name_of(item)] = item
        self.save()

    def delete(self, name: str) -> None:
        self._items.pop(name, None)
        self.save()

    def all(self) -> List[T]:
        return list(self._items.values())

    def _extract_list(self, data: Any) -> List[Any]:
        if self._list_key:
            if isinstance(data, dict):
                raw = data.get(self._list_key, [])
                return raw if isinstance(raw, list) else []
            return []
        return data if isinstance(data, list) else []
