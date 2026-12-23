"""Collect saved Originals references, including inactive sources and music."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Callable

from .check_streaming.wwu import EvidenceError, project_sources, relative_path
from .wwu_index import ACTOR, MUSIC, work_unit_root
from .wwu_profiles import validate_audio_layout


HIERARCHIES = {ACTOR: ACTOR, MUSIC: MUSIC, "Containers": ACTOR}
HIERARCHY_NAMES = {name.casefold(): name for name in HIERARCHIES}


@dataclass
class SourceInventory:
    originals: Path
    sound_paths: set[str] = field(default_factory=set)
    music_paths: set[str] = field(default_factory=set)
    issues: list[str] = field(default_factory=list)
    work_unit_count: int = 0
    source_count: int = 0
    multi_source_sounds: int = 0

    @property
    def paths(self) -> set[str]:
        return self.sound_paths | self.music_paths

    @property
    def complete(self) -> bool:
        return not self.issues


def _source_path(source, originals, languages, directories):
    language = source.findtext("Language")
    if (len(source.findall("Language")) != 1 or not language or language not in languages
            or language in {"External", "Mixed"} or PureWindowsPath(language).parts != (language,)):
        raise EvidenceError(f"unknown_source_language: {language}")
    audio_file = PureWindowsPath(source.findtext("AudioFile") or "")
    if (len(source.findall("AudioFile")) != 1 or not audio_file.name or audio_file.anchor
            or any(part.endswith((".", " ")) for part in audio_file.parts) or ":" in str(audio_file)):
        raise EvidenceError(f"invalid_audio_file: {audio_file}")

    # Resolving every WAV separately can add tens of thousands of filesystem calls.
    base = PureWindowsPath("SFX") if language == "SFX" else PureWindowsPath("Voices", language)
    directory = base / audio_file.parent
    if directory not in directories:
        resolved = relative_path(originals, str(directory))
        if resolved != originals.joinpath(*directory.parts):
            raise EvidenceError(f"aliased_source_directory: {directory}")
        directories[directory] = resolved
    return os.path.normpath(directories[directory] / audio_file.name).lower()


def _source_folders(path, project, issues):
    folders = {}
    for entry in project.findall("PhysicalFolderList/PhysicalFolder"):
        physical = PureWindowsPath(entry.get("Path", ""))
        name = HIERARCHY_NAMES.get(physical.parts[0].casefold()) if physical.parts else None
        if not name:
            continue
        physical = PureWindowsPath(name, *physical.parts[1:])
        try:
            folder = relative_path(path.parent, str(physical))
            if not folder.is_dir() or folder != path.parent.joinpath(*physical.parts):
                raise ValueError("Missing or aliased physical folder")
            folders[folder] = HIERARCHIES[name]
        except (OSError, ValueError, RuntimeError) as exc:
            issues.append(f"{physical}: {exc}")
    if not folders:
        issues.append(f"{path}: no source hierarchy declared")
    for name in HIERARCHIES:
        folder = path.parent / name
        if folder.is_dir() and folder not in folders:
            issues.append(f"{folder}: undeclared source hierarchy")
    return folders


def _work_unit_batches(folders, issues, cancelled):
    # A stale PhysicalFolderList can omit a whole branch. Enumerate subdirectories
    # too so that a missed definition cannot turn its Originals into candidates.
    pending = list(folders.items())
    while pending:
        if cancelled():
            raise InterruptedError("Source scan cancelled.")
        folder, hierarchy = pending.pop()
        files = []
        try:
            for child in folder.iterdir():
                if child.suffix.lower() == ".wwu":
                    if folder not in folders:
                        issues.append(f"{child}: undeclared Work Unit directory")
                    files.append(child)
                elif child not in folders and child.is_dir():
                    if child.resolve() != child:
                        issues.append(f"{child}: aliased Work Unit directory")
                    else:
                        pending.append((child, hierarchy))
        except (OSError, RuntimeError) as exc:
            issues.append(f"{folder}: {exc}")
        yield hierarchy, sorted(files)


def _read_unit(file, hierarchy, schema, definitions):
    if file.resolve() != file:
        raise ValueError("Aliased Work Unit")
    document = ET.parse(file).getroot()
    unit = work_unit_root(document, hierarchy, schema, file)
    uid = document.get("ID", "").upper()
    if (not uid or unit.get("ID", "").upper() != uid or uid in definitions
            or unit.get("PersistMode") not in {"Standalone", "Nested"}):
        raise ValueError("Invalid or duplicate Work Unit")
    definitions.add(uid)
    return document


def collect_source_inventory(
    project_path: str | Path, cancelled: Callable[[], bool] = lambda: False
) -> SourceInventory:
    """Collect all declared source paths. Any coverage gap makes the result read-only."""
    path = Path(project_path).absolute()
    result = SourceInventory(path.parent / "Originals")
    if cancelled():
        raise InterruptedError("Source scan cancelled.")
    try:
        root = ET.parse(path).getroot()
        schema = root.get("SchemaVersion", "")
        project = root.find("ProjectInfo/Project")
        if (root.tag != "WwiseDocument" or root.get("Type") != "Project"
                or not schema.isdigit() or project is None):
            raise ValueError("Unrecognized Wwise project")
        result.originals, languages = project_sources(path, project)
        configured = project.findtext("MiscSettings/MiscSettingEntry[@Name='Originals']", "Originals")
        original_path = path.parent.joinpath(*PureWindowsPath(configured).parts)
        if result.originals != original_path:
            raise ValueError(f"Aliased Originals folder: {original_path}")
    except (OSError, ValueError, ET.ParseError, RuntimeError, LookupError) as exc:
        result.issues.append(f"{path}: {exc}")
        return result

    try:
        validate_audio_layout(project, schema)
    except ValueError as exc:
        result.issues.append(f"{path}: {exc}")
    folders = _source_folders(path, project, result.issues)
    directories = {}
    definitions = set()
    references = {}
    for hierarchy, files in _work_unit_batches(folders, result.issues, cancelled):
        for file in files:
            if cancelled():
                raise InterruptedError("Source scan cancelled.")
            try:
                document = _read_unit(file, hierarchy, schema, definitions)
            except (OSError, ValueError, ET.ParseError, RuntimeError, LookupError) as exc:
                result.issues.append(f"{file}: {exc}")
                continue
            result.work_unit_count += 1
            for ref in document.iter("WorkUnit"):
                if ref.get("PersistMode") == "Reference":
                    references[ref.get("ID", "").upper()] = file

            # Since 2025 a single Containers unit can contain both kinds of media.
            # In 2026 the XML tag for MusicTrack became Track.
            music_sources = set()
            for obj in document.iter():
                if obj.tag not in ("Sound", "MusicTrack", "Track"):
                    continue
                count = 0
                for child in obj.findall("ChildrenList/*"):
                    if child.tag == "AudioFileSource":
                        count += 1
                        if obj.tag != "Sound":
                            music_sources.add(child)
                    elif child.tag not in {"SourcePlugin", "ExternalSource"} and not (
                            obj.tag != "Sound" and child.tag == "MidiFileSource"):
                        result.issues.append(f"{file} {obj.get('ID', '')}: unknown source {child.tag}")
                if obj.tag == "Sound" and count > 1:
                    result.multi_source_sounds += 1
            for source in document.iter("AudioFileSource"):
                if cancelled():
                    raise InterruptedError("Source scan cancelled.")
                result.source_count += 1
                try:
                    paths = result.music_paths if source in music_sources else result.sound_paths
                    paths.add(_source_path(source, result.originals, languages, directories))
                except (OSError, ValueError, RuntimeError) as exc:
                    result.issues.append(f"{file} {source.get('ID', '')}: {exc}")
    for uid, file in references.items():
        if uid not in definitions:
            result.issues.append(f"{file}: unresolved Work Unit {uid}")
    return result
