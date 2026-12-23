"""Reduced projects for reference and recording tests must be isolated from Authoring."""
from xml.etree import ElementTree as ET

import pytest

from watt.scripts import verify_reference_wwu as probe


def _input(tmp_path, name="Original"):
    root = tmp_path / "source"
    root.mkdir()
    project = root / f"{name}.wproj"
    project.write_text(
        f'<WwiseDocument SchemaVersion="80"><ProjectInfo><Project Name="{name}" ID="{{project}}">'
        '<PhysicalFolder Path="Events"/></Project></ProjectInfo></WwiseDocument>', encoding="utf-8",
    )
    (root / "sample.wav").write_bytes(b"fixture")
    for folder, contents in [
        (probe.m.ACTOR, '<Sound ID="1"><AudioFileSource ID="2"/></Sound>'),
        ("Events", '<Event ID="3"><Action ID="4"/></Event>'),
    ]:
        (root / folder).mkdir()
        (root / folder / "Default.wwu").write_text(f"<WorkUnit>{contents}</WorkUnit>", encoding="utf-8")
    return project


@pytest.mark.parametrize("name", ["Original", "WATT_Validation"])
def test_only_the_copied_project_gets_validation_identity(tmp_path, name):
    project = _input(tmp_path, name)
    baseline = probe.m.hashes(project.parent)
    dest = tmp_path / "copy"
    result = probe.copy_inputs(project.parent, dest)
    assert list(dest.glob("*.wproj")) == [dest / probe.m.FIXTURE_PROJECT]
    node = ET.parse(result).find("ProjectInfo/Project")
    assert node.get("Name") == result.stem and node.get("ID") == "{project}"
    assert probe.m.hashes(project.parent) == baseline
    for path, digest in baseline.items():
        if not path.endswith(".wproj"):
            assert probe.m.hashes(dest)[path] == digest


def test_reject_output_under_input(tmp_path):
    source = _input(tmp_path).parent
    with pytest.raises(RuntimeError, match="inside the source"):
        probe.copy_inputs(source, source / "copy")
    assert not (source / "copy").exists()


@pytest.mark.parametrize("count", [0, 2])
def test_incomplete_or_ambiguous_bank_fixtures_identify_the_section(tmp_path, count):
    project = _input(tmp_path)
    directory = project.parent / "SoundBanks"
    directory.mkdir()
    content = "".join(f'<SoundBank ID="{i}"/>' for i in range(count))
    (directory / "Bank.wwu").write_text(f"<Root>{content}</Root>", encoding="utf-8")
    with pytest.raises(RuntimeError, match=f"one SoundBank in SoundBanks, found {count}"):
        probe.ids(project)
