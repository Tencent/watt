from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from .git_backend import GitRevisionBackend
from .models import VcsConflictError, VcsUnavailableError
from .p4_backend import P4RevisionBackend
from .svn_backend import SvnRevisionBackend

Runner = Callable[..., subprocess.CompletedProcess]


def _forced_kind() -> str:
    return (os.environ.get("WATT_ASSET_DIFF_VCS") or "").strip().casefold()


def detect_file_backends(
    path: Path,
    *,
    runner: Optional[Runner] = None,
    p4_client=None,
) -> List[object]:
    """Return backends that can fetch history for this file (not merely nearby roots)."""
    found = []
    for backend in (
        P4RevisionBackend(client=p4_client, runner=runner),
        SvnRevisionBackend(runner=runner, start=path),
        GitRevisionBackend(runner=runner, start=path),
    ):
        if backend.tracks_file(path):
            found.append(backend)
    return found


def describe_backends(backends: Sequence[object], path: Path) -> str:
    parts = []
    for backend in backends:
        try:
            parts.append(backend.describe_file(path))
        except Exception:
            parts.append(getattr(backend, "kind", "unknown"))
    return " and ".join(parts)


def _conflict_message(backends: Sequence[object]) -> str:
    labels = [backend.describe_scope() for backend in backends]
    return (
        "Cannot auto-compare the previous revision: this workspace is tracked by "
        + " and ".join(labels)
        + ". Set WATT_ASSET_DIFF_VCS=p4|svn|git and retry."
    )


def resolve_scan_backend(
    *,
    workspace_hint: str = "",
    forced: str = "",
    runner: Optional[Runner] = None,
    p4_factory: Optional[Callable[[], object]] = None,
):
    """Pick one backend for a workspace-wide modified-asset scan.

    ``forced`` / env ``WATT_ASSET_DIFF_VCS`` disambiguates without new UI.
    Conflict is raised only when two or more backends actually have modified
    generated assets. An idle Git clone next to an active P4 client does not
    block the P4 scan.
    """
    kind = (forced or _forced_kind()).casefold()
    if kind not in {"", "p4", "svn", "git"}:
        raise VcsUnavailableError(f"Unknown VCS override: {kind}")

    hint = Path(workspace_hint).resolve() if workspace_hint else Path.cwd()
    candidates = []
    errors = []

    if kind in {"", "p4"}:
        try:
            p4_backend = P4RevisionBackend(
                client=p4_factory() if p4_factory else None,
                runner=runner,
                workspace_hint=str(hint) if workspace_hint else "",
            )
            if p4_backend.is_available():
                candidates.append(p4_backend)
        except Exception as exc:
            errors.append(f"p4: {exc}")

    if kind in {"", "svn"}:
        svn = SvnRevisionBackend(runner=runner, start=hint)
        if svn.is_available():
            candidates.append(svn)

    if kind in {"", "git"}:
        git = GitRevisionBackend(runner=runner, start=hint)
        if git.is_available():
            candidates.append(git)

    if kind:
        matched = [item for item in candidates if item.kind == kind]
        if not matched:
            detail = "; ".join(errors) if errors else f"{kind} working copy was not found"
            raise VcsUnavailableError(detail)
        return matched[0]

    with_assets = []
    for backend in candidates:
        try:
            if backend.has_modified_assets():
                with_assets.append(backend)
        except Exception:
            continue

    if len(with_assets) > 1:
        raise VcsConflictError(_conflict_message(with_assets))
    if len(with_assets) == 1:
        return with_assets[0]
    if len(candidates) == 1:
        return candidates[0]
    p4_matches = [item for item in candidates if getattr(item, "kind", "") == "p4"]
    if p4_matches:
        return p4_matches[0]
    if not candidates:
        detail = "; ".join(errors) if errors else (
            "This .bnk is not under version control, or it has never been submitted. "
            "Set WATT_ASSET_DIFF_VCS=p4|svn|git if the previous revision can be fetched."
        )
        raise VcsUnavailableError(detail)
    raise VcsConflictError(_conflict_message(candidates))
