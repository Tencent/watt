from watt.core.app_paths import get_user_config_dir
from watt.core.notification.config import NotificationConfigManager, _get_config_path


def test_notification_config_lives_in_user_dir():
    path = _get_config_path()
    assert path.startswith(str(get_user_config_dir()))
    assert path.endswith("notification.json")


def test_notification_defaults_have_no_hardcoded_endpoints(tmp_path):
    mgr = NotificationConfigManager(path=str(tmp_path / "notification.json"))
    bark = mgr.get_provider_config("Bark")
    wecom = mgr.get_provider_config("WeCom")
    webhook = mgr.get_provider_config("Custom Webhook")
    assert bark.get("server_url") == ""
    assert bark.get("device_key") == ""
    assert wecom.get("webhook_url") == ""
    assert webhook.get("url") == ""
    assert webhook.get("body_template") == ""
