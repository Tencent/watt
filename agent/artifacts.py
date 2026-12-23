"""Artifact handling for WATT CLI/Agent execution."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import time
from typing import Any

from watt.core.table_export import write_csv_file, write_xlsx_file

DEFAULT_ARTIFACT_MAX_AGE_SECONDS = 14 * 86400
DEFAULT_ARTIFACT_MAX_FILES = 200
DEFAULT_ARTIFACT_MAX_BYTES = 256 * 1024 * 1024
_ARTIFACT_SUFFIXES = frozenset({".csv", ".xlsx", ".jsonl", ".json", ".txt"})


def prune_old_artifacts(
    base_dir: Path,
    *,
    max_age_seconds: float = DEFAULT_ARTIFACT_MAX_AGE_SECONDS,
    max_files: int = DEFAULT_ARTIFACT_MAX_FILES,
    max_bytes: int = DEFAULT_ARTIFACT_MAX_BYTES,
    protect: set[Path] | None = None,
    now: float | None = None,
) -> int:
    """Best-effort LRU/TTL cleanup for generated CLI artifact files."""
    if not base_dir.is_dir():
        return 0
    current = time.time() if now is None else float(now)
    protected = {os.path.normcase(str(p.resolve())) for p in (protect or ())}
    entries: list[tuple[float, int, Path]] = []
    try:
        with os.scandir(base_dir) as it:
            for entry in it:
                if not entry.is_file(follow_symlinks=False):
                    continue
                path = Path(entry.path)
                if path.suffix.lower() not in _ARTIFACT_SUFFIXES:
                    continue
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                entries.append((stat.st_mtime, stat.st_size, path))
    except OSError:
        return 0

    removed = 0
    surviving: list[tuple[float, int, Path]] = []
    for mtime, size, path in entries:
        key = os.path.normcase(str(path.resolve()))
        if key not in protected and (current - mtime) > max_age_seconds:
            try:
                path.unlink()
                removed += 1
                continue
            except OSError:
                pass
        surviving.append((mtime, size, path))

    surviving.sort(key=lambda item: item[0])
    total_bytes = sum(size for _, size, _ in surviving)
    remaining = len(surviving)
    for mtime, size, path in surviving:
        if remaining <= max_files and total_bytes <= max_bytes:
            break
        key = os.path.normcase(str(path.resolve()))
        if key in protected:
            continue
        try:
            path.unlink()
            removed += 1
            remaining -= 1
            total_bytes -= size
        except OSError:
            pass
    return removed


@dataclass
class ArtifactManager:
    """Collects artifact metadata for a single CLI run."""

    base_dir: Path
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    managed_directory: bool = False

    def ensure_dir(self) -> Path:
        """Create and return the artifact directory only when needed."""
        self.base_dir.mkdir(parents=True, exist_ok=True)
        return self.base_dir

    def add(self, *, artifact_type: str, path: Path, **metadata: Any) -> dict[str, Any]:
        self.ensure_dir()
        artifact = {
            "type": artifact_type,
            "path": str(path),
        }
        artifact.update(metadata)
        self.artifacts.append(artifact)
        return artifact

    def to_list(self) -> list[dict[str, Any]]:
        return list(self.artifacts)

    def make_path(self, filename_base: str, suffix: str = ".csv") -> Path:
        """Return a unique artifact path for a sanitized base filename."""
        from datetime import datetime

        safe_base = "".join(c if c not in r'\\/:*?"<>|' else "_" for c in str(filename_base or "artifact")).strip()
        safe_base = safe_base or "artifact"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        directory = self.ensure_dir()
        # Only the application's own cache is disposable. Request and report
        # directories can hold unrelated documents, including older replies.
        if self.managed_directory:
            protected = {Path(a["path"]) for a in self.artifacts if a.get("path")}
            prune_old_artifacts(directory, protect=protected)
        return directory / f"{safe_base}_{timestamp}{suffix}"

    def write_csv(
        self,
        *,
        filename_base: str,
        headers: list[str],
        items: list[Any],
        row_func: Any,
        artifact_type: str = "csv",
        **metadata: Any,
    ) -> dict[str, Any]:
        """Write a CSV artifact and register its metadata."""
        path = self.make_path(filename_base, ".csv")
        write_csv_file(path, headers, items, row_func)
        return self.add(
            artifact_type=artifact_type,
            path=path,
            format="csv",
            rows=len(items),
            headers=list(headers),
            **metadata,
        )

    def write_xlsx(
        self,
        *,
        filename_base: str,
        headers: list[str],
        items: list[Any],
        row_func: Any,
        artifact_type: str = "xlsx",
        **metadata: Any,
    ) -> dict[str, Any]:
        """Write an XLSX artifact and register its metadata."""
        path = self.make_path(filename_base, ".xlsx")
        write_xlsx_file(path, headers, items, row_func)
        return self.add(
            artifact_type=artifact_type,
            path=path,
            format="xlsx",
            rows=len(items),
            headers=list(headers),
            **metadata,
        )
