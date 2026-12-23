"""SoundBank cross-platform tier-consistency analysis.

Pure rules engine: no WAAPI, no UI, no Perforce I/O. Collectors feed
``BankFileRecord`` lists; ``analyze`` pivots and applies R1–R5.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

SECONDS_PER_DAY = 86400.0
STANDARD_TIER = ""
SEVERITY_ANOMALY = "anomaly"
SEVERITY_EXEMPT = "exempt"
SEVERITY_HINT = "hint"
RULE_R1 = "R1"
RULE_R2 = "R2"
RULE_R3 = "R3"
RULE_R4 = "R4"
RULE_R5 = "R5"

DEFAULT_PLATFORMS = ("Android", "iOS", "Windows", "OpenHarmony")
DEFAULT_MOBILE_PLATFORMS = ("Android", "iOS", "OpenHarmony")
DEFAULT_TIERS = ("High", "Low")


@dataclass
class BankFileRecord:
    """One generated .bnk on a single platform-tier."""

    module: str
    bank: str
    platform: str
    tier: str
    size: int = 0
    mtime: float = 0.0
    change: str = ""
    action: str = ""
    path: str = ""
    md5: str = ""


@dataclass
class TierGap:
    """Mobile coverage gap for one extra tier."""

    tier: str
    have: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)


@dataclass
class StaleItem:
    """One extra-tier file whose standard counterpart is newer."""

    platform: str
    tier: str
    gap_days: float = 0.0


@dataclass
class Finding:
    """One report row produced by a rule."""

    bank: str
    module: str
    rule: str
    severity: str
    platforms: List[str] = field(default_factory=list)
    evidence: str = ""
    risk: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    changes: List[str] = field(default_factory=list)


@dataclass
class ScanConfig:
    """Judgment parameters for a scan."""

    platforms: Tuple[str, ...] = DEFAULT_PLATFORMS
    mobile_platforms: Tuple[str, ...] = DEFAULT_MOBILE_PLATFORMS
    tiers: Tuple[str, ...] = DEFAULT_TIERS
    stale_days: int = 0
    check_md5: bool = True


@dataclass
class ScanStats:
    """Counts used by the top-line summary."""

    modules: int = 0
    banks: int = 0
    files: int = 0
    anomalies: int = 0
    exempt: int = 0
    hints: int = 0
    deleted: int = 0
    skipped: int = 0
    by_rule: Dict[str, int] = field(default_factory=dict)


@dataclass
class AnalysisResult:
    """Full scan output: findings, leftovers, and summary counts."""

    findings: List[Finding] = field(default_factory=list)
    stats: ScanStats = field(default_factory=ScanStats)
    deleted: List[BankFileRecord] = field(default_factory=list)
    skipped: int = 0
    pivot: Dict[Tuple[str, str], Dict[str, Dict[str, BankFileRecord]]] = field(
        default_factory=dict
    )


def parse_csv_names(value: str, default: Sequence[str]) -> Tuple[str, ...]:
    """Split a comma/semicolon list, falling back to ``default`` when empty."""
    text = str(value or "").strip()
    if not text:
        return tuple(default)
    parts = [item.strip() for item in text.replace(";", ",").split(",") if item.strip()]
    return tuple(parts) if parts else tuple(default)


def is_delete_action(action: str) -> bool:
    """True when a P4 headAction/action means the file is not present."""
    return str(action or "").strip().casefold() == "delete"


def match_platform_tier(
    dirname: str,
    platforms: Sequence[str],
    tiers: Sequence[str],
) -> Optional[Tuple[str, str]]:
    """Match a directory name to ``(platform, tier)``.

    Tier is a platform-directory suffix: ``Android``, ``Android_High``.
    Longer tokens win so ``Android_High`` is not parsed as standard Android.
    """
    name = str(dirname or "").strip()
    if not name:
        return None
    folded = name.casefold()
    candidates: List[Tuple[int, str, str, str]] = []
    for platform in platforms:
        plat = str(platform).strip()
        if not plat:
            continue
        for tier in tiers:
            token = f"{plat}_{str(tier).strip()}"
            candidates.append((len(token), token, plat, str(tier).strip()))
        candidates.append((len(plat), plat, plat, STANDARD_TIER))
    candidates.sort(key=lambda item: -item[0])
    for _length, token, platform, tier in candidates:
        if folded == token.casefold():
            return platform, tier
    return None


def relative_module_and_bank(
    file_path: str,
    scan_root: str,
    platforms: Sequence[str],
    tiers: Sequence[str],
) -> Optional[Tuple[str, str, str, str]]:
    """Parse ``(module, bank, platform, tier)`` from a local or depot path.

    The grouping key is (module relative to scan root, platform-relative Bank
    path). A localized Bank must not satisfy a different language's tier. The
    platform-tier segment is the path part that matches ``{Platform}`` or
    ``{Platform}_{Tier}``, searched from the file's parent toward the root.
    """
    rel_parts = _relative_parts(file_path, scan_root)
    if len(rel_parts) < 2:
        return None
    bank = rel_parts[-1]
    if not bank.casefold().endswith(".bnk"):
        return None
    for index in range(len(rel_parts) - 2, -1, -1):
        matched = match_platform_tier(rel_parts[index], platforms, tiers)
        if matched is None:
            continue
        platform, tier = matched
        module = "/".join(rel_parts[:index])
        bank = "/".join(rel_parts[index + 1:])
        return module, bank, platform, tier
    return None


def collect_directory_records(
    root_path: str,
    platforms: Sequence[str] = DEFAULT_PLATFORMS,
    tiers: Sequence[str] = DEFAULT_TIERS,
    *,
    check_md5: bool = True,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Tuple[List[BankFileRecord], int]:
    """Walk ``root_path`` for ``.bnk`` files and return ``(records, skipped)``.

    ``skipped`` counts files whose parent path has no configured platform-tier
    directory. Only same-size standard/tier pairs can satisfy R3. Do not
    read any other payloads or trust previous scans' timestamps as hashes.
    """
    root = os.path.abspath(root_path)
    records: List[BankFileRecord] = []
    fingerprints = {}
    skipped = 0

    def unavailable(exc):
        raise exc

    for dirpath, _dirnames, filenames in os.walk(root, onerror=unavailable):
        if is_cancelled is not None and is_cancelled():
            break
        for name in filenames:
            if is_cancelled is not None and is_cancelled():
                break
            if not name.casefold().endswith(".bnk"):
                continue
            full = os.path.join(dirpath, name)
            parsed = relative_module_and_bank(full, root, platforms, tiers)
            if parsed is None:
                skipped += 1
                continue
            module, bank, platform, tier = parsed
            stat = os.stat(full)
            if check_md5:
                fingerprints[full] = _identity(stat)
            records.append(
                BankFileRecord(
                    module=module,
                    bank=bank,
                    platform=platform,
                    tier=tier,
                    size=int(stat.st_size),
                    mtime=float(stat.st_mtime),
                    path=full,
                )
            )
    if check_md5:
        for platform_map in pivot_records(records).values():
            for tier_map in platform_map.values():
                if is_cancelled and is_cancelled():
                    return [], skipped
                standard = tier_map.get(STANDARD_TIER)
                if standard is None:
                    continue
                equal_size = [item for tier, item in tier_map.items()
                              if tier != STANDARD_TIER and item.size == standard.size]
                if equal_size:
                    for item in [standard, *equal_size]:
                        item.md5 = _file_md5(item.path, fingerprints[item.path], is_cancelled)
                        if not item.md5:
                            return [], skipped
    return records, skipped


def split_live_and_deleted(
    records: Iterable[BankFileRecord],
) -> Tuple[List[BankFileRecord], List[BankFileRecord]]:
    """Partition records; ``action=delete`` counts as absent."""
    live: List[BankFileRecord] = []
    deleted: List[BankFileRecord] = []
    for record in records:
        if is_delete_action(record.action):
            deleted.append(record)
        else:
            live.append(record)
    return live, deleted


def pivot_records(
    records: Iterable[BankFileRecord],
) -> Dict[Tuple[str, str], Dict[str, Dict[str, BankFileRecord]]]:
    """Index live records as ``(module, bank) → {platform: {tier: record}}``."""
    pivot: Dict[Tuple[str, str], Dict[str, Dict[str, BankFileRecord]]] = {}
    for record in records:
        bank_map = pivot.setdefault((record.module, record.bank), {})
        tier_map = bank_map.setdefault(record.platform, {})
        tier_map[record.tier] = record
    return pivot


def analyze(
    records: Sequence[BankFileRecord],
    config: Optional[ScanConfig] = None,
) -> AnalysisResult:
    """Apply R1–R5 and return findings plus summary counts.

    Delete-action records are treated as absent and kept on ``result.deleted``.
    """
    cfg = config or ScanConfig()
    live, deleted = split_live_and_deleted(records)
    pivot = pivot_records(live)
    findings: List[Finding] = []
    for key in sorted(pivot):
        platform_map = pivot[key]
        findings.extend(_rules_for_bank(key[0], key[1], platform_map, cfg))
    stats = _build_stats(live, findings, deleted_count=len(deleted))
    return AnalysisResult(
        findings=findings,
        stats=stats,
        deleted=deleted,
        pivot=pivot,
    )


def format_summary(stats: ScanStats) -> str:
    """Top-line summary used as ``ToolResult.message`` (zh default)."""
    return (
        f"扫描 {stats.modules} 个模块 · {stats.banks} 个 bank · {stats.files} 条平台级文件"
        f" → {stats.anomalies} 个异常 / {stats.exempt} 个豁免 / {stats.hints} 条提示"
    )


def _rules_for_bank(
    module: str,
    bank: str,
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    config: ScanConfig,
) -> List[Finding]:
    findings: List[Finding] = []
    r1 = _rule_r1_r2(module, bank, platform_map, config)
    if r1 is not None:
        findings.append(r1)
    findings.extend(_rule_r3(module, bank, platform_map, config))
    findings.extend(_rule_r4(module, bank, platform_map, config))
    findings.extend(_rule_r5(module, bank, platform_map, config))
    return findings


def _present(
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    platform: str,
    tier: str,
) -> Optional[BankFileRecord]:
    return platform_map.get(platform, {}).get(tier)


def _rule_r1_r2(
    module: str,
    bank: str,
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    config: ScanConfig,
) -> Optional[Finding]:
    """R1: mobile tier coverage mismatch. R2: same-batch exemption."""
    gaps: List[TierGap] = []
    extra_records: List[BankFileRecord] = []
    involved: List[str] = []
    for tier in config.tiers:
        have: List[str] = []
        missing: List[str] = []
        for platform in config.mobile_platforms:
            record = _present(platform_map, platform, tier)
            if record is None:
                missing.append(platform)
            else:
                have.append(platform)
                extra_records.append(record)
        if have and missing:
            gaps.append(TierGap(tier=tier, have=list(have), missing=list(missing)))
            for name in have + missing:
                if name not in involved:
                    involved.append(name)
    if not gaps:
        return None

    exempt = _same_batch_exemption(extra_records, platform_map)
    if exempt:
        evidence = _coverage_evidence(gaps) + "；额外档位与该平台标准版同批提交"
        risk = "正常但可疑：揭示系统性配置缺口（Wwise/构建长期只为部分移动端生成该档位）"
        return Finding(
            bank=bank,
            module=module,
            rule=RULE_R2,
            severity=SEVERITY_EXEMPT,
            platforms=involved,
            evidence=evidence,
            risk=risk,
            payload={"gaps": [_gap_dict(gap) for gap in gaps], "exempt": True},
            changes=_collect_changes(extra_records, platform_map, involved),
        )

    evidence = _coverage_evidence(gaps)
    risk = "移动端档位覆盖不齐，存在漏配或单端误增"
    return Finding(
        bank=bank,
        module=module,
        rule=RULE_R1,
        severity=SEVERITY_ANOMALY,
        platforms=involved,
        evidence=evidence,
        risk=risk,
        payload={"gaps": [_gap_dict(gap) for gap in gaps], "exempt": False},
        changes=_collect_changes(extra_records, platform_map, involved),
    )


def _same_batch_exemption(
    extra_records: Sequence[BankFileRecord],
    platform_map: Dict[str, Dict[str, BankFileRecord]],
) -> bool:
    """True when every extra-tier file was submitted with that platform's standard."""
    if not extra_records:
        return False
    for record in extra_records:
        standard = _present(platform_map, record.platform, STANDARD_TIER)
        if standard is None:
            return False
        if int(record.mtime) != int(standard.mtime):
            return False
        extra_cl = str(record.change or "").strip()
        std_cl = str(standard.change or "").strip()
        if extra_cl or std_cl:
            if extra_cl != std_cl:
                return False
    return True


def _rule_r3(
    module: str,
    bank: str,
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    config: ScanConfig,
) -> List[Finding]:
    """Hint only: extra-tier md5 equals that platform's standard (redundant copy)."""
    if not config.check_md5:
        return []
    items: List[str] = []
    platforms: List[str] = []
    for platform, tier_map in platform_map.items():
        standard = tier_map.get(STANDARD_TIER)
        if standard is None or not standard.md5:
            continue
        for tier in config.tiers:
            extra = tier_map.get(tier)
            if extra is None or not extra.md5:
                continue
            if extra.md5 == standard.md5:
                label = _tier_dir(platform, tier)
                items.append(f"{label} md5 与 {platform} 标准版相同")
                if platform not in platforms:
                    platforms.append(platform)
    if not items:
        return []
    return [
        Finding(
            bank=bank,
            module=module,
            rule=RULE_R3,
            severity=SEVERITY_HINT,
            platforms=platforms,
            evidence="冗余拷贝：" + "；".join(items),
            risk="仅作旁证，不能单独定为异常（正常 bank 也可能高低配内容相同）",
            payload={"items": items},
        )
    ]


def _rule_r4(
    module: str,
    bank: str,
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    config: ScanConfig,
) -> List[Finding]:
    """Anomaly: mobile standard newer than extra tier by more than ``stale_days``.

    Strict by default (stale_days=0): ANY positive gap means the tier was not
    rebuilt/resubmitted together with its standard. Raise stale_days to absorb
    same-batch build jitter in directory mode.
    """
    threshold = max(0, int(config.stale_days))
    stale: List[StaleItem] = []
    platforms: List[str] = []
    for platform in config.mobile_platforms:
        standard = _present(platform_map, platform, STANDARD_TIER)
        if standard is None:
            continue
        for tier in config.tiers:
            extra = _present(platform_map, platform, tier)
            if extra is None:
                continue
            gap = (float(standard.mtime) - float(extra.mtime)) / SECONDS_PER_DAY
            if gap > threshold:
                stale.append(StaleItem(platform=platform, tier=tier, gap_days=gap))
                if platform not in platforms:
                    platforms.append(platform)
    if not stale:
        return []
    bits = [
        f"{_tier_dir(item.platform, item.tier)} 落后标准版 {item.gap_days:.1f} 天"
        for item in stale
    ]
    return [
        Finding(
            bank=bank,
            module=module,
            rule=RULE_R4,
            severity=SEVERITY_ANOMALY,
            platforms=platforms,
            evidence="内容过期：" + "；".join(bits),
            risk="标准版已更新但对应档位未重新生成，设备可能仍使用旧内容",
            payload={
                "items": [
                    {
                        "platform": item.platform,
                        "tier": item.tier,
                        "gap_days": round(item.gap_days, 3),
                    }
                    for item in stale
                ]
            },
            changes=_collect_changes(
                [
                    rec
                    for rec in (
                        _present(platform_map, item.platform, item.tier)
                        for item in stale
                    )
                    if rec is not None
                ],
                platform_map,
                platforms,
            ),
        )
    ]


def _rule_r5(
    module: str,
    bank: str,
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    config: ScanConfig,
) -> List[Finding]:
    """Info/hint: non-mobile platforms never enter R1; coverage oddities only."""
    mobile = {name.casefold() for name in config.mobile_platforms}
    findings: List[Finding] = []
    for platform in config.platforms:
        if platform.casefold() in mobile:
            continue
        present_tiers = [
            tier
            for tier in config.tiers
            if _present(platform_map, platform, tier) is not None
        ]
        if not present_tiers:
            continue
        missing = [tier for tier in config.tiers if tier not in present_tiers]
        if not missing:
            continue
        have_label = "、".join(present_tiers)
        miss_label = "、".join(missing)
        findings.append(
            Finding(
                bank=bank,
                module=module,
                rule=RULE_R5,
                severity=SEVERITY_HINT,
                platforms=[platform],
                evidence=(
                    f"{platform} 有 {have_label}、无 {miss_label}"
                    f"（非移动端结构性差异，不参与移动端一致性判定）"
                ),
                risk="信息项：PC 等非移动端有独立处理逻辑，仅作提示",
                payload={
                    "platform": platform,
                    "have": present_tiers,
                    "missing": missing,
                },
            )
        )
    return findings


def _coverage_evidence(gaps: Sequence[TierGap]) -> str:
    parts = []
    for gap in gaps:
        have = "、".join(gap.have) if gap.have else "无"
        missing = "、".join(gap.missing) if gap.missing else "无"
        parts.append(f"{gap.tier}: 有 {have}；缺 {missing}")
    return "；".join(parts)


def _gap_dict(gap: TierGap) -> Dict[str, Any]:
    return {"tier": gap.tier, "have": list(gap.have), "missing": list(gap.missing)}


def _tier_dir(platform: str, tier: str) -> str:
    return platform if not tier else f"{platform}_{tier}"


def _collect_changes(
    extra_records: Sequence[BankFileRecord],
    platform_map: Dict[str, Dict[str, BankFileRecord]],
    platforms: Sequence[str],
) -> List[str]:
    seen: List[str] = []
    for record in extra_records:
        cl = str(record.change or "").strip()
        if cl and cl not in seen:
            seen.append(cl)
    for platform in platforms:
        standard = _present(platform_map, platform, STANDARD_TIER)
        if standard is None:
            continue
        cl = str(standard.change or "").strip()
        if cl and cl not in seen:
            seen.append(cl)
    return seen


def _build_stats(
    live: Sequence[BankFileRecord],
    findings: Sequence[Finding],
    *,
    deleted_count: int,
) -> ScanStats:
    modules = {record.module for record in live}
    banks = {(record.module, record.bank) for record in live}
    by_rule: Dict[str, int] = {}
    anomalies = exempt = hints = 0
    for finding in findings:
        by_rule[finding.rule] = by_rule.get(finding.rule, 0) + 1
        if finding.severity == SEVERITY_ANOMALY:
            anomalies += 1
        elif finding.severity == SEVERITY_EXEMPT:
            exempt += 1
        elif finding.severity == SEVERITY_HINT:
            hints += 1
    return ScanStats(
        modules=len(modules),
        banks=len(banks),
        files=len(live),
        anomalies=anomalies,
        exempt=exempt,
        hints=hints,
        deleted=deleted_count,
        by_rule=by_rule,
    )


def _relative_parts(file_path: str, scan_root: str) -> List[str]:
    file_norm = str(file_path or "").replace("\\", "/").rstrip("/")
    root_norm = str(scan_root or "").replace("\\", "/").rstrip("/")
    if not file_norm:
        return []
    if root_norm:
        file_fold = file_norm.casefold()
        root_fold = root_norm.casefold()
        if file_fold == root_fold:
            return []
        prefix = root_fold + "/"
        if file_fold.startswith(prefix):
            rel = file_norm[len(root_norm) :].lstrip("/")
            return [part for part in rel.split("/") if part]
    return [part for part in file_norm.split("/") if part]


def _identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _file_md5(path, expected, is_cancelled):
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        if _identity(os.fstat(handle.fileno())) != expected:
            raise OSError(f"Bank changed before hashing: {path}")
        while chunk := handle.read(1024 * 1024):
            if is_cancelled and is_cancelled():
                return ""
            digest.update(chunk)
        if _identity(os.fstat(handle.fileno())) != expected or _identity(os.stat(path)) != expected:
            raise OSError(f"Bank changed while hashing: {path}")
    return digest.hexdigest()
