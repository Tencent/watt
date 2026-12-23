"""Event/audio traces use saved GUIDs, not name-based joins or generated file guesses."""
from pathlib import Path
from types import SimpleNamespace
import wave
import xml.etree.ElementTree as ET

import pytest

from watt.tools.event_audio_query import offline
from watt.tools.event_audio_query.offline import OfflineQueryEngine
from watt.tools.wwu_index import ACTOR, BANKS, EVENTS
from watt.tools.wwu_profiles import VERIFIED_BUILDS
from .test_wwu_index import migrate_container_layout
from . import test_wwu_references as wwu_references_fixtures
from .test_wwu_references import guid, unit

saved = wwu_references_fixtures.saved


def _query(kind, value):
    return SimpleNamespace(kind=kind, value=str(value), display=str(value))


def _wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\0\0" * 16000)


def _actor(saved):
    return saved.parent / ACTOR / "Main.wwu"


def _event(saved):
    return saved.parent / EVENTS / "Main.wwu"


def _property(owner, name, value):
    props = owner.find("PropertyList")
    if props is None:
        props = ET.SubElement(owner, "PropertyList")
    return ET.SubElement(props, "Property", Name=name, Value=str(value))


def test_event_name_guid_reverse_and_real_wav_share_one_index(saved, monkeypatch):
    wav = saved.parent / "Originals" / "SFX" / "Cloud.wav"
    _wav(wav)
    events = ET.parse(_event(saved))
    events.find(".//Event").set("ShortID", "456")
    events.write(_event(saved))
    actor = ET.parse(_actor(saved))
    source = actor.find(".//AudioFileSource")
    _property(source, "TrimBegin", 0.25)
    _property(source, "TrimEnd", 1.75)
    actor.write(_actor(saved))
    observed = []
    original = offline.get_wav_duration

    def probe(path):
        observed.append(path)
        return original(path)

    monkeypatch.setattr(offline, "get_wav_duration", probe)
    with OfflineQueryEngine(saved) as engine:
        snapshot = engine.refs
        rows = engine.query(_query("event", "play"))
        assert engine.query(_query("guid", guid(201).lower())) == rows
        assert engine.query(_query("event", "not-an-event")) == []
        assert engine.query(_query("guid", guid(102))) == []
        reverse = engine.query(_query("wav", wav))
        assert snapshot is engine.refs
    assert {r["language"] for r in rows} == {"SFX", "German"}
    row = next(r for r in rows if r["language"] == "SFX")
    assert (row["source_duration"], row["trim_begin"], row["trim_end"], row["actual_duration"]) == (
        2, 0.25, 1.75, 1.5)
    assert (row["target_id"], row["sound_id"], row["source_id"]) == (guid(102), guid(102), guid(105))
    assert row["action_type"] == 1 and row["target_path"] == row["sound_path"]
    assert row["event_short_id"] == 456 and row["source_short_id"] == 105
    assert not row.get("wem_path") and not row.get("bank_file")
    assert row["bank_names"] == [] and row["excluded_bank_names"] == ["Atmosphere"]
    assert row["bank_status"] == "excluded"
    assert observed.count(str(wav)) == 1
    assert {r["source_id"] for r in reverse} == {guid(105), guid(302)}
    assert next(r for r in reverse if r["event_id"]) == row
    orphan = next(r for r in reverse if not r["event_id"])
    assert "no_event" in orphan["status_codes"] and orphan["sound_name"] == "Track"


def test_container_target_inherited_position_custom_curve_and_bank_filter(saved):
    events = ET.parse(_event(saved))
    events.find(".//Action//ObjectRef").set("ID", guid(101))
    events.write(_event(saved))
    actor = ET.parse(_actor(saved))
    parent = actor.find(".//ActorMixer")
    _property(parent, "PositioningType", 1)
    _property(actor.find(".//Sound"), "OverridePositioning", "False")
    slot = ET.SubElement(ET.SubElement(parent, "ReferenceList"), "Reference", Name="Attenuation")
    slot.append(ET.fromstring(
        '<Custom><Attenuation Name="Local"><CurveUsageInfoList><VolumeDryUsage>'
        '<CurveUsageInfo Platform="Linked" CurveToUse="Custom"><Curve><PointList>'
        '<Point><XPos>0</XPos><YPos>0</YPos></Point>'
        '<Point><XPos>20</XPos><YPos>-77</YPos></Point>'
        '<Point><XPos>40</XPos><YPos>-77</YPos></Point>'
        '</PointList></Curve></CurveUsageInfo></VolumeDryUsage></CurveUsageInfoList></Attenuation></Custom>'))
    actor.write(_actor(saved))
    path = saved.parent / BANKS / "Banks.wwu"
    doc = ET.parse(path)
    for i, (name, target, mask) in enumerate([("Direct", 201, "1"), ("ViaUnit", 200, "3"),
                                                ("MediaOnly", 200, "4")]):
        bank = ET.SubElement(doc.find(".//ChildrenList"), "SoundBank", ID=guid(402 + i), Name=name)
        ET.SubElement(ET.SubElement(bank, "ObjectInclusionList"), "ObjectRef", ID=guid(target),
                      WorkUnitID=guid(200), Filter=mask)
    doc.write(path)
    with OfflineQueryEngine(saved) as engine:
        rows = engine.query(_query("event", "Play"))
        reverse, = engine.query(_query("wav", "Voices/German/Cloud.wav"))
    assert len(rows) == 3
    assert all(r["target_name"] == "Outdoor" and r["target_id"] == guid(101) for r in rows)
    assert all(r["bank_names"] == ["Direct", "ViaUnit"] for r in rows)
    assert all(r["excluded_bank_names"] == ["Atmosphere", "MediaOnly"] for r in rows)
    wind = next(r for r in rows if r["sound_id"] == guid(104))
    assert "no_audio_source" in wind["status_codes"]
    assert wind["positioning"] == "3D" and wind["positioning_owner_id"] == guid(101)
    assert (wind["attenuation_name"], wind["minimum_distance"], wind["minimum_volume"]) == ("Local", 20, -77)
    assert reverse["source_id"] == guid(106) and reverse["event_id"] == guid(201)


def test_referenced_attenuation_and_platform_specific_trim(saved):
    location = saved.parent / "Attenuations"
    location.mkdir()
    project = ET.parse(saved)
    ET.SubElement(project.find(".//PhysicalFolderList"), "PhysicalFolder", Path="Attenuations")
    project.write(saved)
    obj, children = unit(600, "Room", "Attenuations")
    ET.SubElement(children, "Attenuation", ID=guid(601), Name="Near")
    obj.write(location / "Room.wwu")
    doc = ET.parse(_actor(saved))
    sound = doc.find(".//Sound")
    _property(sound, "OverridePositioning", "True")
    _property(sound, "PositioningType", 1)
    attenuation = ET.SubElement(sound.find("ReferenceList"), "Reference", Name="Attenuation")
    ET.SubElement(attenuation, "ObjectRef", ID=guid(601), WorkUnitID=guid(600))
    _property(sound.find(".//AudioFileSource"), "TrimBegin", 1).set("Platform", "Windows")
    doc.write(_actor(saved))
    with OfflineQueryEngine(saved) as engine:
        rows = engine.query(_query("event", "Play"))
    row = next(r for r in rows if r["language"] == "SFX")
    assert row["positioning"] == "3D" and row["attenuation_id"] == guid(601)
    assert row["attenuation_path"].endswith(r"\Room\Near")
    assert row["actual_duration"] is None and "trim_query_failed" in row["status_codes"]
    assert "curve_unavailable" in row["status_codes"]


@pytest.mark.parametrize("kind,expected", [(2, "non_play"), (0, "unknown_action_type")])
def test_non_play_never_reported_as_playback(saved, kind, expected):
    doc = ET.parse(_event(saved))
    doc.find(".//Action/PropertyList/Property").set("Value", str(kind))
    doc.write(_event(saved))
    with OfflineQueryEngine(saved) as engine:
        row, = engine.query(_query("event", "Play"))
        reverse, = engine.query(_query("wav", "Voices/German/Cloud.wav"))
    assert expected in row["status_codes"] and not row["sound_id"] and not row["source_id"]
    assert not reverse["event_id"]
    assert ("event_unverified" if kind == 0 else "no_event") in reverse["status_codes"]


def test_wrong_target_unit_and_ambiguous_names_are_never_silently_joined(saved, monkeypatch):
    doc = ET.parse(_event(saved))
    doc.find(".//ObjectRef").set("WorkUnitID", guid(103))
    ET.SubElement(doc.find(".//ChildrenList"), "Event", Name="Play", ID=guid(210))
    doc.write(_event(saved))
    with OfflineQueryEngine(saved) as engine:
        rows = engine.query(_query("event", "Play"))
        assert {r["event_id"] for r in rows} == {guid(201), guid(210)}
        assert all("ambiguous_event" in r["status_codes"] and not r["sound_id"] for r in rows)
        assert "wrong_work_unit" in next(r for r in rows if r["event_id"] == guid(201))["status_codes"]
        candidates = engine.query(_query("wav", "Cloud.wav"))
        assert len(candidates) == 3
        assert all("ambiguous_wav" in r["status_codes"] for r in candidates)
        monkeypatch.setattr(offline, "MAX_MATCHED_EVENTS", 1)
        short, = engine.query(_query("event", "Play"))
        assert {"truncated", "event_limit"}.issubset(short["status_codes"])


def test_output_cap_cancellation_and_file_revalidation(saved, monkeypatch):
    monkeypatch.setattr(offline, "MAX_SOUND_RESULTS", 1)
    cancelled = False
    with OfflineQueryEngine(saved, lambda: cancelled) as engine:
        row, = engine.query(_query("event", "Play"))
        assert {"truncated", "row_limit"}.issubset(row["status_codes"])
        cancelled = True
        with pytest.raises(InterruptedError):
            engine.query(_query("event", "Play"))
        cancelled = False
    with pytest.raises(ValueError, match="Work Unit changed"):
        with OfflineQueryEngine(saved) as engine:
            engine.query(_query("event", "Play"))
            _event(saved).write_bytes(_event(saved).read_bytes() + b" ")


def test_duplicate_event_identity_cannot_mix_children(saved):
    doc = ET.parse(_event(saved))
    ET.SubElement(doc.find(".//ChildrenList"), "Event", Name="Another", ID=guid(201))
    doc.write(_event(saved))
    with OfflineQueryEngine(saved) as engine:
        row, = engine.query(_query("event", "Play"))
    assert not row["source_id"] and not row["sound_id"]
    assert {"ambiguous_event", "duplicate_definition"}.issubset(row["status_codes"])


@pytest.mark.parametrize("build,schema", VERIFIED_BUILDS.items())
def test_verified_modern_saved_profiles_resolve_spatialization(saved, build, schema):
    for path in [saved, *saved.parent.rglob("*.wwu")]:
        doc = ET.parse(path)
        doc.getroot().set("SchemaVersion", schema)
        if path == saved:
            doc.getroot().attrib.update(WwiseVersion=build[0], WwiseBuild=build[1])
        if path == _actor(saved):
            sound = doc.find(".//Sound")
            _property(sound, "OverridePositioning", "True")
            _property(sound, "3DSpatialization", 2)
        doc.write(path)
    migrate_container_layout(saved, schema)
    with OfflineQueryEngine(saved) as engine:
        rows = engine.query(_query("event", "Play"))
        if int(schema) >= 133:
            shared = engine.query(_query("wav", "SFX/Cloud.wav"))
            assert {r["source_id"] for r in shared} == {guid(105), guid(302)}
            track = next(r for r in shared if r["source_id"] == guid(302))
            assert track["sound_path"] == r"\Containers\Music (Migrated)\Score\Track"
    assert len(rows) == 2
    assert all(r["positioning"] == "3D" and r["positioning_owner_id"] == guid(102) for r in rows)
    assert all("no_attenuation" in r["status_codes"] for r in rows)


def test_untrusted_source_path_is_never_opened(saved, monkeypatch):
    actor = ET.parse(_actor(saved))
    actor.find(".//AudioFile").text = "../../outside.wav"
    actor.write(_actor(saved))
    probed = []
    monkeypatch.setattr(offline, "get_wav_duration", probed.append)
    with OfflineQueryEngine(saved) as engine:
        rows = engine.query(_query("event", "Play"))
    row = next(r for r in rows if r["language"] == "SFX")
    assert "no_wav_path" in row["status_codes"] and not row["wav_path"]
    assert len(probed) == 1 and Path(probed[0]).name == "Cloud.wav"
