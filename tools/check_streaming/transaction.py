"""Durable, project-locked WWU commits shared by the offline tools."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import time
import uuid
from xml.etree import ElementTree
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from watt.core.app_paths import get_user_data_dir
from watt.core.transaction_io import _publish, _sync_directory, _target_handle
from ..wwu_profiles import ACTOR, folder_name


class TransactionError(RuntimeError):
    def __init__(self, message, *, status="failed", journal_path=None, details=None, recovery=None):
        super().__init__(str(message))
        self.status = status
        self.journal_path = str(journal_path) if journal_path else None
        self.details = details or {}
        self.recovery = recovery

    def as_plan(self, project):
        """Keep the previous transaction's recovery distinct from this attempt's outcome."""
        plan = {"backend": "wwu", "project_file": str(project),
                "transaction": {"status": self.status, "journal_path": self.journal_path, "details": self.details}}
        if self.recovery:
            plan["recovery"] = self.recovery
        return plan


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _regular(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise TransactionError(f"Expected an unlinked regular file: {path}")
    return info


def _directories(path):
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise TransactionError(f"Unsafe directory in transaction path: {parent}")


def _create_directories(path):
    missing = []
    while not os.path.lexists(path):
        missing.append(path)
        path = path.parent
    _directories(path)
    for directory in reversed(missing):
        directory.mkdir(mode=0o700, exist_ok=True)
        _directories(directory)
        _sync_directory(directory.parent)


def _write_new(path, data):
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())


def _write_json(path, data):
    # This name belongs exclusively to the locked WATT journal directory.
    staged = path.with_suffix(".next")
    if os.path.lexists(staged):
        _regular(staged)
        staged.unlink()
    _write_new(staged, json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    _publish(staged, path)


_locked_directory = ContextVar("wwu_locked_directory", default=None)


def _transaction_directory(project):
    key = _digest(os.fsencode(os.path.normcase(str(project.parent))))
    directory = get_user_data_dir() / "wwu_transactions" / key
    if directory.resolve().is_relative_to(project.parent):
        raise TransactionError("Work-unit journals must be stored outside the Wwise project.")
    return directory


def _read_generation(directory):
    path = directory / "recovery.json"
    try:
        _directories(directory)
        _regular(path)
    except FileNotFoundError:
        return None  # Keep the original plan format for projects with no recoveries.
    try:
        data = json.loads(path.read_bytes())
        nonce = data["generation"]
        if (data["project_key"] != directory.name or not isinstance(nonce, str)
                or not re.fullmatch("[a-f0-9]{32}", nonce)):
            raise ValueError("Invalid project or recovery generation")
        return nonce
    except (KeyError, ValueError, TypeError) as exc:
        raise TransactionError(f"Invalid WWU recovery marker: {path}") from exc


def plan_recovery_generation(project):
    directory = _transaction_directory(Path(os.path.abspath(project)))
    generation = _read_generation(directory)
    # A concurrent preview can see the new marker before the journal is retired.
    # Never authorize that preview, even if its bytes match the recovered project.
    # The writer's own pre-install verification runs with its journal already live.
    if directory != _locked_directory.get():
        try:
            _regular(directory / "pending.json")
        except FileNotFoundError:
            pass
        else:
            return "pending"
    return generation


@contextmanager
def _project_lock(project):
    with project.open("rb") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                # Mandatory Windows locks would prevent readers if this overlapped XML bytes.
                handle.seek(1 << 40)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise TransactionError(f"Project is locked: {project}", status="locked") from exc
        yield


def _relative_work_unit(relative, *, actor_root=ACTOR, allow_events=False, package=False, created=False):
    rel = Path(relative)
    roots = (actor_root, "Events") if allow_events else (actor_root,)
    # Journals contain canonical project-relative POSIX paths on every host.
    # Check Windows device names, streams and aliases even when reading on POSIX.
    if package:
        roots = (actor_root, "Events", "SoundBanks")
    audio = (package and created and len(rel.parts) == 3 and rel.parts[:2] == ("Originals", "SFX")
             and rel.suffix.lower() == ".wav")
    if (rel.anchor or len(rel.parts) < 2 or relative != rel.as_posix()
            or not (audio or (rel.parts[0] in roots and rel.suffix.lower() == ".wwu"))
            or any(part.endswith((" ", ".")) or re.search(r'[<>:"/\\|?*\x00-\x1f]', part)
                   or PureWindowsPath(part).is_reserved() for part in rel.parts)):
        raise TransactionError(f"Invalid work-unit path: {relative}")
    return rel


def _work_unit(project, relative, *, actor_root=ACTOR, allow_events=False, package=False, created=False):
    path = project.parent / _relative_work_unit(relative, actor_root=actor_root, allow_events=allow_events,
                                                package=package, created=created)
    _directories(path.parent)
    if path.resolve() != path:
        raise TransactionError(f"Aliased work-unit path: {relative}")
    return path


def _writable(path):
    info = _regular(path)
    if not info.st_mode & 0o222 or not os.access(path, os.W_OK):
        raise TransactionError(f"Read-only work unit (check checkout/permissions): {path}")
    return info


def _check_handle(path, handle, expected_hash):
    if not os.path.samestat(os.fstat(handle.fileno()), _writable(path)):
        raise TransactionError(f"Work-unit identity changed: {path}", status="conflict")
    handle.seek(0)
    if _digest(handle.read()) != expected_hash:
        raise TransactionError(f"Work-unit contents changed: {path}", status="conflict")


def _check(callback):
    if callback and callback() is False:
        raise TransactionError("Transaction verification failed.", status="conflict")


class ProjectTransaction:
    def __init__(self, project, directory):
        self.project = project
        self.directory = directory
        self.journal_path = directory / "pending.json"
        self.recovery = {"status": "none", "files": 0}
        project_bytes = project.read_bytes()
        try:
            document = ElementTree.fromstring(project_bytes)
            self.actor_root = folder_name(ACTOR, document.get("SchemaVersion"))
            project_node = document.find("ProjectInfo/Project")
        except ElementTree.ParseError as exc:
            raise TransactionError(f"Could not read project identity from {project}: {exc}") from exc
        self.project_identity = (project_node.get("ID") if project_node is not None else None) or _digest(project_bytes)

    def _files(self, doc, i):
        entry = doc["entries"][i]
        path = _work_unit(self.project, entry["path"], actor_root=self.actor_root, allow_events=doc["version"] == 2,
                          package=doc["version"] == 3, created=entry["old"] is None)
        archive = self.directory / doc["id"]
        stage = path.with_name(f".watt-{doc['id']}-{i}.tmp")
        return path, archive / f"{i}.old", archive / f"{i}.new", stage

    def _load(self):
        _regular(self.journal_path)
        doc = json.loads(self.journal_path.read_bytes())
        # Version 1 only ever authorized Actor-Mixer writes. A pending cleanup
        # must be recoverable from any tool without widening its next commit.
        version = doc["version"]
        if (type(version) is not int or version not in (1, 2, 3) or
                (version == 2 and doc.get("operation") != "clean_redundant") or
                (version == 3 and doc.get("operation") != "smart_reference_copy") or
                os.path.normcase(doc["project"]) != os.path.normcase(str(self.project)) or
                doc.get("project_identity", self.project_identity if version == 1 else None) != self.project_identity or
                not re.fullmatch("[a-f0-9]{32}", doc["id"]) or
                not isinstance(doc["entries"], list) or not doc["entries"] or
                doc["phase"] not in {"preparing", "ready", "committed", "rolled_back"}):
            raise ValueError("Invalid project transaction journal")
        seen = set()
        for entry in doc["entries"]:
            # Validate the whole journal before restoring anything. Check actual
            # directories per intended write so one missing tree cannot block
            # recovery of independent files that still match their new hashes.
            created = version == 3 and entry["old"] is None
            path = _relative_work_unit(entry["path"], actor_root=self.actor_root, allow_events=version == 2,
                                       package=version == 3, created=created)
            keys = ("new",) if created else ("old", "new")
            if (path in seen or not all(re.fullmatch("[a-f0-9]{64}", entry[k]) for k in keys)
                    or not isinstance(entry["mtime_ns"], int)):
                raise ValueError("Invalid work-unit entry in transaction journal")
            seen.add(path)
        return doc

    def _cleanup(self, doc):
        archive = self.directory / doc["id"]
        retained = []
        if os.path.lexists(archive):
            _directories(archive)
            for i, entry in enumerate(doc["entries"]):
                for key in ("old", "new"):
                    blob = archive / f"{i}.{key}"
                    if os.path.lexists(blob):
                        _regular(blob)
                        if _digest(blob.read_bytes()) != entry[key]:
                            if doc["phase"] != "preparing":
                                raise ValueError(f"Unexpected contents in backup: {blob}")
                            # A crash can interrupt a private backup before it is durable. No
                            # target was touched in this phase; retain unidentified bytes.
                            retained.append(str(blob))
                            continue
                        blob.unlink()
                for suffix in ("json", "next"):
                    marker = archive / f"{i}.stage.{suffix}"
                    if os.path.lexists(marker):
                        _regular(marker)
                        marker.unlink()
            for name in ("progress.json", "progress.next"):
                file = archive / name
                if os.path.lexists(file):
                    _regular(file)
                    file.unlink()
            if not retained:
                archive.rmdir()  # Preserve any unrecognized files.
        self.journal_path.unlink()
        _sync_directory(self.directory)
        return retained

    def _discard_stage(self, doc, index):
        entry = doc["entries"][index]
        _, old, new, stage = self._files(doc, index)
        if not os.path.lexists(stage):
            return
        info = _regular(stage)
        data = stage.read_bytes()
        if data and _digest(data) not in (entry["old"], entry["new"]):
            # Prove ownership of a partial write by both the recorded file identity and
            # its contents. Never delete unrelated bytes placed at a staging path.
            marker = old.parent / f"{index}.stage.json"
            _regular(marker)
            owner = json.loads(marker.read_bytes())
            blob = {"old": old, "new": new}[owner["payload"]]
            _regular(blob)
            expected = blob.read_bytes()
            if (owner["identity"] != [info.st_dev, info.st_ino] or not info.st_ino
                    or _digest(expected) != entry[owner["payload"]] or not expected.startswith(data)):
                raise TransactionError(f"Unrecognized staged work unit: {stage}", status="conflict")
        stage.unlink()

    def _owned_creation(self, doc, index, path):
        """A same-content replacement at the same path still belongs to someone else."""
        marker = self.directory / doc["id"] / f"{index}.stage.json"
        _regular(marker)
        owner = json.loads(marker.read_bytes())
        info = path.lstat()
        if (not info.st_ino or owner["identity"] != [info.st_dev, info.st_ino]
                or owner["payload"] != "new"):
            raise TransactionError(f"Created file identity changed: {path}", status="conflict")
        return info

    def _undo_creation(self, doc, index):
        path, _, _, stage = self._files(doc, index)
        if not os.path.lexists(path):
            return None
        info = self._owned_creation(doc, index, path)
        if os.name != "nt" and info.st_nlink == 2 and os.path.lexists(stage):
            # POSIX publication uses link/unlink. A crash may leave both names.
            if os.path.samestat(info, stage.lstat()):
                stage.unlink()
        with _target_handle(path) as handle:
            _check_handle(path, handle, doc["entries"][index]["new"])
            self._owned_creation(doc, index, path)
            path.unlink()
        _sync_directory(path.parent)
        return str(path)

    def _install(self, doc, index, *, restore=False, mark_intent=None):
        entry = doc["entries"][index]
        path, old, new, stage = self._files(doc, index)
        expect, want = ("new", "old") if restore else ("old", "new")
        blob = old if restore else new
        _regular(blob)
        payload = blob.read_bytes()
        if _digest(payload) != entry[want]:
            raise TransactionError(f"Transaction backup failed verification: {blob}")
        created = entry["old"] is None
        if created and (restore or os.path.lexists(path)):
            raise TransactionError(f"Refusing to overwrite a new target: {path}", status="conflict")
        with (nullcontext() if created else _target_handle(path)) as handle:
            if not created:
                _check_handle(path, handle, entry[expect])
            if restore:
                self._discard_stage(doc, index)
            elif os.path.lexists(stage):
                raise TransactionError(f"Staging path already exists: {stage}", status="conflict")
            if mark_intent:
                mark_intent()
            with stage.open("xb") as stream:
                stage_info = os.fstat(stream.fileno())
                _write_json(blob.parent / f"{index}.stage.json", {
                    "identity": [stage_info.st_dev, stage_info.st_ino], "payload": want,
                })
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if not os.path.samestat(stage_info, _regular(stage)):
                raise TransactionError(f"Staging identity changed: {stage}", status="conflict")
            if not created and os.name != "nt":
                info = os.fstat(handle.fileno())
                if (stage_info.st_uid, stage_info.st_gid) != (info.st_uid, info.st_gid):
                    os.chown(stage, info.st_uid, info.st_gid)
                shutil.copystat(path, stage, follow_symlinks=False)
            if not created:
                current = path.stat()
                os.utime(stage, ns=(current.st_atime_ns, entry["mtime_ns"] if restore else time.time_ns()))
                _check_handle(path, handle, entry[expect])
            if not os.path.samestat(stage_info, _regular(stage)) or _digest(stage.read_bytes()) != entry[want]:
                raise TransactionError(f"Staged work unit changed: {stage}", status="conflict")
            if not created:
                _publish(stage, path, preserve_metadata=True)
            elif os.name == "nt":
                os.rename(stage, path)  # Windows refuses an existing destination.
            else:
                os.link(stage, path, follow_symlinks=False)
                stage.unlink()
                _sync_directory(path.parent)
        with _target_handle(path) as written:
            _check_handle(path, written, entry[want])
            os.fsync(written.fileno())

    def recover(self, *, cleanup_only=False):
        if not os.path.lexists(self.journal_path):
            return self.recovery
        restored = []
        conflicts = []
        try:
            doc = self._load()
            if cleanup_only and doc["phase"] != "committed":
                raise ValueError("Expected a committed work-unit journal for cleanup")
            previous = None if cleanup_only else _read_generation(self.directory)
            if doc["phase"] == "ready":
                archive = self.directory / doc["id"]
                _directories(archive)
                progress = archive / "progress.json"
                _regular(progress)
                count = json.loads(progress.read_bytes())["intended"]
                if type(count) != int or not 0 <= count <= len(doc["entries"]):
                    raise ValueError("Invalid work-unit transaction progress")
                for i in reversed(range(count)):
                    entry = doc["entries"][i]
                    try:
                        path, _, _, _ = self._files(doc, i)
                        if entry["old"] is None:
                            removed = self._undo_creation(doc, i)
                            if removed:
                                restored.append(removed)
                            self._discard_stage(doc, i)
                            continue
                        _regular(path)
                        digest = _digest(path.read_bytes())
                        if digest == entry["new"]:
                            self._install(doc, i, restore=True)
                            restored.append(str(path))
                        elif digest != entry["old"]:
                            raise ValueError(f"External changes to {path}")
                        self._discard_stage(doc, i)
                    except (OSError, ValueError, KeyError, TypeError, TransactionError) as exc:
                        conflicts.append(str(exc))
                if conflicts:
                    raise ValueError("; ".join(conflicts))
                doc["phase"] = "rolled_back"
                _write_json(self.journal_path, doc)
            if not cleanup_only:
                # Invalidate every approval for this project before retiring the
                # journal. A failed publication leaves recovery retryable.
                if _read_generation(self.directory) != previous:
                    raise ValueError("WWU recovery marker changed during recovery")
                generation = uuid.uuid4().hex
                _write_json(self.directory / "recovery.json",
                            {"project_key": self.directory.name, "generation": generation})
                if _read_generation(self.directory) != generation:
                    raise ValueError("Cannot verify the WWU recovery marker")
            retained = self._cleanup(doc)
            self.recovery = {"status": doc["phase"], "files": len(restored), "restored": restored}
            if retained:
                self.recovery["retained_backups"] = retained
            return self.recovery
        except (KeyError, OSError, ValueError, TypeError, TransactionError) as exc:
            raise TransactionError(
                f"Work-unit recovery needs attention: {exc}. Journal: {self.journal_path}",
                status="recovery_required", journal_path=self.journal_path,
                details={"restored": restored, "conflicts": conflicts},
            ) from exc

    def commit(self, candidates, *, is_cancelled=None, verify_inputs=None, verify_result=None, allow_events=False,
               package=False):
        """Only package creation allows new files (old payload None) and SoundBank edits."""
        if type(package) is not bool or (package and allow_events):
            raise TransactionError("Invalid package transaction permissions.")
        if type(allow_events) is not bool:
            raise TransactionError("Expected a boolean Events permission.")

        def check_cancel():
            if is_cancelled and is_cancelled():
                raise TransactionError("Work-unit commit cancelled.", status="cancelled")

        def check_all_inputs():
            check_cancel()
            _check(verify_inputs)

        entries = []
        payloads = []
        normalized = set()
        try:
            for key, (original, candidate) in sorted(candidates.items(), key=lambda item: str(item[0])):
                check_cancel()
                rel = Path(key).relative_to(self.project.parent).as_posix()
                created = package and original is None
                path = _work_unit(self.project, rel, actor_root=self.actor_root, allow_events=allow_events,
                                  package=package, created=created)
                if (path in normalized or not (created or isinstance(original, bytes))
                        or not isinstance(candidate, bytes) or not candidate):
                    raise ValueError(f"Invalid or duplicate work-unit candidate: {path}")
                normalized.add(path)
                if created:
                    if os.path.lexists(path):
                        raise TransactionError(f"New file already exists: {path}", status="conflict")
                    entries.append({"path": rel, "old": None, "new": _digest(candidate), "mtime_ns": 0})
                    payloads.append((None, candidate))
                    continue
                info = _writable(path)
                with _target_handle(path) as handle:
                    _check_handle(path, handle, _digest(original))
                if original == candidate:
                    continue
                entries.append(
                    {"path": rel, "old": _digest(original), "new": _digest(candidate), "mtime_ns": info.st_mtime_ns}
                )
                payloads.append((original, candidate))
            if not entries:
                check_all_inputs()
                _check(verify_result)
                return {"status": "committed", "files": 0}
            if os.path.lexists(self.journal_path):
                raise TransactionError(
                    "Unfinished work-unit transaction.", status="recovery_required", journal_path=self.journal_path
                )
            doc = {"version": 1, "project": str(self.project), "project_identity": self.project_identity,
                   "id": uuid.uuid4().hex, "phase": "preparing", "entries": entries}
            if allow_events:
                doc.update(version=2, operation="clean_redundant")
            if package:
                doc.update(version=3, operation="smart_reference_copy")
            archive = self.directory / doc["id"]
            if os.path.lexists(archive):
                raise ValueError(f"Transaction directory already exists: {archive}")
            _write_json(self.journal_path, doc)
            archive.mkdir(mode=0o700)
            _sync_directory(self.directory)
            for i, (original, candidate) in enumerate(payloads):
                check_cancel()
                _, old, new, stage = self._files(doc, i)
                if os.path.lexists(stage):
                    raise ValueError(f"Staging path already exists: {stage}")
                if original is not None:
                    _write_new(old, original)
                _write_new(new, candidate)
            progress = archive / "progress.json"
            _write_json(progress, {"intended": 0})
            doc["phase"] = "ready"
            _write_json(self.journal_path, doc)
            check_all_inputs()
            for i in range(len(entries)):
                check_cancel()
                self._install(doc, i, mark_intent=lambda: _write_json(progress, {"intended": i + 1}))
            check_cancel()
            _check(verify_result)
            # Read every target after the batch, including files replaced early on.
            for i, entry in enumerate(entries):
                check_cancel()
                path, _, _, _ = self._files(doc, i)
                if entry["old"] is None:
                    self._owned_creation(doc, i, path)
                _regular(path)
                if _digest(path.read_bytes()) != entry["new"]:
                    raise TransactionError(f"Work unit changed before finalization: {path}", status="conflict")
            doc["phase"] = "committed"
            _write_json(self.journal_path, doc)
        except Exception as exc:
            if os.path.lexists(self.journal_path):
                recovered = self.recover()
                raise TransactionError(f"{exc} ({recovered['status']})", status=getattr(exc, "status", "rolled_back"),
                                       details=recovered) from exc
            if isinstance(exc, TransactionError):
                raise
            raise TransactionError(str(exc)) from exc
        # The durable marker is the commit boundary. Cleanup failure cannot turn a
        # fully verified batch into a reported rollback or zero modifications.
        try:
            self.recover(cleanup_only=True)
        except TransactionError as exc:
            return {"status": "committed_cleanup_pending", "files": len(entries),
                    "journal": str(self.journal_path), "cleanup_error": str(exc)}
        return {"status": "committed", "files": len(entries)}


@contextmanager
def project_transaction(project: Path, *, verify_guard=None):
    project = Path(os.path.abspath(project))
    if project.suffix.lower() != ".wproj":
        raise TransactionError(f"Expected a Wwise project file: {project}")
    _directories(project.parent)
    _regular(project)
    directory = _transaction_directory(project)
    with _project_lock(project):
        siblings = [child for child in project.parent.iterdir() if child.suffix.casefold() == ".wproj"]
        if siblings != [project]:
            raise TransactionError("Multiple .wproj files share this work-unit directory.", status="conflict")
        _check(verify_guard)
        _create_directories(directory)
        tx = ProjectTransaction(project, directory)
        previous = tx.recover().copy()
        token = _locked_directory.set(directory)
        try:
            yield tx
        except Exception as exc:
            if previous["status"] == "none":
                raise
            # Recovery can invalidate a preview taken from a partially installed batch.
            # A later rollback may also have overwritten tx.recovery by this point.
            files = previous["files"]
            raise TransactionError(
                f"{exc} Previous WWU transaction"
                f" {previous['status']} ({files} file{'s' if files != 1 else ''} restored).",
                status=getattr(exc, "status", "failed"),
                journal_path=getattr(exc, "journal_path", None),
                details=getattr(exc, "details", None),
                recovery=previous,
            ) from exc
        finally:
            _locked_directory.reset(token)
