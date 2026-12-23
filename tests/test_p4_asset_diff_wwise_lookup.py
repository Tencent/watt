from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("WATT_TOOL32_TESTS", "1")

from watt.tools.p4_asset_diff.tool import (
    P4AssetDiffTool,
    _build_object_index,
    _deduplicate_display_rows,
    _normal_object_display,
    _normal_object_value,
    _resolve_object_value,
)
_original_is_unreliable = P4AssetDiffTool._is_unreliable_remembered_path


@staticmethod  # type: ignore[arg-type]
def _is_unreliable_remembered_path_override(path: str) -> bool:
    if getattr(P4AssetDiffTool, "_IS_UNRELIABLE_FORCE", False):
        return _original_is_unreliable(path)
    return False


P4AssetDiffTool._is_unreliable_remembered_path = _is_unreliable_remembered_path_override
from watt.tools.p4_asset_diff.wwise_lookup import (
    WwiseLookupError,
    WwiseObjectInfo,
    clear_wwu_project_cache,
    find_project_near_wwise_executable,
    find_soundbanks_info,
    merge_object_info,
    query_waapi_objects,
    resolve_project_path,
    resolve_running_wwise_project,
    scan_soundbanks_info_media,
    scan_waapi_shortid_matches,
    scan_wwu_objects,
)


def _write_project(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    project = tmp_path / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    work_unit = tmp_path / "Actor-Mixer Hierarchy" / "Gameplay.wwu"
    work_unit.parent.mkdir(parents=True)
    work_unit.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<WwiseDocument Type="WorkUnit" ID="{00000000-0000-0000-0000-000000000001}">
  <AudioObjects>
    <WorkUnit Name="Gameplay" ID="{00000000-0000-0000-0000-000000000002}">
      <ChildrenList>
        <ActorMixer Name="Vehicle" ID="{11111111-1111-1111-1111-111111111111}" ShortID="51258994">
          <ChildrenList>
            <Sound Name="Engine_Loop" ID="{22222222-2222-2222-2222-222222222222}" ShortID="804479092">
              <ChildrenList>
                <AudioFileSource Name="Engine_Source" ID="{33333333-3333-3333-3333-333333333333}" ShortID="77875424">
                  <Language>SFX</Language>
                  <AudioFile>Engine_Source_Original.wav</AudioFile>
                </AudioFileSource>
                <AudioFileSource Name="Missing_Wav" ID="{44444444-4444-4444-4444-444444444444}" ShortID="111">
                  <Language>SFX</Language>
                </AudioFileSource>
                <AudioFileSource Name="Multiple_Wavs" ID="{55555555-5555-5555-5555-555555555555}" ShortID="222">
                  <AudioFile>First.wav</AudioFile>
                  <AudioFile>Second.wav</AudioFile>
                </AudioFileSource>
              </ChildrenList>
            </Sound>
          </ChildrenList>
        </ActorMixer>
      </ChildrenList>
    </WorkUnit>
  </AudioObjects>
</WwiseDocument>
""",
        encoding="utf-8",
    )
    return project


def _write_soundbanks_info(tmp_path: Path) -> tuple[Path, Path]:
    platform = tmp_path / "Windows"
    bank = platform / "UI" / "Test.bnk"
    bank.parent.mkdir(parents=True)
    bank.write_bytes(b"BKHD")
    info = platform / "SoundbanksInfo.xml"
    info.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<SoundBanksInfo><SoundBanks><SoundBank><ShortName>Test.bnk</ShortName><Path>UI\\Test.bnk</Path>'
        '<IncludedMemoryFiles>\n'
        '<File Id="614738604"><Language>SFX</Language><ShortName>UI_Lotus_Jump.wav</ShortName><Path>'
        'SFX\\UI\\UI_Lotus_Jump.wav</Path></File>\n'
        '</IncludedMemoryFiles></SoundBank></SoundBanks></SoundBanksInfo>',
        encoding="utf-8",
    )
    return bank, info


def test_soundbanks_info_resolves_embedded_media_name_and_tool_display(tmp_path):
    bank, info_path = _write_soundbanks_info(tmp_path)
    assert find_soundbanks_info(str(bank)) == str(info_path.resolve())
    resolved = scan_soundbanks_info_media(
        str(info_path), {0x24A42AAC}, bank_file=str(bank)
    )
    assert resolved[0x24A42AAC].name == "UI_Lotus_Jump.wav"
    assert resolved[0x24A42AAC].path.endswith("UI_Lotus_Jump.wav")

    tool = P4AssetDiffTool()
    row = {
        "asset": "//depot/Windows/UI/Test.bnk",
        "local_file": str(bank),
        "object_path": "Media:0x24A42AAC",
        "property_path": "Exports[Media:0x24A42AAC].Size",
        "base_value": "5685",
        "local_value": "5697",
    }
    assert tool._apply_media_names([row]) == ""
    localized = tool._localize_row(row)
    assert localized["wwise_name"] == "UI_Lotus_Jump.wav"
    assert "UI_Lotus_Jump.wav" in localized["object_display"]
    assert localized["wwise_resolution_source"] == "soundbanks_info"
    assert localized["wwise_guid"] == ""


def test_soundbanks_info_does_not_guess_ambiguous_media_names(tmp_path):
    _bank, info_path = _write_soundbanks_info(tmp_path)
    text = info_path.read_text(encoding="utf-8").replace(
        "</IncludedMemoryFiles>",
        '<File Id="614738604"><ShortName>Different.wav</ShortName><Path>SFX\\Different.wav</Path></File>'
        '</IncludedMemoryFiles>',
    )
    info_path.write_text(text, encoding="utf-8")
    ambiguous = set()
    assert scan_soundbanks_info_media(
        str(info_path),
        {0x24A42AAC},
        bank_file=str(_bank),
        ambiguous_ids=ambiguous,
    ) == {}
    assert ambiguous == {0x24A42AAC}

    row = {
        "local_file": str(_bank),
        "object_path": "Media:0x24A42AAC",
        "wwise_name": "Lower_Priority.wav",
        "wwise_type": "AudioFileSource",
        "wwise_short_id": 0x24A42AAC,
    }
    assert P4AssetDiffTool()._apply_media_names([row]) == ""
    assert "wwise_name" not in row


def test_soundbanks_info_ignores_same_media_id_from_another_bank(tmp_path):
    bank, info_path = _write_soundbanks_info(tmp_path)
    text = info_path.read_text(encoding="utf-8").replace(
        "</SoundBanks>",
        '<SoundBank><ShortName>Other.bnk</ShortName><IncludedMemoryFiles><File Id="614738604"><ShortName>'
        'Wrong.wav</ShortName><Path>SFX\\Wrong.wav</Path></File></IncludedMemoryFiles></SoundBank></SoundBanks>',
    )
    info_path.write_text(text, encoding="utf-8")
    resolved = scan_soundbanks_info_media(
        str(info_path), {0x24A42AAC}, bank_file=str(bank)
    )
    assert resolved[0x24A42AAC].name == "UI_Lotus_Jump.wav"


def test_soundbanks_info_rejects_forbidden_xml_declarations(tmp_path):
    bank, info_path = _write_soundbanks_info(tmp_path)
    info_path.write_text(
        "<!DOCTYPE x [<!ENTITY e SYSTEM 'file:///x'>]><SoundBanksInfo/>",
        encoding="utf-8",
    )
    assert find_soundbanks_info(str(bank)) == str(info_path.resolve())
    with pytest.raises(WwiseLookupError, match="forbidden"):
        scan_soundbanks_info_media(
            str(info_path), {0x24A42AAC}, bank_file=str(bank)
        )


def test_scan_wwu_objects_builds_index_once_and_reuses_it_for_new_ids(tmp_path, monkeypatch):
    project = _write_project(tmp_path)
    clear_wwu_project_cache(str(project))
    original_iterparse = __import__(
        "watt.tools.p4_asset_diff.wwise_lookup",
        fromlist=["ET"],
    ).ET.iterparse
    parse_calls = 0

    def counting_iterparse(*args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return original_iterparse(*args, **kwargs)

    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.wwise_lookup.ET.iterparse",
        counting_iterparse,
    )
    assert scan_wwu_objects(str(project), {51258994})[51258994].name == "Vehicle"
    first_scan_calls = parse_calls
    assert first_scan_calls > 0
    assert scan_wwu_objects(str(project), {804479092})[804479092].name == "Engine_Loop"
    assert parse_calls == first_scan_calls


def test_scan_wwu_objects_rejects_project_change_during_index_build(tmp_path, monkeypatch):
    project = _write_project(tmp_path)
    clear_wwu_project_cache(str(project))
    module = __import__(
        "watt.tools.p4_asset_diff.wwise_lookup",
        fromlist=["ET"],
    )
    original_iterparse = module.ET.iterparse
    changed = False

    def changing_iterparse(*args, **kwargs):
        nonlocal changed
        iterator = original_iterparse(*args, **kwargs)
        if not changed:
            changed = True
            added = tmp_path / "Actor-Mixer Hierarchy" / "Added.wwu"
            added.write_text(
                '<WwiseDocument><WorkUnit Name="Added"/></WwiseDocument>',
                encoding="utf-8",
            )
        return iterator

    monkeypatch.setattr(module.ET, "iterparse", changing_iterparse)
    with pytest.raises(WwiseLookupError, match="changed while"):
        scan_wwu_objects(str(project), {51258994})


def test_scan_wwu_objects_ignores_unrelated_project_directory_changes(
    tmp_path, monkeypatch
):
    project = _write_project(tmp_path)
    unrelated = tmp_path / "tools"
    unrelated.mkdir()
    clear_wwu_project_cache(str(project))
    module = __import__(
        "watt.tools.p4_asset_diff.wwise_lookup",
        fromlist=["ET"],
    )
    original_iterparse = module.ET.iterparse
    changed = False

    def changing_iterparse(*args, **kwargs):
        nonlocal changed
        iterator = original_iterparse(*args, **kwargs)
        if not changed:
            changed = True
            (unrelated / "runtime.log").write_text("changed", encoding="utf-8")
        return iterator

    monkeypatch.setattr(module.ET, "iterparse", changing_iterparse)
    resolved = scan_wwu_objects(str(project), {51258994})
    assert resolved[51258994].name == "Vehicle"


def test_find_running_wwise_project_near_executable_is_unique(tmp_path):
    project = tmp_path / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    executable = tmp_path / "Wwise" / "Authoring" / "x64" / "Release" / "bin" / "Wwise.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"exe")
    title = "Game - Wwise v2017.1.9 (64-bit)"
    assert find_project_near_wwise_executable(str(executable), title) == str(project.resolve())
    assert resolve_running_wwise_project([(str(executable), title)]) == str(project.resolve())
    assert find_project_near_wwise_executable(str(executable), "Other - Wwise") == ""


def test_tool_auto_locates_running_wwise_project_only_once(
    tmp_path, monkeypatch, tmp_path_factory
):
    real_root = tmp_path_factory.mktemp("RealWwise")
    project = _write_project(real_root)
    if project.is_dir():
        project = project / "Game.wproj"
    project = project.resolve()
    os.environ.pop("WATT_TOOL32_TESTS", None)
    monkeypatch.setenv("WATT_TOOL32_TESTS", "0")
    calls = 0

    def fake_resolve_running():
        nonlocal calls
        calls += 1
        return str(project.resolve())

    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        fake_resolve_running,
    )
    tool = P4AssetDiffTool()
    tool.safe_call_waapi = lambda *_args, **_kwargs: None
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkActorMixer:0x030E2672",
        "property_path": "Properties.ulNumChilds",
        "base_value": "1",
        "local_value": "2",
    }]
    first, first_project, _error = tool._resolve_wwise_objects(rows, "")
    second, second_project, _error = tool._resolve_wwise_objects(rows, "")
    assert first[51258994].name == "Vehicle"
    assert second[51258994].name == "Vehicle"
    assert first_project == second_project == str(project)
    assert calls == 1


def test_tool_remembers_valid_project_per_computer_and_forgets_missing_path(
    tmp_path, monkeypatch, tmp_path_factory
):
    real_root = tmp_path_factory.mktemp("RealWwise")
    project = _write_project(real_root)
    if project.is_dir():
        project = project / "Game.wproj"
    project = project.resolve()
    os.environ.pop("WATT_TOOL32_TESTS", None)
    monkeypatch.setenv("WATT_TOOL32_TESTS", "0")

    class FakeSettings:
        def __init__(self):
            self.values = {}
            self.removed = []

        def value(self, key, default=""):
            return self.values.get(key, default)

        def setValue(self, key, value):
            self.values[key] = value

        def remove(self, key):
            self.values.pop(key, None)
            self.removed.append(key)

        def sync(self):
            pass

    settings = FakeSettings()
    monkeypatch.setattr(
        P4AssetDiffTool,
        "_project_settings",
        staticmethod(lambda: settings),
    )
    tool = P4AssetDiffTool()
    tool._remember_wwise_project(str(project))
    assert settings.values["tool32/wwise_project"] == str(project)

    cached_tool = P4AssetDiffTool()
    assert cached_tool._load_remembered_wwise_project() == str(project)

    project.unlink()
    assert tool._load_remembered_wwise_project() == ""
    assert "tool32/wwise_project" in settings.removed


def test_explicit_project_scan_does_not_overwrite_auto_remembered_project(tmp_path, monkeypatch):
    automatic = _write_project(tmp_path / "automatic")
    explicit = _write_project(tmp_path / "explicit")
    settings = type(
        "FakeSettings",
        (),
        {
            "values": {"tool32/wwise_project": str(automatic.resolve())},
            "value": lambda self, key, default="": self.values.get(key, default),
            "setValue": lambda self, key, value: self.values.__setitem__(key, value),
            "remove": lambda self, key: self.values.pop(key, None),
            "sync": lambda self: None,
        },
    )()
    monkeypatch.setattr(
        P4AssetDiffTool, "_project_settings", staticmethod(lambda: settings)
    )
    tool = P4AssetDiffTool()
    tool.safe_call_waapi = lambda *_args, **_kwargs: None
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
    }]

    tool._resolve_wwise_objects(rows, str(explicit), project_is_auto=False)

    assert settings.values["tool32/wwise_project"] == str(automatic.resolve())


def test_tool_never_remembers_unreliable_temp_or_pytest_paths(tmp_path, monkeypatch):
    bad_project = tmp_path / "AppData" / "Local" / "Temp" / "pytest-of-x" / "Game.wproj"
    bad_project.parent.mkdir(parents=True)
    bad_project.write_text("<WwiseProject/>", encoding="utf-8")
    settings = type(
        "FakeSettings",
        (),
        {
            "values": {"tool32/wwise_project": str(bad_project.resolve())},
            "removed": [],
            "value": lambda self, key, default="": self.values.get(key, default),
            "setValue": lambda self, key, value: self.values.__setitem__(key, value),
            "remove": lambda self, key: (
                self.values.pop(key, None),
                self.removed.append(key),
            ),
            "sync": lambda self: None,
        },
    )()
    monkeypatch.setattr(
        P4AssetDiffTool,
        "_project_settings",
        staticmethod(lambda: settings),
    )
    P4AssetDiffTool._IS_UNRELIABLE_FORCE = True
    try:
        tool = P4AssetDiffTool()
        assert tool._load_remembered_wwise_project() == ""
        assert "tool32/wwise_project" in settings.removed

        tool._remember_wwise_project(str(bad_project))
        assert "tool32/wwise_project" not in settings.values
    finally:
        P4AssetDiffTool._IS_UNRELIABLE_FORCE = False


def test_tool_loads_p4_workspace_from_tool27_data_directory(tmp_path, monkeypatch):
    from watt.tools.p4_asset_diff import tool as tool_module

    content_root = tmp_path / "ExampleGame" / "trunk" / "Game" / "Content"
    content_root.mkdir(parents=True)
    data_dir = tmp_path / "tool27-data"
    data_dir.mkdir()
    (data_dir / "last_used.json").write_text(
        json.dumps({"p4_content_root": str(content_root)}), encoding="utf-8"
    )
    captured = {}

    def fake_data_dir(source_file, subdir=None):
        captured["source_file"] = Path(source_file)
        captured["subdir"] = subdir
        return data_dir

    monkeypatch.setattr(tool_module, "get_data_dir", fake_data_dir)

    assert P4AssetDiffTool._load_tool27_p4_workspace() == str(content_root.resolve())
    assert captured["source_file"].parent.name == "tool27_ue_audio_bridge"
    assert captured["subdir"] == "tool27_ue_audio_bridge"


def test_tool_prepare_execution_fills_remembered_wwise_project_into_params(
    tmp_path, monkeypatch, tmp_path_factory
):
    real_root = tmp_path_factory.mktemp("RealWwise")
    project = _write_project(real_root)
    if project.is_dir():
        project = project / "Game.wproj"
    project = project.resolve()
    os.environ.pop("WATT_TOOL32_TESTS", None)
    monkeypatch.setenv("WATT_TOOL32_TESTS", "0")
    settings = type(
        "FakeSettings",
        (),
        {
            "values": {"tool32/wwise_project": str(project.resolve())},
            "removed": [],
            "value": lambda self, key, default="": self.values.get(key, default),
            "setValue": lambda self, key, value: self.values.__setitem__(key, value),
            "remove": lambda self, key: (
                self.values.pop(key, None),
                self.removed.append(key),
            ),
            "sync": lambda self: None,
        },
    )()
    monkeypatch.setattr(
        P4AssetDiffTool,
        "_project_settings",
        staticmethod(lambda: settings),
    )

    class FakeEdit:
        def __init__(self):
            self.value = ""

        def setText(self, text):
            self.value = text

        def text(self):
            return self.value

    class FakeWidget:
        def __init__(self):
            self.wwise_project_edit = FakeEdit()
            self.disabled = False
            self.auto_project = ""

        def refresh_auto_wwise_project(self, project):
            self.auto_project = project
            self.wwise_project_edit.setText(project)

        def params(self):
            return {
                "baseline": "head",
                "wwise_project": self.wwise_project_edit.text(),
                "wwise_project_auto": "1" if self.auto_project else "",
            }

        def set_execute_enabled(self, enabled):
            self.disabled = not enabled

    tool = P4AssetDiffTool()
    widget = FakeWidget()
    tool._param_widget = widget
    tool.prepare_execution()
    assert tool._execution_params["wwise_project"] == str(project.resolve())
    assert tool._execution_params["wwise_project_auto"] == "1"
    assert widget.wwise_project_edit.value == str(project.resolve())

    tool = P4AssetDiffTool()
    tool.apply_params_snapshot({})
    assert tool._restored_params["wwise_project"] == str(project.resolve())
    assert tool._restored_params["wwise_project_auto"] == "1"


def test_tool_revalidates_remembered_project_in_same_process(
    tmp_path, monkeypatch, tmp_path_factory
):
    real_root = tmp_path_factory.mktemp("RealWwise")
    os.environ.pop("WATT_TOOL32_TESTS", None)
    monkeypatch.setenv("WATT_TOOL32_TESTS", "0")
    first = _write_project(real_root / "first")
    if first.is_dir():
        first = first / "Game.wproj"
    first = first.resolve()
    second = _write_project(real_root / "second")
    if second.is_dir():
        second = second / "Game.wproj"
    second = second.resolve()
    tool = P4AssetDiffTool()
    tool._auto_wwise_project_path = str(first)
    tool._auto_wwise_project_checked = True
    first.unlink()
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: str(second.resolve()),
    )
    monkeypatch.setattr(tool, "_load_remembered_wwise_project", lambda: "")
    monkeypatch.setattr(tool, "_remember_wwise_project", lambda _path: None)
    assert tool._resolve_auto_wwise_project_once() == str(second)


def test_scan_wwu_objects_resolves_name_path_guid_and_file(tmp_path):
    project = _write_project(tmp_path)
    result = scan_wwu_objects(str(project), {51258994, 804479092})
    assert result[51258994] == WwiseObjectInfo(
        short_id=51258994,
        name="Vehicle",
        object_type="ActorMixer",
        path="\\Actor-Mixer Hierarchy\\Gameplay\\Vehicle",
        guid="{11111111-1111-1111-1111-111111111111}",
        file_path=str((tmp_path / "Actor-Mixer Hierarchy" / "Gameplay.wwu").resolve()),
        source="wwu",
    )
    assert result[804479092].name == "Engine_Loop"
    assert result[804479092].path == "\\Actor-Mixer Hierarchy\\Gameplay\\Vehicle\\Engine_Loop"


def test_scan_wwu_objects_resolves_audio_file_source_to_exact_wav_name(tmp_path):
    project = _write_project(tmp_path)
    result = scan_wwu_objects(
        str(project),
        {77875424: {"AudioFileSource"}},
    )
    source = result[77875424]
    assert source.name == "Engine_Source_Original.wav"
    assert source.object_type == "AudioFileSource"
    assert source.path.endswith("\\Engine_Source")


def test_scan_wwu_audio_file_source_does_not_guess_missing_or_multiple_wavs(tmp_path):
    project = _write_project(tmp_path)
    result = scan_wwu_objects(
        str(project),
        {
            111: {"AudioFileSource"},
            222: {"AudioFileSource"},
        },
    )
    assert result == {}


def test_tool_resolves_media_row_from_wwu_without_soundbanks_info(tmp_path):
    project = _write_project(tmp_path)
    tool = P4AssetDiffTool()
    tool.safe_call_waapi = lambda *_args, **_kwargs: None
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "local_file": str(tmp_path / "Windows" / "Test.bnk"),
        "object_path": "Media:0x04A448E0",
        "property_path": "Exports[Media:0x04A448E0].Size",
        "base_value": "1",
        "local_value": "2",
    }]
    resolved, resolved_project, error = tool._resolve_wwise_objects(
        rows, str(project)
    )
    assert error == ""
    assert resolved_project == str(project.resolve())
    assert resolved[77875424].name == "Engine_Source_Original.wav"
    tool._apply_wwise_object_info(rows, resolved)
    localized = tool._localize_row(rows[0])
    assert "Engine_Source_Original.wav" in localized["object_display"]


def test_tool_prefers_exact_wwu_wav_over_connected_waapi_source_name(tmp_path):
    project = _write_project(tmp_path)
    tool = P4AssetDiffTool()

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure in {"ak.wwise.core.getInfo", "ak.wwise.core.getProjectInfo"}:
            return {"path": str(project)}
        if procedure == "ak.wwise.core.object.get":
            return {"return": [{
                "id": "{33333333-3333-3333-3333-333333333333}",
                "name": "Engine_Source_Object",
                "type": "AudioFileSource",
                "path": "\\Actor-Mixer Hierarchy\\Gameplay\\Vehicle\\Engine_Loop\\Engine_Source",
                "shortId": 77875424,
                "filePath": str(
                    tmp_path / "Actor-Mixer Hierarchy" / "Gameplay.wwu"
                ),
            }]}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Media:0x04A448E0",
        "property_path": "Exports[Media:0x04A448E0].Size",
        "base_value": "1",
        "local_value": "2",
    }]
    resolved, _project, error = tool._resolve_wwise_objects(rows, str(project))
    assert error == ""
    assert resolved[77875424].name == "Engine_Source_Original.wav"
    assert resolved[77875424].source == "wwu_connected"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
def test_scan_wwu_objects_rejects_forbidden_xml_declarations(tmp_path, encoding):
    project = tmp_path / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    work_unit = tmp_path / "Actor-Mixer Hierarchy" / "Bad.wwu"
    work_unit.parent.mkdir()
    work_unit.write_bytes("<!DOCTYPE x [<!ENTITY e SYSTEM 'file:///x'>]><x/>".encode(encoding))
    with pytest.raises(WwiseLookupError, match="forbidden"):
        scan_wwu_objects(str(project), {1})


def test_query_waapi_objects_matches_short_ids_and_stops_when_complete():
    calls = []

    def waapi_call(procedure, args, options):
        calls.append((procedure, args, options))
        return {
            "return": [
                {
                    "id": "{22222222-2222-2222-2222-222222222222}",
                    "name": "Engine_Loop",
                    "type": "Sound",
                    "path": "\\Actor-Mixer Hierarchy\\Vehicle\\Engine_Loop",
                    "shortId": 804479092,
                    "filePath": "D:/Project/Actor-Mixer Hierarchy/Gameplay.wwu",
                }
            ]
        }

    result = query_waapi_objects({804479092: {"Sound"}}, waapi_call)
    assert result[804479092].source == "waapi"
    assert result[804479092].name == "Engine_Loop"
    assert len(calls) == 1
    assert calls[0][0] == "ak.wwise.core.object.get"
    assert "options" not in calls[0][1]
    assert "shortId" in calls[0][2]["return"]
    assert calls[0][1]["transform"][-1] == {"range": [0, 5000]}


def test_query_waapi_objects_pages_responses_and_stops_on_target(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 2)
    offsets = []

    def waapi_call(_procedure, args, _options):
        offset = args["transform"][-1]["range"][0]
        offsets.append(offset)
        if offset == 0:
            return {"return": [
                {"id": "a", "name": "OtherA", "type": "Sound", "path": "\\A", "shortId": 1},
                {"id": "b", "name": "OtherB", "type": "Sound", "path": "\\B", "shortId": 2},
            ]}
        return {"return": [
            {
                "id": "target", "name": "Target", "type": "Event",
                "path": "\\Events\\Target", "shortId": 42,
            }
        ]}

    result = query_waapi_objects({42: {"Event"}}, waapi_call)
    assert result[42].name == "Target"
    assert offsets == [0, 2]


def test_query_waapi_objects_filters_same_short_id_by_hirc_type():
    short_id = 51258994

    def waapi_call(_procedure, _args, _options):
        return {"return": [
            {
                "id": "{11111111-1111-1111-1111-111111111111}",
                "name": "WrongSound", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\WrongSound", "shortId": short_id,
            },
            {
                "id": "{22222222-2222-2222-2222-222222222222}",
                "name": "CorrectMixer", "type": "ActorMixer",
                "path": "\\Actor-Mixer Hierarchy\\CorrectMixer", "shortId": short_id,
            },
        ]}

    result = query_waapi_objects({short_id: {"ActorMixer"}}, waapi_call)
    assert result[short_id].name == "CorrectMixer"
    assert result[short_id].object_type == "ActorMixer"


def test_newer_shortids_keep_native_names_and_match_hirc_types_in_one_pass(tmp_path):
    calls = []
    types = {1: "PropertyContainer", 2: "Segment", 3: "Track"}
    requests = {1: {"ActorMixer"}, 2: {"MusicSegment"}, 3: {"MusicTrack"}}

    def waapi_call(_procedure, args, _options):
        calls.extend(args["from"]["path"])
        return {"return": [
            {"name": f"Obj{sid}", "type": kind, "path": rf"\Containers\Work\Obj{sid}", "shortId": sid}
            for sid, kind in types.items()
        ]}

    result = query_waapi_objects(requests, waapi_call, version="2026.1.5.9357")
    assert calls == [r"\Containers"]
    assert {sid: row.object_type for sid, row in result.items()} == types

    project = tmp_path / "Game.wproj"
    project.write_text("<WwiseDocument/>")
    directory = tmp_path / "Containers"
    directory.mkdir()
    children = "".join(f'<{kind} Name="Obj{sid}" ShortID="{sid}"/>' for sid, kind in types.items())
    (directory / "Work.wwu").write_text(
        f'<WwiseDocument><Containers><WorkUnit Name="Work"><ChildrenList>{children}</ChildrenList>'
        '</WorkUnit></Containers></WwiseDocument>'
    )
    saved = scan_wwu_objects(str(project), requests)
    assert {sid: row.object_type for sid, row in saved.items()} == types
    assert saved[1].path == r"\Containers\Work\Obj1"


def test_query_waapi_objects_does_not_guess_ambiguous_same_type_candidates():
    short_id = 51258994

    def waapi_call(_procedure, _args, _options):
        return {"return": [
            {
                "id": "{11111111-1111-1111-1111-111111111111}",
                "name": "MixerA", "type": "ActorMixer",
                "path": "\\Actor-Mixer Hierarchy\\MixerA", "shortId": short_id,
            },
            {
                "id": "{22222222-2222-2222-2222-222222222222}",
                "name": "MixerB", "type": "ActorMixer",
                "path": "\\Actor-Mixer Hierarchy\\MixerB", "shortId": short_id,
            },
        ]}

    ambiguous = set()
    assert query_waapi_objects(
        {short_id: {"ActorMixer"}}, waapi_call, ambiguous_ids=ambiguous
    ) == {}
    assert ambiguous == {short_id}


def test_query_waapi_objects_does_not_collapse_one_id_used_by_multiple_hirc_types():
    short_id = 51258994

    def waapi_call(_procedure, _args, _options):
        return {"return": [{
            "id": "{11111111-1111-1111-1111-111111111111}",
            "name": "Mixer", "type": "ActorMixer",
            "path": "\\Actor-Mixer Hierarchy\\Mixer", "shortId": short_id,
        }]}

    assert query_waapi_objects({short_id: {"ActorMixer", "Sound"}}, waapi_call) == {}


def test_scan_wwu_objects_discards_partial_candidates_when_cancelled(tmp_path):
    project = _write_project(tmp_path)
    checks = 0

    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= 5

    assert scan_wwu_objects(
        str(project), {51258994: {"ActorMixer"}}, cancelled
    ) == {}


def test_scan_wwu_objects_filters_same_short_id_by_type_and_rejects_ambiguity(tmp_path):
    project = tmp_path / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    work_unit = tmp_path / "Actor-Mixer Hierarchy" / "Collision.wwu"
    work_unit.parent.mkdir(parents=True)
    work_unit.write_text(
        """<WwiseDocument><WorkUnit Name="Collision"><ChildrenList>
<Sound Name="WrongSound" ID="{11111111-1111-1111-1111-111111111111}" ShortID="42"/>
<ActorMixer Name="CorrectMixer" ID="{22222222-2222-2222-2222-222222222222}" ShortID="42"/>
</ChildrenList></WorkUnit></WwiseDocument>""",
        encoding="utf-8",
    )
    result = scan_wwu_objects(str(project), {42: {"ActorMixer"}})
    assert result[42].name == "CorrectMixer"
    work_unit.write_text(
        work_unit.read_text(encoding="utf-8").replace(
            "</ChildrenList>",
            '<ActorMixer Name="OtherMixer" ID="{33333333-3333-3333-3333-333333333333}" ShortID="42"/></ChildrenList>',
            1,
        ),
        encoding="utf-8",
    )
    assert scan_wwu_objects(str(project), {42: {"ActorMixer"}}) == {}


def test_tool_collects_bus_and_attenuation_reference_names():
    rows = [
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkSound:0x11111111",
            "property_path": "Properties.OverrideBusId",
            "base_value": "0",
            "local_value": "572662306",
        },
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkSound:0x11111111",
            "property_path": "Properties.PositioningParams.uAttenuationID",
            "base_value": "858993459",
            "local_value": "1145324612",
        },
    ]

    requests = P4AssetDiffTool._collect_wwise_lookup_requests(rows)

    assert requests == {
        286331153: {"Sound"},
        572662306: {"Bus", "AuxBus"},
        858993459: {"Attenuation"},
        1145324612: {"Attenuation"},
    }
    assert 0 not in requests


def test_tool_collects_short_id_with_bnk_hirc_type_and_rejects_wrong_type_fill():
    rows = [
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkActorMixer:0x030E2672",
            "property_path": "Properties.ulNumChilds",
            "base_value": "1",
            "local_value": "2",
        },
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkSound:0x2FF36074",
            "property_path": "Properties.directParentID",
            "base_value": "169056896",
            "local_value": "51258994",
        },
    ]
    requests = P4AssetDiffTool._collect_wwise_lookup_requests(rows)
    assert requests == {
        51258994: {"ActorMixer"},
        804479092: {"Sound"},
        169056896: set(),
    }
    P4AssetDiffTool._apply_wwise_object_info(
        rows,
        {
            51258994: WwiseObjectInfo(
                51258994, "WrongSound", "Sound", "\\Actor-Mixer Hierarchy\\WrongSound"
            ),
            804479092: WwiseObjectInfo(
                804479092, "CorrectSound", "Sound", "\\Actor-Mixer Hierarchy\\CorrectSound"
            ),
        },
    )
    assert "wwise_name" not in rows[0]
    assert rows[1]["wwise_name"] == "CorrectSound"


def test_live_ambiguity_is_not_overwritten_by_single_saved_wwu_candidate(tmp_path):
    project = _write_project(tmp_path)
    tool = P4AssetDiffTool()

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": str(project)}
        if procedure == "ak.wwise.core.getInfo":
            return {"projectPath": str(project)}
        return {"return": [
            {
                "id": "{22222222-2222-2222-2222-222222222222}",
                "name": "Engine_Loop_A", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\Engine_Loop_A",
                "shortId": 804479092,
            },
            {
                "id": "{33333333-3333-3333-3333-333333333333}",
                "name": "Engine_Loop_B", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\Engine_Loop_B",
                "shortId": 804479092,
            },
        ]}

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, resolved_project, error = tool._resolve_wwise_objects(rows, "")
    assert resolved_project == str(project.resolve())
    assert resolved == {}
    assert "p4_asset_diff_wwise_ambiguous" in error


def test_incomplete_live_query_falls_back_to_saved_wwu(tmp_path):
    project = _write_project(tmp_path)
    tool = P4AssetDiffTool()

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": str(project)}
        if procedure == "ak.wwise.core.getInfo":
            return {"projectPath": str(project)}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, resolved_project, error = tool._resolve_wwise_objects(rows, "")
    assert resolved_project == str(project.resolve())
    assert resolved[804479092].name == "Engine_Loop"
    assert resolved[804479092].source == "wwu_connected"
    assert "ambiguous" not in error


def test_empty_live_query_without_project_info_falls_back_to_running_project(
    tmp_path, monkeypatch
):
    project = _write_project(tmp_path)
    tool = P4AssetDiffTool()
    tool.test_waapi_connection = lambda: True

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    locate_calls = 0

    def fake_running_project():
        nonlocal locate_calls
        locate_calls += 1
        return str(project.resolve())

    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        fake_running_project,
    )
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, resolved_project, error = tool._resolve_wwise_objects(rows, "")
    assert resolved_project == str(project.resolve())
    assert resolved[804479092].name == "Engine_Loop"
    assert resolved[804479092].source == "wwu"
    assert locate_calls == 1
    assert error == ""


def test_connected_waapi_without_project_path_falls_back_to_remembered_wwu(
    tmp_path, monkeypatch, tmp_path_factory
):
    real_root = tmp_path_factory.mktemp("RealWwise")
    remembered_project = _write_project(real_root)
    if remembered_project.is_dir():
        remembered_project = remembered_project / "Game.wproj"
    remembered_project = remembered_project.resolve()
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: "",
    )
    tool = P4AssetDiffTool()
    tool._auto_wwise_project_path = str(remembered_project)
    tool._auto_wwise_project_checked = True

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure in {"ak.wwise.core.getProjectInfo", "ak.wwise.core.getInfo"}:
            return {"connected": True}
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, resolved_project, _error = tool._resolve_wwise_objects(rows, "")
    assert resolved_project == str(remembered_project)
    assert resolved[804479092].name == "Engine_Loop"
    assert resolved[804479092].source == "wwu"


def test_connected_waapi_without_project_identity_uses_remembered_wwu(tmp_path, monkeypatch):
    remembered_project = _write_project(tmp_path)
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: "",
    )
    tool = P4AssetDiffTool()
    tool._auto_wwise_project_path = str(remembered_project.resolve())
    tool._auto_wwise_project_checked = True

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure in {"ak.wwise.core.getProjectInfo", "ak.wwise.core.getInfo"}:
            return {"connected": True}
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, resolved_project, _error = tool._resolve_wwise_objects(rows, "")
    assert resolved_project == str(remembered_project.resolve())
    assert resolved[804479092].name == "Engine_Loop"
    assert resolved[804479092].source == "wwu"


def test_state_lookup_is_type_constrained_and_wrong_type_is_not_applied():
    state_id = 77
    assert P4AssetDiffTool._collect_wwise_lookup_requests([{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "HIRC:Type1:0x0000004D",
        "property_path": "Properties.Value",
        "base_value": "0",
        "local_value": "1",
    }]) == {state_id: {"State"}}
    row = {
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkState:0x0000004D",
        "property_path": "Properties.Value",
        "base_value": "0",
        "local_value": "1",
    }
    P4AssetDiffTool._apply_wwise_object_info(
        [row],
        {state_id: WwiseObjectInfo(state_id, "WrongSound", "Sound", "\\WrongSound")},
    )
    assert "wwise_name" not in row


def test_query_waapi_objects_discards_partial_candidates_when_later_page_fails(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 1)
    ambiguous = set()
    incomplete = set()
    calls = 0

    def waapi_call(_procedure, _args, _options):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"return": [{
                "id": "first", "name": "FirstMixer", "type": "ActorMixer",
                "path": "\\Actor-Mixer Hierarchy\\FirstMixer", "shortId": 42,
            }]}
        return None

    assert query_waapi_objects(
        {42: {"ActorMixer"}}, waapi_call,
        ambiguous_ids=ambiguous,
        incomplete_ids=incomplete,
    ) == {}
    assert ambiguous == set()
    assert incomplete == {42}


def test_query_waapi_objects_discards_partial_candidates_when_cancelled(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 1)
    ambiguous = set()
    cancelled = False

    def waapi_call(_procedure, _args, _options):
        nonlocal cancelled
        cancelled = True
        return {"return": [{
            "id": "first", "name": "FirstMixer", "type": "ActorMixer",
            "path": "\\Actor-Mixer Hierarchy\\FirstMixer", "shortId": 42,
        }]}

    assert query_waapi_objects(
        {42: {"ActorMixer"}}, waapi_call,
        is_cancelled=lambda: cancelled,
        ambiguous_ids=ambiguous,
    ) == {}
    assert ambiguous == set()


def test_query_waapi_objects_discards_partial_final_page_when_cancelled(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 3)
    ambiguous = set()
    checks = 0

    def is_cancelled():
        nonlocal checks
        checks += 1
        return checks >= 4

    def waapi_call(_procedure, _args, _options):
        return {"return": [
            {
                "id": "first", "name": "FirstMixer", "type": "ActorMixer",
                "path": "\\Actor-Mixer Hierarchy\\FirstMixer", "shortId": 42,
            },
            {
                "id": "second", "name": "Second", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\Second", "shortId": 99,
            },
        ]}

    assert query_waapi_objects(
        {42: {"ActorMixer"}}, waapi_call,
        is_cancelled=is_cancelled,
        ambiguous_ids=ambiguous,
    ) == {}
    assert ambiguous == set()


def test_query_waapi_objects_marks_requests_incomplete_when_scan_limit_is_exceeded(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.MAX_WWISE_OBJECTS", 0)
    ambiguous = set()
    incomplete = set()
    with pytest.raises(WwiseLookupError, match="scan exceeds"):
        query_waapi_objects(
            {42: {"ActorMixer"}},
            lambda *_args: {"return": [{"shortId": 42}]},
            ambiguous_ids=ambiguous,
            incomplete_ids=incomplete,
        )
    assert ambiguous == set()
    assert incomplete == {42}


def test_query_waapi_objects_marks_requests_incomplete_on_oversized_response(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 1)
    ambiguous = set()
    incomplete = set()
    with pytest.raises(WwiseLookupError, match="more objects"):
        query_waapi_objects(
            {42: {"ActorMixer"}},
            lambda *_args: {"return": [{"shortId": 42}, {"shortId": 43}]},
            ambiguous_ids=ambiguous,
            incomplete_ids=incomplete,
        )
    assert ambiguous == set()
    assert incomplete == {42}


def test_scan_waapi_shortid_matches_keeps_every_hit():
    def waapi_call(_procedure, args, _options):
        assert args["from"]["path"] == ["\\Actor-Mixer Hierarchy"]
        return {"return": [
            {
                "id": "{11111111-1111-1111-1111-111111111111}",
                "name": "SoundA", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\SoundA", "shortId": 11,
            },
            {
                "id": "{22222222-2222-2222-2222-222222222222}",
                "name": "SourceA", "type": "AudioFileSource",
                "path": "\\Actor-Mixer Hierarchy\\SoundA\\SourceA", "shortId": 11,
            },
            {
                "id": "{33333333-3333-3333-3333-333333333333}",
                "name": "SoundB", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\SoundB", "shortId": 22,
            },
        ]}

    matches = scan_waapi_shortid_matches(
        {11, 22},
        waapi_call,
        roots=["\\Actor-Mixer Hierarchy"],
    )
    assert {info.name for info in matches[11]} == {"SoundA", "SourceA"}
    assert [info.name for info in matches[22]] == ["SoundB"]


def test_scan_waapi_shortid_matches_falls_back_when_range_unsupported():
    calls = []

    def waapi_call(_procedure, args, _options):
        calls.append(args["transform"])
        if any("range" in item for item in args["transform"]):
            return None
        return {"return": [
            {
                "id": "hit", "name": "Snow", "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\Snow", "shortId": 99,
            }
        ]}

    matches = scan_waapi_shortid_matches(
        {99},
        waapi_call,
        roots=["\\Actor-Mixer Hierarchy"],
        allow_unpaged_fallback=True,
    )
    assert matches[99][0].name == "Snow"
    assert any("range" in item for item in calls[0])
    assert calls[1] == [{"select": ["descendants"]}]


def test_scan_waapi_shortid_matches_treats_oversized_page_as_unpaged_when_allowed(monkeypatch):
    monkeypatch.setattr("watt.tools.p4_asset_diff.wwise_lookup.WAAPI_PAGE_SIZE", 1)

    def waapi_call(_procedure, _args, _options):
        return {"return": [
            {"id": "a", "name": "A", "type": "Sound", "path": "\\A", "shortId": 1},
            {"id": "b", "name": "B", "type": "Sound", "path": "\\B", "shortId": 2},
        ]}

    matches = scan_waapi_shortid_matches(
        {1, 2},
        waapi_call,
        roots=["\\Actor-Mixer Hierarchy"],
        allow_unpaged_fallback=True,
    )
    assert matches[1][0].name == "A"
    assert matches[2][0].name == "B"


def test_live_waapi_objects_override_local_wwu_data():
    local = {
        1: WwiseObjectInfo(1, "SavedName", "Sound", "\\SavedName", source="wwu")
    }
    live = {
        1: WwiseObjectInfo(1, "UnsavedLiveName", "Sound", "\\UnsavedLiveName", source="waapi")
    }
    assert merge_object_info(live, local)[1].name == "UnsavedLiveName"


def test_resolve_project_path_prefers_explicit_then_connected_project(tmp_path, monkeypatch):
    explicit = _write_project(tmp_path / "explicit")
    connected = _write_project(tmp_path / "connected")
    monkeypatch.setenv("WATT_WWISE_PROJECT", str(connected))
    assert resolve_project_path(str(explicit), {"projectPath": str(connected)}) == str(explicit.resolve())
    assert resolve_project_path("", {"projectPath": str(connected)}) == str(connected.resolve())
    assert resolve_project_path("", {"path": str(connected)}) == str(connected.resolve())
    assert resolve_project_path("", {"project": {"path": str(connected)}}) == str(connected.resolve())
    assert resolve_project_path("", {"directories": {"project": str(connected)}}) == str(connected.resolve())


def test_tool_enriches_rows_with_live_wwise_name_and_path(monkeypatch):
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: "",
    )
    tool = P4AssetDiffTool()
    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure == "ak.wwise.core.getInfo":
            return {"projectPath": ""}
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": ""}
        return {
            "return": [
                {
                    "id": "{22222222-2222-2222-2222-222222222222}",
                    "name": "Engine_Loop",
                    "type": "Sound",
                    "path": "\\Actor-Mixer Hierarchy\\Vehicle\\Engine_Loop",
                    "shortId": 804479092,
                    "filePath": "D:/Project/Gameplay.wwu",
                }
            ]
        }
    tool.safe_call_waapi = fake_waapi
    rows = [
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkSound:0x2FF36074",
            "property_path": "Exports[x].Properties.Volume",
            "base_value": "0",
            "local_value": "1",
        }
    ]
    resolved, project, error = tool._resolve_wwise_objects(rows, "")
    tool._apply_wwise_object_info(rows, resolved)
    localized = tool._localize_row(rows[0])
    assert project == ""
    assert error == ""
    assert localized["wwise_name"] == "Engine_Loop"
    assert localized["wwise_path"].endswith("\\Vehicle\\Engine_Loop")
    assert "Engine_Loop" in localized["object_display"]
    indexes = _build_object_index([localized], resolved)
    assert "Engine_Loop" in indexes[rows[0]["asset"]][804479092]


def test_normal_status_messages_hide_local_paths_and_format_safely():
    import json

    for language in ("zh", "en"):
        path = ROOT / "tools" / "p4_asset_diff" / "i18n" / f"{language}.json"
        messages = json.loads(path.read_text(encoding="utf-8"))
        lookup_failed = messages["p4_asset_diff_status_wwise_lookup_error"].format()
        empty_status = messages["p4_asset_diff_status_empty"].format("ws-client")
        combined = " ".join((lookup_failed, empty_status))
        assert "ws-client" in empty_status
        assert "C:\\" not in combined
        assert "D:\\" not in combined
        assert "{0}" not in combined
        assert "{1}" not in combined


def test_normal_view_marks_historical_deleted_object_without_short_id():
    translated = {
        "p4_asset_diff_deleted_object": "{}（已删除）",
        "p4_asset_diff_unresolved_object": "{}（名称未找到）",
        "p4_asset_diff_object_generic": "对象",
    }

    def translate(key, *args):
        value = translated.get(key, key)
        return value.format(*args) if args else value

    assert _normal_object_value(
        "Actor Mixer 0A139A80",
        {0x0A139A80: "Actor Mixer"},
        {0x0A139A80},
        translate,
    ) == "Actor Mixer（已删除）"
    assert _normal_object_value(
        "Sound 092065AD",
        {0x092065AD: "Sound"},
        set(),
        translate,
    ) == "Sound（名称未找到）"
    assert _normal_object_display(
        "Sound ‘Engine_Loop’ · 0x2FF36074",
        set(),
        translate,
    ) == "Sound ‘Engine_Loop’"


def test_reference_value_uses_resolved_name_even_without_its_own_diff_row():
    asset = "//depot/Windows/Test.bnk"
    referenced_id = 804479092
    rows = [{
        "asset": asset,
        "object_display": "Actor Mixer ‘Vehicle’ · 0X030E2672",
        "property_code": "ulchildid",
        "base_display": "—",
        "local_display": "0x2FF36074 (804479092)",
    }]
    resolved = {
        referenced_id: WwiseObjectInfo(
            referenced_id,
            "Engine_Loop",
            "Sound",
            "\\Actor-Mixer Hierarchy\\Vehicle\\Engine_Loop",
        )
    }
    index = _build_object_index(rows, resolved)[asset]
    assert _resolve_object_value(
        rows[0]["local_display"], index
    ) == "Sound ‘Engine_Loop’ 2FF36074"


def test_explicit_project_mismatch_disables_live_results_and_uses_selected_wwu(tmp_path):
    connected = _write_project(tmp_path / "connected")
    selected = _write_project(tmp_path / "selected")
    selected_wwu = selected.parent / "Actor-Mixer Hierarchy" / "Gameplay.wwu"
    text = selected_wwu.read_text(encoding="utf-8").replace("Engine_Loop", "Selected_Engine")
    selected_wwu.write_text(text, encoding="utf-8")
    tool = P4AssetDiffTool()
    calls = []

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": str(connected)}
        if procedure == "ak.wwise.core.getInfo":
            return {"projectPath": str(connected)}
        return {"return": [{"shortId": 804479092, "name": "WrongLiveObject"}]}

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, project, error = tool._resolve_wwise_objects(rows, str(selected))
    assert project == str(selected.resolve())
    assert resolved[804479092].name == "Selected_Engine"
    assert resolved[804479092].source == "wwu"
    assert "p4_asset_diff_wwise_project_mismatch" in error
    assert calls.count("ak.wwise.core.object.get") == 0


def test_explicit_project_with_unknown_connected_path_is_fail_closed(tmp_path, monkeypatch):
    selected = _write_project(tmp_path / "selected")
    monkeypatch.setenv("WATT_WWISE_PROJECT", str(selected))
    tool = P4AssetDiffTool()
    calls = []

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"displayName": "UnknownPathProject"}
        if procedure == "ak.wwise.core.getInfo":
            return {"version": {"displayName": "2019"}}
        return {"return": [{"shortId": 804479092, "name": "WrongLiveObject"}]}

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, project, error = tool._resolve_wwise_objects(rows, str(selected))
    assert project == str(selected.resolve())
    assert resolved[804479092].source == "wwu"
    assert resolved[804479092].name == "Engine_Loop"
    assert "p4_asset_diff_wwise_project_mismatch" in error
    assert calls.count("ak.wwise.core.object.get") == 0


def test_auto_remembered_project_with_unknown_connected_path_still_queries_live_waapi(tmp_path, monkeypatch):
    remembered = _write_project(tmp_path / "remembered")
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: "",
    )
    tool = P4AssetDiffTool()
    calls = []
    guid = "{22222222-2222-2222-2222-222222222222}"

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"displayName": "LegacyWwiseWithoutProjectPath"}
        if procedure == "ak.wwise.core.getInfo":
            return {"version": {"year": 2017}}
        if procedure == "ak.wwise.core.object.get":
            return {"return": [{
                "id": guid,
                "name": "Live_Engine",
                "type": "Sound",
                "path": "\\Actor-Mixer Hierarchy\\Live_Engine",
                "shortId": 804479092,
            }]}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]

    resolved, project, error = tool._resolve_wwise_objects(
        rows, str(remembered), project_is_auto=True
    )

    assert project == str(remembered.resolve())
    assert error == ""
    assert resolved[804479092].source == "waapi"
    assert resolved[804479092].guid == guid
    assert "ak.wwise.core.object.get" in calls


def test_legacy_wwise_process_path_marks_local_wwu_guid_as_connected(tmp_path, monkeypatch):
    project = _write_project(tmp_path / "legacy")
    tool = P4AssetDiffTool()
    calls = []
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: str(project.resolve()),
    )

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getInfo":
            return {"version": {"year": 2017}}
        if procedure == "ak.wwise.core.getProjectInfo":
            return None
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]

    resolved, connected_project, error = tool._resolve_wwise_objects(
        rows, str(project), project_is_auto=True
    )

    assert error == ""
    assert connected_project == str(project.resolve())
    assert resolved[804479092].source == "wwu_connected"
    assert resolved[804479092].guid
    assert "ak.wwise.core.getProjectInfo" not in calls


@pytest.mark.parametrize("year", [2017, 2019, "2019"])
def test_legacy_wwise_versions_skip_unsupported_project_info(year, tmp_path, monkeypatch):
    project = _write_project(tmp_path / f"legacy_{year}")
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: str(project.resolve()),
    )
    tool = P4AssetDiffTool()
    calls = []

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getInfo":
            return {"version": {"year": year}}
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]

    _resolved, connected_project, _error = tool._resolve_wwise_objects(
        rows, str(project), project_is_auto=True
    )

    assert connected_project == str(project.resolve())
    assert "ak.wwise.core.getProjectInfo" not in calls


def test_wwise_2022_queries_project_info(tmp_path):
    project = _write_project(tmp_path / "wwise_2022")
    tool = P4AssetDiffTool()
    calls = []

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        calls.append(procedure)
        if procedure == "ak.wwise.core.getInfo":
            return {"version": {"year": 2022}}
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": str(project)}
        if procedure == "ak.wwise.core.object.get":
            return {"return": []}
        return None

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]

    tool._resolve_wwise_objects(rows, "")

    assert "ak.wwise.core.getProjectInfo" in calls


def test_invalid_explicit_project_never_falls_back_to_environment_or_waapi(tmp_path, monkeypatch):
    environment_project = _write_project(tmp_path / "environment")
    monkeypatch.setenv("WATT_WWISE_PROJECT", str(environment_project))
    tool = P4AssetDiffTool()
    tool.safe_call_waapi = lambda *_args, **_kwargs: pytest.fail("invalid explicit project must fail first")
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    with pytest.raises(WwiseLookupError, match="failed safety validation"):
        tool._resolve_wwise_objects(rows, str(tmp_path / "missing.wproj"))


def test_environment_project_never_mixes_with_different_connected_project(tmp_path, monkeypatch):
    environment_project = _write_project(tmp_path / "environment")
    connected_project = _write_project(tmp_path / "connected")
    monkeypatch.setenv("WATT_WWISE_PROJECT", str(environment_project))
    tool = P4AssetDiffTool()

    def fake_waapi(procedure, args=None, options=None, delay=0.0):
        if procedure == "ak.wwise.core.getProjectInfo":
            return {"path": str(connected_project)}
        if procedure == "ak.wwise.core.getInfo":
            return {"projectPath": str(connected_project)}
        return {"return": [{
            "id": "{22222222-2222-2222-2222-222222222222}",
            "name": "ConnectedLiveObject", "type": "Sound",
            "path": "\\Actor-Mixer Hierarchy\\ConnectedLiveObject",
            "shortId": 804479092,
        }]}

    tool.safe_call_waapi = fake_waapi
    rows = [{
        "asset": "//depot/Windows/Test.bnk",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "base_value": "0",
        "local_value": "1",
    }]
    resolved, project, error = tool._resolve_wwise_objects(rows, "")
    assert project == str(connected_project.resolve())
    assert error == ""
    assert resolved[804479092].name == "ConnectedLiveObject"
    assert resolved[804479092].source == "waapi"


def test_locate_in_wwise_executes_project_explorer_command():
    tool = P4AssetDiffTool()
    calls = []
    finished = threading.Event()
    guid = "{22222222-2222-2222-2222-222222222222}"
    selection_reads = 0
    def fake_call(procedure, args=None, options=None, delay=0.0):
        nonlocal selection_reads
        calls.append((procedure, args, options))
        if procedure == "ak.wwise.core.object.get":
            return {"return": [{"id": guid}]}
        if procedure == "ak.wwise.ui.getSelectedObjects":
            selection_reads += 1
            if selection_reads == 1:
                return {"objects": [{"id": "{11111111-1111-1111-1111-111111111111}"}]}
            finished.set()
            return {"objects": [{"id": guid}]}
        if procedure == "ak.wwise.ui.commands.execute":
            return None
        return {}
    tool.safe_call_waapi = fake_call
    tool._locate_in_wwise(guid)
    assert finished.wait(2)
    assert calls == [
        (
            "ak.wwise.core.object.get",
            {"from": {"id": [guid]}},
            {"return": ["id"]},
        ),
        (
            "ak.wwise.ui.commands.execute",
            {"command": "FindInProjectExplorerSyncGroup1", "objects": [guid]},
            {},
        ),
        (
            "ak.wwise.ui.getSelectedObjects",
            {},
            {"return": ["id"]},
        ),
        (
            "ak.wwise.ui.getSelectedObjects",
            {},
            {"return": ["id"]},
        ),
    ]


def test_locate_worker_does_not_execute_ui_command_for_guid_absent_from_live_project():
    tool = P4AssetDiffTool()
    calls = []
    tool.safe_call_waapi = lambda procedure, args=None, options=None, delay=0.0: (
        calls.append(procedure) or {"return": []}
    )
    tool._locate_lock.acquire()

    tool._locate_in_wwise_worker("{22222222-2222-2222-2222-222222222222}")

    assert calls == ["ak.wwise.core.object.get"]
    assert not tool._locate_lock.locked()


def test_locate_in_wwise_rejects_invalid_guid_without_calling_waapi():
    tool = P4AssetDiffTool()
    tool.safe_call_waapi = lambda *_args, **_kwargs: pytest.fail("invalid GUID must not reach WAAPI")
    tool._locate_in_wwise("../../not-a-guid")


def test_execute_unresolved_wwise_objects_publishes_results_instead_of_crashing(monkeypatch):
    from watt.tools.p4_asset_diff import tool as tool_module
    from watt.tools.utils import ToolResult

    tool = P4AssetDiffTool()
    row = {
        "asset": "//depot/Windows/Test.bnk",
        "local_file": "D:/Test.bnk",
        "action": "edit",
        "change": "default",
        "have_rev": 1,
        "head_rev": 1,
        "baseline": "head",
        "stale": False,
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Exports[x].Properties.Volume",
        "change_type": "changed",
        "base_value": "0",
        "local_value": "1",
        "status_code": "changed",
        "detail": "",
    }

    class FakeP4:
        def opened(self):
            return []

    class FakeAnalyzer:
        def __init__(self, *_args, **_kwargs):
            pass

        def scan(self, _opened):
            return [dict(row)], {
                "client": "test-client", "packages": 1, "changed_packages": 1,
                "unchanged_packages": 0, "failed_packages": 0,
                "skipped_platform_banks": 0, "selected_platforms": [],
            }

    monkeypatch.setattr(tool, "_resolve_scan_client", lambda _params, *, interactive: FakeP4())
    monkeypatch.setattr(tool_module, "P4AssetDiffAnalyzer", FakeAnalyzer)
    monkeypatch.setattr(
        tool,
        "_resolve_wwise_objects",
        lambda _rows, _project, _project_is_auto=False: ({}, "", ""),
    )
    published = []
    monkeypatch.setattr(tool, "_publish", lambda rows, message: published.append((rows, message)))
    result = tool.execute()
    assert isinstance(result, ToolResult)
    assert result.success is True
    assert len(result.items) == 1
    assert result.items[0]["normal_summary_display"]
    assert "report_suppressed" not in result.items[0]
    assert "report_row" not in result.items[0]
    assert published and "p4_asset_diff_status_wwise_unresolved" in published[0][1]


def test_deduplicated_row_upgrades_offline_wwu_to_live_source():
    guid = "{22222222-2222-2222-2222-222222222222}"
    base = {
        "asset": "//depot/Windows/Test.bnk",
        "status_code": "changed",
        "technical": False,
        "change_type": "changed",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.Volume",
        "wwise_guid": "{11111111-1111-1111-1111-111111111111}",
        "wwise_resolution_source": "wwu",
        "normal_summary_display": "Sound Engine_Loop: Volume",
        "normal_base_display": "0",
        "normal_local_display": "1",
    }
    live = dict(base)
    live.update({"wwise_guid": guid, "wwise_resolution_source": "waapi"})
    rows = _deduplicate_display_rows([base, live])
    assert len(rows) == 1
    assert rows[0]["wwise_resolution_source"] == "waapi"
    assert rows[0]["wwise_guid"] == guid


def test_infer_content_root_from_wproj_walks_to_content(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_wproj

    content = tmp_path / "Game" / "Content"
    project_dir = content / "WwiseAudio"
    project_dir.mkdir(parents=True)
    project = project_dir / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    assert Path(infer_content_root_from_wproj(str(project))) == content.resolve()


def test_infer_content_root_from_sibling_folder(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_wproj

    root = tmp_path / "Game"
    content = root / "Content"
    content.mkdir(parents=True)
    project_dir = root / "WwiseProject"
    project_dir.mkdir()
    project = project_dir / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    assert Path(infer_content_root_from_wproj(str(project))) == content.resolve()


def test_infer_content_root_from_nested_wwise_folder(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_wproj

    content = tmp_path / "Game" / "Content"
    content.mkdir(parents=True)
    project_dir = tmp_path / "Game" / "Audio" / "WwiseProject"
    project_dir.mkdir(parents=True)
    project = project_dir / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    assert Path(infer_content_root_from_wproj(str(project))) == content.resolve()


def test_infer_content_root_from_soundbank_path(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_paths

    content = tmp_path / "Game" / "Content"
    banks = content / "WwiseAudio" / "GeneratedSoundBanks" / "Windows"
    banks.mkdir(parents=True)
    project = tmp_path / "Wwise" / "Game.wproj"
    project.parent.mkdir()
    project.write_text("<WwiseProject/>", encoding="utf-8")
    assert Path(infer_content_root_from_paths(
        [str(project), str(banks)],
        relative_to=str(project),
    )) == content.resolve()


def test_infer_content_root_from_sibling_unreal_project(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_wproj

    game = tmp_path / "Game"
    content = game / "Content"
    content.mkdir(parents=True)
    (game / "Game.uproject").write_text("{}", encoding="utf-8")
    project_dir = tmp_path / "Wwise" / "Wwise_ExampleGame"
    project_dir.mkdir(parents=True)
    project = project_dir / "Wwise_ExampleGame.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    assert Path(infer_content_root_from_wproj(str(project))) == content.resolve()


def test_infer_content_root_from_wproj_soundbank_paths(tmp_path):
    from watt.tools.p4_asset_diff.wwise_lookup import infer_content_root_from_wproj

    content = tmp_path / "Game" / "Content"
    banks = content / "WwiseAudio" / "GeneratedSoundBanks" / "Windows"
    banks.mkdir(parents=True)
    project_dir = tmp_path / "Wwise"
    project_dir.mkdir()
    project = project_dir / "Game.wproj"
    project.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<WwiseDocument><ProjectInfo><PropertyList>"
        '<Property Name="SoundBankPaths" Type="string">'
        "<ValueList>"
        f'<Value Platform="Windows">{banks}</Value>'
        "</ValueList></Property>"
        "</PropertyList></ProjectInfo></WwiseDocument>\n",
        encoding="utf-8",
    )
    assert Path(infer_content_root_from_wproj(str(project))) == content.resolve()


def _stub_refresh_p4(monkeypatch, tool):
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.detect_active_p4v_connection",
        lambda: ("", ""),
    )
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.resolve_running_wwise_project",
        lambda: "",
    )
    tool._p4_info_from_directory = lambda *_args, **_kwargs: {}
    tool._content_from_p4v = lambda *_args, **_kwargs: ""
    tool.is_cancelled = lambda: False


def test_refresh_fills_connected_project_and_content(tmp_path, monkeypatch):
    content = tmp_path / "Game" / "Content"
    wwise_dir = content / "WwiseAudio"
    wwise_dir.mkdir(parents=True)
    project = wwise_dir / "Wwise_ExampleGame.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    captured = {}
    logs = []
    tool = object.__new__(P4AssetDiffTool)
    tool._execution_params = {"mode": "refresh"}
    tool._param_widget = None
    tool._results_sink = None
    tool._status_sink = lambda message: captured.__setitem__("status", message)
    tool._fields_sink = lambda fields: captured.__setitem__("fields", fields)
    tool._inspect_sink = None
    tool._last_rows = []
    tool._last_message = ""
    tool._wwise_project_lock = threading.Lock()
    tool._auto_wwise_project_path = ""
    tool._auto_wwise_project_checked = False
    tool.log = lambda message, _page=None: logs.append(str(message))
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool.safe_call_waapi = lambda *_args, **_kwargs: {
        "projectPath": str(project),
        "version": {"year": "2017"},
    }
    tool._detect_p4_connection = lambda _workspace: ("host:1666", "client_a")
    tool._load_tool27_p4_workspace = lambda: ""
    tool._load_remembered_wwise_project = lambda: ""
    tool._remember_wwise_project = lambda path: captured.__setitem__("remembered", path)
    tool._context = type(
        "Ctx",
        (),
        {"project_file_path": "", "connection_client": object()},
    )()
    _stub_refresh_p4(monkeypatch, tool)
    result = P4AssetDiffTool.execute(tool)
    assert result.success
    fields = captured["fields"]
    assert Path(fields["wwise_project"]) == project.resolve()
    assert Path(fields["p4_workspace"]) == content.resolve()
    assert fields["p4_port"] == "host:1666"
    assert fields["p4_client"] == "client_a"
    assert captured["remembered"] == str(project.resolve())
    assert captured["status"] == "p4_asset_diff_refresh_done"


def test_refresh_uses_context_project_path_when_waapi_empty(tmp_path, monkeypatch):
    content = tmp_path / "Game" / "Content"
    wwise_dir = content / "WwiseAudio"
    wwise_dir.mkdir(parents=True)
    project = wwise_dir / "Wwise_ExampleGame.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    captured = {}
    waapi_calls = []
    tool = object.__new__(P4AssetDiffTool)
    tool._execution_params = {"mode": "refresh"}
    tool._param_widget = None
    tool._status_sink = lambda message: captured.__setitem__("status", message)
    tool._fields_sink = lambda fields: captured.__setitem__("fields", fields)
    tool._inspect_sink = None
    tool._last_message = ""
    tool._wwise_project_lock = threading.Lock()
    tool._auto_wwise_project_path = ""
    tool._auto_wwise_project_checked = False
    tool.log = lambda message, _page=None: None
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool.safe_call_waapi = lambda *args, **kwargs: waapi_calls.append(args) or {}
    tool._detect_p4_connection = lambda _workspace: ("", "")
    tool._load_tool27_p4_workspace = lambda: ""
    tool._load_remembered_wwise_project = lambda: ""
    tool._remember_wwise_project = lambda path: None
    tool._context = type(
        "Ctx",
        (),
        {"project_file_path": str(project), "connection_client": object()},
    )()
    _stub_refresh_p4(monkeypatch, tool)
    result = P4AssetDiffTool.execute(tool)
    assert result.success
    assert waapi_calls
    assert Path(captured["fields"]["wwise_project"]) == project.resolve()
    assert Path(captured["fields"]["p4_workspace"]) == content.resolve()
    assert captured["status"] == "p4_asset_diff_refresh_done"


def test_refresh_does_not_call_waapi_when_disconnected(monkeypatch):
    waapi_calls = []
    captured = {}
    tool = object.__new__(P4AssetDiffTool)
    tool._execution_params = {"mode": "refresh"}
    tool._param_widget = None
    tool._status_sink = lambda message: captured.__setitem__("status", message)
    tool._fields_sink = lambda fields: captured.__setitem__("fields", fields)
    tool._inspect_sink = None
    tool._last_message = ""
    tool._wwise_project_lock = threading.Lock()
    tool._auto_wwise_project_path = ""
    tool._auto_wwise_project_checked = False
    tool.log = lambda message, _page=None: captured.setdefault("logs", []).append(str(message))
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool.safe_call_waapi = lambda *args, **kwargs: waapi_calls.append(args) or {}
    tool._detect_p4_connection = lambda _workspace: ("", "")
    tool._load_tool27_p4_workspace = lambda: ""
    tool._load_remembered_wwise_project = lambda: ""
    tool._remember_wwise_project = lambda path: None
    tool._context = type("Ctx", (), {"project_file_path": "", "connection_client": None})()
    _stub_refresh_p4(monkeypatch, tool)
    result = P4AssetDiffTool.execute(tool)
    assert result.success
    assert waapi_calls == []
    assert captured["status"] == "p4_asset_diff_refresh_failed"
    assert "logs" not in captured


def test_refresh_fills_content_from_p4_client_root(tmp_path, monkeypatch):
    content = tmp_path / "Game" / "Content"
    content.mkdir(parents=True)
    project_dir = tmp_path / "WwiseOnly"
    project_dir.mkdir()
    project = project_dir / "Game.wproj"
    project.write_text("<WwiseProject/>", encoding="utf-8")
    captured = {}
    tool = object.__new__(P4AssetDiffTool)
    tool._execution_params = {"mode": "refresh"}
    tool._param_widget = None
    tool._status_sink = lambda message: captured.__setitem__("status", message)
    tool._fields_sink = lambda fields: captured.__setitem__("fields", fields)
    tool._inspect_sink = None
    tool._last_message = ""
    tool._wwise_project_lock = threading.Lock()
    tool._auto_wwise_project_path = ""
    tool._auto_wwise_project_checked = False
    tool.log = lambda message, _page=None: None
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool.safe_call_waapi = lambda *_args, **_kwargs: {}
    tool._detect_p4_connection = lambda _workspace: ("host:1666", "audio")
    tool._load_tool27_p4_workspace = lambda: ""
    tool._load_remembered_wwise_project = lambda: ""
    tool._remember_wwise_project = lambda path: None
    tool._context = type(
        "Ctx",
        (),
        {"project_file_path": str(project), "connection_client": None},
    )()
    _stub_refresh_p4(monkeypatch, tool)
    tool._p4_info_from_directory = lambda *_args, **_kwargs: {
        "clientRoot": str(tmp_path / "Game"),
        "clientName": "audio",
        "serverAddress": "host:1666",
    }
    result = P4AssetDiffTool.execute(tool)
    assert result.success
    assert Path(captured["fields"]["wwise_project"]) == project.resolve()
    assert Path(captured["fields"]["p4_workspace"]) == content.resolve()
    assert captured["status"] == "p4_asset_diff_refresh_done"


def test_unpack_mode_logs_summary_and_emits_inspect(tmp_path, monkeypatch):
    captured = {}
    logs = []
    preview = {
        "ok": True,
        "path": str(tmp_path / "Test.bnk"),
        "parser": "structural",
        "header": {"Version": 125, "BankId": 2267201791},
        "hirc_count": 14,
        "media_count": 3,
        "groups": [{
            "id": "header",
            "kind": "header",
            "items": [{"id": "header-0", "title": "BKHD", "fields": []}],
        }],
    }
    monkeypatch.setattr(
        "watt.tools.p4_asset_diff.tool.preview_bank",
        lambda _path, is_cancelled=None: preview,
    )
    tool = P4AssetDiffTool()
    tool._execution_params = {"mode": "unpack", "bnk_path": str(tmp_path / "Test.bnk")}
    tool._param_widget = None
    tool._status_sink = lambda message: captured.__setitem__("status", message)
    tool._inspect_sink = lambda payload: captured.__setitem__("inspect", payload)
    tool._fields_sink = None
    tool._last_message = ""
    tool.log = lambda message, _page=None: logs.append(str(message))
    def fake_t(key, *args):
        templates = {
            "p4_asset_diff_unpack_ok": "二进制解包: Version={0}, BankId={1}, HIRC={2}, Media={3}",
        }
        text = templates.get(key, key)
        return text.format(*args) if args else text
    tool.t = fake_t
    tool.is_cancelled = lambda: False
    result = P4AssetDiffTool.execute(tool)
    assert result.success
    assert logs == ["二进制解包: Version=125, BankId=2267201791, HIRC=14, Media=3"]
    assert captured["inspect"]["hirc_count"] == 14
    assert "CAkEvent" not in "\n".join(logs)


def test_forced_vcs_prefers_panel_over_env_and_p4_fields(monkeypatch):
    monkeypatch.setenv("WATT_ASSET_DIFF_VCS", "p4")
    assert P4AssetDiffTool._forced_vcs({"vcs": "git"}) == "git"
    monkeypatch.delenv("WATT_ASSET_DIFF_VCS", raising=False)
    assert P4AssetDiffTool._forced_vcs({"vcs": "svn"}) == "svn"
    assert P4AssetDiffTool._forced_vcs({"vcs": "auto", "p4_port": "host:1666"}) == "p4"
    assert P4AssetDiffTool._forced_vcs({"vcs": "auto"}) == ""
    assert P4AssetDiffTool._forced_vcs({"p4_client": "audio"}) == "p4"


def test_validate_params_skips_p4_fields_for_git(tmp_path):
    content = tmp_path / "Content"
    content.mkdir()
    tool = object.__new__(P4AssetDiffTool)
    ok, error = P4AssetDiffTool.validate_params(tool, {
        "baseline": "head",
        "vcs": "git",
        "p4_workspace": str(content),
        "p4_port": "",
        "p4_client": "",
    })
    assert ok, error
    ok, error = P4AssetDiffTool.validate_params(tool, {
        "baseline": "head",
        "vcs": "p4",
        "p4_workspace": str(content),
        "p4_port": "host:1666",
        "p4_client": "",
    })
    assert not ok
