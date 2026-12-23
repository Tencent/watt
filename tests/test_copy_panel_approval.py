"""GUI copy actions are scoped to both the initial scan and the final confirmation."""
from unittest.mock import Mock

import pytest

from watt.tools.property_copy.tool import PropertyCopyTool, PropertySnapshot
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.webui.page_adapter import WebPage, apply_params_to_tool
from .test_cli_smart_reference_copy import ACTOR_OBJECT, _copied_row, _scan_plan
from .test_gui_run_pilot import _runtime_stub


def _panel(tool):
    runtime = _runtime_stub()
    runtime.context._target_resolver = None
    tool.set_context(runtime.context)
    tool.begin_undo_group = Mock(return_value=None)

    def click(**params):
        tool.reset()
        page = WebPage(runtime)
        apply_params_to_tool(tool, params, runtime, page)
        runtime._execute_worker(tool, page, tool.tool_id, params)
        return [payload for name, payload in runtime.events if name == "tool_done"][-1]

    return runtime, click


@pytest.mark.parametrize("change", [
    "selection", "project_path", "project_id", "values", "snapshot", "invalid_field", "duplicate_field",
    "cancel", "during_selection", "during_project", "during_values", "direct", "confirmed",
])
def test_property_copy_checks_every_target_before_writing(tmp_path, change):
    tool = PropertyCopyTool()
    runtime, click = _panel(tool)
    snapshot = PropertySnapshot("demo", "source", "Sound", properties={"Volume": 0, "Pitch": 500}).to_dict()
    selected = [{"id": i, "name": "same", "type": "Sound", "path": "\\" + i} for i in ("A", "B")]
    project = {"id": "P", "filePath": str(tmp_path / "a.wproj")}
    values = {"A": -1, "B": -6}
    writes = []

    def read(uri, args):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [dict(obj) for obj in selected]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [project.copy()]}
        return {"return": [{"id": i, "@@Volume": values[i], "@@Pitch": 0} for i in args["from"]["id"]]}

    def write(uri, args):
        writes.append((args["object"], args["property"]))
        values[args["object"]] = args["value"]
        return {}

    def confirm(**kwargs):
        if change == "during_project":
            project["filePath"] = str(tmp_path / "copy" / "a.wproj")
        if change == "during_selection":
            selected.pop()
        if change == "during_values":
            values["B"] = -5
        return "cancel" if change == "cancel" else "confirm"

    runtime.dialog_manager.show_confirm_dialog = Mock(side_effect=confirm)
    tool._discover_copyable_fields = Mock(return_value=(["Volume", "Pitch"], []))
    tool.safe_call_waapi = read
    tool.call_waapi = write
    if change != "direct":
        scan = click(mode="compare", snapshot=snapshot)
        assert scan["ok"], scan
    fields = ["property:Volume"]
    if change == "selection":
        selected.pop()
    if change == "project_path":
        project["filePath"] = str(tmp_path / "copy" / "a.wproj")
    if change == "project_id":
        project["id"] = "new"
    if change == "values":
        values["B"] = -4
    if change == "snapshot":
        snapshot["properties"]["Volume"] = 2
    if change == "invalid_field":
        fields.append("property:LPF")
    if change == "duplicate_field":
        fields *= 2

    result = click(mode="apply", snapshot=snapshot, checked_fields=fields)
    valid = change in ("confirmed", "direct")
    assert result["ok"] is valid, result
    assert writes == ([("A", "Volume"), ("B", "Volume")] if valid else [])
    assert tool.begin_undo_group.call_count == int(valid)
    prompted = valid or change.startswith("during_") or change == "cancel"
    assert runtime.dialog_manager.show_confirm_dialog.call_count == int(prompted)
    if prompted:
        dialog = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs
        assert dialog["max_display"] == len(dialog["items"]) == 2
        assert [row["object_id"] for row in dialog["items"]] == ["A", "B"]


@pytest.mark.parametrize("change", [
    "selection", "project_path", "project_id", "missing_scan", "cancel", "during_project",
    "during_destination", "during_selection", "during_source", "during_links", "during_collision",
    "same_source", "picked_destination",
])
def test_reference_copy_rechecks_scanned_guids_after_picking_locations(tmp_path, change):
    tool = SmartReferenceCopyTool()
    runtime, click = _panel(tool)
    source = ACTOR_OBJECT.copy()
    destination = {"id": "destination", "name": "Copy", "path": r"\Actor-Mixer Hierarchy\Copy",
                   "type": "Folder"}
    selected = [source]
    project = {"id": "P", "filePath": str(tmp_path / "a.wproj")}
    children = []
    events = []

    def build(roots, category, page):
        assert category == "actor"
        plan = _scan_plan(roots[0])
        plan.related_events = list(events)
        return plan

    def read(uri, args):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [dict(obj) for obj in selected]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [project.copy()]}
        if "id" in args["from"]:
            assert args["from"]["id"] == [source["id"].upper()]
            return {"return": [source.copy()]}
        if args.get("transform"):
            return {"return": list(children)}
        return {"return": [destination.copy()] if args["from"]["path"] == [destination["path"]] else []}

    def confirm(**kwargs):
        if change == "during_project":
            project["filePath"] = str(tmp_path / "copy" / "a.wproj")
        if change == "during_destination":
            destination["id"] = "other-folder"
        if change == "during_selection":
            selected[:] = [source]
        if change == "during_source":
            source["name"] = "renamed"
        if change == "during_links":
            events.append({"id": "extra", "path": r"\Events\new"})
        if change == "during_collision":
            children.append({"name": "New", "type": "ActorMixer", "id": "other"})
        return "cancel" if change == "cancel" else "confirm"

    tool.safe_call_waapi = read
    tool._build_scan_plan = Mock(side_effect=build)
    tool._execute_copy = Mock(return_value=[_copied_row()])
    runtime.dialog_manager.show_confirm_dialog = Mock(side_effect=confirm)
    if change != "missing_scan":
        scan = click(mode="scan")
        assert scan["ok"], scan
    if change != "same_source":
        selected[:] = [destination]
    if change == "selection":
        selected[:] = [dict(source, id="outside")]
    if change == "project_path":
        project["filePath"] = str(tmp_path / "copy" / "a.wproj")
    if change == "project_id":
        project["id"] = "other-project"

    request = dict(mode="apply", execute_copy=True, actor_parent_path=destination["path"],
                   search="SFX", replace="New")
    result = click(**request)
    valid = change in ("picked_destination", "same_source")
    assert result["ok"] is valid, result
    assert tool._execute_copy.call_count == int(valid)
    prompted = valid or change.startswith("during_") or change == "cancel"
    assert runtime.dialog_manager.show_confirm_dialog.call_count == int(prompted)
    if prompted:
        dialog = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs
        assert dialog["max_display"] == len(dialog["items"]) == 1
        assert dialog["items"][0].target_path == destination["path"] + r"\New"
    if valid:
        assert tool._build_scan_plan.call_count == 2
        fresh, params, _ = tool._execute_copy.call_args.args
        assert fresh.roots == [source]
        assert params.actor_parent_path == destination["path"]
        assert not click(**request)["ok"]  # a second copy always requires a fresh scan
        tool._execute_copy.assert_called_once()
