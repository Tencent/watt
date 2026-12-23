"""Validate saved-project requests before entering either backend."""
from pathlib import Path
import re

from uuid import UUID


def canonical_guid(value):
    return "{" + str(UUID(value)).upper() + "}"


def validate_request(params, *, can_write, allow_project=False):
    if not isinstance(params, dict):
        return False, "Params must be a JSON object."
    behavior = params.get("behavior", {})
    options = params.get("tool_params", {})
    if not isinstance(options, dict) or not isinstance(behavior, dict):
        return False, "tool_params and behavior must be JSON objects."
    backend = behavior.get("backend", "waapi")
    if backend == "waapi":
        if "project_file" in options or "plan_id" in behavior or "recover" in behavior:
            return False, "project_file, plan_id and recover require behavior.backend=wwu."
        return True, ""
    if backend != "wwu":
        return False, "behavior.backend must be waapi or wwu."
    for key in ("apply_fix", "dry_run", "recover"):
        if key in behavior and not isinstance(behavior[key], bool):
            return False, f"behavior.{key} must be a boolean."
    apply_fix = behavior.get("apply_fix", False)
    if not can_write and (apply_fix or behavior.get("recover") or "plan_id" in behavior):
        return False, "This tool supports read-only WWU detection."
    if "selected_ids" in behavior:
        return False, "WWU uses the full plan for the explicit target.ids. Remove behavior.selected_ids."
    if "dry_run" in behavior and behavior["dry_run"] == apply_fix:
        return False, "WWU dry_run must be false for --apply and true for preview."
    project = options.get("project_file")
    if not isinstance(project, str) or Path(project).suffix.lower() != ".wproj":
        return False, "WWU preview requires tool_params.project_file pointing to a .wproj file."
    if not Path(project).is_file():
        return False, f"Project file does not exist: {project}"
    if behavior.get("recover"):
        if not apply_fix or "plan_id" in behavior or params.get("target") or set(options) != {"project_file"}:
            return False, "WWU recovery requires --apply and only tool_params.project_file, without target or plan_id."
        return True, ""
    plan_id = behavior.get("plan_id")
    if apply_fix and (not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{64}", plan_id)):
        return False, "Run a WWU preview first, copy plan.plan_id to behavior.plan_id, then run with --apply."
    if not apply_fix and "plan_id" in behavior:
        return False, "behavior.plan_id belongs to a confirmed WWU apply; omit it to generate a new preview."
    target = params.get("target")
    if allow_project and not can_write and target == {"mode": "project"}:
        return True, ""
    if (not isinstance(target, dict) or target.get("mode") != "ids"
            or not isinstance(target.get("ids"), list) or not target["ids"]):
        return False, "WWU preview requires target.mode=ids and a non-empty list of object GUIDs."
    try:
        for value in target["ids"]:
            canonical_guid(value)
    except (TypeError, ValueError, AttributeError):
        return False, "target.ids must contain valid object GUIDs."
    return True, ""
