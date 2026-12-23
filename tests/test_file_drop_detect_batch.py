# -*- coding: utf-8 -*-
"""Stream B: file_drop_detect batch result dialog (no silent p4 delete)."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.core.bnk_unpack import engine
from watt.tools.file_drop_detect import depot
from watt.tools.file_drop_detect.tool import FileDropDetectTool
from watt.webui.page_adapter import apply_params_to_tool
from .test_cli_depot_where import _row

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _no_real_p4(monkeypatch):
    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: pytest.fail("Unexpected P4 command"))


class _BatchWidget:
    current_mode = "batch"

    def __init__(self, text: str):
        self._text = text

    def get_batch_raw_text(self) -> str:
        return self._text


def _batch_tool(text: str) -> FileDropDetectTool:
    tool = FileDropDetectTool()
    tool._param_widget = _BatchWidget(text)
    tool._build_p4_local_mapping = lambda *a, **k: {}
    return tool


def test_both_cleanup_prompts_include_targets_beyond_the_summary_limit():
    from watt.tools.base_tool import ToolContext
    from watt.webui.dialogs import WebDialogManager

    manager = WebDialogManager(SimpleNamespace())
    manager._ask = MagicMock(return_value="close")
    tool = FileDropDetectTool()
    tool.set_context(ToolContext(headless=True, dialog_manager=manager))
    paths = [f"C:/Audio/{i}.wem" for i in range(31)]
    rows = [dict(path=p, local_path=p, status="unreferenced", platform="Windows", language="SFX",
                 reason="", cleanup_verified=True, file_digest="verified") for p in paths]
    target = SimpleNamespace(client="Audio", port="p4:1666", depot="//depot/30.wem")
    rows[-1].update(path=target.depot, p4=target)
    tool._show_batch_result_dialog([], rows, [], len(rows), None)
    tool._show_trash_result_dialog(len(rows), 0, 0, paths, rows[-1:], None)

    for call, action in zip(manager._ask.call_args_list, ["trash", "p4_delete"], strict=True):
        payload = call.args[0]
        assert action in {button["key"] for button in payload["buttons"]}
        assert payload["paged_report"] and len(payload["items"]) == len(paths)
        label = payload["items"][-1]["label"]
        assert target.depot in label and paths[-1] in label


def test_execute_batch_shows_result_dialog_not_silent_p4_delete(tmp_path):
    (tmp_path / "SoundbanksInfo.xml").write_text(
        """<SoundBanksInfo><StreamedFiles><File Id="111"/><File Id="222"/></StreamedFiles>
        <SoundBanks><SoundBank Id="44" Name="Init">
        <ReferencedStreamedFiles><File Id="111"/></ReferencedStreamedFiles>
        </SoundBank></SoundBanks></SoundBanksInfo>""", encoding="utf-8")
    tool = _batch_tool(f"{tmp_path / '111.wem'}\n{tmp_path / '222.wem'}")
    order = []
    dialogs = []
    p4_calls = []
    collect_calls = []

    def capture_output(*args, **kwargs):
        order.append("output")

    def capture_dialog(*args, **kwargs):
        order.append("dialog")
        dialogs.append(args)

    tool._output_batch_results = capture_output
    tool._show_batch_result_dialog = capture_dialog
    tool._p4_mark_for_delete = lambda *a, **k: p4_calls.append(a)
    tool._move_batch_wems_to_trash = lambda *a, **k: collect_calls.append(a)

    result = tool.execute(object())
    assert result.success
    assert [row["status"] for row in result.items] == ["referenced", "unreferenced"]
    assert order == ["output", "dialog"]
    assert p4_calls == []
    assert collect_calls == []

    referenced, unreferenced, not_in_xml, total, _page = dialogs[0]
    assert total == 2
    assert [item["wem_id"] for item in referenced] == ["111"]
    assert [item["wem_id"] for item in unreferenced] == ["222"]
    assert not_in_xml == []


def test_execute_batch_empty_input_skips_dialog_and_p4():
    tool = FileDropDetectTool()
    tool._param_widget = _BatchWidget("  \n")
    called = []
    tool._show_batch_result_dialog = lambda *a, **k: called.append("dialog")
    tool._p4_mark_for_delete = lambda *a, **k: called.append("p4")

    assert not tool.execute(object()).success
    assert called == []


def test_parse_wem_paths_splits_lines_and_keeps_platform_copies():
    tool = FileDropDetectTool()
    entries = tool._parse_wem_paths(
        "C:/a/111.wem\n\\\\server\\b\\111.wem\nC:/c/222.wem\n\nignored.txt"
    )
    assert [item["wem_id"] for item in entries] == ["111", "222"]
    assert entries[0]["all_paths"] == ["C:/a/111.wem", r"\\server\b\111.wem"]


def test_batch_ui_shows_textarea_and_loaded_count():
    html = (_ROOT / "tools" / "file_drop_detect" / "ui" / "index.html").read_text(
        encoding="utf-8"
    )
    assert 'id="drop-batch"' in html
    assert 'data-param="batch_text"' in html
    assert 'id="drop-batch-count"' in html


def test_shell_batch_import_reads_txt_csv_and_keeps_single_file_filter():
    js = (_ROOT / "webui" / "static" / "shell.js").read_text(encoding="utf-8")
    assert "Text Files (*.txt;*.csv)" in js
    assert "Wwise Files (*.wem;*.bnk)" in js
    assert "read_text_file" in js
    assert "file_drop_detect_batch_imported" in js
    assert "file_drop_detect_batch_count" in js


def _unused(folder, language="SFX"):
    folder.mkdir(parents=True)
    file = (folder if language == "SFX" else folder / language) / "11.wem"
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(b"original")
    xml = folder / "SoundbanksInfo.xml"
    xml.write_text(f"""<SoundBanksInfo Platform="{folder.name}">
        <StreamedFiles><File Id="11" Language="{language}">
        <ShortName>Footstep.wav</ShortName><Path>cache/11.wem</Path></File></StreamedFiles>
        <SoundBanks><SoundBank Id="7" Language="{language}" Name="Old"></SoundBank></SoundBanks>
        </SoundBanksInfo>""", encoding="utf-8")
    return file, xml


def _web_tool(**params):
    tool = FileDropDetectTool()
    apply_params_to_tool(tool, params)
    tool.show_confirm_dialog = MagicMock()
    tool._execute_fix_task = lambda run, page: run()
    return tool


def _workspace(root, monkeypatch, records):
    """Keep real P4 argument building, tagged parsing and binding checks."""
    state = SimpleNamespace(exe=str(root / "p4.exe"), port="ssl:proxy:1666", client="work",
                            root=root, server="main:1666", records=records, calls=[],
                            receipt="... depotFile {depot}\n... action delete\n")

    def run(cmd, *, is_cancelled, **kwargs):
        assert not is_cancelled()
        state.calls.append(cmd)
        assert cmd[0] == state.exe
        if cmd[1:] == ["set", "-q", "P4PORT"]:
            text = f"P4PORT={state.port}"
        elif cmd[-1] == "info":
            text = (f"... clientName {state.client}\n... clientRoot {state.root}\n"
                    f"... serverAddress {state.server}\n")
        else:
            assert cmd[1:6] == ["-p", state.port, "-c", state.client, "-ztag"]
            if cmd[6] == "where":
                text = state.records(cmd[7:])
            else:
                assert cmd[6:8] == ["delete", "-k"]
                text = state.receipt.format(depot=cmd[8])
        return subprocess.CompletedProcess(cmd, 0, text, "")

    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: state.exe)
    monkeypatch.setattr(engine, "_run_cancellable_process", run)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("Unbound process"))
    return state


def test_gui_uses_same_bank_mapping_and_ignores_hidden_wem_filters(tmp_path, monkeypatch):
    from watt.tools import bank_media

    project = tmp_path / "Game.wproj"
    bank = tmp_path / "Game.bnk"
    project.touch()
    bank.touch()
    options = {"file_path": str(bank), "project_file": str(project), "platform": "Android_High"}
    tool = _web_tool(language="English(US)", **options)
    assert tool.build_params_from_gui()["tool_params"] == {"mode": "single", **options}
    plan = {"coverage": [], "bank_name": "Game", "summary": {}, "issues": [], "read_only": True}
    mapper = MagicMock(return_value=plan)
    monkeypatch.setattr(bank_media, "map_bank_media", mapper)
    tool._inspect_dropped_bank = MagicMock()
    tool.safe_call_waapi = MagicMock(side_effect=AssertionError("Unexpected WAAPI operation"))
    page = object()
    assert tool.execute(page).plan == plan
    assert mapper.call_args.args == (str(project), str(bank), "Android_High")
    tool._inspect_dropped_bank.assert_called_once_with(str(bank), page)
    html = (_ROOT / "tools/file_drop_detect/ui/index.html").read_text(encoding="utf-8")
    for name in ("project_file", "platform", "language", "soundbanks_info"):
        assert f'data-param="{name}"' in html


def test_mod_copy_can_be_inspected_only_with_explicit_manifest_and_same_platform(tmp_path):
    _, xml = _unused(tmp_path / "WwiseAudio" / "Android")
    copy = tmp_path / "Mod/Escape/Audio/WwiseAudio/Android/11.wem"
    copy.parent.mkdir(parents=True)
    copy.write_bytes(b"mod")
    values = {"mode": "batch", "batch_text": str(copy), "soundbanks_info": str(xml)}
    blocked = _web_tool(**values).execute(object()).items[0]
    assert blocked["status"] == "conflict" and not blocked["cleanup_verified"]
    tool = _web_tool(platform="Android", project_file="ignore.wproj", **values)
    assert "project_file" not in tool.build_params_from_gui()["tool_params"]
    row = tool.execute(object()).items[0]
    assert row["status"] == "unreferenced" and row["name"] == "Footstep.wav"
    assert row["local_paths"] == [str(copy)] and not row["cleanup_verified"]
    assert "trash" not in {b["key"] for b in tool.show_confirm_dialog.call_args.kwargs["buttons"]}
    other = _web_tool(platform="Android_High", **values).execute(object()).items[0]
    assert other["status"] == "conflict" and not other["cleanup_verified"]


def test_batch_does_not_inherit_stale_single_file_when_text_is_empty():
    tool = _web_tool(mode="batch", file_path="11.wem", batch_text="")
    assert not tool.execute(object()).success
    tool.show_confirm_dialog.assert_not_called()


@pytest.mark.parametrize("change", ["file", "manifest", "missing", "malformed"])
def test_gui_rechecks_after_confirmation_before_moving_file(tmp_path, monkeypatch, change):
    file, xml = _unused(tmp_path / "iOS_Low", language="English(US)")
    tool = _web_tool(mode="batch", batch_text=str(file))
    trash = MagicMock()
    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=trash))
    tool._p4_mark_for_delete = MagicMock()
    row = tool.execute(object()).items[0]
    assert row["cleanup_verified"] and row["file_digest"]
    dialog = tool.show_confirm_dialog.call_args.kwargs
    assert "trash" in {b["key"] for b in dialog["buttons"]}
    trash.assert_not_called()
    if change == "file":
        file.write_bytes(b"replaced")
    elif change == "manifest":
        xml.write_text(xml.read_text(encoding="utf-8").replace(
            "</SoundBank>", '<ReferencedStreamedFiles><File Id="11"/></ReferencedStreamedFiles></SoundBank>'),
            encoding="utf-8")
    elif change == "missing":
        xml.rename(xml.with_name("missing.xml"))
    else:
        xml.write_text("<bad", encoding="utf-8")
    with pytest.raises(RuntimeError):
        dialog["on_result"]("trash")
    trash.assert_not_called()
    assert file.exists()
    assert "p4_delete" not in {b["key"] for b in tool.show_confirm_dialog.call_args.kwargs["buttons"]}
    tool._p4_mark_for_delete.assert_not_called()


def test_cancellation_during_manifest_recheck_never_moves_the_file(tmp_path, monkeypatch):
    from watt.tools.file_drop_detect import tool as module

    file, _ = _unused(tmp_path / "Android")
    tool = _web_tool(mode="batch", batch_text=str(file))
    trash = MagicMock()
    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=trash))
    tool.execute(object())
    version = module.manifest_version

    def recheck(path):
        tool.is_cancelled = lambda: True
        return version(path)

    monkeypatch.setattr(module, "manifest_version", recheck)
    with pytest.raises(InterruptedError):
        tool.show_confirm_dialog.call_args.kwargs["on_result"]("trash")
    trash.assert_not_called()
    assert file.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drive letter")
def test_local_cleanup_preserves_p4_binding_across_drive_letter_case(tmp_path, monkeypatch):
    file, _ = _unused(tmp_path / "Android")
    depot_path = "//depot/Android/11.wem"
    _workspace(tmp_path, monkeypatch, lambda _: _row(tmp_path, depot_path, "Android/11.wem"))
    path = str(file).replace(file.drive, file.drive.swapcase(), 1)
    _, targets = depot.cleanup_targets([{"local_path": path}], lambda: False)
    assert targets[Path(path)].depot == depot_path


@pytest.mark.parametrize("change", ["", "recreated", "changed_xml", "remap", "cancel", "error_reply", "no_reply"])
def test_only_verified_exact_local_files_move_and_p4_requires_another_confirmation(tmp_path, monkeypatch, change):
    file, xml = _unused(tmp_path / "Android")
    unknown = file.with_name("33.wem")
    unknown.touch()
    copy = file.parent / "SFX" / "11.wem"
    copy.parent.mkdir()
    copy.touch()
    tool = _web_tool(mode="batch", batch_text=f"{unknown}\n{file}\n{copy}")
    trash = MagicMock(side_effect=lambda p: Path(p).rename(tmp_path / "trashed"))
    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=trash))
    original = "//depot/Android/11.wem"
    p4 = _workspace(tmp_path, monkeypatch, lambda _: _row(tmp_path, original, "Android/11.wem"))
    rows = tool.execute(object()).items
    assert not p4.calls  # Local inspection is offline.
    assert [row["path"] for row in rows if row["cleanup_verified"]] == [str(file)]
    tool.show_confirm_dialog.call_args.kwargs["on_result"]("trash")
    trash.assert_called_once_with(str(file))
    assert copy.exists() and unknown.exists()
    assert [c[7:] for c in p4.calls if "where" in c] == [["//work/Android/11.wem"], [original]]
    assert original in tool.show_confirm_dialog.call_args.kwargs["items"][0]
    assert not any("delete" in c for c in p4.calls)
    if change == "recreated":
        file.touch()
    elif change == "changed_xml":
        xml.write_text("<bad", encoding="utf-8")
    elif change == "remap":
        p4.records = lambda _: _row(tmp_path, "//other/11.wem", "Android/11.wem")
    elif change == "error_reply":
        p4.receipt += "... code error\n"
    elif change == "no_reply":
        p4.receipt = ""
    confirm = tool.show_confirm_dialog.call_args.kwargs["on_result"]
    if change == "cancel":
        tool.is_cancelled = lambda: True
        with pytest.raises(InterruptedError):
            confirm("p4_delete")
    elif change:
        with pytest.raises(RuntimeError):
            confirm("p4_delete")
    else:
        confirm("p4_delete")
    deletes = [c for c in p4.calls if "delete" in c]
    # An uncertain write fails the task without retrying the command.
    assert deletes == ([] if change not in ("", "error_reply", "no_reply") else [
        [p4.exe, "-p", p4.port, "-c", "work", "-ztag", "delete", "-k", original]])


@pytest.mark.parametrize("failure", ["uninstalled", "ambiguous", "no_forward", "unsafe_depot"])
def test_local_recycling_does_not_authorize_an_unverified_p4_delete(tmp_path, monkeypatch, failure):
    file, _ = _unused(tmp_path / "Android")
    tool = _web_tool(mode="batch", batch_text=str(file))

    def move(path):
        return Path(path).rename(tmp_path / "trashed")

    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=move))
    original = "//depot/Android/11.wem"
    row = _row(tmp_path, original, "Android/11.wem")
    p4 = _workspace(tmp_path, monkeypatch, lambda _: row)
    if failure == "uninstalled":
        def missing():
            raise engine.P4CommandError("P4 not installed")
        monkeypatch.setattr(depot, "resolve_p4_executable", missing)
    elif failure == "ambiguous":
        p4.records = lambda _: row + row.replace("//depot/", "//other/")
    elif failure == "no_forward":
        p4.records = lambda batch: "" if original in batch else row
    elif failure == "unsafe_depot":
        p4.records = lambda _: row.replace("//depot/", "//depot/.../")
    assert tool.execute(object()).success
    tool.show_confirm_dialog.call_args.kwargs["on_result"]("trash")
    assert not file.exists()
    assert "p4_delete" not in {b["key"] for b in tool.show_confirm_dialog.call_args.kwargs["buttons"]}
    assert not any("delete" in c for c in p4.calls)


@pytest.mark.parametrize("alter", [
    ('Id="7"', ''), ('Name="Old"', ''), ('<ShortName>Footstep.wav</ShortName>', ''),
    ('<Path>cache/11.wem</Path>', ''), (' Language="SFX"', ''),
    ('</StreamedFiles>', '<File Id="11" Language="SFX"/></StreamedFiles>'),
])
def test_incomplete_or_ambiguous_metadata_never_offers_cleanup(tmp_path, alter):
    file, xml = _unused(tmp_path / "Windows")
    xml.write_text(xml.read_text(encoding="utf-8").replace(*alter), encoding="utf-8")
    tool = _web_tool(mode="batch", batch_text=str(file))
    assert not tool.execute(object()).items[0]["cleanup_verified"]
    assert "trash" not in {b["key"] for b in tool.show_confirm_dialog.call_args.kwargs["buttons"]}
    tool._move_batch_wems_to_trash = MagicMock()
    tool.show_confirm_dialog.call_args.kwargs["on_result"]("trash")
    tool._move_batch_wems_to_trash.assert_not_called()


def test_depot_mapping_is_exact_non_ambiguous_and_preserves_platform(tmp_path, monkeypatch):
    file, _ = _unused(tmp_path / "Android")
    wrong_tier, _ = _unused(tmp_path / "Other" / "Android")
    duplicate, _ = _unused(tmp_path / "Third" / "Android")
    path = "//depot/Audio/Android/11.wem"
    tier = "//depot/Audio/Android_High/11.wem"
    unknown = "//depot/Audio/Android/99.wem"
    merged = "//depot/Other/Android/11.wem"
    overlap = "//depot/Third/Android/11.wem"
    response = "".join(_row(tmp_path, depot_path, local.relative_to(tmp_path).as_posix()) for depot_path, local in [
        (path, file), (tier, wrong_tier), (merged, duplicate), (merged, duplicate), (overlap, duplicate)])
    p4 = _workspace(tmp_path, monkeypatch, lambda _: response)
    tool = _web_tool(mode="batch", batch_text="\n".join([path, tier, unknown, merged, overlap]))
    rows = {item["path"]: item for item in tool.execute(object()).items}
    assert rows[path]["cleanup_verified"] and rows[path]["local_paths"] == [str(file)]
    assert rows[tier]["status"] == "conflict" and not rows[tier]["cleanup_verified"]
    for missing in (unknown, merged, overlap):
        assert rows[missing]["status"] == "unknown" and not rows[missing]["local_paths"]
    assert [c[7:] for c in p4.calls if "where" in c] == [[path, tier, merged, overlap, unknown]]


@pytest.mark.parametrize("stage", ["trash", "p4_delete"])
@pytest.mark.parametrize("change", ["", "exe", "port", "client", "root", "server", "remap", "ambiguous"])
def test_panel_cleanup_rechecks_exact_p4_binding_at_both_confirmations(tmp_path, monkeypatch, stage, change):
    from .test_panel_actions import _panel, _execute

    file, _ = _unused(tmp_path / "Android")
    original = "//depot/Audio/Android/11.wem"
    forward = _row(tmp_path, original, "Android/11.wem")
    p4 = _workspace(tmp_path, monkeypatch, lambda _: forward)
    trash = MagicMock(side_effect=lambda p: Path(p).rename(tmp_path / "trashed"))
    monkeypatch.setitem(sys.modules, "send2trash", SimpleNamespace(send2trash=trash))
    tool = FileDropDetectTool()
    request = {"mode": "batch", "batch_text": original}
    runtime = _panel(tool, request)

    def confirm(**options):
        buttons = {b["key"] for b in options["buttons"]}
        action = next((a for a in ("trash", "p4_delete") if a in buttons), "close")
        if action != "close":
            assert not any("delete" in c for c in p4.calls)
        if action == stage and change:
            if change == "remap":
                p4.records = lambda _: forward.replace("//depot/", "//other/")
            elif change == "ambiguous":
                p4.records = lambda _: forward * 2
            else:
                setattr(p4, change, {"root": tmp_path.parent, "exe": str(tmp_path / "other/p4.exe"),
                                     "client": "other"}.get(change, "other:1666"))
        options["on_result"](action)

    tool.show_confirm_dialog = confirm
    record = _execute(runtime, tool, request)
    assert record["status"] == ("failed" if change else "success")
    moved = not change or stage == "p4_delete"
    assert trash.call_count == int(moved)
    assert file.exists() == (not moved)
    assert [c[8:] for c in p4.calls if "delete" in c] == ([] if change else [[original]])
