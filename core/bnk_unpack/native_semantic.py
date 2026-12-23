"""Clean-room native binary semantic decoder for Wwise SoundBank (.bnk) files.

Orchestrates single-pass memory-mapped SoundBank unpacking across HIRC objects
(Types 1-24 via ``hirc_decoders``), embedded media/chunk sentinels (via
``container``), and STMG/ENVS/STID/PLAT/INIT metadata chunks (via ``chunks``),
with zero external processes, zero temporary files, and zero Perforce coupling.

Includes legacy layouts from v62 and sample-tested layouts from v125 to v176.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .binary import _DecodeError, _PropertyBudget
from .chunks import (
    AUXILIARY_CHUNK_DECODERS,
    decode_envs_chunk,
    decode_init_chunk,
    decode_plat_chunk,
    decode_stid_chunk,
    decode_stmg_chunk,
)
from .container import ChunkRecord, WwiseBankBackend
from .diff import _normalize_semantic_properties
from .hirc_common import _read_decision_tree
from .hirc_decoders import decode_hirc_object
from .types import MAX_SEMANTIC_PROPERTIES, ScanCancelled, UnpackError, _safe_error

NATIVE_PARSER_VERSION = "native-v2"

__all__ = [
    "MAX_SEMANTIC_PROPERTIES",
    "NATIVE_PARSER_VERSION",
    "NativeBankSemanticBackend",
    "_read_decision_tree",
    "decode_envs_chunk",
    "decode_hirc_object",
    "decode_init_chunk",
    "decode_plat_chunk",
    "decode_stid_chunk",
    "decode_stmg_chunk",
]


class NativeBankSemanticBackend:
    """Single-pass in-memory semantic SoundBank unpacker."""

    def __init__(
        self,
        basic_backend: Optional[WwiseBankBackend] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ):
        self._is_cancelled = is_cancelled or (lambda: False)
        self.basic_backend = basic_backend or WwiseBankBackend(is_cancelled=self._is_cancelled)

    def unpack(self, source: Path, *, basic: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Decode one snapshot. The legacy basic argument cannot attest to the mapped bytes."""
        path = Path(source)
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, self._is_cancelled)
        hirc_exports: List[Dict[str, Any]] = []
        extra_exports: List[Dict[str, Any]] = []
        total_hirc_count = 0
        decoded_hirc_count = 0
        fallback_hirc_count = 0

        with self.basic_backend.open_mapped(path) as data:
            if self._is_cancelled():
                raise ScanCancelled("Scan cancelled")
            endian, chunks = self.basic_backend._read_chunks(data)
            by_tag: Dict[str, List[ChunkRecord]] = {}
            for chunk in chunks:
                by_tag.setdefault(chunk[0], []).append(chunk)

            header, bank_version = self.basic_backend.parse_header(data, endian, by_tag)
            has_feedback = bool(header.get("FeedbackInBank", False))

            # Decode each HIRC frame directly from the shared memory map; fall back
            # per-object to a structural record with DecodeError on decode failure.
            for frame in self.basic_backend.iter_hirc_frames(
                data, endian, bank_version, by_tag.get("HIRC", [])
            ):
                if self._is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                total_hirc_count += 1
                obj_type, oid, body_start, obj_size, structural_name = frame
                body_end = body_start + obj_size
                raw_sha = self.basic_backend._hash_range(data, body_start, obj_size)
                try:
                    cls_name, parsed_id, raw_props, rpos, rend = decode_hirc_object(
                        obj_type,
                        bank_version,
                        data,
                        endian=endian,
                        start=body_start,
                        end=body_end,
                        budget=budget,
                        has_feedback=has_feedback,
                    )
                    if rpos != rend or parsed_id != oid:
                        raise _DecodeError(
                            f"HIRC {cls_name} byte mismatch: consumed {rpos - body_start}/{rend - body_start}"
                        )
                    # Framing assigns occurrences before decoding, including failed siblings.
                    obj_name = f"Bank:{cls_name}:{structural_name.split(':', 2)[2]}"
                    hirc_exports.append({
                        "ObjectName": obj_name,
                        "Kind": "HIRC",
                        "Class": cls_name,
                        "TypeCode": obj_type,
                        "Id": oid,
                        "RawSize": obj_size,
                        "RawBodySha256": raw_sha,
                        "Properties": _normalize_semantic_properties(raw_props),
                    })
                    decoded_hirc_count += 1
                except _DecodeError as exc:
                    fallback_hirc_count += 1
                    fallback_item = self.basic_backend.build_structural_hirc_item(
                        data, bank_version, frame, body_sha256=raw_sha
                    )
                    fallback_item["DecodeError"] = _safe_error(exc)
                    hirc_exports.append(fallback_item)

            exports = self.basic_backend._unpack_media(data, endian, bank_version, by_tag)
            header["MediaCount"] = sum(1 for item in exports if item["Kind"] == "Media")
            header["ChunkCount"] = len(chunks)
            header["ObjectCount"] = total_hirc_count
            exports.extend(self.basic_backend.unpack_chunk_sentinels(data, chunks))

            # Preserve structural chunk digests even when a semantic chunk layout is unknown.
            for tag, decoder in AUXILIARY_CHUNK_DECODERS:
                tag_chunks = by_tag.get(tag)
                if not tag_chunks:
                    continue
                try:
                    if len(tag_chunks) != 1:
                        raise _DecodeError(f"Multiple {tag} chunks")
                    _, offset, size, _ = tag_chunks[0]
                    extra_exports.extend(decoder(
                        data, bank_version, endian=endian, start=offset, end=offset + size, budget=budget,
                    ))
                    if tag == "STMG":
                        header["StmgParser"] = NATIVE_PARSER_VERSION
                except _DecodeError as exc:
                    if tag == "STMG":
                        header["StmgDecodeError"] = _safe_error(exc)
                    else:
                        header.setdefault("ChunkDecodeErrors", {})[tag] = _safe_error(exc)

        if total_hirc_count and decoded_hirc_count == 0:
            first_err = next((item.get("DecodeError", "") for item in hirc_exports if item.get("DecodeError")), "")
            suffix = f" ({first_err})" if first_err else ""
            raise UnpackError(
                f"Unsupported SoundBank version {bank_version} HIRC layout for native semantic decoder{suffix}"
            )

        exports.extend(hirc_exports)
        exports.extend(extra_exports)
        exports.sort(key=lambda item: str(item.get("ObjectName") or "").casefold())

        header["HircParser"] = (
            NATIVE_PARSER_VERSION
            if fallback_hirc_count == 0
            else f"{NATIVE_PARSER_VERSION}-partial"
        )
        if fallback_hirc_count > 0:
            header["HircFallbackCount"] = fallback_hirc_count
        return {"Header": header, "Exports": exports}
