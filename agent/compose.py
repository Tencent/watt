"""Compose multiple saved-project (WWU) Sound edits into one atomic transaction."""

from __future__ import annotations

from collections import defaultdict
import copy
import math
from pathlib import Path
import re
import time
from typing import Any, Callable

from watt.agent.errors import AgentError, ExitCode
from watt.agent.permissions import PermissionPolicy
from watt.tools import wwu_sound_properties as sounds
from watt.tools import wwu_sound_schema as schema_defs
from watt.tools.add_note import offline as notes_offline
from watt.tools.check_streaming import wwu, wwu_apply
from watt.tools.check_streaming.planning import EvidenceError
from watt.tools.check_streaming.transaction import TransactionError
from watt.tools.property_copy import offline as prop_offline
from watt.tools.wwu_request import canonical_guid


COMPOSABLE_TOOLS = (
    "check_volume",
    "check_positioning",
    "check_streaming",
    "property_copy",
    "add_note",
)
_PLAN_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MATCH_MODES = ("prefix", "suffix", "contains")


def _param_error(message: str, *, hint: str = "") -> AgentError:
    return AgentError(
        "PARAM_ERROR",
        message,
        ExitCode.PARAM_ERROR,
        recoverable=True,
        hint=hint or "Inspect `tools compose --help` for the composed WWU request schema.",
    )


def _normalize_ids(target: Any, *, step_label: str) -> list[str]:
    if not isinstance(target, dict) or target.get("mode") != "ids":
        raise _param_error(f"{step_label} requires target.mode='ids' with a non-empty list of Sound GUIDs.")
    raw_ids = target.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise _param_error(f"{step_label} requires a non-empty target.ids list.")
    if target.keys() - {"mode", "ids"}:
        raise _param_error(f"{step_label} target only supports 'mode' and 'ids'.")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_ids:
        try:
            guid = canonical_guid(raw)
        except (TypeError, ValueError, AttributeError) as exc:
            raise _param_error(f"{step_label} has invalid GUID: {raw!r}") from exc
        if guid in seen:
            raise _param_error(f"{step_label} contains duplicate GUID: {guid}")
        seen.add(guid)
        normalized.append(guid)
    return normalized


def _validate_step(
    index: int,
    step: Any,
    *,
    default_target: Any,
    project_file: str,
) -> dict[str, Any]:
    label = f"steps[{index}]"
    if not isinstance(step, dict):
        raise _param_error(f"{label} must be a JSON object.")
    unknown_keys = set(step) - {"tool_id", "target", "tool_params"}
    if unknown_keys:
        raise _param_error(f"{label} has unsupported keys: {', '.join(sorted(unknown_keys))}")
    tool_id = step.get("tool_id")
    if tool_id not in COMPOSABLE_TOOLS:
        raise _param_error(
            f"{label}.tool_id={tool_id!r} is not composable. Supported: {', '.join(COMPOSABLE_TOOLS)}."
        )
    target = step.get("target") if "target" in step else default_target
    ids = _normalize_ids(target, step_label=f"{label} ({tool_id})")
    raw_opts = step.get("tool_params", {})
    if not isinstance(raw_opts, dict):
        raise _param_error(f"{label}.tool_params must be a JSON object.")
    if "project_file" in raw_opts and Path(str(raw_opts["project_file"])).resolve() != Path(project_file).resolve():
        raise _param_error(f"{label}.tool_params.project_file must match top-level tool_params.project_file.")
    opts = {k: v for k, v in raw_opts.items() if k != "project_file"}

    if tool_id == "check_volume":
        unknown = set(opts) - {"check_children", "check_selected", "output_all"}
        if unknown:
            raise _param_error(f"{label} (check_volume) does not accept extra tool_params: {sorted(unknown)}")
        if opts.get("check_children", False) is not False:
            raise _param_error(
                f"{label} (check_volume) WWU compose only targets explicit target.ids (set check_children=false or"
                " omit it)."
            )
        if opts.get("check_selected", True) is not True:
            raise _param_error(f"{label} (check_volume) WWU compose requires check_selected=true (or omitted).")
        if "output_all" in opts and not isinstance(opts["output_all"], bool):
            raise _param_error(f"{label} (check_volume) output_all must be a boolean.")
        return {"index": index, "tool_id": tool_id, "ids": ids, "options": {}}

    if tool_id == "check_positioning":
        unknown = set(opts) - {"match", "match_mode", "expected", "check_override", "output_all"}
        if unknown:
            raise _param_error(f"{label} (check_positioning) unsupported tool_params: {sorted(unknown)}")
        if "output_all" in opts and not isinstance(opts["output_all"], bool):
            raise _param_error(f"{label} (check_positioning) output_all must be a boolean.")
        match = str(opts.get("match", "")).strip()
        if not match:
            raise _param_error(f"{label} (check_positioning) requires a non-empty tool_params.match.")
        match_mode = str(opts.get("match_mode", "suffix"))
        if match_mode not in _MATCH_MODES:
            raise _param_error(f"{label} (check_positioning) match_mode must be one of {_MATCH_MODES}.")
        expected = str(opts.get("expected", "2D"))
        if expected not in sounds.POSITION_TARGETS:
            raise _param_error(f"{label} (check_positioning) unsupported expected={expected!r}.")
        check_override = opts.get("check_override", True)
        if not isinstance(check_override, bool):
            raise _param_error(f"{label} (check_positioning) check_override must be a boolean.")
        return {
            "index": index,
            "tool_id": tool_id,
            "ids": ids,
            "options": {
                "match": match,
                "match_mode": match_mode,
                "expected": expected,
                "check_override": check_override,
            },
        }

    if tool_id == "check_streaming":
        unknown = set(opts) - {"threshold", "check_zerolatency", "event_actions", "output_all"}
        if unknown:
            raise _param_error(f"{label} (check_streaming) unsupported tool_params: {sorted(unknown)}")
        if opts.get("event_actions", "off") != "off":
            raise _param_error(f"{label} (check_streaming) WWU compose requires event_actions='off' (or omitted).")
        if "output_all" in opts and not isinstance(opts["output_all"], bool):
            raise _param_error(f"{label} (check_streaming) output_all must be a boolean.")
        threshold = opts.get("threshold", 5.0)
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not math.isfinite(float(threshold))
            or float(threshold) <= 0
        ):
            raise _param_error(f"{label} (check_streaming) threshold must be a positive number.")
        check_zl = opts.get("check_zerolatency", True)
        if not isinstance(check_zl, bool):
            raise _param_error(f"{label} (check_streaming) check_zerolatency must be a boolean.")
        return {
            "index": index,
            "tool_id": tool_id,
            "ids": ids,
            "options": {"threshold": float(threshold), "check_zerolatency": check_zl},
        }

    if tool_id == "add_note":
        unknown = set(opts) - {"content", "is_prefix", "include_descendants", "output_all"}
        if unknown:
            raise _param_error(f"{label} (add_note) unsupported tool_params: {sorted(unknown)}")
        if opts.get("include_descendants", False) is not False:
            raise _param_error(
                f"{label} (add_note) WWU compose only targets explicit target.ids (set include_descendants=false or"
                " omit it)."
            )
        if "output_all" in opts and not isinstance(opts["output_all"], bool):
            raise _param_error(f"{label} (add_note) output_all must be a boolean.")
        content = opts.get("content")
        if not isinstance(content, str) or not content.strip():
            raise _param_error(f"{label} (add_note) requires a non-empty string tool_params.content.")
        is_prefix = opts.get("is_prefix", True)
        if not isinstance(is_prefix, bool):
            raise _param_error(f"{label} (add_note) is_prefix must be a boolean.")
        return {
            "index": index,
            "tool_id": tool_id,
            "ids": ids,
            "options": {"content": content, "is_prefix": is_prefix},
        }

    # property_copy
    if "output_all" in opts:
        if not isinstance(opts["output_all"], bool):
            raise _param_error(f"{label} (property_copy) output_all must be a boolean.")
        opts = {k: v for k, v in opts.items() if k != "output_all"}
    mode = opts.get("mode")
    if mode not in ("set", "apply"):
        raise _param_error(f"{label} (property_copy) in compose only supports mode='set' or mode='apply'.")
    synthetic = {
        "target": {"mode": "ids", "ids": ids},
        "behavior": {"backend": "wwu", "apply_fix": False, "dry_run": True},
        "tool_params": {**opts, "project_file": project_file},
    }
    valid, message = prop_offline.validate_saved(synthetic)
    if not valid:
        raise _param_error(f"{label} (property_copy): {message}")
    if mode == "set":
        step_options = {"mode": "set", "values": dict(opts["values"])}
    else:
        step_options = {
            "mode": "apply",
            "source_id": canonical_guid(opts["source_id"]),
            "fields": [f for f in prop_offline.EXTENDED_FIELDS if f in opts["fields"]],
        }
    return {"index": index, "tool_id": tool_id, "ids": ids, "options": step_options}


def validate_compose_request(params: dict[str, Any], *, apply_fix: bool) -> dict[str, Any]:
    if not isinstance(params, dict):
        raise _param_error("Compose params must be a JSON object.")
    unknown_top = set(params) - {"target", "behavior", "tool_params", "timeout_sec"}
    if unknown_top:
        raise _param_error(f"Unsupported compose top-level keys: {', '.join(sorted(unknown_top))}")

    timeout_sec: float | None = None
    if "timeout_sec" in params and params["timeout_sec"] is not None:
        raw_timeout = params["timeout_sec"]
        if (
            isinstance(raw_timeout, bool)
            or not isinstance(raw_timeout, (int, float))
            or not math.isfinite(float(raw_timeout))
            or float(raw_timeout) <= 0
        ):
            raise _param_error("timeout_sec must be a positive number.")
        timeout_sec = float(raw_timeout)

    behavior = params.get("behavior", {})
    tool_params = params.get("tool_params", {})
    if not isinstance(behavior, dict) or not isinstance(tool_params, dict):
        raise _param_error("behavior and tool_params must be JSON objects.")
    unknown_beh = set(behavior) - {"backend", "apply_fix", "dry_run", "plan_id", "recover"}
    if unknown_beh:
        raise _param_error(f"Unsupported compose behavior keys: {', '.join(sorted(unknown_beh))}")

    backend = behavior.get("backend", "wwu")
    if backend != "wwu":
        raise _param_error("tools compose currently supports behavior.backend='wwu' only.")

    for flag in ("apply_fix", "dry_run", "recover"):
        if flag in behavior and not isinstance(behavior[flag], bool):
            raise _param_error(f"behavior.{flag} must be a boolean.")

    project_file = tool_params.get("project_file")
    if not isinstance(project_file, str) or Path(project_file).suffix.lower() != ".wproj":
        raise _param_error("tools compose requires tool_params.project_file pointing to a .wproj file.")
    if not Path(project_file).is_file():
        raise _param_error(f"Project file does not exist: {project_file}")

    recover = bool(behavior.get("recover", False))
    if recover:
        if not apply_fix or "plan_id" in behavior or params.get("target") or set(tool_params) != {"project_file"}:
            raise _param_error(
                "Compose recovery requires --apply and only tool_params.project_file, without target, steps, or"
                " plan_id."
            )
        return {
            "project_file": str(Path(project_file).absolute()),
            "recover": True,
            "steps": [],
            "plan_id": None,
            "timeout_sec": timeout_sec,
        }

    plan_id = behavior.get("plan_id")
    if apply_fix:
        if not isinstance(plan_id, str) or not _PLAN_ID_RE.fullmatch(plan_id):
            raise _param_error(
                "Run a compose preview first, copy plan.plan_id to behavior.plan_id, then re-run with --apply."
            )
    elif "plan_id" in behavior:
        raise _param_error("behavior.plan_id belongs to a confirmed --apply; omit it to create a new preview.")

    unknown_tp = set(tool_params) - {"project_file", "steps"}
    if unknown_tp:
        raise _param_error(f"Unsupported compose tool_params keys: {', '.join(sorted(unknown_tp))}")
    raw_steps = tool_params.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise _param_error("tool_params.steps must be a non-empty list of step objects.")

    default_target = params.get("target")
    normalized_steps = [
        _validate_step(idx, step, default_target=default_target, project_file=project_file)
        for idx, step in enumerate(raw_steps)
    ]
    return {
        "project_file": str(Path(project_file).absolute()),
        "recover": False,
        "steps": normalized_steps,
        "plan_id": plan_id,
        "timeout_sec": timeout_sec,
    }


def _evaluate_step(
    project: Path, step: dict[str, Any], cancelled: Callable[[], bool]
) -> tuple[wwu_apply.Snapshot, dict[str, int]]:
    tool_id = step["tool_id"]
    ids = step["ids"]
    options = step["options"]
    schemas_by_guid: dict[str, int] = {}

    if tool_id in ("check_volume", "check_positioning"):
        inputs: dict[str, str] = {}
        root, nodes = wwu.read_sound_nodes(project, ids, cancelled, inputs=inputs)
        for fact, _ in nodes:
            schemas_by_guid[fact.obj["id"]] = int(fact.schema or 80)
        plan = sounds.plan_sound_properties(tool_id, project, root, nodes, options)
        return wwu_apply.Snapshot([], plan, inputs), schemas_by_guid

    if tool_id == "check_streaming":
        snap = wwu_apply.read_snapshot(
            project, ids, options["threshold"], options["check_zerolatency"], cancelled
        )
        for fact in snap.facts:
            schemas_by_guid[fact.obj["id"]] = int(fact.schema or 80)
        return snap, schemas_by_guid

    if tool_id == "add_note":
        snap = notes_offline.snapshot("add_note", project, ids, options, cancelled)
        return snap, schemas_by_guid

    if tool_id == "property_copy":
        if options["mode"] == "set":
            snap = prop_offline._snapshot_set("property_copy", project, ids, options, cancelled)
        else:
            snap = prop_offline._snapshot_copy("property_copy", project, ids, options, cancelled)
        return snap, schemas_by_guid

    raise ValueError(f"Unsupported compose step tool_id: {tool_id}")


def _values_equal_for_change(prop_name: str, a: Any, b: Any) -> bool:
    if prop_name == "Notes":
        return a == b
    spec = schema_defs.SPECS_BY_NAME.get(prop_name)
    if spec is not None:
        return schema_defs.values_equal(spec, a, b)
    return a == b


def _build_composed_snapshot(
    project: Path,
    steps: list[dict[str, Any]],
    cancelled: Callable[[], bool],
) -> tuple[wwu_apply.Snapshot, list[dict[str, Any]]]:
    resolved_project = project.resolve()
    merged_inputs: dict[str, str] = {}
    all_ids: set[str] = set()
    step_summaries: list[dict[str, Any]] = []
    step_plans: list[dict[str, Any]] = []
    work_unit_by_guid: dict[str, str] = {}
    name_by_guid: dict[str, str] = {}
    path_by_guid: dict[str, str] = {}

    # Track planned changes keyed by (guid, wire_property) -> dict
    planned: dict[tuple[str, str], dict[str, Any]] = {}
    # Track properties verified as already satisfying a step's invariant (status == "correct")
    invariants: dict[tuple[str, str], list[tuple[int, str, Any]]] = defaultdict(list)
    conflicts: list[dict[str, Any]] = []

    for step in steps:
        all_ids.update(step["ids"])
        snap, schemas_by_guid = _evaluate_step(resolved_project, step, cancelled)
        for key, digest in snap.inputs.items():
            prev = merged_inputs.get(key)
            if prev is not None and prev != digest:
                raise ValueError(f"Input file changed while building composed preview: {key}")
            merged_inputs[key] = digest

        plan = snap.plan
        step_plans.append(plan)
        step_changed_keys: set[tuple[str, str]] = set()
        for raw_change in plan.get("changes", []):
            c_guid = raw_change["guid"]
            c_prop = raw_change["property"]
            c_schema = schemas_by_guid.get(c_guid, 80)
            c_wire = (
                schema_defs.resolve_spec(c_prop, c_schema).name
                if step["tool_id"] == "check_streaming" and c_prop != "Notes"
                else c_prop
            )
            step_changed_keys.add((c_guid, c_wire))

        coverage_by_guid = {row["guid"]: row for row in plan.get("coverage", [])}
        for guid, row in coverage_by_guid.items():
            if row.get("work_unit"):
                work_unit_by_guid[guid] = row["work_unit"]
            if row.get("name"):
                name_by_guid[guid] = row["name"]
            if row.get("path"):
                path_by_guid[guid] = row["path"]
            if row.get("status") in ("correct", "needs_fix"):
                schema = schemas_by_guid.get(guid, 80)
                for prop_name, cur_val in (row.get("properties") or {}).items():
                    if step["tool_id"] == "check_streaming" and prop_name != "Notes":
                        wire_prop = schema_defs.resolve_spec(prop_name, schema).name
                    else:
                        wire_prop = prop_name
                    if (guid, wire_prop) not in step_changed_keys:
                        invariants[(guid, wire_prop)].append((step["index"], step["tool_id"], cur_val))

        # For property_copy(mode="apply"), the source Sound's copied properties must remain unchanged.
        source_row = plan.get("source")
        if isinstance(source_row, dict) and source_row.get("guid"):
            src_guid = source_row["guid"]
            if source_row.get("name"):
                name_by_guid.setdefault(src_guid, source_row["name"])
            for prop_name, cur_val in (source_row.get("properties") or {}).items():
                invariants[(src_guid, prop_name)].append((step["index"], step["tool_id"], cur_val))

        step_change_count = 0
        for raw_change in plan.get("changes", []):
            guid = raw_change["guid"]
            raw_prop = raw_change["property"]
            schema = schemas_by_guid.get(guid, 80)
            if step["tool_id"] == "check_streaming" and raw_prop != "Notes":
                wire_prop = schema_defs.resolve_spec(raw_prop, schema).name
            else:
                wire_prop = raw_prop

            key = (guid, wire_prop)
            change_entry = {
                "guid": guid,
                "name": name_by_guid.get(guid, ""),
                "path": path_by_guid.get(guid, ""),
                "work_unit": work_unit_by_guid.get(guid, ""),
                "property": wire_prop,
                "scope": "global",
                "old_value": raw_change["old_value"],
                "target_value": raw_change["target_value"],
                "kind": "notes" if wire_prop == "Notes" else "property",
                "step_indices": [step["index"]],
                "step_tools": [step["tool_id"]],
            }
            existing = planned.get(key)
            if existing is None:
                planned[key] = change_entry
                step_change_count += 1
            else:
                # Two Notes edits on the same Sound would depend on ordering; reject cleanly.
                if wire_prop == "Notes" or not _values_equal_for_change(
                    wire_prop, existing["target_value"], change_entry["target_value"]
                ):
                    conflicts.append({
                        "guid": guid,
                        "name": name_by_guid.get(guid, ""),
                        "property": wire_prop,
                        "first_step": existing["step_indices"][0],
                        "first_tool": existing["step_tools"][0],
                        "first_target": existing["target_value"],
                        "second_step": step["index"],
                        "second_tool": step["tool_id"],
                        "second_target": change_entry["target_value"],
                        "reason": (
                            "duplicate_notes_mutation"
                            if wire_prop == "Notes"
                            else "conflicting_target_values"
                        ),
                    })
                else:
                    if step["index"] not in existing["step_indices"]:
                        existing["step_indices"].append(step["index"])
                    if step["tool_id"] not in existing["step_tools"]:
                        existing["step_tools"].append(step["tool_id"])

        skipped = [r for r in plan.get("coverage", []) if r.get("status") == "skipped"]
        step_summaries.append({
            "index": step["index"],
            "tool_id": step["tool_id"],
            "targets": len(step["ids"]),
            "changes": len(plan.get("changes", [])),
            "new_changes": step_change_count,
            "skipped": len(skipped),
            "skipped_items": [
                {"guid": r["guid"], "name": r.get("name", ""), "reason": r.get("reason", "")}
                for r in skipped
            ],
        })

    # Verify no planned mutation breaks a property already confirmed as 'correct' by another step.
    for (guid, wire_prop), change in planned.items():
        for inv_idx, inv_tool, inv_val in invariants.get((guid, wire_prop), ()):
            if inv_idx in change["step_indices"]:
                continue
            if wire_prop == "Notes" or not _values_equal_for_change(wire_prop, inv_val, change["target_value"]):
                conflicts.append({
                    "guid": guid,
                    "name": name_by_guid.get(guid, ""),
                    "property": wire_prop,
                    "first_step": inv_idx,
                    "first_tool": inv_tool,
                    "first_target": inv_val,
                    "second_step": change["step_indices"][0],
                    "second_tool": change["step_tools"][0],
                    "second_target": change["target_value"],
                    "reason": "mutates_property_checked_by_other_step",
                })

    merged_changes = [
        planned[k] for k in sorted(planned.keys(), key=lambda pair: (pair[0], pair[1]))
    ]
    composed_plan: dict[str, Any] = {
        "backend": "wwu",
        "tool": "compose",
        "scope": "global",
        "project_file": str(project),
        "steps": step_summaries,
        "changes": merged_changes,
        "conflicts": conflicts,
        "work_units_affected": sorted({c["work_unit"] for c in merged_changes if c.get("work_unit")}),
        "step_coverage": [
            {
                "index": step["index"],
                "tool_id": step["tool_id"],
                "coverage": plan.get("coverage", []),
            }
            for step, plan in zip(steps, step_plans)
        ],
    }
    if conflicts:
        return wwu_apply.Snapshot([], composed_plan, merged_inputs), conflicts
    snapshot = wwu_apply.bind_plan("compose-wwu-1", [], composed_plan, merged_inputs, sorted(all_ids))
    return snapshot, []


def _apply_composed_file_patch(
    original: bytes,
    prop_changes: dict[str, list[dict[str, Any]]],
    note_changes: dict[str, list[dict[str, Any]]],
) -> bytes:
    data = original
    if prop_changes:
        data = sounds.patch_work_unit(data, prop_changes)
    if note_changes:
        data = notes_offline.patch_notes(data, note_changes)
    return data


def _expected_step_coverage(baseline_plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Compute the exact expected post-apply coverage for every step."""
    # Map (guid, wire_prop) -> target_value for all merged changes
    targets_by_key = {
        (c["guid"], c["property"]): c["target_value"]
        for c in baseline_plan["changes"]
    }
    expected_steps = copy.deepcopy(baseline_plan["step_coverage"])
    for step_cov in expected_steps:
        tool_id = step_cov["tool_id"]
        for row in step_cov["coverage"]:
            guid = row["guid"]
            props = row.get("properties") or {}
            for prop_name in list(props.keys()):
                # check_streaming reports logical "IsZeroLatency" while wire key may be "IsZeroLantency"
                if (guid, prop_name) in targets_by_key:
                    props[prop_name] = targets_by_key[(guid, prop_name)]
                elif tool_id == "check_streaming" and prop_name == "IsZeroLatency":
                    if (guid, "IsZeroLantency") in targets_by_key:
                        props[prop_name] = targets_by_key[(guid, "IsZeroLantency")]
            if row.get("status") == "needs_fix":
                row["status"] = "correct"
    return expected_steps


def run_compose(
    params: dict[str, Any],
    *,
    policy: PermissionPolicy,
    apply_fix: bool,
    is_cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Validate, preview, or atomically apply a composed multi-step WWU plan."""
    base_cancelled = is_cancelled or (lambda: False)
    parsed = validate_compose_request(params, apply_fix=apply_fix)
    timeout_sec = parsed.get("timeout_sec")
    deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
    timed_out = False

    def cancelled() -> bool:
        nonlocal timed_out
        if base_cancelled():
            return True
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            return True
        return False

    project = Path(parsed["project_file"])

    if apply_fix and policy.dry_run:
        raise AgentError(
            "PERMISSION_DENIED",
            "Dry-run cannot execute composed WWU writes. Review the preview before using --apply.",
            ExitCode.PERMISSION_DENIED,
            recoverable=True,
        )
    if apply_fix:
        policy.require_write("Apply the composed WWU Sound changes to the saved project.")
        policy.require_filesystem("The composed WWU transaction writes Work Units and its recovery journal.")

    if parsed["recover"]:
        try:
            recovery = wwu_apply.recover(project)
        except TransactionError as exc:
            raise AgentError(
                "TOOL_FAILED",
                str(exc),
                ExitCode.TOOL_FAILED,
                recoverable=True,
                result_data={"plan": exc.as_plan(project)},
            ) from exc
        except (ValueError, RuntimeError, OSError) as exc:
            raise AgentError("TOOL_FAILED", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc
        return {
            "success": True,
            "ok": True,
            "dry_run": False,
            "message": f"WWU compose recovery: {recovery['status']} ({recovery['files']} files).",
            "plan": {"backend": "wwu", "tool": "compose", "project_file": str(project), "recovery": recovery},
        }

    steps = parsed["steps"]

    def load_snapshot() -> wwu_apply.Snapshot:
        snap, conflicts = _build_composed_snapshot(project, steps, cancelled)
        if conflicts:
            raise AgentError(
                "CROSS_STEP_CONFLICT",
                f"Composed WWU steps contain {len(conflicts)} cross-step conflict(s); no changes were planned.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint=(
                    "Resolve conflicting property targets (or duplicate add_note on the same Sound) and re-run"
                    " preview."
                ),
                result_data={
                    "success": False,
                    "dry_run": True,
                    "conflicts": conflicts,
                    "plan": snap.plan,
                },
            )
        return snap

    if not apply_fix:
        try:
            snapshot = load_snapshot()
        except AgentError:
            raise
        except InterruptedError as exc:
            if timed_out:
                raise AgentError(
                    "TIMEOUT", f"Compose timed out after {timeout_sec}s.", ExitCode.TIMEOUT, recoverable=True
                ) from exc
            raise AgentError("TOOL_FAILED", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc
        except (EvidenceError, ValueError, RuntimeError, OSError) as exc:
            raise AgentError("TOOL_FAILED", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc
        plan = snapshot.plan
        n_changes = len(plan["changes"])
        n_files = len(plan["work_units_affected"])
        return {
            "success": True,
            "ok": True,
            "dry_run": True,
            "can_fix": bool(n_changes),
            "message": (
                f"WWU compose preview: {n_changes} change(s) across {len(steps)} step(s) "
                f"and {n_files} work unit(s)."
            ),
            "plan": plan,
            "items": plan["changes"],
        }

    # Atomic single-transaction apply
    plan_id = parsed["plan_id"]

    def build_candidates(baseline: wwu_apply.Snapshot) -> dict[Path, tuple[bytes, bytes]]:
        by_file_props: dict[Path, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        by_file_notes: dict[Path, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        files: set[Path] = set()
        for change in baseline.plan["changes"]:
            wu = Path(change["work_unit"])
            files.add(wu)
            if change["kind"] == "notes":
                by_file_notes[wu][change["guid"]].append(change)
            else:
                by_file_props[wu][change["guid"]].append(change)
        candidates: dict[Path, tuple[bytes, bytes]] = {}
        for path in sorted(files):
            original = path.read_bytes()
            patched = _apply_composed_file_patch(original, by_file_props.get(path, {}), by_file_notes.get(path, {}))
            candidates[path] = (original, patched)
        return candidates

    def verify_result(baseline: wwu_apply.Snapshot, actual: wwu_apply.Snapshot) -> bool:
        if actual.plan["changes"]:
            return False
        expected_cov = _expected_step_coverage(baseline.plan)
        return actual.plan["step_coverage"] == expected_cov

    try:
        committed = wwu_apply.apply_saved_plan(
            project, plan_id, load_snapshot, build_candidates, verify_result, cancelled
        )
    except AgentError:
        raise
    except InterruptedError as exc:
        if timed_out:
            raise AgentError(
                "TIMEOUT", f"Compose timed out after {timeout_sec}s.", ExitCode.TIMEOUT, recoverable=True
            ) from exc
        raise AgentError("TOOL_FAILED", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc
    except TransactionError as exc:
        raise AgentError(
            "TOOL_FAILED",
            str(exc),
            ExitCode.TOOL_FAILED,
            recoverable=True,
            result_data={"plan": exc.as_plan(project)},
        ) from exc
    except (EvidenceError, ValueError, RuntimeError, OSError) as exc:
        raise AgentError("TOOL_FAILED", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc

    plan = committed.plan
    n_changes = len(plan["changes"])
    n_files = plan["verification"]["work_units_written"]
    return {
        "success": True,
        "ok": True,
        "dry_run": False,
        "can_fix": False,
        "message": (
            f"Verified {n_changes} composed change(s) across {len(steps)} step(s) "
            f"in {n_files} work unit(s) (1 atomic transaction)."
        ),
        "plan": plan,
        "items": [{**c, "status": "verified"} for c in plan["changes"]],
    }
