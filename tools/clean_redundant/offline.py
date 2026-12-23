"""Preview and commit single-Sound promotions in a validated saved project."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
import hashlib
from pathlib import Path

from ..check_streaming import wwu, wwu_apply
from ..check_streaming.transaction import TransactionError
from ..unwrap_single_child import offline as writer
from ..utils import ToolResult
from ..wwu_index import _read, _xml
from ..wwu_profiles import actor_type
from ..wwu_request import canonical_guid
from . import dependencies


def _guid(node):
    return node.get("ID", "").upper()


def _checked_read(path, inputs):
    data, digest = _read(path)
    if digest != inputs.get(str(path)):
        raise ValueError(f"Work Unit changed during cleanup: {path}")
    return data


def _prepare_actor(path, ids, rows, inputs, rename, merge):
    raw = _checked_read(path, inputs)
    doc = _xml(raw, path)
    owners = {}
    for parent in doc.iter():
        for child in parent.findall("ChildrenList/RandomSequenceContainer"):
            key = _guid(child)
            if key in ids:
                if key in owners:
                    raise ValueError(f"Duplicate container: {key}")
                owners[key] = parent
    if owners.keys() != ids:
        raise ValueError(f"Cannot identify container parents in {path}")
    prepared, skipped = writer.prepare_work_unit(raw, ids, rename)
    plans = [plan for plan, _ in prepared]
    for item in skipped:
        rows[item["container_id"].upper()].update(status="skipped", reason=item["reason"])
    competing = Counter((id(owners[plan.container_id.upper()]), plan.new_name.casefold()) for plan in plans)
    for plan in plans:
        guid = plan.container_id.upper()
        row = rows[guid]
        parent = owners[guid]
        row.update(asdict(plan), status="needs_fix", parent_id=dependencies.identity(parent),
                   unit_id=dependencies.identity(doc), sound_id=canonical_guid(plan.sound_id))
        if (parent.tag not in {"WorkUnit", actor_type(doc.get("SchemaVersion")), "Folder"}
                or len(parent.findall("ChildrenList")) != 1):
            row.update(status="skipped", reason="unsupported_parent")
        elif not merge and (plan.property_names or plan.reference_names or plan.notes):
            row.update(status="skipped", reason="property_migration_required")
        elif competing[id(parent), plan.new_name.casefold()] != 1 or any(
                _guid(sibling) != guid and sibling.get("Name", "").casefold() == plan.new_name.casefold()
                for sibling in parent.findall("ChildrenList/*")):
            row.update(status="skipped", reason="sibling_name_conflict")
    return raw, prepared


def _verify_actor(path, raw, new, plans, rows):
    doc = writer.verify_candidate(raw, new, plans)
    promoted = {plan.sound_id.upper() for plan in plans}
    found = {}
    for parent in doc.iter():
        for sound in parent.findall("ChildrenList/Sound"):
            if _guid(sound) in promoted:
                found[_guid(sound)] = _guid(parent)
    for plan in plans:
        if found.get(plan.sound_id.upper()) != rows[plan.container_id.upper()]["parent_id"]:
            raise ValueError(f"Unexpected Sound parent in {path}")
    # Only the container definitions may disappear. A custom attenuation,
    # positioning object, modifier or other owned object must survive intact.
    def definitions(data):
        return Counter(_guid(n) for n in _xml(data, path).iter() if n.get("ID") and n.tag != "ObjectRef")

    if definitions(raw) != definitions(new) + Counter(plan.container_id.upper() for plan in plans):
        raise ValueError(f"Unexpected change to owned object IDs in {path}")


def _verify_events(path, raw, new, actions, rows):
    expected = _xml(raw, path)
    seen = set()
    for ref, (event, action, kind) in dependencies._actions(expected).items():
        key = _guid(action)
        if key not in actions:
            continue
        entry = actions[key]
        row = rows[entry["old_target"]]
        if (key in seen or entry["event_id"] != _guid(event) or kind != entry["action_type"]
                or _guid(ref) != row["guid"] or ref.get("WorkUnitID", "").upper() != row["unit_id"]):
            raise ValueError(f"Unexpected original Action target: {key}")
        seen.add(key)
        ref.set("ID", row["sound_id"])
        ref.set("Name", row["new_name"])
    if seen != actions.keys() or writer._signature(expected) != writer._signature(_xml(new, path)):
        raise ValueError(f"Unexpected Event changes in {path}")


def _build(rows, prepared, inputs):
    candidates, checks = {}, {}
    by_event = defaultdict(dict)
    for path, (raw, edits) in prepared.items():
        selected = [(plan, edit) for plan, edit in edits
                    if rows[plan.container_id.upper()]["status"] == "needs_fix"]
        if not selected:
            continue
        new = writer.assemble_work_unit(raw, selected)
        plans = [plan for plan, _ in selected]
        _verify_actor(path, raw, new, plans, rows)
        candidates[path] = raw, new
        checks[path] = (_verify_actor, plans)
        for plan in plans:
            for entry in rows[plan.container_id.upper()]["actions"]:
                by_event[Path(entry["work_unit"])][entry["action_id"]] = entry

    for path, actions in by_event.items():
        raw = _checked_read(path, inputs)
        mapping = {a["old_target"]: (a["new_target"], rows[a["old_target"]]["new_name"])
                   for a in actions.values()}
        new, count = writer.rewrite_events(raw, mapping)
        if count != len(actions):
            raise ValueError(f"Action target count changed: {path}")
        _verify_events(path, raw, new, actions, rows)
        candidates[path] = raw, new
        checks[path] = (_verify_events, actions)
    return candidates, checks


def _changes(rows):
    for guid, row in rows.items():
        if row["status"] != "needs_fix":
            continue
        details = ", ".join(row["property_names"] + row["reference_names"] + row["notes"] + row["dropped"])
        yield dict(guid=guid, property="Unwrap", scope=row["work_unit"], old_value=row["name"],
                   target_value=f'{row["new_name"]} {row["sound_id"]} [{details}]',
                   sound_id=row["sound_id"], parent_id=row["parent_id"])
        for action in row["actions"]:
            yield dict(guid=guid, property="Target", scope=f'{action["work_unit"]} | {action["event_name"]} '
                       f'{action["action_id"]}', old_value=guid, target_value=row["sound_id"], **action)


def snapshot(project, ids, options, cancelled):
    initial, rows, prepared = {}, {}, {}
    by_actor = defaultdict(set)
    _, targets = wwu.read_object_nodes(project, ids, cancelled, object_type=writer.CONTAINER, inputs=initial)
    for fact, node in targets:
        guid = fact.obj["id"]
        rows[guid] = dict(guid=guid, name=fact.obj["name"], path=fact.obj.get("path", ""),
                          status="skipped", reason=fact.reason, work_unit=fact.work_unit,
                          actions=[], blocked_references=[])
        if node is not None:
            by_actor[Path(fact.work_unit)].add(guid)

    rename = options["rename_audio"]
    for path, selected in by_actor.items():
        prepared[path] = _prepare_actor(path, selected, rows, initial, rename, options["apply_properties"])
    inputs = dependencies.inspect(project, rows, cancelled)
    if any(inputs.get(path) != digest for path, digest in initial.items()):
        raise ValueError("The project changed during dependency analysis.")
    candidates, checks = _build(rows, prepared, inputs)
    plan = dict(backend="wwu", tool="clean_redundant", project_file=str(project), options=options,
                coverage=list(rows.values()), changes=list(_changes(rows)), scanned_wwus=len(inputs) - 1,
                files=[dict(path=str(path), before=inputs[str(path)], after=hashlib.sha256(new).hexdigest())
                       for path, (_, new) in sorted(candidates.items())])
    return wwu_apply.bind_plan("clean_redundant-wwu-1", (candidates, checks), plan, inputs, ids)


def _verify_saved(baseline, _):
    candidates, checks = baseline.facts
    rows = {r["guid"]: r for r in baseline.plan["coverage"]}
    for path, (verify, decisions) in checks.items():
        verify(path, candidates[path][0], _read(path)[0], decisions, rows)


def run(tool, params, context):
    behavior = params["behavior"]
    writing = behavior.get("apply_fix", False)
    config = params["tool_params"]
    project = Path(config["project_file"]).absolute()
    if writing:
        policy = getattr(context, "permission_policy", None)
        if policy is None:
            return ToolResult(False, "Cleanup requires confirmed write and filesystem permissions.")
        policy.require_write("Remove approved containers and retarget their Event actions.")
        policy.require_filesystem("Write and recover the affected Actor-Mixer and Events Work Units.")
    try:
        if behavior.get("recover"):
            recovery = wwu_apply.recover(project)
            return ToolResult(True, f"WWU recovery: {recovery['status']} ({recovery['files']} files).",
                              plan={"backend": "wwu", "project_file": str(project), "recovery": recovery})
        ids = sorted({canonical_guid(value) for value in params["target"]["ids"]})
        options = dict(rename_audio=config.get("rename_audio", False),
                       apply_properties=config.get("apply_properties", False))

        def load():
            return snapshot(project.resolve(), ids, options, tool.is_cancelled)

        if writing:
            result = wwu_apply.apply_saved_plan(
                project, behavior["plan_id"], load, lambda s: s.facts[0], _verify_saved, tool.is_cancelled,
                structural_inventory=lambda: dependencies.inventory(project.resolve(), tool.is_cancelled))
        else:
            result = load()
    except TransactionError as exc:
        return ToolResult(False, str(exc), plan=exc.as_plan(project))
    except (writer.UnwrapError, ValueError, OSError, RuntimeError) as exc:
        return ToolResult(False, str(exc))

    plan = result.plan
    items = [dict(row, status="verified") if writing and row["status"] == "needs_fix" else row
             for row in plan["coverage"]]
    ready = sum(row["status"] == "needs_fix" for row in plan["coverage"])
    message = (f"WWU {'verified' if writing else 'preview'}: {ready} containers, "
               f"{len(plan['changes']) - ready} Action targets, {len(plan['files'])} Work Units, "
               f"{len(items) - ready} skipped.")
    columns = ["name", "guid", "sound_id", "new_name", "status", "reason", "work_unit"]
    return ToolResult(True, message, plan=plan, items=items, headers=columns,
                      row_func=lambda row: [row.get(k, "") for k in columns],
                      filename_base="CleanRedundant", can_fix=bool(ready) and not writing)
