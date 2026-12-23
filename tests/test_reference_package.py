"""Version-80 package previews are deterministic and cannot infer business choices."""
import json
from pathlib import Path
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest
import soundfile as sf

from watt.tools.smart_reference_copy.package import snapshot
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_smart_reference_offline import params, run, guid

sample = smart_reference_offline_fixtures.sample


@pytest.fixture
def voice(sample):
    path = sample.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    tree = ET.parse(path)
    for i, source in enumerate(tree.iter("AudioFileSource")):
        source.set("ShortID", str(5000+i))
    tree.write(path)
    folder = sample.parent / "Originals" / "SFX"
    folder.mkdir(parents=True)
    audio = folder / "Shared.wav"
    sf.write(audio, [0.0, 0.1] * 100, 48000)
    cfg = {"actor": guid(101), "event_folder": guid(201), "bank": guid(301), "template_sound": guid(111),
           "sounds": [{"wav": str(audio), "name": "Hello"}, {"wav": str(audio), "name": "World", "event": "Talk"}],
           "name": "Story", "target_dir": "Vo/Story", "actor_unit": "Dialog"}
    manifest = sample.parent / "recordings.json"
    manifest.write_text(json.dumps({"packages": [cfg]}), encoding="utf8")
    return params(sample, 101, mode="generate", manifest_file=str(manifest))


def test_manifest_preview(voice):
    result = run(voice)
    assert result.success, result.message
    plan = result.plan
    assert plan["summary"] == {"files": 6, "created_files": 3, "new_wavs": 2, "objects": 12}
    snap = snapshot(voice, lambda: False)
    assert plan["plan_id"] == snap.plan["plan_id"]
    entries = {path.name: data for path, (_, data) in snap.facts.candidates.items() if path.name != "Main.wwu"}
    xml = ET.fromstring(entries["Dialog.wwu"])
    assert xml.find(".//WorkUnit").get("OwnerID") == guid(100)
    assert [a.text for a in xml.iter("AudioFile")] == ["Hello.wav", "World.wav"]
    assert not any(p.exists() for p, pair in snap.facts.candidates.items() if pair[0] is None)
    assert plan["shared"] == [guid(401), guid(402)]
    assert len({r["guid"] for r in plan["changes"]}) == 12
    assert "Talk" in {r["target_value"] for r in plan["changes"]}


@pytest.mark.parametrize("key,value", [
    ("name", "Bank_301"), ("name", "../unsafe"), ("target_dir", "../Bad"),
    ("sounds", []), ("template_sound", guid(112)), ("bank", guid(302)),
    ("actor_parent", guid(201)), ("unknown", True), ("actor_unit", "Main"),
])
def test_no_guessing_on_invalid_manifest(voice, key, value):
    manifest = Path(voice["tool_params"]["manifest_file"])
    spec = json.loads(manifest.read_text())
    spec["packages"][0][key] = value
    manifest.write_text(json.dumps(spec), encoding="utf8")
    assert not run(voice).success
    assert not (manifest.parent / "Originals" / "SFX" / "Hello.wav").exists()


def test_duplicate_or_existing_audio_is_a_conflict(voice):
    path = Path(voice["tool_params"]["manifest_file"]).parent / "Originals" / "SFX" / "Hello.wav"
    path.write_bytes(b"existing")
    assert not run(voice).success
    assert path.read_bytes() == b"existing"
    voice["behavior"]["backend"] = "waapi"
    assert not run(voice).success


@pytest.fixture
def commit(tmp_path_factory, monkeypatch):
    journal = tmp_path_factory.mktemp("packages")
    monkeypatch.setattr("watt.tools.check_streaming.transaction.get_user_data_dir", lambda: journal)
    monkeypatch.setattr("watt.tools.check_streaming.authoring.ensure_project_closed", lambda p: None)

    def write(request, plan):
        confirmed = {**request, "behavior": {"backend": "wwu", "apply_fix": True, "plan_id": plan["plan_id"]}}
        assert not run(confirmed).success
        return SmartReferenceCopyTool().run(confirmed, Mock())
    return write


def test_generate_requires_fresh_audio_and_cannot_repeat(voice, commit):
    root = Path(voice["tool_params"]["project_file"]).parent
    plan = run(voice).plan
    audio = root / "Originals" / "SFX"
    sf.write(audio / "Shared.wav", [0.3, 0.2] * 100, 48000)
    assert not commit(voice, plan).success
    assert not (audio / "Hello.wav").exists()
    plan = run(voice).plan
    result = commit(voice, plan)
    assert result.success, result.message
    assert result.plan["verification"]["media_verified"] == 2
    assert (audio / "Hello.wav").read_bytes() == (audio / "Shared.wav").read_bytes()
    assert not commit(voice, plan).success
    assert not run(voice).success


def clone_request(voice):
    return params(voice["tool_params"]["project_file"], 101, 102, mode="clone", search="Voice",
                  replace="Test", event_scope_ids=[guid(201)], bank_scope_ids=[guid(301)])


def test_clone_active_links_and_originals(voice, commit):
    request = clone_request(voice)
    request["tool_params"].update(search="_", replace="_New_")
    root = Path(request["tool_params"]["project_file"]).parent
    path = root / "Events" / "Main.wwu"
    tree = ET.parse(path)
    tree.find(".//Folder").set("Name", "Voice_Shared")
    tree.write(path)
    result = run(request)
    assert result.success, result.message
    plan = result.plan
    assert len(plan["shared_media"]) == 1 and not plan["media"]
    result = commit(request, plan)
    assert result.success, result.message
    mapping = plan["mapping"]
    target = ET.parse(path).find(f".//Action[@ID='{mapping[guid(220)]}']//ObjectRef")
    assert target.get("ID") == mapping[guid(111)]
    assert target.get("WorkUnitID") == guid(100)
    assert not commit(request, plan).success


def test_clone_requires_exact_scope_and_rejects_partial_links(voice):
    request = clone_request(voice)
    request["tool_params"].update(search="_", replace="_New_")
    for key in ("event_scope_ids", "bank_scope_ids", "search"):
        partial = {k: v for k, v in request["tool_params"].items() if k != key}
        assert not run({**request, "tool_params": partial}).success
    request["tool_params"]["event_scope_ids"] = [guid(210)]
    assert not run(request).success


def test_failed_reload_restores_files_and_removes_new_media(voice, commit, monkeypatch):
    root = Path(voice["tool_params"]["project_file"]).parent
    plan = run(voice).plan
    original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    monkeypatch.setattr("watt.tools.smart_reference_copy.package._verify_created",
                        Mock(side_effect=ValueError("mismatch")))
    result = commit(voice, plan)
    assert not result.success and "mismatch" in result.message
    assert original == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
