"""File detection CLI uses local SoundBank metadata and never opens panel actions."""
import struct
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.file_drop_detect.tool import FileDropDetectTool


@pytest.fixture
def generated(tmp_path):
    xml = tmp_path / "SoundbanksInfo.xml"
    xml.write_text(
        """<SoundBanksInfo><StreamedFiles>
        <File Id="11" Name="Wind"/><File Id="22" Name="Unused"/>
        </StreamedFiles><SoundBanks><SoundBank Id="7" Name="Weather">
        <ReferencedStreamedFiles><File Id="11"/></ReferencedStreamedFiles>
        </SoundBank></SoundBanks></SoundBanksInfo>""",
        encoding="utf-8",
    )
    (tmp_path / "11.wem").touch()
    (tmp_path / "Weather.bnk").write_bytes(struct.pack("<4sIIII", b"BKHD", 12, 145, 7, 0))
    return tmp_path


def test_cli_reads_single_bank_and_wem_or_batch_without_interactive_actions(generated, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Read-only CLI detection reached a GUI or Perforce operation")

    for method in (
        "_build_p4_local_mapping", "_show_batch_result_dialog", "_select_object_in_wwise",
        "_inspect_dropped_bank", "show_info_bar",
    ):
        monkeypatch.setattr(FileDropDetectTool, method, forbidden)
    with closing(AgentRuntime(artifact_dir=generated / "artifacts")) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        runner = HeadlessToolRunner(runtime)
        wem = runner.run_tool("file_drop_detect", {"tool_params": {"file_path": str(generated / "11.wem")}})
        assert wem["success"] and wem["items"][0]["banks"] == ["Weather"]
        assert wem["items"][0]["name"] == "Wind"

        bnk = runner.run_tool("file_drop_detect", {"tool_params": {"file_path": str(generated / "Weather.bnk")}})
        assert bnk["success"] and bnk["items"][0]["streamed_files"] == ["11"]
        assert bnk["items"][0]["binary"]["bank_id"] == 7

        paths = [str(generated / name) for name in ("11.wem", "22.wem", "33.wem", "second copy/11.wem")]
        batch = runner.run_tool("file_drop_detect", {"tool_params": {
            "mode": "batch", "file_paths": paths, "soundbanks_info": str(generated / "SoundbanksInfo.xml"),
        }})
        assert batch["success"]
        assert [(row["wem_id"], row["status"]) for row in batch["items"]] == [
            ("11", "referenced"), ("22", "unreferenced"), ("33", "not_in_xml"),
        ]
        assert batch["items"][0]["all_paths"] == [paths[0], paths[-1]]


def test_bnk_without_metadata_returns_binary_structure(tmp_path, monkeypatch):
    bank = tmp_path / "Weather.bnk"
    bank.write_bytes(struct.pack("<4sIIII", b"BKHD", 12, 145, 7, 0))
    tool = FileDropDetectTool()
    monkeypatch.setattr(tool, "_find_soundbanks_info_xml", lambda *args, **kwargs: None)
    result = tool.run({"tool_params": {"file_path": str(bank)}}, None)
    assert result.success
    assert result.items[0]["binary"]["version"] == 145
    assert result.items[0]["binary"]["media_count"] == 0


def test_failed_implicit_manifest_can_fall_back_to_waapi_and_locates_only_on_gui(tmp_path):
    wem = tmp_path / "11.wem"
    wem.touch()
    (tmp_path / "SoundbanksInfo.xml").write_text("<Unrelated/>", encoding="utf-8")
    source = {"id": "source", "shortId": 11, "name": "Wind.wav", "parent": {"id": "sound"}}
    sound = {"id": "sound", "name": "Wind", "type": "Sound"}
    tool = FileDropDetectTool()
    tool._waapi_helper = SimpleNamespace(is_connected=lambda: True)
    tool.safe_call_waapi = MagicMock(side_effect=[{"return": [source]}, {"return": [sound]}] * 2)
    tool._select_object_in_wwise = MagicMock()
    params = {"tool_params": {"file_path": str(wem)}}
    result = tool.run(params, None)
    assert result.success and result.items[0]["sound"]["id"] == "sound"
    assert "Unrelated" in result.message
    tool._select_object_in_wwise.assert_not_called()
    tool._param_widget = SimpleNamespace(current_mode="single", dropped_file=str(wem))
    page = object()
    assert tool.execute(page).success
    tool._select_object_in_wwise.assert_called_once_with("sound", page)


def test_batch_rejects_invalid_input_and_unreadable_metadata(tmp_path):
    tool = FileDropDetectTool()
    assert "target" not in tool.get_param_schema()["properties"]
    assert not tool.validate_params({"target": {"mode": "selection"}, "tool_params": {"file_path": "11.wem"}})[0]
    assert not tool.validate_params({"tool_params": {"file_path": "invalid.txt"}})[0]
    assert not tool.validate_params({"tool_params": {"mode": "batch", "file_paths": []}})[0]
    assert not tool.validate_params({"tool_params": {"file_path": "11.wem", "delete": True}})[0]
    xml = tmp_path / "SoundbanksInfo.xml"
    xml.write_text("<bad", encoding="utf-8")
    result = tool.run({"tool_params": {"mode": "batch", "file_paths": ["11.wem"], "soundbanks_info": str(xml)}}, None)
    assert not result.success and not result.items and str(xml) in result.message


@pytest.mark.parametrize("extra", [
    {"mode": "trash"}, {"delete": True}, {"file_paths": ["11.wem"]}, {"mode": "batch", "file_paths": ["11.wem"]},
])
def test_direct_noninteractive_run_obeys_same_validation_as_runner(extra):
    tool = FileDropDetectTool()
    params = {"tool_params": {"file_path": "11.wem", **extra}}
    valid, error = tool.validate_params(params)
    assert not valid
    result = tool.run(params, SimpleNamespace(interactive=False))
    assert not result.success and result.message == error


@pytest.mark.parametrize("filename", ["11.wem", "Weather.bnk"])
@pytest.mark.parametrize("contents", ["<bad", "<WwiseDocument/>"])
def test_single_reports_bad_explicit_metadata_even_with_valid_binary(generated, filename, contents):
    xml = generated / "other.xml"
    xml.write_text(contents, encoding="utf-8")
    result = FileDropDetectTool().run({"tool_params": {
        "file_path": str(generated / filename), "soundbanks_info": str(xml),
    }}, None)
    assert not result.success and not result.items
    assert str(xml) in result.message
    assert ("line 1" if contents == "<bad" else "WwiseDocument") in result.message


def test_auto_detected_bad_manifest_fails_wem_but_preserves_valid_bnk_result(generated):
    xml = generated / "SoundbanksInfo.xml"
    xml.write_text("<Unrelated/>", encoding="utf-8")
    tool = FileDropDetectTool()
    wem = tool.run({"tool_params": {"file_path": str(generated / "11.wem")}}, None)
    assert not wem.success and not wem.items and "Unrelated" in wem.message
    bank = tool.run({"tool_params": {"file_path": str(generated / "Weather.bnk")}}, None)
    assert bank.success and bank.items[0]["binary"]["bank_id"] == 7
    assert "Unrelated" in bank.message


def test_bank_reference_without_streamed_file_entry_matches_in_both_modes(generated):
    xml = generated / "SoundbanksInfo.xml"
    xml.write_text(xml.read_text(encoding="utf-8").replace('<File Id="11" Name="Wind"/>', ''), encoding="utf-8")
    path = str(generated / "11.wem")
    tool = FileDropDetectTool()
    for values in ({"file_path": path}, {"mode": "batch", "file_paths": [path]}):
        result = tool.run({"tool_params": values}, None)
        assert result.success
        assert result.items[0]["status"] == "referenced"
        assert result.items[0]["banks"] == ["Weather"]


def test_offline_runner_distinguishes_missing_metadata_from_unknown_wem_id(tmp_path, monkeypatch):
    wem = tmp_path / "456.wem"
    wem.touch()
    params = {"tool_params": {"file_path": str(wem)}}
    with closing(AgentRuntime(artifact_dir=tmp_path / "artifacts")) as runtime:
        runner = HeadlessToolRunner(runtime)

        def unexpected_query(*args, **kwargs):
            pytest.fail("An offline WEM lookup tried to call WAAPI")

        monkeypatch.setattr(FileDropDetectTool, "safe_call_waapi", unexpected_query)
        missing = runner.run_tool("file_drop_detect", params)
        assert not missing["success"] and not missing["items"]
        assert "456.wem" in missing["message"]
        assert "tool_params.soundbanks_info" in missing["message"]

        (tmp_path / "SoundbanksInfo.xml").write_text("<SoundBanksInfo/>", encoding="utf-8")
        unknown = runner.run_tool("file_drop_detect", params)
        assert unknown["success"] and unknown["items"][0]["status"] == "not_in_xml"


def _generated_wem(root, platform, *, bank="Menu", language="SFX", declared=None, referenced=True):
    folder = root / "WwiseAudio" / platform
    wem = (folder if language == "SFX" else folder / language) / "11.wem"
    wem.parent.mkdir(parents=True, exist_ok=True)
    wem.write_bytes(b"WEM")
    xml = folder / "SoundbanksInfo.xml"
    reference = '<ReferencedStreamedFiles><File Id="11"/></ReferencedStreamedFiles>' if referenced else ""
    xml.write_text(f"""<SoundBanksInfo Platform="{declared or platform}">
        <RootPaths><ProjectRoot>{root}</ProjectRoot></RootPaths>
        <StreamedFiles><File Id="11" Language="{language}">
        <ShortName>{bank}.wav</ShortName><Path>converted/{bank}.wem</Path>
        </File></StreamedFiles><SoundBanks><SoundBank Id="7" Name="{bank}" Language="{language}">
        {reference}</SoundBank></SoundBanks></SoundBanksInfo>""", encoding="utf-8")
    return str(wem), str(xml)


def test_batch_binds_each_input_to_its_own_project_platform_and_manifest(tmp_path, monkeypatch):
    from watt.tools import media_manifest

    android, xml_a = _generated_wem(tmp_path / "A", "Android", bank="Old")
    high, xml_h = _generated_wem(tmp_path / "A", "Android_High", bank="New", referenced=False)
    other, xml_b = _generated_wem(tmp_path / "B", "Android", bank="Other")
    ios, xml_i = _generated_wem(tmp_path / "A", "iOS_Low", bank="Mobile", language="French")
    missing = tmp_path / "A" / "WwiseAudio" / "iOS" / "11.wem"
    missing.parent.mkdir(parents=True)
    missing.touch()
    broken, xml_broken = _generated_wem(tmp_path / "C", "Android")
    (tmp_path / "C" / "WwiseAudio" / "Android" / "SoundbanksInfo.xml").write_text("<x", encoding="utf-8")
    loader = MagicMock(wraps=media_manifest.load_manifest)
    monkeypatch.setattr(media_manifest, "load_manifest", loader)
    tool = FileDropDetectTool()
    batch = tool.run({"tool_params": {"mode": "batch", "file_paths": [
        android, high, other, ios, str(missing), broken, android.replace("11.wem", "33.wem"),
    ]}}, None)
    assert batch.success and len(batch.items) == 7
    assert loader.call_count == 5
    rows = {row["path"]: row for row in batch.items}
    assert rows[android]["banks"] == ["Old"] and rows[android]["soundbanks_info"] == xml_a
    assert rows[other]["banks"] == ["Other"] and rows[other]["soundbanks_info"] == xml_b
    assert rows[high]["status"] == "unreferenced" and rows[high]["soundbanks_info"] == xml_h
    assert rows[high]["local_paths"] == [high] and rows[high]["source_path"] == "converted/New.wem"
    assert rows[ios]["language"] == "French" and rows[ios]["soundbanks_info"] == xml_i
    assert rows[str(missing)]["status"] == "unknown" and not rows[str(missing)]["banks"]
    assert rows[broken]["status"] == "unknown" and xml_broken in rows[broken]["manifest_error"]
    assert all(not item["cleanup_verified"] for item in batch.items)
    for path in [android, high, other, ios]:
        single = tool.run({"tool_params": {"file_path": path}}, None)
        assert single.success
        for key in ("status", "banks", "platform", "language", "soundbanks_info", "project_root"):
            assert single.items[0][key] == rows[path][key]


@pytest.mark.parametrize("platform,baseline", [("Android_High", "Android"), ("iOS_Low", "iOS")])
def test_same_id_with_baseline_manifest_never_matches_tier(tmp_path, platform, baseline):
    wem, xml = _generated_wem(tmp_path, platform, declared=baseline)
    tool = FileDropDetectTool()
    for values in ({"file_path": wem}, {"mode": "batch", "file_paths": [wem]}):
        row = tool.run({"tool_params": values}, None).items[0]
        assert row["status"] == "conflict" and row["reason"] == "platform_mismatch"
        assert not row["banks"] and not row["cleanup_verified"]
    bnk = tmp_path / "WwiseAudio" / platform / "Menu.bnk"
    bnk.write_bytes(struct.pack("<4sIIII", b"BKHD", 12, 145, 7, 0))
    result = tool.run({"tool_params": {"file_path": str(bnk), "soundbanks_info": xml}}, None)
    assert not result.success and "platform" in result.message.lower()


def test_explicit_manifest_cannot_override_a_different_project_or_language(tmp_path):
    _, xml = _generated_wem(tmp_path / "A", "Windows")
    other, _ = _generated_wem(tmp_path / "B", "Windows", bank="Other")
    spanish, _ = _generated_wem(tmp_path / "C", "Windows", language="Spanish")
    tool = FileDropDetectTool()
    for values, reason in [
        ({"file_path": other, "platform": "Windows", "soundbanks_info": xml}, "different_manifest"),
        ({"file_path": spanish, "language": "French"}, "language_mismatch"),
    ]:
        row = tool.run({"tool_params": values}, None).items[0]
        assert row["status"] == "conflict" and row["reason"] == reason
        assert not row["banks"] and not row["cleanup_verified"]


def test_shared_id_in_two_languages_keeps_only_corresponding_bank_names(tmp_path):
    folder = tmp_path / "WwiseAudio" / "iOS_Low"
    names = {"French": "Bonjour", "English(US)": "Hello"}
    streams, banks, paths = [], [], []
    for i, (language, name) in enumerate(names.items(), start=1):
        file = folder / language / "11.wem"
        file.parent.mkdir(parents=True)
        file.touch()
        paths.append(str(file))
        streams.append(f'<File Id="11" Language="{language}"><ShortName>{name}.wav</ShortName></File>')
        banks.append(f'<SoundBank Id="{i}" Language="{language}" Name="{name}">'
                     '<ReferencedStreamedFiles><File Id="11"/></ReferencedStreamedFiles></SoundBank>')
    (folder / "SoundbanksInfo.xml").write_text(
        f'<SoundBanksInfo Platform="iOS_Low"><StreamedFiles>{"".join(streams)}</StreamedFiles>'
        f'<SoundBanks>{"".join(banks)}</SoundBanks></SoundBanksInfo>', encoding="utf-8")
    result = FileDropDetectTool().run({"tool_params": {"mode": "batch", "file_paths": paths}}, None)
    assert result.success and len(result.items) == 2
    for row in result.items:
        name = names[row["language"]]
        assert row["banks"] == [name] and row["audio_object"] == name + ".wav"


def test_single_bank_project_mapping_keeps_full_evidence_and_never_uses_live_lookup(generated, monkeypatch):
    from watt.tools import bank_media

    project = generated / "Game.wproj"
    project.touch()
    params = {"file_path": str(generated / "Weather.bnk"), "project_file": str(project),
              "platform": "Windows", "soundbanks_info": str(generated / "SoundbanksInfo.xml")}
    rows = [{"id": 11, "status": "matched", "storage": "streamed", "evidence": "platform",
             "owner_name": "Wind", "source_name": "Wind.wav"},
            {"id": 12, "status": "conflict", "storage": "conflict", "reason": "name"}]
    plan = {"backend": "wwu", "read_only": True, "coverage": rows, "bank_name": "Weather",
            "issues": ["mismatch"], "platform": "Windows", "summary": {"matched": 1, "conflict": 1}}
    mapper = MagicMock(return_value=plan)
    monkeypatch.setattr(bank_media, "map_bank_media", mapper)
    with closing(AgentRuntime(artifact_dir=generated / "artifacts")) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", MagicMock(side_effect=AssertionError("online")))
        result = HeadlessToolRunner(runtime).run_tool("file_drop_detect", {"tool_params": params})
        assert result["success"] and result["items"] == rows and result["plan"] == plan
    assert mapper.call_args.args == (str(project), params["file_path"], "Windows")
    assert mapper.call_args.kwargs["soundbanks_info"] == params["soundbanks_info"]
    assert callable(mapper.call_args.kwargs["cancelled"])
    mapper.side_effect = ValueError("wrong project")
    failed = FileDropDetectTool().run({"tool_params": params}, None)
    assert not failed.success and "wrong project" in failed.message
    del params["platform"]
    assert not FileDropDetectTool().validate_params({"tool_params": params})[0]


def test_waapi_is_only_a_hint_and_does_not_scan_all_sounds_or_select_duplicates(tmp_path):
    wem = tmp_path / "11.wem"
    wem.touch()
    source = {"id": "s1", "type": "AudioFileSource", "shortId": 11, "parent": {"id": "owner"}}
    tool = FileDropDetectTool()
    tool._waapi_helper = SimpleNamespace(is_connected=lambda: True)
    tool._param_widget = SimpleNamespace(current_mode="single", dropped_file=str(wem))
    tool._select_object_in_wwise = MagicMock()
    for sources in ([], [{"type": "Sound", "shortId": 11}], [source, dict(source, id="s2")]):
        tool.safe_call_waapi = MagicMock(return_value={"return": sources})
        result = tool.execute(object())
        assert tool.safe_call_waapi.call_count == 1
        tool._select_object_in_wwise.assert_not_called()
        if len(sources) == 2:
            row = result.items[0]
            assert row["status"] == "ambiguous" and row["evidence"] == "waapi_short_id"
            assert row["confidence"] == "low" and not row["cleanup_verified"]
        else:
            assert not result.success
    tool.safe_call_waapi = MagicMock(side_effect=[{"return": [source]}, {"return": [{"id": "other", "type": "Sound"}]}])
    row = tool.execute(object()).items[0]
    assert row["status"] == "unknown" and row["sound"] is None and not row["cleanup_verified"]
    tool._select_object_in_wwise.assert_not_called()


@pytest.mark.parametrize("selection,expected", [
    ({"objects": [{"id": "aBc"}]}, True),
    ({"objects": [{"id": "{OTHER}"}]}, False),
    ({"objects": None}, False),
    (None, False),
    (RuntimeError("disconnected"), False),
])
def test_gui_locate_requires_observed_selection(monkeypatch, selection, expected):
    tool = FileDropDetectTool()
    tool.log = MagicMock()
    tool.t = lambda key: key
    tool.safe_call_waapi = MagicMock(side_effect=[None, selection])
    ticks = iter([0.0, 0.01, 3.0])
    from watt.tools import wwise_selection
    monkeypatch.setattr(wwise_selection, "time", SimpleNamespace(
        monotonic=lambda: next(ticks), sleep=lambda _: None,
    ))
    assert tool._select_object_in_wwise("{ABC}", None) is expected
    assert [call.args[0] for call in tool.safe_call_waapi.call_args_list] == [
        "ak.wwise.ui.commands.execute", "ak.wwise.ui.getSelectedObjects",
    ]
    key = "file_drop_detect_selected_in_wwise" if expected else "file_drop_detect_selection_unconfirmed"
    tool.log.assert_called_once_with(key, None)


def test_gui_locate_cancelled_never_sends_a_command():
    tool = FileDropDetectTool()
    tool.is_cancelled = lambda: True
    tool.safe_call_waapi = MagicMock()
    tool.log = MagicMock()
    assert tool._select_object_in_wwise("{ABC}", None) is False
    tool.safe_call_waapi.assert_not_called()
