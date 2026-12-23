from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from watt.scripts import verify_external_tools as ext


def template(root):
    folder = root / "template"
    folder.mkdir()
    (folder / "Project.wproj").write_text(
        '<WwiseDocument SchemaVersion="80"><MiscSettings>'
        '<MiscSettingEntry Name="Cache">.cache</MiscSettingEntry>'
        '<MiscSettingEntry Name="Originals">Originals</MiscSettingEntry></MiscSettings>'
        '<PhysicalFolder Path="Events"><WorkUnit ID="{WU}" Name="Events"/></PhysicalFolder>'
        '</WwiseDocument>', encoding="utf-8")
    (folder / "test.wav").write_bytes(b"fixture")
    actors = folder / ext.m.ACTOR
    actors.mkdir()
    (actors / "Sound.wwu").write_text(
        '<WwiseDocument ID="{actor}"><Sound Name="Click" ID="{sound}"/></WwiseDocument>', encoding="utf-8")
    return folder


def test_event_bound_only_in_disposable_project(tmp_path):
    source = template(tmp_path)
    (source / "settings.xml").write_text("ignored")
    before = ext.m.hashes(source)
    project = ext.clone(source, tmp_path / "copy")
    ext.prepare_event(project)
    assert not (project.parent / "settings.xml").exists()
    reference = ET.parse(project.parent / "Events/Events.wwu").find(".//ObjectRef")
    assert reference.attrib == {"ID": "{sound}", "Name": "Click", "WorkUnitID": "{actor}"}
    assert ext.m.hashes(source) == before
    with pytest.raises(FileExistsError):
        ext.clone(source, tmp_path / "copy")


def test_external_cache_and_bank_hooks_rejected(tmp_path):
    source = template(tmp_path)
    wproj = source / "Project.wproj"
    text = wproj.read_text()
    wproj.write_text(text.replace(".cache", "../other"))
    with pytest.raises(RuntimeError, match="paths"):
        ext.clone(source, tmp_path / "copy1")
    wproj.write_text(text.replace("</WwiseDocument>", "<SoundBankSettings/></WwiseDocument>"))
    with pytest.raises(RuntimeError, match="hooks"):
        ext.clone(source, tmp_path / "copy2")


def test_pin_rejects_another_server_or_project(monkeypatch, tmp_path):
    project = template(tmp_path) / "Project.wproj"
    owner = type("Server", (), {"pid": 22})()
    responses = iter([{"version": dict(year=2019, major=1, minor=11, build=7296, schema=94), "processId": 22},
                      {"return": [{"id": "other", "filePath": str(tmp_path / "other.wproj")}]}])
    monkeypatch.setattr(ext.m, "read_waapi", lambda *a: next(responses))
    with pytest.raises(RuntimeError, match="Wrong project"):
        ext.pin(owner, 19501, "2019.1.11.7296", project)


def test_work_unit_path_cannot_escape(tmp_path):
    with pytest.raises(RuntimeError, match="Unsafe"):
        ext.unit_path(tmp_path, ET.Element("WorkUnit", Name="../outside"))


def test_bank_consistency_clean_and_inconsistent(tmp_path):
    for name, data in (("initial", b"BKHDmedia"), ("streamed", b"BKHD")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "Verify.bnk").write_bytes(data)
    row = ext.consistency(tmp_path, tmp_path / "initial", tmp_path / "streamed")
    assert row["mismatch"] == ["R1", "R3", "R4"]
    assert row["complete"] == []


@pytest.mark.parametrize("group", ["IncludedMemoryFiles", "ReferencedStreamedFiles"])
def test_schema12_same_file_reused_by_two_events(tmp_path, group):
    from watt.tools.media_manifest import load_manifest

    xml = tmp_path / "SoundbanksInfo.xml"
    node = '<File Id="11" Language="SFX"><ShortName>Hit.wav</ShortName><Path>Hit.wem</Path></File>'
    event = f'<Event><{group}>{node}</{group}></Event>'
    markup = ('<SoundBanksInfo Platform="Windows" SchemaVersion="12">'
              f'<StreamedFiles>{node}</StreamedFiles><SoundBanks>'
              f'<SoundBank Id="44" Language="SFX"><ShortName>Verify</ShortName><IncludedEvents>{event}{event}'
              '</IncludedEvents></SoundBank></SoundBanks></SoundBanksInfo>')
    xml.write_text(markup)
    manifest = load_manifest(xml)
    row = manifest.lookup_bank_media("Verify.bnk", [11])[11]
    assert row["storage"] == ("embedded" if group == "IncludedMemoryFiles" else "streamed")
    assert row["status"] == "matched"
    xml.write_text(markup.replace(event, event.replace("Hit.wav", "Other.wav"), 1))
    assert load_manifest(xml).lookup_bank_media("Verify.bnk", [11])[11]["status"] == "ambiguous"
    xml.write_text(markup.replace(event, ""))
    assert not load_manifest(xml).lookup_wem(tmp_path / "11.wem")["cleanup_verified"]


def test_schema16_memory_loose_and_hidden_references(tmp_path):
    from watt.tools.media_manifest import load_manifest

    xml = tmp_path / "SoundbanksInfo.xml"
    markup = """<SoundBanksInfo SchemaVersion="16" SoundBankVersion="145" Platform="Windows">
    <RootPaths><ProjectRoot>../project</ProjectRoot></RootPaths>
    <SoundBanks><SoundBank Id="44" Language="SFX"><ShortName>Verify</ShortName>
    <Media><File Id="11" Language="SFX" Location="Memory" Streaming="false">
    <ShortName>A.wav</ShortName><CachePath>SFX/A.wem</CachePath></File>
    <File Id="12" Language="SFX" Location="Loose" Streaming="true">
    <ShortName>B.wav</ShortName><CachePath>SFX/B.wem</CachePath></File></Media>
    <Events><Event><MediaRefs><MediaRef Id="12"/></MediaRefs></Event></Events>
    </SoundBank></SoundBanks></SoundBanksInfo>"""
    xml.write_text(markup)
    index = load_manifest(xml)
    assert Path(index.project_root) == tmp_path.parent / "project"
    assert index.root.get("SoundbankVersion") == "145"
    assert index.lookup_wem("11.wem")["reason"] == "memory_only"
    assert index.lookup_wem("12.wem")["banks"] == ["Verify"]
    assert index.lookup_bank_media("Verify.bnk", [11])[11]["source_path"] == "SFX/A.wem"
    assert xml.read_text() == markup
    for invalid in (markup.replace("Loose", "Unknown"), markup.replace('MediaRef Id="12"', 'MediaRef Id="13"'),
                    markup.replace('Platform=', 'SoundbankVersion="154" Platform=')):
        xml.write_text(invalid)
        with pytest.raises(ValueError):
            load_manifest(xml)


def test_replay_reads_only_local_pinned_revisions(tmp_path):
    for name in ("base", "streamed"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "Verify.bnk").write_text(name)
        (folder / "SoundbanksInfo.xml").write_text(name + ".xml")
    replay = ext.BankReplay(tmp_path / "base", tmp_path / "streamed")
    dest = tmp_path / "download"
    dest.touch()
    for rev, name in [(2, "streamed"), (1, "base")]:
        replay.print_to(replay.bank, rev, dest)
        assert dest.read_text() == name
        change = replay.bank_revision_change(replay.bank, rev)
        assert change != rev
        replay.print_manifest_to(replay.manifest, change, dest)
        assert dest.read_text() == name + ".xml"
    with pytest.raises(RuntimeError, match="Unexpected Bank"):
        replay.print_to("//other/file.bnk", 1, dest)
    with pytest.raises(RuntimeError, match="Unexpected XML"):
        replay.print_manifest_to("//other/file.xml", 101, dest)
    assert dest.read_text() == "base.xml"


def test_modern_media_ids_use_their_platform_or_generic_entry_only():
    from watt.tools.bank_media import _effective_media

    source = ET.fromstring("""<AudioFileSource ShortID="999"><MediaIDList>
        <MediaID ID="21"/><MediaID Platform="Windows" ID="20"/>
        </MediaIDList></AudioFileSource>""")
    assert _effective_media(source, "Windows", "97") == (20, "platform")
    assert _effective_media(source, "Android", "123") == (21, "generic")
    with pytest.raises(ValueError, match="unexpected"):
        _effective_media(source, "Android", "80")
    group = source.find("MediaIDList")
    group.remove(group[0])
    with pytest.raises(ValueError, match="missing_media_id"):
        _effective_media(source, "Android", "97")
    ET.SubElement(source, "ConvertedFileIDList")
    with pytest.raises(ValueError, match="ambiguous"):
        _effective_media(source, "Windows", "97")
    with pytest.raises(ValueError, match="unexpected"):
        _effective_media(ET.fromstring('<AudioFileSource ShortID="999"/>'), "Windows", "97")
