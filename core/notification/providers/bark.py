# -*- coding: utf-8 -*-
"""
Bark Notification Provider

Bark is an iOS push notification service.
Push URL format: https://<server>/<device_key>/<title>/<body>
or POST to: https://<server>/push with JSON body.

Docs: https://github.com/Finb/Bark
"""

import json
import logging
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from ..base import NotificationProvider, validate_notification_url

_logger = logging.getLogger(__name__)


class BarkProvider(NotificationProvider):
    """Bark push notification provider (iOS).

    Args:
        server_url: Bark server URL, e.g. "https://api.day.app"
        device_key: Device key from Bark app.
        sound: Optional notification sound name.
        group: Optional notification group name.
    """

    def __init__(self, server_url: str, device_key: str,
                 sound: str = "", group: str = "WATT"):
        self._server_url = server_url.rstrip("/")
        self._device_key = device_key
        self._sound = sound
        self._group = group

    @property
    def name(self) -> str:
        return "Bark"

    def send(self, title: str, content: str) -> bool:
        """Send push notification via Bark.

        Uses POST /push with JSON body for better encoding support.

        Args:
            title: Notification title.
            content: Notification body text.

        Returns:
            True on success, False on failure.
        """
        try:
            base_url = validate_notification_url(self._server_url)
        except ValueError as e:
            _logger.error("Bark URL rejected: %s", e)
            return False
        url = f"{base_url}/push"

        payload = {
            "device_key": self._device_key,
            "title": title,
            "body": content,
            "group": self._group,
        }
        if self._sound:
            payload["sound"] = self._sound

        data = json.dumps(payload).encode("utf-8")
        req = Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")

        try:
            with urlopen(req, timeout=10) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                if resp_data.get("code") == 200:
                    return True
                _logger.warning("Bark returned code %s: %s",
                                resp_data.get("code"), resp_data.get("message"))
                return False
        except HTTPError as e:
            _logger.error("Bark HTTP error %s: %s", e.code, e.reason)
            return False
        except (URLError, OSError) as e:
            _logger.error("Bark network error: %s", e)
            return False
