"""Project-scoped, explicit rollback of interrupted WAV publication.

Recovery trusts only paths supplied independently by the caller. A backup
filename, directory listing or editable journal cannot authorize a restore.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat

from .app_paths import get_user_data_dir
from .mono_wav import _assert_version, _check, _digest, _regular, _sync
from .transaction_io import _publish, _sync_directory, _target_handle


def _hash(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _directory(path):
    for parent in (*reversed(path.parents), path):
        meta = parent.lstat()
        if not stat.S_ISDIR(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Unsafe transaction directory: {parent}")


def _canonical(filename, extension):
    path = Path(filename).absolute()
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.suffix.lower() != extension or path.resolve() != path
            or any(part.endswith((" ", ".")) or ":" in part or PureWindowsPath(part).is_reserved()
                   for part in path.parts[1:])):
        raise ValueError(f"Unsafe transaction path: {path}")
    _directory(path.parent)
    return str(path)


def _scope(project):
    if project is None:
        return None
    path = _canonical(project["filePath"], ".wproj")
    guid = project["id"]
    if not isinstance(guid, str) or not guid or not Path(path).is_file():
        raise ValueError("Cannot verify Wwise project identity.")
    return {"filePath": os.path.normcase(path), "id": guid.casefold()}


def _bindings(rows):
    files = {}
    for row in rows:
        path = _canonical(row["filepath"], ".wav")
        key = os.path.normcase(path)
        if key in files:
            raise ValueError(f"Repeated WAV target: {path}")
        sources = sorted([[r["sound_guid"], r["source_guid"]] for r in row.get("sources", [])])
        if any(not all(isinstance(v, str) and v for v in pair) for pair in sources):
            raise ValueError("Missing Sound or source ID.")
        files[key] = (path, sources)
    return files


def _journal(project, files):
    # One pending batch per Wwise project. Standalone calls supply exact paths.
    key = _hash(project if project else sorted(files))
    return get_user_data_dir() / "mono-recovery-v1" / (key + ".json")


@contextmanager
def _exclusive(directory):
    _directory(directory.parent)
    directory.mkdir(mode=0o700, exist_ok=True)
    _directory(directory)
    lock = directory / "recovery.lock"
    if os.path.lexists(lock):
        _regular(lock)
    with lock.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("A mono conversion or recovery is already running.") from exc
        yield


def _read(path, project):
    _directory(path.parent)
    _regular(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Oversized mono recovery journal.")
    def distinct(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Duplicate journal key.")
        return data

    try:
        envelope = json.loads(path.read_bytes(), object_pairs_hook=distinct)
        doc = envelope["data"]
        if (_hash(doc) != envelope["sha256"] or doc["project"] != project or doc["version"] != 1
                or not re.fullmatch("[a-f0-9]{32}", doc["token"])
                or not isinstance(doc["files"], dict) or not doc["files"]):
            raise ValueError()
        for row in doc["files"].values():
            if (not all(re.fullmatch("[a-f0-9]{64}", row[k]) for k in ("sha256", "mono_sha256"))
                    or row["sha256"] == row["mono_sha256"] or not isinstance(row["sources"], list)
                    or any(not isinstance(pair, list) or len(pair) != 2
                           or not all(isinstance(v, str) and v for v in pair) for pair in row["sources"])):
                raise ValueError()
        return doc
    except (KeyError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError(f"Invalid mono recovery journal. Preserve it for inspection: {path}") from exc


def _clear(path, doc):
    if _read(path, doc["project"]) != doc:
        raise ValueError("Mono recovery journal changed.")
    path.unlink()
    _sync_directory(path.parent)


@contextmanager
def publication(rows, project, token):
    """Install a durable journal only after staging and before the first replacement."""
    project = _scope(project)
    files = _bindings(rows)
    path = _journal(project, files)
    doc = None

    def prepare():
        nonlocal doc
        records = {}
        for row in rows:
            key = os.path.normcase(_canonical(row["filepath"], ".wav"))
            records[key] = {"sources": files[key][1], "sha256": row["sha256"], "mono_sha256": row["mono_sha256"]}
            _sync_directory(Path(row["filepath"]).parent)
        payload = {"version": 1, "project": project, "token": token, "files": records}
        data = json.dumps({"sha256": _hash(payload), "data": payload}, sort_keys=True).encode()
        with path.open("xb") as stream:
            stream.write(data)
            _sync(stream)
        _sync_directory(path.parent)
        if _read(path, project) != payload:
            raise ValueError("Mono recovery journal readback mismatch.")
        doc = payload

    with _exclusive(path.parent):
        if os.path.lexists(path):
            raise ValueError(f"Pending WAV recovery. Review it before converting again: {path}")
        try:
            yield prepare
        except BaseException:
            # _rollback removes the backup field only after verified restoration.
            # A second interruption during rollback must leave the journal intact.
            if doc is not None and not any(row.get("backup") for row in rows):
                _clear(path, doc)
            raise
        else:
            _clear(path, doc)


def pending_sources(project):
    """Discover source IDs without opening any audio paths from the journal."""
    scope = _scope(project)
    path = _journal(scope, {})
    if not os.path.lexists(path):
        return []
    with _exclusive(path.parent):
        doc = _read(path, scope)
        return sorted((sound, source) for row in doc["files"].values() for sound, source in row["sources"])


def _inspect(doc, bindings, cancelled):
    if set(doc["files"]) != set(bindings):
        raise ValueError("Pending WAV targets do not match the supplied paths.")
    rows = []
    for key, record in sorted(doc["files"].items()):
        _check(cancelled)
        filename, sources = bindings[key]
        if sources != record["sources"]:
            raise ValueError(f"Changed Sound or source IDs: {filename}")
        # Derive every path from trusted input, never from a journal entry.
        path = Path(filename)
        backup = path.with_name(f"{path.name}.watt-mono-{doc['token']}.bak")
        candidate = backup.with_suffix(".tmp")
        _regular(path)
        actual = _digest(path, cancelled)
        restore = actual == record["mono_sha256"]
        if not restore and actual != record["sha256"]:
            raise ValueError(f"External WAV change, recovery stopped: {path}")
        if restore or os.path.lexists(backup):
            _assert_version(backup, record["sha256"], cancelled)
        if os.path.lexists(candidate):
            _assert_version(candidate, record["mono_sha256"], cancelled)
        rows.append(dict(record, filepath=filename, backup=str(backup), actual_sha256=actual,
                         status="restore" if restore else "original"))
    return rows


def recover_batch(rows, *, project=None, recovery_id=None, cancelled=None, verify_project=None):
    """Preview when recovery_id is omitted. Apply only that exact, unchanged preview."""
    scope = _scope(project)
    bindings = _bindings(rows)
    journal = _journal(scope, bindings)
    with _exclusive(journal.parent):
        doc = _read(journal, scope)
        files = _inspect(doc, bindings, cancelled)
        plan = {"project": scope, "files": files, "recovery_id": _hash([doc, files]), "status": "preview"}
        if recovery_id is None:
            return plan
        if recovery_id != plan["recovery_id"]:
            raise ValueError("Stale WAV recovery plan. Preview the pending batch again.")
        if verify_project:
            verify_project()
        for row in reversed(files):
            _check(cancelled)
            path, backup = Path(row["filepath"]), Path(row["backup"])
            _canonical(path, ".wav")
            if row["status"] == "restore":
                with _target_handle(path) as handle:
                    _assert_version(path, row["mono_sha256"], cancelled)
                    _assert_version(backup, row["sha256"], cancelled)
                    if not os.path.samestat(os.fstat(handle.fileno()), path.lstat()):
                        raise ValueError(f"WAV changed during recovery: {path}")
                    _publish(backup, path, preserve_metadata=True)
                row["status"] = "restored"
            elif os.path.lexists(backup):
                _assert_version(backup, row["sha256"], cancelled)
                backup.unlink()
            _assert_version(path, row["sha256"], cancelled)
            candidate = backup.with_suffix(".tmp")
            if os.path.lexists(candidate):
                _assert_version(candidate, row["mono_sha256"], cancelled)
                candidate.unlink()
            _sync_directory(path.parent)
        _clear(journal, doc)
        plan["status"] = "rolled_back"
        return plan
