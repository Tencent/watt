"""Browser approval across ShellApi, the real worker, and SSE subscriptions."""
import csv
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from watt.tools.check_volume.tool import CheckVolumeTool
from watt.webui.api import ShellApi
from watt.webui.runtime import WebRuntime
from watt.webui.server import WebEventBus
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid
from .test_webui_loudness import _render

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project


@pytest.fixture
def browser(monkeypatch, tmp_path):
    from watt.tools import display_state

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(display_state, "_display_state", display_state.DisplayState(tmp_path / "ui.json"))
    runtime, bus = WebRuntime(), WebEventBus()
    runtime.attach_event_bus(bus)
    runtime._notify_finished = Mock()
    runtime._begin_tool_history = Mock()
    api = ShellApi(runtime)
    api.set_web_mode(runtime.shutdown)
    try:
        yield runtime, api, bus
    finally:
        runtime.shutdown()


def _next(sub, name):
    while True:
        event = sub.get(timeout=3)
        assert event is not None
        if event.get("name", event["kind"]) == name:
            return event["payload"]
        assert event.get("name") != "tool_done", event


def _volume_session(runtime, tmp_path):
    runtime.is_connected = lambda: True
    tool = runtime._tools["check_volume"] = CheckVolumeTool()
    selected = {"id": "A", "name": "Sound", "type": "Sound", "path": r"\Sound"}
    values, writes = {"A": -3, "B": -1}, []

    def read(uri, args, **kwargs):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [selected.copy()]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "P", "filePath": str(tmp_path / "Game.wproj")}]}
        if args.get("transform"):
            return {"return": []}
        return {"return": [dict(selected, **{"@Volume": values[selected["id"]]})]}

    def write(uri, args, **kwargs):
        writes.append(args["object"])
        values[args["object"]] = 0
        return {}

    tool.safe_call_waapi, tool.call_waapi = read, write
    tool.begin_undo_group = Mock(return_value=None)
    runtime.selected_objects = lambda: [selected.copy()]
    return tool, selected, writes


@pytest.mark.parametrize("action", ["confirm", "changed", "reconnect", "timeout", "stop", "auto"])
def test_browser_live_write_requires_the_same_selection_and_active_dialog(browser, tmp_path, action):
    runtime, api, bus = browser
    sub = bus.subscribe()
    tool, selected, writes = _volume_session(runtime, tmp_path)
    if action == "timeout":
        runtime.dialog_manager.BROWSER_TIMEOUT = 0
    assert api.run_tool(tool.tool_id, {"auto_fix": action == "auto", "check_children": False})["ok"]
    if action != "auto":
        # Lose tool_result. The stored report and the live prompt are independent.
        dialog = _next(sub, "dialog")
        assert not writes and dialog["items"][0]["id"] == "A"
        report = json.loads(api.last_tool_result_json()["payload_json"])
        assert not report["can_fix"] and report["items"][0]["Name"] == "Sound"
        answer = {"choice": "fix", "selected_ids": ["A"]}
        if action == "reconnect":
            old, sub = sub, bus.subscribe()
            bus.unsubscribe(old)
            api.dialog_respond(dialog["id"], answer)
        elif action == "stop":
            api.stop_tool()
        elif action != "timeout":
            if action == "changed":
                selected["id"] = "B"
            assert api.dialog_respond(dialog["id"], answer)
    done = _next(sub, "tool_done")
    if action != "auto":
        assert not api.dialog_respond(dialog["id"], answer)
    assert done["ok"] == (action not in {"changed", "stop"}), done
    assert writes == (["A"] if action in {"confirm", "auto"} else [])
    assert tool.begin_undo_group.call_count == len(writes)


def test_volume_export_preserves_every_row_beyond_preview_and_cli_limits(browser, tmp_path):
    runtime, api, bus = browser
    sub = bus.subscribe()
    tool, _, writes = _volume_session(runtime, tmp_path)
    objects = [dict(id=str(i), name=f"Sound {i}", type="Sound") for i in range(1, 5002)]
    original = tool.safe_call_waapi

    def read(uri, args):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": objects}
        if "id" in args["from"]:
            return {"return": [{"id": uid, "@Volume": -3} for uid in args["from"]["id"]]}
        return original(uri, args)

    tool.safe_call_waapi = read
    assert api.run_tool(tool.tool_id, {"check_children": False, "output_all": True})["ok"]
    event = _next(sub, "tool_result")
    dialog = _next(sub, "dialog")
    assert len(dialog["items"]) == len(objects)
    assert api.dialog_respond(dialog["id"], {"choice": "export", "selected_ids": ["5001"]})
    save = _next(sub, "dialog")
    selected = tmp_path / "selected.csv"
    assert api.dialog_respond(save["id"], str(selected))
    assert _next(sub, "tool_done")["ok"] and not writes
    with selected.open(encoding="utf-8-sig", newline="") as handle:
        assert [row["Name"] for row in csv.DictReader(handle)] == ["Sound 5001"]

    full = tmp_path / "full.csv"
    api.pick_save_path = lambda *args: str(full)
    assert api.export_tool_result(event["run_id"])["ok"]
    with full.open(encoding="utf-8-sig", newline="") as handle:
        assert [row["Name"] for row in csv.DictReader(handle)] == [obj["name"] for obj in objects]
    restored = json.loads(api.last_tool_result_json(event["run_id"])["payload_json"])
    for preview in (event, restored):
        assert preview["item_count"] == len(objects)
        assert len(preview["items"]) == 300


def test_browser_does_not_offer_blank_rows_when_a_report_formatter_fails(browser, tmp_path):
    runtime, api, bus = browser
    sub = bus.subscribe()
    tool, _, writes = _volume_session(runtime, tmp_path)
    tool._volume_issue_row = Mock(side_effect=ValueError("invalid report row"))
    runtime.dialog_manager.show_fix_or_export_dialog = Mock(return_value="cancel")
    assert api.run_tool(tool.tool_id, {"check_children": False})["ok"]
    done = _next(sub, "tool_done")
    assert not done["ok"] and "invalid report row" in done["error"]
    runtime.dialog_manager.show_fix_or_export_dialog.assert_not_called()
    assert not api.last_tool_result_json()["ok"] and not writes


def test_failed_dialog_export_fails_the_worker_and_preserves_the_report(browser, tmp_path, monkeypatch):
    runtime, api, bus = browser
    sub = bus.subscribe()
    tool, _, writes = _volume_session(runtime, tmp_path)
    assert api.run_tool(tool.tool_id, {"check_children": False})["ok"]
    dialog = _next(sub, "dialog")
    assert api.dialog_respond(dialog["id"], {"choice": "export", "selected_ids": ["A"]})
    save = _next(sub, "dialog")
    dest = tmp_path / "report.csv"
    dest.write_bytes(b"previous")
    monkeypatch.setattr(csv, "writer", Mock(side_effect=OSError("disk full")))
    assert api.dialog_respond(save["id"], str(dest))
    done = _next(sub, "tool_done")
    assert not done["ok"] and "disk full" in done["error"]
    assert dest.read_bytes() == b"previous" and not writes
    api.pick_save_path = lambda *args: str(dest)
    status = api.export_tool_result()
    assert not status["ok"] and "disk full" in status["error"]
    assert dest.read_bytes() == b"previous"


def test_chrome_lost_results_cannot_retarget_a_fix(browser, tmp_path, monkeypatch, open_shell):
    """Click through two consecutive missing SSE reports, using the actual page and HTTP bridge."""
    runtime, api, bus = browser
    _, selected, writes = _volume_session(runtime, tmp_path)
    # A broken bootstrap must not silently connect the test to a desktop editor.
    monkeypatch.setattr(api, "connect_wwise", Mock(return_value={"ok": False}))
    assert api.get_bootstrap()["connection"]["connected"]
    publish = bus.publish
    monkeypatch.setattr(bus, "publish", lambda e: () if e.get("name") == "tool_result" else publish(e))
    with open_shell(api, bus) as page:
        page.locator('#nav-tools [data-tool="check_volume"]').click()
        page.wait_for_selector("#tool-ui-host input")
        for choice in ("B", "A"):
            selected["id"] = "A"
            page.locator("#btn-exec").click()
            page.wait_for_selector("#dialog-overlay.is-open")
            assert not writes
            selected["id"] = choice
            page.locator("#dialog-actions button.primary").click()
            page.wait_for_selector("#result-overlay.is-open")
            assert writes == (["A"] if choice == "A" else [])
            actions = page.locator("#result-actions button")
            assert actions.count() == 2
            actions.last.click()
    api.connect_wwise.assert_not_called()


@pytest.mark.parametrize("action", ["apply", "cancel", "stale"])
def test_browser_wwu_applies_only_the_prompted_plan(browser, disk, action):
    runtime, api, bus = browser
    sub = bus.subscribe()
    project_file, unit = disk
    before = unit.read_bytes()
    tool = runtime._tools["check_volume"] = CheckVolumeTool()
    tool.run = Mock(wraps=tool.run)
    assert api.run_tool(tool.tool_id, {
        "behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": [guid(1)]},
        "tool_params": {"project_file": str(project_file), "check_selected": True, "check_children": False},
    })["ok"]
    dialog = _next(sub, "dialog")
    assert unit.read_bytes() == before
    if action == "stale":
        before = before.replace(b"-3.25", b"-4.25")
        unit.write_bytes(before)
    assert api.dialog_respond(dialog["id"], "cancel" if action == "cancel" else "apply")
    done = _next(sub, "tool_done")
    assert done["ok"] == (action != "stale"), done
    assert (unit.read_bytes() != before) == (action == "apply")
    if action != "cancel":
        assert tool.run.call_args.args[0]["behavior"]["plan_id"] in dialog["content"]


@pytest.mark.parametrize("connected", [True, False])
def test_browser_playback_requires_a_subscriber_and_fresh_consent(browser, connected):
    runtime, api, bus = browser
    stub, tool, request, _, _ = _render()
    runtime.get_client, runtime.is_connected = stub.get_client, stub.is_connected
    runtime._tools[tool.tool_id] = tool
    if connected:
        sub = bus.subscribe()
    assert api.run_tool(tool.tool_id, request)["ok"]
    if connected:
        dialog = _next(sub, "dialog")
        assert not tool.run.called and guid(3) in dialog["items"]
        assert api.dialog_respond(dialog["id"], "play_once")
        assert _next(sub, "tool_done")["ok"]
    runtime._worker_thread.join(timeout=3)
    assert not runtime._worker_thread.is_alive()
    assert tool.run.call_count == int(connected)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_browser_reconnect_cancels_dialog_and_recovers_only_a_read_only_report():
    source = (Path(__file__).parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += r"""
    const assert = require("node:assert/strict");
    const dom = {};
    document.createElement = tag => ({
      tag, children: [], classList: {toggle(){}, add(){}, remove(){}, contains(){return false;}},
      hasAttribute(){return true;}, setAttribute(){}, removeAttribute(){}, replaceChildren(){},
      appendChild(child){ this.children.push(child); },
      addEventListener(name, fn){ this[name] = fn; }
    });
    $ = key => dom[key] || (dom[key] = document.createElement(key));
    state.toolId = "check_volume";
    webToken = "test";
    global.EventSource = window.EventSource = class { static OPEN = 1; readyState = 1; addEventListener(){} };
    connectWebEventStream();
    updateProgress = flushLog = () => {};
    const payload = {tool_id:state.toolId, can_fix:true, headers:["Name"], items:[{Name:"A"}], run_id:3};
    const calls = [];
    apiCall = (method, args) => {
      calls.push([method, args]);
      if (method === "is_tool_running") return Promise.resolve(false);
      return Promise.resolve({ok:true, payload_json:JSON.stringify(payload)});
    };
    toast = () => {};
    state.running = true;
    state.activeWorkerDialogId = "pending";
    webEventSource.onerror();
    assert.equal(state.activeWorkerDialogId, null);
    webEventSource.onopen();
    setImmediate(async () => {
      assert.equal(state.running, false);
      const buttons = $("#result-actions").children.filter(c => c.tag === "button");
      assert.deepEqual(buttons.map(b => b.textContent), [t("dialog_export"), t("dialog_close")]);
      buttons[0].click();
      assert.deepEqual(calls, [["dialog_respond", ["pending", "cancel"]], ["is_tool_running", undefined],
                               ["last_tool_result_json", undefined], ["export_tool_result", [3]]]);
      // A second lost result on the same page must not reuse the first preview.
      state.connected = true;
      collectParams = () => ({});
      startToolRun();
      assert.equal(state.lastToolResult, null);
      payload.run_id = 4;
      finishToolRun();
      maybeShowPendingToolResult();
      await Promise.resolve();
      assert.equal(state.lastToolResult.run_id, 4);
    });
    })();
    """
    subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8", check=True)
