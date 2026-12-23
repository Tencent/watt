"""Reconcile a platform,wem_id warning CSV with one saved Bank across named platforms."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys
from time import perf_counter

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from watt.tools.bank_media import bank_media_session
from watt.tools.media_gaps import (
    VERIFIED_PRESENCE,
    _component,
    explain_media_gaps,
    inventory_media,
    verify_mirror_banks,
)


def _rules(items):
    rules = {}
    for item in items:
        dest, _, source = item.partition("=")
        if dest in rules or dest == source:
            raise ValueError(f"Invalid or repeated destination: {dest}")
        rules[_component(dest)] = _component(source)
    return rules


def replay(args):
    started = perf_counter()
    with args.requests.open(encoding="utf-8-sig", newline="") as stream:
        requests = list(csv.DictReader(stream))
    if not requests or not {"platform", "wem_id"}.issubset(requests[0]):
        raise ValueError("Expected a non-empty platform,wem_id CSV.")
    for row in requests:
        _component(row["platform"])
        value = row["wem_id"] or ""
        if not (value.isascii() and value.isdecimal() and len(value) <= 10 and 0 < int(value) <= 0xFFFFFFFF):
            raise ValueError("Invalid WEM ID")
    platforms = list(dict.fromkeys(map(_component, args.platform)))
    mirrors, dedup = _rules(args.mirror), _rules(args.dedup)
    if not set(dedup).union(dedup.values()).issubset(set(platforms).union(mirrors)):
        raise ValueError("Dedup rules require declared platforms.")
    bank = _component(args.bank)
    if not bank.lower().endswith(".bnk"):
        raise ValueError("Expected a .bnk filename.")
    with bank_media_session(args.project) as session:
        plans = {p: session.map_bank_media(args.bank_root / p / bank, p,
                                          soundbanks_info=args.manifest_root / p / "SoundbanksInfo.xml")
                 for p in platforms}
    checks = verify_mirror_banks(args.bank_root, bank, platforms, mirrors)
    verified = {dest: r["source"] for dest, r in checks.items() if r["verified"]}
    inventory = inventory_media(plans, args.bank_root, cache_root=args.cache_root, mirrors=verified, dedup=dedup)
    results = explain_media_gaps(requests, plans, mirrors=verified, inventory=inventory)
    for row in results:
        if row["platform"] in mirrors and row["platform"] not in verified:
            row["reason"] = "missing_or_mismatched_mirror_bank"
    confirmed = [r for r in results if r["verified"]]
    pending = [r for r in results if not r["verified"]]
    review = [r for r in inventory if r["presence"] not in VERIFIED_PRESENCE]
    summary = {
        "bank": bank, "platforms": platforms, "mirrors": mirrors, "dedup": dedup,
        "mirror_checks": checks,
        "requests": len(results), "mapping": Counter(r["mapping_status"] for r in results),
        "verified_requests": len(confirmed), "review_requests": len(pending),
        "verified_targets": len({(r["platform"], r["language"], r["expected_id"]) for r in confirmed}),
        "review_external": len(review),
        "review_baseline": Counter(r["baseline_check"] for r in review),
        "presence": Counter(r["presence"] for r in results),
        "all_external": Counter(r["presence"] for r in inventory),
        "prefetch": Counter(r["prefetch_check"] for r in inventory),
        "seconds": round(perf_counter() - started, 3),
        "banks": {p: {"summary": plan["summary"], "issues": plan["issues"]} for p, plan in plans.items()},
    }
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in [("replay", results), ("pending", pending), ("external", inventory), ("review", review)]:
        if rows:
            with (args.output / f"{name}.csv").open("x", encoding="utf-8-sig", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    with (args.output / "summary.json").open("x", encoding="utf-8") as file:
        json.dump(summary, file, indent=2, ensure_ascii=False)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("project", "bank-root", "manifest-root", "requests", "output"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--cache-root", type=Path, help="Optional converted source root containing platform dirs")
    parser.add_argument("--bank", required=True, help="Bank filename with extension")
    parser.add_argument("--platform", required=True, action="append")
    parser.add_argument("--mirror", action="append", default=[], metavar="DEST=SOURCE")
    parser.add_argument("--dedup", action="append", default=[], metavar="TIER=BASE")
    try:
        summary = replay(parser.parse_args())
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps({k: v for k, v in summary.items() if k != "banks"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
