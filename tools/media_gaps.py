"""Explain missing-name reports using generated media identity, independently of delivery."""
from __future__ import annotations

from collections import defaultdict
import hashlib
from pathlib import Path, PureWindowsPath


VERIFIED_PRESENCE = frozenset(("direct_verified", "dedup_verified"))


def _active(row):
    return (row["status"] == "matched" and row["storage"] in {"streamed", "prefetch"}
            and row.get("streamed") and row.get("source_guid") and row.get("language"))


def _source(row):
    return row["source_guid"].upper(), row["language"].casefold()


def _component(value):
    if (not value or value in {".", ".."} or PureWindowsPath(value).name != value
            or ":" in value or value.strip(" .") != value):
        raise ValueError(f"Invalid path component: {value!r}")
    return value


def _file(root, *parts):
    """Only follow explicit local roots, never absolute paths embedded in someone else's XML."""
    root = Path(root).resolve()
    path = root.joinpath(*(_component(part) for part in parts))
    if path.resolve() != path:
        raise ValueError(f"Aliased media path: {path}")
    return path


def _sha(path, cache, size=None):
    if (path, size) not in cache:
        if not path.is_file() or not path.stat().st_size:
            return ""
        digest = hashlib.sha256()
        remaining = size
        with path.open("rb") as stream:
            while remaining is None or remaining > 0:
                chunk = stream.read(min(1024 * 1024, remaining) if remaining else 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
        cache[path, size] = digest.hexdigest()
    return cache[path, size]


def verify_mirror_banks(bank_root, bank, platforms, mirrors):
    """A configured mirror can reuse source evidence only for byte-identical Banks."""
    hashes, results = {}, {}
    for dest, source in mirrors.items():
        if source not in platforms or dest in platforms:
            raise ValueError(f"Invalid or ambiguous mirror: {dest} -> {source}")
        actual = _sha(_file(bank_root, dest, bank), hashes)
        expected = _sha(_file(bank_root, source, bank), hashes)
        results[dest] = dict(source=source, sha256=actual, source_sha256=expected,
                             verified=bool(actual) and actual == expected)
    return results


def _check_baseline(alternate, cached, delivery, result, hashes):
    """Compare independently without ever substituting for an existing tier file."""
    digest = _sha(alternate, hashes)
    result.update(baseline_file=str(alternate), baseline_sha256=digest)
    if not digest:
        return "missing_or_empty"
    if alternate.samefile(cached) or alternate.samefile(delivery):
        return "same_file_unverified"
    if digest != result["cache_sha256"]:
        return "content_mismatch"
    if result["storage"] != "prefetch":
        return "matches_cache"
    if result["cache_prefix_sha256"] != result["didx_sha256"]:
        return "bank_prefix_mismatch"
    return "matches_cache_and_prefix"


def inventory_media(plans, bank_root, *, cache_root=None, mirrors=None, dedup=None):
    """Verify every required external file. A baseline filename alone never proves dedup."""
    hashes, rows = {}, []
    platforms = {p: p for p in plans}
    for dest, source in (mirrors or {}).items():
        if source not in plans or dest in plans:
            raise ValueError(f"Invalid or ambiguous mirror: {dest} -> {source}")
        platforms[dest] = source
    for dest, platform in platforms.items():
        plan = plans[platform]
        if plan["platform"] != platform or plan["evidence_scope"] != "bank_and_manifest":
            raise ValueError(f"Missing platform-specific Bank manifest: {platform}")
        for media in plan["coverage"]:
            if not media.get("streamed"):
                continue
            key, lang = media["id"], media["language"]
            result = dict(platform=dest, manifest_platform=platform, expected_id=key, language=lang,
                          source_guid=media.get("source_guid", ""), source_name=media.get("source_name", ""),
                          storage=media["storage"], presence="unverified", file="", sha256="", cache_sha256="",
                          cache_file="", prefetch_size=media["prefetch_size"], prefetch_check="not_applicable",
                          didx_sha256=media["didx_sha256"], prefix_sha256="", cache_prefix_sha256="",
                          baseline_file="", baseline_sha256="", baseline_check="not_applicable")
            rows.append(result)
            if not _active(media):
                continue
            relative = [] if lang.casefold() == "sfx" else [lang]
            relative.append(f"{key}.wem")
            file = _file(bank_root, dest, *relative)
            baseline = (dedup or {}).get(dest)
            direct = file.exists()
            if not direct and baseline:
                file = _file(bank_root, baseline, *relative)
            result.update(file=str(file), sha256=_sha(file, hashes))
            if not result["sha256"]:
                result["presence"] = "missing_or_empty"
                continue
            if cache_root and media["source_path"]:
                path = PureWindowsPath(media["source_path"])
                if path.anchor or path.suffix.casefold() != ".wem":
                    raise ValueError(f"Invalid converted media path: {path}")
                cached = _file(cache_root, platform, *path.parts)
                result.update(cache_file=str(cached), cache_sha256=_sha(cached, hashes))
                if result["cache_sha256"] and cached.samefile(file):
                    result["presence"] = "same_file_unverified"
                    continue
            if media["storage"] == "prefetch":
                size = media["prefetch_size"]
                result["prefix_sha256"] = _sha(file, hashes, size)
                if result["cache_sha256"]:
                    result["cache_prefix_sha256"] = _sha(cached, hashes, size)
                result["prefetch_check"] = ("matched" if result["prefix_sha256"] == media["didx_sha256"]
                                            else "mismatch")
            if not result["cache_sha256"]:
                result["presence"] = "direct_unverified" if direct else "baseline_unverified"
            elif result["sha256"] != result["cache_sha256"] or result["prefetch_check"] == "mismatch":
                result["presence"] = "content_mismatch"
                if direct and baseline:
                    alternate = _file(bank_root, baseline, *relative)
                    result["baseline_check"] = _check_baseline(alternate, cached, file, result, hashes)
            else:
                result["presence"] = "direct_verified" if direct else "dedup_verified"
    return rows


def explain_media_gaps(requests, plans, *, mirrors=None, inventory=()):
    """Require a unique external source on both sides and never override an expected ID."""
    mirrors = mirrors or {}
    if set(mirrors).intersection(plans):
        raise ValueError("An explicit platform cannot also be a mirror.")
    identity = {(str(Path(p["project_file"]).resolve()), p["bank_guid"], p["bank_id"], p["bank_language"])
                for p in plans.values()}
    if len(identity) > 1:
        raise ValueError("Mixed project, Bank or language in media comparison.")
    by_id, by_source, present = defaultdict(list), defaultdict(list), defaultdict(set)
    for platform, plan in plans.items():
        if platform != plan["platform"] or plan["evidence_scope"] != "bank_and_manifest":
            raise ValueError(f"Missing platform-specific Bank manifest: {platform}")
        for row in plan["coverage"]:
            by_id[row["id"]].append((platform, row))
            if _active(row):
                by_source[platform, _source(row)].append(row)
    for item in inventory:
        present[item["platform"], item["manifest_platform"], item["expected_id"], _source(item)].add(item["presence"])

    output = []
    for request in requests:
        dest, key = request["platform"], int(request["wem_id"])
        platform = mirrors.get(dest, dest)
        result = dict(platform=dest, manifest_platform=platform, wem_id=key, mapping_status="unresolved",
                      reason="", source_guid="", source_name="", language="", expected_id="", evidence="",
                      storage="", presence="unverified", verified=False)
        output.append(result)
        if platform not in plans:
            result["reason"] = "missing_platform_evidence"
            continue
        original = by_id[key]
        if any(p == platform for p, _ in original):
            result.update(mapping_status="review", reason="id_present_in_target_bank")
            continue
        if not original or any(not _active(row) for _, row in original):
            result["reason"] = "incomplete_external_evidence"
            continue
        sources = {_source(row) for _, row in original}
        if len(sources) != 1 or len({p for p, _ in original}) != len(original):
            result.update(mapping_status="ambiguous", reason="multiple_origin_candidates")
            continue
        targets = by_source[platform, next(iter(sources))]
        if len(targets) != 1:
            result.update(mapping_status="ambiguous" if targets else "unresolved",
                          reason="multiple_target_candidates" if targets else "missing_target_source")
            continue
        target = targets[0]
        if sum(p == platform for p, _ in by_id[target["id"]]) != 1:
            result.update(mapping_status="ambiguous", reason="duplicate_target_id")
            continue
        statuses = present[dest, platform, target["id"], _source(target)]
        result.update(mapping_status="mirror_variant" if dest != platform else "platform_variant",
                      expected_id=target["id"], source_guid=target["source_guid"], source_name=target["source_name"],
                      language=target["language"], evidence=target["evidence"], storage=target["storage"],
                      presence=next(iter(statuses)) if len(statuses) == 1 else "unverified")
        result["verified"] = result["presence"] in VERIFIED_PRESENCE
        if not result["verified"]:
            result["reason"] = result["presence"]
    return output
