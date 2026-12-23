"""Fail closed on ambiguous CLI scope before policy or backend selection."""
from __future__ import annotations

from watt.agent.errors import AgentError, ExitCode


def _invalid(message):
    raise AgentError("PARAM_ERROR", message, ExitCode.PARAM_ERROR, recoverable=True,
                     hint="Inspect tools describe <tool_id> for supported parameters and target modes.")


def unique_object(pairs):
    """JSON's default last-key-wins can silently discard a user's restriction."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate parameter: {key}")
        result[key] = value
    return result


def validate_envelope(params):
    if not isinstance(params, dict):
        _invalid("Params must be a JSON object.")
    for name in ("target", "tool_params", "output", "behavior"):
        if name in params and not isinstance(params[name], dict):
            _invalid(f"{name} must be a JSON object.")
    output = params.get("output", {})
    if output.get("details", "auto") not in ("auto", "artifact", "inline"):
        _invalid("output.details must be auto, artifact or inline.")
    if output.get("details") == "artifact" and (output.get("all") or output.get("output_all")
            or params.get("output_all") or params.get("tool_params", {}).get("output_all")):
        _invalid("Choose output.details=artifact or output.all, not both.")
    behavior = params.get("behavior", {})
    for key in ("dry_run", "apply_fix", "auto_export", "recover"):
        if key in behavior and not isinstance(behavior[key], bool):
            _invalid(f"behavior.{key} must be a boolean.")
    if "selected_ids" in params or any("selected_ids" in params.get(name, {})
                                       for name in ("target", "tool_params", "output")):
        _invalid("Set checked rows only in behavior.selected_ids on supported tools.")


def _known(options, keys, prefix=""):
    for name in options:
        if name not in keys:
            _invalid(f"Unknown or unsupported parameter: {prefix}{name}.")


def validate_scope(tool, params):
    validate_envelope(params)
    schema = getattr(tool, "get_param_schema", None)
    properties = schema().get("properties", {}) if callable(schema) else {}
    behavior = params.get("behavior", {})
    common = {"apply_fix", "dry_run", "auto_export", "backend"}
    supported = properties.get("behavior", {}).get("properties", {})
    _known(behavior, common.union(supported), "behavior.")
    if "selected_ids" in behavior:
        picked = behavior["selected_ids"]
        if (not isinstance(picked, list) or not picked
                or any(not isinstance(key, str) or not key.strip() for key in picked)
                or len(set(picked)) != len(picked)):
            _invalid("behavior.selected_ids must be a nonempty array of unique row IDs.")

    _known(params, {"target", "tool_params", "output", "behavior", "output_all", "timeout_sec"}.union(properties))
    _known(params.get("output", {}), {"all", "output_all", "export_csv", "artifact_dir", "details"}.union(
        properties.get("output", {}).get("properties", {})), "output.")
    options = properties.get("tool_params", {})
    if "properties" in options:
        _known(params.get("tool_params", {}), {"output_all"}.union(options["properties"]), "tool_params.")

    validate_target(params.get("target", {}))


def validate_target(target):
    """Reject conflicting restrictions before CLI or Web maps the request to a tool."""
    if not isinstance(target, dict):
        _invalid("target must be a JSON object.")
    mode = target.get("mode", "selection")
    keys = {"selection": (), "project": ("root",), "ids": ("ids",),
            "paths": ("paths",), "waql": ("query", "waql")}
    if not isinstance(mode, str) or mode not in keys:
        _invalid("Invalid target.mode.")
    _known(target, {"mode", *keys[mode]}, "target.")
    if mode in ("ids", "paths"):
        values = target.get(mode)
        if (not isinstance(values, list) or not values
                or any(not isinstance(v, str) or not v.strip() for v in values)):
            _invalid(f"target.{mode} must be a nonempty array of nonempty strings.")
    if mode == "waql" and len(target) != 2:
        _invalid("Specify one target.query for WAQL.")
    for key in ("root", "query", "waql"):
        if key in target and (not isinstance(target[key], str) or not target[key].strip()):
            _invalid(f"target.{key} must be a nonempty string.")
