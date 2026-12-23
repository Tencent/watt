"""Offline fixtures, browser parameter isolation and live playback consent without a real transport."""
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_loudness.report import _report
from watt.tools.utils import ToolResult
from . import test_audio_checks_wwu as audio_checks_wwu_fixtures
from .test_audio_checks_wwu import guid, offline_tool, params
from .test_gui_run_pilot import _runtime_stub
from .test_webui_wwu import _preview

audio_project = audio_checks_wwu_fixtures.audio_project


ROOT = Path(__file__).parents[1]


def _localized_tool(lang="zh"):
    tool = CheckLoudnessTool()
    pack = json.loads((ROOT / "tools/check_loudness/i18n" / (lang + ".json")).read_text(encoding="utf-8"))
    tool.t = lambda key, *args: pack[key].format(*args)
    return tool


def test_saved_loudness_uses_explicit_sound_ids_no_playback_and_no_legacy_threshold(audio_project):
    tool = offline_tool(CheckLoudnessTool)
    options = {"mode": "loudness", "lufs_i_threshold": -21.5, "momentary_max_threshold": -15,
               "sample_peak_threshold": -0.5}
    runtime = _preview(tool, params(audio_project, options))
    request, context = tool.run.call_args.args
    assert request["target"] == {"mode": "ids", "ids": [guid(1)]}
    assert request["tool_params"] == {**options, "include_descendants": False, "project_file": str(audio_project)}
    assert not context.permission_policy.allow_playback
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    assert len(runtime.last_tool_result()["items"]) == 5


def test_static_wwu_platform_and_original_rms_arguments_remain_distinct(audio_project):
    runtime, tool = _runtime_stub(), CheckLoudnessTool()
    rms = runtime._merged_cli_params(tool, None, {"threshold": -7.5})
    assert rms["tool_params"] == {"threshold": -7.5, "include_descendants": True}
    assert rms["target"] == {"mode": "selection"} and tool.validate_params(rms)[0]
    request = params(audio_project, {"mode": "static", "platform": "Android", "confirm_playback": True})
    offline = runtime._merged_cli_params(tool, None, request)
    assert offline["tool_params"] == {"mode": "static", "platform": "Android",
                                      "include_descendants": False, "project_file": str(audio_project)}
    assert tool.validate_params(offline)[0]


def _render():
    runtime = _runtime_stub()
    runtime._window = object()
    runtime.is_connected = lambda: True
    project = {"filePath": "D:/Test.wproj"}
    obj = {"type": "Event", "id": guid(3), "path": r"\Events\Play_Step"}

    def call(uri, args):
        assert uri == "ak.wwise.core.object.get"
        if args["from"] == {"ofType": ["Project"]}:
            return {"return": [project]}
        assert args["from"] == {"id": [guid(3)]}
        return {"return": [obj]}

    runtime.get_client = Mock(return_value=Mock(call=call))
    tool = CheckLoudnessTool()
    tool.run = Mock(return_value=ToolResult(True, "ok"))
    # A stale, browser-provided true cannot authorize this or a second run.
    request = {"tool_params": {"mode": "render", "capture_seconds": 5, "confirm_playback": True},
               "target": {"mode": "ids", "ids": [guid(3)]}}
    return runtime, tool, request, project, obj


@pytest.mark.parametrize(
    "reason", ["cancel", "project", "path", "type", "stop", "offline", "seconds", "missing_window"]
)
def test_render_does_not_run_on_invalid_targets_or_expired_consent(reason):
    runtime, tool, request, project, obj = _render()
    if reason == "offline":
        request["behavior"] = {"backend": "wwu"}
    if reason == "seconds":
        request["tool_params"]["capture_seconds"] = 31
    if reason == "type":
        obj["type"] = "Sound"
    if reason == "missing_window":
        runtime._window = None

    def dialog(**kwargs):
        if reason == "project":
            project["filePath"] = "D:/copy/Test.wproj"
        if reason == "path":
            obj["path"] = r"\Events\Other"
        if reason == "stop":
            runtime._cancel = True
        return "cancel" if reason == "cancel" else "play_once"

    runtime.dialog_manager.show_confirm_dialog = Mock(side_effect=dialog)
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert not runtime.events[-1][1]["ok"]
    tool.run.assert_not_called()
    if reason in ("offline", "type", "seconds", "missing_window"):
        runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    else:
        runtime.dialog_manager.show_confirm_dialog.assert_called_once()


def test_only_one_approved_run_has_playback_permission():
    runtime, tool, request, _, _ = _render()
    previous = runtime.context.permission_policy
    prompt = runtime.dialog_manager.show_confirm_dialog = Mock(side_effect=["play_once", "cancel"])
    assert "confirm_playback" not in runtime._merged_cli_params(tool, None, request)["tool_params"]
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert runtime.events[-1][1]["ok"]
    assert prompt.call_args.kwargs["items"] == ["D:/Test.wproj", r"\Events\Play_Step", guid(3)]
    command, context = tool.run.call_args.args
    assert context.permission_policy.allow_playback and not context.permission_policy.can_mutate()
    assert command["tool_params"] == {"mode": "render", "capture_seconds": 5, "confirm_playback": True}
    assert tool.validate_params(command)[0]
    assert runtime.context.permission_policy is previous
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert not runtime.events[-1][1]["ok"]
    assert prompt.call_count == 2 and tool.run.call_count == 1
    assert runtime.context.permission_policy is previous


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_static_table_localized_but_evidence_keeps_raw_headers_and_full_rows(lang):
    runtime, tool = _runtime_stub(), _localized_tool(lang)
    rows = [{"name": "=Name", "gain_db": 2, "loudness": {"lufs_i": -12, "momentary_max": -10, "sample_peak": -2}}
            for _ in range(305)]
    result = _report({"mode": "static"}, {"backend": "waapi"}, rows, True)
    runtime._render_tool_result(tool, result)
    preview = json.loads(runtime.last_tool_result_json())
    assert len(preview["items"]) == 300 and preview["item_count"] == 305
    assert len(runtime.last_tool_result()["items"]) == 305
    assert "305" in preview["message"]
    row = preview["items"][0]
    assert row[tool.t("check_loudness_col_name")] == "'=Name"
    assert row[tool.t("check_loudness_col_estimated_lufs_i")] == "-10"
    assert row[tool.t("check_loudness_col_status")] == tool.t("check_loudness_status_above_threshold")
    assert "estimated_lufs_i" in result.headers and result.plan["coverage"][0]["name"] == "=Name"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_mode_switch_omits_hidden_values_and_render_cannot_be_sent_offline():
    shell = (ROOT / "webui/static/shell.js").read_text(encoding="utf-8")
    script = shell[shell.index("  function bindLoudnessPanel("):shell.index("  /* ---------------- Connection")]
    script += """
const assert=require("node:assert/strict");
const offline={}, event={value:"{00000000-0000-0000-0000-000000000003}"}, selected={};
const mode={value:"rms",addEventListener(_event,fn){this.sync=fn;}};
function $(s){return {"#loudness-mode":mode,"#loudness-event":event,\
".wwu-preview":offline,"#loudness-selected":selected}[s];}
const fields=[
  ["threshold",-6,"rms"],["lufs_i_threshold",-23,"loudness static render"],
  ["momentary_max_threshold",-14,"loudness static render"],["sample_peak_threshold",-1,"loudness static render"],
  ["capture_seconds",5,"render"]
].map(([key,value,modes])=>({
  value, getAttribute(k){return k==="data-loudness-modes"?modes:key;},
  closest(){return this;}, reportValidity(){return this.value!=="";}
}));
function $$(){return fields;}
bindLoudnessPanel({});
const saved={tool_params:{project_file:"D:/game.wproj",platform:"Android"},behavior:{backend:"wwu"}};
assert.deepEqual(loudnessRequest({},{}).tool_params,{mode:"rms",threshold:-6});
mode.value="static";mode.sync();
assert.equal(loudnessRequest({},saved).tool_params.platform,"Android");
assert.equal(loudnessRequest({},{}).tool_params.platform,undefined);
mode.value="loudness";mode.sync();
assert.deepEqual(loudnessRequest({},saved).tool_params,{mode:"loudness",project_file:"D:/game.wproj",
  lufs_i_threshold:-23,momentary_max_threshold:-14,sample_peak_threshold:-1});
mode.value="render";mode.sync();
assert.equal(offline.hidden,true);
assert.equal(loudnessRequest({},saved),null);
let playback=loudnessRequest({},{});
assert.deepEqual(playback.target,{mode:"ids",ids:[event.value]});
assert.equal(playback.tool_params.capture_seconds,5);
assert.equal(playback.tool_params.confirm_playback,undefined);
fields[4].value="";
assert.equal(loudnessRequest({},{}),null);
mode.value="rms";mode.sync();
assert.equal(offline.hidden,false);
assert.deepEqual(loudnessRequest({},{}).tool_params,{mode:"rms",threshold:-6});
"""
    subprocess.run(["node", "-"], text=True, encoding="utf-8", input=script, check=True)
