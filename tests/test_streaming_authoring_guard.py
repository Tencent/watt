import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from watt.tools.check_streaming import authoring


def session(title="", name="Wwise", command=""):
    return {"name": name, "pid": 123, "title": title, "command": command}


def read_sessions(monkeypatch, payload):
    monkeypatch.setattr(authoring.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    output = json.dumps(payload).encode("utf-8-sig")
    monkeypatch.setattr(authoring.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=output))
    return authoring._windows_sessions()


@pytest.mark.parametrize("payload", [None, {}, [None], [session(title=123)],
                                     [dict(session(), pid=True)], [session(command={})]])
def test_malformed_process_inventory_blocks_writes(monkeypatch, payload):
    with pytest.raises(ValueError, match="Invalid local Wwise process list"):
        read_sessions(monkeypatch, payload)


def test_missing_command_in_batched_lookup_is_not_an_empty_inventory(tmp_path, monkeypatch):
    assert read_sessions(monkeypatch, []) == []
    rows = [session("Other.wproj - Wwise v2017.1.9"), dict(session(name="WwiseCLI", command=None), pid=124)]
    with pytest.raises(ValueError, match="Cannot identify.*124"):
        authoring._check_windows_sessions(tmp_path / "Pilot.wproj", read_sessions(monkeypatch, rows))


def test_gui_project_and_aliases_sharing_work_units(tmp_path):
    target = tmp_path / "Pilot.wproj"
    (tmp_path / "SameHierarchy.wproj").touch()
    for name in (target.name, "SameHierarchy.wproj"):
        with pytest.raises(ValueError, match="Close Wwise"):
            authoring._check_windows_sessions(target, [session(name + " - [modified] - Wwise v2017.1.9")])
    authoring._check_windows_sessions(target, [session("Original.wproj - Wwise v2017.1.9")])


def test_unknown_editor_session_blocks_writes(tmp_path):
    with pytest.raises(ValueError, match="Cannot identify"):
        authoring._check_windows_sessions(tmp_path / "Pilot.wproj", [session("Loading")])
    with pytest.raises(ValueError, match="Close Wwise"):
        authoring._check_windows_sessions(tmp_path / "A.wproj - B.wproj",
                                          [session("A.wproj - B.wproj - Wwise v2017.1.9")])


@pytest.mark.parametrize("version", ["2024.1.3", "2025.1.13", "2026.1.5"])
def test_modern_gui_titles_include_modified_and_shared_projects(tmp_path, version):
    project = tmp_path / "Pilot.wproj"
    sibling = tmp_path / "Alias.wproj"
    sibling.write_text('<WwiseDocument><ProjectInfo><Project Name="Game"/></ProjectInfo></WwiseDocument>')
    for title in ("Pilot", "Pilot.wproj*", "alias*", "GAME*"):
        with pytest.raises(ValueError, match="Close Wwise"):
            authoring._check_windows_sessions(project, [session(f"{title} - Wwise {version} ")])
    other = session(f"Other* - Wwise {version}")
    authoring._check_windows_sessions(project, [other])
    sibling.write_text("<broken>")
    with pytest.raises(ValueError, match="Cannot identify"):
        authoring._check_windows_sessions(project, [other])


def test_native_worker_paths_include_work_unit_directory(tmp_path, monkeypatch):
    project = tmp_path / "Pilot.wproj"
    args = ["-CallFromWrapperApp", str(project.with_name("Alias.wproj"))]
    monkeypatch.setattr(authoring, "_command_args", lambda command: args)
    with pytest.raises(ValueError, match="Close Wwise"):
        authoring._check_windows_sessions(project, [session(command="headless")])
    args[1] = str(Path(tmp_path.parent, "other", project.name))
    authoring._check_windows_sessions(project, [session(command="headless")])
    args[0] = "-Waapi"
    with pytest.raises(ValueError, match="Cannot identify"):
        authoring._check_windows_sessions(project, [session(command="editor")])
