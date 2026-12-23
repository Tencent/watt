"""Label DIDX differences using only the manifest visible at each pinned Bank change."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PureWindowsPath

from ..bank_evidence import _select_bank
from ..media_manifest import KNOWN_PLATFORMS, _id, _text, load_manifest, platform_from_path
from .core import P4AssetDiffError, ScanCancelled, validate_manifest_depot_path
from .media import MEDIA


HISTORY_MEDIA_COLUMNS = tuple(
    f"{side}_media_{key}" for side in ("base", "target")
    for key in ("name", "status", "reason", "manifest", "language", "storage")
)


def history_platform(bank, manifest):
    """Do not infer a platform from the depot name or substitute another quality tier."""
    validate_manifest_depot_path(manifest)
    parts = bank[2:].split("/")
    xml = manifest[2:].split("/")
    platform = next((KNOWN_PLATFORMS[s.casefold()] for s in reversed(parts[1:-1])
                     if s.casefold() in KNOWN_PLATFORMS), "")
    if (parts[0] != xml[0] or len(xml) < 3 or not platform
            or KNOWN_PLATFORMS.get(xml[-2].casefold()) != platform):
        raise P4AssetDiffError("The historical manifest must be in the same depot and Bank platform tier")
    return platform


def _didx(document):
    return [item for item in document["Exports"] if item.get("Kind") == "Media"]


def _names(manifest, depot_file, platform, document, media, wanted):
    """Validate the entire Bank's media directory before trusting names on changed rows."""
    header = document["Header"]
    if not manifest.media_layout_known or len(manifest.root.findall("SoundBanks")) != 1:
        raise ValueError("unsupported_manifest_layout")
    if manifest.platform.casefold() != platform.casefold():
        raise ValueError("platform_mismatch")
    if manifest.root.get("SoundbankVersion") != str(header["Version"]):
        raise ValueError("bank_version_mismatch")
    if "LanguageId" not in header or not header.get("BankId"):
        raise ValueError("incomplete_bank_header")
    evidence = {"bank_name": PureWindowsPath(depot_file).stem, "bank_file": depot_file, "platform": platform}
    bank = _select_bank(manifest, evidence, header)
    language = evidence["bank_language"]
    declared_path = _text(bank, "Path")
    if platform_from_path(declared_path) not in ("", platform):
        raise ValueError("bank_path_platform_mismatch")
    if language.casefold() != "sfx" and language.casefold() not in depot_file.casefold().split("/")[3:-1]:
        raise ValueError("bank_path_language_mismatch")
    sizes = {item["Id"]: item["Size"] for item in media}
    if len(sizes) != len(media) or any(not key or not size for key, size in sizes.items()):
        raise ValueError("invalid_or_duplicate_didx")
    nodes = bank.findall("IncludedMemoryFiles/File")
    if (len(bank.findall("IncludedMemoryFiles")) != 1
            or len(nodes) != len(sizes) or {_id(node) for node in nodes} != sizes.keys()):
        raise ValueError("manifest_didx_mismatch")
    for index, node in enumerate(nodes):
        if index % 256 == 0 and manifest.cancelled():
            raise InterruptedError("History mapping cancelled")
        key = _id(node)
        if node.get("Language", "").casefold() != language.casefold():
            raise ValueError("language_mismatch")
        if _text(node, "PrefetchSize") not in ("", "0", str(sizes[key])):
            raise ValueError("prefetch_size_mismatch")
        if _text(node, "PrefetchSize") not in ("", "0") and not manifest.streams.get(key):
            raise ValueError("missing_streamed_media")
    entries = manifest.lookup_bank_media(depot_file, wanted, platform=platform,
                                        language=language, bank_id=header["BankId"])
    for entry in entries.values():
        if entry["status"] == "matched" and (not entry["source_path"] or entry["storage"] == "streamed"):
            entry.update(status="conflict", reason="incomplete_memory_identity")
    return entries


def _read_side(client, workspace, params, side, platform, document, media, wanted, cancelled):
    result = {}
    path = params["manifest_depot_file"]
    bank = params["depot_file"]
    selector = ""
    missing = "historical_bank_change_unavailable"
    try:
        if cancelled():
            raise ScanCancelled("History mapping cancelled")
        change = client.bank_revision_change(bank, params[f"{side}_rev"])
        selector = f"{path}@{change}"
        missing = "historical_manifest_unavailable"
        destination = workspace.track_flat_file(f"{side}-SoundbanksInfo.xml")
        if cancelled():
            raise ScanCancelled("History mapping cancelled")
        client.print_manifest_to(path, change, destination)
        missing = "historical_manifest_invalid"
        manifest = load_manifest(destination, cancelled)
        entries = _names(manifest, bank, platform, document, media, wanted)
        for key, item in entries.items():
            result[key] = dict(status=item["status"], reason=item["reason"], manifest=selector,
                               name=item["source_name"] if item["status"] == "matched" else "",
                               storage=item["storage"], language=item["language"])
        return result
    except (ScanCancelled, InterruptedError) as exc:
        raise ScanCancelled("History mapping cancelled") from exc
    except (P4AssetDiffError, OSError, ValueError) as exc:
        # Don't publish an ephemeral guarded file path in a persistent report.
        reason = missing
        if missing == "historical_manifest_invalid":
            reason = str(exc) if str(exc).isidentifier() else "invalid_manifest_or_bank_identity"
        status = "conflict" if missing == "historical_manifest_invalid" else "unresolved"
        return {key: dict(status=status, reason=reason, manifest=selector) for key in wanted}


def bind_historical_media(params, client, cancelled):
    """Provide the analyzer with a callback while its guarded scratch directory is alive."""
    platform = history_platform(params["depot_file"], params["manifest_depot_file"])

    def annotate(rows, left, right, workspace):
        grouped = defaultdict(list)
        for row in rows:
            match = MEDIA.fullmatch(row["object_path"])
            if match:
                grouped[int(match[1], 16)].append(row)
        if not grouped:
            return
        labels = {}
        for side, document in (("base", left), ("target", right)):
            media = _didx(document)
            wanted = grouped.keys() & {item["Id"] for item in media}
            if wanted:
                labels[side] = _read_side(client, workspace, params, side, platform, document,
                                          media, wanted, cancelled)
        for key, group in grouped.items():
            sides = {side: values[key] for side, values in labels.items() if key in values}
            if not sides:
                continue
            fields = {f"{side}_media_{name}": value for side, entry in sides.items()
                      for name, value in entry.items()}
            failures = [f"#{params[side + '_rev']} {item['reason']}" for side, item in sides.items()
                        if item["status"] != "matched"]
            status = "matched"
            if failures:
                status = "partial" if len(failures) < len(sides) else "unresolved"
                if status != "partial" and any(v["status"] == "conflict" for v in sides.values()):
                    status = "conflict"
            evidence = "soundbanks_info_at_bank_change" if len(failures) < len(sides) else ""
            for row in group:
                row.update(fields, media_id=key, media_platform=platform, media_status=status,
                           media_reason=" / ".join(failures), media_evidence=evidence,
                           media_manifest=" / ".join(s["manifest"] for s in sides.values() if s["manifest"]),
                           media_side="both" if len(sides) == 2 else "baseline" if "base" in sides else "target")
    return annotate
