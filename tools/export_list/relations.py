"""Join explicit Bank definitions to Event ancestors by GUID, never by a path prefix."""
from collections import Counter, defaultdict

from .snapshot import CONTAINERS, check, key


def _unit(obj):
    value = obj.get("workunit")
    if obj.get("type") == "WorkUnit":
        return obj["id"]
    return value.get("id", "") if isinstance(value, dict) else value or ""


def _lineage(event, objects):
    lineage, seen = [], set()
    current = event
    while current:
        guid = key(current["id"])
        if guid in seen:
            return lineage, f"cyclic_parent {guid}"
        seen.add(guid)
        if len(objects[guid]) != 1:
            return lineage, f"ambiguous_definition {guid}"
        lineage.append(current)
        parent = key(current.get("parent"))
        if not parent:
            if current["type"] == "Event" or current["type"] == "Folder":
                return lineage, f"unresolved_parent {guid}"
            break
        owners = objects.get(parent, [])
        if not owners and current.get("path", "").rsplit("\\", 1)[0].casefold() == "\\events":
            break  # WAAPI descendants omit the Events root.
        if len(owners) != 1:
            return lineage, f"{'ambiguous' if owners else 'unresolved'}_parent {parent}"
        current = owners[0]
        if current["type"] not in CONTAINERS or current.get("external"):
            return lineage, f"invalid_parent {parent}"
    return lineage, ""


def _references(snapshot, cancelled):
    links = defaultdict(list)
    banks = []
    counts = Counter(key(b["id"]) for b in snapshot.banks)
    names = Counter(b["name"].casefold() for b in snapshot.banks)
    for bank in snapshot.banks:
        check(cancelled)
        issues = list(bank.get("issues", []))
        label = bank["name"]
        if names[label.casefold()] > 1:
            label += f" [{bank['id']}]"
        report = {"bank": {k: v for k, v in bank.items() if k not in ("refs", "issues")},
                  "label": label, "inclusions": [], "direct_events": [], "indirect_events": [],
                  "excluded_events": [], "cross_work_units": [], "issues": issues}
        banks.append(report)
        if counts[key(bank["id"])] != 1:
            issues.append(f"ambiguous_bank {bank['id']}")
            continue
        for ref in bank["refs"]:
            guid = key(ref["object"])
            matches = snapshot.objects.get(guid, [])
            reason = ""
            if len(matches) != 1:
                reason = "ambiguous_definition" if matches else "unresolved_reference"
            elif ref.get("unit") and key(ref["unit"]) != key(_unit(matches[0])):
                reason = "work_unit_mismatch"
            if reason:
                issues.append(f"{reason} {ref['object']}")
                if ref["exclude"]:
                    report["unknown_exclusion"] = True
                continue
            obj = matches[0]
            if not ref["exclude"]:
                report["inclusions"].append(f"{obj.get('name') or obj['id']} ({obj['type']})")
            if obj.get("external"):
                continue
            if ref["exclude"]:
                kind = "excluded"
            elif ref["events"] is None:
                issues.append(f"unresolved_filter {ref['object']}")
                continue
            else:
                kind = "included" if ref["events"] else "filtered"
            links[guid].append((len(banks) - 1, kind))
    return banks, links


def build_reports(snapshot, cancelled):
    banks, links = _references(snapshot, cancelled)
    incomplete = any(b["issues"] for b in banks)
    for bank in banks:
        if bank["bank"].get("path_issue"):
            bank["issues"].append(bank["bank"]["path_issue"])
    events = []
    for event in snapshot.events:
        check(cancelled)
        lineage, problem = _lineage(event, snapshot.objects)
        row = {"id": event["id"], "name": event["name"], "path": event.get("path", ""),
               "work_unit": _unit(event), "structure": event.get("structure", ""),
               "direct_banks": [], "indirect_banks": [], "excluded_banks": [],
               "cross_work_units": [], "issues": [], "via": []}
        if event.get("action_issue"):
            row["issues"].append(event["action_issue"])
        if event.get("path_issue"):
            row["issues"].append(event["path_issue"])
        if problem:
            row["issues"].append(problem)
        candidates = defaultdict(list)
        for obj in lineage:
            for idx, kind in links.get(key(obj["id"]), []):
                candidates[idx].append((kind, obj))
        included = []
        for idx, routes in candidates.items():
            bank = banks[idx]
            label = bank["label"]
            if problem or bank.get("unknown_exclusion"):
                bank["issues"].append(f"unverified_event {event['id']}")
                row["issues"].append(f"unverified_bank {label}")
                continue
            active = [obj for kind, obj in routes if kind == "included"]
            if any(kind == "excluded" for kind, _ in routes) or not active:
                row["excluded_banks"].append(label)
                bank["excluded_events"].append(event["name"])
                continue
            included.append(label)
            for kind, test in (("direct", True), ("indirect", False)):
                if any((obj is event) == test for obj in active):
                    row[kind + "_banks"].append(label)
                    bank[kind + "_events"].append(event["name"])
            for obj in active:
                if obj is event:
                    continue
                via = f"{label} ← {obj.get('path') or obj.get('name', '')} [{obj['id']}]"
                row["via"].append(via)
                owner = _unit(obj)
                if owner and row["work_unit"] and key(owner) != key(row["work_unit"]):
                    crossing = f"{owner} → {row['work_unit']}"
                    row["cross_work_units"].append(f"{label} {crossing}")
                    bank["cross_work_units"].append(f"{event['name']} {crossing}")
        if incomplete and not included:
            row["issues"].append("incomplete_bank_definitions")
        row["has_banks"] = True if included else None if incomplete or problem or event.get("path_issue") else False
        row["banks"] = ", ".join(included)
        events.append(row)
    issues = list(snapshot.issues)
    issues.extend(f"{b['label']} {reason}" for b in banks for reason in b["issues"])
    return events, banks, issues
