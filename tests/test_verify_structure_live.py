"""Isolation, scope and evidence checks for the opt-in hierarchy matrix."""
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from watt.scripts import verify_structure_live as live


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "ExampleProject"
    project = root / "demo.wproj"
    put(project, r'''<WwiseDocument SchemaVersion="80"><Project>
        <PropertyList><Property Name="SoundBankPostGenerateCustomCmdLines"/>
        <Property Name="LicenseKey"/><Property Name="DefaultLanguage"/></PropertyList>
        <PhysicalFolderList><PhysicalFolder Path="Events"/>
        <PhysicalFolder Path="Actor-Mixer Hierarchy\Private"/></PhysicalFolderList>
        </Project></WwiseDocument>''')
    unit = live.Path(live.wm.ACTOR) / "Demo.wwu"
    sound = live.gid("Source")
    put(root / unit, f'''<WwiseDocument><WorkUnit ID="{live.gid('Unit')}" PersistMode="Standalone">
        <ChildrenList><Sound ID="{sound}"><ChildrenList>
        <AudioFileSource><Language>SFX</Language><AudioFile>sound.wav</AudioFile></AudioFileSource>
        </ChildrenList></Sound><Sound ID="{live.gid('Other')}"/></ChildrenList></WorkUnit></WwiseDocument>''')
    for file in (live.EVENTS, live.BANKS):
        put(root / file, "<WwiseDocument><WorkUnit><ChildrenList/></WorkUnit></WwiseDocument>")
    put(root / "Originals/SFX/sound.wav", "wav")
    return SimpleNamespace(source=project, unit=unit, sound=sound)


def test_copy_trims_settings_and_unrelated_sounds_without_mutating_source(tmp_path, source):
    target = tmp_path / "private"
    before = live.wm.hashes(source.source.parent)
    manifest = live.reduced_copy(source, target)
    assert len(manifest) == 5
    assert live.wm.hashes(source.source.parent) == before
    assert "LicenseKey" not in (target / source.source.name).read_text()
    assert "CustomCmd" not in (target / source.source.name).read_text()
    assert [sound.get("ID") for sound in ET.parse(target / source.unit).iter("Sound")] == [source.sound]
    assert not (target / "Originals/SFX/sound.wav").samefile(source.source.parent / "Originals/SFX/sound.wav")


def test_source_cannot_be_the_destination(source):
    with pytest.raises(RuntimeError, match="inside the source"):
        live.reduced_copy(source, source.source.parent / "unsafe")


def test_guard_rejects_wrong_project_path_before_calling_cli(source, tmp_path, monkeypatch):
    session = live.Session.__new__(live.Session)
    session.build = "2019.1.11.7296"
    session.owner = SimpleNamespace(pid=9)
    session.project = source.source
    session.project_id = "abc"
    session.call = lambda method: {"version": dict(year=2019, major=1, minor=11, build=7296)}
    session.rows = lambda *args: [{"id": "abc", "filePath": str(tmp_path / "other.wproj")}]
    monkeypatch.setattr(live.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected writer"))
    with pytest.raises(RuntimeError, match="Unexpected project"):
        session.cli("check_empty_structures", [source.sound], {}, plan={"live_plan_id": "abc"})


@pytest.mark.parametrize("value", ['Value="-6"/>', "><ValueList><Value>-6</Value></ValueList></Property>"])
def test_saved_volume_checks_local_value_in_both_forms(value):
    sound = ET.fromstring(f'<Sound><PropertyList><Property Name="Volume" {value}</PropertyList></Sound>')
    assert live.saved_volume(sound) == -6


def test_variant_preserves_media_and_external_refs_but_owns_its_active_source():
    owner = ET.fromstring('''<WorkUnit><ChildrenList><Sound ShortID="4" Name="S" ID="old">
        <ChildrenList><AudioFileSource ID="audio" ShortID="5"><AudioFile>s.wav</AudioFile></AudioFileSource>
        </ChildrenList><ActiveSourceList><ActiveSource ID="audio"/></ActiveSourceList>
        <ReferenceList><Reference><ObjectRef ID="bus"/></Reference></ReferenceList></Sound>
        </ChildrenList></WorkUnit>''')
    original = owner.find(".//Sound")
    before = ET.tostring(original)
    clone = live.variant(owner, "Group_01")
    assert ET.tostring(original) == before
    assert clone.get("ID") != original.get("ID")
    assert clone.find(".//AudioFile").text == "s.wav"
    audio = clone.find(".//AudioFileSource")
    assert audio.get("ID") == clone.find(".//ActiveSource").get("ID") != "audio"
    assert clone.find(".//ObjectRef").get("ID") == "bus"
    assert all("ShortID" not in obj.attrib for obj in (clone, audio))


def test_reference_fixture_and_readback_detect_dangling_bank(source):
    s = SimpleNamespace(project=source.source, unit=source.source.parent / source.unit, unit_id=live.gid("Unit"))
    tree = ET.parse(s.unit)
    tree.find(".//Sound").set("Name", "Effect")
    tree.write(s.unit)
    events = ET.parse(s.project.parent / live.EVENTS)
    events.find(".//WorkUnit").set("ID", live.gid("Events"))
    events.write(s.project.parent / live.EVENTS)
    _, event, bank = live.reference_fixture(s)
    s.children = lambda guid: [{"id": live.gid("WATT_Action")}]
    s.get = lambda *args: {"@Target": {"id": source.sound}}
    s.call = lambda *args: {"inclusions": [{"object": event, "filter": ["events", "media", "structures"]}]}
    live.check_refs(s, source.sound, event, bank)
    tree = ET.parse(s.project.parent / live.BANKS)
    tree.find(".//ObjectInclusionList/ObjectRef").set("ID", live.gid("missing"))
    tree.write(s.project.parent / live.BANKS)
    with pytest.raises(RuntimeError, match="Saved Event"):
        live.check_refs(s, source.sound, event, bank)


def test_snapshot_probe_fails_before_invoking_an_older_bundle():
    with pytest.raises(RuntimeError, match="repository CLI"):
        live.property_case(SimpleNamespace(prefix=["old.exe"]))
