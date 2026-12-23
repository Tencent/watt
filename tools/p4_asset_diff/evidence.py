"""Keep ambiguous object evidence in reports without making it a navigation target."""
from dataclasses import asdict

from .references import reference_requests
from .wwise_lookup import (
    WwiseObjectInfo, canonical_wwise_type, has_conflicting_expected_types,
    normalize_expected_types, project_candidates,
)


def resolve_candidates(paths, requests, cancelled):
    candidates = project_candidates(paths, requests, cancelled)
    matched = {}
    for key, choices in candidates.items():
        types = normalize_expected_types(requests[key])
        if len(choices) != 1 or has_conflicting_expected_types(types):
            continue
        item = choices[0]
        if types and "*" not in types and canonical_wwise_type(item["object_type"]) not in types:
            continue
        matched[key] = WwiseObjectInfo(**{name: item[name] for name in WwiseObjectInfo.__dataclass_fields__})
    return matched, candidates


def annotate(rows, identity, requests, resolved, candidates, project, error):
    evidence = {}
    for key, expected in requests.items():
        choices = candidates.get(key, [])
        if has_conflicting_expected_types(expected):
            status = "type_conflict"
        elif key in resolved:
            status = "matched"
            if not choices:
                choices = [{**asdict(resolved[key]), "project_file": project}]
        elif len(choices) > 1:
            status = "ambiguous"
        elif choices:
            status = "type_mismatch"
        else:
            status = "unverified" if error or not project else "not_found"
        evidence[key] = {"short_id": key, "expected_types": sorted(expected),
                         "status": status, "candidates": choices}
    for row in rows:
        if not str(row.get("asset") or "").lower().endswith(".bnk"):
            continue
        owner = identity(row.get("object_path"))[0]
        refs = list(dict.fromkeys(k for k, _ in reference_requests(row)))
        records = []
        if owner in evidence:
            records.append({"role": "owner", **evidence[owner]})
        records.extend({"role": "reference", **evidence[k]} for k in refs if k in evidence)
        if records:
            row["wwise_evidence"] = records
            row["wwise_status"] = records[0]["status"] if owner in evidence else "no_owner"
            row["wwise_projects"] = list(dict.fromkeys(
                c["project_file"] for r in records for c in r["candidates"] if c.get("project_file")))
