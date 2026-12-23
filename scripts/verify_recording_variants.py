"""Exercise random recording wizard packages on trusted, migrated ExampleProject test copies.

Use verify_external_tools' one-Sound, one-Bank project copies as --copies and
three real SFX WAVs as --takes. Only fresh project copies are ever modified.
Example: python scripts/verify_recording_variants.py --copies ... --takes a.wav b.wav c.wav --apply
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from watt.scripts.verify_external_tools import dump, m, pin, require
from watt.scripts.verify_wwise_matrix import environment
from watt.scripts.verify_reference_wwu import copy_inputs, ids, locate, prepare_package, request

CONTAINER = "{2FCB2511-8931-43EB-BDCB-38077F68B9BC}"


def fixture(project, second_wav):
    """Add two comparable children and Play evidence for both supported Event policies."""
    root = project.parent
    doc = ET.parse(project)
    settings = {x.get("Name"): x.text for x in doc.iter("MiscSettingEntry")}
    require(settings == {"Cache": ".cache", "Originals": "Originals"}, "Unexpected project paths")
    # 2018–2021 restore the stock CopyStreamedFiles post-command on open
    # if the node is removed. Permit only that exact default. No bank build runs.
    options = (' -info "$(InfoFilePath)" -outputpath "$(SoundBankPath)"'
               ' -banks "$(SoundBankListAsTextFile)" -languages "$(LanguageList)"')
    defaults = {r'"$(WwiseExePath)\CopyStreamedFiles.exe"' + options, '"$(CopyStreamedFilesExePath)"' + options}
    require(doc.find(".//SoundBankSettings") is None, "Unexpected SoundBank settings")
    for node in doc.iter():
        key = node.get("Name", "")
        if "CustomCmd" in key:
            for text in node.itertext():
                if text.strip():
                    require((key == "SoundBankPostGenerateCustomCmdDescription" and text == "Copy Streamed Files")
                            or (key == "SoundBankPostGenerateCustomCmdLines" and text in defaults),
                            "Unexpected custom command")

    nodes = ids(project)
    prepare_package(project, "generate")
    actors, actor_type = m.saved_actor_layout(project)
    path, tree = locate(project, actors, actor_type)
    children = tree.find(f".//{actor_type}/ChildrenList")
    first, = children
    children.remove(first)
    random = ET.SubElement(children, "RandomSequenceContainer", Name="Example", ID=CONTAINER, ShortID="7828471")
    props = ET.SubElement(random, "PropertyList")
    ET.SubElement(props, "Property", Name="RandomOrSequence", Type="int16", Value="1")
    ET.SubElement(props, "Property", Name="Volume", Type="Real64", Value="-3")
    bus = first.find("ReferenceList/Reference[@Name='OutputBus']")
    ET.SubElement(random, "ReferenceList").append(deepcopy(bus))
    sounds = ET.SubElement(random, "ChildrenList")
    sounds.append(first)
    second = deepcopy(first)
    second.attrib.update(Name="Example_02", ID="{ACB2D796-65F1-446E-80FB-3533427C4B76}", ShortID="7828472")
    source = second.find("ChildrenList/AudioFileSource")
    source.attrib.update(Name="Example_02", ID="{D41852FB-B091-48AB-8FD0-DCB9E2152798}")
    source.find("AudioFile").text = "Example_02.wav"
    if "ShortID" in source.attrib:
        source.set("ShortID", "7828473")
    media, = source.findall("ConvertedFileIDList/File") + source.findall("MediaIDList/MediaID")
    media.set("ID", "7828474")
    second.find("ActiveSourceList/ActiveSource").attrib.update(Name="Example_02", ID=source.get("ID"))
    sounds.append(second)
    shutil.copyfile(second_wav, root / "Originals" / "SFX" / "Example_02.wav")
    tree.write(path, encoding="utf-8", xml_declaration=True)
    path, tree = locate(project, "Events", "Event")
    events = tree.find(".//Folder/ChildrenList")
    for index, target in enumerate((second, random), 2):
        event = deepcopy(events[0])
        event.attrib.update(Name="Play_" + target.get("Name"), ID="{6634312B-B597-412F-91E6-04E8A2BC734%d}" % index)
        action = event.find("ChildrenList/Action")
        action.attrib.update(ID="{85A84132-F8C0-4978-8D81-C49AFEFF9F6%d}" % index, ShortID=str(7828474 + index))
        action.find(".//ObjectRef").attrib.update(ID=target.get("ID"), Name=target.get("Name"))
        events.append(event)
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return nodes


def invoke(folder, env, label, params, apply=False):
    command = m.cli_prefix(folder, False, None) + ["tools", "run", "smart_reference_copy",
                                                "--params-json", json.dumps(params)]
    if apply:
        command.append("--apply")
    output = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=160,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    (folder / (label + ".json")).write_bytes(output.stdout)
    require(output.stdout, output.stderr[-600:].decode(errors="replace"))
    data = json.loads(output.stdout)
    require(output.returncode == 0 and data.get("success"), f"{label}: {data.get('message')}")
    return data["plan"]


def run_packages(project, nodes, inputs, env, apply):
    folder = project.parent.parent
    plans = []
    for label, count in (("Individual", 2), ("Grouped", 3), ("Repeated", 2)):
        separate = label == "Individual"
        target = (dict(target_dir="Voice/Test", actor_unit="TestActors", event_unit="TestEvents", bank_unit="TestBanks")
                  if separate else dict(reuse_bank=nodes["SoundBank"]))
        params = request(project, CONTAINER, "wizard", name="WATT_" + label, template_sound=nodes["Sound"],
                         event_policy="per_sound" if separate else "per_group",
                         inputs=inputs[:count], search="Recording", replace=label, **target)
        before = m.hashes(project.parent)
        wizard = invoke(folder, env, label + "-wizard", params)
        if label == "Repeated":
            manifest = folder / "repeat.json"
            dump(manifest, wizard["manifest"])
            actor = wizard["manifest"]["packages"][0]["actor"]
            params = request(project, actor, "generate", manifest_file=str(manifest))
            preview = invoke(folder, env, label + "-generate", params)
        else:
            preview = wizard
        require(m.hashes(project.parent) == before, "Preview changed project")
        require(len(preview["media"]) == count and len(preview.get("reused_banks", {})) == int(not separate),
                "Wrong recording count or Bank operation")
        require(len({o["id"] for o in wizard["generated_objects"]}) == preview["summary"]["objects"],
                "Unexpected object count")
        if apply:
            params["behavior"]["plan_id"] = preview["plan_id"]
            final = invoke(folder, env, label + "-applied", params, apply=True)
            require(final["plan_id"] == preview["plan_id"] and final["changes"] == preview["changes"]
                    and not final["verification"]["remaining_changes"], "Applied package differs from preview")
            after = m.hashes(project.parent)
            changed = {k: h for k, h in after.items() if h != before.get(k)}
            approved = {Path(x["path"]).relative_to(project.parent).as_posix(): x["sha256"] for x in preview["files"]}
            require(changed == approved and before.keys() <= after.keys(), "Unexpected changes")
        plans.append(preview)
    return plans


def readback(project, nodes, plans, version, exe, port, env):
    root = project.parent
    before = m.hashes(root)
    changes = {item["guid"]: item for plan in plans for item in plan["changes"]
               if item["property"].startswith("Create ")}
    bank = nodes["SoundBank"]
    expected = set(changes) | {bank}
    saved, parents = {}, {}
    schema = ET.parse(project).getroot().get("SchemaVersion")
    for path in {Path(f["path"]) for plan in plans for f in plan["files"] if f["path"].endswith(".wwu")}:
        tree = ET.parse(path)
        require(tree.getroot().get("SchemaVersion") == schema, "Unexpected schema")
        for node in tree.iter():
            if node.tag == "WorkUnit" and node.get("PersistMode") == "Nested" and node.get("ID") in expected:
                saved[node.get("ID")] = node
                parents[node.get("ID")] = node.get("OwnerID")
            for child in node.findall("ChildrenList/*"):
                key = child.get("ID")
                if key in expected and child.tag != "WorkUnit":
                    saved[key] = child
                    parents[key] = node.get("ID")
    require(set(saved) == expected, "Missing approved objects")
    for key, change in changes.items():
        require(change["property"] == "Create " + saved[key].tag
                and change["target_value"] == (saved[key].get("Name") or saved[key].tag), "Wrong definition")
    for plan in plans:
        for obj in plan.get("generated_objects", []):
            require(obj["parent"] == parents[obj["id"]], "Unexpected parent")

    def kind(tag):
        return [k for k, node in saved.items() if node.tag == tag]

    counts = Counter(n.tag for n in saved.values())
    _, actor_type = m.saved_actor_layout(project)
    expected_counts = dict(RandomSequenceContainer=3, Sound=7, AudioFileSource=7, WorkUnit=3,
                           Folder=3, Event=4, Action=4, SoundBank=2)
    expected_counts[actor_type] = 3
    require(counts == expected_counts, f"Unexpected objects: {counts}")
    year = int(version[:4])
    with m.server(exe, project, year, env, port=port, log_name="readback.log") as owner:
        pin(owner, port, version, project)

        def fetch(keys, *fields):
            query = m.read_waapi(owner, port, "object.get", {"from": {"id": list(keys)}},
                                 {"return": ["id", "name", "type", "parent", *fields]})
            values = {row["id"]: row for row in query.get("return", [])}
            require(set(values) == set(keys) and len(query["return"]) == len(keys), str(query)[:220])
            return values

        live = fetch(expected)
        report = {"objects": live, "banks": {}}
        for key, row in live.items():
            require(row["type"] == saved[key].tag and row["name"] == saved[key].get("Name", "")
                    and row["parent"]["id"] == parents[key], f"Wrong live object: {row}")
        report["actors"] = fetch(kind(actor_type), "@OutputBus")
        for key, row in report["actors"].items():
            bus = saved[key].find("ReferenceList/Reference[@Name='OutputBus']/ObjectRef")
            require(row["@OutputBus"]["id"] == bus.get("ID"), "Actor routing changed")
        report["groups"] = fetch(kind("RandomSequenceContainer"), "@RandomOrSequence", "@Volume", "@OutputBus")
        for key, row in report["groups"].items():
            bus = saved[key].find("ReferenceList/Reference[@Name='OutputBus']/ObjectRef")
            require(row["@OutputBus"]["id"] == bus.get("ID"), "Random container routing changed")
            require(row["@RandomOrSequence"] == 1 and row["@Volume"] == -3, "Wrong random settings")
        report["sounds"] = fetch(kind("Sound"), "@Volume", "@IsStreamingEnabled")
        for row in report["sounds"].values():
            require(row["@Volume"] == -6 and row["@IsStreamingEnabled"], "Wrong Sound settings")
        report["plays"] = fetch(kind("Action"), "@Target", "@ActionType")
        for key, row in report["plays"].items():
            ref = saved[key].find("ReferenceList/Reference[@Name='Target']/ObjectRef")
            tag = "Sound" if live[parents[key]]["name"].startswith("Play_Individual") else "RandomSequenceContainer"
            require(row["@ActionType"] == 1 and row["@Target"]["id"] == ref.get("ID")
                    and live[ref.get("ID")]["type"] == tag, f"Wrong Play target: {row}")
        for key in kind("SoundBank"):
            result = m.read_waapi(owner, port, "soundbank.getInclusions", {"soundbank": key})["inclusions"]
            report["banks"][key] = result
            require(len(result) == (3 if key == bank else 1)
                    and all(sorted(item["filter"]) == ["events", "media", "structures"] for item in result)
                    and {i["object"] for i in result} ==
                    {n.get("ID") for n in saved[key].findall("ObjectInclusionList/ObjectRef")}, "Wrong inclusions")
        field = "originalFilePath" if year >= 2022 else "sound:originalWavFilePath"
        report["audio"] = fetch(kind("AudioFileSource"), field)
        media = {Path(item["path"]): item for plan in plans for item in plan["media"]}
        for key, row in report["audio"].items():
            wav = Path(row.get(field) or row[field.replace(":", "_")]).resolve()
            require(wav == root / "Originals" / "SFX" / saved[key].findtext("AudioFile") and wav in media,
                    "Wrong source path")
            digest = sha256(wav.read_bytes()).hexdigest()
            require(digest == media[wav]["sha256"] == sha256(Path(media[wav]["input"]).read_bytes()).hexdigest(),
                    "Originals differ from input")
        dump(root.parent / "waapi.json", report)
    require(before == m.hashes(root), "Reopening changed project, WWU or audio")
    return {"schema": schema, "created": len(changes), "live": len(live), "types": dict(counts),
            "reopen_changed_files": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copies", type=Path, required=True)
    parser.add_argument("--takes", type=Path, nargs=3, required=True)
    parser.add_argument("--output-dir", type=Path, default=ROOT / ".watt-agent")
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    builds = m.select_builds(args.install_root, versions=args.versions)
    require(builds and all(builds.values()), "Select installed builds")
    runs = Path(tempfile.mkdtemp(dir=args.output_dir.resolve(), prefix="recordings-"))
    print(runs, flush=True)
    inputs = []
    for i, path in enumerate(args.takes, 1):
        require(path.suffix.lower() == ".wav" and path.is_file(), f"Expected WAV: {path}")
        destination = runs / f"Recording_{i:02d}.wav"
        shutil.copyfile(path, destination)
        inputs.append(str(destination))
    results = {}
    for port, (version, exe) in enumerate(builds.items(), 19641):
        original = args.copies.resolve() / version / "project"
        before = m.hashes(original)
        folder = runs / version
        folder.mkdir()
        try:
            project = copy_inputs(original, folder / "project")
            nodes = fixture(project, inputs[-1])
            env = environment(folder, exe, port)
            plans = run_packages(project, nodes, inputs, env, args.apply)
            row = {"mode": "apply" if args.apply else "preview", "packages": [p["summary"] for p in plans]}
            if args.apply:
                row.update(readback(project, nodes, plans, version, exe, port, env))
        except Exception as exc:
            row = {"failed": repr(exc)}
        require(m.hashes(original) == before, "Input copy changed")
        results[version] = row
        dump(runs / "results.json", results)
        print(version, row, flush=True)
    return int(any("failed" in row for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
