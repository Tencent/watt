"""The confirmed action must describe the preview users actually saw."""
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.tools.live_approval import LiveApproval, StalePreview
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.webui.page_adapter import WebPage
from .test_gui_run_pilot import _runtime_stub


@pytest.mark.parametrize("change", ["project", "selection", "old_value", "invalid_pick", "unchanged"])
def test_web_confirmation_checks_identity_and_values_before_mutation(tmp_path, change):
    runtime = _runtime_stub()
    runtime._window = object()
    tool = CheckVolumeTool()
    tool.set_context(runtime.context)
    selected = {"id": "A", "name": "S", "path": "\\S", "type": "Sound"}
    project = {"id": "project", "filePath": str(tmp_path / "test.wproj")}
    values = {"A": -1, "B": -1}
    writes = []

    def read(uri, args, **kw):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [selected.copy()]}
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [project.copy()]}
        return {"return": [dict(selected, **{"@Volume": values[selected["id"]]})]}

    def write(uri, args, **kw):
        writes.append(args["object"])
        values[args["object"]] = 0
        return {}

    def confirm(**kw):
        if change == "project":
            project["filePath"] = str(tmp_path / "other" / "test.wproj")
        elif change == "selection":
            selected["id"] = "B"
        elif change == "old_value":
            values["A"] = -4
        return {"choice": "fix", "selected_ids": ["B" if change == "invalid_pick" else "A"]}

    tool.safe_call_waapi = read
    tool.call_waapi = write
    tool.begin_undo_group = Mock(return_value=None)
    tool.log = tool.update_progress = lambda *a: None
    tool._resolve_target_objects = lambda target: [selected.copy()]
    runtime.dialog_manager = SimpleNamespace(interactive=True, show_fix_or_export_dialog=Mock(side_effect=confirm))
    runtime._execute_worker(tool, WebPage(runtime), "check_volume",
                            {"tool_params": {"check_children": False}})
    runtime.dialog_manager.show_fix_or_export_dialog.assert_called_once()
    ok = change == "unchanged"
    assert writes == (["A"] if ok else [])
    assert tool.begin_undo_group.call_count == int(ok)
    assert [p["ok"] for k, p in runtime.events if k == "tool_done"] == [ok]
    assert tool._live_approval is None


@pytest.mark.parametrize("change", ["params", "content", "extra", "picked"])
def test_confirmed_file_approval_covers_bytes_and_options(tmp_path, change):
    wav = tmp_path / "source.wav"
    wav.write_bytes(b"1111")
    info = wav.stat()
    tool = SimpleNamespace(tool_id="scan_unreferenced", is_cancelled=lambda: False,
                           safe_call_waapi=lambda *a: {"return": [{"id": "P", "filePath": str(tmp_path / "A.wproj")}]})
    params = {"tool_params": {"mode": "left"}, "behavior": {}}
    approval = LiveApproval(tool, params)
    approval.check(["a"], [wav])
    approval.confirm(params, set())
    data = ["a"]
    if change == "content":
        wav.write_bytes(b"2222")
        os.utime(wav, ns=(info.st_atime_ns, info.st_mtime_ns))
    elif change == "extra":
        data.append("b")
    elif change == "params":
        params["tool_params"]["mode"] = "right"
    else:
        params["behavior"]["selected_ids"] = ["other"]
    with pytest.raises(StalePreview):
        approval.check(data, [wav])
    assert not approval.verified
