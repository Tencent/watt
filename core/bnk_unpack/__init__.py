"""Shared Wwise SoundBank unpacker (native structural + HIRC/STMG semantic kernel)."""

from .container import WwiseBankBackend
from .diff import diff_json
from .types import BANK_EXTENSIONS, InvalidBankHeader, ScanCancelled, UnpackError
from .native_semantic import (
    NATIVE_PARSER_VERSION,
    NativeBankSemanticBackend,
    decode_envs_chunk,
    decode_hirc_object,
    decode_init_chunk,
    decode_plat_chunk,
    decode_stid_chunk,
    decode_stmg_chunk,
)

__all__ = [
    "BANK_EXTENSIONS",
    "InvalidBankHeader",
    "NATIVE_PARSER_VERSION",
    "NativeBankSemanticBackend",
    "ScanCancelled",
    "UnpackError",
    "WwiseBankBackend",
    "decode_envs_chunk",
    "decode_hirc_object",
    "decode_init_chunk",
    "decode_plat_chunk",
    "decode_stid_chunk",
    "decode_stmg_chunk",
    "diff_json",
    "preview_bank",
    "summarize_bank",
]


def preview_bank(source, *, is_cancelled=None):
    """Inspect one generated .bnk via native semantic decoder, falling back structurally."""
    from .preview import preview_bank as _preview_bank

    return _preview_bank(source, is_cancelled=is_cancelled)


def summarize_bank(source, *, is_cancelled=None):
    """Return header + HIRC/media lists from a generated .bnk (structural kernel)."""
    from pathlib import Path

    unpacked = WwiseBankBackend(is_cancelled=is_cancelled).unpack(Path(source))
    header = dict(unpacked.get("Header") or {})
    exports = list(unpacked.get("Exports") or [])
    return {
        "header": header,
        "hirc": [item for item in exports if item.get("Kind") == "HIRC"],
        "media": [item for item in exports if item.get("Kind") == "Media"],
        "chunks": [item for item in exports if item.get("Kind") == "Chunk"],
    }
