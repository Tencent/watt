"""Offline reference lookup must retain identity, not just object names."""
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from watt.tools.wwu_index import ACTOR, BANKS, EVENTS, MUSIC, open_index, uncached_reads
from watt.tools.wwu_references import open_references
from .test_wwu_index import guid, unit, write_project


def _add_source(container, number, *, wav="Cloud.wav", language="SFX", active=True):
    source = ET.SubElement(container.find("ChildrenList"), "AudioFileSource", ID=guid(number),
                           ShortID=str(number), Name="Cloud")
    ET.SubElement(source, "Language").text = language
    ET.SubElement(source, "AudioFile").text = wav
    ET.SubElement(ET.SubElement(source, "ConvertedFileIDList"), "File", ID="123456")
    if active:
        ET.SubElement(ET.SubElement(container, "ActiveSourceList"), "ActiveSource",
                      ID=guid(number), Platform="Linked")


@pytest.fixture
def saved(tmp_path):
    path = write_project(tmp_path / "Project")
    root = path.parent
    doc = ET.parse(path)
    for folder in (BANKS, MUSIC, "Conversion Settings"):
        (root / folder).mkdir()
        ET.SubElement(doc.find(".//PhysicalFolderList"), "PhysicalFolder", Path=folder)
    ET.SubElement(doc.find(".//LanguageList"), "Language", Name="German")
    doc.write(path)
    actor = root / ACTOR / "Main.wwu"
    doc = ET.parse(actor)
    sound = doc.find(".//Sound")
    ET.SubElement(sound, "ChildrenList")
    _add_source(sound, 105)
    _add_source(sound, 106, language="German", active=False)
    slot = ET.SubElement(ET.SubElement(sound, "ReferenceList"), "Reference", Name="Conversion")
    ET.SubElement(slot, "ObjectRef", ID=guid(501), WorkUnitID=guid(500), Name="PCM")
    doc.write(actor)

    music, children = unit(300, "Score", "InteractiveMusic")
    track = ET.SubElement(children, "MusicTrack", ID=guid(301), Name="Track")
    ET.SubElement(track, "ChildrenList")
    _add_source(track, 302, wav="CLOUD.wav", active=False)
    music.write(root / MUSIC / "Score.wwu")
    bank, children = unit(400, "Banks", "SoundBanks")
    item = ET.SubElement(children, "SoundBank", ID=guid(401), Name="Atmosphere")
    ET.SubElement(ET.SubElement(item, "ObjectInclusionList"), "ObjectRef",
                  ID=guid(200), WorkUnitID=guid(200), Name="Main", Filter="7", Origin="Manual")
    ET.SubElement(ET.SubElement(item, "ObjectExclusionList"), "ObjectRef",
                  ID=guid(201), WorkUnitID=guid(200), Name="Play", Filter="3", Origin="Manual")
    bank.write(root / BANKS / "Banks.wwu")
    conversions, children = unit(500, "Formats", "Conversions")
    ET.SubElement(children, "Conversion", ID=guid(501), Name="PCM")
    conversions.write(root / "Conversion Settings" / "Formats.wwu")
    event = root / EVENTS / "Main.wwu"
    doc = ET.parse(event)
    ET.SubElement(ET.SubElement(doc.find(".//Action"), "PropertyList"), "Property", Name="ActionType", Value="1")
    doc.write(event)
    return path


def _open(saved, **kw):
    return open_references(saved, cache_dir=saved.parent.parent / "cache", **kw)


def test_object_identity_nested_tree_reverse_edges_and_shared_references(saved):
    with _open(saved) as refs:
        assert refs.issues() == []
        wind, = refs.objects(guid(104).lower())
        assert wind["path"] == r"\Actor-Mixer Hierarchy\Main\Outdoor\Nested\Wind"
        assert wind["work_unit_id"] == guid(103)
        assert refs.by_paths(wind["path"].lower()) == [wind]
        assert refs.children(guid(103)) == [wind]
        assert [r["id"] for r in refs.ancestors(guid(104))] == [guid(103), guid(101), guid(100)]
        assert {r["id"] for r in refs.descendants(guid(101))} == {guid(i) for i in range(102, 107)}
        assert len(refs.by_type("Sound")) == 2
        assert refs.elements([guid(500), guid(104)])[guid(104)].get("Name") == "Wind"
        action, = refs.incoming(guid(102), "action")
        assert action == refs.outgoing(guid(202))[0]
        assert (action["source"], action["action_type"], action["work_unit_id"]) == (guid(202), 1, guid(100))
        conversion, = refs.incoming(guid(501))
        assert (conversion["source"], conversion["role"]) == (guid(102), "Conversion")
        links = refs.outgoing(guid(401))
        assert [(r["kind"], r["origin"], r["filter"]) for r in links] == [
            ("inclusion", "Manual", 7), ("exclusion", "Manual", 3)]
        assert refs.incoming(guid(201), "exclusion") == links[1:]
        guids, shorts = refs.reserved_ids()
        assert {guid(102), guid(201), guid(501)} <= guids
        assert {105, 106, 302, 500, 501, 123456} == shorts


def test_allocation_also_reserves_nested_and_project_ids_and_upgrades_old_caches(saved):
    project = ET.parse(saved)
    project.getroot().set("ID", guid(600))
    ET.SubElement(project.find(".//Project"), "Setting", Value=guid(601).lower(), ShortID="6001")
    project.write(saved)
    actor = saved.parent / ACTOR / "Main.wwu"
    doc = ET.parse(actor)
    rtpc = ET.SubElement(ET.SubElement(doc.find(".//Sound"), "RTPCList"), "RTPC", ID=guid(602), ShortID="6002")
    ET.SubElement(rtpc, "Curve", ID=guid(603))
    ET.SubElement(rtpc, "ItemRef", ID=guid(604))
    ET.SubElement(ET.SubElement(doc.find(".//Sound"), "MediaIDList"), "MediaID", ID="6004")
    doc.write(actor)
    with _open(saved) as refs:
        # Simulate the original object/edge schema without per-file ID rows.
        refs.db.execute("ALTER TABLE ref_reserved_v2 RENAME TO ref_reserved_v1")
    with _open(saved) as refs:
        expected = refs.reserved_ids()
        assert refs.stats["identifiers_parsed"] == 6 and refs.stats["reference_parsed"] == 0
        assert {guid(n) for n in (1, 600, 601, 602, 603, 604)} <= expected[0]
        assert {6001, 6002, 6004, 123456} <= expected[1]
        assert not refs.objects([guid(602), guid(603), guid(604)])
    with _open(saved) as refs:
        assert refs.reserved_ids() == expected and refs.stats["identifiers_parsed"] == 0
    rtpc.set("ShortID", "6003")
    rtpc.find("Curve").set("ID", guid(605))
    doc.write(actor)
    with _open(saved) as refs:
        guids, numbers = refs.reserved_ids()
        assert refs.stats["identifiers_parsed"] == 1
        assert guid(603) not in guids and guid(605) in guids
        assert 6002 not in numbers and 6003 in numbers


def test_sources_reverse_lookup_retains_inactive_sources_music_and_language(saved):
    with _open(saved) as refs:
        shared = refs.sources_for_paths(saved.parent / "Originals" / "SFX" / "cloud.wav")
        assert {r["owner"] for r in shared} == {guid(102), guid(301)}
        assert all(r["status"] == "ok" for r in shared)
        source, = refs.sources_for_paths(["Voices/German/Cloud.wav"])
        assert source == refs.sources(guid(106))[0]
        assert Path(source["path"]) == saved.parent / "Originals" / "Voices" / "German" / "Cloud.wav"
        assert len(refs.sources([guid(102), guid(105)])) == 2
        active, = refs.outgoing(guid(102), "active_source")
        assert active["platform"] == "Linked" and active["target"] == guid(105)
        assert not refs.incoming(guid(106), "active_source")


def test_incremental_updates_do_not_leave_old_edges_and_share_primary_cache(saved):
    cache = saved.parent.parent / "cache"
    with open_index(saved, [ACTOR], cache_dir=cache) as index:
        assert index.stats["parsed"] == 2
    with _open(saved) as refs:
        assert refs.stats["reference_parsed"] == 6 and refs.stats["parsed"] == 4
    with _open(saved) as refs:
        assert refs.stats["reference_reused"] == 6 and refs.stats["parsed"] == 0
    event = saved.parent / EVENTS / "Main.wwu"
    timestamp = event.stat()
    event.write_bytes(event.read_bytes().replace(guid(102).encode(), guid(199).encode()))
    os.utime(event, ns=(timestamp.st_atime_ns, timestamp.st_mtime_ns))
    with _open(saved) as refs:
        assert refs.stats["reference_parsed"] == refs.stats["modified"] == 1
        assert not refs.incoming(guid(102))
        assert refs.incoming(guid(199))[0]["status"] == "missing"
        assert guid(199) in refs.reserved_ids()[0]
    event.unlink()
    with _open(saved) as refs:
        assert refs.stats["removed"] == 1 and refs.stats["reference_parsed"] == 0
        assert not refs.incoming(guid(199)) and not refs.objects(guid(202))
        assert {r["reason"] for r in refs.issues()} == {"unknown_work_unit"}


def test_duplicate_definition_wrong_unit_missing_nested_and_unknown_type(saved):
    dup, children = unit(700, "Extra")
    ET.SubElement(children, "Sound", ID=guid(102), Name="Rain")
    dup.write(saved.parent / ACTOR / "Extra.wwu")
    (saved.parent / ACTOR / "Nested.wwu").unlink()
    bank = saved.parent / BANKS / "Banks.wwu"
    doc = ET.parse(bank)
    doc.find(".//ObjectInclusionList/ObjectRef").set("WorkUnitID", guid(500))
    doc.write(bank)
    with _open(saved) as refs:
        assert refs.outgoing(guid(202))[0]["status"] == "ambiguous"
        assert len(refs.objects(guid(102))) == 2 and not refs.elements(guid(102))
        assert refs.outgoing(guid(401), "inclusion")[0]["status"] == "wrong_work_unit"
        assert {"missing_nested_unit", "duplicate_definition"} <= {r["reason"] for r in refs.issues()}
    event = saved.parent / EVENTS / "Main.wwu"
    doc = ET.parse(event)
    doc.find(".//Property").set("Value", "200")
    doc.write(event)
    with _open(saved) as refs:
        assert refs.outgoing(guid(202))[0]["reason"] == "unknown_action_type"


def test_cache_never_creates_files_in_project_and_uncached_reads_are_independent(saved):
    original = {p for p in saved.parent.rglob("*")}
    with open_references(saved, cache_dir=saved.parent / "cache") as refs:
        assert refs.stats["reference_parsed"] == 6
    assert original == {p for p in saved.parent.rglob("*")}
    with _open(saved):
        pass
    with uncached_reads(), _open(saved) as refs:
        assert refs.stats["reference_parsed"] == 6
    with pytest.raises(InterruptedError), _open(saved, cancelled=lambda: True):
        pass


@pytest.mark.parametrize("add", [False, True])
def test_reverse_query_invalidated_by_concurrent_referrer_change(saved, add):
    with _open(saved):
        pass
    with pytest.raises(ValueError, match="changed during"), _open(saved) as refs:
        assert len(refs.incoming(guid(102))) == 1
        if add:
            unit(600, "Extra", "Events")[0].write(saved.parent / EVENTS / "Extra.wwu")
        else:
            path = saved.parent / EVENTS / "Main.wwu"
            path.write_bytes(path.read_bytes().replace(guid(102).encode(), guid(104).encode()))
