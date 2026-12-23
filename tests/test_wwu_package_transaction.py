"""Package publication must never overwrite or remove an unrelated asset."""
import json
import os

import pytest

from watt.tools.check_streaming import transaction as tx


class Crash(BaseException):
    pass


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.setattr(tx, "get_user_data_dir", lambda: tmp_path / "user")
    project = tmp_path / "game" / "G.wproj"
    project.parent.mkdir()
    project.write_bytes(b"<WwiseDocument/>")
    data = {}
    for name, original in (("Actor-Mixer Hierarchy/A.wwu", b"old"), ("Events/B.wwu", None),
                           ("Originals/SFX/C.wav", None), ("SoundBanks/D.wwu", b"bank")):
        path = project.parent / name
        path.parent.mkdir(parents=True)
        if original is not None:
            path.write_bytes(original)
        data[path] = (original, b"next-" + name.encode())
    return project, data


def test_new_package_explicit_capability_and_last_target_conflict(package):
    project, data = package
    with tx.project_transaction(project) as writer:
        with pytest.raises(tx.TransactionError):
            writer.commit(data)
        last = list(data)[-1]
        last.write_bytes(b"external")
        with pytest.raises(tx.TransactionError):
            writer.commit(data, package=True)
        assert not writer.journal_path.exists()
        assert list(data)[0].read_bytes() == b"old"
        assert all(not p.exists() for p in list(data)[1:3])


def test_create_files_only_when_absent(package):
    project, data = package
    with tx.project_transaction(project) as writer:
        assert writer.commit(data, package=True) == {"status": "committed", "files": 4}
        assert all(p.read_bytes() == pair[1] for p, pair in data.items())
        for p in list(data)[1:3]:
            with pytest.raises(tx.TransactionError):
                writer.commit({p: (None, b"overwrite")}, package=True)
        wav = list(data)[2]
        with pytest.raises(tx.TransactionError):
            writer.commit({wav: (wav.read_bytes(), b"overwrite")}, package=True)
        assert wav.read_bytes() == data[wav][1]


def interrupt(project, data):
    def crash():
        raise Crash
    with pytest.raises(Crash), tx.project_transaction(project) as writer:
        writer.commit(data, package=True, verify_result=crash)
    return writer.journal_path


def test_recover_package_including_new_files(package):
    project, data = package
    journal = interrupt(project, data)
    assert journal.exists()
    with tx.project_transaction(project) as writer:
        assert writer.recovery["files"] == 4
    for p, (original, _) in data.items():
        assert p.read_bytes() == original if original is not None else not p.exists()
    assert not journal.exists()


@pytest.mark.parametrize("replace", [True, False])
def test_conflicting_new_asset_is_never_removed(package, replace):
    project, data = package
    journal = interrupt(project, data)
    first, created, wav, last = data
    if replace:
        other = wav.with_suffix(".other")
        other.write_bytes(wav.read_bytes())
        os.replace(other, wav)
    else:
        wav.write_bytes(b"artist revision")
    with pytest.raises(tx.TransactionError, match="recovery needs attention"), tx.project_transaction(project):
        pytest.fail("Should refuse a fresh commit")
    assert first.read_bytes() == b"old" and last.read_bytes() == b"bank"
    assert journal.exists() and wav.exists() and not created.exists()


@pytest.mark.parametrize("bad", ["Originals/SFX/../D.wav", "Originals/SFX/CON.wav", "Originals/SFX/A.exe",
                                 "Originals/SFX/x/extra.wav", "Events/evil.wav", "../project/other.wwu"])
def test_malformed_package_journal_rejected_before_rollback(package, bad):
    project, data = package
    journal = interrupt(project, data)
    doc = json.loads(journal.read_bytes())
    doc["entries"][1]["path"] = bad
    journal.write_text(json.dumps(doc), encoding="utf8")
    with pytest.raises(tx.TransactionError), tx.project_transaction(project):
        pytest.fail()
    assert all(p.read_bytes() == pair[1] for p, pair in data.items())


def test_interrupted_preparation_never_deletes_new_external_file(package):
    project, data = package
    wav = list(data)[2]
    def add_external():
        wav.write_bytes(b"artist")
    with tx.project_transaction(project) as writer:
        with pytest.raises(tx.TransactionError):
            writer.commit(data, package=True, verify_inputs=add_external)
    assert wav.read_bytes() == b"artist"
    assert not list(data)[1].exists()
    assert list(data)[0].read_bytes() == b"old"
