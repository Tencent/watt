from pathlib import Path
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest

from watt.agent.artifacts import ArtifactManager
from watt.agent.dialogs import HeadlessDialogManager
from watt.tools.base_tool import ToolContext
from watt.tools.export_list.tool import ExportListTool
from watt.webui.dialogs import WebDialogManager


def _manager_with_ask(return_value):
    mgr = WebDialogManager(runtime=MagicMock())
    mgr._ask = MagicMock(return_value=return_value)
    return mgr


def test_show_save_file_dialog_uses_existing_type():
    mgr = _manager_with_ask(r"C:\out\EventList.xlsx")
    path = mgr.show_save_file_dialog("Save Excel", "EventList.xlsx", "Excel Files (*.xlsx)")
    assert path == r"C:\out\EventList.xlsx"
    payload, default = mgr._ask.call_args[0]
    assert default == ""
    assert payload["type"] == "save_file"
    assert payload["title"] == "Save Excel"
    assert payload["filename"] == "EventList.xlsx"
    assert payload["file_types"] == "Excel Files (*.xlsx)"


def test_show_save_file_dialog_cancel_is_empty():
    mgr = _manager_with_ask("")
    assert mgr.show_save_file_dialog("Save", "a.csv", "CSV Files (*.csv)") == ""


def test_csv_export_reuses_save_file_dialog_and_writes(tmp_path):
    dest = tmp_path / "Report.csv"
    mgr = _manager_with_ask(str(dest))
    saved = []
    mgr.show_csv_export_dialog(
        title="Export",
        default_filename="Report",
        headers=["Name", "Path"],
        items=["alpha"],
        row_func=lambda item: [item, "\\Events"],
        on_saved=saved.append,
    )
    payload, default = mgr._ask.call_args[0]
    assert default == ""
    assert payload["type"] == "save_file"
    assert payload["title"] == "Export"
    assert payload["filename"] == "Report.csv"
    assert payload["file_types"] == "CSV Files (*.csv)"
    assert saved == [str(dest)]
    text = dest.read_text(encoding="utf-8-sig")
    assert "Name,Path" in text.replace(" ", "")
    assert "alpha" in text
    raw = dest.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")


def test_csv_export_cancelled_skips_write(tmp_path):
    mgr = _manager_with_ask("")
    cancelled = []
    saved = []
    mgr.show_csv_export_dialog(
        title="Export",
        default_filename="Report",
        headers=["Name"],
        items=["x"],
        row_func=lambda item: [item],
        on_saved=saved.append,
        on_cancelled=lambda: cancelled.append(True),
    )
    assert cancelled == [True]
    assert saved == []
    assert list(tmp_path.iterdir()) == []


def test_csv_export_write_failure_is_not_a_cancellation(tmp_path):
    mgr = _manager_with_ask(str(tmp_path))
    cancelled = MagicMock()
    with pytest.raises(OSError):
        mgr.show_csv_export_dialog(headers=["Name"], items=["x"], on_cancelled=cancelled)
    cancelled.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("existing", [False, True])
def test_csv_export_bad_row_never_publishes_partial_data(tmp_path, existing):
    dest = tmp_path / "Report.csv"
    if existing:
        dest.write_bytes(b"previous")
    mgr = _manager_with_ask(str(dest))
    saved, cancelled = MagicMock(), MagicMock()

    def row(item):
        if item == 2:
            raise ValueError("bad row")
        return [item]

    with pytest.raises(ValueError, match="bad row"):
        mgr.show_csv_export_dialog(headers=["Name"], items=[1, 2], row_func=row,
                                   on_saved=saved, on_cancelled=cancelled)
    assert list(tmp_path.iterdir()) == ([dest] if existing else [])
    if existing:
        assert dest.read_bytes() == b"previous"
    saved.assert_not_called()
    cancelled.assert_not_called()


def test_headless_show_save_file_dialog_uses_artifact_path(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(artifacts)
    path = mgr.show_save_file_dialog("Save Excel", "EventList.xlsx", "Excel Files (*.xlsx)")
    assert path
    resolved = Path(path)
    assert resolved.suffix == ".xlsx"
    assert resolved.parent == tmp_path
    assert resolved.name.startswith("EventList_")


def test_headless_show_save_file_dialog_infers_suffix_from_file_types(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(artifacts)
    path = mgr.show_save_file_dialog("Save", "EventList", "Excel Files (*.xlsx)")
    assert Path(path).suffix == ".xlsx"


def test_headless_show_xlsx_export_dialog_writes_artifact(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    mgr = HeadlessDialogManager()
    mgr.set_artifact_manager(artifacts)
    saved = []
    mgr.show_xlsx_export_dialog(
        title="Export",
        default_filename="EventList",
        headers=["Name"],
        items=[{"name": "Play_SFX"}],
        row_func=lambda row: [row["name"]],
        on_saved=saved.append,
    )
    assert len(saved) == 1
    path = Path(saved[0])
    assert path.is_file()
    with ZipFile(path) as workbook:
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Play_SFX" in sheet
    listed = artifacts.to_list()
    assert listed[0]["type"] == "xlsx"
    assert listed[0]["format"] == "xlsx"


def test_base_tool_show_save_file_dialog_headless_uses_artifact(tmp_path):
    artifacts = ArtifactManager(tmp_path)
    tool = ExportListTool()
    tool.set_context(ToolContext(
        translator=lambda key, *args: key,
        headless=True,
        artifact_manager=artifacts,
    ))
    path = tool.show_save_file_dialog("Save", "Report.xlsx", "Excel Files (*.xlsx)")
    resolved = Path(path)
    assert resolved.suffix == ".xlsx"
    assert resolved.parent == tmp_path


def test_base_tool_xlsx_export_uses_web_save_file_dialog(tmp_path):
    dest = tmp_path / "EventList.xlsx"
    mgr = _manager_with_ask(str(dest))
    tool = ExportListTool()
    tool.set_context(ToolContext(
        translator=lambda key, *args: key,
        dialog_manager=mgr,
        headless=True,
    ))
    saved = []
    tool.show_xlsx_export_dialog(
        title="Save Excel",
        default_filename="EventList",
        headers=["Name"],
        items=[{"name": "Play_SFX"}],
        row_func=lambda row: [row["name"]],
        on_saved=saved.append,
    )
    payload, default = mgr._ask.call_args[0]
    assert default == ""
    assert payload["type"] == "save_file"
    assert payload["filename"] == "EventList.xlsx"
    assert payload["file_types"] == "Excel Files (*.xlsx)"
    assert saved == [str(dest)]
    assert dest.is_file()
    with ZipFile(dest) as workbook:
        sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "Play_SFX" in sheet
