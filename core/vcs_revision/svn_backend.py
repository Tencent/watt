from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Sequence
from xml.etree import ElementTree as ET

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


class SvnRevisionBackend:
    kind = "svn"

    def __init__(self, *, runner: Optional[Runner] = None, start: Optional[Path] = None):
        self._runner = runner
        self.start = Path(start).resolve() if start else Path.cwd()
        self.root = self._find_root(self.start)

    def _find_root(self, start: Path) -> Optional[Path]:
        current = start if start.is_dir() else start.parent
        for candidate in [current, *current.parents]:
            if (candidate / ".svn").is_dir():
                return candidate
        return None

    def is_available(self) -> bool:
        if not self.root:
            return False
        if self._runner is not None:
            return True
        return bool(shutil.which("svn") or shutil.which("svn.exe"))

    def describe_scope(self) -> str:
        return f"SVN {self.root}"

    def _svn(self, operation: str, *args: str, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
        return _run(
            ["svn", operation, "--non-interactive", "--no-auth-cache", *args],
            cwd=cwd or (str(self.root) if self.root else None),
            runner=self._runner,
        )

    @staticmethod
    def _peg(path: Path) -> str:
        return f"{path.resolve()}@"

    def tracks_file(self, path: Path) -> bool:
        if not self.is_available():
            return False
        result = self._svn("info", "--xml", "--", self._peg(path))
        return result.returncode == 0

    def describe_file(self, path: Path) -> str:
        result = self._svn("info", "--xml", "--", self._peg(path))
        revision = ""
        stdout = result.stdout or ""
        try:
            entry = ET.fromstring(stdout).find("entry")
            if entry is not None:
                revision = str(entry.attrib.get("revision") or "").strip()
        except ET.ParseError:
            for line in stdout.splitlines():
                if line.lower().startswith("revision:"):
                    revision = line.split(":", 1)[-1].strip()
                    break
        return f"SVN {path.name} r{revision or '?'}"

    def has_modified_assets(self) -> bool:
        return bool(self.list_modified())

    def list_modified(self) -> List[TrackedAsset]:
        if not self.is_available():
            return []
        result = self._svn("status", "--xml", "--", self._peg(self.root))
        if result.returncode != 0:
            raise VcsUnavailableError((result.stderr or "").strip() or "svn status failed")
        stdout = result.stdout or ""
        assets: List[TrackedAsset] = []
        xml_parsed = False
        try:
            root_el = ET.fromstring(stdout)
            if root_el.tag == "status":
                xml_parsed = True
                for entry in root_el.findall(".//entry"):
                    name = (entry.attrib.get("path") or "").strip()
                    wc = entry.find("wc-status")
                    item = (wc.attrib.get("item") if wc is not None else "") or ""
                    if not name or item in {"unversioned", "ignored", "external", "normal", "none", ""}:
                        continue
                    local = Path(name)
                    if not local.is_absolute():
                        local = (self.root / name).resolve()
                    if local.suffix.lower() not in ASSET_SUFFIXES:
                        continue
                    action = {
                        "added": "add",
                        "deleted": "delete",
                        "missing": "delete",
                        "modified": "edit",
                        "replaced": "edit",
                    }.get(item, "edit")
                    assets.append(
                        TrackedAsset(
                            local_path=local,
                            repo_path=str(local),
                            action=action,
                            have_rev="BASE",
                            head_rev="HEAD",
                            identity=f"SVN {local.name}",
                        )
                    )
        except ET.ParseError:
            pass
        if not xml_parsed:
            for raw in stdout.splitlines():
                if len(raw) < 8:
                    continue
                code, name = raw[0], raw[8:].strip()
                if code in {"?", "I", "X"}:
                    continue
                local = Path(name)
                if not local.is_absolute():
                    local = (self.root / name).resolve()
                if local.suffix.lower() not in ASSET_SUFFIXES:
                    continue
                action = {"A": "add", "D": "delete", "M": "edit"}.get(code, "edit")
                assets.append(
                    TrackedAsset(
                        local_path=local,
                        repo_path=str(local),
                        action=action,
                        have_rev="BASE",
                        head_rev="HEAD",
                        identity=f"SVN {local.name}",
                    )
                )
        return assets

    def fetch_baseline(self, asset: TrackedAsset, destination: Path, baseline: str) -> None:
        revision = "HEAD" if baseline == "head" else "BASE"
        result = _run(
            ["svn", "cat", "--non-interactive", "--no-auth-cache", "-r", revision, "--", self._peg(asset.local_path)],
            cwd=str(self.root),
            runner=self._runner,
            text=False,
        )
        if result.returncode != 0:
            detail = result.stderr or result.stdout or b"svn cat failed"
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", errors="replace")
            raise RuntimeError(detail.strip() or "svn cat failed")
        payload = result.stdout or b""
        if isinstance(payload, str):
            payload = payload.encode("latin1")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
