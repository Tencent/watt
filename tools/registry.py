"""
Tool Registry Module - Plugin-based tool registration with auto-discovery

This module provides a centralized and automated tool registration system
designed for plugin platform architecture.

Key Concepts:
- tool_id: Unique internal identifier (e.g., "add_note", "check_volume")
- tool_order: Display order (configurable by platform)
- display_name: i18n key for UI display name
- icon: File path, Qt resource path, QIcon, or base64

Usage:
    @register_tool(
        tool_id="add_note",
        display_name="tool.add_note.name",
        description="tool.add_note.desc",
        help_key="tool.add_note.help",
        order=201,
        icon="resources/icons/note.svg",
        translations={...}
    )
    class AddNoteTool(BaseTool):
        pass

The registry will automatically discover and register all decorated tools.

Metadata Authority:
    The ``@register_tool`` decorator is the **single source of truth** for tool
    metadata (tool_id, display_name, description, icon, category, etc.).

    Tool directories are identified by the presence of ``__init__.py``.
    Both development and frozen environments use the same detection logic.
    No separate marker files (e.g. config.json) are needed.
"""
from typing import Dict, List, Any, Optional, Type, Callable, Union, Tuple
from dataclasses import dataclass, field
from pathlib import Path
from enum import Enum
from contextlib import contextmanager
from contextvars import ContextVar
import importlib
import json
import logging
import sys
import threading
import types
import warnings

from watt.core.app_paths import (
    get_app_dir,
    get_user_data_file,
    get_user_plugin_dir,
    migrate_file_once,
)

_logger = logging.getLogger(__name__)

USER_PLUGIN_PACKAGE = "watt_user_plugins"


@dataclass
class CategoryInfo:
    """
    Dynamic category descriptor, fully driven by display_config.json.

    Unlike the old ToolCategory enum, categories are NOT hard-coded in Python.
    Any category defined in display_config.json is automatically discovered
    at runtime, so adding or renaming a category only requires editing the
    JSON file — no code changes needed.

    Attributes:
        category_id:   Unique string key (e.g. "smart_detect", "find_test")
        display_name:  i18n key for the category label shown in the UI
        order:         Sort order (lower = shown first)
        icon:          Optional SVG filename or path for the category header
    """
    category_id: str
    display_name: str
    order: int = 100
    icon: str = ""
    is_custom: bool = False

    def __hash__(self) -> int:
        return hash(self.category_id)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, CategoryInfo):
            return self.category_id == other.category_id
        return NotImplemented

    @property
    def value(self) -> str:
        """Alias for category_id — keeps UI code compatible with the old Enum API."""
        return self.category_id

    @property
    def display_name_key(self) -> str:
        """i18n key for this category's display name."""
        return self.display_name

    @classmethod
    def _resolve_icon(cls, icon_name: Optional[str]) -> str:
        """Keep the configured icon path/filename, or an empty string."""
        return (icon_name or "").strip()

    @classmethod
    def from_config(cls, category_id: str, config: dict) -> 'CategoryInfo':
        """
        Build a CategoryInfo from a single entry in display_config.json.

        Expected config dict shape::

            {
                "order": 10,
                "display_name": "category_smart_detect",
                "icon": "search.svg"      # optional SVG filename or path
            }
        """
        return cls(
            category_id=category_id,
            display_name=config.get('display_name', category_id),
            order=config.get('order', 100),
            icon=cls._resolve_icon(config.get('icon')),
        )

    @classmethod
    def make_fallback(cls, category_id: str) -> 'CategoryInfo':
        """
        Create a minimal fallback CategoryInfo for an unknown category id.

        This replaces the old ``ToolCategory.GENERAL`` fallback so that
        unknown categories are still displayed rather than silently dropped.

        The generated display_name uses a convention format so the UI layer
        can look up a human-readable name via i18n.  For example, a
        category_id of ``"preview"`` produces display_name
        ``"custom_category_preview"``.

        The ``is_custom`` flag is set to ``True`` so the UI can prepend a
        localised "Custom: " / "自定义分类：" prefix.
        """
        return cls(
            category_id=category_id,
            display_name=f"custom_category_{category_id}",
            order=999,
            icon="",
            is_custom=True,
        )


class IconType(Enum):
    """Icon type enumeration for different icon sources"""
    FILE_PATH = "file_path"    # Local file path (png, svg, etc.)
    RESOURCE = "resource"      # Legacy Qt resource path (:prefix/path), stored unresolved
    BASE64 = "base64"         # Base64 encoded image data


@dataclass
class IconDefinition:
    """
    Flexible icon definition supporting multiple sources.

    Relative file paths are resolved against the registering tool's directory,
    so each tool can ship icons in its own resources/ directory.
    """
    source_type: IconType
    value: Union[str, Any]
    base_dir: str = ""
    tool_id: str = ""
    theme_aware: bool = False

    @classmethod
    def from_file(cls, path: str, theme_aware: bool = False, **kwargs) -> 'IconDefinition':
        """Create from file path.

        Set ``theme_aware=True`` for a single-color SVG that should recolor
        with the application theme.
        """
        return cls(IconType.FILE_PATH, path, theme_aware=theme_aware, **kwargs)

    @classmethod
    def from_resource(cls, resource_path: str, **kwargs) -> 'IconDefinition':
        """Create from a legacy Qt resource path (stored as-is, unresolved)"""
        return cls(IconType.RESOURCE, resource_path, **kwargs)

    @classmethod
    def from_base64(cls, data: str, **kwargs) -> 'IconDefinition':
        """Create from base64 encoded image"""
        return cls(IconType.BASE64, data, **kwargs)

    @classmethod
    def parse(cls, value: Any, base_dir: Union[str, Path, None] = None, tool_id: str = "") -> 'IconDefinition':
        """
        Auto-detect icon type and create IconDefinition.

        Args:
            value: File path, Qt resource path, base64, or QIcon
            base_dir: Directory used to resolve relative file paths
            tool_id: Tool identifier used in diagnostic logs

        Returns:
            IconDefinition instance
        """
        base_dir_text = str(base_dir or "")
        if isinstance(value, IconDefinition):
            if base_dir_text and not value.base_dir:
                value.base_dir = base_dir_text
            if tool_id and not value.tool_id:
                value.tool_id = tool_id
            return value
        if isinstance(value, str):
            if value.startswith(':'):
                return cls.from_resource(value, base_dir=base_dir_text, tool_id=tool_id)
            elif value.startswith('data:') or len(value) > 200:
                # Assume base64 if data URI or very long string
                return cls.from_base64(value, base_dir=base_dir_text, tool_id=tool_id)
            else:
                return cls.from_file(value, base_dir=base_dir_text, tool_id=tool_id)
        return cls.from_file("", base_dir=base_dir_text, tool_id=tool_id)

    def _tool_label(self) -> str:
        return self.tool_id or "<unknown>"


@dataclass
class ToolMetadata:
    """
    Complete metadata for a registered tool.

    Attributes:
        tool_id: Unique internal identifier (e.g., "add_note", "check_volume")
        display_name: i18n key for UI display name
        description: i18n key for tool description
        help_key: Explicit i18n key for tool help content
        order: Default display order, overridden by display_config.json
        icon: IconDefinition for the tool
        tool_class: The tool class implementation
        translations: Tool-specific translations {key: {lang: text}}
        author: Tool author (for plugins)
        version: Tool version string
        category: Default tool category for grouping
    """
    tool_id: str                          # Unique internal ID
    display_name: str                     # i18n key for display name
    description: str                      # i18n key for description
    icon: IconDefinition                  # Icon definition
    tool_class: Type                      # Tool class reference
    translations: Dict[str, Dict[str, str]] = field(default_factory=dict)
    author: str = "WATT Team"             # Author info
    version: str = "1.0.0"                # Version string
    category: str = "general"             # Default category for grouping
    help_key: str = ""                    # Explicit i18n key for help content
    order: int = 999                      # Default order, config can override
    source: str = "builtin"               # builtin or user_plugin
    plugin_id: str = ""                   # Owning plugin id for user plugins
    plugin_path: str = ""                 # Installed plugin package path
    plugin_version: str = ""              # Owning plugin version
    plugin_entrypoint: str = ""           # Manifest entrypoint
    permissions: List[str] = field(default_factory=list)


@dataclass
class DisplayConfig:
    """
    Display configuration for tools and categories.

    Merges tool order and category configuration into a single config file.

    Attributes:
        category_orders: Display order for each category (category_id -> order)
        category_display_names: i18n keys for category names
        tool_orders: Display order for each tool (tool_id -> order)
        tool_categories: Category assignment for each tool (tool_id -> category_id)
    """
    categories: Dict[str, CategoryInfo] = field(default_factory=dict)   # category_id -> CategoryInfo
    tool_orders: Dict[str, int] = field(default_factory=dict)
    tool_categories: Dict[str, str] = field(default_factory=dict)
    hidden_tools: List[str] = field(default_factory=list)

    @staticmethod
    def _bundled_config_path() -> Path:
        """Return the read-only bundled display configuration path."""
        return get_app_dir() / "tools" / "display_config.json"

    @staticmethod
    def _runtime_config_path() -> Path:
        """Return the writable runtime display configuration path."""
        return migrate_file_once(
            get_user_data_file("tools", "display_config.json"),
            DisplayConfig._bundled_config_path(),
        )

    @classmethod
    def load(cls, config_path: Optional[Path] = None) -> 'DisplayConfig':
        """
        Load configuration from JSON file.

        Supports both frozen/packaged and development environments.

        Args:
            config_path: Path to config file, defaults to the runtime data copy

        Returns:
            DisplayConfig instance
        """
        if config_path is None:
            config_path = cls._runtime_config_path()
            if not config_path.exists():
                config_path = cls._bundled_config_path()

        if not config_path.exists():
            _logger.warning("DisplayConfig: Config file not found: %s, using defaults", config_path)
            return cls()

        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            _logger.warning("DisplayConfig: Invalid JSON in config file: %s", e)
            return cls()
        except Exception as e:
            _logger.warning("DisplayConfig: Failed to load config: %s", e)
            return cls()

        raw_categories = data.get('categories', {})
        categories = {
            k: CategoryInfo.from_config(k, v)
            for k, v in raw_categories.items()
        }
        tool_categories = data.get('tool_categories', {})
        if tool_categories.get('sound_position_preview') == 'preview':
            tool_categories['sound_position_preview'] = 'find_test'
        if 'preview' in categories and 'preview' not in tool_categories.values():
            categories.pop('preview', None)
        return cls(
            categories=categories,
            tool_orders=data.get('tool_orders', {}),
            tool_categories=tool_categories,
            hidden_tools=data.get('hidden_tools', [])
        )

    def save(self, config_path: Optional[Path] = None):
        """Save configuration to JSON file"""
        if config_path is None:
            config_path = self._runtime_config_path()

        try:
            # Reconstruct the full config structure
            categories = {
                cat_id: {
                    'order': info.order,
                    'display_name': info.display_name,
                }
                for cat_id, info in self.categories.items()
            }

            data = {
                'categories': categories,
                'hidden_tools': self.hidden_tools,
                'tool_orders': self.tool_orders,
                'tool_categories': self.tool_categories
            }

            config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(config_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            _logger.warning("DisplayConfig: Failed to save config: %s", e)

    def get_category(self, category_id: str) -> CategoryInfo:
        """
        Look up a CategoryInfo by id, creating a fallback entry if unknown.

        Args:
            category_id: Category string key

        Returns:
            CategoryInfo (never None)
        """
        if category_id in self.categories:
            return self.categories[category_id]
        # Auto-register unknown categories so they are still displayed
        _logger.warning(
            "DisplayConfig: Category '%s' is not defined in display_config.json. "
            "A custom fallback category has been created. Consider adding it to "
            "the 'categories' section in display_config.json.",
            category_id,
        )
        fallback = CategoryInfo.make_fallback(category_id)
        self.categories[category_id] = fallback
        return fallback

    def get_tool_category(self, tool_id: str, default_category: str = 'general') -> CategoryInfo:
        """
        Get CategoryInfo for a tool.

        Args:
            tool_id: Tool identifier
            default_category: Tool-declared category used when config has no override

        Returns:
            CategoryInfo (never None)
        """
        category_id = self.tool_categories.get(tool_id, '') or default_category
        if not category_id:
            category_id = 'general'
        return self.get_category(category_id)

    def get_tool_order(self, tool_id: str, default: int = 999) -> int:
        """
        Get display order for a tool.

        Args:
            tool_id: Tool identifier
            default: Default order if not configured

        Returns:
            Display order
        """
        return self.tool_orders.get(tool_id, default)

    def is_tool_hidden(self, tool_id: str) -> bool:
        """Return whether a tool should be hidden from UI tool lists."""
        return tool_id in self.hidden_tools

    def get_category_order(self, category: CategoryInfo) -> int:
        """
        Get display order for a category.

        Args:
            category: CategoryInfo instance

        Returns:
            Display order
        """
        return category.order

    def set_tool_order(self, tool_id: str, order: int):
        """Set display order for a tool"""
        self.tool_orders[tool_id] = order

    def set_tool_category(self, tool_id: str, category: str):
        """Set category for a tool"""
        self.tool_categories[tool_id] = category


_REGISTRATION_CTX: ContextVar[tuple[Dict[str, Any], ...]] = ContextVar(
    "watt_tool_registration_ctx", default=()
)


class ToolRegistry:
    """
    Centralized registry for tool metadata and classes.

    Designed for plugin platform architecture with:
    - String-based tool_id (not integer)
    - Separate display order configuration
    - Multiple icon type support
    - Auto-discovery from multiple sources
    - Category-based grouping
    """

    _instance: Optional['ToolRegistry'] = None
    _singleton_lock = threading.Lock()  # Protects singleton creation

    def __new__(cls):
        """Ensure singleton pattern (thread-safe via double-checked locking)"""
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    inst = super().__new__(cls)
                    inst._tools: Dict[str, ToolMetadata] = {}  # tool_id -> metadata
                    inst._instances: Dict[str, Any] = {}       # tool_id -> cached instance
                    inst._discovered = False
                    inst._discovering = False
                    inst._display_config: Optional[DisplayConfig] = None
                    inst._registry_lock = threading.RLock()  # Protects discover/get/cache
                    inst._registration_context_stack: List[Dict[str, Any]] = []
                    cls._instance = inst
        return cls._instance

    def __init__(self):
        # Don't auto-discover here to avoid circular imports
        # Discovery happens when get_tool_cards_info() or similar methods are called
        pass

    @classmethod
    def get_instance(cls) -> 'ToolRegistry':
        """Get the singleton registry instance"""
        return cls()

    @property
    def display_config(self) -> DisplayConfig:
        """Get or load display configuration"""
        if self._display_config is None:
            self._display_config = DisplayConfig.load()
        return self._display_config

    def register(self, metadata: ToolMetadata) -> None:
        """
        Register a tool with its metadata.

        Thread-safe: guarded by ``_registry_lock``.

        Args:
            metadata: ToolMetadata instance containing all tool information

        Raises:
            ValueError: If tool_id is already registered
        """
        with self._registry_lock:
            if metadata.tool_id in self._tools:
                raise ValueError(f"Tool ID '{metadata.tool_id}' is already registered")
            self._tools[metadata.tool_id] = metadata
            _logger.debug("ToolRegistry: Registered tool: %s", metadata.tool_id)

    @contextmanager
    def registration_context(self, **metadata_overrides):
        """Temporarily attach plugin metadata to tools registered during import."""
        stack = _REGISTRATION_CTX.get()
        token = _REGISTRATION_CTX.set((*stack, metadata_overrides))
        try:
            yield
        finally:
            _REGISTRATION_CTX.reset(token)

    def current_registration_context(self) -> Dict[str, Any]:
        """Return metadata overrides for the current import context."""
        stack = _REGISTRATION_CTX.get()
        if not stack:
            return {}
        return stack[-1]

    def _ensure_discovered(self) -> None:
        """Ensure tools are discovered before accessing them (thread-safe)"""
        if not self._discovered:
            self.discover_tools()

    def unregister(self, tool_id: str) -> bool:
        """Unregister a tool by ID."""
        with self._registry_lock:
            if tool_id in self._tools:
                instance = self._instances.pop(tool_id, None)
                if instance is not None and hasattr(instance, "cleanup"):
                    try:
                        instance.cleanup()
                    except Exception as e:
                        _logger.warning("ToolRegistry: Failed to cleanup %s: %s", tool_id, e)
                del self._tools[tool_id]
                return True
            return False

    def get_metadata(self, tool_id: str) -> Optional[ToolMetadata]:
        """Get tool metadata by ID"""
        self._ensure_discovered()
        return self._tools.get(tool_id)

    def get_all_metadata(self) -> Dict[str, ToolMetadata]:
        """Get all registered tool metadata"""
        self._ensure_discovered()
        return self._tools.copy()

    def get_tool_class(self, tool_id: str) -> Optional[Type]:
        """Get tool class by ID"""
        self._ensure_discovered()
        metadata = self._tools.get(tool_id)
        return metadata.tool_class if metadata else None

    def get_tool_ids(self) -> List[str]:
        """Get all registered tool IDs"""
        self._ensure_discovered()
        return list(self._tools.keys())

    def get_user_plugin_metadata(self) -> Dict[str, List[ToolMetadata]]:
        """Return user-plugin tools grouped by plugin_id."""
        self._ensure_discovered()
        grouped: Dict[str, List[ToolMetadata]] = {}
        for metadata in self._tools.values():
            if metadata.source != "user_plugin":
                continue
            plugin_id = metadata.plugin_id or metadata.tool_id
            grouped.setdefault(plugin_id, []).append(metadata)
        return grouped

    def get_tools_by_plugin(self, plugin_id: str) -> List[ToolMetadata]:
        """Return tools owned by a user plugin id."""
        return self.get_user_plugin_metadata().get(plugin_id, [])

    def get(self, tool_id: str) -> Optional[Any]:
        """
        Get tool instance by ID, using a cache to avoid creating a new instance
        on every call. The same instance is reused across calls so that runtime
        state (e.g. self.banks_to_update) is preserved between invocations.

        Thread-safe: guarded by ``_registry_lock``.

        Args:
            tool_id: Tool identifier

        Returns:
            Cached tool instance or None if not found
        """
        with self._registry_lock:
            if tool_id not in self._instances:
                instance = self.create_tool_instance(tool_id)
                if instance is None:
                    return None
                self._instances[tool_id] = instance
            return self._instances[tool_id]

    def cache_instance(self, tool_id: str, instance: Any) -> None:
        """
        Manually store a tool instance in the cache.

        Public API for ToolManager.register_tool() to register
        manually-created instances so they can be retrieved via get().

        Thread-safe: guarded by ``_registry_lock``.

        Args:
            tool_id: Tool identifier
            instance: Tool instance to cache
        """
        with self._registry_lock:
            self._instances[tool_id] = instance

    def dispose_instances(self) -> None:
        """Cleanup and clear all cached tool instances."""
        with self._registry_lock:
            instances = list(self._instances.items())
            self._instances.clear()

        for tool_id, instance in instances:
            cleanup = getattr(instance, "cleanup", None)
            if not callable(cleanup):
                continue
            try:
                cleanup()
            except Exception as e:
                _logger.warning("ToolRegistry: Failed to cleanup %s: %s", tool_id, e)

    def get_all(self) -> Dict[str, Any]:
        """
        Get all tool instances (cached).

        Returns cached instances via get(), so the same singleton is
        reused across calls.  This avoids the previous behaviour of
        creating brand-new instances on every call.

        Returns:
            Dict of tool_id -> tool instance
        """
        self._ensure_discovered()
        return {tool_id: self.get(tool_id) for tool_id in self._tools
                if self.get(tool_id) is not None}

    def get_sorted_tools(self) -> List[Tuple[int, ToolMetadata]]:
        """
        Get tools sorted by display order.

        Returns:
            List of (order, metadata) tuples sorted by order
        """
        self._ensure_discovered()
        result = []
        for tool_id, metadata in self._tools.items():
            if self.display_config.is_tool_hidden(tool_id):
                continue
            order = self.display_config.get_tool_order(tool_id, default=metadata.order)
            result.append((order, metadata))
        return sorted(result, key=lambda x: x[0])

    def get_tools_by_category(self) -> Dict[CategoryInfo, List[ToolMetadata]]:
        """
        Get tools grouped by CategoryInfo, sorted within each category.

        Categories are fully driven by display_config.json — no hard-coded
        enum values.  Unknown category ids produce a fallback CategoryInfo
        instead of a warning.

        Empty categories are excluded from the result.

        Returns:
            Dict mapping CategoryInfo to list of ToolMetadata
        """
        self._ensure_discovered()
        result: Dict[CategoryInfo, List[ToolMetadata]] = {}

        for metadata in self._tools.values():
            if self.display_config.is_tool_hidden(metadata.tool_id):
                continue
            category = self.display_config.get_tool_category(metadata.tool_id, metadata.category)
            if category not in result:
                result[category] = []
            result[category].append(metadata)

        # Sort tools within each category by order
        for tools in result.values():
            tools.sort(key=lambda m: self.display_config.get_tool_order(m.tool_id, m.order))

        return result

    def get_ordered_categories(self) -> List[Tuple[CategoryInfo, List[ToolMetadata]]]:
        """
        Get categories with tools, sorted by category order.

        Categories are fully driven by display_config.json — no hard-coded
        enum values.

        Empty categories are excluded from the result.

        Returns:
            List of (CategoryInfo, List[ToolMetadata]) tuples sorted by category order
        """
        tools_by_cat = self.get_tools_by_category()

        sorted_cats = sorted(
            tools_by_cat.items(),
            key=lambda x: x[0].order
        )

        return sorted_cats

    def set_tool_order(self, tool_id: str, order: int) -> None:
        """
        Set display order for a tool.

        Args:
            tool_id: Tool identifier
            order: Display order (lower = shown first)
        """
        self.display_config.set_tool_order(tool_id, order)
        self.display_config.save()

    def set_tool_category(self, tool_id: str, category: str) -> None:
        """
        Set category for a tool.

        Args:
            tool_id: Tool identifier
            category: Category ID (check, fix, export, utility, general)
        """
        self.display_config.set_tool_category(tool_id, category)
        self.display_config.save()

    @staticmethod
    def _discover_frozen_tool_modules() -> list:
        """
        Auto-discover tool modules in frozen/packaged environment.

        Scans sys._MEIPASS/tools/ for tool directories containing __init__.py.
        This uses the same detection criterion as the development-environment
        discovery in :meth:`discover_tools`, so both paths are consistent.

        Returns:
            Sorted list of tool module names (e.g. ['add_note', ...])
        """
        import sys
        base_path = Path(sys._MEIPASS) / "tools"
        modules = []
        if base_path.is_dir():
            for item in sorted(base_path.iterdir()):
                if (item.is_dir()
                        and not item.name.startswith("_")
                        and (item / "__init__.py").exists()):
                    modules.append(item.name)
        return modules

    def _ensure_user_plugin_package(self, plugin_root: Optional[Path] = None) -> Path:
        """Create a synthetic package used to import user-installed plugins."""
        plugin_root = Path(plugin_root or get_user_plugin_dir()).resolve()
        plugin_root.mkdir(parents=True, exist_ok=True)

        pkg = sys.modules.get(USER_PLUGIN_PACKAGE)
        if pkg is None:
            pkg = types.ModuleType(USER_PLUGIN_PACKAGE)
            pkg.__path__ = [str(plugin_root)]
            pkg.__package__ = USER_PLUGIN_PACKAGE
            pkg.__file__ = str(plugin_root / "__init__.py")
            sys.modules[USER_PLUGIN_PACKAGE] = pkg
        else:
            paths = list(getattr(pkg, "__path__", []))
            if str(plugin_root) not in paths:
                paths.append(str(plugin_root))
                pkg.__path__ = paths
        return plugin_root

    def _load_plugin_manifest(self, plugin_dir: Path) -> Dict[str, Any]:
        """Load optional plugin.json manifest from a user plugin directory."""
        manifest_file = plugin_dir / "plugin.json"
        if not manifest_file.is_file():
            return {}
        try:
            with open(manifest_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as e:
            _logger.warning("ToolRegistry: Failed to load plugin manifest %s: %s", manifest_file, e)
            return {}

    def _plugin_entrypoint_module(self, package_name: str, entrypoint: str) -> str:
        """Resolve a manifest entrypoint to a Python module name."""
        entrypoint = (entrypoint or "").strip()
        if not entrypoint or entrypoint in {"__init__", "__init__.py", "."}:
            return package_name
        if entrypoint.endswith(".py"):
            entrypoint = entrypoint[:-3]
        entrypoint = entrypoint.replace("/", ".").replace("\\", ".")
        if entrypoint.startswith(package_name + "."):
            return entrypoint
        return f"{package_name}.{entrypoint}"

    def unload_user_plugin(self, module_name: str) -> None:
        """Remove a user plugin package and its submodules from sys.modules."""
        package_prefix = f"{USER_PLUGIN_PACKAGE}.{module_name}"
        for loaded_name in list(sys.modules.keys()):
            if loaded_name == package_prefix or loaded_name.startswith(package_prefix + "."):
                sys.modules.pop(loaded_name, None)

    def import_user_plugin(self, plugin_dir: Path, manifest: Optional[Dict[str, Any]] = None) -> List[str]:
        """Import a user plugin directory and return newly registered tool IDs."""
        with self._registry_lock:
            plugin_dir = Path(plugin_dir).resolve()
            if not plugin_dir.is_dir():
                raise FileNotFoundError(str(plugin_dir))
            if not (plugin_dir / "__init__.py").is_file():
                raise FileNotFoundError(str(plugin_dir / "__init__.py"))

            self._ensure_user_plugin_package(plugin_dir.parent)
            module_name = plugin_dir.name
            manifest = manifest if manifest is not None else self._load_plugin_manifest(plugin_dir)
            plugin_id = str(manifest.get("plugin_id") or module_name)
            plugin_version = str(manifest.get("version") or "")
            entrypoint = str(manifest.get("entrypoint") or "")
            permissions = manifest.get("permissions") or []
            if not isinstance(permissions, list):
                permissions = []

            package_name = f"{USER_PLUGIN_PACKAGE}.{module_name}"
            target_module = self._plugin_entrypoint_module(package_name, entrypoint)
            before = set(self._tools.keys())
            self.unload_user_plugin(module_name)

            try:
                with self.registration_context(
                    source="user_plugin",
                    plugin_id=plugin_id,
                    plugin_path=str(plugin_dir),
                    plugin_version=plugin_version,
                    plugin_entrypoint=entrypoint,
                    permissions=[str(p) for p in permissions],
                ):
                    importlib.import_module(package_name)
                    if target_module != package_name:
                        importlib.import_module(target_module)
            except Exception:
                for tool_id in list(self._tools.keys()):
                    if tool_id not in before:
                        self.unregister(tool_id)
                self.unload_user_plugin(module_name)
                raise

            new_ids = [tool_id for tool_id in self._tools.keys() if tool_id not in before]
            if not new_ids:
                self.unload_user_plugin(module_name)
                raise RuntimeError("plugin did not register any tools")
            expected_tool_id = str(manifest.get("tool_id") or "")
            if expected_tool_id and expected_tool_id not in new_ids:
                for tool_id in new_ids:
                    self.unregister(tool_id)
                self.unload_user_plugin(module_name)
                raise RuntimeError(
                    f"plugin registered {new_ids}, expected tool_id '{expected_tool_id}'"
                )

            for tool_id in new_ids:
                metadata = self._tools[tool_id]
                metadata.source = "user_plugin"
                metadata.plugin_id = plugin_id
                metadata.plugin_path = str(plugin_dir)
                metadata.plugin_version = plugin_version
                metadata.plugin_entrypoint = entrypoint
                metadata.permissions = [str(p) for p in permissions]

            self._load_i18n_for_module(plugin_dir, module_name)
            _logger.info(
                "ToolRegistry: Imported user plugin %s from %s with tools: %s",
                plugin_id, plugin_dir, new_ids,
            )
            return new_ids

    def discover_user_plugins(self) -> None:
        """Discover enabled plugins installed in the user-writable plugin directory."""
        import os

        if os.environ.get("WATT_CLI_MODE") == "1" and os.environ.get("WATT_CLI_ALLOW_USER_PLUGINS") != "1":
            return

        plugin_root = self._ensure_user_plugin_package()
        if not plugin_root.is_dir():
            return

        try:
            from .display_state import get_display_state

            display_state = get_display_state()
        except Exception:
            display_state = None

        for plugin_dir in sorted(plugin_root.iterdir()):
            if not plugin_dir.is_dir() or plugin_dir.name.startswith(".") or plugin_dir.name.startswith("_"):
                continue
            if not (plugin_dir / "__init__.py").is_file():
                continue
            try:
                manifest = self._load_plugin_manifest(plugin_dir)
                candidate_id = str(manifest.get("tool_id") or plugin_dir.name)
                if display_state is not None and not display_state.is_tool_enabled(candidate_id):
                    _logger.info("ToolRegistry: Skipping disabled user plugin %s", candidate_id)
                    continue
                self.import_user_plugin(plugin_dir, manifest)
            except Exception as e:
                _logger.warning("ToolRegistry: Failed to import user plugin %s: %s", plugin_dir.name, e)

    def discover_tools(self, package_path: str = "tools") -> None:
        """
        Auto-discover and register all tools in the tools directory.
        """
        with self._registry_lock:
            if self._discovered or self._discovering:
                return
            self._discovering = True
            try:
                import sys

                is_frozen = getattr(sys, 'frozen', False) and hasattr(sys, '_MEIPASS')

                if is_frozen:
                    tool_modules = self._discover_frozen_tool_modules()
                    bundled_tools_dir = Path(sys._MEIPASS) / "tools"
                    _logger.info(
                        "ToolRegistry: Auto-discovered %d tool modules in frozen env: %s",
                        len(tool_modules),
                        tool_modules,
                    )
                    for module_name in tool_modules:
                        try:
                            importlib.import_module(f".{module_name}", package="watt.tools")
                            self._load_i18n_for_module(bundled_tools_dir / module_name, module_name)
                        except Exception as e:
                            _logger.warning("ToolRegistry: Failed to import %s: %s", module_name, e)
                else:
                    tools_dir = Path(__file__).parent
                    for module_dir in sorted(tools_dir.iterdir()):
                        if not module_dir.is_dir() or module_dir.name.startswith("_"):
                            continue
                        init_file = module_dir / "__init__.py"
                        if init_file.exists():
                            module_name = module_dir.name
                            try:
                                importlib.import_module(f".{module_name}", package="watt.tools")
                                self._load_i18n_for_module(module_dir, module_name)
                            except Exception as e:
                                _logger.warning("ToolRegistry: Failed to import modular %s: %s", module_name, e)

                self.discover_user_plugins()
                self._discovered = True
                _logger.info("ToolRegistry: Discovered %d tools: %s", len(self._tools), list(self._tools.keys()))
            finally:
                self._discovering = False

    def _load_i18n_for_module(self, module_dir: Path, module_name: str) -> None:
        """
        Load i18n resources for a modular tool.

        Args:
            module_dir: Path to the module directory
            module_name: Name of the module
        """
        i18n_dir = module_dir / "i18n"
        if not i18n_dir.exists():
            return

        try:
            from watt.i18n import register_texts

            translations = {}
            for lang_file in i18n_dir.glob("*.json"):
                lang = lang_file.stem  # zh, en, etc.
                try:
                    with open(lang_file, 'r', encoding='utf-8') as f:
                        lang_data = json.load(f)
                        for key, text in lang_data.items():
                            if key not in translations:
                                translations[key] = {}
                            translations[key][lang] = text
                except Exception as e:
                    _logger.warning("ToolRegistry: Failed to load i18n %s: %s", lang_file, e)

            if translations:
                register_texts(translations)
        except ImportError:
            pass

    def create_tool_instance(self, tool_id: str) -> Optional[Any]:
        """
        Create a new instance of a tool by ID.

        Args:
            tool_id: Tool identifier

        Returns:
            Tool instance or None if not found
        """
        tool_class = self.get_tool_class(tool_id)
        if tool_class:
            return tool_class()
        return None

    def register_translations(self) -> None:
        """Register all tool translations to the global i18n system"""
        try:
            from watt.i18n import register_texts
            for metadata in self._tools.values():
                if metadata.translations:
                    register_texts(metadata.translations)
            # Note: category translations (categories.json) are loaded automatically
            # by i18n.loader.TranslationLoader.load_language() which scans all *.json
            # files in the i18n/<lang>/ directory. No manual registration needed.
        except ImportError:
            pass


# Global registry instance
_global_registry = ToolRegistry.get_instance()


def _builtin_tool_name_from_module(module_name: str) -> str:
    """Extract the built-in tool package name from a module path."""
    prefix = "watt.tools."
    if not module_name.startswith(prefix):
        return ""
    remainder = module_name[len(prefix):]
    return remainder.split(".", 1)[0]


def _resolve_tool_resource_base(tool_class: Type, registration_context: Dict[str, Any]) -> Path:
    """Resolve the directory used for relative tool resource paths."""
    if registration_context.get("source") == "user_plugin":
        plugin_path = registration_context.get("plugin_path")
        if plugin_path:
            return Path(plugin_path).resolve()

    module_name = getattr(tool_class, "__module__", "")
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        tool_name = _builtin_tool_name_from_module(module_name)
        if tool_name:
            return (Path(sys._MEIPASS) / "tools" / tool_name).resolve()

    module = sys.modules.get(module_name)
    module_file = getattr(module, "__file__", "") if module is not None else ""
    if module_file:
        module_path = Path(module_file).resolve()
        if module_path.name in {"tool.py", "__init__.py"}:
            return module_path.parent
        return module_path.parent

    return Path.cwd().resolve()


def register_tool(
    tool_id: str,
    display_name: str,
    description: str,
    icon: Any = "",
    icon_theme_aware: bool = False,
    translations: Dict[str, Dict[str, str]] = None,
    author: str = "WATT Team",
    version: str = "1.0.0",
    category: str = "general",
    help_key: str = "",
    order: int = 999,
) -> Callable[[Type], Type]:
    """
    Decorator to register a tool class with metadata.

    This decorator captures all tool metadata in one place and registers
    it with the global ToolRegistry.

    Args:
        tool_id: Unique tool identifier (string, e.g., "add_note", "check_volume")
        display_name: i18n key for display name (semantic, e.g. "tool.add_note.name")
        description: i18n key for description (semantic, e.g. "tool.add_note.desc")
        icon: Icon (file path, resource path, QIcon, or base64)
        translations: Optional dict of tool-specific translations
        author: Tool author (for plugins)
        version: Tool version string
        category: Default tool category for grouping
        help_key: Explicit i18n key for help content (semantic, e.g. "tool.add_note.help")
        order: Default display order, overridden by display_config.json

    Returns:
        Decorated class

    Example:
        @register_tool(
            tool_id="add_note",
            display_name='tool.add_note.name',
            description='tool.add_note.desc',
            help_key='tool.add_note.help',
            order=201,
            icon="resources/icons/note.svg",
            translations={
                "tool.add_note.label": {"zh": "标签", "en": "Label"},
            }
        )
        class AddNoteTool(BaseTool):
            def execute(self, page):
                ...
    """
    def decorator(cls: Type) -> Type:
        registration_context = _global_registry.current_registration_context()
        resource_base = _resolve_tool_resource_base(cls, registration_context)

        # Parse icon to IconDefinition. Relative file paths are resolved from
        # the registering tool's directory, enabling per-tool resources/icons.
        icon_def = IconDefinition.parse(icon, base_dir=resource_base, tool_id=tool_id)
        # Enable theme-aware recoloring for single-color SVG icons.
        if icon_theme_aware:
            icon_def.theme_aware = True

        # Create metadata
        metadata = ToolMetadata(
            tool_id=tool_id,
            display_name=display_name,
            description=description,
            icon=icon_def,
            tool_class=cls,
            translations=translations or {},
            author=author,
            version=version,
            category=category,
            help_key=help_key,
            order=order,
            **registration_context,
        )

        # Store original __init__
        original_init = cls.__init__

        # Create new __init__ that executes the subclass __init__ first,
        # then compensates with BaseTool.__init__ only if the subclass
        # did NOT call super().__init__() itself (detected via
        # _base_init_done sentinel set by BaseTool.__init__).
        #
        # This "subclass-first, compensate-later" approach avoids double
        # initialization regardless of whether the tool author writes
        # super().__init__() or not.
        def __init__(self_inner, *args, **kwargs):
            from .base_tool import BaseTool
            original_init(self_inner, *args, **kwargs)
            if not getattr(self_inner, '_base_init_done', False):
                # Subclass did not call super().__init__(); compensate here
                warnings.warn(
                    f"Tool class {cls.__name__} does not call super().__init__(). "
                    f"Consider adding super().__init__() to its __init__ method.",
                    UserWarning,
                    stacklevel=2,
                )
                BaseTool.__init__(self_inner, tool_id, display_name, description)
            else:
                # super().__init__() was called; just ensure identity fields
                # match the decorator metadata (idempotent merge path)
                if self_inner.tool_id != tool_id:
                    self_inner.tool_id = tool_id
                if self_inner.display_name != display_name:
                    self_inner.display_name = display_name
                    self_inner.name_key = display_name
                if self_inner.description != description:
                    self_inner.description = description
                    self_inner.desc_key = description

        cls.__init__ = __init__

        # Cache tool_id as a class attribute so BaseTool.__init__ can
        # look it up in O(1) instead of scanning the entire registry.
        cls._registered_tool_id = tool_id

        # Register with global registry
        _global_registry.register(metadata)

        return cls

    return decorator


def get_registry() -> ToolRegistry:
    """Get the global tool registry instance"""
    return _global_registry


def get_tool_by_id(tool_id: str) -> Optional[ToolMetadata]:
    """
    Get tool metadata by ID.

    Args:
        tool_id: Tool identifier

    Returns:
        ToolMetadata or None if not found
    """
    return _global_registry.get_metadata(tool_id)
