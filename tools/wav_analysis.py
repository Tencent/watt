"""Reuse stable WAV measurements across Sound references and WATT processes."""
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import time

from watt.core.app_paths import get_cache_dir
from watt.core.cache_budget import (
    DEFAULT_WAV_CACHE_MAX_BYTES,
    DEFAULT_WAV_CACHE_MAX_ROWS,
    configure_new_sqlite,
    enforce_table_budget,
)


# Only raw measurements are cached. Threshold and channel rules run on every scan.
_ALGORITHMS = {"channels": "channels-v1", "rms": "mono-mean-f64-dbfs-v1"}


def _change_time(stream, info):
    if os.name != "nt":
        return info.st_ctime_ns
    # Windows st_ctime is creation time. NTFS ChangeTime also changes when
    # a tool overwrites the audio and restores its old last-write timestamp.
    import ctypes
    import msvcrt

    basic = (ctypes.c_int64 * 5)()  # FILE_BASIC_INFO, four LARGE_INTEGERs and attributes
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
    if ctypes.windll.kernel32.GetFileInformationByHandleEx(handle, 0, basic, ctypes.sizeof(basic)) and basic[3]:
        return (basic[3] - 116444736000000000) * 100  # 1601 ticks to Unix nanoseconds
    return 0


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _version(path, cancelled, *, force_digest=False):
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        identity = (info.st_dev, info.st_ino) if info.st_ino else os.path.normcase(str(path.resolve()))
        change = _change_time(stream, info)
        checksum = None
        if (force_digest or not info.st_ino or not change or change % 1_000_000_000 == 0
                or info.st_size <= 65536 or abs(time.time_ns() - change) < 20_000_000):
            # Some filesystems have coarse clocks. Two edits on the current
            # clock tick can be indistinguishable even with a real change time.
            digest = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                if cancelled():
                    raise InterruptedError("Operation cancelled.")
                digest.update(block)
            checksum = digest.hexdigest()
        return identity, info.st_size, info.st_mtime_ns, change, checksum


def _valid(metric, value):
    if metric == "loudness":
        from .check_loudness.metrics import cacheable
        return cacheable(value)
    if metric == "channels":
        return type(value) is int and value > 0
    return type(value) in (float, int) and math.isfinite(value) and value <= 0


def _restore(metric, value):
    if metric == "loudness":
        # Keep immutable text in both caches. Each caller can safely add
        # per-Sound fields without changing another Sound's measurement.
        if not isinstance(value, str) or len(value) > 2048:
            return None
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value if _valid(metric, value) else None


class WavMeasurements:
    """The cache cannot authorize conversion. Conversion validates the actual WAV separately."""

    def __init__(self, metric, measure, cancelled):
        import numpy as np
        import soundfile as sf

        self.metric = metric
        if metric == "loudness":
            # Lazy import: check_loudness's tool also imports wav_analysis.
            from .check_loudness.metrics import ALGORITHM as algorithm
        else:
            algorithm = _ALGORITHMS[metric]
        self.algorithm = (algorithm, sf.__version__, sf.__libsndfile_version__, np.__version__)
        self.measure = measure
        self.cancelled = cancelled
        self.stats = {"analyzed": 0, "disk_hits": 0, "memory_hits": 0, "failed": 0}
        self.memory = {}
        self.pending = {}
        self.db = None

    def _disable(self):
        self.stats["memory_fallback"] = True
        if self.db is not None:
            self.db.close()
            self.db = None

    def _lookup(self, key, fingerprint):
        if self.stats.get("memory_fallback"):
            return None
        try:
            if self.db is None:
                path = get_cache_dir() / "wav-analysis-v1.sqlite3"
                if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
                    raise OSError("Aliased cache path")
                self.db = sqlite3.connect(path, timeout=0.1)
                self.db.execute("PRAGMA trusted_schema=OFF")
                configure_new_sqlite(self.db)
                self.db.execute("""CREATE TABLE IF NOT EXISTS measurements (
                    id TEXT PRIMARY KEY, fingerprint TEXT, content TEXT, value, checksum TEXT)""")
            row = self.db.execute("SELECT content,value,checksum FROM measurements WHERE id=? AND fingerprint=?",
                                  (key, fingerprint)).fetchone()
            if row and _digest(fingerprint + repr(row[:2])) == row[2]:
                return row[:2]
        except (OSError, sqlite3.Error):
            self._disable()
        return None

    def get(self, filename):
        path = Path(filename)
        try:
            version = _version(path, self.cancelled)
            metadata, content = version[:-1], version[-1]
            key = _digest(repr((version[0], self.metric)))
            fingerprint = _digest(repr((metadata, self.algorithm)))
            local = fingerprint in self.memory
            previous = self.memory[fingerprint] if local else self._lookup(key, fingerprint)
            if previous and previous[0] is not None and content is None:
                # Recheck the digest once after leaving the coarse-clock window.
                actual = _version(path, self.cancelled, force_digest=True)
                previous = previous if actual[:-1] == metadata and actual[-1] == previous[0] else None
            elif previous and previous[0] != content:
                previous = None
            value = _restore(self.metric, previous[1]) if previous else None
            if value is not None:
                self.stats["memory_hits" if local else "disk_hits"] += 1
                stored = previous[1]
            else:
                self.stats["analyzed"] += 1
                value = self.measure(filename)
                if self.cancelled():
                    raise InterruptedError("Operation cancelled.")
                if (not _valid(self.metric, value)
                        or _version(path, self.cancelled, force_digest=version[-1] is not None) != version):
                    self.stats["failed"] += 1
                    return None
                stored = json.dumps(value, sort_keys=True, allow_nan=False) if self.metric == "loudness" else value
            pair = (content, stored)
            if self.db is not None and previous != pair:
                self.pending[key] = (key, fingerprint, *pair, _digest(fingerprint + repr(pair)))
            self.memory[fingerprint] = pair
            return value
        except InterruptedError:
            raise
        except (OSError, ValueError):
            self.stats["failed"] += 1
            return None

    def close(self):
        if self.db is None:
            return
        try:
            # No writer lock while scanning audio or waiting for WAAPI.
            if self.pending and not self.cancelled():
                self.db.executemany("INSERT OR REPLACE INTO measurements VALUES (?,?,?,?,?)", self.pending.values())
                self.db.commit()
                enforce_table_budget(
                    self.db,
                    "measurements",
                    max_rows=DEFAULT_WAV_CACHE_MAX_ROWS,
                    max_bytes=DEFAULT_WAV_CACHE_MAX_BYTES,
                )
        except sqlite3.Error:
            self.stats["memory_fallback"] = True
        finally:
            self.db.close()
            self.db = None
