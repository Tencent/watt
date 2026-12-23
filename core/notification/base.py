# -*- coding: utf-8 -*-
"""
Abstract base class for notification providers.

Every provider must implement `send(title, content) -> bool`.
The send method is called in a worker thread (QRunnable), so it
can safely perform blocking I/O (e.g. HTTP requests).
"""

from abc import ABC, abstractmethod
import ipaddress
from urllib.parse import urlparse


def validate_notification_url(url: str) -> str:
    """Validate an outbound notification URL (HTTP/HTTPS only, blocking loopback/link-local).

    Prevents untrusted configuration from using ``file://`` or targeting local
    services such as the local WAAPI HTTP endpoint on ``127.0.0.1``.
    """
    raw = str(url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported notification URL scheme: {parsed.scheme or '<empty>'}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Notification URL is missing a host")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        raise ValueError("Loopback notification URL is not allowed")
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            raise ValueError(f"Blocked notification target address: {host}")
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise
    return raw


class NotificationProvider(ABC):
    """Base class for all external notification providers.

    Subclasses must implement:
        - name (property): Human-readable provider name
        - send(title, content) -> bool: Send a notification (blocking OK)
    """

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable provider name (e.g. 'Bark', 'WeCom')."""
        ...

    @abstractmethod
    def send(self, title: str, content: str) -> bool:
        """Send a notification.

        This method runs in a worker thread, so blocking I/O is safe.

        Args:
            title: Notification title / subject.
            content: Notification body text.

        Returns:
            True on success, False on failure.
        """
        ...
