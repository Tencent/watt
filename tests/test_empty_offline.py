"""Saved empty-structure reports never grant deletion rights."""
import xml.etree.ElementTree as ET

import pytest

from watt.tools.check_empty_structures.tool import CheckEmptyStructuresTool
from watt.tools.wwu_index import ACTOR, BANKS, EVENTS
from watt.tools.wwu_request import validate_request
from .test_wwu_index import guid, unit, write_project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: tmp_path / "cache")
    path = write_project(tmp_path / "Game")
    root = path.parent
    doc = ET.parse(path)
    (root / BANKS).mkdir()
    ET.SubElement(doc.find(".//PhysicalFolderList"), "PhysicalFolder", Path=BANKS)
    ET.SubElement(doc.find(".//LanguageList"), "Language", Name="German")
    doc.write(path)
    actor = root / ACTOR / "Main.wwu"
    doc = ET.parse(actor)
    children = doc.find(".//WorkUnit/ChildrenList")
    for num, tag in enumerate(["ActorMixer", "Folder", "BlendContainer", "SwitchContainer",
                               "RandomSequenceContainer"], start=110):
        ET.SubElement(children, tag, ID=guid(num), Name=f"Leaf{num}")
    for num, language in [(120, "German"), (130, "SFX"), (140, None)]:
        group = ET.SubElement(children, "Folder", ID=guid(num), Name=f"Group{num}")
        sound = ET.SubElement(ET.SubElement(group, "ChildrenList"), "Sound", ID=guid(num + 1), Name="Sound")
        source = ET.SubElement(ET.SubElement(sound, "ChildrenList"),
                               "AudioFileSource" if language else "SourcePlugin", ID=guid(num + 2), Name="Cloud")
        if language:
            ET.SubElement(source, "Language").text = language
            ET.SubElement(source, "AudioFile").text = "Cloud.wav"
    doc.write(actor)

    events = root / EVENTS / "Main.wwu"
    doc = ET.parse(events)
    children = doc.find(".//WorkUnit/ChildrenList")
    doc.find(".//ObjectRef").set("ID", guid(110))
    ET.SubElement(ET.SubElement(doc.find(".//Action"), "PropertyList"), "Property", Name="ActionType", Value="1")
    for num, target, owner in [(210, None, None), (220, 900, 100), (230, 901, 902), (240, 110, 100),
                               (250, None, 0), (260, 111, 103)]:
        event = ET.SubElement(children, "Event", ID=guid(num), Name=f"Event{num}")
        if owner is None:
            continue
        action = ET.SubElement(ET.SubElement(event, "ChildrenList"), "Action", ID=guid(num + 1), Name="")
        ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType",
                      Value="1" if target else "3")
        if target:
            ref = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
            ET.SubElement(ref, "ObjectRef", ID=guid(target), WorkUnitID=guid(owner))
    doc.write(events)
    bank, children = unit(400, "Bank", "SoundBanks")
    b = ET.SubElement(children, "SoundBank", ID=guid(401), Name="Bank")
    ET.SubElement(ET.SubElement(b, "ObjectInclusionList"), "ObjectRef",
                  ID=guid(210), WorkUnitID=guid(200), Filter="7", Origin="Manual")
    bank.write(root / BANKS / "Bank.wwu")
    return path


def _params(project, ids=None, **options):
    return {
        "behavior": {"backend": "wwu", "apply_fix": False},
        "target": {"mode": "ids", "ids": [guid(n) for n in ids]} if ids is not None else {"mode": "project"},
        "tool_params": {"project_file": str(project), **options},
    }


def _review(params):
    tool = CheckEmptyStructuresTool()
    tool.safe_call_waapi = lambda *a, **kw: pytest.fail("WAAPI called from WWU review")
    tool._execute_cleanup = lambda *a, **kw: pytest.fail("WWU review attempted a write")
    return tool.run(params, None)


def _rows(result):
    assert result.success, result.message
    assert not result.can_fix and result.plan["read_only"]
    assert result.plan["eligible_count"] == 0 and result.plan["changes"] == []
    return {r["guid"]: r for r in result.plan["candidates"]}


def test_read_only_report_preserves_reference_identity_and_unknowns(project):
    before = {p: p.read_bytes() for p in project.parent.rglob("*") if p.is_file()}
    result = _review(_params(project))
    rows = _rows(result)
    assert before == {p: p.read_bytes() for p in project.parent.rglob("*") if p.is_file()}
    summary = result.plan["summary"]
    assert summary["leaf_structures"] == 5
    assert summary["action_referenced_leaves"] == 2
    assert summary["incoming_leaf_actions"] == 3
    assert summary["action_counts"] == {"valid": 2, "no_target": 1, "dangling": 1, "unknown": 2}
    assert summary["unverified_event_count"] == 2
    assert rows[guid(110)]["status"] == "protected"
    assert [(e["source"], e["event_id"], e["work_unit_id"]) for e in rows[guid(110)]["incoming"]] == [
        (guid(202), guid(201), guid(100)), (guid(241), guid(240), guid(100))]
    assert rows[guid(111)]["status"] == "unverified"
    assert rows[guid(112)]["status"] == "review_only"
    assert rows[guid(210)]["reason"] == "incoming_reference: inclusion"
    assert rows[guid(220)]["reason"] == "contains_action"
    assert not {guid(230), guid(250), guid(260)} & rows.keys()
    assert {r["reason"] for r in result.plan["coverage"]} == {
        "missing_target", "unknown_work_unit", "wrong_work_unit"}
    assert rows[guid(101)]["reason"] == rows[guid(120)]["reason"] == "contains_sound"
    assert guid(130) not in rows and guid(140) not in rows
    assert not any(issue.verification in ("planned", "verified") for issue in result.items)


def test_scopes_are_strict_and_nested_units_are_followed(project):
    rows = _rows(_review(_params(project, [101, 103, 110], include_work_units=True)))
    assert set(rows) == {guid(101), guid(103), guid(110)}
    assert rows[guid(103)]["reason"] == "work_unit"
    assert len(rows[guid(110)]["incoming"]) == 2  # inbound references outside scope
    assert not _rows(_review(_params(project, [101, 120], exclude_voice=False, require_source=False)))
    assert not _rows(_review(_params(project, [220], require_valid_action_target=False)))
    assert not _review(_params(project, [101, 999])).success
    assert not _review(_params(project, [201], check_empty_events=False)).success
    assert not _review(_params(project, [102])).success
    assert not _review(_params(project, [101], event_scope="project")).success
    assert not _review(_params(project, structure_scope="selection")).success


def test_wwu_explicit_ids_are_independent_of_saved_live_scope(project):
    tool = CheckEmptyStructuresTool()
    tool.apply_params_snapshot({"structure_scope": "project", "event_scope": "project"})
    assert set(_rows(tool.run(_params(project, [110]), None))) == {guid(110)}


def test_file_presence_and_work_unit_links_refresh(project):
    params = _params(project, [130, 140], require_existing_file=True)
    assert set(_rows(_review(params))) == {guid(130)}
    wav = project.parent / "Originals/SFX/Cloud.wav"
    wav.parent.mkdir(parents=True)
    wav.write_bytes(b"present")
    assert not _rows(_review(params))
    (project.parent / ACTOR / "Nested.wwu").unlink()
    row = _rows(_review(_params(project, [101])))[guid(101)]
    assert row["status"] == "unverified" and row["reason"] == "missing_nested_unit"
    assert not row["leaf_structure"]


def test_project_target_requires_deliberate_read_only_opt_in(project):
    params = _params(project)
    assert not validate_request(params, can_write=False)[0]
    assert not validate_request(params, can_write=True, allow_project=True)[0]
    assert validate_request(params, can_write=False, allow_project=True)[0]
    caps = CheckEmptyStructuresTool().get_cli_capabilities()
    assert caps["supported_backends"] == ["waapi", "wwu"] and not caps["wwu_can_fix"]
    for target in [{}, {"mode": "selection"}, {"mode": "paths"}, {"mode": "project", "root": "x"},
                   {"mode": "ids", "ids": []}, {"mode": "ids", "ids": [guid(110)], "root": "x"}]:
        assert not _review({**params, "target": target}).success
    for behavior in [{"apply_fix": True}, {"recover": True}, {"selected_ids": []}, {"dry_run": False},
                     {"plan_id": "a" * 64}, {"live_plan_id": "a" * 64}]:
        assert not _review({**params, "behavior": {"backend": "wwu", **behavior}}).success
    assert not _review({**params, "behavior": {"backend": "waapi"}}).success
