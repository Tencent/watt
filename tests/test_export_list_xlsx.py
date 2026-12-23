# -*- coding: utf-8 -*-
"""export_list xlsx save uses BaseTool / public table_export, not a private writer."""
import inspect
from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile

from watt.agent.artifacts import ArtifactManager
from watt.core.table_export import write_csv_file, write_xlsx_file
from watt.tools.base_tool import ToolContext
from watt.tools.export_list import tool as export_list_mod
from watt.tools.export_list.tool import ExportListTool


def _translator(key, *args):
    return key if not args else f"{key}:{args}"


def _tool_with_dialog(return_path, artifact_manager=None):
    tool = ExportListTool()
    manager = MagicMock()
    manager.interactive = True
    manager.show_save_file_dialog.return_value = return_path
    tool.set_context(ToolContext(
        translator=_translator,
        dialog_manager=manager,
        artifact_manager=artifact_manager,
        headless=True,
    ))
    return tool, manager


def _assert_xlsx_contains(path, *needles):
    with ZipFile(path) as workbook:
        names = set(workbook.namelist())
        assert "xl/worksheets/sheet1.xml" in names
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    for needle in needles:
        assert needle in sheet


def test_export_list_has_no_private_write_xlsx():
    assert not hasattr(ExportListTool, "_write_xlsx")
    source = inspect.getsource(export_list_mod)
    assert "_write_xlsx" not in source
    assert "show_xlsx_export_dialog" in inspect.getsource(ExportListTool._save_xlsx_dialog)


def test_write_xlsx_file_builds_sheet_without_excel(tmp_path):
    dest = tmp_path / "out.xlsx"
    write_xlsx_file(
        dest,
        ["Name", "Path"],
        [{"name": "Play_SFX", "path": "\\Events\\Play_SFX"}],
        lambda row: [row["name"], row["path"]],
    )
    assert dest.is_file()
    _assert_xlsx_contains(dest, "Play_SFX", "Name", "Path")


def test_write_csv_file_utf8_bom(tmp_path):
    dest = tmp_path / "out.csv"
    write_csv_file(dest, ["Name"], ["alpha"], lambda item: [item])
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = dest.read_text(encoding="utf-8-sig")
    assert "Name" in text
    assert "alpha" in text


def _name_cell(row):
    return [row["name"]]


def test_save_xlsx_dialog_delegates_to_show_xlsx_export_dialog():
    tool = ExportListTool()
    tool.set_context(ToolContext(translator=_translator, headless=True))
    tool.show_xlsx_export_dialog = MagicMock()
    rows = [{"name": "Play_SFX"}]
    headers = ["Name"]

    def saved(_path):
        return None

    def cancelled():
        return None

    tool._save_xlsx_dialog(
        data=rows,
        headers=headers,
        row_func=_name_cell,
        filename_base="EventList",
        on_saved=saved,
        on_cancelled=cancelled,
    )

    tool.show_xlsx_export_dialog.assert_called_once()
    kwargs = tool.show_xlsx_export_dialog.call_args.kwargs
    assert kwargs["title"] == "save_report"
    assert kwargs["default_filename"] == "EventList"
    assert kwargs["headers"] == headers
    assert kwargs["items"] == rows
    assert kwargs["row_func"] is _name_cell
    assert kwargs["on_saved"] is saved
    assert kwargs["on_cancelled"] is cancelled


def test_save_xlsx_dialog_uses_save_file_dialog_and_writes(tmp_path):
    dest = tmp_path / "EventList.xlsx"
    artifacts = MagicMock()
    tool, manager = _tool_with_dialog(str(dest), artifact_manager=artifacts)
    saved = []
    cancelled = []

    tool._save_xlsx_dialog(
        data=[{"name": "Play_SFX", "path": "\\Events\\Play_SFX"}],
        headers=["Name", "Path"],
        row_func=lambda row: [row["name"], row["path"]],
        filename_base="EventList",
        on_saved=saved.append,
        on_cancelled=lambda: cancelled.append(True),
    )

    manager.show_save_file_dialog.assert_called_once_with(
        "save_report",
        "EventList.xlsx",
        "Excel Files (*.xlsx)",
    )
    artifacts.make_path.assert_not_called()
    artifacts.add.assert_not_called()
    artifacts.write_xlsx.assert_not_called()
    assert saved == [str(dest)]
    assert cancelled == []
    assert dest.is_file()
    _assert_xlsx_contains(dest, "Play_SFX", "Name")


def test_save_xlsx_dialog_cancel_skips_write(tmp_path):
    tool, manager = _tool_with_dialog("")
    cancelled = []
    saved = []

    tool._save_xlsx_dialog(
        data=[{"name": "Play_SFX"}],
        headers=["Name"],
        row_func=_name_cell,
        filename_base="EventList",
        on_saved=saved.append,
        on_cancelled=lambda: cancelled.append(True),
    )

    manager.show_save_file_dialog.assert_called_once()
    assert cancelled == [True]
    assert saved == []
    assert list(tmp_path.iterdir()) == []


def test_save_xlsx_dialog_write_failure_calls_on_cancelled(tmp_path):
    tool, _manager = _tool_with_dialog(str(tmp_path))
    cancelled = []
    saved = []

    tool._save_xlsx_dialog(
        data=[{"name": "Play_SFX"}],
        headers=["Name"],
        row_func=_name_cell,
        filename_base="EventList",
        on_saved=saved.append,
        on_cancelled=lambda: cancelled.append(True),
    )

    assert cancelled == [True]
    assert saved == []


def test_save_xlsx_dialog_missing_picker_cancels():
    tool = ExportListTool()
    tool.set_context(ToolContext(translator=_translator, headless=True))
    cancelled = []

    tool._save_xlsx_dialog(
        data=[],
        headers=["Name"],
        row_func=lambda row: [row],
        filename_base="EventList",
        on_cancelled=lambda: cancelled.append(True),
    )

    assert cancelled == [True]


def test_show_xlsx_export_dialog_headless_writes_artifact(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    tool = ExportListTool()
    tool.set_context(ToolContext(
        translator=_translator,
        headless=True,
        artifact_manager=artifacts,
    ))
    saved = []

    tool.show_xlsx_export_dialog(
        title="save_report",
        default_filename="EventList",
        headers=["Name"],
        items=[{"name": "Play_SFX"}],
        row_func=_name_cell,
        on_saved=saved.append,
    )

    assert len(saved) == 1
    path = Path(saved[0])
    assert path.suffix == ".xlsx"
    assert path.parent == tmp_path
    assert path.is_file()
    _assert_xlsx_contains(path, "Play_SFX", "Name")
    listed = artifacts.to_list()
    assert listed[0]["type"] == "xlsx"
    assert listed[0]["format"] == "xlsx"
    assert listed[0]["path"] == str(path)


def test_save_xlsx_dialog_headless_uses_artifact_when_no_picker(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    tool = ExportListTool()
    tool.set_context(ToolContext(
        translator=_translator,
        headless=True,
        artifact_manager=artifacts,
    ))
    saved = []

    tool._save_xlsx_dialog(
        data=[{"name": "Play_SFX"}],
        headers=["Name"],
        row_func=_name_cell,
        filename_base="EventList",
        on_saved=saved.append,
    )

    assert saved
    _assert_xlsx_contains(saved[0], "Play_SFX")


def test_show_table_export_dialog_dispatches_xlsx():
    tool = ExportListTool()
    tool.set_context(ToolContext(translator=_translator, headless=True))
    tool.show_xlsx_export_dialog = MagicMock()
    tool.show_csv_export_dialog = MagicMock()
    kwargs = dict(
        title="save_report",
        default_filename="EventList",
        headers=["Name"],
        items=[{"name": "Play_SFX"}],
        row_func=_name_cell,
    )

    tool.show_table_export_dialog(**kwargs, format="xlsx")
    tool.show_xlsx_export_dialog.assert_called_once()
    tool.show_csv_export_dialog.assert_not_called()

    tool.show_xlsx_export_dialog.reset_mock()
    tool.show_table_export_dialog(**kwargs, format="csv")
    tool.show_csv_export_dialog.assert_called_once()
    tool.show_xlsx_export_dialog.assert_not_called()


def test_save_export_dialog_csv_path_unchanged():
    tool = ExportListTool()
    tool.export_format = "csv"
    tool.set_context(ToolContext(translator=_translator, headless=True))
    tool.show_csv_export_dialog = MagicMock()
    tool._save_xlsx_dialog = MagicMock()
    rows = [{"name": "Play_SFX"}]
    headers = ["Name"]

    tool._save_export_dialog(
        rows,
        headers,
        _name_cell,
        "EventList",
        lambda _msg: None,
    )

    tool._save_xlsx_dialog.assert_not_called()
    tool.show_csv_export_dialog.assert_called_once()
    kwargs = tool.show_csv_export_dialog.call_args.kwargs
    assert kwargs["title"] == "save_report"
    assert kwargs["default_filename"] == "EventList"
    assert kwargs["headers"] == headers
    assert kwargs["items"] == rows
    assert kwargs["row_func"] is _name_cell
    assert callable(kwargs["on_saved"])
    assert callable(kwargs["on_cancelled"])


def test_save_export_dialog_xlsx_does_not_call_csv():
    tool = ExportListTool()
    tool.export_format = "xlsx"
    tool.set_context(ToolContext(translator=_translator, headless=True))
    tool.show_csv_export_dialog = MagicMock()
    tool._save_xlsx_dialog = MagicMock()
    rows = [{"name": "Play_SFX"}]
    headers = ["Name"]

    tool._save_export_dialog(
        rows,
        headers,
        _name_cell,
        "SoundBankList",
        lambda _msg: None,
    )

    tool.show_csv_export_dialog.assert_not_called()
    tool._save_xlsx_dialog.assert_called_once()
    kwargs = tool._save_xlsx_dialog.call_args.kwargs
    assert kwargs["data"] == rows
    assert kwargs["headers"] == headers
    assert kwargs["row_func"] is _name_cell
    assert kwargs["filename_base"] == "SoundBankList"
    assert callable(kwargs["on_saved"])
    assert callable(kwargs["on_cancelled"])
