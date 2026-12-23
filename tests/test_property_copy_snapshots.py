import json
from unittest.mock import Mock

import pytest

from watt.tools.property_copy.tool import (
    PROPERTY_KIND,
    REFERENCE_KIND,
    PropertyCopyTool,
    PropertySnapshot,
    SnapshotStore,
    _field_key,
    _split_field_key,
)
from watt.webui.page_adapter import DummySignal, WebPropertyCopyWidget, apply_params_to_tool


def test_field_key_matches_kind_name_contract():
    assert _field_key(PROPERTY_KIND, "Volume") == "property:Volume"
    assert _field_key(REFERENCE_KIND, "OutputBus") == "reference:OutputBus"
    assert _split_field_key("property:Volume") == (PROPERTY_KIND, "Volume")
    assert _split_field_key("reference:OutputBus") == (REFERENCE_KIND, "OutputBus")


def test_unprefixed_field_key_is_treated_as_property():
    """Apply skips references when the UI sends a bare name like OutputBus."""
    assert _split_field_key("OutputBus") == (PROPERTY_KIND, "OutputBus")
    assert _split_field_key("Volume") == (PROPERTY_KIND, "Volume")


def test_snapshot_iter_field_keys_use_kind_prefix():
    snap = PropertySnapshot(
        name="Gun",
        source_name="Gun",
        source_type="Sound",
        properties={"Volume": -6.0},
        references={"OutputBus": {"id": "{abc}", "name": "Master Audio Bus"}},
    )
    keys = snap.iter_field_keys()
    assert keys == ["property:Volume", "reference:OutputBus"]
    assert snap.get_field_value("property:Volume") == -6.0
    assert snap.get_field_value("reference:OutputBus")["name"] == "Master Audio Bus"


def test_from_dict_ignores_saved_snapshots_extra():
    snap = PropertySnapshot.from_dict({
        "name": "A",
        "source_name": "A",
        "source_type": "Sound",
        "properties": {"Volume": 1},
        "references": {"OutputBus": {"name": "Bus"}},
        "saved_snapshots": [{"name": "other"}],
    })
    assert "other" not in snap.iter_field_keys()
    assert snap.iter_field_keys() == ["property:Volume", "reference:OutputBus"]
    assert "saved_snapshots" not in snap.to_dict()


def test_snapshot_store_put_get_delete_roundtrip(tmp_path):
    path = tmp_path / "property_snapshots.json"
    store = SnapshotStore(path)
    snap = PropertySnapshot(
        name="Gun",
        source_name="Gun",
        source_type="Sound",
        properties={"Volume": -6.0},
        references={"OutputBus": {"id": "{abc}", "name": "Master Audio Bus"}},
    )
    store.put(snap)
    assert path.is_file()
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert list(on_disk.keys()) == ["snapshots"]
    assert on_disk["snapshots"][0]["name"] == "Gun"
    loaded = SnapshotStore(path)
    got = loaded.get("Gun")
    assert got is not None
    assert got.properties["Volume"] == -6.0
    assert "reference:OutputBus" in got.iter_field_keys()
    assert [item.name for item in loaded.all()] == ["Gun"]
    loaded.delete("Gun")
    assert SnapshotStore(path).get("Gun") is None
    assert SnapshotStore(path).all() == []


def test_widget_keeps_reference_field_prefixes():
    widget = WebPropertyCopyWidget({
        "snapshot": {
            "name": "A",
            "properties": {"Volume": -6},
            "references": {"OutputBus": {"name": "Master"}},
        },
        "checked_fields": ["property:Volume", "reference:OutputBus"],
        "snapshot_name": "Saved A",
        "snapshot_selected": "A",
    })
    assert widget.get_checked_field_keys() == ["property:Volume", "reference:OutputBus"]
    assert widget.get_snapshot_name() == "Saved A"
    assert widget.get_selected_snapshot_name() == "A"
    snap = widget.get_current_snapshot()
    assert snap is not None
    assert "reference:OutputBus" in snap.iter_field_keys()


def test_snapshot_library_migrates_without_writing_the_legacy_installation(tmp_path, monkeypatch):
    from watt.tools.property_copy import tool as module
    legacy = tmp_path / "bundle/property_snapshots.json"
    path = tmp_path / "roaming/property_snapshots.json"
    SnapshotStore(legacy).put(PropertySnapshot("Old", "Old", "Sound"))
    before = legacy.read_bytes()
    monkeypatch.setattr(module, "get_legacy_package_file", lambda name: legacy)
    monkeypatch.setattr(module, "get_user_data_file", lambda name: path)
    store = PropertyCopyTool()._snapshot_store
    assert store.names() == ["Old"]
    assert not path.exists()
    store.put(PropertySnapshot("New", "New", "Sound"))
    assert SnapshotStore(path).names() == ["Old", "New"]
    store.delete("Old")
    assert PropertyCopyTool()._snapshot_store.names() == ["New"]
    assert legacy.read_bytes() == before


def test_failed_absorb_cannot_report_success_or_replace_an_existing_snapshot(tmp_path, monkeypatch):
    from .test_cli_property_copy import _make_tool, _params, _snapshot
    tool, context, *_ = _make_tool(tmp_path, allow_write=True)
    store = tool._snapshot_store
    store.put(_snapshot())
    before = store.path.read_bytes()

    def denied(*args):
        raise PermissionError("blocked")

    monkeypatch.setattr(type(store.path), "replace", denied)
    params = _params("absorb", apply_fix=True)
    params["tool_params"].update(snapshot_action="overwrite", expected_snapshot_version=store.version("GunShot"))
    result = tool.run(params, context)
    assert not result.success and "blocked" in result.message
    assert store.get("GunShot").properties["Volume"] == -6.
    assert store.path.read_bytes() == before


def test_snapshot_library_refuses_corrupt_or_externally_changed_data(tmp_path):
    path = tmp_path / "snapshots.json"
    store = SnapshotStore(path)
    path.write_text("bad json")
    for candidate in (store, SnapshotStore(path)):
        with pytest.raises(OSError):
            candidate.put(PropertySnapshot("New", "New", "Sound"))
        assert path.read_text() == "bad json"


@pytest.mark.parametrize("version, diffraction", [("2019", False), ("2019.1.9", False), ("2019.2.3", True)])
def test_inspect_uses_connected_release_when_discovery_is_empty(version, diffraction, monkeypatch):
    from watt.core.wapi.connection_manager import WapiConnectionManager
    from watt.tools.execution_context import ToolExecutionContext
    from watt.tools.runtime_context import WwiseToolRuntime
    from watt.tools.utils import ToolWaapiHelper
    from .test_cli_property_copy import SOUND

    def call(uri, args=None, options=None, **kwargs):
        if uri.endswith(".getInfo"):
            return {"version": version, "projectPath": "Game.wproj"}
        if uri.endswith(".getFunctions"):
            return {"functions": ["ak.wwise.core.object.get", "ak.wwise.core.object.getPropertyAndReferenceNames"]}
        if uri.endswith(".getPropertyAndReferenceNames"):
            return {"return": []}
        assert uri == "ak.wwise.core.object.get"
        fields = (options or args["options"])["return"]
        values = {key: True for key in ("@@Volume", "@@EnableDiffraction") if key in fields}
        return {"return": [{**SOUND, **values}]}

    runtime = WwiseToolRuntime()
    manager = runtime.connection_manager = WapiConnectionManager()
    monkeypatch.setattr(manager, "_create_waapi_client", lambda: Mock(spec=["call", "disconnect"], call=call))
    assert manager.connect_and_wait(2)
    ctx = runtime.build_tool_context(execution_mode="cli", translator=lambda key, *a: key,
                                     dialog_manager=None, connection_lost_handler=None)
    assert ctx.wwise_version == "2019"
    tool = PropertyCopyTool()
    tool.set_context(ctx)
    tool.set_waapi_helper(ToolWaapiHelper(ctx.connection_client))
    params = {"target": {"mode": "ids", "ids": [SOUND["id"]]}, "tool_params": {"mode": "inspect"}}
    result = tool.run(params, ToolExecutionContext(tool_context=ctx))
    manager.shutdown()
    assert result.success, result.message
    props = result.items[0]["properties"]
    assert "Volume" in props
    assert ("EnableDiffraction" in props) is diffraction


def test_modern_absorb_intersects_the_combined_live_schema_with_both_allowlists():
    tool = PropertyCopyTool()
    tool.safe_call_waapi = Mock(return_value={"return": ["Volume", "OutputBus", "IsZeroLatency", "Unknown"]})
    props, refs = tool._discover_copyable_fields("object", "Sound")
    assert set(props) == {"Volume", "IsZeroLantency"}
    assert refs == ["OutputBus"]
    tool.safe_call_waapi.assert_called_once_with(
        "ak.wwise.core.object.getPropertyAndReferenceNames", {"object": "object"})


def test_apply_params_sets_mode_and_does_not_require_compare_hook(tmp_path):
    class FakeTool:
        tool_id = "property_copy"

    tool = FakeTool()
    tool._snapshot_store = SnapshotStore(tmp_path / "property_snapshots.json")
    apply_params_to_tool(tool, {
        "mode": "save_snapshot",
        "snapshot": {
            "name": "A",
            "properties": {"Volume": 1},
            "references": {"OutputBus": {"name": "Bus"}},
        },
        "checked_fields": ["property:Volume", "reference:OutputBus"],
        "snapshot_name": "A",
    })
    assert tool._mode == "save_snapshot"
    assert tool._param_widget.get_checked_field_keys() == ["property:Volume", "reference:OutputBus"]
    assert tool._param_widget.get_snapshot_name() == "A"


def test_save_and_delete_snapshot_modes(tmp_path):
    tool = PropertyCopyTool()
    tool._snapshot_store = SnapshotStore(tmp_path / "property_snapshots.json")
    snap = PropertySnapshot(
        name="Src",
        source_name="Src",
        source_type="Sound",
        properties={"Volume": -3},
        references={"OutputBus": {"name": "Master"}},
    )
    tool._param_widget = WebPropertyCopyWidget({
        "snapshot": snap.to_dict(),
        "snapshot_name": "MyShot",
        "checked_fields": ["property:Volume", "reference:OutputBus"],
    })
    emitted = []
    tool._param_widget.absorbed_snapshot_ready = DummySignal(lambda s: emitted.append(s))
    tool._mode = "save_snapshot"
    tool.execute(None)
    saved = tool._snapshot_store.get("MyShot")
    assert saved is not None
    assert saved.references["OutputBus"]["name"] == "Master"
    assert emitted and emitted[-1].name == "MyShot"

    tool._param_widget = WebPropertyCopyWidget({"snapshot_selected": "MyShot"})
    tool._param_widget.absorbed_snapshot_ready = DummySignal(lambda s: emitted.append(s))
    tool._mode = "delete_snapshot"
    tool.execute(None)
    assert tool._snapshot_store.get("MyShot") is None


@pytest.mark.parametrize("stored_same_name", [False, True])
def test_panel_uses_displayed_snapshot_and_checked_fields(tmp_path, stored_same_name):
    tool = PropertyCopyTool()
    tool._snapshot_store = SnapshotStore(tmp_path / "snapshots.json")
    if stored_same_name:
        tool._snapshot_store.put(PropertySnapshot("Panel", "Other", "Sound", properties={"Volume": 42}))
    targets = [{"id": obj_id, "name": obj_id, "type": "Sound"} for obj_id in ("one", "two")]
    tool.get_selected_objects = lambda: targets
    bus = {"id": "master", "name": "Master"}
    levels = {"one": -1, "two": -2}

    def read(uri, args):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": targets}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "P", "filePath": str(tmp_path / "A.wproj")}]}
        assert set(args["from"]["id"]) == set(levels)
        return {"return": [{"id": key, "@@Volume": level, "@@IsStreamingEnabled": False, "@@OutputBus": bus}
                           for key, level in levels.items()]}

    def write(uri, args):
        levels[args["object"]] = args["value"]
        return {}

    def confirm(**kwargs):
        assert kwargs["max_display"] == len(kwargs["items"]) == 2
        lines = [kwargs["item_formatter"](item) for item in kwargs["items"]]
        assert "one" in lines[0] and "-1 → -6" in lines[0]
        assert "two" in lines[1] and "-2 → -6" in lines[1]
        kwargs["on_result"]("confirm")

    tool.safe_call_waapi = read
    tool.show_confirm_dialog = Mock(side_effect=confirm)
    tool._discover_copyable_fields = Mock(return_value=(["Volume", "IsStreamingEnabled"], ["OutputBus"]))
    tool.call_waapi = Mock(side_effect=write)
    tool.begin_undo_group = Mock(return_value=None)
    panel = Mock()
    displayed = PropertySnapshot(
        "Panel", "Original", "Sound", properties={"Volume": -6, "IsStreamingEnabled": True},
        references={"OutputBus": bus},
    )
    params = {"snapshot": displayed.to_dict(), "checked_fields": ["property:Volume"]}

    apply_params_to_tool(tool, {**params, "mode": "compare"}, panel)
    comparison = tool.execute(None)
    assert comparison.success
    assert {item["object_id"] for item in comparison.items} == {"one", "two"}
    assert len(comparison.items) == displayed.count() * 2
    panel.push_event.assert_called_once_with(
        "property_compare",
        {
            "name": "one · two",
            "values": {
                "property:Volume": tool.t("property_copy_mixed"),
                "property:IsStreamingEnabled": False,
                "reference:OutputBus": bus,
            },
        },
    )
    apply_params_to_tool(tool, {**params, "mode": "apply"}, panel)
    assert tool.execute(None).success
    tool.show_confirm_dialog.assert_called_once()
    assert levels == {"one": -6, "two": -6}
    assert [call.args for call in tool.call_waapi.call_args_list] == [
        ("ak.wwise.core.object.setProperty", {"object": obj["id"], "property": "Volume", "value": -6})
        for obj in targets
    ]
    assert tool._snapshot_store.names() == (["Panel"] if stored_same_name else [])
    if stored_same_name:
        assert tool._snapshot_store.get("Panel").properties == {"Volume": 42}

    tool.call_waapi.reset_mock()
    apply_params_to_tool(tool, {**params, "mode": "apply", "checked_fields": []}, panel)
    assert not tool.execute(None).success
    tool.call_waapi.assert_not_called()
