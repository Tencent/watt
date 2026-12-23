"""Read a saved object field through the history of a single SVN Work Unit."""

from __future__ import annotations

import hashlib
from itertools import chain
from pathlib import Path
import re
import sqlite3
import subprocess
from uuid import UUID
from xml.etree import ElementTree as ET
import zlib

from ..app_paths import get_cache_dir
from ..cache_budget import (
    DEFAULT_HISTORY_CACHE_MAX_BYTES,
    DEFAULT_HISTORY_CACHE_MAX_ROWS,
    configure_new_sqlite,
    enforce_table_budget,
)
from .models import VcsUnavailableError
from .svn_backend import _run


def _svn(path, runner, operation, *args, peg=""):
    # Use a WC path and an explicit peg. This follows file renames without
    # conflating different files that happened to occupy the same SVN path.
    command = ["svn", operation, "--non-interactive", "--no-auth-cache", *args, "--", f"{path}@{peg}"]
    try:
        result = _run(command, cwd=str(path.parent), runner=runner, text=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise VcsUnavailableError(f"svn {operation} failed: {error}") from error
    if result.returncode or not result.stdout:
        error = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise VcsUnavailableError(f"svn {operation}: {error or 'No data returned.'}")
    return result.stdout


def _history(path, runner, first, last):
    try:
        entry = ET.fromstring(_svn(path, runner, "info", "--xml")).find("entry")
        if entry is None or entry.get("kind") != "file":
            raise VcsUnavailableError("SVN did not identify a versioned Work Unit.")
        base = int(entry.attrib["revision"])
        uuid = entry.findtext("repository/uuid")
        url = entry.findtext("url")
        if not uuid or not url or base < 1:
            raise VcsUnavailableError("Missing repository or BASE revision in svn info.")
    except (ET.ParseError, LookupError, ValueError) as error:
        raise VcsUnavailableError(f"Cannot interpret svn info: {error}") from error
    if last is None:
        last = base
    if not 1 <= first <= last <= base:
        raise ValueError(f"Expected 1 <= from-rev <= to-rev <= BASE ({base}).")
    try:
        xml = _svn(path, runner, "log", "--xml", "--quiet", "-r", f"{base}:1", peg=base)
        root = ET.fromstring(xml)
        entries = [{"revision": int(row.attrib["revision"]), "author": row.findtext("author", ""),
                    "date": row.findtext("date", "")} for row in root.findall("logentry")]
    except (ET.ParseError, LookupError, ValueError) as error:
        raise VcsUnavailableError(f"Cannot interpret svn log: {error}") from error
    revisions = [row["revision"] for row in entries]
    if (root.tag != "log" or not entries or min(revisions) < 1 or max(revisions) > base
            or len(set(revisions)) != len(entries)):
        raise VcsUnavailableError("Missing or invalid revision history in svn log.")
    entries.sort(key=lambda row: row["revision"])
    baseline = next((row for row in reversed(entries) if row["revision"] < first), None)
    selected = [row for row in entries if first <= row["revision"] <= last]
    identity = hashlib.sha256(f"{uuid}\n{url}\n{base}".encode()).hexdigest()
    return base, last, identity, baseline, selected


class _RevisionCache:
    """Store compressed immutable revisions, reusable across fields and GUIDs."""

    def __init__(self, enabled, directory):
        self.db = None
        self._wrote = False
        self.stats = {"hits": 0, "fetches": 0, "enabled": enabled}
        if enabled:
            try:
                folder = Path(directory) if directory else get_cache_dir()
                folder.mkdir(parents=True, exist_ok=True)
                self.db = sqlite3.connect(folder / "wwu_history.sqlite3", timeout=1)
                self.db.execute("PRAGMA trusted_schema=OFF")
                configure_new_sqlite(self.db)
                self.db.execute("CREATE TABLE IF NOT EXISTS revisions "
                                "(identity TEXT, rev INTEGER, digest TEXT, payload BLOB, PRIMARY KEY(identity, rev))")
            except (OSError, sqlite3.Error) as error:
                self.disable(error)

    def disable(self, error):
        self._wrote = False
        self.close()
        self.stats.update(enabled=False, warning=str(error))

    def close(self):
        if self.db:
            if self._wrote:
                try:
                    enforce_table_budget(
                        self.db,
                        "revisions",
                        max_rows=DEFAULT_HISTORY_CACHE_MAX_ROWS,
                        max_bytes=DEFAULT_HISTORY_CACHE_MAX_BYTES,
                    )
                except sqlite3.Error:
                    pass
                self._wrote = False
            self.db.close()
            self.db = None

    def fetch(self, identity, revision, load):
        if self.db:
            try:
                row = self.db.execute("SELECT digest, payload FROM revisions WHERE identity=? AND rev=?",
                                      (identity, revision)).fetchone()
                if row:
                    raw = zlib.decompress(row[1])
                    if hashlib.sha256(raw).hexdigest() == row[0]:
                        self.stats["hits"] += 1
                        return raw
            except (zlib.error, TypeError):
                pass  # Overwrite the broken entry with fresh bytes.
            except sqlite3.Error as error:
                self.disable(error)
        self.stats["fetches"] += 1
        raw = load()
        if self.db:
            try:
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO revisions VALUES (?, ?, ?, ?)",
                                    (identity, revision, hashlib.sha256(raw).hexdigest(), zlib.compress(raw, 1)))
                self._wrote = True
            except sqlite3.Error as error:
                self.disable(error)
        return raw


def _read_field(raw, guid, field):
    root = ET.fromstring(raw)
    units = root.findall("./*/WorkUnit")
    if (root.tag != "WwiseDocument" or root.get("Type") != "WorkUnit" or len(units) != 1
            or not units[0].get("ID") or units[0].get("PersistMode") == "Reference"):
        raise ValueError("Invalid Work Unit document.")
    # ReferenceList, ActiveSourceList and inclusion/exclusion links are not definitions.
    found = [node for node in chain(units, units[0].iterfind(".//ChildrenList/*"))
             if node.get("ID", "").upper() == guid and node.get("PersistMode") != "Reference"
             and not node.tag.endswith("Ref")]
    if not found:
        return {"state": "missing_object"}
    if len(found) != 1 or "Name" not in found[0].attrib:
        raise ValueError("Duplicate GUID or unnamed object definition.")
    node = found[0]
    meta = {"name": node.get("Name"), "type": node.tag}
    if field == "Name":
        return {**meta, "state": "explicit", "value": node.get("Name")}

    # Accept both persisted spellings so an engine upgrade alone isn't a value change.
    keys = {"IsZeroLatency", "IsZeroLantency"} if field in ("IsZeroLatency", "IsZeroLantency") else {field}
    groups = node.findall("PropertyList")
    if any(group.attrib or (group.text or "").strip()
           or any(prop.tag != "Property" or not prop.get("Name") or (prop.tail or "").strip() for prop in group)
           for group in groups):
        raise ValueError("Unrecognized PropertyList.")
    props = [prop for prop in node.findall("PropertyList/Property") if prop.get("Name") in keys]
    if len(groups) > 1 or len(props) > 1:
        raise ValueError(f"Ambiguous property: {field}")
    if not props:
        # This describes the saved XML only. No runtime or inherited value is inferred.
        return {**meta, "state": "default_omitted"}
    prop = props[0]
    if (prop.text or "").strip() or any((child.tail or "").strip() for child in prop):
        raise ValueError(f"Unexpected property content: {field}")
    if set(prop.attrib) <= {"Name", "Type", "Value"} and "Value" in prop.attrib and len(prop) == 0:
        value = prop.get("Value")
    elif (set(prop.attrib) <= {"Name", "Type"} and len(prop) == 1 and prop[0].tag == "ValueList"
          and not prop[0].attrib and len(prop[0]) == 1 and prop[0][0].tag == "Value"
          and not prop[0][0].attrib and len(prop[0][0]) == 0
          and not (prop[0].text or "").strip() and not (prop[0][0].tail or "").strip()):
        value = prop[0][0].text
    else:
        raise ValueError(f"Unsupported property scope or structure: {field}")
    if not value or not value.strip():
        raise ValueError(f"Empty property: {field}")
    return {**meta, "state": "explicit", "value": value, "xml_name": prop.get("Name")}


def _transition(previous, current, field):
    state = current["state"]
    if state == "read_error":
        return "read_error"
    if previous is None:
        return "initial" if state == "missing_object" else "created"
    if previous["state"] == "read_error":
        return "resumed"
    if state == "missing_object":
        return None if previous["state"] == state else "removed"
    if previous["state"] == "missing_object":
        return "created"
    if previous["type"] != current["type"]:
        return "type_changed"
    if previous["state"] != state or previous.get("value") != current.get("value"):
        return "renamed" if field == "Name" else "changed"
    return None


def trace_history(file, guid, field="Name", *, from_rev=1, to_rev=None, use_cache=True, cache_dir=None, runner=None):
    """Compare adjacent revisions, including the predecessor of the requested range."""
    path = Path(file).resolve()
    if path.suffix.lower() != ".wwu" or not path.is_file():
        raise ValueError("Supply a local SVN working copy .wwu file.")
    try:
        guid = "{" + str(UUID(guid)).upper() + "}"
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError("Supply a valid Wwise object GUID.") from error
    if not isinstance(field, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", field):
        raise ValueError("Use Name or a direct XML property name such as Inclusion.")
    if (type(from_rev) is not int or from_rev < 1
            or (to_rev is not None and (type(to_rev) is not int or to_rev < from_rev))):
        raise ValueError("Expected a positive inclusive revision range.")
    base, last, identity, prior, selected = _history(path, runner, from_rev, to_rev)
    cache = _RevisionCache(use_cache, cache_dir)
    timeline, errors = [], []

    def read(row):
        rev = row["revision"]
        try:
            raw = cache.fetch(identity, rev, lambda: _svn(path, runner, "cat", "-r", str(rev), peg=base))
            return _read_field(raw, guid, field)
        except (VcsUnavailableError, ET.ParseError, LookupError, ValueError) as error:
            errors.append({"revision": rev, "detail": str(error)})
            return {"state": "read_error", "detail": str(error)}

    try:
        baseline = {**prior, "snapshot": read(prior)} if prior else None
        previous = baseline
        for row in selected:
            before = previous["snapshot"] if previous else None
            current = read(row)
            kind = _transition(before, current, field)
            if kind:
                timeline.append({**row, "kind": kind, "before_revision": previous["revision"] if previous else None,
                                 "before": before, "after": current})
            previous = {**row, "snapshot": current}
    finally:
        cache.close()
    return {"file": str(path), "guid": guid, "field": field, "base": base, "from_rev": from_rev, "to_rev": last,
            "file_revisions": len(selected), "baseline": baseline, "latest": previous, "timeline": timeline,
            "complete": not errors, "errors": errors, "cache": cache.stats}
