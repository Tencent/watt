"""
Threading utilities for WATT tools.

The Qt-based TaskCoordinator/ToolRunnable machinery was retired together
with the Widgets shell; the WebView runtime executes tools on plain
``threading.Thread`` workers (see webui/runtime.py). What remains here is
the shared exception type and the debug-logging gate used by tools/utils.py.
"""

import logging

# Optional import - may not be available when tools module is used standalone
try:
    from watt.utils import get_logger
    _logger = get_logger()
except ImportError:
    # Fallback to standard logging when watt package is not available
    _logger = logging.getLogger(__name__)
    _logger.addHandler(logging.NullHandler())


# ---------------------------------------------------------------------------
# Unified exception model for tool execution
# ---------------------------------------------------------------------------
class ToolExecutionError(Exception):
    """Structured exception for tool execution failures.

    Provides both a user-facing message (for InfoBar / UI) and an optional
    debug message (for logs / traceback).  The ``recoverable`` flag tells
    the caller whether the error is expected (e.g. validation failure) or
    unexpected (e.g. crash).

    Attributes:
        user_message:  Short, translatable message shown to the end user.
        debug_message: Detailed technical message for developer logs.
        recoverable:   True if the error is expected and non-fatal.
    """
    def __init__(
        self,
        user_message: str,
        debug_message: str = "",
        recoverable: bool = False,
    ):
        super().__init__(user_message)
        self.user_message = user_message
        self.debug_message = debug_message or user_message
        self.recoverable = recoverable


# Global debug mode flag for threading module
_DEBUG_MODE = False


def set_threading_debug_mode(enabled: bool):
    """Set debug mode for threading module logging

    Args:
        enabled: True to enable verbose debug logs, False to disable
    """
    global _DEBUG_MODE
    _DEBUG_MODE = enabled


def _debug_print(message: str):
    """Print debug message only when debug mode is enabled

    Args:
        message: Debug message to print
    """
    if _DEBUG_MODE:
        _logger.debug(message)
