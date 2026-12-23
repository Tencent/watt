"""Enumerate Wwise Originals and measure the same sources in either audio check."""
from dataclasses import dataclass, field
from pathlib import Path

from watt.core.waapi_compat.response import normalize_response_field
from .check_streaming.planning import canonical_guid, object_key, EvidenceError
from .check_streaming.wwu import read_sound_nodes, project_sources, source_path
from .wav_analysis import WavMeasurements


def _source(sound, guid="", name="", filepath="", reason="", work_unit=""):
    return {"obj": sound, "source_guid": object_key(guid), "source_name": name,
            "filepath": str(filepath or ""), "reason": reason, "work_unit": work_unit}


def saved_sources(project_file, ids, cancelled, *, index=None):
    project, sounds = read_sound_nodes(project_file, [canonical_guid(guid) for guid in ids], cancelled, index=index)
    originals, languages = project_sources(project_file, project)
    for fact, node in sounds:
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        sources = []
        if node is not None:
            for child in node.findall("ChildrenList/*"):
                if child.tag not in ("AudioFileSource", "SourcePlugin"):
                    continue
                row = _source(fact.obj, child.get("ID", ""), child.get("Name", ""), work_unit=fact.work_unit)
                if child.tag == "SourcePlugin":
                    row["reason"] = "plugin_source"
                else:
                    try:
                        row["filepath"] = str(source_path(child, originals, languages))
                    except EvidenceError as exc:
                        row["reason"] = str(exc)
                sources.append(row)
        yield sources or [_source(fact.obj, reason=fact.reason or "no_audio_sources", work_unit=fact.work_unit)]


SOURCE_BATCH_SIZE = 200


def _get_rows(tool, ids, fields, *, children=False):
    if tool.is_cancelled():
        raise InterruptedError("Operation cancelled.")
    args = {"from": {"id": ids}, "options": {"return": fields}}
    if children:
        args["transform"] = [{"select": ["children"]}]
    try:
        result = tool.safe_call_waapi("ak.wwise.core.object.get", args)
    except (RuntimeError, OSError):
        result = None
    if tool.is_cancelled():
        raise InterruptedError("Operation cancelled.")
    rows = result.get("return") if isinstance(result, dict) and "error" not in result else None
    return rows if isinstance(rows, list) else None


def _key(value):
    if isinstance(value, dict):
        value = value.get("id")
    return object_key(value) if isinstance(value, str) and value.strip() else None


def _group_children(rows, owners, *, require_parent):
    """Ambiguous ownership invalidates the batch. A missing child affects its parent only."""
    if rows is None:
        return {}
    grouped = {key: [] for key in owners}
    seen = set()
    for child in rows:
        key = _key(child)
        if not key or not isinstance(child, dict) or not child.get("type") or key in seen:
            return {}
        seen.add(key)
        parent = _key(child.get("parent")) if require_parent or "parent" in child else next(iter(owners))
        if parent not in grouped:
            return {}
        grouped[parent].append(child)
    return grouped


def batch_live_data(tool, sounds, fields, path_field):
    """Read Sound metadata and children with two requests, retaining counts for single retries."""
    if len(sounds) < 2:
        return {}, {}
    ids = [sound["id"] for sound in sounds]
    expected = {_key(guid) for guid in ids}
    rows = _get_rows(tool, ids, [*fields, "childrenCount"])
    if rows is None:
        return {}, {}
    metadata = {}
    for row in rows:
        key = _key(row)
        if not isinstance(row, dict) or key not in expected or key in metadata:
            return {}, {}
        metadata[key] = row
    counts = {key: row["childrenCount"] for key, row in metadata.items()
              if type(row.get("childrenCount")) is int and row["childrenCount"] >= 0}
    if not counts:
        return {}, {}
    children = _get_rows(tool, ids, ["id", "type", "name", "parent", path_field], children=True)
    grouped = _group_children(children, expected, require_parent=True)
    return {key: (metadata[key], grouped[key]) for key, count in counts.items()
            if key in grouped and len(grouped[key]) == count}, counts


def _sources(sound, children):
    sources = []
    for child in children:
        if child["type"] == "AudioFileSource":
            paths = [value for name, value in child.items() if normalize_response_field(name) == "originalFilePath"]
            path = paths[0] if paths else ""
            conflict = any(value != path for value in paths)
            sources.append(_source(sound, child["id"], child.get("name", ""),
                                   path if not conflict and isinstance(path, str) else "",
                                   reason="conflicting_source_paths" if conflict else ""))
        elif child["type"] == "SourcePlugin":
            sources.append(_source(sound, child["id"], child.get("name", ""), reason="plugin_source"))
    return sources or [_source(sound, reason="no_audio_sources")]


def live_sources(tool, sounds):
    path_field = tool._get_property_name("originalFilePath")
    for start in range(0, len(sounds), SOURCE_BATCH_SIZE):
        batch = sounds[start:start + SOURCE_BATCH_SIZE]
        data, counts = batch_live_data(tool, batch, ["id"], path_field)
        for sound in batch:
            if tool.is_cancelled():
                raise InterruptedError("Operation cancelled.")
            key = _key(sound)
            if key in data:
                children = data[key][1]
            else:
                # Older servers may omit parent or childrenCount. Never accept a
                # truncated single response when the batch established the count.
                rows = _get_rows(tool, [sound["id"]], ["id", "type", "name", path_field], children=True)
                children = _group_children(rows, [key], require_parent=False).get(key)
                if children is None or (key in counts and len(children) != counts[key]):
                    yield [_source(sound, reason="source_query_failed")]
                    continue
            yield _sources(sound, children)


@dataclass
class AudioScan:
    matched: list = field(default_factory=list)
    mismatched: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    coverage: list = field(default_factory=list)
    wav_cache: dict = field(default_factory=dict)
    cancelled: bool = False

    def plan(self, project_file, **options):
        return {"backend": "wwu" if project_file else "waapi", "coverage": self.coverage,
                "wav_cache": self.wav_cache, **options,
                **({"project_file": str(Path(project_file).resolve())} if project_file else {})}


def measure_sources(tool, groups, total, page, measure, metric, matches):
    cache = WavMeasurements(metric, measure, tool.is_cancelled)
    scan = AudioScan(wav_cache=cache.stats)
    try:
        for index, sources in enumerate(groups, 1):
            tool.update_progress(index, total, page)
            for row in sources:
                if tool.is_cancelled():
                    raise InterruptedError("Operation cancelled.")
                path = row["filepath"]
                if not row["reason"]:
                    if not path:
                        row["reason"] = "source_path_missing"
                    elif not Path(path).is_file():
                        row["reason"] = "wav_missing"
                    else:
                        value = cache.get(path)
                        if tool.is_cancelled():
                            raise InterruptedError("Operation cancelled.")
                        if value is None:
                            row["reason"] = "wav_unreadable"
                        else:
                            row[metric] = value
                if row["reason"]:
                    status = "skipped"
                    scan.skipped.append(row)
                elif matches(row[metric]):
                    status = "matched"
                    scan.matched.append(row)
                else:
                    status = "mismatched"
                    scan.mismatched.append(row)
                sound = row["obj"]
                entry = {"guid": object_key(sound["id"]), "name": sound.get("name", ""), "path": sound.get("path", ""),
                         "source_guid": row["source_guid"], "source_name": row["source_name"], "filepath": path,
                         "status": status, "reason": row["reason"]}
                if row["work_unit"]:
                    entry["work_unit"] = row["work_unit"]
                if metric in row:
                    entry["rms_dbfs" if metric == "rms" else metric] = row[metric]
                scan.coverage.append(entry)
    except InterruptedError:
        scan.cancelled = True
        tool.log(tool.t("task_cancelled"), page)
    finally:
        cache.close()
        tool.update_progress(0, 0, page)
    return scan
