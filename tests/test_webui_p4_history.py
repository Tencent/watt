"""Use the real WebRuntime adapter and shell with a local fake Perforce client."""
import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from watt.core.bnk_unpack.engine import P4AssetDiffError
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from watt.webui.page_adapter import WebAssetDiffWidget, apply_params_to_tool
from .test_gui_run_pilot import _runtime_stub
from .test_webui_p4_revisions import CONNECTION, CURRENT, PAIR, ROOT


@pytest.mark.parametrize("connection", [CONNECTION, dict(p4_workspace=str(ROOT), p4_port="", p4_client="")])
@pytest.mark.parametrize("success", [True, False])
def test_filelog_preserves_comparison_and_emits_only_history_event(connection, success):
    runtime, tool = _runtime_stub(), P4AssetDiffTool()
    runtime.connect_wwise = Mock(side_effect=AssertionError("Unexpected Wwise connection"))
    tool._load_remembered_wwise_project = Mock(return_value="Remembered.wproj")
    tool._last_rows = [{"revision": "#3 → #5"}]
    tool._last_message = "Comparison remains available"
    tool._last_revision_request = ("original",)
    rows = [dict(depot_file=PAIR["depot_file"], rev=7, selectable=True)]
    client = Mock()
    client.filelog.return_value = rows
    if not success:
        client.filelog.side_effect = P4AssetDiffError("unavailable")

    def resolve(params, **kwargs):
        assert params == dict(**connection, mode="history", history_limit=15, compare_mode="revisions",
                              depot_file=PAIR["depot_file"], vcs="p4", technical=False)
        params["p4_port"] = "discovered:1666"
        return client

    tool._resolve_scan_client = resolve
    params = dict(**connection, **PAIR, **CURRENT, mode="history", history_limit="15", history_request_id=9)
    assert runtime._prepare_wwise_for_run(tool, tool.tool_id, params) is None
    apply_params_to_tool(tool, params, runtime)
    runtime._execute_worker(tool, None, tool.tool_id, params)
    assert [name for name, _ in runtime.events] == ["asset_diff_history", "tool_done"], runtime.events
    response = runtime.events[0][1]
    client.filelog.assert_called_once_with(PAIR["depot_file"], 15)
    assert runtime.events[-1][1]["ok"] is success and response["success"] is success
    assert response["rows"] == (rows if success else [])
    assert response["request_id"] == 9 and response["history_limit"] == 15
    assert all(response[key] == value for key, value in connection.items())
    assert tool._last_rows == [{"revision": "#3 → #5"}] and tool._last_revision_request == ("original",)
    assert tool._last_message == "Comparison remains available"
    runtime.connect_wwise.assert_not_called()


def test_history_and_revision_inputs_are_mutually_exclusive():
    panel = WebAssetDiffWidget(dict(**PAIR, mode="history"))
    assert panel.params()["history_limit"] == 50
    assert not {"base_rev", "target_rev"} & panel.params().keys()
    panel.apply_params({"mode": "scan"})
    assert panel.params()["base_rev"] == 12 and "history_limit" not in panel.params()
    panel.apply_params({"mode": "history", "history_limit": "200"})
    assert panel.params()["history_limit"] == 200
    panel.apply_params({"compare_mode": "workspace"})
    assert "history_limit" not in panel.params() and panel.params()["mode"] == "scan"
    for lang in ("zh", "en"):
        texts = json.loads((ROOT / f"tools/p4_asset_diff/i18n/{lang}.json").read_text(encoding="utf-8"))
        assert all(token in texts["p4_asset_diff_history_loaded"] for token in ("{0}", "{1}"))


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_history_handles_selection_stale_replies_deleted_rows_and_untrusted_descriptions():
    source = (ROOT / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += r"""
    const assert = require("node:assert/strict");
    function control(value, key) {
      return {value, getAttribute: () => key, addEventListener(name, fn) { this[name] = fn; },
        setAttribute() {}, tagName: key === "compare_mode" ? "SELECT" : "INPUT"};
    }
    const fields = {compare_mode:"revisions", depot_file:"//depot/Audio/A.bnk", p4_workspace:"folder",
      p4_port:"test:1666", p4_client:"client", base_rev:"", target_rev:"", history_limit:"50"};
    const panel = {}, rows = control(), list = control(), filter = control(""), button = {}, message = {};
    const targets = {"#tool-ui-host": panel, "#asset-diff-table": control(), "table.preview-table": {},
      "#asset-diff-history": list, "#asset-diff-history-rows": rows, "#asset-diff-history-message": message,
      "#asset-diff-history-filter": filter, "#asset-diff-history-content": {},
      '[data-tool-action="export"]': button, "#asset-diff-workspace": {classList:{toggle() {}}}};
    for (let key of Object.keys(fields)) {
      fields[key] = targets['[data-param="' + key + '"]'] = control(fields[key], key);
    }
    targets["#asset-diff-history-limit"] = fields.history_limit;
    $ = sel => targets[sel];
    $$ = sel => ({"[data-param]": Object.values(fields),
      ".asset-diff-fields [data-param]": Object.values(fields).slice(0,-1)})[sel] || [];
    let requests = [], errors = [];
    state.toolId = "p4_asset_diff";
    ensureConnected = () => assert.fail("Unexpected connection");
    updateExecState = closeToolResultModal = () => {};
    apiCall = (name, args) => { requests.push(args[1]); return Promise.resolve({ok:true}); };
    toast = msg => errors.push(msg.content);
    bindAssetDiffPanel(panel);
    state.assetDiffRows = [{revision:"original"}];
    for (let value of ["0", "", "201", "1e2", "1.5"]) {
      fields.history_limit.value = value;
      startToolRun({mode:"history"});
    }
    assert.equal(errors.length, 5);
    assert.equal(requests.length, 0);
    fields.history_limit.value = "25";
    function history() {
      startToolRun({mode:"history"});
      state.running = false;
      return requests.at(-1);
    }
    const a = history(), b = history();
    assert.equal(b.history_limit, 25);
    assert(!("base_rev" in b) && !("target_rev" in b));
    function record(rev, selectable) {
      return {rev, selectable, depot_file:b.depot_file, change:486, tapd:"bug=123", date:"2026-09-08",
        user:"<u>", action:selectable ? "edit" : "delete", description:"<script>unsafe</script>"};
    }
    const result = {...b, success:true, rows:[record(4,true),record(6,true),record(7,false)],
      request_id:b.history_request_id, message:"loaded"};
    applyAssetHistory(panel, {...result, request_id:a.history_request_id});
    applyAssetHistory(panel, {...result, depot_file:"//depot/Audio/B.bnk"});
    assert(list.hidden);
    applyAssetHistory(panel, result);
    assert(!list.hidden && list.open && message.textContent === "loaded");
    assert.equal(state.assetDiffRows[0].revision, "original");
    assert.equal((rows.innerHTML.match(/ disabled/g) || []).length, 2);
    assert(rows.innerHTML.includes("&lt;script&gt;") && !rows.innerHTML.includes("<script>"));
    filter.value = "absent"; filter.input();
    assert(!rows.innerHTML.includes("bug=123"));
    filter.value = "2026-09"; filter.input();
    assert(rows.innerHTML.includes("bug=123"));
    function pick(key, value) {
      rows.change({target:{getAttribute:()=>key, value, checked:true}});
    }
    pick("base_rev", "7");
    assert.equal(fields.base_rev.value, "");
    pick("base_rev", "4");
    pick("target_rev", "6");
    assert(!state.assetDiffRows.length && button.disabled);
    assert.equal(fields.base_rev.value, "4");
    assert.equal(fields.target_rev.value, "6");
    assert.equal(assetDiffRevisionError({...collectParams(panel), base_rev:7}), "p4_asset_diff_history_unavailable");
    startToolRun({mode:"scan"});
    const pair = requests.at(-1);
    assert.equal(pair.base_rev, 4);
    assert.equal(pair.target_rev, 6);
    assert(!("history_limit" in pair) && !("history_request_id" in pair));
    assert(!list.open && !list.hidden);
    state.running = false;
    const next = history();
    fields.p4_client.value = "other";
    fields.p4_client.input();
    applyAssetHistory(panel, {...result, request_id:next.history_request_id});
    assert(list.hidden && !fields.base_rev.value && !fields.target_rev.value);
    fields.compare_mode.value = "workspace";
    fields.compare_mode.change();
    assert(!("history_limit" in collectParams(panel)));
    assert(!state.assetHistory);
    })();
    """
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
