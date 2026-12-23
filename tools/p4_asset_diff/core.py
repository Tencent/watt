"""Compatibility re-export of the shared SoundBank unpack / Tool 32 analysis engine."""

from watt.core.bnk_unpack import engine as _engine
from watt.core.bnk_unpack.native_semantic import (
    NATIVE_PARSER_VERSION,
    NativeBankSemanticBackend,
)

__all__ = [*_engine.__all__, "NATIVE_PARSER_VERSION", "NativeBankSemanticBackend"]


def __getattr__(name: str):
    return getattr(_engine, name)


def __dir__():
    return sorted(set(globals()).union(__all__))
