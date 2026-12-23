"""
WATT - Wwise Automation & Testing Tools
Copyright (C) 2026 Tencent
SPDX-License-Identifier: Apache-2.0

A modular toolkit for automating Wwise workflows.
"""

from .config import VERSION, BUILD_TIME, DEFAULT_SETTINGS

__version__ = VERSION

__all__ = [
    # Version info
    'VERSION',
    'BUILD_TIME',
    '__version__',
    # Config
    'DEFAULT_SETTINGS',
    # Core utilities
    'get_wav_channels',
    'get_wav_rms',
    'convert_wav_to_mono',
    'WWISE_VERSION_PROPERTIES',
    # i18n
    'get_text',
    'set_language',
    'get_language',
    'register_texts',
    # Tools
    'BaseTool',
]


def __getattr__(name):
    """Lazily expose compatibility symbols without importing UI-heavy modules."""
    if name in {'get_wav_channels', 'get_wav_rms', 'convert_wav_to_mono', 'WWISE_VERSION_PROPERTIES'}:
        from . import core
        return getattr(core, name)
    if name in {'get_text', 'set_language', 'get_language', 'register_texts'}:
        from . import i18n
        return getattr(i18n, name)
    if name == 'BaseTool':
        from .tools.base_tool import BaseTool
        return BaseTool
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
