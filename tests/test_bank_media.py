"""Exercise the actual BNK + manifest + WWU join, including stale scope and collisions."""
import xml.etree.ElementTree as ET
from uuid import UUID

import pytest

from watt.tools.bank_media import bank_media_session, map_bank_media
from watt.tools.media_manifest import load_manifest
from watt.tools.find_bank.tool import FindBankTool
from watt.tools.wwu_index import ACTOR, BANKS, EVENTS, MUSIC, SECTIONS
from .test_bank_evidence import _bank, _manifest


def guid(number):
    return "{" + str(UUID(int=number)).upper() + "}"


def unit(root, hierarchy, number, name):
    doc = ET.Element("WwiseDocument", ID=guid(number), Type="WorkUnit", SchemaVersion="80")
    wu = ET.SubElement(ET.SubElement(doc, SECTIONS[hierarchy]), "WorkUnit",
                       ID=guid(number), Name=name, PersistMode="Standalone")
    return ET.ElementTree(doc), ET.SubElement(wu, "ChildrenList"), root / hierarchy / (name + ".wwu")


def sound(parent, number, short, audio_id, conversions=()):
    owner = ET.SubElement(parent, "Sound", ID=guid(number), Name=f"Owner{number}")
    source = ET.SubElement(ET.SubElement(owner, "ChildrenList"), "AudioFileSource", ID=guid(number + 1000),
                           ShortID=str(short), Name=f"Source{number}")
    ET.SubElement(source, "Language").text = "SFX"
    ET.SubElement(source, "AudioFile").text = f"sound_{audio_id}.wav"
    rows = ET.SubElement(source, "ConvertedFileIDList")
    for platform, value in conversions:
        node = ET.SubElement(rows, "File", ID=str(value))
        if platform:
            node.set("Platform", platform)
    ET.SubElement(ET.SubElement(owner, "ActiveSourceList"), "ActiveSource",
                  Platform="Linked", ID=source.get("ID"))
    return owner


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "Game.wproj"
    root = ET.Element("WwiseDocument", Type="Project", WwiseVersion="v2017.1.9", SchemaVersion="80")
    p = ET.SubElement(ET.SubElement(root, "ProjectInfo"), "Project")
    folders = ET.SubElement(p, "PhysicalFolderList")
    for hierarchy in SECTIONS:
        ET.SubElement(folders, "PhysicalFolder", Path=hierarchy)
        (tmp_path / hierarchy).mkdir()
    platforms = ET.SubElement(p, "Platforms")
    for name in ["Android", "iOS"]:
        ET.SubElement(platforms, "Platform", Name=name)
    ET.ElementTree(root).write(path)

    actors, children, file = unit(tmp_path, ACTOR, 100, "Actors")
    group = ET.SubElement(children, "ActorMixer", ID=guid(101), Name="Group")
    members = ET.SubElement(group, "ChildrenList")
    sound(members, 102, 10, 10, [("iOS", 20)])
    sound(members, 103, 42, 20, [(None, 20), ("iOS", 43)])
    sound(members, 104, 44, 30, [(None, 45), ("Android", 30)])
    sound(children, 105, 10, 10)  # same ID and WAV, outside the Bank
    actors.write(file)

    events, children, file = unit(tmp_path, EVENTS, 200, "Main")
    folder = ET.SubElement(children, "Folder", ID=guid(201), Name="Scope")
    event = ET.SubElement(ET.SubElement(folder, "ChildrenList"), "Event",
                          Name="Play_Forest_Rain", ID=guid(202))
    actions = ET.SubElement(event, "ChildrenList")
    for number, target, kind in [(203, 101, 1), (204, 102, 1), (205, 105, 2), (206, 199, 1)]:
        action = ET.SubElement(actions, "Action", ID=guid(number))
        ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Value=str(kind))
        ref = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
        ET.SubElement(ref, "ObjectRef", ID=guid(target), WorkUnitID=guid(100))
    events.write(file)
    banks, children, file = unit(tmp_path, BANKS, 300, "GameMode")
    bank = ET.SubElement(children, "SoundBank", Name="Forest_Ambience", ID=guid(301))
    ET.SubElement(ET.SubElement(bank, "ObjectInclusionList"), "ObjectRef", ID=guid(201),
                  WorkUnitID=guid(200), Filter="7", Origin="Manual")
    banks.write(file)
    info = _manifest(tmp_path)
    xml = ET.parse(info)
    xml.find("RootPaths/ProjectRoot").text = str(tmp_path)
    xml.find(".//Event").set("ObjectPath", r"\Events\Main\Scope\Play_Forest_Rain")
    xml.write(info)
    return {"project_file": str(path), "bank_file": str(_bank(tmp_path)), "soundbanks_info": str(info),
            "platform": "Android"}


def test_session_reuses_one_project_and_does_not_share_mutable_results(project):
    info = load_manifest(project["soundbanks_info"])
    with bank_media_session(project["project_file"]) as session:
        first = session.map_bank_media(project["bank_file"], "Android", soundbanks_info=info)
        first["coverage"][0]["references"].clear()
        second = session.map_bank_media(project["bank_file"], "Android", soundbanks_info=info)
        assert second["coverage"][0]["references"]
        assert second["index"]["files"] == first["index"]["files"]
        with pytest.raises(ValueError, match="platform"):
            session.map_bank_media(project["bank_file"], "iOS", soundbanks_info=info)
    assert second["coverage"] == map_bank_media(**project)["coverage"]


def test_offline_bank_join_keeps_action_provenance_and_all_three_id_sources(project):
    tool = FindBankTool()
    result = tool.run({"behavior": {"backend": "wwu"}, "tool_params": project}, None)
    assert result.success and not result.can_fix
    plan = result.plan
    assert plan["read_only"] and plan["summary"]["matched"] == 3
    assert [(r["id"], r["evidence"], r["storage"]) for r in plan["coverage"]] == [
        (10, "short_id", "embedded"), (20, "generic", "prefetch"), (30, "platform", "streamed")]
    assert plan["summary"]["didx_bytes"] == 12 and plan["summary"]["prefetch_bytes"] == 4
    assert plan["events"][0]["guid"] == guid(202)
    assert plan["coverage"][0]["source_guid"] == guid(1102)
    assert len(plan["coverage"][0]["references"]) == 2
    assert len(plan["issues"]) == 1 and "target_not_found" in plan["issues"][0]
    repeat = map_bank_media(**project)
    assert repeat["coverage"] == plan["coverage"] and repeat["index"]["parsed"] == 0


def test_manifest_absent_and_wrong_platform_are_not_guessed(project):
    project.pop("soundbanks_info")
    project["platform"] = "iOS"
    rows = map_bank_media(**project)["coverage"]
    assert [(r["id"], r["status"], r["storage"]) for r in rows] == [
        (10, "unresolved", "unknown"), (20, "matched", "unknown")]
    assert rows[1]["owner_guid"] == guid(102) and rows[1]["evidence"] == "platform"
    project["platform"] = "OpenHarmony"
    with pytest.raises(ValueError, match="platform"):
        map_bank_media(**project)


def test_matching_wem_id_is_not_enough_to_choose_an_owner(project, tmp_path):
    actor = tmp_path / ACTOR / "Actors.wwu"
    doc = ET.parse(actor)
    sound(doc.find(".//ActorMixer/ChildrenList"), 110, 10, 10)
    doc.write(actor)
    row = map_bank_media(**project)["coverage"][0]
    assert row["status"] == "ambiguous" and len(row["candidates"]) == 2
    assert "owner_guid" not in row
    for node in doc.findall(".//AudioFile"):
        if node.text == "sound_10.wav":
            node.text = "renamed.wav"
    doc.write(actor)
    plan = map_bank_media(**project)
    assert plan["index"]["modified"] == 1
    assert plan["coverage"][0]["status"] == "conflict"


def test_inactive_source_and_undeclared_target_do_not_create_hits(project, tmp_path):
    actor = tmp_path / ACTOR / "Actors.wwu"
    doc = ET.parse(actor)
    obj = doc.find(f".//Sound[@ID='{guid(102)}']")
    active = obj.find("ActiveSourceList/ActiveSource")
    active.set("Platform", "iOS")
    doc.write(actor)
    result = map_bank_media(**project)
    assert result["coverage"][0]["status"] == "unresolved"
    assert any("unknown_active_source" in warning for warning in result["issues"])


@pytest.mark.parametrize("mutation", ["root", "event_id", "path", "filter", "exclusion", "wrong_unit"])
def test_wrong_scope_is_refused(project, tmp_path, mutation):
    file = project["soundbanks_info"] if mutation in {"root", "event_id", "path"} else tmp_path / BANKS / "GameMode.wwu"
    doc = ET.parse(file)
    if mutation == "root":
        doc.find("RootPaths/ProjectRoot").text = str(tmp_path / "Other")
    elif mutation == "event_id":
        doc.find(".//Event").set("Id", "12345")
    elif mutation == "path":
        doc.find(".//ObjectPath").text = r"\SoundBanks\Other\Forest_Ambience"
    elif mutation == "filter":
        doc.find(".//ObjectRef").set("Filter", "4")
    elif mutation == "exclusion":
        ET.SubElement(ET.SubElement(doc.find(".//SoundBank"), "ObjectExclusionList"), "ObjectRef")
    else:
        doc.find(".//ObjectRef").set("ID", guid(102))
    doc.write(file)
    with pytest.raises(ValueError):
        map_bank_media(**project)


def test_direct_music_track_inclusion_uses_scoped_source(project, tmp_path):
    music, children, file = unit(tmp_path, MUSIC, 400, "Music")
    track = sound(children, 401, 30, 30)
    track.tag = "MusicTrack"
    music.write(file)
    bank = tmp_path / BANKS / "GameMode.wwu"
    doc = ET.parse(bank)
    ET.SubElement(doc.find(".//ObjectInclusionList"), "ObjectRef", ID=guid(401), WorkUnitID=guid(400), Filter="7")
    doc.write(bank)
    result = map_bank_media(**project)
    assert result["coverage"][-1]["status"] == "ambiguous"
    assert {row["owner_type"] for row in result["coverage"][-1]["candidates"]} == {"MusicTrack", "Sound"}
