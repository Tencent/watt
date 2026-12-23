"""Build selection and independent evidence for the real Authoring matrix."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.scripts import verify_wwise_matrix as matrix


def add_launcher(base, version, filename="WwiseCLI.exe"):
    path = base / ("Wwise" + version) / "Authoring/x64/Release/bin" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    return path


def test_every_build_is_selected_and_partial_installs_are_visible(tmp_path):
    newer = add_launcher(tmp_path, "2017.1.10.6501")
    older = add_launcher(tmp_path, "2017.1.3.6377")
    add_launcher(tmp_path, "2017.1.10.6501.old")
    (tmp_path / "Wwise2019.1.11.7296/SDK").mkdir(parents=True)
    add_launcher(tmp_path, "2019.2.15.7667")
    console = add_launcher(tmp_path, "2019.2.15.7667", "WwiseConsole.exe")
    builds = matrix.select_builds(tmp_path, years=[2017, 2019, 2022])
    assert list(builds.items()) == [
        ("2017.1.3.6377", older), ("2017.1.10.6501", newer), ("2019.1.11.7296", None),
        ("2019.2.15.7667", console), ("2022", None),
    ]
    assert matrix.select_builds(tmp_path, versions=["2017.1.3.6377"]) == {"2017.1.3.6377": older}
    with pytest.raises(RuntimeError, match="supported build"):
        matrix.select_builds(tmp_path, versions=["2017.1.3.6377/../../another-project"])


@pytest.mark.parametrize("build,schema", [("2025.1.13.9318", 133), ("2026.1.5.9357", 139)])
def test_migrated_actor_units_are_pinned_to_the_new_hierarchy(tmp_path, monkeypatch, build, schema):
    exe = add_launcher(tmp_path, build, "WwiseConsole.exe")
    assert matrix.select_builds(tmp_path)[build] == exe
    assert matrix.select_builds(tmp_path, versions=[build]) == {build: exe}
    assert len(set(matrix.PORTS.values())) == len(matrix.PORTS)
    year, major, minor, revision = map(int, build.split("."))
    version = dict(year=year, major=major, minor=minor, build=revision, schema=schema)
    monkeypatch.setattr(matrix, "read_waapi", lambda *args: {"version": version, "processId": 7})
    project = tmp_path / "Demo.wproj"
    project.write_text(f'<WwiseDocument SchemaVersion="{schema}"/>')
    assert matrix.saved_actor_layout(project) == ("Containers", "PropertyContainer")
    for unit in ("CheckFader", "CheckPos2Dor3D", "CheckStream"):
        relative = matrix.migrated_unit(Path(matrix.ACTOR) / f"{unit}.wwu", year)
        assert relative == Path("Containers") / f"{unit}.wwu"
    owner = SimpleNamespace(pid=7)
    assert matrix.version_evidence(owner, 1, project, build)["wwu_schema"] == schema
    project.write_text('<WwiseDocument SchemaVersion="123"/>')
    with pytest.raises(RuntimeError, match="schema"):
        matrix.version_evidence(owner, 1, project, build)


def test_legacy_migration_and_2019_console_use_different_switches():
    project = Path("copy") / "fixture.wproj"
    for year in (2018, 2019):
        legacy = matrix.server_command(Path("WwiseCLI.exe"), project, year)
        assert "-Save" in legacy and "-Waapi" in legacy and "127.0.0.1" in legacy
    assert "-Save" not in matrix.server_command(Path("WwiseCLI.exe"), project, 2017)
    console = matrix.server_command(Path("WwiseConsole.exe"), project, 2019)
    assert "waapi-server" in console and "--allow-migration" in console
    assert console[-4:] == ["--wamp-port", "0", "--http-port", str(matrix.PORTS[2019])]


def test_extracted_binary_is_absolute_and_uses_private_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WATT_INSTALLER_MODE", "1")
    exe = Path("WATT 试用") / "WATT.exe"
    exe.parent.mkdir()
    exe.touch()
    assert matrix.cli_prefix(tmp_path, False, exe) == [str(exe.resolve())]
    assert matrix.isolated_env(tmp_path)["WATT_INSTALLER_MODE"] == "0"
    setup = exe.with_name("WATT_v0.5_Installer.exe")
    setup.touch()
    with pytest.raises(RuntimeError, match="setup program"):
        matrix.cli_prefix(tmp_path, False, setup)
    (exe.parent / "WATT_INSTALLER_MODE").touch()
    with pytest.raises(RuntimeError, match="portable"):
        matrix.cli_prefix(tmp_path, False, exe)


def test_match_waapi_build_and_project_schema(tmp_path, monkeypatch):
    project = tmp_path / "Fixture.wproj"
    project.write_text('<WwiseDocument SchemaVersion="80"/>', encoding="utf-8")
    owner = SimpleNamespace(pid=12)
    info = {"processId": 12, "apiVersion": 1,
            "version": {"year": 2017, "major": 1, "minor": 3, "build": 6377, "schema": 80}}
    monkeypatch.setattr(matrix, "read_waapi", Mock(return_value=info))
    # 2017.1.3 can open a 2017.1.9 project without rewriting the version in its header.
    assert matrix.version_evidence(owner, 1, project, "2017.1.3.6377") == {
        "build": "2017.1.3.6377", "wwu_schema": 80, "api_version": 1,
    }
    with pytest.raises(RuntimeError, match="Wrong Wwise build"):
        matrix.version_evidence(owner, 1, project, "2017.1.9.6501")
    project.write_text('<WwiseDocument SchemaVersion="89"/>', encoding="utf-8")
    with pytest.raises(RuntimeError, match="schema 89"):
        matrix.version_evidence(owner, 1, project, "2017.1.3.6377")


def test_2019_1_cli_itself_can_own_the_listener(monkeypatch):
    import sys

    command = matrix.server_command(Path("WwiseCLI.exe"), Path("sample.wproj"), 2019)
    launcher = Mock(pid=907)
    launcher.cmdline.return_value = command
    launcher.children.return_value = []
    launcher.net_connections.return_value = [
        SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=19182))]
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(
        Process=lambda pid: launcher, CONN_LISTEN="LISTEN"))
    process = Mock(pid=907)
    process.poll.return_value = None
    owner = matrix.authoring_process(process, command)
    assert owner is launcher
    assert matrix.owns_listener(owner, 19182)
    assert not matrix.owns_listener(owner, 19181)
    launcher.cmdline.return_value = [*command, "another.wproj"]
    with pytest.raises(RuntimeError, match="Unexpected Authoring"):
        matrix.authoring_process(process, command)

