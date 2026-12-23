"""WebUI coverage for P4 file revision pairs. No P4 or WAAPI connection."""
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from watt.tools.utils import ToolResult
from watt.webui.catalog import load_tool_html
from watt.webui.page_adapter import WebAssetDiffWidget, apply_params_to_tool
from .test_bnk_native_semantic import _build_sound_body, _chunk
from .test_gui_run_pilot import _runtime_stub
from .test_p4_asset_diff_revisions import PARAMS, Revisions


ROOT = Path(__file__).resolve().parents[1]
PAIR = dict(compare_mode="revisions", depot_file="//depot/Audio/Test.bnk", base_rev=12, target_rev=7)
CONNECTION = dict(p4_port="test:1666", p4_client="test-client", p4_workspace="")
CURRENT = dict(vcs="svn", baseline="have", wwise_project="Current.wproj", soundbanks_root="Banks")


@pytest.mark.parametrize("bits, label", [(0x03, "bUseGameAuxSends"), (0x81, "unknown=0x80")])
def test_normal_diff_shows_decoded_aux_switches_and_unknown_bits(monkeypatch, bits, label):
    def bank(flags):
        body = _build_sound_body(150, aux_bits=flags)
        hirc = struct.pack("<IBI", 1, 2, len(body)) + body
        return _chunk(b"BKHD", struct.pack("<III", 150, 7, 0)) + _chunk(b"HIRC", hirc)

    client = Revisions()
    client.data = {7: bank(0x01), 8: bank(bits)}
    tool = P4AssetDiffTool()
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *args, **kwargs: client)
    context = SimpleNamespace(interactive=False, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    result = tool.run({"tool_params": dict(PARAMS, technical=False)}, context)
    assert result.success, result.message
    row, = result.items
    assert row["property_path"].endswith("AuxParams.byBitVector")
    assert label in row["normal_local_display"] and label not in row["normal_base_display"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_panel_distinguishes_failed_unchanged_and_degraded_banks_in_both_views():
    source = (ROOT / "webui/static/shell.js").read_text(encoding="utf-8")
    translations = [json.loads((ROOT / "tools/p4_asset_diff/i18n" / f"{lang}.json").read_text(encoding="utf-8"))
                    for lang in ("zh", "en")]
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += "const translations = " + json.dumps(translations) + ";\n"
    script += r"""
    const assert = require("node:assert/strict");
    const table = {}, toggle = {};
    $ = sel => ({"#asset-diff-table": {}, "table.preview-table": table, '[data-param="technical"]': toggle})[sel];
    const rows = [
      {asset:"Broken.bnk", status_code:"error", detail:"Invalid HIRC <node> & size"},
      {asset:"Same.bnk", status_code:"unchanged"},
      {asset:"Fallback.bnk", status_code:"changed", technical:true, detail:"Fallback <sound>"},
      {asset:"Fallback.bnk", status_code:"changed", technical:true, detail:"Fallback <sound>"}
    ];
    for (const language of translations) {
      state.toolI18n = language;
      for (const checked of [false, true]) {
        toggle.checked = checked;
        renderAssetDiffTable({}, rows);
        const [bad, same, fallback] = table.innerHTML.split('class="asset-diff-group').slice(1);
        assert(bad.includes("Broken.bnk") && bad.includes(language.p4_asset_diff_status_error));
        assert(bad.includes("Invalid HIRC &lt;node&gt; &amp; size") && !bad.includes("<node>"));
        assert(same.includes("Same.bnk") && same.includes(language.p4_asset_diff_status_unchanged));
        assert.equal(fallback.split("Fallback &lt;sound&gt;").length, 2);
        assert(!fallback.includes("<sound>"));
      }
    }
    })();
    """
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("connection", [
    CONNECTION, dict(p4_port="", p4_client="", p4_workspace=str(ROOT)),
])
def test_history_panel_runs_only_with_p4_and_explicit_file_pair(connection):
    runtime, tool = _runtime_stub(), P4AssetDiffTool()
    runtime.connect_wwise = Mock(side_effect=AssertionError("Unexpected Wwise connection"))
    policy = runtime.context.permission_policy
    tool._load_remembered_wwise_project = Mock(return_value="Remembered.wproj")
    tool._merge_connection_fields = Mock(side_effect=AssertionError("Unexpected refresh"))
    tool._scan = Mock(return_value=ToolResult(success=True, message="ok"))
    request = dict(**PAIR, **connection, **CURRENT, technical=True, mode="scan", bnk_path="local.bnk")
    assert runtime._prepare_wwise_for_run(tool, tool.tool_id, request) is None
    apply_params_to_tool(tool, request, runtime)
    assert "wwise_project" not in tool._restored_params
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert runtime.events[-1][1]["ok"], runtime.events
    assert tool._scan.call_args.args[0] == dict(**PAIR, **connection, technical=True, mode="scan", vcs="p4")
    runtime.connect_wwise.assert_not_called()
    assert runtime.context.permission_policy is policy


def test_switch_comparison_does_not_resurrect_previous_snapshot_fields():
    widget = WebAssetDiffWidget(dict(**CURRENT, **CONNECTION, mode="refresh",
                                     depot_file=PAIR["depot_file"], base_rev=1, target_rev=2))
    original = widget.params()
    assert original["compare_mode"] == "workspace"
    assert original["vcs"] == "svn" and original["baseline"] == "have"
    assert not {"depot_file", "base_rev", "target_rev"} & original.keys()
    widget.apply_params({key: str(value) for key, value in PAIR.items()})
    widget.refresh_auto_wwise_project("Auto.wproj")
    assert widget.params() == dict(**PAIR, **CONNECTION, technical=False, mode="scan", vcs="p4")
    assert widget.wwise_project_edit.text() == ""
    widget.apply_params({"compare_mode": "workspace", "mode": "refresh"})
    assert not {"depot_file", "base_rev", "target_rev"} & widget.params().keys()
    widget.apply_params({"compare_mode": "revisions"})
    assert not widget.params()["depot_file"] and not widget.params()["base_rev"]
    assert widget.params()["mode"] == "scan"


@pytest.mark.parametrize("mode", ["refresh", "unpack", "locate"])
def test_history_mode_blocks_actions_using_local_files_or_wwise(mode):
    runtime, tool = _runtime_stub(), P4AssetDiffTool()
    runtime.connect_wwise = Mock(side_effect=AssertionError("Unexpected Wwise connection"))
    result = runtime._prepare_wwise_for_run(tool, tool.tool_id, dict(PAIR, mode=mode))
    assert not result["ok"] and result["error"]
    assert runtime._prepare_wwise_for_run(tool, tool.tool_id, dict(PAIR, mode="export")) is None


def test_panel_defaults_to_workspace_and_has_bilingual_revision_inputs():
    html = load_tool_html("p4_asset_diff")
    assert '<option value="workspace" data-i18n="p4_asset_diff_compare_workspace" selected>' in html
    assert html.count('asset-diff-revisions-only" hidden>') == 4
    for field in (*PAIR, *CONNECTION, *CURRENT):
        assert html.count(f'data-param="{field}"') == 1
    keys = set(re.findall(r'data-i18n(?:-placeholder)?="(p4_asset_diff_\w+)"', html))
    for language in ("en", "zh"):
        data = json.loads((ROOT / "tools/p4_asset_diff/i18n" / f"{language}.json").read_text(encoding="utf-8"))
        assert not keys - data.keys()
        assert data["p4_asset_diff_invalid_pair"] and data["p4_asset_diff_history_hint"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_submits_only_active_fields_and_discards_late_workspace_refresh():
    # Run the real shell in Node, replacing pywebview boot with a tiny in-memory panel.
    source = (ROOT / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += r"""
    const assert = require("node:assert/strict");
    const input = {compare_mode: "workspace", vcs: "git", baseline: "head",
      wwise_project: "old.wproj", soundbanks_root: "Banks", p4_workspace: "folder",
      p4_port: "test:1666", p4_client: "client", depot_file: "//depot/Audio/A.bnk",
      base_rev: "12", target_rev: "7"};
    const elements = Object.keys(input).map(key => ({
      getAttribute: () => key, value: input[key], addEventListener(name, fn) { this[name] = fn; },
      tagName: ["compare_mode","vcs","baseline"].includes(key) ? "SELECT" : "INPUT"
    }));
    const table = {}, button = {}, panel = {}, locate = {}, hidden = {}, shown = {};
    const targets = {"#tool-ui-host": panel, "#asset-diff-table": {}, "table.preview-table": table,
      '[data-param="compare_mode"]': elements[0], '[data-tool-action="export"]': button,
      "#asset-diff-workspace": {classList:{toggle() {}}}, "#asset-diff-locate": locate};
    targets["#asset-diff-table"].addEventListener = () => {};
    $ = sel => targets[sel];
    $$ = sel => ({"[data-param]": elements, ".asset-diff-fields [data-param]": elements,
      ".asset-diff-workspace-only": [hidden], ".asset-diff-revisions-only": [shown]})[sel] || [];
    let delayed, requests = [], errors = [];
    state.toolId = "p4_asset_diff";
    ensureConnected = () => ({then(fn) { assert(!delayed); delayed = fn; }});
    updateExecState = closeToolResultModal = () => {};
    apiCall = (name, args) => { requests.push(args[1]); return Promise.resolve({ok:true}); };
    toast = msg => errors.push(msg.content);
    bindAssetDiffPanel(panel);
    assert(!("depot_file" in collectParams(panel)));
    startToolRun({mode:"refresh"}, true);
    elements[0].value = "revisions";
    elements[0].change();
    assert(hidden.hidden && !shown.hidden);
    delayed(true);
    assert.equal(requests.length, 0);
    startToolRun({mode:"scan"}, true);
    assert.deepEqual(requests[0], {mode:"scan", compare_mode:"revisions", vcs:"p4",
      depot_file:input.depot_file, base_rev:12, target_rev:7, technical:undefined,
      auto_clear:false, p4_workspace:"folder", p4_port:"test:1666", p4_client:"client"});
    state.running = false;
    state.assetDiffRows = [{asset:"a", base_rev:12, target_rev:7, status_code:"changed",
      base_display:"before", local_display:"after", wwise_guid:"stale", wwise_resolution_source:"waapi"}];
    renderAssetDiffTable(panel, state.assetDiffRows);
    assert(table.innerHTML.includes("<th>#12</th><th>#7</th>"));
    assert(table.innerHTML.includes("after") && !table.innerHTML.includes("data-wwise-guid"));
    assert(locate.hidden && !button.disabled);
    const target = elements.at(-1);
    for (const value of ["", "#2", "0", "12", "-1", "1e2", "1.5", "2147483648"]) {
      target.value = value;
      target.input();
      startToolRun({mode:"scan"}, true);
    }
    assert.equal(errors.length, 8);
    assert(!state.assetDiffRows.length && button.disabled);
    assert(!assetDiffIsCurrent(state.assetDiffRequestEpoch));
    startToolRun({mode:"export"});
    assert.equal(requests.length, 1);
    for (const path of ["//depot/.../A.bnk", "//depot/*/A.bnk", "//depot/A.bnk#1", "a.bnk", "//depot/a.uasset"]) {
      assert.equal(assetDiffRevisionError(assetDiffParams({...input, compare_mode:"revisions",
        depot_file:path})), "p4_asset_diff_invalid_depot");
    }
    elements[0].value = "workspace";
    elements[0].change();
    const workspace = collectParams(panel);
    assert(!hidden.hidden && shown.hidden && workspace.vcs === "git");
    assert(!("target_rev" in workspace) && !("base_rev" in workspace));
    })();
    """
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
