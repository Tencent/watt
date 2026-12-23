"""Reference previews select explicit roots, preserve external links and distinguish inherited data."""
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.wwu_index import ACTOR, EVENTS, BANKS, MIXER
from .test_wwu_index import guid, unit
from .test_check_streaming_wwu import property_value


def _ref(obj, role, target, work_unit):
    role = ET.SubElement(ET.SubElement(obj, "ReferenceList"), "Reference", Name=role)
    return ET.SubElement(role, "ObjectRef", ID=guid(target), WorkUnitID=guid(work_unit))


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: tmp_path / "cache")
    root = tmp_path / "example"
    doc = ET.Element("WwiseDocument", Type="Project", SchemaVersion="80", WwiseVersion="v2017.1.9")
    project = ET.SubElement(ET.SubElement(doc, "ProjectInfo"), "Project", Name="Test", ID=guid(1))
    ET.SubElement(ET.SubElement(project, "LanguageList"), "Language", Name="SFX")
    folders = ET.SubElement(project, "PhysicalFolderList")
    for name in (ACTOR, BANKS, EVENTS, MIXER):
        (root / name).mkdir(parents=True)
        ET.SubElement(folders, "PhysicalFolder", Path=name)
    defaults = ET.SubElement(project, "SharedValues")
    for tag in ("Sound", "ActorMixer"):
        property_value(ET.SubElement(defaults, "SharedPropertyList", ClassName=tag), "OverrideOutput", "False")
    path = root / "Test.wproj"
    ET.ElementTree(doc).write(path)
    actor, mix = unit(100, "Main")
    event, evt = unit(200, "Main", "Events")
    bank, bnk = unit(300, "Main", "SoundBanks")
    mixer, buses = unit(400, "Main", "Busses")
    ET.SubElement(buses, "Bus", ID=guid(401), Name="Dialogue")
    ET.SubElement(buses, "Bus", ID=guid(402), Name="Unused")
    ET.SubElement(mix, "ActorMixer", ID=guid(120), Name="Destination")
    folder = ET.SubElement(evt, "Folder", ID=guid(201), Name="Shared")
    evs = ET.SubElement(folder, "ChildrenList")
    for n, role in enumerate(("A", "B")):
        owner = ET.SubElement(mix, "ActorMixer", ID=guid(101+n), Name="Voice_" + role)
        _ref(owner, "OutputBus", 401, 400).set("Name", "Dialogue")
        sound = ET.SubElement(ET.SubElement(owner, "ChildrenList"), "Sound",
                              ID=guid(111+n), Name=f"Voice_{role}_01")
        _ref(sound, "OutputBus", 402, 400).set("Name", "Unused")
        if n:
            property_value(sound, "IsZeroLantency", "False")
        source = ET.SubElement(ET.SubElement(sound, "ChildrenList"), "AudioFileSource",
                               ID=guid(121+n), Name="Shared")
        ET.SubElement(source, "Language").text = "SFX"
        ET.SubElement(source, "AudioFile").text = "Shared.wav"
        ET.SubElement(ET.SubElement(sound, "ActiveSourceList"), "ActiveSource",
                      ID=guid(121+n), Name="Shared", Platform="Linked")
        ev = ET.SubElement(evs, "Event", ID=guid(210+n), Name=f"Play_Voice_{role}_01")
        action = ET.SubElement(ET.SubElement(ev, "ChildrenList"), "Action", ID=guid(220+n), Name="")
        ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType",
                      Type="int16", Value="1")
        _ref(action, "Target", 111+n, 100)
    for n, target in ((301, 201), (302, 210)):
        sb = ET.SubElement(bnk, "SoundBank", ID=guid(n), Name=f"Bank_{n}")
        ET.SubElement(ET.SubElement(sb, "ObjectInclusionList"), "ObjectRef", ID=guid(target),
                      WorkUnitID=guid(200), Filter="7", Origin="Manual")
    for hierarchy, tree in zip((ACTOR, EVENTS, BANKS, MIXER), (actor, event, bank, mixer)):
        tree.write(root / hierarchy / "Main.wwu")
    return path


def params(path, *roots, **options):
    return {"target": {"mode": "ids", "ids": [guid(n) for n in roots]},
            "behavior": {"backend": "wwu"},
            "tool_params": {"project_file": str(path), **options}}


def run(request):
    tool = SmartReferenceCopyTool()
    for name in ("call_waapi", "safe_call_waapi", "_execute_copy", "_resolve_cli_source_objects"):
        setattr(tool, name, Mock(side_effect=AssertionError(name)))
    return tool.run(request, None)


def test_reference_direction_explicit_coverage_and_no_files_written(sample):
    def snapshot():
        return {p: p.read_bytes() for p in sample.parent.rglob("*") if p.is_file()}
    before = snapshot()
    result = run(params(sample, 101))
    plan = result.plan
    assert result.success and not result.can_fix and plan["read_only"] and "plan_id" not in plan
    assert {r["guid"] for r in result.items} == {guid(n) for n in (101, 111, 121, 210, 220, 302)}
    assert {m["via"]: m["selected"] for m in plan["bank_matches"]} == {"direct": True, "folder": False}
    assert plan["summary"]["references"] == {"remap": 3, "shared": 2}
    shared = [e for e in plan["references"] if e["disposition"] == "shared"]
    assert {e["target"] for e in shared} == {guid(401), guid(402)}
    assert all(e["target_path"].startswith(r"\Master-Mixer Hierarchy") for e in shared)
    assert result.row_func(result.items[0])[1] == result.items[0]["guid"]
    partial = run(params(sample, 101, bank_scope="folders"))
    assert not partial.success and partial.plan["issues"][0]["reason"] == "partial_folder"
    assert partial.plan["summary"]["events"] == 1
    full = run(params(sample, 101, 102, bank_scope="folders"))
    assert full.success and full.plan["summary"]["events"] == 2
    assert full.plan["summary"]["banks"] == 2
    assert snapshot() == before


def test_explicit_event_and_bank_lists_override_reverse_links(sample):
    full = run(params(sample, 101, event_scope_ids=[guid(201)], bank_scope_ids=[guid(301)],
                      search="Voice", replace="New",
                      actor_parent_path=r"\Actor-Mixer Hierarchy\Main\Destination"))
    assert full.success and full.plan["summary"]["targets"] == 1
    assert full.plan["summary"]["events"] == 2 and full.plan["summary"]["banks"] == 1
    assert full.plan["summary"]["sounds"] == 1 and len(full.plan["coverage"]) == 3
    assert {r["guid"] for r in full.items if r["type"] == "SoundBank"} == {guid(301)}
    assert any(e["target"] == guid(112) and e["disposition"] == "shared" for e in full.plan["references"])
    row = next(item for item in full.items if item["guid"] == guid(111))
    assert row["target_path"] == r"\Actor-Mixer Hierarchy\Main\Destination\New_A\New_A_01"
    partial = run(params(sample, 101, bank_scope_ids=[guid(301), guid(999)]))
    assert not partial.success and not partial.items
    assert partial.plan["coverage"][-1]["status"] == "unverified"


@pytest.mark.parametrize(("root", "events", "banks", "sounds"), [(301, 2, 1, 2), (210, 1, 1, 1), (201, 2, 2, 2)])
def test_single_category_expands_forward_and_does_not_copy_peer_banks(sample, root, events, banks, sounds):
    result = run(params(sample, root))
    assert result.success
    stats = result.plan["summary"]
    assert (stats["events"], stats["banks"], stats["sounds"]) == (events, banks, sounds)


def test_bank_exclusions_preserved_and_partial_filters_never_expand(sample):
    path = sample.parent / BANKS / "Main.wwu"
    doc = ET.parse(path)
    parent = ET.SubElement(doc.find(".//SoundBank"), "ObjectExclusionList")
    ET.SubElement(parent, "ObjectRef", ID=guid(211), WorkUnitID=guid(200))
    doc.write(path)
    result = run(params(sample, 301))
    assert result.success and result.plan["summary"]["events"] == 1
    assert any(e["kind"] == "exclusion" and e["target"] == guid(211) for e in result.plan["references"])
    doc.find(".//ObjectInclusionList/ObjectRef").set("Filter", "4")
    doc.write(path)
    unsupported = run(params(sample, 301))
    assert not unsupported.success and unsupported.plan["summary"]["sounds"] == 0
    assert any(e["filter"] == 4 and e["reason"] == "unsupported_inclusion" for e in unsupported.plan["references"])


def test_analyze_reports_missing_settings_pattern_variation_and_actual_inheritance(sample):
    result = run(params(sample, 101, 102, mode="analyze"))
    assert result.success
    template = result.plan["template"]
    assert template["sample_count"] == 2 and template["policy"] == "observations_only"
    sound = template["roles"]["Sound"]
    assert sound["naming"][0]["pattern"] == "Voice_{token}_01"
    assert "properties.IsZeroLantency" in sound["differences"]
    values = sound["properties"]["IsZeroLantency"]
    assert len(values) == 2 and values[0]["value"] is None and values[1]["sources"] == [guid(112)]
    assert sound["references"]["OutputBus"][0]["value"][0]["name"] == "Unused"
    route, = sound["inheritance"]["output_bus"]
    assert route["count"] == 2 and route["value"]["inherited"] and route["value"]["name"] == "Dialogue"


def test_missing_and_misdirected_actions_are_not_reported_as_external_shares(sample):
    path = sample.parent / EVENTS / "Main.wwu"
    doc = ET.parse(path)
    first, second = doc.findall(".//Reference/ObjectRef")
    first.set("WorkUnitID", guid(499))
    second.set("ID", guid(998))
    doc.write(path)
    result = run(params(sample, 201))
    assert not result.success
    assert {e["disposition"] for e in result.plan["references"] if e["kind"] == "action"} == {
        "conflict", "unverified"
    }


@pytest.mark.parametrize("options", [
    {"bank_scope": "all"}, {"mode": "apply"}, {"execute_copy": False}, {"extra": 1},
    {"actor_parent_path": "wrong"}, {"replace": "invalid/path", "search": "a"},
    {"search": None}, {"event_scope_ids": []}, {"bank_scope_ids": [guid(3), guid(3).strip("{}")]},
    {"event_scope_ids": ["wrong"]}, {"bank_scope_ids": [guid(301)], "bank_scope": "folders"},
])
def test_unknown_or_unsafe_options_never_fall_through_to_online(sample, options):
    assert not run(params(sample, 101, **options)).success


@pytest.mark.parametrize("behavior", [
    {"live_plan_id": "a"*64}, {"apply_fix": True}, {"dry_run": False}, {"recover": False},
    {"plan_id": "a"*64}, {"selected_ids": [guid(111)]},
])
def test_mutation_and_online_flags_are_rejected(sample, behavior):
    request = params(sample, 101)
    request["behavior"].update(behavior)
    assert not run(request).success


def test_conflicting_roots_names_and_destinations(sample):
    for request in (params(sample, 101, 210), params(sample, 999), params(sample, 101, 101),
                    params(sample, 101, event_scope_ids=[guid(301)]), params(sample, 301, bank_scope_ids=[guid(301)])):
        assert not run(request).success
    destination = r"\Actor-Mixer Hierarchy\Main"
    for path in (destination, destination + r"\Missing", destination + r"\Voice_A"):
        result = run(params(sample, 101, actor_parent_path=path))
        assert not result.success and result.plan["summary"]["conflicts"] > 0


def test_event_global_name_guard_and_redirect_preview(sample):
    p = r"\Events\Main"
    duplicate = run(params(sample, 101, event_parent_path=p))
    assert not duplicate.success and duplicate.plan["issues"][0]["reason"] == "global_name_collision"
    preview = run(params(sample, 101, event_parent_path=p, search="Voice", replace="Other"))
    assert preview.success
    inclusion, = [edge for edge in preview.plan["references"] if edge["kind"] == "inclusion"]
    assert inclusion["proposed_target_path"] == p + r"\Play_Other_A_01"
