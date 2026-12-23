"""
WATT Configuration and Constants

Note: Tool definitions are managed by the ToolRegistry auto-discovery mechanism.
"""
from dataclasses import dataclass
from typing import Any, Optional

# Import version info from separate file (no third-party dependencies)
from watt.version import BUILD_TIME, VERSION

__all__ = [
    "BUILD_TIME", "DEFAULT_SETTINGS", "RELEASED_WWISE_YEARS", "SUPPORTED_WWISE_YEARS",
    "ToolInfo", "UIConfig", "VERSION", "get_tool_by_id",
]

# ==================== Supported Wwise versions ====================
# Audiokinetic 没有发布 2020。下拉只列实际发行的大版本，不按本机安装情况裁剪。
# 这里刻意不 import watt.core.waapi_compat：watt/__init__.py 会 import config，
# 顶层 import 会触发循环导入，故用纯字面量元组。
RELEASED_WWISE_YEARS = ('2017', '2018', '2019', '2021',
                        '2022', '2023', '2024', '2025', '2026')
SUPPORTED_WWISE_YEARS = RELEASED_WWISE_YEARS

# Default settings
DEFAULT_SETTINGS = {
    'language': 'zh',
    'theme': 'auto',  # 'light', 'dark', 'auto'
    'wwise_version': '2022',
    'waapi_delay': 0.1,  # seconds
    'connect_timeout': 10,  # seconds
    'debug_mode': False,
    'disable_visual_effects': False,  # Disable QGraphicsDropShadowEffect for performance debugging
    'auto_clear_log': False,
}


@dataclass
class ToolInfo:
    """Information about a tool"""
    icon: Any
    name_key: str
    desc_key: str
    tool_id: str  # String-based tool ID


def get_tool_by_id(tool_id: str) -> Optional[ToolInfo]:
    """
    Get tool info by ID.

    This function now delegates to ToolRegistry for auto-discovered tools.

    Args:
        tool_id: Tool ID

    Returns:
        ToolInfo or None if not found
    """
    # Import here to avoid circular imports
    from watt.tools.registry import ToolRegistry
    metadata = ToolRegistry().get_metadata(tool_id)
    if metadata:
        return ToolInfo(
            icon=metadata.icon,
            name_key=metadata.display_name,
            desc_key=metadata.description,
            tool_id=metadata.tool_id
        )
    return None


# ==================== UI Configuration ====================

class UIConfig:
    """UI configuration constants for consistent styling across the application"""

    class Banner:
        """Banner widget responsive layout thresholds"""
        THRESHOLD_SHOW_ALL = 420
        THRESHOLD_HIDE_LABEL = 350
        THRESHOLD_HIDE_STATUS = 280
        THRESHOLD_HIDE_COMBO = 200

    class Animation:
        """Animation parameters"""
        PROGRESS_DURATION = 400
        EASING_CURVE = "OutQuad"

    class Layout:
        """Layout margins and spacing"""
        MAIN_MARGINS = (36, 20, 36, 20)
        MAIN_SPACING = 12
        TOOL_CARD_SIZE = (320, 80)
        ICON_CONTAINER_SIZE = (48, 48)
        ICON_WIDGET_SIZE = (26, 26)
        STATUS_RING_SIZE = (24, 24)  # 状态环原始尺寸

    class Colors:
        """Color constants"""
        DISCONNECTED = "#d1d5db"
        CONNECTED = "#10b981"

    class Button:
        """Button dimensions"""
        CONNECT_BUTTON_SIZE = (100, 28)

    class Text:
        """Text labels fixed width"""
        VERSION_LABEL_WIDTH = 75
