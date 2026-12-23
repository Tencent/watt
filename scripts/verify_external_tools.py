"""Verify external-file tools and the WebRuntime preview against isolated Authoring copies.

--template must be a trusted, reduced ExampleProject 2017.1 copy with one SFX Sound,
its real WAV and its dependencies. No live P4 client or GUI selection is used.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from watt.scripts import verify_wwise_matrix as m
from watt.scripts.verify_wwise_matrix import require


def dump(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def clone(template, dest):
    """Copy only project source files. Never copy caches, plugins or local settings."""
    template = template.resolve()
    sources = m.hashes(template)
    projects = [p for p in sources if p.lower().endswith(".wproj")]
    require(len(projects) == 1 and Path(projects[0]).parent == Path("."), "Expected one project at root")
    require(sum(p.lower().endswith(".wav") for p in sources) == 1, "Expected a one-WAV reduction")
    dest.mkdir()
    for relative in sources:
        source = template / relative
        require(source.resolve().is_relative_to(template), "Source outside template")
        path = dest / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, path)
    project = dest / projects[0]
    doc = ET.parse(project)
    require(doc.getroot().get("SchemaVersion") == "80", "Expected a 2017.1 source")
    entries = {x.get("Name"): x.text for x in doc.findall(".//MiscSettingEntry")}
    require(entries == {"Cache": ".cache", "Originals": "Originals"}, "Unexpected project paths")
    require(doc.find(".//SoundBankSettings") is None, "Use a copy without bank generation hooks")
    return project


def unit_path(folder, unit):
    name = unit.get("Name", "")
    require(name and Path(name).name == name and ":" not in name and name not in {".", ".."},
            f"Unsafe new work unit: {name}")
    return folder / (name + ".wwu")


def prepare_event(project):
    """Attach a single generated Event to the original Sound, only inside this copy."""
    units = [(p, ET.parse(p)) for p in (project.parent / m.ACTOR).rglob("*.wwu")]
    sources = [(path, doc, obj) for path, doc in units for obj in doc.findall(".//Sound")]
    require(len(sources) == 1, "Expected one direct Sound")
    path, doc, sound = sources[0]
    owner_id = doc.getroot().get("ID")
    event_id = "{2C4AF936-B640-4553-8E3A-4D595AC2C34C}"
    event_unit = ET.parse(project).find('.//PhysicalFolder[@Path="Events"]/WorkUnit')
    require(event_unit is not None, "No Events work unit")
    folder = project.parent / "Events"
    folder.mkdir(exist_ok=True)
    with unit_path(folder, event_unit).open("xb") as output:
        root = ET.Element("WwiseDocument", Type="WorkUnit", ID=event_unit.get("ID"), SchemaVersion="80")
        unit = ET.SubElement(ET.SubElement(root, "Events"), "WorkUnit", **event_unit.attrib)
        event = ET.SubElement(ET.SubElement(unit, "ChildrenList"), "Event", Name="Play_Verify", ID=event_id)
        action = ET.SubElement(ET.SubElement(event, "ChildrenList"), "Action", Name="",
                               ID="{EE37CF10-53A5-4FC0-B6C2-B2713AC4A433}", ShortID="376488715")
        ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Type="int16", Value="1")
        target = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
        ET.SubElement(target, "ObjectRef", ID=sound.get("ID"), Name=sound.get("Name"), WorkUnitID=owner_id)
        ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
    return path, doc, sound, event_unit, event


def pin(owner, port, version, project):
    info = m.read_waapi(owner, port, "getInfo")
    fields = info["version"]
    observed = ".".join(str(fields[k]) for k in ("year", "major", "minor", "build"))
    require(observed == version and info.get("processId", owner.pid) == owner.pid, "Wrong Authoring")
    obj, = m.read_waapi(owner, port, "object.get", {"from": {"ofType": ["Project"]}},
                        {"return": ["id", "filePath"]})["return"]
    tree = ET.parse(project)
    require(Path(obj["filePath"]).resolve() == project and obj["id"] == tree.find(".//Project").get("ID"),
            "Wrong project")
    require(tree.getroot().get("SchemaVersion") == str(fields["schema"]), "Project schema mismatch")
    return fields["schema"]


def preview(owner, port):
    """Use the WebView API with a pinned client. Do not post/play events."""
    from watt.core.wapi.connection_manager import WapiConnectionManager
    from watt.core.wapi.http_client import HttpWaapiClient
    from watt.tools.sound_position_preview.tool import SoundPositionPreviewTool
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime

    calls, errors = [], []

    class PinnedClient(HttpWaapiClient):
        def call(self, uri, *args, **kwargs):
            require(m.owns_listener(owner, port), "Preview server closed")
            result = super().call(uri, *args, **kwargs)
            require(not result.get("uri") and not result.get("error"), f"{uri}: {result}")
            calls.append(uri)
            return result

    class PinnedManager(WapiConnectionManager):
        def _create_waapi_client_for_port(self, selected):
            require(selected == port, "Unexpected preview port")
            return PinnedClient(f"http://127.0.0.1:{port}/waapi")

    def capture(event):
        if event.get("name") == "toast" and event["payload"]["type"] == "error":
            errors.append(event["payload"]["content"])

    require(not SoundPositionPreviewTool().supports_cli(), "Preview must remain GUI-only")
    runtime = WebRuntime()
    runtime.connection_manager = PinnedManager()
    runtime.attach_event_bus(SimpleNamespace(publish=capture, close=lambda: None))
    api = ShellApi(runtime)
    try:
        connection = api.connect_wwise(port)
        require(connection["ok"], str(connection))
        events = api.preview_events()["events"]
        rows = m.read_waapi(owner, port, "object.get", {"from": {"ofType": ["Event"]}},
                            {"return": ["id", "name"]})["return"]
        require([x["name"] for x in events] == ["Play_Verify"]
                and {x["id"] for x in events} == {x["id"] for x in rows if x["name"]}, "Events mismatch")
        state = api.preview_state()
        if len(errors) == 1 and "ak.wwise.unavailable" in errors[0]:
            return {"events": len(events), "engine": "unavailable in headless Authoring", "reason": errors[0]}
        require(state["connected"] and any(x["is_listener"] for x in state["objects"]), f"Listener: {errors}")
        added = api.preview_add_object(z=1)
        require(added["ok"], f"{added}: {errors}")
        name = added["created"]
        require(api.preview_set_position(name, 2, -3, 4)["ok"], f"Position: {errors}")
        obj, = [x for x in api.preview_state()["objects"] if x["name"] == name]
        require([obj[k] for k in "xyz"] == [2, -3, 4], f"WebRuntime state mismatch: {obj}")
        require(not api.preview_set_position(name, "bad", 0)["ok"], "Invalid position accepted")
        remaining = api.preview_remove(name)["objects"]
        require(len(remaining) == 1 and remaining[0]["is_listener"], f"Remove failed: {errors}")
    finally:
        runtime.shutdown()
    require(not errors, str(errors))
    counts = {name: calls.count("ak.soundengine." + name) for name in
              ("registerGameObj", "setDefaultListeners", "setListeners", "setPosition", "unregisterGameObj")}
    require(all(counts.values()) and counts["setPosition"] >= 2, f"Missing engine calls: {counts}")
    return {"api_calls": counts, "events": len(events), "position": [2, -3, 4], "playback": "not exercised"}


def prepare_bank(project):
    path, doc, sound, event_unit, event = prepare_event(project)
    props = sound.find("PropertyList")
    if props is None:
        props = ET.Element("PropertyList")
        sound.insert(0, props)
    for node in props.findall("Property"):
        if node.get("Name") in {"Inclusion", "IsStreamingEnabled"}:
            props.remove(node)
    # Trim the copied routing branch to the assigned bus. The full hierarchy
    # references studio-only plugins that would make Init.bnk fail generation.
    mixer_path = project.parent / "Master-Mixer Hierarchy" / "Default Work Unit.wwu"
    mixer = ET.parse(mixer_path)
    children = mixer.find(".//WorkUnit/ChildrenList")
    main = children.find('Bus[@Name="Master Audio Bus"]')
    output = sound.find('ReferenceList/Reference[@Name="OutputBus"]/ObjectRef')
    require(main is not None and output is not None, "Expected explicit bus")
    bus = main if output.get("ID") == main.get("ID") else main.find(f'.//Bus[@ID="{output.get("ID")}"]')
    require(bus is not None and bus.get("Name") == output.get("Name"), "Missing output bus")
    children.clear()
    parent = ET.SubElement(children, "Bus", **main.attrib)
    if bus is not main:
        ET.SubElement(ET.SubElement(parent, "ChildrenList"), "Bus", **bus.attrib)
    mixer.write(mixer_path, encoding="utf-8", xml_declaration=True)
    doc.write(path, encoding="utf-8", xml_declaration=True)
    bank_unit = ET.parse(project).find('.//PhysicalFolder[@Path="SoundBanks"]/WorkUnit')
    folder = project.parent / "SoundBanks"
    folder.mkdir(exist_ok=True)
    with unit_path(folder, bank_unit).open("xb") as output:
        root = ET.Element("WwiseDocument", Type="WorkUnit", ID=bank_unit.get("ID"), SchemaVersion="80")
        unit = ET.SubElement(ET.SubElement(root, "SoundBanks"), "WorkUnit", **bank_unit.attrib)
        bank = ET.SubElement(ET.SubElement(unit, "ChildrenList"), "SoundBank", Name="Verify",
                             ID="{9CD77C7D-A4E6-4001-9BA7-23F817C66C01}")
        ET.SubElement(ET.SubElement(bank, "ObjectInclusionList"), "ObjectRef", Name=event.get("Name"),
                      ID=event.get("ID"), WorkUnitID=event_unit.get("ID"), Filter="7", Origin="Manual")
        ET.SubElement(bank, "ObjectExclusionList")
        ET.SubElement(bank, "GameSyncExclusionList")
        ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)
    return path


def generate(folder, project, launcher, env, stage):
    target = folder / stage / "Windows"
    target.mkdir(parents=True)
    if launcher.name == "WwiseConsole.exe":
        command = [str(launcher), "generate-soundbank", str(project), "--platform", "Windows",
                   "--bank", "Verify", "--soundbank-path", "Windows", str(target)]
    else:
        command = [str(launcher), str(project), "-GenerateSoundBanks", "-Platform", "Windows",
                   "-Bank", "Verify", "-SoundBankPath", "Windows", str(target)]
    with (folder / f"{stage}.log").open("xb") as output:
        result = subprocess.run(command, env=env, cwd=launcher.parent, stdout=output,
                                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW, timeout=120)
    require(result.returncode in (0, 2) and (target / "Verify.bnk").is_file(),
            f"{stage} generation failed, exit {result.returncode}")
    return target


def consistency(folder, initial, streamed):
    """Check real Windows banks in synthetic mobile directory layouts."""
    from watt.tools.bank_consistency_scan.tool import BankConsistencyScanTool

    initial, streamed = initial / "Verify.bnk", streamed / "Verify.bnk"
    require(initial.stat().st_size > streamed.stat().st_size, "Expected embedded media in the first revision")
    cases = {
        "complete": ({"Android": initial, "iOS": initial, "Android_High": streamed,
                      "iOS_High": streamed}, []),
        "mismatch": ({"Android": initial, "iOS": initial, "Android_High": initial}, ["R1", "R3", "R4"]),
    }
    report = {"inputs": "Windows banks, synthetic directory layout"}
    for case, (files, expected) in cases.items():
        root = folder / case
        root.mkdir()
        for platform, source in files.items():
            dest = root / platform / source.name
            dest.parent.mkdir()
            shutil.copyfile(source, dest)
            stamp = 1700000000 - (86400 if case == "mismatch" and platform == "Android_High" else 0)
            os.utime(dest, (stamp, stamp))
        tool = BankConsistencyScanTool()
        options = dict(mode="directory", root_path=str(root), platforms="Android,iOS",
                       mobile_platforms="Android,iOS", tiers="High", check_md5=True,
                       stale_days=0, alert_on_anomaly=False, trace_committer=False)
        result = tool.run({"tool_params": options}, None)
        require(result.success, result.message)
        bank, _, _, rule, *_ = tool._headers()
        require(all(x[bank] == initial.name for x in result.items), str(result.items))
        rules = sorted(x[rule] for x in result.items)
        require(rules == sorted(tool._rule_label(r) for r in expected), f"{case}: {result.items}")
        report[case] = expected
    return report


def source_identity(project):
    wproj, = project.glob("*.wproj")
    actors, _ = m.saved_actor_layout(wproj)
    source, = [node for unit in (project / actors).rglob("*.wwu")
               for node in ET.parse(unit).findall(".//AudioFileSource")]
    files = source.findall("ConvertedFileIDList/File") + source.findall("MediaIDList/MediaID")
    windows = [node for node in files if node.get("Platform") == "Windows"]
    node, = windows or [node for node in files if not node.get("Platform")]
    media_id = int(node.get("ID"))
    require(0 < media_id <= 0xFFFFFFFF, "Invalid source ID")
    return media_id, source.findtext("AudioFile")


def file_drop(project, initial, streamed):
    from watt.tools.file_drop_detect.tool import FileDropDetectTool
    from watt.tools.bank_evidence import read_bank_evidence

    def scan(folder, **params):
        options = dict(soundbanks_info=str(folder / "SoundbanksInfo.xml"), platform="Windows", **params)
        result = FileDropDetectTool().run({"tool_params": options}, None)
        require(result.success, result.message)
        return result.items

    key, wav = source_identity(project)
    for folder, storage in ((initial, "embedded"), (streamed, "streamed")):
        path = folder / "Verify.bnk"
        evidence = read_bank_evidence(path, "Windows", manifest=folder / "SoundbanksInfo.xml")
        media, = evidence["media"]
        require(not evidence["issues"] and media["storage"] == storage and media["source_name"] == wav
                and media["id"] == key and Path(evidence["project_root"]).resolve() == project
                and [e["name"] for e in evidence["events"]] == ["Play_Verify"], str(evidence))
        bank, = scan(folder, file_path=str(path))
        expected = [key] if storage == "embedded" else []
        require(bank["binary"]["bank_id"] == int(bank["id"]) == evidence["bank_id"]
                and bank["binary"]["media_ids"] == expected
                and [int(x["id"]) for x in bank["included_memory"]] == expected
                and bank["streamed_files"] == ([] if expected else [str(key)]), str(bank))

    wem = streamed / f"{key}.wem"
    if not wem.exists():
        # Newer generators leave the WEM in the project cache by default.
        cache, = (project / ".cache").rglob("*.wem")
        require(cache.resolve().is_relative_to(project), "Cache outside project")
        with wem.open("xb") as output:
            output.write(cache.read_bytes())
    one, = scan(streamed, file_path=str(wem))
    unknown = str(key % 0xFFFFFFFF + 1)
    batch = scan(streamed, mode="batch", file_paths=[str(wem), str(streamed / f"{unknown}.wem")])
    rows = {x["wem_id"]: x for x in batch}
    require(len(batch) == 2 and rows[unknown]["status"] == "not_in_xml", str(batch))
    for row in (one, rows[str(key)]):
        require(row["banks"] == ["Verify"] and row["status"] == "referenced"
                and row["short_name"] == wav and row["storage"] == "streamed", str(row))
    require(not any(x["cleanup_verified"] for x in [one, *batch]), "Unexpected cleanup authorization")
    return {"bank_version": evidence["soundbank_version"], "media_id": key,
            "storage": ["embedded", "streamed"], "wem": one["status"], "control": rows[unknown]["status"]}


class BankReplay:
    """Serve only the two generated local Bank revisions and their pinned manifests."""
    bank = "//fixture/Audio/Windows/Verify.bnk"
    manifest = "//fixture/Audio/Windows/SoundbanksInfo.xml"

    def __init__(self, initial, streamed):
        self.snapshots = {1: initial, 2: streamed}
        self.reads = []

    def print_to(self, path, rev, destination):
        require(path == self.bank and destination.is_file(), "Unexpected Bank replay request")
        self.reads.append(("bank", rev))
        destination.write_bytes((self.snapshots[rev] / "Verify.bnk").read_bytes())

    def bank_revision_change(self, path, rev):
        require(path == self.bank and rev in self.snapshots, "Unexpected change replay request")
        return rev + 100

    def print_manifest_to(self, path, change, destination):
        require(path == self.manifest and destination.is_file(), "Unexpected XML replay request")
        self.reads.append(("manifest", change))
        destination.write_bytes((self.snapshots[change - 100] / "SoundbanksInfo.xml").read_bytes())


def asset_diff(project, initial, streamed):
    from watt.agent.permissions import PermissionPolicy
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    media_id, wav = source_identity(project)
    context = SimpleNamespace(interactive=False, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    report = {"transport": "local revision replay"}
    for left, right, action, side in ((1, 2, "removed", "base"), (2, 1, "added", "target")):
        replay = BankReplay(initial, streamed)
        tool = P4AssetDiffTool()
        tool._resolve_scan_client = lambda *args, **kwargs: replay
        options = dict(compare_mode="revisions", vcs="p4", depot_file=replay.bank, base_rev=left,
                       target_rev=right, manifest_depot_file=replay.manifest)
        result = tool.run({"tool_params": options, "behavior": {"auto_export": False}}, context)
        require(result.success, result.message)
        require(replay.reads == [("bank", left), ("bank", right), ("manifest", 101)], str(replay.reads))
        media = [x for x in result.items if x.get("media_id")]
        require(media and all(x["media_id"] == media_id and x["change_type"] == action
                              and x["media_status"] == "matched" and x[f"{side}_media_name"] == wav
                              and x[f"{side}_media_storage"] == "embedded"
                              and x[f"{side}_media_manifest"] == replay.manifest + "@101" for x in media),
                str(media)[:1000])
        report[f"#{left} -> #{right}"] = {"embedded_media": action, "id": media_id, "side": side,
                                         "source": wav, "matched_rows": len(media)}
    return report


class WorkspaceReplay(BankReplay):
    """Simulate an edit to include the embedded WEM in a local Windows Bank."""
    def info(self):
        return {"clientName": "fixture", "clientRoot": str(self.snapshots[1])}

    def opened(self):
        return [{"depotFile": self.bank, "clientFile": str(self.snapshots[1] / "Verify.bnk"),
                 "action": "edit", "change": "default"}]

    def fstat(self, paths):
        from watt.core.bnk_unpack.engine import RevisionInfo

        require(list(paths) == [self.bank], str(paths))
        rev = RevisionInfo(depot_file=self.bank, client_file=self.opened()[0]["clientFile"],
                           have_rev=2, head_rev=2, head_action="edit", action="edit")
        return {self.bank.casefold(): rev}


def bank_wwu(project, initial, streamed):
    from watt.agent.permissions import PermissionPolicy
    from watt.tools.file_drop_detect.tool import FileDropDetectTool
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    before = m.hashes(project.parent)
    media_id, wav = source_identity(project.parent)
    actors, _ = m.saved_actor_layout(project)
    sound, = [s for unit in (project.parent / actors).rglob("*.wwu") for s in ET.parse(unit).iter("Sound")]
    source = sound.find("ChildrenList/AudioFileSource")
    for folder, storage in ((initial, "embedded"), (streamed, "streamed")):
        options = dict(file_path=str(folder / "Verify.bnk"), project_file=str(project), platform="Windows",
                       soundbanks_info=str(folder / "SoundbanksInfo.xml"))
        result = FileDropDetectTool().run({"tool_params": options}, None)
        require(result.success and not result.plan["issues"], str(result.message))
        row, = result.items
        require(row["status"] == "matched" and row["storage"] == storage and row["id"] == media_id
                and row["source_guid"] == source.get("ID") and row["owner_guid"] == sound.get("ID")
                and row["audio_file"] == wav and len(row["references"]) == 1, str(row))

    context = SimpleNamespace(interactive=False, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    tool = P4AssetDiffTool()
    replay = WorkspaceReplay(initial, streamed)
    tool._resolve_scan_client = lambda *args, **kwargs: replay
    fields = dict(vcs="p4", baseline="head", wwise_project=str(project), soundbanks_root=str(initial.parent))
    result = tool.run({"tool_params": fields, "behavior": {"auto_export": False}}, context)
    require(result.success and replay.reads == [("bank", 2)], f"{result.message}: {replay.reads}")
    media = [x for x in result.items if x.get("media_id")]
    require(media and all(x["media_id"] == media_id and x["media_status"] == "matched"
                          and x["wwise_resolution_source"] == "bank_wwu" and x["wwise_name"] == wav
                          and x["wwise_guid"] == source.get("ID") and x["media_owner_guid"] == sound.get("ID")
                          for x in media), str(media)[:1200])
    require(before == m.hashes(project.parent), "Bank mapping changed the project")
    return {"media_id": media_id, "source_guid": source.get("ID"), "owner_guid": sound.get("ID"),
            "file_drop": ["embedded", "streamed"], "p4_workspace_replay": "bank_wwu"}


def trace_event(project, env, backend):
    """Check Event-to-WAV and WAV-to-Event against the saved one-Sound fixture."""
    from watt.scripts.verify_wwise_matrix import run_cli

    actors, _ = m.saved_actor_layout(project)
    sound, = [s for unit in (project.parent / actors).rglob("*.wwu") for s in ET.parse(unit).iter("Sound")]
    source = sound.find("ChildrenList/AudioFileSource")
    wav = project.parent / "Originals" / "SFX" / source.findtext("AudioFile")
    event = "{2C4AF936-B640-4553-8E3A-4D595AC2C34C}"
    options = {"inputs": ["Play_Verify", event, str(wav), "Play_Missing_WATT"]}
    if backend == "wwu":
        options["project_file"] = str(project)
    params = {"behavior": {"backend": backend, "auto_export": False}, "tool_params": options}
    folder = project.parent.parent
    result = run_cli(folder, m.cli_prefix(folder, False, None), env, "event_audio_query", "trace-" + backend, params)
    plan = result["plan"]
    require(result["ok"] and plan["read_only"] and plan["backend"] == backend and not plan["truncated"]
            and [x["matches"] for x in plan["coverage"]] == [1, 1, 1, 0]
            and "not_found" in plan["coverage"][-1]["status_codes"], "Unexpected Event coverage")
    expected = (event, sound.get("ID"), sound.get("ID"), source.get("ID"))
    require(len(result["items"]) == 4 and wav.is_file(), "Unexpected Event rows or missing WAV")
    for i, item in enumerate(result["items"][:3]):
        ids = tuple(item[key] for key in ("event_id", "target_id", "sound_id", "source_id"))
        require(item["input_index"] == i and ids == expected and Path(item["wav_path"]).resolve() == wav,
                f"Wrong Event trace: {ids}")
    return {"matches": 3, "missing": 1, "event": event, "source": source.get("ID")}


def verify(folder, template, version, launcher, port, *, offline=False):
    year = int(version[:4])
    folder.mkdir()
    project = clone(template, folder / "project")
    sound_path = prepare_bank(project)
    env = m.isolated_env(folder)
    env["WATT_WAAPI_PORT"] = str(port)
    os.environ.update({key: env[key] for key in
                       ("APPDATA", "LOCALAPPDATA", "WATT_INSTALLER_MODE", "WATT_WAAPI_PORT", "NO_PROXY")})
    with m.server(launcher, project, year, env, port=port) as owner:
        schema = pin(owner, port, version, project)
        before = m.hashes(project.parent)
        row = {"schema": schema, "sound_position_preview": preview(owner, port)}
        if offline:
            row["event_audio_query"] = trace_event(project, env, "waapi")
        require(before == m.hashes(project.parent), "Preview changed project files")
    if offline:
        require(trace_event(project, env, "wwu") == row["event_audio_query"], "Event traces differ")
        require(before == m.hashes(project.parent), "Offline Event trace changed project files")
    sound_path = project.parent / m.migrated_unit(sound_path.relative_to(project.parent), year)
    initial = generate(folder, project, launcher, env, "base")
    doc = ET.parse(sound_path)
    props = doc.find(".//Sound/PropertyList")
    prop = ET.SubElement(props, "Property", Name="IsStreamingEnabled", Type="bool")
    ET.SubElement(ET.SubElement(prop, "ValueList"), "Value").text = "True"
    doc.write(sound_path, encoding="utf-8", xml_declaration=True)
    streamed = generate(folder, project, launcher, env, "streamed")
    row["bank_consistency_scan"] = consistency(folder, initial, streamed)
    row["file_drop_detect"] = file_drop(project.parent, initial, streamed)
    row["p4_asset_diff"] = asset_diff(project.parent, initial, streamed)
    if offline:
        row["bank_wwu"] = bank_wwu(project, initial, streamed)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, required=True)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--versions", nargs="+")
    parser.add_argument("--bank-wwu", action="store_true", help="Check saved-source, owner GUIDs and Event tracing")
    args = parser.parse_args()
    require(os.name == "nt", "Authoring requires Windows")
    builds = m.select_builds(args.install_root, versions=args.versions)
    require(builds and all(builds.values()), "Choose installed builds")
    runs = ROOT / ".watt-agent"
    runs.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(dir=runs, prefix="external-"))
    print(base, flush=True)
    baseline, results = m.hashes(args.template), {}
    for port, (version, launcher) in enumerate(builds.items(), 19501):
        try:
            row = verify(base / version, args.template, version, launcher, port, offline=args.bank_wwu)
        except Exception as exc:
            row = {"failed": str(exc)}
        results[version] = row
        print(version, row, flush=True)
        dump(base / "results.json", results)
        require(m.hashes(args.template) == baseline, "Template changed")
    return int(any("failed" in row for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
