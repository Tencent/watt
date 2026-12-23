"""Bounded-memory, verified mono conversion for uncompressed RIFF/WAVE originals."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import stat
import struct
import uuid

import numpy as np
import soundfile as sf


_FRAMES = 65536
_BUFFER = 1024 * 1024
_WIDTH = {"PCM_U8": 1, "PCM_16": 2, "PCM_24": 3, "PCM_32": 4, "FLOAT": 4, "DOUBLE": 8}
# Copy frame-based markers, sampler loops and ancillary bytes including RIFF padding.
# Unknown chunks can encode channel assignments, byte offsets or audio checksums.
_PRESERVE = {b"JUNK", b"junk", b"PAD ", b"cue ", b"smpl", b"inst", b"LIST",
             b"id3 ", b"ID3 ", b"bext", b"fact"}


def _check(cancelled):
    if cancelled and cancelled():
        raise InterruptedError("Operation cancelled.")


def _blocks(stream, count, cancelled):
    while count:
        _check(cancelled)
        block = stream.read(min(count, _BUFFER))
        if not block:
            raise ValueError("Truncated WAV.")
        yield block
        count -= len(block)


def _digest(path, cancelled=None):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in _blocks(stream, os.fstat(stream.fileno()).st_size, cancelled):
            sha.update(block)
    return sha.hexdigest()


def _regular(path):
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Expected an unlinked regular WAV: {path}")
    if not meta.st_mode & stat.S_IWUSR:
        raise ValueError(f"Read-only WAV: {path}")


def _chunks(source, info, cancelled):
    """Validate structural and metadata chunks before admitting a file for replacement."""
    riff, length, kind = struct.unpack("<4sI4s", source.read(12))
    end = length + 8
    if riff != b"RIFF" or kind != b"WAVE" or end != os.fstat(source.fileno()).st_size:
        raise ValueError("Expected exactly one complete RIFF/WAVE.")
    width = _WIDTH[info.subtype]
    seen = set()
    while source.tell() < end:
        _check(cancelled)
        tag, size = struct.unpack("<4sI", source.read(8))
        offset = source.tell()
        following = offset + size + (size & 1)
        if following > end or (tag in (b"fmt ", b"data", b"PEAK", b"fact") and tag in seen):
            raise ValueError(f"Invalid WAV chunk {tag!r}.")
        if tag == b"fmt ":
            if size not in (16, 18, 40):
                raise ValueError("Unsupported WAV format extension.")
            fmt = source.read(size)
            code, channels, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
            expected = 3 if info.subtype in ("FLOAT", "DOUBLE") else 1
            if code == 0xfffe and size == 40:
                extra, valid, mask, code = struct.unpack_from("<HHII", fmt, 16)
                if (extra != 22 or valid != bits or (mask and mask.bit_count() != channels)
                        or fmt[28:] != bytes.fromhex("00001000800000aa00389b71")):
                    raise ValueError("Unsupported extensible WAV layout.")
            elif fmt[16:] not in (b"", b"\0\0"):
                raise ValueError("Unsupported WAV format extension.")
            if ((code, channels, rate, bits) != (expected, info.channels, info.samplerate, width * 8)
                    or align != channels * width or byte_rate != rate * align):
                raise ValueError("Inconsistent WAV format.")
        elif tag == b"data":
            if b"fmt " not in seen or not size or size != info.frames * info.channels * width:
                raise ValueError("Incomplete or inconsistent WAV samples.")
        elif tag == b"PEAK":
            if size != 8 + 8 * info.channels or source.read(4) != struct.pack("<I", 1):
                raise ValueError("Unsupported PEAK layout.")
        elif tag not in _PRESERVE:
            raise ValueError(f"Unsupported WAV metadata {tag!r}.")
        elif tag == b"bext" and (size < 602 or int.from_bytes(source.read(348)[346:], "little") >= 2):
            raise ValueError("Unsupported BWF metadata or loudness measurements.")
        elif tag == b"LIST" and (size < 4 or source.read(4) not in (b"INFO", b"adtl")):
            raise ValueError("Unsupported LIST metadata.")
        elif tag == b"fact" and (size != 4 or int.from_bytes(source.read(4), "little") != info.frames):
            raise ValueError("Inconsistent WAV frame count.")
        seen.add(tag)
        yield tag, offset, size
        source.seek(following)
    if b"data" not in seen:
        raise ValueError("Missing WAV data.")


def inspect_wav(path: Path, cancelled=None) -> dict:
    """Capture the exact version and supported metadata for a conversion plan."""
    _regular(path)
    info = sf.info(path)
    if (path.suffix.lower() != ".wav" or info.format not in ("WAV", "WAVEX")
            or info.subtype not in _WIDTH or info.channels < 2):
        raise ValueError(f"Unsupported conversion source: {path}")
    with path.open("rb") as source:
        tags = [tag.decode("ascii") for tag, _, _ in _chunks(source, info, cancelled)]
    return dict(filepath=str(path), channels=info.channels, samplerate=info.samplerate,
                frames=info.frames, subtype=info.subtype, chunks=tags, sha256=_digest(path, cancelled))


def _samples(audio, mode, cancelled):
    """Encode once at the original precision. PCM ties round to the nearest even sample."""
    width = _WIDTH[audio.subtype]
    for frames in audio.blocks(blocksize=_FRAMES, dtype="float64", always_2d=True):
        _check(cancelled)
        samples = frames.mean(axis=1) if mode == "downmix" else frames[:, 0 if mode == "left" else 1]
        if not np.isfinite(samples).all():
            raise ValueError("Non-finite WAV samples.")
        if audio.subtype in ("FLOAT", "DOUBLE"):
            encoded = samples.astype("<f4" if width == 4 else "<f8")
            yield encoded.tobytes(), encoded.astype("<f8")
        else:
            scale = 1 << (8 * width - 1)
            rounded = np.rint(samples * scale).astype(np.int64)
            if width == 1:
                encoded = (rounded + 128).astype("u1")
            elif width == 3:
                encoded = rounded.astype("<i4").view("u1").reshape(-1, 4)[:, :3]
            else:
                encoded = rounded.astype("<i2" if width == 2 else "<i4")
            yield encoded.tobytes(), rounded / scale


def _render(source_path, target, mode, cancelled):
    """Rebuild structural chunks only. Hash the expected samples and preserved chunks."""
    samples, metadata = hashlib.sha256(), hashlib.sha256()
    peak_position = None
    peak_value = peak_index = frame = 0
    with source_path.open("rb") as source, sf.SoundFile(source_path) as audio:
        width = _WIDTH[audio.subtype]
        target.write(b"RIFF\0\0\0\0WAVE")
        for tag, offset, size in _chunks(source, audio, cancelled):
            source.seek(offset)
            if tag == b"fmt ":
                fmt = bytearray(source.read(size))
                struct.pack_into("<H", fmt, 2, 1)
                struct.pack_into("<IH", fmt, 8, audio.samplerate * width, width)
                if size == 40:
                    struct.pack_into("<I", fmt, 20, 4)  # SPEAKER_FRONT_CENTER
                target.write(struct.pack("<4sI", tag, size) + fmt)
            elif tag == b"data":
                size = audio.frames * width
                target.write(struct.pack("<4sI", tag, size))
                for encoded, decoded in _samples(audio, mode, cancelled):
                    target.write(encoded)
                    samples.update(decoded.tobytes())
                    index = int(np.argmax(np.abs(decoded)))
                    if abs(decoded[index]) > peak_value:
                        peak_value, peak_index = abs(decoded[index]), frame + index
                    frame += len(decoded)
                if size & 1:
                    target.write(b"\0")
            elif tag == b"PEAK":
                target.write(struct.pack("<4sI", tag, 16) + source.read(8))
                peak_position = target.tell()
                target.write(bytes(8))
            else:
                source.seek(offset - 8)
                for block in _blocks(source, 8 + size + (size & 1), cancelled):
                    metadata.update(block)
                    target.write(block)
    length = target.tell() - 8
    if peak_position is not None:
        target.seek(peak_position)
        target.write(struct.pack("<fI", peak_value, peak_index))
    target.seek(4)
    target.write(struct.pack("<I", length))
    return samples.digest(), metadata.digest()


def _verify(path, row, expected, cancelled):
    samples, metadata = hashlib.sha256(), hashlib.sha256()
    with path.open("rb") as source, sf.SoundFile(path) as audio:
        if ((audio.channels, audio.frames, audio.samplerate, audio.subtype)
                != (1, row["frames"], row["samplerate"], row["subtype"])):
            raise ValueError("Converted WAV format mismatch.")
        tags = []
        for tag, offset, size in _chunks(source, audio, cancelled):
            tags.append(tag.decode("ascii"))
            if tag in _PRESERVE:
                source.seek(offset - 8)
                for block in _blocks(source, 8 + size + (size & 1), cancelled):
                    metadata.update(block)
        for block in audio.blocks(blocksize=_FRAMES, dtype="float64"):
            _check(cancelled)
            samples.update(block.tobytes())
    if tags != row["chunks"] or (samples.digest(), metadata.digest()) != expected:
        raise ValueError("Converted WAV sample or metadata readback mismatch.")


def _sync(stream):
    stream.flush()
    os.fsync(stream.fileno())


def _assert_version(path, sha256, cancelled=None):
    _regular(path)
    if _digest(path, cancelled) != sha256:
        raise ValueError(f"WAV changed: {path}")


def _prepare(row, token, mode, cancelled, scratch):
    path = Path(row["filepath"])
    backup = path.with_name(f"{path.name}.watt-mono-{token}.bak")
    candidate = backup.with_suffix(".tmp")
    _regular(path)
    with path.open("rb") as source, backup.open("xb") as output:
        scratch.add(backup)
        for block in _blocks(source, os.fstat(source.fileno()).st_size, cancelled):
            output.write(block)
        _sync(output)
    shutil.copystat(path, backup)
    _assert_version(backup, row["sha256"], cancelled)
    # Render from the verified backup so an external edit cannot enter the mix.
    if sf.info(backup).channels != row["channels"]:
        raise ValueError("Source channel count changed during scan.")
    with candidate.open("xb") as output:
        scratch.add(candidate)
        expected = _render(backup, output, mode, cancelled)
        _sync(output)
    shutil.copymode(path, candidate)
    row["mono_sha256"] = _digest(candidate, cancelled)
    _verify(candidate, row, expected, cancelled)
    return path, backup, candidate


_STDLIB_REPLACE = os.replace


@contextmanager
def _locked_target(path):
    from .transaction_io import _target_handle

    if os.replace is _STDLIB_REPLACE:
        with _target_handle(path) as handle:
            yield handle
    else:
        yield None


def _publish_target(source, target):
    from .transaction_io import _publish

    if os.replace is not _STDLIB_REPLACE:
        os.replace(source, target)
    else:
        _publish(source, target, preserve_metadata=True)


def _rollback(row, path, backup):
    """Never overwrite a third party's subsequent edit. Leave a recovery copy on conflict."""
    from .transaction_io import _sync_directory

    with _locked_target(path) as handle:
        if _digest(path) == row["sha256"]:
            backup.unlink()
        else:
            _assert_version(path, row["mono_sha256"])
            _assert_version(backup, row["sha256"])
            if handle is not None and not os.path.samestat(os.fstat(handle.fileno()), path.lstat()):
                raise ValueError(f"WAV changed during rollback: {path}")
            _publish_target(backup, path)
            _sync_directory(path.parent)
            _assert_version(path, row["sha256"])
            row["status"] = "rolled_back"
    row.pop("backup", None)


def convert_batch(rows, mode, cancelled=None, *, project=None, verify_project=None):
    """Publish only a fully staged batch. Rows retain verified backup paths and outcomes."""
    from .mono_recovery import publication

    if mode not in ("downmix", "left", "right"):
        raise ValueError("Unsupported mono conversion mode.")
    if not rows:
        return
    token = uuid.uuid4().hex
    with publication(rows, project, token) as journal:
        _convert_batch(rows, mode, cancelled, token, journal, verify_project)


def _convert_batch(rows, mode, cancelled, token, journal, verify_project):
    from .transaction_io import _sync_directory

    scratch, prepared, publishing = set(), [], []
    try:
        for row in rows:
            _check(cancelled)
            prepared.append((row, *_prepare(row, token, mode, cancelled, scratch)))
        if verify_project:
            verify_project()
        journal()
        for row, path, backup, candidate in prepared:
            _assert_version(backup, row["sha256"], cancelled)
            _assert_version(candidate, row["mono_sha256"], cancelled)
            with _locked_target(path) as handle:
                _assert_version(path, row["sha256"], cancelled)
                _check(cancelled)
                if handle is not None and not os.path.samestat(os.fstat(handle.fileno()), path.lstat()):
                    raise ValueError(f"WAV changed before publication: {path}")
                # After this point even a failed rollback must leave the backup intact.
                scratch.discard(backup)
                publishing.append((row, path, backup))
                row["backup"] = str(backup)
                _publish_target(candidate, path)
            _sync_directory(path.parent)
            scratch.discard(candidate)
            _assert_version(path, row["mono_sha256"], cancelled)
            row["status"] = "converted"
        if verify_project:
            # Keep the rollback window open through the saved-project check.
            verify_project()
        _check(cancelled)
    except BaseException as exc:
        row["reason"] = str(exc)
        for current, path, backup in reversed(publishing):
            try:
                _rollback(current, path, backup)
            except Exception as error:
                current.update(status="manual_recovery", reason=f"Restore from {backup}: {error}")
        if row.get("status") not in ("manual_recovery", "rolled_back"):
            row["status"] = "cancelled" if isinstance(exc, InterruptedError) else "failed"
        for current in rows:
            if current.get("status", "planned") == "planned":
                current["status"] = "aborted"
        raise
    finally:
        for path in scratch:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
