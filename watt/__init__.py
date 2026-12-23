"""Expose the source checkout as watt when invoked inside a renamed clone."""
from pathlib import Path

# Keep one source tree for both the package and the PyInstaller entry point.
__path__ = [str(Path(__file__).resolve().parents[1])]

from watt._package import (
    BUILD_TIME as BUILD_TIME,
    DEFAULT_SETTINGS as DEFAULT_SETTINGS,
    VERSION as VERSION,
    __all__ as __all__,
    __getattr__ as __getattr__,
    __version__ as __version__,
)
