"""Bind local media labels to one Bank snapshot. Historical names need historical evidence."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path, PureWindowsPath
import re

from ..bank_evidence import name_id
from ..bank_media import bank_media_session
from ..media_manifest import load_manifest, platform_from_path
from .core import ScanCancelled, bank_snapshot_sha256
from .wwise_lookup import _path_has_link_component, find_soundbanks_info


MEDIA = re.compile(r"Media:(0x[0-9A-Fa-f]{1,8})(?::duplicate\d+)?")
_IDENTITY = ("wwise_short_id", "wwise_name", "wwise_type", "wwise_path", "wwise_guid",
             "wwise_file_path", "wwise_resolution_source")


def _status(row, status, reason):
    for key in _IDENTITY:
        row.pop(key, None)
    row.update(media_status=status, media_reason=reason)


def _label(row, entry, manifest):
    row.update(media_language=entry.get("language", ""), media_storage=entry.get("storage", ""))
    _status(row, entry["status"], entry.get("reason", ""))
    if entry["status"] != "matched":
        return
    if entry.get("storage") == "streamed":
        _status(row, "conflict", "streamed_only_media_in_didx")
        return
    language_id = row.get("local_bank_language_id")
    if language_id is not None and row["media_language"] and name_id(row["media_language"]) != (
            language_id or name_id("SFX")):
        _status(row, "conflict", "language_mismatch")
        return
    if entry.get("source_guid"):
        row.update(wwise_name=PureWindowsPath(entry["audio_file"]).name,
                   wwise_type="AudioFileSource", wwise_guid=entry["source_guid"],
                   wwise_path=entry["owner_path"] + "\\" + entry["source_name"], wwise_file_path=entry["work_unit"],
                   wwise_short_id=entry.get("source_short_id"), wwise_resolution_source="bank_wwu",
                   media_evidence=entry["evidence"], media_owner_guid=entry["owner_guid"])
    else:
        row.update(wwise_name=entry["source_name"], wwise_type="Media", wwise_guid="",
                   wwise_path=entry["source_path"], wwise_file_path=str(manifest.path),
                   wwise_short_id=row["media_id"], wwise_resolution_source="soundbanks_info")


def _manifest_rows(manifest, bank, rows, platform):
    language_id = rows[0].get("local_bank_language_id")
    language = "SFX" if language_id in (0, name_id("SFX")) else ""
    if language_id and not language:
        language = next((p for p in bank.parts[-5:-1] if name_id(p) == language_id), "")
        if not language:
            for row in rows:
                _status(row, "unresolved", "bank_language_unverified")
            return
    results = manifest.lookup_bank_media(bank, {r["media_id"] for r in rows}, platform=platform,
                                         language=language, bank_id=rows[0].get("local_bank_id"))
    for row in rows:
        _label(row, results[row["media_id"]], manifest)


def _identity(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _local_bank(asset, bank, rows, manifests, project, cancelled, manifest_root):
    """Verify snapshot, platform and manifest before attempting project-level association."""
    local, depot = platform_from_path(bank), platform_from_path(asset)
    if local and depot and local.casefold() != depot.casefold():
        return "depot_local_platform_mismatch"
    for row in rows:
        row["media_platform"] = local or depot
    if _path_has_link_component(bank.absolute()):
        raise ValueError("Aliased local Bank path.")
    path = find_soundbanks_info(bank)
    if manifest_root:
        # Mod delivery directories can be separate from the generated platform tree.
        if not (local or depot):
            return "unknown_bank_platform"
        explicit = Path(manifest_root).absolute() / (local or depot) / "SoundbanksInfo.xml"
        if not explicit.is_file() or _path_has_link_component(explicit):
            return "missing_platform_manifest"
        if path and Path(path) != explicit:
            return "different_manifest"
        path = str(explicit)
    if not path and not project:
        return None
    folder = platform_from_path(path) if path else ""
    if folder and (local or depot) and folder != (local or depot):
        return "platform_mismatch"
    snapshot = rows[0].get("local_snapshot_sha256")
    identity = _identity(bank)
    if snapshot:
        if bank_snapshot_sha256(bank, cancelled) != snapshot:
            return "local_bank_changed"
        if not rows[0].get("local_bank_id"):
            return "invalid_bank_header"
    if path and path not in manifests:
        manifests[path] = load_manifest(path, cancelled)
    manifest = manifests.get(path)
    platform = local or depot or folder or (manifest.platform if manifest else "")
    for row in rows:
        row.update(media_platform=platform, media_manifest=path)
    if manifest:
        if manifest_root and (not manifest.platform or not manifest.project_root or not project
                              or Path(manifest.project_root).resolve() != Path(project).resolve().parent):
            return "unverified_manifest_project"
        version = manifest.root.get("SoundbankVersion")
        if snapshot and version and version != str(rows[0].get("local_bank_version")):
            return "bank_version_mismatch"
        _manifest_rows(manifest, bank, rows, platform)
    if _identity(bank) != identity:
        return "local_bank_changed"
    if not (project and snapshot and platform) or (manifest and not manifest.platform):
        return None
    eligible = [r for r in rows if not manifest or r["media_status"] == "matched"]
    if eligible:
        return bank, identity, platform, manifest, eligible
    return None


def _bind_project(project, pending, cancelled, errors):
    """Publish WWU identities only after the shared session has verified its inputs."""
    bindings = []
    try:
        with bank_media_session(project, cancelled) as session:
            for bank, identity, platform, manifest, rows in pending:
                try:
                    plan = session.map_bank_media(bank, platform, soundbanks_info=manifest)
                    if _identity(bank) != identity:
                        for row in rows:
                            _status(row, "conflict", "local_bank_changed")
                        continue
                    by_id = {item["id"]: item for item in plan["coverage"] if item["in_didx"]}
                    for row in rows:
                        if row["media_id"] in by_id:
                            bindings.append((row, by_id[row["media_id"]], manifest))
                        else:
                            _status(row, "conflict", "missing_didx_entry")
                except (ScanCancelled, InterruptedError):
                    raise
                except (OSError, ValueError, RuntimeError) as exc:
                    errors.append(str(exc))
                    for row in rows:
                        row["media_wwu_reason"] = str(exc)
    except (ScanCancelled, InterruptedError):
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        errors.append(str(exc))
        for *_, rows in pending:
            for row in rows:
                row["media_wwu_reason"] = str(exc)
        return
    for row, evidence, manifest in bindings:
        _label(row, evidence, manifest)


def apply_media_names(rows, project, cancelled, manifest_root=""):
    """Group by local Bank and share manifest parsing and the saved-project index per scan."""
    groups = defaultdict(list)
    for row in rows:
        match = MEDIA.fullmatch(str(row.get("object_path") or ""))
        if not match or (row.get("asset") and not row["asset"].lower().endswith(".bnk")):
            continue
        row.update(media_id=int(match[1], 16), media_side="local", media_manifest="", media_storage="unknown")
        for key in ("media_wwu_reason", "media_evidence", "media_owner_guid", "media_language", "media_platform"):
            row.pop(key, None)
        _status(row, "unresolved", "no_bank_evidence")
        if row.get("change_type") == "removed" or row.get("action") in {"delete", "move/delete"}:
            row.update(media_side="baseline", media_reason="historical_manifest_unavailable")
        elif row.get("duplicate_media_id") or ":duplicate" in match[0]:
            _status(row, "ambiguous", "duplicate_didx_id")
        elif row.get("local_file"):
            groups[row.get("asset", ""), Path(row["local_file"])].append(row)

    manifests, errors, pending = {}, [], []
    for (asset, bank), targets in groups.items():
        if cancelled():
            return ""
        try:
            result = _local_bank(asset, bank, targets, manifests, project, cancelled, manifest_root)
            if isinstance(result, str):
                for row in targets:
                    _status(row, "conflict", result)
            elif result:
                pending.append(result)
        except (ScanCancelled, InterruptedError):
            return ""
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append(str(exc))
            for row in targets:
                _status(row, "unresolved", "bank_evidence_unavailable")
    if pending:
        try:
            _bind_project(project, pending, cancelled, errors)
        except (ScanCancelled, InterruptedError):
            return ""
    return "; ".join(dict.fromkeys(errors))
