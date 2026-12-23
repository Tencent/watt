"""The shell must only acknowledge actions accepted by storage or the window."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.core.notification import config as notification
from watt.tools.display_state import DisplayState
from watt.webui import api


def _notification_shell(path, monkeypatch):
    manager = notification.NotificationConfigManager(path=str(path))
    manager.set_provider_config("Custom Webhook", {"headers": {"example": "preserved"}})
    manager.save()
    service = Mock()
    monkeypatch.setattr(api.NotificationService, "instance", lambda: service)
    return api.ShellApi(runtime=SimpleNamespace(notification=manager)), manager, service


@pytest.mark.parametrize("stage", ["fsync", "replace"])
def test_notification_write_failure_keeps_disk_memory_and_service_unchanged(tmp_path, monkeypatch, stage):
    path = tmp_path / "notification.json"
    shell, manager, service = _notification_shell(path, monkeypatch)
    original = path.read_bytes()
    settings = manager.raw_config
    with monkeypatch.context() as locked:
        locked.setattr(notification.os, stage, Mock(side_effect=PermissionError("locked")))
        result = shell.save_notifications({"enabled": True, "providers": {"Bark": {"device_key": "private"}}})
    assert result["ok"] is False and result["saved"] is False and result["error"]
    assert "private" not in str(result)
    assert manager.raw_config == settings and path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
    service.configure_providers.assert_not_called()

    result = shell.save_notifications({"enabled": True, "providers": {"Custom Webhook": {"method": "POST"}}})
    assert result["ok"] and result["enabled"] and manager.enabled
    assert manager.raw_config == notification.NotificationConfigManager(str(path)).raw_config
    assert result["providers"]["Custom Webhook"] == {"method": "POST", "headers": {"example": "preserved"}}
    service.configure_providers.assert_called_once()


def test_unreadable_notification_settings_are_not_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "notification.json"
    shell, manager, service = _notification_shell(path, monkeypatch)
    path.write_text("{broken", encoding="utf-8")
    result = shell.save_notifications({"enabled": True})
    assert not result["ok"] and not result["saved"]
    assert path.read_bytes() == b"{broken" and not manager.enabled
    service.configure_providers.assert_not_called()


def test_notification_service_error_is_distinct_from_a_disk_error(tmp_path, monkeypatch):
    path = tmp_path / "notification.json"
    shell, manager, service = _notification_shell(path, monkeypatch)
    service.configure_providers.side_effect = RuntimeError("private configuration")
    result = shell.save_notifications({"enabled": True})
    assert result["ok"] is False and result["saved"] is True and result["error"]
    assert "private configuration" not in str(result)
    assert manager.enabled and notification.NotificationConfigManager(str(path)).enabled


def test_failed_toggle_rolls_back_display_state_and_never_announces_success(tmp_path, monkeypatch):
    path = tmp_path / "display.json"
    state = DisplayState(config_path=path)
    state.set_tool_enabled("demo", False)
    original = path.read_bytes()
    monkeypatch.setattr(api, "get_display_state", lambda: state)

    def locked(*args):
        raise PermissionError("locked settings")

    monkeypatch.setattr(Path, "replace", locked)
    result = api.ShellApi().set_tool_enabled("demo", True)
    assert result["ok"] is False and result["error"]
    assert not state.is_tool_enabled("demo")
    assert state.set_category_expanded("new", False) is False
    assert "new" not in state.category_expanded
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_failed_topmost_toggle_preserves_last_confirmed_state(monkeypatch):
    shell = api.ShellApi()
    shell._window = SimpleNamespace()
    monkeypatch.setattr(api, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(api, "_native_hwnd", lambda _: 1)
    monkeypatch.setattr(api, "_apply_windows_topmost", lambda *_: None)
    assert shell.set_always_on_top(True) is True

    def fail(*args):
        raise OSError("window closed")

    monkeypatch.setattr(api, "_apply_windows_topmost", fail)
    assert shell.set_always_on_top(False) is True
    monkeypatch.setattr(api, "_native_hwnd", lambda _: None)
    assert shell.set_always_on_top(False) is True
    assert shell._window._Window__on_top is True
