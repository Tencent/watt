"""
Tool registry and manager for WATT
"""
from typing import Optional, List, Callable
import logging
from .base_tool import BaseTool, ToolContext

_logger = logging.getLogger(__name__)


class _ClientAdapter:
    """
    Adapter that exposes the WebView runtime client to ToolWaapiHelper.

    Uses a mutable reference container (single-element list) so that
    when the WAAPI client reconnects, all ToolWaapiHelper instances
    automatically see the latest client without re-initialization.

    When the tool context has a permission policy, ``get_waapi()`` returns a
    ``PermissionAwareClientProxy`` so helper ``client.call`` cannot bypass CLI
    permission checks. No policy (WebUI/GUI) returns the raw client.
    """
    def __init__(self, client_ref: list, context_getter=None):
        # client_ref is a single-element list acting as a mutable reference
        self._client_ref = client_ref
        self._context_getter = context_getter

    def get_waapi(self):
        """Return the current WAAPI client (always up-to-date, policy-wrapped)."""
        client = self._client_ref[0]
        context = self._context_getter() if self._context_getter else None
        policy = getattr(context, "permission_policy", None) if context else None
        if client is None or policy is None:
            return client
        from .client_guard import wrap_waapi_client
        return wrap_waapi_client(client, policy)


class ToolManager:
    """
    Manager for tool execution and lifecycle.

    Accepts a ToolContext containing all external dependencies.
    """

    def __init__(
        self,
        context: ToolContext = None,
        # Explicit dependency parameters for fine-grained control
        translator: Callable[[str, ...], str] = None,
        dialog_parent = None,
        client = None,
        progress_emitter = None,
        log_emitter = None,
        info_bar_emitter = None,
        task_coordinator = None,
        project_name_getter: Callable[[], str] = None,
        debug_mode: bool = False
    ):
        """
        Initialize tool manager with dependencies.

        Args:
            context: ToolContext containing all dependencies (recommended)
            translator: Function to get translated text
            dialog_parent: Parent widget for dialogs
            client: WAAPI client instance
            progress_emitter: Signal for progress updates (current, total, page)
            log_emitter: Signal for log messages (message, page)
            info_bar_emitter: Signal for info bar (type, title, content)
            task_coordinator: TaskCoordinator instance
            project_name_getter: Function to get current project name
            debug_mode: Enable debug logging
        """
        # Handle context-based initialization
        if context is not None:
            self._context = context
        else:
            # Build context from explicit parameters
            self._context = ToolContext(
                translator=translator,
                dialog_parent=dialog_parent,
                project_name_getter=project_name_getter,
                task_coordinator=task_coordinator,
                info_bar_emitter=info_bar_emitter
            )

        # Store additional dependencies
        self._client = client
        self._progress_emitter = progress_emitter
        self._log_emitter = log_emitter

        # Mutable reference container for WAAPI client — allows hot-swap on reconnect
        self._client_ref = [self._client]
        self._client_adapter = _ClientAdapter(self._client_ref, lambda: self._context)
        self._waapi_helper = None

        # Use the full-featured global ToolRegistry singleton (registry.py)
        from .registry import get_registry
        self.registry = get_registry()
        self._initialized = False

    @property
    def context(self) -> ToolContext:
        """Get the tool context"""
        return self._context

    def update_client(self, client) -> None:
        """
        Update the WAAPI client reference.

        All ToolWaapiHelper instances automatically see the new client
        because they share the same mutable reference container.

        Args:
            client: New WAAPI client instance (or None if disconnected)
        """
        self._client = client
        self._client_ref[0] = client

    def initialize(self):
        """Initialize all tools and set up dependencies"""
        if self._initialized:
            return

        from .utils import ToolWaapiHelper

        # Build on_error callback that notifies via info_bar_emitter (no window reference)
        def _on_waapi_error(key: str, level: str):
            if self._context.info_bar_emitter:
                title = self._context.translator(key) if self._context.translator else key
                detail_key = key + '_detail'
                detail = self._context.translator(detail_key) if self._context.translator else ''
                self._context.info_bar_emitter.emit(level, title, detail)
            elif self._log_emitter:
                self._log_emitter.emit(f"[{level.upper()}] {key}", None)

        # Create a single shared WAAPI helper using the mutable reference adapter.
        # Works even if client is None now — update_client() will hot-swap it later.
        def _detected_wwise_version() -> str:
            getter = getattr(self._context, "_wwise_version_getter", None)
            if not callable(getter):
                return ""
            try:
                value = getter()
            except Exception:
                return ""
            return "" if value is None else str(value)

        waapi_helper = ToolWaapiHelper(
            self._client_adapter,
            self._log_callback,
            on_error=_on_waapi_error,
            on_connection_lost=self._context.connection_lost_handler,
            version_getter=_detected_wwise_version,
        )
        self._waapi_helper = waapi_helper

        # Set up all tools from the global registry
        for tool_id in self.registry.get_tool_ids():
            tool = self.registry.get(tool_id)
            if tool is None:
                continue
            self.configure_tool(tool)

        # ------------------------------------------------------------------
        # Warn about tools that are not configured in display_config.json
        # ------------------------------------------------------------------
        display_cfg = self.registry.display_config
        for tool_id in self.registry.get_tool_ids():
            if tool_id not in display_cfg.tool_categories:
                # Try to use the category declared in @register_tool as fallback
                metadata = self.registry.get_metadata(tool_id)
                decorator_category = metadata.category if metadata else "general"
                if decorator_category and decorator_category != "general":
                    display_cfg.tool_categories[tool_id] = decorator_category
                    # Check if this category is defined in display_config.json
                    if decorator_category not in display_cfg.categories:
                        _logger.warning(
                            "Tool '%s' declares custom category '%s' which is "
                            "not defined in display_config.json categories. "
                            "A fallback category will be created automatically. "
                            "Consider adding '%s' to display_config.json for "
                            "proper display name, icon, and order.",
                            tool_id, decorator_category, decorator_category,
                        )
                    else:
                        _logger.info(
                            "Tool '%s' not in display_config.json "
                            "tool_categories; using decorator category '%s' "
                            "as fallback.",
                            tool_id, decorator_category,
                        )
                else:
                    _logger.warning(
                        "Tool '%s' is registered but has no entry in "
                        "display_config.json. It will appear in the first "
                        "category with order=999. Consider adding it to "
                        "display_config.json.",
                        tool_id,
                    )
            if tool_id not in display_cfg.tool_orders:
                _logger.info(
                    "Tool '%s' has no explicit order in display_config.json; "
                    "defaulting to 999.",
                    tool_id,
                )

        self._initialized = True

    def configure_tool(self, tool) -> None:
        """Inject current manager dependencies into a tool instance."""
        if self._waapi_helper is None:
            self.initialize()
        if self._waapi_helper is not None:
            tool.set_waapi_helper(self._waapi_helper)
        tool.set_context(self._context)
        tool.set_logger(self._log_callback)
        tool.set_progress_callback(self._progress_callback)

    def create_execution_tool(self, tool_id: str, params: Optional[dict] = None):
        """Create a fresh tool instance for execution without caching it."""
        if not self._initialized:
            self.initialize()
        tool = self.registry.create_tool_instance(tool_id)
        if tool is None:
            return None
        self.configure_tool(tool)
        if params:
            tool.apply_params_snapshot(params)
        return tool

    def _progress_callback(self, current: int, total: int, page=None):
        """Progress callback for tools"""
        if self._progress_emitter:
            self._progress_emitter.emit(current, total, page)

    def _log_callback(self, message: str, page=None):
        """Log callback for tools"""
        if self._log_emitter:
            self._log_emitter.emit(message, page)

    def _debug_log(self, message: str):
        """Debug log for Tool Manager (controlled by unified logging level)"""
        _logger.debug(message)

    def register_tool(self, tool: BaseTool):
        """
        Register a tool instance with the manager.

        NOTE: With the unified ToolRegistry, tools are discovered and registered
        automatically via @register_tool decorator. This method is kept for
        backward compatibility with code that manually registers tool instances.

        The global registry stores ToolMetadata (not instances). Manual instances
        are cached locally so they can be retrieved via registry.get().

        Args:
            tool: BaseTool instance
        """
        # Store manually-registered instances via the public API
        self.registry.cache_instance(tool.tool_id, tool)

    def get_tool_order(self, tool_id: str) -> int:
        """
        Get display order for a tool from order config

        Args:
            tool_id: Tool identifier

        Returns:
            Display order (lower = shown first, default=999)
        """
        return self.registry.display_config.get_tool_order(tool_id, default=999)

    def get_all_tool_ids(self) -> List[str]:
        """
        Get all registered tool IDs

        Returns:
            List of tool IDs
        """
        return self.registry.get_tool_ids()

    def get_tool_metadata(self, tool_id: str):
        """
        Get tool metadata by ID

        Args:
            tool_id: Tool identifier

        Returns:
            ToolMetadata or None if not found
        """
        return self.registry.get_metadata(tool_id)

    def dispose(self) -> None:
        """Release cached tool instances and external dependency references."""
        try:
            self.registry.dispose_instances()
        except Exception as e:
            _logger.warning("Failed to dispose tool registry instances: %s", e)

        self.update_client(None)
        self._waapi_helper = None
        self._progress_emitter = None
        self._log_emitter = None
        self._context = None
        self._client_adapter = None
        self._initialized = False


# Global tool manager instance
_tool_manager: Optional[ToolManager] = None


def get_tool_manager() -> Optional[ToolManager]:
    """Get the global tool manager instance"""
    return _tool_manager


def init_tool_manager(
    context: ToolContext = None,
    **kwargs
) -> ToolManager:
    """
    Initialize the global tool manager.

    Args:
        context: ToolContext containing all dependencies
        **kwargs: Additional arguments passed to ToolManager

    Returns:
        ToolManager instance
    """
    global _tool_manager
    if _tool_manager is None:
        _tool_manager = ToolManager(context=context, **kwargs)
    return _tool_manager


def reset_tool_manager() -> None:
    """Dispose and clear the global tool manager instance."""
    global _tool_manager
    if _tool_manager is not None:
        _tool_manager.dispose()
        _tool_manager = None
