"""Read-only structural Wwise SoundBank (.bnk) container parser.

Provides single-pass chunk indexing, header parsing, media extraction, and
lazy HIRC object framing shared by both structural and semantic unpackers.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import mmap
from pathlib import Path
import struct
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from . import schema as _schema
from .types import (
    BANK_EXTENSIONS,
    MAX_BNK_CHUNKS,
    MAX_BNK_HASH_BYTES,
    MAX_BNK_MEDIA,
    MAX_BNK_OBJECTS,
    InvalidBankHeader,
    ScanCancelled,
    UnpackError,
    _safe_error,
)

ChunkRecord = Tuple[str, int, int, int]
HircFrame = Tuple[int, int, int, int, str]


class WwiseBankBackend:
    """Strict, read-only structural unpacker for standard Wwise SoundBank files."""

    def __init__(self, is_cancelled: Optional[Callable[[], bool]] = None):
        self._is_cancelled = is_cancelled or (lambda: False)
        self._hashed_bytes = 0

    @contextmanager
    def open_mapped(self, source: Path) -> Iterator[mmap.mmap]:
        """Validate and memory-map a SoundBank file read-only."""
        if not source.is_file() or source.suffix.lower() not in BANK_EXTENSIONS:
            raise UnpackError("Wwise SoundBank file was not found")
        self._hashed_bytes = 0
        try:
            with source.open("rb") as stream:
                if source.stat().st_size < 8:
                    raise UnpackError("Wwise SoundBank is too small")
                with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    yield data
        except (ScanCancelled, UnpackError):
            raise
        except (OSError, ValueError, struct.error) as exc:
            raise UnpackError(f"Wwise SoundBank could not be unpacked: {_safe_error(exc)}") from exc

    def unpack(self, source: Path) -> Dict[str, Any]:
        with self.open_mapped(source) as data:
            endian, chunks = self._read_chunks(data)
            return self._build_dump(data, endian, chunks)

    def _read_chunks(self, data: mmap.mmap) -> Tuple[str, List[ChunkRecord]]:
        candidates: List[Tuple[str, List[ChunkRecord]]] = []
        for endian in ("<", ">"):
            position = 0
            chunks: List[ChunkRecord] = []
            valid = True
            while position < len(data):
                if self._is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                if len(chunks) >= MAX_BNK_CHUNKS or position + 8 > len(data):
                    valid = False
                    break
                raw_tag = data[position:position + 4]
                if any(byte < 0x20 or byte > 0x7E for byte in raw_tag):
                    valid = False
                    break
                tag = raw_tag.decode("ascii")
                size = struct.unpack_from(f"{endian}I", data, position + 4)[0]
                payload_offset = position + 8
                payload_end = payload_offset + size
                if payload_end > len(data):
                    valid = False
                    break
                chunks.append((tag, payload_offset, size, len(chunks)))
                position = payload_end
            if valid and position == len(data) and chunks:
                candidates.append((endian, chunks))
        if not candidates:
            raise UnpackError("Invalid or unsupported Wwise SoundBank chunk table")
        return next((candidate for candidate in candidates if candidate[0] == "<"), candidates[0])

    def parse_header(
        self,
        data: mmap.mmap,
        endian: str,
        by_tag: Dict[str, List[ChunkRecord]],
    ) -> Tuple[Dict[str, Any], int]:
        records = by_tag.get("BKHD", [])
        if len(records) != 1:
            raise InvalidBankHeader("Invalid SoundBank header: missing or duplicate BKHD")
        _, offset, size, _ = records[0]
        if size < 8:
            raise InvalidBankHeader("Invalid SoundBank header: incomplete BKHD")
        raw_version, bank_id = struct.unpack_from(f"{endian}II", data, offset)
        bank_version = _schema.layout_version(raw_version)
        if not bank_version or not bank_id:  # AK_INVALID_BANK_ID is zero.
            raise InvalidBankHeader("Invalid SoundBank header: zero BKHD layout version or BankId")

        header: Dict[str, Any] = {
            "Format": "WwiseSoundBank",
            "Endian": "little" if endian == "<" else "big",
            "Version": raw_version,
            "BankId": bank_id,
        }
        if size >= 12:
            lang_id = struct.unpack_from(f"{endian}I", data, offset + 8)[0]
            header["LanguageId"] = lang_id
            if bank_version <= 122 and lang_id in _schema.LEGACY_LANGUAGE_NAMES:
                header["LanguageName"] = _schema.LEGACY_LANGUAGE_NAMES[lang_id]
        if size >= 16 and bank_version > 26:
            alt_word = struct.unpack_from(f"{endian}I", data, offset + 12)[0]
            if bank_version <= 126:
                header["FeedbackInBank"] = bool(alt_word & 1)
            else:
                if bank_version >= 135:
                    header["Alignment"] = alt_word & 0xFFFF
                header["DeviceAllocated"] = bool((alt_word >> 16) & 0xFFFF)
        if size >= 20 and bank_version > 76:
            header["ProjectId"] = struct.unpack_from(f"{endian}I", data, offset + 16)[0]
        if size >= 24 and bank_version >= 144:
            bank_type = struct.unpack_from(f"{endian}I", data, offset + 20)[0]
            header["SoundBankType"] = _schema.format_enum(bank_type, _schema.BANK_TYPE_NAMES)
        if size >= 40 and bank_version >= 144:
            header["BankHash"] = bytes(data[offset + 24:offset + 40]).hex()
        header["BKHD:0:Size"] = size
        header["BKHD:0:Sha256"] = self._hash_range(data, offset, size)
        return header, bank_version

    def iter_hirc_frames(
        self,
        data: mmap.mmap,
        endian: str,
        bank_version: int,
        chunks: Sequence[ChunkRecord],
    ) -> Iterator[HircFrame]:
        """Yield validated HIRC object frames without hashing payloads eagerly."""
        seen_names: Dict[str, int] = {}
        total_objects = 0
        type_width = 4 if bank_version <= 48 else 1
        for _tag, offset, size, _chunk_index in chunks:
            if size < 4:
                raise UnpackError("Invalid HIRC chunk")
            object_count = struct.unpack_from(f"{endian}I", data, offset)[0]
            total_objects += object_count
            if total_objects > MAX_BNK_OBJECTS:
                raise UnpackError("HIRC object count exceeds the safety limit")
            position = offset + 4
            end = offset + size
            for _object_index in range(object_count):
                if self._is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                if position + type_width + 4 > end:
                    raise UnpackError("Truncated HIRC object header")
                object_type = (
                    struct.unpack_from(f"{endian}I", data, position)[0]
                    if type_width == 4
                    else data[position]
                )
                object_size = struct.unpack_from(f"{endian}I", data, position + type_width)[0]
                body_offset = position + type_width + 4
                body_end = body_offset + object_size
                if object_size < 4 or body_end > end:
                    raise UnpackError("Invalid HIRC object size")
                object_id = struct.unpack_from(f"{endian}I", data, body_offset)[0]
                base_name = f"HIRC:Type{object_type}:0x{object_id:08X}"
                occurrence = seen_names.get(base_name, 0)
                seen_names[base_name] = occurrence + 1
                object_name = base_name if occurrence == 0 else f"{base_name}:duplicate{occurrence}"
                yield object_type, object_id, body_offset, object_size, object_name
                position = body_end
            if position != end:
                raise UnpackError("HIRC chunk contains unparsed trailing data")

    def build_structural_hirc_item(
        self,
        data: mmap.mmap,
        bank_version: int,
        frame: HircFrame,
        *,
        body_sha256: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build a structural HIRC export record and hash its raw body lazily."""
        object_type, object_id, body_offset, object_size, object_name = frame
        return {
            "ObjectName": object_name,
            "Kind": "HIRC",
            "Type": _schema.hirc_type_name(object_type, bank_version),
            "TypeCode": object_type,
            "Id": object_id,
            "Size": object_size,
            "BodySha256": (
                body_sha256
                if body_sha256 is not None
                else self._hash_range(data, body_offset, object_size)
            ),
        }

    def unpack_chunk_sentinels(
        self,
        data: mmap.mmap,
        chunks: Sequence[ChunkRecord],
    ) -> List[Dict[str, Any]]:
        represented = {"BKHD", "HIRC", "DIDX", "DATA"}
        duplicate_counts: Dict[str, int] = {}
        exports: List[Dict[str, Any]] = []
        for tag, offset, size, _ in chunks:
            if tag in represented:
                continue
            duplicate_index = duplicate_counts.get(tag, 0)
            duplicate_counts[tag] = duplicate_index + 1
            exports.append({
                "ObjectName": f"Chunk:{tag}:{duplicate_index}",
                "Kind": "Chunk",
                "Tag": tag,
                "Size": size,
                "Sha256": self._hash_range(data, offset, size),
            })
        return exports

    def _build_dump(
        self,
        data: mmap.mmap,
        endian: str,
        chunks: Sequence[ChunkRecord],
    ) -> Dict[str, Any]:
        by_tag: Dict[str, List[ChunkRecord]] = {}
        for chunk in chunks:
            by_tag.setdefault(chunk[0], []).append(chunk)
        header, bank_version = self.parse_header(data, endian, by_tag)
        exports: List[Dict[str, Any]] = []
        exports.extend(self._unpack_hirc(data, endian, bank_version, by_tag.get("HIRC", [])))
        exports.extend(self._unpack_media(data, endian, bank_version, by_tag))
        exports.extend(self.unpack_chunk_sentinels(data, chunks))
        exports.sort(key=lambda item: str(item.get("ObjectName") or "").casefold())
        header["ChunkCount"] = len(chunks)
        header["ObjectCount"] = sum(1 for item in exports if item.get("Kind") == "HIRC")
        header["MediaCount"] = sum(1 for item in exports if item.get("Kind") == "Media")
        return {"Header": header, "Exports": exports}

    def _unpack_hirc(
        self,
        data: mmap.mmap,
        endian: str,
        bank_version: int,
        chunks: Sequence[ChunkRecord],
    ) -> List[Dict[str, Any]]:
        return [
            self.build_structural_hirc_item(data, bank_version, frame)
            for frame in self.iter_hirc_frames(data, endian, bank_version, chunks)
        ]

    def _unpack_media(
        self,
        data: mmap.mmap,
        endian: str,
        bank_version: int,
        by_tag: Dict[str, List[ChunkRecord]],
    ) -> List[Dict[str, Any]]:
        didx_chunks = by_tag.get("DIDX", [])
        data_chunks = by_tag.get("DATA", [])
        if not didx_chunks:
            return [
                {
                    "ObjectName": f"Chunk:DATA:{index}",
                    "Kind": "Chunk",
                    "Tag": "DATA",
                    "Size": size,
                    "Sha256": self._hash_range(data, offset, size),
                }
                for index, (_tag, offset, size, _chunk_index) in enumerate(data_chunks)
            ]
        if len(didx_chunks) != len(data_chunks):
            raise UnpackError("DIDX/DATA chunk count mismatch")
        exports: List[Dict[str, Any]] = []
        seen_names: Dict[str, int] = {}
        total_entries = 0
        # Wwise 2026.1+ (BKHD >= 176) adds a fourth word to each DIDX record.
        # Choose by version: a 48-byte index could contain either 3 or 4 records.
        entry = struct.Struct(f"{endian}IIII" if bank_version >= 176 else f"{endian}III")
        for (_didx_tag, didx_offset, didx_size, _), (_data_tag, data_offset, data_size, _) in zip(
            didx_chunks, data_chunks
        ):
            if didx_size % entry.size:
                raise UnpackError("Invalid DIDX chunk size")
            entry_count = didx_size // entry.size
            total_entries += entry_count
            if total_entries > MAX_BNK_MEDIA:
                raise UnpackError("Embedded media count exceeds the safety limit")
            for entry_index in range(entry_count):
                if self._is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                entry_offset = didx_offset + entry_index * entry.size
                fields = entry.unpack_from(data, entry_offset)
                media_id, relative_offset, media_size = fields[:3]
                # All verified 176 records end in zero. Do not silently discard unknown data.
                if bank_version >= 176 and fields[3]:
                    raise UnpackError(f"Unsupported DIDX extension in SoundBank version {bank_version}")
                if relative_offset + media_size > data_size:
                    raise UnpackError("Embedded media points outside the DATA chunk")
                base_name = f"Media:0x{media_id:08X}"
                occurrence = seen_names.get(base_name, 0)
                seen_names[base_name] = occurrence + 1
                object_name = base_name if occurrence == 0 else f"{base_name}:duplicate{occurrence}"
                exports.append({
                    "ObjectName": object_name,
                    "Kind": "Media",
                    "Id": media_id,
                    "Size": media_size,
                    "DataSha256": self._hash_range(data, data_offset + relative_offset, media_size),
                })
        return exports

    def _hash_range(self, data: mmap.mmap, offset: int, size: int) -> str:
        if size < 0 or offset < 0 or offset + size > len(data):
            raise UnpackError("Hash range points outside the Wwise SoundBank")
        self._hashed_bytes += size
        if self._hashed_bytes > MAX_BNK_HASH_BYTES:
            raise UnpackError("Wwise SoundBank hash workload exceeds the safety limit")
        digest = hashlib.sha256()
        end = offset + size
        block_size = 1024 * 1024
        position = offset
        while position < end:
            if self._is_cancelled():
                raise ScanCancelled("Scan cancelled")
            next_position = min(position + block_size, end)
            digest.update(data[position:next_position])
            position = next_position
        return digest.hexdigest()


def bank_snapshot_sha256(path: Path, cancelled: Callable[[], bool]) -> str:
    """Bind optional local media lookups to the bytes used in a diff."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            if cancelled():
                raise ScanCancelled("Scan cancelled")
            digest.update(chunk)
    return digest.hexdigest()
