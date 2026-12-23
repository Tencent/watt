"""Inspect, compare, copy, or directly set global Sound properties in one approved WWU transaction."""
from .. import wwu_sound_properties as sounds
from .. import wwu_sound_schema as schema_defs
from ..check_streaming import wwu, wwu_apply
from ..check_streaming.planning import EvidenceError
from ..utils import ToolResult
from ..wwu_request import canonical_guid


# Core 5 scalar fields preserved as FIELDS for backward compatibility with existing callers/tests.
FIELDS = tuple(f"property:{name}" for name in sounds.SCALARS)

# Positioning properties remain guarded by check_positioning's dedicated custom-positioning checks.
_EXCLUDED_WWU_COPY_SECTIONS = {"positioning"}
EXTENDED_FIELDS = tuple(
    f"property:{spec.name}"
    for spec in schema_defs.SOUND_PROPERTY_LIST
    if spec.section not in _EXCLUDED_WWU_COPY_SECTIONS
)
_EXTENDED_FIELD_SET = frozenset(EXTENDED_FIELDS)
_WWU_MODES = ("inspect", "compare", "apply", "set")


def validate_saved(params):
    """Validate tool-specific options after wwu_request.validate_request."""
    behavior, options = params["behavior"], params["tool_params"]
    for prefix, mapping, names in (
        ("", params, {"target", "behavior", "tool_params", "output", "output_all", "timeout_sec"}),
        ("behavior.", behavior, {"backend", "apply_fix", "dry_run", "auto_export", "recover", "plan_id"}),
        ("tool_params.", options, {"project_file", "source_id", "fields", "field_filter", "mode", "values"}),
    ):
        for key in mapping.keys() - names:
            return False, f"Unsupported WWU property copy parameter: {prefix}{key}"
    if behavior.get("recover"):
        return True, ""
    mode = options.get("mode")
    if mode not in _WWU_MODES:
        return False, "WWU property copy requires mode=inspect, compare, apply, or set."
    if mode in ("inspect", "compare") and behavior.get("apply_fix"):
        return False, f"WWU {mode} is read-only. Preview mode=apply or mode=set before --apply."

    target = params["target"]
    ids = set(map(canonical_guid, target["ids"]))
    if target.keys() - {"ids", "mode"} or len(ids) != len(target["ids"]):
        return False, "Supply only unique target.ids."

    if mode == "inspect":
        if "source_id" in options or "values" in options:
            return False, "WWU inspect does not accept source_id or values."
        fields = options.get("fields")
        if fields is not None:
            if (not isinstance(fields, list) or not fields
                    or any(not isinstance(f, str) or not f.startswith("property:") for f in fields)
                    or len(set(fields)) != len(fields)):
                return False, "WWU inspect fields must be unique 'property:Name' entries."
        return True, ""

    if mode == "set":
        if "source_id" in options or "fields" in options or "field_filter" in options:
            return False, "WWU set uses tool_params.values (do not combine with source_id/fields/field_filter)."
        values = options.get("values")
        if not isinstance(values, dict) or not values:
            return False, "WWU set requires a non-empty tool_params.values object."
        for key in values:
            if not isinstance(key, str) or key not in _EXTENDED_FIELD_SET:
                return False, f"Unsupported WWU property key in values: {key}"
        return True, ""

    # mode in ("compare", "apply")
    if "values" in options:
        return False, "tool_params.values is only supported for mode=set."
    if options.get("field_filter", "explicit") != "explicit":
        return False, "WWU property copy requires explicit fields."
    fields = options.get("fields")
    if (not isinstance(fields, list) or not fields
            or any(field not in _EXTENDED_FIELD_SET for field in fields)
            or len(set(fields)) != len(fields)):
        return False, "List unique supported WWU fields explicitly (e.g. " + ", ".join(FIELDS) + ")."
    try:
        source = canonical_guid(options.get("source_id"))
    except (ValueError, AttributeError, TypeError):
        return False, "tool_params.source_id must be a saved Sound GUID."
    if source in ids:
        return False, "Supply only unique target.ids excluding the source Sound."
    return True, ""


def _snapshot_copy(tool_id, project, ids, options, cancelled):
    inputs = {}
    source_id = options["source_id"]
    root, nodes = wwu.read_sound_nodes(project, [source_id, *ids], cancelled, inputs=inputs)
    shared = root.findall("SharedValues/SharedPropertyList[@ClassName='Sound']")
    raw_names = [key.partition(":")[2] for key in options["fields"]]
    rows = {}
    for fact, node in nodes:
        guid = fact.obj["id"]
        if node is None or fact.reason:
            raise EvidenceError(f"{guid}: {fact.reason or 'missing_sound'}")
        schema = int(fact.schema or 80)
        try:
            values = sounds.property_values(node, shared, raw_names, schema=schema, allow_modulation=False)
        except EvidenceError as error:
            raise EvidenceError(f"{guid} {fact.obj['path']}: {error}") from error
        rows[guid] = {"guid": guid, "name": fact.obj["name"], "path": fact.obj["path"],
                      "work_unit": fact.work_unit, "properties": values}

    source = rows.pop(source_id)
    changes = []
    for guid, row in rows.items():
        row.update(status="correct", reason="")
        for name, value in source["properties"].items():
            current = row["properties"][name]
            spec = schema_defs.SPECS_BY_NAME[name]
            if not schema_defs.values_equal(spec, current, value):
                changes.append({"guid": guid, "property": name, "scope": "global",
                                "old_value": current, "target_value": value})
                row["status"] = "needs_fix"
    plan = {"tool": tool_id, "backend": "wwu", "scope": "global", "project_file": str(project),
            "options": options, "source": source, "coverage": list(rows.values()), "changes": changes}
    return wwu_apply.bind_plan("property_copy-wwu-1", [], plan, inputs, ids)


def _snapshot_set(tool_id, project, ids, options, cancelled):
    inputs = {}
    root, nodes = wwu.read_sound_nodes(project, ids, cancelled, inputs=inputs)
    shared = root.findall("SharedValues/SharedPropertyList[@ClassName='Sound']")
    raw_values = options["values"]
    coverage = []
    changes = []
    for fact, node in nodes:
        guid = fact.obj["id"]
        if node is None or fact.reason:
            raise EvidenceError(f"{guid}: {fact.reason or 'missing_sound'}")
        schema = int(fact.schema or 80)
        resolved_targets = {}
        for key, raw_val in raw_values.items():
            prop_name = key.partition(":")[2]
            try:
                spec = schema_defs.resolve_spec(prop_name, schema)
                coerced = schema_defs.coerce_target_value(spec, raw_val, schema=schema)
            except ValueError as error:
                raise EvidenceError(f"{guid} {fact.obj['path']}: {error}") from error
            if spec.name in resolved_targets and not schema_defs.values_equal(
                spec, resolved_targets[spec.name], coerced
            ):
                raise EvidenceError(f"{guid}: conflicting alias values for {spec.name}")
            resolved_targets[spec.name] = coerced
        try:
            current_map = sounds.property_values(
                node, shared, list(resolved_targets), schema=schema, allow_modulation=True
            )
        except EvidenceError as error:
            raise EvidenceError(f"{guid} {fact.obj['path']}: {error}") from error
        row = {"guid": guid, "name": fact.obj["name"], "path": fact.obj["path"],
               "work_unit": fact.work_unit, "properties": current_map, "status": "correct", "reason": ""}
        for name, target_val in resolved_targets.items():
            spec = schema_defs.SPECS_BY_NAME[name]
            current = current_map[name]
            if not schema_defs.values_equal(spec, current, target_val):
                changes.append({"guid": guid, "property": name, "scope": "global",
                                "old_value": current, "target_value": target_val})
                row["status"] = "needs_fix"
        coverage.append(row)
    plan = {"tool": tool_id, "backend": "wwu", "scope": "global", "project_file": str(project),
            "options": options, "coverage": coverage, "changes": changes}
    return wwu_apply.bind_plan("property_copy-wwu-set-1", [], plan, inputs, ids)


def _run_inspect(tool, params):
    from pathlib import Path
    project = Path(params["tool_params"]["project_file"]).absolute()
    ids = [canonical_guid(value) for value in params["target"]["ids"]]
    fields = params["tool_params"].get("fields")
    names = [f.partition(":")[2] for f in fields] if fields else None
    try:
        inputs = {}
        root, nodes = wwu.read_sound_nodes(project.resolve(), ids, tool.is_cancelled, inputs=inputs)
        shared = root.findall("SharedValues/SharedPropertyList[@ClassName='Sound']")
    except (ValueError, RuntimeError, OSError) as exc:
        return ToolResult(False, str(exc))
    items = []
    for fact, node in nodes:
        guid = fact.obj["id"]
        if node is None or fact.reason:
            items.append({"guid": guid, "name": fact.obj.get("name", ""), "path": fact.obj.get("path", ""),
                          "work_unit": fact.work_unit, "status": "skipped", "reason": fact.reason or "missing_sound",
                          "properties": {}, "references": {}, "notes": ""})
            continue
        info = sounds.inspect_sound_node(node, shared, schema=int(fact.schema or 80), names=names)
        items.append({
            "guid": guid, "name": fact.obj.get("name", ""), "path": fact.obj.get("path", ""),
            "work_unit": fact.work_unit, "schema": int(fact.schema or 80), "status": "inspected", "reason": "",
            **info,
        })
    plan = {"tool": "property_copy", "backend": "wwu", "mode": "inspect", "read_only": True,
            "project_file": str(project), "coverage": items}
    return ToolResult(
        True,
        f"WWU inspect: read {len(items)} Sound(s).",
        items=items,
        headers=["Name", "GUID", "Path", "Status", "Notes"],
        row_func=lambda r: [str(r.get("name", "")), str(r.get("guid", "")), str(r.get("path", "")),
                            str(r.get("status", "")), str(r.get("notes", ""))],
        filename_base="property_copy_inspect",
        can_fix=False,
        plan=plan,
    )


def run_saved(tool, params, context):
    options = params["tool_params"]
    if params["behavior"].get("recover"):
        return sounds.run(tool, "property_copy", params, context, {}, read_snapshot=_snapshot_copy)
    mode = options["mode"]
    if mode == "inspect":
        return _run_inspect(tool, params)
    if mode == "set":
        settings = {"mode": "set", "values": dict(options["values"])}
        return sounds.run(tool, "property_copy", params, context, settings, read_snapshot=_snapshot_set)
    settings = {"mode": mode, "source_id": canonical_guid(options["source_id"]),
                "fields": [key for key in EXTENDED_FIELDS if key in options["fields"]]}
    result = sounds.run(tool, "property_copy", params, context, settings, read_snapshot=_snapshot_copy)
    if result.success and settings.get("mode") == "compare":
        result.can_fix = False
        result.plan.pop("plan_id")
        result.plan["read_only"] = True
    return result
