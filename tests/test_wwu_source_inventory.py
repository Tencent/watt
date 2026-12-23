"""Regression cases for whole-project Originals coverage."""
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from watt.tools.wwu_source_inventory import collect_source_inventory


@pytest.fixture
def project(tmp_path):
    project_file = tmp_path / "Game.wproj"
    (tmp_path / "Actor-Mixer Hierarchy").mkdir()
    (tmp_path / "Interactive Music Hierarchy").mkdir()
    project_file.write_text(
        '<WwiseDocument Type="Project" SchemaVersion="80"><ProjectInfo><Project>'
        '<MiscSettings><MiscSettingEntry Name="Originals">Media</MiscSettingEntry></MiscSettings>'
        '<LanguageList><Language Name="SFX"/><Language Name="English(US)"/></LanguageList>'
        '<PhysicalFolderList><PhysicalFolder Path="Actor-Mixer Hierarchy"/>'
        '<PhysicalFolder Path="Interactive Music Hierarchy"/></PhysicalFolderList>'
        '</Project></ProjectInfo></WwiseDocument>', encoding="utf-8",
    )
    return project_file


def _unit(project, name, children, *, music=False, nested=False):
    folder = "Interactive Music Hierarchy" if music else "Actor-Mixer Hierarchy"
    tag = "InteractiveMusic" if music else "AudioObjects"
    mode = "Nested" if nested else "Standalone"
    path = project.parent / folder / (name + ".wwu")
    path.write_text(
        f'<WwiseDocument Type="WorkUnit" ID="{name}" SchemaVersion="80">'
        f'<{tag}><WorkUnit ID="{name}" PersistMode="{mode}"><ChildrenList>'
        f'{children}</ChildrenList></WorkUnit></{tag}></WwiseDocument>', encoding="utf-8",
    )
    return path


def _source(file, language="SFX"):
    return (f'<AudioFileSource ID="src"><Language>{language}</Language>'
            f'<AudioFile>{file}</AudioFile></AudioFileSource>')


@pytest.mark.parametrize("schema,track", [("133", "MusicTrack"), ("139", "Track")])
def test_containers_separates_sound_and_music_in_the_same_unit(tmp_path, schema, track):
    project = tmp_path / "Test.wproj"
    folder = tmp_path / "Containers"
    folder.mkdir()
    project.write_text(
        f'<WwiseDocument Type="Project" SchemaVersion="{schema}"><ProjectInfo><Project>'
        '<LanguageList><Language Name="SFX"/></LanguageList>'
        '<PhysicalFolderList><PhysicalFolder Path="Containers"/></PhysicalFolderList>'
        '</Project></ProjectInfo></WwiseDocument>', encoding="utf-8",
    )
    path = folder / "Mixed.wwu"
    path.write_text(
        f'<WwiseDocument Type="WorkUnit" ID="Mixed" SchemaVersion="{schema}">'
        '<Containers><WorkUnit ID="Mixed" PersistMode="Standalone"><ChildrenList>'
        f'<Sound><ChildrenList>{_source("rain.wav")}{_source("wind.wav")}</ChildrenList></Sound>'
        f'<{track}><ChildrenList>{_source("song.wav")}<MidiFileSource/></ChildrenList></{track}>'
        '</ChildrenList></WorkUnit></Containers></WwiseDocument>', encoding="utf-8",
    )
    result = collect_source_inventory(project)
    assert result.complete and result.multi_source_sounds == 1
    assert result.source_count == 3
    assert result.music_paths == {str(result.originals / "SFX/song.wav").lower()}
    assert result.sound_paths == {str(result.originals / "SFX" / name).lower() for name in ("rain.wav", "wind.wav")}
    tree = ET.parse(path)
    tree.find(f".//{track}/ChildrenList/MidiFileSource").tag = "UnknownFileSource"
    tree.write(path)
    assert not collect_source_inventory(project).complete


def test_inventory_protects_all_sources_including_music_and_inactive_voice_variants(project):
    _unit(project, "actor", '<WorkUnit ID="nested" PersistMode="Reference"/>')
    _unit(project, "nested",
          '<Sound><ChildrenList><SourcePlugin/>' + _source(r"Fx\Hit.WAV")
          + _source("line.wav", "English(US)") + '</ChildrenList></Sound>', nested=True)
    _unit(project, "music", "<MusicTrack><ChildrenList>" + _source("song.wav")
          + _source("Fx/hit.wav") + "</ChildrenList></MusicTrack>", music=True)
    result = collect_source_inventory(project)
    assert result.complete and result.issues == []
    assert result.originals == project.parent / "Media"
    assert result.work_unit_count == 3
    assert result.multi_source_sounds == 1
    assert result.source_count == 4
    assert result.music_paths - result.sound_paths == {str(result.originals / "SFX/song.wav").lower()}
    assert result.paths == {
        os.path.normpath(result.originals / relative).lower()
        for relative in ["SFX/Fx/Hit.WAV", "SFX/song.wav", "Voices/English(US)/line.wav"]
    }


@pytest.mark.parametrize("invalid,expected", [
    (_source("line.wav", "Unknown"), "unknown_source_language"),
    (_source(""), "invalid_audio_file"),
    (_source(r"..\outside.wav"), "invalid_audio_file"),
    (_source(r"C:\path\outside.wav"), "invalid_audio_file"),
    (_source("keep.wav."), "invalid_audio_file"),
    (_source("sub /keep.wav"), "invalid_audio_file"),
    ('<WorkUnit ID="lost" PersistMode="Reference"/>', "unresolved Work Unit"),
    ('<UnknownFileSource/>', "unknown source"),
])
def test_bad_reference_never_erases_known_paths_or_permits_moves(project, invalid, expected):
    _unit(project, "ok", "<Sound><ChildrenList>" + _source("keep.wav") + "</ChildrenList></Sound>")
    _unit(project, "bad", "<Sound><ChildrenList>" + invalid + "</ChildrenList></Sound>")
    result = collect_source_inventory(project)
    assert not result.complete
    assert any("bad.wwu" in issue and expected in issue for issue in result.issues)
    assert result.paths == {str(result.originals / "SFX/keep.wav").lower()}


@pytest.mark.parametrize("xml", ["<bad", "<Other/>", '<WwiseDocument Type="WorkUnit" SchemaVersion="444"/>'])
def test_unreadable_or_unknown_music_work_unit_is_a_coverage_gap(project, xml):
    path = _unit(project, "music", "", music=True)
    path.write_text(xml, encoding="utf-8")
    result = collect_source_inventory(project)
    assert not result.complete
    assert str(path) in result.issues[0]


def test_known_empty_project_and_missing_hierarchy_are_distinct(project):
    inventory = collect_source_inventory(project)
    assert inventory.complete and not inventory.paths
    (project.parent / "Interactive Music Hierarchy").rmdir()
    incomplete = collect_source_inventory(project)
    assert not incomplete.complete
    assert "Interactive Music Hierarchy" in incomplete.issues[0]


def test_declared_physical_subfolder_is_scanned_and_required(project):
    project.write_text(project.read_text(encoding="utf-8").replace(
        "</PhysicalFolderList>", r'<PhysicalFolder Path="ACTOR-MIXER hierarchy\UI"/></PhysicalFolderList>'
    ), encoding="utf-8")
    assert not collect_source_inventory(project).complete
    unit = _unit(project, "ui", "<Sound><ChildrenList>" + _source("key.wav") + "</ChildrenList></Sound>")
    folder = unit.parent / "UI"
    folder.mkdir()
    unit.rename(folder / unit.name)
    result = collect_source_inventory(project)
    assert result.complete
    assert result.paths == {str(result.originals / "SFX/key.wav").lower()}


def test_undeclared_music_directory_surfaces_its_work_unit_and_blocks_cleanup(project):
    unit = _unit(project, "song", "<MusicTrack><ChildrenList>" + _source("song.wav")
                 + "</ChildrenList></MusicTrack>", music=True)
    folder = unit.parent / "Nested" / "Unlisted"
    folder.mkdir(parents=True)
    path = unit.rename(folder / "song.WWU")
    result = collect_source_inventory(project)
    assert not result.complete
    assert any(str(path) in issue and "undeclared" in issue for issue in result.issues)
    assert result.music_paths == {str(result.originals / "SFX/song.wav").lower()}


def test_alias_of_custom_originals_to_another_project_directory_blocks_moves(project, monkeypatch):
    # Simulate a junction without needing Windows symlink privileges.
    configured = project.parent / "Media"
    resolve = Path.resolve

    def redirected(path, *args, **kwargs):
        if path == configured:
            return project.parent / "OtherMedia"
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", redirected)
    result = collect_source_inventory(project)
    assert not result.complete
    assert "Aliased Originals" in result.issues[0] and str(configured) in result.issues[0]


def test_missing_project_and_cancellation(project):
    assert not collect_source_inventory(project.with_name("gone.wproj")).complete
    with pytest.raises(InterruptedError):
        collect_source_inventory(project, cancelled=lambda: True)
