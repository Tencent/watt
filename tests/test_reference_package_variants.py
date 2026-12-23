"""Conservative, evidence-backed generation of random SFX recording packages."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from watt.tools.smart_reference_copy.package import snapshot
from watt.tools.smart_reference_copy.voice_template import instantiate
from . import test_reference_package as reference_package_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_smart_reference_offline import ACTOR, EVENTS, BANKS, guid, run
from .test_wwu_index import migrate_container_layout

commit = reference_package_fixtures.commit
sample = smart_reference_offline_fixtures.sample
voice = reference_package_fixtures.voice


def edit(request, **options):
    path = Path(request["tool_params"]["manifest_file"])
    data = json.loads(path.read_text(encoding="utf8"))
    spec = data["packages"][0]
    spec.update(options)
    if "reuse_bank" in spec:
        spec.pop("target_dir", None)
    path.write_text(json.dumps(data), encoding="utf8")
    return spec


@pytest.fixture
def random_voice(voice):
    root = Path(voice["tool_params"]["project_file"]).parent
    am = root / ACTOR / "Main.wwu"
    tree = ET.parse(am)
    children = tree.find(f".//ActorMixer[@ID='{guid(101)}']/ChildrenList")
    original = children[0]
    children.remove(original)
    container = ET.SubElement(children, "RandomSequenceContainer", ID=guid(130), Name="Random", ShortID="700")
    props = ET.SubElement(container, "PropertyList")
    ET.SubElement(props, "Property", Name="RandomOrSequence", Type="int16", Value="1")
    ET.SubElement(props, "Property", Name="Volume", Type="Real64", Value="-6")
    sounds = ET.SubElement(container, "ChildrenList")
    sounds.append(original)
    other = deepcopy(original)
    other.attrib.update(ID=guid(113), Name="Voice_A_02")
    source = other.find("ChildrenList/AudioFileSource")
    source.attrib.update(ID=guid(123), Name="Another", ShortID="5003")
    source.find("AudioFile").text = "Another.wav"
    ET.SubElement(ET.SubElement(source, "ConvertedFileIDList"), "File", ID="6100")
    other.find("ActiveSourceList/ActiveSource").attrib.update(ID=guid(123), Name="Another")
    sounds.append(other)
    tree.write(am)
    evt = root / EVENTS / "Main.wwu"
    tree = ET.parse(evt)
    tree.find(".//Event//ObjectRef").attrib.update(ID=guid(130), Name="Random")
    tree.write(evt)
    spec = edit(voice, template_container=guid(130))
    audio = spec["sounds"][0]["wav"]
    items = [{"name": label, "wav": audio, "group": group} for label, group in (
        ("First", "Blue"), ("Second", "Red"), ("Third", "Blue"), ("Fourth", "Red"))]
    edit(voice, sounds=items)
    return voice, root, items


def child_plays(root):
    evt = root / EVENTS / "Main.wwu"
    tree = ET.parse(evt)
    events = tree.find(".//Folder/ChildrenList")
    events[0].find(".//ObjectRef").attrib.update(ID=guid(111), Name="Voice_A_01")
    events[1].find(".//ObjectRef").attrib.update(ID=guid(113), Name="Voice_A_02")
    tree.write(evt)


@pytest.mark.parametrize("per_sound", [False, True])
def test_nonadjacent_recordings_form_groups_and_verified_play_targets(random_voice, commit, per_sound):
    request, root, items = random_voice
    if per_sound:
        child_plays(root)
        items[0]["event"] = "FirstPlay"
        edit(request, event_policy="per_sound", sounds=items)
    else:
        # In real schema-80 projects the mode can come from the shared defaults.
        path = root / ACTOR / "Main.wwu"
        tree = ET.parse(path)
        props = tree.find(".//RandomSequenceContainer/PropertyList")
        props.remove(props.find("Property[@Name='RandomOrSequence']"))
        tree.write(path)
        project = Path(request["tool_params"]["project_file"])
        tree = ET.parse(project)
        owner = ET.SubElement(tree.find(".//SharedValues"), "SharedPropertyList", ClassName="RandomSequenceContainer")
        prop = ET.SubElement(ET.SubElement(owner, "PropertyList"), "Property", Name="RandomOrSequence", Type="int16")
        ET.SubElement(ET.SubElement(prop, "ValueList"), "Value").text = "1"
        tree.write(project)
        items[1]["event"] = items[3]["event"] = "RedPlay"
        edit(request, sounds=items)

    preview = run(request)
    assert preview.success, preview.message
    assert preview.plan["summary"]["new_wavs"] == 4
    assert preview.plan["plan_id"] == snapshot(request, lambda: False).plan["plan_id"]
    unit = root / ACTOR / "Dialog.wwu"
    assert not unit.exists()
    result = commit(request, preview.plan)
    assert result.success, result.message
    assert result.plan["verification"]["media_verified"] == 4
    actor = ET.parse(unit)
    groups = actor.findall(".//RandomSequenceContainer")
    assert [g.get("Name") for g in groups] == ["Blue", "Red"]
    assert [[s.get("Name") for s in g.findall("ChildrenList/Sound")] for g in groups] == [
        ["First", "Third"], ["Second", "Fourth"]]
    assert all(g.find("PropertyList/Property[@Name='Volume']").get("Value") == "-6" for g in groups)
    assert not actor.findall(".//ConvertedFileIDList")
    short_ids = [n.get("ShortID") for n in actor.iter() if n.get("ShortID")]
    assert len(short_ids) == len(set(short_ids)) == 11
    assert not set(short_ids).intersection({"700", "5000", "5003", "6100"})
    for sound in actor.iter("Sound"):
        source = sound.find("ChildrenList/AudioFileSource")
        assert source.get("ID") == sound.find("ActiveSourceList/ActiveSource").get("ID")
        assert source.findtext("AudioFile") == sound.get("Name") + ".wav"
    events = ET.parse(root / EVENTS / "Main.wwu").findall(".//Folder[@Name='Story']/ChildrenList/Event")
    targets = {e.get("Name"): e.find(".//ObjectRef") for e in events}
    expected = ({"FirstPlay": "First", "Play_Second": "Second", "Play_Third": "Third", "Play_Fourth": "Fourth"}
                if per_sound else {"Play_Blue": "Blue", "RedPlay": "Red"})
    assert {key: ref.get("Name") for key, ref in targets.items()} == expected
    playable = "Sound" if per_sound else "RandomSequenceContainer"
    for ref in targets.values():
        assert ref.get("WorkUnitID") == actor.getroot().get("ID")
        assert ref.get("ID") == actor.find(f".//{playable}[@Name='{ref.get('Name')}']").get("ID")
    assert not run(request).success


def test_reuse_bank_keeps_original_inclusion_and_appends_one_folder(random_voice):
    request, root, _ = random_voice
    edit(request, reuse_bank=guid(301))
    snap = snapshot(request, lambda: False)
    bank_file = root / BANKS / "Main.wwu"
    banks = ET.fromstring(snap.facts.candidates[bank_file][1])
    assert len(banks.findall(".//SoundBank")) == 2
    refs = banks.findall(f".//SoundBank[@ID='{guid(301)}']/ObjectInclusionList/ObjectRef")
    assert [ref.get("ID") for ref in refs] == [guid(201), next(
        r["guid"] for r in snap.plan["changes"] if r["property"] == "Create Folder")]
    assert refs[1].get("Filter") == "7" and refs[1].get("Origin") == "Manual"
    assert not any(r["property"] == "Create SoundBank" for r in snap.plan["changes"])


def test_repeated_batches_can_reuse_the_original_bank_without_copying_inclusions(random_voice, commit):
    request, root, recordings = random_voice
    bank_path = root / BANKS / "Main.wwu"
    previous = [{"ID": guid(201), "WorkUnitID": guid(200), "Filter": "7", "Origin": "Manual"}]
    for suffix in ("A", "B"):
        sounds = [dict(row, name=row["name"] + suffix, group=row["group"] + suffix) for row in recordings]
        edit(request, reuse_bank=guid(301), name="Story" + suffix, actor_unit="Dialog" + suffix, sounds=sounds)
        preview = run(request)
        assert preview.success, preview.message
        assert not any(c["property"] == "Create SoundBank" for c in preview.plan["changes"])
        result = commit(request, preview.plan)
        assert result.success, result.message
        xml = ET.parse(bank_path)
        saved = [ref.attrib for ref in xml.findall(f".//SoundBank[@ID='{guid(301)}']/ObjectInclusionList/ObjectRef")]
        assert saved[:-1] == previous and saved[-1]["Name"] == "Story" + suffix
        assert len(xml.findall(".//SoundBank")) == 2
        previous = saved


@pytest.mark.parametrize("fault", [
    "new_bank", "different_bank", "duplicate_source", "missing_source", "duplicate_other",
    "not_folder", "wrong_unit", "wrong_name", "filtered", "automatic", "platform",
    "ObjectExclusionList", "GameSyncExclusionList",
])
def test_multi_folder_source_is_only_valid_for_explicit_in_place_reuse(voice, fault):
    root = Path(voice["tool_params"]["project_file"]).parent
    event_path = root / EVENTS / "Main.wwu"
    events = ET.parse(event_path)
    ET.SubElement(events.find(".//WorkUnit/ChildrenList"), "Folder", Name="Other", ID=guid(202))
    events.write(event_path)
    bank_path = root / BANKS / "Main.wwu"
    tree = ET.parse(bank_path)
    bank = tree.find(f".//SoundBank[@ID='{guid(301)}']")
    refs = bank.find("ObjectInclusionList")
    other = ET.SubElement(refs, "ObjectRef", Name="Other", ID=guid(202), WorkUnitID=guid(200),
                          Filter="7", Origin="Manual")
    if fault == "duplicate_source":
        refs.append(deepcopy(refs[0]))
    elif fault == "missing_source":
        refs.remove(refs[0])
    elif fault == "duplicate_other":
        refs.append(deepcopy(other))
    elif fault == "not_folder":
        other.attrib.update(ID=guid(210), Name="Play_Voice_A_01")
    elif fault == "wrong_unit":
        other.set("WorkUnitID", guid(400))
    elif fault == "wrong_name":
        other.set("Name", "Wrong")
    elif fault == "filtered":
        other.set("Filter", "4")
    elif fault == "automatic":
        other.set("Origin", "Auto")
    elif fault == "platform":
        other.set("Platform", "Windows")
    elif fault.endswith("ExclusionList"):
        ET.SubElement(bank, fault).append(deepcopy(other))
    tree.write(bank_path)
    before = bank_path.read_bytes()
    if fault != "new_bank":
        edit(voice, reuse_bank=guid(302 if fault == "different_bank" else 301))
    rejected = run(voice)
    assert not rejected.success and not rejected.plan["changes"]
    assert bank_path.read_bytes() == before


@pytest.mark.parametrize("fault", ["ambiguous", "wrong_unit", "modifier", "not_play"])
def test_group_play_must_be_unique_unmodified_and_owned_by_the_expected_unit(random_voice, fault):
    request, root, _ = random_voice
    path = root / EVENTS / "Main.wwu"
    tree = ET.parse(path)
    first, second = tree.findall(".//Action")
    if fault == "ambiguous":
        second.find(".//ObjectRef").set("ID", guid(130))
    elif fault == "wrong_unit":
        first.find(".//ObjectRef").set("WorkUnitID", guid(200))
    elif fault == "modifier":
        ET.SubElement(first.find("PropertyList"), "Property", Name="Delay", Type="Real64", Value="1")
    else:
        first.find("PropertyList/Property").set("Value", "2")
    tree.write(path)
    result = run(request)
    assert not result.success and not result.plan["changes"]


@pytest.mark.parametrize("issue", [
    "sequence", "missing_default", "playlist", "one_child", "mixed_settings", "wrong_link", "platform_mode",
    "missing_group", "group_case", "event_conflict", "wrong_container", "wrong_child", "no_child_plays",
    "different_plays", "invalid_policy", "reuse_and_new_unit",
])
def test_random_template_and_manifest_require_consistent_evidence(random_voice, issue):
    request, root, items = random_voice
    am = root / ACTOR / "Main.wwu"
    tree = ET.parse(am)
    container = tree.find(".//RandomSequenceContainer")
    props = container.find("PropertyList")
    mode = props.find("Property[@Name='RandomOrSequence']")
    children = container.find("ChildrenList")
    if issue == "sequence":
        mode.set("Value", "0")
    elif issue == "missing_default":
        props.remove(mode)
    elif issue == "playlist":
        ET.SubElement(container, "Playlist")
    elif issue == "one_child":
        children.remove(children[1])
    elif issue == "mixed_settings":
        children[1].find(".//ObjectRef").attrib.update(ID=guid(401), Name="Dialogue")
    elif issue == "wrong_link":
        children[1].find(".//ActiveSource").set("ID", guid(121))
    elif issue == "platform_mode":
        mode.set("Platform", "Windows")
    elif issue == "missing_group":
        del items[0]["group"]
        edit(request, sounds=items)
    elif issue == "group_case":
        items[2]["group"] = "blue"
        edit(request, sounds=items)
    elif issue == "event_conflict":
        items[2]["event"] = "Other"
        edit(request, sounds=items)
    elif issue == "wrong_container":
        edit(request, template_container=guid(101))
    elif issue == "wrong_child":
        edit(request, template_sound=guid(112))
    elif issue == "no_child_plays":
        edit(request, event_policy="per_sound")
    elif issue == "different_plays":
        child_plays(root)
        evt = root / EVENTS / "Main.wwu"
        doc = ET.parse(evt)
        ET.SubElement(doc.findall(".//Event")[1], "Comment").text = "Not equivalent"
        doc.write(evt)
        edit(request, event_policy="per_sound")
    elif issue == "invalid_policy":
        edit(request, event_policy="guess")
    elif issue == "reuse_and_new_unit":
        edit(request, reuse_bank=guid(301), bank_unit="New")
    tree.write(am)
    result = run(request)
    assert not result.success, issue
    assert not (root / ACTOR / "Dialog.wwu").exists()
    assert not (root / "Originals" / "SFX" / "First.wav").exists()


@pytest.mark.parametrize("key", ["template_container", "reuse_bank"])
def test_new_modes_block_unverified_schema(voice, key):
    spec = edit(voice, **{key: guid(301)})
    batch = SimpleNamespace(refs=SimpleNamespace(schema="999"))
    with pytest.raises(ValueError, match="schema 999"):
        instantiate(batch, [guid(101)], {"packages": [spec]})


def _migrate_fixture(request, version, build, schema, fault=None):
    project = Path(request["tool_params"]["project_file"])
    for path in [project, *project.parent.rglob("*.wwu")]:
        tree = ET.parse(path)
        tree.getroot().set("SchemaVersion", schema)
        if path == project:
            tree.getroot().attrib.update(WwiseVersion=version, WwiseBuild=build)
        if int(schema) >= 97:
            for source in tree.iter("AudioFileSource"):
                for child in source.findall("ConvertedFileIDList"):
                    source.remove(child)
                media_id = source.attrib.pop("ShortID")
                listing = ET.SubElement(source, "MediaIDList")
                ET.SubElement(listing, "MediaID", ID=media_id)
        for group in tree.iter("RandomSequenceContainer"):
            if fault != "missing_route":
                bus = group.find("ChildrenList/Sound/ReferenceList")
                group.insert(1, deepcopy(bus))
            second = group.findall("ChildrenList/Sound")[1]
            if fault == "different_playback":
                second.find(".//ObjectRef").attrib.update(ID=guid(401), Name="Dialogue")
            elif fault == "missing_id":
                second.find(".//MediaID").attrib.pop("ID")
        tree.write(path)
    migrate_container_layout(project, schema)


@pytest.mark.parametrize("version,build,schema", [
    ("v2017.1.3", "6377", "80"), ("v2017.1.9", "6501", "80"), ("v2018.1.11", "6987", "89"),
    ("v2019.1.11", "7296", "94"), ("v2019.2.15", "7667", "97"), ("v2021.1.14", "8108", "103"),
    ("v2022.1.18", "8567", "110"), ("v2023.1.19", "8928", "119"), ("v2024.1.3", "8749", "123"),
    ("v2025.1.13", "9318", "133"), ("v2026.1.5", "9357", "139"),
])
def test_random_template_and_bank_reuse_on_verified_builds(random_voice, commit, version, build, schema):
    request, root, _ = random_voice
    _migrate_fixture(request, version, build, schema)
    edit(request, reuse_bank=guid(301))
    preview = run(request)
    assert preview.success, preview.message
    assert preview.plan["summary"]["bank_inclusions"] == 1
    result = commit(request, preview.plan)
    assert result.success, result.message
    doc = ET.parse(root / ("Containers" if int(schema) >= 133 else ACTOR) / "Dialog.wwu")
    assert doc.getroot().get("SchemaVersion") == schema
    if int(schema) >= 133:
        assert doc.find("Containers/WorkUnit/ChildrenList/PropertyContainer") is not None
    assert len(doc.findall(".//RandomSequenceContainer")) == 2
    sources = doc.findall(".//AudioFileSource")
    if int(schema) >= 97:
        assert all("ShortID" not in s.attrib for s in sources)
        numbers = {s.find("MediaIDList/MediaID").get("ID") for s in sources}
    else:
        assert not doc.findall(".//MediaIDList")
        numbers = {s.get("ShortID") for s in sources}
    assert len(numbers) == 4 and numbers.isdisjoint({"5000", "5003", "6100"})


@pytest.mark.parametrize("fault,reason", [
    ("missing_route", "OutputBus"), ("different_playback", "Sound settings differ"),
    ("unknown_build", "Unsupported Wwise project"), ("missing_id", "Unknown conversion platform or field"),
])
def test_modern_template_blocks_incomplete_or_different_settings(random_voice, fault, reason):
    request, root, _ = random_voice
    _migrate_fixture(request, "v2024.1.3", "9999" if fault == "unknown_build" else "8749", "123", fault)
    preview = run(request)
    assert not preview.success and reason in preview.message
    assert not (root / ACTOR / "Dialog.wwu").exists()


@pytest.mark.parametrize("section,unit", [(ACTOR, 100), (EVENTS, 200), (BANKS, 300)])
def test_physical_root_id_must_not_be_reused_by_a_standalone_wwu(random_voice, section, unit):
    request, _, _ = random_voice
    edit(request, reuse_bank=guid(301))
    project = Path(request["tool_params"]["project_file"])
    tree = ET.parse(project)
    root = tree.find(f".//PhysicalFolder[@Path='{section}']")
    ET.SubElement(root, "WorkUnit", Name=section, ID=guid(unit), PersistMode="Standalone")
    tree.write(project)
    preview = run(request)
    assert not preview.success and "physical project root" in preview.message
