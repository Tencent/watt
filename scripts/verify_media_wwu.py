"""Check WWU media writes on copies of a prepared 2017 fixture.

Use --original with a prepared fixture workspace, or --replay to validate
the outputs offline.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
from pathlib import Path
import re
import shutil
import tempfile
from xml.etree import ElementTree as ET

import numpy as np
import soundfile as sf

if __package__:
    from . import verify_sound_live as sound
else:
    import verify_sound_live as sound

wm = sound.matrix
require, load, dump = wm.require, sound.load, sound.dump
PROJECT = wm.FIXTURE_PROJECT
UNIT = Path(wm.ACTOR) / "Default Work Unit.wwu"
RANDOM_UNIT = UNIT.with_name("AutoSetupRandomContainer.wwu")
SEED = "{E7C7A654-D9AC-46B0-9204-C3F3B90757FB}"
CONTAINER = "{A02D206C-60A9-4406-97CA-44D419E717BC}"
CHILDREN = ("{39CDD687-0D0A-44BF-B1B9-B0295B42297F}", "{AE3168FB-1332-4E06-9CE7-DA37EBB4010A}",
            "{C69BD460-0A25-4E75-AB9B-3319882F0A54}")
WAV = Path("Originals/SFX/ExampleStereo.wav")
MONO = "{DC028211-4EBE-458B-BE4C-E797CFDAB62A}"
SOURCE = "{6627DA63-D97D-4AF1-8CD0-1332142EC14C}"
PLATFORMS = {"Windows"}
FRAMES = 48000


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def extra_sources(original):
    """Only the selected random container, its three SFX files and one PCM file."""
    path = sound.contained(original, RANDOM_UNIT.as_posix())
    container, = ET.parse(path).findall(f".//RandomSequenceContainer[@ID='{CONTAINER}']")
    children = container.findall("ChildrenList/*")
    require(tuple(c.get("ID") for c in children) == CHILDREN, "Unexpected random container children")
    files = {WAV: sound.contained(original, WAV.as_posix())}
    for child in children:
        source, = child.findall("ChildrenList/AudioFileSource")
        filename = source.findtext("AudioFile")
        require(child.tag == "Sound" and source.findtext("Language") == "SFX"
                and filename == child.get("Name") + ".wav" and "/" not in filename and "\\" not in filename,
                "Expected one project-local SFX file per child")
        rel = WAV.parent / filename
        files[rel] = sound.contained(original, rel.as_posix())
    require(len(files) == 4 and all(f.is_file() for f in files.values()), "Missing or shared source")
    return container, files, {p: digest(p) for p in [path, *files.values()]}


def prepare(run, container, files, hashes):
    """Add actual random Sounds and a separate mono probe to a single-Sound copy."""
    root = run.project.parent
    require(root == run.directory / "project" and run.unit == root / UNIT and run.project == root / PROJECT,
            "Unexpected copy layout")
    require(root.resolve() == root and all(p.resolve() == p and p.stat().st_nlink == 1
                                           for p in (run.project, run.unit)), "Aliased project copy")
    for folder in ET.parse(run.project).findall(".//PhysicalFolder"):
        sound.contained(root, folder.get("Path", "")).mkdir(parents=True, exist_ok=True)
    for rel, src in files.items():
        dest = sound.contained(root, rel.as_posix())
        require(not dest.exists(), f"Refusing to overwrite {dest}")
        shutil.copyfile(src, dest)
        require(digest(dest) == hashes[src] and dest.stat().st_nlink == 1, f"Bad WAV copy: {dest}")
    tree = ET.parse(run.unit)
    parent, = tree.findall(f".//Sound[@ID='{SEED}']/..")
    probe = deepcopy(parent.find(f"Sound[@ID='{SEED}']"))
    probe.attrib.update(Name=WAV.stem, ID=MONO, ShortID="911968414")
    source, = probe.findall("ChildrenList/AudioFileSource")
    source.attrib.update(Name=WAV.stem, ID=SOURCE, ShortID="512345679")
    source.find("AudioFile").text = WAV.name
    source.find("ConvertedFileIDList/File").set("ID", "512345678")
    active, = probe.findall("ActiveSourceList/ActiveSource")
    active.attrib.update(Name=WAV.stem, ID=SOURCE)
    parent.extend([probe, deepcopy(container)])
    tree.write(run.unit, encoding="utf-8", xml_declaration=True)


def check_cells(rows, platform, changed):
    require(len(rows) == len(CHILDREN) and {row["id"] for row in rows} == set(CHILDREN),
            "Missing, duplicate or unexpected Sound")
    for row in rows:
        enabled = not changed or platform != "Windows" or row["id"] == CHILDREN[0]
        require(row["@Inclusion"] is enabled and row["@@Inclusion"] is enabled,
                f"Wrong Inclusion on {platform}: {row}")


def check_handoff(plan, project):
    require(plan["wwu_preview"] == {"target": {"mode": "ids", "ids": [CONTAINER]},
                                    "tool_params": {"project_file": str(project), "platforms": ["Windows"]},
                                    "behavior": {"backend": "wwu", "apply_fix": False}}, "Wrong offline handoff")


def check_platform(plan, *, changed=False):
    expected = [] if changed else [
        dict(guid=key, property="Inclusion", scope="platform", platform="Windows", old_value=True, target_value=False)
        for key in CHILDREN[1:]]
    require(plan["platforms"] == ["Windows"] and plan["changes"] == expected and plan["plan_id"],
            "Unexpected Inclusion change set")
    require(tuple(r["guid"] for r in plan["coverage"]) == CHILDREN, "Unexpected container order")
    for row in plan["coverage"]:
        require(not row["reason"] and not row["skipped_platforms"] and row["container_guid"] == CONTAINER,
                "Skipped or misplaced child")
        values = row["inclusion"]
        require(set(values) == PLATFORMS and all(v is (not changed or p != "Windows" or row["guid"] == CHILDREN[0])
                                                 for p, v in values.items()), "Wrong saved Inclusion")


def check_mono(plan, path, original):
    entry, = plan["files"]
    source, = entry["sources"]
    require(entry["status"] == "planned" and entry["channels"] == 2 and entry["subtype"] == "PCM_16"
            and entry["frames"] == FRAMES and entry["samplerate"] == 48000 and entry["sha256"] == original
            and entry["filepath"] == str(path) and source["sound_guid"] == MONO and source["source_guid"] == SOURCE
            and plan["convert_mode"] == "downmix" and plan["plan_id"], "Unexpected mono conversion plan")


def check_samples(wav, backup):
    require(backup.parent == wav.parent and backup.name.startswith(wav.name + ".watt-mono-")
            and backup.suffix == ".bak" and backup.resolve() == backup, "Backup outside isolated Originals")
    require(sf.info(backup).subtype == sf.info(wav).subtype == "PCM_16", "Changed PCM format")
    before, rate = sf.read(backup, dtype="int16")
    after, new_rate = sf.read(wav, dtype="int16")
    require(rate == new_rate == 48000 and before.ndim == 2 and before.shape[1] == 2
            and np.array_equal(after, np.rint(before.mean(axis=1)).astype("int16")), "Wrong downmix samples")
    return len(after)


def verify_files(directory):
    """The saved project may differ only in the selected WWU and WAV."""
    root = directory / "project"
    original, applied = load(directory / "original.json"), load(directory / "applied.json")
    unit = wm.migrated_unit(UNIT, int(directory.name[:4]))
    require(applied == wm.hashes(root) and original.keys() == applied.keys()
            and {k for k, v in original.items() if applied[k] != v} == {unit.as_posix(), WAV.as_posix()},
            "Unexpected project changes")
    return original[WAV.as_posix()]


def observe(run, label):
    version = run.call("getInfo")["version"]
    project, = run.call("object.get", {"from": {"ofType": ["Project"]}}, {"return": ["id", "filePath"]})["return"]
    dump(run.directory / f"pin-{label}.json", dict(version=version, project=project, pid=run.owner.pid))
    key = "originalFilePath" if run.year >= 2022 else "sound:originalWavFilePath"
    data = run.call("object.get", {"from": {"id": [MONO]}}, {"return": ["id", "type", "name", key]})
    dump(run.directory / f"{label}-get.json", data)
    platforms = {p.get("Name"): p.get("ID") for p in ET.parse(run.project).findall(".//Platforms/Platform")}
    require(set(platforms) == PLATFORMS, "Unexpected platform set")
    for name, guid in platforms.items():
        data = run.call("object.get", {"from": {"id": list(CHILDREN)}},
                        {"platform": guid, "return": ["id", "@Inclusion", "@@Inclusion"]})
        check_cells(data["return"], name, label == "after")
        dump(run.directory / f"{label}-{name}.json", data)


def replay(directory):
    project, = (directory / "project").glob("*.wproj")
    wav = project.parent / WAV
    original = verify_files(directory)
    doc = ET.parse(project)
    pins = [load(p) for p in directory.glob("pin-*.json")]
    require(len(pins) == 2, "Missing migration or reopen evidence")
    for pin in pins:
        v = pin["version"]
        require(".".join(str(v[k]) for k in ("year", "major", "minor", "build")) == directory.name
                and str(v["schema"]) == doc.getroot().get("SchemaVersion")
                and Path(pin["project"]["filePath"]).resolve() == project
                and pin["project"]["id"] == doc.find(".//Project").get("ID"), "Wrong Authoring project or build")
    key = "originalFilePath" if int(directory.name[:4]) >= 2022 else "sound:originalWavFilePath"
    for label in ("before", "after"):
        row, = load(directory / f"{label}-get.json")["return"]
        require(row["id"] == MONO and row["name"] == WAV.stem and row["type"] == "Sound"
                and Path(row[key]).resolve() == wav, "Unexpected WAAPI Sound or WAV")
        for platform in PLATFORMS:
            check_cells(load(directory / f"{label}-{platform}.json")["return"], platform, label == "after")

    def result(label):
        data = load(directory / f"{label}.json")
        plan = data["plan"]
        live = "-live" in label
        tool = "check_mono" if label.startswith("mono") else "platform_unrandomize"
        require(data["ok"] and data["exit_code"] == 0 and data["tool_id"] == tool
                and data["dry_run"] is (not label.endswith("-apply"))
                and plan["backend"] == ("waapi" if live else "wwu")
                and (live or Path(plan["project_file"]).resolve() == project), f"Wrong {label} evidence")
        return plan

    check_handoff(result("platform-live"), project)
    initial, applied = result("platform-dry"), result("platform-apply")
    check_platform(initial)
    require(initial["plan_id"] == applied["plan_id"] and initial["changes"] == applied["changes"]
            and applied["transaction"]["status"] == "committed" and applied["verification"]["changes_verified"] == 2,
            "Wrong platform transaction")
    check_platform(result("platform-post"), changed=True)
    first, fresh, converted = result("mono-dry"), result("mono-repreview"), result("mono-apply")
    for plan in (first, fresh):
        check_mono(plan, wav, original)
    entry, = converted["files"]
    backup = Path(entry["backup"])
    require(converted["plan_id"] == fresh["plan_id"] and entry["status"] == "converted"
            and Path(entry["filepath"]) == wav and entry["mono_sha256"] == digest(wav), "Wrong mono transaction")
    frames = check_samples(wav, backup)
    require(digest(backup) == original and frames == first["files"][0]["frames"], "Wrong mono backup")
    for label in ("mono-post", "mono-live-post"):
        row, = result(label)["coverage"]
        require(row["guid"] == MONO and row["channels"] == 1 and row["status"] == "matched"
                and Path(row["filepath"]) == wav, f"Wrong {label} readback")
    return {"frames": frames, "changes": 2, "inclusion_cells": len(CHILDREN) * len(PLATFORMS)}


def execute(run):
    def cli(label, approve=None):
        platform = label.startswith("platform")
        offline = "-live" not in label
        require(not approve or offline, "Only offline edits may be approved")
        run.guid = CONTAINER if platform else MONO
        opts = {"platforms": ["Windows"], "project_file": str(run.project)} if platform else {}
        data = run.cli("platform_unrandomize" if platform else "check_mono", opts, label,
                       offline=offline, approve=approve)
        dump(run.directory / f"{label}.json", data)
        return data["plan"]

    with run.server("migrate"):
        observe(run, "before")
        check_handoff(cli("platform-live"), run.project)
    root = run.project.parent
    before = wm.hashes(root)
    dump(run.directory / "original.json", before)
    platform, mono = cli("platform-dry"), cli("mono-dry")
    check_platform(platform)
    check_mono(mono, root / WAV, before[WAV.as_posix()])
    require(wm.hashes(root) == before, "Previews changed the project")
    cli("platform-apply", platform["plan_id"])
    check_platform(cli("platform-post"), changed=True)
    fresh = cli("mono-repreview")
    check_mono(fresh, root / WAV, before[WAV.as_posix()])
    cli("mono-apply", fresh["plan_id"])
    cli("mono-post")
    dump(run.directory / "applied.json", wm.hashes(root))
    verify_files(run.directory)
    with run.server("reopen"):
        observe(run, "after")
        cli("mono-live-post")
    return replay(run.directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--original", type=Path)
    mode.add_argument("--replay", type=Path)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    args = parser.parse_args()
    if args.replay:
        paths = sorted(p for p in args.replay.resolve().iterdir() if re.fullmatch(r"\d{4}(?:\.\d+){3}", p.name))
        require(paths and not args.versions, "Replay requires a complete run directory and no version filters")
        print({p.name: replay(p) for p in paths})
        return
    original = args.original.resolve(strict=True)
    parent = wm.ROOT / ".watt-agent"
    require(not parent.resolve().is_relative_to(original) and parent.resolve() == parent,
            "Refusing output inside the source")
    parent.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="media-wwu-writes-", dir=parent))
    print(base, flush=True)
    builds = wm.select_builds(args.install_root, versions=args.versions)
    require(builds and all(builds.values()), "Select installed builds")
    fixture = sound.prepare_fixture(base, original, UNIT, SEED)
    container, files, hashes = extra_sources(original)
    results = {}
    for port, (build, exe) in enumerate(builds.items(), 19401):
        try:
            run = sound.SoundRun(base / build, fixture, build, exe, wm.cli_prefix(base, False, None), port)
            prepare(run, container, files, hashes)
            results[build] = execute(run)
            dump(base / "results.json", results)
        finally:
            sound.check_sources(fixture, original)
            require(all(digest(file) == h for file, h in hashes.items()), "Original sources changed")


if __name__ == "__main__":
    main()
