# -*- coding: utf-8 -*-
"""JSONL-backed operation history store."""
from __future__ import annotations

import csv
import json
import logging
import math
import os
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional, Union

from watt.core.app_paths import get_user_data_dir

_log = logging.getLogger(__name__)
PathLike = Union[str, Path]

_SENSITIVE_KEY_PARTS = ("key", "token", "secret", "webhook", "url")
_CSV_COLUMNS = (
    "id",
    "time",
    "kind",
    "tool_id",
    "tool_name",
    "project",
    "status",
    "elapsed",
    "message",
)
_QUERY_KEYS = (
    "kind",
    "tool_id",
    "status",
    "since_ts",
    "until_ts",
    "search",
    "page",
    "page_size",
)
LOG_TEXT_CAP = 20000
MAX_LOG_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_RECORDS = 5000
DEFAULT_PRUNE_EVERY = 50
_ORPHAN_LOG_GRACE_SECONDS = 60.0


def sanitize_params(params: Any) -> dict[str, Any]:
    """Return a copy of *params* with sensitive values replaced by ``***``."""
    if not isinstance(params, dict):
        return {}
    out: dict[str, Any] = {}
    for raw_key, value in params.items():
        key = str(raw_key)
        lowered = key.lower()
        if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
            out[key] = "***"
        elif isinstance(value, dict):
            out[key] = sanitize_params(value)
        elif isinstance(value, list):
            out[key] = [
                sanitize_params(item) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            out[key] = value
    return out


def make_record_id(when: Optional[datetime] = None) -> str:
    """Build a ``YYYYMMDD-HHMMSS-ffff`` id in local time."""
    stamp = (when or datetime.now()).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(2)}"


class HistoryClearError(OSError):
    """An explicit clear failed. Report only index records actually removed."""

    def __init__(self, message: str, *, cleared: int = 0):
        super().__init__(message)
        self.cleared = cleared


class HistoryStore:
    """Append-only operation log under the user data directory.

    ``append`` never raises: history must not fail a tool run. ``export_csv``
    does raise so the API layer can surface IO errors.
    """

    def __init__(
        self,
        base_dir: Optional[PathLike] = None,
        *,
        max_records: int = DEFAULT_MAX_RECORDS,
        prune_every: int = DEFAULT_PRUNE_EVERY,
    ) -> None:
        if base_dir is None:
            base_dir = get_user_data_dir() / "history"
        self.base_dir = Path(base_dir)
        self.path = self.base_dir / "operations.jsonl"
        self.logs_dir = self.base_dir / "logs"
        self.max_records = max(1, int(max_records))
        self.prune_every = max(1, int(prune_every))
        self._lock = threading.Lock()
        self._append_count = 0

    @staticmethod
    def make_id() -> str:
        """Return a new record id (local time + 4 hex digits)."""
        return make_record_id()

    @staticmethod
    def sanitize_params(params: Any) -> dict[str, Any]:
        """Redact sensitive keys in a params dict."""
        return sanitize_params(params)

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        """Append one record, assigning ``id`` / ``ts`` when absent.

        Never raises. On IO failure the normalized record is still returned.
        """
        try:
            out = self._normalize(record)
        except Exception:
            _log.warning("History record could not be normalized", exc_info=True)
            return dict(record) if isinstance(record, dict) else {}
        try:
            with self._lock:
                self._ensure_dir(self.base_dir)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
                self._append_count += 1
                if self._append_count == 1 or self._append_count % self.prune_every == 0:
                    self._prune_unlocked()
        except Exception:
            # History is optional. A storage failure must not change the tool outcome.
            _log.warning("History append or retention failed", exc_info=True)
        return out

    def write_log(self, record_id: str, lines: list[str]) -> str:
        """Write ``logs/<id>.log`` (capped at MAX_LOG_FILE_BYTES) and return its relative path."""
        rid = str(record_id or "").strip()
        if not rid or Path(rid).name != rid:
            return ""
        rel = f"logs/{rid}.log"
        try:
            with self._lock:
                self._ensure_dir(self.logs_dir)
                text = "\n".join(str(line) for line in (lines or []))
                raw = text.encode("utf-8", errors="replace")
                if len(raw) > MAX_LOG_FILE_BYTES:
                    suffix = "\n... [truncated] ...\n".encode("utf-8")
                    raw = raw[: MAX_LOG_FILE_BYTES - len(suffix)] + suffix
                target = self.logs_dir / f"{rid}.log"
                tmp = self.logs_dir / f".{rid}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                tmp.write_bytes(raw)
                tmp.replace(target)
            return rel
        except Exception:
            return ""

    def query(
        self,
        kind: Optional[str] = None,
        tool_id: Optional[str] = None,
        status: Optional[str] = None,
        since_ts: Optional[float] = None,
        until_ts: Optional[float] = None,
        search: Optional[str] = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        """Return a newest-first page of records matching the filters."""
        try:
            page = max(1, int(page or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            page_size = max(1, int(page_size or 50))
        except (TypeError, ValueError):
            page_size = 50
        try:
            with self._lock:
                records = self._read_all_unlocked()
            records = self._apply_filters(
                records,
                kind=kind,
                tool_id=tool_id,
                status=status,
                since_ts=since_ts,
                until_ts=until_ts,
                search=search,
            )
            indexed = list(enumerate(records))
            indexed.sort(
                key=lambda pair: (float(pair[1].get("ts") or 0), pair[0]),
                reverse=True,
            )
            records = [rec for _, rec in indexed]
            total = len(records)
            pages = math.ceil(total / page_size) if total else 0
            start = (page - 1) * page_size
            items = records[start : start + page_size]
            return {"total": total, "page": page, "pages": pages, "items": items}
        except Exception:
            return {"total": 0, "page": page, "pages": 0, "items": []}

    def get(self, record_id: str) -> Optional[dict[str, Any]]:
        """Return the full record, attaching capped log text when present."""
        rid = str(record_id or "").strip()
        if not rid:
            return None
        try:
            with self._lock:
                for rec in self._read_all_unlocked():
                    if str(rec.get("id") or "") != rid:
                        continue
                    item = dict(rec)
                    self._attach_log_unlocked(item)
                    return item
        except Exception:
            return None
        return None

    def clear(self) -> int:
        """Clear the index first. Leave its logs intact on an index failure."""
        with self._lock:
            try:
                records = self._read_all_unlocked(strict=True)
                logs = self._logs_for_clear()
                self._unlink_checked(self.path)
            except (OSError, UnicodeError) as exc:
                raise HistoryClearError(str(exc)) from exc

            failures = []
            for path in logs:
                try:
                    self._unlink_checked(path)
                except OSError as exc:
                    failures.append(str(exc))
            if failures:
                raise HistoryClearError(
                    f"Cleared {len(records)} records, but could not remove {len(failures)} log(s). {failures[0]}",
                    cleared=len(records),
                )
            return len(records)

    def _logs_for_clear(self) -> list[Path]:
        if self.logs_dir.resolve() != self.base_dir.resolve() / self.logs_dir.name:
            raise OSError("History log directory is redirected")
        try:
            with os.scandir(self.logs_dir) as entries:
                return [Path(entry.path) for entry in entries
                        if entry.name.endswith(".log") and entry.is_file(follow_symlinks=False)]
        except FileNotFoundError:
            return []

    @staticmethod
    def _unlink_checked(path: Path) -> None:
        path.unlink(missing_ok=True)
        try:
            path.lstat()
        except FileNotFoundError:
            return
        raise OSError(f"History file is still present after deletion: {path.name}")

    def stats(self) -> dict[str, Any]:
        """Aggregate counts for the history overview."""
        empty = {
            "total": 0,
            "today": 0,
            "failures": 0,
            "success_rate": 0.0,
            "by_tool": [],
            "by_kind": {},
        }
        try:
            with self._lock:
                records = self._read_all_unlocked()
        except Exception:
            return empty
        try:
            today_start = datetime.now().replace(
                hour=0, minute=0, second=0, microsecond=0
            ).timestamp()
            by_kind: dict[str, int] = {}
            tool_counts: dict[str, dict[str, Any]] = {}
            failures = 0
            tool_runs = 0
            tool_success = 0
            today = 0
            for rec in records:
                kind = str(rec.get("kind") or "")
                by_kind[kind] = by_kind.get(kind, 0) + 1
                try:
                    ts = float(rec.get("ts") or 0)
                except (TypeError, ValueError):
                    ts = 0.0
                if ts >= today_start:
                    today += 1
                if rec.get("status") == "failed":
                    failures += 1
                if kind == "tool_run":
                    tool_runs += 1
                    if rec.get("status") == "success":
                        tool_success += 1
                tool_id = str(rec.get("tool_id") or "")
                if tool_id:
                    bucket = tool_counts.setdefault(
                        tool_id,
                        {"tool_id": tool_id, "tool_name": str(rec.get("tool_name") or ""), "count": 0},
                    )
                    bucket["count"] += 1
                    name = str(rec.get("tool_name") or "")
                    if name:
                        bucket["tool_name"] = name
            by_tool = sorted(
                tool_counts.values(),
                key=lambda item: (-int(item["count"]), str(item["tool_id"])),
            )
            rate = (float(tool_success) / float(tool_runs)) if tool_runs else 0.0
            return {
                "total": len(records),
                "today": today,
                "failures": failures,
                "success_rate": rate,
                "by_tool": by_tool,
                "by_kind": by_kind,
            }
        except Exception:
            return empty

    def export_csv(
        self,
        path: PathLike,
        records: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        """Write utf-8-sig CSV. Raises on IO errors.

        When *records* is omitted, every stored record is exported (newest first).
        """
        if records is None:
            with self._lock:
                records = self._read_all_unlocked()
            records = sorted(records, key=lambda rec: float(rec.get("ts") or 0), reverse=True)
        dest = Path(path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(_CSV_COLUMNS)
            for rec in records:
                writer.writerow([_csv_cell(rec, column) for column in _CSV_COLUMNS])

    def _normalize(self, record: Optional[dict[str, Any]]) -> dict[str, Any]:
        out = dict(record or {})
        if not out.get("id"):
            out["id"] = make_record_id()
        if out.get("ts") is None:
            out["ts"] = datetime.now().timestamp()
        out["params"] = sanitize_params(out.get("params"))
        extra = out.get("extra")
        out["extra"] = dict(extra) if isinstance(extra, dict) else {}
        return out

    def _read_all_unlocked(self, *, strict: bool = False) -> list[dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, UnicodeError):
            if strict:
                raise
            return []
        items: list[dict[str, Any]] = []
        for line in text.splitlines():
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict):
                items.append(obj)
        return items

    def _apply_filters(
        self,
        records: list[dict[str, Any]],
        *,
        kind: Optional[str],
        tool_id: Optional[str],
        status: Optional[str],
        since_ts: Optional[float],
        until_ts: Optional[float],
        search: Optional[str],
    ) -> list[dict[str, Any]]:
        if kind:
            records = [rec for rec in records if rec.get("kind") == kind]
        if tool_id:
            records = [rec for rec in records if rec.get("tool_id") == tool_id]
        if status:
            records = [rec for rec in records if rec.get("status") == status]
        if since_ts is not None and since_ts != "":
            try:
                since = float(since_ts)
                records = [rec for rec in records if float(rec.get("ts") or 0) >= since]
            except (TypeError, ValueError):
                pass
        if until_ts is not None and until_ts != "":
            try:
                until = float(until_ts)
                records = [rec for rec in records if float(rec.get("ts") or 0) <= until]
            except (TypeError, ValueError):
                pass
        needle = str(search or "").strip().casefold()
        if needle:
            def _hit(rec: dict[str, Any]) -> bool:
                blob = " ".join(
                    str(rec.get(key) or "")
                    for key in ("tool_name", "tool_id", "message", "project")
                )
                return needle in blob.casefold()

            records = [rec for rec in records if _hit(rec)]
        return records

    def _prune_unlocked(self) -> None:
        # An unreadable index is not evidence that the directory is orphaned.
        records = self._read_all_unlocked(strict=True)
        dropped = []
        if len(records) > self.max_records:
            records.sort(key=lambda rec: float(rec.get("ts") or 0))
            dropped, records = records[:-self.max_records], records[-self.max_records:]
            self._rewrite_unlocked(records)
        if not self.logs_dir.is_dir():
            return
        logs = self._logs_for_clear()
        referenced = self._referenced_logs(records)
        expired = self._referenced_logs(dropped)
        cutoff = time.time() - _ORPHAN_LOG_GRACE_SECONDS
        for path in logs:
            try:
                resolved = path.resolve()
                if resolved in referenced:
                    continue
                if resolved in expired or path.lstat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                _log.warning("Could not prune a history log", exc_info=True)

    def _referenced_logs(self, records: Iterable[dict[str, Any]]) -> set[Path]:
        paths: set[Path] = set()
        logs_root = self.logs_dir.resolve()
        for rec in records:
            rid = str(rec.get("id") or "").strip()
            if rid and Path(rid).name == rid:
                paths.add(logs_root / f"{rid}.log")
            rel = str(rec.get("log_file") or "").strip()
            if rel:
                resolved = self._resolve_contained_log(rel)
                if resolved is not None:
                    paths.add(resolved)
        return paths

    def _rewrite_unlocked(self, records: Iterable[dict[str, Any]]) -> None:
        self._ensure_dir(self.base_dir)
        tmp = self.base_dir / f".operations.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        try:
            with tmp.open("w", encoding="utf-8") as handle:
                for rec in records:
                    handle.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(self.path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _resolve_contained_log(self, rel_or_path: str) -> Optional[Path]:
        raw = str(rel_or_path or "").strip()
        if not raw:
            return None
        candidate = Path(raw)
        if candidate.is_absolute():
            return None
        try:
            logs_root = self.logs_dir.resolve()
            resolved = (self.base_dir / candidate).resolve()
            if resolved.is_relative_to(logs_root):
                return resolved
        except OSError:
            return None
        return None

    def _attach_log_unlocked(self, item: dict[str, Any]) -> None:
        rel = str(item.get("log_file") or "").strip()
        if not rel:
            rid = str(item.get("id") or "").strip()
            if not rid or Path(rid).name != rid:
                return
            rel = f"logs/{rid}.log"
        path = self._resolve_contained_log(rel)
        if path is None or not path.is_file():
            return
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return
        truncated = len(text) > LOG_TEXT_CAP
        item["log"] = text[:LOG_TEXT_CAP] if truncated else text
        item["log_truncated"] = truncated

    @staticmethod
    def _ensure_dir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)


def _csv_cell(rec: dict[str, Any], column: str) -> str:
    if column == "time":
        try:
            return datetime.fromtimestamp(float(rec.get("ts"))).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError, OverflowError):
            return ""
    value = rec.get(column)
    if value is None:
        return ""
    return str(value)


def filter_query_kwargs(raw: Any) -> dict[str, Any]:
    """Pick known ``query`` arguments out of a parsed filter object."""
    if not isinstance(raw, dict):
        return {}
    return {key: raw[key] for key in _QUERY_KEYS if key in raw}
