"""Saved 2017.1 Work Units and WAAPI must feed the same streaming rule."""
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID
import xml.etree.ElementTree as ET

import pytest

from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_streaming import wwu_apply
from watt.agent.permissions import PermissionPolicy


def guid(number):
    return "{" + str(UUID(int=number)).upper() + "}"


def property_value(owner, name, value, **value_attrs):
    properties = owner.find("PropertyList")
    if properties is None:
        properties = ET.SubElement(owner, "PropertyList")
    prop = ET.SubElement(properties, "Property", Name=name, Type="bool")
    values = ET.SubElement(prop, "ValueList")
    ET.SubElement(values, "Value", **value_attrs).text = value


@pytest.fixture
def project(tmp_path):
    project_file = tmp_path / "Example.wproj"
    doc = ET.Element("WwiseDocument", Type="Project", SchemaVersion="80", WwiseVersion="v2017.1.9")
    project = ET.SubElement(ET.SubElement(doc, "ProjectInfo"), "Project", ID=guid(1))
    languages = ET.SubElement(project, "LanguageList")
    for name in ("SFX", "Chinese(PRC)", "English(US)"):
        ET.SubElement(languages, "Language", Name=name)
    shared = ET.SubElement(ET.SubElement(project, "SharedValues"), "SharedPropertyList", ClassName="Sound")
    property_value(shared, "IsStreamingEnabled", "False")
    property_value(shared, "IsZeroLantency", "False")
    settings = ET.SubElement(project, "MiscSettings")
    ET.SubElement(settings, "MiscSettingEntry", Name="Originals").text = "LocalizedAudio"
    ET.SubElement(ET.SubElement(project, "PhysicalFolderList"), "PhysicalFolder", Path="Actor-Mixer Hierarchy")
    ET.ElementTree(doc).write(project_file, encoding="utf-8")

    directory = tmp_path / "Actor-Mixer Hierarchy"
    directory.mkdir()
    parent_doc = ET.Element("WwiseDocument", Type="WorkUnit", SchemaVersion="80", ID=guid(100))
    standalone = ET.SubElement(ET.SubElement(parent_doc, "AudioObjects"), "WorkUnit",
                               ID=guid(100), Name="Main", PersistMode="Standalone")
    actor = ET.SubElement(ET.SubElement(standalone, "ChildrenList"), "ActorMixer", Name="Actor", ID=guid(101))
    ET.SubElement(ET.SubElement(actor, "ChildrenList"), "WorkUnit", Name="Details",
                  ID=guid(102), PersistMode="Reference")
    ET.ElementTree(parent_doc).write(directory / "Main.wwu")

    unit_doc = ET.Element("WwiseDocument", Type="WorkUnit", SchemaVersion="80", ID=guid(102), RootDocumentID=guid(100))
    unit = ET.SubElement(ET.SubElement(unit_doc, "AudioObjects"), "WorkUnit",
                         Name="Details", ID=guid(102), OwnerID=guid(101), PersistMode="Nested")
    children = ET.SubElement(unit, "ChildrenList")

    def sound(number, sources):
        sound = ET.SubElement(children, "Sound", Name=f"Sound{number}", ID=guid(number))
        child_list = ET.SubElement(sound, "ChildrenList")
        for language, file in sources:
            source = ET.SubElement(child_list, "AudioFileSource")
            ET.SubElement(source, "Language").text = language
            ET.SubElement(source, "AudioFile").text = file
        return sound

    multilingual = sound(1, [("Chinese(PRC)", "dialog.wav"), ("English(US)", "dialog.wav")])
    property_value(multilingual, "IsStreamingEnabled", "True")
    sound(2, [("SFX", r"area\example.wav")])
    sound(3, [("SFX", "short.wav")])
    sound(4, [("SFX", "short.wav"), ("SFX", "missing.wav")])
    platform = sound(5, [("SFX", r"area\example.wav")])
    property_value(platform, "IsZeroLantency", "False", Platform="Windows")
    plugin = sound(6, [])
    ET.SubElement(plugin.find("ChildrenList"), "SourcePlugin", Name="Wwise Sine")
    escaping = sound(7, [("SFX", r"..\outside.wav")])
    property_value(escaping, "IsStreamingEnabled", "True")
    correct = sound(8, [("SFX", r"area\example.wav")])
    property_value(correct, "IsStreamingEnabled", "True")
    property_value(correct, "IsZeroLantency", "True")
    # Duplicate object definitions cannot contribute a change.
    sound(9, [])
    sound(9, [])
    ET.ElementTree(unit_doc).write(directory / "Details.wwu", encoding="utf-8")

    for relative, seconds in [("Voices/Chinese(PRC)/dialog.wav", 2), ("Voices/English(US)/dialog.wav", 6),
                              ("SFX/area/example.wav", 5), ("SFX/short.wav", 4)]:
        path = tmp_path / "LocalizedAudio" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
            wav.writeframes(bytes(8000 * seconds))
    return project_file


def preview(project, ids, **options):
    tool = CheckStreamingTool()
    for method in ("_resolve_target_objects", "safe_call_waapi", "call_waapi", "begin_undo_group"):
        setattr(tool, method, Mock(side_effect=AssertionError("Offline preview touched WAAPI")))
    return tool.run({"target": {"mode": "ids", "ids": ids}, "behavior": {"backend": "wwu"},
                     "tool_params": {"project_file": str(project), **options}}, None)


def test_saved_wwu_plans_exact_threshold_multilingual_and_project_defaults(project):
    ids = [guid(n) for n in (101, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1)]
    result = preview(project, [*ids, guid(1).lower()])
    assert result.success and result.can_fix
    plan = result.plan
    assert plan["changes"] == [
        {"guid": guid(n), "property": name, "scope": "global", "old_value": False, "target_value": True}
        for n, name in [(1, "IsZeroLatency"), (2, "IsStreamingEnabled"), (2, "IsZeroLatency")]
    ]
    assert len(result.items) == 3
    rows = {row["guid"]: row for row in plan["coverage"]}
    assert len(rows) == len(plan["coverage"]) == len(ids)
    assert rows[guid(1)]["duration"] == 6
    assert rows[guid(1)]["path"] == r"\Actor-Mixer Hierarchy\Main\Actor\Details\Sound1"
    assert Path(rows[guid(1)]["work_unit"]).name == "Details.wwu"
    assert rows[guid(2)]["duration"] == 5
    assert rows[guid(3)]["status"] == "below_threshold"
    assert rows[guid(8)]["status"] == "correct"
    for n, expected in [(4, "source_unreadable"), (5, "platform_specific_property"),
                        (6, "plugin_source"), (7, "unsupported_relative_path"),
                        (9, "duplicate_object_definition"), (10, "object_not_found"),
                        (101, "explicit_sound_guid_required")]:
        assert rows[guid(n)]["status"] == "skipped"
        assert expected in rows[guid(n)]["reason"]
    assert preview(project, ids, check_zerolatency=False).plan["changes"] == [
        {"guid": guid(n), "property": "IsStreamingEnabled", "scope": "global", "old_value": False, "target_value": True}
        for n in (2, 5)
    ]


def test_missing_or_unsupported_defaults_never_become_false(project):
    doc = ET.parse(project)
    props = doc.find(".//SharedPropertyList[@ClassName='Sound']/PropertyList")
    props.remove(props.find("Property[@Name='IsZeroLantency']"))
    doc.write(project)
    result = preview(project, [guid(2)])
    assert result.plan["changes"] == []
    assert result.plan["coverage"][0]["reason"] == "unknown_property: IsZeroLatency"


def test_orphaned_nested_work_unit_and_wrong_wwu_schema(project):
    folder = project.parent / "Actor-Mixer Hierarchy"
    parent = ET.parse(folder / "Main.wwu")
    children = parent.find(".//ActorMixer/ChildrenList")
    children.remove(children.find("WorkUnit"))
    parent.write(folder / "Main.wwu")
    result = preview(project, [guid(2)])
    assert result.success and not result.plan["changes"]
    assert result.plan["coverage"][0]["reason"] == "unresolved_work_unit_reference"

    nested = ET.parse(folder / "Details.wwu")
    nested.getroot().set("SchemaVersion", "81")
    nested.write(folder / "Details.wwu")
    result = preview(project, [guid(2)])
    assert not result.success and "Unsupported Work Unit schema" in result.message


def test_unverified_local_property_never_falls_back_to_project_default(project):
    file = project.parent / "Actor-Mixer Hierarchy" / "Details.wwu"
    doc = ET.parse(file)
    prop = doc.find(f".//Sound[@ID='{guid(1)}']/PropertyList/Property[@Name='IsStreamingEnabled']")
    prop.remove(prop.find("ValueList"))
    prop.set("Value", "False")
    doc.write(file)
    result = preview(project, [guid(1)])
    assert result.success and not result.plan["changes"]
    assert result.plan["coverage"][0]["reason"] == "unsupported_property_value: IsStreamingEnabled"


@pytest.mark.parametrize("setting,value", [("SchemaVersion", "81"), ("WwiseVersion", "v2022.1.1")])
def test_wwu_rejects_unverified_project(project, setting, value):
    doc = ET.parse(project)
    doc.getroot().set(setting, value)
    doc.write(project)
    result = preview(project, [guid(2)])
    assert not result.success and "Unsupported Wwise project" in result.message


def test_offline_rejects_apply_and_non_guid_scopes_before_reading(project):
    tool = CheckStreamingTool()
    tool._resolve_target_objects = Mock(side_effect=AssertionError("WAAPI called"))
    params = {"behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": [guid(2)]},
              "tool_params": {"project_file": str(project)}}
    for invalid in [{"behavior": {"backend": "wwu", "apply_fix": True}},
                    {"behavior": {"backend": "wwu", "dry_run": False}},
                    {"behavior": {"backend": "other"}}, {"target": {"mode": "selection"}},
                    {"target": {"mode": "ids", "ids": ["bogus"]}}]:
        assert not tool.run({**params, **invalid}, None).success


def test_live_and_wwu_preview_the_same_sound_and_skip_failed_reads(project):
    ids = [guid(n) for n in (1, 2, 3, 4, 10)]
    saved = preview(project, ids)
    sounds = [{"id": i, "type": "Sound", "name": "Sound"} for i in ids[:-1]]
    tool = CheckStreamingTool()
    tool._resolve_target_objects = lambda target: sounds

    def read(uri, args):
        assert uri == "ak.wwise.core.object.get"
        sound_id = args["from"]["id"][0]
        n = ids.index(sound_id) + 1
        if "transform" not in args:
            return {"return": [{"id": sound_id, "@IsStreamingEnabled": n == 1, "@IsZeroLatency": False}]}
        base = project.parent / "LocalizedAudio"
        paths = {1: ["Voices/Chinese(PRC)/dialog.wav", "Voices/English(US)/dialog.wav"],
                 2: ["SFX/area/example.wav"], 3: ["SFX/short.wav"], 4: ["SFX/short.wav", "SFX/missing.wav"]}
        return {"return": [{"type": "AudioFileSource", "originalFilePath": str(base / path)} for path in paths[n]]}

    tool.safe_call_waapi = read
    live = tool.run({"target": {"mode": "ids", "ids": ids}}, SimpleNamespace())
    assert live.plan["scope"] == "current_platform"
    assert saved.plan["scope"] == "global"
    assert all(change["scope"] == "current_platform" for change in live.plan["changes"])
    assert all(change["scope"] == "global" for change in saved.plan["changes"])

    def logical_changes(plan):
        return [(row["guid"], row["property"], row["old_value"], row["target_value"]) for row in plan["changes"]]

    assert logical_changes(live.plan) == logical_changes(saved.plan)

    def coverage(plan):
        return [(row["guid"], row["status"], row["reason"], row["duration"]) for row in plan["coverage"]]
    assert coverage(live.plan) == coverage(saved.plan)
    tool.safe_call_waapi = lambda uri, args: None if "transform" not in args else read(uri, args)
    failed = tool.run({"target": {"mode": "ids", "ids": ids}}, None)
    assert not failed.plan["changes"] and failed.plan["coverage"][0]["reason"] == "object_read_failed"
    tool.safe_call_waapi = lambda uri, args: ({"return": [{"id": args["from"]["id"][0], "@IsStreamingEnabled": False}]}
                                             if "transform" not in args else read(uri, args))
    missing = tool.run({"target": {"mode": "ids", "ids": ids}}, None)
    assert not missing.plan["changes"] and "unknown_property" in missing.plan["coverage"][0]["reason"]


@pytest.mark.parametrize("response", [None, {}, {"return": None}])
def test_failed_target_queries_are_distinct_from_empty_results(response):
    tool = CheckStreamingTool()
    params = {"target": {"mode": "ids", "ids": [guid(1)]}}
    tool.safe_call_waapi = lambda uri, args: response
    failed = tool.run(params, None)
    assert not failed.success and "target_query_failed" in failed.message

    tool.safe_call_waapi = lambda uri, args: {"return": []}
    missing = tool.run(params, None)
    assert missing.success and missing.plan["coverage"][0]["reason"] == "object_not_found"

    tool._resolve_target_objects = lambda target: [{"id": guid(1), "name": "Music", "type": "WorkUnit"}]
    tool.safe_call_waapi = lambda uri, args: response
    incomplete = tool.run(params, None)
    assert incomplete.plan["coverage"][0]["guid"] == guid(1)
    assert incomplete.plan["coverage"][0]["reason"] == "descendants_query_failed"
    assert not incomplete.plan["changes"]
    tool.safe_call_waapi = lambda uri, args: {"return": []}
    empty = tool.run(params, None)
    assert empty.success and not empty.plan["coverage"] and not empty.plan["changes"]


@pytest.fixture
def disk_write(project, monkeypatch, tmp_path_factory):
    journal_root = tmp_path_factory.mktemp("streaming-journals")
    monkeypatch.setattr("watt.tools.check_streaming.transaction.get_user_data_dir", lambda: journal_root)
    monkeypatch.setattr(wwu_apply.authoring, "ensure_project_closed", lambda project: None)
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                                yes=True, dry_run=False))

    def apply(ids=None, plan_id=None, recover=False, **options):
        behavior = {"backend": "wwu", "apply_fix": True}
        params = {"behavior": behavior, "tool_params": {"project_file": str(project), **options}}
        if recover:
            behavior["recover"] = True
        if ids is not None:
            params["target"] = {"mode": "ids", "ids": ids}
        if plan_id is not None:
            behavior["plan_id"] = plan_id
        tool = CheckStreamingTool()
        tool.safe_call_waapi = Mock(side_effect=AssertionError("Offline writer touched WAAPI"))
        tool.call_waapi = Mock(side_effect=AssertionError("Offline writer touched WAAPI"))
        return tool.run(params, context)
    return apply


def test_wwu_approved_plan_writes_multiple_files_and_reads_back_every_change(project, disk_write):
    root_unit = project.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    tree = ET.parse(root_unit)
    sound = ET.SubElement(tree.find(".//ActorMixer/ChildrenList"), "Sound", Name="Sound2", ID=guid(25))
    source = ET.SubElement(ET.SubElement(sound, "ChildrenList"), "AudioFileSource")
    ET.SubElement(source, "Language").text = "SFX"
    ET.SubElement(source, "AudioFile").text = r"area\example.wav"
    tree.write(root_unit)
    ids = [guid(n) for n in (1, 2, 5, 8, 25)]
    plan = preview(project, ids).plan
    assert len(plan["plan_id"]) == 64
    assert not disk_write(ids).success
    # Changing the source of an unrelated Sound does not invalidate the approval.
    (project.parent / "LocalizedAudio/SFX/short.wav").write_bytes(b"out of scope")
    applied = disk_write(ids, plan["plan_id"])
    assert applied.success, applied.message
    assert not applied.can_fix and applied.plan["changes"] == plan["changes"]
    assert applied.plan["verification"] == {"changes_verified": 5, "remaining_changes": 0, "work_units_written": 2}
    saved = preview(project, ids).plan
    assert not saved["changes"] and saved["plan_id"] != plan["plan_id"]
    assert not disk_write(ids, plan["plan_id"]).success
    assert disk_write(ids, saved["plan_id"]).plan["verification"]["changes_verified"] == 0
    assert disk_write(recover=True).plan["recovery"]["status"] == "none"


@pytest.mark.parametrize("changed", ["project", "referencing_unit", "sound_unit", "wav", "options", "ids"])
def test_wwu_approval_binds_every_input(project, disk_write, changed):
    ids = [guid(1), guid(2)]
    approved = preview(project, ids).plan["plan_id"]
    folder = project.parent / "Actor-Mixer Hierarchy"
    paths = {"project": project, "referencing_unit": folder / "Main.wwu", "sound_unit": folder / "Details.wwu",
             "wav": project.parent / "LocalizedAudio/SFX/area/example.wav"}
    options = {}
    if changed in paths:
        path = paths[changed]
        with path.open("ab") as stream:
            stream.write(b" " if changed != "wav" else b"same duration, different bytes")
    elif changed == "ids":
        ids.append(guid(10))
    else:
        options["threshold"] = 4
    before = {p: p.read_bytes() for p in folder.glob("*.wwu")}
    result = disk_write(ids, approved, **options)
    assert not result.success and "stale" in result.message
    assert {p: p.read_bytes() for p in before} == before


def test_writer_rolls_back_when_semantic_readback_differs(project, disk_write, monkeypatch):
    ids = [guid(2)]
    approved = preview(project, ids).plan["plan_id"]
    unit = project.parent / "Actor-Mixer Hierarchy" / "Details.wwu"
    before = unit.read_bytes()
    read = wwu_apply.read_snapshot

    def inconsistent(*args):
        snapshot = read(*args)
        if unit.read_bytes() != before:
            snapshot.plan["coverage"][0]["properties"]["IsZeroLatency"] = False
        return snapshot

    monkeypatch.setattr(wwu_apply, "read_snapshot", inconsistent)
    result = disk_write(ids, approved)
    assert not result.success and "read-back" in result.message
    assert unit.read_bytes() == before



@pytest.mark.parametrize("schema,spelling", [("80", "IsZeroLantency"), ("103", "IsZeroLantency"),
                                              ("110", "IsZeroLatency"), ("123", "IsZeroLatency")])
def test_xml_spelling_changes_both_directions_at_2022(schema, spelling):
    from watt.tools.check_streaming.wwu import read_bool, EvidenceError
    from watt.tools.check_streaming.wwu_writer import patch_work_unit

    data = (f'<WwiseDocument SchemaVersion="{schema}"><ChildrenList>\n  <Sound ID="S">\n'
            '    <ReferenceList/>\n  </Sound>\n</ChildrenList></WwiseDocument>').encode()
    saved = patch_work_unit(data, {"S": ["IsZeroLatency"]})
    sound = ET.fromstring(saved).find(".//Sound")
    prop = sound.find("PropertyList/Property")
    assert prop.get("Name") == spelling
    assert read_bool(sound, "IsZeroLatency", schema)
    prop.set("Name", "IsZeroLantency" if spelling == "IsZeroLatency" else "IsZeroLatency")
    with pytest.raises(EvidenceError, match="unexpected_property_spelling"):
        read_bool(sound, "IsZeroLatency", schema)
