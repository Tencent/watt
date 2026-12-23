"""Core SoundBank error types, safety limits, and shared constants.

Leaf module with zero internal dependencies so low-level binary/plugin/container
modules never pull in Perforce or UI layers.
"""
from __future__ import annotations

from typing import Any

BANK_EXTENSIONS = (".bnk",)
ASSET_EXTENSIONS = BANK_EXTENSIONS
SUPPORTED_EXTENSIONS = BANK_EXTENSIONS

MAX_DIFF_ROWS = 5000
MAX_BNK_CHUNKS = 10000
MAX_BNK_OBJECTS = 100000
MAX_BNK_MEDIA = 100000
MAX_BNK_HASH_BYTES = 8 * 1024 * 1024 * 1024
MAX_CELL_CHARS = 500
MAX_SEMANTIC_PROPERTIES = 500_000
MAX_DECISION_TREE_DEPTH = 64

_NOISE_KEYS = {
    "serialoffset",
    "serialsize",
    "scriptserializationstartoffset",
    "scriptserializationendoffset",
    "dataresourceoffset",
    # Decoder diagnostics can change when an unrelated chunk moves in the file.
    "decodeerror",
    "stmgdecodeerror",
    "chunkdecodeerrors",
    "hircparser",
    "hircfallbackcount",
    "stmgparser",
}


class P4AssetDiffError(RuntimeError):
    pass


class P4CommandError(P4AssetDiffError):
    pass


class UnpackError(P4AssetDiffError):
    pass


class InvalidBankHeader(UnpackError):
    """The container has no unambiguous BKHD identity. Structural fallback cannot help."""


class ScanCancelled(P4AssetDiffError):
    pass


def _safe_error(value: Any) -> str:
    text = str(value or "Unknown error").replace("\r", " ").replace("\n", " ").strip()
    return text[:500]
