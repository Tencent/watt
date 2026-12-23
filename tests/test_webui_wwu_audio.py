"""WebUI WAV previews must show references before offering batch writes."""
from unittest.mock import Mock

import pytest
import soundfile as sf

from watt.core import mono_wav
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_streaming import authoring
from watt.webui.wwu_review import _wav_lines
from . import test_mono_impact as mono_impact_fixtures
from . import test_mono_offline as mono_offline_fixtures
from . import test_wwu_references as wwu_references_fixtures
from .test_mono_impact import request
from .test_mono_offline import _wavs
from .test_wwu_references import guid
from .test_webui_wwu import _preview

project = mono_impact_fixtures.project
runner = mono_offline_fixtures.runner
saved = wwu_references_fixtures.saved
sounds = mono_offline_fixtures.sounds


@pytest.mark.parametrize("choice", ["cancel", "apply"])
def test_conversion_lists_all_wavs_and_references_before_writing(project, runner, sounds, choice):
    tool = CheckMonoTool()
    original = _wavs(project)
    runtime = _preview(tool, {**sounds, "target_channels": "mono", "convert_mode": "right"}, choice)
    prompt = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs
    lines = "\n".join(prompt["items"])
    assert all(str(path) in lines for path in original)
    assert "right" in lines and "inactive" in lines and "SHA256" in lines
    assert all(guid(n) in lines for n in (102, 104, 105, 106, 108, 201, 401))
    assert str(project) in prompt["content"]
    if choice == "apply":
        assert tool.run.call_count == 2
        assert tool.run.call_args.args[0]["behavior"]["plan_id"] in prompt["content"]
        assert all(sf.info(path).channels == 1 for path in original)
    else:
        assert tool.run.call_count == 1 and _wavs(project) == original


def test_impact_is_required_and_blocked_owners_remain_visible(project, runner):
    params = request(project)
    runtime = _preview(CheckMonoTool(), params)
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    assert any("music_track" in row["Blockers"] for row in runtime.last_tool_result()["items"])
    plan = runner(params)["plan"]
    assert not _wav_lines(plan)
    assert not _wav_lines({**plan, "impact": {}})
    assert not _wav_lines({**plan, "files": plan["files"][:1]})


def test_list_and_confirm_recovery_with_the_same_saved_ids(runner, project, sounds, monkeypatch):
    original = _wavs(project)
    token = runner(sounds)["plan"]["plan_id"]
    with monkeypatch.context() as patch:
        patch.setattr(mono_wav, "_rollback", Mock(side_effect=OSError("rollback unavailable")))
        patch.setattr(authoring, "ensure_project_closed", Mock(side_effect=[None, None, ValueError("interrupted")]))
        assert runner(sounds, token)["plan"]["conversion_summary"] == {"manual_recovery": 2}
    params = request(project, ids=(102, 104), recover_wav=True)
    listing = _preview(CheckMonoTool(), {**params, "target": {"mode": "project"}, "target_channels": "mono"})
    listing.dialog_manager.show_confirm_dialog.assert_not_called()
    assert [row["Sound GUID"] for row in listing.last_tool_result()["items"]] == [guid(102), guid(104)]
    tool = CheckMonoTool()
    restore = _preview(tool, {**params, "target_channels": "stereo", "convert_mode": "left"}, "apply")
    assert tool.run.call_args.args[0]["tool_params"] == params["tool_params"]
    assert any("restore" in line for line in restore.dialog_manager.show_confirm_dialog.call_args.kwargs["items"])
    assert tool.run.call_count == 2 and _wavs(project) == original
