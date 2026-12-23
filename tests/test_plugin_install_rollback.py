"""Failure recovery is limited to directories created by the current installation."""
import json
from pathlib import Path
from unittest.mock import Mock
import zipfile

import pytest

from watt.tools import plugin_io


@pytest.fixture
def install(tmp_path, monkeypatch):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    registry = Mock()
    registry.get_metadata.return_value = None
    registry.get_all_metadata.return_value = {}
    registry.import_user_plugin.return_value = ["example_tool"]
    monkeypatch.setattr(plugin_io, "get_user_plugin_dir", lambda: plugins)
    monkeypatch.setattr(plugin_io, "get_registry", lambda: registry)
    archive = tmp_path / "demo.zip"
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("sample_plugin/plugin.json", json.dumps({"tool_id": "example_tool"}))
        package.writestr("sample_plugin/__init__.py", "")
    return plugins / "sample_plugin", registry, lambda: plugin_io.install_plugin_zip(str(archive))


def test_existing_unregistered_plugin_is_never_removed(install):
    dest, registry, run = install
    dest.mkdir()
    original = dest / "settings.ini"
    original.write_bytes(b"original")
    result = run()
    assert not result["ok"] and "already installed" in result["error"]
    assert original.read_bytes() == b"original"
    registry.import_user_plugin.assert_not_called()


def test_install_collision_after_staging_preserves_other_directory(install, monkeypatch):
    dest, _, run = install

    def collision(source, target):
        assert target == dest
        dest.mkdir()
        (dest / "settings.ini").write_bytes(b"other")
        raise FileExistsError("installed concurrently")

    monkeypatch.setattr(Path, "rename", collision)
    result = run()
    assert not result["ok"] and "concurrently" in result["error"]
    assert (dest / "settings.ini").read_bytes() == b"other"
    assert list(dest.parent.iterdir()) == [dest]


def test_final_import_failure_removes_only_new_installation(install):
    dest, registry, run = install
    registry.import_user_plugin.side_effect = [["example_tool"], RuntimeError("load failed")]
    result = run()
    assert not result["ok"] and "load failed" in result["error"]
    assert not list(dest.parent.iterdir())


def test_rollback_reports_secondary_failure_and_attempts_cleanup(install):
    dest, registry, run = install
    registry.import_user_plugin.side_effect = RuntimeError("import failed")
    registry.unload_user_plugin.side_effect = RuntimeError("unload failed")
    result = run()
    assert not result["ok"]
    assert "import failed" in result["error"] and "unload failed" in result["error"]
    assert not list(dest.parent.iterdir())


def test_rollback_never_removes_a_replacement_directory(install):
    dest, registry, run = install

    def replaced(folder, _manifest):
        if folder != dest:
            return ["example_tool"]
        dest.rename(dest.with_name("renamed"))
        dest.mkdir()
        (dest / "settings.ini").write_bytes(b"new owner")
        raise RuntimeError("import failed")

    registry.import_user_plugin.side_effect = replaced
    result = run()
    assert not result["ok"] and "replaced" in result["error"]
    assert (dest / "settings.ini").read_bytes() == b"new owner"
