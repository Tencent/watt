# -*- coding: utf-8 -*-
"""Selectable fix flow: checkbox rows in the fix/export prompt only apply
to the checked rows (volume fader reset + smart review suite)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.smart_review_suite.tool import ReviewIssue, SmartReviewSuiteTool
from watt.tools.utils import ToolResult
from watt.webui.dialogs import WebDialogManager


# --- check_volume selection filtering ---------------------------------------


def _volume_items(*ids):
    return [
        {"obj": {"id": f"{{{i}}}", "name": f"Obj{i}", "type": "Sound", "path": f"\\A\\O{i}"}, "volume": -3.5}
        for i in ids
    ]


def test_selected_ids_from_behavior_normalizes():
    behavior = {"selected_ids": ["{a}", " {b} "]}
    assert CheckVolumeTool._selected_ids_from_behavior(behavior) == {"{a}", "{b}"}
    with pytest.raises(ValueError, match="duplicate"):
        CheckVolumeTool._selected_ids_from_behavior({"selected_ids": [" {b} ", "{b}"]})
    assert CheckVolumeTool._selected_ids_from_behavior({}) is None
    with pytest.raises(ValueError, match="selected_ids"):
        CheckVolumeTool._selected_ids_from_behavior({"selected_ids": "oops"})


def _patch_volume_run_stubs(monkeypatch, tool, items):
    monkeypatch.setattr(tool, "_scan_volumes", lambda objects, page: (items, [], "Volume"))
    monkeypatch.setattr(tool, "_display_results", lambda *a, **k: None)
    monkeypatch.setattr(tool, "log", lambda *a, **k: None)
    monkeypatch.setattr(
        CheckVolumeTool, "t",
        lambda self, key, *a: key + (" " + " ".join(str(x) for x in a) if a else ""),
    )


def test_run_core_filters_reset_to_selected_ids(monkeypatch):
    tool = CheckVolumeTool()
    items = _volume_items(1, 2, 3)
    _patch_volume_run_stubs(monkeypatch, tool, items)
    applied = {}

    def fake_apply(to_reset, prop, page):
        applied["rows"] = to_reset
        return len(to_reset), 0

    monkeypatch.setattr(tool, "_apply_volume_reset", fake_apply)

    result = tool._run_core([], apply_fix=True, selected_ids={"{1}", "{3}"})

    assert [row["obj"]["id"] for row in applied["rows"]] == ["{1}", "{3}"]
    assert "check_volume_reset_complete 2 2" in result.message


def test_run_core_none_selection_resets_all(monkeypatch):
    tool = CheckVolumeTool()
    items = _volume_items(1, 2)
    _patch_volume_run_stubs(monkeypatch, tool, items)
    monkeypatch.setattr(tool, "_apply_volume_reset", lambda rows, prop, page: (len(rows), 0))

    result = tool._run_core([], apply_fix=True, selected_ids=None)
    assert "check_volume_reset_complete 2 2" in result.message


def test_run_core_empty_selection_writes_nothing(monkeypatch):
    tool = CheckVolumeTool()
    items = _volume_items(1)
    _patch_volume_run_stubs(monkeypatch, tool, items)
    monkeypatch.setattr(
        tool, "_apply_volume_reset",
        lambda *a: pytest.fail("must not reset when nothing is checked"),
    )
    result = tool._run_core([], apply_fix=True, selected_ids=set())
    assert result.can_fix is False


def test_volume_result_marks_selectable_with_id_func():
    tool = CheckVolumeTool()
    result = tool._volume_result("msg", _volume_items(7), can_fix=True)
    assert result.selectable is True
    assert result.id_func(result.items[0]) == "{7}"
    dry = tool._volume_result("msg", _volume_items(7), can_fix=False)
    assert dry.selectable is False


# --- smart_review_suite row ids + selection filtering ------------------------


def _issue(obj_id, prop, fixable=True, rule="音量"):
    return ReviewIssue(
        rule=rule,
        severity="Warning",
        fixable=fixable,
        obj={"id": obj_id, "name": f"N{obj_id}", "type": "Sound"},
        path="\\A",
        current="Volume=-3",
        expected="Volume=0",
        details="",
        fix_property=prop,
        fix_value=0,
    )


def test_issue_row_id_distinguishes_properties_on_same_object():
    volume = _issue("{a}", "Volume")
    streaming = _issue("{a}", "IsStreamingEnabled")
    assert SmartReviewSuiteTool._issue_row_id(volume) != SmartReviewSuiteTool._issue_row_id(streaming)
    assert SmartReviewSuiteTool._issue_row_id(volume) == "{a}|Volume"


def test_filter_issues_by_selection():
    issues = [_issue("{a}", "Volume"), _issue("{b}", "Volume"), _issue("{a}", "IsStreamingEnabled")]
    picked = SmartReviewSuiteTool._filter_issues_by_selection(issues, ["{a}|Volume"])
    assert picked == [issues[0]]
    assert SmartReviewSuiteTool._filter_issues_by_selection(issues, None) == issues
    assert SmartReviewSuiteTool._filter_issues_by_selection(issues, []) == []


def test_execute_fix_only_applies_checked_rows(monkeypatch):
    tool = SmartReviewSuiteTool()
    issues = [_issue("{a}", "Volume"), _issue("{b}", "Volume")]
    calls = []
    monkeypatch.setattr(tool, "call_waapi", lambda uri, args: calls.append(args))
    monkeypatch.setattr(tool, "log", lambda *a, **k: None)
    monkeypatch.setattr(tool, "begin_undo_group", lambda *a, **k: None)
    monkeypatch.setattr(tool, "show_confirm_dialog", lambda **k: None)
    monkeypatch.setattr(tool, "update_progress", lambda *a, **k: None)

    tool._execute_fix(issues, None, selected_ids=["{b}|Volume"])

    assert len(calls) == 1
    assert calls[0]["object"] == "{b}"


# --- WebDialogManager selectable payload -------------------------------------


def test_format_selectable_items_builds_rows():
    manager = WebDialogManager.__new__(WebDialogManager)
    items = [{"vid": 1}, {"vid": 2}, {"vid": 3}]
    rows = manager._format_selectable_items(
        items,
        lambda item: f"row {item['vid']}",
        lambda item: item["vid"],
        lambda item: item["vid"] == 2,
    )
    assert rows == [
        {"id": "1", "label": "row 1", "disabled": False},
        {"id": "2", "label": "row 2", "disabled": True},
        {"id": "3", "label": "row 3", "disabled": False},
    ]


def test_format_selectable_items_falls_back_to_row_index():
    manager = WebDialogManager.__new__(WebDialogManager)
    rows = manager._format_selectable_items(["x"], None, None)
    assert rows[0]["id"] == "row-0"
    assert rows[0]["label"] == "x"


def test_show_fix_or_export_dialog_selectable_returns_dict(monkeypatch):
    manager = WebDialogManager.__new__(WebDialogManager)
    captured = {}

    def fake_ask(payload, default="cancel"):
        captured["payload"] = payload
        return {"choice": "fix", "selected_ids": ["1"]}

    monkeypatch.setattr(manager, "_ask", fake_ask)
    manager._runtime = SimpleRuntime()
    result = manager.show_fix_or_export_dialog(
        title="t",
        items=[{"vid": 1}],
        item_formatter=lambda item: str(item["vid"]),
        selectable=True,
        item_id=lambda item: item["vid"],
    )
    assert result == {"choice": "fix", "selected_ids": ["1"]}
    assert captured["payload"]["selectable"] is True
    assert captured["payload"]["items"][0]["id"] == "1"


def test_show_fix_or_export_dialog_legacy_returns_str(monkeypatch):
    manager = WebDialogManager.__new__(WebDialogManager)
    monkeypatch.setattr(manager, "_ask", lambda payload, default="cancel": "fix")
    manager._runtime = SimpleRuntime()
    result = manager.show_fix_or_export_dialog(title="t", items=["a"])
    assert result == "fix"


class SimpleRuntime:
    def translate(self, key, *args):
        return key

    def is_cancelled(self):
        return False

    def show_dialog(self, payload):
        return None


# --- base_tool dispatch of dict choices --------------------------------------


class _ConcreteTool(__import__("watt.tools.base_tool", fromlist=["BaseTool"]).BaseTool):
    """Minimal concrete BaseTool for dispatch tests."""

    tool_id = "_selectable_stub"

    def execute(self, page):
        return None


def _new_stub_tool():
    return _ConcreteTool.__new__(_ConcreteTool)


def test_base_tool_dispatches_selected_ids_to_on_fix(monkeypatch):
    from watt.tools.base_tool import BaseTool

    tool = _new_stub_tool()
    context = MagicMock()
    context.headless = True
    context.dialog_manager.show_fix_or_export_dialog.return_value = {
        "choice": "fix",
        "selected_ids": ["{a}|Volume"],
    }
    tool._context = context
    monkeypatch.setattr(BaseTool, "t", lambda self, key, *a: key)
    monkeypatch.setattr(tool, "_execute_fix_task", lambda cb, page: cb())

    got = {}
    tool.show_fix_or_export_dialog(
        title="t",
        content="c",
        items=[1],
        on_fix=lambda selected_ids=None: got.setdefault("ids", selected_ids),
        selectable=True,
        item_id=lambda item: str(item),
    )
    assert got["ids"] == ["{a}|Volume"]
    kwargs = context.dialog_manager.show_fix_or_export_dialog.call_args.kwargs
    assert kwargs["selectable"] is True


def test_base_tool_legacy_str_choice_keeps_zero_arg_callback(monkeypatch):
    from watt.tools.base_tool import BaseTool

    tool = _new_stub_tool()
    context = MagicMock()
    context.headless = True
    context.dialog_manager.show_fix_or_export_dialog.return_value = "fix"
    tool._context = context
    monkeypatch.setattr(BaseTool, "t", lambda self, key, *a: key)
    monkeypatch.setattr(tool, "_execute_fix_task", lambda cb, page: cb())

    called = []
    tool.show_fix_or_export_dialog(title="t", content="c", on_fix=lambda: called.append(1))
    assert called == [1]
    kwargs = context.dialog_manager.show_fix_or_export_dialog.call_args.kwargs
    assert "selectable" not in kwargs


# --- runtime _offer_fix_or_export selection plumbing -------------------------


def _runtime_for_offer(monkeypatch):
    from watt.webui.runtime import WebRuntime

    runtime = WebRuntime()
    runtime._window = object()
    manager = MagicMock()
    manager.interactive = True
    runtime.dialog_manager = manager
    monkeypatch.setattr(runtime, "translate", lambda key, *a: key)
    monkeypatch.setattr(runtime, "_tool_display_name", lambda tool, tid: tid)
    monkeypatch.setattr(runtime, "is_cancelled", lambda: False)
    runtime._cancel = False
    return runtime, manager


def test_offer_fix_passes_selected_ids_into_rerun(monkeypatch):
    runtime, manager = _runtime_for_offer(monkeypatch)
    manager.show_fix_or_export_dialog.return_value = {"choice": "fix", "selected_ids": ["{1}"]}
    items = _volume_items(1, 2)
    result = ToolResult(
        success=True,
        message="m",
        items=items,
        headers=["Name"],
        can_fix=True,
        selectable=True,
        id_func=lambda item: item["obj"]["id"],
    )
    rerun = {}
    monkeypatch.setattr(
        runtime, "_rerun_with_apply",
        lambda tool, params, page, selected_ids=None: rerun.setdefault("ids", selected_ids),
    )
    runtime._offer_fix_or_export(MagicMock(tool_id="check_volume"), result, {"behavior": {}}, None)
    assert rerun["ids"] == ["{1}"]
    kwargs = manager.show_fix_or_export_dialog.call_args.kwargs
    assert kwargs["selectable"] is True


def test_offer_fix_empty_selection_aborts(monkeypatch):
    runtime, manager = _runtime_for_offer(monkeypatch)
    manager.show_fix_or_export_dialog.return_value = {"choice": "fix", "selected_ids": []}
    result = ToolResult(
        success=True,
        message="m",
        items=_volume_items(1),
        headers=["Name"],
        can_fix=True,
        selectable=True,
        id_func=lambda item: item["obj"]["id"],
    )
    monkeypatch.setattr(
        runtime, "_rerun_with_apply",
        lambda *a, **k: pytest.fail("empty selection must not rerun"),
    )
    runtime._offer_fix_or_export(MagicMock(tool_id="check_volume"), result, {}, None)


def test_offer_export_filters_to_checked_items(monkeypatch):
    runtime, manager = _runtime_for_offer(monkeypatch)
    manager.show_fix_or_export_dialog.return_value = {"choice": "export", "selected_ids": ["{2}"]}
    items = _volume_items(1, 2, 3)
    result = ToolResult(
        success=True,
        message="m",
        items=items,
        headers=["Name"],
        can_fix=True,
        selectable=True,
        id_func=lambda item: item["obj"]["id"],
    )
    runtime._offer_fix_or_export(MagicMock(tool_id="check_volume"), result, {}, None)
    export_kwargs = manager.show_csv_export_dialog.call_args.kwargs
    assert [item["obj"]["id"] for item in export_kwargs["items"]] == ["{2}"]


def test_rerun_with_apply_embeds_selected_ids():
    from watt.webui.runtime import WebRuntime

    runtime = WebRuntime.__new__(WebRuntime)
    tool = MagicMock()
    captured = {}
    tool.run.side_effect = lambda params, context: captured.setdefault("params", params)
    runtime.auto_fix = False
    runtime.context = MagicMock()
    runtime.push_log = lambda *a: None
    runtime.is_cancelled = lambda: False
    runtime._render_tool_result = lambda *a: None
    runtime._gui_permission_policy = lambda write: None

    runtime._rerun_with_apply(tool, {"behavior": {}}, None, selected_ids=["{9}"])

    behavior = captured["params"]["behavior"]
    assert behavior["apply_fix"] is True
    assert behavior["selected_ids"] == ["{9}"]
