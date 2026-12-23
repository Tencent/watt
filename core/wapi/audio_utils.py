"""Compatibility imports. All audio reads and writes share the same implementation."""
from ..audio_utils import convert_wav_to_mono, get_wav_channels, get_wav_duration, get_wav_rms

__all__ = ["convert_wav_to_mono", "get_wav_channels", "get_wav_duration", "get_wav_rms"]
