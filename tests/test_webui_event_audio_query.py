"""Event/audio WebUI handoffs use only evidence from the displayed run."""
import csv
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from watt.tools.event_audio_query.tool import EventAudioQueryTool
from watt.tools.utils import ToolResult
from watt.webui.api import ShellApi
from watt.webui.audio_query import event_inputs, report_links
from .test_check_streaming_wwu import guid
from .test_gui_run_pilot import _runtime_stub
from .test_webui_wwu import _preview


def test_audio_query_uses_common_read_only_runner(tmp_path):
    tool = EventAudioQueryTool()
    runtime = _runtime_stub()
    runtime.auto_fix = True
    options = {"inputs": ["Play_Step", "Step.wav", guid(1)]}
    online = runtime._merged_cli_params(tool, None, {
        "tool_params": options, "waapi_connect_tried": True, "target": {"mode": "selection"},
    })
    assert online["behavior"] == {"backend": "waapi", "apply_fix": False}
    assert online["tool_params"] == options and "target" not in online
    assert tool.validate_params(online)[0]
    project = tmp_path / "Saved.wproj"
    project.touch()
    options = {**options, "project_file": str(project)}
    tool.run = Mock(return_value=ToolResult(
        True, "ok", items=[{"event_id": guid(1)}], headers=["ID"], row_func=lambda row: [row["event_id"]],
        plan={"backend": "wwu", "project_file": str(project), "read_only": True},
    ))
    runtime = _preview(tool, {"tool_params": options})
    request = tool.run.call_args.args[0]
    assert tool.validate_params(request)[0] and request["tool_params"] == options and "target" not in request
    assert runtime.last_tool_result()["audio_links"] == [{"event_id": guid(1)}]
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()


@pytest.mark.parametrize("backend", ["waapi", "wwu"])
def test_localized_preview_has_bounded_links_and_complete_csv_xlsx(tmp_path, backend):
    runtime = _runtime_stub()
    size = 311
    runtime._render_tool_result(EventAudioQueryTool(), ToolResult(
        True, "ok", headers=["事件"], items=[{"event_id": guid(i), "coverage": [1]} for i in range(size)],
        row_func=lambda row: [row["event_id"]], filename_base="Events", plan={"backend": backend},
    ))
    preview = json.loads(runtime.last_tool_result_json())
    assert preview["item_count"] == size
    assert len(preview["items"]) == len(preview["audio_links"]) == 300
    assert preview["items"][7] == {"事件": guid(7)}
    assert preview["audio_links"][7] == {"event_id": guid(7)}
    api = ShellApi(runtime)
    for fmt in ("csv", "xlsx"):
        path = tmp_path / ("Events." + fmt)
        api.pick_save_path = Mock(return_value=str(path))
        assert not api.export_tool_result(preview["run_id"] + 1, fmt)["ok"]
        api.pick_save_path.assert_not_called()
        assert api.export_tool_result(preview["run_id"], fmt)["ok"]
        assert api.pick_save_path.call_args.args[0] == path.name
        if fmt == "csv":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                values = [row[0] for row in csv.reader(stream)]
        else:
            with ZipFile(path) as archive:
                sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
                values = [cell.text for cell in sheet.findall(".//{*}t")]
        assert values == ["事件", *map(guid, range(size))]


@pytest.mark.parametrize("action", ["event", "sound"])
def test_select_requires_same_project_and_revalidated_object(tmp_path, action):
    runtime = _runtime_stub()
    project = tmp_path / "copy" / "Game.wproj"
    info = {"id": guid(7), "type": action.title(), "path": r"\Events\Play_Foot"}
    link = {action + "_id": info["id"], action + "_path": info["path"]}
    runtime._last_tool_result = {
        "tool_id": "event_audio_query", "items": [{}], "run_id": 3, "audio_links": [link],
        "project_file": str(project), "backend": "wwu",
    }
    current = {"filePath": str(tmp_path / "Game.wproj")}
    obj = info.copy()
    selections = []

    def call(uri, args):
        if uri == "ak.wwise.core.object.get":
            if args["from"] == {"ofType": ["Project"]}:
                return {"return": [current]}
            assert args["from"] == {"id": [guid(7)]}
            return {"return": [obj]}
        assert uri == "ak.wwise.ui.desktop.selectObjects"
        selections.append(args)
        return {}

    runtime.is_connected = lambda: True
    runtime.get_client = lambda: Mock(call=call)
    activate = ShellApi(runtime).activate_audio_row
    assert not activate(3, 0, action)["ok"]
    current["filePath"] = str(project)
    for key, value in [("type", "Action"), ("id", guid(9)), ("path", r"\Other")]:
        obj[key] = value
        assert not activate(3, 0, action)["ok"]
        obj[key] = info[key]
    assert not activate(2, 0, action)["ok"]
    assert not activate(3, -1, action)["ok"]
    runtime._running = True
    assert not activate(3, 0, action)["ok"]
    runtime._running = False
    assert not selections
    assert activate(3, 0, action)["ok"]
    assert selections == [{"objects": [{"id": guid(7), "@SelectionType": "selected"}]}]


def test_handoff_deduplicates_only_confirmed_event_guids():
    rows = [
        {"status": "matched", "references": [{"event_guid": guid(1)}, {"event_guid": guid(1)}]},
        {"status": "ambiguous", "references": [{"event_guid": guid(2)}]},
        {"status": "matched", "references": [{"event_guid": "name"}]},
        {"type": "Sound", "id": guid(3)}, {"type": "Event", "id": guid(4)},
    ]
    assert event_inputs(rows) == [guid(1), guid(4)]
    links = report_links("find_bank", rows, {})["audio_links"]
    assert [item["inputs"] for item in links] == [[guid(1)], [], [], [], [guid(4)]]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_browser_combines_lines_native_drop_and_backend_without_running_on_navigation():
    shell = (Path(__file__).parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")

    def section(start, end):
        return shell[shell.index("  function " + start):shell.index("  function " + end)]

    script = (section("asPathList(", "samePaths(") + section("audioInputs(", "bindAudioLinks(")
              + section("wwuPreviewRequest(", "bindToolPanelActions(")
              + section("collectParams(", "coerceList(") + r"""
const assert = require("node:assert/strict");
const id = "event_audio_query", state = { toolId: id }, calls = [];
const panel = {open:false}, host = {
  "#audio-inputs": {value:"  Play_Test \r\nPlay_Test\n\n",dispatchEvent(){}},
  "[data-wwu-project]": {value:"", closest(){ return panel; }},
};
function $(selector){ return selector === "#tool-ui-host" ? host : host[selector]; }
function $$(){ return []; }
function usesProjectWwuScope(){ return false; }
function isWebMode(){ return false; }
function updateViewResultBtn(){}
function updateExecState(){}
function closeToolResultModal(){}
function apiCall(name, args){ calls.push([name,...args]); return Promise.resolve({ok:true}); }
prefillAudioTool(host,id,{inputs:["Play_Hit"],project_file:"D:/copy.wproj"});
addAudioFiles(host,["D:/fx 1.wav","D:/ev.uasset","D:/other.txt","D:/fx 1.wav","fx.wav"]);
assert.equal(calls.length,0);
assert.equal(panel.open,true);
const inputs = ["Play_Test","Play_Test","Play_Hit","D:/fx 1.wav","D:/ev.uasset"];
startToolRun(wwuPreviewRequest(host,id));
assert.equal(calls[0][0],"run_tool");
assert.equal(calls[0][1],id);
assert.deepEqual(calls[0][2].tool_params,{project_file:"D:/copy.wproj",inputs});
assert.equal(calls[0][2].behavior.backend,"wwu");
assert.equal(calls[0][2].target,undefined);
state.connected = true;
state.running = false;
startToolRun();
assert.deepEqual(calls[1][2].tool_params,{inputs});
assert.equal(calls[1][2].behavior.backend,"waapi");
""")
    subprocess.run(["node", "-"], text=True, encoding="utf-8", input=script, check=True)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_previous_result_fade_out_cannot_hide_a_fast_query():
    shell = (Path(__file__).parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    script = shell[shell.index("  function closeToolResultModal("):shell.index("  function updateViewResultBtn(")]
    script += """
const assert = require("node:assert/strict");
let hidden = false, open = true, finish;
const overlay = {
  classList: { remove(){open=false;}, contains(){return open;} },
  setAttribute(name){if(name==="hidden")hidden=true;}
};
function $(selector){return overlay;}
function setTimeout(cb){finish=cb;}
closeToolResultModal();
open = true;
finish();
assert.equal(hidden,false);
closeToolResultModal();
finish();
assert.equal(hidden,true);
"""
    subprocess.run(["node", "-"], text=True, encoding="utf-8", input=script, check=True)
