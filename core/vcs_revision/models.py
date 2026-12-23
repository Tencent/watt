from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

VcsKind = Literal["p4", "svn", "git"]

ASSET_SUFFIXES = (".bnk",)


@dataclass(frozen=True)
class TrackedAsset:
    local_path: Path
    repo_path: str
    action: str = "edit"
    have_rev: str = ""
    head_rev: str = ""
    identity: str = ""
    extra: dict = field(default_factory=dict)


class VcsConflictError(RuntimeError):
    """More than one VCS can fetch history for the same scan scope."""


class VcsUnavailableError(RuntimeError):
    """No VCS could list a previous revision for modified banks."""
