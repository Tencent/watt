# -*- coding: utf-8 -*-
"""
Notification Configuration Manager

Handles loading, saving, and applying notification provider settings.
Config is stored as JSON in the user configuration directory.

Config is stored in the user config directory, not in the application package.
Format example (values are user-supplied; never ship real URLs or keys):
{
  "enabled_providers": ["Bark", "WeCom"],
  "providers": {
    "Bark": {
      "server_url": "",
      "device_key": "",
      "sound": "",
      "group": "WATT"
    },
    "WeCom": {
      "webhook_url": "",
      "msg_type": "markdown",
      "mentioned_list": []
    },
    "Custom Webhook": {
      "url": "",
      "body_template": "",
      "headers": {},
      "method": "POST"
    }
  }
}
"""

import copy
import json
import logging
import os
import tempfile
import threading
from typing import Dict, Any, Optional

from watt.core.app_paths import get_legacy_package_file, get_user_config_file, migrate_file_once

from .service import NotificationService
from .providers.bark import BarkProvider
from .providers.webhook import CustomWebhookProvider
from .providers.wecom import WeComProvider

_logger = logging.getLogger(__name__)


def _get_config_path() -> str:
    """Return path to notification config JSON file."""
    new_path = get_user_config_file("notification", "notification.json")
    legacy_path = get_legacy_package_file("core", "tools", "notification.json")
    return str(migrate_file_once(new_path, legacy_path))


# Default configuration template
_DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "enabled_providers": [],
    "verbose": False,
    "providers": {
        "Bark": {
            "server_url": "",
            "device_key": "",
            "sound": "",
            "group": "WATT",
        },
        "WeCom": {
            "webhook_url": "",
            "msg_type": "markdown",
            "mentioned_list": [],
        },
        "Custom Webhook": {
            "url": "",
            "body_template": "",
            "headers": {},
            "method": "POST",
        },
    },
}


class NotificationConfigManager:
    """Manages notification provider configuration (load/save/apply).

    Follows the same pattern as PlanManager for JSON persistence.

    Usage:
        config_mgr = NotificationConfigManager()
        config_mgr.apply_to_service(NotificationService.instance())

        # After user changes settings:
        config_mgr.set_provider_config("Bark", {"server_url": "...", ...})
        config_mgr.set_enabled_providers(["Bark"])
        config_mgr.save()
        config_mgr.apply_to_service(NotificationService.instance())
    """

    def __init__(self, path: Optional[str] = None):
        self._lock = threading.RLock()
        self._path = path or _get_config_path()
        self._config: Dict[str, Any] = {}
        self.load()

    # ==================== Persistence ====================

    def _read_config(self) -> Dict[str, Any]:
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                config = json.load(f)
        except FileNotFoundError:
            return copy.deepcopy(_DEFAULT_CONFIG)
        if not isinstance(config, dict) or not isinstance(config.get("providers", {}), dict):
            raise ValueError("Invalid notification configuration")
        for key, value in _DEFAULT_CONFIG.items():
            config.setdefault(key, copy.deepcopy(value))
        for name, default in _DEFAULT_CONFIG["providers"].items():
            provider = config["providers"].setdefault(name, copy.deepcopy(default))
            if not isinstance(provider, dict):
                raise ValueError("Invalid notification provider configuration")
        return config

    def load(self) -> None:
        """Allow startup with defaults. A subsequent partial save still requires a readable file."""
        with self._lock:
            try:
                self._config = self._read_config()
            except (OSError, ValueError) as exc:
                _logger.warning("Failed to load notification config (%s)", type(exc).__name__)
                self._config = copy.deepcopy(_DEFAULT_CONFIG)

    def _updated_config(self, changes: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(changes, dict):
            raise ValueError("Invalid notification settings")
        config = self._read_config()
        for flag in ("enabled", "verbose"):
            if flag in changes:
                config[flag] = bool(changes[flag])
        if "enabled_providers" in changes:
            names = changes["enabled_providers"]
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                raise ValueError("Invalid enabled providers")
            config["enabled_providers"] = list(names)
        providers = changes.get("providers", {})
        if not isinstance(providers, dict):
            raise ValueError("Invalid notification providers")
        for name, fields in providers.items():
            if not isinstance(fields, dict):
                raise ValueError("Invalid notification provider fields")
            config["providers"].setdefault(name, {}).update(copy.deepcopy(fields))
        return config

    def save(self, changes: Optional[Dict[str, Any]] = None) -> None:
        """Persist atomically. Publish partial updates only once the replacement succeeds."""
        with self._lock:
            config = self._config if changes is None else self._updated_config(changes)
            folder = os.path.dirname(self._path) or "."
            os.makedirs(folder, exist_ok=True)
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=folder, prefix=".notification-", suffix=".tmp", delete=False,
                ) as f:
                    tmp_path = f.name
                    json.dump(config, f, ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self._path)
                tmp_path = None
                self._config = config
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError as exc:
                        _logger.warning("Could not remove notification temporary file (%s)", type(exc).__name__)

    # ==================== Getters / Setters ====================

    @property
    def enabled(self) -> bool:
        """Whether the entire notification module is enabled."""
        return self._config.get("enabled", False)

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._config["enabled"] = bool(value)

    @property
    def enabled_providers(self) -> list:
        """List of enabled provider names."""
        return self._config.get("enabled_providers", [])

    @enabled_providers.setter
    def enabled_providers(self, names: list) -> None:
        self._config["enabled_providers"] = list(names)

    @property
    def verbose(self) -> bool:
        """Whether to include detailed execution log in notifications."""
        return self._config.get("verbose", False)

    @verbose.setter
    def verbose(self, value: bool) -> None:
        self._config["verbose"] = bool(value)

    def get_provider_config(self, name: str) -> Dict[str, Any]:
        """Get config dict for a specific provider."""
        return self._config.get("providers", {}).get(name, {})

    def set_provider_config(self, name: str, config: Dict[str, Any]) -> None:
        """Set config dict for a specific provider."""
        if "providers" not in self._config:
            self._config["providers"] = {}
        self._config["providers"][name] = config

    @property
    def raw_config(self) -> Dict[str, Any]:
        """Return the raw config dict (read-only copy)."""
        return json.loads(json.dumps(self._config))

    # ==================== Apply to Service ====================

    def apply_to_service(self, service: NotificationService) -> None:
        """Create provider instances from config and atomically apply them to *service*."""
        with self._lock:
            providers_config = copy.deepcopy(self._config.get("providers", {}))
            master_enabled = bool(self._config.get("enabled", False))
            enabled = set(self._config.get("enabled_providers", [])) if master_enabled else set()

        built = []

        # --- Bark ---
        bark_cfg = providers_config.get("Bark", {})
        if bark_cfg.get("device_key"):
            built.append(BarkProvider(
                server_url=bark_cfg.get("server_url") or "",
                device_key=bark_cfg["device_key"],
                sound=bark_cfg.get("sound", ""),
                group=bark_cfg.get("group", "WATT"),
            ))

        # --- WeCom ---
        wecom_cfg = providers_config.get("WeCom", {})
        if wecom_cfg.get("webhook_url"):
            built.append(WeComProvider(
                webhook_url=wecom_cfg["webhook_url"],
                msg_type=wecom_cfg.get("msg_type", "markdown"),
                mentioned_list=wecom_cfg.get("mentioned_list", []),
            ))

        # --- Custom Webhook ---
        webhook_cfg = providers_config.get("Custom Webhook", {})
        if webhook_cfg.get("url"):
            built.append(CustomWebhookProvider(
                url=webhook_cfg["url"],
                body_template=webhook_cfg.get("body_template", ""),
                headers=webhook_cfg.get("headers", {}),
                method=webhook_cfg.get("method", "POST"),
            ))

        if hasattr(service, "configure_providers"):
            service.configure_providers(built, enabled)
        else:
            if hasattr(service, "clear_providers"):
                service.clear_providers()
            for provider in built:
                service.register_provider(provider)
            for name in service.registered_providers:
                if name in enabled:
                    service.enable(name)
                else:
                    service.disable(name)

        _logger.info("Notification config applied. Enabled: %s", enabled)
