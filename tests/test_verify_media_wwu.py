from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
import pytest
import soundfile as sf

from watt.scripts import verify_media_wwu as media


def source_tree(root):
    unit = root / media.RANDOM_UNIT
    unit.parent.mkdir(parents=True)
    tree = ET.Element("WorkUnit")
    children = ET.SubElement(ET.SubElement(tree, "RandomSequenceContainer", ID=media.CONTAINER), "ChildrenList")
    (root / media.WAV.parent).mkdir(parents=True)
    (root / media.WAV).write_bytes(b"probe")
    for i, guid in enumerate(media.CHILDREN):
        node = ET.SubElement(children, "Sound", Name=f"test{i}", ID=guid)
        source = ET.SubElement(ET.SubElement(node, "ChildrenList"), "AudioFileSource")
        ET.SubElement(source, "Language").text = "SFX"
        ET.SubElement(source, "AudioFile").text = f"test{i}.wav"
        (root / media.WAV.parent / f"test{i}.wav").write_bytes(bytes([i]))
    ET.SubElement(tree, "Sound", Name="unrelated")
    ET.ElementTree(tree).write(unit)
    (root / media.WAV.parent / "unrelated.wav").write_bytes(b"unrelated")
    return unit


def project_copy(directory):
    root = directory / "project"
    unit = root / media.UNIT
    unit.parent.mkdir(parents=True)
    unit.write_text(f'<WorkUnit><ChildrenList><Sound ID="{media.SEED}"><ChildrenList>'
                    '<AudioFileSource><AudioFile>old.wav</AudioFile><ConvertedFileIDList><File/>'
                    '</ConvertedFileIDList></AudioFileSource></ChildrenList><ActiveSourceList>'
                    '<ActiveSource/></ActiveSourceList></Sound></ChildrenList></WorkUnit>', encoding="utf8")
    project = root / media.PROJECT
    project.write_text('<Project><PhysicalFolder Path="Events"/></Project>', encoding="utf8")
    (root / media.WAV.parent).mkdir(parents=True)
    return SimpleNamespace(project=project, unit=unit, directory=directory)


def test_only_requested_sfx_and_container_enter_fresh_copy(tmp_path):
    source = tmp_path / "original"
    unit = source_tree(source)
    before = media.wm.hashes(source)
    run = project_copy(tmp_path / "run")
    container, files, hashes = media.extra_sources(source)
    assert len(files) == 4 and set(hashes) == {unit, *files.values()}
    media.prepare(run, container, files, hashes)
    assert media.wm.hashes(source) == before
    assert {p.relative_to(run.project.parent) for p in run.project.parent.rglob("*.wav")} == set(files)
    assert (run.project.parent / "Events").is_dir()
    assert {row.get("ID") for row in ET.parse(run.unit).iter("Sound")} == {media.SEED, media.MONO, *media.CHILDREN}
    with pytest.raises(RuntimeError, match="overwrite"):
        media.prepare(run, container, files, hashes)


@pytest.mark.parametrize("unsafe", ["../outside", "C:/outside", r"..\outside", "stream:other"])
def test_source_name_cannot_escape_sfx(tmp_path, unsafe):
    unit = source_tree(tmp_path)
    doc = ET.parse(unit)
    doc.find(".//Sound").set("Name", unsafe)
    doc.find(".//AudioFile").text = unsafe + ".wav"
    doc.write(unit)
    with pytest.raises(RuntimeError):
        media.extra_sources(tmp_path)


def test_rejects_source_as_work_unit_and_rechecks_input_hashes(tmp_path):
    source = tmp_path / "original"
    unit = source_tree(source)
    run = project_copy(tmp_path / "run")
    extras = media.extra_sources(source)
    original = run.unit
    run.unit = unit
    with pytest.raises(RuntimeError, match="layout"):
        media.prepare(run, *extras)
    run.unit = original
    (source / media.WAV).write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="WAV copy"):
        media.prepare(run, *extras)


def test_handoff_must_name_the_verified_copy_and_be_read_only(tmp_path):
    project = tmp_path / media.PROJECT
    request = {"target": {"mode": "ids", "ids": [media.CONTAINER]},
               "tool_params": {"project_file": str(project), "platforms": ["Windows"]},
               "behavior": {"backend": "wwu", "apply_fix": False}}
    plan = {"wwu_preview": request}
    media.check_handoff(plan, project)
    with pytest.raises(RuntimeError, match="handoff"):
        media.check_handoff(plan, tmp_path / "other.wproj")
    request["behavior"]["apply_fix"] = True
    with pytest.raises(RuntimeError, match="handoff"):
        media.check_handoff(plan, project)


def test_readback_requires_matching_effective_values_and_untouched_platforms():
    rows = [{"id": guid, "@Inclusion": not i, "@@Inclusion": not i} for i, guid in enumerate(media.CHILDREN)]
    media.check_cells(rows, "Windows", True)
    with pytest.raises(RuntimeError, match="Inclusion"):
        media.check_cells(rows, "Android", True)
    rows[2]["@@Inclusion"] = True
    with pytest.raises(RuntimeError, match="Inclusion"):
        media.check_cells(rows, "Windows", True)
    with pytest.raises(RuntimeError, match="duplicate"):
        media.check_cells([rows[0]] * 3, "Windows", True)


def test_downmix_checks_each_pcm_sample_and_backup_location(tmp_path):
    wav = tmp_path / "source.wav"
    backup = tmp_path / "source.wav.watt-mono-probe.bak"
    sf.write(backup, np.array([[0, 1], [2, 5], [-3, -6]], dtype=np.int16), 48000, format="WAV")
    sf.write(wav, np.array([0, 4, -4], dtype=np.int16), 48000)
    assert media.check_samples(wav, backup) == 3
    sf.write(wav, np.array([0, 3, -4], dtype=np.int16), 48000)
    with pytest.raises(RuntimeError, match="downmix samples"):
        media.check_samples(wav, backup)
    with pytest.raises(RuntimeError, match="outside"):
        media.check_samples(wav, tmp_path.parent / backup.name)

