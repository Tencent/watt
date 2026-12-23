import wave
from unittest.mock import Mock
from uuid import UUID
from xml.etree import ElementTree as ET

import pytest

from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_mono.tool import CheckMonoTool


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


@pytest.fixture
def audio_project(tmp_path):
    project = tmp_path / "Audio.wproj"
    project.write_text(
        '<WwiseDocument Type="Project" SchemaVersion="80" WwiseVersion="v2017.1.9"><ProjectInfo><Project'
        f' ID="{guid(10)}"><LanguageList><Language Name="SFX"/><Language'
        ' Name="English(US)"/></LanguageList><MiscSettings><MiscSettingEntry'
        ' Name="Originals">CustomAudio</MiscSettingEntry></MiscSettings><PhysicalFolderList><PhysicalFolder'
        ' Path="Actor-Mixer Hierarchy"/></PhysicalFolderList></Project></ProjectInfo></WwiseDocument>',
        encoding="utf8",
    )
    folder = tmp_path / "Actor-Mixer Hierarchy"
    folder.mkdir()
    doc = ET.fromstring(
        f'<WwiseDocument Type="WorkUnit" SchemaVersion="80" ID="{guid(11)}"><AudioObjects>'
        f'<WorkUnit Name="Main" ID="{guid(11)}" PersistMode="Standalone"><ChildrenList>'
        f'<Sound Name="Mix" ID="{guid(1)}"><ChildrenList/></Sound>'
        '</ChildrenList></WorkUnit></AudioObjects></WwiseDocument>')
    children = doc.find(".//Sound/ChildrenList")
    for n, lang, file in ((2, "SFX", "mix.wav"), (3, "English(US)", "mix.wav"),
                          (4, "SFX", "missing.wav"), (5, "SFX", "corrupt.wav")):
        src = ET.SubElement(children, "AudioFileSource", Name=f"Src{n}", ID=guid(n))
        ET.SubElement(src, "Language").text = lang
        ET.SubElement(src, "AudioFile").text = file
    ET.SubElement(children, "SourcePlugin", Name="Sine", ID=guid(6))
    ET.ElementTree(doc).write(folder / "Main.wwu", encoding="utf8")
    originals = tmp_path / "CustomAudio"
    for relative, channels, amplitude in [("SFX/mix.wav", 2, 16384), ("Voices/English(US)/mix.wav", 1, 0)]:
        wav = originals / relative
        wav.parent.mkdir(parents=True)
        with wave.open(str(wav), "wb") as out:
            out.setparams((channels, 2, 16000, 0, "NONE", ""))
            out.writeframes(amplitude.to_bytes(2, "little") * channels * 80)
    (originals / "SFX/corrupt.wav").write_bytes(b"corrupt")
    return project


def offline_tool(tool_type):
    tool = tool_type()
    tool.safe_call_waapi = Mock(side_effect=AssertionError("Unexpected WAAPI call"))
    tool._resolve_target_objects = Mock(side_effect=AssertionError("Unexpected live target resolution"))
    return tool


def params(project, options):
    return {"behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": [guid(1)]},
            "tool_params": {"project_file": str(project), **options}}


@pytest.mark.parametrize(("tool_type", "options", "metric"), [
    (CheckLoudnessTool, {"threshold": -100.0}, "rms_dbfs"), (CheckMonoTool, {"target_channels": 1}, "channels")])
def test_live_and_disk_measure_each_source_and_report_skips(audio_project, tool_type, options, metric):
    tool = offline_tool(tool_type)
    request = params(audio_project, options)
    saved = tool.run(request, None)
    assert saved.success and not saved.can_fix, saved.message
    rows = {r["source_guid"]: r for r in saved.plan["coverage"]}
    assert len(rows) == 5
    assert rows[guid(2)]["status"] == "mismatched" and rows[guid(3)]["status"] == "matched"
    assert rows[guid(4)]["reason"] == "wav_missing" and rows[guid(5)]["reason"] == "wav_unreadable"
    assert rows[guid(6)]["reason"] == "plugin_source"
    if metric == "channels":
        assert rows[guid(2)][metric] == 2 and rows[guid(3)][metric] == 1
    else:
        assert rows[guid(2)][metric] == pytest.approx(-6.0206) and rows[guid(3)][metric] == -100
    sound = {"id": guid(1), "name": "Mix", "path": rows[guid(2)]["path"], "type": "Sound"}
    tool._resolve_target_objects = Mock(return_value=[sound])
    originals = audio_project.parent / "CustomAudio"
    files = [originals / p for p in ("SFX/mix.wav", "Voices/English(US)/mix.wav", "SFX/missing.wav", "SFX/corrupt.wav")]
    tool.safe_call_waapi = Mock(return_value={"return": [
        *[{"type": "AudioFileSource", "name": f"Src{n}", "id": guid(n), "sound_originalWavFilePath": str(path)}
          for n, path in enumerate(files, 2)],
        {"type": "SourcePlugin", "name": "Sine", "id": guid(6)},
    ]})
    online = tool.run({"target": request["target"], "tool_params": {**options, "include_descendants": False}}, None)
    assert online.success and online.plan["backend"] == "waapi"
    assert online.plan["coverage"] == [{k: v for k, v in row.items() if k != "work_unit"} for row in rows.values()]


@pytest.mark.parametrize("tool_type", [CheckMonoTool, CheckLoudnessTool])
def test_offline_never_offers_conversion_recovery_or_falls_back(audio_project, tool_type):
    tool = offline_tool(tool_type)
    request = params(audio_project, {})
    for intent in ({"apply_fix": True}, {"recover": True}, {"plan_id": "1" * 64}, {"dry_run": False}):
        result = tool.run({**request, "behavior": {"backend": "wwu", **intent}}, None)
        assert not result.success and not result.can_fix
    request["target"]["ids"] = [guid(99), guid(1), guid(1)]
    coverage = tool.run(request, None).plan["coverage"]
    assert len(coverage) == 6 and coverage[-1]["reason"] == "object_not_found"
    assert not tool.run({**request, "target": {"mode": "paths", "paths": ["anything"]}}, None).success


def test_offline_partial_failure_and_cancel(audio_project, monkeypatch):
    tool = offline_tool(CheckLoudnessTool)
    unit = audio_project.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    doc = ET.parse(unit)
    doc.find(f".//AudioFileSource[@ID='{guid(2)}']/AudioFile").text = "../outside.wav"
    doc.write(unit)
    request = params(audio_project, {})
    rows = tool.run(request, None).plan["coverage"]
    assert rows[0]["reason"].startswith("unsupported_relative_path") and rows[1]["status"] == "matched"

    cancelled = False
    def cancel_while_measuring(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return None
    tool.is_cancelled = lambda: cancelled
    monkeypatch.setattr("watt.core.audio_utils.get_wav_rms", cancel_while_measuring)
    result = tool.run(request, None)
    assert not result.success and "cancel" in result.message.lower()
