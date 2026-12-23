"""Read-only object and reference lookups for a saved Wwise project.

Definitions, hierarchy edges and cross-references are distinct. Only definitions
own GUIDs. Cached rows are local to a single file, so e.g. a moved Work Unit or
a repaired target can be resolved without re-indexing its referrers.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
import json
from pathlib import Path, PurePath, PureWindowsPath
import re
import zlib

from .check_streaming.event_wwu import _action_type
from .check_streaming.wwu import project_sources, resolve_unit
from .event_targets import ZERO_GUID, is_global_action
from . import wwu_index
from .wwu_index import SECTIONS, WorkUnitIndex, _batches, open_index


_GUID = re.compile(r"\{[A-F0-9]{8}-(?:[A-F0-9]{4}-){3}[A-F0-9]{12}\}")


def _ids(values):
    if isinstance(values, str):
        values = [values]
    return {key.upper() for key in values if key}


def _reserved(root):
    """Collect identifiers outside ChildrenList too, without creating false definitions."""
    guids, numbers = set(), set()
    for node in root.iter():
        for key, value in node.attrib.items():
            if "{" in value:
                guids.update(_GUID.findall(value.upper()))
            if key == "ShortID" or (node.tag in {"File", "MediaID"} and key == "ID"):
                if value.isdecimal() and len(value) <= 10:
                    numbers.add(int(value))
        if node.text and "{" in node.text:
            guids.update(_GUID.findall(node.text.upper()))
    return guids, numbers


def _wav_key(language, file):
    base = PureWindowsPath("SFX") if language == "SFX" else PureWindowsPath("Voices", language)
    leaf = PureWindowsPath(file)
    if (not language or language in {"Mixed", "External"} or PureWindowsPath(language).parts != (language,)
            or leaf.anchor or not leaf.name or any(part.endswith((".", " ")) or ":" in part
                                                    for part in (language, *leaf.parts))):
        return ""
    return str(base / leaf).casefold()


def _references(node, uid):
    """Emit XML references with their original role, including nested RTPC properties."""
    action = node.tag == "Action"
    action_type = _action_type(node) if action else None
    targets = node.findall("ReferenceList/Reference[@Name='Target']/ObjectRef") if action else []
    if action and not targets:
        yield ("", "action", "Target", "", "", action_type, None, "", "",
               "global" if is_global_action(action_type) else "missing_action_target")
    stack = [(child, child.tag) for child in reversed(node) if child.tag != "ChildrenList"]
    while stack:
        part, role = stack.pop()
        if part.tag == "Reference":
            role = part.get("Name", "")
        if part.tag in ("ObjectRef", "ActiveSource"):
            tag = part.tag
            kind = "reference"
            target = part.get("ID", "").upper()
            unit = part.get("WorkUnitID", "").upper()
            mask = None
            reason = ""
            if tag == "ActiveSource":
                kind, role, unit = "active_source", "ActiveSource", uid
            elif action and part in targets:
                kind = "action"
                if len(targets) != 1:
                    reason = "ambiguous_target"
                elif not action_type:
                    reason = "unknown_action_type"
                elif is_global_action(action_type):
                    reason = "global" if target in ("", ZERO_GUID) else "unexpected_global_target"
            elif role in ("ObjectInclusionList", "ObjectExclusionList"):
                kind = "inclusion" if role == "ObjectInclusionList" else "exclusion"
                raw = part.get("Filter", "")
                if len(raw) == 1 and raw in "01234567":
                    mask = int(raw)
                elif kind == "inclusion" or raw:
                    reason = "unknown_filter"
            yield (target, kind, role, unit, part.get("Name", ""), action_type, mask,
                   part.get("Origin", ""), part.get("Platform", ""), reason)
        elif part.tag != "ChildrenList":
            stack.extend((child, role) for child in reversed(part))


class ReferenceIndex(WorkUnitIndex):
    """Add per-file reference tables to the same atomic content-validated cache."""

    def __init__(self, path, db, cancelled):
        super().__init__(path, db, cancelled)
        self.index = self
        self.originals, self.languages = project_sources(path, self.project)
        self.stats.update(reference_parsed=0, reference_reused=0, identifiers_parsed=0)
        self._prefix = {}
        self._problems = {}
        self._schema()
        for name in SECTIONS:
            if name in self.declared:
                self.refresh(name)
        if not self.units:
            raise ValueError("No supported WWU hierarchy declared.")
        self._complete()

    def _schema(self):
        # No executescript: it implicitly commits the surrounding cache transaction.
        for table, fields in (
            ("ref_nodes", "guid TEXT, tag TEXT, name TEXT, parent TEXT, suffix TEXT, short INTEGER"),
            ("ref_edges", "source TEXT, target TEXT, kind TEXT, role TEXT, unit TEXT, name TEXT, "
                          "action_type INTEGER, mask INTEGER, origin TEXT, platform TEXT, reason TEXT"),
            ("ref_audio", "owner TEXT, guid TEXT, language TEXT, audio TEXT, wav TEXT"),
        ):
            self.db.execute(f"CREATE TABLE IF NOT EXISTS {table}("
                            f"file INTEGER REFERENCES files ON DELETE CASCADE, {fields})")
            self.db.execute(f"CREATE INDEX IF NOT EXISTS {table}_file ON {table}(file)")
        for table, columns in (("ref_nodes", ("guid", "parent", "tag")), ("ref_edges", ("source", "target")),
                               ("ref_audio", ("owner", "guid", "wav"))):
            for col in columns:
                self.db.execute(f"CREATE INDEX IF NOT EXISTS {table}_{col} ON {table}({col})")
        self.db.execute("CREATE INDEX IF NOT EXISTS ref_names ON ref_nodes(name COLLATE NOCASE)")
        # One row per file, also when it has no media or nested definitions.
        # The table version is independent of the primary object catalog.
        self.db.execute("CREATE TABLE IF NOT EXISTS ref_reserved_v2("
                        "file INTEGER PRIMARY KEY REFERENCES files ON DELETE CASCADE, ids TEXT NOT NULL)")

    def _record_identifiers(self, fid, unit):
        guids, numbers = _reserved(unit)
        payload = json.dumps([sorted(guids), sorted(numbers)], separators=(",", ":")).encode("utf-8")
        data = zlib.compress(payload, 1)
        self.db.execute("INSERT OR REPLACE INTO ref_reserved_v2 VALUES(?,?)", (fid, data))
        self.stats["identifiers_parsed"] += 1
        return guids, numbers

    def _record_details(self, fid, unit):
        nodes, edges, audio = [], [], []
        uid = unit.get("ID", "").upper()
        owner = unit.get("OwnerID", "").upper() if unit.get("PersistMode") == "Nested" else ""
        stack = [(unit, "", owner)]
        while stack:
            node, suffix, parent = stack.pop()
            if node.tag == "WorkUnit" and node.get("PersistMode") == "Reference":
                continue
            if len(nodes) % 1000 == 0:
                self._check()
            guid = node.get("ID", "").upper()
            short = node.get("ShortID", "")
            nodes.append((fid, guid, node.tag, node.get("Name", ""), parent, suffix,
                          int(short) if short.isdecimal() and len(short) <= 10 else None))
            if node.tag == "AudioFileSource":
                lang, name = node.findtext("Language") or "", node.findtext("AudioFile") or ""
                wav = (
                    _wav_key(lang, name)
                    if len(node.findall("Language")) == len(node.findall("AudioFile")) == 1
                    else ""
                )
                audio.append((fid, parent, guid, lang, name, wav))
            edges.extend((fid, guid, *row) for row in _references(node, uid))
            stack.extend((child, suffix + "\\" + child.get("Name", ""), guid)
                         for children in reversed(node) if children.tag == "ChildrenList"
                         for child in reversed(children))
        self.db.executemany("INSERT INTO ref_nodes VALUES(?,?,?,?,?,?,?)", nodes)
        self.db.executemany("INSERT INTO ref_edges VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", edges)
        self.db.executemany("INSERT INTO ref_audio VALUES(?,?,?,?,?,?)", audio)
        self._record_identifiers(fid, unit)
        self.stats["reference_parsed"] += 1

    def _complete(self):
        # Other tools can refresh the primary catalog alone. Populate the
        # missing rows lazily on the first reference query for each such file.
        self._unit_ids = set()
        for fid, (section, uid, _, _) in self._records.items():
            self._check()
            self._unit_ids.add(uid)
            if not self.db.execute("SELECT 1 FROM ref_nodes WHERE file=? LIMIT 1", (fid,)).fetchone():
                self._record_details(fid, self.unit_root(section, uid))
            try:
                self._prefix[fid], _ = resolve_unit(uid, self.path.parent, self.units[section],
                                                     self.links[section], set(), set())
            except ValueError as exc:
                self._prefix[fid] = ""
                self._problems[fid] = str(exc)
        self.stats["reference_reused"] = len(self._records) - self.stats["reference_parsed"]

    def verify(self):
        # A new referrer outside a queried subtree also invalidates a reverse
        # lookup. Include all files, even those answered wholly by a cache hit.
        current = {file for section in self.units for folder in self._folders(section)
                   for file in folder.iterdir() if file.suffix.lower() == ".wwu"}
        if current != set(self.digests()):
            raise ValueError("Work Unit inventory changed during reference lookup.")
        self._visited.update(self._records)
        super().verify()

    def _rows(self, table, field=None, values=None, kind=None, columns="*"):
        for batch in (_batches(values) if values is not None else [None]):
            self._check()
            sql = f"SELECT {columns} FROM {table}"
            args = []
            if batch is not None:
                sql += f" WHERE {field} IN ({','.join('?' for _ in batch)})"
                args.extend(batch)
            if kind is not None:
                sql += (" AND " if batch is not None else " WHERE ") + "kind=?"
                args.append(kind)
            for count, row in enumerate(self.db.execute(sql, args)):
                if count % 1000 == 0:
                    self._check()
                if row[0] in self._records:
                    yield row

    def _nodes(self, field=None, values=None):
        for fid, guid, tag, name, parent, suffix, short in self._rows("ref_nodes", field, values):
            hierarchy, uid, path, _ = self._records[fid]
            yield {"id": guid, "type": tag, "name": name, "parent": parent,
                   "path": self._prefix[fid] + suffix if self._prefix[fid] else "",
                   "path_issue": self._problems.get(fid, ""), "work_unit_id": uid, "work_unit": str(path),
                   "hierarchy": hierarchy, "short_id": short}

    def objects(self, ids):
        """Return all matching definitions. A duplicate must remain visible."""
        return list(self._nodes("guid", _ids(ids)))

    def by_type(self, tag):
        return list(self._nodes("tag", [tag]))

    def by_paths(self, paths):
        wanted = {s.casefold() for s in ([paths] if isinstance(paths, str) else paths) if s}
        if not wanted:
            return []
        leaves = {s.rsplit("\\", 1)[-1] for s in wanted}
        # SQLite's NOCASE only handles ASCII. Unicode names must use Python casefold.
        rows = self._nodes("name COLLATE NOCASE", leaves) if all(s.isascii() for s in leaves) else self._nodes()
        return [obj for obj in rows if obj["path"].casefold() in wanted]

    def reserved_ids(self) -> tuple[set[str], set[int]]:
        """Avoid all known GUIDs, ShortIDs and converted media IDs when allocating."""
        data, digest = wwu_index._read(self.path)
        if digest != self.project_hash:
            raise ValueError(f"Project changed during lookup: {self.path}")
        guids, numbers = _reserved(wwu_index._xml(data, self.path))
        pending = set(self._records)
        for fid, values in self._rows("ref_reserved_v2"):
            pending.remove(fid)
            raw = zlib.decompress(values).decode("utf-8") if isinstance(values, (bytes, bytearray)) else values
            ids, short = json.loads(raw)
            guids.update(ids)
            numbers.update(short)
        # Existing caches predate this table. Backfill only missing files on
        # first allocation and retain the validated hierarchy/edge cache.
        for fid in sorted(pending):
            self._check()
            section, uid, _, _ = self._records[fid]
            ids, short = self._record_identifiers(fid, self.unit_root(section, uid))
            guids.update(ids)
            numbers.update(short)
        for units in self.units.values():
            guids.update(unit.root_id for unit in units.values() if _GUID.fullmatch(unit.root_id))
        return guids, numbers

    def children(self, ids):
        return list(self._nodes("parent", _ids(ids)))

    def _walk(self, ids, upward):
        pending = _ids(ids)
        seen = set()
        found = []
        while pending:
            seen.update(pending)
            if upward:
                pending = {obj["parent"] for obj in self.objects(pending) if obj["parent"]} - seen
                found.extend(self.objects(pending))
            else:
                rows = self.children(pending)
                found.extend(obj for obj in rows if obj["id"] not in seen)
                pending = {obj["id"] for obj in rows if obj["id"]} - seen
        return found

    def descendants(self, ids):
        return self._walk(ids, False)

    def ancestors(self, ids):
        return self._walk(ids, True)

    def elements(self, ids):
        """Return unambiguous XML nodes only. Caller retains the returned nodes."""
        groups = defaultdict(set)
        for obj in self.objects(ids):
            groups[obj["hierarchy"]].add(obj["id"])
        items = defaultdict(list)
        for section, keys in groups.items():
            for key, matches in self.matches(section, keys).items():
                items[key].extend(node for _, _, node in matches)
        return {key: rows[0] for key, rows in items.items() if len(rows) == 1}

    def _resolve_edges(self, edges):
        targets = defaultdict(list)
        for obj in self._nodes("guid", {e[2] for e in edges if e[2]}):
            targets[obj["id"]].append(obj)
        for fid, source, target, kind, role, unit, name, action_type, mask, origin, platform, reason in edges:
            matches = targets.get(target, [])
            status = "ok"
            if reason == "global":
                status = "no_target"
            elif reason:
                status = "unknown"
            elif not _GUID.fullmatch(target) or target == ZERO_GUID or not unit:
                status, reason = "unknown", "incomplete_reference"
            elif len(matches) > 1:
                status, reason = "ambiguous", "duplicate_definition"
            elif not matches:
                status = "missing" if unit in self._unit_ids else "unknown"
                reason = "missing_target" if status == "missing" else "unknown_work_unit"
            elif matches[0]["work_unit_id"] != unit:
                status = reason = "wrong_work_unit"
            elif kind == "active_source" and matches[0]["parent"] != source:
                status, reason = "unknown", "wrong_source_owner"
            yield {"source": source, "target": target, "kind": kind, "role": role,
                   "work_unit_id": unit, "source_work_unit_id": self._records[fid][1], "name": name,
                   "action_type": action_type, "filter": mask, "origin": origin, "platform": platform,
                   "status": status, "reason": reason}

    def _edges(self, field=None, ids=None, kind=None):
        rows = []
        for edge in self._rows("ref_edges", field, ids, kind):
            rows.append(edge)
            if len(rows) >= 2000:
                yield from self._resolve_edges(rows)
                rows.clear()
        if rows:
            yield from self._resolve_edges(rows)

    def outgoing(self, ids, kind=None):
        return list(self._edges("source", _ids(ids), kind))

    def incoming(self, ids, kind=None):
        return list(self._edges("target", _ids(ids), kind))

    def _sources(self, field, values):
        for fid, owner, guid, lang, audio, key in self._rows("ref_audio", field, values):
            base = self.originals / "SFX" if lang == "SFX" else self.originals / "Voices" / lang
            path = base.joinpath(*PureWindowsPath(audio).parts) if key else None
            yield {"owner": owner, "id": guid, "language": lang, "audio_file": audio,
                   "path": str(path) if path else "", "work_unit_id": self._records[fid][1],
                   "status": "ok" if key and lang in self.languages else "unknown"}

    def sources(self, ids):
        wanted = _ids(ids)
        rows = list(self._sources("owner", wanted))
        rows.extend(row for row in self._sources("guid", wanted) if row["owner"] not in wanted)
        return rows

    def sources_for_paths(self, paths):
        """Look up absolute paths or paths relative to the project's Originals folder."""
        values = set()
        for name in ([paths] if isinstance(paths, (str, PurePath)) else paths):
            path = PureWindowsPath(name)
            if path.is_absolute():
                try:
                    path = path.relative_to(PureWindowsPath(self.originals))
                except ValueError:
                    continue
            values.add(str(path).casefold())
        return list(self._sources("wav", values))

    def unresolved_source_paths(self):
        """Unusable paths cannot safely be excluded from a shared-file impact check."""
        return list(self._sources("wav", [""]))

    def issues(self, ids=None):
        """Return unresolved definitions and outgoing links, scoped to owners if supplied."""
        wanted = _ids(ids) if ids is not None else None
        counts = Counter(row[1] for row in self._rows("ref_nodes", "guid", wanted, columns="file,guid"))
        rows = [{"source": guid, "status": "ambiguous", "reason": "duplicate_definition"}
                for guid, count in counts.items() if count > 1]
        if wanted:
            rows.extend({"source": key, "status": "missing", "reason": "missing_definition"}
                        for key in sorted(wanted - counts.keys()))
        rows.extend({"source": guid, "status": "unknown", "reason": "invalid_definition_id"}
                    for guid in counts if not _GUID.fullmatch(guid) or guid == ZERO_GUID)
        rows.extend({"source": self._records[fid][1], "status": "unknown", "reason": problem}
                    for fid, problem in self._problems.items() if wanted is None or self._records[fid][1] in wanted)
        for section, links in self.links.items():
            for uid, refs in links.items():
                if uid not in self.units[section]:
                    rows.extend({"source": parent, "target": uid, "status": "missing", "reason": "missing_nested_unit"}
                                for _, _, parent in refs if wanted is None or parent in wanted)
        rows.extend(row for row in self._edges("source", wanted) if row["status"] not in {"ok", "no_target"})
        return rows


@contextmanager
def open_references(project_file, cancelled=lambda: False, *, cache_dir=None):
    """Refresh the declared WWUs and expose reference queries in a single transaction."""
    resolved_project = Path(project_file).resolve()
    if not wwu_index.use_index() or cache_dir == ":memory:":
        effective_cache = ":memory:"
    elif cache_dir is not None:
        effective_cache = (
            ":memory:"
            if Path(cache_dir).resolve().is_relative_to(resolved_project.parent)
            else Path(cache_dir)
        )
    else:
        default_dir = wwu_index.get_cache_dir() / "wwu-index"
        effective_cache = (
            ":memory:"
            if default_dir.resolve().is_relative_to(resolved_project.parent)
            else None
        )
    with open_index(project_file, (), cancelled, cache_dir=effective_cache, index_type=ReferenceIndex) as refs:
        yield refs
