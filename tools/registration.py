"""
Tool registration module - Initialize and register all tools using auto-discovery

This module provides a simplified registration mechanism that automatically
discovers and registers all tools decorated with @register_tool.
"""

from .manager import ToolManager, init_tool_manager
from .base_tool import ToolContext

try:
    from watt.utils import get_logger as _get_logger
    _logger = _get_logger()
except ImportError:
    import logging
    _logger = logging.getLogger(__name__)


def register_all_tools(tool_manager: ToolManager):
    """
    Trigger auto-discovery on the global ToolRegistry singleton.

    Tools are registered via the @register_tool decorator during import.
    This function simply ensures discovery has run so all decorated tools
    are available in the registry that ToolManager already holds.

    Args:
        tool_manager: ToolManager instance (holds the global registry)
    """
    # Trigger discovery on the shared registry (no-op if already discovered)
    tool_manager.registry._ensure_discovered()
    _logger.info(f"Discovered {len(tool_manager.registry.get_tool_ids())} tools via auto-discovery")


def initialize_tools(
    context: ToolContext = None,
    **kwargs
):
    """
    Initialize all tools with dependencies.

    This is the main entry point for tool initialization. It creates
    a ToolManager, discovers and registers all tools, and initializes them.

    Usage::

        context = ToolContext(
            translator=window.t,
            dialog_parent=window,
            project_name_getter=lambda: window.current_project_name,
            task_coordinator=window.task_coordinator,
            info_bar_emitter=window.show_info_bar_signal,
            ...
        )
        tool_manager = initialize_tools(context=context)

    Args:
        context: ToolContext containing all dependencies
        **kwargs: Additional arguments passed to ToolManager

    Returns:
        ToolManager instance
    """
    tool_manager = init_tool_manager(context=context, **kwargs)
    register_all_tools(tool_manager)
    tool_manager.initialize()
    return tool_manager
