# -*- coding: utf-8 -*-
"""Frozen EXE GUI/CLI dispatch without starting WebView."""

import json
import io
import sys

import pytest

from watt.agent.cli import (
    GUI_FLAG,
    apply_run_options,
    attach_console_for_cli,
    build_parser,
    main as cli_main,
    resolve_startup_mode,
)
from watt.agent import cli as cli_mod
from watt.agent.errors import ExitCode
from watt.version import VERSION


class _FakeKernel32:
    """Stand-in for ctypes.windll.kernel32 so tests never spawn a console."""

    def __init__(self, *, handle, file_type, attach_ok=False):
        self.handle = handle
        self.file_type = file_type
        self.attach_ok = attach_ok
        self.attach_calls = 0
        self.alloc_calls = 0

    def GetStdHandle(self, _std):
        return self.handle

    def GetFileType(self, _handle):
        return self.file_type

    def AttachConsole(self, _pid):
        self.attach_calls += 1
        return 1 if self.attach_ok else 0

    def AllocConsole(self):
        self.alloc_calls += 1
        return 1


def _patch_frozen_windows(monkeypatch, kernel32):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(cli_mod.os, "name", "nt")
    monkeypatch.setattr(cli_mod, "_kernel32", lambda: kernel32)


def test_resolve_startup_mode_gui_paths():
    assert resolve_startup_mode([GUI_FLAG]) == "gui"


def test_resolve_startup_mode_empty_argv_is_cli_when_not_desktop():
    assert resolve_startup_mode([]) == "cli"
    assert resolve_startup_mode(["gui"]) == "cli"
    assert resolve_startup_mode(["web"]) == "cli"
    assert resolve_startup_mode(["webui"]) == "cli"


def test_resolve_startup_mode_desktop_empty_is_gui(monkeypatch):
    fake = _FakeKernel32(handle=0, file_type=0)
    _patch_frozen_windows(monkeypatch, fake)
    assert resolve_startup_mode([]) == "gui"


def test_resolve_startup_mode_frozen_pipe_empty_is_cli(monkeypatch):
    fake = _FakeKernel32(handle=88, file_type=cli_mod._FILE_TYPE_PIPE)
    _patch_frozen_windows(monkeypatch, fake)
    assert resolve_startup_mode([]) == "cli"


def test_resolve_startup_mode_cli_paths():
    assert resolve_startup_mode(["doctor"]) == "cli"
    assert resolve_startup_mode(["tools", "list"]) == "cli"
    assert resolve_startup_mode(["--help"]) == "cli"
    assert resolve_startup_mode(["help"]) == "cli"
    assert resolve_startup_mode(["nope"]) == "cli"
    assert resolve_startup_mode([GUI_FLAG, "doctor"]) == "cli"


def test_frozen_entry_loads_waapi_from_bundle_instead_of_temp_parent(tmp_path):
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    bundle = tmp_path / "_MEI"
    bundle.mkdir()
    entry = bundle / "app_main.py"
    entry.write_bytes((root / "app_main.py").read_bytes())
    (tmp_path / "waapi.py").write_text('raise ImportError("temp module imported")')
    script = """
import runpy, sys
sys.frozen = True
sys._MEIPASS = sys.argv[2]
runpy.run_path(sys.argv[1])
from watt.core.wapi.connection_manager import WapiConnectionManager
"""
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", script, str(entry), str(bundle)],
                   cwd=root, check=True, timeout=15)


def test_app_main_cli_does_not_start_gui(monkeypatch):
    import watt.app_main as app_main

    calls = []
    monkeypatch.setattr(app_main.sys, "argv", ["WATT.exe", "tools", "list"])
    monkeypatch.setattr(app_main, "_run_cli", lambda argv: calls.append(list(argv)) or 0)
    monkeypatch.setattr(app_main, "_run_gui", lambda: (_ for _ in ()).throw(AssertionError("GUI started")))
    assert app_main.main() == 0
    assert calls == [["tools", "list"]]


def test_app_main_double_click_starts_gui(monkeypatch):
    import watt.app_main as app_main

    monkeypatch.setattr(cli_mod, "is_desktop_launch", lambda: True)
    monkeypatch.setattr(app_main.sys, "argv", ["WATT.exe"])
    monkeypatch.setattr(app_main, "_run_cli", lambda argv: (_ for _ in ()).throw(AssertionError("CLI started")))
    monkeypatch.setattr(app_main, "_run_gui", lambda: "GUI")
    assert app_main.main() == "GUI"


def test_app_main_empty_argv_runs_cli_overview(monkeypatch):
    import watt.app_main as app_main

    calls = []
    monkeypatch.setattr(cli_mod, "is_desktop_launch", lambda: False)
    monkeypatch.setattr(app_main.sys, "argv", ["WATT.exe"])
    monkeypatch.setattr(app_main, "_run_cli", lambda argv: calls.append(list(argv)) or 0)
    monkeypatch.setattr(app_main, "_run_gui", lambda: (_ for _ in ()).throw(AssertionError("GUI started")))
    assert app_main.main() == 0
    assert calls == [[]]


def test_app_main_gui_flag_strips_token(monkeypatch):
    import watt.app_main as app_main

    monkeypatch.setattr(app_main.sys, "argv", ["WATT.exe", GUI_FLAG])
    monkeypatch.setattr(app_main, "_run_cli", lambda argv: (_ for _ in ()).throw(AssertionError("CLI started")))
    monkeypatch.setattr(app_main, "_run_gui", lambda: "GUI")
    assert app_main.main() == "GUI"
    assert app_main.sys.argv == ["WATT.exe"]


@pytest.mark.parametrize("token", ["gui", "web", "webui"])
def test_app_main_legacy_aliases_do_not_start_gui(monkeypatch, token):
    import watt.app_main as app_main

    calls = []
    monkeypatch.setattr(app_main.sys, "argv", ["WATT.exe", token])
    monkeypatch.setattr(app_main, "_run_cli", lambda argv: calls.append(list(argv)) or 0)
    monkeypatch.setattr(app_main, "_run_gui", lambda: (_ for _ in ()).throw(AssertionError("GUI started")))
    assert app_main.main() == 0
    assert calls == [[token]]


def test_attach_console_skipped_when_not_frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    attach_console_for_cli()


@pytest.mark.parametrize(
    "file_type",
    [cli_mod._FILE_TYPE_PIPE, cli_mod._FILE_TYPE_DISK, cli_mod._FILE_TYPE_CHAR],
)
def test_attach_console_preserves_valid_stdout_when_frozen(monkeypatch, file_type):
    fake = _FakeKernel32(handle=42, file_type=file_type)
    _patch_frozen_windows(monkeypatch, fake)
    original = {
        "stdout": sys.stdout,
        "stderr": sys.stderr,
        "stdin": sys.stdin,
        "__stdout__": sys.__stdout__,
        "__stderr__": sys.__stderr__,
        "__stdin__": sys.__stdin__,
    }

    attach_console_for_cli()

    assert sys.stdout is original["stdout"]
    assert sys.stderr is original["stderr"]
    assert sys.stdin is original["stdin"]
    assert sys.__stdout__ is original["__stdout__"]
    assert sys.__stderr__ is original["__stderr__"]
    assert sys.__stdin__ is original["__stdin__"]
    assert fake.attach_calls == 0
    assert fake.alloc_calls == 0


def test_attach_console_does_not_hijack_pipe_when_python_stdout_is_none(monkeypatch):
    fake = _FakeKernel32(handle=88, file_type=cli_mod._FILE_TYPE_PIPE)
    _patch_frozen_windows(monkeypatch, fake)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "__stdout__", None)
    bound = []
    monkeypatch.setattr(cli_mod, "_open_console_streams", lambda: bound.append("con") or (io.StringIO(), io.StringIO()))

    attach_console_for_cli()

    assert sys.stdout is None
    assert sys.__stdout__ is None
    assert fake.attach_calls == 0
    assert fake.alloc_calls == 0
    assert bound == []


def test_attach_console_binds_conout_when_frozen_and_stdout_invalid(monkeypatch):
    fake = _FakeKernel32(handle=0, file_type=0, attach_ok=False)
    _patch_frozen_windows(monkeypatch, fake)
    conout = io.StringIO()
    conin = io.StringIO()
    monkeypatch.setattr(cli_mod, "_open_console_streams", lambda: (conout, conin))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sys, "__stdout__", None)
    monkeypatch.setattr(sys, "__stderr__", None)
    monkeypatch.setattr(sys, "__stdin__", None)

    attach_console_for_cli()

    assert sys.stdout is conout
    assert sys.__stdout__ is conout
    assert sys.stderr is conout
    assert sys.__stderr__ is conout
    assert sys.stdin is conin
    assert sys.__stdin__ is conin
    assert fake.attach_calls == 1
    assert fake.alloc_calls == 1


def test_apply_flag_unlocks_write_policy():
    parser = build_parser()
    args = parser.parse_args(["tools", "run", "check_volume", "--apply"])
    policy, params, apply_fix = apply_run_options(args, {})
    assert args.apply is True
    assert apply_fix is True
    assert policy.allow_write is True
    assert policy.allow_filesystem is True
    assert policy.yes is True
    assert policy.dry_run is False
    assert params["behavior"]["apply_fix"] is True
    assert params["behavior"]["dry_run"] is False


def test_apply_flag_overrides_json_dry_run():
    parser = build_parser()
    args = parser.parse_args(["tools", "run", "add_note", "--apply"])
    policy, params, apply_fix = apply_run_options(
        args,
        {"behavior": {"apply_fix": False, "dry_run": True}},
    )
    assert apply_fix is True
    assert policy.dry_run is False
    assert params["behavior"]["apply_fix"] is True


def test_legacy_flags_still_unlock_without_apply():
    parser = build_parser()
    args = parser.parse_args(
        ["tools", "run", "add_note", "--allow-write", "--yes", "--no-dry-run"]
    )
    policy, params, apply_fix = apply_run_options(
        args,
        {"behavior": {"apply_fix": True}},
    )
    assert args.apply is False
    assert params["behavior"]["apply_fix"] is True
    assert apply_fix is True
    assert policy.allow_write is True
    assert policy.allow_filesystem is False
    assert policy.yes is True
    assert policy.dry_run is False


def test_default_run_stays_dry_run():
    parser = build_parser()
    args = parser.parse_args(["tools", "run", "check_volume"])
    policy, _params, apply_fix = apply_run_options(args, {})
    assert apply_fix is False
    assert policy.dry_run is True
    assert policy.allow_write is False
    assert policy.yes is False


def test_unknown_command_emits_json_param_error(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    with pytest.raises(SystemExit) as excinfo:
        cli_main(["not-a-command"])
    assert excinfo.value.code == int(ExitCode.PARAM_ERROR)
    payload = json.loads(buf.getvalue())
    assert payload["ok"] is False
    assert payload["error"]["code"] == "PARAM_ERROR"
    assert payload["error"]["hint"]
    assert "usage" in payload
    assert payload["exit_code"] == int(ExitCode.PARAM_ERROR)


def test_keyboard_interrupt_from_run_emits_cancelled_envelope(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)

    def raise_interrupt(_args):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_mod, "_run", raise_interrupt)
    code = cli_main(["doctor"])
    assert code == int(ExitCode.CANCELLED)
    payload = json.loads(buf.getvalue())
    assert payload["ok"] is False
    assert payload["error"]["code"] == "CANCELLED"
    assert payload["error"]["recoverable"] is True
    assert payload["exit_code"] == int(ExitCode.CANCELLED)


def test_json_flag_accepted_before_and_after_command(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    seen = []

    def fake_run(args):
        seen.append(getattr(args, "json", None))
        return 0, {"ok": True, "message": "ok"}

    monkeypatch.setattr(cli_mod, "_run", fake_run)
    assert cli_main(["doctor", "--json"]) == 0
    payload = json.loads(buf.getvalue())
    assert payload["ok"] is True
    assert payload["exit_code"] == 0
    buf.seek(0)
    buf.truncate(0)
    assert cli_main(["--json", "doctor"]) == 0
    assert cli_main(["tools", "list", "--json"]) == 0
    assert seen == [True, True, True]


def test_emit_json_survives_gbk_console_checkmark(monkeypatch):
    """Windows cp936 cannot encode U+2713 (✓) used by find_bank messages."""

    class _GbkWriter:
        encoding = "gbk"

        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, text):
            self.buffer.write(str(text).encode("gbk", errors="strict"))

        def flush(self):
            pass

        def reconfigure(self, **_kwargs):
            raise OSError("encoding locked")

    stream = _GbkWriter()
    monkeypatch.setattr(sys, "__stdout__", stream)
    cli_mod.emit_json({"ok": True, "message": "✓ 找到 1 个匹配对象:"})
    raw = stream.buffer.getvalue()
    assert raw
    assert "找到".encode("utf-8") in raw


def test_write_stream_survives_gbk_stderr_checkmark():
    class _GbkWriter:
        encoding = "gbk"

        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, text):
            self.buffer.write(str(text).encode("gbk", errors="strict"))

        def flush(self):
            pass

    stream = _GbkWriter()
    cli_mod._write_stream(stream, "✓ 完成\n")
    assert stream.buffer.getvalue()
    assert "完成".encode("utf-8") in stream.buffer.getvalue()


def test_parser_default_waapi_timeout_is_20():
    from watt.agent.runtime import DEFAULT_CONNECT_TIMEOUT

    parser = build_parser()
    doctor = parser.parse_args(["doctor"])
    run = parser.parse_args(["tools", "run", "find_bank"])
    assert doctor.timeout == DEFAULT_CONNECT_TIMEOUT == 20
    assert run.timeout == 20


_SAMPLE_OVERVIEW_TOOLS = [
    {
        "tool_id": "check_loudness",
        "display_name": "Check Loudness",
        "category": "smart_detect",
        "cli_supported": True,
        "read_only": True,
        "mutates_project": False,
        "can_fix": False,
    },
    {
        "tool_id": "sound_position_preview",
        "display_name": "Sound Position Preview",
        "category": "find_test",
        "cli_supported": False,
        "read_only": True,
        "mutates_project": False,
        "can_fix": False,
    },
]


def test_cli_main_no_args_prints_overview(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    monkeypatch.setattr(cli_mod, "_load_overview_catalog", lambda: (_SAMPLE_OVERVIEW_TOOLS, ""))
    code = cli_main([])
    text = buf.getvalue()
    assert code == int(ExitCode.SUCCESS)
    assert VERSION in text
    assert "doctor" in text
    assert "tools describe" in text
    assert GUI_FLAG in text
    assert "check_loudness" in text
    assert "Loaded tools" in text
    stripped = text.strip()
    assert not stripped.startswith("{")
    with pytest.raises(json.JSONDecodeError):
        json.loads(stripped)


def test_cli_main_help_matches_no_args_overview(monkeypatch):
    monkeypatch.setattr(cli_mod, "_load_overview_catalog", lambda: (_SAMPLE_OVERVIEW_TOOLS, ""))
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    cli_main([])
    no_args = buf.getvalue()
    buf.seek(0)
    buf.truncate(0)
    cli_main(["--help"])
    assert buf.getvalue() == no_args


def test_cli_main_json_only_emits_overview_payload(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    monkeypatch.setattr(cli_mod, "_load_overview_catalog", lambda: (_SAMPLE_OVERVIEW_TOOLS, ""))
    code = cli_main(["--json"])
    payload = json.loads(buf.getvalue())
    assert code == int(ExitCode.SUCCESS)
    assert payload["ok"] is True
    assert payload["command"] == "help"
    assert payload["cli_version"] == VERSION
    assert payload["gui_flag"] == GUI_FLAG
    ids = {item["tool_id"] for item in payload["tools"]}
    assert "check_loudness" in ids


def test_cli_main_version_prints_version(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    code = cli_main(["--version"])
    assert code == int(ExitCode.SUCCESS)
    assert buf.getvalue().strip() == VERSION


def test_cli_main_gui_with_extra_args_is_param_error(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    code = cli_main([GUI_FLAG, "doctor"])
    assert code == int(ExitCode.PARAM_ERROR)
    payload = json.loads(buf.getvalue())
    assert payload["ok"] is False
    assert payload["error"]["code"] == "PARAM_ERROR"
    assert "alone" in payload["error"]["message"]


def test_cli_main_overview_survives_catalog_failure(monkeypatch):
    buf = io.StringIO()
    monkeypatch.setattr(sys, "__stdout__", buf)
    monkeypatch.setattr(cli_mod, "_load_overview_catalog", lambda: ([], "catalog failed"))
    code = cli_main([])
    assert code == int(ExitCode.SUCCESS)
    assert "unavailable" in buf.getvalue()


@pytest.mark.parametrize("failure", ["broken", "partial", "flush"])
def test_lost_stdout_never_returns_success_or_retries_the_command(monkeypatch, failure):
    stderr = io.StringIO()
    calls = []
    writes = []

    class Writer:
        def write(self, data):
            writes.append(data)
            if failure == "broken":
                raise BrokenPipeError()
            return len(data) - int(failure == "partial")

        def flush(self):
            if failure == "flush":
                raise OSError("flush failed")

    def run(*_args, **_kwargs):
        calls.append("run")
        return 0, {"ok": True}

    monkeypatch.setattr(sys, "__stdout__", Writer())
    monkeypatch.setattr(sys, "stderr", stderr)
    monkeypatch.setattr(cli_mod, "_run", run)
    assert cli_mod.main(["tools", "list"]) == int(cli_mod.ExitCode.INTERNAL_ERROR)
    assert "verify" in stderr.getvalue().lower()
    assert calls == ["run"] and len(writes) == 1


def test_stream_without_a_binary_buffer_can_still_emit_valid_json(monkeypatch):
    class Limited(io.StringIO):
        encoding = "gbk"

        def write(self, text):
            text.encode(self.encoding)
            return super().write(text)

    stream = Limited()
    monkeypatch.setattr(sys, "__stdout__", stream)
    cli_mod.emit_json({"message": "✓ 定位"})
    assert json.loads(stream.getvalue()) == {"message": "✓ 定位"}
