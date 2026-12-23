"""Streaming measurements of the original WAV. No Wwise gains or thresholds."""

from functools import lru_cache
import math
import struct

import numpy as np
import soundfile as sf


ALGORITHM = "bs1770-k-400ms-hop100ms-samplepeak-v1"
_METRICS = ("lufs_i", "momentary_max", "sample_peak")
_PARTIAL = {"silence", "below_absolute_gate", "too_short", "unknown_channel_layout", "unsupported_sample_rate"}
_ABSOLUTE_GATE = 10 ** ((-70 + 0.691) / 10)


def cacheable(value):
    """Validate both fresh measurements and untrusted JSON read from the disk cache."""
    if not isinstance(value, dict) or value.get("algorithm") != ALGORITHM:
        return False
    if set(value) != {*_METRICS, "algorithm", "duration", "channels", "sample_rate", "status_codes"}:
        return False
    if any(type(value[k]) is not int or value[k] <= 0 for k in ("sample_rate", "channels")):
        return False
    if type(value["duration"]) is not float or not math.isfinite(value["duration"]) or value["duration"] <= 0:
        return False
    codes = value["status_codes"]
    if not isinstance(codes, list) or any(type(code) is not str or code not in _PARTIAL for code in codes):
        return False
    if any(value[k] is not None and (type(value[k]) is not float or not math.isfinite(value[k])) for k in _METRICS):
        return False
    if (value["sample_peak"] is None) != ("silence" in codes):
        return False
    if codes:
        return value["lufs_i"] is None and (value["momentary_max"] is None or codes == ["below_absolute_gate"])
    return value["lufs_i"] is not None and value["momentary_max"] is not None


def _channel_weights(path, audio):
    if audio.format == "WAV":
        return (1.0,) * audio.channels if audio.channels in (1, 2) else None
    # WAVEFORMATEXTENSIBLE uses speaker-mask order. Only recognise standard
    # mono, stereo, 3.0, quad, 5.0 and 5.1 (rear or side pair), plus LFE.
    with open(path, "rb") as stream:
        header = stream.read(12)
        if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            return None
        for _ in range(128):
            chunk = stream.read(8)
            if len(chunk) < 8:
                return None
            tag, size = struct.unpack("<4sI", chunk)
            if tag == b"fmt ":
                fmt = stream.read(min(size, 40))
                if len(fmt) < 40 or fmt[:2] != b"\xfe\xff":
                    return None
                mask = struct.unpack_from("<I", fmt, 20)[0]
                if (mask & ~8) not in (4, 3, 7, 0x33, 0x603, 0x37, 0x607):
                    return None
                weights = tuple(0.0 if bit == 8 else 1.41 if bit > 8 else 1.0
                                for bit in (1, 2, 4, 8, 16, 32, 512, 1024) if mask & bit)
                return weights if len(weights) == audio.channels else None
            stream.seek(size + (size & 1), 1)
    return None


@lru_cache(maxsize=8)
def _weighting(rate):
    """BS.1770 Annex 1 tables 1–2, with libebur128's sample-rate adaptation.

    NumPy FFT overlap-save avoids a Python loop per sample or a SciPy
    dependency. The slowest pole (38 Hz RLB) decays by over 400 dB in
    the discarded 200 ms prefix. Keep history between blocks, never
    count the padded tail as programme material.
    """
    overlap = math.ceil(rate / 5)
    size = 1 << (2 * overlap - 1).bit_length()

    def response(frequency, q, shelf=False):
        k = math.tan(math.pi * frequency / rate)
        a0 = 1 + k / q + k * k
        a = [1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
        if shelf:
            high = 10 ** (3.999843853973347 / 20)
            mid = high ** 0.4996667741545416 * k / q
            b = [(high + mid + k * k) / a0, 2 * (k * k - high) / a0, (high - mid + k * k) / a0]
        else:
            b = [1, -2, 1]
        return np.fft.rfft(b, size) / np.fft.rfft(a, size)

    shelf = response(1681.974450955533, 0.7071752369554196, True)
    rlb = response(38.13547087602444, 0.5003270373238773)
    return size, overlap, shelf * rlb


def _lufs(power):
    return -0.691 + 10 * math.log10(power) if power > 0 else None


def _start(index, rate):
    # Round the absolute 100 ms grid to avoid drift at e.g. 11025 Hz.
    return (index * rate + 5) // 10


def _scan(path, audio, result, is_cancelled):
    rate = audio.samplerate
    codes = result["status_codes"]
    weights = _channel_weights(path, audio)
    window = round(0.4 * rate)
    if weights is None:
        codes.append("unknown_channel_layout")
    if not 8000 <= rate <= 384000:
        codes.append("unsupported_sample_rate")
    if audio.frames < window:
        codes.append("too_short")

    if not codes:
        size, overlap, response = _weighting(rate)
        history = np.zeros((overlap, audio.channels))
        pending = np.empty(0)
        pending_start = 0
        windows = []
        block_size = size - overlap
        last = ((audio.frames - window) * 10 + 4) // rate
        programme_end = _start(last, rate) + window
    else:
        # Peak is still meaningful if the LUFS measurement is unavailable.
        block_size = max(1, 65536 // audio.channels)
    peak = 0.0
    frames = 0
    for block in audio.blocks(blocksize=block_size, dtype="float64", always_2d=True):
        if is_cancelled and is_cancelled():
            raise InterruptedError("Operation cancelled.")
        if not np.isfinite(block).all():
            codes.append("invalid_samples")
            return
        peak = max(peak, float(np.max(np.abs(block))))
        offset = frames
        frames += len(block)
        if codes or offset >= programme_end:
            continue
        # A transient after the last complete window contributes to peak
        # alone. Keep it out of the FFT even at floating-point noise levels.
        block = block[:programme_end - offset]
        padded = np.concatenate((history, block))
        history = padded[-overlap:]
        energy = np.zeros(len(block))
        for channel, weight in enumerate(weights):
            if weight:
                spectrum = np.fft.rfft(padded[:, channel], size)
                filtered = np.fft.irfft(spectrum * response)[overlap:len(padded)]
                energy += weight * filtered ** 2
        pending = np.concatenate((pending, energy))
        start = 0
        while start + window <= len(pending):
            windows.append(float(pending[start:start + window].mean()))
            start = _start(len(windows), rate) - pending_start
        pending = pending[start:]
        pending_start += start
    if frames != audio.frames or not frames:
        codes.append("read_error")
    elif not peak:
        codes.append("silence")
    else:
        result["sample_peak"] = 20 * math.log10(peak)
        if codes:
            return
        powers = np.asarray(windows)
        if not np.isfinite(powers).all():
            codes.append("invalid_samples")
            return
        result["momentary_max"] = _lufs(powers.max())
        audible = powers[powers > _ABSOLUTE_GATE]
        if audible.size == 0:
            codes.append("below_absolute_gate")
            return
        relative_gate = audible.mean() / 10
        result["lufs_i"] = _lufs(audible[audible > relative_gate].mean())


def measure(path, is_cancelled=None):
    """Measure gated LUFS-I, maximum 400 ms LUFS and sample peak in dBFS.

    Undefined values are JSON null. Preserve positive floating-point peaks
    and include every channel for peak, including any LFE omitted from LUFS.
    """
    if is_cancelled and is_cancelled():
        raise InterruptedError("Operation cancelled.")
    result = dict.fromkeys((*_METRICS, "duration", "channels", "sample_rate"))
    result.update(algorithm=ALGORITHM, status_codes=[])
    try:
        with sf.SoundFile(path) as audio, np.errstate(over="raise", invalid="raise"):
            if audio.format not in ("WAV", "WAVEX", "RF64"):
                result["status_codes"].append("read_error")
                return result
            result.update(
                duration=audio.frames / audio.samplerate, channels=audio.channels, sample_rate=audio.samplerate
            )
            _scan(path, audio, result, is_cancelled)
    except InterruptedError:
        raise
    except FloatingPointError:
        result["status_codes"].append("invalid_samples")
    except (OSError, sf.SoundFileError, ValueError):
        result["status_codes"].append("read_error")
    return result
