# -*- coding: utf-8 -*-
"""Tests for transparent hard-budget SQLite cache governance."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from watt.core import cache_budget
from watt.core.vcs_revision import wwu_history
from watt.tools import wav_analysis, wwu_index
from watt.tools.wwu_index import ACTOR, EVENTS, open_index
from watt.tools.wwu_references import open_references
from watt.webui.api import ShellApi
from .test_wwu_index import guid, write_project


def _make_fake_db(directory: Path, name: str, size_bytes: int, mtime: float, *, sidecar_bytes: int = 0) -> Path:
    path = directory / name
    path.write_bytes(b"x" * size_bytes)
    os.utime(path, (mtime, mtime))
    if sidecar_bytes > 0:
        for suffix in ("-wal", "-shm"):
            sidecar = directory / f"{name}{suffix}"
            sidecar.write_bytes(b"s" * sidecar_bytes)
            os.utime(sidecar, (mtime, mtime))
    return path


def test_is_ephemeral_project_path_detects_temp_and_env_overrides(monkeypatch):
    monkeypatch.delenv("WATT_WWU_CACHE", raising=False)
    temp_proj = Path(tempfile.gettempdir()) / "watt_sandbox_copy" / "Game.wproj"
    assert cache_budget.is_ephemeral_project_path(temp_proj) is True

    pytest_like = Path("D:/custom_work/pytest-of-user/pytest-0/Game.wproj")
    assert cache_budget.is_ephemeral_project_path(pytest_like) is True

    # A normal project whose folder merely contains the letters "Temp" is NOT ephemeral.
    normal_proj = Path("D:/AudioProjects/TempSound/Game.wproj")
    assert cache_budget.is_ephemeral_project_path(normal_proj) is False

    monkeypatch.setenv("WATT_WWU_CACHE", "memory")
    assert cache_budget.is_ephemeral_project_path(normal_proj) is True

    monkeypatch.setenv("WATT_WWU_CACHE", "disk")
    assert cache_budget.is_ephemeral_project_path(temp_proj) is False

    # Persistent cache dir refuses ephemeral temp projects, while isolated temp cache dirs allow disk reuse.
    monkeypatch.delenv("WATT_WWU_CACHE", raising=False)
    persistent_cache = Path("D:/Users/dev/AppData/Local/WATT/cache/wwu-index")
    isolated_temp_cache = Path(tempfile.gettempdir()) / "pytest-of-user" / "cache" / "wwu-index"
    assert cache_budget.should_use_memory_cache(temp_proj, persistent_cache) is True
    assert cache_budget.should_use_memory_cache(temp_proj, isolated_temp_cache) is False
    assert cache_budget.should_use_memory_cache(normal_proj, persistent_cache) is False


def test_temp_project_uses_memory_against_persistent_cache_but_honors_explicit_cache_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("WATT_WWU_CACHE", raising=False)
    # Point default cache at a temp folder but treat it as a persistent user cache dir
    # so the test never touches real %LOCALAPPDATA%\WATT\cache.
    fake_persistent_root = tmp_path / "persistent_cache"
    monkeypatch.setattr(wwu_index, "get_cache_dir", lambda: fake_persistent_root)
    real_is_ephemeral = cache_budget.is_ephemeral_path

    def fake_is_ephemeral(p):
        if Path(os.path.normcase(str(Path(p).resolve()))).is_relative_to(
            Path(os.path.normcase(str(fake_persistent_root.resolve())))
        ):
            return False
        return real_is_ephemeral(p)

    monkeypatch.setattr(cache_budget, "is_ephemeral_path", fake_is_ephemeral)
    project = write_project(tmp_path / "TempCopy")

    # Default cache_dir=None for a temp-dir project writes zero files into persistent cache.
    with open_index(project, [ACTOR, EVENTS]) as index:
        assert index.stats.get("memory_fallback") is True
        assert index.stats["parsed"] == 3
    with open_references(project) as refs:
        assert refs.stats.get("memory_fallback") is True
        assert refs.objects(guid(102))[0]["name"] == "Rain"
    assert not list((fake_persistent_root / "wwu-index").glob("*.sqlite3"))

    # Passing an explicit cache_dir still persists to disk and reuses entries.
    explicit = tmp_path / "explicit_cache"
    with open_index(project, [ACTOR, EVENTS], cache_dir=explicit) as first:
        assert first.stats.get("memory_fallback") is None
        assert first.stats["parsed"] == 3
    db_files = list(explicit.glob("*.sqlite3"))
    assert len(db_files) == 1
    with open_index(project, [ACTOR, EVENTS], cache_dir=explicit) as second:
        assert second.stats["reused"] == 3 and second.stats["parsed"] == 0


def test_prune_index_dir_enforces_ttl_count_bytes_and_protects_active(tmp_path):
    now = 1_800_000_000.0
    # 1 expired active (protected -> must survive), 1 expired old (must be evicted + sidecars),
    # 4 recent files of 100 bytes each.
    protected = _make_fake_db(tmp_path, "v1-active.sqlite3", 100, now - 30 * 86400)
    expired = _make_fake_db(tmp_path, "v1-expired.sqlite3", 100, now - 20 * 86400, sidecar_bytes=20)
    f1 = _make_fake_db(tmp_path, "v1-01.sqlite3", 100, now - 500)
    f2 = _make_fake_db(tmp_path, "v1-02.sqlite3", 100, now - 400)
    f3 = _make_fake_db(tmp_path, "v1-03.sqlite3", 100, now - 300)
    f4 = _make_fake_db(tmp_path, "v1-04.sqlite3", 100, now - 200)

    report = cache_budget.prune_index_dir(
        tmp_path,
        protect=protected,
        max_files=3,
        max_bytes=10_000,
        max_age_seconds=14 * 86400,
        now=now,
    )
    assert not expired.exists()
    assert not (tmp_path / "v1-expired.sqlite3-wal").exists()
    assert not (tmp_path / "v1-expired.sqlite3-shm").exists()
    assert protected.exists()
    assert not f1.exists() and not f2.exists()
    assert f3.exists() and f4.exists()
    assert report["removed_files"] == 3
    assert report["freed_bytes"] == 140 + 100 + 100
    assert report["remaining_files"] == 3

    # Now enforce strict byte budget: protected (100) + f4 (100) = 200 <= 250 -> evicts f3.
    report2 = cache_budget.prune_index_dir(
        tmp_path,
        protect=protected,
        max_files=8,
        max_bytes=250,
        max_age_seconds=14 * 86400,
        now=now,
    )
    assert protected.exists() and f4.exists() and not f3.exists()
    assert report2["removed_files"] == 1
    assert report2["remaining_bytes"] == 200


def test_prune_index_dir_skips_locked_files_without_raising(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    locked = _make_fake_db(tmp_path, "v1-locked.sqlite3", 100, now - 500)
    evictable = _make_fake_db(tmp_path, "v1-evictable.sqlite3", 100, now - 400)
    newest = _make_fake_db(tmp_path, "v1-newest.sqlite3", 100, now - 100)

    real_unlink = Path.unlink

    def guarded_unlink(self, *args, **kwargs):
        if self == locked:
            raise PermissionError("file in use by another process")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", guarded_unlink)

    report = cache_budget.prune_index_dir(tmp_path, protect=newest, max_files=2, max_bytes=10_000, now=now)
    assert locked.exists()
    assert not evictable.exists()
    assert newest.exists()
    assert report["skipped_locked"] == 1
    assert report["removed_files"] == 1
    assert report["remaining_files"] == 2


def test_fresh_sqlite_caches_enable_incremental_vacuum_and_compact(tmp_path, monkeypatch):
    project = write_project(tmp_path / "Proj")
    cache = tmp_path / "explicit"
    with open_index(project, [ACTOR, EVENTS], cache_dir=cache):
        pass
    index_db = next(cache.glob("*.sqlite3"))
    with sqlite3.connect(index_db) as conn:
        assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2

    # Incremental compaction reclaims dead freelist pages after bulk deletes.
    test_db = tmp_path / "compact.sqlite3"
    conn = sqlite3.connect(test_db)
    try:
        cache_budget.configure_new_sqlite(conn)
        conn.execute("CREATE TABLE blobs(id INTEGER PRIMARY KEY, data BLOB)")
        conn.executemany("INSERT INTO blobs(data) VALUES (?)", [(b"A" * 8192,) for _ in range(120)])
        conn.commit()
        before_pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute("DELETE FROM blobs WHERE id <= 100")
        conn.commit()
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] > 0
        compacted = cache_budget.compact_sqlite_if_needed(conn, freelist_ratio=0.10, min_reclaim_bytes=4096)
        assert compacted is True
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
        assert conn.execute("PRAGMA page_count").fetchone()[0] < before_pages
    finally:
        conn.close()

    # Legacy auto_vacuum=0 DB with heavy freelist converts to INCREMENTAL and shrinks.
    legacy_db = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute("CREATE TABLE blobs(id INTEGER PRIMARY KEY, data BLOB)")
        conn.executemany("INSERT INTO blobs(data) VALUES (?)", [(b"B" * 8192,) for _ in range(120)])
        conn.commit()
        before_pages = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute("DELETE FROM blobs WHERE id <= 100")
        conn.commit()
        assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] > 0
        compacted = cache_budget.compact_sqlite_if_needed(
            conn,
            full_vacuum_min_bytes=4096,
        )
        assert compacted is True
        assert conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
        assert conn.execute("PRAGMA page_count").fetchone()[0] < before_pages
    finally:
        conn.close()


def test_default_pool_open_index_auto_prunes_expired_and_excess_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("WATT_WWU_CACHE", "disk")
    default_root = tmp_path / "managed_cache"
    pool_dir = default_root / "wwu-index"
    pool_dir.mkdir(parents=True)
    monkeypatch.setattr(wwu_index, "get_cache_dir", lambda: default_root)

    now = time.time()
    expired = _make_fake_db(pool_dir, "v1-old-expired.sqlite3", 4096, now - 20 * 86400, sidecar_bytes=128)
    recent_files = [
        _make_fake_db(pool_dir, f"v1-recent-{i:02d}.sqlite3", 4096, now - (100 - i) * 60)
        for i in range(9)
    ]

    project = write_project(tmp_path / "RealProject")
    with open_index(project, [ACTOR, EVENTS]) as index:
        assert index.stats["parsed"] == 3
        assert index.stats.get("memory_fallback") is None

    assert not expired.exists()
    assert not (pool_dir / "v1-old-expired.sqlite3-wal").exists()
    remaining = sorted(pool_dir.glob("*.sqlite3"))
    assert len(remaining) == cache_budget.DEFAULT_INDEX_MAX_FILES
    # Oldest 2 of the 9 fake DBs had to be evicted to make room for the newly created active DB (9 + 1 -> 8).
    assert not recent_files[0].exists()
    assert not recent_files[1].exists()
    assert recent_files[-1].exists()


def test_enforce_table_budget_trims_oldest_rows_by_rowid(tmp_path):
    db_path = tmp_path / "bounded.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        cache_budget.configure_new_sqlite(conn)
        conn.execute("CREATE TABLE items(k TEXT PRIMARY KEY, payload BLOB)")
        conn.executemany("INSERT INTO items VALUES (?, ?)", [(f"k{i}", b"Z" * 1024) for i in range(25)])
        conn.commit()

        dropped = cache_budget.enforce_table_budget(conn, "items", max_rows=10, max_bytes=10 * 1024 * 1024)
        assert dropped > 0
        remaining = [row[0] for row in conn.execute("SELECT k FROM items ORDER BY rowid ASC")]
        assert len(remaining) <= 10
        assert remaining[-1] == "k24"
        assert "k0" not in remaining
    finally:
        conn.close()


def test_reference_reserved_ids_supports_compressed_and_legacy_text_rows(tmp_path):
    project = write_project(tmp_path / "Proj")
    cache = tmp_path / "ref_cache"
    with open_references(project, cache_dir=cache) as refs:
        expected = refs.reserved_ids()
    db_file = next(cache.glob("*.sqlite3"))
    with sqlite3.connect(db_file) as conn:
        rows = conn.execute("SELECT file, ids FROM ref_reserved_v2").fetchall()
        assert rows and all(isinstance(val, bytes) for _, val in rows)
        # Replace one row with legacy uncompressed JSON text to verify backward compatibility.
        fid = rows[0][0]
        legacy_json = json.dumps([[guid(999)], [99999]])
        conn.execute("UPDATE ref_reserved_v2 SET ids=? WHERE file=?", (legacy_json, fid))
        conn.commit()
    with open_references(project, cache_dir=cache) as refs:
        guids, shorts = refs.reserved_ids()
        assert guid(999) in guids and 99999 in shorts
        assert expected[0] - {guid(999)} or guid(102) in guids


def test_wwu_history_and_wav_analysis_enable_incremental_vacuum(tmp_path, monkeypatch):
    monkeypatch.setattr(wwu_history, "get_cache_dir", lambda: tmp_path)
    rev_cache = wwu_history._RevisionCache(True, None)
    try:
        assert rev_cache.db is not None
        assert rev_cache.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
        rev_cache.fetch("id1", 1, lambda: b"<WwiseDocument/>")
    finally:
        rev_cache.close()

    monkeypatch.setattr(wav_analysis, "get_cache_dir", lambda: tmp_path)
    wav_cache = wav_analysis.WavMeasurements("channels", lambda _: 2, lambda: False)
    try:
        wav_cache._lookup("k", "fp")
        assert wav_cache.db is not None
        assert wav_cache.db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    finally:
        wav_cache.close()


def test_cache_usage_clear_and_webui_api_preserve_unmanaged_assets(tmp_path, monkeypatch):
    root = tmp_path / "watt_cache"
    idx_dir = root / "wwu-index"
    idx_dir.mkdir(parents=True)
    custom_dir = root / "runtime-assets" / "v1"
    custom_dir.mkdir(parents=True)

    now = time.time()
    _make_fake_db(idx_dir, "v1-a.sqlite3", 2048, now, sidecar_bytes=512)
    _make_fake_db(root, "wav-analysis-v1.sqlite3", 1024, now)
    _make_fake_db(root, "wwu_history.sqlite3", 4096, now)
    custom_bin = custom_dir / "asset.bin"
    custom_bin.write_bytes(b"runtime-asset")

    monkeypatch.setattr(cache_budget, "get_cache_dir", lambda: root)
    api = ShellApi()

    usage = api.get_cache_stats()
    assert usage["ok"] is True
    assert usage["file_count"] == 3
    assert usage["total_bytes"] == 2048 + 512 + 512 + 1024 + 4096

    cleared = api.clear_cache()
    assert cleared["ok"] is True
    assert cleared["removed_files"] == 3
    assert cleared["freed_bytes"] == usage["total_bytes"]
    assert cleared["skipped_locked"] == 0
    assert cleared["usage"]["file_count"] == 0
    assert cleared["usage"]["total_bytes"] == 0
    # Unmanaged runtime files outside SQLite caches must remain untouched.
    assert custom_bin.is_file() and custom_bin.read_bytes() == b"runtime-asset"


def test_webui_cache_i18n_keys_exist_in_both_languages():
    webui_dir = Path(__file__).resolve().parents[1] / "webui" / "i18n"
    zh = json.loads((webui_dir / "zh.json").read_text(encoding="utf-8"))
    en = json.loads((webui_dir / "en.json").read_text(encoding="utf-8"))
    required = {
        "settings_local_cache",
        "settings_local_cache_desc",
        "settings_clear_cache",
        "settings_cache_usage",
        "settings_cache_empty_val",
        "settings_cache_cleared",
        "settings_cache_empty",
        "settings_cache_partial",
    }
    for key in required:
        assert key in zh and zh[key]
        assert key in en and en[key]
