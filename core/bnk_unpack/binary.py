"""Bounds-checked SoundBank reads and the per-bank property limit."""
from __future__ import annotations

import math
import struct
from typing import Any, Callable, Dict, Optional

from .types import MAX_BNK_OBJECTS, ScanCancelled, UnpackError


class _DecodeError(Exception):
    """Internal error for a malformed or unsupported binary object layout."""


def _clean_f32(value: float, raw_bits: int) -> float:
    """Return shortest decimal float that round-trips identically to raw IEEE-754 f32."""
    if not math.isfinite(value):
        return value
    if value == 0.0:
        return 0.0
    for digits in (6, 7, 8, 9):
        candidate = float(f"{value:.{digits}g}")
        if struct.unpack("<I", struct.pack("<f", candidate))[0] == raw_bits:
            return candidate
    return value


class _BinaryReader:
    """Strictly bounds-checked binary reader for Wwise SoundBank payloads."""

    __slots__ = ("buf", "endian", "pos", "end")

    def __init__(self, buf: Any, endian: str = "<", start: int = 0, end: Optional[int] = None):
        self.buf = buf
        self.endian = endian
        self.pos = start
        self.end = len(buf) if end is None else end
        if not 0 <= start <= self.end <= len(buf):
            raise _DecodeError("Invalid payload bounds")

    @property
    def remaining(self) -> int:
        return self.end - self.pos

    def need(self, size: int) -> None:
        if size < 0 or self.pos + size > self.end:
            raise _DecodeError(f"Truncated payload: need {size} bytes but only {self.remaining} remain")

    def check_count(self, count: int, min_element_bytes: int) -> None:
        if count < 0 or count > MAX_BNK_OBJECTS:
            raise _DecodeError(f"Count out of bounds: {count}")
        if min_element_bytes > 0 and count * min_element_bytes > self.remaining:
            raise _DecodeError(
                f"Count {count} exceeds remaining {self.remaining} bytes"
            )

    def u8(self) -> int:
        self.need(1)
        val = self.buf[self.pos]
        self.pos += 1
        return val

    def i8(self) -> int:
        self.need(1)
        val = struct.unpack_from(f"{self.endian}b", self.buf, self.pos)[0]
        self.pos += 1
        return val

    def u16(self) -> int:
        self.need(2)
        val = struct.unpack_from(f"{self.endian}H", self.buf, self.pos)[0]
        self.pos += 2
        return val

    def i16(self) -> int:
        self.need(2)
        val = struct.unpack_from(f"{self.endian}h", self.buf, self.pos)[0]
        self.pos += 2
        return val

    def u32(self) -> int:
        self.need(4)
        val = struct.unpack_from(f"{self.endian}I", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def i32(self) -> int:
        self.need(4)
        val = struct.unpack_from(f"{self.endian}i", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def f32(self) -> float:
        self.need(4)
        raw_bits = struct.unpack_from(f"{self.endian}I", self.buf, self.pos)[0]
        val = struct.unpack_from(f"{self.endian}f", self.buf, self.pos)[0]
        self.pos += 4
        return _clean_f32(val, raw_bits)

    def f64(self) -> float:
        self.need(8)
        val = struct.unpack_from(f"{self.endian}d", self.buf, self.pos)[0]
        self.pos += 8
        return val

    def varint(self) -> int:
        value = 0
        for _ in range(5):
            byte = self.u8()
            value = (value << 7) | (byte & 0x7F)
            if not (byte & 0x80):
                return value
        raise _DecodeError("Varint overflow")

    def cstr(self) -> str:
        start = self.pos
        while self.pos < self.end and self.buf[self.pos] != 0:
            self.pos += 1
        if self.pos >= self.end:
            raise _DecodeError("Unterminated string")
        text = bytes(self.buf[start:self.pos]).decode("utf-8", errors="replace")
        self.pos += 1
        return text

    def lstr32(self) -> str:
        length = self.u32()
        self.need(length)
        raw = bytes(self.buf[self.pos:self.pos + length])
        self.pos += length
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace")

    def lstr8(self) -> str:
        length = self.u8()
        self.need(length)
        raw = bytes(self.buf[self.pos:self.pos + length])
        self.pos += length
        return raw.rstrip(b"\x00").decode("utf-8", errors="replace")

    def skip(self, size: int) -> None:
        self.need(size)
        self.pos += size


class _PropertyBudget:
    """Tracks aggregate property emission across a SoundBank decode."""

    __slots__ = ("count", "limit", "is_cancelled")

    def __init__(self, limit: int, is_cancelled: Callable[[], bool]):
        self.count = 0
        self.limit = limit
        self.is_cancelled = is_cancelled

    def add(self, props: Dict[str, Any], path: str, value: Any) -> None:
        self.count += 1
        if self.count > self.limit:
            raise UnpackError("SoundBank semantic property count exceeds the safety limit")
        if (self.count & 0xFF) == 0 and self.is_cancelled():
            raise ScanCancelled("Scan cancelled")
        if path not in props:
            props[path] = value
            return
        suffix = 2
        while f"{path}#{suffix}" in props:
            suffix += 1
        props[f"{path}#{suffix}"] = value
