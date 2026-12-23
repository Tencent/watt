"""Check whether a local Authoring session might be using the target work units."""
import json
import os
from pathlib import Path
import re
import subprocess
from xml.etree import ElementTree as ET


_WINDOWS_SESSIONS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$editors = @(Get-Process | Where-Object { $_.ProcessName -in @('Wwise', 'WwiseCLI', 'WwiseConsole') })
$commands = @{}
if ($editors | Where-Object { !$_.MainWindowTitle }) {
    $filter = "Name='Wwise.exe' OR Name='WwiseCLI.exe' OR Name='WwiseConsole.exe'"
    Get-CimInstance Win32_Process -Filter $filter | ForEach-Object {
        $commands[[int]$_.ProcessId] = $_.CommandLine
    }
}
$sessions = @($editors | ForEach-Object {
    $title = $_.MainWindowTitle
    $cmd = if ($title) { '' } else { $commands[$_.Id] }
    [pscustomobject]@{ pid=$_.Id; name=$_.ProcessName; title=$title; command=$cmd }
})
ConvertTo-Json -InputObject $sessions -Compress
"""


def _windows_sessions():
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SESSIONS],
        capture_output=True, check=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    sessions = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(sessions, list) or any(
        not isinstance(s, dict)
        or type(s.get("pid")) is not int or s["pid"] <= 0
        or not isinstance(s.get("name"), str) or not s["name"]
        or not isinstance(s.get("title"), str)
        or (s.get("command") is not None and not isinstance(s["command"], str))
        for s in sessions
    ):
        raise ValueError("Invalid local Wwise process list. Cannot verify that the project is closed.")
    return sessions


def _command_args(command):
    """Use the platform's own quoting rules for a headless session's project path."""
    import ctypes
    from ctypes import wintypes

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    parse = shell.CommandLineToArgvW
    parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    count = ctypes.c_int()
    argv = parse(command, ctypes.byref(count))
    if not argv:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return argv[1:count.value]
    finally:
        free(argv)


def _check_windows_sessions(project, sessions):
    # All .wproj files in one directory can reference the same WWUs.
    names = {p.name.casefold() for p in project.parent.glob("*.wproj")}
    names.add(project.name.casefold())
    for session in sessions:
        title = (session["title"] or "").strip()
        match = re.match(r"^(.+\.wproj)\s+-\s+(?:\[[^\]]+\]\s+-\s+)*Wwise\b", title, re.IGNORECASE)
        if match:
            if Path(match[1]).name.casefold() not in names:
                continue
            raise ValueError(f"Close Wwise before editing {project}. Open project window: {title}")
        # Newer GUI titles omit .wproj and mark unsaved changes with a trailing *.
        # Compare both file stems and stored project names, including sibling projects.
        modern = re.fullmatch(r"([^*\\/:<>?\"|]+?)\*? - Wwise (20\d{2}\.\d+\.\d+)", title)
        if modern and session["name"].casefold() == "wwise":
            aliases = names | {Path(name).stem for name in names}
            try:
                for file in project.parent.glob("*.wproj"):
                    node = ET.parse(file).find("ProjectInfo/Project")
                    if node is None or not node.get("Name"):
                        raise ValueError("Missing Wwise project name")
                    aliases.add(node.get("Name").casefold())
            except (ET.ParseError, OSError, ValueError) as exc:
                raise ValueError(f"Cannot identify projects sharing work units with {project}") from exc
            if modern[1].casefold() not in aliases:
                continue
            raise ValueError(f"Close Wwise before editing {project}. Open project window: {title}")
        command = session.get("command") or ""
        if command:
            args = _command_args(command)
            headless = session["name"].casefold() in {"wwisecli", "wwiseconsole"} or any(
                arg.casefold() == "-callfromwrapperapp" for arg in args
            )
            projects = [Path(arg) for arg in args if arg.casefold().endswith(".wproj")]
            if headless and len(projects) == 1 and projects[0].is_absolute():
                if projects[0].resolve().parent != project.parent:
                    continue
                raise ValueError(f"Close Wwise before editing {project}. Open project: {projects[0]}")
        raise ValueError(f"Cannot identify the open project of {session['name']} (PID {session['pid']}). "
                         "Close that Authoring session before editing WWUs.")


def ensure_project_closed(project):
    """Refuse offline writes when a local editor could own this project."""
    project = Path(project).resolve()
    try:
        if os.name == "nt":
            _check_windows_sessions(project, _windows_sessions())
        else:
            result = subprocess.run(["ps", "-A", "-o", "comm="], capture_output=True, text=True,
                                    check=True, timeout=10)
            if any(Path(line.strip()).stem.casefold() in {"wwise", "wwisecli", "wwiseconsole"}
                   for line in result.stdout.splitlines()):
                raise ValueError("Close local Wwise sessions before offline WWU writes on this platform.")
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(f"Cannot check local Wwise sessions before editing {project}: {exc}") from exc
