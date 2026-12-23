"""Additive, dry-path gain estimates. Never substitute a local bus for an inherited route."""
from collections import Counter
import math

from ..audio_source_scan import _get_rows, _key, SOURCE_BATCH_SIZE
from ..check_streaming.planning import EvidenceError
from ..wwu_index import MIXER
from ..wwu_review import _bus_ref, _resolve_busses

VOICE = ("Volume", "MakeUpGain")
BUS = (*VOICE, "BusVolume")
ACTOR_TYPES = {
    "Sound",
    "ActorMixer",
    "PropertyContainer",
    "RandomSequenceContainer",
    "SwitchContainer",
    "BlendContainer",
}
LIMITS = ["RTPC", "states", "effects", "randomizers", "normalization", "attenuation",
          "voice summing", "aux sends", "runtime mix"]


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _saved_gain(batch, node, key, platform):
    props = node.findall(f"PropertyList/Property[@Name='{key}']")
    # RTPC curves modify playback. They do not replace the editable static base.
    if (
        len(props) == 1
        and len(props[0]) > 0
        and all(x.tag == "RTPCList" for x in props[0])
        and "Value" not in props[0].attrib
    ):
        props = []
    if not props:
        shared = batch.index.project.findall(f"SharedValues/SharedPropertyList[@ClassName='{node.tag}']")
        if len(shared) == 1:
            props = shared[0].findall(f"PropertyList/Property[@Name='{key}']")
    if not props and key == "VolumeOffset":
        return 0.0
    if len(props) != 1:
        return None
    prop = props[0]
    if prop.get("Type") not in ("Real64", "Real32"):
        return None
    static = [child for child in prop if child.tag != "RTPCList"]
    if not static and set(prop.attrib) == {"Name", "Type", "Value"}:
        return _number(prop.get("Value"))
    if (set(prop.attrib) != {"Name", "Type"} or len(static) != 1 or static[0].tag != "ValueList"
            or static[0].attrib or len(static[0]) == 0):
        return None
    values = {}
    for item in static[0]:
        name = item.get("Platform")
        if item.tag != "Value" or item.keys() not in ([], ["Platform"]) or len(item) > 0 or name in values:
            return None
        values[name] = _number(item.text)
    if not platform and any(k is not None for k in values):
        return None
    return values.get(platform, values.get(None))


def _part(node, keys, batch=None, platform=None):
    if batch is not None:
        identity = {"id": node.get("ID"), "name": node.get("Name"), "type": node.tag}
        gains = {key: _saved_gain(batch, node, key, platform) for key in keys}
    else:
        identity = {key: node.get(key) for key in ("id", "name", "type")}
        gains = {key: _number(node.get("@" + key)) for key in keys}
    return {**identity, "db": gains}


def _result(parts, error=None):
    values = [value for part in parts for value in part["db"].values()]
    if not error and (not values or None in values):
        error = "gain_unavailable"
    return {"gain_chain": parts, "gain_db": None if error else sum(values), "gain_error": error}


def saved_chains(batch, rows, platform=None):
    if platform and platform not in {p.get("Name") for p in batch.index.project.findall("Platforms/Platform")}:
        raise ValueError("Unknown platform for saved project.")
    routes = {}
    for guid, chain in batch.chains.items():
        if guid not in batch.errors:
            try:
                routes[guid] = _bus_ref(batch, chain, False)[0]
            except EvidenceError as exc:
                batch.errors[guid] = str(exc)
    resolved = _resolve_busses(batch, {route[0] for route in routes.values()})
    parents = {}
    matches = batch.index.matches(MIXER, resolved, ancestors=parents) if resolved else {}
    for row in rows:
        if batch.index.cancelled():
            raise InterruptedError
        guid, sid = row["guid"], row["source_guid"]
        chain = batch.chains.get(guid, [])
        parts = []
        sources = [s for s in chain[0].findall("ChildrenList/AudioFileSource")
                   if _key(s.get("ID")) == sid] if chain else []
        if len(sources) == 1:
            parts.append(_part(sources[0], ["VolumeOffset"], batch, platform))
        route = routes.get(guid)
        for node in chain:
            keys = (*VOICE, "OutputBusVolume") if route and node.get("ID") == route[2] else VOICE
            parts.append(_part(node, keys, batch, platform))
        error = batch.errors.get(guid)
        if not error and len(sources) != 1:
            error = "source_unavailable"
        if route and route[0] in resolved and (not route[1] or resolved[route[0]][0] == route[1]):
            uid, _, bus = matches[route[0]][0]
            nodes = [bus, *(p for p in parents[bus] if p.tag not in ("Folder", "WorkUnit"))]
            if (batch.index.units[MIXER][uid].mode == "Nested"
                    or any(p.tag not in ("Bus", "AuxBus") for p in nodes)):
                error = "incomplete_bus_chain"
            parts.extend(_part(p, BUS, batch, platform) for p in nodes)
        elif not error:
            error = "bus_unavailable"
        row.update(_result(parts, error))


def _fetch(tool, ids, keys):
    ids = sorted(set(filter(None, ids)))
    out = {}
    fields = ["id", "type", "name", "parent", *("@" + key for key in keys)]
    for pos in range(0, len(ids), SOURCE_BATCH_SIZE):
        batch = ids[pos:pos + SOURCE_BATCH_SIZE]
        data = _get_rows(tool, batch, fields) or []
        counts = Counter(_key(obj) for obj in data if isinstance(obj, dict))
        for obj in data:
            key = _key(obj) if isinstance(obj, dict) else None
            if key in batch and counts[key] == 1:
                out[key] = obj
    return out


def _graph(tool, ids, keys):
    graph, seen = {}, set()
    pending = set(ids)
    for _ in range(64):
        pending -= seen
        if not pending:
            break
        seen.update(pending)
        level = _fetch(tool, pending, keys)
        graph.update(level)
        pending = {_key(x.get("parent")) for x in level.values() if x.get("type") != "PhysicalFolder"}
    return graph


def _walk(graph, gid, kinds):
    chain, seen = [], set()
    while gid and gid not in seen and gid in graph:
        seen.add(gid)
        obj = graph[gid]
        kind = obj.get("type")
        if kind == "PhysicalFolder":
            return chain, None
        if kind not in ("Folder", "WorkUnit"):
            if kind not in kinds:
                return chain, "unsupported_ancestor"
            chain.append(obj)
        parent = _key(obj.get("parent"))
        if not parent and kind == "WorkUnit":
            return chain, None
        gid = parent
    return chain, "hierarchy_incomplete"


def live_chains(tool, rows):
    """Request each ancestor once per level, even for large groups sharing the same bus."""
    sources = _fetch(tool, (r["source_guid"] for r in rows), ["VolumeOffset"])
    actors = _graph(tool, (r["guid"] for r in rows), (*VOICE, "OverrideOutput", "OutputBus", "OutputBusVolume"))
    routes = {}
    for guid in {r["guid"] for r in rows}:
        chain, error = _walk(actors, guid, ACTOR_TYPES)
        owner = None
        if not chain or chain[0]["type"] != "Sound":
            error = "sound_unavailable"
        for owner in chain:
            if owner is chain[-1] or owner.get("@OverrideOutput") is True:
                break
            if owner.get("@OverrideOutput") is not False:
                error = "unknown_output_override"
                break
        routes[guid] = (chain, owner, _key(owner.get("@OutputBus")) if owner and not error else None, error)
    buses = _graph(tool, (val[2] for val in routes.values()), BUS)
    for row in rows:
        source = sources.get(row["source_guid"], {})
        chain, owner, bus_id, error = routes[row["guid"]]
        parts = []
        if source.get("type") == "AudioFileSource" and _key(source.get("parent")) == row["guid"]:
            parts.append(_part(source, ["VolumeOffset"]))
        else:
            error = error or "source_unavailable"
        for node in chain:
            parts.append(_part(node, (*VOICE, "OutputBusVolume") if node is owner else VOICE))
        bus_chain, bus_error = _walk(buses, bus_id, {"Bus", "AuxBus"})
        parts.extend(_part(node, BUS) for node in bus_chain)
        row.update(_result(parts, error or bus_error or (None if bus_chain else "bus_unavailable")))
