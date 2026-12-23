"""
Display State Management - Persistent storage for UI display states

Manages the persistence of category expand/collapse states and other
UI preferences using JSON configuration files.
"""
import json
import logging
import os
import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict

from watt.core.app_paths import get_legacy_package_file, get_user_data_file, migrate_file_once

_logger = logging.getLogger(__name__)


@dataclass
class DisplayState:
    """
    Persistent display state for UI components.

    Uses JSON file for storage to maintain consistency with project's
    configuration approach (avoiding QSettings for uniformity).

    Attributes:
        config_path: Path to the state file
        category_expanded: Dict mapping category_id to expanded state
    """
    config_path: Path = field(default=None)
    category_expanded: Dict[str, bool] = field(default_factory=dict)
    tool_enabled: Dict[str, bool] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.config_path is None:
            new_path = get_user_data_file("ui", "display_state.json")
            legacy_path = get_legacy_package_file("tools", "display_state.json")
            self.config_path = migrate_file_once(new_path, legacy_path)

        # Load existing state
        self._load()

    def _load(self) -> None:
        """Load state from JSON file"""
        if not self.config_path.exists():
            return

        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                self.category_expanded = data.get('category_expanded', {})
                self.tool_enabled = data.get("tool_enabled", {})
        except json.JSONDecodeError as e:
            _logger.warning("Invalid JSON in state file: %s", e)
        except Exception as e:
            _logger.warning("Failed to load state: %s", e)

    def save(self) -> bool:
        """Save state atomically to JSON file."""
        with self._lock:
            tmp = None
            try:
                data = {
                    'category_expanded': self.category_expanded,
                    'tool_enabled': self.tool_enabled
                }
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.parent / f".{self.config_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                tmp.replace(self.config_path)
                return True
            except (OSError, ValueError, TypeError) as e:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                _logger.warning("Failed to save state: %s", e)
                return False

    def _set_and_save(self, mapping: Dict[str, bool], key: str, value: bool) -> bool:
        with self._lock:
            previous = mapping.get(key)
            mapping[key] = value
            if self.save():
                return True
            if previous is None:
                mapping.pop(key, None)
            else:
                mapping[key] = previous
            return False

    def is_tool_enabled(self, tool_id: str) -> bool:
        """Return True if tool is enabled. Defaults to True for unknown tools."""
        with self._lock:
            return self.tool_enabled.get(tool_id, True)

    def set_tool_enabled(self, tool_id: str, enabled: bool) -> bool:
        """Set tool enabled state and persist to disk."""
        return self._set_and_save(self.tool_enabled, tool_id, enabled)

    def get_category_expanded(self, category_id: str, default: bool = True) -> bool:
        """
        Get expand state for a category.

        Args:
            category_id: Category identifier
            default: Default value if not set

        Returns:
            True if expanded, False if collapsed
        """
        with self._lock:
            return self.category_expanded.get(category_id, default)

    def set_category_expanded(self, category_id: str, expanded: bool) -> bool:
        """
        Set expand state for a category.

        Args:
            category_id: Category identifier
            expanded: True to expand, False to collapse
        """
        return self._set_and_save(self.category_expanded, category_id, expanded)

    def toggle_category(self, category_id: str) -> bool:
        """
        Toggle category expand state.

        Args:
            category_id: Category identifier

        Returns:
            New expand state
        """
        with self._lock:
            current = self.get_category_expanded(category_id)
            return not current if self.set_category_expanded(category_id, not current) else current


# Global instance
_display_state: DisplayState | None = None


def get_display_state() -> DisplayState:
    """Get the global display state instance"""
    global _display_state
    if _display_state is None:
        _display_state = DisplayState()
    return _display_state
