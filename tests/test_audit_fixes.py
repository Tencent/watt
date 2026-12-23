# -*- coding: utf-8 -*-
"""Regression suite locking in all P0 and P1 findings from the v0.5 full-repo audit."""
from __future__ import annotations

import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
import xml.etree.ElementTree as ET
import zipfile

import pytest

from watt.agent import cli as cli_mod
from watt.agent.artifacts import prune_old_artifacts
from watt.agent.compose import run_compose
from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.core.bnk_unpack import engine as bnk_engine
from watt.core.history.store import HistoryStore
from watt.core.notification.base import validate_notification_url
from watt.core.notification.config import NotificationConfigManager
from watt.core.notification.providers.webhook import CustomWebhookProvider
from watt.core.notification.service import NotificationService
from watt.core.timers import RepeatingTimer
from watt.core.vcs_revision.svn_backend import SvnRevisionBackend
from watt.core.waapi_compat.client import CompatWaapiClient
from watt.core.wapi.sound_engine import SoundEngineManager
from watt.tools import client_guard, plugin_io, wwu_sound_properties
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.registry import get_registry
from watt.tools.smart_reference_copy.package import add_children
from watt.tools.wwu_index import ACTOR, EVENTS, open_index, uncached_reads
from watt.utils.enhanced_logger import ColoredFormatter
from watt.webui import app as webui_app, catalog as webui_catalog, server as webui_server
from watt.webui.api import ShellApi
from watt.webui.runtime import WebRuntime
from .test_wwu_index import guid, write_project

ROOT = Path(__file__).resolve().parents[1]


# --- P0-1: UAssetGUI / UE diff branch removed (BNK-only engine) ---

def test_bnk_engine_has_no_uassetgui_or_ue_package_support():
    assert not hasattr(bnk_engine, "UAssetGuiBackend")
    assert not hasattr(bnk_engine, "ensure_uassetgui")
    assert not hasattr(bnk_engine, "detect_unreal_editor")
    assert bnk_engine.SUPPORTED_EXTENSIONS == (".bnk",)


# --- P0-2: WebRuntime.shutdown & frozen _ensure_webview ---

def test_webui_shutdown_unblocks_dialog_and_cleans_up_resources(monkeypatch):
    runtime = WebRuntime()
    conn_mock = Mock()
    runtime.connection_manager = conn_mock

    result_box: list[str] = []

    def waiter():
        result_box.append(runtime.dialog_manager._ask({"type": "confirm", "title": "t"}, default="cancelled"))

    t = threading.Thread(target=waiter, daemon=True)
    t.start()
    time.sleep(0.05)

    runtime.shutdown()
    runtime.shutdown()  # idempotent
    t.join(timeout=2.0)

    assert not t.is_alive()
    assert result_box == ["cancelled"]
    conn_mock.shutdown.assert_called_once()


def test_ensure_webview_does_not_pip_install_when_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "webview":
            raise ImportError("no webview")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(RuntimeError, match="Bundled pywebview"):
        webui_app._ensure_webview()


# --- P0-3: CompatWaapiClient lock & WebRuntime.run_tool race ---

def test_compat_waapi_client_serializes_concurrent_calls():
    active = 0
    max_active = 0
    guard = threading.Lock()

    class _Inner:
        def call(self, uri, args=None, options=None):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.02)
            with guard:
                active -= 1
            return {"ok": True}

    client = CompatWaapiClient(_Inner(), lambda: "v2022.1.18")
    threads = [threading.Thread(target=lambda: client.call("ak.wwise.core.getInfo")) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_active == 1


def test_web_runtime_run_tool_blocks_concurrent_start_during_prepare():
    runtime = WebRuntime()
    entered = threading.Event()
    release = threading.Event()

    def slow_prepare(tool, tool_id, params):
        entered.set()
        release.wait(timeout=2.0)
        return {"ok": False, "error": "aborted"}

    runtime._prepare_wwise_for_run = slow_prepare
    first_res = {}

    def first():
        first_res.update(runtime.run_tool("check_volume", {}))

    t = threading.Thread(target=first, daemon=True)
    t.start()
    assert entered.wait(timeout=2.0)

    second_res = runtime.run_tool("check_volume", {})
    assert second_res == {"ok": False, "error": "already running"}

    release.set()
    t.join(timeout=2.0)
    assert first_res == {"ok": False, "error": "aborted"}
    assert runtime.is_running() is False
    runtime.shutdown()


# --- P0-4 & P0-5: Sanitization, bundle exclusion, and Inno Setup guards ---

def test_frozen_i18n_and_bundle_exclude_internal_names_and_dev_configs():
    for rel in (
        "tools/bank_consistency_scan/i18n/zh.json",
        "tools/bank_consistency_scan/i18n/en.json",
        "tools/p4_asset_diff/i18n/zh.json",
        "tools/p4_asset_diff/i18n/en.json",
    ):
        labels = json.loads((ROOT / rel).read_text(encoding="utf-8"))
        if "bank_consistency" in rel:
            assert labels["bank_consistency_scan_p4_placeholder"] == "//depot/ExampleGame/trunk/Game/Content/Mod/"
            assert labels["bank_consistency_scan_compare_placeholder"] == (
                "//depot/ExampleGame/Release/Game/Content/Mod/"
            )
        else:
            assert "p4.example.com:1666" in labels["p4_asset_diff_server_placeholder"]

    sys.path.insert(0, str(ROOT))
    import build_bundle

    datas = build_bundle.collect_project_datas(ROOT)
    rels = {os.path.relpath(src, ROOT).replace("\\", "/") for src, _ in datas}
    assert "core/tools/schedules.json" not in rels
    assert "core/tools/notification.json" not in rels
    assert not any(r.lower().endswith("readme.md") or r.lower().endswith("readme.txt") for r in rels)

    iss = (ROOT / "WATT_Setup.iss").read_text(encoding="utf-8")
    assert "[InstallDelete]" in iss
    assert r"{app}\_internal" in iss
    assert "IsFileInUse" in iss


# --- P0-6: User plugin ZIP install, zip-bomb defense, WebUI catalog & static server ---

def test_plugin_zip_install_and_webui_catalog_roundtrip(tmp_path, monkeypatch):
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    monkeypatch.setattr(plugin_io, "get_user_plugin_dir", lambda: plugin_root)
    monkeypatch.setattr(webui_catalog, "get_user_plugin_dir", lambda: plugin_root)
    monkeypatch.setattr(webui_server, "get_user_plugin_dir", lambda: plugin_root)

    mod = "audit_demo_plugin_mod"
    tid = "audit_demo_plugin_tool"
    zip_path = tmp_path / "demo.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            f"{mod}/plugin.json",
            json.dumps({"plugin_id": mod, "tool_id": tid, "version": "1.0.0", "permissions": ["waapi.read"]}),
        )
        zf.writestr(
            f"{mod}/__init__.py",
            f"""
from watt.tools.base_tool import BaseTool
from watt.tools.registry import register_tool

@register_tool(tool_id="{tid}", display_name="tool.{tid}.name", description="tool.{tid}.desc")
class DemoPluginTool(BaseTool):
    def execute(self, page=None):
        return True
""",
        )
        zf.writestr(f"{mod}/ui/index.html", '<div id="demo-plugin-panel">Hello Plugin</div>')
        zf.writestr(f"{mod}/i18n/zh.json", json.dumps({f"tool.{tid}.name": "演示插件", f"tool.{tid}.desc": "测试描述"}))
        zf.writestr(f"{mod}/resources/icons/demo.svg", "<svg/>")

    registry = get_registry()
    try:
        res = plugin_io.install_plugin_zip(str(zip_path))
        assert res["ok"] is True, res
        assert res["tool_id"] == tid
        assert (plugin_root / mod).is_dir()

        cats = webui_catalog.list_categories("zh", include_disabled=True)
        found = [t for c in cats for t in c["tools"] if t["id"] == tid]
        assert len(found) == 1
        entry = found[0]
        assert entry["name"] == "演示插件"
        assert entry["has_web_ui"] is True
        assert entry["icon"] == f"/user-plugins/{mod}/resources/icons/demo.svg"
        assert "Hello Plugin" in webui_catalog.load_tool_html(tid)

        resolved_icon = webui_server._resolve_allowed_static_path(entry["icon"])
        assert resolved_icon is not None and resolved_icon.is_file()
    finally:
        registry.unregister(tid)
        registry.unload_user_plugin(mod)


def test_plugin_safe_extract_aborts_on_stream_size_exceeded(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_io, "_MAX_MEMBER_BYTES", 1024)
    zpath = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pkg/__init__.py", "x" * 4096)
    with zipfile.ZipFile(zpath, "r") as zf:
        with pytest.raises(ValueError, match="decompressed size limit"):
            plugin_io._safe_extract(zf, tmp_path / "out")


# --- P1-1: open_index respects uncached_reads() ---

def test_open_index_honors_uncached_reads(tmp_path):
    project = write_project(tmp_path / "Project")
    cache = tmp_path / "explicit_cache"
    with uncached_reads():
        with open_index(project, [ACTOR, EVENTS], cache_dir=cache) as idx:
            assert idx.stats.get("memory_fallback") is True
            assert idx.stats["parsed"] == 3
    assert not list(cache.glob("*.sqlite3"))


# --- P1-2: tools compose invariants, defaults & timeout_sec ---

def test_compose_detects_needs_fix_invariant_and_source_mutation_and_timeout(tmp_path, monkeypatch):
    from .test_wwu_sound_properties import disk as _unused  # noqa: F401
    from .test_compose_and_compact import _add_shared_defaults

    project = write_project(tmp_path / "ComposeProj")
    pdoc = ET.parse(project)
    sv = ET.SubElement(pdoc.find("ProjectInfo/Project"), "SharedValues")
    ET.SubElement(ET.SubElement(sv, "SharedPropertyList", ClassName="Sound"), "PropertyList")
    pdoc.write(project, encoding="utf-8")
    # Make Sound 102 have Volume=-3.0 (needs_fix by check_volume) and Priority=50
    _add_shared_defaults(
        project,
        [
            "Volume",
            "Pitch",
            "Priority",
            "OverridePriority",
            "Lowpass",
            "Highpass",
            "MakeUpGain",
            "IsStreamingEnabled",
            "IsZeroLantency",
        ],
    )
    actor = project.parent / ACTOR / "Main.wwu"
    doc = ET.parse(actor)
    s102 = doc.find(f".//Sound[@ID='{guid(102)}']")
    plist = ET.SubElement(s102, "PropertyList")
    p_vol = ET.SubElement(plist, "Property", Name="Volume", Type="Real64")
    ET.SubElement(ET.SubElement(p_vol, "ValueList"), "Value").text = "-3.0"
    p_pri = ET.SubElement(plist, "Property", Name="Priority", Type="int16")
    ET.SubElement(ET.SubElement(p_pri, "ValueList"), "Value").text = "50"
    doc.write(actor)

    # 1. Partial needs_fix invariant: step 0 sets Priority=50 (already satisfied) + Pitch=100 (needs_fix);
    #    step 1 tries to mutate Priority=70 -> must detect CROSS_STEP_CONFLICT!
    req_partial = {
        "target": {"mode": "ids", "ids": [guid(102)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project),
            "steps": [
                {
                    "tool_id": "property_copy",
                    "tool_params": {"mode": "set", "values": {"property:Priority": 50, "property:Pitch": 100}},
                },
                {"tool_id": "property_copy", "tool_params": {"mode": "set", "values": {"property:Priority": 70}}},
            ],
        },
    }
    with pytest.raises(AgentError) as exc1:
        run_compose(req_partial, policy=PermissionPolicy(), apply_fix=False)
    assert exc1.value.code == "CROSS_STEP_CONFLICT"

    # 2. Source mutation conflict: step 0 mutates source 102's Volume; step 1 copies Volume from 102 -> 104
    req_source = {
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "project_file": str(project),
            "steps": [
                {"tool_id": "check_volume", "target": {"mode": "ids", "ids": [guid(102)]}},
                {
                    "tool_id": "property_copy",
                    "target": {"mode": "ids", "ids": [guid(104)]},
                    "tool_params": {"mode": "apply", "source_id": guid(102), "fields": ["property:Volume"]},
                },
            ],
        },
    }
    with pytest.raises(AgentError) as exc2:
        run_compose(req_source, policy=PermissionPolicy(), apply_fix=False)
    assert exc2.value.code == "CROSS_STEP_CONFLICT"

    # 3. Invalid timeout_sec rejected cleanly
    with pytest.raises(AgentError) as exc3:
        run_compose({**req_partial, "timeout_sec": -1}, policy=PermissionPolicy(), apply_fix=False)
    assert exc3.value.code == "PARAM_ERROR"


# --- P1-3: property_copy cross-version guards & inspect SharedValues ---

def test_property_copy_version_guards_and_shared_defaults():
    tool = PropertyCopyTool()
    tool._property_reference_discovery_supported = False
    tool._get_wwise_version = lambda: "unknown-build"
    assert tool._can_use_waapi_accessor("3DSpatialization") is False
    props_unknown, _ = tool._discover_copyable_fields("{1}", "Sound")
    assert "Volume" in props_unknown

    tool._get_wwise_version = lambda: "v2018.1.11.6987"
    assert tool._can_use_waapi_accessor("3DSpatialization") is True

    tool._get_wwise_version = lambda: "v2023.1.19.8928"
    props_2023, _ = tool._discover_copyable_fields("{1}", "Sound")
    assert "IsZeroLantency" in props_2023 or "IsZeroLatency" in props_2023

    # inspect_sound_node respects custom SharedValues default
    sound_el = ET.fromstring(f'<Sound ID="{guid(10)}" Name="S"/>')
    shared_el = ET.fromstring(
        '<SharedPropertyList ClassName="Sound"><PropertyList>'
        '<Property Name="Priority" Type="int16"><ValueList><Value>77</Value></ValueList></Property>'
        '</PropertyList></SharedPropertyList>'
    )
    inspected = wwu_sound_properties.inspect_sound_node(sound_el, [shared_el], schema=80, names=["Priority"])
    assert inspected["properties"]["Priority"] == 77


# --- P1-4: smart_reference_copy add_children multi-line Comment & ChildrenList order ---

def test_add_children_preserves_multiline_comment_and_places_before_object_lists():
    base_xml = (
        b'<?xml version="1.0" encoding="utf-8"?>\r\n'
        b'<WwiseDocument Type="WorkUnit" ID="{00000000-0000-0000-0000-000000000100}" SchemaVersion="103">\r\n'
        b'\t<AudioObjects>\r\n'
        b'\t\t<WorkUnit Name="Main" ID="{00000000-0000-0000-0000-000000000100}" PersistMode="Standalone">\r\n'
        b'\t\t\t<ChildrenList>\r\n'
        b'\t\t\t\t<ActorMixer Name="Host" ID="{00000000-0000-0000-0000-000000000101}">\r\n'
        b'\t\t\t\t\t<ObjectLists/>\r\n'
        b'\t\t\t\t</ActorMixer>\r\n'
        b'\t\t\t</ChildrenList>\r\n'
        b'\t\t</WorkUnit>\r\n'
        b'\t</AudioObjects>\r\n'
        b'</WwiseDocument>\r\n'
    )
    child = ET.Element("Sound", ID="{00000000-0000-0000-0000-000000000102}", Name="MultiNote")
    ET.SubElement(child, "Comment").text = "Line One\nLine Two\nLine Three"
    patched = add_children(base_xml, {"{00000000-0000-0000-0000-000000000101}": ("ActorMixer", [child])})
    root = ET.fromstring(patched)
    mixer = root.find(".//ActorMixer")
    child_tags = [c.tag for c in mixer]
    assert child_tags.index("ChildrenList") < child_tags.index("ObjectLists")
    assert root.findtext(".//Sound/Comment") == "Line One\nLine Two\nLine Three"


# --- P1-6 & P1-7: CLI --json cleanliness, notification explicit --yes, client_guard allowlist ---

def test_cli_json_overview_has_no_i18n_warnings(monkeypatch, capsys):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    code = cli_mod.main(["--json"])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(buf.getvalue())
    assert payload["ok"] is True
    assert "Missing translation key" not in captured.err


def test_apply_alone_does_not_grant_notification_and_client_guard_blocks_commands():
    parser = cli_mod.build_parser()
    args = parser.parse_args(["tools", "run", "bank_consistency_scan", "--apply"])
    policy, _, _ = cli_mod.apply_run_options(args, {})
    assert policy.yes is True
    assert policy.explicit_yes is False
    with pytest.raises(AgentError) as exc:
        policy.require_notification()
    assert exc.value.code == "PERMISSION_DENIED"

    dry_policy = PermissionPolicy(dry_run=True)
    # Read-only allowed
    client_guard.enforce_waapi_permission(dry_policy, "ak.wwise.core.object.get")
    # UI command and unlisted mutating procedures blocked under dry-run CLI policy
    for blocked in (
        "ak.wwise.ui.commands.execute",
        "ak.wwise.core.soundbank.generate",
        "ak.wwise.core.audio.convert",
        "ak.wwise.core.object.setWorkunit",
    ):
        with pytest.raises(AgentError) as err:
            client_guard.enforce_waapi_permission(dry_policy, blocked)
        assert err.value.code == "PERMISSION_DENIED"


# --- P1-9 & P1-10: Static server, read_text_file allowlist, Webhook JSON & SSRF, Notification sync, SoundEngine ---

def test_static_server_blocks_source_and_allows_webui_assets():
    assert webui_server._resolve_allowed_static_path("/webui/static/index.html") is not None
    assert webui_server._resolve_allowed_static_path("/app_main.py") is None
    assert webui_server._resolve_allowed_static_path("/.git/HEAD") is None
    assert webui_server._resolve_allowed_static_path("/webui/static/../../app_main.py") is None


def test_shell_api_read_text_file_enforces_picker_allowlist_when_window_attached(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    api = ShellApi()
    api._window = object()  # simulate live WebView window
    denied = api.read_text_file(str(secret))
    assert denied["ok"] is False and denied["error"] == "path not permitted"

    api._record_allowed_paths([str(secret)])
    allowed = api.read_text_file(str(secret))
    assert allowed["ok"] is True and allowed["content"] == "top-secret"


def test_webhook_json_escaping_and_ssrf_validation(monkeypatch):
    with pytest.raises(ValueError):
        validate_notification_url("file:///C:/Windows/win.ini")
    with pytest.raises(ValueError):
        validate_notification_url("http://127.0.0.1:8090/waapi")
    with pytest.raises(ValueError):
        validate_notification_url("http://localhost:8090/waapi")
    assert validate_notification_url("https://hooks.example.com/notify").startswith("https://")

    captured = {}

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def getcode(self):
            return 200

    def fake_urlopen(req, timeout=15):
        captured["body"] = req.data.decode("utf-8")
        return _Resp()

    monkeypatch.setattr("watt.core.notification.providers.webhook.urlopen", fake_urlopen)
    provider = CustomWebhookProvider("https://hooks.example.com/notify")
    ok = provider.send('WATT "Alert" {content}', r"C:\Users\dev\a.wav" + "\n" + r"\Actor-Mixer Hierarchy\SFX")
    assert ok is True
    parsed = json.loads(captured["body"])
    assert parsed["title"] == 'WATT "Alert" {content}'
    assert r"C:\Users\dev\a.wav" in parsed["content"]
    assert r"\Actor-Mixer Hierarchy\SFX" in parsed["content"]


def test_notification_master_switch_and_sound_engine_disconnect_reset(tmp_path):
    cfg = NotificationConfigManager(path=str(tmp_path / "notification.json"))
    svc = NotificationService()
    try:
        cfg.enabled = True
        cfg.enabled_providers = ["Custom Webhook"]
        cfg.set_provider_config("Custom Webhook", {"url": "https://hooks.example.com/ok"})
        cfg.apply_to_service(svc)
        assert svc.enabled_providers == {"Custom Webhook"}

        cfg.enabled = False
        cfg.apply_to_service(svc)
        assert svc.enabled_providers == set()
        assert svc.get_provider("Custom Webhook") is not None
    finally:
        svc.shutdown()

    se = SoundEngineManager()
    se.set_external_client(Mock())
    assert se.register_game_object("Hero")
    se.set_external_client(None)
    assert not se.has_client
    assert not se.get_all_game_objects()


# --- P1-11: ColoredFormatter, HistoryStore containment/orphan sweep, artifacts prune, SVN XML, RepeatingTimer ---

def test_colored_formatter_does_not_mutate_log_record():
    fmt = ColoredFormatter("%(levelname)s %(message)s")
    record = logging.LogRecord("watt", logging.INFO, __file__, 1, "plain text", (), None)
    rendered = fmt.format(record)
    assert "\033[" in rendered
    assert record.levelname == "INFO"
    assert record.msg == "plain text"


def test_history_store_containment_and_orphan_sweep(tmp_path):
    store = HistoryStore(base_dir=tmp_path / "hist", max_records=2, prune_every=1)
    outside = tmp_path / "outside.log"
    outside.write_text("DO_NOT_READ", encoding="utf-8")

    rec = store.append({"kind": "tool_run", "status": "success", "log_file": str(outside)})
    loaded = store.get(rec["id"])
    assert loaded is not None and "log" not in loaded

    orphan = store.logs_dir / "stale-orphan.log"
    store.logs_dir.mkdir(parents=True, exist_ok=True)
    orphan.write_text("stale", encoding="utf-8")
    old_ts = time.time() - 3600
    os.utime(orphan, (old_ts, old_ts))
    store.append({"kind": "tool_run", "status": "success"})
    assert not orphan.exists()
    assert outside.exists()


def test_prune_old_artifacts_and_svn_xml_backend_and_timer_restart(tmp_path):
    art_dir = tmp_path / "arts"
    art_dir.mkdir()
    now = 1_800_000_000.0
    old_f = art_dir / "old.csv"
    old_f.write_text("a,b\n", encoding="utf-8")
    os.utime(old_f, (now - 30 * 86400, now - 30 * 86400))
    new_f = art_dir / "new.csv"
    new_f.write_text("a,b\n", encoding="utf-8")
    os.utime(new_f, (now - 10, now - 10))
    assert prune_old_artifacts(art_dir, now=now) == 1
    assert not old_f.exists() and new_f.exists()

    (tmp_path / ".svn").mkdir()
    seen_cmds = []

    def fake_svn(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd[1] == "status":
            xml = (
                f'<status><target><entry path="{tmp_path / "A.bnk"}"><wc-status'
                ' item="modified"/></entry></target></status>'
            )
            return subprocess.CompletedProcess(cmd, 0, xml, "")
        return subprocess.CompletedProcess(cmd, 0, '<info><entry revision="42"/></info>', "")

    svn = SvnRevisionBackend(start=tmp_path, runner=fake_svn)
    assets = svn.list_modified()
    assert len(assets) == 1 and assets[0].action == "edit"
    assert "--non-interactive" in seen_cmds[0] and "--xml" in seen_cmds[0] and "--" in seen_cmds[0]
    assert svn.describe_file(tmp_path / "A.bnk").endswith("r42")

    ticks = []
    timer = RepeatingTimer(15, lambda: ticks.append(1))
    timer.start()
    timer.stop()
    timer.start()
    time.sleep(0.08)
    timer.stop()
    assert len(ticks) >= 1
