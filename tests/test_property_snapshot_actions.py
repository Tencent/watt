"""Local snapshot capture, persistence and compare-and-swap contracts."""
import json
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.property_copy.tool import PropertySnapshot, SnapshotStore
from watt.webui.page_adapter import apply_params_to_tool

from .test_cli_property_copy import SOUND, _make_tool, _params, _snapshot


def absorb(action="inspect", *, apply=False, **extra):
    request = _params("absorb", apply_fix=apply)
    request["tool_params"].update(snapshot_action=action, **extra)
    return request


def info():
    return {"tool_params": {"mode": "snapshot_info", "snapshot_name": "GunShot"}}


def test_info_without_wwise_returns_persisted_fields_and_stable_legacy_version(tmp_path, monkeypatch):
    from watt.tools.property_copy import tool as module
    path = tmp_path / "user/snap.json"
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps({"snapshots": [{"name": "GunShot", "properties": {"Volume": -4}}]}))
    monkeypatch.setattr(module, "get_user_data_file", lambda _: path)
    monkeypatch.setattr(module, "get_legacy_package_file", lambda _: legacy)
    runtime = AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "out")
    runtime.connect_waapi = Mock(side_effect=AssertionError("unexpected WAAPI connection"))
    try:
        runner = HeadlessToolRunner(runtime)
        report = runner.run_tool("property_copy", info())
        assert report["success"]
        plan = report["plan"]
        assert plan["exists"] and plan["snapshot"]["properties"]["Volume"] == -4
        assert len(plan["snapshot_version"]) == 64
        assert plan["snapshot_version"] == SnapshotStore(path, legacy).version("GunShot")
        assert not path.parent.exists()
        runtime.connect_waapi.assert_not_called()
    finally:
        runtime.close()


def test_pure_absorb_and_dry_create_never_persist(tmp_path):
    tool, context, _, calls = _make_tool(tmp_path)
    absent = tool.run(info(), context)
    assert absent.success and absent.plan["exists"] is False and absent.plan["snapshot_version"] is None
    for action in ("inspect", "create"):
        result = tool.run(absorb(action), context)
        assert result.success and result.plan["snapshot"]["source_id"] == SOUND["id"]
        assert result.plan["snapshot"]["properties"]["Volume"] == -3
        assert not result.plan["persisted"] and "migration" not in result.plan
    assert not any(tmp_path.iterdir())
    assert not any(uri.endswith(("setProperty", "setReference")) for uri, _ in calls)


def test_absorb_rejects_ambiguous_target_and_unknown_write_policy(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, [SOUND, dict(SOUND, id="B")], allow_write=True)
    request = absorb("create", apply=True)
    assert not tool.run(request, context).success
    context.permission_policy = None
    assert not tool.run(request, context).success
    assert not tool._snapshot_store.path.exists()


def test_persist_requires_file_permissions_without_project_write(tmp_path):
    tool, context, resolver, calls = _make_tool(tmp_path)
    request = absorb("create", apply=True)
    context.permission_policy = PermissionPolicy(allow_write=True, dry_run=False, yes=True)
    with pytest.raises(AgentError, match="filesystem|library"):
        tool.run(request, context)
    assert not resolver.calls and not calls and not tool._snapshot_store.path.exists()
    context.permission_policy = PermissionPolicy(allow_filesystem=True, dry_run=False, yes=True)
    assert not tool.requires_cli_project_write(request)
    assert tool.requires_cli_project_write(_params("apply", fields=["property:Volume"]))
    assert tool.run(request, context).plan["persisted"]
    original = tool._snapshot_store.path.read_bytes()
    for apply in (False, True):
        rejected = tool.run(absorb("create", apply=apply), context)
        assert not rejected.success and "exists" in rejected.message
    assert tool._snapshot_store.path.read_bytes() == original
    assert not any(uri.endswith(("setProperty", "setReference")) for uri, _ in calls)


def test_overwrite_requires_current_version_and_rejects_replay(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    store = tool._snapshot_store
    store.put(_snapshot())
    before = store.path.read_bytes()
    old = tool.run(info(), context).plan["snapshot_version"]
    request = absorb("overwrite", expected_snapshot_version=old)
    preview = tool.run(request, context)
    assert preview.success and not preview.plan["persisted"]
    assert preview.plan["snapshot_version"] == old and store.path.read_bytes() == before
    stale = absorb("overwrite", apply=True, expected_snapshot_version="a" * 64)
    assert not tool.run(stale, context).success
    assert store.path.read_bytes() == before
    request["behavior"]["apply_fix"] = True
    written = tool.run(request, context)
    assert written.success and written.plan["persisted"] and written.plan["previous_snapshot_version"] == old
    current = SnapshotStore(store.path)
    assert current.get("GunShot").properties["Volume"] == -3.0
    assert current.version("GunShot") == written.plan["snapshot_version"] != old
    after = store.path.read_bytes()
    assert not tool.run(request, context).success
    assert store.path.read_bytes() == after


@pytest.mark.parametrize("request_data", [
    absorb("overwrite"), absorb("inspect", apply=True), absorb("invalid"), absorb(None),
    absorb("overwrite", expected_snapshot_version="G" * 64), absorb("create", snapshot_name=" "),
    absorb("inspect", expected_snapshot_version="a" * 64), absorb("create", fields=["property:Volume"]),
    dict(absorb("create"), behavior={"dry_run": True, "apply_fix": True}),
    dict(info(), behavior={"apply_fix": True}), dict(info(), target={"mode": "selection"}),
    {"tool_params": {"mode": "compare", "snapshot_name": "n", "snapshot_action": "overwrite"}},
    _params("absorb", apply_fix=True),
])
def test_invalid_snapshot_request_fails_before_resolution(tmp_path, request_data):
    tool, context, resolver, calls = _make_tool(tmp_path, allow_write=True)
    assert not tool.validate_params(request_data)[0]
    assert not tool.run(request_data, context).success
    assert not calls and not resolver.calls and not tool._snapshot_store.path.exists()


def test_store_lock_external_conflicts_and_corrupt_data(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    store = tool._snapshot_store
    store.put(_snapshot())
    before = store.path.read_bytes()
    version = store.version("GunShot")
    request = absorb("overwrite", apply=True, expected_snapshot_version=version)
    with store._writer():
        assert not tool.run(request, context).success
    assert store.path.read_bytes() == before
    other = SnapshotStore(store.path)
    other.put(PropertySnapshot("Changed", "", "Sound"))
    changed = store.path.read_bytes()
    assert not tool.run(request, context).success
    assert store.path.read_bytes() == changed
    store.path.write_text('{"snapshots":[],"snapshots":[]}')
    tool._snapshot_store = SnapshotStore(store.path)
    assert not tool.run(info(), context).success
    assert not tool.run(absorb("create", apply=True), context).success
    inspected = tool.run(absorb(), context)
    assert inspected.success and inspected.plan["snapshot_library_error"]


@pytest.mark.parametrize("choice", ["cancel", "confirm", "concurrent"])
def test_panel_absorb_is_temporary_and_overwrite_requires_confirmed_version(tmp_path, choice):
    tool, _, _, _ = _make_tool(tmp_path)
    store = tool._snapshot_store
    snap = _snapshot()
    snap.name = SOUND["name"]
    store.put(snap)
    before = store.path.read_bytes()
    panel = Mock()
    apply_params_to_tool(tool, {"mode": "absorb"}, panel)
    assert tool.execute(None).success
    assert store.path.read_bytes() == before
    proposed = panel.push_event.call_args.args[1]
    assert proposed["properties"]["Volume"] == -3.0
    assert proposed["saved_snapshots"][0]["properties"]["Volume"] == -6.0
    apply_params_to_tool(tool, {"mode": "save_snapshot", "snapshot": proposed, "snapshot_name": snap.name}, panel)

    def confirm(**kwargs):
        if choice == "concurrent":
            other = SnapshotStore(store.path)
            other.put(PropertySnapshot(snap.name, "", "Sound", {"Volume": 9}),
                      expected_version=other.version(snap.name))
        kwargs["on_result"]("cancel" if choice == "cancel" else "confirm")

    tool.show_confirm_dialog = Mock(side_effect=confirm)
    tool.execute(None)
    tool.show_confirm_dialog.assert_called_once()
    current = SnapshotStore(store.path).get(snap.name)
    assert current.properties["Volume"] == {"confirm": -3, "cancel": -6, "concurrent": 9}[choice]
