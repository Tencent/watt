"""Read-only evidence from a generated BNK and its optional SoundBanksInfo.xml."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path, PureWindowsPath

from watt.core.bnk_unpack import ScanCancelled, UnpackError, summarize_bank

from .media_manifest import MediaManifest, _id, _text, load_manifest


def name_id(name: str) -> int:
    """Wwise FNV-1 ID for a named object (not an AudioFileSource ShortID)."""
    value = 2166136261
    for byte in name.lower().encode("utf-8"):
        value = ((value * 16777619) ^ byte) & 0xFFFFFFFF
    return value


def _check_cancelled(cancelled):
    if cancelled():
        raise InterruptedError("Bank scan cancelled.")


def _select_bank(manifest, evidence, header):
    root = manifest.root
    if root.tag != "SoundBanksInfo" or root.get("Platform", "").casefold() != evidence["platform"].casefold():
        raise ValueError("SoundBanksInfo.xml does not match the requested platform.")
    if root.get("SoundbankVersion") is not None and root.get("SoundbankVersion") != str(header["Version"]):
        raise ValueError("SoundBanksInfo.xml and BKHD versions differ.")

    name = evidence["bank_name"].casefold()
    matches = manifest.candidates(evidence["bank_file"], header["BankId"])
    language_id = header.get("LanguageId", 0) or name_id("SFX")
    if len(matches) > 1:
        matches = [b for b in matches if not b.get("Language") or name_id(b.get("Language")) == language_id]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous SoundBank identity in SoundBanksInfo.xml.")
    bank = matches[0]
    bank_name = _text(bank, "ShortName")
    object_path = _text(bank, "ObjectPath")
    language = bank.get("Language", "").strip()
    no_path = (root.get("SchemaVersion") == "16" and not object_path
               and name_id(bank_name) == header["BankId"])
    if (_id(bank) != header["BankId"] or bank_name.casefold() != name
            or PureWindowsPath(_text(bank, "Path")).name.casefold() != name + ".bnk"
            or (not no_path and PureWindowsPath(object_path).name.casefold() != name)):
        raise ValueError("SoundBank ID, name or path conflicts with the BNK.")
    if not language or language_id != name_id(language):
        raise ValueError("Missing or mismatched SoundBank language.")
    evidence.update(bank_name=bank_name, object_path=object_path, bank_language=language,
                    project_root=manifest.project_root)
    return bank


def _events(bank, modern):
    rows = []
    ids, names = set(), set()
    for event in bank.findall("Events/Event" if modern else "IncludedEvents/Event"):
        event_id = _id(event)
        name = event.get("Name", "").strip()
        path = event.get("ObjectPath", "").strip()
        no_path = modern and not path and name_id(name) == event_id
        if (not name or (not no_path and PureWindowsPath(path).name.casefold() != name.casefold())
                or event_id in ids or name.casefold() in names):
            raise ValueError(f"Missing or ambiguous Event identity: {name} ({event_id})")
        ids.add(event_id)
        names.add(name.casefold())
        rows.append({"id": event_id, "name": name, "path": path})
    return rows


def _files(parent, section, wanted=None):
    result = defaultdict(list)
    for file in parent.findall(f"{section}/File"):
        media_id = _id(file)
        if wanted is None or media_id in wanted:
            result[media_id].append(file)
    return result


def _classify(row, memory, refs, streams):
    problems = row["issues"]
    row["streamed"] = bool(refs)
    if len(memory) > 1 or len(refs) > 1 or len(streams) > 1:
        problems.append("duplicate or ambiguous media declaration")
        return
    if bool(memory) != row["in_didx"]:
        problems.append("IncludedMemoryFiles and DIDX disagree")
    if refs and not streams:
        problems.append("stream reference missing from StreamedFiles")
    for node in memory + streams:
        identity = (node.get("Language", "").strip(), _text(node, "ShortName"), _text(node, "Path"))
        if not all(identity):
            problems.append("missing media language, short name or path")
        elif row["source_name"] and identity != (row["language"], row["source_name"], row["source_path"]):
            problems.append("memory and streamed media identities disagree")
        else:
            row["language"], row["source_name"], row["source_path"] = identity

    if memory and memory[0].find("PrefetchSize") is not None:
        text = _text(memory[0], "PrefetchSize")
        if text.isascii() and text.isdecimal() and len(text) <= 10:
            row["prefetch_size"] = int(text)
        else:
            problems.append("invalid PrefetchSize")
    if memory and refs:
        if not row["prefetch_size"] or row["prefetch_size"] != row["size"]:
            problems.append("PrefetchSize and DIDX size disagree")
        row["storage"] = "prefetch"
    elif row["prefetch_size"]:
        problems.append("prefetch lacks a stream reference")
    elif memory:
        row["storage"] = "embedded"
    elif refs:
        row["storage"] = "streamed"


def read_bank_evidence(bank_file, platform, *, manifest=None, cancelled=lambda: False) -> dict:
    """Bind the requested platform and bank identity before classifying its media.

    DIDX alone cannot distinguish an entire embedded WEM from a streaming prefix.
    Retain every DIDX occurrence, even for a repeated or contradictory ID.
    """
    _check_cancelled(cancelled)
    if not isinstance(platform, str) or not platform.strip():
        raise ValueError("An explicit platform is required.")
    path = Path(bank_file).absolute()
    try:
        summary = summarize_bank(path, is_cancelled=cancelled)
    except ScanCancelled as exc:
        raise InterruptedError("Bank scan cancelled.") from exc
    except UnpackError as exc:
        raise ValueError(str(exc)) from exc
    header = summary["header"]
    evidence = {
        "bank_id": header["BankId"], "bank_name": path.stem, "bank_file": str(path),
        "platform": platform.strip(), "manifest": "", "bank_language": "",
        "soundbank_version": header["Version"], "evidence_scope": "didx_only",
        "object_path": "", "project_root": "", "events": [], "media": [], "issues": [],
    }
    didx = defaultdict(list)
    for item in summary["media"]:
        didx[item["Id"]].append(item)
    memory, refs, streams = {}, {}, {}
    if manifest:
        info = manifest if isinstance(manifest, MediaManifest) else load_manifest(manifest, cancelled)
        if not info.media_layout_known:
            raise ValueError("Unsupported media reference structure in SoundBanksInfo.xml.")
        bank = _select_bank(info, evidence, header)
        evidence.update(manifest=str(info.path), evidence_scope="bank_and_manifest",
                        events=_events(bank, info.root.get("SchemaVersion") == "16"))
        memory = _files(bank, "IncludedMemoryFiles")
        refs = _files(bank, "ReferencedStreamedFiles")
        for key, files in _files(bank, "IncludedStreamedFiles").items():
            refs[key].extend(files)
        streams = {key: info.streams[key] for key in refs if key in info.streams}
        for key, files in refs.items():
            if key not in streams and len(files) == 1 and files[0].find("ShortName") is not None:
                streams[key] = files

    for media_id in sorted(didx.keys() | memory.keys() | refs.keys()):
        _check_cancelled(cancelled)
        entries = didx.get(media_id, [])
        for entry in entries or [None]:
            row = {
                "id": media_id, "in_didx": entry is not None, "size": entry["Size"] if entry else 0,
                "didx_sha256": entry["DataSha256"] if entry else "",
                "storage": "unknown", "prefetch_size": 0, "streamed": None,
                "language": "", "source_name": "", "source_path": "", "issues": [],
            }
            if len(entries) > 1 or media_id == 0:
                row["issues"].append("duplicate or invalid DIDX media ID")
            if manifest:
                try:
                    _classify(row, memory.get(media_id, []), refs.get(media_id, []), streams.get(media_id, []))
                except ValueError as exc:
                    row["issues"].append(str(exc))
            if row["issues"]:
                row["storage"] = "conflict"
                evidence["issues"].append(f"Media {media_id}: " + ", ".join(row["issues"]))
            evidence["media"].append(row)
    return evidence
