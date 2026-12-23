"""Independent BS.1770 vectors, layout evidence and raw WAV cache behaviour."""
import json
import math
import sqlite3
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from watt.tools import wav_analysis
from watt.tools.check_loudness import metrics


def tone(rate=48000, frequency=1000):
    return 0.1 * np.sin(np.arange(rate) * 2 * np.pi * frequency / rate)


def write(tmp_path, samples, rate=48000, fmt="WAV"):
    path = tmp_path / "audio.wav"
    sf.write(path, samples, rate, format=fmt, subtype="FLOAT")
    return path


def read(path):
    measured = metrics.measure(path)
    assert measured["algorithm"] == metrics.ALGORITHM
    assert json.loads(json.dumps(measured, allow_nan=False)) == measured
    assert metrics.cacheable(measured)
    return measured


@pytest.mark.parametrize("rate", [8000, 11025, 44100, 48000, 96000, 192000])
def test_reference_tone_and_independent_stereo_channels(tmp_path, rate):
    x = tone(rate)
    mono = read(write(tmp_path, x, rate))
    assert mono["status_codes"] == []
    assert mono["channels"] == 1 and mono["sample_rate"] == rate and mono["duration"] == 1
    assert mono["lufs_i"] == pytest.approx(-23, abs=0.25)
    if rate == 48000:
        assert mono["lufs_i"] == pytest.approx(-23.003638375, abs=1e-6)
        assert mono["momentary_max"] == pytest.approx(-23.003595561, abs=1e-6)
    stereo = read(write(tmp_path, np.column_stack((x, -x)), rate))
    assert stereo["lufs_i"] - mono["lufs_i"] == pytest.approx(10 * math.log10(2))
    assert stereo["sample_peak"] == mono["sample_peak"]


def test_low_frequency_gating_and_continuous_filter_state(tmp_path):
    # Values calculated independently with the two 48 kHz difference
    # equations in BS.1770 Annex 1 Tables 1 and 2. No runtime SciPy dependency.
    x = tone(frequency=63)
    path = write(tmp_path, np.concatenate([x * 0.01, x * 1e-5, x, x * 0.01, x * 1e-5, x * 0.3]))
    result = read(path)
    assert result["lufs_i"] == pytest.approx(-29.493043527, abs=1e-6)
    assert result["momentary_max"] == pytest.approx(-26.340451116, abs=1e-6)
    assert result["sample_peak"] == pytest.approx(-20, abs=1e-6)


def test_window_boundaries_no_tail_padding_and_no_peak_clamp(tmp_path):
    short = read(write(tmp_path, tone()[:19199]))
    assert short["status_codes"] == ["too_short"]
    assert short["lufs_i"] is None and short["momentary_max"] is None
    assert short["sample_peak"] == pytest.approx(-20)
    complete = tone()[:19200]
    one = read(write(tmp_path, complete))
    assert one["lufs_i"] == one["momentary_max"]
    tail = read(write(tmp_path, np.append(complete, [1.25])))
    assert tail["lufs_i"] == pytest.approx(one["lufs_i"], abs=1e-8)
    assert tail["sample_peak"] == pytest.approx(20 * math.log10(1.25))
    transient = read(write(tmp_path, np.append(np.zeros(19200), [1])))
    assert transient["lufs_i"] is transient["momentary_max"] is None
    assert transient["sample_peak"] == 0


def test_silence_and_gated_noise_are_not_fabricated_loudness(tmp_path):
    result = read(write(tmp_path, np.zeros(48000)))
    assert result["status_codes"] == ["silence"]
    assert result["lufs_i"] is result["momentary_max"] is result["sample_peak"] is None
    quiet = read(write(tmp_path, tone() * 0.001))
    assert quiet["lufs_i"] is None and quiet["status_codes"] == ["below_absolute_gate"]
    assert quiet["momentary_max"] == pytest.approx(-83.0036, abs=0.001)
    assert quiet["sample_peak"] == pytest.approx(-80)
    slow = read(write(tmp_path, tone(4000), 4000))
    assert slow["status_codes"] == ["unsupported_sample_rate"] and slow["lufs_i"] is None


def test_multichannel_requires_speaker_mask_and_excludes_lfe_only_for_lufs(tmp_path):
    data = np.zeros((48000, 6))
    data[:, 3] = tone() * 5
    unknown = read(write(tmp_path, data))
    assert unknown["status_codes"] == ["unknown_channel_layout"]
    assert unknown["lufs_i"] is unknown["momentary_max"] is None
    assert unknown["sample_peak"] == pytest.approx(20 * math.log10(0.5))
    lfe = read(write(tmp_path, data, fmt="WAVEX"))
    assert lfe["status_codes"] == ["below_absolute_gate"]
    assert lfe["lufs_i"] is None and lfe["sample_peak"] == unknown["sample_peak"]
    data[:, 4] = tone()
    surround = read(write(tmp_path, data, fmt="WAVEX"))
    assert surround["lufs_i"] == pytest.approx(-23.003638375 + 10 * math.log10(1.41), abs=1e-6)
    assert surround["sample_peak"] == unknown["sample_peak"]


def test_cancellation_stops_during_stream(tmp_path):
    path = write(tmp_path, np.tile(tone(), 3))
    cancel = Mock(side_effect=[False, False, True])
    with pytest.raises(InterruptedError):
        metrics.measure(path, cancel)
    assert cancel.call_count == 3


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(wav_analysis, "get_cache_dir", lambda: tmp_path)
    return lambda: wav_analysis.WavMeasurements("loudness", metrics.measure, lambda: False)


def test_raw_metrics_reused_without_sharing_mutable_status_or_gain(tmp_path, cache, monkeypatch):
    path = write(tmp_path, tone() * 20)
    cold = cache()
    first = cold.get(path)
    assert first["sample_peak"] > 0
    first["status_codes"].append("specific_to_this_sound")
    first["static_gain_db"] = 6
    clean = cold.get(path)
    assert clean == metrics.measure(path)
    assert cold.stats == {"analyzed": 1, "disk_hits": 0, "memory_hits": 1, "failed": 0}
    cold.close()
    warm = cache()
    assert warm.get(path) == clean and warm.stats["disk_hits"] == 1
    warm.close()
    monkeypatch.setattr(metrics, "ALGORITHM", "changed-filter")
    changed = cache()
    assert changed.get(path)["algorithm"] == "changed-filter" and changed.stats["analyzed"] == 1
    changed.close()


def test_invalid_json_and_invalid_shape_are_recomputed_even_with_valid_checksum(tmp_path, cache):
    path = write(tmp_path, tone()[:100])
    for bad in ("{", '{"channels": "invalid"}', "NaN"):
        cold = cache()
        expected = cold.get(path)
        assert expected["status_codes"] == ["too_short"]
        cold.close()
        db = sqlite3.connect(next(tmp_path.glob("*.sqlite3")))
        try:
            fingerprint, content = db.execute("SELECT fingerprint, content FROM measurements").fetchone()
            checksum = wav_analysis._digest(fingerprint + repr((content, bad)))
            db.execute("UPDATE measurements SET value=?, checksum=?", (bad, checksum))
            db.commit()
        finally:
            db.close()
        rebuilt = cache()
        assert rebuilt.get(path) == expected and rebuilt.stats["analyzed"] == 1
        rebuilt.close()


def test_invalid_samples_and_unreadable_files_do_not_populate_cache(tmp_path, cache):
    path = write(tmp_path, np.array([0, np.nan]))
    for status in ("invalid_samples", "read_error"):
        if status == "read_error":
            path.write_bytes(b"corrupt")
        measured = metrics.measure(path)
        assert status in measured["status_codes"]
        assert not metrics.cacheable(measured)
        json.dumps(measured, allow_nan=False)
        c = cache()
        assert c.get(path) is c.get(path) is None
        assert c.stats["analyzed"] == c.stats["failed"] == 2
        c.close()
