"""Exercise the desktop/browser update bridge without a network or an installer."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.webui import api as bridge


WEB = Path(__file__).parents[1] / "webui"
AVAILABLE = dict(ok=True, status="available", current_version="v1", current_build="b1",
                 latest_version="v2", build_id="b2", notes="<img src=x>", url="not-for-the-UI")


@pytest.fixture
def gui(monkeypatch):
    backend = SimpleNamespace(
        check_update=Mock(return_value=AVAILABLE),
        update_status=Mock(return_value=dict(AVAILABLE, offer_id="untrusted")),
        request_install=Mock(return_value={"ok": True, "status": "pending"}),
    )
    monkeypatch.setitem(sys.modules, "watt.core.updates", backend)
    runtime = SimpleNamespace(notification=object(), attach_window=Mock(), is_running=Mock(return_value=False),
                              run_tool=Mock(return_value={"ok": True}), is_shutdown=False)
    api = bridge.ShellApi(runtime)
    callbacks = []

    def timer(delay, cb):
        assert delay > 0
        return SimpleNamespace(start=lambda: callbacks.append(cb))

    monkeypatch.setattr(bridge, "threading", SimpleNamespace(Timer=timer, Lock=threading.Lock))
    return api, runtime, backend, callbacks


@pytest.mark.parametrize("web", [True, False])
def test_only_confirmed_live_offer_exits_after_idle_pending_reply(gui, web):
    api, runtime, backend, callbacks = gui
    closed = Mock()
    if web:
        api.set_web_mode(closed)
    else:
        api.attach_window(SimpleNamespace(destroy=closed))
    assert "offer_id" not in api.update_status()
    assert not api.request_install("b2", True, "untrusted")["ok"]
    first = api.check_update()
    backend.check_update.assert_called_once_with(force=False)
    assert "url" not in first
    nonce = api.check_update(True)["offer_id"]
    backend.check_update.assert_called_with(force=True)
    assert not api.request_install("b2", True, first["offer_id"])["ok"]
    assert not api.request_install("b2", True)["ok"]
    assert not api.request_install("b3", True, nonce)["ok"]
    for confirmation in (None, False, 1, "true", {}, []):
        assert not api.request_install("b2", confirmation, nonce)["ok"]
    runtime.is_running.return_value = True
    assert api.request_install("b2", True, nonce)["status"] == "busy"
    runtime.is_running.return_value = False
    backend.request_install.assert_not_called()
    assert not callbacks

    def schedule(build, *, confirmed):
        assert not api.run_tool("check_volume")["ok"]
        return {"ok": True, "status": "pending"}

    backend.request_install.side_effect = schedule
    assert api.request_install("b2", True, nonce)["status"] == "pending"
    assert not api.request_install("b2", True, nonce)["ok"]
    backend.request_install.assert_called_once_with("b2", confirmed=True)
    assert not api.run_tool("check_volume")["ok"]
    runtime.run_tool.assert_not_called()
    closed.assert_not_called()
    while callbacks:
        callbacks.pop(0)()
    closed.assert_called_once_with()


def test_install_rechecks_idle_before_close_and_rejects_race_with_start(gui):
    api, runtime, backend, callbacks = gui
    nonce = api.check_update()["offer_id"]

    def start(*_args):
        assert api.request_install("b2", True, nonce)["status"] == "busy"
        return {"ok": True}

    runtime.run_tool.side_effect = start
    assert api.run_tool("check_volume")["ok"]
    backend.request_install.assert_not_called()
    api.close_window = Mock()
    assert api.request_install("b2", True, nonce)["ok"]
    runtime.is_running.return_value = True
    callbacks.pop()()
    api.close_window.assert_not_called()


@pytest.mark.parametrize("reply", [
    {"ok": False, "status": "pending"}, {"ok": True, "status": "available"},
    {"ok": 1, "status": "pending"}, None, OSError("private detail"),
])
def test_failed_install_consumes_offer_without_exit_or_lockup(gui, reply):
    api, _, backend, callbacks = gui
    nonce = api.check_update()["offer_id"]
    backend.request_install.side_effect = [reply]
    assert api.request_install("b2", True, nonce) == {"ok": False, "status": "error"}
    assert not api.request_install("b2", True, nonce)["ok"]
    assert not callbacks
    assert api.run_tool("check_volume")["ok"]


def test_failed_check_invalidates_offer_and_keeps_ui_usable(gui):
    api, _, backend, callbacks = gui
    nonce = api.check_update()["offer_id"]
    backend.check_update.side_effect = [
        {"ok": False, "status": "offline"}, TimeoutError("private detail"), dict(AVAILABLE, build_id=""),
    ]
    assert api.check_update(True) == {"ok": False, "status": "offline"}
    assert not api.request_install("b2", True, nonce)["ok"]
    assert api.check_update() == {"ok": False, "status": "error"}
    assert api.check_update() == {"ok": False, "status": "error"}
    backend.request_install.assert_not_called()
    assert not callbacks
    assert api.run_tool("check_volume")["ok"]


@pytest.mark.parametrize("status", ["installed", "rolled_back", "error"])
def test_last_result_visible_but_not_reannounced_after_restart(gui, monkeypatch, tmp_path, status):
    api, runtime, backend, _ = gui
    monkeypatch.setattr(bridge, "_local_base_dir", lambda: tmp_path)
    backend.update_status.return_value = dict(AVAILABLE, status=status, result_id="101")
    assert api.update_status()["notify"]
    # New hosts usually serve on a different browser port.
    api = bridge.ShellApi(runtime)
    assert api.update_status()["notify"] is False
    assert api.update_status()["status"] == status
    backend.update_status.return_value["result_id"] = "102"
    assert api.update_status()["notify"]


def test_controls_and_locales_match_shell():
    html = (WEB / "static/index.html").read_text(encoding="utf-8")
    shell = (WEB / "static/shell.js").read_text(encoding="utf-8")
    for control in set(re.findall(r'\$\("#(update-[\w-]+)"\)', shell)):
        assert html.count(f'id="{control}"') == 1
    labels = set(re.findall(r'data-i18n="(update_\w+)"', html))
    labels.update("update_" + key for key in (
        "idle", "checking", "offline", "error", "expired", "busy", "available", "current",
        "local_newer", "disabled", "pending", "installed", "rolled_back", "failed", "from", "to", "no_notes", "preparing",
    ))
    for lang in ("zh", "en"):
        pack = json.loads((WEB / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        assert all(pack[key] for key in labels)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_shipped_shell_defers_checks_keeps_rollback_and_requires_real_click():
    shell = (WEB / "static/shell.js").read_text(encoding="utf-8")
    handlers = shell[shell.index("const updateView ="):shell.index("function restoreLang(")]
    script = """
const assert = require("node:assert/strict");
const nodes = {}, calls = [], alerts = [], jobs = [], state = {};
const $ = key => nodes[key] ||= {
  open: false, disabled: false, showModal() { this.open = true; }, close() { this.open = false; },
  addEventListener(event, fn) { this[event] = fn; },
  set innerHTML(value) { throw Error("untrusted HTML"); }
};
const t = key => "label." + key;
const toast = msg => alerts.push(msg);
const setTimeout = fn => jobs.push(fn);
let previous = {status:"idle"}, answer = {
  ok:true, status:"available", current_version:"v1", current_build:"build1", latest_version:"v2",
  build_id:"build2", offer_id:"nonce", notes:"<script>bad()</script>"
};
const apiCall = async (name, args) => {
  calls.push([name, args]);
  if (name === "update_status") return previous;
  if (name === "check_update") return answer;
  return {ok:true, status:"pending"};
};
""" + handlers + """
(async () => {
  const tick = () => new Promise(resolve => setImmediate(resolve));
  bindUpdates();
  assert.deepEqual(calls, []);
  jobs.shift()();
  await tick();
  assert.deepEqual(calls, [["update_status", []], ["check_update", [false]]]);
  const dialog = $("#update-dialog"), install = $("#update-install");
  assert(!dialog.open && !$("#update-dot").hidden && !$("#update-review").hidden);
  assert.equal(alerts.length, 0);
  $("#update-review").click();
  assert(dialog.open);
  assert.equal($("#update-notes").textContent, answer.notes);
  assert.match($("#update-current").textContent, /v1 .*build1/);
  assert.match($("#update-latest").textContent, /v2 .*build2/);
  await install.click({isTrusted:false});
  state.running = true;
  await install.click({isTrusted:true});
  state.running = false;
  $("#update-later").click();
  assert(!dialog.open && !$("#update-review").hidden);
  await install.click({isTrusted:true});
  assert.equal(calls.length, 2);
  previous = {status:"rolled_back", current_version:"v1", current_build:"build1", build_id:"build2"};
  await checkForUpdate(false);
  assert(!dialog.open);
  assert.match(alerts.pop(), /rolled_back/);
  assert.match($("#update-previous").textContent, /rolled_back/);
  previous = {status:"error", notify:false, build_id:"build0"};
  await checkForUpdate(false);
  assert(!dialog.open && !$("#update-dot").hidden);
  assert.match($("#update-previous").textContent, /failed/);
  assert.equal(alerts.length, 0);
  $("#update-later").click();
  const offer = answer;
  answer = {status:"offline", ok:false};
  $("#update-check").click();
  await tick();
  assert.deepEqual(calls.at(-1), ["check_update", [true]]);
  assert.match($("#update-status").textContent, /offline/);
  assert($("#update-dot").hidden && $("#update-review").hidden);
  assert.match($("#update-previous").textContent, /failed/);
  assert(!dialog.open);
  answer = offer;
  await checkForUpdate(true);
  assert(dialog.open);
  const first = install.click({isTrusted:true});
  await install.click({isTrusted:true});
  await first;
  assert.deepEqual(calls.filter(c => c[0] === "request_install"),
    [["request_install", ["build2", true, "nonce"]]]);
  assert.match($("#update-action-status").textContent, /pending/);
  assert(install.disabled);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
    result = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stderr
