"""State and confirmation boundaries shared by the program and external helper."""
from pathlib import Path
import time

import pytest

from watt.core import updates


@pytest.fixture
def client(tmp_path, monkeypatch):
    folder = tmp_path / "WATT"
    folder.mkdir()
    state = tmp_path / "profile" / "result.json"
    monkeypatch.setattr(updates, "get_executable_dir", lambda: folder)
    monkeypatch.setattr(updates, "_state_path", lambda path: state)
    return folder, state


@pytest.mark.parametrize("consent", [False, "true", 1, None])
def test_no_release_fetch_without_confirmation(client, monkeypatch, consent):
    monkeypatch.setattr(updates, "_release_dir", lambda: pytest.fail("should not inspect files"))
    assert not updates.request_install("202612230009", confirmed=consent)["ok"]


@pytest.mark.parametrize("backup", [True, False])
def test_stale_record_is_retired_without_leaking_ticket(client, backup):
    folder,state = client
    job = dict(status="pending", started=time.time()-1000, ticket="test")
    if backup:
        job.update(backup=str(folder/"old"))
    updates._save(state, job)
    view = updates.update_status()
    assert not view["ok"] and view["status"]=="error" and "ticket" not in view
    assert bool(view.get("recovery_required")) == backup
    saved = updates._read(state)
    assert saved["status"] == "error" and "ticket" not in saved


def test_live_worker_status_is_not_expired(client):
    _, state = client
    updates._save(state, dict(status="pending", started=time.time()-1000, ticket="secret"))
    with updates._lock(path=state.with_suffix(".lock"), timeout=0):
        assert updates.update_status()["status"]=="pending"
    assert "ticket" not in updates.update_status()


def test_wrong_directory_or_binary_is_not_executed(client, tmp_path, monkeypatch):
    source, _ = client
    monkeypatch.setattr(updates, "_release_dir", lambda: source)
    for name in [".",source,source.parent,source/"child"]:
        assert not updates.check_target(str(name))["ok"]
    target = tmp_path / "other"
    target.mkdir()
    for item in updates.engine.PARTS:
        if item=="_internal":
            (target / item).mkdir()
        else:
            (target / item).write_bytes(b"not WATT")
    assert not updates.check_target(str(target))["ok"]
    assert not updates.request_install("202612231800",confirmed=True,target_dir=str(target))["ok"]


def test_community_bootstrap_requires_exact_consent_and_keeps_user_files(client, tmp_path, monkeypatch):
    source, state = client
    target = tmp_path / "Community v0.5"
    assert updates._LEGACY == {
        "7392b97703f5937ec2e3a84c42fe1f6ef65b1105559b9287ef8f37d04d6c3c9b": "2026-12-20 15:54",
    }
    for folder, data in ((source, b"candidate"), (target, b"old")):
        (folder / "_internal").mkdir(parents=True)
        (folder / "_internal" / "app.dll").write_bytes(data)
        for name in updates.engine.PARTS:
            if name != "_internal" and not (folder == target and name.startswith("THIRD_PARTY_")):
                (folder / name).write_bytes(data)
    original = updates.engine.digest(target / "WATT.exe")
    monkeypatch.setattr(updates, "_LEGACY", {original: "2026-12-20 15:54"})
    monkeypatch.setattr(updates, "_release_dir", lambda: source)
    monkeypatch.setattr(updates, "VERSION", "v0.5.1")
    monkeypatch.setattr(updates, "BUILD_TIME", "2026-12-24 10:11")
    monkeypatch.setattr(updates.feed, "_fetch", lambda: pytest.fail("no network during bootstrap"))
    monkeypatch.setattr(updates.engine, "ensure_idle", lambda *a, **kw: None)
    monkeypatch.setattr(updates.engine, "refresh_skills", lambda *a: None)
    probes = []
    monkeypatch.setattr(updates.engine, "health_check", lambda path, _: probes.append((path / "WATT.exe").read_bytes()))
    user = target / "personal.ini"
    user.write_bytes(b"keep")
    checked = updates.check_target(str(target))
    assert checked["status"] == "available" and checked["current_build"] == "2026-12-20 15:54"
    assert checked["latest_version"] == "v0.5.1" and checked["build_id"] == "202612241011"
    for consent, build in [(False, checked["build_id"]), (True, "202612241012")]:
        assert not updates.request_install(build, confirmed=consent, target_dir=str(target))["ok"]
    assert not state.exists() and not probes
    final = updates.request_install(checked["build_id"], confirmed=True, target_dir=str(target))
    assert final["status"] == "installed" and probes == [b"candidate", b"candidate"]
    assert updates.update_status()["status"] == "installed"
    backup = Path(final["backup"])
    assert (backup / "WATT.exe").read_bytes() == b"old"
    assert not (backup / "THIRD_PARTY_NOTICES.md").exists()
    assert (target / "THIRD_PARTY_NOTICES.md").read_bytes() == b"candidate"
    assert user.read_bytes() == b"keep" and not (backup / user.name).exists()


def test_busy_does_not_start_helper(client, monkeypatch):
    folder, state = client
    updates._save(state, dict(status="pending", started=time.time(), ticket="private"))
    monkeypatch.setattr(updates, "_release_dir", lambda: folder)
    monkeypatch.setattr(updates.feed, "get_verified_release", lambda _: pytest.fail("network"))
    assert not updates.request_install("202612231800", confirmed=True)["ok"]
    assert "ticket" not in updates.update_status()


def test_keep_foreign_or_modified_helper_files(tmp_path,monkeypatch):
    root=tmp_path/"runner-12345678"
    root.mkdir()
    backup=root/"keep.txt"
    backup.write_text("keep")
    updates._retire_helpers(tmp_path)
    assert backup.read_text()=="keep"


def test_helper_rechecks_digest_and_never_installs_a_changed_offer(client, monkeypatch):
    target,state = client
    runner=state.parent/"runner-12345678"/"WATT"
    runner.mkdir(parents=True)
    for p in [runner,target]:
        (p/"WATT.exe").write_bytes(b"same")
    ticket="1"*32
    updates._save(state,dict(ticket=ticket,status="pending",target_dir=str(target),
                              parent_pid=99999999,sha256="a"*64,build_id="202612231700"))
    monkeypatch.setattr(updates,"_release_dir",lambda:runner)
    monkeypatch.setattr(updates.engine,"validate_tree",lambda _:None)
    monkeypatch.setattr(updates.engine,"ensure_idle",lambda _:None)
    monkeypatch.setattr(updates.feed,"get_verified_release",lambda _: {"sha256":"b"*64})
    monkeypatch.setattr(updates,"_perform",lambda *_: pytest.fail("changed digest"))
    assert updates.worker_main([str(target),"2"*32])==2
    assert updates.worker_main([str(target),ticket])==1
    assert updates.update_status()["status"]=="error"
