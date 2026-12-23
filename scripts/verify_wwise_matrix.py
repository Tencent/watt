"""Shared helpers for isolated Wwise Authoring verification on Windows.

Requires psutil and local Wwise Authoring installs. Callers supply their own
project copies. No installer or release step.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
PORTS = {2017: 19181, 2018: 19185, 2019: 19182, 2021: 19186, 2022: 19183, 2023: 19187,
         2024: 19184, 2025: 19188, 2026: 19189}
ACTOR = "Actor-Mixer Hierarchy"
FIXTURE_PROJECT = "WATT_Validation.wproj"


def actor_folder(year):
    """Where Authoring saves the original Actor-Mixer units after migration."""
    return "Containers" if year >= 2025 else ACTOR


def saved_actor_layout(project):
    """Folder and XML object name in a saved fixture, independent of WATT's registry."""
    schema = int(ET.parse(project).getroot().get("SchemaVersion"))
    return ("Containers", "PropertyContainer") if schema >= 133 else (ACTOR, "ActorMixer")


def migrated_unit(relative, year):
    path = Path(relative)
    require(path.parts and path.parts[0] == ACTOR and ".." not in path.parts, "Expected a fixture Actor-Mixer unit")
    return Path(actor_folder(year), *path.parts[1:])


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def hashes(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.suffix.lower() in (".wwu", ".wproj", ".wav") and p.is_file()}


def installations(base, year):
    """Map full build numbers to their launcher, including incomplete installs."""
    entries = {}
    for root in base.glob(f"Wwise{year}.*"):
        version = root.name[5:]
        if not root.is_dir() or not re.fullmatch(r"[0-9]{4}(?:\.[0-9]+){3}", version):
            continue
        binary = root / "Authoring/x64/Release/bin"
        # WwiseConsole appeared in 2019.2, alongside a deprecated WwiseCLI wrapper.
        launcher = binary / "WwiseConsole.exe"
        if year <= 2019 and not launcher.is_file():
            launcher = binary / "WwiseCLI.exe"
        entries[version] = launcher.resolve() if launcher.is_file() else None
    return dict(sorted(entries.items(), key=lambda item: tuple(map(int, item[0].split(".")))))


def authoring(base, year):
    """Select only the newest build for callers that need one server."""
    return next((exe for exe in reversed(installations(base, year).values()) if exe), None)


def server_command(exe, project, year, *, port=None, wamp_port=0):
    port = str(PORTS[year] if port is None else port)
    if year < 2020 and exe.name != "WwiseConsole.exe":
        # The legacy SDK's -Save allows migration of a disposable fixture.
        migrate = ["-Save", "-WaapiAllowedAddr", "127.0.0.1"] if year > 2017 else []
        return [str(exe), str(project), "-Waapi", *migrate, "-WaapiWampPort", str(wamp_port), "-WaapiHttpPort", port]
    return [str(exe), "waapi-server", str(project), "--allow-migration", "--allowed-addr",
            "127.0.0.1", "--wamp-port", str(wamp_port), "--http-port", port]


def authoring_process(proc, command):
    """Only accept our exact launcher or its matching legacy Wwise.exe child."""
    import psutil

    require(proc.poll() is None, f"Authoring exited with {proc.returncode}")
    owner = psutil.Process(proc.pid)
    require(owner.cmdline() == command, "Unexpected Authoring command line")
    if Path(command[0]).name == "WwiseConsole.exe":
        return owner
    expected = [str(Path(command[0]).with_name("Wwise.exe")), "-CallFromWrapperApp", *command[1:]]
    for child in owner.children():
        if child.name() == "Wwise.exe" and child.cmdline() == expected:
            return child
    # Some versions handle WAAPI directly. The caller still checks process ownership
    # of the listener before issuing any request, including on WwiseCLI.
    return owner


def owns_listener(owner, port):
    import psutil

    return owner is not None and owner.is_running() and any(
        conn.status == psutil.CONN_LISTEN and conn.laddr.port == port
        for conn in owner.net_connections(kind="tcp")
    )


@contextmanager
def server(exe, project, year, env, *, log_name="server.log", port=None, wamp_port=0):
    port = PORTS[year] if port is None else port
    ports = (port, wamp_port) if wamp_port else (port,)
    for number in ports:
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", number))
    command = server_command(exe, project, year, port=port, wamp_port=wamp_port)
    require(Path(log_name).name == log_name and log_name.endswith(".log"), "Invalid server log name")
    with (project.parent.parent / log_name).open("xb") as log:
        proc = subprocess.Popen(command, cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        owner = None
        try:
            deadline = time.monotonic() + 75
            while not all(owns_listener(owner, number) for number in ports):
                require(time.monotonic() < deadline, f"Missing owned WAAPI listener on {ports}")
                time.sleep(.2)
                owner = authoring_process(proc, command)
            yield owner
        finally:
            # The 2017 child would keep listening if only its wrapper exited.
            try:
                if owner is not None and owner.pid != proc.pid and owner.is_running():
                    owner.terminate()
                    owner.wait(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=15)


def isolated_env(directory):
    return {**os.environ, "APPDATA": str(directory / "roaming"),
            "WATT_INSTALLER_MODE": "0",
            "LOCALAPPDATA": str(directory / "local"), "PYINSTALLER_CONFIG_DIR": str(directory / "cache"),
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


def environment(directory, authoring, port):
    root = authoring.parents[4]
    env = {**isolated_env(directory), "WATT_WAAPI_PORT": str(port),
           "WWISEROOT": str(root), "WWISESDK": str(root / "SDK"), "PYTHONDONTWRITEBYTECODE": "1"}
    for name in ("TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        env[name] = str(directory / name)
        Path(env[name]).mkdir(exist_ok=True)
    for name in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    return env


def build_portable(directory):
    with (directory / "build.log").open("xb") as log:
        subprocess.run([sys.executable, "-B", "-m", "PyInstaller", "--workpath", str(directory / "work"),
                        "--distpath", str(directory / "dist"), "WATT.spec"], cwd=ROOT,
                       env=isolated_env(directory), check=True, stdout=log, stderr=subprocess.STDOUT)
    exe = directory / "dist" / "WATT.exe"
    require(exe.is_file(), "PyInstaller did not create WATT.exe")
    return [str(exe)]


def read_waapi(owner, port, method, args=None, options=None):
    """Query Authoring independently of WATT's version and property mappings."""
    require(owns_listener(owner, port), "The pinned Authoring listener closed")
    body = {"uri": "ak.wwise.core." + method, "args": args or {}, "options": options or {}}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("POST", "/waapi", json.dumps(body), {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            return json.loads(response.read())
    finally:
        conn.close()


def version_evidence(owner, port, project, expected):
    # WwiseCLI may bind HTTP before it finishes migrating the project.
    deadline = time.monotonic() + 30
    while True:
        info = read_waapi(owner, port, "getInfo")
        if info.get("version"):
            break
        require(time.monotonic() < deadline, f"WAAPI not ready: {info}")
        time.sleep(.2)
    version = info["version"]
    actual = ".".join(str(version[k]) for k in ("year", "major", "minor", "build"))
    require(actual == expected, f"Wrong Wwise build: {actual}, expected {expected}")
    require(info.get("processId", owner.pid) == owner.pid, "WAAPI process mismatch")
    schema = int(version["schema"])
    observed = ET.parse(project).getroot().get("SchemaVersion")
    require(observed == str(schema), f"{project.name} schema {observed}, expected {schema}")
    return {"build": actual, "wwu_schema": schema, "api_version": info.get("apiVersion")}


def select_builds(install_root, years=None, versions=None):
    if versions:
        selected = {}
        for version in versions:
            require(re.fullmatch(r"[0-9]{4}(?:\.[0-9]+){3}", version) and int(version[:4]) in PORTS,
                    f"Expected a supported build number: {version}")
            selected[version] = installations(install_root, int(version[:4])).get(version)
        return selected
    selected = {}
    for year in years or PORTS:
        selected.update(installations(install_root, year) or {str(year): None})
    return selected


def cli_prefix(directory, build, exe):
    if exe is not None:
        exe = exe.resolve()
        require(exe.is_file() and exe.suffix.lower() == ".exe", f"Missing WATT executable: {exe}")
        require(not exe.stem.casefold().endswith(("_installer", "_setup")),
                "Use the extracted WATT.exe, not a setup program")
        require(not (exe.parent / "WATT_INSTALLER_MODE").exists(), "Use a portable WATT to isolate user data")
        return [str(exe)]
    if build:
        return build_portable(directory)
    return [sys.executable, "-B", "-X", "utf8", "-m", "watt"]


def run_cli(directory, prefix, env, tool, label, params):
    command = [*prefix, "tools", "run", tool, "--params-json", json.dumps(params)]
    process = subprocess.run(command, capture_output=True, env=env, timeout=90,
                             cwd=directory if len(prefix) == 1 else ROOT,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    (directory / f"{label}.json").write_bytes(process.stdout)
    (directory / f"{label}.err.log").write_bytes(process.stderr)
    require(process.returncode == 0, f"{label}: exit {process.returncode}")
    return json.loads(process.stdout)
