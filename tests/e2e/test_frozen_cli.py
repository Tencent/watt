# -*- coding: utf-8 -*-
"""Frozen WATT.exe subprocess smoke tests (Package E).

Opt-in marker: ``@pytest.mark.e2e``. Default pytest does not collect this
module; run ``pytest -m e2e`` after packing, or ``pytest tests/e2e``.

Cases use ``subprocess`` with PIPE (and one ``stdout=file`` redirect for R1).
Skipped when WATT.exe is missing — a PyInstaller build is not required for
the unit suite.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Sequence

import pytest

from watt.agent.errors import ExitCode

pytestmark = pytest.mark.e2e

# Onefile extract + doctor WAAPI wait. Keep bounded: a windowed EXE that opens
# GUI instead of CLI can spawn a process tree that never exits.
_PROCESS_TIMEOUT_SEC = 45
_KILL_WAIT_SEC = 8
_READ_ONLY_TOOL_ID = "check_loudness"


def _run_kwargs(stdout) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": stdout,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def _kill_process_tree(pid: int) -> None:
    """PyInstaller onefile + WebView can leave children holding stdio pipes."""
    if pid <= 0:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        return
    try:
        os.kill(pid, 9)
    except OSError:
        pass


def _run_frozen(
    exe: Path,
    args: Sequence[str],
    *,
    stdout=subprocess.PIPE,
    timeout: int = _PROCESS_TIMEOUT_SEC,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen([str(exe), *args], **_run_kwargs(stdout))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            out, err = proc.communicate(timeout=_KILL_WAIT_SEC)
        except subprocess.TimeoutExpired:
            _kill_process_tree(proc.pid)
            out, err = "", ""
        pytest.fail(
            f"{exe.name} {' '.join(args)} timed out after {timeout}s "
            "(PIPE/file stdout must keep a JSON envelope; hang/empty is R1). "
            f"stdout={out!r} stderr={err!r}"
        )
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _parse_json_envelope(text: str, *, source: str = "stdout") -> dict[str, Any]:
    blob = (text or "").strip()
    if not blob:
        pytest.fail(f"{source} was empty; expected a JSON envelope from WATT.exe")
    try:
        payload = json.loads(blob)
    except json.JSONDecodeError:
        start = blob.find("{")
        end = blob.rfind("}")
        if start < 0 or end <= start:
            pytest.fail(f"{source} is not valid JSON:\n{blob[:800]!r}")
        try:
            payload = json.loads(blob[start : end + 1])
        except json.JSONDecodeError as exc:
            pytest.fail(f"{source} is not valid JSON ({exc}):\n{blob[:800]!r}")
    if not isinstance(payload, dict):
        pytest.fail(f"{source} JSON must be an object, got {type(payload).__name__}")
    return payload


def _tools_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    tools = payload.get("tools")
    data = payload.get("data")
    if tools is None and isinstance(data, dict):
        tools = data.get("tools")
    assert isinstance(tools, list), f"tools list missing from payload keys {sorted(payload)}"
    assert tools, "tools list is empty"
    typed: list[dict[str, Any]] = []
    for item in tools:
        assert isinstance(item, dict), f"tool entry must be an object, got {item!r}"
        typed.append(item)
    return typed


def test_doctor_stdout_is_json_envelope(watt_exe: Path):
    result = _run_frozen(watt_exe, ["doctor"])
    payload = _parse_json_envelope(result.stdout)
    structured = any(
        key in payload for key in ("waapi_connected", "cli_version", "tools_ready", "tool_count")
    )
    assert payload.get("ok") is True or structured, payload
    if structured:
        if "waapi_connected" in payload:
            assert isinstance(payload["waapi_connected"], bool)
        if "tools_ready" in payload:
            assert isinstance(payload["tools_ready"], int)
            assert payload["tools_ready"] >= 0


def test_tools_list_json_includes_cli_supported(watt_exe: Path):
    result = _run_frozen(watt_exe, ["tools", "list"])
    assert result.returncode == int(ExitCode.SUCCESS), result.stderr
    payload = _parse_json_envelope(result.stdout)
    tools = _tools_list(payload)
    for item in tools:
        assert "cli_supported" in item, item
        assert isinstance(item["cli_supported"], bool)
    assert any(item["cli_supported"] is True for item in tools)


def test_unknown_command_is_param_error(watt_exe: Path):
    result = _run_frozen(watt_exe, ["nope"])
    assert result.returncode == int(ExitCode.PARAM_ERROR)
    payload = _parse_json_envelope(result.stdout)
    assert payload.get("ok") is False, payload
    error = payload.get("error")
    assert isinstance(error, dict), payload
    assert error.get("code") == "PARAM_ERROR"


def test_tools_list_file_redirect_is_json(watt_exe: Path, tmp_path: Path):
    """R1: redirected stdout must stay a pipe/file, not CONOUT$."""
    out_file = tmp_path / "tools_list.json"
    with out_file.open("w", encoding="utf-8", newline="\n") as handle:
        result = _run_frozen(watt_exe, ["tools", "list"], stdout=handle)
    assert result.returncode == int(ExitCode.SUCCESS), result.stderr
    text = out_file.read_text(encoding="utf-8")
    payload = _parse_json_envelope(text, source=str(out_file))
    tools = _tools_list(payload)
    assert any("cli_supported" in item for item in tools)


def test_tools_run_readonly_dry_run_json_envelope(watt_exe: Path):
    """Read-only dry-run (no --apply). WAAPI down → structured error, not a harness fail."""
    result = _run_frozen(watt_exe, ["tools", "run", _READ_ONLY_TOOL_ID])
    payload = _parse_json_envelope(result.stdout)
    assert "ok" in payload, payload
    if payload.get("ok") is True:
        assert result.returncode == int(ExitCode.SUCCESS)
        return
    error = payload.get("error")
    assert isinstance(error, dict), payload
    code = error.get("code")
    assert code, payload
    if code == "WAAPI_CONNECT_FAILED":
        assert result.returncode == int(ExitCode.WAAPI_CONNECT_FAILED)
        return
    assert isinstance(code, str)


def test_no_args_prints_overview_not_json(watt_exe: Path):
    """PIPE stdout must print the human overview and exit, never open the GUI."""
    result = _run_frozen(watt_exe, [])
    assert result.returncode == int(ExitCode.SUCCESS), result.stderr
    text = result.stdout or ""
    assert "doctor" in text
    assert "Loaded tools" in text
    assert "tools describe" in text
    stripped = text.strip()
    assert stripped
    with pytest.raises(json.JSONDecodeError):
        json.loads(stripped)
