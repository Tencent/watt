"""Project-scoped, content-validated WWU lookup for saved Wwise projects.

SQLite stores locations and ownership, never editable XML. The current XML is
always used for the requested definitions. Commits and read-back bypass the DB.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import sqlite3
import xml.etree.ElementTree as ET

from watt.core.app_paths import get_cache_dir
from watt.core.cache_budget import (
    compact_sqlite_if_needed,
    configure_new_sqlite,
    maybe_prune_index_dir,
    should_use_memory_cache,
    touch_cache_file,
)

from .wwu_profiles import ACTOR, MIXER, MUSIC, CONTAINER_SCHEMAS, folder_name, project_schema

EVENTS = "Events"
BANKS = "SoundBanks"
SECTIONS = {ACTOR: "AudioObjects", EVENTS: "Events", BANKS: "SoundBanks", MUSIC: "InteractiveMusic",
            MIXER: "Busses", "Attenuations": "Attenuations", "Conversion Settings": "Conversions",
            "Game Parameters": "GameParameters", "Effects": "Effects", "Switches": "Switches",
            "States": "States", "Modulators": "Modulators", "Triggers": "Triggers",
            "Virtual Acoustics": "VirtualAcoustics", "Audio Devices": "AudioDevices",
            "Dynamic Dialogue": "DynamicDialogue"}
_VERSION = 1
_bypass = ContextVar("uncached_wwu", default=False)


def section_tag(hierarchy, schema):
    """The renamed physical roots each use the new folder name as their XML tag."""
    folder = folder_name(hierarchy, schema)
    return folder if folder != hierarchy else SECTIONS[hierarchy]


def work_unit_root(doc, hierarchy, schema, path):
    """Use identical layout checks for indexed lookups and independent commit verification."""
    roots = doc.findall(f"{section_tag(hierarchy, schema)}/WorkUnit")
    if (doc.tag != "WwiseDocument" or doc.get("Type") != "WorkUnit" or doc.get("SchemaVersion") != schema
            or len(doc) != 1 or len(roots) != 1):
        raise ValueError(f"Unsupported Work Unit schema in {path}")
    if hierarchy == ACTOR:
        unsupported = "ActorMixer" if schema in CONTAINER_SCHEMAS else "PropertyContainer"
        if roots[0].find(f".//ChildrenList/{unsupported}") is not None:
            raise ValueError(f"Unexpected {unsupported} for SchemaVersion {schema} in {path}")
    return roots[0]


@contextmanager
def uncached_reads():
    """Use the independent full traversal for approval, writes and differential tests."""
    token = _bypass.set(True)
    try:
        yield
    finally:
        _bypass.reset(token)


def use_index():
    return not _bypass.get()


@dataclass(frozen=True)
class Unit:
    mode: str
    name: str
    file: Path
    owner_id: str
    root_id: str


def _cache_db_path(project, cache_dir):
    key = hashlib.sha256(os.path.normcase(str(project)).encode()).hexdigest()
    directory = Path(cache_dir) if cache_dir is not None else get_cache_dir() / "wwu-index"
    return directory / f"v{_VERSION}-{key}.sqlite3"


def _database(project, cache_dir, *, memory=False):
    is_disk = False
    try:
        if memory:
            db = sqlite3.connect(":memory:")
        else:
            path = _cache_db_path(project, cache_dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
                raise OSError("Aliased cache path")
            db = sqlite3.connect(path, timeout=2)
            is_disk = True
    except OSError:
        db = sqlite3.connect(":memory:")
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if is_disk:
            configure_new_sqlite(db)
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA cache_size=-65536")
        db.execute("BEGIN IMMEDIATE")
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if ("objects" in tables) != ("files" in tables):
            raise sqlite3.DatabaseError("Incomplete WWU index")
        db.execute("""CREATE TABLE IF NOT EXISTS files(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE, hierarchy TEXT, hash TEXT, catalog TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS objects(
            file INTEGER REFERENCES files ON DELETE CASCADE, guid TEXT, tag TEXT, name TEXT, short_id INTEGER)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_guid ON objects(guid)")
        db.execute("CREATE INDEX IF NOT EXISTS by_file ON objects(file)")
        db.execute("CREATE INDEX IF NOT EXISTS by_short ON objects(short_id) WHERE short_id IS NOT NULL")
        return db
    except sqlite3.Error:
        db.close()
        raise


def _read(path):
    with path.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > 128 * 1024 * 1024:
            raise ValueError(f"Work Unit exceeds size limit: {path}")
        data = stream.read()
    if len(data) > 128 * 1024 * 1024:
        raise ValueError(f"Work Unit exceeds size limit: {path}")
    return data, hashlib.sha256(data).hexdigest()


def _xml(data, path):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError(f"Unsupported XML declaration: {path}")
    try:
        return ET.fromstring(data)
    except (ET.ParseError, LookupError) as exc:
        raise ValueError(f"Cannot read {path}: {exc}") from exc


def _objects(unit, parents=None):
    """Only ChildrenList edges own objects. References must not create duplicate definitions."""
    stack = [(unit, "", "")]
    while stack:
        node, suffix, parent = stack.pop()
        guid = node.get("ID", "").upper()
        link = node.tag == "WorkUnit" and node.get("PersistMode") == "Reference"
        yield node, guid, suffix, parent, link
        if not link:
            for children in node.findall("ChildrenList"):
                if parents is not None:
                    parents.update((child, node) for child in children)
                stack.extend((child, suffix + "\\" + child.get("Name", ""), guid) for child in children)


def _batches(values, size=400):
    values = sorted(set(values))
    for start in range(0, len(values), size):
        yield values[start:start + size]


class WorkUnitIndex:
    def __init__(self, path, db, cancelled):
        self.path, self.db, self.cancelled = path, db, cancelled
        data, self.project_hash = _read(path)
        doc = _xml(data, path)
        self.project = doc.find("ProjectInfo/Project")
        self.schema = project_schema(doc)
        physical = {parts[0].casefold() for item in self.project.findall("PhysicalFolderList/PhysicalFolder")
                    if (parts := PureWindowsPath(item.get("Path", "")).parts)}
        self.declared = {name for name in SECTIONS if folder_name(name, self.schema).casefold() in physical}
        # The path and old WWU hashes may survive an interrupted in-place migration.
        # Never reuse previously parsed definitions across project schemas.
        if db.execute("PRAGMA user_version").fetchone()[0] != int(self.schema):
            db.execute("DELETE FROM files")
            db.execute(f"PRAGMA user_version={int(self.schema)}")
        self.stats = dict.fromkeys(("files", "parsed", "reused", "added", "modified", "removed",
                                    "bytes_hashed", "target_files"), 0)
        self.units, self.links = {}, {}
        self._records, self._files = {}, {}
        self._trees, self._visited = OrderedDict(), set()

    def _check(self):
        if self.cancelled():
            raise InterruptedError("Operation cancelled.")

    def _folders(self, hierarchy):
        root = self.path.parent
        hierarchy = folder_name(hierarchy, self.schema)
        folders = set()
        for entry in self.project.findall("PhysicalFolderList/PhysicalFolder"):
            folder = PureWindowsPath(entry.get("Path", ""))
            if not folder.parts or folder.parts[0].casefold() != hierarchy.casefold():
                continue
            path = root.joinpath(*folder.parts)
            if (".." in folder.parts or any(":" in part for part in folder.parts)
                    or not path.is_dir() or path.resolve() != path):
                raise ValueError(f"Missing or aliased physical folder: {path}")
            folders.add(path)
        if not folders:
            raise ValueError(f"No {hierarchy} physical folders declared in the project.")
        return sorted(folders)

    def _record(self, hierarchy, path, key, data, digest):
        doc = _xml(data, path)
        unit = work_unit_root(doc, hierarchy, self.schema, path)
        uid = doc.get("ID", "").upper()
        if not uid or uid != unit.get("ID", "").upper():
            raise ValueError(f"Missing or inconsistent Work Unit ID in {path}")
        links, rows = [], []
        for node, guid, suffix, parent, link in _objects(unit):
            if link:
                links.append((guid, suffix, parent))
            elif guid:
                short = node.get("ShortID", "")
                number = int(short) if short.isdecimal() and len(short) <= 10 else None
                rows.append((guid, node.tag, node.get("Name", ""), number))
        metadata = [uid, unit.get("PersistMode", ""), unit.get("Name", ""), unit.get("OwnerID", "").upper(),
                    doc.get("RootDocumentID", "").upper(), links]
        cursor = self.db.execute("INSERT INTO files(path,hierarchy,hash,catalog) VALUES(?,?,?,?)",
                                 (key, hierarchy, digest, json.dumps(metadata, ensure_ascii=False)))
        fid = cursor.lastrowid
        self.db.executemany("INSERT INTO objects VALUES(?,?,?,?,?)", ((fid, *row) for row in rows))
        self._record_details(fid, unit)
        return fid, metadata

    def _record_details(self, fid, unit):
        """Optional secondary catalog. Reuse XML already parsed for a changed file."""

    def refresh(self, hierarchy):
        self._check()
        if hierarchy in self.units:
            return
        folders = self._folders(hierarchy)
        previous = {key: (fid, sha, meta) for fid, key, sha, meta in self.db.execute(
            "SELECT id,path,hash,catalog FROM files WHERE hierarchy=?", (hierarchy,))}
        units, links = {}, defaultdict(list)
        for folder in folders:
            for path in sorted(folder.iterdir()):
                if path.suffix.lower() != ".wwu":
                    continue
                self._check()
                if path.resolve() != path:
                    raise ValueError(f"Work Unit is outside the project or aliased: {path}")
                key = path.relative_to(self.path.parent).as_posix()
                data, sha = _read(path)
                self.stats["bytes_hashed"] += len(data)
                self.stats["files"] += 1
                old = previous.pop(key, None)
                if old and old[1] == sha:
                    self.stats["reused"] += 1
                    try:
                        fid, metadata = old[0], json.loads(old[2])
                        if (not isinstance(metadata, list) or len(metadata) != 6
                                or not all(isinstance(value, str) for value in metadata[:5])
                                or not isinstance(metadata[5], list)
                                or any(not isinstance(row, list) or len(row) != 3
                                       or not all(isinstance(v, str) for v in row) for row in metadata[5])):
                            raise ValueError("Invalid WWU catalog")
                    except (TypeError, ValueError) as exc:
                        raise sqlite3.DatabaseError(f"Invalid WWU catalog in {key}") from exc
                else:
                    if old:
                        self.db.execute("DELETE FROM files WHERE id=?", (old[0],))
                    fid, metadata = self._record(hierarchy, path, key, data, sha)
                    self.stats["modified" if old else "added"] += 1
                    self.stats["parsed"] += 1
                uid, mode, name, owner, root_id, references = metadata
                if uid in units:
                    raise ValueError(f"Duplicate Work Unit ID in {path}")
                units[uid] = Unit(mode, name, path, owner, root_id)
                self._records[fid] = (hierarchy, uid, path, sha)
                self._files[(hierarchy, uid)] = fid
                for ref_id, suffix, parent in references:
                    links[ref_id].append((uid, suffix, parent))
        self.db.executemany("DELETE FROM files WHERE id=?", ((v[0],) for v in previous.values()))
        self.stats["removed"] += len(previous)
        self.units[hierarchy], self.links[hierarchy] = units, links
        self._check()

    def _target_files(self, hierarchy, ids):
        files = set()
        for batch in _batches(ids):
            self._check()
            marks = ",".join("?" for _ in batch)
            for fid, in self.db.execute(f"SELECT file FROM objects WHERE guid IN ({marks})", batch):
                if fid in self._records and self._records[fid][0] == hierarchy:
                    files.add(fid)
        return sorted(files, key=lambda fid: self._records[fid][2])

    def matches(self, hierarchy, ids, *, ancestors=None):
        """Optionally collect nearest-first owning nodes up to each local Work Unit."""
        if hierarchy not in self.units:
            raise ValueError(f"Hierarchy not loaded: {hierarchy}")
        targets = {guid.upper() for guid in ids}
        result = defaultdict(list)
        for fid in self._target_files(hierarchy, targets):
            self._check()
            _, uid, _, _ = self._records[fid]
            parents = {} if ancestors is not None else None
            for node, guid, suffix, _, link in _objects(self.unit_root(hierarchy, uid), parents):
                if not link and guid in targets:
                    result[guid].append((uid, suffix, node))
                    if ancestors is not None:
                        chain = ancestors[node] = []
                        parent = parents.get(node)
                        while parent is not None:
                            chain.append(parent)
                            parent = parents.get(parent)
        return result

    def unit_root(self, hierarchy, uid):
        """Load a requested definition or a nested unit using the very same file fingerprint."""
        self._check()
        fid = self._files[hierarchy, uid]
        if fid in self._trees:
            self._trees.move_to_end(fid)
            return self._trees[fid]
        _, _, path, digest = self._records[fid]
        data, current = _read(path)
        if current != digest:
            raise ValueError(f"Work Unit changed during lookup: {path}")
        doc = _xml(data, path)
        unit = work_unit_root(doc, hierarchy, self.schema, path)
        if unit.get("ID", "").upper() != uid:
            raise ValueError(f"Inconsistent Work Unit index: {path}")
        self._trees[fid] = unit
        if len(self._trees) > 8:
            self._trees.popitem(last=False)
        self._visited.add(fid)
        self.stats["target_files"] = len(self._visited)
        return unit

    def named_ids(self, hierarchy, tag, name):
        """Keep all matching definitions. A name alone never resolves a collision."""
        rows = self.db.execute("SELECT guid,file,name FROM objects WHERE tag=?", (tag,))
        return {guid for guid, fid, label in rows if fid in self._records
                and self._records[fid][0] == hierarchy and label.casefold() == name.casefold()}

    def short_id_matches(self, hierarchy, ids, *, tag=None):
        """Return every serialized ShortID candidate. Converted media IDs are a separate namespace."""
        if hierarchy not in self.units:
            raise ValueError(f"Hierarchy not loaded: {hierarchy}")
        result = defaultdict(list)
        for batch in _batches(ids):
            self._check()
            marks = ",".join("?" for _ in batch)
            rows = self.db.execute(f"""SELECT short_id, guid, tag, name, file FROM objects
                WHERE short_id IN ({marks}) ORDER BY short_id, guid, name""", batch)
            for number, guid, obj_type, name, fid in rows:
                if fid not in self._records or (tag and tag != obj_type):
                    continue
                section, uid, path, _ = self._records[fid]
                if section == hierarchy:
                    result[number].append({"guid": guid, "name": name, "type": obj_type,
                                           "work_unit": str(path), "work_unit_id": uid})
        return dict(result)

    def verify(self):
        self._check()
        if _read(self.path)[1] != self.project_hash:
            raise ValueError(f"Project changed during lookup: {self.path}")
        pending = list(self._visited)
        checked = set()
        while pending:
            self._check()
            fid = pending.pop()
            if fid in checked:
                continue
            checked.add(fid)
            hierarchy, uid, path, expected = self._records[fid]
            pending.extend(self._files[hierarchy, parent] for parent, _, _ in self.links[hierarchy].get(uid, []))
            if path.resolve() != path or _read(path)[1] != expected:
                raise ValueError(f"Work Unit changed during lookup: {path}")

    def duplicate_ids(self, hierarchy, ids, tag):
        duplicates = set()
        for batch in _batches(ids):
            marks = ",".join("?" for _ in batch)
            rows = self.db.execute(f"""SELECT guid FROM objects JOIN files ON files.id=objects.file
                WHERE tag=? AND hierarchy=? AND guid IN ({marks}) GROUP BY guid HAVING COUNT(*)>1""",
                                   (tag, hierarchy, *batch))
            duplicates.update(guid for guid, in rows)
        return duplicates

    def digests(self):
        return {path: sha for _, _, path, sha in self._records.values()}

    def digest(self):
        """Deterministic diagnostic for differential tests, independent of SQLite row IDs."""
        digest = hashlib.sha256(self.project_hash.encode())
        for hierarchy in sorted(self.units):
            for sql in ("SELECT path,hash,catalog FROM files WHERE hierarchy=? ORDER BY path",
                        """SELECT path,guid,tag,name,short_id FROM objects JOIN files ON files.id=objects.file
                           WHERE hierarchy=? ORDER BY path,guid,tag,name,short_id"""):
                for row in self.db.execute(sql, (hierarchy,)):
                    digest.update(json.dumps(row, ensure_ascii=False).encode())
        return digest.hexdigest()


@contextmanager
def open_index(project_path, hierarchies, cancelled=lambda: False, *, cache_dir=None, index_type=WorkUnitIndex):
    """Validate every requested WWU by SHA-256, atomically refresh only changed definitions."""
    path = Path(project_path).resolve()
    use_default_pool = cache_dir is None
    if not use_index() or cache_dir == ":memory:":
        use_memory_only = True
    elif use_default_pool:
        use_memory_only = should_use_memory_cache(path, get_cache_dir() / "wwu-index")
    else:
        use_memory_only = False
    db = None
    disk_path = None
    existed = False
    committed = False
    try:
        requested = tuple(dict.fromkeys(hierarchies))
        for memory in ((True,) if use_memory_only else (False, True)):
            try:
                candidate = None if memory else _cache_db_path(path, cache_dir)
                existed = bool(candidate is not None and candidate.exists())
                db = _database(path, cache_dir, memory=memory)
                index = index_type(path, db, cancelled)
                for hierarchy in requested:
                    index.refresh(hierarchy)
                if memory:
                    index.stats["memory_fallback"] = True
                else:
                    attached = db.execute("PRAGMA database_list").fetchone()
                    if attached and attached[2]:
                        disk_path = Path(attached[2])
                break
            except sqlite3.Error:
                # A locked or damaged cache must never hide invalid XML or replace another writer's DB.
                if db is not None:
                    db.close()
                    db = None
                if memory:
                    raise
        yield index
        index.verify()
        db.commit()
        committed = True
        if disk_path is not None:
            compact_sqlite_if_needed(db)
    except sqlite3.Error as exc:
        raise ValueError(f"Could not use the WWU index for {path}: {exc}") from exc
    finally:
        if db is not None:
            db.close()
        if committed and disk_path is not None and disk_path.is_file() and not disk_path.is_symlink():
            touch_cache_file(disk_path)
            if use_default_pool:
                maybe_prune_index_dir(disk_path.parent, protect=disk_path, force=not existed)
