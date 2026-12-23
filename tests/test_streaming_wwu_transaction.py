"""Exercise the on-disk journal, Windows replacement, and process-death recovery."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from watt.tools.check_streaming import transaction
from watt.tools.check_streaming.transaction import project_transaction, TransactionError


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "Game"
    actor = folder / "Actor-Mixer Hierarchy"
    actor.mkdir(parents=True)
    project = folder / "Game.wproj"
    project.write_bytes(b"<WwiseDocument/>")
    for name in ("A.wwu", "B.wwu"):
        (actor / name).write_bytes(b"\xef\xbb\xbf<original/>\r\n")
    monkeypatch.setattr(transaction, "get_user_data_dir", lambda: tmp_path / "WATT")
    return project


def candidates(project):
    return {path: (path.read_bytes(), path.read_bytes().replace(b"original", b"candidate"))
            for path in sorted((project.parent / "Actor-Mixer Hierarchy").glob("*.wwu"))}


@pytest.mark.parametrize("schema", ["123", "133", "139"])
def test_transaction_only_writes_the_audio_root_for_its_schema(project, schema):
    project.write_text(f'<WwiseDocument SchemaVersion="{schema}"/>', encoding="utf-8")
    old = next(iter(candidates(project)))
    new = project.parent / "Containers" / "A.wwu"
    new.parent.mkdir()
    new.write_bytes(old.read_bytes())
    permitted, blocked = (old, new) if schema == "123" else (new, old)
    original = old.read_bytes()
    with project_transaction(project) as tx, pytest.raises(TransactionError, match="Invalid work-unit path"):
        tx.commit({blocked: (original, b"not permitted")})
    assert blocked.read_bytes() == original
    with project_transaction(project) as tx:
        assert tx.commit({permitted: (original, b"new")}) == {"status": "committed", "files": 1}
    assert permitted.read_bytes() == b"new"


def test_commit_verifies_all_inputs_and_preserves_candidate_bytes_and_mode(project):
    changes = candidates(project)
    hooks = []
    modes = {p: stat.S_IMODE(p.stat().st_mode) for p in changes}
    def verify_inputs():
        hooks.append("before")
        assert all(p.read_bytes() == old for p, (old, _) in changes.items())

    def verify_result():
        hooks.append("after")
        assert all(p.read_bytes() == new for p, (_, new) in changes.items())

    with project_transaction(project) as tx:
        result = tx.commit(changes, verify_inputs=verify_inputs, verify_result=verify_result)
        assert result == {"status": "committed", "files": 2}
        assert not tx.journal_path.exists()
    assert all(p.read_bytes() == new and stat.S_IMODE(p.stat().st_mode) == modes[p]
               for p, (_, new) in changes.items())
    assert hooks == ["before", "after"]
    assert not list(project.parent.rglob(".watt-*"))


def test_project_lock_excludes_another_writer_and_releases_on_guard_failure(project):
    with project_transaction(project):
        with pytest.raises(TransactionError, match="locked"):
            with project_transaction(project):
                pytest.fail("second transaction entered")
    with pytest.raises(TransactionError):
        with project_transaction(project, verify_guard=lambda: False):
            pytest.fail("guard was ignored")
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "none"


def test_multiple_project_entries_sharing_work_units_are_rejected(project):
    other = project.with_name("Other.wproj")
    other.write_bytes(project.read_bytes())
    for entry in (project, other):
        with pytest.raises(TransactionError, match=r"Multiple .wproj"):
            with project_transaction(entry):
                pytest.fail("shared folder gave out a second write scope")


@pytest.mark.parametrize("reason", ["cancel", "postverify", "fail_replace", "baseline"])
def test_rolls_back_owned_changes_after_partial_failure(project, monkeypatch, reason):
    changes = candidates(project)
    first, second = changes
    real_publish = transaction._publish
    def publish(source, target, **kwargs):
        if reason == "fail_replace" and target == second:
            raise OSError("injected replacement error")
        return real_publish(source, target, **kwargs)
    monkeypatch.setattr(transaction, "_publish", publish)
    with project_transaction(project) as tx:
        def verify_inputs():
            if reason == "baseline":
                # Another writer independently produced exactly the same bytes as the candidate.
                second.write_bytes(changes[second][1])
        with pytest.raises(TransactionError):
            tx.commit(changes, verify_inputs=verify_inputs, verify_result=lambda: reason != "postverify",
                      is_cancelled=lambda: reason == "cancel" and first.read_bytes() == changes[first][1])
        assert not tx.journal_path.exists()
    assert first.read_bytes() == changes[first][0]
    assert second.read_bytes() == changes[second][int(reason == "baseline")]


def test_rejects_readonly_and_out_of_scope_work_units_before_writing(project):
    changes = candidates(project)
    first, second = changes
    old_mode = second.stat().st_mode
    second.chmod(stat.S_IREAD)
    try:
        with project_transaction(project) as tx, pytest.raises(TransactionError, match="Read-only"):
            tx.commit(changes)
        assert second.stat().st_mode & 0o222 == 0
    finally:
        second.chmod(old_mode)
    outside = project.parent / "outside.wwu"
    outside.write_bytes(b"outside")
    with project_transaction(project) as tx, pytest.raises(TransactionError):
        tx.commit({first: changes[first], outside: (b"outside", b"modified")})
    assert outside.read_bytes() == b"outside"
    assert first.read_bytes() == changes[first][0]


def test_rejects_hardlinked_work_unit(project, tmp_path):
    changes = candidates(project)
    path = next(iter(changes))
    alias = tmp_path / "alias"
    try:
        os.link(path, alias)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    with project_transaction(project) as tx, pytest.raises(TransactionError, match="regular file"):
        tx.commit(changes)
    assert alias.read_bytes() == changes[path][0]


def test_external_file_lock_prevents_the_batch_from_starting(project):
    changes = candidates(project)
    first, second = changes
    with second.open("r+b") as stream:
        if os.name != "nt":
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with project_transaction(project) as tx, pytest.raises(TransactionError):
            tx.commit(changes)
        assert not tx.journal_path.exists()
    assert first.read_bytes() == changes[first][0] and second.read_bytes() == changes[second][0]


@pytest.mark.skipif(os.name != "nt", reason="NTFS metadata preservation")
def test_windows_replace_retains_explicit_dacl_and_alternate_stream(project):
    import ctypes
    from ctypes import wintypes

    changes = candidates(project)
    path = next(iter(changes))
    # Disable inheritance on the disposable fixture, keeping current access rights.
    subprocess.run(["icacls", str(path), "/inheritance:d"], check=True, capture_output=True)
    alternate = Path(str(path) + ":watt-fixture")
    alternate.write_bytes(b"retained-stream")

    def dacl():
        get_security = ctypes.WinDLL("advapi32", use_last_error=True).GetFileSecurityW
        get_security.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                 ctypes.POINTER(wintypes.DWORD))
        size = wintypes.DWORD()
        get_security(str(path), 4, None, 0, ctypes.byref(size))
        assert size.value
        buffer = ctypes.create_string_buffer(size.value)
        assert get_security(str(path), 4, buffer, size, ctypes.byref(size))
        return buffer.raw

    original_dacl = dacl()
    with project_transaction(project) as tx:
        tx.commit(changes)
    assert dacl() == original_dacl
    assert alternate.read_bytes() == b"retained-stream"


def crash(project, point, *, cross_directory=False):
    script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from watt.tools.check_streaming import transaction as t
project = Path(sys.argv[1])
t.get_user_data_dir = lambda: project.parent.parent / 'WATT'
point = sys.argv[2]
cross_directory = sys.argv[4] == 'yes'
real_publish = t._publish
def publish(source, target, **kwargs):
    real_publish(source, target, **kwargs)
    if target == paths[0] and point == 'first':
        os._exit(73)
    if target == paths[-1] and point == 'last':
        os._exit(73)
    if target.name == 'pending.json':
        import json
        if json.loads(target.read_bytes())['phase'] == point:
            os._exit(73)
    if target.name == '0.stage.json' and point == 'partial_stage':
        staged = next((project.parent / 'Actor-Mixer Hierarchy').glob('.watt-*.tmp'))
        staged.write_bytes(bytes([0xef]))
        os._exit(73)
t._publish = publish
paths = sorted((project.parent / 'Actor-Mixer Hierarchy').glob('*.wwu'))
if cross_directory:
    paths = [paths[0], project.parent / 'Events' / 'A.wwu']
changes = {p:(p.read_bytes(), p.read_bytes().replace(b'original', b'candidate')) for p in paths}
with t.project_transaction(project) as tx:
    tx.commit(changes, allow_events=cross_directory)
"""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(project),
            point,
            str(Path(__file__).resolve().parents[2]),
            "yes" if cross_directory else "no",
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 73, result.stderr


@pytest.mark.parametrize("point", ["preparing", "ready", "partial_stage", "first", "last", "committed"])
def test_next_process_recovers_every_commit_boundary(project, point):
    changes = candidates(project)
    crash(project, point)
    with project_transaction(project) as tx:
        assert not tx.journal_path.exists()
    assert all(p.read_bytes() == pair[int(point == "committed")] for p, pair in changes.items())
    assert not list(project.parent.rglob(".watt-*.tmp"))
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "none"


def test_recovery_preserves_external_change_restores_others_and_is_retryable(project):
    changes = candidates(project)
    first, second = changes
    crash(project, "last")
    second.write_bytes(b"foreign")
    with pytest.raises(TransactionError) as failure:
        with project_transaction(project):
            pytest.fail("conflict must be resolved first")
    assert failure.value.status == "recovery_required"
    assert Path(failure.value.journal_path).exists()
    assert first.read_bytes() == changes[first][0]
    assert second.read_bytes() == b"foreign"
    second.write_bytes(changes[second][0])
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "rolled_back"
        assert not tx.journal_path.exists()


def test_cleanup_keeps_journal_if_foreign_backup_file_appears(project):
    changes = candidates(project)
    crash(project, "committed")
    journal = next((project.parent.parent / "WATT").rglob("pending.json"))
    unknown = journal.parent / json.loads(journal.read_bytes())["id"] / "user-note"
    unknown.write_bytes(b"keep")
    with pytest.raises(TransactionError) as failure:
        with project_transaction(project):
            pytest.fail("unrecognized content in a journal directory")
    assert failure.value.status == "recovery_required"
    assert journal.exists() and unknown.read_bytes() == b"keep"
    assert all(p.read_bytes() == pair[1] for p, pair in changes.items())
    unknown.unlink()
    with project_transaction(project):
        assert not journal.exists()


def test_committed_files_are_reported_if_cleanup_is_temporarily_blocked(project, monkeypatch):
    changes = candidates(project)
    with project_transaction(project) as tx:
        def busy(doc):
            raise OSError("backup is in use")
        monkeypatch.setattr(tx, "_cleanup", busy)
        result = tx.commit(changes)
        assert result["status"] == "committed_cleanup_pending" and result["files"] == 2
        assert Path(result["journal"]).is_file()
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "committed"
    assert all(p.read_bytes() == pair[1] for p, pair in changes.items())


def test_recovery_rejects_a_replacement_project_identity(project):
    changes = candidates(project)
    crash(project, "first")
    journal = next((project.parent.parent / "WATT").rglob("pending.json"))
    old_project = project.read_bytes()
    project.write_bytes(b"<OtherProject/>")
    with pytest.raises(TransactionError, match="Invalid project transaction journal"):
        with project_transaction(project):
            pytest.fail("foreign project must not be used to restore originals")
    assert journal.exists()
    project.write_bytes(old_project)
    with project_transaction(project):
        assert all(path.read_bytes() == pair[0] for path, pair in changes.items())


def test_early_crash_preserves_unidentified_preparation_bytes(project):
    crash(project, "preparing")
    journal = next((project.parent.parent / "WATT").rglob("pending.json"))
    archive = journal.parent / json.loads(journal.read_bytes())["id"]
    archive.mkdir()
    partial = archive / "0.old"
    partial.write_bytes(b"incomplete")
    with project_transaction(project) as tx:
        assert tx.recovery["retained_backups"] == [str(partial)]
    assert not journal.exists() and partial.read_bytes() == b"incomplete"


@pytest.fixture
def same_name(project):
    actor = project.parent / "Actor-Mixer Hierarchy" / "A.wwu"
    event = project.parent / "Events" / actor.name
    event.parent.mkdir()
    event.write_bytes(b"<event>original</event>\n")
    return {p: (p.read_bytes(), p.read_bytes().replace(b"original", b"candidate")) for p in (actor, event)}


def test_event_mutation_requires_opt_in_and_preserves_distinct_same_name_payloads(project, same_name):
    with project_transaction(project) as tx:
        with pytest.raises(TransactionError, match="Invalid work-unit path"):
            tx.commit(same_name)
        with pytest.raises(TransactionError, match="boolean"):
            tx.commit(same_name, allow_events="false")
        assert all(p.read_bytes() == old for p, (old, _) in same_name.items())
        result = tx.commit(same_name, allow_events=True)
        assert result == {"status": "committed", "files": 2}
        assert all(p.read_bytes() == new for p, (_, new) in same_name.items())
        assert not tx.journal_path.exists()


def test_event_replace_error_restores_actor_and_keeps_event(project, same_name, monkeypatch):
    actor, event = same_name
    publish = transaction._publish
    def fail_second(source, target, **kwargs):
        if target == event:
            assert actor.read_bytes() == same_name[actor][1]
            raise OSError("injected Events failure")
        publish(source, target, **kwargs)
    monkeypatch.setattr(transaction, "_publish", fail_second)
    with project_transaction(project) as tx:
        with pytest.raises(TransactionError, match="injected Events failure") as err:
            tx.commit(same_name, allow_events=True)
        assert err.value.details["restored"] == [str(actor)]
        assert not tx.journal_path.exists()
    assert all(p.read_bytes() == old for p, (old, _) in same_name.items())
    assert not list(project.parent.rglob(".watt-*.tmp"))


@pytest.mark.parametrize("point", ["first", "last", "committed"])
def test_default_tool_recovers_cross_directory_transaction_without_acquiring_permission(project, same_name, point):
    crash(project, point, cross_directory=True)
    _, event = same_name
    committed = point == "committed"
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == ("committed" if committed else "rolled_back")
        assert all(p.read_bytes() == pair[int(committed)] for p, pair in same_name.items())
        with pytest.raises(TransactionError, match="Invalid work-unit path"):
            tx.commit({event: (event.read_bytes(), b"other")})
        assert not tx.journal_path.exists()
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "none"
    assert not list(project.parent.rglob(".watt-*.tmp"))


@pytest.mark.parametrize("point", ["first", "last"])
def test_missing_events_directory_does_not_block_actor_recovery(project, same_name, point):
    actor, event = same_name
    crash(project, point, cross_directory=True)
    moved = event.parent.rename(project.parent / "MovedEvents")
    if point == "last":
        with pytest.raises(TransactionError) as err, project_transaction(project):
            pytest.fail("must retain backups for the missing Event")
        assert err.value.status == "recovery_required"
        assert err.value.details["restored"] == [str(actor)]
        assert Path(err.value.journal_path).exists()
        assert (moved / event.name).read_bytes() == same_name[event][1]
        moved.rename(event.parent)
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "rolled_back"
        assert tx.recovery["restored"] == [str(event if point == "last" else actor)]
        assert not tx.journal_path.exists()
    assert actor.read_bytes() == same_name[actor][0]
    if point == "first":
        assert not event.parent.exists()
        assert (moved / event.name).read_bytes() == same_name[event][0]
    else:
        assert event.read_bytes() == same_name[event][0]


def test_cross_directory_conflict_preserves_foreign_event_and_can_retry(project, same_name):
    actor, event = same_name
    crash(project, "last", cross_directory=True)
    event.write_bytes(b"independent change")
    with pytest.raises(TransactionError) as err, project_transaction(project):
        pytest.fail("must retain the journal")
    assert err.value.status == "recovery_required"
    assert err.value.details["restored"] == [str(actor)]
    assert actor.read_bytes() == same_name[actor][0] and event.read_bytes() == b"independent change"
    event.write_bytes(same_name[event][1])
    with project_transaction(project) as tx:
        assert tx.recovery["restored"] == [str(event)]
        assert event.read_bytes() == same_name[event][0] and not tx.journal_path.exists()


def test_reject_invalid_or_duplicate_targets_before_any_write(project, same_name):
    actor, event = same_name
    with project_transaction(project) as tx:
        for other in (str(event), event.parent / ".." / actor.parent.name / actor.name,
                      project.parent / "SoundBanks" / "A.wwu", event.with_suffix(".xml"),
                      event.parent / "sub. " / "A.wwu", event.parent / "aux.wwu",
                      event.parent / "A.wwu:stream.wwu", project.parent.parent / "A.wwu"):
            with pytest.raises(TransactionError):
                tx.commit({**same_name, other: same_name[event]}, allow_events=True)
            assert not tx.journal_path.exists()
            assert all(p.read_bytes() == old for p, (old, _) in same_name.items())


def test_journal_scope_cannot_be_downgraded_or_redirected(project, same_name):
    _, event = same_name
    crash(project, "last", cross_directory=True)
    journal = next((project.parent.parent / "WATT").rglob("pending.json"))
    original = journal.read_bytes()
    for change in ({"version": 1}, {"operation": "check_streaming"}, {"project_identity": None},
                   {"path": "Events/../A.wwu"}, {"path": "Events//A.wwu"}, {"path": "Sounds/A.wwu"},
                   {"path": "Actor-Mixer Hierarchy/A.wwu"}, {"path": event.as_posix()}):
        doc = json.loads(original)
        if "path" in change:
            doc["entries"][1].update(change)
        else:
            doc.update(change)
        journal.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(TransactionError) as err, project_transaction(project):
            pytest.fail("invalid transaction journal")
        assert err.value.status == "recovery_required"
        assert all(p.read_bytes() == new for p, (_, new) in same_name.items())
    journal.write_bytes(original)
    with project_transaction(project):
        assert all(p.read_bytes() == old for p, (old, _) in same_name.items())


def test_changed_event_stage_is_never_published_or_discarded(project, same_name, monkeypatch):
    _, event = same_name
    check_handle = transaction._check_handle

    def change_staged_file(path, handle, expected):
        check_handle(path, handle, expected)
        if path == event:
            for stage in path.parent.glob(".watt-*.tmp"):
                stage.write_bytes(b"foreign data")

    monkeypatch.setattr(transaction, "_check_handle", change_staged_file)
    with project_transaction(project) as tx:
        with pytest.raises(TransactionError) as err:
            tx.commit(same_name, allow_events=True)
        assert err.value.status == "recovery_required"
    stage, = event.parent.glob(".watt-*.tmp")
    assert stage.read_bytes() == b"foreign data"
    assert all(p.read_bytes() == old for p, (old, _) in same_name.items())
    stage.unlink()
    with project_transaction(project) as tx:
        assert tx.recovery["status"] == "rolled_back" and not tx.journal_path.exists()
