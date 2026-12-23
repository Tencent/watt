"""
WATT Core Module
Contains audio processing utilities and Wwise version mappings
"""

from .audio_utils import get_wav_channels, get_wav_rms, convert_wav_to_mono, get_wav_duration
from .wwise_version import WWISE_VERSION_PROPERTIES, get_property_name, get_version_properties
from .sound_engine import SoundEngineManager, GameObject, PathPoint

__all__ = [
    'get_wav_channels',
    'get_wav_rms',
    'convert_wav_to_mono',
    'get_wav_duration',
    'WWISE_VERSION_PROPERTIES',
    'get_property_name',
    'get_version_properties',
    'SoundEngineManager',
    'GameObject',
    'PathPoint',
]
