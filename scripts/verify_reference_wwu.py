"""Check smart_reference_copy on disposable ExampleProject projects made by verify_external_tools.

Pass its trusted external-* run directory as --copies. No mutation of input copies.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from watt.scripts.verify_external_tools import dump, m, require, source_identity
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.wwu_references import open_references


def copy_inputs(original, folder):
    require(not folder.resolve().is_relative_to(original.resolve()), "Output inside the source project")
    baseline = {k: h for k, h in m.hashes(original).items() if not k.startswith('.')}
    require(sum(x.endswith(".wproj") for x in baseline) == 1 and
            sum(x.lower().endswith(".wav") for x in baseline) == 1, "Expected reduced external test copy")
    folder.mkdir()
    for relative in baseline:
        path = original / relative
        require(path.resolve() == path and path.is_relative_to(original), str(path))
        dest = folder / relative
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(path, dest)
    project, = folder.glob("*.wproj")
    tree = ET.parse(project)
    for unit in tree.findall(".//PhysicalFolder"):
        path = (folder / unit.get("Path")).resolve()
        require(path.is_relative_to(folder), "External physical folder")
        path.mkdir(parents=True, exist_ok=True)
    require(m.hashes(folder) == baseline, "Reference copy changed")

    # Match the validation name used by the other WWU probes. Never rename the input
    # or relax the production editor guard when another copy is open.
    metadata = tree.find("ProjectInfo/Project")
    require(metadata is not None, "Missing ProjectInfo/Project in reference fixture")
    isolated = folder / m.FIXTURE_PROJECT
    if project != isolated:
        require(not isolated.exists(), "Validation project name already in use")
        project.rename(isolated)
    if metadata.get("Name") != isolated.stem:
        metadata.set("Name", isolated.stem)
        tree.write(isolated, encoding="utf-8", xml_declaration=True)
    return isolated


def ids(project):
    nodes = {}
    actors, _ = m.saved_actor_layout(project)
    for section, kinds in [(actors, ["Sound", "AudioFileSource"]), ("Events", ["Event", "Action"]),
                           ("SoundBanks", ["SoundBank"])]:
        docs = [ET.parse(path) for path in (project.parent / section).rglob("*.wwu")]
        for kind in kinds:
            matches = [n for doc in docs for n in doc.iter(kind)]
            require(len(matches) == 1, f"Expected one {kind} in {section}, found {len(matches)}")
            require(matches[0].get("ID"), f"Missing {kind} ID in {section}")
            nodes[kind] = matches[0].get("ID")
    return nodes


def request(project, guid, mode, **params):
    return {"target": {"mode": "ids", "ids": [guid]}, "behavior": {"backend": "wwu"},
            "tool_params": {"project_file": str(project), "mode": mode, **params}}


def scan(project):
    before = m.hashes(project.parent)
    nodes = ids(project)
    key, _ = source_identity(project.parent)
    with open_references(project) as refs:
        require(key in refs.reserved_ids()[1], "Source media ID not reserved")
    for mode, start in (("scan", "SoundBank"), ("scan", "Sound"), ("analyze", "Sound")):
        result = SmartReferenceCopyTool().run(request(project, nodes[start], mode), None)
        require(result.success and not result.can_fix, result.message)
        plan = result.plan
        require(plan["read_only"] and "plan_id" not in plan and not plan["issues"], result.message)
        require({x["guid"] for x in result.items} == set(nodes.values()), f"{mode} from {start}: scope")
        require(plan["summary"]["references"] == {"shared": 2, "remap": 3}, "Incorrect reference roles")
        if mode == "analyze":
            require(plan["template"]["sample_count"] == 1 and plan["template"]["roles"]
                    and plan["template"]["policy"] == "observations_only", "Missing template roles")
    require(m.hashes(project.parent) == before, "Reference scan changed project")
    return {"scan": ["SoundBank", "Sound"], "analyze": plan["summary"], "reserved_media": key}


def locate(project, section, tag):
    docs = [(p, ET.parse(p)) for p in (project.parent / section).rglob("*.wwu")]
    match, = [(p, doc) for p, doc in docs if doc.find(".//" + tag) is not None]
    return match


def prepare_package(project, mode):
    nodes = ids(project)
    # Legacy one-Bank fixtures sometimes reused the project's physical root
    # GUID for a standalone WWU. Authoring gives such a WWU a new GUID on load.
    # Give the test copy distinct identities before taking any preview.
    roots = {n.get("ID") for n in ET.parse(project).findall(".//PhysicalFolder/WorkUnit")}
    replacements = {"Event": "{FD576328-FFBA-4A9F-804C-749CA4A356E7}",
                    "SoundBank": "{E1DA92C1-C728-4CD2-BFE0-6356852ECF6A}"}
    actors, actor_type = m.saved_actor_layout(project)
    for section, tag, label in ((actors, "Sound", "Probe_Verify"), ("Events", "Event", "Play_Verify"),
                                ("SoundBanks", "SoundBank", "Verify")):
        path, doc = locate(project, section, tag)
        if tag in replacements and doc.getroot().get("ID") in roots:
            doc.getroot().set("ID", replacements[tag])
            doc.find(".//WorkUnit").set("ID", replacements[tag])
        node = doc.find(".//" + tag)
        node.set("Name", label)
        if tag == "Event":
            event_unit = doc.getroot().get("ID")
            node.find(".//Reference[@Name='Target']/ObjectRef").set("Name", "Probe_Verify")
        elif tag == "SoundBank":
            node.find("ObjectInclusionList/ObjectRef").set("WorkUnitID", event_unit)
        if mode == "generate":
            actor = "{149BD8D3-4066-4BF5-A0B3-C78FDBB20F97}"
            events = "{8256E18E-AE80-4621-854F-7418A10B7418}"
            if tag in ("Sound", "Event"):
                group, guid, short = ((actor_type, actor, "7828469") if tag == "Sound"
                                      else ("Folder", events, "7828470"))
                children = doc.find(".//WorkUnit/ChildrenList")
                children.remove(node)
                owner = ET.SubElement(children, group, Name="VoiceTemplate", ID=guid, ShortID=short)
                if tag == "Sound":
                    # A top-level ActorMixer requires an explicitly routed bus.
                    from copy import deepcopy
                    bus = node.find("ReferenceList/Reference[@Name='OutputBus']")
                    ET.SubElement(owner, "ReferenceList").append(deepcopy(bus))
                ET.SubElement(owner, "ChildrenList").append(node)
            else:
                node.find("ObjectInclusionList/ObjectRef").attrib.update(ID=events, Name="VoiceTemplate")
        ET.indent(doc, space="\t")
        doc.write(path, encoding="utf-8", xml_declaration=True)
    if mode == "generate":
        wav, = (project.parent / "Originals").rglob("*.wav")
        recording = {"wav": str(wav), "name": "WATT_Recording"}
        manifest = project.parent.parent / "package.json"
        dump(manifest, {"packages": [{"actor": actor, "template_sound": nodes["Sound"],
             "event_folder": events, "bank": nodes["SoundBank"], "name": "VoiceCopy", "target_dir": "Vo/Copy",
             "actor_unit": "VoiceActor", "event_unit": "VoiceEvents", "bank_unit": "VoiceBank",
             "sounds": [recording]}]})
        return request(project, actor, mode, manifest_file=str(manifest))
    return request(project, nodes["Sound"], mode, search="Verify", replace="Copied",
                   event_scope_ids=[nodes["Event"]], bank_scope_ids=[nodes["SoundBank"]],
                   actor_unit="CloneActor", event_unit="CloneEvents", bank_unit="CloneBank")


def apply_package(project, mode):
    from types import SimpleNamespace
    from watt.agent.permissions import PermissionPolicy

    original_id, original_wav = source_identity(project.parent)
    params = prepare_package(project, mode)
    before = m.hashes(project.parent)
    preview = SmartReferenceCopyTool().run(params, None)
    require(preview.success and preview.can_fix, preview.message)
    require(before == m.hashes(project.parent), "Preview wrote files")
    plan = preview.plan
    require(len(plan["files"]) >= 6 and plan["summary"]["objects"] >= 8, str(plan["summary"]))
    params["behavior"].update(apply_fix=True, plan_id=plan["plan_id"])
    policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    result = SmartReferenceCopyTool().run(params, SimpleNamespace(permission_policy=policy))
    require(result.success and result.plan["changes"] == plan["changes"], result.message)
    after = m.hashes(project.parent)
    changed = {k: v for k, v in after.items() if before.get(k) != v}
    approved = {Path(x["path"]).relative_to(project.parent).as_posix(): x["sha256"] for x in plan["files"]}
    require(changed == approved and before.keys() <= after.keys(), "Package changed unexpected files")
    new_ids = {r["property"].removeprefix("Create "): r["guid"] for r in plan["changes"]}
    schema = ET.parse(project).getroot().get("SchemaVersion")
    for name in changed:
        if name.endswith(".wwu"):
            require(ET.parse(project.parent / name).getroot().get("SchemaVersion") == schema, "WWU schema")
    definitions = {}
    for name in changed:
        if name.endswith(".wwu"):
            doc = ET.parse(project.parent / name)
            for element in doc.iter():
                if element.get("ID") == new_ids.get(element.tag) and "ID" in element.attrib:
                    definitions[element.tag] = element
    source = definitions["AudioFileSource"]
    key, = (source.findall("ConvertedFileIDList/File") + source.findall("MediaIDList/MediaID")
            or [source])
    media_id = int(key.get("ShortID") if key is source else key.get("ID"))
    require(definitions["Sound"].find("ActiveSourceList/ActiveSource").get("ID") == source.get("ID"),
            "New ActiveSource does not belong to the copied Sound")
    if mode == "clone":
        require(set(plan["media_ids"][source.get("ID")].values()) == {str(media_id)}
                and not plan["media"] and len(plan["shared_media"]) == 1, "Clone media differs from preview")
    else:
        audio = project.parent / "Originals" / "SFX"
        require((audio / original_wav).read_bytes() == (audio / "WATT_Recording.wav").read_bytes(),
                "Generated recording differs from input")
        require(media_id != original_id and len(plan["media"]) == 1, "Unexpected generated media ID")
    report = {"mode": mode, "media": media_id, "audio_file": source.findtext("AudioFile"),
              "schema": schema, "ids": new_ids, "plan": plan["plan_id"],
              "changed": changed, "validation": result.plan["verification"]}
    dump(project.parent.parent / "approved.json", report)
    return report


def read_back(project, version, exe, port):
    from watt.scripts.verify_external_tools import pin

    folder = project.parent.parent
    report = json.loads((folder / "approved.json").read_text(encoding="utf-8"))
    current = m.hashes(project.parent)
    require(all(current[k] == v for k, v in report["changed"].items()), "Package drift before opening")
    year = int(version[:4])
    names = report["ids"]
    log = f"server-{len(list(folder.glob('server-*.log')))}.log"
    with m.server(exe, project, year, m.isolated_env(folder), port=port, log_name=log) as owner:
        pin(owner, port, version, project)

        def obj(kind, *fields):
            response = m.read_waapi(owner, port, "object.get", {"from": {"id": [names[kind]]}},
                                    {"return": ["id", "type", "name", *fields]})
            require(len(response.get("return", [])) == 1, f"{kind} readback: {response}")
            row, = response["return"]
            require(row["type"] == kind and row["id"] == names[kind], f"{kind}: {row}")
            return row

        require(obj("Action", "@Target")["@Target"]["id"] == names["Sound"], "Play target")
        target = m.read_waapi(owner, port, "soundbank.getInclusions", {"soundbank": names["SoundBank"]})
        item, = target["inclusions"]
        require(item["object"] == names.get("Folder", names["Event"])
                and sorted(item["filter"]) == ["events", "media", "structures"], str(item))
        key = "originalFilePath" if year >= 2022 else "sound:originalWavFilePath"
        audio = obj("AudioFileSource", key)
        value = audio.get(key) or audio.get(key.replace(":", "_"))
        require(value, f"Missing {key}: {audio}")
        wav = Path(value).resolve()
        expected = project.parent / "Originals" / "SFX" / report["audio_file"]
        require(wav == expected and wav.is_file(), "Unexpected original WAV")
        expected_objects = {}
        for filename in report["changed"]:
            if not filename.endswith(".wwu"):
                continue
            unit = ET.parse(project.parent / filename).find(".//WorkUnit")
            if unit.get("PersistMode") == "Nested":
                for element in unit.iter():
                    if element.tag in names:
                        expected_objects[element.get("ID")] = (element.tag, element.get("Name"))
                    if element.tag in ("ActorMixer", "PropertyContainer"):
                        bus = element.find("ReferenceList/Reference[@Name='OutputBus']/ObjectRef")
                        require(obj(element.tag, "@OutputBus")["@OutputBus"]["id"] == bus.get("ID"),
                                "Generated actor was re-routed")
        require(len(expected_objects) == report["validation"]["changes_verified"], "Missing approved definitions")
        response = m.read_waapi(owner, port, "object.get", {"from": {"id": list(expected_objects)}},
                                {"return": ["id", "type", "name"]})
        live = {x["id"]: (x["type"], x["name"]) for x in response.get("return", [])}
        require(live == expected_objects, f"Live object mismatch: {live} vs {expected_objects}")
    require(current == m.hashes(project.parent), "Reopening changed Project, WWU or WAV")
    return {"mode": report["mode"], "validation": report["validation"], "wav": wav.name,
            "media": report["media"], "links": "verified", "live_objects": len(live)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copies", type=Path, required=True)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--apply", choices=["clone", "generate"])
    options.add_argument("--reopen", action="store_true")
    args = parser.parse_args()
    builds = m.select_builds(args.install_root, versions=args.versions)
    require(builds and all(builds.values()), "Select installed builds")
    runs = ROOT / ".watt-agent"
    base = args.copies.resolve() if args.reopen else Path(tempfile.mkdtemp(dir=runs, prefix="ref-wwu-"))
    require(base.parent == runs and base.name.startswith("ref-wwu-"), "Expected an isolated test run")
    print(base, flush=True)
    results = {}
    for port, (version, exe) in enumerate(builds.items(), 19501):
        original = args.copies.resolve() / version / "project"
        before = m.hashes(original)
        folder = base / version
        try:
            if args.reopen:
                project, = original.glob("*.wproj")
                row = read_back(project, version, exe, port)
            else:
                folder.mkdir()
                project = copy_inputs(original, folder / "project")
                row = apply_package(project, args.apply) if args.apply else scan(project)
        except Exception as exc:
            row = {"failed": str(exc)}
        if args.reopen and before != m.hashes(original):
            row = {"failed": "Reopening changed the saved project", "detail": row}
        elif not args.reopen:
            require(before == m.hashes(original), "Original copy changed")
        results[version] = row
        print(version, row.get("validation", row), flush=True)
        dump(base / ("readback.json" if args.reopen else "results.json"), results)
    return int(any("failed" in row for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
