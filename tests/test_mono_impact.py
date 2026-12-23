"""An Originals file may be shared beyond the requested Sound IDs."""
import wave
import xml.etree.ElementTree as ET

import pytest

from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.wwu_index import ACTOR, EVENTS, MUSIC
from .test_audio_checks_wwu import offline_tool
from . import test_wwu_references as wwu_references_fixtures
from .test_wwu_references import guid, _add_source

saved = wwu_references_fixtures.saved


@pytest.fixture
def project(saved):
    for name in ("SFX/Cloud.wav", "Voices/German/Cloud.wav"):
        path = saved.parent / "Originals" / name
        path.parent.mkdir(parents=True)
        with wave.open(str(path), "wb") as out:
            out.setparams((2, 2, 32000, 0, "NONE", ""))
            out.writeframes(b"\x20\x02\x10\x01" * 60)
    return saved


def request(project, ids=(102,), **options):
    return {"behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": [guid(n) for n in ids]},
            "tool_params": {"project_file": str(project), **options}}


def _preview(project, ids=(102,)):
    result = offline_tool(CheckMonoTool).run(request(project, ids), None)
    assert result.success, result.message
    return result.plan["impact"]


def test_impact_includes_music_inactive_voices_and_bank_exclusion_rules(project):
    before = {f: f.read_bytes() for f in project.parent.rglob("*") if f.is_file()}
    impact = _preview(project)
    assert impact["summary"] == dict(files=2, shared_files=1, sources=3, owners=2, outside_owners=1,
                                     active=1, inactive=1, unknown=1, events=1, banks=1, unresolved_paths=0)
    sfx, german = impact["files"]
    assert sfx["blockers"] == ["music_track", "outside_selection"]
    assert sfx["sources"][0]["platforms"] == ["Linked"]
    assert not sfx["sources"][1]["selected"]
    assert german["sources"] == [dict(owner=guid(102), source_guid=guid(106), language="German",
                                      selected=True, activity="inactive", platforms=[])]
    assert not german["blockers"]
    assert impact["owners"][1]["type"] == "MusicTrack"
    assert impact["actions"][0]["event"] == guid(201)
    assert impact["events"][0]["ancestors"] == [guid(200)]
    assert impact["banks"][0]["id"] == guid(401)
    assert [(r["kind"], r["target"], r["filter"]) for r in impact["bank_rules"]] == [
        ("inclusion", guid(200), 7), ("exclusion", guid(201), 3)]
    assert before == {f: f.read_bytes() for f in project.parent.rglob("*") if f.is_file()}


def test_impact_covers_ancestor_actions_platform_sources_and_changed_owners(project):
    (project.parent / MUSIC / "Score.wwu").unlink()
    event = project.parent / EVENTS / "Main.wwu"
    event.write_bytes(event.read_bytes().replace(guid(102).encode(), guid(101).encode()))
    actor = project.parent / ACTOR / "Main.wwu"
    doc = ET.parse(actor)
    active = doc.find(".//ActiveSourceList")
    active[0].set("Platform", "Windows")
    ET.SubElement(active, "ActiveSource", Platform="Android", ID=guid(106))
    doc.write(actor)
    result = _preview(project)
    assert result["actions"][0]["target"] == guid(101)
    assert guid(101) in result["owners"][0]["ancestors"]
    assert result["summary"]["shared_files"] == 0
    assert [row["sources"][0]["platforms"] for row in result["files"]] == [["Windows"], ["Android"]]
    other = project.parent / ACTOR / "Nested.wwu"
    doc = ET.parse(other)
    sound = doc.find(".//Sound")
    ET.SubElement(sound, "ChildrenList")
    _add_source(sound, 108)
    doc.write(other)
    assert _preview(project)["files"][0]["blockers"] == ["outside_selection"]
    both = _preview(project, (102, 104))
    assert both["summary"]["outside_owners"] == 0
    assert not both["files"][0]["blockers"]
    doc.find(".//ActiveSource").set("ID", guid(105))
    doc.write(other)
    assert _preview(project, (102, 104))["files"][0]["blockers"] == ["unresolved_active_source"]


def test_unusable_music_path_is_reported_not_treated_as_unshared(project):
    music = project.parent / MUSIC / "Score.wwu"
    doc = ET.parse(music)
    doc.find(".//AudioFile").text = "../SFX/Cloud.wav"
    doc.write(music)
    impact = _preview(project)
    assert impact["summary"]["unresolved_paths"] == 1
    assert impact["unresolved_sources"][0]["owner"] == guid(301)
    assert all(row["blockers"] == ["unresolved_originals_paths"] for row in impact["files"])
