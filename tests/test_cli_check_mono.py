# -*- coding: utf-8 -*-
"""CLI contract tests for check_mono (no live Wwise)."""

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import ToolResult


def _sound(obj_id="snd-1", name="StereoSfx"):
    return {
        "id": obj_id,
        "name": name,
        "type": "Sound",
        "path": f"\\Actor-Mixer Hierarchy\\{name}",
    }


def _tool(wav_path):
    tool = CheckMonoTool()
    sound = _sound()
    tool._resolve_target_objects = lambda target: [sound]
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool.show_confirm_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show confirm dialogs")
    )
    tool.show_fix_or_export_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show fix/export dialogs")
    )

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        transform = (args or {}).get("transform") or []
        if transform and transform[0].get("select") == ["descendants"]:
            return {"return": []}
        ids = args["from"]["id"]
        if not transform:
            return {"return": [{"id": guid, "childrenCount": 1} for guid in ids]}
        return {
            "return": [{
                "id": "src-" + guid,
                "parent": {"id": guid},
                "type": "AudioFileSource",
                "name": "src",
                "originalFilePath": str(wav_path),
            } for guid in reversed(ids)]
        }

    tool.safe_call_waapi = fake_safe_call
    return tool


def _params(*, apply_fix=False, target_channels=1, convert_mode="downmix"):
    return {
        "target": {"mode": "selection"},
        "behavior": {"apply_fix": apply_fix},
        "tool_params": {
            "target_channels": target_channels,
            "convert_mode": convert_mode,
        },
    }


def _stereo(path):
    sf.write(path, np.array([[0.5, -0.25], [0.25, 0.125]]), 48000, subtype="PCM_24")
    return path


def _writable_context():
    return ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )


def test_check_mono_cli_opt_in_and_capabilities():
    tool = CheckMonoTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_supported"] is True
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["read_only"] is False
    assert caps["mutates_project"] is False
    assert caps["can_fix"] is True
    assert caps["can_export"] is True
    assert "selection" in caps["supports_targets"]


def test_check_mono_param_schema_contains_contract_fields():
    schema = CheckMonoTool().get_param_schema()
    tool_params = schema["properties"]["tool_params"]["properties"]
    assert tool_params["target_channels"]["enum"] == [1, 2]
    assert tool_params["convert_mode"]["enum"] == ["downmix", "left", "right"]
    assert "behavior" in schema["properties"]
    assert "target" in schema["properties"]


def test_check_mono_validate_params():
    tool = CheckMonoTool()
    assert tool.validate_params({"tool_params": {}}) == (True, "")
    ok, error = tool.validate_params({"tool_params": {"target_channels": 3}})
    assert ok is False
    assert "target_channels" in error
    ok, error = tool.validate_params({"tool_params": {"convert_mode": "mid"}})
    assert ok is False
    assert "convert_mode" in error
    ok, error = tool.validate_params("not-an-object")
    assert ok is False


def test_check_mono_run_does_not_call_execute(tmp_path):
    wav = tmp_path / "stereo.wav"
    wav.write_bytes(b"RIFF")
    tool = _tool(wav)
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("execute() must not be used by CLI run()"))
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    with patch("watt.core.audio_utils.get_wav_channels", return_value=2):
        result = tool.run(_params(apply_fix=False), context)
    assert result.success is True
    assert len(result.items) == 1


def test_check_mono_apply_fix_false_does_not_convert_wav(tmp_path):
    wav = _stereo(tmp_path / "stereo.wav")
    before = wav.read_bytes()
    tool = _tool(wav)
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    result = tool.run(_params(apply_fix=False), context)
    assert wav.read_bytes() == before and list(tmp_path.iterdir()) == [wav]
    assert result.can_fix is True
    assert result.items[0]["channels"] == 2


def test_check_mono_apply_fix_requires_filesystem(tmp_path):
    wav = _stereo(tmp_path / "stereo.wav")
    before = wav.read_bytes()
    tool = _tool(wav)
    context = ToolExecutionContext(
        headless=True,
        permission_policy=PermissionPolicy(allow_filesystem=False, yes=False),
    )
    with pytest.raises(AgentError) as exc:
        tool.run(_params(apply_fix=True), context)
    assert exc.value.code == "PERMISSION_DENIED"
    assert not tool.run(_params(apply_fix=True), None).success
    assert wav.read_bytes() == before and list(tmp_path.iterdir()) == [wav]


@pytest.mark.parametrize("conversion_succeeded", [True, False])
def test_check_mono_apply_fix_reports_conversion_outcome(tmp_path, conversion_succeeded):
    from watt.core.mono_wav import _verify

    wav = _stereo(tmp_path / "stereo.wav")
    original = wav.read_bytes()
    tool = _tool(wav)
    with patch(
        "watt.core.mono_wav._verify", side_effect=_verify if conversion_succeeded else OSError("disk error")
    ) as verify:
        result = tool.run(_params(apply_fix=True, convert_mode="left"), _writable_context())
    verify.assert_called_once()
    assert result.success is conversion_succeeded
    assert f"{int(not conversion_succeeded)} failed" in result.message
    if conversion_succeeded:
        assert sf.read(wav)[0].tolist() == [0.5, 0.25]
        assert Path(result.plan["files"][0]["backup"]).read_bytes() == original
    else:
        assert wav.read_bytes() == original and list(tmp_path.iterdir()) == [wav]


def test_shared_wav_counts_physical_files_and_retains_source_relations(tmp_path):
    wav = _stereo(tmp_path / "shared.wav")
    tool = _tool(wav)
    tool._resolve_target_objects = lambda target: [_sound("snd-1"), _sound("snd-2")]
    tool.safe_call_waapi = lambda proc, args: {
        "return": [
            {
                "id": "src-" + args["from"]["id"][0],
                "name": "source",
                "type": "AudioFileSource",
                "originalFilePath": (
                    str(wav) if args["from"]["id"][0] == "snd-1" else str(tmp_path / ".." / tmp_path.name / wav.name)
                ),
            }
        ]
    }
    result = tool.run(_params(apply_fix=True), _writable_context())
    assert result.success and "Converted 1 WAV" in result.message, result.message
    assert len(result.plan["coverage"]) == 2
    row, = result.plan["files"]
    assert row["status"] == "converted" and row["subtype"] == "PCM_24"
    assert {link["sound_guid"] for link in row["sources"]} == {"snd-1", "snd-2"}
    assert len({link["source_guid"] for link in row["sources"]}) == 2
    assert [r["reason"] for r in result.items] == ["converted", "converted"]
    assert len(list(tmp_path.glob("*.bak"))) == 1


def test_unreadable_source_blocks_other_files(tmp_path):
    wav = _stereo(tmp_path / "stereo.wav")
    before = wav.read_bytes()
    tool = _tool(wav)
    tool.safe_call_waapi = lambda *args: {"return": [
        {"id": str(i), "type": "AudioFileSource", "originalFilePath": str(path)}
        for i, path in enumerate((wav, tmp_path / "missing.wav"))]}
    result = tool.run(_params(apply_fix=True), _writable_context())
    assert not result.success and "wav_missing" in result.message
    assert wav.read_bytes() == before and list(tmp_path.iterdir()) == [wav]


def test_project_avoids_recursive_expansion_and_repeated_reads(tmp_path):
    from watt.core.audio_utils import get_wav_channels

    wav = _stereo(tmp_path / "shared.wav")
    tool = _tool(wav)
    tool._resolve_target_objects = lambda target: [
        {"id": "folder", "name": "Folder", "type": "Folder"}, _sound("a"), _sound("b"), _sound("a")]
    with patch.object(tool, "safe_call_waapi", wraps=tool.safe_call_waapi) as calls, patch(
        "watt.core.audio_utils.get_wav_channels", wraps=get_wav_channels
    ) as channels:
        result = tool.run({**_params(), "target": {"mode": "project"}}, ToolExecutionContext())
    assert result.success and len(result.items) == 2 and len(result.plan["files"]) == 1
    assert calls.call_count == 2
    assert all(c.args[1]["from"]["id"] == ["a", "b"] for c in calls.call_args_list)
    assert calls.call_args_list[0].args[1]["options"]["return"] == ["id", "childrenCount"]
    assert calls.call_args_list[1].args[1]["transform"] == [{"select": ["children"]}]
    channels.assert_called_once()


def test_partial_descendant_query_does_not_convert_other_sounds(tmp_path):
    wav = _stereo(tmp_path / "shared.wav")
    before = wav.read_bytes()
    tool = _tool(wav)
    tool._resolve_target_objects = lambda target: [_sound(), {"id": "folder", "name": "Folder", "type": "Folder"}]
    tool.safe_call_waapi = lambda *args: None
    result = tool.run(_params(apply_fix=True), _writable_context())
    assert not result.success and "Incomplete descendants" in result.message
    assert wav.read_bytes() == before and list(tmp_path.iterdir()) == [wav]


def test_changed_source_is_part_of_preview_evidence(tmp_path):
    wav = _stereo(tmp_path / "same_format.wav")
    tool = _tool(wav)
    with patch.object(tool, "verify_live_plan") as verify:
        tool.run(_params(), _writable_context())
        first = verify.call_args.args[0]["files"][0]["sha256"]
        sf.write(wav, np.zeros((2, 2)), 48000, subtype="PCM_24")
        tool.run(_params(), _writable_context())
        assert verify.call_args.args[0]["files"][0]["sha256"] != first


def test_stereo_target_is_scan_only(tmp_path):
    path = tmp_path / "mono.wav"
    sf.write(path, np.zeros(8), 48000)
    tool = _tool(path)
    assert not tool.run(_params(target_channels=2), _writable_context()).can_fix
    applied = tool.run(_params(target_channels=2, apply_fix=True), _writable_context())
    assert not applied.success and sf.info(path).channels == 1


class _Combo:
    def __init__(self, index):
        self._index = index

    def currentIndex(self):
        return self._index


def test_build_params_from_gui_maps_combo_indexes():
    tool = CheckMonoTool()
    tool._param_target_channels = _Combo(1)
    tool._param_convert_mode = _Combo(2)
    params = tool.build_params_from_gui(None)
    assert params["tool_params"]["target_channels"] == 2
    assert params["tool_params"]["convert_mode"] == "right"
    assert params["behavior"]["apply_fix"] is False


def test_execute_delegates_to_run_and_returns_result():
    tool = CheckMonoTool()
    seen = {}

    def fake_run(params, context):
        seen["interactive"] = getattr(context, "interactive", False)
        return ToolResult(success=True, message="from-run", items=[])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True
