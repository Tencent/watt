"""Bind an approved preview to its inputs and verify all decisions after a transaction."""
import copy
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from ..wwu_index import uncached_reads
from . import authoring
from .planning import plan_streaming
from .transaction import TransactionError, plan_recovery_generation, project_transaction
from .wwu import read_wwu_facts
from .wwu_writer import patch_work_unit


@dataclass
class Snapshot:
    facts: list
    plan: dict
    inputs: dict


def read_snapshot(project, ids, threshold, check_zerolatency, cancelled):
    inputs = {}
    facts = read_wwu_facts(project, ids, check_zerolatency, cancelled, inputs=inputs)
    plan = plan_streaming(facts, threshold=threshold, check_zerolatency=check_zerolatency,
                          backend="wwu", project_file=str(project))
    return bind_plan("check_streaming-wwu-1", facts, plan, inputs, ids)


def bind_plan(format_id, facts, plan, inputs, ids):
    binding = {"format": format_id, "inputs": inputs, "plan": plan, "ids": sorted(set(ids))}
    generation = plan_recovery_generation(plan["project_file"])
    if generation is not None:
        binding["recovery_generation"] = generation
    encoded = json.dumps(binding, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    plan["plan_id"] = hashlib.sha256(encoded).hexdigest()
    return Snapshot(facts, plan, inputs)


def recover(project):
    with project_transaction(project, verify_guard=lambda: authoring.ensure_project_closed(project)) as tx:
        return tx.recovery


def _patch_streaming(data, requested):
    properties = defaultdict(list)
    for guid, changes in requested.items():
        for change in changes:
            if change["old_value"] is not False or change["target_value"] is not True:
                raise ValueError("Unsupported streaming change.")
            properties[guid].append(change["property"])
    return patch_work_unit(data, properties)


def _expected_changes(plan):
    rows = {row["guid"]: row for row in plan["coverage"]}
    by_file = defaultdict(lambda: defaultdict(list))
    expected = copy.deepcopy(rows)
    for change in plan["changes"]:
        guid, name = change["guid"], change["property"]
        row = rows[guid]
        if (
            change["scope"] != "global"
            or row["properties"][name] != change["old_value"]
            or row["status"] != "needs_fix"
        ):
            raise ValueError("Unsupported WWU change.")
        by_file[Path(row["work_unit"])][guid].append(change)
        expected[guid]["properties"][name] = change["target_value"]
        expected[guid]["status"] = "correct"
    return by_file, expected


def apply(project, plan_id, load, cancelled, *, patch=_patch_streaming):
    expected_coverage = {}

    def build_candidates(snapshot):
        by_file, expected = _expected_changes(snapshot.plan)
        expected_coverage.update(expected)
        candidates = {}
        for path, requested in by_file.items():
            original = path.read_bytes()
            candidates[path] = (original, patch(original, requested))
        return candidates

    def verify_result(baseline, actual):
        rows = {row["guid"]: row for row in actual.plan["coverage"]}
        if rows != expected_coverage:
            raise ValueError("WWU read-back differs from the approved result.")

    return apply_saved_plan(project, plan_id, load, build_candidates, verify_result, cancelled)


def apply_saved_plan(project, plan_id, load, build_candidates, verify_result, cancelled, *,
                     structural_inventory=None):
    """Commit a tool-specific patch set under a fresh preview and its full input fingerprints."""
    def verify_approval(snapshot):
        if snapshot.plan["plan_id"] != plan_id:
            raise ValueError("WWU preview is stale or belongs to different inputs. "
                             "Run a new preview and confirm its plan.plan_id before applying.")

    with (
        uncached_reads(),
        project_transaction(project, verify_guard=lambda: authoring.ensure_project_closed(project)) as tx,
    ):
        # Recovery consumes this request, even when rollback restores exactly the
        # approved bytes or only the previous commit's journal needed cleaning.
        if tx.recovery["status"] != "none":
            raise TransactionError(
                "WWU preview is stale after automatic recovery. No new edits were applied. "
                "Run a new preview and confirm its plan.plan_id before applying.",
                details={"reason": "preview_required"},
            )
        baseline = load()
        verify_approval(baseline)
        candidates = build_candidates(baseline)
        expected_inputs = baseline.inputs.copy()
        for path, (original, candidate) in candidates.items():
            if hashlib.sha256(original).hexdigest() != baseline.inputs.get(str(path)):
                raise ValueError(f"Work Unit changed during preparation: {path}")
            expected_inputs[str(path)] = hashlib.sha256(candidate).hexdigest()

        def verify_inputs():
            if structural_inventory is None:
                verify_approval(load())
            elif structural_inventory() != baseline.inputs:
                raise ValueError("The saved project changed during structural cleanup.")
            authoring.ensure_project_closed(project)

        def verify_after_commit():
            # Deleted GUIDs cannot be looked up again as original targets.
            # Compare the entire project inventory and verify the new objects instead.
            actual = load() if structural_inventory is None else None
            if (actual.inputs if actual is not None else structural_inventory()) != expected_inputs:
                raise ValueError("WWU read-back differs from the approved input files.")
            if (actual is not None and actual.plan["changes"]) or verify_result(baseline, actual) is False:
                raise ValueError("WWU read-back differs from the approved result.")

        committed = tx.commit(candidates, is_cancelled=cancelled, verify_inputs=verify_inputs,
                              verify_result=verify_after_commit, allow_events=structural_inventory is not None)
        plan = baseline.plan
        plan["transaction"] = committed
        plan["verification"] = {"changes_verified": len(plan["changes"]), "remaining_changes": 0,
                                "work_units_written": committed["files"]}
        return baseline
