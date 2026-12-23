"""Exercise the online platform scan and the separate, user-initiated WWU preview."""
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool
from watt.tools.utils import ToolResult
from watt.webui.page_adapter import apply_params_to_tool
from .test_gui_run_pilot import _runtime_stub


PREVIEW = {
    "target": {"mode": "ids", "ids": ["{11111111-1111-1111-1111-111111111111}",
                                      "{22222222-2222-2222-2222-222222222222}"]},
    "tool_params": {"project_file": r"E:\Wwise\项目.wproj", "platforms": ["Android", "iOS High"]},
    "behavior": {"backend": "wwu", "apply_fix": False},
}


@pytest.mark.parametrize("outcome", ["scan", "refresh", "failed", "cancelled", "exception", "no_candidates"])
def test_worker_publishes_only_successful_online_handoffs(outcome):
    runtime, tool = _runtime_stub(), PlatformUnrandomizeTool()
    runtime._review_wwu_plan = Mock(side_effect=AssertionError("Online scan attempted offline approval"))
    params = {"mode": "refresh" if outcome == "refresh" else "scan", "platform_request_id": 17}
    apply_params_to_tool(tool, params, runtime)

    def run(request, context):
        assert request["behavior"]["apply_fix"] is False
        if outcome == "exception":
            raise RuntimeError("interrupted")
        if outcome == "cancelled":
            runtime._cancel = True
        if outcome == "refresh":
            return None
        plan = {"backend": "waapi", "read_only": True}
        if outcome != "no_candidates":
            plan["wwu_preview"] = PREVIEW
        return ToolResult(outcome != "failed", "done", plan=plan)

    tool.run = Mock(side_effect=run)
    runtime._execute_worker(tool, None, tool.tool_id, params)
    tool.run.assert_called_once()
    runtime._review_wwu_plan.assert_not_called()
    assert runtime.events[-2] == ("platform_wwu_preview", {
        "request_id": 17, "preview": PREVIEW if outcome == "scan" else {},
    })
    assert runtime.events[-1][0] == "tool_done"
    assert runtime.events[-1][1]["ok"] is (outcome in ("scan", "refresh", "no_candidates"))


def test_legacy_online_write_is_rejected_instead_of_becoming_a_successful_scan():
    runtime, tool = _runtime_stub(), PlatformUnrandomizeTool()
    params = {"mode": "scan", "platform_request_id": 4, "behavior": {"apply_fix": True}}
    tool.safe_call_waapi = Mock()
    apply_params_to_tool(tool, params, runtime)
    runtime._execute_worker(tool, None, tool.tool_id, params)
    tool.safe_call_waapi.assert_not_called()
    assert runtime.events[-2] == ("platform_wwu_preview", {"request_id": 4, "preview": {}})
    assert not runtime.events[-1][1]["ok"]


def test_wwu_preview_still_uses_shared_approval_without_new_handoff():
    runtime, tool = _runtime_stub(), PlatformUnrandomizeTool()
    result = ToolResult(True, "WWU preview", plan={"backend": "wwu"})
    tool.run = Mock(return_value=result)
    runtime._review_wwu_plan = Mock(return_value=result)
    params = {**PREVIEW, "project_file": "stale.wproj", "platforms": [{"name": "stale"}]}
    apply_params_to_tool(tool, params, runtime)
    runtime._execute_worker(tool, None, tool.tool_id, params)
    tool.run.assert_called_once()
    sent = tool.run.call_args.args[0]
    assert {key: sent[key] for key in PREVIEW} == PREVIEW
    runtime._review_wwu_plan.assert_called_once_with(tool, result, sent, None)
    assert [name for name, _ in runtime.events] == ["tool_done"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_prefills_once_ignores_stale_requests_and_preserves_manual_input():
    source = (Path(__file__).resolve().parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += "const preview = " + json.dumps(PREVIEW) + ";\n"
    script += r"""
    const assert = require("node:assert/strict");
    const id = "platform_unrandomize", host = {}, details = {}, requests = [];
    const fields = {"#tool-ui-host":host}, buttons = {};
    function input(action) {
      return {value:"", dataset:{}, handlers:{}, closest:()=>details,
        getAttribute:key=>key === "data-tool-action" ? action : null,
        addEventListener(key, fn) { this.handlers[key] = fn; },
        edit(value) { this.value = value; this.handlers.input(); }};
    }
    const ids = fields["[data-wwu-ids]"] = input();
    const platforms = fields["[data-wwu-list='platforms']"] = input();
    platforms.getAttribute = key => key === "data-wwu-list" ? "platforms" : null;
    const project = fields["[data-wwu-project]"] = input();
    const online = fields["#platform-project-file"] = input();
    for (const name of ["scan", "refresh", "apply", "preview-wwu", "clear"]) buttons[name] = input(name);
    $ = sel => fields[sel];
    $$ = sel => ({"[data-tool-action]":Object.values(buttons),"[data-wwu-list]":[platforms]})[sel] || [];
    apiCall = (name, args) => {
      assert.equal(name, "run_tool");
      requests.push(args[1]);
      return Promise.resolve({ok:true});
    };
    updateExecState = closeToolResultModal = () => {};
    state.toolId = id;
    state.connected = true;
    bindToolPanelActions(host, id);
    bindPlatformPanel(host);
    function begin(action="scan") {
      state.running = false;
      buttons[action].handlers.click();
      return requests.at(-1).platform_request_id;
    }
    function reply(request_id, data=preview) {
      handlePlatformEvent("platform_wwu_preview", {request_id, preview:data});
    }
    function values() { return [project.value, ids.value, platforms.value]; }
    const intended = [preview.tool_params.project_file, preview.target.ids.join("\n"), "Android\niOS High"];
    const empty = ["","",""];
    buttons.apply.handlers.click();
    assert.equal(requests.length,0);
    const first = begin();
    handlePlatformEvent("platform_project_file", intended[0]);
    assert.equal(online.value, intended[0]);
    reply(first);
    assert.equal(requests.length,1);
    assert.equal(requests[0].auto_fix,false);
    assert.deepEqual(values(),intended);
    assert.equal(details.open,true);
    // Closing Wwise must not discard the saved request. Only an explicit preview click runs it.
    state.connected = false;
    begin("preview-wwu");
    assert.equal(requests.length,2);
    const sent = requests.at(-1);
    for (const key of Object.keys(preview)) assert.deepEqual(sent[key],preview[key]);
    state.connected = true;
    const second = begin();
    assert.deepEqual(values(),empty);
    reply(first);
    assert.deepEqual(values(),empty);
    reply(second, {});
    assert.deepEqual(values(),empty);
    const refresh = begin("refresh");
    assert.equal(online.value,"");
    handlePlatformEvent("platform_project_file", "detected.wproj");
    reply(refresh, {});
    assert.equal(online.value,"detected.wproj");
    assert.deepEqual(values(),empty);
    online.edit("pinned.wproj");
    const pinned = begin("refresh");
    handlePlatformEvent("platform_project_file", "unexpected.wproj");
    reply(pinned, {});
    assert.equal(online.value,"pinned.wproj");
    const abandoned = begin();
    state.toolId = "add_note";
    reply(abandoned);
    assert.deepEqual(values(),empty);
    state.toolId = id;
    fields["#platform-project-file"] = input();
    bindPlatformPanel(host);
    reply(abandoned);
    assert.deepEqual(values(),empty);
    const edited = begin();
    ids.edit("{manual}");
    reply(edited);
    assert.deepEqual(values(),["","{manual}",""]);
    reply(begin());
    assert.deepEqual(values(),["","{manual}",""]);
    ids.edit("");
    reply(begin());
    assert.deepEqual(values(),intended);
    platforms.edit("Custom");
    reply(begin(),{});
    assert.deepEqual(values(),["","","Custom"]);
    platforms.edit("");
    reply(begin());
    project.edit("another.wproj");
    assert.deepEqual(values(),["another.wproj","",""]);
    project.edit("");
    const pending = begin();
    buttons.clear.handlers.click();
    reply(pending);
    assert.deepEqual(values(),empty);
    const stale = begin();
    fields["#platform-project-file"].edit("manual.wproj");
    handlePlatformEvent("platform_project_file", intended[0]);
    reply(stale);
    assert.deepEqual(values(),empty);
    assert.equal(fields["#platform-project-file"].value,"manual.wproj");
    })();
    """
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
