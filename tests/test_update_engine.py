"""Exercise update I/O and rollback in a disposable tree without running an executable."""
import hashlib
from io import BytesIO
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from watt.agent import integrate
from watt.core import update_engine as engine


def _payload(folder, content):
    (folder / "_internal").mkdir(parents=True)
    for entry in engine.PARTS:
        path = folder / entry
        (path / "app.bin" if path.is_dir() else path).write_bytes(content)
    return folder


def _snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("case", ["valid", "header", "short", "overflow", "digest", "deadline", "existing"])
def test_download_checks_package_before_install(tmp_path, monkeypatch, case):
    raw = b"payload" * 40000  # crosses a 256 KiB chunk boundary
    release = {"url": "https://example.invalid/pkg", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    response = BytesIO({"short": raw[:-1], "overflow": raw + b"!", "digest": b"x" * len(raw)}.get(case, raw))
    response.headers = {"Content-Length": "1"} if case == "header" else {}
    opener = Mock(return_value=response)
    monkeypatch.setattr(engine.update_feed, "open_release_url", opener)
    archive = tmp_path / "pkg.zip"
    if case == "deadline":
        monkeypatch.setattr(engine, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 301])))
    if case == "existing":
        archive.write_bytes(b"keep")
    if case == "valid":
        engine.download(release, archive)
        opener.assert_called_once_with(release["url"], timeout=20)
        assert archive.read_bytes() == raw
    else:
        with pytest.raises(FileExistsError if case == "existing" else ValueError):
            engine.download(release, archive)
        if case == "existing":
            assert archive.read_bytes() == b"keep"


@pytest.mark.parametrize("extra", [
    "WATT/_internal/../../outside", "WATT/_internal/./alias", "WATT/_internal/CON.json",
    "WATT/_internal/name:stream", "WATT/_internal/alias.", "WATT/_internal/alias ",
    "WATT/_internal/APP.bin", "WATT/_internal/link", "WATT/tools.json/child",
    "WATT/unins000.exe", "/WATT/_internal/x", "oversize", None,
])
def test_extract_only_owned_regular_entries(tmp_path, monkeypatch, extra):
    source = _payload(tmp_path / "source", b"content")
    archive, image = tmp_path / "pkg.zip", tmp_path / "image"
    with zipfile.ZipFile(archive, "w") as package:
        for name, content in _snapshot(source).items():
            package.writestr("WATT/" + name.as_posix(), content)
        if extra == "oversize":
            monkeypatch.setattr(engine, "MAX_EXPANDED", 1)
        elif extra:
            info = zipfile.ZipInfo(extra)
            if extra.endswith("/link"):
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            package.writestr(info, b"invalid")
    if extra:
        with pytest.raises(ValueError):
            engine.extract(archive, image)
        assert not (tmp_path / "outside").exists()
    else:
        engine.extract(archive, image)
        assert _snapshot(image) == _snapshot(source)


@pytest.mark.parametrize("record", ["wwu_transactions/a/pending.json", "mono-recovery-v1/a.json"])
def test_pending_recovery_blocks_without_altering_journal(tmp_path, monkeypatch, record):
    monkeypatch.setattr(engine, "get_user_data_dir", lambda: tmp_path)
    journal = tmp_path / record
    journal.parent.mkdir(parents=True)
    journal.write_bytes(b"pending")
    with pytest.raises(ValueError):
        engine.check_recovery()
    assert journal.read_bytes() == b"pending"


def test_only_initiating_process_is_exempt_from_busy_check(tmp_path, monkeypatch):
    import psutil

    active = SimpleNamespace(pid=42, info={"exe": str(tmp_path / engine.EXE)})
    monkeypatch.setattr(psutil, "process_iter", lambda _: [active])
    monkeypatch.setattr(engine, "get_user_data_dir", lambda: tmp_path)
    engine.ensure_idle(tmp_path, allow_pid=42)
    with pytest.raises(RuntimeError):
        engine.ensure_idle(tmp_path, allow_pid=43)


def test_copy_ignores_user_data_and_refuses_legacy_marker(tmp_path):
    source = _payload(tmp_path / "app", b"release")
    expected = _snapshot(source)
    (source / "my-project.txt").write_bytes(b"keep")
    engine.copy_payload(source, tmp_path / "copy")
    assert _snapshot(tmp_path / "copy") == expected
    (source / "WATT_INSTALLER_MODE").touch()
    with pytest.raises(ValueError):
        engine.copy_payload(source, tmp_path / "legacy")
    assert not (tmp_path / "legacy").exists()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    target = _payload(tmp_path / "app", b"old")
    image = _payload(tmp_path / "candidate", b"new")
    for name in ("unins000.exe", "WATT_COMMUNITY_INSTALL", "WATT_COMMUNITY_SKILL", "WATT_COMMUNITY_PATH", "user.json"):
        (target / name).write_bytes(b"keep")
    hosts = integrate.discover_skill_targets(tmp_path / "profiles")[:5]
    monkeypatch.setattr(integrate, "discover_skill_targets", lambda: hosts)
    skills = [h.skill_file for h in hosts]
    for path in skills[:4]:
        path.parent.mkdir(parents=True)
        exe = (tmp_path / "other" if path == skills[2] else target) / engine.EXE
        text = integrate.render_managed_skill("old", executable_path=exe, version="v0.5")
        path.write_text("user" if path == skills[3] else text, encoding="utf-8")
    probe = Mock()
    monkeypatch.setattr(engine, "health_check", probe)
    return SimpleNamespace(target=target, image=image, backup=tmp_path / "backup",
                           skills=skills, probe=probe, before=_snapshot(target),
                           before_skills=_snapshot(tmp_path / "profiles"))


def _install(lab):
    return engine.replace(lab.target, lab.image, lab.backup, {"version": "v0.5.1"})


@pytest.mark.parametrize("fail", [True, False])
def test_legacy_upgrade_preserves_original_layout_on_rollback(lab, fail):
    notices = [lab.target / name for name in engine.PARTS
               if name.startswith("THIRD_PARTY_")]
    assert notices
    for notice in notices:
        notice.unlink()
    before = _snapshot(lab.target)
    with pytest.raises((ValueError, OSError)):
        engine.validate_tree(lab.target)
    engine.validate_tree(lab.target, legacy=True)
    if fail:
        lab.probe.side_effect = RuntimeError("bad candidate")
    result = engine.replace(lab.target, lab.image, lab.backup, {"version": "v0.5.1"}, legacy=True)
    if fail:
        assert result["status"] == "rolled_back"
        assert _snapshot(lab.target) == before
    else:
        assert result["status"] == "installed"
        assert all(p.read_bytes() == b"new" for p in notices)


def test_legacy_upgrade_keeps_explicit_skill_opt_out(lab, monkeypatch):
    monkeypatch.setenv("WATT_SKIP_SKILL", "1")
    result = engine.replace(lab.target, lab.image, lab.backup, {"version": "v0.5.1"}, legacy=True)
    assert result["status"] == "installed" and result["skills_updated"] == 0
    assert _snapshot(lab.target.parent / "profiles") == lab.before_skills


@pytest.mark.parametrize("required", ["tools.json", "START_HERE.txt", engine.EXE, engine.GUIDE, "LICENSE", "NOTICE"])
def test_legacy_layout_still_requires_core_files(lab, required):
    (lab.target / required).unlink()
    with pytest.raises(FileNotFoundError):
        engine.validate_tree(lab.target, legacy=True)


def test_install_updates_only_matching_registrations_and_keeps_user_files(lab):
    result = _install(lab)
    assert result["ok"] and result["status"] == "installed" and result["skills_updated"] == 2
    lab.probe.assert_called_once()
    assert (lab.target / engine.EXE).read_bytes() == b"new"
    assert (lab.backup / engine.EXE).read_bytes() == b"old"
    for name in ("unins000.exe", "WATT_COMMUNITY_INSTALL", "WATT_COMMUNITY_SKILL", "WATT_COMMUNITY_PATH", "user.json"):
        assert (lab.target / name).read_bytes() == b"keep" and not (lab.backup / name).exists()
    for path in lab.skills[:2]:
        assert "watt-version: v0.5.1" in path.read_text(encoding="utf-8")
    assert "watt-version: v0.5 " in lab.skills[2].read_text(encoding="utf-8")
    assert lab.skills[3].read_bytes() == b"user" and not lab.skills[4].exists()


@pytest.mark.parametrize("failure", ["move", "probe", "second_skill"])
def test_failure_restores_old_program_and_touched_skills(lab, monkeypatch, failure):
    if failure == "move":
        (lab.image / engine.EXE).rename(lab.image / "missing")
    elif failure == "probe":
        lab.probe.side_effect = ValueError("bad build")
    else:
        write = engine.atomic_write

        def fail_second(path, data):
            if path == lab.skills[1]:
                raise OSError("locked")
            write(path, data)

        monkeypatch.setattr(engine, "atomic_write", fail_second)
    result = _install(lab)
    assert not result["ok"] and result["status"] == "rolled_back"
    assert _snapshot(lab.target) == lab.before
    assert _snapshot(lab.target.parent / "profiles") == lab.before_skills


def test_rollback_never_replaces_a_newly_created_file(lab):
    new = _snapshot(lab.image)

    def conflict(*_):
        (lab.image / engine.EXE).write_bytes(b"keep")
        raise ValueError("probe failed")

    lab.probe.side_effect = conflict
    result = _install(lab)
    assert not result["ok"] and result["status"] == "error" and result["recovery_required"]
    assert (Path(result["backup"]) / engine.EXE).read_bytes() == b"old"
    assert (lab.image / engine.EXE).read_bytes() == b"keep"
    assert all((lab.target / path).read_bytes() == content for path, content in new.items())
    assert (lab.backup / "_internal" / "app.bin").read_bytes() == b"old"


def test_rollback_keeps_concurrent_skill_edit(lab, monkeypatch):
    write = engine.atomic_write

    def concurrent_write(path, data):
        if path == lab.skills[1]:
            lab.skills[0].write_bytes(b"user edited this skill")
            raise OSError("locked")
        write(path, data)

    monkeypatch.setattr(engine, "atomic_write", concurrent_write)
    result = _install(lab)
    assert result["recovery_required"] and result["status"] == "error"
    assert lab.skills[0].read_bytes() == b"user edited this skill"
    assert _snapshot(lab.target) == lab.before
