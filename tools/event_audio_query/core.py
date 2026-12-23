"""Read-only Event ↔ WAV queries over the active Wwise session.

A query engine is scoped to one tool invocation. Only demand-driven evidence
is cached and a failed WAAPI request never proves absence of an object.
"""
from __future__ import annotations

import math
import ntpath
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Sequence

from watt.core.audio_utils import get_wav_duration
from watt.core.waapi_compat import get_default_registry, resolve_property
from watt.core.waapi_compat.response import normalize_response_field
from watt.tools.event_targets import collect_event_actions, resolve_action_targets
from watt.tools.threading import ToolExecutionError
from watt.tools.wwu_request import canonical_guid

MAX_EVENT_NAME_LENGTH = 256
MAX_PATH_LENGTH = 32767
MAX_MATCHED_EVENTS = 100
MAX_BATCH_INPUTS = 500
MAX_SOUND_RESULTS = 2000
MEDIA_TYPES = {"Sound", "MusicTrack", "Track"}
_BATCH = 200
_PAGE = 1000
_GET = "ak.wwise.core.object.get"
_CURVE = "ak.wwise.core.object.getAttenuationCurve"
_FIELDS = ["id", "name", "type", "path"]
_EVENT_FIELDS = _FIELDS + ["shortId", "childrenCount"]
_UE_REF = re.compile(r"(?:/Script/AkAudio\.)?AkAudioEvent\s*'(/Game/[^']+)'", re.I)


@dataclass(frozen=True)
class QueryInput:
    kind: str
    value: str
    display: str


def parse_query_input(raw_value: str) -> QueryInput:
    """Parse references without requiring mounted UE content or opening input files."""
    if not isinstance(raw_value, str):
        raise ValueError("invalid_input")
    value = raw_value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        value = value[1:-1].strip()
    if not value:
        raise ValueError("empty_input")
    if any(c in value for c in "\x00\r\n"):
        raise ValueError("invalid_input")
    if len(value) > MAX_PATH_LENGTH:
        raise ValueError("input_too_long")

    if value.startswith("{") or re.fullmatch(r"[\da-fA-F]{8}(?:-[\da-fA-F]{4}){3}-[\da-fA-F]{12}", value):
        if value.startswith("{") and not value.endswith("}"):
            raise ValueError("invalid_guid")
        try:
            guid = canonical_guid(value)
        except ValueError as exc:
            raise ValueError("invalid_guid") from exc
        if guid == "{00000000-0000-0000-0000-000000000000}":
            raise ValueError("invalid_guid")
        return QueryInput("guid", guid, value)

    normalized = value.replace("\\", "/")
    wrapped = _UE_REF.fullmatch(normalized)
    if wrapped:
        normalized = wrapped[1]
    leaf = ntpath.basename(normalized)
    stem, suffix = ntpath.splitext(leaf)
    if leaf.casefold() in (".wav", ".uasset"):
        raise ValueError("invalid_input")
    if suffix.lower() == ".wav" and not wrapped:
        return QueryInput("wav", value, value)
    if suffix.lower() == ".uasset":
        name = stem
    elif normalized.casefold().startswith("/game/"):
        name = leaf.rsplit(".", 1)[-1]
        if not re.fullmatch(r"[\w-]+", name):
            raise ValueError("invalid_input")
    elif "/" in normalized or suffix.casefold() in (".wem", ".bnk", ".wwu", ".wproj"):
        raise ValueError("unsupported_file")
    else:
        name = value
    if not name.strip():
        raise ValueError("empty_input")
    if len(name) > MAX_EVENT_NAME_LENGTH:
        raise ValueError("input_too_long")
    return QueryInput("event", name, value)


class QueryBackendError(RuntimeError):
    """The requested evidence could not be obtained reliably."""


def _id(obj) -> str:
    if isinstance(obj, dict):
        obj = obj.get("id")
    value = obj.strip() if isinstance(obj, str) else ""
    return "" if value.strip("{}") == "00000000-0000-0000-0000-000000000000" else value


def _key(obj):
    return _id(obj).strip("{}").casefold()


def _batches(items):
    values = list(items)
    for start in range(0, len(values), _BATCH):
        yield values[start:start + _BATCH]


def _unique(rows):
    return list({_key(row): row for row in rows}.values())


def _short_id(row):
    value = row.get("shortId")
    if isinstance(value, (int, str)) and str(value).isdecimal() and len(str(value)) <= 10:
        number = int(value)
        if 0 < number < 2**32:
            return number
    return None


def _path(value):
    return ntpath.normcase(ntpath.normpath(value))


def _wav_path(source):
    values = {v for k, v in source.items() if isinstance(v, str) and v and (
        normalize_response_field(k.lstrip("@")) == "originalFilePath"
        or k.lstrip("@") == "audioSource:originalWavFilePath"
    )}
    return next(iter(values)) if len(values) == 1 else ""


def _language(source, wav):
    for key in ("audioSource:language", "audioSource_language", "language", "@Language"):
        lang = source.get(key)
        if isinstance(lang, dict):
            lang = lang.get("name")
        if isinstance(lang, str) and lang:
            return lang
    parts = wav.replace("\\", "/").split("/")
    for i, part in enumerate(parts[:-2]):
        if part.casefold() == "originals":
            if parts[i + 1].casefold() == "sfx":
                return "SFX"
            if parts[i + 1].casefold() == "voices" and i + 3 < len(parts):
                return parts[i + 2]
    return ""


def _play(action):
    return str(action.get("@ActionType", "")).casefold() in ("1", "1.0", "play")


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


class EventAudioQueryEngine:
    def __init__(self, call_waapi: Callable, wwise_version: str = "", is_cancelled=None):
        self.call_waapi = call_waapi
        self.wwise_version = wwise_version
        self.is_cancelled = is_cancelled or (lambda: False)
        self._positioning = (
            resolve_property(wwise_version, "PositioningType", positioning_mode="modern") or "PositioningType"
        )
        self._override = resolve_property(wwise_version, "OverridePositioning")
        self._original = resolve_property(wwise_version, "originalFilePath")
        self._can_curve = get_default_registry().for_version(wwise_version).supports_procedure(_CURVE)
        self._events = {}
        self._by_name = {}
        self._actions = {}
        self._targets = {}
        self._descendants = {}
        self._sounds = {}
        self._sources = {}
        self._durations = {}
        self._curves = {}
        self._wav_index = None
        self._event_parents = None
        self._ancestor_ids = {}

    def _check(self):
        if self.is_cancelled():
            raise InterruptedError("Operation cancelled.")

    def _objects(self, origin, fields, *, select=None, offset=None, fallback=(), error="object_query_failed"):
        transform = [{"select": [select]}] if select else []
        if offset is not None:
            transform.append({"range": [offset, _PAGE]})
        for names in (fields, *fallback):
            self._check()
            args = {"from": origin, "options": {"return": names}}
            if transform:
                args["transform"] = transform
            result = self.call_waapi(_GET, args)
            self._check()
            rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
            if isinstance(rows, list) and all(isinstance(row, dict) and _key(row) for row in rows):
                return rows
        raise QueryBackendError(error)

    def _scan(self, kind, fields, **options):
        # Use bounded legacy range transforms even on versions without WAQL.
        seen = set()
        while True:
            rows = self._objects({"ofType": [kind]}, fields, offset=len(seen), **options)
            if len(rows) > _PAGE:
                raise QueryBackendError("invalid_page_size")
            for row in rows:
                key = _key(row)
                if key in seen or row.get("type") != kind:
                    raise QueryBackendError("inconsistent_page")
                seen.add(key)
                yield row
            if len(rows) < _PAGE:
                return

    def _load_events(self, ids):
        missing = {_key(i): _id(i) for i in ids if _key(i) not in self._events}
        for batch in _batches(missing.values()):
            rows = self._objects({"id": batch}, _EVENT_FIELDS)
            wanted = {_key(i) for i in batch}
            if len(_unique(rows)) != len(rows) or any(_key(row) not in wanted for row in rows):
                raise QueryBackendError("unexpected_event_response")
            found = {_key(row): row for row in rows if row.get("type") == "Event"}
            self._events.update(found)

    def _find_events_by_name(self, name):
        key = name.casefold()
        if key not in self._by_name:
            rows = self._objects({"search": [name]}, _EVENT_FIELDS, error="event_search_failed")
            self._by_name[key] = _unique(
                row for row in rows if row.get("type") == "Event" and (row.get("name") or "").casefold() == key
            )
        return self._by_name[key]

    def prepare(self, inputs: Sequence[QueryInput]):
        """Warm shared Event and object reads. On a failed batch retry per query."""
        event_names = {q.value.casefold(): q.value for q in inputs if q.kind == "event"}
        ids = [q.value for q in inputs if q.kind == "guid"]
        try:
            wavs = {q.value for q in inputs if q.kind == "wav"}
            if len(wavs) > 1:
                # Preload the selected owners only. Their paths let one query
                # associate ancestors with each Sound, even on legacy Wwise.
                owners = {}
                for path in wavs:
                    for row in self._find_sources_by_wav(path, []):
                        parent = _id(row.get("parent"))
                        if parent and len(owners) < MAX_SOUND_RESULTS:
                            owners[parent] = {"id": parent}
                self._load_sound_data(owners.values())
                self._load_ancestors(list(owners))
            if len(event_names) + len(ids) < 2:
                return
            if len(event_names) > 12:
                # An exact name index avoids hundreds of independent search calls.
                by_name = {k: [] for k in event_names}
                for row in self._scan("Event", _EVENT_FIELDS):
                    key = (row.get("name") or "").casefold()
                    if key in by_name:
                        by_name[key].append(row)
                self._by_name.update(by_name)
            else:
                for name in event_names.values():
                    self._find_events_by_name(name)
            self._load_events(ids)
            events = [self._events[_key(i)] for i in ids if _key(i) in self._events]
            for key in event_names:
                events.extend(self._by_name[key][:MAX_MATCHED_EVENTS])
            self._load_actions(_unique(events))
            sounds = _unique(t.obj for t in self._targets.values() if t.obj
                             and t.obj.get("type") in MEDIA_TYPES and _play(t.action))
            self._load_sound_data(sounds[:MAX_SOUND_RESULTS])
        except QueryBackendError:
            # The public entry point isolates faults by input; don't cache a failed read.
            self._check()

    def query(self, raw_value: str) -> tuple[QueryInput, list[dict]]:
        query = parse_query_input(raw_value)
        self._check()
        codes = []
        source_filter = None
        if query.kind == "wav":
            sources = self._find_sources_by_wav(query.value, codes)
            if not sources:
                return query, []
            if len(sources) > MAX_SOUND_RESULTS:
                codes.extend(["truncated", "row_limit"])
                sources = sources[:MAX_SOUND_RESULTS]
            source_filter = {_key(s): _path(_wav_path(s)) for s in sources}
            ids = {_id(s.get("parent")) for s in sources}
            if "" in ids:
                raise QueryBackendError("source_parent_unavailable")
            events = self._find_events_for_sounds(ids)
        elif query.kind == "guid":
            self._load_events([query.value])
            event = self._events.get(_key(query.value))
            events = [event] if event else []
        else:
            events = self._find_events_by_name(query.value)
            if len(events) > 1:
                codes.append("ambiguous_event")

        if len(events) > MAX_MATCHED_EVENTS:
            codes.extend(["truncated", "event_limit"])
            events = events[:MAX_MATCHED_EVENTS]
        self._load_actions(events)
        links = []
        if source_filter is not None:
            # Limit reverse lookups to the actual source and its ancestor chain.
            # Never expand every sibling under a matching Random/Switch container.
            for event in events:
                for action in self._actions[_key(event)]:
                    target = self._targets[_key(action)]
                    if not _play(action):
                        continue
                    if len(links) > MAX_SOUND_RESULTS:
                        break
                    for sound_id in sorted(ids):
                        if _key(target.target_id) in self._ancestor_ids[_key(sound_id)]:
                            if not target.obj:
                                raise QueryBackendError("reverse_target_changed")
                            links.append((event, action, target.obj, {"id": sound_id}, []))
                            if len(links) > MAX_SOUND_RESULTS:
                                break
            linked = {_key(link[3]) for link in links}
            if "event_limit" not in codes:
                for sound_id in sorted(ids):
                    if _key(sound_id) not in linked:
                        links.append(({}, {}, {}, {"id": sound_id}, ["no_event"]))
        else:
            for event in events:
                self._add_event_links(links, event)
        if len(links) > MAX_SOUND_RESULTS:
            codes.extend(["truncated", "row_limit"])
            del links[MAX_SOUND_RESULTS:]
        return query, self._build_rows(links, source_filter, codes)

    def _load_actions(self, events):
        pending = [e for e in events if _key(e) not in self._actions]
        for batch in _batches(pending):
            self._check()
            try:
                actions = collect_event_actions(batch, self.call_waapi, self.is_cancelled)
            except ToolExecutionError as exc:
                raise QueryBackendError("event_action_query_failed") from exc
            self._check()
            groups = defaultdict(list)
            for action in actions:
                target = action.get("@Target") or action.get("@@Target") or action.get("Target")
                if isinstance(target, dict) and isinstance(target.get("object"), dict):
                    action["@Target"] = target["object"]
                groups[_key(action["event_id"])].append(action)
            for event in batch:
                expected = event.get("childrenCount")
                if isinstance(expected, int) and len(groups[_key(event)]) != expected:
                    raise QueryBackendError("event_action_count_mismatch")
            targets = resolve_action_targets(actions, self.call_waapi, self.is_cancelled)
            self._check()
            self._targets.update({_key(t.action): t for t in targets})
            self._actions.update({_key(event): groups[_key(event)] for event in batch})
            self._events.update({_key(event): event for event in batch})

    def _add_event_links(self, links, event):
        actions = self._actions[_key(event)]
        has_play = any(_play(action) for action in actions)
        if not actions:
            links.append((event, {}, {}, {}, ["no_play_action"]))
            return
        for action in actions:
            self._check()
            if len(links) > MAX_SOUND_RESULTS:
                return
            target = self._targets[_key(action)]
            obj = target.obj or {}
            if not _play(action):
                codes = ["non_play"] if action.get("@ActionType") is not None else ["unknown_action_type"]
                if not has_play and "non_play" in codes:
                    codes.append("no_play_action")
                links.append((event, action, obj, {}, codes))
            elif target.status != "valid":
                reason = target.reason if target.target_id else "no_target"
                links.append((event, action, obj, {}, [reason]))
            else:
                sounds = self._sounds_under_target(obj)
                if not sounds:
                    links.append((event, action, obj, {}, ["no_sound"]))
                room = MAX_SOUND_RESULTS + 1 - len(links)
                links.extend((event, action, obj, sound, []) for sound in sounds[:room])

    def _sounds_under_target(self, target):
        if target.get("type") in MEDIA_TYPES:
            return [target]
        key = _key(target)
        if key not in self._descendants:
            sounds = []
            seen = set()
            while len(sounds) <= MAX_SOUND_RESULTS:
                rows = self._objects({"id": [_id(target)]}, _FIELDS, select="descendants",
                                     offset=len(seen), error="descendant_query_failed")
                for obj in rows:
                    if _key(obj) in seen:
                        raise QueryBackendError("inconsistent_page")
                    seen.add(_key(obj))
                    if obj.get("type") in MEDIA_TYPES:
                        sounds.append(obj)
                if len(rows) < _PAGE:
                    break
            self._descendants[key] = sounds
        return self._descendants[key]

    def _find_sources_by_wav(self, wav_path, codes):
        if self._wav_index is None:
            # The source object's name need not match its file. Name search may
            # silently omit re-used WAVs, so scan once and index all aliases.
            by_filename = defaultdict(list)
            for row in self._scan("AudioFileSource", ["id", "type", "parent", self._original],
                                  error="audio_source_scan_failed"):
                path = _wav_path(row)
                if path:
                    by_filename[ntpath.basename(path).casefold()].append(row)
            self._wav_index = by_filename
        candidates = self._wav_index.get(ntpath.basename(wav_path).casefold(), [])
        exact = [row for row in candidates if _path(_wav_path(row)) == _path(wav_path)]
        if exact:
            return exact
        if candidates:
            codes.append("wav_name_only")
            if len({_path(_wav_path(s)) for s in candidates}) > 1:
                codes.append("ambiguous_wav")
        return candidates

    def _load_ancestors(self, ids):
        missing = sorted(i for i in ids if _key(i) not in self._ancestor_ids)
        for batch in _batches(missing):
            ancestors = self._objects({"id": batch}, ["id", "type", "path"], select="ancestors",
                                      error="ancestor_query_failed")
            if len(batch) == 1:
                key = _key(batch[0])
                self._ancestor_ids[key] = {key, *(_key(row) for row in ancestors)}
                continue
            paths = defaultdict(set)
            for row in ancestors:
                paths[_path(row["path"]) if row.get("path") else None].add(_key(row))
            ambiguous = None in paths or any(len(values) > 1 for values in paths.values())
            for item in batch:
                key = _key(item)
                path = self._sounds.get(key, {}).get("path")
                if not path or ambiguous:
                    self._load_ancestors([item])
                    continue
                parent = ntpath.dirname(_path(path))
                chain = {key}
                while parent:
                    if parent in paths:
                        chain.update(paths[parent])
                    if ntpath.dirname(parent) == parent:
                        break
                    parent = ntpath.dirname(parent)
                self._ancestor_ids[key] = chain

    def _find_events_for_sounds(self, ids):
        if len(ids) > 1:
            self._load_sound_data({"id": i} for i in ids)
        self._load_ancestors(ids)
        if self._event_parents is None:
            parents = defaultdict(set)
            for action in self._scan("Action", ["id", "type", "parent", "@ActionType", "@Target"],
                                     error="action_scan_failed"):
                ref = self._reference_info(action.get("@Target"))[0]
                if ref and action.get("@ActionType") is None:
                    parents[_key(ref)].add(None)  # Unknown action type cannot prove absence of Play.
                if not _play(action):
                    continue
                if ref:
                    parents[_key(ref)].add(_id(action.get("parent")) or None)
            self._event_parents = parents
        event_ids = {parent for sound in ids for ancestor in self._ancestor_ids[_key(sound)]
                     for parent in self._event_parents.get(ancestor, ())}
        if None in event_ids:
            raise QueryBackendError("incomplete_reverse_action")
        selected = sorted(event_ids)[:MAX_MATCHED_EVENTS + 1]
        self._load_events(selected)
        if any(_key(i) not in self._events for i in selected):
            raise QueryBackendError("reverse_event_unavailable")
        return [self._events[_key(i)] for i in selected]

    def _position_fields(self):
        return ["@Attenuation", "@" + self._positioning, "@" + self._override]

    def _load_sound_data(self, sounds):
        missing = {_key(sound): _id(sound) for sound in sounds if _key(sound) and _key(sound) not in self._sounds}
        local = _FIELDS + ["childrenCount"] + self._position_fields()
        effective = local + ["@@Attenuation", "@@" + self._positioning]
        for batch in _batches(missing.values()):
            details = self._objects({"id": batch}, effective, fallback=[local, _FIELDS],
                                    error="sound_detail_query_failed")
            by_id = {_key(row): row for row in details if row.get("type") in MEDIA_TYPES}
            if len(details) != len(batch) or len(by_id) != len(batch) or any(_key(i) not in by_id for i in batch):
                raise QueryBackendError("sound_detail_incomplete")
            grouped = self._load_sources(batch, by_id)
            resolved = {key: self._resolve_effective_positioning(row) for key, row in by_id.items()}
            self._sources.update(grouped)
            self._sounds.update(resolved)

    def _load_sources(self, ids, owners):
        base = _FIELDS + ["parent", "shortId", self._original]
        trim = base + ["@TrimBegin", "@TrimEnd"]
        try:
            rows = self._objects({"id": ids}, trim + ["audioSource:language"], select="children",
                                 fallback=[trim, base], error="source_query_failed")
        except QueryBackendError:
            return {_key(i): None for i in ids}
        grouped = {_key(i): [] for i in ids}
        for row in rows:
            owner = _key(row.get("parent")) or (_key(ids[0]) if len(ids) == 1 else "")
            if owner not in grouped:
                if len(ids) == 1:
                    return {_key(ids[0]): None}
                return {_key(i): self._load_sources([i], owners)[_key(i)] for i in ids}
            grouped[owner].append(row)
        for i in ids:
            key = _key(i)
            expected = owners[key].get("childrenCount")
            children = grouped[key]
            if len(_unique(children)) != len(children) or (isinstance(expected, int) and expected != len(children)):
                grouped[key] = self._load_sources([i], owners)[key] if len(ids) > 1 else None
            else:
                grouped[key] = [c for c in children if c.get("type") == "AudioFileSource"]
        return grouped

    def _resolve_effective_positioning(self, sound):
        field = "@" + self._positioning
        override = "@" + self._override
        effective = sound.get("@" + field)
        if effective is not None and ("@@Attenuation" in sound or not self._is_3d(effective)):
            return dict(sound, _position=effective, _attenuation=sound.get("@@Attenuation"))

        owner = sound
        local = self._boolean_value(sound.get(override, sound.get("@OverridePositioningInfo")))
        if local is False:
            try:
                ancestors = self._objects({"id": [_id(sound)]}, _FIELDS + self._position_fields(), select="ancestors")
            except QueryBackendError:
                ancestors = []
            chain = sorted((row for row in ancestors if row.get(field) is not None and row.get("type") not in
                            {"Folder", "WorkUnit", "PhysicalFolder", "Project"}),
                           key=lambda row: len(str(row.get("path", "")).split("\\")), reverse=True)
            # Inheritance can skip intermediate containers with override off.
            owner = next((row for row in chain if self._boolean_value(row.get(override))),
                         chain[-1] if chain else {})
        elif local is None:
            owner = {}
        return dict(sound, _position=effective if effective is not None else owner.get(field),
                    _attenuation=owner.get("@Attenuation"), _position_owner=owner.get("path", ""),
                    _owner_name=owner.get("name", ""), _owner_id=_id(owner))

    def _curve(self, attenuation_id):
        if not attenuation_id or not self._can_curve:
            return None, None
        key = _key(attenuation_id)
        if key not in self._curves:
            self._check()
            result = self.call_waapi(_CURVE, {"object": attenuation_id, "curveType": "VolumeDryUsage"})
            points = result.get("points") if isinstance(result, dict) and not result.get("error") else None
            self._curves[key] = self.minimum_volume_distance(points)
        return self._curves[key]

    def _build_rows(self, links, source_filter, codes):
        self._load_sound_data(link[3] for link in links)
        rows = []
        for event, action, target, sound, status in links:
            self._check()
            key = _key(sound)
            sources = self._sources.get(key)
            if key and not sources:
                status.append("source_query_failed" if sources is None else "no_audio_source")
            if key and source_filter and sources:
                sources = [s for s in sources if _key(s) in source_filter]
                if not sources or any(source_filter[_key(s)] != _path(_wav_path(s)) for s in sources):
                    raise QueryBackendError("reverse_source_changed")
            for source in sources or [{}]:
                if len(rows) >= MAX_SOUND_RESULTS:
                    for row in rows:
                        if "truncated" not in row["status_codes"]:
                            row["status_codes"].extend(["truncated", "row_limit"])
                    return rows
                rows.append(self._make_row(event, action, target, self._sounds.get(key, {}),
                                           source, codes + status))
        return sorted(rows, key=lambda row: (
            row["event_name"].casefold(), row["sound_path"].casefold(),
            row["language"].casefold(), row["source_name"].casefold(),
        ))

    def _make_row(self, event, action, target, sound, source, codes):
        ref_id, ref_name, ref_path, _ = self._reference_info(action.get("@Target"))
        spatial = self._is_3d(sound.get("_position"))
        attenuation = sound.get("_attenuation") if spatial else None
        att_id, att_name, att_path, _ = self._reference_info(attenuation)
        distance, volume = self._curve(att_id)
        if sound:
            if spatial is False:
                codes.append("2d_sound")
            elif spatial is None:
                codes.append("positioning_unknown")
            elif not att_id:
                codes.append("no_attenuation")
            elif distance is None:
                codes.append("curve_unavailable")

        path = _wav_path(source)
        duration = begin = end = actual = None
        if source:
            if not path:
                codes.append("no_wav_path")
            else:
                key = _path(path)
                if key not in self._durations:
                    self._durations[key] = get_wav_duration(path) or None
                duration = self._durations[key]
            start = _number(source.get("@TrimBegin"))
            finish = _number(source.get("@TrimEnd"))
            if (start is None or finish is None or start < 0 and start != -1 or
                    finish < 0 and finish != -1 or 0 <= finish < start):
                codes.append("trim_query_failed")
            else:
                begin, end, actual = self.calculate_trimmed_duration(duration, start, finish)
            if duration is None:
                codes.append("duration_unavailable")
        # WAAPI exposes inclusions per Bank. A project-wide N-bank crawl does
        # not belong on the live read path. Empty evidence is not exclusion.
        if event:
            codes.append("bank_unverified")
        return {
            "event_id": _id(event), "event_name": event.get("name") or "", "event_path": event.get("path") or "",
            "event_short_id": _short_id(event),
            "action_id": _id(action), "action_name": action.get("name") or _id(action),
            "action_type": action.get("@ActionType"),
            "target_id": _id(target) or ref_id, "target_name": target.get("name") or ref_name,
            "target_path": target.get("path") or ref_path, "target_type": target.get("type") or "",
            "sound_id": _id(sound), "sound_name": sound.get("name") or "", "sound_path": sound.get("path") or "",
            "positioning": "3D" if spatial else "2D" if spatial is False else "",
            "positioning_owner_path": sound.get("_position_owner") or "",
            "positioning_owner_id": sound.get("_owner_id") or "",
            "positioning_owner_name": sound.get("_owner_name") or "",
            "attenuation_id": att_id, "attenuation_name": att_name, "attenuation_path": att_path,
            "minimum_distance": distance, "minimum_volume": volume,
            "source_id": _id(source), "source_name": source.get("name") or "", "source_short_id": _short_id(source),
            "wav_path": path, "language": _language(source, path), "source_duration": duration,
            "trim_begin": begin, "trim_end": end, "actual_duration": actual,
            "bank_names": [], "excluded_bank_names": [], "bank_status": "unverified" if event else "",
            "status_codes": list(dict.fromkeys(codes)),
        }

    @staticmethod
    def _is_3d(value):
        if isinstance(value, bool):
            return value
        number = _number(value)
        if number is not None:
            return number > 0 if number in (0, 1, 2) else None
        return {"2d": False, "none": False, "false": False,
                "3d": True, "true": True}.get(str(value).casefold())

    @staticmethod
    def _boolean_value(value):
        return {"1": True, "true": True, "yes": True,
                "0": False, "false": False, "no": False}.get(str(value).casefold())

    @staticmethod
    def _reference_info(reference):
        if isinstance(reference, dict) and isinstance(reference.get("object"), dict):
            reference = reference["object"]
        if not _key(reference):
            return "", "", "", ""
        obj = reference if isinstance(reference, dict) else {}
        return _id(reference), obj.get("name") or "", obj.get("path") or "", obj.get("type") or ""

    @staticmethod
    def minimum_volume_distance(points):
        """The earliest point at the minimum gain, not a runtime audibility cutoff."""
        valid = []
        for point in points if isinstance(points, (list, tuple)) else ():
            if isinstance(point, dict):
                x, y = _number(point.get("x")), _number(point.get("y"))
                if x is not None and x >= 0 and y is not None:
                    valid.append((x, y))
        return min(valid, key=lambda pair: (pair[1], pair[0]), default=(None, None))

    @staticmethod
    def calculate_trimmed_duration(source_duration, trim_begin_raw, trim_end_raw):
        """Wwise trim endpoints are offsets from the start, in seconds."""
        duration = _number(source_duration)
        begin = max(0.0, _number(trim_begin_raw) or 0.0)
        end = _number(trim_end_raw)
        if end is None or end < 0:
            end = duration
        if duration is not None and duration >= 0:
            begin = min(begin, duration)
            end = min(end, duration)
        if end is None:
            return begin, None, None
        end = max(begin, end)
        return begin, end, end - begin
