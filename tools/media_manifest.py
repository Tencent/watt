"""Batch-scoped SoundBanksInfo indexes. A media ID alone has no global meaning."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path, PureWindowsPath


KNOWN_PLATFORMS = {name.casefold(): name for name in (
    "Windows", "Mac", "Linux", "Android", "iOS", "PS4", "PS5", "XboxOne", "Switch",
    "XboxSeriesX", "Stadia", "OpenHarmony", "HarmonyOS",
)}
KNOWN_PLATFORMS.update({f"{key}_{tier.lower()}": f"{name}_{tier}"
                        for key, name in KNOWN_PLATFORMS.items() for tier in ("High", "Low")})


def media_path(path):
    """Keep //depot/Platform visible as components, preserving native UNC paths."""
    text = str(path)
    return PureWindowsPath(text[2:] if text.startswith("//") else text)


def platform_from_path(path):
    """Preserve the actual platform variant. Never collapse a tier or infer a mirror."""
    for directory in media_path(path).parents:
        platform = KNOWN_PLATFORMS.get(directory.name.casefold())
        if platform:
            return platform
    return ""


class _ManifestBuilder(ET.TreeBuilder):
    depth = count = 0
    media_layout_known = True
    _sections = {"ReferencedStreamedFiles", "IncludedStreamedFiles", "IncludedMemoryFiles", "ExcludedMemoryFiles"}

    def __init__(self):
        super().__init__()
        self.path = []

    def start(self, tag, attrs):
        self.depth += 1
        self.count += 1
        if self.depth > 2048 or self.count > 2_000_000:
            raise ValueError("Manifest depth or element limit exceeded.")
        parent = self.path[-1] if self.path else ""
        if not self.path:
            self.schema = attrs.get("SchemaVersion")
        bank_path = ["SoundBanksInfo", "SoundBanks", "SoundBank"]
        legacy_group = self.path == bank_path or (
            self.schema == "12" and self.path == bank_path + ["IncludedEvents", "Event"])
        # ElementTree ignores namespaced and misplaced groups in direct path
        # queries. Never interpret an unsupported reference as an unused WEM.
        if (
            tag.startswith("{")
            or (tag in self._sections and (not legacy_group or self.schema == "16"))
            or (tag == "Media" and (self.schema != "16" or self.path != bank_path))
            or (self.schema == "16" and tag in {"StreamedFiles", "IncludedEvents"})
            or (tag in {"StreamedFiles", "MediaFilesNotInAnyBank", "SoundBanks"} and self.path != ["SoundBanksInfo"])
            or (tag == "SoundBank" and self.path != ["SoundBanksInfo", "SoundBanks"])
            or (
                (parent in self._sections or parent in {"StreamedFiles", "MediaFilesNotInAnyBank", "Media"})
                != (tag == "File")
            )
        ):
            self.media_layout_known = False
        self.path.append(tag)
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        self.path.pop()
        return super().end(tag)

    def doctype(self, name, pubid, system):
        raise ValueError("DTD is forbidden in SoundBanksInfo.xml.")


def _id(node):
    ids = [node.get(key).strip() for key in ("Id", "ID") if key in node.attrib]
    if len(ids) == 1:
        text = ids[0]
        if 0 < len(text) <= 10 and text.isascii():
            if text.isdecimal():
                number = int(text)
            elif text.lower().startswith("0x") and all(c in "0123456789abcdefABCDEF" for c in text[2:]):
                number = int(text, 16)
            else:
                number = 0
            if 0 < number <= 0xFFFFFFFF:
                return number
    raise ValueError(f"Invalid {node.tag} Id: {ids!r}")


def _text(node, tag):
    children = node.findall(tag)
    if len(children) > 1:
        raise ValueError(f"Duplicate {tag} in {node.tag}")
    return (children[0].text or "").strip() if children else ""


def _language(node):
    return node.get("Language", "").strip() or _text(node, "Language")


def _name(node):
    return _text(node, "ShortName") or node.get("Name", "").strip() or _text(node, "Name")


def _check(cancelled):
    if cancelled():
        raise InterruptedError("Manifest lookup cancelled.")


def _event_files(bank, cancelled):
    """Schema 12 repeats a file under each using event. Keep conflicting declarations."""
    seen = set()
    for event in bank.iterfind("IncludedEvents/Event"):
        _check(cancelled)
        current = set()
        for section in ("IncludedMemoryFiles", "ReferencedStreamedFiles", "IncludedStreamedFiles"):
            group = bank.find(section)
            for node in event.iterfind(f"{section}/File"):
                identity = (section, _id(node), _language(node), _name(node),
                            _text(node, "Path"), _text(node, "PrefetchSize"))
                if identity not in seen or identity in current:
                    if group is None:
                        group = ET.SubElement(bank, section)
                    group.append(node)
                current.add(identity)
        seen.update(current)


def _bank_files_v16(bank, streams, cancelled):
    """Project schema 16 Media into Bank-level sections for all existing consumers.

    Only the observed embedded and loose forms are safe to classify. A loose
    entry is local to a Bank. It cannot authorize cleanup of any external WEM.
    """
    if len(bank.findall("Media")) > 1:
        raise ValueError("Duplicate Media sections")
    sections = {}
    media_ids = set()
    for node in bank.iterfind("Media/File"):
        media_ids.add(_id(node))
        _check(cancelled)
        storage = (node.get("Location"), node.get("Streaming"))
        section = {("Memory", "false"): "IncludedMemoryFiles",
                   ("Loose", "true"): "ReferencedStreamedFiles"}.get(storage)
        if not section or node.get("PrefetchSize", "0") != "0" or _text(node, "PrefetchSize") not in ("", "0"):
            raise ValueError(f"Unsupported Media/File storage for {_id(node)}")
        if node.find("Path") is not None:
            raise ValueError("Unexpected Media/File/Path")
        ET.SubElement(node, "Path").text = _text(node, "CachePath")
        if section not in sections:
            sections[section] = ET.SubElement(bank, section)
        sections[section].append(node)
        if section == "ReferencedStreamedFiles":
            streams.setdefault((_id(node), _language(node), _name(node), _text(node, "Path")), node)
    if any(_id(ref) not in media_ids for ref in bank.iterfind("Events/Event/MediaRefs/MediaRef")):
        raise ValueError("Event references missing Media/File")


def _normalize_media(root, cancelled):
    """In-memory aliases only. Never rewrite a generated SoundbanksInfo.xml."""
    schema = root.get("SchemaVersion")
    if schema == "12":
        for bank in root.iterfind("SoundBanks/SoundBank"):
            _event_files(bank, cancelled)
    elif schema == "16":
        streams = {}
        for bank in root.iterfind("SoundBanks/SoundBank"):
            _bank_files_v16(bank, streams, cancelled)
        if streams:
            ET.SubElement(root, "StreamedFiles").extend(streams.values())
    modern = root.get("SoundBankVersion")
    if modern is not None:
        if root.get("SoundbankVersion", modern) != modern:
            raise ValueError("Conflicting SoundBank versions")
        root.set("SoundbankVersion", modern)


def load_manifest(path, cancelled=lambda: False):
    """Parse once per run. Do not silently pick a sibling platform's manifest."""
    _check(cancelled)
    path = Path(path).absolute()
    builder = _ManifestBuilder()
    parser = ET.XMLParser(target=builder)
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(256 * 1024):
                _check(cancelled)
                if stream.tell() > 128 * 1024 * 1024:
                    raise ValueError("SoundBanksInfo.xml exceeds the size limit.")
                parser.feed(chunk)
        root = parser.close()
        if root.tag != "SoundBanksInfo":
            raise ValueError(f"Unexpected root {root.tag!r}, expected SoundBanksInfo")
        if builder.media_layout_known:
            _normalize_media(root, cancelled)
        return MediaManifest(path, root, cancelled, media_layout_known=builder.media_layout_known)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise ValueError(f"Invalid SoundBanksInfo.xml {path}: {exc}") from exc


class BankSelectionError(ValueError):
    def __init__(self, status, reason, path):
        super().__init__(f"Bank {reason.replace('_', ' ')}: {path}")
        self.status = status
        self.reason = reason


class MediaManifest:
    def __init__(self, path, root, cancelled, *, media_layout_known):
        self.path, self.root, self.cancelled = path, root, cancelled
        self.media_layout_known = media_layout_known
        self.platform = root.get("Platform", "").strip()
        self.project_root = _text(root, "RootPaths/ProjectRoot")
        if root.get("SchemaVersion") == "16" and self.project_root:
            self.project_root = os.path.normpath(self.path.parent / self.project_root)
        self.banks = root.findall("SoundBanks/SoundBank")
        self.streams = defaultdict(list)
        for node in root.iterfind("StreamedFiles/File"):
            self.streams[_id(node)].append(node)
        self._names = self._ids = None
        self._by_bank = {}
        self._by_id = None

    def _bank_files(self, bank):
        if bank not in self._by_bank:
            files = defaultdict(lambda: ([], []))
            for section, column in (("IncludedMemoryFiles", 0), ("ReferencedStreamedFiles", 1),
                                    ("IncludedStreamedFiles", 1)):
                for node in bank.iterfind(f"{section}/File"):
                    files[_id(node)][column].append(node)
            self._by_bank[bank] = files
        return self._by_bank[bank]

    def _index_banks(self):
        if self._by_id is not None:
            return
        by_id = defaultdict(list)
        # Newer layouts are read-only evidence until cleanup has independent coverage.
        complete = (self.root.get("SchemaVersion") in (None, "11")
                    and len(self.root.findall("SoundBanks")) == 1 and bool(self.banks)
                    and len(self.root.findall("StreamedFiles")) == 1 and bool(self.platform))
        identities = set()
        if any(node.tag != "SoundBank" for node in self.root.findall("SoundBanks/*")):
            complete = False
        for bank in self.banks:
            _check(self.cancelled)
            identity = (_id(bank) if bank.get("Id") else None, _language(bank).casefold())
            if not (_name(bank) and all(identity)) or identity in identities:
                complete = False
            identities.add(identity)
            for section in ("ReferencedStreamedFiles", "IncludedStreamedFiles", "IncludedMemoryFiles"):
                groups = bank.findall(section)
                if len(groups) > 1 or any(n.tag != "File" for group in groups for n in group):
                    complete = False
            for key, (memory, refs) in self._bank_files(bank).items():
                by_id[key].append((bank, memory, refs))
        self._complete = complete
        self._by_id = by_id

    def _media(self, key, memory, refs, language):
        result = dict(status="unresolved", reason="media_not_in_bank", source_name="", source_path="",
                      language=language, storage="unknown")
        if len(memory) > 1 or len(refs) > 1:
            return dict(result, status="ambiguous", reason="duplicate_media")
        if not memory and not refs:
            return result
        streams = self.streams.get(key, []) if refs else []
        if len(streams) > 1 and language:
            streams = [s for s in streams if _language(s).casefold() == language.casefold()]
        if len(streams) > 1:
            return dict(result, status="ambiguous", reason="multiple_streams")
        declarations = memory + streams + [n for n in refs if _name(n) or _text(n, "Path") or _language(n)]
        for column, field in (
            ("language", _language),
            ("source_name", _name),
            ("source_path", lambda n: _text(n, "Path")),
        ):
            values = {v.casefold(): v for n in declarations if (v := field(n))}
            if len(values) > 1:
                return dict(result, status="conflict", reason=f"{column}_mismatch")
            if column == "language" and language and values and language.casefold() not in values:
                return dict(result, status="conflict", reason="language_mismatch")
            if values:
                result[column] = next(iter(values.values()))
        if memory and refs:
            size = _text(memory[0], "PrefetchSize")
            if not size.isascii() or not size.isdecimal() or len(size) > 10 or not int(size):
                return dict(result, status="conflict", reason="invalid_prefetch_size")
        if memory and not refs and _text(memory[0], "PrefetchSize") not in ("", "0"):
            return dict(result, status="conflict", reason="missing_stream_reference")
        result["storage"] = "prefetch" if memory and refs else "embedded" if memory else "streamed"
        if not result["source_name"]:
            return dict(result, reason="missing_media_name")
        return dict(result, status="matched", reason="")

    def candidates(self, bank_file, bank_id=None):
        """Index once per manifest even for thousands of relocated Banks."""
        if self._names is None:
            names, ids = defaultdict(list), defaultdict(list)
            for bank in self.banks:
                _check(self.cancelled)
                name = _name(bank) or PureWindowsPath(_text(bank, "ObjectPath")).name
                path = PureWindowsPath(_text(bank, "Path"))
                for token in {name.casefold().removesuffix(".bnk"), path.stem.casefold()} - {""}:
                    names[token].append(bank)
                if "Id" in bank.attrib or "ID" in bank.attrib:
                    ids[_id(bank)].append(bank)
            self._names, self._ids = names, ids
        result = self._names.get(PureWindowsPath(bank_file).stem.casefold(), [])
        if bank_id is not None:
            return list(dict.fromkeys([*result, *self._ids.get(bank_id, [])]))
        return list(result)

    def select_bank(self, bank_file, *, platform="", language="", bank_id=None):
        _check(self.cancelled)
        if platform and self.platform and self.platform.casefold() != platform.casefold():
            raise BankSelectionError("conflict", "platform_mismatch", bank_file)
        file = PureWindowsPath(bank_file)
        matches = self.candidates(bank_file)
        if not matches:
            raise BankSelectionError("unresolved", "bank_not_in_manifest", bank_file)
        exact = [b for b in matches if _text(b, "Path") and
                 PureWindowsPath(self.path.parent, _text(b, "Path")) == file]
        matches = exact or matches
        if language:
            matches = [b for b in matches if not _language(b) or _language(b).casefold() == language.casefold()]
        if not matches:
            raise BankSelectionError("conflict", "language_mismatch", bank_file)
        if len(matches) != 1:
            raise BankSelectionError("ambiguous", "multiple_banks", bank_file)
        bank = matches[0]
        if (
            _name(bank)
            and _name(bank).casefold() not in {file.name.casefold(), file.stem.casefold()}
            or _text(bank, "Path")
            and PureWindowsPath(_text(bank, "Path")).name.casefold() != file.name.casefold()
        ):
            raise BankSelectionError("conflict", "bank_name_mismatch", bank_file)
        if bank_id is not None and ("Id" in bank.attrib or "ID" in bank.attrib) and _id(bank) != bank_id:
            raise BankSelectionError("conflict", "bank_id_mismatch", bank_file)
        return bank

    def lookup_bank_media(self, bank_file, media_ids, *, platform="", language="", bank_id=None):
        """Resolve only within a unique Bank. A legacy name is display evidence only."""
        base = dict(platform=self.platform, language=language, source_name="", source_path="", storage="unknown",
                    manifest=str(self.path), bank_id=None, evidence="soundbanks_info")
        try:
            bank = self.select_bank(bank_file, platform=platform, language=language, bank_id=bank_id)
        except BankSelectionError as exc:
            return {k: dict(base, status=exc.status, reason=exc.reason) for k in media_ids}
        if "Id" in bank.attrib or "ID" in bank.attrib:
            base["bank_id"] = _id(bank)
        files = self._bank_files(bank)
        return {key: {**base, **self._media(key, *files.get(key, ([], [])), language)} for key in media_ids}

    def lookup_wem(self, path, *, platform="", language=""):
        """Check external references, preserving ambiguity and separating cleanup eligibility."""
        _check(self.cancelled)
        stem = PureWindowsPath(path).stem
        row = dict(wem_id=stem, platform=self.platform or platform, language=language, banks=[],
                   name="", short_name="", path="", manifest=str(self.path), storage="unknown",
                   evidence="soundbanks_info", cleanup_verified=False, reason="")
        if not (stem.isascii() and stem.isdecimal() and len(stem) <= 10 and 0 < int(stem) <= 0xFFFFFFFF):
            return dict(row, status="unknown", reason="invalid_media_id")
        if platform and self.platform and platform.casefold() != self.platform.casefold():
            return dict(row, status="conflict", reason="platform_mismatch")
        if not self.media_layout_known:
            return dict(row, status="unknown", reason="unsupported_manifest_structure")
        key = int(stem)
        self._index_banks()
        streams = self.streams.get(key, [])
        entries = self._by_id.get(key, [])
        if not streams and not entries:
            return dict(row, status="not_in_xml", reason="media_not_in_manifest")
        selected = [s for s in streams if not language or not _language(s)
                    or _language(s).casefold() == language.casefold()]
        if streams and not selected:
            return dict(row, status="conflict", reason="language_mismatch")
        if len(selected) > 1:
            return dict(row, status="ambiguous", reason="multiple_streams")
        if selected:
            source = selected[0]
            row.update(short_name=_name(source), name=_name(source), path=_text(source, "Path"),
                       language=_language(source) or language, storage="streamed")
        banks = set()
        for bank, memory, refs in entries:
            if not refs:
                continue
            if len(streams) > 1:
                ref_language = _language(refs[0]) or _language(bank)
                if not ref_language or not row["language"]:
                    return dict(row, status="ambiguous", reason="unknown_reference_language")
                if ref_language.casefold() != row["language"].casefold():
                    continue
            name = _name(bank)
            if not name:
                return dict(row, status="ambiguous", reason="missing_bank_name")
            detail = self._media(key, memory, refs, row["language"])
            if detail["status"] in ("ambiguous", "conflict"):
                return dict(row, status=detail["status"], reason=detail["reason"])
            banks.add(name)
            if memory:
                row["storage"] = "prefetch"
        if banks:
            return dict(row, status="referenced", banks=sorted(banks))
        if entries and any(refs for _, _, refs in entries):
            return dict(row, status="conflict", reason="language_mismatch")
        if entries:
            return dict(row, status="conflict", reason="memory_only", storage="embedded")
        if selected and self._complete and _text(selected[0], "ShortName") and row["path"] and _language(selected[0]):
            folder = self.path.parent
            if (PureWindowsPath(row["language"]).name != row["language"]
                    or row["language"] in (".", "..")):
                return dict(row, status="conflict", reason="invalid_language")
            if row["language"].casefold() != "sfx":
                folder /= row["language"]
            row["cleanup_verified"] = (Path(path).absolute() == folder / f"{key}.wem" and len(streams) == 1)
        return dict(row, status="unreferenced", reason="no_stream_reference")
