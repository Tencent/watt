"""Isolation contracts for the opt-in Wwise regression. No Authoring process is started."""
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.scripts import verify_wwise_matrix as matrix


def test_select_newest_installed_build_ignoring_sdk_only_folders(tmp_path):
    for version in ("2017.1.3.6377", "2017.1.10.6501", "2017.1.9.6501"):
        binary = tmp_path / ("Wwise" + version) / "Authoring/x64/Release/bin/WwiseCLI.exe"
        binary.parent.mkdir(parents=True)
        binary.touch()
    (tmp_path / "Wwise2019.1.11.7296/SDK").mkdir(parents=True)
    assert "2017.1.10." in str(matrix.authoring(tmp_path, 2017))
    assert matrix.authoring(tmp_path, 2019) is None


@pytest.mark.parametrize("year", matrix.PORTS)
def test_server_port_and_copy_are_explicit_and_wamp_disabled(year):
    project = Path("copy") / "Private project.wproj"
    args = matrix.server_command(Path("Wwise.exe"), project, year)
    assert str(project) in args
    assert args[-4:] == (["-WaapiWampPort", "0", "-WaapiHttpPort", str(matrix.PORTS[year])] if year < 2020
                          else ["--wamp-port", "0", "--http-port", str(matrix.PORTS[year])])


@pytest.mark.parametrize("port", [None, 19301])
def test_legacy_server_only_stops_exact_child_and_wrapper_on_failure(tmp_path, monkeypatch, port):
    project = tmp_path / "project" / "sample.wproj"
    project.parent.mkdir()
    exe = tmp_path / "WwiseCLI.exe"
    command = matrix.server_command(exe, project, 2017, port=port)
    assert command[-1] == str(port or 19181)
    proc = Mock(pid=1)
    proc.poll.return_value = None
    root = Mock()
    root.cmdline.return_value = command
    child = Mock(pid=2)
    child.name.return_value = "Wwise.exe"
    child.cmdline.return_value = [str(exe.with_name("Wwise.exe")), "-CallFromWrapperApp", *command[1:]]
    child.net_connections.return_value = [SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=port or 19181))]
    other = Mock(pid=3)
    other.name.return_value = "Wwise.exe"
    other.cmdline.return_value = [*child.cmdline.return_value[:-1], "19185"]
    root.children.return_value = [other, child]
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(Process=lambda pid: root, CONN_LISTEN="LISTEN"))
    monkeypatch.setattr(matrix.socket, "socket", Mock(return_value=nullcontext(Mock())))
    monkeypatch.setattr(matrix.subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(matrix.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    with pytest.raises(RuntimeError, match="preview"):
        with matrix.server(exe, project, 2017, {}, port=port) as owner:
            assert owner is child
            raise RuntimeError("preview")
    child.terminate.assert_called_once()
    proc.terminate.assert_called_once()
    other.terminate.assert_not_called()
    other.net_connections.assert_not_called()


def test_portable_build_does_not_reuse_build_or_release_folders(tmp_path, monkeypatch):
    def fake_build(cmd, **kwargs):
        assert kwargs["cwd"] == matrix.ROOT and cmd[-1] == "WATT.spec"
        assert "--clean" not in cmd
        assert kwargs["env"]["PYINSTALLER_CONFIG_DIR"] == str(tmp_path / "cache")
        assert Path(cmd[cmd.index("--workpath") + 1]) == tmp_path / "work"
        dist = Path(cmd[cmd.index("--distpath") + 1])
        assert dist == tmp_path / "dist"
        dist.mkdir()
        (dist / "WATT.exe").touch()

    monkeypatch.setattr(matrix.subprocess, "run", fake_build)
    assert matrix.build_portable(tmp_path) == [str(tmp_path / "dist/WATT.exe")]
    with pytest.raises(FileExistsError):
        matrix.build_portable(tmp_path)
