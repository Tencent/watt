"""Exercise online hierarchy mutations only on newly created, reduced ExampleProject copies.

Example from the repository root (substitute the source unit and Sound GUID):
  python -B -X utf8 scripts/verify_structure_live.py --source E:/ExampleProject/project.wproj \
      --unit 'Actor-Mixer Hierarchy/folder/unit.wwu' --sound '{...}' --apply-copies

Only reads the named source project. Each run creates a fresh ignored directory.
Derived test objects live in a copy of the selected unit alongside the real Sound.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import traceback
import uuid
from xml.etree import ElementTree as ET

if __package__:
    from . import verify_wwise_matrix as wm
else:
    import verify_wwise_matrix as wm

require = wm.require
DEPS = ("Audio Devices", "Conversion Settings", "Effects", "Game Parameters", "Master-Mixer Hierarchy",
        "Modulators", "States", "Switches", "Triggers", "Virtual Acoustics")
DEFAULT = Path("Default Work Unit.wwu")
EVENTS = "Events" / DEFAULT
BANKS = "SoundBanks" / DEFAULT
FIELDS = ["id", "name", "type", "path"]


def gid(label):
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "watt:structure-test:" + label)).upper() + "}"


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clean_project(doc, unit):
    project = doc.find(".//Project")
    props = project.find("PropertyList")
    if props is not None:
        for prop in list(props):
            if prop.get("Name", "").startswith(("ExternalSource", "LicenseKey", "SoundBank")):
                props.remove(prop)
    folders = project.find("PhysicalFolderList")
    for folder in list(folders):
        path = Path(folder.get("Path"))
        if len(path.parts) > 1 and path not in unit.parents:
            folders.remove(folder)


def reduced_copy(args, target, *, fixture_name=None):
    """Read only direct project files. Never copy a working copy or a whole Originals tree."""
    project, unit = args.source.resolve(), args.unit
    source = project.parent
    require(project.suffix.lower() == ".wproj" and unit.suffix.lower() == ".wwu"
            and unit.parts[0] == wm.ACTOR and ".." not in unit.parts, "Expected a relative Actor-Mixer WWU")
    require(not target.resolve().is_relative_to(source), "Output inside the source project")
    target.mkdir()
    manifest = {}

    def capture(rel):
        path = source / rel
        require(path.is_file() and path.resolve() == path and path.is_relative_to(source)
                and ".." not in Path(rel).parts, f"Unexpected source: {rel}")
        manifest[path] = digest(path)
        return path

    def save(rel, doc):
        dest = target / rel
        dest.parent.mkdir(exist_ok=True, parents=True)
        doc.write(dest, encoding="utf-8", xml_declaration=True)

    doc = ET.parse(capture(project.name))
    require(doc.getroot().get("SchemaVersion") == "80", "Use an ExampleProject 2017.1 source")
    clean_project(doc, unit)
    # A running production editor must not be confused with our closed work copy.
    if fixture_name:
        require(fixture_name == wm.FIXTURE_PROJECT, "Unexpected fixture name")
        doc.find(".//Project").set("Name", Path(fixture_name).stem)
    save(fixture_name or project.name, doc)
    tree = ET.parse(capture(unit))
    owner = tree.find(".//WorkUnit")
    require(owner.get("PersistMode") == "Standalone", "Choose a standalone WWU")
    sound, = [n for n in tree.iter("Sound") if n.get("ID", "").upper() == args.sound]
    audio, = sound.findall("ChildrenList/AudioFileSource")
    require(audio.findtext("Language") == "SFX", "Select a single-source SFX")
    filename = audio.findtext("AudioFile")
    require(filename and Path(filename).name == filename and filename.lower().endswith(".wav"), "Expected SFX WAV")
    wav = Path("Originals/SFX") / filename
    (target / wav).parent.mkdir(parents=True)
    shutil.copyfile(capture(wav), target / wav)
    children = owner.find("ChildrenList")
    children.clear()
    children.append(sound)
    save(unit, tree)
    for hierarchy in DEPS:
        for file in (source / hierarchy).rglob("*.wwu"):
            rel = file.relative_to(source)
            dependency = ET.parse(capture(rel))
            for props in dependency.iter("PropertyList"):
                for child in list(props):
                    if child.get("Name") == "AuthoringFilename":
                        props.remove(child)
            save(rel, dependency)
    for rel in (EVENTS, BANKS):
        doc = ET.parse(capture(rel))
        root = doc.find(".//WorkUnit")
        for child in list(root):
            root.remove(child)
        save(rel, doc)
    return manifest


def append_object(parent, kind, label, name=None):
    children = parent.find("ChildrenList")
    if children is None:
        children = ET.SubElement(parent, "ChildrenList")
    return ET.SubElement(children, kind, Name=name or label, ID=gid(label))


class Session:
    def __init__(self, args, folder, project, exe, build, *, port=None):
        self.folder, self.project, self.exe, self.build = folder, project, exe, build
        self.year = int(build[:4])
        self.saved_unit = project.parent / wm.migrated_unit(args.unit, self.year)
        self.unit = self.saved_unit if getattr(args, "prepared", None) else project.parent / args.unit
        self.port = wm.PORTS[self.year] if port is None else port
        self.source_id = args.sound
        self.project_id = ET.parse(project).find(".//Project").get("ID")
        self.unit_id = ET.parse(self.unit).find(".//WorkUnit").get("ID")
        self.env = wm.isolated_env(folder)
        for key, name in (("TEMP", "t"), ("TMP", "t"), ("USERPROFILE", "user"), ("APPDATA", "roaming"),
                          ("LOCALAPPDATA", "local")):
            (folder / name).mkdir(exist_ok=True)
            self.env[key] = str(folder / name)
        self.env.update(WATT_WAAPI_PORT=str(self.port), PYTHONDONTWRITEBYTECODE="1",
                        WWISEROOT=str(exe.parents[4]), WWISESDK=str(exe.parents[4] / "SDK"))
        for key in ("PYTHONPATH", "PYTHONHOME"):
            self.env.pop(key, None)
        self.prefix = wm.cli_prefix(folder, False, args.exe)

    def call(self, method, args=None, options=None):
        result = wm.read_waapi(self.owner, self.port, method, args, options)
        require(not result.get("uri") and not result.get("error"), f"{method}: {str(result)[:400]}")
        return result

    def rows(self, source, fields=None, select=None):
        args = {"from": source}
        if select:
            args["transform"] = [{"select": [select]}]
        return self.call("object.get", args, {"return": list(FIELDS if fields is None else fields)})["return"]

    def get(self, guid, *fields):
        obj, = self.rows({"id": [guid]}, FIELDS + list(fields))
        require(obj["id"].upper() == guid.upper(), f"Wrong object: {obj}")
        return obj

    def children(self, guid):
        return self.rows({"id": [guid]}, select="children")

    def pin(self):
        info = self.call("getInfo")
        version = info["version"]
        require(".".join(str(version[n]) for n in ("year", "major", "minor", "build")) == self.build
                and info.get("processId", self.owner.pid) == self.owner.pid, "Wrong Authoring build or PID")
        project, = self.rows({"ofType": ["Project"]}, ["id", "filePath"])
        require(Path(project["filePath"]).resolve() == self.project and project["id"] == self.project_id,
                "Unexpected project")
        self.unit = self.saved_unit
        require(ET.parse(self.unit).getroot().get("SchemaVersion") == str(version["schema"]), "Wrong schema")
        require(self.project.resolve() == self.project and self.project.parent.parent == self.folder
                and self.unit.resolve() == self.unit, "Unexpected project path")
        return version["schema"]

    def cli(self, tool, ids, params, *, label="preview", plan=None, expect_stale_snapshot=False):
        self.pin()
        behavior = {"auto_export": False}
        if tool != "auto_group_sfx":
            behavior["backend"] = "waapi"
        if plan is not None:
            require(plan.get("live_plan_id"), "No bound preview")
            behavior["live_plan_id"] = plan["live_plan_id"]
            if tool == "auto_group_sfx":
                behavior["plan_id"] = plan["plan_id"]
        request = {"target": {"mode": "ids", "ids": ids}, "behavior": behavior, "tool_params": params}
        if tool == "property_copy" and params.get("mode") == "snapshot_info":
            del request["target"]
        cmd = [*self.prefix, "tools", "run", tool, "--params-json", json.dumps(request)]
        save_snapshot = (tool == "property_copy" and params.get("mode") == "absorb"
                         and params.get("snapshot_action") in ("create", "overwrite"))
        apply = plan is not None or save_snapshot
        if apply:
            cmd.append("--apply")
        result = subprocess.run(cmd, env=self.env, cwd=wm.ROOT, capture_output=True,
                                timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
        (self.folder / f"{label}.json").write_bytes(result.stdout)
        (self.folder / f"{label}.err.log").write_bytes(result.stderr)
        data = json.loads(result.stdout)
        if expect_stale_snapshot:
            require(save_snapshot and result.returncode == 1 and not data.get("ok")
                    and "stale" in data.get("message", "").lower(), f"Unexpected replay result: {data.get('message')}")
            return data
        require(result.returncode == 0 and data.get("ok") and data.get("dry_run", False) is (not apply),
                f"{tool} {label}: {data.get('message') or data.get('error')}")
        return data

    def save(self):
        self.pin()
        self.call("project.save")
        self.pin()


def empty_case(s):
    tree = ET.parse(s.unit)
    owner = tree.find(".//WorkUnit")
    candidate = append_object(owner, "ActorMixer", "WATT_Empty")
    control = append_object(owner, "ActorMixer", "WATT_Control")
    tree.write(s.unit, encoding="utf-8", xml_declaration=True)

    def check():
        guid = candidate.get("ID")
        args = ("check_empty_structures", [guid], {"check_empty_structures": True, "check_empty_events": False})
        dry = s.cli(*args)
        plan = dry["plan"]
        row, = plan["deletions"]
        require(row["guid"] == guid and row["status"] == "planned" and plan["eligible_count"] == 1,
                f"Unexpected deletion candidate: {row}")
        before = {n["id"] for n in s.children(s.unit_id)}
        require(before == {guid, control.get("ID"), s.source_id}, "Unexpected initial siblings")
        result = s.cli(*args, label="apply", plan=plan)
        require(result["plan"]["deletions"][0]["status"] == "verified", "Unverified deletion")
        s.save()
        after = {n["id"] for n in s.children(s.unit_id)}
        disk = {n.get("ID") for n in ET.parse(s.unit).find(".//WorkUnit/ChildrenList")}
        require(disk == after == before - {guid}, "Unexpected deletion result or lost control")
        return {"deleted": guid, "survivors": len(after), "outcomes": result["plan"]["deletions"]}

    return check


def attach_event(project, target, unit_id, name="Play_WATT_Fixture"):
    path = project.parent / EVENTS
    events = ET.parse(path)
    root = events.find(".//WorkUnit")
    event = append_object(root, "Event", name)
    action = append_object(event, "Action", "WATT_Action")
    action.set("Name", "")
    ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Type="int16", Value="1")
    ref = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
    ET.SubElement(ref, "ObjectRef", Name=target.get("Name"), ID=target.get("ID"), WorkUnitID=unit_id)
    ET.indent(events, space="\t")
    events.write(path, encoding="utf-8", xml_declaration=True)
    return event, action


def saved_volume(sound):
    prop, = sound.findall("PropertyList/Property[@Name='Volume']")
    if prop.get("Value") is not None:
        return float(prop.get("Value"))
    value, = prop.findall("ValueList/Value")
    require(not value.attrib, "Ambiguous platform volume")
    return float(value.text)


def clean_case(s):
    tree = ET.parse(s.unit)
    owner = tree.find(".//WorkUnit")
    source = owner.find("ChildrenList/Sound")
    # The saved 2017 dependency guard requires a child with no local overrides.
    if source.find("PropertyList") is not None:
        source.remove(source.find("PropertyList"))
    owner.find("ChildrenList").remove(source)
    wrapper = append_object(owner, "RandomSequenceContainer", "WATT_Wrapper")
    ET.SubElement(ET.SubElement(wrapper, "PropertyList"), "Property", Name="Volume", Type="Real64", Value="-6")
    ET.SubElement(wrapper, "ChildrenList").append(source)
    ET.indent(tree, space="\t")
    tree.write(s.unit, encoding="utf-8", xml_declaration=True)
    _, action = attach_event(s.project, wrapper, s.unit_id)

    def check():
        guid = wrapper.get("ID")
        args = ("clean_redundant", [guid], {"rename_audio": False, "apply_properties": True})
        before = s.get(s.source_id, "parent", "@Volume")
        require(before["parent"]["id"] == guid and s.get(action.get("ID"), "@Target")["@Target"]["id"] == guid,
                "Fixture references point to wrong wrapper")
        plan = s.cli(*args)["plan"]
        row, = plan["coverage"]
        require(row["guid"] == guid and row["sound_id"] == s.source_id and row["status"] == "planned"
                and len(row["actions"]) == 1, f"Unexpected promotion plan: {row}")
        result = s.cli(*args, label="apply", plan=plan)
        s.save()
        moved = s.get(s.source_id, "parent", "@Volume")
        require(moved["parent"]["id"] == s.unit_id and moved["@Volume"] == -6 and before["@Volume"] == 0
                and moved["name"] == before["name"], "Unexpected promotion or volume change")
        require(s.get(action.get("ID"), "@Target")["@Target"]["id"] == s.source_id, "Wrong Action target")
        disk, = ET.parse(s.unit).find(".//WorkUnit/ChildrenList")
        ref, = ET.parse(s.project.parent / EVENTS).findall(".//Reference[@Name='Target']/ObjectRef")
        require(disk.tag == "Sound" and disk.get("ID") == ref.get("ID") == s.source_id
                and saved_volume(disk) == -6,
                "Saved Action or hierarchy mismatch")
        require({n["id"] for n in s.children(s.unit_id)} == {s.source_id}, "Unexpected remaining wrapper")
        return {"action": action.get("ID"), "volume": moved["@Volume"], "result": result["message"]}

    return check


def variant(owner, name):
    """Give the Sound and its owned source new IDs, preserving the real WAV and external refs."""
    clone = deepcopy(owner.find("ChildrenList/Sound"))
    audio, = clone.findall("ChildrenList/AudioFileSource")
    original = audio.attrib["ID"]
    clone.set("Name", name)
    for obj, label in ((clone, name), (audio, name + "_source")):
        obj.set("ID", gid(label))
        obj.attrib.pop("ShortID", None)
    for ref in clone.findall("ActiveSourceList/ActiveSource"):
        require(ref.get("ID") == original, "Unexpected active source")
        ref.set("ID", audio.get("ID"))
    owner.find("ChildrenList").append(clone)
    return clone


def group_case(s):
    tree = ET.parse(s.unit)
    owner = tree.find(".//WorkUnit")
    pair = {variant(owner, "WATT_Group_" + suffix).get("ID") for suffix in ("01", "02")}
    ET.indent(tree, space="\t")
    tree.write(s.unit, encoding="utf-8", xml_declaration=True)

    def check():
        args = ("auto_group_sfx", sorted(pair), {"auto_move": True})
        plan = s.cli(*args)["plan"]
        require(plan["groups"] == 1 and plan["auto_move"], f"Unexpected group plan: {plan}")
        require({n["id"] for n in s.children(s.unit_id)} == pair | {s.source_id}, "Unexpected sibling set")
        result = s.cli(*args, label="apply", plan=plan)["plan"]
        require(result["created"] == 1 and result["moved"] == 2 and not result["failed_groups"], "Partial move")
        s.save()
        group, = (n for n in s.children(s.unit_id) if n["id"] != s.source_id)
        guid = group["id"]
        require(group["type"] == "RandomSequenceContainer" and group["name"] == "WATT_Group"
                and s.get(guid, "@RandomOrSequence")["@RandomOrSequence"] == 1, "Wrong random container")
        require({n["id"] for n in s.children(guid)} == pair, "Wrong member(s)")
        disk = ET.parse(s.unit).find(".//WorkUnit/ChildrenList")
        container, = disk.findall("RandomSequenceContainer")
        require({n.get("ID") for n in disk} == {s.source_id, guid} and container.get("ID") == guid
                and {n.get("ID") for n in container.findall("ChildrenList/Sound")} == pair, "Saved group mismatch")
        require(not s.cli(*args, label="repeat")["summary"]["fix_available"], "Repeating would create another group")
        return {"group": guid, "members": sorted(pair)}

    return check


def reference_fixture(s):
    source = ET.parse(s.unit).find(".//WorkUnit/ChildrenList/Sound")
    name = source.attrib["Name"]
    event, _ = attach_event(s.project, source, s.unit_id, "Play_" + name)
    events = ET.parse(s.project.parent / EVENTS).find(".//WorkUnit")
    banks = ET.parse(s.project.parent / BANKS)
    root = banks.find(".//WorkUnit")
    bank = append_object(root, "SoundBank", "Bank_" + name)
    ET.SubElement(ET.SubElement(bank, "ObjectInclusionList"), "ObjectRef",
                  Name=event.get("Name"), ID=event.get("ID"), WorkUnitID=events.get("ID"), Filter="7", Origin="Manual")
    ET.SubElement(bank, "ObjectExclusionList")
    ET.SubElement(bank, "GameSyncExclusionList")
    ET.indent(banks, space="\t")
    banks.write(s.project.parent / BANKS, encoding="utf-8", xml_declaration=True)
    return name, event.attrib["ID"], bank.attrib["ID"]


def check_refs(s, sound, event, bank):
    action, = s.children(event)
    require(s.get(action["id"], "@Target")["@Target"]["id"] == sound, "Unexpected Event target")
    item, = s.call("soundbank.getInclusions", {"soundbank": bank})["inclusions"]
    require(item["object"] == event and sorted(item["filter"]) == ["events", "media", "structures"],
            "Unexpected Event inclusion")
    (target,) = ET.parse(s.project.parent / EVENTS).findall(
        f".//Event[@ID='{event}']//Reference[@Name='Target']/ObjectRef"
    )
    inclusion, = ET.parse(s.project.parent / BANKS).findall(f".//SoundBank[@ID='{bank}']/ObjectInclusionList/ObjectRef")
    require(target.get("ID") == sound and inclusion.get("ID") == event and inclusion.get("Filter") == "7",
            "Saved Event or SoundBank mismatch")


def copy_case(s):
    name, event, bank = reference_fixture(s)

    def check():
        check_refs(s, s.source_id, event, bank)
        actor_root = s.get(s.source_id)["path"].rsplit("\\", 1)[0]
        options = {"actor_parent_path": actor_root, "event_parent_path": r"\Events\Default Work Unit",
                   "bank_parent_path": r"\SoundBanks\Default Work Unit", "search": name, "replace": "WATT_Copy"}
        args = ("smart_reference_copy", [s.source_id], options)
        dry = s.cli(*args)
        require(dry["summary"]["items"] >= 3, "Missing actor, event or bank in preview")
        s.cli(*args, label="apply", plan=dry["plan"])
        s.save()
        ids = []
        for path, tag, target in (
            (s.unit, "Sound", "WATT_Copy"),
            (s.project.parent / EVENTS, "Event", "Play_WATT_Copy"),
            (s.project.parent / BANKS, "SoundBank", "Bank_WATT_Copy"),
        ):
            node, = ET.parse(path).findall(f".//{tag}[@Name='{target}']")
            obj = s.get(node.attrib["ID"])
            require(obj["name"] == target and obj["type"] == tag, "Saved copy mismatch")
            ids.append(obj["id"])
        require(len(set(ids + [s.source_id, event, bank])) == 6, "IDs reused during copy")
        check_refs(s, *ids)
        check_refs(s, s.source_id, event, bank)
        return {"copied": ids, "originals": [s.source_id, event, bank]}

    return check


def property_case(s):
    require(len(s.prefix) > 1, "Use the repository CLI for isolated snapshot writes")
    snapshots = Path(s.env["APPDATA"]) / "WATT/data/property_snapshots.json"
    snapshots.parent.mkdir(parents=True, exist_ok=True)
    with snapshots.open("x", encoding="utf-8") as handle:
        json.dump({"snapshots": []}, handle)
    tree = ET.parse(s.unit)
    owner = tree.find(".//WorkUnit")
    source = owner.find("ChildrenList/Sound")
    expected = saved_volume(source)
    require(expected != 0, "Choose a source with a nonzero local volume")
    target = variant(owner, "WATT_Compare")
    properties = target.find("PropertyList")
    properties.remove(properties.find("Property[@Name='Volume']"))
    target_id = target.get("ID")
    ET.indent(tree, space="\t")
    tree.write(s.unit, encoding="utf-8", xml_declaration=True)

    def check():
        tool = "property_copy"
        base = {"snapshot_name": "WATT_Source"}
        require(s.get(s.source_id, "@Volume")["@Volume"] == expected and s.get(target_id, "@Volume")["@Volume"] == 0,
                "Unexpected fixture volume")
        inspected = s.cli(tool, [s.source_id], dict(base, mode="absorb"), label="inspect")
        require(not inspected["plan"]["persisted"] and not json.loads(snapshots.read_bytes())["snapshots"],
                "An inspect request wrote to the snapshot library")
        create = dict(base, mode="absorb", snapshot_action="create")
        created = s.cli(tool, [s.source_id], create, label="absorb")
        info = s.cli(tool, [], dict(base, mode="snapshot_info"), label="info")
        require(
            created["plan"]["persisted"] and created["plan"]["snapshot_version"] == info["plan"]["snapshot_version"],
            "Local snapshot version mismatch",
        )
        snap, = json.loads(snapshots.read_text(encoding="utf-8"))["snapshots"]
        require(snap["source_id"] == s.source_id and snap["properties"]["Volume"] == expected,
                "Absorb did not persist the expected value")
        options = dict(base, fields=["property:Volume"], field_filter="explicit")
        compare = (tool, [target_id], dict(options, mode="compare"))
        diff, = s.cli(*compare, label="compare")["items"]
        require(diff["Field"] == "property:Volume" and diff["Diff"] == "changed", f"Unexpected diff: {diff}")
        args = (tool, [target_id], dict(options, mode="apply"))
        dry = s.cli(*args)
        require(dry["items"][0]["Status"] == "would_apply", "Unexpected preview status")
        result = s.cli(*args, label="apply", plan=dry["plan"])
        require(result["items"][0]["Status"] == "ok", "Unverified property write")
        s.save()
        require(s.cli(*compare, label="repeat")["items"][0]["Diff"] == "same", "Unexpected remaining difference")
        disk = ET.parse(s.unit)
        for guid in (s.source_id, target_id):
            node, = disk.findall(f".//Sound[@ID='{guid}']")
            require(saved_volume(node) == s.get(guid, "@Volume")["@Volume"] == expected, "Saved volume mismatch")
        version = info["plan"]["snapshot_version"]
        overwrite = dict(create, snapshot_action="overwrite", expected_snapshot_version=version)
        replaced = s.cli(tool, [target_id], overwrite, label="overwrite")["plan"]
        updated = s.cli(tool, [], dict(base, mode="snapshot_info"), label="updated")["plan"]
        require(replaced["persisted"] and replaced["previous_snapshot_version"] == version
                and replaced["snapshot_version"] == updated["snapshot_version"] != version
                and updated["snapshot"]["source_id"] == target_id
                and updated["snapshot"]["properties"]["Volume"] == s.get(target_id, "@Volume")["@Volume"],
                "Overwritten snapshot does not match the refreshed WAAPI source")
        before = digest(snapshots)
        s.cli(tool, [s.source_id], overwrite, label="stale", expect_stale_snapshot=True)
        require(digest(snapshots) == before, "Outdated request modified the snapshot library")
        return {"volume": expected, "target": target_id, "properties": len(snap["properties"]),
                "snapshot_verified": True, "stale_refused": True}

    return check


CASES = {"check_empty_structures": empty_case,
         "clean_redundant": clean_case,
         "auto_group_sfx": group_case,
         "smart_reference_copy": copy_case,
         "property_copy": property_case}


def verify_one(args, folder, template, tool, build, exe, port):
    folder.mkdir(parents=True)
    project = folder / "project" / args.source.name
    shutil.copytree(template, project.parent)
    session = Session(args, folder, project, exe, build, port=port)
    check = CASES[tool](session)
    with wm.server(exe, project, session.year, session.env, port=port) as owner:
        session.owner = owner
        schema = session.pin()
        session.save()
        result = check()
    require(all((project.parent / p.relative_to(template)).stat().st_nlink == 1 and
                digest(p) == digest(project.parent / p.relative_to(template)) for p in template.rglob("*.wav")),
            "Unexpected WAV mutation")
    return {"version": build, "schema": schema, "tool": tool, "verified": True, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--unit", type=Path, required=True)
    parser.add_argument("--sound", required=True)
    parser.add_argument("--apply-copies", action="store_true", required=True)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    parser.add_argument("--tools", choices=CASES, nargs="+", default=list(CASES))
    parser.add_argument("--exe", type=Path)
    args = parser.parse_args()
    args.sound = "{" + str(uuid.UUID(args.sound)).upper() + "}"
    selected = wm.select_builds(args.install_root, versions=args.versions)
    require(selected and all(selected.values()), "Select installed Authoring builds")
    work = wm.ROOT / ".watt-agent"
    work.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="structure-", dir=work)).resolve()
    print(base, flush=True)
    template = base / "template"
    sources = reduced_copy(args, template)
    summary = {}
    for tool in dict.fromkeys(args.tools):
        summary[tool] = {}
        for i, (build, exe) in enumerate(selected.items()):
            try:
                row = verify_one(args, base / tool / build, template, tool, build, exe, 19301 + i)
            except Exception:
                row = {"verified": False, "error": traceback.format_exc()}
            require(all(digest(path) == value for path, value in sources.items()), "Source project changed")
            summary[tool][build] = row
            dump(base / "results.json", {"source_files": len(sources), "results": summary})
            print(tool, build, row.get("error", "verified").splitlines()[-1][:240], flush=True)
    return int(any(not row["verified"] for rows in summary.values() for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
