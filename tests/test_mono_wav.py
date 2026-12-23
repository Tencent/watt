"""Use real WAV encodings and injected I/O failures, without Wwise or WAAPI."""
import errno
import os
from pathlib import Path
import struct

import numpy as np
import pytest
import soundfile as sf

from watt.core import mono_wav as wav
from watt.core.audio_utils import convert_wav_to_mono
from watt.core.wapi.audio_utils import convert_wav_to_mono as legacy_convert


def stereo(path, subtype="PCM_24", fmt="WAV"):
    data = np.array([[-1., .25], [.125, .25], [.375, -.5], [-.25, .5], [0., -.125]])
    sf.write(path, data, 44100, subtype=subtype, format=fmt)
    return path


def append(path, tag, payload):
    chunk = tag + struct.pack("<I", len(payload)) + payload + b"\0" * (len(payload) & 1)
    data = bytearray(path.read_bytes() + chunk)
    struct.pack_into("<I", data, 4, len(data) - 8)
    path.write_bytes(data)
    return chunk


@pytest.mark.parametrize("mode", ["downmix", "left", "right"])
@pytest.mark.parametrize("subtype", ["PCM_U8", "PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"])
@pytest.mark.parametrize("fmt", ["WAV", "WAVEX"])
def test_preserves_precision_and_reads_back_odd_frames(tmp_path, monkeypatch, mode, subtype, fmt):
    monkeypatch.setattr(wav, "_FRAMES", 2)
    assert legacy_convert is convert_wav_to_mono
    path = stereo(tmp_path / "立体声.wav", subtype, fmt)
    source, rate = sf.read(path)
    tags = append(path, b"id3 ", b"12345") + append(path, b"LIST", b"INFO")
    original = path.read_bytes()
    assert legacy_convert(str(path), mode)
    assert path.read_bytes().endswith(tags)
    info = sf.info(path)
    assert (info.frames, info.samplerate, info.subtype, info.channels, info.format) == (5, rate, subtype, 1, fmt)
    expected = {"downmix": source.mean(axis=1), "left": source[:, 0], "right": source[:, 1]}[mode]
    np.testing.assert_array_equal(sf.read(path)[0], expected)
    assert convert_wav_to_mono(path)  # mono is a no-op
    backup, = tmp_path.glob("*.bak")
    assert backup.read_bytes() == original


def test_pcm24_preserves_sub_16bit_detail_and_ties(tmp_path):
    path = tmp_path / "quiet.wav"
    samples = np.array([[2, 1], [-1, 0], [-3, -2], [8388607, 8388607], [-8388608, -8388608]])
    sf.write(path, samples / 2**23, 96000, subtype="PCM_24")
    assert convert_wav_to_mono(path)
    np.testing.assert_array_equal(sf.read(path)[0] * 2**23, [2, 0, -2, 8388607, -8388608])


def test_peak_chunk_describes_the_new_channel(tmp_path):
    path = stereo(tmp_path / "peak.wav", "FLOAT")
    if b"PEAK" not in path.read_bytes():
        append(path, b"PEAK", struct.pack("<IIfIfI", 1, 0, 1., 0, .5, 2))
    assert convert_wav_to_mono(path, "right")
    raw = path.read_bytes()
    size, version, _, value, frame = struct.unpack_from("<IIIfI", raw, raw.index(b"PEAK") + 4)
    assert (size, version, value, frame) == (16, 1, .5, 2)


def test_nonfinite_floating_point_is_not_published(tmp_path):
    path = tmp_path / "invalid.wav"
    sf.write(path, np.array([[np.nan, 0.], [0., 1.]]), 48000, subtype="FLOAT")
    original = path.read_bytes()
    assert not convert_wav_to_mono(path)
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize(("tag", "payload"), [
    (b"iXML", b"<tracks/>"), (b"chna", b"channels"), (b"LIST", b"wavl"),
    (b"bext", bytes(346) + b"\x02" + bytes(255)), (b"data", b"other audio")
])
def test_unsupported_metadata_never_dropped(tmp_path, tag, payload):
    path = stereo(tmp_path / "protected.wav")
    append(path, tag, payload)
    original = path.read_bytes()
    assert not convert_wav_to_mono(path)
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


def test_hardlinks_not_silently_detached(tmp_path):
    path = stereo(tmp_path / "a.wav")
    link = tmp_path / "b.wav"
    try:
        link.hardlink_to(path)
    except OSError as exc:
        pytest.skip(f"Hardlinks unavailable: {exc}")
    assert not convert_wav_to_mono(link)
    assert link.samefile(path) and sf.info(path).channels == 2


@pytest.mark.parametrize("fault", ["backup", "render", "samples", "metadata", "cancel", "replace"])
def test_any_failure_restores_entire_batch(tmp_path, monkeypatch, fault):
    paths = [stereo(tmp_path / name) for name in ("first.wav", "second.wav")]
    for path in paths:
        append(path, b"JUNK", b"keep")
    inputs = {p: p.read_bytes() for p in paths}
    rows = [wav.inspect_wav(p) for p in paths]
    sync, replace = wav._sync, os.replace
    published = []

    def inject_sync(stream):
        sync(stream)
        name = Path(stream.name).name
        if not name.startswith("second.wav"):
            return
        if (fault == "backup" and name.endswith(".bak")) or (fault == "render" and name.endswith(".tmp")):
            raise OSError(errno.ENOSPC, "disk full")
        if fault in ("samples", "metadata") and name.endswith(".tmp"):
            stream.seek(44 if fault == "samples" else -1, 0 if fault == "samples" else 2)
            stream.write(b"\x7f")

    def inject_replace(source, dest):
        if source.suffix == ".tmp":
            if dest == paths[1] and fault == "replace":
                raise OSError("second replacement denied")
            published.append(dest)
        replace(source, dest)

    monkeypatch.setattr(wav, "_sync", inject_sync)
    monkeypatch.setattr(wav.os, "replace", inject_replace)
    with pytest.raises((OSError, ValueError)):
        wav.convert_batch(rows, "left", lambda: fault == "cancel" and bool(published))
    assert published == ([paths[0]] if fault in ("cancel", "replace") else [])
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == inputs
    if published:
        assert rows[0]["status"] == "rolled_back"


@pytest.mark.parametrize("fault", ["cancel", "source", "candidate"])
def test_cancel_or_stale_before_publication(tmp_path, monkeypatch, fault):
    path = stereo(tmp_path / "mono.wav")
    original = path.read_bytes()
    row = wav.inspect_wav(path)
    prepare, staged = wav._prepare, []

    def inject(*args):
        paths = prepare(*args)
        staged.append(paths)
        if fault == "candidate":
            paths[2].write_bytes(b"corrupted")
        elif fault == "source":
            path.write_bytes(b"external change")
        return paths

    monkeypatch.setattr(wav, "_prepare", inject)
    with pytest.raises((InterruptedError, ValueError)):
        wav.convert_batch([row], "right", lambda: fault == "cancel" and bool(staged))
    assert path.read_bytes() == (b"external change" if fault == "source" else original)
    assert list(tmp_path.iterdir()) == [path]


def test_rollback_conflict_preserves_external_edit_and_reports_backup(tmp_path, monkeypatch):
    paths = [stereo(tmp_path / name) for name in ("a.wav", "b.wav")]
    originals = [p.read_bytes() for p in paths]
    rows = [wav.inspect_wav(p) for p in paths]
    replace = os.replace

    def inject(source, dest):
        if dest == paths[1]:
            paths[0].write_bytes(b"external edit")
            raise OSError("replacement failed")
        replace(source, dest)

    monkeypatch.setattr(wav.os, "replace", inject)
    with pytest.raises(OSError, match="replacement failed"):
        wav.convert_batch(rows, "downmix")
    assert paths[0].read_bytes() == b"external edit"
    assert paths[1].read_bytes() == originals[1]
    assert rows[0]["status"] == "manual_recovery"
    assert Path(rows[0]["backup"]).read_bytes() == originals[0]
