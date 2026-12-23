"""
Audio processing utilities for WATT
"""
from __future__ import annotations
import os
import struct
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf


def get_wav_channels(wav_path: str) -> int:
    """
    Get the number of channels in a WAV file.

    Args:
        wav_path: Path to the WAV file

    Returns:
        Number of channels, or 0 if file cannot be read
    """
    try:
        info = sf.info(wav_path)
        return info.channels
    except Exception:
        return 0


def get_wav_rms(wav_path: str, is_cancelled: Optional[Callable[[], bool]] = None,
                block_size: int = 65536) -> Optional[float]:
    """
    Calculate the RMS loudness of a WAV file in dBFS.

    Args:
        wav_path: Path to the WAV file
        is_cancelled: Optional callback checked between audio blocks
        block_size: Number of frames to read per block

    Returns:
        RMS value in dBFS, or None if calculation fails/cancels
    """
    try:
        sum_squares = 0.0
        sample_count = 0
        for block in sf.blocks(wav_path, blocksize=block_size, dtype='float64'):
            if is_cancelled and is_cancelled():
                return None
            if len(block.shape) > 1:
                block = np.mean(block, axis=1)
            sum_squares += float(np.sum(block ** 2))
            sample_count += int(block.size)
        if sample_count == 0 or not np.isfinite(sum_squares):
            return None
        rms = np.sqrt(sum_squares / sample_count)
        if rms > 0:
            dbfs = 20 * np.log10(rms)
            return min(0.0, float(dbfs))
        return -100.0
    except Exception:
        return None


def convert_wav_to_mono(wav_path: str, mode: str = 'downmix',
                        is_cancelled: Optional[Callable[[], bool]] = None) -> bool:
    """
    Convert a WAV file to mono with a verified adjacent .watt-mono-*.bak backup.
    Refuse unsupported metadata and encoding layouts without touching the original.

    Args:
        wav_path: Path to the WAV file
        mode: Conversion mode - 'downmix', 'left', or 'right'
        is_cancelled: Optional callback checked between blocks and before publication

    Returns:
        True if conversion successful, False otherwise
    """
    from .mono_wav import convert_batch, inspect_wav
    try:
        if mode not in ("downmix", "left", "right") or (is_cancelled and is_cancelled()):
            return False
        path = Path(wav_path)
        if path.is_symlink():
            return False
        path = path.resolve()
        if get_wav_channels(str(path)) == 1:
            return True
        convert_batch([inspect_wav(path, is_cancelled)], mode, is_cancelled)
        return True
    except Exception:
        return False


def get_wav_duration(wav_path: str, debug_callback: Optional[Callable] = None) -> float:
    """
    Get the duration of a WAV file in seconds.

    Reads the WAV file header directly for efficiency.

    Args:
        wav_path: Path to the WAV file
        debug_callback: Optional callback for debug logging

    Returns:
        Duration in seconds, or 0.0 if file cannot be read
    """
    try:
        with open(wav_path, "rb") as stream:
            signature, length, kind = struct.unpack("<4sI4s", stream.read(12))
            end = 8 + length
            if signature != b"RIFF" or kind != b"WAVE" or end > os.fstat(stream.fileno()).st_size:
                return 0.0
            byte_rate = 0
            while stream.tell() + 8 <= end:
                tag, size = struct.unpack("<4sI", stream.read(8))
                payload = stream.tell()
                if payload + size > end:
                    return 0.0
                if tag == b"fmt ":
                    if size < 16 or byte_rate:
                        return 0.0
                    byte_rate = struct.unpack_from("<I", stream.read(12), 8)[0]
                elif tag == b"data":
                    return size / byte_rate if byte_rate else 0.0
                # RIFF chunk sizes exclude the word-alignment byte, including
                # for embedded ID3 metadata and extended fmt sections.
                stream.seek(payload + size + (size & 1))
    except (OSError, ValueError, TypeError, struct.error) as error:
        if debug_callback:
            debug_callback(f"Error reading WAV duration: {error}")
    return 0.0
