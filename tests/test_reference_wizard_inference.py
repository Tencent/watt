"""WWU template inference and untrusted recording input tests. No Authoring process."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import soundfile as sf

from watt.tools.smart_reference_copy.package import ACTOR, EVENTS, BANKS, Package
from watt.tools.smart_reference_copy.voice_template import instantiate
from watt.tools.smart_reference_copy.wizard import prepare
from watt.tools.wwu_references import open_references

from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_smart_reference_offline import guid

sample = smart_reference_offline_fixtures.sample


@pytest.fixture
def cfg(sample):
    folder = sample.parent / "Originals" / "SFX"
    folder.mkdir(parents=True)
    recordings = []
    for stem in ("Foot_01", "Foot_02", "Footstep2"):
        wav = sample.parent / f"{stem}.wav"
        sf.write(wav, [0.0, 0.15] * 300, 48000)
        recordings.append(str(wav))
    return dict(mode="wizard", project_file=str(sample), inputs=recordings,
                name="Scene_02", target_dir="SFX/Gameplay")


def _plan(cfg, seed, *, verify=False):
    with open_references(cfg["project_file"]) as refs:
        batch = Package(refs)
        manifest, report = prepare(batch, [guid(seed)], cfg)
        assert not batch.candidates and not batch.created
        if verify:
            assert not report["conflicts"], report
            spec, = manifest["packages"]
            instantiate(batch, [spec["actor"]], manifest)
            batch.finish()
        return manifest, report, batch


@pytest.mark.parametrize("root", [101, 111, 210, 201, 301])
def test_direct_root_inference_keeps_one_chain_and_generates_compatible_manifest(cfg, root):
    if root in (201, 301):
        cfg["template_sound"] = guid(111)
    manifest, report, batch = _plan(cfg, root, verify=True)
    spec, = manifest["packages"]
    assert report["template"] == dict(actor=guid(101), template_sound=guid(111), event=guid(210),
                                      event_folder=guid(201), bank=guid(301), event_policy="per_sound")
    assert spec["actor_parent"] == guid(100) and spec["bank_parent"] == guid(300)
    assert spec["event_parent"] == guid(200)
    assert "event_policy" not in spec and "template_container" not in spec
    assert all("group" not in item for item in spec["sounds"])
    assert [item["event"] for item in spec["sounds"]] == ["Play_Foot_01", "Play_Foot_02", "Play_Footstep2"]
    assert report["destinations"]["bank"]["path"] == r"\SoundBanks\Main\Scene_02"
    assert not any(Path(s["path"]).exists() for s in batch.sources)


@pytest.mark.parametrize("root", [201, 301])
def test_folder_or_bank_never_guesses_a_sound_from_multiple_actors(cfg, root):
    manifest, report, _ = _plan(cfg, root)
    assert not manifest["packages"]
    conflict, = report["conflicts"]
    assert conflict["code"] == "ambiguous_template" and conflict["field"] == "template_sound"
    assert {c["id"] for c in conflict["candidates"]} == {guid(111), guid(112)}
    assert all(c["path"] and c["type"] == "Sound" for c in conflict["candidates"])


def _random(cfg, policy="per_group"):
    root = Path(cfg["project_file"]).parent
    path = root / ACTOR / "Main.wwu"
    tree = ET.parse(path)
    actor = tree.find(f".//ActorMixer[@ID='{guid(101)}']/ChildrenList")
    sound = actor[0]
    actor.remove(sound)
    container = ET.SubElement(actor, "RandomSequenceContainer", ID=guid(118), Name="Voice_A")
    ET.SubElement(ET.SubElement(container, "PropertyList"), "Property", Name="RandomOrSequence",
                  Value="1", Type="int16")
    children = ET.SubElement(container, "ChildrenList")
    children.append(sound)
    second = deepcopy(sound)
    second.attrib.update(ID=guid(113), Name="Voice_A_02")
    second.find("ChildrenList/AudioFileSource").set("ID", guid(123))
    second.find("ActiveSourceList/ActiveSource").set("ID", guid(123))
    children.append(second)
    tree.write(path)
    path = root / EVENTS / "Main.wwu"
    tree = ET.parse(path)
    events = tree.find(".//Folder/ChildrenList")
    if policy == "per_group":
        events[0].find(".//ObjectRef").set("ID", guid(118))
    else:
        event = deepcopy(events[0])
        event.attrib.update(ID=guid(214), Name="Play_Voice_A_02")
        event.find(".//Action").set("ID", guid(224))
        event.find(".//ObjectRef").set("ID", guid(113))
        events.append(event)
    tree.write(path)


@pytest.mark.parametrize("root", [101, 111, 118, 210, 201, 301])
def test_random_group_uses_suffix_and_keeps_group_event(cfg, root):
    _random(cfg)
    if root != 111:
        cfg["template_sound"] = guid(111)
    manifest, report, _ = _plan(cfg, root, verify=True)
    spec, = manifest["packages"]
    assert spec["template_container"] == guid(118) and spec["event_policy"] == "per_group"
    assert [x["group"] for x in report["groups"]] == ["Foot", "Footstep2"]
    assert [x["event"] for x in spec["sounds"]] == ["Play_Foot", "Play_Foot", "Play_Footstep2"]


def test_group_policy_must_agree_with_play_targets(cfg):
    _random(cfg, "per_sound")
    manifest, report, _ = _plan(cfg, 111, verify=True)
    assert report["template"]["event_policy"] == "per_sound"
    assert manifest["packages"][0]["sounds"][1]["event"] == "Play_Foot_02"
    cfg["event_policy"] = "per_group"
    manifest, report, _ = _plan(cfg, 111)
    assert not manifest["packages"] and report["conflicts"][0]["field"] == "event_policy"


def test_explicit_guid_and_path_destinations_and_optional_units(cfg):
    cfg.update(actor_parent=r"\Actor-Mixer Hierarchy\Main\Destination", event_parent=guid(200),
               actor_unit="Alternate", event_unit="Events2", bank_unit="NewBank")
    manifest, report, _ = _plan(cfg, 101, verify=True)
    spec, = manifest["packages"]
    assert spec["actor_parent"] == guid(120) and spec["actor_unit"] == "Alternate"
    assert report["destinations"]["actor"]["path"].endswith(r"\Destination\Alternate\Scene_02")
    assert report["destinations"]["event"]["parent"] == guid(200)


def test_existing_bank_omits_creation_fields(cfg):
    del cfg["target_dir"]
    cfg["reuse_bank"] = guid(301)
    manifest, report, _ = _plan(cfg, 210)
    spec, = manifest["packages"]
    assert not {"bank_parent", "bank_unit", "target_dir"} & spec.keys()
    assert spec["reuse_bank"] == report["destinations"]["bank"]["reuse_bank"] == guid(301)


@pytest.mark.parametrize("change", [
    {"template_sound": guid(112)}, {"bank": guid(302)}, {"event_folder": guid(200)},
    {"actor_parent": guid(201)}, {"event_parent": r"\Events\Missing"}, {"event_policy": "per_group"},
    {"target_dir": ""}, {"target_dir": "../Unsafe"}, {"name": "../Unsafe"},
    {"reuse_bank": guid(302)}, {"replace": "New"}, {"search": "Old"}, {"inputs": ["relative.wav"]},
])
def test_contradictory_settings_or_unsafe_destinations_return_no_manifest(cfg, change):
    manifest, report, _ = _plan({**cfg, **change}, 101)
    assert not manifest["packages"] and report["conflicts"]


def test_csv_uses_declared_file_and_hash_and_no_project_writes(cfg):
    _random(cfg)
    csv_path = Path(cfg["project_file"]).parent / "voices.csv"
    csv_path.write_text("wav,name,group,event\nFoot_01.wav,Door_01,Door,Open\nFoot_02.wav,Door_02,Door,Open\n",
                        encoding="utf-8-sig")
    cfg.update(inputs=[str(csv_path)], search="Door", replace="Gate")
    manifest, report, batch = _plan(cfg, 111, verify=True)
    spec, = manifest["packages"]
    assert batch.inputs[str(csv_path)] == sha256(csv_path.read_bytes()).hexdigest()
    assert [x["name"] for x in spec["sounds"]] == ["Gate_01", "Gate_02"]
    assert report["groups"][0]["group"] == "Gate" and report["groups"][0]["events"] == ["Open"]
    assert all(Path(item["wav"]).is_absolute() for item in spec["sounds"])


@pytest.mark.parametrize("contents", ["wav,wav\nA,B", "name\nNoWav", "wav\n../outside.wav",
                                      "wav,name\nFoot_01.wav,a\nFoot_02.wav,A",
                                      "wav,extra\nFoot_01.wav,door", "wav\n", "wav\nbad.wav"])
def test_bad_csv_never_becomes_a_partial_generation(cfg, contents):
    csv_path = Path(cfg["project_file"]).parent / "voices.csv"
    csv_path.write_text(contents, encoding="utf-8")
    cfg["inputs"].append(str(csv_path))
    manifest, report, _ = _plan(cfg, 111)
    assert not manifest["packages"] and report["conflicts"]


@pytest.mark.parametrize("ue", [
    "/Game/Audio/Wind.Wind", "SoundWave'/Game/SFX/Wind.Wind'", "C:/UE/Audio/Wind.uasset",
])
def test_ue_reference_is_only_a_name_and_never_reads_assets(cfg, ue):
    cfg.update(inputs=[ue])
    manifest, report, batch = _plan(cfg, 111)
    assert not manifest["packages"] and report["conflicts"][0]["code"] == "ue_name_only"
    assert report["groups"][0]["sounds"][0] == dict(name="Wind", wav="", event="Play_Wind")
    assert ue not in batch.inputs


@pytest.mark.parametrize("variant", ["non_play", "partial_filter", "wrong_work_unit"])
def test_only_verified_play_and_full_folder_inclusion_are_eligible(cfg, variant):
    if variant == "non_play":
        path = Path(cfg["project_file"]).parent / EVENTS / "Main.wwu"
        tree = ET.parse(path)
        tree.find(".//Event/ChildrenList/Action/PropertyList/Property").set("Value", "2")
    else:
        path = Path(cfg["project_file"]).parent / BANKS / "Main.wwu"
        tree = ET.parse(path)
        ref = tree.find(".//ObjectInclusionList/ObjectRef")
        ref.set("Filter", "3") if variant == "partial_filter" else ref.set("WorkUnitID", guid(400))
    tree.write(path)
    manifest, report, _ = _plan(cfg, 111)
    assert not manifest["packages"] and report["conflicts"][0]["code"] == "missing_template"


def test_project_identity_mismatch_before_reading_inputs(cfg, monkeypatch):
    with open_references(cfg["project_file"]) as refs:
        batch = Package(refs)
        monkeypatch.setattr(batch, "file_input", lambda _: pytest.fail("read unbound inputs"))
        manifest, report = prepare(batch, [guid(101)], {**cfg, "project_file": str(refs.path.with_name("Other.wproj"))})
        assert not manifest["packages"] and report["conflicts"][0]["code"] == "project_mismatch"


def test_csv_aggregate_and_expansion_limits(cfg):
    root = Path(cfg["project_file"]).parent
    csv_path = root / "large.csv"
    csv_path.write_text("wav,name\n" + "".join(f"Foot_01.wav,Test{i}\n" for i in range(498)))
    cfg["inputs"].append(str(csv_path))
    manifest, report, _ = _plan(cfg, 111)
    assert not manifest["packages"] and len(report["groups"]) == 500
    assert report["conflicts"][0]["code"] == "recording_limit_exceeded"
    csv_path.write_bytes(b"wav\n" + b" " * 1024 * 1024)
    manifest, report, batch = _plan(cfg, 111)
    assert not manifest["packages"] and str(csv_path) not in batch.inputs
    assert report["conflicts"][0]["code"] == "csv_size_limit_exceeded"


def test_repeated_bank_reuse_requires_exact_bank_and_unambiguous_folder(cfg):
    root = Path(cfg["project_file"]).parent
    path = root / EVENTS / "Main.wwu"
    tree = ET.parse(path)
    old = tree.find(".//Folder")
    previous = deepcopy(old)
    previous.attrib.update(ID=guid(202), Name="Previous")
    events = previous.find("ChildrenList")
    events.remove(events[1])
    events[0].attrib.update(ID=guid(212), Name="Play_Previous")
    events[0].find(".//Action").set("ID", guid(222))
    tree.find(".//WorkUnit/ChildrenList").append(previous)
    tree.write(path)

    path = root / BANKS / "Main.wwu"
    tree = ET.parse(path)
    listing = tree.find(".//SoundBank/ObjectInclusionList")
    other = ET.SubElement(listing, "ObjectRef", ID=guid(202), WorkUnitID=guid(200), Filter="7", Origin="Manual")
    tree.write(path)
    assert not _plan(cfg, 111)[0]["packages"]  # a new Bank cannot clone multiple inclusions
    del cfg["target_dir"]
    cfg.update(reuse_bank=guid(302), event_folder=guid(201))
    assert not _plan(cfg, 111)[0]["packages"]  # another Bank cannot override the restriction
    cfg.update(reuse_bank=guid(301))
    for root_id in (111, 301):
        manifest, report, _ = _plan({**cfg, "template_sound": guid(111)}, root_id)
        assert not report["conflicts"]
        assert manifest["packages"][0]["event_folder"] == guid(201)
    del cfg["event_folder"]
    manifest, report, _ = _plan({**cfg, "template_sound": guid(111)}, 301)
    assert not manifest["packages"] and report["conflicts"][0]["field"] == "event_folder"
    cfg["event_folder"] = guid(201)
    for field, bad in (("Filter", "3"), ("Origin", "Implicit"), ("ID", guid(201)),
                       ("WorkUnitID", guid(300)), ("ID", guid(210))):
        original = other.get(field)
        other.set(field, bad)
        tree.write(path)
        assert not _plan(cfg, 111)[0]["packages"]
        other.set(field, original)
    ET.SubElement(ET.SubElement(tree.find(".//SoundBank"), "GameSyncExclusionList"), "GameSync")
    tree.write(path)
    assert not _plan(cfg, 111)[0]["packages"]
