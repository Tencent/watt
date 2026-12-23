"""Read-only Event ↔ WAV lookup on the same verified WWU snapshot as the other tools."""
from __future__ import annotations

from collections import defaultdict
from itertools import islice
import math
from pathlib import PureWindowsPath

from watt.core.audio_utils import get_wav_duration
from ..check_streaming.planning import EvidenceError
from ..check_streaming.wwu import source_path
from ..export_list.relations import build_reports
from ..export_list.snapshot import CONTAINERS, Snapshot, check
from ..wwu_index import ACTOR, BANKS, EVENTS, MUSIC
from ..wwu_references import open_references
from .core import EventAudioQueryEngine, MAX_MATCHED_EVENTS, MAX_SOUND_RESULTS, MEDIA_TYPES, _short_id


def _group(rows, key):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[key]].append(row)
    return grouped


def _unique(rows):
    """A GUID with conflicting definitions cannot identify a parent or source."""
    return {key: group[0] for key, group in _group(rows, "id").items() if key and len(group) == 1}


def _property(node, name, defaults):
    """Use a single static value only. Never guess a platform or a modulated value."""
    for owner in (node, defaults.get(node.tag)):
        if owner is None:
            continue
        props = owner.findall(f"PropertyList/Property[@Name='{name}']")
        if not props:
            continue
        if len(props) != 1 or len(owner.findall("PropertyList")) != 1:
            raise ValueError(name)
        prop = props[0]
        if len(prop) == 0 and "Value" in prop.attrib and "Platform" not in prop.attrib:
            return prop.get("Value")
        if (len(prop) == 1 and "Value" not in prop.attrib and prop[0].tag == "ValueList"
                and not prop[0].attrib and len(prop[0]) == 1 and prop[0][0].tag == "Value"
                and not prop[0][0].attrib and len(prop[0][0]) == 0 and prop[0][0].text):
            return prop[0][0].text
        raise ValueError(name)
    return None


def _curve(attenuation):
    usages = attenuation.findall("CurveUsageInfoList/VolumeDryUsage/CurveUsageInfo")
    if (len(usages) != 1 or usages[0].get("Platform", "Linked") != "Linked"
            or usages[0].get("CurveToUse") != "Custom" or len(usages[0].findall("Curve")) != 1):
        return None, None
    try:
        points = [{"x": float(p.findtext("XPos")), "y": float(p.findtext("YPos"))}
                  for p in usages[0].findall("Curve/PointList/Point")]
    except (TypeError, ValueError):
        return None, None
    if not all(math.isfinite(v) for p in points for v in p.values()):
        return None, None
    return EventAudioQueryEngine.minimum_volume_distance(points)


class OfflineQueryEngine:
    """One project snapshot and one lazily computed inclusion map per query batch."""

    def __init__(self, project_file: str, is_cancelled=None):
        self.project_file = project_file
        self.cancelled = is_cancelled or (lambda: False)

    def __enter__(self):
        self._session = open_references(self.project_file, self.cancelled)
        self.refs = self._session.__enter__()
        self._durations = {}
        self._attenuations = {}
        self._wav_names = None
        self._events = None
        self._banks = None
        self._defaults = {n.get("ClassName"): n for n in self.refs.project.findall("SharedValues/SharedPropertyList")}
        if "AudioSource" in self._defaults:
            self._defaults.setdefault("AudioFileSource", self._defaults["AudioSource"])
        return self

    def __exit__(self, *exc):
        return self._session.__exit__(*exc)

    def _catalog(self):
        if self._events is None:
            self._events = [o for o in self.refs.by_type("Event") if o["hierarchy"] == EVENTS]
            self._by_name = defaultdict(list)
            for event in self._events:
                self._by_name[event["name"].casefold()].append(event)
        return self._events

    def _bank_map(self):
        # Keep export_list's filter bit, indirect inclusion, exclusion and ambiguity
        # semantics. Re-opening saved_snapshot here would scan every WWU again.
        snapshot = Snapshot()
        for obj in self._catalog():
            snapshot.add({**obj, "workunit": obj["work_unit_id"]})
        for tag in CONTAINERS:
            for obj in self.refs.by_type(tag):
                if obj["hierarchy"] == EVENTS:
                    snapshot.add({**obj, "workunit": obj["work_unit_id"]})
        banks = [obj for obj in self.refs.by_type("SoundBank") if obj["hierarchy"] == BANKS]
        links = defaultdict(list)
        for kind in ("inclusion", "exclusion"):
            for edge in self.refs.outgoing([bank["id"] for bank in banks], kind):
                mask = edge["filter"]
                links[edge["source"]].append({
                    "object": edge["target"], "unit": edge["work_unit_id"],
                    "exclude": kind == "exclusion", "events": None if mask is None else bool(mask & 1),
                })
        snapshot.banks = [{**bank, "refs": links[bank["id"]]} for bank in banks]
        for obj in self.refs.objects(snapshot.outside_ids().values()):
            snapshot.add({**obj, "external": True, "workunit": obj["work_unit_id"]})
        reports, _, _ = build_reports(snapshot, self.cancelled)
        return {r["id"]: (sorted(set(r["direct_banks"] + r["indirect_banks"])),
                          sorted(r["excluded_banks"]), bool(r["issues"])) for r in reports}

    def _event_row(self, event):
        if self._banks is None:
            self._banks = self._bank_map()
        banks, excluded, uncertain = self._banks[event["id"]]
        uncertain = uncertain or BANKS not in self.refs.units
        status = "unverified" if uncertain else "included" if banks else "excluded" if excluded else "none"
        return dict(event_id=event["id"], event_name=event["name"], event_path=event["path"],
                    event_short_id=_short_id({"shortId": event["short_id"]}),
                    bank_names=banks, excluded_bank_names=excluded,
                    bank_status=status, status_codes=["bank_unverified"] if uncertain else [])

    @staticmethod
    def _link(action, edge, target):
        return dict(action_id=action["id"], action_name=action["name"] or action["id"],
                    action_type=edge["action_type"], target_id=edge["target"],
                    target_name=target.get("name", edge["name"]), target_path=target.get("path", ""),
                    target_type=target.get("type", ""))

    def _sounds(self, target):
        if target["hierarchy"] not in {ACTOR, MUSIC} or target["type"] in CONTAINERS:
            return
        pending = [target]
        seen = set()
        while pending:
            parents = []
            for obj in pending:
                if obj["id"] in seen:
                    continue
                seen.add(obj["id"])
                if obj["type"] in MEDIA_TYPES:
                    yield obj
                else:
                    parents.append(obj["id"])
            pending = self.refs.children(parents) if parents else []

    def _forward(self, events):
        unique = _unique(self.refs.objects([e["id"] for e in events]))
        actions = [o for o in self.refs.children(unique) if o["type"] == "Action"]
        by_parent = _group(actions, "parent")
        links = self.refs.outgoing([a["id"] for a in actions], "action")
        targets = _unique(self.refs.objects([l["target"] for l in links if l["status"] == "ok"]))
        by_action = _group(links, "source")
        for event in events:
            check(self.cancelled)
            base = self._event_row(event)
            if event["id"] not in unique:
                yield base, {}, {}, ["ambiguous_event", "duplicate_definition"]
                continue
            children = by_parent[event["id"]]
            has_play = any(edge["action_type"] == 1 for a in children for edge in by_action[a["id"]])
            if not children:
                yield base, {}, {}, ["no_play_action"]
            for action in children:
                edges = by_action[action["id"]]
                if len(edges) != 1:
                    yield {**base, "action_id": action["id"]}, {}, {}, ["ambiguous_target"]
                    continue
                edge = edges[0]
                target = targets.get(edge["target"], {}) if edge["status"] == "ok" else {}
                link = {**base, **self._link(action, edge, target)}
                if edge["action_type"] != 1:
                    flags = ["unknown_action_type" if edge["action_type"] is None else "non_play"]
                    if not has_play and edge["action_type"] is not None:
                        flags.append("no_play_action")
                    yield link, {}, {}, flags
                elif edge["status"] != "ok" or not target:
                    yield link, {}, {}, ["no_target", edge["reason"] or "missing_target"]
                else:
                    found = False
                    for sound in self._sounds(target):
                        found = True
                        yield link, sound, {}, []
                    if not found:
                        yield link, {}, {}, ["no_sound"]

    def _wav_candidates(self, value):
        rows = self.refs.sources_for_paths(value)
        if rows:
            return rows, []
        # Never resolve a filename collision to just the first source.
        if self._wav_names is None:
            self._wav_names = defaultdict(set)
            for _, wav in self.refs._rows("ref_audio", columns="file,wav"):
                if wav:
                    self._wav_names[wav.rsplit("\\", 1)[-1]].add(wav)
        keys = self._wav_names.get(PureWindowsPath(value).name.casefold(), ())
        codes = ["wav_name_only"]
        if len(keys) > 1:
            codes.append("ambiguous_wav")
        return self.refs.sources_for_paths(sorted(keys)), codes

    def _reverse(self, sources):
        # Only include the matched sources. A multilingual Sound may have unrelated WAVs.
        ids = {s["owner"] for s in sources}
        nodes = _unique(self.refs.objects(ids) + self.refs.ancestors(ids))
        parents = {k for k, v in nodes.items() if v["type"] not in CONTAINERS}
        edges = self.refs.incoming(parents, "action")
        links = _group(edges, "target")
        actions = _unique(self.refs.objects([e["source"] for e in edges]))
        events = _unique(self.refs.objects([a["parent"] for a in actions.values()]))
        matched = set()
        for source in sources:
            check(self.cancelled)
            sound = nodes.get(source["owner"], {})
            if sound.get("type") not in MEDIA_TYPES:
                yield {}, {}, source, ["ambiguous_owner"]
                continue
            owner = sound
            found, seen = False, set()
            unverified = False
            while owner and owner["id"] not in seen:
                seen.add(owner["id"])
                for edge in links[owner["id"]]:
                    if edge["action_type"] not in (None, 1):
                        continue
                    action = actions.get(edge["source"])
                    event = events.get(action["parent"]) if action else None
                    if (edge["action_type"] != 1 or edge["status"] != "ok"
                            or not event or event["type"] != "Event"):
                        unverified = True
                        continue
                    matched.add(event["id"])
                    if len(matched) > MAX_MATCHED_EVENTS:
                        self._overflow = "event_limit"
                        return
                    yield {**self._event_row(event), **self._link(action, edge, owner)}, sound, source, []
                    found = True
                if owner["parent"] and owner["parent"] not in nodes:
                    unverified = True
                owner = nodes.get(owner["parent"])
            if not found:
                yield {}, sound, source, ["event_unverified"] if unverified or owner else ["no_event"]

    def _attenuation(self, slot):
        custom = slot.findall("Custom/Attenuation")
        refs = slot.findall("ObjectRef")
        if len(custom) + len(refs) != 1:
            raise ValueError("ambiguous_attenuation")
        if custom:
            node = custom[0]
            info = dict(id=node.get("ID", ""), name=node.get("Name", ""), path="")
        else:
            key = refs[0].get("ID", "").upper(), refs[0].get("WorkUnitID", "").upper()
            if key in self._attenuations:
                return self._attenuations[key]
            matches = self.refs.objects(key[0])
            if (len(matches) != 1 or matches[0]["work_unit_id"] != key[1]
                    or matches[0]["type"] != "Attenuation"):
                raise ValueError("unresolved_attenuation")
            info = matches[0]
            node = self.refs.elements([key[0]]).get(key[0])
            if node is None:
                raise ValueError("missing_attenuation")
        distance, volume = _curve(node)
        result = dict(attenuation_id=info["id"], attenuation_name=info["name"],
                      attenuation_path=info["path"], minimum_distance=distance, minimum_volume=volume)
        if refs:
            self._attenuations[key] = result
        return result

    def _position(self, sound, parents, elements):
        """Find the nearest override, otherwise use the top audio object's settings."""
        owner = sound
        seen = set()
        prop = "PositioningType" if self.refs.schema == "80" else "3DSpatialization"
        while owner:
            if owner["id"] in seen:
                raise ValueError("cyclic_parent")
            seen.add(owner["id"])
            if owner["type"] not in CONTAINERS:
                node = elements.get(owner["id"])
                if node is None:
                    raise ValueError("ambiguous_owner")
                effective = owner
                override = _property(node, "OverridePositioning", self._defaults)
                if override in ("True", "1"):
                    break
                if override not in (None, "False", "0"):
                    raise ValueError("positioning_override_unavailable")
            if owner["parent"] and owner["parent"] not in parents:
                raise ValueError("unresolved_parent")
            owner = parents.get(owner["parent"])
        value = _property(node, prop, self._defaults)
        if value not in (("0", "1") if prop == "PositioningType" else ("0", "1", "2")):
            raise ValueError("positioning_unknown")
        data = dict(positioning="2D" if value == "0" else "3D", positioning_owner_id=effective["id"],
                    positioning_owner_name=effective["name"], positioning_owner_path=effective["path"])
        if value == "0":
            return data, ["2d_sound"]
        slots = node.findall("ReferenceList/Reference[@Name='Attenuation']")
        if not slots:
            return data, ["no_attenuation"]
        try:
            if len(slots) != 1:
                raise ValueError("duplicate_attenuation")
            data.update(self._attenuation(slots[0]))
        except ValueError:
            return data, ["attenuation_unresolved"]
        return data, [] if data["minimum_distance"] is not None else ["curve_unavailable"]

    def _source(self, source, elements):
        if not source:
            return {}, ["no_audio_source"]
        result = dict(source_id=source["id"], language=source["language"])
        node = elements.get(source["id"])
        if node is None or node.tag != "AudioFileSource":
            return result, ["ambiguous_source"]
        result["source_name"] = node.get("Name", "")
        result["source_short_id"] = _short_id({"shortId": node.get("ShortID")})
        try:
            path = source_path(node, self.refs.originals, self.refs.languages)
        except (EvidenceError, OSError, RuntimeError):
            return result, ["no_wav_path"]
        result["wav_path"] = str(path)
        if path not in self._durations:
            self._durations[path] = get_wav_duration(str(path)) or None
        duration = result["source_duration"] = self._durations[path]
        codes = [] if duration else ["duration_unavailable"]
        try:
            begin, end = (float(_property(node, k, self._defaults) or "-1") for k in ("TrimBegin", "TrimEnd"))
            if any(not math.isfinite(v) or v < 0 and v != -1 for v in (begin, end)):
                raise ValueError("invalid_trim")
            if 0 <= end < begin:
                raise ValueError("inverted_trim")
            first, last, actual = EventAudioQueryEngine.calculate_trimmed_duration(duration, begin, end)
            result.update(trim_begin=first, trim_end=last, actual_duration=actual)
        except ValueError:
            codes.append("trim_query_failed")
        return result, codes

    def _expand(self, paths, codes):
        sounds = {sound["id"]: sound for _, sound, _, _ in paths if sound}
        sources = _group(self.refs.sources(sounds), "owner")
        parents = _unique(self.refs.ancestors(sounds))
        needed = set(sounds) | {s["id"] for group in sources.values() for s in group}
        needed.update(k for k, p in parents.items() if p["type"] not in CONTAINERS)
        elements = self.refs.elements(needed)
        positions = {}
        empty = dict(
            event_id="",
            event_name="",
            event_path="",
            event_short_id=None,
            action_id="",
            action_name="",
            action_type=None,
            target_type="",
            target_id="",
            target_name="",
            target_path="",
            sound_id="",
            sound_name="",
            sound_path="",
            attenuation_id="",
            attenuation_name="",
            attenuation_path="",
            minimum_distance=None,
            positioning_owner_name="",
            positioning_owner_path="",
            positioning_owner_id="",
            source_short_id=None,
            minimum_volume=None,
            positioning="",
            source_id="",
            source_name="",
            wav_path="",
            language="",
            source_duration=None,
            trim_begin=None,
            trim_end=None,
            actual_duration=None,
        )
        for link, sound, source, issues in paths:
            check(self.cancelled)
            row = {**empty, "bank_names": [], "excluded_bank_names": [], "bank_status": "", **link}
            flags = list(codes) + issues + row.get("status_codes", [])
            if sound:
                guid = sound["id"]
                row.update(sound_id=guid, sound_name=sound["name"], sound_path=sound["path"])
                if guid not in elements:
                    yield {**row, "status_codes": flags + ["ambiguous_owner"]}
                    continue
                if guid not in positions:
                    try:
                        positions[guid] = self._position(sound, parents, elements)
                    except ValueError:
                        positions[guid] = {}, ["positioning_unknown"]
                pos, problems = positions[guid]
                row.update(pos)
                flags += problems
            matches = [source] if source or not sound else sources[sound["id"]] or [{}]
            for match in matches:
                detail, extra = self._source(match, elements) if match or sound else ({}, [])
                yield {**row, **detail, "status_codes": list(dict.fromkeys(flags + extra))}

    def query(self, query_input):
        check(self.cancelled)
        self._overflow = ""
        codes = []
        if query_input.kind == "wav":
            sources, codes = self._wav_candidates(query_input.value)
            if len(sources) > MAX_SOUND_RESULTS:
                self._overflow = "row_limit"
            iterator = self._reverse(sources[:MAX_SOUND_RESULTS])
        else:
            if query_input.kind == "guid":
                key = "{" + query_input.value.strip("{}").upper() + "}"
                events = [e for e in self.refs.objects(key) if e["hierarchy"] == EVENTS and e["type"] == "Event"]
            else:
                self._catalog()
                events = self._by_name.get(query_input.value.casefold(), [])
            if len(events) > 1:
                codes.append("ambiguous_event")
            if len(events) > MAX_MATCHED_EVENTS:
                self._overflow = "event_limit"
            iterator = self._forward(events[:MAX_MATCHED_EVENTS])
        paths = list(islice(iterator, MAX_SOUND_RESULTS + 1))
        rows = list(islice(self._expand(paths, codes), MAX_SOUND_RESULTS + 1))
        if len(rows) > MAX_SOUND_RESULTS:
            self._overflow = "row_limit"
            rows.pop()
        if self._overflow:
            for row in rows:
                row["status_codes"].extend(["truncated", self._overflow])
        return sorted(rows, key=lambda row: (
            row["event_name"].casefold(), row["sound_path"].casefold(),
            row["language"].casefold(), row["source_name"].casefold(),
        ))
