# -*- coding: utf-8 -*-
"""
External Notification Module for WATT

Provides a pluggable notification system with multiple providers:
- Bark (iOS push notification)
- Custom Webhook (generic HTTP webhook)
- WeCom (企业微信 group robot)

Architecture: pluggable providers dispatched through WATT's managed
background execution and WebView runtime.
"""

from .base import NotificationProvider
from .service import NotificationService
from .config import NotificationConfigManager

__all__ = [
    "NotificationProvider",
    "NotificationService",
    "NotificationConfigManager",
]
