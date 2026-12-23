from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from .models import ASSET_SUFFIXES, TrackedAsset, VcsUnavailableError

Runner = Callable[..., subprocess.CompletedProcess]


def _run(
    command: Sequence[str],
    *,
    cwd: Optional[str],
    runner: Optional[Runner],
    timeout: int = 30,
    text: bool = True,
) -> subprocess.CompletedProcess:
    kwargs = {
        "cwd": cwd,
        "capture_output": True,
        "timeout": timeout,
        "shell": False,
    }
    if text:
        kwargs.update(text=True, encoding="utf-8", errors="replace")
    if runner is not None:
        return runner(list(command), **kwargs)
    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(list(command), **kwargs)


def _is_asset(path: Path) -> bool:
    return path.suffix.lower() in ASSET_SUFFIXES


class GitRevisionBackend:
    kind = "git"

    def __init__(self, *, runner: Optional[Runner] = None, start: Optional[Path] = None):
        self._runner = runner
        self.start = Path(start).resolve() if start else Path.cwd()
        self.root = self._find_root(self.start)

    def _find_root(self, start: Path) -> Optional[Path]:
        current = start if start.is_dir() else start.parent
        for candidate in [current, *current.parents]:
            if (candidate / ".git").exists():
                return candidate
        return None

    def is_available(self) -> bool:
        if not self.root:
            return False
        if self._runner is not None:
            return True
        return bool(shutil.which("git") or shutil.which("git.exe"))

    def describe_scope(self) -> str:
        return f"Git {self.root}"

    def _git(self, *args: str, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
        return _run(
            ["git", *args],
            cwd=cwd or (str(self.root) if self.root else None),
            runner=self._runner,
        )

    def tracks_file(self, path: Path) -> bool:
        if not self.is_available():
            return False
        path = path.resolve()
        try:
            path.relative_to(self.root)
        except ValueError:
            other = GitRevisionBackend(runner=self._runner, start=path)
            if not other.root:
                return False
            self.root = other.root
        result = self._git("ls-files", "--error-unmatch", "--", str(path))
        return result.returncode == 0

    def describe_file(self, path: Path) -> str:
        result = self._git("rev-parse", "--short", "HEAD")
        commit = (result.stdout or "").strip() or "HEAD"
        try:
            rel = path.resolve().relative_to(self.root).as_posix()
        except Exception:
            rel = path.name
        return f"Git {rel} @ {commit}"

    def has_modified_assets(self) -> bool:
        return bool(self.list_modified())

    def _upstream_or_head(self) -> str:
        upstream = self._git("rev-parse", "--symbolic-full-name", "@{upstream}")
        return upstream.stdout.strip() if upstream.returncode == 0 and upstream.stdout else "HEAD"

    def list_modified(self) -> List[TrackedAsset]:
        if not self.is_available():
            return []
        result = self._git(
            "--no-optional-locks", "status", "--porcelain=v1", "-z",
            "--no-renames", "--untracked-files=no", "--", ".",
        )
        if result.returncode != 0:
            raise VcsUnavailableError((result.stderr or "").strip() or "git status failed")
        assets: List[TrackedAsset] = []
        head_ref = None
        for raw in (result.stdout or "").split("\x00"):
            if len(raw) < 4:
                continue
            status, name = raw[:2], raw[3:]
            local = (self.root / name).resolve()
            if not _is_asset(local) and Path(name).suffix.lower() not in ASSET_SUFFIXES:
                continue
            action = "add" if "A" in status else "edit"
            if "D" in status:
                action = "delete"
            if head_ref is None:
                head_ref = self._upstream_or_head()
            assets.append(
                TrackedAsset(
                    local_path=local,
                    repo_path=name.replace("\\", "/"),
                    action=action,
                    have_rev="HEAD",
                    head_rev=head_ref,
                    identity=f"Git {name}",
                )
            )
        return assets

    def fetch_baseline(self, asset: TrackedAsset, destination: Path, baseline: str) -> None:
        spec = (asset.head_rev or self._upstream_or_head()) if baseline == "head" else "HEAD"
        result = _run(
            ["git", "show", f"{spec}:{asset.repo_path}"],
            cwd=str(self.root),
            runner=self._runner,
            text=False,
        )
        if result.returncode != 0:
            detail = result.stderr or result.stdout or b"git show failed"
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", errors="replace")
            raise RuntimeError(detail.strip() or "git show failed")
        payload = result.stdout or b""
        if isinstance(payload, str):
            payload = payload.encode("latin1")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
