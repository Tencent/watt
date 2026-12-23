"""Exercise verified Sound edits on a fresh copy of a reduced ExampleProject fixture.

Select a source unit and GUID with --unit and --sound, or provide an existing
--fixture. The fixture directory contains template/ (one project and a single Sound with
a real WAV), fact.json (guid, sound, wwu, wav), and manifest.json (original
relative file names and SHA-256 hashes). No production project is opened.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
import time
from xml.etree import ElementTree as ET

if __package__:
    from . import verify_wwise_matrix as matrix
else:
    import verify_wwise_matrix as matrix

require = matrix.require
ROOT = matrix.ROOT
NOTE = "WATT QA 试音 & <mix>"


def load(path):
    return json.loads(path.read_text("utf-8-sig"))


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def contained(root, rel):
    path = PureWindowsPath(rel)
    dest = root.joinpath(*path.parts)
    require(path.parts and not path.anchor and ".." not in path.parts and ":" not in rel
            and dest.resolve() == dest and dest.is_relative_to(root), f"Unsafe path: {rel}")
    return dest


def check_sources(fixture, original):
    files = load(fixture / "manifest.json")
    require(files and load(fixture / "fact.json")["wav"] in files, "Missing WAV evidence")
    for rel, digest in files.items():
        file = contained(original, rel)
        require(hashlib.sha256(file.read_bytes()).hexdigest() == digest, f"Changed source: {rel}")


def prepare_fixture(base, original, unit, sound):
    """Construct the same one-Sound fixture used by the hierarchy checks."""
    if __package__:
        from .verify_structure_live import reduced_copy
    else:
        from verify_structure_live import reduced_copy
    from uuid import UUID

    projects = list(original.glob("*.wproj"))
    require(len(projects) == 1, "Expected one Wwise project at --original")
    contained(original, projects[0].name)
    contained(original, unit.as_posix())
    guid = "{" + str(UUID(sound)).upper() + "}"
    fixture = base / "fixture"
    fixture.mkdir()
    template = fixture / "template"
    captured = reduced_copy(argparse.Namespace(source=projects[0], unit=unit, sound=guid), template,
                            fixture_name=matrix.FIXTURE_PROJECT)
    file = contained(template, unit.as_posix())
    obj, = ET.parse(file).findall(".//Sound")
    wav, = template.rglob("*.wav")
    fact = {"wwu": unit.as_posix(), "guid": guid, "sound": obj.get("Name"),
            "wav": wav.relative_to(template).as_posix()}
    dump(fixture / "manifest.json", {p.relative_to(original).as_posix(): h for p, h in captured.items()})
    dump(fixture / "fact.json", fact)
    check_sources(fixture, original)
    return fixture


def copy_project(fixture, run):
    src = fixture / "template"
    root = run / "project"
    require(src.is_dir() and src.resolve() == src and not root.exists(), "Unsafe fixture")
    for file in src.rglob("*"):
        require(file.resolve() == file and not file.is_symlink(), f"Aliased fixture: {file}")
    fact = load(fixture / "fact.json")
    source, = src.glob("*.wproj")
    doc = ET.parse(source)
    for folder in doc.findall(".//PhysicalFolder"):
        contained(src, folder.get("Path", ""))
    require(all(e.text == "Originals" for e in doc.findall(".//MiscSettingEntry[@Name='Originals']")),
            "Expected project-local Originals")
    for key in ("SoundBankPaths", "ExternalSourcesInputPath", "ExternalSourcesOutputPath"):
        for value in doc.findall(f".//Property[@Name='{key}']/ValueList/Value"):
            if value.text:
                contained(src, value.text)
    unit = contained(src, fact["wwu"])
    sound, = ET.parse(unit).findall(".//Sound")
    require(sound.get("ID") == fact["guid"] and sound.get("Name") == fact["sound"], "Wrong Sound")
    wav = contained(src, fact["wav"])
    require(hashlib.sha256(wav.read_bytes()).hexdigest() == load(fixture / "manifest.json")[fact["wav"]],
            "WAV differs from source")
    shutil.copytree(src, root)
    return root / source.name, fact


def cases(build, fact):
    year = int(build[:4])
    zero = "IsZeroLantency" if year < 2022 else "IsZeroLatency"
    pos = "PositioningType" if year == 2017 else "3DSpatialization"
    stream = {"IsStreamingEnabled": True, zero: True}
    return {
        "check_volume": ({"check_children": False}, {"Volume": 0}),
        "add_note": ({"content": NOTE, "is_prefix": True}, {"notes": NOTE}),
        "check_positioning": ({"match": fact["sound"], "expected": "3D"},
                              {"OverridePositioning": True, pos: 1}),
        "check_streaming": ({"threshold": 5, "check_zerolatency": True}, stream),
        "smart_review_suite": ({"check_bus": False, "check_concurrency": False,
                                "include_children": False, "check_zerolatency": True},
                               {"Volume": 0, **stream}),
    }


def read_disk(path, guid, expected):
    sound, = ET.parse(path).findall(f".//Sound[@ID='{guid}']")
    values = {}
    for field, target in expected.items():
        if field == "notes":
            values[field] = sound.findtext("Comment", "")
            continue
        props = sound.findall(f"PropertyList/Property[@Name='{field}']")
        if not props and field == "Volume":
            values[field] = 0
            continue
        prop, = props
        text = prop.get("Value") or prop.findtext("ValueList/Value")
        if type(target) is bool:
            require(text in ("True", "False"), f"Invalid boolean: {field}")
            values[field] = text == "True"
        else:
            values[field] = float(text)
    require(values == expected, f"Disk mismatch: {values} != {expected}")
    return values


class SoundRun:
    def __init__(self, directory, fixture, build, exe, prefix, port):
        self.directory = directory
        directory.mkdir()
        self.project, self.fact = copy_project(fixture, directory)
        self.unit = contained(self.project.parent, self.fact["wwu"])
        self.guid = self.fact["guid"]
        self.project_id = ET.parse(self.project).find(".//Project").get("ID")
        self.build, self.exe, self.prefix = build, exe, prefix
        self.port, self.year = port, int(build[:4])
        self.env = {**matrix.isolated_env(directory), "WATT_WAAPI_PORT": str(port),
                    "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                    "WWISEROOT": str(exe.parents[4]), "WWISESDK": str(exe.parents[4] / "SDK")}
        for key in ("USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
            path = directory / key
            path.mkdir()
            self.env[key] = str(path)
        self.owner = None

    @contextmanager
    def server(self, label):
        require(self.owner is None, "Already open")
        with matrix.server(self.exe, self.project, self.year, self.env, port=self.port,
                           log_name=label + "-server.log") as owner:
            self.owner = owner
            try:
                deadline = time.monotonic() + 30
                while not self.call("getInfo").get("version"):
                    require(time.monotonic() < deadline, "Authoring is not ready")
                    time.sleep(.2)
                self.pin()
                yield
            finally:
                self.owner = None

    def call(self, method, args=None, options=None):
        return matrix.read_waapi(self.owner, self.port, method, args, options)

    def pin(self):
        info = self.call("getInfo")
        version = info["version"]
        actual = ".".join(str(version[k]) for k in ("year", "major", "minor", "build"))
        require(actual == self.build and info.get("processId", self.owner.pid) == self.owner.pid,
                "Unexpected Authoring instance")
        row, = self.call("object.get", {"from": {"ofType": ["Project"]}},
                         {"return": ["id", "filePath"]})["return"]
        require(Path(row["filePath"]).resolve() == self.project and row["id"] == self.project_id,
                "Unexpected project")
        self.unit = contained(self.project.parent, matrix.migrated_unit(self.fact["wwu"], self.year).as_posix())
        for file in (self.project, self.unit):
            require(ET.parse(file).getroot().get("SchemaVersion") == str(version["schema"]),
                    f"Schema mismatch: {file}")
        return version["schema"]

    def read(self, expected):
        self.pin()
        keys = {field: field if field == "notes" else "@" + field for field in expected}
        data, = self.call("object.get", {"from": {"id": [self.guid]}},
                          {"return": ["id", "type", "name", *keys.values()]})["return"]
        require(data["id"] == self.guid and data["name"] == self.fact["sound"] and data["type"] == "Sound",
                "Wrong Sound in live response")
        return {field: data[key] for field, key in keys.items()}

    def cli(self, tool, options, label, *, offline=False, approve=None, selected=None):
        if offline:
            require(self.owner is None, "Close the fixture before running WWU operations")
        else:
            self.pin()
        behavior = {"auto_export": False, "backend": "wwu" if offline else "waapi"}
        if approve:
            behavior["plan_id" if offline else "live_plan_id"] = approve
        if selected:
            behavior["selected_ids"] = selected
        params = {"behavior": behavior, "target": {"mode": "ids", "ids": [self.guid]},
                  "tool_params": {**options, **({"project_file": str(self.project)} if offline else {})}}
        cmd = [*self.prefix, "tools", "run", tool, "--params-json", json.dumps(params)]
        if approve:
            cmd.append("--apply")
        result = subprocess.run(cmd, cwd=ROOT, env=self.env, capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
        (self.directory / f"{tool}-{label}.json").write_bytes(result.stdout)
        require(result.returncode == 0, f"{tool}: {result.stdout[:360]!r} {result.stderr[-130:]!r}")
        obj = json.loads(result.stdout)
        require(obj["ok"] and obj.get("dry_run", False) is (not bool(approve)), f"Unexpected {label} status")
        return obj

    def verify_live(self, tool):
        options, expected = cases(self.build, self.fact)[tool]
        before = self.read(expected)
        require(all(before[k] != v for k, v in expected.items()), f"Fixture already at target: {before}")
        baseline = matrix.hashes(self.project.parent)
        dry = self.cli(tool, options, "preview")
        require(dry["summary"]["fix_available"] and dry["summary"]["items"] ==
                (1 if tool == "check_positioning" else len(expected)), f"Wrong plan: {dry['summary']}")
        require(self.read(expected) == before and matrix.hashes(self.project.parent) == baseline,
                "Preview changed the project")
        token = dry["plan"]["live_plan_id"]
        require(token, "Unbound live plan")
        self.cli(tool, options, "apply", approve=token)
        require(self.read(expected) == expected, "Incorrect live values after apply")
        saved = self.call("project.save")
        require(not saved.get("uri") and not saved.get("error"), f"Save failed: {saved}")
        verified = self.read(expected)
        require(verified == expected, "Incorrect live values after save")
        disk = read_disk(self.unit, self.guid, expected)
        if tool != "add_note":
            again = self.cli(tool, options, "rescan")
            require(again["summary"]["items"] == 0, "Issues after save")
        return {"before": before, "after": verified, "disk": disk, "verified": len(expected)}


def migrate(run, selected):
    tasks = cases(run.build, run.fact)
    result, all_targets = {}, {}
    with run.server("migrate"):
        saved = run.call("project.save")
        require(not saved.get("uri") and not saved.get("error"), f"Save failed: {saved}")
        for tool in selected:
            _, expected = tasks[tool]
            before = run.read(expected)
            require(all(before[k] != v for k, v in expected.items()), f"Fixture at target: {before}")
            result[tool] = {"before": before, "schema": run.pin()}
            all_targets.update(expected)
    return result, all_targets


def write_offline(run, result, all_targets):
    tasks = cases(run.build, run.fact)
    for tool in result:
        options, expected = tasks[tool]
        baseline = matrix.hashes(run.project.parent)
        preview = run.cli(tool, options, "preview", offline=True)["plan"]
        require(matrix.hashes(run.project.parent) == baseline, "Preview changed project files")
        check_plan(preview, run.guid, result[tool]["before"], expected)
        chosen = [c["row_id"] for c in preview["changes"]] if tool == "smart_review_suite" else None
        applied = run.cli(tool, options, "apply", offline=True, approve=preview["plan_id"], selected=chosen)
        require(applied["plan"]["verification"]["changes_verified"] == len(expected), "Unverified edits")
        after = matrix.hashes(run.project.parent)
        changed = {k for k in after.keys() | baseline.keys() if after.get(k) != baseline.get(k)}
        require(changed == {run.unit.relative_to(run.project.parent).as_posix()}, f"Write scope: {changed}")
        result[tool]["disk"] = read_disk(run.unit, run.guid, expected)
        again = run.cli(tool, options, "rescan", offline=True)
        require(again["plan"]["changes"] == [] and not again["summary"]["items"], "Non-empty rescan")
    read_disk(run.unit, run.guid, all_targets)


def reopen(run, result, all_targets):
    tasks = cases(run.build, run.fact)
    with run.server("reopen"):
        actual = run.read(all_targets)
        require(actual == all_targets, f"WAAPI readback: {actual} != {all_targets}")
        for tool in result:
            _, expected = tasks[tool]
            result[tool].update(after={k: actual[k] for k in expected}, verified=len(expected))
    return result


def check_plan(plan, guid, before, expected):
    fields = {"Notes": "notes", "IsZeroLatency": "IsZeroLantency" if "IsZeroLantency" in expected
              else "IsZeroLatency"}
    seen = set()
    for row in plan["changes"]:
        key = fields.get(row["property"], row["property"])
        require(row["guid"] == guid and key in expected and key not in seen
                and row["old_value"] == before[key] and row["target_value"] == expected[key],
                f"Unexpected change: {row}")
        seen.add(key)
    require(seen == set(expected) and plan["plan_id"], f"Incomplete plan: {str(plan)[:550]}")


def groups(base, fixture, build, exe, prefix, port, tools):
    directory = base / build
    directory.mkdir()
    # Suite and individual tools need the same original, non-zero Volume and streaming flags.
    for group, selected in (("single", [t for t in tools if t != "smart_review_suite"]),
                            ("suite", [t for t in tools if t == "smart_review_suite"])):
        if not selected:
            continue
        run = SoundRun(directory / group, fixture, build, exe, prefix, port)
        yield run, selected


def verify_offline_matrix(base, fixture, builds, prefix, tools, original):
    # Do not start even an unrelated Authoring session while a writer checks local ownership.
    # Each worker owns an independent project, user profile, transaction journal and CLI process.
    batches, results = [], {}
    for i, (build, exe) in enumerate(builds.items()):
        results[build] = {}
        try:
            require(exe is not None, f"Missing Authoring {build}")
            for run, selected in groups(base, fixture, build, exe, prefix, 19201+i, tools):
                batches.append((run, *migrate(run, selected)))
        except Exception as exc:
            results[build]["failed"] = str(exc)
        finally:
            check_sources(fixture, original)
    print("Authoring sessions closed; starting WWU transactions", flush=True)
    with ThreadPoolExecutor(max_workers=3) as workers:
        jobs = [(args, workers.submit(write_offline, *args)) for args in batches
                if "failed" not in results[args[0].build]]
        for (run, _, _), job in jobs:
            try:
                job.result()
            except Exception as exc:
                results[run.build]["failed"] = str(exc)
            finally:
                check_sources(fixture, original)
    print("WWU transactions complete; reopening copies", flush=True)
    for args, job in jobs:
        run = args[0]
        if job.exception() is not None:
            continue
        try:
            results[run.build].update(reopen(*args))
            dump(run.directory.parent / "offline.json", results[run.build])
        except Exception as exc:
            results[run.build]["failed"] = str(exc)
        finally:
            check_sources(fixture, original)
            dump(base / "results.json", results)
    for build, row in results.items():
        if "failed" not in row and set(row) != set(tools):
            row["failed"] = "Incomplete offline verification"
        print(build, row.get("failed", "passed"), flush=True)
    dump(base / "results.json", results)
    return int(any("failed" in row for row in results.values()))


def verify_build(base, fixture, build, exe, prefix, port, tools):
    result = {}
    for run, selected in groups(base, fixture, build, exe, prefix, port, tools):
        with run.server("live"):
            for tool in selected:
                if tool == "smart_review_suite":
                    full = run.cli(tool, {}, "full")
                    require(full["summary"]["items"] >= 3 and len(full["plan"]["changes"]) == 3,
                            "Default review lost Volume or streaming issues")
                result[tool] = run.verify_live(tool)
                dump(run.directory.parent / "live.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", type=Path)
    source.add_argument("--unit", type=Path, help="Standalone Actor-Mixer WWU relative to --original.")
    parser.add_argument("--sound", help="GUID of the one real SFX Sound to copy with --unit.")
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--offline", action="store_true", help="Save, close, patch WWU and reopen via WAAPI.")
    parser.add_argument("--tools", nargs="+", choices=list(cases("2017", {"sound": ""})))
    args = parser.parse_args()
    directory = ROOT / ".watt-agent"
    directory.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(dir=directory, prefix="sound-wwu-" if args.offline else "sound-live-"))
    print(base, flush=True)
    builds = matrix.select_builds(args.install_root, versions=args.versions)
    if bool(args.unit) != bool(args.sound):
        parser.error("--unit and --sound must be used together")
    fixture = (args.fixture.resolve() if args.fixture else
               prepare_fixture(base, args.original.resolve(), args.unit, args.sound))
    prefix = matrix.cli_prefix(base, False, args.exe)
    results = {}
    tools = args.tools or list(cases("2017", {"sound": ""}))
    check_sources(fixture, args.original.resolve())
    if args.offline:
        return verify_offline_matrix(base, fixture, builds, prefix, tools, args.original.resolve())
    for i, (build, exe) in enumerate(builds.items()):
        try:
            require(exe is not None, f"Missing Authoring {build}")
            results[build] = verify_build(base, fixture, build, exe, prefix, 19201+i, tools)
        except Exception as exc:
            results[build] = {"failed": str(exc)}
        finally:
            check_sources(fixture, args.original.resolve())
            dump(base / "results.json", results)
        print(build, results[build].get("failed", "passed"), flush=True)
    return int(any("failed" in row for row in results.values()))


if __name__ == "__main__":
    sys.exit(main())
