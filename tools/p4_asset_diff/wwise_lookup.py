from __future__ import annotations

import io
import os
import re
import stat
import threading
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from watt.core.bnk_unpack.references import MODULATOR_TYPES
from watt.core.waapi_compat import is_2025_or_newer, normalize_object_path
from ..bank_evidence import name_id
from ..media_manifest import KNOWN_PLATFORMS, load_manifest, platform_from_path
from ..wwu_index import BANKS, EVENTS, Unit, _objects
from ..wwu_request import canonical_guid


MAX_WWU_FILES = 20000
MAX_WWU_FILE_BYTES = 128 * 1024 * 1024
MAX_WWU_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
MAX_WWISE_OBJECTS = 2000000
MAX_WWU_PROJECTS = 4
MAX_WWISE_NAME_CHARS = 4096
MAX_WWISE_PATH_CHARS = 32768
WAAPI_PAGE_SIZE = 5000
MAX_XML_DEPTH = 2048

_WWISE_ROOTS = (
    "\\Actor-Mixer Hierarchy",
    "\\Interactive Music Hierarchy",
    "\\Master-Mixer Hierarchy",
    "\\Events",
    "\\Dynamic Dialogue",
    "\\Game Parameters",
    "\\Switches",
    "\\States",
    "\\Triggers",
    "\\Attenuations",
    "\\Effects",
    "\\Conversion Settings",
    "\\Audio Devices",
    "\\Modulators",
    "\\Virtual Acoustics",
)
_WWU_ROOT_DIRECTORIES = tuple(root.lstrip("\\") for root in _WWISE_ROOTS) + (
    BANKS, "Containers", "Busses", "Devices",
)
# Only these definitions were verified against generated IDs. Never infer an
# Action, Sound, audio source or other object ID from its display name.
_NAME_ID_TYPES = {EVENTS: "Event", BANKS: "SoundBank"}

_OBJECT_TAGS = {
    "ActorMixer", "PropertyContainer", "Sound", "RandomSequenceContainer", "SwitchContainer",
    "Track", "Segment",
    "BlendContainer", "MusicSegment", "MusicTrack", "MusicSwitchContainer",
    "MusicRandomSequenceContainer", "MusicPlaylistContainer", "Event", "SoundBank", "DialogueEvent",
    "Action", "Bus", "AuxBus", "StateGroup", "SwitchGroup", "AcousticTexture",
    "State", "Switch", "GameParameter", "Trigger", "Attenuation",
    "Effect", "EffectShareSet", "Conversion", "AudioDevice", "LFO",
    "Envelope", "ModulatorLfo", "ModulatorEnvelope", "ModulatorTime",
    "SourcePlugin", "AudioFileSource", "Folder",
}
_PATH_TAGS = _OBJECT_TAGS | {"WorkUnit"}
_ROOT_BY_TYPE = {
    "actormixer": "\\Actor-Mixer Hierarchy",
    "sound": "\\Actor-Mixer Hierarchy",
    "audiofilesource": "\\Actor-Mixer Hierarchy",
    "randomsequencecontainer": "\\Actor-Mixer Hierarchy",
    "switchcontainer": "\\Actor-Mixer Hierarchy",
    "blendcontainer": "\\Actor-Mixer Hierarchy",
    "musicsegment": "\\Interactive Music Hierarchy",
    "musictrack": "\\Interactive Music Hierarchy",
    "musicswitchcontainer": "\\Interactive Music Hierarchy",
    "musicrandomsequencecontainer": "\\Interactive Music Hierarchy",
    "bus": "\\Master-Mixer Hierarchy",
    "auxbus": "\\Master-Mixer Hierarchy",
    "event": "\\Events",
    "action": "\\Events",
    "dialogueevent": "\\Dynamic Dialogue",
    "gameparameter": "\\Game Parameters",
    "switch": "\\Switches",
    "switchgroup": "\\Switches",
    "state": "\\States",
    "stategroup": "\\States",
    "acoustictexture": "\\Virtual Acoustics",
    "trigger": "\\Triggers",
    "attenuation": "\\Attenuations",
    "effect": "\\Effects",
    "effectshareset": "\\Effects",
    "conversion": "\\Conversion Settings",
    "audiodevice": "\\Audio Devices",
}
_MODULATOR_TYPES = {kind.casefold() for kind in MODULATOR_TYPES}


def shortid_roots(roots: Sequence[str], version: Any) -> Sequence[str]:
    """Search a combined Containers hierarchy once, even for un-migrated projects."""
    if not is_2025_or_newer(version):
        return roots
    return tuple(dict.fromkeys(
        r"\Containers" if root == r"\Interactive Music Hierarchy" else normalize_object_path(version, root)
        for root in roots
    ))


def _roots_for_requests(requests: Dict[int, Set[str]]) -> Sequence[str]:
    roots: Set[str] = set()
    for expected_types in requests.values():
        if not expected_types:
            return _WWISE_ROOTS
        for expected_type in expected_types:
            if expected_type in _MODULATOR_TYPES:
                # Custom modulators are nested under their owning objects.
                roots.update((r"\Modulators", r"\Actor-Mixer Hierarchy", r"\Interactive Music Hierarchy",
                              r"\Master-Mixer Hierarchy", r"\Effects", r"\Audio Devices"))
                continue
            root = _ROOT_BY_TYPE.get(expected_type)
            if not root:
                return _WWISE_ROOTS
            roots.add(root)
    return tuple(root for root in _WWISE_ROOTS if root in roots)


class WwiseLookupError(RuntimeError):
    pass


LookupRequests = Union[Set[int], Dict[int, Set[str]]]


# Banks still use the original HIRC type IDs. Preserve the project's display
# names and canonicalize only for type comparisons and lookup routing.
_TYPE_KEYS = {
    "musicplaylistcontainer": "musicrandomsequencecontainer",
    "propertycontainer": "actormixer",
    "track": "musictrack",
    "segment": "musicsegment",
    "modulatorlfo": "lfo",
    "modulatorenvelope": "envelope",
    "modulatortime": "time",
}


def canonical_wwise_type(raw_type: Any) -> str:
    name = str(raw_type or "").strip().casefold()
    return _TYPE_KEYS.get(name, name)


_ALTERNATIVES = ({"bus", "auxbus"}, _MODULATOR_TYPES)


class _IndependentTypes(set):
    """Several concrete requirements coincidentally form a set of alternatives."""


def normalize_expected_types(raw_types: Iterable[str]) -> Set[str]:
    types = {name for raw in raw_types if (name := canonical_wwise_type(raw))}
    if len(types) > 1:
        types.discard("*")
    return _IndependentTypes(types) if isinstance(raw_types, _IndependentTypes) else types


def has_conflicting_expected_types(raw_types: Iterable[str]) -> bool:
    types = normalize_expected_types(raw_types)
    return isinstance(types, _IndependentTypes) or (len(types) > 1 and types not in _ALTERNATIVES)


def merge_expected_types(existing: Set[str], more: Set[str]) -> Set[str]:
    """Intersect reference alternatives with concrete evidence and preserve conflicts.

    A plain union loses the distinction between a single OverrideBusId and
    separate Bus / AuxBus definitions. Keep all real type names for export.
    """
    result = existing | more
    if len(result) > 1:
        result.discard("*")
    family = normalize_expected_types(result)
    if family not in _ALTERNATIVES:
        return result
    left, right = normalize_expected_types(existing), normalize_expected_types(more)
    if (has_conflicting_expected_types(left) or has_conflicting_expected_types(right)
            or (left < family and right < family)):
        return _IndependentTypes(result)
    for concrete in (left, right):
        if concrete and concrete < family:
            return {item for item in result if canonical_wwise_type(item) in concrete}
    return result


def _normalize_lookup_requests(requests: LookupRequests) -> Dict[int, Set[str]]:
    if isinstance(requests, dict):
        normalized: Dict[int, Set[str]] = {}
        for raw_id, raw_types in requests.items():
            short_id = _short_id(raw_id)
            if short_id is None:
                continue
            types = normalize_expected_types(raw_types or set())
            if short_id in normalized:
                types = merge_expected_types(normalized[short_id], types)
            normalized[short_id] = types
        return normalized
    return {
        short_id: set()
        for raw_id in requests
        if (short_id := _short_id(raw_id)) is not None
    }


def _candidate_key(info: "WwiseObjectInfo") -> Tuple[str, str, str, str]:
    return (
        info.guid.casefold(),
        canonical_wwise_type(info.object_type),
        info.path.casefold(),
        info.name.casefold(),
    )


def _resolve_unique_candidates(
    candidates: Dict[int, List["WwiseObjectInfo"]],
    requests: Dict[int, Set[str]],
    ambiguous_ids: Optional[Set[int]] = None,
) -> Dict[int, "WwiseObjectInfo"]:
    resolved: Dict[int, WwiseObjectInfo] = {}
    for short_id, expected_types in requests.items():
        expected_types = normalize_expected_types(expected_types)
        if has_conflicting_expected_types(expected_types):
            if ambiguous_ids is not None:
                ambiguous_ids.add(short_id)
            continue
        unique: Dict[Tuple[str, str, str, str], WwiseObjectInfo] = {}
        for info in candidates.get(short_id, []):
            if (
                expected_types
                and "*" not in expected_types
                and canonical_wwise_type(info.object_type) not in expected_types
            ):
                continue
            unique.setdefault(_candidate_key(info), info)
        if len(unique) == 1:
            resolved[short_id] = next(iter(unique.values()))
        elif len(unique) > 1 and ambiguous_ids is not None:
            ambiguous_ids.add(short_id)
    return resolved


@dataclass(frozen=True)
class WwiseObjectInfo:
    short_id: int
    name: str
    object_type: str
    path: str
    guid: str = ""
    file_path: str = ""
    source: str = ""


@dataclass(frozen=True)
class WwiseMediaInfo:
    media_id: int
    name: str
    path: str
    file_path: str


@dataclass(frozen=True)
class _WwuProjectCache:
    file_signatures: Tuple[Tuple[str, int, int, int, int], ...]
    directory_signatures: Tuple[Tuple[str, int, int, int], ...]
    candidates: Dict[int, Tuple[WwiseObjectInfo, ...]]
    absent_roots: Tuple[Path, ...]
    named_only: bool
    object_count: int


_WWU_CACHE_LOCK = threading.RLock()
_WWU_BUILD_LOCK = threading.RLock()
_WWU_PROJECT_CACHE: Dict[str, _WwuProjectCache] = {}


def _short_id(value: Any) -> Optional[int]:
    try:
        parsed = int(str(value or "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if 0 <= parsed <= 0xFFFFFFFF else None


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and getattr(info, "st_file_attributes", 0) & flag)


def _path_has_link_component(path: Path) -> bool:
    current = path
    while True:
        if current.exists() and (current.is_symlink() or _is_reparse_point(current)):
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def _safe_existing_wproj(value: Any) -> str:
    text = str(value or "").strip()
    if not text or "\x00" in text or len(text) > 4096:
        return ""
    try:
        raw_path = Path(text).expanduser().absolute()
        if _path_has_link_component(raw_path):
            return ""
        path = raw_path.resolve()
    except OSError:
        return ""
    return str(path) if path.is_file() and path.suffix.casefold() == ".wproj" else ""


def existing_project_path(value: str) -> str:
    """Return an existing .wproj for UI fill, including paths under junctions."""
    text = str(value or "").strip()
    if not text or "\x00" in text or len(text) > 4096:
        return ""
    try:
        path = Path(text).expanduser()
        if not path.is_absolute():
            return ""
        if path.is_file() and path.suffix.casefold() == ".wproj":
            return str(path)
        if path.is_dir():
            matches = [
                child
                for child in path.iterdir()
                if child.is_file() and child.suffix.casefold() == ".wproj"
            ]
            if len(matches) == 1:
                return str(matches[0])
    except OSError:
        return ""
    return ""


def usable_project_path(value: str) -> str:
    """Prefer the strict resolver, then an existing .wproj on disk."""
    return resolve_project_path(
        value,
        None,
        include_environment=False,
    ) or existing_project_path(value)


def existing_workspace_directory(value: str) -> str:
    """Return an existing absolute directory for UI fill, including junctions."""
    text = str(value or "").strip()
    if not text or "\x00" in text or len(text) > 4096:
        return ""
    try:
        path = Path(text).expanduser()
        if path.is_absolute() and path.is_dir():
            return str(path)
    except OSError:
        return ""
    return ""


def resolve_project_path(
    configured_path: str = "",
    waapi_info: Optional[Dict[str, Any]] = None,
    include_environment: bool = True,
) -> str:
    info = waapi_info or {}
    project = info.get("project") if isinstance(info.get("project"), dict) else {}
    directories = info.get("directories") if isinstance(info.get("directories"), dict) else {}
    candidates = [
        configured_path,
        info.get("path", ""),
        info.get("filePath", ""),
        info.get("projectPath", ""),
        project.get("path", ""),
        directories.get("project", ""),
    ]
    if include_environment:
        candidates.append(os.environ.get("WATT_WWISE_PROJECT", ""))
    for candidate in candidates:
        resolved = _safe_existing_wproj(candidate)
        if resolved:
            return resolved
    return ""


def infer_content_root_from_wproj(project_path: str) -> str:
    """Infer the UE Content directory that contains or sits beside a .wproj."""
    return infer_content_root_from_paths([project_path], relative_to=project_path)


def infer_content_root_from_paths(values: Sequence[Any], *, relative_to: str = "") -> str:
    """Find the nearest existing Content directory above any of the given paths."""
    base = usable_project_path(relative_to)
    if not base:
        for hint in values:
            for text in _iter_path_texts(hint):
                base = usable_project_path(text)
                if base:
                    break
            if base:
                break
    base_dir = Path(base).parent if base else None
    expanded: List[str] = []
    for hint in values:
        expanded.extend(_iter_path_texts(hint))
    if base:
        expanded.extend(soundbank_paths_from_wproj(base))
    seen = set()
    start_paths: List[Path] = []
    for hint in expanded:
        for path in _hint_paths(hint, base_dir=base_dir):
            start_paths.append(path)
            for node in [path, *path.parents]:
                for candidate in (node, node / "Content"):
                    if candidate.name.casefold() != "content":
                        continue
                    key = os.path.normcase(str(candidate))
                    if key in seen:
                        continue
                    seen.add(key)
                    found = existing_workspace_directory(str(candidate))
                    if found:
                        return found
    for path in start_paths:
        found = _content_from_nearby_unreal_project(path)
        if found:
            return found
    if base_dir is not None:
        return _content_from_nearby_unreal_project(base_dir)
    return ""


def soundbank_paths_from_wproj(project_path: str) -> List[str]:
    """Read SoundBank output paths from a .wproj, including relative ValueList entries."""
    text = str(project_path or "").strip()
    if not text or "\x00" in text:
        return []
    try:
        path = Path(text)
        if not path.is_file() or path.suffix.casefold() != ".wproj":
            return []
        if path.stat().st_size > 32 * 1024 * 1024:
            return []
        tree = ET.parse(path)
    except (OSError, ET.ParseError):
        return []
    found: List[str] = []
    for name in ("SoundBankPaths", "SoundBankHeaderFilePath", "ExternalSourcesOutputPath"):
        prop = tree.find(f".//Property[@Name='{name}']")
        if prop is None:
            continue
        value = str(prop.get("Value") or "").strip()
        if value:
            found.append(value)
        for item in prop.findall("./ValueList/Value"):
            item_text = str(item.text or "").strip()
            if item_text:
                found.append(item_text)
    return found


def _iter_path_texts(value: Any) -> List[str]:
    if value is None or isinstance(value, (bytes, bytearray)):
        return []
    if isinstance(value, Path):
        return [str(value)]
    if isinstance(value, (list, tuple, set)):
        texts: List[str] = []
        for item in value:
            texts.extend(_iter_path_texts(item))
        return texts
    if isinstance(value, dict):
        texts = []
        for item in value.values():
            texts.extend(_iter_path_texts(item))
        return texts
    text = str(value).strip().strip('"')
    return [text] if text and _looks_like_path(text) else []


def _looks_like_path(text: str) -> bool:
    if not text or "\x00" in text or len(text) > 4096:
        return False
    lowered = text.casefold()
    if any(marker in text for marker in ("\\", "/", ":")):
        return True
    return (
        "generatedsoundbanks" in lowered
        or lowered.endswith(".wproj")
        or lowered in {"content", "$(wwiseprojectdir)"}
    )


_SKIP_SCAN_NAMES = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "users",
    "documents and settings",
    "$recycle.bin",
    "system volume information",
    "recovery",
}


def _has_uproject(directory: Path) -> bool:
    try:
        for child in directory.iterdir():
            if child.is_file() and child.suffix.casefold() == ".uproject":
                return True
    except OSError:
        return False
    return False


def _content_in_child_unreal_projects(
    directory: Path,
    *,
    prefer_names: Optional[Set[str]] = None,
) -> str:
    try:
        children = list(directory.iterdir())
    except OSError:
        return ""
    if len(children) > 48:
        wanted = {name.casefold() for name in (prefer_names or set()) if name}
        children = [child for child in children if child.name.casefold() in wanted]
    for child in children:
        try:
            if not child.is_dir() or child.name.casefold() in _SKIP_SCAN_NAMES:
                continue
        except OSError:
            continue
        if _has_uproject(child):
            found = existing_workspace_directory(str(child / "Content"))
            if found:
                return found
    return ""


def _content_from_nearby_unreal_project(start: Path) -> str:
    current = start
    if current.suffix.casefold() == ".wproj":
        current = current.parent
    prefer_names = {part for part in current.parts if part}
    for node in [current, *current.parents]:
        if len(node.parts) <= 1:
            break
        if node.name.casefold() in _SKIP_SCAN_NAMES:
            continue
        found = _content_in_child_unreal_projects(node, prefer_names=prefer_names)
        if found:
            return found
    return ""


def _hint_paths(value: Any, *, base_dir: Optional[Path] = None) -> List[Path]:
    text = str(value or "").strip().strip('"')
    if not text or "\x00" in text or len(text) > 4096:
        return []
    paths: List[Path] = []
    for part in re.split(r"[;]+", text):
        piece = str(part or "").strip().strip('"')
        if not piece:
            continue
        if "$(WwiseProjectDir)" in piece:
            if base_dir is None:
                continue
            piece = piece.replace("$(WwiseProjectDir)", str(base_dir))
        try:
            path = Path(piece).expanduser()
            if not path.is_absolute():
                if base_dir is None:
                    continue
                path = base_dir / path
            if path.suffix.casefold() == ".wproj":
                path = path.parent
            paths.append(path)
        except OSError:
            continue
    return paths


def _running_wwise_processes() -> Sequence[Tuple[str, str]]:
    if os.name != "nt":
        return ()
    try:
        import ctypes
        from ctypes import wintypes

        class ProcessEntry32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        titles: Dict[int, List[str]] = {}
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def collect_window(hwnd, _lparam):
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            length = user32.GetWindowTextLengthW(hwnd)
            if process_id.value and 0 < length <= 4096:
                buffer = ctypes.create_unicode_buffer(length + 1)
                if user32.GetWindowTextW(hwnd, buffer, length + 1):
                    titles.setdefault(process_id.value, []).append(buffer.value)
            return True

        user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.EnumWindows(collect_window, 0)

        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if snapshot == invalid_handle:
            return ()
        processes: List[Tuple[str, str]] = []
        try:
            entry = ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(entry)
            has_entry = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while has_entry:
                if str(entry.szExeFile).casefold() == "wwise.exe":
                    process = kernel32.OpenProcess(0x1000, False, entry.th32ProcessID)
                    if process:
                        try:
                            size = wintypes.DWORD(32768)
                            buffer = ctypes.create_unicode_buffer(size.value)
                            if kernel32.QueryFullProcessImageNameW(
                                process, 0, buffer, ctypes.byref(size)
                            ):
                                processes.append(
                                    (
                                        buffer.value,
                                        " | ".join(titles.get(entry.th32ProcessID, [])),
                                    )
                                )
                        finally:
                            kernel32.CloseHandle(process)
                has_entry = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
        return tuple(dict.fromkeys(processes))
    except (AttributeError, OSError, TypeError, ValueError):
        return ()


def find_project_near_wwise_executable(
    executable: Any,
    window_title: Any = "",
    max_parent_levels: int = 8,
) -> str:
    text = str(executable or "").strip()
    title = str(window_title or "").strip().casefold()
    if not text or "\x00" in text or len(text) > 4096 or not title:
        return ""
    try:
        executable_path = Path(text).expanduser().absolute()
        if (
            executable_path.name.casefold() != "wwise.exe"
            or not executable_path.is_file()
            or _path_has_link_component(executable_path)
        ):
            return ""
        current = executable_path.parent
        for _ in range(max(1, min(int(max_parent_levels), 12))):
            if _path_has_link_component(current):
                return ""
            candidates = [
                child
                for child in current.iterdir()
                if child.is_file()
                and child.suffix.casefold() == ".wproj"
                and child.stem.casefold() in title
                and not _path_has_link_component(child)
            ]
            if len(candidates) == 1:
                return str(candidates[0].resolve())
            if len(candidates) > 1 or current.parent == current:
                return ""
            current = current.parent
    except (OSError, TypeError, ValueError):
        return ""
    return ""


def resolve_running_wwise_project(
    processes: Optional[Iterable[Tuple[str, str]]] = None,
) -> str:
    running = processes if processes is not None else _running_wwise_processes()
    candidates = {
        project
        for executable, title in running
        if (project := find_project_near_wwise_executable(executable, title))
    }
    return next(iter(candidates)) if len(candidates) == 1 else ""


def find_soundbanks_info(bank_file: Any, max_parent_levels: int = 4) -> str:
    text = str(bank_file or "").strip()
    if not text or "\x00" in text or len(text) > 4096:
        return ""
    try:
        bank_path = Path(text).expanduser().absolute()
        if not bank_path.is_file() or bank_path.suffix.casefold() != ".bnk":
            return ""
        current = bank_path.parent
        for _ in range(max(1, min(int(max_parent_levels), 8))):
            if current.parent == current or _path_has_link_component(current):
                break
            candidate = current / "SoundbanksInfo.xml"
            if candidate.is_file() and not _path_has_link_component(candidate):
                return str(candidate.resolve())
            # A manifest above this platform may describe a different delivery tier.
            if current.name.casefold() in KNOWN_PLATFORMS:
                break
            current = current.parent
    except (OSError, TypeError, ValueError):
        return ""
    return ""


def _media_id(value: Any) -> Optional[int]:
    text = str(value or "").strip()
    try:
        parsed = int(text, 16 if text.casefold().startswith("0x") else 10)
    except (TypeError, ValueError):
        return None
    return parsed if 0 < parsed < 0xFFFFFFFF else None


def scan_soundbanks_info_media(
    info_path: str,
    media_ids: Iterable[int],
    bank_file: Any = "",
    is_cancelled: Optional[Callable[[], bool]] = None,
    ambiguous_ids: Optional[Set[int]] = None,
) -> Dict[int, WwiseMediaInfo]:
    requested = {
        media_id
        for value in media_ids
        if (media_id := _media_id(value)) is not None
    }
    if not requested:
        return {}
    text = str(info_path or "").strip()
    if not text or "\x00" in text or len(text) > 4096:
        return {}
    if Path(str(bank_file or "")).suffix.casefold() != ".bnk":
        return {}
    try:
        path = Path(text).expanduser().absolute()
        if (path.name.casefold() != "soundbanksinfo.xml" or not path.is_file()
                or _path_has_link_component(path)):
            return {}
        platform, folder = platform_from_path(bank_file), platform_from_path(path)
        if platform and folder and platform != folder:
            if ambiguous_ids is not None:
                ambiguous_ids.update(requested)
            return {}
        manifest = load_manifest(path, is_cancelled or (lambda: False))
        rows = manifest.lookup_bank_media(bank_file, requested, platform=platform or folder)
    except InterruptedError:
        return {}
    except (OSError, ValueError, RuntimeError) as exc:
        raise WwiseLookupError(str(exc)) from exc
    if ambiguous_ids is not None:
        ambiguous_ids.update(key for key, row in rows.items() if row["status"] in {"ambiguous", "conflict"})
    return {
        media_id: WwiseMediaInfo(media_id, row["source_name"], row["source_path"], str(manifest.path))
        for media_id, row in rows.items() if row["status"] == "matched"
    }


def _waapi_object_info(obj: Dict[str, Any], short_id: int) -> WwiseObjectInfo:
    return WwiseObjectInfo(
        short_id=short_id,
        name=str(obj.get("name") or "").strip(),
        object_type=str(obj.get("type") or "").strip(),
        path=str(obj.get("path") or "").strip(),
        guid=str(obj.get("id") or "").strip(),
        file_path=str(obj.get("filePath") or "").strip(),
        source="waapi",
    )


def _waapi_get_transform(offset: int, use_range: bool) -> List[Dict[str, Any]]:
    transform: List[Dict[str, Any]] = [{"select": ["descendants"]}]
    if use_range:
        transform.append({"range": [offset, WAAPI_PAGE_SIZE]})
    return transform


def scan_waapi_shortid_matches(
    short_ids: Set[int],
    waapi_call: Callable[[str, dict, dict], Optional[Dict[str, Any]]],
    *,
    roots: Optional[Sequence[str]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    incomplete_ids: Optional[Set[int]] = None,
    allow_unpaged_fallback: bool = False,
    on_root: Optional[Callable[[str], None]] = None,
) -> Dict[int, List[WwiseObjectInfo]]:
    """Page through WAAPI descendants and collect every object matching *short_ids*.

    Does not collapse multiple hits. When ``allow_unpaged_fallback`` is true,
    a failed or ignored ``range`` transform (typical of Wwise 2017) retries
    that root without pagination.
    """
    wanted = {item for item in short_ids if isinstance(item, int)}
    if not wanted:
        return {}
    cancelled = is_cancelled or (lambda: False)
    scan_roots = tuple(roots) if roots is not None else _WWISE_ROOTS
    candidates: Dict[int, List[WwiseObjectInfo]] = {}
    scanned_objects = 0
    use_range = True
    return_fields = ["id", "name", "type", "path", "shortId", "filePath"]

    def mark_incomplete() -> None:
        if incomplete_ids is not None:
            incomplete_ids.update(wanted)

    def fetch(root: str, offset: int, paged: bool) -> Optional[Dict[str, Any]]:
        return waapi_call(
            "ak.wwise.core.object.get",
            {
                "from": {"path": [root]},
                "transform": _waapi_get_transform(offset, paged),
            },
            {"return": return_fields},
        )

    def valid_get(result: Any) -> bool:
        return isinstance(result, dict) and isinstance(result.get("return"), list)

    for root in scan_roots:
        if cancelled():
            return {}
        if on_root is not None:
            on_root(root)
        offset = 0
        while True:
            if cancelled():
                return {}
            result = fetch(root, offset, use_range)
            if not valid_get(result):
                if use_range and allow_unpaged_fallback and offset == 0:
                    use_range = False
                    result = fetch(root, 0, False)
                    if not valid_get(result):
                        mark_incomplete()
                        return {}
                else:
                    mark_incomplete()
                    return {}
            objects = result["return"]
            if use_range and len(objects) > WAAPI_PAGE_SIZE:
                if allow_unpaged_fallback:
                    use_range = False
                else:
                    mark_incomplete()
                    raise WwiseLookupError("WAAPI returned more objects than the requested page size")
            for obj in objects:
                if cancelled():
                    return {}
                scanned_objects += 1
                if scanned_objects > MAX_WWISE_OBJECTS:
                    mark_incomplete()
                    raise WwiseLookupError("WAAPI object scan exceeds the safety limit")
                short_id = _short_id(obj.get("shortId"))
                if short_id not in wanted:
                    continue
                candidates.setdefault(short_id, []).append(_waapi_object_info(obj, short_id))
            if (not use_range) or len(objects) < WAAPI_PAGE_SIZE:
                break
            offset += len(objects)
    return candidates


def query_waapi_objects(
    requests: LookupRequests,
    waapi_call: Callable[[str, dict, dict], Optional[Dict[str, Any]]],
    is_cancelled: Optional[Callable[[], bool]] = None,
    ambiguous_ids: Optional[Set[int]] = None,
    incomplete_ids: Optional[Set[int]] = None,
    *,
    version: Any = None,
) -> Dict[int, WwiseObjectInfo]:
    normalized_requests = _normalize_lookup_requests(requests)
    if not normalized_requests:
        return {}
    candidates = scan_waapi_shortid_matches(
        set(normalized_requests),
        waapi_call,
        roots=shortid_roots(_roots_for_requests(normalized_requests), version),
        is_cancelled=is_cancelled,
        incomplete_ids=incomplete_ids,
        allow_unpaged_fallback=False,
    )
    return _resolve_unique_candidates(candidates, normalized_requests, ambiguous_ids)


def _xml_has_forbidden_declarations(data: bytes) -> bool:
    upper = data.upper()
    for token in ("<!DOCTYPE", "<!ENTITY"):
        for encoding in ("ascii", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
            if token.encode(encoding) in upper:
                return True
    return False


def _wwu_cache_is_current(entry: _WwuProjectCache) -> bool:
    try:
        if any(root.is_dir() for root in entry.absent_roots):
            return False
        for signature in entry.file_signatures:
            file_path, expected_mtime, expected_size, expected_dev, expected_ino = signature
            info = os.stat(file_path, follow_symlinks=False)
            if (
                info.st_mtime_ns != expected_mtime
                or info.st_size != expected_size
                or info.st_dev != expected_dev
                or info.st_ino != expected_ino
            ):
                return False
        for signature in entry.directory_signatures:
            directory_path, expected_mtime, expected_dev, expected_ino = signature
            info = os.stat(directory_path, follow_symlinks=False)
            if (
                info.st_mtime_ns != expected_mtime
                or info.st_dev != expected_dev
                or info.st_ino != expected_ino
            ):
                return False
    except OSError:
        return False
    return True


def clear_wwu_project_cache(project_path: str = "") -> None:
    with _WWU_CACHE_LOCK:
        if not project_path:
            _WWU_PROJECT_CACHE.clear()
            return
        resolved = _safe_existing_wproj(project_path)
        if resolved:
            _WWU_PROJECT_CACHE.pop(os.path.normcase(resolved), None)


class _NamedDefinitions:
    """Build authoritative nested paths after all owning Work Units are known."""

    def __init__(self, hierarchy):
        self.hierarchy = hierarchy
        self.tag = _NAME_ID_TYPES[hierarchy]
        self.units = {}
        self.links = defaultdict(list)
        self.definitions = defaultdict(list)
        self.names = Counter()
        self.guids = Counter()
        self.ids = Counter()

    def collect(self, document, file_path):
        # Some legacy exports omit the hierarchy wrapper. Only ChildrenList
        # ownership edges count, never an inclusion, exclusion or ObjectRef.
        roots = document.findall(f"{self.hierarchy}/WorkUnit") + document.findall("WorkUnit")
        if len(roots) != 1:
            return
        unit = roots[0]
        uid = unit.get("ID", "").upper() or str(file_path)
        if uid in self.units or document.get("ID", uid).upper() != uid:
            raise WwiseLookupError(f"Conflicting Work Unit ID in {file_path.name}")
        self.units[uid] = Unit(unit.get("PersistMode", "Standalone"), unit.get("Name", ""), file_path,
                               unit.get("OwnerID", "").upper(), document.get("RootDocumentID", "").upper())
        for node, guid, suffix, parent, link in _objects(unit):
            if link:
                self.links[guid].append((uid, suffix, parent))
            if node.tag != self.tag:
                continue
            name = node.get("Name", "")
            if not name.strip() or name != name.strip():
                continue
            self.names[name.casefold()] += 1
            try:
                guid = canonical_guid(guid)
            except ValueError:
                continue
            self.guids[guid] += 1
            # An invalid explicit ID is conflicting evidence, never a missing ID.
            number = _short_id(node.get("ShortID")) if "ShortID" in node.attrib else name_id(name)
            if number:
                self.ids[number] += 1
                self.definitions[uid].append((number, name, guid, suffix))

    def append_to(self, candidates, root):
        from ..check_streaming.wwu import EvidenceError, resolve_unit

        collisions = defaultdict(list)
        for uid, definitions in self.definitions.items():
            try:
                prefix, _ = resolve_unit(uid, root, self.units, self.links, set(), set())
            except EvidenceError:
                continue
            for number, name, guid, suffix in definitions:
                if len(prefix) + len(suffix) > MAX_WWISE_PATH_CHARS:
                    raise WwiseLookupError("Wwise object path exceeds the safety limit")
                # Multiple definitions of the same ID must remain visible to
                # evidence consumers. A single inconsistent definition is unsafe.
                if self.ids[number] == 1 and (self.names[name.casefold()] != 1 or self.guids[guid] != 1):
                    continue
                output = collisions if self.ids[number] > 1 else candidates
                output.setdefault(number, []).append(WwiseObjectInfo(
                    short_id=number, name=name, object_type=self.tag, path=prefix + suffix,
                    guid=guid, file_path=str(self.units[uid].file), source="wwu",
                ))
        for number, rows in collisions.items():
            # An unresolved owner or an identical duplicate must not appear unique.
            if len({_candidate_key(info) for info in rows}) > 1:
                candidates.setdefault(number, []).extend(rows)


@dataclass
class _ScanBudget:
    files: int = 0
    size: int = 0
    objects: int = 0

    def include(self, entry: _WwuProjectCache):
        self.files += len(entry.file_signatures)
        self.size += sum(sig[2] for sig in entry.file_signatures)
        self.objects += entry.object_count
        if self.files > MAX_WWU_FILES or self.size > MAX_WWU_TOTAL_BYTES or self.objects > MAX_WWISE_OBJECTS:
            raise WwiseLookupError("Wwise project scan exceeds the safety limit")


def _wwu_index_locked(
    project_path: str,
    named_only: bool,
    cancelled: Callable[[], bool],
    budget: _ScanBudget,
) -> Optional[_WwuProjectCache]:
    resolved_project = _safe_existing_wproj(project_path)
    if not resolved_project:
        raise WwiseLookupError("Wwise project file was not found")
    project_file = Path(resolved_project)
    project_root = project_file.parent.resolve()
    if (
        project_file.is_symlink()
        or _is_reparse_point(project_file)
        or project_root.is_symlink()
        or _is_reparse_point(project_root)
    ):
        raise WwiseLookupError("Wwise project path cannot contain a link or reparse point")
    if cancelled():
        return None
    cache_key = os.path.normcase(resolved_project)
    with _WWU_CACHE_LOCK:
        cached = _WWU_PROJECT_CACHE.pop(cache_key, None)
        if cached and (named_only or not cached.named_only) and _wwu_cache_is_current(cached):
            _WWU_PROJECT_CACHE[cache_key] = cached
            budget.include(cached)
            return cached

    files: List[Path] = []
    absent_roots = []
    initial_directory_signatures: List[Tuple[str, int, int, int]] = []
    total_bytes = 0

    def raise_walk_error(exc: OSError) -> None:
        raise exc

    try:
        scan_roots = []
        for directory_name in (_NAME_ID_TYPES if named_only else _WWU_ROOT_DIRECTORIES):
            candidate = project_root / directory_name
            if not candidate.is_dir():
                absent_roots.append(candidate)
                continue
            if candidate.is_symlink() or _is_reparse_point(candidate):
                raise WwiseLookupError(
                    "Wwise Work Unit roots cannot contain links or reparse points"
                )
            scan_roots.append(candidate.resolve())
        for scan_root in scan_roots:
            for current_root, directories, filenames in os.walk(
                scan_root,
                topdown=True,
                onerror=raise_walk_error,
                followlinks=False,
            ):
                if cancelled():
                    return None
                current = Path(current_root).resolve()
                current_info = current.stat(follow_symlinks=False)
                initial_directory_signatures.append(
                    (
                        str(current),
                        current_info.st_mtime_ns,
                        current_info.st_dev,
                        current_info.st_ino,
                    )
                )
                directories[:] = [
                    name for name in directories
                    if not (current / name).is_symlink()
                    and not _is_reparse_point(current / name)
                ]
                for filename in filenames:
                    if not filename.casefold().endswith(".wwu"):
                        continue
                    if budget.files + len(files) >= MAX_WWU_FILES:
                        raise WwiseLookupError(
                            "Wwise Work Unit file count exceeds the safety limit"
                        )
                    path = current / filename
                    if path.is_symlink() or _is_reparse_point(path):
                        continue
                    resolved = path.resolve()
                    if project_root not in resolved.parents:
                        continue
                    size = resolved.stat().st_size
                    if size > MAX_WWU_FILE_BYTES:
                        raise WwiseLookupError(
                            "A Wwise Work Unit exceeds the safety limit"
                        )
                    total_bytes += size
                    if budget.size + total_bytes > MAX_WWU_TOTAL_BYTES:
                        raise WwiseLookupError(
                            "Wwise Work Unit scan exceeds the safety limit"
                        )
                    files.append(resolved)
    except OSError as exc:
        raise WwiseLookupError(f"Wwise project could not be scanned: {exc}") from exc

    candidates: Dict[int, List[WwiseObjectInfo]] = {}
    file_signatures: List[Tuple[str, int, int, int, int]] = []
    object_count = 0
    actual_total_bytes = 0
    named_roots = {hierarchy: _NamedDefinitions(hierarchy) for hierarchy in _NAME_ID_TYPES}
    for file_path in sorted(files, key=lambda item: str(item).casefold()):
        if cancelled():
            return None
        try:
            with file_path.open("rb") as stream:
                opened_info = os.fstat(stream.fileno())
                opened_size = opened_info.st_size
                if opened_size > MAX_WWU_FILE_BYTES:
                    raise WwiseLookupError("A Wwise Work Unit exceeds the safety limit")
                head = stream.read(opened_size)
                file_signatures.append(
                    (
                        str(file_path),
                        opened_info.st_mtime_ns,
                        opened_size,
                        opened_info.st_dev,
                        opened_info.st_ino,
                    )
                )
            actual_total_bytes += len(head)
            if budget.size + actual_total_bytes > MAX_WWU_TOTAL_BYTES:
                raise WwiseLookupError("Wwise Work Unit scan exceeds the safety limit")
            if _xml_has_forbidden_declarations(head):
                raise WwiseLookupError("Wwise Work Unit contains forbidden XML declarations")
            name_stack: List[str] = []
            tag_stack: List[str] = []
            audio_source_stack: List[Dict[str, Any]] = []
            named = named_roots.get(file_path.relative_to(project_root).parts[0])
            for event, element in ET.iterparse(io.BytesIO(head), events=("start", "end")):
                if cancelled():
                    return None
                tag = element.tag.rsplit("}", 1)[-1]
                if event == "start":
                    tag_stack.append(tag)
                    if len(tag_stack) > MAX_XML_DEPTH:
                        raise WwiseLookupError("Wwise Work Unit XML depth exceeds the safety limit")
                    object_name = str(element.attrib.get("Name") or "").strip() if tag in _PATH_TAGS else ""
                    if len(object_name) > MAX_WWISE_NAME_CHARS:
                        raise WwiseLookupError("Wwise object name exceeds the safety limit")
                    name_stack.append(object_name)
                    short_id = _short_id(element.attrib.get("ShortID"))
                    if short_id is not None and tag in _OBJECT_TAGS and tag not in _NAME_ID_TYPES.values():
                        hierarchy = [name for name in name_stack if name]
                        relative_parent = file_path.parent.relative_to(project_root)
                        root_parts = [part for part in relative_parent.parts if part]
                        object_path = "\\" + "\\".join(root_parts + hierarchy)
                        if len(object_path) > MAX_WWISE_PATH_CHARS:
                            raise WwiseLookupError("Wwise object path exceeds the safety limit")
                        info = WwiseObjectInfo(
                            short_id=short_id,
                            name=object_name,
                            object_type=tag,
                            path=object_path,
                            guid=str(element.attrib.get("ID") or "").strip(),
                            file_path=str(file_path),
                            source="wwu",
                        )
                        if tag == "AudioFileSource":
                            audio_source_stack.append({
                                "info": info,
                                "depth": len(tag_stack),
                                "audio_files": set(),
                            })
                        else:
                            candidates.setdefault(short_id, []).append(info)
                    if tag in _OBJECT_TAGS:
                        object_count += 1
                        if budget.objects + object_count > MAX_WWISE_OBJECTS:
                            raise WwiseLookupError("Wwise object count exceeds the safety limit")
                else:
                    if (
                        tag == "AudioFile"
                        and audio_source_stack
                        and tag_stack[-2:] == ["AudioFileSource", "AudioFile"]
                    ):
                        audio_file = str(element.text or "").strip()[:1024]
                        if audio_file:
                            audio_source_stack[-1]["audio_files"].add(audio_file)
                    elif (
                        tag == "AudioFileSource"
                        and audio_source_stack
                        and audio_source_stack[-1]["depth"] == len(tag_stack)
                    ):
                        context = audio_source_stack.pop()
                        info = context["info"]
                        audio_files = context["audio_files"]
                        if len(audio_files) == 1:
                            audio_file = next(iter(audio_files))
                            candidates.setdefault(info.short_id, []).append(
                                WwiseObjectInfo(
                                    short_id=info.short_id,
                                    name=audio_file,
                                    object_type=info.object_type,
                                    path=info.path,
                                    guid=info.guid,
                                    file_path=info.file_path,
                                    source=info.source,
                                )
                            )
                    if tag_stack:
                        tag_stack.pop()
                    if name_stack:
                        name_stack.pop()
                    if named and not tag_stack:
                        named.collect(element, file_path)
                    # Preserve just the definition hierarchy until this file ends.
                    if not named or tag not in (named.hierarchy, "WorkUnit", "ChildrenList", "Folder", named.tag):
                        element.clear()
        except ET.ParseError as exc:
            raise WwiseLookupError(f"Invalid Wwise Work Unit XML: {file_path.name}") from exc
        except OSError as exc:
            raise WwiseLookupError(f"Wwise Work Unit could not be read: {file_path.name}") from exc

    for named in named_roots.values():
        named.append_to(candidates, project_root)
    cache_entry = _WwuProjectCache(
        absent_roots=tuple(absent_roots),
        named_only=named_only,
        object_count=object_count,
        file_signatures=tuple(file_signatures),
        directory_signatures=tuple(initial_directory_signatures),
        candidates={
            short_id: tuple(items) for short_id, items in candidates.items()
        },
    )
    if cancelled():
        return None
    if not _wwu_cache_is_current(cache_entry):
        raise WwiseLookupError("Wwise project changed while its object index was being built")
    with _WWU_CACHE_LOCK:
        budget.include(cache_entry)
        while _WWU_PROJECT_CACHE and (
            len(_WWU_PROJECT_CACHE) >= MAX_WWU_PROJECTS
            or sum(item.object_count for item in _WWU_PROJECT_CACHE.values()) + object_count > MAX_WWISE_OBJECTS
        ):
            _WWU_PROJECT_CACHE.pop(next(iter(_WWU_PROJECT_CACHE)))
        _WWU_PROJECT_CACHE[cache_key] = cache_entry
    return cache_entry


def scan_wwu_objects(
    project_path: str,
    requests: LookupRequests,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[int, WwiseObjectInfo]:
    normalized = _normalize_lookup_requests(requests)
    if not normalized:
        return {}
    # A typed Event / SoundBank query never needs to parse the AudioObjects tree.
    named_types = {tag.casefold() for tag in _NAME_ID_TYPES.values()}
    named_only = all(types and types <= named_types for types in normalized.values())
    cancelled = is_cancelled or (lambda: False)
    with _WWU_BUILD_LOCK:
        entry = _wwu_index_locked(project_path, named_only, cancelled, _ScanBudget())
        if entry is None or cancelled():
            return {}
        return _resolve_unique_candidates(entry.candidates, normalized)


def project_candidates(
    paths: Sequence[str], requests: LookupRequests, cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[int, List[dict]]:
    """Collect all Short ID matches, preserving type conflicts and project identity."""
    wanted = _normalize_lookup_requests(requests)
    wanted.pop(0, None)
    wanted.pop(0xffffffff, None)
    if not wanted:
        return {}
    cancelled = cancelled or (lambda: False)
    projects = {}
    for raw in paths:
        if cancelled():
            return {}
        project = _safe_existing_wproj(raw)
        if not project:
            raise WwiseLookupError("Invalid Wwise project path")
        projects.setdefault(os.path.normcase(project), project)
        if len(projects) > MAX_WWU_PROJECTS:
            raise WwiseLookupError("Wwise project count exceeds the safety limit")
    result = {}
    budget = _ScanBudget()
    entries = []
    with _WWU_BUILD_LOCK:
        for project in projects.values():
            # Include different types sharing the same number even if the caller
            # currently expects only Event or SoundBank.
            entry = _wwu_index_locked(project, False, cancelled, budget)
            if entry is None:
                return {}
            entries.append(entry)
            for number in wanted:
                if cancelled():
                    return {}
                for info in entry.candidates.get(number, ()):
                    result.setdefault(number, []).append(dict(
                        short_id=number, name=info.name, object_type=info.object_type, path=info.path,
                        guid=info.guid, project_file=project, file_path=info.file_path, source=info.source,
                    ))
        # A project scanned first could change while a later one is being read.
        if any(not _wwu_cache_is_current(entry) for entry in entries[:-1]):
            raise WwiseLookupError("Wwise project changed while collecting candidate evidence")
    return {} if cancelled() else result


def merge_object_info(
    live: Dict[int, WwiseObjectInfo],
    local: Dict[int, WwiseObjectInfo],
) -> Dict[int, WwiseObjectInfo]:
    merged = dict(local)
    merged.update(live)
    return merged
