"""Exercise shell dispatch with the shipped handlers and a fake DOM."""
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_notification_form_recovers_and_only_tests_confirmed_settings():
    shell = (Path(__file__).parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    handlers = shell[shell.index("function applyNotificationForm("):shell.index("let dialogLocalResolver")]
    script = """
const assert = require("node:assert/strict");
const master = {checked:true}, body = {value:"draft"}, calls = [], messages = [];
const $ = key => ({"#notif-master":master, "#webhook-body":body})[key] || null;
const t = key => key, setReveal = () => {}, toast = (msg, kind) => messages.push([msg, kind]);
let answer;
function apiCall(name, args) {
  calls.push(name);
  if (name === "save_notifications") return answer(args[0]);
  if (name === "get_notifications") return {enabled:false,providers:{"Custom Webhook":{body_template:""}}};
  return {ok:true};
}
""" + handlers + """
(async () => {
  for (const response of [null, {ok:false, saved:false}]) {
    master.checked = true;
    answer = () => response;
    await testNotification("Webhook");
    assert.deepEqual(calls.splice(0), ["save_notifications", "get_notifications"]);
    assert.equal(master.checked, false);
    assert.equal(body.value, "");
    assert.deepEqual(messages.pop(), ["notification_save_failed", "error"]);
  }
  body.defaultValue = "initial template";
  applyNotificationForm({providers:{"Custom Webhook":{body_template:""}}});
  assert.equal(body.value, body.defaultValue);
  master.checked = true;
  answer = () => ({ok:false, saved:true});
  await testNotification("Webhook");
  assert.deepEqual(calls.splice(0), ["save_notifications"]);
  assert.deepEqual(messages.pop(), ["notification_apply_failed", "error"]);
  let resolveFirst;
  const payloads = [];
  answer = payload => {
    payloads.push(payload.enabled);
    if (payloads.length === 1) return new Promise(resolve => { resolveFirst = resolve; });
    return {ok:true};
  };
  const first = testNotification("Webhook");
  master.checked = false;
  const second = persistNotifications();
  await Promise.resolve();
  assert.deepEqual(payloads, [true]);
  resolveFirst({ok:true});
  await Promise.all([first, second]);
  assert.deepEqual(payloads, [true, false]);
  assert.deepEqual(calls.splice(0), ["save_notifications", "save_notifications"]);
  await testNotification("Webhook");
  assert.deepEqual(calls, ["save_notifications", "test_notification"]);
  assert.deepEqual(messages.pop(), ["test_sent", "success"]);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shell_dispatch_preserves_ownership_and_event_order():
    path = Path(__file__).parents[1] / "webui/static/shell.js"
    shell = path.read_text(encoding="utf-8")
    handlers = shell[shell.index("function onToolResult("):shell.index("function boot()")]
    script = """
const assert = require("node:assert/strict");
const state = {toolId:"p4_asset_diff", page:"tool", assetDiffRequestEpoch:2};
const calls = [], status = {}, link = {};
const dom = {"#asset-diff-status":status, "#tool-ui-host [data-audio-nav]":link};
const $ = key => dom[key] || null;
const t = key => key;
const remember = name => (...args) => calls.push(name);
const finishToolRun = remember("finish"), maybeShowPendingToolResult = remember("pending");
const updateViewResultBtn = remember("button"), showToolResultModal = remember("modal");
const normalizeToolResult = x => x, handlePlatformEvent = remember("platform");
const assetDiffIsCurrent = epoch => epoch === 2;
const renderAssetDiffTable = remember("table"), applyAssetDiffFields = remember("fields");
const applyAssetHistory = remember("history"), syncAssetDiffEmptyState = remember("empty");
const applyConnection = remember("disconnected"), toast = remember("toast");
const renderPropertyTree = remember("tree"), renderBankInspect = remember("bank");
const renderReferenceCopyTables = remember("scan"), fillParentPathFromSelection = remember("path");
const addAudioFiles = remember("audio"), addWizardFiles = remember("wizard"), coerceList = a => a || [];
""" + handlers + """
const dispatch = createShellEventHandler();
for (const name of [null, {}, "__proto__", "constructor", "unknown"]) dispatch(name, {});
dispatch("tool_result", {tool_id:"other"});
dispatch("tool_result", {tool_id:state.toolId,can_fix:true});
dispatch("tool_result", {tool_id:state.toolId,can_fix:false});
dispatch("tool_done", {ok:true});
assert.deepEqual(calls.splice(0), ["button","button","button","modal","finish","pending"]);
dispatch("asset_diff_results", {rows:[1,2],message:"current"});
dispatch("asset_diff_status", {message:"ok"});
dispatch("asset_diff_fields", {});
state.assetDiffRequestEpoch = 1;
dispatch("asset_diff_status", "late");
dispatch("asset_diff_fields", {});
dispatch("asset_diff_results", ["late"]);
dispatch("asset_diff_history", {});
assert.equal(status.textContent,"ok");
assert.deepEqual(state.assetDiffRows,[1,2]);
assert.deepEqual(calls.splice(0), ["table","empty","fields","history"]);
dispatch("property_snapshot", {name:"S",source_id:"A",properties:{Volume:2}});
dispatch("property_compare", {old:1});
assert.equal(state.snapshot.properties.Volume, 2);
dispatch("property_snapshot", {saved_snapshots:["library"]});
assert.equal(state.snapshot, null);
assert.equal(state.propertyCompare, null);
assert.deepEqual(state.savedSnapshots, ["library"]);
assert.deepEqual(calls.splice(0), ["tree","tree","tree"]);
state.toolId = "file_drop_detect";
const seed = {inputs:["one"],project_file:"P",bank_file:"A"};
dispatch("audio_query_inputs", seed);
assert.equal(link.audioSeed, undefined);
dom["#drop-file-path"] = {value:"A"};
dom["#tool-ui-host [data-param='project_file']"] = {value:"P "};
dispatch("audio_query_inputs", {...seed, bank_file:"old"});
assert.equal(link.audioSeed, undefined);
dispatch("audio_query_inputs", seed);
assert.deepEqual(link.audioSeed, seed);
state.toolId = "smart_reference_copy";
dispatch("files_dropped", []);
dispatch("reference_scan", {});
dispatch("reference_path", {});
state.toolId = "event_audio_query";
dispatch("files_dropped", []);
dispatch("platform_scan", {});
dispatch("bank_inspect", {});
state.posPosHandler = remember("pos");
dispatch("pos-preview-pos", {});
dispatch("connection_lost", {});
assert.deepEqual(calls, ["wizard","scan","path","audio","platform","bank","pos","disconnected","toast"]);
assert.equal(state.referenceScanned,false);
"""
    result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
