"""Resolvability alone is insufficient for authorizing package references."""
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from watt.tools.smart_reference_copy.package import snapshot
from watt.tools.wwu_index import ACTOR, BANKS, EVENTS
from . import test_reference_package as reference_package_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_reference_package import clone_request
from .test_smart_reference_offline import guid, run

sample = smart_reference_offline_fixtures.sample
voice = reference_package_fixtures.voice


def _path(params, hierarchy):
    return Path(params["tool_params"]["project_file"]).parent / hierarchy / "Main.wwu"


def _reject(params):
    root = Path(params["tool_params"]["project_file"]).parent
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = run(params)
    assert not result.success and not result.can_fix, result.message
    assert "plan_id" not in (result.plan or {})
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("mode", ["clone", "generate"])
def test_readable_project_is_not_implicit_package_approval(voice, monkeypatch, mode):
    from watt.tools.smart_reference_copy import package

    monkeypatch.setitem(package.PACKAGE_SCHEMAS, mode, set())
    _reject(clone_request(voice) if mode == "clone" else voice)
    voice["tool_params"] = {"project_file": voice["tool_params"]["project_file"], "mode": "analyze"}
    assert run(voice).plan["read_only"]


@pytest.fixture
def clone(voice):
    params = clone_request(voice)
    params["tool_params"].update(search="_", replace="_New_")
    path = _path(params, EVENTS)
    tree = ET.parse(path)
    tree.find(".//Folder").set("Name", "Voice_Shared")
    tree.write(path)
    # A valid baseline prevents unrelated scope or naming validation from
    # hiding a regression in the negative cases.
    baseline = run(params)
    assert baseline.success and baseline.plan.get("plan_id"), baseline.message
    return params


def test_clone_preserves_modern_media_ids_without_allocating_a_source_short_id():
    from watt.tools.smart_reference_copy.clone import _preserve_media

    project = ET.fromstring('<Project><Platforms><Platform Name="Windows"/></Platforms></Project>')
    source = ET.fromstring('<AudioFileSource><MediaIDList><MediaID ID="42"/></MediaIDList></AudioFileSource>')
    before = ET.tostring(source)
    assert _preserve_media(project, source, "97") == {"Windows": "42"}
    assert ET.tostring(source) == before
    source.set("ShortID", "9")
    with pytest.raises(ValueError, match="ShortID"):
        _preserve_media(project, source, "123")


def test_generation_allocates_fresh_media_and_requires_actor_routing(voice):
    project = Path(voice["tool_params"]["project_file"])
    for path in [project, *project.parent.rglob("*.wwu")]:
        tree = ET.parse(path)
        tree.getroot().set("SchemaVersion", "110")
        if path == project:
            tree.getroot().attrib.update(WwiseVersion="v2022.1.18", WwiseBuild="8567")
        for source in tree.iter("AudioFileSource"):
            original = source.attrib.pop("ShortID")
            ET.SubElement(ET.SubElement(source, "MediaIDList"), "MediaID", ID=original)
        tree.write(path)
    batch = snapshot(voice, lambda: False).facts
    data, = [pair[1] for path, pair in batch.candidates.items() if path.name == "Dialog.wwu"]
    doc = ET.fromstring(data)
    assert doc.get("SchemaVersion") == "110"
    sources = doc.findall(".//AudioFileSource")
    numbers = {source.find("MediaIDList/MediaID").get("ID") for source in sources}
    assert len(numbers) == 2 and not numbers.intersection({"5000", "5001"})
    assert all("ShortID" not in source.attrib for source in sources)
    path = _path(voice, ACTOR)
    tree = ET.parse(path)
    actor = tree.find(f".//ActorMixer[@ID='{guid(101)}']")
    actor.remove(actor.find("ReferenceList"))
    tree.write(path)
    _reject(voice)
    assert "OutputBus" in run(voice).message


@pytest.mark.parametrize("hierarchy,selector,target,label", [
    (EVENTS, ".//Action//ObjectRef", 121, "Shared"),
    (BANKS, ".//ObjectInclusionList/ObjectRef", 220, ""),
])
def test_clone_rejects_play_to_source_and_inclusion_of_action(clone, hierarchy, selector, target, label):
    path = _path(clone, hierarchy)
    tree = ET.parse(path)
    tree.find(selector).attrib.update(ID=guid(target), Name=label)
    tree.write(path)
    _reject(clone)


@pytest.mark.parametrize("problem", ["wrong_output_type", "owner_id", "extra_role", "platform"])
def test_generation_cannot_keep_unverified_template_links(voice, problem):
    path = _path(voice, ACTOR)
    tree = ET.parse(path)
    sound = tree.find(".//Sound")
    if problem == "wrong_output_type":
        sound.find(".//ObjectRef").attrib.update(Name="Voice_B_01", ID=guid(112), WorkUnitID=guid(100))
    elif problem == "owner_id":
        sound.set("OwnerID", guid(101))
    elif problem == "extra_role":
        ref = ET.SubElement(sound.find("ReferenceList"), "Reference", Name="Extra")
        ET.SubElement(ref, "ObjectRef", Name="Voice_A_01", ID=guid(111), WorkUnitID=guid(100))
    else:
        sound.find(".//ActiveSource").set("Platform", "Windows")
    tree.write(path)
    _reject(voice)


@pytest.mark.parametrize("number", [111, 121, 210, 220])
def test_each_generation_prototype_definition_must_be_unique(voice, number):
    path = _path(voice, ACTOR)
    tree = ET.parse(path)
    tree.find(f".//ActorMixer[@ID='{guid(120)}']").set("ID", guid(number))
    tree.write(path)
    _reject(voice)


def test_playlist_requires_a_direct_playable_child_even_when_both_roots_are_selected(clone):
    path = _path(clone, ACTOR)
    tree = ET.parse(path)
    parent = tree.find(f".//ActorMixer[@ID='{guid(101)}']")
    parent.tag = "RandomSequenceContainer"
    item = ET.SubElement(ET.SubElement(parent, "Playlist"), "ItemRef", ID=guid(111), Name="Voice_A_01")
    tree.write(path)
    preview = snapshot(clone, lambda: False)
    mapping = preview.plan["mapping"]
    output = ET.fromstring(preview.facts.candidates[path][1])
    target = output.find(f".//RandomSequenceContainer[@ID='{mapping[guid(101)]}']/Playlist/ItemRef")
    assert target.get("ID") == mapping[guid(111)] and target.get("Name") == "Voice_New_A_New_01"
    item.attrib.update(ID=guid(112), Name="Voice_B_01")
    tree.write(path)
    _reject(clone)


@pytest.mark.parametrize("problem", ["unknown", "duplicate", "active", "multiple_active"])
def test_clone_rejects_unresolved_platform_evidence(clone, problem):
    path = _path(clone, ACTOR)
    tree = ET.parse(path)
    if problem in {"unknown", "duplicate"}:
        files = ET.SubElement(tree.find(".//AudioFileSource"), "ConvertedFileIDList")
        if problem == "unknown":
            ET.SubElement(files, "File", ID="64", Platform="Unknown")
        else:
            ET.SubElement(files, "File", ID="64")
            ET.SubElement(files, "File", ID="65")
    elif problem == "active":
        tree.find(".//ActiveSource").set("Platform", "Windows")
    else:
        ET.SubElement(tree.find(".//ActiveSourceList"), "ActiveSource",
                      ID=guid(121), Name="Shared", Platform="Windows")
    tree.write(path)
    _reject(clone)


def test_clone_preserves_old_platform_fallback_after_allocating_a_new_source_id(clone):
    project = Path(clone["tool_params"]["project_file"])
    doc = ET.parse(project)
    platforms = ET.SubElement(doc.find(".//Project"), "Platforms")
    for platform in ("Windows", "Android"):
        ET.SubElement(platforms, "Platform", Name=platform)
    doc.write(project)
    path = _path(clone, ACTOR)
    tree = ET.parse(path)
    audio = tree.find(".//AudioFileSource")
    ET.SubElement(ET.SubElement(audio, "ConvertedFileIDList"), "File", ID="64", Platform="Windows")
    tree.write(path)
    preview = snapshot(clone, lambda: False)
    output = ET.fromstring(preview.facts.candidates[path][1])
    new = output.find(f".//AudioFileSource[@ID='{preview.plan['mapping'][guid(121)]}']")
    assert new.get("ShortID") not in {None, "64", audio.get("ShortID")}
    assert {f.get("Platform"): f.get("ID") for f in new.findall("ConvertedFileIDList/File")} == {
        "Windows": "64", "Android": audio.get("ShortID")}
