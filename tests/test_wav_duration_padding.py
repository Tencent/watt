"""Real broadcast WAVs may have odd-sized ID3 chunks before their samples."""
import struct
import wave

import pytest

from watt.core.audio_utils import get_wav_duration
from watt.core.wapi.audio_utils import get_wav_duration as legacy_duration


def chunk(tag, body):
    return struct.pack("<4sI", tag, len(body)) + body + bytes(len(body) % 2)


def broadcast_wave():
    body = (b"WAVE" + chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 48000, 96000, 2, 16))
            + chunk(b"bext", bytes(602)) + chunk(b"id3 ", bytes(1055)) + chunk(b"junk", bytes(28))
            + chunk(b"data", bytes(248676)) + chunk(b"LIST", bytes(24)))
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_odd_chunk_does_not_hide_data(tmp_path):
    path = tmp_path / "horn.wav"
    path.write_bytes(broadcast_wave())
    with wave.open(str(path), "rb") as stream:
        duration = stream.getnframes() / stream.getframerate()
    assert get_wav_duration(path) == legacy_duration(path) == duration == 2.590375


@pytest.mark.parametrize("corrupt", [
    lambda raw: raw[:-64],
    lambda raw: raw[:16] + b"\xff" * 4 + raw[20:],
    lambda raw: raw.replace(b"id3 ", b"data", 1)[:96],
    lambda raw: raw[:4] + struct.pack("<I", 12) + raw[8:],
])
def test_truncated_or_out_of_bounds_chunks_are_not_durations(tmp_path, corrupt):
    path = tmp_path / "bad.wav"
    path.write_bytes(corrupt(broadcast_wave()))
    assert get_wav_duration(path) == 0
