"""Compare indexed Event previews with full scans, exclusively on a temporary copy.

    python -X utf8 scripts/benchmark_wwu_index.py Game.wproj "{EVENT-OR-FOLDER-GUID}"

Times exclude copying and verification. "cold" starts with an empty application
index, while the operating system can cache files. No Wwise connection is used.
"""
import argparse
import json
from pathlib import Path, PureWindowsPath
import shutil
import sys
import tempfile
from time import perf_counter
from uuid import NAMESPACE_URL, uuid5
import xml.etree.ElementTree as ET

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from watt.tools.check_streaming import wwu
from watt.tools.check_streaming.event_wwu import read_event_scope
from watt.tools.check_streaming.planning import plan_streaming
from watt.tools.wwu_index import ACTOR, EVENTS, open_index, uncached_reads
from watt.tools.wwu_request import canonical_guid


SECTIONS = [ACTOR, EVENTS]


def _cancelled():
    return False


def _copy(source, clone, relative):
    src, dst = (source / relative).resolve(strict=True), clone / relative
    if not src.is_relative_to(source) or not dst.resolve().is_relative_to(clone):
        raise ValueError(f"Path escapes the project: {relative}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation makes each destination an independent file even on the same volume.
    with src.open("rb") as reader, dst.open("xb") as writer:
        shutil.copyfileobj(reader, writer)


def _prepare(original, clone, ids, mode):
    """Copy declared WWUs first. Resolve selected WAVs using the clone's XML."""
    _copy(original.parent, clone, original.name)
    project = clone / original.name
    folders = {section.casefold(): set() for section in SECTIONS}
    for entry in ET.parse(project).findall("ProjectInfo/Project/PhysicalFolderList/PhysicalFolder"):
        path = PureWindowsPath(entry.get("Path", ""))
        if path.parts and path.parts[0].casefold() in folders:
            relative = wwu.relative_path(clone, str(path)).relative_to(clone)
            folders[path.parts[0].casefold()].add(relative)
    events, actors = [], []
    for section, files in ((EVENTS, events), (ACTOR, actors)):
        for relative in sorted(folders[section.casefold()]):
            folder = (original.parent / relative).resolve(strict=True)
            if not folder.is_relative_to(original.parent):
                raise ValueError(f"Folder escapes the project: {relative}")
            (clone / relative).mkdir(parents=True, exist_ok=True)
            for src in sorted(folder.glob("*.wwu")):
                _copy(original.parent, clone, relative / src.name)
                files.append(clone / relative / src.name)
    with uncached_reads():
        sounds, scope = read_event_scope(project, ids, mode, _cancelled)
        info, rows = wwu.read_sound_nodes(project, sounds, _cancelled)
    originals, languages = wwu.project_sources(project, info)
    wavs = {}
    for _, node in rows:
        if node is None:
            continue
        for source in node.findall("ChildrenList/AudioFileSource"):
            relative = wwu.source_path(source, originals, languages).relative_to(clone)
            if relative.suffix.lower() != ".wav":
                raise ValueError(f"Expected a WAV source: {relative}")
            if relative not in wavs and (original.parent / relative).is_file():
                _copy(original.parent, clone, relative)
                wavs[relative] = (source.findtext("Language"), source.findtext("AudioFile"))
    ref = next((r for r in scope["references"] if r["sound_ids"]), None)
    if not ref or not wavs:
        raise ValueError("Choose a scope containing a resolved Action and a saved WAV.")
    print(json.dumps({"events_wwu": len(events), "actor_wwu": len(actors), "wavs": len(wavs)}), flush=True)
    return project, events, actors[0].parent, ref, next(iter(wavs.values()))


def _redirect(events, ref, unit_id, sound_id):
    """Change a single known Action, initially leaving its target unresolved."""
    for path in events:
        doc = ET.parse(path)
        for event in doc.iter("Event"):
            if event.get("ID", "").upper() != ref["event_id"]:
                continue
            for action in event.findall("ChildrenList/Action"):
                if action.get("ID", "").upper() != ref["action_id"]:
                    continue
                target = action.find("ReferenceList/Reference[@Name='Target']/ObjectRef")
                if target is None or canonical_guid(target.get("ID", "")) != ref["target_id"]:
                    raise RuntimeError("Action target changed during preparation.")
                target.attrib.update(ID=sound_id, WorkUnitID=unit_id, Name="BenchmarkSound")
                # Replace the copy atomically, never opening an existing file for writing.
                draft = path.with_suffix(".tmp")
                with draft.open("xb") as out:
                    doc.write(out, encoding="utf-8", xml_declaration=True)
                draft.replace(path)
                return
    raise ValueError("Selected Action was not found in the copied Events.")


def _new_unit(path, unit_id, sound_id, sample):
    doc = ET.Element("WwiseDocument", Type="WorkUnit", SchemaVersion="80", ID=unit_id)
    unit = ET.SubElement(ET.SubElement(doc, "AudioObjects"), "WorkUnit",
                         Name=path.stem, PersistMode="Standalone", ID=unit_id)
    sound = ET.SubElement(ET.SubElement(unit, "ChildrenList"), "Sound", ID=sound_id, Name="BenchmarkSound")
    audio = ET.SubElement(ET.SubElement(sound, "ChildrenList"), "AudioFileSource")
    ET.SubElement(audio, "Language").text = sample[0]
    ET.SubElement(audio, "AudioFile").text = sample[1]
    with path.open("xb") as out:
        ET.ElementTree(doc).write(out, encoding="utf-8", xml_declaration=True)


def _preview(project, ids, mode, **options):
    sounds, scope = read_event_scope(project, ids, mode, _cancelled, **options)
    facts = wwu.read_wwu_facts(project, sounds, True, _cancelled, **options) if sounds else []
    plan = plan_streaming(facts, threshold=5, check_zerolatency=True, backend="wwu", project_file=str(project))
    return {"event_scope": scope, **plan}


def _measure(stage, project, ids, mode, work):
    start = perf_counter()
    with open_index(project, SECTIONS, cancelled=_cancelled, cache_dir=work / "index") as index:
        opened = perf_counter()
        indexed = _preview(project, ids, mode, index=index)
        finished = perf_counter()
        stats, digest = dict(index.stats), index.digest()
        before_commit = perf_counter()
    commit_time = perf_counter() - before_commit
    with uncached_reads():
        full_start = perf_counter()
        full = _preview(project, ids, mode)
        full_time = perf_counter() - full_start
    if full != indexed:
        diff = [key for key in full.keys() | indexed.keys() if full.get(key) != indexed.get(key)]
        raise RuntimeError(f"{stage}: full and indexed previews differ in {diff}")
    with tempfile.TemporaryDirectory(dir=work) as fresh:
        with open_index(project, SECTIONS, cancelled=_cancelled, cache_dir=Path(fresh)) as rebuilt:
            if rebuilt.digest() != digest:
                raise RuntimeError(f"{stage}: index differs from an independent rebuild")
    files = stats["files"]
    added, modified, removed = {
        "cold": (files, 0, 0), "repeat": (0, 0, 0), "edit": (0, 1, 0),
        "add": (1, 0, 0), "remove": (0, 0, 1),
    }[stage]
    expected = dict(added=added, modified=modified, removed=removed,
                    parsed=added + modified, reused=files - added - modified)
    if any(stats[key] != value for key, value in expected.items()):
        raise RuntimeError(f"{stage}: expected {expected}, got {stats}")
    report = indexed["event_scope"]
    print(json.dumps({
        "stage": stage, "index_s": round(opened - start, 4), "preview_s": round(finished - opened, 4),
        "commit_s": round(commit_time, 4), "indexed_total_s": round(finished - start + commit_time, 4),
        "uncached_s": round(full_time, 4), **stats,
        **{k: v for k, v in report.items() if k != "references"},
        "unknown": sum(r["status"] == "unknown" for r in report["references"]),
        "dangling": sum(r["status"] == "dangling" for r in report["references"]),
        "changes": len(indexed["changes"]), "matches_full": True, "matches_rebuilt_index": True,
    }), flush=True)
    return indexed


def benchmark(original, ids, mode):
    original = original.resolve(strict=True)
    if original.suffix.lower() != ".wproj" or not original.is_file():
        raise ValueError("Expected a saved .wproj file.")
    temp = Path(tempfile.gettempdir()).resolve()
    if temp.is_relative_to(original.parent):
        raise ValueError("The temporary directory must be outside the original project.")
    with tempfile.TemporaryDirectory(prefix="watt-wwu-", dir=temp) as directory:
        work = Path(directory).resolve()
        clone = work / "project"
        clone.mkdir()
        project, events, actor, ref, sample = _prepare(original, clone, ids, mode)

        def run(stage):
            return _measure(stage, project, ids, mode, work)

        baseline = run("cold")
        if run("repeat") != baseline:
            raise RuntimeError("Repeated preview changed unexpectedly.")
        seed = "watt-benchmark:" + ref["action_id"]
        unit_id = canonical_guid(str(uuid5(NAMESPACE_URL, seed + ":unit")))
        sound_id = canonical_guid(str(uuid5(NAMESPACE_URL, seed + ":sound")))
        path = actor / "WATT_Benchmark.wwu"
        _redirect(events, ref, unit_id, sound_id)
        edited = run("edit")
        if not any(r["target_id"] == sound_id and r["status"] == "unknown"
                   for r in edited["event_scope"]["references"]):
            raise RuntimeError("The redirected Action did not become unresolved.")
        _new_unit(path, unit_id, sound_id, sample)
        added = run("add")
        if not any(r["target_id"] == sound_id and r["status"] == "valid" and r["sound_ids"] == [sound_id]
                   for r in added["event_scope"]["references"]):
            raise RuntimeError("The new Sound did not appear in the preview.")
        path.unlink()
        if run("remove") != edited:
            raise RuntimeError("Removing the temporary WWU did not restore the unresolved reference.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("ids", nargs="+", type=canonical_guid, help="Event, folder or Events Work Unit GUID")
    parser.add_argument("--event-actions", choices=("play", "all"), default="all")
    args = parser.parse_args()
    benchmark(args.project, args.ids, args.event_actions)
