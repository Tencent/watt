# -*- coding: utf-8 -*-
"""
Notification Service - Central dispatcher for external notifications.

Uses ThreadPoolExecutor to send notifications in background threads.

Usage:
    from watt.core.notification import NotificationService

    service = NotificationService.instance()
    service.register_provider(BarkProvider(...))
    service.enable("Bark")
    service.send("Task Complete", "Batch rename finished in 3.2s")
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Iterable, Set, Optional

from watt.core.signals import Signal

from .base import NotificationProvider

_logger = logging.getLogger(__name__)


class NotificationService:
    """Central notification dispatcher.

    Manages registered providers and dispatches send requests
    to all enabled providers in parallel via a thread pool.

    Signals:
        notification_sent(provider_name: str, success: bool, error: str):
            Emitted after each provider finishes sending.
    """

    # Emitted per-provider after send attempt: (provider_name, success, error_msg)
    notification_sent = Signal(str, bool, str)

    _instance: Optional["NotificationService"] = None

    def __init__(self):
        self._lock = threading.RLock()
        self._providers: Dict[str, NotificationProvider] = {}
        self._enabled: Set[str] = set()

        # Dedicated thread pool for notification I/O (2 threads is enough)
        self._pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="WATTNotification"
        )

    @classmethod
    def instance(cls) -> "NotificationService":
        """Get or create the singleton instance."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Shutdown and clear the singleton instance."""
        if cls._instance is not None:
            cls._instance.shutdown()
            cls._instance = None

    # ==================== Provider Management ====================

    def register_provider(self, provider: NotificationProvider) -> None:
        """Register a notification provider.

        Args:
            provider: NotificationProvider instance to register.
        """
        with self._lock:
            self._providers[provider.name] = provider
        _logger.info("Notification provider registered: %s", provider.name)

    def unregister_provider(self, name: str) -> None:
        """Unregister a notification provider by name."""
        with self._lock:
            self._providers.pop(name, None)
            self._enabled.discard(name)

    def clear_providers(self) -> None:
        """Remove all providers and disabled states."""
        with self._lock:
            self._enabled.clear()
            self._providers.clear()

    def configure_providers(
        self,
        providers: Iterable[NotificationProvider],
        enabled_names: Iterable[str],
    ) -> None:
        """Atomically replace all registered providers and enabled names."""
        new_providers = {p.name: p for p in providers}
        new_enabled = {name for name in enabled_names if name in new_providers}
        with self._lock:
            self._providers = new_providers
            self._enabled = new_enabled

    def enable(self, name: str) -> bool:
        """Enable a registered provider.

        Returns:
            True if the provider exists and was enabled.
        """
        with self._lock:
            if name in self._providers:
                self._enabled.add(name)
                _logger.info("Notification provider enabled: %s", name)
                return True
        _logger.warning("Cannot enable unknown provider: %s", name)
        return False

    def disable(self, name: str) -> None:
        """Disable a provider (it stays registered but won't receive sends)."""
        with self._lock:
            self._enabled.discard(name)
        _logger.info("Notification provider disabled: %s", name)

    def get_provider(self, name: str) -> Optional[NotificationProvider]:
        """Get a registered provider by name."""
        with self._lock:
            return self._providers.get(name)

    @property
    def enabled_providers(self) -> Set[str]:
        """Return names of currently enabled providers."""
        with self._lock:
            return set(self._enabled)

    @property
    def registered_providers(self) -> Dict[str, NotificationProvider]:
        """Return all registered providers."""
        with self._lock:
            return dict(self._providers)

    # ==================== Send API ====================

    def send(self, title: str, content: str) -> None:
        """Send notification to all enabled providers (fire-and-forget).

        Each provider runs as a task on the notification thread pool.

        Args:
            title: Notification title.
            content: Notification body.
        """
        with self._lock:
            targets = [
                (name, self._providers[name])
                for name in list(self._enabled)
                if name in self._providers
            ]
        if not targets:
            return

        for name, provider in targets:
            try:
                self._pool.submit(self._send_via_provider, provider, title, content)
                _logger.debug("Notification queued: %s -> '%s'", name, title)
            except RuntimeError:
                break

    def send_test(self, provider_name: str) -> bool:
        """Send a test notification to a specific provider.

        Args:
            provider_name: Name of the provider to test.

        Returns:
            True if the provider exists and the test was queued.
        """
        with self._lock:
            provider = self._providers.get(provider_name)
        if provider is None:
            _logger.warning("Test send failed: provider '%s' not found", provider_name)
            return False

        try:
            self._pool.submit(
                self._send_via_provider,
                provider,
                "[WATT] Test Notification",
                "This is a test notification from WATT. If you see this, it works!",
            )
            return True
        except RuntimeError:
            return False

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """Stop notification dispatch and release background resources."""
        self.clear_providers()
        try:
            self._pool.shutdown(wait=False, cancel_futures=True)
        except (RuntimeError, OSError, TypeError):
            _logger.warning("Notification executor did not stop", exc_info=True)

    # ==================== Internal ====================

    def _send_via_provider(
        self, provider: NotificationProvider, title: str, content: str
    ) -> None:
        """Execute one send in a worker thread and report the result."""
        try:
            ok = provider.send(title, content)
            self._on_provider_finished(provider.name, ok, "")
        except Exception as e:
            _logger.exception("Notification via %s failed", provider.name)
            self._on_provider_finished(provider.name, False, str(e))

    def _on_provider_finished(self, name: str, success: bool, error: str) -> None:
        """Handle provider send result (called from the worker thread)."""
        if success:
            _logger.info("Notification sent via %s", name)
        else:
            _logger.warning("Notification via %s failed: %s", name, error or "unknown error")
        self.notification_sent.emit(name, success, error)
