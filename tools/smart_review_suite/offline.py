"""Review explicit Sound GUIDs and apply selected fields from one saved snapshot."""
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path

from ..check_bus.tool import CheckBusTool
from ..check_concurrency.tool import CheckConcurrencyTool
from ..check_streaming import wwu, wwu_apply
from ..check_streaming.transaction import TransactionError
from ..check_streaming.planning import STREAMING, ZERO_LATENCY, plan_streaming
from ..check_streaming.wwu_apply import bind_plan
from ..utils import ToolResult
from ..wwu_request import canonical_guid
from ..wwu_review import hierarchy_report, open_review
from ..wwu_sound_properties import plan_sound_properties, patch_work_unit
from .tool import ReviewIssue, _RULE_PARAM_KEYS


def merge_changes(plans, ids):
    """A Sound property can have one global transition across all enabled rules."""
    allowed = set(ids)
    changes = {}
    for rule, plan in plans.items():
        for change in plan["changes"]:
            guid = canonical_guid(change["guid"])
            name = change["property"]
            if name == wwu.XML_NAMES[ZERO_LATENCY]:
                name = ZERO_LATENCY
            row_id = f"{guid}|{name}"
            if guid not in allowed or change["scope"] != "global" or name not in ("Volume", STREAMING, ZERO_LATENCY):
                raise ValueError(f"Unexpected WWU review change: {row_id}")
            current = {**change, "guid": guid, "property": name, "row_id": row_id, "rule": rule}
            existing = changes.get(row_id)
            if existing:
                if any(type(existing[k]) is not type(current[k]) or existing[k] != current[k]
                       for k in ("old_value", "target_value")):
                    raise ValueError(f"Conflicting WWU review changes: {row_id}")
            else:
                changes[row_id] = current
    return list(changes.values())


def _review_rules(tool, batch, options):
    plans, issues = {}, []
    if options["check_volume"]:
        plans["check_volume"] = plan_sound_properties(
            "check_volume", batch.index.path, batch.index.project, batch.rows, {},
        )
    if options["check_streaming"]:
        # Missing audio must not prevent Bus, Volume or concurrency checks on
        # the same Sound. Only the streaming rule receives audio skip reasons.
        rows = [(replace(fact, properties={}), node) for fact, node in batch.rows]
        zero = options["check_zerolatency"]
        facts = wwu.streaming_facts(batch.index.path, batch.index.project, rows, zero,
                                    tool.is_cancelled, inputs=batch.inputs)
        plans["check_streaming"] = plan_streaming(
            facts, threshold=options["streaming_threshold"], check_zerolatency=zero,
            backend="wwu", project_file=str(batch.index.path),
        )
    if options["check_bus"]:
        result = hierarchy_report(tool._bind_check_tool(CheckBusTool()), batch, direct_only=options["bus_direct_only"])
        plans["check_bus"] = result.plan
        issues.extend(tool._issues_from_bus(result))
    if options["check_concurrency"]:
        result = hierarchy_report(tool._bind_check_tool(CheckConcurrencyTool()), batch)
        plans["check_concurrency"] = result.plan
        issues.extend(tool._issues_from_concurrency(result))
    return plans, issues


def _assemble(tool, batch, options, plans, issues):
    by_guid = {fact.obj["id"]: fact.obj for fact, _ in batch.rows}
    coverage = {fact.obj["id"]: {"guid": fact.obj["id"], "name": fact.obj["name"], "path": fact.obj.get("path", ""),
                                 "work_unit": fact.work_unit, "rules": {}}
                for fact, _ in batch.rows}
    skipped, summaries = [], {}
    for rule, report in plans.items():
        summaries[rule] = dict(Counter(row["status"] for row in report["coverage"]))
        for row in report["coverage"]:
            guid = row["guid"]
            coverage[guid]["rules"][rule] = {k: v for k, v in row.items() if k not in coverage[guid]}
            if row["status"] == "skipped":
                skipped.append({"guid": guid, "rule": rule, "reason": row["reason"]})
    for row in coverage.values():
        statuses = {rule["status"] for rule in row["rules"].values()}
        if "skipped" in statuses:
            row["status"] = "partial" if len(statuses) > 1 else "skipped"
        elif "needs_fix" in statuses:
            row["status"] = "needs_fix"
        elif "issue" in statuses:
            row["status"] = "issue"
        elif "correct" in statuses:
            row["status"] = "correct"
        else:
            row["status"] = next(iter(statuses)) if len(statuses) == 1 else "not_applicable"

    changes = merge_changes(plans, batch.ids)
    labels = {"Volume": "volume", STREAMING: "streaming", ZERO_LATENCY: "zero_latency"}
    planned = []
    for change in changes:
        obj = by_guid[change["guid"]]
        field = change["property"]
        planned.append(ReviewIssue(
            rule=tool.t("smart_review_suite_rule_" + labels[field]), severity="Warning",
            fixable=not skipped, obj=obj, path=obj["path"], current=f"{field}={change['old_value']}",
            expected=f"{field}={change['target_value']}", details=change["row_id"], status="proposed",
            fix_property=field, fix_value=change["target_value"], old_value=change["old_value"],
        ))
    summary = {"targets": len(batch.ids), "issues": len(planned) + len(issues), "changes": len(changes),
               "unverified": len(skipped), "rules": summaries}
    plan = {"backend": "wwu", "scope": "global", "read_only": True, "tool": tool.tool_id,
            "project_file": str(batch.index.path), "options": options, "changes": changes,
            "coverage": list(coverage.values()), "unverified": skipped, "summary": summary}
    bind_plan("smart-review-suite-2", [], plan, batch.inputs, batch.ids)
    for row in skipped:
        obj = by_guid[row["guid"]]
        issues.append(ReviewIssue(
            rule=row["rule"], severity="Warning", fixable=False, obj=obj, path=obj.get("path", ""),
            current="", expected="", details="", status="skipped", reason=row["reason"],
        ))
    message = tool.t("smart_review_suite_wwu_summary", summary["targets"], summary["issues"],
                     len(changes), len(skipped))
    if message == "smart_review_suite_wwu_summary":
        message = (f"Read-only WWU review: {summary['targets']} Sounds, {summary['issues']} issues, "
                   f"{len(changes)} proposed changes, {len(skipped)} unverified checks.")
    result = tool._suite_result(message, planned + issues, can_fix=bool(changes and not skipped), success=not skipped)
    result.plan = plan
    return result


def _apply(tool, project, behavior, read):
    chosen = set(behavior["selected_ids"])

    def load():
        result, inputs = read()
        if not result.success:
            raise ValueError("Review contains unverified rules. Resolve them before applying.")
        plan = result.plan.copy()
        # The approval still covers the entire preview. Only selected rows are
        # expected to disappear after applying, and the rest must be identical.
        plan["changes"] = [c for c in plan["changes"] if c["row_id"] in chosen]
        plan["remaining"] = [c for c in result.plan["changes"] if c["row_id"] not in chosen]
        return wwu_apply.Snapshot(result, plan, inputs)

    def candidates(snapshot):
        plan = snapshot.plan
        if {c["row_id"] for c in plan["changes"]} != chosen:
            raise ValueError("Missing or non-fixable WWU review row.")
        files = {row["guid"]: Path(row["work_unit"]) for row in plan["coverage"] if row["work_unit"]}
        grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for change in plan["changes"]:
            guid = change["guid"]
            grouped[files[guid]][change["rule"]][guid].append(change)
        result = {}
        for path, changes in grouped.items():
            original = patched = path.read_bytes()
            for rule, patch in (("check_volume", patch_work_unit), ("check_streaming", wwu_apply._patch_streaming)):
                if rule in changes:
                    patched = patch(patched, changes[rule])
            result[path] = original, patched
        return result

    def verify(before, after):
        if before.plan["remaining"] != after.plan["remaining"]:
            raise ValueError("Unselected review rows changed during apply.")
        rows = {r["guid"]: r["rules"] for r in after.plan["coverage"]}
        for change in before.plan["changes"]:
            value = rows[change["guid"]][change["rule"]]["properties"][change["property"]]
            if type(value) is not type(change["target_value"]) or value != change["target_value"]:
                raise ValueError("Read-back differs for " + change["row_id"])

    snapshot = wwu_apply.apply_saved_plan(project, behavior["plan_id"], load, candidates, verify, tool.is_cancelled)
    result, plan = snapshot.facts, snapshot.plan
    plan["read_only"] = False
    plan["verification"]["remaining_changes"] = len(plan["remaining"])
    plan["summary"] = {**plan["summary"], "changes": len(chosen), "unselected": len(plan["remaining"])}
    for issue in result.items:
        if issue.fixable:
            issue.status = "verified" if issue.details in chosen else "not_selected"
            issue.actual_value = issue.fix_value if issue.details in chosen else issue.old_value
            issue.fixable = False
    result.message = f"Verified {len(chosen)} WWU fields. Left {len(plan['remaining'])} rows unchanged."
    result.plan = plan
    result.can_fix = False
    return result


def review_saved(tool, params, context=None):
    config = params["tool_params"]
    project = Path(config["project_file"]).absolute()
    behavior = params["behavior"]
    writing = behavior.get("apply_fix")
    if writing:
        policy = getattr(context, "permission_policy", None)
        if policy is None:
            return ToolResult(False, "WWU writes require confirmed write and filesystem permissions.")
        policy.require_write("Apply selected WWU review fields.")
        policy.require_filesystem("Write the WWU transaction and recovery journal.")
    options = {key: config.get(key, True) for key in _RULE_PARAM_KEYS}
    options.update(streaming_threshold=float(config.get("streaming_threshold", 5)),
                   check_zerolatency=config.get("check_zerolatency", True),
                   bus_direct_only=config.get("bus_direct_only", False))
    hierarchy = options["check_bus"] or options["check_concurrency"]
    def read():
        with open_review(config["project_file"], params["target"]["ids"], tool.is_cancelled,
                         hierarchy=hierarchy) as batch:
            plans, issues = _review_rules(tool, batch, options)
            return _assemble(tool, batch, options, plans, issues), batch.inputs

    try:
        if behavior.get("recover"):
            recovery = wwu_apply.recover(project)
            return ToolResult(True, f"WWU recovery: {recovery['status']}.",
                              plan={"backend": "wwu", "project_file": str(project), "recovery": recovery})
        return _apply(tool, project, behavior, read) if writing else read()[0]
    except TransactionError as exc:
        return ToolResult(False, str(exc), plan=exc.as_plan(project))
    except (ValueError, RuntimeError, OSError) as exc:
        return ToolResult(False, str(exc), plan={"backend": "wwu", "read_only": True})
