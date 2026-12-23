"""Shared media identity, across batch lookup, standalone WEM and Bank tools."""
import xml.etree.ElementTree as ET

import pytest

from watt.tools.bank_evidence import read_bank_evidence
from watt.tools.file_drop_detect.bindings import language_from_path
from watt.tools.media_manifest import load_manifest, platform_from_path
from .test_bank_evidence import _bank, _manifest


def test_shared_lookups_agree_without_reparsing(tmp_path):
    file = _bank(tmp_path)
    index = load_manifest(_manifest(tmp_path))
    index.path.unlink()
    rows = index.lookup_bank_media(file, {10, 20, 30, 90}, bank_id=2084169529)
    assert rows[90]["status"] == "unresolved"
    evidence = read_bank_evidence(file, "Android", manifest=index)
    for row in evidence["media"]:
        result = rows[row["id"]]
        assert result["status"] == "matched"
        assert all(result[k] == row[k] for k in ("source_name", "source_path", "language", "storage"))
    assert index.lookup_wem("10.wem")["reason"] == "memory_only"
    assert index.lookup_wem("20.wem")["storage"] == "prefetch"
    assert index.lookup_wem("30.wem")["banks"] == ["Forest_Ambience"]
    assert index.lookup_wem("31.wem")["status"] == "not_in_xml"
    assert index.lookup_wem(tmp_path / "90.wem")["cleanup_verified"]
    assert not index.lookup_wem(tmp_path / "elsewhere" / "90.wem")["cleanup_verified"]
    assert index.lookup_bank_media(file, [20], bank_id=1)[20]["reason"] == "bank_id_mismatch"
    for options in (dict(platform="Android_High"), dict(language="English(US)")):
        assert index.lookup_wem("30.wem", **options)["status"] == "conflict"
        assert index.lookup_bank_media(file, [30], **options)[30]["status"] == "conflict"


def test_legacy_and_duplicate_bank_scopes(tmp_path):
    path = tmp_path / "SoundbanksInfo.xml"
    path.write_text("""<SoundBanksInfo><SoundBanks>
        <SoundBank><Path>FR/UI.bnk</Path><IncludedMemoryFiles>
        <File ID="0x10" Name="FR.wav"/></IncludedMemoryFiles></SoundBank>
        <SoundBank><Path>US/UI.bnk</Path><IncludedMemoryFiles>
        <File Id="16" Name="US.wav"/></IncludedMemoryFiles></SoundBank>
        </SoundBanks></SoundBanksInfo>""", encoding="utf-8")
    index = load_manifest(path)
    assert index.lookup_bank_media("UI.bnk", [16])[16]["status"] == "ambiguous"
    assert index.lookup_bank_media(tmp_path / "US/UI.bnk", [16])[16]["source_name"] == "US.wav"


def test_language_is_not_inferred_from_first_hit(tmp_path):
    path = _manifest(tmp_path)
    xml = ET.parse(path)
    node = ET.SubElement(xml.find("StreamedFiles"), "File", Id="90", Language="French")
    ET.SubElement(node, "ShortName").text = "French.wav"
    ET.SubElement(node, "Path").text = "French/f.wem"
    xml.write(path)
    index = load_manifest(path)
    assert index.lookup_wem("90.wem")["status"] == "ambiguous"
    selected = index.lookup_wem(tmp_path / "90.wem", language="SFX")
    assert selected["name"] == "sound_90.wav"
    assert not selected["cleanup_verified"]


def test_reject_malformed_or_cancelled(tmp_path):
    path = _manifest(tmp_path)
    with pytest.raises(InterruptedError):
        load_manifest(path, lambda: True)
    for invalid in ("<bad", "<WwiseDocument/>", "<!DOCTYPE x><SoundBanksInfo/>",
                    "<SoundBanksInfo>" + "<x>" * 2048 + "</x>" * 2048 + "</SoundBanksInfo>"):
        path.write_text(invalid, encoding="utf-8")
        with pytest.raises(ValueError, match="SoundbanksInfo.xml"):
            load_manifest(path)


def test_malformed_reference_list_never_permits_cleanup(tmp_path):
    path = _manifest(tmp_path)
    xml = ET.parse(path)
    ET.SubElement(xml.find(".//ReferencedStreamedFiles"), "Unknown", Id="90")
    xml.write(path)
    assert not load_manifest(path).lookup_wem(tmp_path / "90.wem")["cleanup_verified"]


@pytest.mark.parametrize(
    "markup",
    [
        '<ReferencedStreamedFiles xmlns="urn:other"><File Id="90"/></ReferencedStreamedFiles>',
        (
            '<IncludedEvents><Event><ReferencedStreamedFiles><File'
            ' Id="90"/></ReferencedStreamedFiles></Event></IncludedEvents>'
        ),
        '<FutureMedia><File Id="90"/></FutureMedia>',
    ],
)
def test_hidden_references_never_look_unused(tmp_path, markup):
    path = _manifest(tmp_path)
    xml = ET.parse(path)
    xml.find(".//SoundBank").append(ET.fromstring(markup))
    xml.write(path)
    index = load_manifest(path)
    row = index.lookup_wem(tmp_path / "90.wem")
    assert row["status"] == "unknown" and not row["cleanup_verified"]
    with pytest.raises(ValueError, match="Unsupported media"):
        read_bank_evidence(_bank(tmp_path), "Android", manifest=index)


def test_alternate_included_streams_agree_across_consumers(tmp_path):
    path = _manifest(tmp_path)
    xml = ET.parse(path)
    xml.find(".//ReferencedStreamedFiles").tag = "IncludedStreamedFiles"
    xml.write(path)
    index = load_manifest(path)
    assert index.lookup_wem("30.wem")["status"] == "referenced"
    result = read_bank_evidence(_bank(tmp_path), "Android", manifest=index)
    assert [r["id"] for r in result["media"] if r["streamed"]] == [20, 30]


def test_tier_identity_and_bank_language(tmp_path):
    assert platform_from_path("//depot/Android_High/Game.bnk") == "Android_High"
    assert language_from_path("//depot/Android_High/French/Game.bnk") == "French"
    assert language_from_path("//depot/Android_High/42.wem") == "SFX"
    assert platform_from_path(r"\\server\share\Android_High\Game.bnk") == "Android_High"
    assert platform_from_path("//depot/a/IOS_high/SFX/file.bnk") == "iOS_High"
    assert platform_from_path("WwiseAudio/OpenHarmony_Low/12.wem") == "OpenHarmony_Low"
    path = _manifest(tmp_path)
    xml = ET.parse(path)
    ET.SubElement(xml.find("StreamedFiles"), "File", Id="30", Language="French", Name="French.wav")
    xml.write(path)
    index = load_manifest(path)
    assert index.lookup_wem("30.wem", language="SFX")["banks"] == ["Forest_Ambience"]
    french = index.lookup_wem("30.wem", language="French")
    assert french["status"] == "conflict" and not french["banks"]


def test_bank_header_disambiguates_localized_manifest_variants(tmp_path):
    from copy import deepcopy

    bank, path = _bank(tmp_path), _manifest(tmp_path)
    tree = ET.parse(path)
    alternate = deepcopy(tree.find(".//SoundBank"))
    alternate.set("Language", "French")
    alternate.find("Path").text = "French/Forest_Ambience.bnk"
    tree.find("SoundBanks").insert(0, alternate)
    tree.write(path)
    info = load_manifest(path)
    assert read_bank_evidence(bank, "Android", manifest=info)["bank_language"] == "SFX"
    assert info.select_bank(tmp_path / "French" / bank.name).get("Language") == "French"
    assert info.lookup_bank_media(bank.name, [10])[10]["status"] == "ambiguous"
