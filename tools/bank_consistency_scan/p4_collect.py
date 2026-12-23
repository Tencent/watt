"""Read-only Perforce metadata collector for bank_consistency_scan.

Uses ``P4Client.records`` (tagged output). Never syncs, prints-to-disk, edits,
or deletes. ``p4 print`` md5 is skipped: ``P4Client.print_to`` writes a local
file, which this audit must not do.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from watt.core.bnk_unpack.engine import P4Client, P4CommandError, ScanCancelled

from .engine import (
    BankFileRecord,
    is_delete_action,
    relative_module_and_bank,
)

_BOT_AUTHOR = re.compile(r"\bby\s+([A-Za-z0-9._-]+)@", re.IGNORECASE)
_BNK_WILDCARDS = ("....bnk", "...bnk", "....", "...", "*")


@dataclass
class CommitInfo:
    """Resolved changelist author (bot descriptions unwrapped)."""

    change: str
    user: str = ""
    author: str = ""
    description: str = ""
    time: str = ""


@dataclass
class BranchCompare:
    """Counterpart head on the compare branch for one depot file."""

    depot_file: str
    exists: bool = False
    change: str = ""
    size: int = 0
    same_change: Optional[bool] = None
    same_size: Optional[bool] = None


@dataclass
class P4CollectResult:
    """Live + deleted bank records from one depot walk."""

    records: List[BankFileRecord] = field(default_factory=list)
    deleted: List[BankFileRecord] = field(default_factory=list)
    skipped: int = 0
    scan_root: str = ""
    spec: str = ""


def normalize_depot_spec(p4_path: str) -> Tuple[str, str]:
    """Return ``(scan_root, fstat_spec)``.

    The tool always scans with recursive ``....bnk``. Trailing wildcards on
    the user-supplied depot path are stripped so they are not doubled.
    """
    text = str(p4_path or "").strip().replace("\\", "/")
    folded = text.casefold()
    for suffix in _BNK_WILDCARDS:
        if folded.endswith(suffix):
            text = text[: -len(suffix)]
            break
    root = text.rstrip("/")
    if not root:
        return "", ""
    return root, f"{root}/....bnk"


def expected_depot_path(
    scan_root: str,
    module: str,
    platform: str,
    tier: str,
    bank: str,
) -> str:
    """Compose the depot path a missing platform-tier bank would occupy."""
    root = str(scan_root or "").rstrip("/")
    folder = platform if not tier else f"{platform}_{tier}"
    parts = [root]
    if module:
        parts.append(str(module).strip("/"))
    parts.append(folder)
    parts.append(bank)
    return "/".join(part for part in parts if part)


def remap_depot_path(depot_file: str, scan_root: str, compare_root: str) -> str:
    """Rewrite a trunk depot file onto the compare-branch root."""
    src = str(scan_root or "").replace("\\", "/").rstrip("/")
    dst = str(compare_root or "").replace("\\", "/").rstrip("/")
    path = str(depot_file or "").replace("\\", "/")
    if not src or not dst or not path:
        return ""
    if path == src or path.casefold() == src.casefold():
        return dst
    prefix = src + "/"
    if path.startswith(prefix) or path.casefold().startswith(prefix.casefold()):
        return dst + path[len(src) :]
    return ""


def parse_author(user: str, description: str) -> str:
    """Prefer ``by <user>@`` embedded in bot changelist descriptions."""
    text = str(description or "")
    match = _BOT_AUTHOR.search(text)
    if match:
        return match.group(1)
    return str(user or "").strip()


def collect_p4_records(
    client: P4Client,
    p4_path: str,
    platforms: Sequence[str],
    tiers: Sequence[str],
    *,
    log: Optional[Callable[[str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> P4CollectResult:
    """``fstat`` + ``sizes`` walk of ``p4_path/....bnk``. Read-only."""
    scan_root, spec = normalize_depot_spec(p4_path)
    result = P4CollectResult(scan_root=scan_root, spec=spec)
    if not spec:
        return result
    _log(log, f"P4 fstat {spec}")
    try:
        fstat_rows = client.records(["fstat", spec], allow_failure=True)
    except ScanCancelled:
        raise
    except P4CommandError as exc:
        _log(log, f"P4 fstat failed: {exc}")
        raise
    if is_cancelled is not None and is_cancelled():
        raise ScanCancelled("Scan cancelled")

    sizes: Dict[str, int] = {}
    try:
        size_rows = client.records(["sizes", spec], allow_failure=True)
        sizes = _index_sizes(size_rows)
    except ScanCancelled:
        raise
    except P4CommandError as exc:
        _log(log, f"P4 sizes skipped: {exc}")

    for row in fstat_rows:
        if is_cancelled is not None and is_cancelled():
            raise ScanCancelled("Scan cancelled")
        depot_file = str(row.get("depotFile") or "").strip()
        if not depot_file.startswith("//"):
            continue
        parsed = relative_module_and_bank(depot_file, scan_root, platforms, tiers)
        if parsed is None:
            result.skipped += 1
            continue
        module, bank, platform, tier = parsed
        action = str(row.get("headAction") or row.get("action") or "").strip()
        record = BankFileRecord(
            module=module,
            bank=bank,
            platform=platform,
            tier=tier,
            size=int(sizes.get(depot_file, _int_field(row, "fileSize", "size"))),
            mtime=float(_int_field(row, "headTime", "time")),
            change=str(row.get("headChange") or row.get("change") or "").strip(),
            action=action,
            path=depot_file,
        )
        if is_delete_action(action):
            result.deleted.append(record)
        else:
            result.records.append(record)
    _log(
        log,
        f"P4 collected {len(result.records)} live / {len(result.deleted)} deleted"
        f" / {result.skipped} skipped",
    )
    return result


def describe_changes(
    client: P4Client,
    change_ids: Sequence[str],
    *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, CommitInfo]:
    """Batch ``describe -s`` for CLs involved in findings. Read-only."""
    resolved: Dict[str, CommitInfo] = {}
    seen = []
    for raw in change_ids:
        cl = str(raw or "").strip()
        if not cl or cl in seen:
            continue
        seen.append(cl)
        if is_cancelled is not None and is_cancelled():
            break
        try:
            rows = client.records(["describe", "-s", cl], allow_failure=True)
        except (P4CommandError, ScanCancelled):
            continue
        if not rows:
            continue
        row = rows[0]
        user = str(row.get("user") or "").strip()
        desc = str(row.get("desc") or row.get("description") or "")
        resolved[cl] = CommitInfo(
            change=str(row.get("change") or cl),
            user=user,
            author=parse_author(user, desc),
            description=desc.strip(),
            time=str(row.get("time") or ""),
        )
    return resolved


def compare_branch_files(
    client: P4Client,
    scan_root: str,
    compare_root: str,
    records: Sequence[BankFileRecord],
    *,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, BranchCompare]:
    """Fstat counterpart paths under ``compare_root``. Read-only."""
    out: Dict[str, BranchCompare] = {}
    compare_base, _spec = normalize_depot_spec(compare_root)
    if not compare_base:
        compare_base = str(compare_root or "").replace("\\", "/").rstrip("/")
    for record in records:
        if is_cancelled is not None and is_cancelled():
            break
        counterpart = remap_depot_path(record.path, scan_root, compare_base)
        if not counterpart:
            continue
        info = BranchCompare(depot_file=counterpart)
        try:
            rows = client.records(["fstat", counterpart], allow_failure=True)
        except (P4CommandError, ScanCancelled):
            out[record.path] = info
            continue
        live = [
            row
            for row in rows
            if str(row.get("depotFile") or "").startswith("//")
            and not is_delete_action(str(row.get("headAction") or ""))
        ]
        if live:
            row = live[0]
            info.exists = True
            info.change = str(row.get("headChange") or row.get("change") or "").strip()
            info.size = _int_field(row, "fileSize", "size")
            src_cl = str(record.change or "").strip()
            if src_cl and info.change:
                info.same_change = src_cl == info.change
            if record.size and info.size:
                info.same_size = int(record.size) == int(info.size)
        out[record.path] = info
    return out


def filelog_status(
    client: P4Client,
    depot_file: str,
) -> str:
    """Distinguish never-existed from deleted via ``filelog``. Read-only.

    Returns ``never``, ``deleted``, ``exists``, or ``unknown``.
    """
    spec = str(depot_file or "").strip()
    if not spec.startswith("//"):
        return "unknown"
    try:
        rows = client.records(["filelog", "-m", "1", spec], allow_failure=True)
    except (P4CommandError, ScanCancelled):
        return "unknown"
    if not rows:
        return "never"
    row = rows[0]
    if not str(row.get("depotFile") or row.get("rev0") or "").strip():
        code = str(row.get("code") or "").casefold()
        data = str(row.get("data") or row.get("Error") or "").casefold()
        if "no such file" in data or code == "error":
            return "never"
        if not str(row.get("depotFile") or "").startswith("//") and not any(
            key.startswith("rev") or key.startswith("action") for key in row
        ):
            return "never"
    action = str(
        row.get("action0") or row.get("headAction") or row.get("action") or ""
    ).casefold()
    if action == "delete":
        return "deleted"
    if str(row.get("depotFile") or "").startswith("//") or row.get("rev0") or row.get("rev"):
        return "exists"
    return "unknown"


def records_for_findings(
    records: Sequence[BankFileRecord],
    module: str,
    bank: str,
) -> List[BankFileRecord]:
    """Live records that belong to one finding's (module, bank)."""
    return [item for item in records if item.module == module and item.bank == bank]


def _index_sizes(rows: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    sizes: Dict[str, int] = {}
    for row in rows:
        depot_file = str(row.get("depotFile") or "").strip()
        if not depot_file.startswith("//"):
            continue
        sizes[depot_file] = _int_field(row, "fileSize", "size")
    return sizes


def _int_field(row: Dict[str, Any], *keys: str) -> int:
    for key in keys:
        raw = row.get(key)
        if raw is None or raw == "":
            continue
        try:
            return int(float(str(raw).strip()))
        except (TypeError, ValueError):
            continue
    return 0


def _log(log: Optional[Callable[[str], None]], message: str) -> None:
    if log is None:
        return
    try:
        log(message)
    except TypeError:
        log(message, None)  # type: ignore[misc, call-arg]
