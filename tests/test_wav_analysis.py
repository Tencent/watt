"""Persistent raw WAV measurements shared by online and saved-project checks."""
import os
import sqlite3
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from watt.core.audio_utils import get_wav_channels, get_wav_rms
from watt.tools import wav_analysis
from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_mono.tool import CheckMonoTool


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    directory = tmp_path / "cache"
    directory.mkdir()
    monkeypatch.setattr(wav_analysis, "get_cache_dir", lambda: directory)
    return directory


def audio(path, value=0.5, *, frames=128):
    sf.write(path, np.full((frames, 2), value), 48000, subtype="PCM_16")
    return path


def scan(kind, paths, **options):
    tool = kind()
    tool.verify_live_plan = Mock()
    tool._resolve_target_objects = Mock(return_value=[{"id": "sound", "name": "sound", "type": "Sound"}])
    tool.safe_call_waapi = Mock(return_value={"return": [
        {"id": f"src{i}", "type": "AudioFileSource", "originalFilePath": str(path)}
        for i, path in enumerate(paths)
    ]})
    result = tool.run({"tool_params": options}, None)
    assert result.success, result.message
    assert len(result.plan["coverage"]) == len(paths)
    return result.plan, tool


def test_same_physical_wav_reused_but_rules_rerun_and_metrics_stay_separate(tmp_path, cache_dir):
    wav = audio(tmp_path / "shared.wav")
    alias = tmp_path / "alias.wav"
    try:
        os.link(wav, alias)
    except PermissionError:
        # Windows application sandboxes may deny hard links. Exercise the
        # equivalent alternate spelling of the same regular file there.
        (tmp_path / "alias").mkdir()
        alias = tmp_path / "alias" / ".." / wav.name
    paths = [wav, alias, wav]
    first, _ = scan(CheckLoudnessTool, paths, threshold=-10)
    assert first["wav_cache"] == {"analyzed": 1, "memory_hits": 2, "disk_hits": 0, "failed": 0}
    assert all(row["status"] == "mismatched" for row in first["coverage"])
    second, _ = scan(CheckLoudnessTool, paths, threshold=-5)
    assert second["wav_cache"] == {"analyzed": 0, "memory_hits": 2, "disk_hits": 1, "failed": 0}
    assert all(row["status"] == "matched" for row in second["coverage"])
    third, _ = scan(CheckMonoTool, paths, target_channels=2)
    assert third["wav_cache"] == first["wav_cache"]
    assert all(row["channels"] == 2 for row in third["coverage"])


def test_cache_statistics_do_not_affect_preview_authorization(tmp_path, cache_dir):
    wav = audio(tmp_path / "stereo.wav")
    cold, preview = scan(CheckMonoTool, [wav])
    warm, recheck = scan(CheckMonoTool, [wav])
    assert cold["wav_cache"]["analyzed"] == warm["wav_cache"]["disk_hits"] == 1
    assert preview.verify_live_plan.call_args == recheck.verify_live_plan.call_args
    assert preview.verify_live_plan.call_args.args[0]["files"][0]["sha256"]


def test_same_size_and_mtime_edit_reanalyzes_only_changed_file(tmp_path, cache_dir):
    a, b = audio(tmp_path / "a.wav"), audio(tmp_path / "b.wav")
    before = a.stat()
    first, _ = scan(CheckLoudnessTool, [a, b])
    audio(a, 0.125)
    os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert a.stat().st_size == before.st_size and a.stat().st_mtime_ns == before.st_mtime_ns
    second, _ = scan(CheckLoudnessTool, [a, b])
    assert second["wav_cache"]["analyzed"] == second["wav_cache"]["disk_hits"] == 1
    assert second["coverage"][0]["rms_dbfs"] < first["coverage"][0]["rms_dbfs"] - 10
    assert second["coverage"][1] == first["coverage"][1]
    a.unlink()
    missing, _ = scan(CheckLoudnessTool, [a, b])
    assert missing["coverage"][0]["reason"] == "wav_missing" and missing["wav_cache"]["disk_hits"] == 1


def test_coarse_clock_uses_content_not_mtime_for_large_wavs(tmp_path, cache_dir, monkeypatch):
    monkeypatch.setattr(wav_analysis, "_change_time", lambda stream, info: 0)
    a = audio(tmp_path / "a.wav", frames=400000)
    before = a.stat()
    scan(CheckLoudnessTool, [a])
    with a.open("r+b") as stream:
        stream.seek(700000)
        stream.write(bytes(100000))
    os.utime(a, ns=(before.st_atime_ns, before.st_mtime_ns))
    result, _ = scan(CheckLoudnessTool, [a])
    assert result["wav_cache"]["analyzed"] == 1


def test_algorithm_revision_invalidates_previous_measurement(tmp_path, cache_dir, monkeypatch):
    wav = audio(tmp_path / "a.wav")
    scan(CheckLoudnessTool, [wav])
    monkeypatch.setitem(wav_analysis._ALGORITHMS, "rms", "new-downmix")
    result, _ = scan(CheckLoudnessTool, [wav])
    assert result["wav_cache"]["analyzed"] == 1


def test_corrupt_value_is_recomputed_and_replaced(tmp_path, cache_dir):
    wav = audio(tmp_path / "a.wav")
    first, _ = scan(CheckLoudnessTool, [wav])
    db = sqlite3.connect(next(cache_dir.glob("*.sqlite3")))
    try:
        db.execute("UPDATE measurements SET value=-20")
        db.commit()
    finally:
        db.close()
    second, _ = scan(CheckLoudnessTool, [wav])
    assert second["coverage"] == first["coverage"] and second["wav_cache"]["analyzed"] == 1
    third, _ = scan(CheckLoudnessTool, [wav])
    assert third["wav_cache"]["disk_hits"] == 1


def test_bad_database_falls_back_to_scan_without_overwriting_file(tmp_path, cache_dir):
    cache = cache_dir / "wav-analysis-v1.sqlite3"
    cache.write_bytes(b"damaged cache")
    wav = audio(tmp_path / "a.wav")
    result, _ = scan(CheckLoudnessTool, [wav, wav])
    assert result["wav_cache"]["memory_fallback"] and result["wav_cache"]["memory_hits"] == 1
    assert result["coverage"][0]["rms_dbfs"] == pytest.approx(-6.0206)
    assert cache.read_bytes() == b"damaged cache"


def test_failed_cancelled_or_changing_files_do_not_seed_the_cache(tmp_path, cache_dir):
    wav = audio(tmp_path / "a.wav")

    def concurrent_edit(path):
        value = get_wav_channels(path)
        audio(path, value=0.25, frames=256)
        return value

    for measure in (concurrent_edit, lambda path: 0, lambda path: None):
        cache = wav_analysis.WavMeasurements("channels", measure, lambda: False)
        assert cache.get(wav) is None and cache.stats["failed"] == 1
        cache.close()
    cancelled = False
    cache = wav_analysis.WavMeasurements("channels", get_wav_channels, lambda: cancelled)
    assert cache.get(wav) == 2
    cancelled = True
    cache.close()
    result, _ = scan(CheckMonoTool, [wav])
    assert result["wav_cache"]["analyzed"] == 1 and result["wav_cache"]["disk_hits"] == 0


def test_non_finite_samples_are_never_cached_as_silence(tmp_path, cache_dir):
    wav = tmp_path / "bad.wav"
    sf.write(wav, np.array([0.5, np.nan]), 48000, subtype="FLOAT")
    assert get_wav_rms(wav) is None
    for _ in range(2):
        result, _ = scan(CheckLoudnessTool, [wav])
        assert result["wav_cache"]["failed"] == 1 and result["coverage"][0]["reason"] == "wav_unreadable"
