from watt.webui.settings_store import _normalize


def test_fx_mode_defaults_to_simple():
    data = _normalize({})
    assert data["fx_mode"] == "simple"
    assert data["no_fx"] is False


def test_legacy_no_fx_migrates_to_off():
    data = _normalize({"no_fx": True})
    assert data["fx_mode"] == "off"
    assert data["no_fx"] is True


def test_fx_mode_wins_over_legacy_flag():
    data = _normalize({"fx_mode": "simple", "no_fx": True})
    assert data["fx_mode"] == "simple"
    assert data["no_fx"] is False


def test_invalid_fx_mode_falls_back():
    data = _normalize({"fx_mode": "neon"})
    assert data["fx_mode"] == "simple"


def test_legacy_migration_error_preserves_original_and_reports_failure(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from watt.core import app_paths

    old, new = tmp_path / "legacy", tmp_path / "new"
    old.write_bytes(b"original")
    logger = Mock()
    monkeypatch.setattr(app_paths, "logging", logger)
    monkeypatch.setattr(app_paths.shutil, "copy2", Mock(side_effect=PermissionError("readonly")))
    assert app_paths.migrate_file_once(new, old) == new
    assert old.read_bytes() == b"original" and not new.exists()
    logger.getLogger.return_value.warning.assert_called_once()
