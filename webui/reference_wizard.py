"""Show the same reference package evidence in the confirmation and the report."""
from __future__ import annotations

import json


def has_manifest(plan):
    wizard = plan.get("wizard")
    return bool(isinstance(wizard, dict) and not wizard.get("conflicts") and not plan.get("truncated")
                and not (plan.get("operations") or {}).get("move")
                and isinstance(plan.get("manifest"), dict) and plan["manifest"].get("packages"))


def choices(plan):
    """Only the four template disambiguators may be populated by a candidate."""
    for conflict in plan["wizard"].get("conflicts", []):
        if not isinstance(conflict, dict):
            continue
        field = conflict.get("field")
        if field not in ("bank", "template_sound", "template_container", "event_folder"):
            continue
        for obj in conflict.get("candidates") or []:
            if obj.get("id"):
                yield {"field": field, "id": obj["id"], "path": obj.get("path") or obj.get("name") or ""}


def draft_rows(plan, pack):
    wizard = plan["wizard"]
    for issue in wizard.get("conflicts", []):
        if isinstance(issue, str):
            yield [pack["refwizard_problem"], "", "", "", issue]
            continue
        yield [pack["refwizard_problem"], issue.get("field"), "", issue.get("code"), issue.get("message")]
        for obj in issue.get("candidates") or []:
            yield [pack["refwizard_candidate"], obj.get("name"), obj.get("id"), obj.get("path"), obj.get("type")]
    yield [pack["refwizard_scope"], "", "", "", pack["refwizard_no_move"]]
    for role, target in (wizard.get("destinations") or {}).items():
        yield [pack["refwizard_location"], role, target.get("parent"), target.get("path"),
               " · ".join(str(x) for x in (target.get("unit"), target.get("target_dir"),
                                           target.get("reuse_bank")) if x)]
    for field, value in (wizard.get("template") or {}).items():
        if value:
            yield [pack["refwizard_source"], field, value, "", ""]
    roles = (wizard.get("observations") or {}).get("roles", {})
    for role, facts in roles.items():
        for field in ("inheritance", "properties"):
            for key, buckets in facts.get(field, {}).items():
                for bucket in buckets:
                    value = bucket.get("value")
                    if field == "inheritance" and key == "output_bus" and isinstance(value, dict):
                        summary = value.get("name") or value.get("reason") or value.get("status")
                    else:
                        summary = None
                    # Include the stored data, even when a scalar is zero, false
                    # or absent, and keep differing platform values separate.
                    yield [pack["refwizard_" + field], f"{role} · {key}", ", ".join(bucket.get("sources", [])),
                           summary, json.dumps(value, ensure_ascii=False, sort_keys=True)]
        for name, buckets in facts.get("references", {}).items():
            for bucket in buckets:
                for edge in bucket.get("value") or []:
                    target = edge.get("target_type") or edge.get("name") or edge.get("target")
                    yield [pack["refwizard_reference_rule"], role, name, target, edge.get("disposition")]
    for bank_id, folders in plan.get("reused_banks", {}).items():
        for entry in folders:
            yield [pack["refwizard_reuse_bank"], entry.get("Name"), entry.get("ID"), bank_id, entry.get("WorkUnitID")]
    created = {item["id"]: item for item in plan.get("generated_objects", [])}
    for item in created.values():
        if item.get("type") == "Action" and item.get("target"):
            target = created.get(item["target"], {})
            yield [pack["refwizard_play_target"], target.get("type"), item["id"], item["target"], target.get("name")]
    per_group = (wizard.get("template") or {}).get("event_policy") == "per_group"
    for group in wizard.get("groups", []):
        label = group.get("group")
        targets = {s.get("event"): s.get("name") for s in group.get("sounds") or []}
        for event in group.get("events") or []:
            yield ["Event", event, "", label if per_group else targets.get(event),
                   "RandomSequenceContainer" if per_group else "Sound"]
        for sound in group.get("sounds") or []:
            yield [pack["refwizard_variant"], sound.get("name"), sound.get("wav"), label, sound.get("event")]


def report_rows(plan, pack):
    yield from draft_rows(plan, pack)
    for change in plan.get("changes", []):
        yield [change["property"], change["target_value"], change["guid"], change["scope"], change["work_unit"]]
    for entry in plan.get("files", []):
        yield ["WWU", entry["action"], "", entry["path"], entry.get("sha256")]
    for media in plan.get("media", []):
        yield ["WAV", "", media["input"], media["path"], media["sha256"]]
    for path in plan.get("shared_media", []):
        yield [pack["refwizard_shared"], "WAV", path, "", ""]
    for ref in plan.get("shared", []):
        yield [pack["refwizard_shared"], "", ref, "", ""]


def display_row(row):
    values = ["" if value is None else str(value) for value in row]
    return ["'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s for s in values]
