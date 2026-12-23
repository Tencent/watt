from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from watt.core.history import record_operation
from watt.core.history.store import HistoryStore, LOG_TEXT_CAP

_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{4}$")


@pytest.fixture
def store(tmp_path):
    return HistoryStore(base_dir=tmp_path)


def test_append_assigns_id_and_ts(store):
    rec = store.append({"kind": "alert", "status": "info", "message": "hello"})
    assert _ID_RE.match(rec["id"])
    assert isinstance(rec["ts"], float)
    assert rec["ts"] > 0
    assert rec["kind"] == "alert"
    assert rec["params"] == {}
    assert rec["extra"] == {}
    loaded = store.get(rec["id"])
    assert loaded is not None
    assert loaded["message"] == "hello"


def test_query_filters_kind_status_search_and_pagination(store):
    store.append({"kind": "tool_run", "tool_id": "check_volume", "tool_name": "音量检查",
                  "status": "success", "message": "ok volume", "project": "Demo"})
    store.append({"kind": "tool_run", "tool_id": "check_bus", "tool_name": "Bus Check",
                  "status": "failed", "message": "bus missing", "project": "Other"})
    store.append({"kind": "connect", "status": "success", "message": "connected", "project": "Demo"})
    store.append({"kind": "alert", "status": "info", "message": "noise"})

    by_kind = store.query(kind="tool_run")
    assert by_kind["total"] == 2
    assert all(item["kind"] == "tool_run" for item in by_kind["items"])

    by_status = store.query(status="failed")
    assert by_status["total"] == 1
    assert by_status["items"][0]["tool_id"] == "check_bus"

    by_search = store.query(search="音量")
    assert by_search["total"] == 1
    assert by_search["items"][0]["tool_id"] == "check_volume"

    by_project = store.query(search="demo")
    assert by_project["total"] == 2

    page1 = store.query(page=1, page_size=2)
    assert page1["total"] == 4
    assert page1["page"] == 1
    assert page1["pages"] == 2
    assert len(page1["items"]) == 2

    page2 = store.query(page=2, page_size=2)
    assert len(page2["items"]) == 2
    ids = [item["id"] for item in page1["items"] + page2["items"]]
    assert len(set(ids)) == 4

    page3 = store.query(page=3, page_size=2)
    assert page3["items"] == []


def test_query_newest_first(store):
    first = store.append({"kind": "alert", "status": "info", "message": "a", "ts": 100.0})
    second = store.append({"kind": "alert", "status": "info", "message": "b", "ts": 200.0})
    third = store.append({"kind": "alert", "status": "info", "message": "c", "ts": 150.0})
    items = store.query(page_size=10)["items"]
    assert [item["id"] for item in items] == [second["id"], third["id"], first["id"]]

    same_ts_a = store.append({"kind": "alert", "status": "info", "message": "d", "ts": 300.0})
    same_ts_b = store.append({"kind": "alert", "status": "info", "message": "e", "ts": 300.0})
    items = store.query(page_size=10)["items"]
    assert items[0]["id"] == same_ts_b["id"]
    assert items[1]["id"] == same_ts_a["id"]


def test_sensitive_params_are_redacted(store):
    rec = store.append({
        "kind": "tool_run",
        "status": "success",
        "params": {
            "scope": "selected",
            "api_key": "super-secret",
            "token": "abc",
            "webhook_url": "https://example/hook",
            "nested": {"secret_value": "nope", "ok": 1},
        },
    })
    assert rec["params"]["scope"] == "selected"
    assert rec["params"]["api_key"] == "***"
    assert rec["params"]["token"] == "***"
    assert rec["params"]["webhook_url"] == "***"
    assert rec["params"]["nested"]["secret_value"] == "***"
    assert rec["params"]["nested"]["ok"] == 1
    on_disk = json.loads(store.path.read_text(encoding="utf-8").splitlines()[-1])
    assert on_disk["params"]["api_key"] == "***"
    assert "super-secret" not in store.path.read_text(encoding="utf-8")


def test_write_log_and_get_returns_log_text(store):
    rec = store.append({"kind": "tool_run", "status": "success", "message": "done"})
    rel = store.write_log(rec["id"], ["hello", "world"])
    assert rel == f"logs/{rec['id']}.log"
    item = store.get(rec["id"])
    assert item is not None
    assert item["log"] == "hello\nworld"
    assert item["log_truncated"] is False

    long_id = store.append({"kind": "tool_run", "status": "success", "message": "big"})["id"]
    store.write_log(long_id, ["x" * (LOG_TEXT_CAP + 50)])
    big = store.get(long_id)
    assert big["log_truncated"] is True
    assert len(big["log"]) == LOG_TEXT_CAP

    assert store.get("missing-id") is None


def test_clear_removes_records_and_logs(store):
    rec = store.append({"kind": "alert", "status": "info", "message": "x"})
    store.write_log(rec["id"], ["line"])
    assert store.query()["total"] == 1
    assert (store.logs_dir / f"{rec['id']}.log").is_file()
    n = store.clear()
    assert n == 1
    assert store.query()["total"] == 0
    assert not store.path.exists()
    assert not (store.logs_dir / f"{rec['id']}.log").exists()
    assert store.clear() == 0


def test_retention_prunes_oldest_and_orphan_logs(tmp_path):
    store = HistoryStore(base_dir=tmp_path, max_records=8, prune_every=50)
    ids = []
    for i in range(50):
        rec = store.append({"kind": "alert", "status": "info", "message": f"n{i}", "ts": float(i)})
        ids.append(rec["id"])
        store.write_log(rec["id"], [f"log-{i}"])
    result = store.query(page_size=100)
    assert result["total"] == 8
    kept_messages = [item["message"] for item in result["items"]]
    assert kept_messages[0] == "n49"
    assert "n0" not in kept_messages
    assert not (store.logs_dir / f"{ids[0]}.log").exists()
    assert (store.logs_dir / f"{ids[-1]}.log").exists()


def test_corrupt_jsonl_lines_are_skipped(store):
    store.append({"kind": "alert", "status": "info", "message": "keep-me"})
    with store.path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
        handle.write("{]\n")
        handle.write("\n")
    store.append({"kind": "connect", "status": "success", "message": "also-keep"})
    result = store.query(page_size=10)
    assert result["total"] == 2
    messages = {item["message"] for item in result["items"]}
    assert messages == {"keep-me", "also-keep"}


def test_stats_counts_and_success_rate(store):
    store.append({"kind": "tool_run", "tool_id": "a", "tool_name": "A", "status": "success"})
    store.append({"kind": "tool_run", "tool_id": "a", "tool_name": "A", "status": "failed"})
    store.append({"kind": "tool_run", "tool_id": "b", "tool_name": "B", "status": "success"})
    store.append({"kind": "connect", "status": "failed", "message": "nope"})
    stats = store.stats()
    assert stats["total"] == 4
    assert stats["failures"] == 2
    assert stats["success_rate"] == pytest.approx(2 / 3)
    assert stats["today"] == 4
    assert stats["by_kind"]["tool_run"] == 3
    assert stats["by_kind"]["connect"] == 1
    assert stats["by_tool"][0]["tool_id"] == "a"
    assert stats["by_tool"][0]["count"] == 2
    assert stats["by_tool"][1]["tool_id"] == "b"


def test_export_csv_writes_header_and_rows(store, tmp_path):
    store.append({
        "kind": "tool_run",
        "tool_id": "check_volume",
        "tool_name": "音量检查",
        "project": "Demo",
        "status": "success",
        "elapsed": 1.5,
        "message": "ok",
    })
    dest = tmp_path / "out.csv"
    store.export_csv(dest)
    text = dest.read_text(encoding="utf-8-sig")
    header = text.splitlines()[0]
    assert header == "id,time,kind,tool_id,tool_name,project,status,elapsed,message"
    assert "check_volume" in text
    assert "音量检查" in text


def test_record_operation_uses_store_singleton(tmp_path, monkeypatch):
    inst = HistoryStore(base_dir=tmp_path)
    monkeypatch.setattr("watt.core.history._store", inst)
    out = record_operation(kind="alert", message="smoke", status="info")
    assert _ID_RE.match(out["id"])
    assert inst.query()["total"] == 1
    assert inst.query()["items"][0]["message"] == "smoke"


def _clear_api(store, monkeypatch):
    from types import SimpleNamespace

    from watt.core import history
    from watt.webui.api import ShellApi

    monkeypatch.setattr(history, "get_history_store", lambda: store)
    return ShellApi.clear_history(SimpleNamespace(_runtime=True))


@pytest.mark.parametrize("operation", ["read_text", "unlink"])
def test_clear_index_denied_keeps_records_and_logs(store, monkeypatch, operation):
    rec = store.append({"message": "preserve me"})
    log = store.base_dir / store.write_log(rec["id"], ["details"])
    original = getattr(Path, operation)

    def denied(path, *args, **kwargs):
        if path == store.path:
            raise PermissionError("history file locked")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, operation, denied)
        result = _clear_api(store, patch)
    assert result["ok"] is False and "history file locked" in result["error"]
    assert result["cleared"] == 0
    assert store.query()["total"] == 1 and log.read_text() == "details"


def test_partial_clear_reports_leftover_log_and_retry_removes_only_logs(store, monkeypatch):
    rec = store.append({"message": "one"})
    log = store.base_dir / store.write_log(rec["id"], ["details"])
    other = store.logs_dir / "keep.txt"
    other.write_text("unrelated")
    orphan = store.logs_dir / "old.log"
    orphan.write_text("old")
    original = Path.unlink

    def denied(path, *args, **kwargs):
        if path == log:
            raise PermissionError("log locked")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", denied)
        result = _clear_api(store, patch)
    assert result["ok"] is False and result["cleared"] == 1 and "log locked" in result["error"]
    assert not store.path.exists() and log.exists() and not orphan.exists()
    assert _clear_api(store, monkeypatch) == {"ok": True, "cleared": 0}
    assert not log.exists() and other.read_text() == "unrelated"


def test_clear_rejects_silent_unlink_failure(store, monkeypatch):
    store.append({"message": "one"})
    monkeypatch.setattr(Path, "unlink", lambda *args, **kwargs: None)
    assert not _clear_api(store, monkeypatch)["ok"]
    assert store.query()["total"] == 1


def test_prune_never_removes_logs_before_committing_index(tmp_path, monkeypatch):
    from unittest.mock import Mock

    warning = Mock()
    monkeypatch.setattr("watt.core.history.store._log.warning", warning)
    store = HistoryStore(base_dir=tmp_path, max_records=1, prune_every=1)
    store.append({"id": "first", "ts": 1})
    path = tmp_path / store.write_log("first", ["keep this"])

    def fail(_records):
        raise PermissionError("index locked")

    monkeypatch.setattr(store, "_rewrite_unlocked", fail)
    assert store.append({"id": "second", "ts": 2})["id"] == "second"
    assert store.query()["total"] == 2
    assert path.read_text(encoding="utf-8") == "keep this"
    warning.assert_called_once_with("History append or retention failed", exc_info=True)


def test_prune_keeps_shared_logs_and_ignores_non_log_files(tmp_path):
    store = HistoryStore(base_dir=tmp_path, max_records=1, prune_every=1)
    store.append({"id": "first", "ts": 1, "log_file": "logs/config.ini"})
    shared = store.write_log("first", ["shared"])
    config = store.logs_dir / "config.ini"
    config.write_bytes(b"config")
    store.append({"id": "second", "ts": 2, "log_file": shared})
    assert store.query()["total"] == 1
    assert (tmp_path / shared).exists()
    assert config.read_bytes() == b"config"


def test_unreadable_index_cannot_turn_old_logs_into_orphans(store, monkeypatch):
    import os

    path = store.base_dir / store.write_log("active", ["old"])
    os.utime(path, (1, 1))
    original = Path.read_text

    def read(self, *args, **kwargs):
        if self == store.path:
            raise PermissionError("unreadable")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    store.append({"id": "active"})
    assert path.is_file()
