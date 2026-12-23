from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from watt.core.vcs_revision import (
    GitRevisionBackend,
    RevisionClientAdapter,
    VcsConflictError,
    VcsUnavailableError,
    resolve_scan_backend,
)
from watt.core.vcs_revision.models import TrackedAsset


class _FakeBackend:
    def __init__(self, kind, *, available=True, assets=(), label=""):
        self.kind = kind
        self._available = available
        self._assets = list(assets)
        self.root = Path(".")
        self._label = label or kind

    def is_available(self):
        return self._available

    def has_modified_assets(self):
        return bool(self._assets)

    def list_modified(self):
        return list(self._assets)

    def describe_scope(self):
        return self._label

    def fetch_baseline(self, asset, destination, baseline):
        destination.write_bytes(b"baseline-" + baseline.encode("ascii"))


def test_unknown_override_is_fail_closed(monkeypatch):
    monkeypatch.setenv("WATT_ASSET_DIFF_VCS", "hg")
    with pytest.raises(VcsUnavailableError, match="Unknown VCS override"):
        resolve_scan_backend()


def test_forced_git_wins_over_p4_with_assets(monkeypatch, tmp_path):
    monkeypatch.setenv("WATT_ASSET_DIFF_VCS", "git")
    git = _FakeBackend("git", assets=[object()], label="Git repo")
    p4 = _FakeBackend("p4", assets=[object()], label="Perforce client")
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.P4RevisionBackend",
        lambda **_kwargs: p4,
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.SvnRevisionBackend",
        lambda **_kwargs: _FakeBackend("svn", available=False),
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.GitRevisionBackend",
        lambda **_kwargs: git,
    )
    assert resolve_scan_backend(workspace_hint=str(tmp_path)) is git


def test_two_backends_with_modified_assets_conflict(monkeypatch, tmp_path):
    monkeypatch.delenv("WATT_ASSET_DIFF_VCS", raising=False)
    git = _FakeBackend("git", assets=[object()], label="Git repo")
    p4 = _FakeBackend("p4", assets=[object()], label="Perforce client")
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.P4RevisionBackend",
        lambda **_kwargs: p4,
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.SvnRevisionBackend",
        lambda **_kwargs: _FakeBackend("svn", available=False),
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.GitRevisionBackend",
        lambda **_kwargs: git,
    )
    with pytest.raises(VcsConflictError, match="WATT_ASSET_DIFF_VCS"):
        resolve_scan_backend(workspace_hint=str(tmp_path))


def test_idle_git_does_not_block_p4_with_assets(monkeypatch, tmp_path):
    monkeypatch.delenv("WATT_ASSET_DIFF_VCS", raising=False)
    git = _FakeBackend("git", assets=[], label="Git repo")
    p4 = _FakeBackend("p4", assets=[object()], label="Perforce client")
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.P4RevisionBackend",
        lambda **_kwargs: p4,
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.SvnRevisionBackend",
        lambda **_kwargs: _FakeBackend("svn", available=False),
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.GitRevisionBackend",
        lambda **_kwargs: git,
    )
    assert resolve_scan_backend(workspace_hint=str(tmp_path)) is p4


def test_no_backends_fail_closed(monkeypatch, tmp_path):
    monkeypatch.delenv("WATT_ASSET_DIFF_VCS", raising=False)
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.P4RevisionBackend",
        lambda **_kwargs: _FakeBackend("p4", available=False),
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.SvnRevisionBackend",
        lambda **_kwargs: _FakeBackend("svn", available=False),
    )
    monkeypatch.setattr(
        "watt.core.vcs_revision.detect.GitRevisionBackend",
        lambda **_kwargs: _FakeBackend("git", available=False),
    )
    with pytest.raises(VcsUnavailableError, match="not under version control"):
        resolve_scan_backend(workspace_hint=str(tmp_path))


def test_adapter_exposes_p4_shaped_records_and_fetches_bytes(tmp_path):
    asset = TrackedAsset(
        local_path=tmp_path / "Windows" / "Test.bnk",
        repo_path="Windows/Test.bnk",
        action="edit",
        have_rev="HEAD",
        head_rev="refs/remotes/origin/main",
    )
    backend = _FakeBackend("git", assets=[asset], label="Git repo")
    client = RevisionClientAdapter(backend, baseline="have")
    opened = client.opened()
    assert opened[0]["depotFile"] == "//git/Windows/Test.bnk"
    assert opened[0]["clientFile"] == str(asset.local_path)
    assert client.info()["clientName"] == "Git"
    info = client.fstat(["//git/Windows/Test.bnk"])
    revision = info["//git/windows/test.bnk"]
    assert revision.have_rev == "HEAD"
    assert revision.head_rev == "refs/remotes/origin/main"
    destination = tmp_path / "base.bnk"
    client.print_to("//git/Windows/Test.bnk", 1, destination)
    assert destination.read_bytes() == b"baseline-have"
    client.print_to("//git/Windows/Test.bnk", revision.head_rev, destination)
    assert destination.read_bytes() == b"baseline-head"
    assert client.where("//.../UE4181/Engine/Binaries/Win64/UE4Editor-Cmd.exe") == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_backend_roundtrip_with_real_git(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    bank = root / "Test.bnk"
    bank.write_bytes(b"old-bank")
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "watt@test"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "watt"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "add", "Test.bnk"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=root, check=True, capture_output=True)
    bank.write_bytes(b"new-bank")
    backend = GitRevisionBackend(start=root)
    assets = backend.list_modified()
    assert assets and assets[0].repo_path == "Test.bnk"
    destination = tmp_path / "printed.bnk"
    backend.fetch_baseline(assets[0], destination, "have")
    assert destination.read_bytes() == b"old-bank"
