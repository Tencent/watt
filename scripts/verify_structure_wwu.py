"""Check offline structure tools on reduced copies saved by the matching Wwise.

Use the input flags from verify_structure_live.py. --prepare-only creates the
migrated inputs in .watt-agent. --prepared NAME reuses the entries under
that folder as inputs and always makes fresh copies. Use --write-only on
prepared inputs, then --readback-only on write outputs to coordinate
batches. The default executes all three steps. The fixture expects a
standalone WWU containing a Sound with local Volume -6 and one SFX WAV.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
import shutil
import tempfile
import traceback
import uuid
from xml.etree import ElementTree as ET

if __package__:
    from . import verify_structure_live as live
else:
    import verify_structure_live as live

wm, require, gid = live.wm, live.require, live.gid
EMPTY = gid("WATT_Empty")
WRAPPER = gid("WATT_Wrapper")
NESTED = gid("WATT_Nested")
TARGET = gid("WATT_Compare")
ACTION = gid("WATT_Action")


def fixture(s):
    tree = ET.parse(s.unit)
    root = tree.find(".//WorkUnit")
    live.append_object(root, "ActorMixer", "WATT_Empty")
    target = live.variant(root, "WATT_Compare")
    nested = live.variant(root, "WATT_Nested")
    for sound in (target, nested):
        if sound.find("PropertyList") is not None:
            sound.remove(sound.find("PropertyList"))
    root.find("ChildrenList").remove(nested)
    wrapper = live.append_object(root, "RandomSequenceContainer", "WATT_Wrapper")
    props = ET.SubElement(wrapper, "PropertyList")
    ET.SubElement(props, "Property", Name="Volume", Type="Real64", Value="-4")
    ET.SubElement(wrapper, "ChildrenList").append(nested)
    ET.indent(tree, space="\t")
    tree.write(s.unit, encoding="utf-8", xml_declaration=True)
    live.attach_event(s.project, wrapper, s.unit_id)


def session(args, base, template, build, exe, port):
    source, = template.glob("*.wproj")
    project = base / build / "project" / source.name
    shutil.copytree(template, project.parent, ignore=shutil.ignore_patterns(".backup", ".cache", "*.wsettings"))
    if args.prepared:
        doc = ET.parse(project).getroot()
        version, revision = build.rsplit(".", 1)
        require(doc.get("WwiseVersion") == "v" + version and doc.get("WwiseBuild") == revision,
                "Prepared project build mismatch")
    return live.Session(args, project.parent.parent, project, exe, build, port=port)


def initial(s):
    fixture(s)
    with wm.server(s.exe, s.project, s.year, s.env, port=s.port) as s.owner:
        schema = s.pin()
        s.save()
        require(s.get(s.source_id, "@Volume")["@Volume"] == -6 and s.get(TARGET, "@Volume")["@Volume"] == 0,
                "Expected real -6 dB source and unmodified comparison Sound")
        require(s.get(ACTION, "@Target")["@Target"]["id"] == WRAPPER
                and s.get(WRAPPER, "@Volume")["@Volume"] == -4
                and s.get(NESTED, "parent")["parent"]["id"] == WRAPPER, "Unexpected initial Event or hierarchy")
        require(not s.children(EMPTY), "Nonempty control")
    return {"schema": schema, "prepared": True}


def run(s, tool, guid, options, label, plan=None):
    behavior = {"backend": "wwu", "auto_export": False}
    if plan is not None:
        behavior["plan_id"] = plan["plan_id"]
    request = {"behavior": behavior, "tool_params": {"project_file": str(s.project), **options},
               "target": {"mode": "ids", "ids": [guid]}}
    argv = [*s.prefix, "tools", "run", tool, "--params-json", json.dumps(request)]
    if plan is not None:
        argv.append("--apply")
    result = subprocess.run(argv, env=s.env, cwd=wm.ROOT, capture_output=True, timeout=120,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    (s.folder / f"{label}.json").write_bytes(result.stdout)
    (s.folder / f"{label}.err.log").write_bytes(result.stderr)
    data = json.loads(result.stdout)
    require(result.returncode == 0 and data.get("ok"), f"{label}: {data.get('error') or data.get('message')}")
    require(data["plan"]["backend"] == "wwu", "Unexpected backend")
    return data["plan"]


def apply(s):
    before = wm.hashes(s.project.parent)
    review = run(s, "check_empty_structures", EMPTY,
                 {"check_empty_structures": True, "check_empty_events": False}, "empty")
    item, = review["candidates"]
    require(item["guid"] == EMPTY and item["status"] == "review_only" and review["read_only"]
            and not review["changes"], f"Unexpected empty review: {item}")

    params = {"source_id": s.source_id, "fields": ["property:Volume"]}
    compare = run(s, "property_copy", TARGET, dict(params, mode="compare"), "compare")
    options = dict(params, mode="apply")
    plan = run(s, "property_copy", TARGET, options, "copy-plan")
    require(plan["changes"] == compare["changes"] and compare["read_only"], "Compare and apply disagree")
    change, = plan["changes"]
    require(change["guid"] == TARGET and change["old_value"] == 0 and change["target_value"] == -6,
            f"Unexpected change: {change}")
    require(wm.hashes(s.project.parent) == before, "Preview modified project files")
    prop = run(s, "property_copy", TARGET, options, "copy", plan)
    require(prop["verification"]["changes_verified"] == 1, "Unverified volume")
    require(live.saved_volume(ET.parse(s.unit).find(f".//Sound[@ID='{TARGET}']")) == -6, "Volume not saved")
    after_copy = wm.hashes(s.project.parent)
    unit = s.unit.relative_to(s.project.parent).as_posix()
    require(before.keys() == after_copy.keys() and {k for k in before if before[k] != after_copy[k]} == {unit},
            "Changed unrelated file")
    options = {"rename_audio": False, "apply_properties": True}
    plan = run(s, "clean_redundant", WRAPPER, options, "clean-plan")
    require(len(plan["changes"]) == 2 and plan["coverage"][0]["sound_id"] == NESTED
            and plan["coverage"][0]["actions"][0]["action_id"] == ACTION,
            f"Unexpected promotion: {plan['coverage'][0]}")
    require(wm.hashes(s.project.parent) == after_copy, "Promotion preview modified project files")
    clean = run(s, "clean_redundant", WRAPPER, options, "clean", plan)
    require(clean["verification"]["changes_verified"] == 2, "Unverified promotion")
    after = wm.hashes(s.project.parent)
    require(after_copy.keys() == after.keys() and {k for k in after_copy if after_copy[k] != after[k]}
            == {unit, live.EVENTS.as_posix()}, "Unexpected changed file")
    owner = ET.parse(s.unit).find(".//WorkUnit/ChildrenList")
    action = ET.parse(s.project.parent / live.EVENTS).find(f".//Action[@ID='{ACTION}']")
    require({n.get("ID") for n in owner} == {s.source_id, EMPTY, TARGET, NESTED}
            and live.saved_volume(owner.find(f"Sound[@ID='{NESTED}']")) == -4
            and action.find("ReferenceList/Reference/ObjectRef").get("ID") == NESTED, "Saved references mismatch")
    return {"empty": item["status"], "copy": prop["verification"], "clean": clean["verification"]}


def readback(s):
    with wm.server(s.exe, s.project, s.year, s.env, port=s.port, log_name="readback.log") as s.owner:
        schema = s.pin()
        volumes = {}
        for guid, expected in ((s.source_id, -6), (TARGET, -6), (NESTED, -4)):
            sound = s.get(guid, "@Volume", "parent")
            require(sound["parent"]["id"] == s.unit_id and sound["@Volume"] == expected,
                    f"Unexpected Sound after re-opening: {sound}")
            volumes[guid] = sound["@Volume"]
        target = s.get(ACTION, "@Target")["@Target"]["id"]
        require(target == NESTED, "Reopened Action does not target the promoted Sound")
        require({n["id"] for n in s.children(s.unit_id)} == {s.source_id, EMPTY, TARGET, NESTED}
                and not s.children(EMPTY), "Reopened hierarchy mismatch")
    return {"schema": schema, "volumes": volumes, "action_target": target, "verified": True}


def prepared_path(work, name, build):
    require(name.startswith("saved-structure-") and Path(name).name == name, "Use a prepared output folder name")
    folder = work.resolve() / name / build / "project"
    require(folder.resolve() == folder and folder.is_dir(), "Invalid project folder")
    return folder


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--unit", type=Path, required=True)
    parser.add_argument("--sound", required=True)
    parser.add_argument("--apply-copies", action="store_true", required=True)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    parser.add_argument("--prepared")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--prepare-only", action="store_true")
    phase.add_argument("--write-only", action="store_true")
    phase.add_argument("--readback-only", action="store_true")
    args = parser.parse_args()
    require(not args.readback_only or args.prepared, "--readback-only requires --prepared")
    require(not (args.prepare_only and args.prepared), "--prepare-only cannot reuse a prepared copy")
    args.exe = None
    args.sound = "{" + str(uuid.UUID(args.sound)).upper() + "}"
    builds = wm.select_builds(args.install_root, versions=args.versions)
    require(builds and all(builds.values()), "Select installed Authoring builds")
    work = wm.ROOT / ".watt-agent"
    work.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="saved-structure-", dir=work)).resolve()
    print(base, flush=True)
    template = base / "template"
    sources = live.reduced_copy(args, template, fixture_name=wm.FIXTURE_PROJECT)
    results = {}
    for i, (build, exe) in enumerate(builds.items()):
        try:
            folder = prepared_path(work, args.prepared, build) if args.prepared else template
            s = session(args, base, folder, build, exe, 19301 + i)
            row = {} if args.prepared else initial(s)
            if not (args.prepare_only or args.readback_only):
                row.update(apply(s))
            if not (args.prepare_only or args.write_only):
                row.update(readback(s))
        except Exception:
            row = {"error": traceback.format_exc()}
        require(all(live.digest(path) == value for path, value in sources.items()), "Source project changed")
        results[build] = row
        live.dump(base / "results.json", {"source_files": len(sources), "input": args.prepared, "results": results})
        print(build, row.get("error", "verified").splitlines()[-1][:240], flush=True)
    return int(any("error" in row for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
