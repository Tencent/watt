from __future__ import annotations

import os
from collections import Counter, defaultdict
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from watt.core.waapi_compat.naming import is_music_container_path
from ..event_targets import ActionTarget, collect_event_actions, is_documented_action_type, resolve_action_targets
from ..threading import ToolExecutionError
from .models import EmptyIssue, ScanOptions


def _object_rows(result, scope: str, *, require_path: bool = False) -> List[Dict]:
    rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
    fields = ("id", "type", "path") if require_path else ("id", "type")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or row.get("type") == "Unknown"
        or any(not isinstance(row.get(key), str) or not row[key].strip() for key in fields)
        for row in rows
    ):
        raise ToolExecutionError(f"Could not retrieve {scope} from Wwise.", recoverable=True)
    return rows


def _check_child_count(obj: Dict, count: int):
    expected = obj.get("childrenCount")
    if type(expected) is not int or expected != count:
        raise ToolExecutionError(f"Could not retrieve all children of {obj['id']} from Wwise.", recoverable=True)


class SoundSfxValidator:
    """Validate whether a Sound object should count as a valid Sound SFX."""

    def __init__(
        self,
        call_waapi: Callable,
        get_property_name: Callable[[str], str],
        is_cancelled: Callable[[], bool],
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ):
        self._call_waapi = call_waapi
        self._get_property_name = get_property_name
        self._is_cancelled = is_cancelled
        self._progress = progress_callback or (lambda current, total: None)

    def collect_sources(self, sounds: Sequence[Dict], require_existing_file: bool) -> Dict[str, List[Dict]]:
        """Collect direct Source children for each Sound object."""
        sources_by_sound: Dict[str, List[Dict]] = {}
        filepath_prop = self._get_property_name("originalFilePath")

        total = max(1, len(sounds))
        for idx, sound in enumerate(sounds):
            if self._is_cancelled():
                break
            self._progress(idx + 1, total)

            sound_id = sound.get("id")
            if not sound_id:
                continue

            result = self._call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [sound_id]},
                    "transform": [{"select": ["children"]}],
                    "options": {"return": ["id", "name", "type", filepath_prop]},
                },
            )
            if self._is_cancelled():
                break

            children = _object_rows(result, f"source children of Sound {sound_id}")
            if "childrenCount" in sound:
                _check_child_count(sound, len({child["id"] for child in children}))
            source_children = []
            for child in children:
                child_type = child.get("type", "")
                if not child_type.endswith("Source") and child_type != "SourcePlugin":
                    continue
                if require_existing_file and child_type == "AudioFileSource":
                    wav_path = child.get("originalFilePath")
                    if not isinstance(wav_path, str) or not wav_path.strip():
                        raise ToolExecutionError(f"Could not retrieve the original file path for {child['id']}.",
                                                 recoverable=True)
                    if not os.path.exists(wav_path):
                        continue
                source_children.append(child)

            sources_by_sound[sound_id] = source_children

        return sources_by_sound

    def is_valid_sound_sfx(self, sound: Dict, sources: Sequence[Dict], options: ScanOptions) -> bool:
        """Return True when the Sound object is a valid Sound SFX for structure scanning."""
        if sound.get("type") != "Sound":
            return False

        if options.exclude_voice and self._is_voice_sound(sound):
            return False

        if options.require_source and not sources:
            return False

        return True

    def _is_voice_sound(self, sound: Dict) -> bool:
        """Best-effort Voice detection across Wwise versions."""
        voice_values = (
            sound.get("@IsVoice"),
            sound.get("@@IsVoice"),
        )
        if any(value is True or value == 1 for value in voice_values):
            return True

        sound_type_values = (
            sound.get("@SoundType"),
            sound.get("@@SoundType"),
            sound.get("SoundType"),
        )
        return any(value == 1 or value == "1" or str(value).lower() == "voice" for value in sound_type_values)


class EmptyAudioStructureScanner:
    """Scan audio structures whose subtree has no valid Sound SFX."""

    DEFAULT_STRUCTURE_TYPES: Set[str] = {
        "SwitchContainer",
        "RandomSequenceContainer",
        "BlendContainer",
        "ActorMixer",
        "PropertyContainer",
        "Folder",
    }
    OPTIONAL_STRUCTURE_TYPES: Set[str] = {"WorkUnit"}

    def __init__(
        self,
        call_waapi: Callable,
        get_selected_objects: Callable[[], List[Dict]],
        get_property_name: Callable[[str], str],
        is_cancelled: Callable[[], bool],
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ):
        self._call_waapi = call_waapi
        self._get_selected_objects = get_selected_objects
        self._get_property_name = get_property_name
        self._is_cancelled = is_cancelled
        self._progress = progress_callback or (lambda current, total: None)
        self._validator = SoundSfxValidator(call_waapi, get_property_name, is_cancelled, self._progress)

    def scan(self, options: ScanOptions, *, recheck: bool = False) -> Tuple[List[EmptyIssue], Dict]:
        """Scan selected or project-level Actor-Mixer objects for empty audio structures."""
        all_objects, selected_count = self._collect_audio_objects(options.structure_scope, recheck=recheck)
        if self._is_cancelled():
            return [], {"cancelled": True}

        all_objects = [obj for obj in all_objects if self._is_actor_mixer_object(obj)]

        structure_types = set(self.DEFAULT_STRUCTURE_TYPES)
        if options.include_work_units:
            structure_types.update(self.OPTIONAL_STRUCTURE_TYPES)

        structures = [obj for obj in all_objects if obj.get("type") in structure_types]
        sounds = [obj for obj in all_objects if obj.get("type") == "Sound"]
        sources_by_sound = (
            self._validator.collect_sources(sounds, options.require_existing_file)
            if options.require_source else {}
        )

        valid_sound_ids: Set[str] = set()
        invalid_sounds: List[Dict] = []
        for sound in sounds:
            sound_id = sound.get("id")
            sources = sources_by_sound.get(sound_id, []) if sound_id else []
            if self._validator.is_valid_sound_sfx(sound, sources, options):
                if sound_id:
                    valid_sound_ids.add(sound_id)
            else:
                invalid_sounds.append(sound)

        valid_ancestor_paths = self._build_valid_ancestor_paths(
            [sound for sound in sounds if sound.get("id") in valid_sound_ids]
        )
        valid_counts_by_structure = self._count_descendant_sounds_by_structure(
            structures, [s for s in sounds if s.get("id") in valid_sound_ids]
        )
        invalid_counts_by_structure = self._count_descendant_sounds_by_structure(structures, invalid_sounds)

        parents = {obj["path"].rpartition("\\")[0] for obj in all_objects if obj.get("path")}
        issues: List[EmptyIssue] = []
        for structure in structures:
            path = structure.get("path", "")
            if path and path in valid_ancestor_paths:
                continue

            invalid_count = invalid_counts_by_structure.get(structure.get("id", ""), 0)
            detail = self._build_structure_detail(invalid_count, options)
            issues.append(
                EmptyIssue(
                    issue_type="empty_audio_structure",
                    object_id=structure.get("id", ""),
                    object_name=structure.get("name", ""),
                    object_type=structure.get("type", ""),
                    object_path=path,
                    reason="No valid Sound SFX in subtree",
                    detail=detail,
                    valid_sfx_count=valid_counts_by_structure.get(structure.get("id", ""), 0),
                    invalid_sound_count=invalid_count,
                    action_count=0,
                    verification="protected" if path in parents else "planned",
                    verification_detail="contains_children" if path in parents else "",
                )
            )

        stats = {
            "selected_count": selected_count,
            "object_count": len(all_objects),
            "structure_count": len(structures),
            "sound_count": len(sounds),
            "valid_sfx_count": len(valid_sound_ids),
            "invalid_sound_count": len(invalid_sounds),
            "empty_structure_count": len(issues),
        }
        return issues, stats

    def _collect_audio_objects(self, scope: str, *, recheck: bool = False) -> Tuple[List[Dict], int]:
        """Collect Actor-Mixer objects from selection or the project root."""
        objects: List[Dict] = []
        selected_count = 0

        if scope == "project":
            if self._is_cancelled():
                return [], selected_count
            self._progress(0, 1)
            result = self._call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"path": ["\\Actor-Mixer Hierarchy"]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {
                        "return": [
                            "id",
                            "name",
                            "type",
                            "path",
                            "@IsVoice",
                            "@@IsVoice",
                            "@SoundType",
                            "@@SoundType",
                        ]
                    },
                },
            )
            if self._is_cancelled():
                return [], selected_count
            self._progress(1, 1)
            objects.extend(_object_rows(result, "Actor-Mixer Hierarchy descendants", require_path=True))
            return self._dedupe_objects(objects), selected_count

        selected = self._get_selected_objects()
        selected_count = len(selected)
        objects.extend(selected)

        total_selected = max(1, len(selected))
        for idx, obj in enumerate(selected):
            if self._is_cancelled():
                break
            self._progress(idx + 1, total_selected)
            obj_id = obj.get("id")
            if not obj_id:
                continue
            result = self._call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"id": [obj_id]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {
                        "return": [
                            "id",
                            "name",
                            "type",
                            "path",
                            "@IsVoice",
                            "@@IsVoice",
                            "@SoundType",
                            "@@SoundType",
                        ] + (["childrenCount"] if recheck else [])
                    },
                },
            )
            if self._is_cancelled():
                break
            descendants = _object_rows(result, f"descendants of {obj_id}", require_path=True)
            if recheck:
                # An empty or truncated array alone cannot prove a subtree is empty.
                self._check_subtree(obj, descendants)
            objects.extend(descendants)

        return self._dedupe_objects(objects), selected_count

    def _check_subtree(self, root: Dict, descendants: Sequence[Dict]):
        by_id = {obj["id"] for obj in descendants}
        prefix = root["path"] + "\\"
        if (root["id"] in by_id or len(by_id) != len(descendants)
                or any(not obj["path"].startswith(prefix) for obj in descendants)):
            raise ToolExecutionError(f"Could not verify the subtree of {root['id']}.", recoverable=True)
        counts = Counter(obj["path"].rpartition("\\")[0] for obj in descendants)
        _check_child_count(root, counts[root["path"]])
        parents = self.DEFAULT_STRUCTURE_TYPES | self.OPTIONAL_STRUCTURE_TYPES | {"Sound"}
        for obj in descendants:
            if obj["type"] in parents:
                _check_child_count(obj, counts[obj["path"]])

    def _build_valid_ancestor_paths(self, valid_sounds: Sequence[Dict]) -> Set[str]:
        """Build a set of paths for structures that contain at least one valid Sound SFX."""
        ancestor_paths: Set[str] = set()
        for sound in valid_sounds:
            path = sound.get("path", "")
            for ancestor_path in self._iter_parent_paths(path):
                ancestor_paths.add(ancestor_path)
        return ancestor_paths

    def _is_actor_mixer_object(self, obj: Dict) -> bool:
        """Return True when an object belongs to the Actor-Mixer Hierarchy."""
        path = obj.get("path", "")
        # Migrated interactive music shares the Containers root, but an absence
        # of Sound SFX is not evidence that a music folder is empty.
        if is_music_container_path(path):
            return False
        return any(path == root or path.startswith(root + "\\")
                   for root in (r"\Actor-Mixer Hierarchy", r"\Containers"))

    def _count_descendant_sounds_by_structure(
        self, structures: Sequence[Dict], sounds: Sequence[Dict]
    ) -> Dict[str, int]:
        """Count how many given Sound objects are under each structure."""
        path_to_structure_id = {
            structure.get("path", ""): structure.get("id", "")
            for structure in structures
            if structure.get("path") and structure.get("id")
        }
        counts: Dict[str, int] = defaultdict(int)

        for sound in sounds:
            for parent_path in self._iter_parent_paths(sound.get("path", "")):
                structure_id = path_to_structure_id.get(parent_path)
                if structure_id:
                    counts[structure_id] += 1

        return dict(counts)

    def _iter_parent_paths(self, path: str) -> Iterable[str]:
        """Yield parent paths from nearest parent to root."""
        current = path or ""
        while "\\" in current:
            current = current.rsplit("\\", 1)[0]
            if current:
                yield current
            else:
                break

    def _build_structure_detail(self, invalid_sound_count: int, options: ScanOptions) -> str:
        """Build a stable detail string for an empty structure issue."""
        if invalid_sound_count:
            return f"Contains {invalid_sound_count} Sound object(s), but none passed valid SFX rules"
        if options.require_source:
            return "No descendant Sound with a valid Source child"
        return "No descendant non-Voice Sound object"

    def _dedupe_objects(self, objects: Sequence[Dict]) -> List[Dict]:
        """Remove duplicate objects by id while preserving order."""
        seen = set()
        result = []
        for obj in objects:
            obj_id = obj.get("id")
            if not obj_id or obj_id in seen:
                continue
            seen.add(obj_id)
            result.append(obj)
        return result


class EmptyEventScanner:
    """Find Events with no Actions or only confirmed dangling references."""

    def __init__(
        self,
        call_waapi: Callable,
        get_selected_objects: Callable[[], List[Dict]],
        is_cancelled: Callable[[], bool],
        progress_callback: Optional[Callable[[int, int], None]] = None,
        *,
        target_lookup: Optional[Callable] = None,
    ):
        self._call_waapi = call_waapi
        self._target_lookup = target_lookup or call_waapi
        self._get_selected_objects = get_selected_objects
        self._is_cancelled = is_cancelled
        self._progress = progress_callback or (lambda current, total: None)

    def scan(self, options: ScanOptions) -> Tuple[List[EmptyIssue], Dict]:
        """Scan project Events or selected Event descendants for empty Events."""
        events, selected_count = self._collect_events(options.event_scope)
        if self._is_cancelled():
            return [], {"cancelled": True}
        issues, stats = self.scan_events(events, options.require_valid_action_target)
        stats["selected_count"] = selected_count
        return issues, stats

    def scan_events(self, events: Sequence[Dict], require_targets: bool) -> Tuple[List[EmptyIssue], Dict]:
        """Check a known Event set, including fresh reads immediately before deletion."""
        actions = collect_event_actions(events, self._call_waapi, self._is_cancelled, require_targets=require_targets)
        if self._is_cancelled():
            return [], {"cancelled": True}
        if require_targets:
            targets = resolve_action_targets(actions, self._target_lookup, self._is_cancelled)
        else:
            targets = [ActionTarget(action, "unchecked") for action in actions]
        if self._is_cancelled():
            return [], {"cancelled": True}
        by_event = defaultdict(list)
        coverage = []
        counts = defaultdict(int)
        for target in targets:
            action = target.action
            kind = action.get("@ActionType")
            if target.status == "dangling" and not is_documented_action_type(kind):
                # Older Wwise can return only @Target. The target might belong to
                # a global Action, so a failed lookup cannot prove emptiness.
                target.status, target.reason = "unknown", "unknown_action_type"
            by_event[action["event_id"].casefold()].append(target)
            counts[target.status] += 1
            if target.status in ("dangling", "unknown"):
                coverage.append({
                    "event_id": action["event_id"], "event_name": action["event_name"],
                    "action_id": action.get("id", ""), "target_id": target.target_id,
                    "target_name": target.target_name, "status": target.status, "reason": target.reason,
                })
        issues: List[EmptyIssue] = []
        valid_events = 0
        unknown_events = 0
        total = len(events)

        for idx, event in enumerate(events):
            if self._is_cancelled():
                return [], {"cancelled": True}
            self._progress(idx + 1, max(1, total))
            refs = by_event[event["id"].casefold()]
            if any(ref.status in ("valid", "no_target", "unchecked") for ref in refs):
                valid_events += 1
                continue
            if any(ref.status == "unknown" for ref in refs):
                unknown_events += 1
                continue

            action_count = len(refs)
            if action_count:
                reason = "No valid Action target"
                detail = "Dangling Action target(s): " + ", ".join(
                    f"{ref.target_name} {ref.target_id}".strip() for ref in refs
                )
            else:
                reason = "No Action children"
                detail = "Event has no direct Action child objects"

            issues.append(
                EmptyIssue(
                    issue_type="empty_event",
                    object_id=event.get("id", ""),
                    object_name=event.get("name", ""),
                    object_type=event.get("type", ""),
                    object_path=event.get("path", ""),
                    reason=reason,
                    detail=detail,
                    valid_sfx_count=0,
                    invalid_sound_count=0,
                    action_count=action_count,
                    action_targets=tuple(sorted((ref.action["id"], ref.target_id, str(ref.action.get("@ActionType")))
                                                for ref in refs)),
                )
            )

        stats = {
            "event_count": total,
            "valid_event_count": valid_events,
            "unverified_event_count": unknown_events,
            "empty_event_count": len(issues),
            "action_counts": dict(counts),
            "coverage": coverage,
        }
        return issues, stats

    def _collect_events(self, scope: str) -> Tuple[List[Dict], int]:
        """Collect Events from the project or current selection."""
        objects: List[Dict] = []
        selected_count = 0

        if scope == "selection":
            selected = self._get_selected_objects()
            selected_count = len(selected)
            objects.extend(selected)
            total_selected = max(1, len(selected))
            for idx, obj in enumerate(selected):
                if self._is_cancelled():
                    break
                self._progress(idx + 1, total_selected)
                if obj.get("type") == "Event":
                    continue
                obj_id = obj.get("id")
                if not obj_id:
                    continue
                result = self._call_waapi(
                    "ak.wwise.core.object.get",
                    {
                        "from": {"id": [obj_id]},
                        "transform": [{"select": ["descendants"]}],
                        "options": {"return": ["id", "name", "type", "path"]},
                    },
                )
                if self._is_cancelled():
                    break
                objects.extend(_object_rows(result, f"descendants of {obj_id}"))
        else:
            if self._is_cancelled():
                return [], selected_count
            self._progress(0, 1)
            result = self._call_waapi(
                "ak.wwise.core.object.get",
                {
                    "from": {"path": ["\\Events"]},
                    "transform": [{"select": ["descendants"]}],
                    "options": {"return": ["id", "name", "type", "path"]},
                },
            )
            if self._is_cancelled():
                return [], selected_count
            self._progress(1, 1)
            objects.extend(_object_rows(result, "Events hierarchy descendants"))

        events = [obj for obj in self._dedupe_objects(objects) if obj.get("type") == "Event"]
        return events, selected_count

    def _dedupe_objects(self, objects: Sequence[Dict]) -> List[Dict]:
        """Remove duplicate objects by id while preserving order."""
        seen = set()
        result = []
        for obj in objects:
            obj_id = obj.get("id")
            if not obj_id or obj_id in seen:
                continue
            seen.add(obj_id)
            result.append(obj)
        return result
