# -*- coding: utf-8 -*-
"""
Custom Webhook Notification Provider

A generic webhook provider that supports template-based message bodies.
Can be used to integrate with any service that accepts HTTP webhooks.

Template placeholders:
    {title}   - Notification title
    {content} - Notification body
    {time}    - Current timestamp (YYYY-MM-DD HH:MM:SS)
"""

import json
import logging
import re
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from ..base import NotificationProvider, validate_notification_url

_logger = logging.getLogger(__name__)

# Default JSON body template
DEFAULT_TEMPLATE = json.dumps({
    "title": "{title}",
    "content": "{content}",
    "timestamp": "{time}",
}, ensure_ascii=False)


class CustomWebhookProvider(NotificationProvider):
    """Generic HTTP webhook notification provider.

    Sends a POST request with a JSON body built from a user-defined template.

    Args:
        url: Webhook endpoint URL.
        body_template: JSON string with {title}, {content}, {time} placeholders.
                       If empty, uses a sensible default template.
        headers: Optional extra headers dict (e.g. {"Authorization": "Bearer xxx"}).
        method: HTTP method, default "POST".
    """

    def __init__(self, url: str, body_template: str = "",
                 headers: dict = None, method: str = "POST"):
        self._url = url
        self._template = body_template or DEFAULT_TEMPLATE
        self._extra_headers = headers or {}
        self._method = method.upper()

    @property
    def name(self) -> str:
        return "Custom Webhook"

    def send(self, title: str, content: str) -> bool:
        """Send notification via custom webhook.

        Args:
            title: Notification title.
            content: Notification body text.

        Returns:
            True if HTTP response status is 2xx, False otherwise.
        """
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            target_url = validate_notification_url(self._url)
        except ValueError as e:
            _logger.error("Webhook URL rejected: %s", e)
            return False

        # Escape all JSON string control characters/backslashes/quotes in a single pass
        # so Windows/Wwise paths (\Actor-Mixer Hierarchy\...) never corrupt JSON.
        replacements = {
            "title": json.dumps(str(title), ensure_ascii=False)[1:-1],
            "content": json.dumps(str(content), ensure_ascii=False)[1:-1],
            "time": json.dumps(now, ensure_ascii=False)[1:-1],
        }
        body = re.sub(
            r"\{(title|content|time)\}",
            lambda m: replacements[m.group(1)],
            self._template,
        )

        data = body.encode("utf-8")
        req = Request(target_url, data=data, method=self._method)
        req.add_header("Content-Type", "application/json; charset=utf-8")

        # Apply extra headers
        for key, value in self._extra_headers.items():
            req.add_header(key, value)

        try:
            with urlopen(req, timeout=15) as resp:
                status = resp.getcode()
                if 200 <= status < 300:
                    return True
                _logger.warning("Webhook returned status %s", status)
                return False
        except HTTPError as e:
            _logger.error("Webhook HTTP error %s: %s", e.code, e.reason)
            return False
        except (URLError, OSError) as e:
            _logger.error("Webhook network error: %s", e)
            return False
