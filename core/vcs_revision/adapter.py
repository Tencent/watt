from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Sequence

from watt.core.bnk_unpack.engine import P4AssetDiffError, RevisionInfo

from .models import TrackedAsset


def _depot_identity(kind: str, repo_path: str) -> str:
    normalized = str(repo_path or "").replace("\\", "/")
    if normalized.startswith("//"):
        return normalized
    return f"//{kind}/{normalized.lstrip('/')}"


class RevisionClientAdapter:
    """Present SVN/Git assets through the P4Client methods the analyzer already uses."""

    def __init__(self, backend, *, baseline: str = "have"):
        self.backend = backend
        self.baseline = baseline
        self._assets = list(backend.list_modified())

    def _identity(self, asset: TrackedAsset) -> str:
        return _depot_identity(getattr(self.backend, "kind", "vcs"), asset.repo_path)

    def _lookup(self, depot_file: str) -> TrackedAsset:
        key = str(depot_file).replace("\\", "/").casefold()
        for asset in self._assets:
            identity = self._identity(asset).replace("\\", "/").casefold()
            repo = str(asset.repo_path).replace("\\", "/").casefold()
            local = str(asset.local_path).replace("\\", "/").casefold()
            if key in {identity, repo, local}:
                return asset
        raise P4AssetDiffError("The baseline asset package could not be downloaded")

    def info(self) -> Dict[str, Any]:
        kind = str(getattr(self.backend, "kind", "vcs") or "vcs")
        labels = {"git": "Git", "svn": "SVN", "p4": "Perforce"}
        root = str(getattr(self.backend, "root", "") or "")
        return {
            "clientName": labels.get(kind, kind),
            "clientRoot": root,
        }

    def opened(self) -> List[Dict[str, Any]]:
        records = []
        for asset in self._assets:
            records.append({
                "depotFile": self._identity(asset),
                "clientFile": str(asset.local_path),
                "action": asset.action,
                "change": "default",
            })
        return records

    def fstat(self, depot_files: Sequence[str]) -> Dict[str, RevisionInfo]:
        result: Dict[str, RevisionInfo] = {}
        for depot in depot_files:
            try:
                asset = self._lookup(str(depot))
            except P4AssetDiffError:
                continue
            identity = self._identity(asset)
            result[str(depot).replace("\\", "/").casefold()] = RevisionInfo(
                depot_file=identity,
                client_file=str(asset.local_path),
                have_rev=asset.have_rev,
                head_rev=asset.head_rev,
                head_action="",
                action=asset.action,
            )
            result[identity.casefold()] = result[str(depot).replace("\\", "/").casefold()]
        return result

    def print_to(self, depot_file: str, revision: int | str, destination: Path) -> None:
        asset = self._lookup(depot_file)
        # Legacy callers pass a numeric placeholder and select the baseline at construction.
        baseline = {asset.head_rev: "head", asset.have_rev: "have"}.get(revision, self.baseline)
        try:
            self.backend.fetch_baseline(asset, destination, baseline)
        except Exception as exc:
            raise P4AssetDiffError(str(exc) or "Failed to fetch the previous revision") from exc

    def where(self, depot_path: str) -> List[Dict[str, Any]]:
        return []
