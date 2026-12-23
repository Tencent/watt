# -*- coding: utf-8 -*-
"""Transparent hard-budget governance for WATT's local SQLite caches.

All local caches under ``get_cache_dir()`` are strictly rebuildable acceleration
data (WWU indexes, WAV measurements, SVN WWU revision history). This module
keeps them self-bounded using OS file metadata and SQLite PRAGMAs so neither
users nor AI agents ever need to prune caches manually:

1. Ephemeral project paths (system temp directories, pytest temp roots, or
   ``WATT_WWU_CACHE=memory``) automatically stay in-memory instead of writing
   orphan ``wwu-index/*.sqlite3`` files to disk.
2. ``wwu-index/`` is enforced as a pure-metadata LRU pool (default: 14-day TTL,
   at most 8 project databases, hard 512 MB budget) using ``os.scandir`` without
   opening other SQLite files. Locked files held by another WATT process are
   safely skipped.
3. Fresh SQLite caches enable ``PRAGMA auto_vacuum = INCREMENTAL`` so deleted
   rows reclaim disk pages instead of leaving dead freelist bloat.
4. Shared single-file caches (``wav-analysis-v1.sqlite3``, ``wwu_history.sqlite3``)
   trim oldest-written rows when row count or byte ceilings are exceeded.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from typing import Any

from .app_paths import get_cache_dir

DEFAULT_INDEX_MAX_FILES = 8
DEFAULT_INDEX_MAX_BYTES = 512 * 1024 * 1024
DEFAULT_INDEX_MAX_AGE_SECONDS = 14 * 86400

DEFAULT_WAV_CACHE_MAX_BYTES = 32 * 1024 * 1024
DEFAULT_WAV_CACHE_MAX_ROWS = 50_000

DEFAULT_HISTORY_CACHE_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_HISTORY_CACHE_MAX_ROWS = 10_000

PRUNE_THROTTLE_SECONDS = 60.0

_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
_MANAGED_SINGLE_FILES = ("wav-analysis-v1.sqlite3", "wwu_history.sqlite3")
_DISABLE_ENV_VALUES = frozenset({"memory", "off", "0", "none", "false"})
_ENABLE_ENV_VALUES = frozenset({"disk", "on", "1", "true"})

_prune_lock = threading.Lock()
_last_prune_at: dict[str, float] = {}


def _norm_path(path: Path | str) -> Path:
    """Resolve and normalize case so containment checks are reliable on Windows."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(os.path.abspath(str(path)))
    return Path(os.path.normcase(str(resolved)))


def effective_index_max_bytes() -> int:
    """Return the effective byte ceiling for ``wwu-index/``."""
    raw = os.environ.get("WATT_CACHE_MAX_MB", "").strip()
    if raw:
        try:
            mb = int(raw)
            if mb > 0:
                return max(32, min(4096, mb)) * 1024 * 1024
        except ValueError:
            pass
    return DEFAULT_INDEX_MAX_BYTES


def cache_env_override() -> bool | None:
    """Return True to force in-memory, False to force disk, or None for auto."""
    raw = os.environ.get("WATT_WWU_CACHE", "").strip().lower()
    if raw in _DISABLE_ENV_VALUES:
        return True
    if raw in _ENABLE_ENV_VALUES:
        return False
    return None


def _temp_roots() -> tuple[Path, ...]:
    candidates: list[Path | str] = [tempfile.gettempdir()]
    for key in ("TEMP", "TMP", "TMPDIR"):
        value = os.environ.get(key)
        if value:
            candidates.append(value)
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(Path(local_app_data) / "Temp")
        candidates.append(Path.home() / "AppData" / "Local" / "Temp")
    else:
        candidates.extend(("/tmp", "/var/tmp"))

    roots: list[Path] = []
    seen: set[Path] = set()
    for item in candidates:
        norm = _norm_path(item)
        if norm not in seen:
            seen.add(norm)
            roots.append(norm)
    return tuple(roots)


def is_ephemeral_path(path: Path | str) -> bool:
    """Return True when *path* resides inside a system temp or pytest temporary root."""
    target = _norm_path(path)
    if any(part.startswith("pytest-of-") for part in target.parts):
        return True
    for root in _temp_roots():
        if target == root or target.is_relative_to(root):
            return True
    return False


def is_ephemeral_project_path(project_path: Path | str) -> bool:
    """Return True when *project_path* is ephemeral (or forced in-memory via env)."""
    override = cache_env_override()
    if override is not None:
        return override
    return is_ephemeral_path(project_path)


def should_use_memory_cache(project_path: Path | str, cache_dir: Path | str) -> bool:
    """Return True when *project_path* should stay in-memory instead of writing to *cache_dir*.

    Prevents ephemeral/temp project copies from polluting a persistent cache
    directory with orphan SQLite files, while still allowing disk caching when
    *cache_dir* itself is an isolated temporary directory (such as a pytest
    fixture cache).
    """
    override = cache_env_override()
    if override is not None:
        return override
    return is_ephemeral_path(project_path) and not is_ephemeral_path(cache_dir)


def touch_cache_file(path: Path) -> None:
    """Update OS mtime on *path* so LRU pruning reflects recent reads as well as writes."""
    try:
        os.utime(path, None)
    except OSError:
        pass


def _bundle_size(path: Path) -> int:
    total = 0
    for candidate in (path, *(path.with_name(path.name + suffix) for suffix in _SQLITE_SIDECARS)):
        try:
            total += candidate.stat().st_size
        except OSError:
            pass
    return total


def _remove_sqlite_bundle(path: Path) -> tuple[bool, int]:
    """Delete *path* and its SQLite sidecars. Returns ``(removed, freed_bytes)``."""
    try:
        main_size = path.stat().st_size
    except OSError:
        return False, 0

    try:
        path.unlink()
    except OSError:
        return False, 0

    freed = main_size
    for suffix in _SQLITE_SIDECARS:
        sidecar = path.with_name(path.name + suffix)
        try:
            size = sidecar.stat().st_size
            sidecar.unlink()
            freed += size
        except OSError:
            pass
    return True, freed


def prune_index_dir(
    directory: Path,
    *,
    protect: Path | None = None,
    max_files: int | None = None,
    max_bytes: int | None = None,
    max_age_seconds: float | None = None,
    now: float | None = None,
) -> dict[str, int]:
    """Prune ``*.sqlite3`` files in *directory* by TTL, file count, and byte budget.

    Uses only OS file metadata (``os.scandir`` / ``stat``) and never opens other
    SQLite databases. Locked files are skipped without raising.
    """
    limit_files = DEFAULT_INDEX_MAX_FILES if max_files is None else max(1, int(max_files))
    limit_bytes = effective_index_max_bytes() if max_bytes is None else max(0, int(max_bytes))
    limit_age = DEFAULT_INDEX_MAX_AGE_SECONDS if max_age_seconds is None else max(0.0, float(max_age_seconds))
    current_time = time.time() if now is None else float(now)
    protected = _norm_path(protect) if protect is not None else None

    entries: list[dict[str, Any]] = []
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if not entry.name.endswith(".sqlite3"):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                path = Path(entry.path)
                entries.append({
                    "path": path,
                    "norm": _norm_path(path),
                    "name": entry.name,
                    "mtime": stat.st_mtime,
                    "size": _bundle_size(path),
                })
    except OSError:
        return {
            "removed_files": 0,
            "freed_bytes": 0,
            "remaining_files": 0,
            "remaining_bytes": 0,
            "skipped_locked": 0,
        }

    removed_files = 0
    freed_bytes = 0
    skipped_locked = 0
    surviving: list[dict[str, Any]] = []

    # Pass 1: evict expired entries older than max_age_seconds (excluding protected).
    for item in entries:
        is_protected = protected is not None and item["norm"] == protected
        if not is_protected and (current_time - item["mtime"]) > limit_age:
            ok, freed = _remove_sqlite_bundle(item["path"])
            if ok:
                removed_files += 1
                freed_bytes += freed
                continue
            if item["path"].exists():
                skipped_locked += 1
                surviving.append(item)
            continue
        surviving.append(item)

    # Pass 2: evict oldest non-protected entries until both file-count and byte caps hold.
    surviving.sort(key=lambda item: (item["mtime"], item["name"]))
    total_bytes = sum(item["size"] for item in surviving)
    kept: list[dict[str, Any]] = []
    remaining_count = len(surviving)

    for item in surviving:
        is_protected = protected is not None and item["norm"] == protected
        over_budget = remaining_count > limit_files or total_bytes > limit_bytes
        if over_budget and not is_protected:
            ok, freed = _remove_sqlite_bundle(item["path"])
            if ok:
                removed_files += 1
                freed_bytes += freed
                remaining_count -= 1
                total_bytes -= item["size"]
                continue
            if item["path"].exists():
                skipped_locked += 1
                kept.append(item)
            else:
                remaining_count -= 1
                total_bytes -= item["size"]
            continue
        kept.append(item)

    return {
        "removed_files": removed_files,
        "freed_bytes": freed_bytes,
        "remaining_files": len(kept),
        "remaining_bytes": sum(item["size"] for item in kept),
        "skipped_locked": skipped_locked,
    }


def maybe_prune_index_dir(
    directory: Path,
    *,
    protect: Path | None = None,
    force: bool = False,
    throttle_seconds: float = PRUNE_THROTTLE_SECONDS,
) -> dict[str, int] | None:
    """Throttled wrapper around :func:`prune_index_dir` for hot open/close loops."""
    key = str(_norm_path(directory))
    now = time.monotonic()
    with _prune_lock:
        last = _last_prune_at.get(key)
        if not force and last is not None and (now - last) < throttle_seconds:
            return None
        _last_prune_at[key] = now
    return prune_index_dir(directory, protect=protect)


def configure_new_sqlite(db: sqlite3.Connection) -> None:
    """Enable incremental auto_vacuum on brand-new SQLite databases.

    Must be called outside an open transaction before any table is created.
    """
    if db.in_transaction:
        return
    row = db.execute("PRAGMA page_count").fetchone()
    if row and row[0] == 0:
        db.execute("PRAGMA auto_vacuum = INCREMENTAL")


def compact_sqlite_if_needed(
    db: sqlite3.Connection,
    *,
    freelist_ratio: float = 0.30,
    min_reclaim_bytes: int = 2 * 1024 * 1024,
    allow_full_vacuum: bool = True,
    full_vacuum_min_bytes: int = 16 * 1024 * 1024,
) -> bool:
    """Reclaim dead SQLite freelist pages when fragmentation exceeds thresholds.

    Must be called outside an open transaction (e.g. immediately after commit).
    """
    if db.in_transaction:
        return False
    try:
        page_count = int(db.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(db.execute("PRAGMA freelist_count").fetchone()[0])
        page_size = int(db.execute("PRAGMA page_size").fetchone()[0])
        auto_vacuum = int(db.execute("PRAGMA auto_vacuum").fetchone()[0])
        if page_count <= 0 or freelist_count <= 0:
            return False
        reclaimable = freelist_count * page_size
        ratio = freelist_count / page_count
        if auto_vacuum == 2 and (reclaimable >= min_reclaim_bytes or ratio >= freelist_ratio):
            db.execute("PRAGMA incremental_vacuum").fetchall()
            return True
        if allow_full_vacuum and auto_vacuum == 0 and reclaimable >= full_vacuum_min_bytes and ratio >= 0.35:
            db.execute("PRAGMA auto_vacuum = INCREMENTAL")
            db.execute("VACUUM")
            return True
    except sqlite3.Error:
        return False
    return False


def enforce_table_budget(
    db: sqlite3.Connection,
    table: str,
    *,
    max_rows: int,
    max_bytes: int,
    trim_fraction: float = 0.20,
) -> int:
    """Trim oldest-written rows (by ``rowid``) when a single-file cache exceeds caps.

    Must be called outside an open transaction. Returns the number of deleted rows.
    """
    if not table.isidentifier() or db.in_transaction:
        return 0
    limit_rows = max(1, int(max_rows))
    limit_bytes = max(4096, int(max_bytes))
    deleted = 0

    try:
        for _ in range(4):
            row_count = int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            page_count = int(db.execute("PRAGMA page_count").fetchone()[0])
            freelist_count = int(db.execute("PRAGMA freelist_count").fetchone()[0])
            page_size = int(db.execute("PRAGMA page_size").fetchone()[0])
            live_bytes = max(0, (page_count - freelist_count) * page_size)

            over_rows = row_count > limit_rows
            over_bytes = live_bytes > limit_bytes and row_count > 1
            if not over_rows and not over_bytes:
                break

            to_drop = 0
            if over_rows:
                target_rows = max(1, int(limit_rows * (1.0 - trim_fraction)))
                to_drop = max(to_drop, row_count - target_rows)
            if over_bytes:
                target_bytes = max(4096, int(limit_bytes * (1.0 - trim_fraction)))
                drop_ratio = max(trim_fraction, 1.0 - (target_bytes / live_bytes))
                to_drop = max(to_drop, max(1, int(row_count * drop_ratio)))
            to_drop = min(to_drop, max(1, row_count - 1))

            cursor = db.execute(
                f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} ORDER BY rowid ASC LIMIT ?)",
                (to_drop,),
            )
            db.commit()
            removed = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else to_drop
            deleted += removed
            if removed <= 0:
                break

            auto_vacuum = int(db.execute("PRAGMA auto_vacuum").fetchone()[0])
            if auto_vacuum == 2:
                db.execute("PRAGMA incremental_vacuum").fetchall()
            elif auto_vacuum == 0 and (page_count * page_size) > limit_bytes:
                db.execute("PRAGMA auto_vacuum = INCREMENTAL")
                db.execute("VACUUM")
    except sqlite3.Error:
        return deleted
    return deleted


def get_cache_usage(cache_root: Path | None = None) -> dict[str, Any]:
    """Summarize disk usage for WATT's managed rebuildable SQLite caches."""
    root = Path(cache_root) if cache_root is not None else get_cache_dir()
    wwu_dir = root / "wwu-index"

    wwu_bytes = 0
    wwu_files = 0
    try:
        with os.scandir(wwu_dir) as it:
            for entry in it:
                if not entry.name.endswith(".sqlite3"):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                wwu_files += 1
                wwu_bytes += _bundle_size(Path(entry.path))
    except OSError:
        pass

    wav_path = root / "wav-analysis-v1.sqlite3"
    wav_bytes = _bundle_size(wav_path) if wav_path.is_file() else 0
    history_path = root / "wwu_history.sqlite3"
    history_bytes = _bundle_size(history_path) if history_path.is_file() else 0

    single_files = int(wav_bytes > 0) + int(history_bytes > 0)
    total_bytes = wwu_bytes + wav_bytes + history_bytes
    total_files = wwu_files + single_files

    return {
        "ok": True,
        "cache_dir": str(root),
        "total_bytes": total_bytes,
        "file_count": total_files,
        "budget_bytes": effective_index_max_bytes(),
        "max_files": DEFAULT_INDEX_MAX_FILES,
        "ttl_days": DEFAULT_INDEX_MAX_AGE_SECONDS // 86400,
        "breakdown": {
            "wwu_index_bytes": wwu_bytes,
            "wwu_index_files": wwu_files,
            "wav_analysis_bytes": wav_bytes,
            "wwu_history_bytes": history_bytes,
        },
    }


def clear_cache_dir(cache_root: Path | None = None) -> dict[str, Any]:
    """Delete WATT's managed rebuildable SQLite caches, skipping locked files safely.

    Preserves non-cache runtime assets outside managed SQLite cache subdirectories.
    """
    root = Path(cache_root) if cache_root is not None else get_cache_dir()
    wwu_dir = root / "wwu-index"

    removed_files = 0
    freed_bytes = 0
    skipped_locked = 0

    targets: list[Path] = []
    try:
        with os.scandir(wwu_dir) as it:
            for entry in it:
                if not entry.name.endswith(".sqlite3"):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        targets.append(Path(entry.path))
                except OSError:
                    continue
    except OSError:
        pass

    for name in _MANAGED_SINGLE_FILES:
        candidate = root / name
        if candidate.is_file():
            targets.append(candidate)

    for path in targets:
        ok, freed = _remove_sqlite_bundle(path)
        if ok:
            removed_files += 1
            freed_bytes += freed
        elif path.exists():
            skipped_locked += 1

    return {
        "ok": True,
        "removed_files": removed_files,
        "freed_bytes": freed_bytes,
        "skipped_locked": skipped_locked,
        "usage": get_cache_usage(root),
    }
