"""
Tools module - Contains all tool-related functionality

This module uses auto-discovery for tool registration.
Tools are automatically discovered and registered when decorated with @register_tool.

Public API (for tool developers):
    - BaseTool: Base class for all tools
    - ToolContext: Dependency injection context
    - ToolExecutionError: Standard error for tool execution failures
    - ToolResult: Standard return type for tool execution
    - register_tool: Decorator to register a tool class

Framework API (for app initialization and internal use):
    - ToolWaapiHelper, ToolUndoHelper: Injected automatically by framework
    - ToolRegistry, ToolManager: Framework-level management
    - initialize_tools: App entry point for tool system bootstrap
- DisplayConfig, CategoryInfo: Display/category configuration
    - DisplayState, get_display_state: UI display state management
"""

# --- Public API (for tool developers) ---
from .base_tool import BaseTool, ToolContext
from .execution_context import ToolExecutionContext
from .threading import ToolExecutionError
from .utils import ToolResult
from .registry import register_tool

# --- Framework API (for app initialization and internal use) ---
from .utils import ToolWaapiHelper, ToolUndoHelper
from .registry import ToolRegistry, CategoryInfo, DisplayConfig
from .manager import ToolManager, get_tool_manager, init_tool_manager
from .registration import register_all_tools, initialize_tools
from .display_state import DisplayState, get_display_state

__all__ = [
    # ===================================================================
    # Public API — for tool developers
    # ===================================================================
    # These are the only symbols most tool authors need to import.
    #
    # Typical usage:
    #   from watt.tools import BaseTool, register_tool, ToolResult
    #
    #   @register_tool(
    #       tool_id="my_tool",
    #       display_name="tool.my_tool.name",
    #       description="tool.my_tool.desc",
    #       help_key="tool.my_tool.help",
    #   )
    #   class MyTool(BaseTool):
    #       def execute(self, page) -> ToolResult:
    #           ...
    # -------------------------------------------------------------------
    'BaseTool',              # Base class for all tools
    'ToolContext',           # Dependency injection context (for type hints)
    'ToolExecutionContext',  # Headless-compatible execution context
    'ToolExecutionError',    # Standard error raised on execution failure
    'ToolResult',            # Standard return type from execute()
    'register_tool',         # Decorator to register a tool class

    # ===================================================================
    # Framework API — for app initialization and internal use
    # ===================================================================
    # Tool developers generally do NOT need these. They are used by the
    # main application and framework internals.
    # -------------------------------------------------------------------

    # Helpers (injected automatically into tools by the framework)
    'ToolWaapiHelper',       # WAAPI call helper (auto-injected via BaseTool)
    'ToolUndoHelper',        # Undo group helper (auto-injected via BaseTool)

    # Registry and configuration
    'ToolRegistry',          # Singleton registry holding all tool metadata
    'CategoryInfo',          # Category descriptor dataclass
    'DisplayConfig',         # Display/order configuration from JSON

    # Manager
    'ToolManager',           # Tool lifecycle manager
    'get_tool_manager',      # Get global ToolManager instance
    'init_tool_manager',     # Initialize global ToolManager

    # Bootstrap
    'register_all_tools',    # Trigger auto-discovery on registry
    'initialize_tools',      # Main entry point for tool system init

    # Display state
    'DisplayState',          # UI display state for tool panels
    'get_display_state',     # Get global DisplayState instance
]
