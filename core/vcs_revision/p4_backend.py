from __future__ import annotations

import shutil
from pathlib import Path
from typing import List

from .models import TrackedAsset


def _escape_p4_path(raw: str) -> str:
    """Escape Perforce literal path wildcards (``%``, ``@``, ``#``, ``*``)."""
    return (
        raw.replace("%", "%25")
        .replace("@", "%40")
        .replace("#", "%23")
        .replace("*", "%2A")
    )


class P4RevisionBackend:
    kind = "p4"

    def __init__(self, *, client=None, runner=None, workspace_hint: str = ""):
        self.client = client
        self._runner = runner
        self.workspace_hint = workspace_hint
        self._info = None

    def _ensure_client(self):
        if self.client is not None:
            return self.client
        from watt.core.bnk_unpack.engine import P4Client, resolve_p4_executable

        try:
            executable = resolve_p4_executable()
        except Exception:
            if not shutil.which("p4") and not shutil.which("p4.exe"):
                return None
            executable = "p4"

        self.client = P4Client(
            cwd=self.workspace_hint,
            executable=executable,
            runner=self._runner,
        )
        return self.client

    def is_available(self) -> bool:
        try:
            client = self._ensure_client()
            if client is None:
                return False
            self._info = client.info()
            return True
        except Exception:
            return False

    def describe_scope(self) -> str:
        info = self._info or {}
        name = info.get("clientName") or "p4"
        return f"Perforce {name}"

    def tracks_file(self, path: Path) -> bool:
        try:
            client = self._ensure_client()
            if client is None:
                return False
            records = client.records(["fstat", _escape_p4_path(str(path.resolve()))], allow_failure=True)
            return bool(records and records[0].get("depotFile"))
        except Exception:
            return False

    def describe_file(self, path: Path) -> str:
        try:
            client = self._ensure_client()
            records = client.records(["fstat", _escape_p4_path(str(path.resolve()))], allow_failure=True)
            record = records[0] if records else {}
            depot = record.get("depotFile") or str(path)
            have = record.get("haveRev") or "?"
            return f"Perforce {depot}#{have}"
        except Exception:
            return f"Perforce {path.name}"

    def has_modified_assets(self) -> bool:
        return bool(self.list_modified())

    def list_modified(self) -> List[TrackedAsset]:
        client = self._ensure_client()
        if client is None:
            return []
        from watt.core.bnk_unpack.engine import collect_opened_packages

        packages = collect_opened_packages(client.opened())
        assets = []
        for package in packages:
            local = Path(package.local_file)
            assets.append(
                TrackedAsset(
                    local_path=local,
                    repo_path=package.depot_file,
                    action=package.action or "edit",
                    identity=package.depot_file,
                    extra={"package": package},
                )
            )
        return assets

    def as_p4_client(self):
        return self._ensure_client()
