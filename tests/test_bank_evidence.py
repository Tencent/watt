"""Cross-check real BNK chunks against generated-style Wwise manifests."""
import struct
import xml.etree.ElementTree as ET

import pytest

from watt.tools.bank_evidence import name_id, read_bank_evidence


def _chunk(tag, data):
    return tag + struct.pack("<I", len(data)) + data


def _bank(tmp_path, entries=((10, 8), (20, 4))):
    file = tmp_path / "Forest_Ambience.bnk"
    payload = bytearray()
    index = bytearray()
    for media_id, size in entries:
        index.extend(struct.pack("<III", media_id, len(payload), size))
        payload.extend(b"x" * size)
    file.write_bytes(
        _chunk(b"BKHD", struct.pack("<III", 125, 2084169529, 393239870))
        + _chunk(b"DIDX", index) + _chunk(b"DATA", payload)
    )
    return file


def _manifest(tmp_path):
    root = ET.Element("SoundBanksInfo", Platform="Android", SoundbankVersion="125")
    ET.SubElement(ET.SubElement(root, "RootPaths"), "ProjectRoot").text = r"E:\SampleProject"
    streamed = ET.SubElement(root, "StreamedFiles")
    bank = ET.SubElement(ET.SubElement(root, "SoundBanks"), "SoundBank", Id="2084169529", Language="SFX")
    ET.SubElement(bank, "ShortName").text = "Forest_Ambience"
    ET.SubElement(bank, "ObjectPath").text = r"\SoundBanks\GameMode\Forest_Ambience"
    ET.SubElement(bank, "Path").text = "Forest_Ambience.bnk"
    ET.SubElement(ET.SubElement(bank, "IncludedEvents"), "Event",
                  Id="1320014010", Name="Play_Forest_Rain",
                  ObjectPath=r"\Events\Play_Forest_Rain")
    memory = ET.SubElement(bank, "IncludedMemoryFiles")
    refs = ET.SubElement(bank, "ReferencedStreamedFiles")
    for section, media_id in [(memory, 10), (memory, 20), (streamed, 20), (streamed, 30), (streamed, 90)]:
        node = ET.SubElement(section, "File", Id=str(media_id), Language="SFX")
        ET.SubElement(node, "ShortName").text = f"sound_{media_id}.wav"
        ET.SubElement(node, "Path").text = f"SFX/sound_{media_id}.wem"
        if section is memory and media_id == 20:
            ET.SubElement(node, "PrefetchSize").text = "4"
    for media_id in (20, 30):
        ET.SubElement(refs, "File", Id=str(media_id))
    path = tmp_path / "SoundbanksInfo.xml"
    ET.ElementTree(root).write(path)
    return path


def test_name_id_and_generated_bank_evidence(tmp_path):
    assert name_id("Forest_Ambience") == name_id("forest_ambience") == 2084169529
    assert name_id("Play_Forest_Rain") == 1320014010
    bank, info = _bank(tmp_path), _manifest(tmp_path)
    result = read_bank_evidence(bank, "Android", manifest=info)
    assert result["issues"] == []
    assert result["bank_id"] == 2084169529
    assert result["bank_name"] == "Forest_Ambience"
    assert result["object_path"] == r"\SoundBanks\GameMode\Forest_Ambience"
    assert result["project_root"] == r"E:\SampleProject"
    assert result["events"] == [{"id": 1320014010, "name": "Play_Forest_Rain",
                                 "path": r"\Events\Play_Forest_Rain"}]
    assert [(row["id"], row["storage"], row["size"], row["prefetch_size"]) for row in result["media"]] == [
        (10, "embedded", 8, 0), (20, "prefetch", 4, 4), (30, "streamed", 0, 0),
    ]
    streamed = result["media"][-1]
    assert streamed["source_name"] == "sound_30.wav" and streamed["language"] == "SFX"
    assert streamed["streamed"] and not streamed["in_didx"]


def test_didx_alone_never_implies_full_embedded_audio(tmp_path):
    _manifest(tmp_path)  # No implicit discovery, even beside the bank.
    result = read_bank_evidence(_bank(tmp_path), "iOS")
    assert result["evidence_scope"] == "didx_only"
    assert result["platform"] == "iOS" and result["manifest"] == ""
    assert result["events"] == []
    assert [(m["id"], m["size"]) for m in result["media"]] == [(10, 8), (20, 4)]
    assert all(m["storage"] == "unknown" and m["streamed"] is None for m in result["media"])


@pytest.mark.parametrize("invalid", ["platform", "id", "language", "name", "path", "version", "duplicate", "event"])
def test_identity_conflicts_reject_the_manifest(tmp_path, invalid):
    info = _manifest(tmp_path)
    tree = ET.parse(info)
    bank = tree.find("SoundBanks/SoundBank")
    if invalid == "platform":
        tree.getroot().set("Platform", "Android_High")
    elif invalid == "id":
        bank.set("Id", "111")
    elif invalid == "language":
        bank.set("Language", "English(US)")
    elif invalid == "name":
        bank.find("ShortName").text = "Other"
    elif invalid == "path":
        bank.find("Path").text = "Other.bnk"
    elif invalid == "version":
        tree.getroot().set("SoundbankVersion", "147")
    elif invalid == "duplicate":
        tree.find("SoundBanks").append(bank)
    elif invalid == "event":
        bank.find("IncludedEvents/Event").attrib.pop("ObjectPath")
    tree.write(info)
    with pytest.raises(ValueError):
        read_bank_evidence(_bank(tmp_path), "Android", manifest=info)


@pytest.mark.parametrize(
    "problem", ["stale", "repeated", "missing_stream", "prefetch_size", "language", "missing_name"]
)
def test_conflicts_remain_visible_without_losing_payloads(tmp_path, problem):
    info = _manifest(tmp_path)
    tree = ET.parse(info)
    memory = tree.find("SoundBanks/SoundBank/IncludedMemoryFiles")
    file = memory.find("File[@Id='20']")
    if problem == "stale":
        file.set("Id", "77")
    elif problem == "repeated":
        memory.append(file)
    elif problem == "missing_stream":
        tree.find("StreamedFiles").remove(tree.find("StreamedFiles/File[@Id='20']"))
    elif problem == "prefetch_size":
        file.find("PrefetchSize").text = "5"
    elif problem == "language":
        file.set("Language", "English(US)")
    elif problem == "missing_name":
        file.remove(file.find("ShortName"))
    tree.write(info)
    result = read_bank_evidence(_bank(tmp_path), "Android", manifest=info)
    rows = {row["id"]: row for row in result["media"]}
    assert result["issues"] and rows[20]["issues"]
    assert rows[20]["storage"] == "conflict" and rows[20]["size"] == 4
    assert rows[10]["storage"] == "embedded" and rows[30]["storage"] == "streamed"
    if problem == "stale":
        assert rows[77]["storage"] == "conflict" and not rows[77]["in_didx"]


def test_duplicate_didx_retains_both_records(tmp_path):
    result = read_bank_evidence(_bank(tmp_path, [(8, 3), (8, 7)]), "Android")
    assert len(result["media"]) == 2
    assert all(row["storage"] == "conflict" for row in result["media"])
    assert sorted(row["size"] for row in result["media"]) == [3, 7]


def test_cancelled_read_bad_bkhd_and_dtd_are_rejected(tmp_path):
    file, info = _bank(tmp_path), _manifest(tmp_path)
    with pytest.raises(InterruptedError):
        read_bank_evidence(file, "Android", manifest=info, cancelled=lambda: True)
    info.write_bytes(b"<!DOCTYPE SoundBanksInfo>" + info.read_bytes())
    with pytest.raises(ValueError, match="DTD"):
        read_bank_evidence(file, "Android", manifest=info)
    file.write_bytes(_chunk(b"BKHD", b"xxxx"))
    with pytest.raises(ValueError, match="BKHD"):
        read_bank_evidence(file, "Android")
