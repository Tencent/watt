"""Batch, local-only SoundBank inspection with a bounded page of GUI preview rows."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from typing import Callable

from watt.core import bnk_unpack
from ..utils import ToolResult


MAX_BANKS = 64
DEFAULT_LIMIT = 500
MAX_LIMIT = 5000


def validate_preview(values: dict) -> tuple[bool, str]:
    if set(values) - {"mode", "file_paths", "preview_offset", "preview_limit"}:
        return False, "bank_preview accepts only file_paths, preview_offset and preview_limit."
    paths = values.get("file_paths")
    if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_BANKS:
        return False, f"bank_preview requires 1 to {MAX_BANKS} local .bnk files in file_paths."
    for path in paths:
        if (not isinstance(path, str) or not path.lower().endswith(".bnk")
                or path != path.strip() or any(ord(c) < 32 or c in '*?"<|>' for c in path)
                or path.replace("\\", "/").startswith("//")):
            return False, "Expected exact local .bnk paths without depot paths, UNC paths or wildcards."
        win = PureWindowsPath(path)
        if (win.drive and not win.root) or ":" in path[len(win.drive):]:
            return False, "Use a local .bnk file path, without a URL, stream or drive-relative path."
    offset = values.get("preview_offset", 0)
    limit = values.get("preview_limit", DEFAULT_LIMIT)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        return False, f"Set a nonnegative preview_offset and a preview_limit from 1 to {MAX_LIMIT}."
    return True, ""


def _identity(path: Path) -> tuple:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _inspect(path: Path, cancelled: Callable[[], bool]) -> tuple[dict, list]:
    before = _identity(path)
    tree = bnk_unpack.preview_bank(path, is_cancelled=cancelled)
    if before != _identity(path):
        return {"status": "changed", "error": "Bank changed during inspection."}, []
    header = tree["header"]
    return {
        "status": "ok", "parser": tree["parser"], "header": header,
        "size": before[2], "mtime_ns": before[3],
        "hirc_count": tree["hirc_count"], "media_count": tree["media_count"],
    }, tree["groups"]


def preview_banks(values: dict, cancelled: Callable[[], bool]) -> ToolResult:
    """Stream one parsed tree at a time. Duplicated inputs refer to the first detail page."""
    offset = values.get("preview_offset", 0)
    limit = values.get("preview_limit", DEFAULT_LIMIT)
    coverage, rows, seen = [], [], {}
    total = 0
    for index, requested in enumerate(values["file_paths"]):
        if cancelled():
            raise InterruptedError("Bank preview cancelled.")
        path = Path(requested).absolute()
        key = os.path.normcase(str(path))
        if key in seen:
            coverage.append({**seen[key], "input_index": index, "input": requested})
            continue
        record = {
            "input_index": index, "input": requested, "path": str(path),
            "detail_input_index": index, "row_offset": total, "row_count": 0,
        }
        seen[key] = record
        coverage.append(record)
        try:
            metadata, groups = _inspect(path, cancelled)
        except (bnk_unpack.ScanCancelled, InterruptedError) as exc:
            raise InterruptedError("Bank preview cancelled.") from exc
        except FileNotFoundError as exc:
            record.update(status="not_found", error=str(exc))
            continue
        except bnk_unpack.InvalidBankHeader as exc:
            record.update(status="invalid_header", error=str(exc))
            continue
        except (bnk_unpack.UnpackError, OSError, ValueError) as exc:
            record.update(status="unpack_failed", error=str(exc))
            continue
        record.update(metadata)
        for group in groups:
            items = group["items"]
            start = max(0, offset - total)
            stop = min(len(items), offset + limit - total)
            for i in range(start, stop):
                rows.append({
                    "row_index": total + i, "input_index": index,
                    "kind": group["kind"], **items[i],
                })
            total += len(items)
        record["row_count"] = total - record["row_offset"]
        del groups

    failures = sum(row["status"] != "ok" for row in coverage)
    end = offset + len(rows)
    plan = {
        "mode": "bank_preview", "read_only": True, "coverage": coverage,
        "summary": {"inputs": len(coverage), "unique_paths": len(seen), "failed": failures},
        "total_rows": total, "preview_offset": offset, "preview_limit": limit,
        "next_offset": end if end < total else None, "truncated": len(rows) < total,
        "fields_truncated": any(field.get("truncated") for row in rows for field in row["fields"]),
    }
    return ToolResult(
        not failures, f"Bank preview: {len(coverage)} inputs, {failures} failed, {len(rows)}/{total} rows.",
        items=rows, plan=plan,
    )
