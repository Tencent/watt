"""Event scope resolution uses project-declared WWUs without opening Authoring."""
from contextlib import closing
from uuid import UUID
import wave
import xml.etree.ElementTree as ET

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.check_streaming.event_wwu import read_event_scope


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


def unit(folder, section, name, number, owner=None):
    doc = ET.Element("WwiseDocument", Type="WorkUnit", SchemaVersion="80", ID=guid(number))
    node = ET.SubElement(ET.SubElement(doc, section), "WorkUnit", Name=name, ID=guid(number),
                         PersistMode="Nested" if owner else "Standalone")
    if owner:
        doc.set("RootDocumentID", guid(owner))
        node.set("OwnerID", guid(owner))
    return folder / (name + ".wwu"), doc, ET.SubElement(node, "ChildrenList")


def action(event, number, target, kind=None, work_unit=100):
    node = ET.SubElement(event, "Action", Name="", ID=guid(number))
    if kind is not None:
        ET.SubElement(ET.SubElement(node, "PropertyList"), "Property",
                      Name="ActionType", Type="int16", Value=str(kind))
    if target is not None:
        ref = ET.SubElement(ET.SubElement(node, "ReferenceList"), "Reference", Name="Target")
        ET.SubElement(ref, "ObjectRef", ID=guid(target), WorkUnitID=guid(work_unit), Name="OldName" if target else "")


@pytest.fixture
def scope(tmp_path):
    project_file = tmp_path / "Game.wproj"
    root = ET.Element("WwiseDocument", Type="Project", WwiseVersion="v2017.1.9", SchemaVersion="80")
    project = ET.SubElement(ET.SubElement(root, "ProjectInfo"), "Project")
    ET.SubElement(ET.SubElement(project, "LanguageList"), "Language", Name="SFX")
    folders = ET.SubElement(project, "PhysicalFolderList")
    actor, events = tmp_path / "Actor-Mixer Hierarchy", tmp_path / "Events"
    for folder in (actor, events):
        folder.mkdir()
        ET.SubElement(folders, "PhysicalFolder", Path=folder.name)
    ET.ElementTree(root).write(project_file)

    path, doc, children = unit(actor, "AudioObjects", "Main", 100)
    container = ET.SubElement(children, "RandomSequenceContainer", Name="Group", ID=guid(101))
    sounds = ET.SubElement(container, "ChildrenList")
    ET.SubElement(sounds, "Sound", Name="First", ID=guid(102))
    ET.SubElement(sounds, "Sound", Name="Second", ID=guid(103))
    ET.SubElement(children, "Sound", Name="StopOnly", ID=guid(104))
    ET.SubElement(children, "WorkUnit", ID=guid(105), Name="Nested", PersistMode="Reference")
    ET.ElementTree(doc).write(path)
    path, doc, children = unit(actor, "AudioObjects", "Nested", 105, owner=100)
    ET.SubElement(children, "Sound", Name="Third", ID=guid(106))
    ET.ElementTree(doc).write(path)

    path, doc, children = unit(events, "Events", "Main", 200)
    folder = ET.SubElement(children, "Folder", Name="Scope", ID=guid(201))
    event = ET.SubElement(ET.SubElement(folder, "ChildrenList"), "Event", Name="Play", ID=guid(202))
    actions = ET.SubElement(event, "ChildrenList")
    action(actions, 301, 101, 1)
    action(actions, 302, 102, 1)
    action(actions, 303, 104, 2)
    action(actions, 304, 999, 1)
    action(actions, 305, None, 3)
    ET.SubElement(children, "WorkUnit", ID=guid(203), Name="Nested", PersistMode="Reference")
    ET.ElementTree(doc).write(path)
    path, doc, children = unit(events, "Events", "Nested", 203, owner=200)
    event = ET.SubElement(children, "Event", Name="Other", ID=guid(204))
    actions = ET.SubElement(event, "ChildrenList")
    action(actions, 306, 100, 1)
    action(actions, 307, 104, 1, work_unit=105)
    ET.ElementTree(doc).write(path)
    return project_file


def scan(project, *numbers, actions="all"):
    return read_event_scope(project, [guid(n) for n in numbers], actions, lambda: False)


def test_cli_event_preview_uses_wav_and_rejects_writes_even_with_permissions(scope, monkeypatch):
    audio = scope.parent / "Originals" / "SFX" / "first.wav"
    audio.parent.mkdir(parents=True)
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(5 * 8000))
    actor = scope.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    doc = ET.parse(actor)
    sound = doc.find(f".//Sound[@ID='{guid(102)}']")
    prop = ET.SubElement(ET.SubElement(sound, "PropertyList"), "Property", Name="IsStreamingEnabled", Type="bool")
    ET.SubElement(ET.SubElement(prop, "ValueList"), "Value").text = "False"
    source = ET.SubElement(ET.SubElement(sound, "ChildrenList"), "AudioFileSource")
    ET.SubElement(source, "Language").text = "SFX"
    ET.SubElement(source, "AudioFile").text = audio.name
    doc.write(actor)

    before = {path: path.read_bytes() for path in scope.parent.rglob("*.wwu")}
    policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    with closing(AgentRuntime(artifact_dir=scope.parent / "artifacts", permission_policy=policy)) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", lambda: pytest.fail("WWU mode tried to connect to WAAPI"))
        runner = HeadlessToolRunner(runtime)
        params = {
            "target": {"mode": "ids", "ids": [guid(201)]},
            "behavior": {"backend": "wwu"},
            "tool_params": {"project_file": str(scope), "event_actions": "play", "check_zerolatency": False},
        }
        data = runner.run_tool("check_streaming", params,
                               acquire_waapi_lock=lambda: pytest.fail("WWU mode requested the WAAPI lock"))
        assert data["success"] and data["dry_run"] and not data["summary"]["fix_available"]
        plan = data["plan"]
        assert plan["read_only"] is True and "plan_id" not in plan
        report = plan["event_scope"]
        assert report["filter"] == "play"
        assert report["event_count"] == 1 and report["action_count"] == 3
        assert report["unique_target_count"] == 3 and report["sound_count"] == 2
        assert [ref["status"] for ref in report["references"]] == ["valid", "valid", "dangling"]
        assert [(row["guid"], row["status"]) for row in plan["coverage"]] == [
            (guid(102), "needs_fix"), (guid(103), "skipped"),
        ]
        assert plan["coverage"][0]["duration"] == 5
        assert [(change["guid"], change["property"]) for change in plan["changes"]] == [
            (guid(102), "IsStreamingEnabled"),
        ]

        for request in ({"apply_fix": True, "plan_id": "a" * 64}, {"recover": True, "apply_fix": True}):
            with pytest.raises(AgentError) as error:
                runner.run_tool("check_streaming", {**params, "behavior": {"backend": "wwu", **request}})
            assert error.value.code == "PARAM_ERROR" and "read-only" in error.value.message
    assert {path: path.read_bytes() for path in scope.parent.rglob("*.wwu")} == before


def test_event_and_folder_overlap_preserves_all_actions_and_deduplicates_sounds(scope):
    ids, report = scan(scope, 201, 202, 201)
    assert ids == [guid(102), guid(103), guid(104)]
    assert report["event_count"] == 1 and report["action_count"] == 5
    assert report["unique_target_count"] == 4 and report["sound_count"] == 3
    rows = report["references"]
    assert [row["status"] for row in rows] == ["valid", "valid", "valid", "dangling", "no_target"]
    assert rows[0]["target_name"] == "Group" and rows[0]["action_type"] == 1
    assert rows[0]["sound_ids"] == [guid(102), guid(103)]
    assert rows[3]["target_id"] == guid(999) and rows[3]["reason"] == "target_not_found"
    ids, report = scan(scope, 202, actions="play")
    assert ids == [guid(102), guid(103)]
    assert [row["action_id"] for row in report["references"]] == [guid(n) for n in (301, 302, 304)]


def test_only_global_actions_allow_absent_and_zero_targets(scope):
    path = scope.parent / "Events" / "Main.wwu"
    doc = ET.parse(path)
    actions = doc.find(".//Event/ChildrenList")
    action(actions, 310, None, 2)
    action(actions, 311, 0, 1)
    action(actions, 312, 0, 3)
    action(actions, 313, 106, 3)
    doc.write(path)
    ids, report = scan(scope, 201)
    assert ids == [guid(102), guid(103), guid(104)]
    assert [(row["status"], row["reason"], row["target_id"]) for row in report["references"][-4:]] == [
        ("unknown", "target_id_unavailable", ""),
        ("unknown", "target_id_unavailable", ""),
        ("no_target", "no_explicit_target", ""),
        ("unknown", "unexpected_global_target", ""),
    ]


@pytest.mark.parametrize("kind", [None, 0])
def test_absent_or_zero_action_type_is_never_assumed_to_be_play(scope, kind):
    path = scope.parent / "Events" / "Main.wwu"
    doc = ET.parse(path)
    action(doc.find(".//Event/ChildrenList"), 310, 106, kind, work_unit=105)
    doc.write(path)
    with pytest.raises(ValueError, match="ActionType unavailable"):
        scan(scope, 201, actions="play")
    ids, report = scan(scope, 201)
    row = report["references"][-1]
    assert row["status"] == "unknown" and row["reason"] == "unknown_action_type"
    assert row["target_id"] == guid(106) and guid(106) not in ids


def test_nested_event_and_actor_units_are_traversed_by_ownership(scope):
    ids, report = scan(scope, 200, 204)
    assert ids == [guid(n) for n in (102, 103, 104, 106)]
    assert report["event_count"] == 2 and report["action_count"] == 7
    rows = {row["action_id"]: row for row in report["references"]}
    assert rows[guid(307)]["status"] == "unknown"
    assert rows[guid(307)]["reason"] == "target_work_unit_mismatch"


def test_unresolved_nested_work_unit_never_yields_a_partial_sound_list(scope):
    (scope.parent / "Actor-Mixer Hierarchy" / "Nested.wwu").unlink()
    ids, report = scan(scope, 204)
    assert ids == []
    assert report["references"][0]["status"] == "unknown"
    assert "missing_nested_work_unit" in report["references"][0]["reason"]
    (scope.parent / "Events" / "Nested.wwu").unlink()
    with pytest.raises(ValueError, match="missing_nested_work_unit"):
        scan(scope, 200)


def test_invalid_scope_and_cancel_are_explicit(scope):
    with pytest.raises(InterruptedError):
        read_event_scope(scope, [guid(201)], "all", lambda: True)
    with pytest.raises(ValueError, match="Missing or ambiguous"):
        scan(scope, 900)
    doc = ET.parse(scope)
    doc.getroot().set("SchemaVersion", "81")
    doc.write(scope)
    with pytest.raises(ValueError, match="Unsupported Wwise project"):
        scan(scope, 200)


def test_ambiguous_action_type_and_duplicate_definitions_never_invent_matches(scope):
    events_file = scope.parent / "Events" / "Main.wwu"
    doc = ET.parse(events_file)
    action_type = doc.find(f".//Action[@ID='{guid(302)}']/PropertyList/Property[@Name='ActionType']")
    action_type.set("Value", "unknown")
    doc.write(events_file)
    with pytest.raises(ValueError, match="ActionType unavailable"):
        scan(scope, 201, actions="play")
    _, report = scan(scope, 201)
    assert report["references"][1]["reason"] == "unknown_action_type"

    actor_file = scope.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    actors = ET.parse(actor_file)
    ET.SubElement(actors.find(".//WorkUnit/ChildrenList"), "Sound", ID=guid(104))
    actors.write(actor_file)
    ids, report = scan(scope, 201)
    assert guid(104) not in ids
    assert report["references"][2]["reason"] == "duplicate_object_definition"

    ET.SubElement(doc.find(".//Folder/ChildrenList"), "Event", ID=guid(202))
    doc.write(events_file)
    with pytest.raises(ValueError, match="ambiguous Event"):
        scan(scope, 201)
