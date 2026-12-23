"""Exercise optional historical manifest binding without a live P4 or Wwise session."""
import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from watt.tools.media_manifest import KNOWN_PLATFORMS
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from watt.tools.utils import ToolResult
from watt.webui.catalog import load_tool_html, load_tool_i18n
from watt.webui.page_adapter import WebAssetDiffWidget, apply_params_to_tool
from .test_gui_run_pilot import _runtime_stub
from .test_webui_p4_revisions import CONNECTION, CURRENT, PAIR, ROOT


MANIFEST = "//depot/Audio/Android_High/SoundbanksInfo.xml"
BANK = "//depot/Mod/Android_High/French/Test.bnk"
REVISIONS = dict(PAIR, depot_file=BANK, manifest_depot_file=MANIFEST)


@pytest.mark.parametrize("mode", ["scan", "export"])
def test_only_revision_comparisons_and_exports_can_submit_the_manifest(mode):
    widget = WebAssetDiffWidget(dict(**CONNECTION, **CURRENT, **REVISIONS, mode=mode))
    assert widget.params() == dict(**CONNECTION, **REVISIONS, technical=False, vcs="p4", mode=mode)
    widget.apply_params({"mode": "history", "manifest_depot_file": MANIFEST})
    assert "manifest_depot_file" not in widget.params()
    widget.apply_params({"mode": mode})
    assert "manifest_depot_file" not in widget.params()
    widget.apply_params({"manifest_depot_file": "  " + MANIFEST + "  "})
    assert widget.params()["manifest_depot_file"] == MANIFEST
    widget.apply_params({"manifest_depot_file": " "})
    assert "manifest_depot_file" not in widget.params()
    widget.apply_params(REVISIONS)
    widget.apply_params(PAIR)
    assert "manifest_depot_file" not in widget.params()
    widget.apply_params(REVISIONS)
    widget.apply_params(dict(compare_mode="workspace", manifest_depot_file=MANIFEST))
    assert "manifest_depot_file" not in widget.params()
    widget.apply_params({"compare_mode": "revisions"})
    assert "manifest_depot_file" not in widget.params()


def test_historical_manifest_reaches_worker_without_current_project_or_local_root():
    runtime, tool = _runtime_stub(), P4AssetDiffTool()
    runtime.connect_wwise = Mock(side_effect=AssertionError("Unexpected Wwise connection"))
    tool._load_remembered_wwise_project = Mock(return_value="Remembered.wproj")
    tool._scan = Mock(return_value=ToolResult(success=True, message="ok"))
    request = dict(**REVISIONS, **CONNECTION, **CURRENT, mode="scan")
    assert runtime._prepare_wwise_for_run(tool, tool.tool_id, request) is None
    apply_params_to_tool(tool, request, runtime)
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert runtime.events[-1][1]["ok"], runtime.events
    assert tool._scan.call_args.args[0] == dict(**REVISIONS, **CONNECTION, mode="scan", technical=False, vcs="p4")
    runtime.connect_wwise.assert_not_called()


def test_optional_field_is_labeled_in_both_locales():
    html = load_tool_html("p4_asset_diff")
    assert html.count('data-param="manifest_depot_file"') == 1
    assert 'for="asset-diff-manifest-depot"' in html and 'id="asset-diff-manifest-depot"' in html
    for lang in ("en", "zh"):
        data = load_tool_i18n("p4_asset_diff", lang)
        assert data["p4_asset_diff_manifest_depot"]
        assert "SoundbanksInfo.xml" in data["p4_asset_diff_invalid_manifest_depot"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_rejects_mixed_platforms_and_invalidates_exports_without_discarding_history():
    source = (ROOT / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += "const knownPlatforms = " + json.dumps(list(KNOWN_PLATFORMS.values())) + ";\n"
    script += r"""
    const assert = require("node:assert/strict");
    function control(value, key) {
      return {value, getAttribute: () => key, addEventListener(name, fn) { this[name] = fn; },
        setAttribute() {}, tagName: key === "compare_mode" ? "SELECT" : "INPUT"};
    }
    const manifest = "//depot/Audio/Android_High/SoundbanksInfo.xml";
    const fields = {compare_mode:"revisions", depot_file:"//depot/Mod/Android_High/French/Scene.bnk",
      manifest_depot_file:manifest, base_rev:"1", target_rev:"3", p4_workspace:"folder"};
    const panel = {}, button = {};
    const targets = {"#tool-ui-host":panel, "#asset-diff-table":control(), "table.preview-table": {},
      '[data-tool-action="export"]':button, "#asset-diff-workspace":{classList:{toggle() {}}}};
    for (let key of Object.keys(fields)) {
      fields[key] = targets['[data-param="' + key + '"]'] = control(fields[key], key);
    }
    $ = sel => targets[sel];
    $$ = sel => ({"[data-param]": Object.values(fields),
      ".asset-diff-fields [data-param]": Object.values(fields)})[sel] || [];
    state.toolId = "p4_asset_diff";
    const requests = [], errors = [];
    ensureConnected = () => assert.fail("Unexpected connection");
    updateExecState = closeToolResultModal = () => {};
    apiCall = (name, args) => { requests.push(args[1]); return Promise.resolve({ok:true}); };
    toast = msg => errors.push(msg.content);
    bindAssetDiffPanel(panel);
    const valid = collectParams(panel, "scan");
    assert.equal(valid.manifest_depot_file, manifest);
    assert.equal(collectParams(panel, "export").manifest_depot_file, manifest);
    assert(!("manifest_depot_file" in collectParams(panel, "history")));
    for (const platform of knownPlatforms) {
      const args = {...valid, depot_file:"//depot/" + platform + "/A.bnk",
        manifest_depot_file:"//depot/Audio/" + platform.toUpperCase() + "/SOUNDBANKSINFO.XML"};
      assert.equal(assetDiffRevisionError(args), "");
    }
    for (const path of [manifest + "#3", manifest + "@5", manifest.replace("depot","other"),
        manifest.replace("Android_High","Android"), manifest.replace("Android_High","Android_Low"),
        manifest.replace("Android_High","Android_High/fr"), manifest.replace("Audio",".."),
        manifest.replace("Audio","..."), manifest.replace("Audio","*"), manifest.replace("Audio",""),
        manifest.replace("Audio","%2e"), manifest.replace("Audio","F:\\Audio"),
        manifest.replace("SoundbanksInfo.xml","other.xml"), "C:/SoundbanksInfo.xml"]) {
      assert.equal(assetDiffRevisionError({...valid, manifest_depot_file:path}),
                   "p4_asset_diff_invalid_manifest_depot");
    }
    assert.equal(assetDiffRevisionError({...valid, depot_file:"//depot/Unknown/A.bnk",
      manifest_depot_file:"//depot/Unknown/SoundbanksInfo.xml"}), "p4_asset_diff_invalid_manifest_depot");

    startToolRun({mode:"scan"});
    assert.equal(requests[0].manifest_depot_file, manifest);
    state.running = false;
    const epoch = state.assetDiffRequestEpoch;
    state.assetHistory = {rows:[{rev:1,selectable:true}]};
    state.assetDiffRows = [{asset:"scene", base_rev:1, target_rev:3, status_code:"changed"}];
    renderAssetDiffTable(panel, state.assetDiffRows);
    assert(!button.disabled);
    const field = fields.manifest_depot_file;
    field.value = "//depot/Android/Invalid.xml";
    field.input();
    assert(!assetDiffIsCurrent(epoch) && !state.assetDiffRows.length && button.disabled);
    assert.equal(state.assetHistory.rows.length, 1);
    assert.equal(fields.base_rev.value, "1");
    startToolRun({mode:"export"});
    startToolRun({mode:"scan"});
    assert.equal(requests.length, 1);
    assert.equal(errors.length, 1);
    field.value = "";
    assert(!("manifest_depot_file" in collectParams(panel, "scan")));
    field.value = manifest;
    fields.compare_mode.value = "workspace";
    fields.compare_mode.change();
    assert(!field.value && !("manifest_depot_file" in collectParams(panel)));
    fields.compare_mode.value = "revisions";
    fields.compare_mode.change();
    assert(!("manifest_depot_file" in collectParams(panel)));
    })();
    """
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
