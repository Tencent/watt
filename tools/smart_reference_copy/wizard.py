"""Infer a single supported SFX template from indexed WWU ownership and references."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path, PureWindowsPath

from .package import ACTOR, BANKS, EVENTS, canonical_guid, name, one, require
from ..wwu_profiles import actor_type
from .wizard_inputs import recordings


def _rows(refs, ids, hierarchy, *tags):
    """A duplicate, unresolved or wrong-hierarchy definition is not evidence."""
    rows = {}
    for obj in refs.objects(ids):
        key = obj["id"]
        require(key not in rows, f"Duplicate template definition {key}.")
        rows[key] = obj
    return {key: obj for key, obj in rows.items() if obj["path"]
            and obj["hierarchy"] == hierarchy and obj["type"] in tags}


def _bank_folders(refs, banks, reuse):
    """A reused Bank can contain previous wizard batches, each in its own Folder."""
    inclusions = defaultdict(list)
    blocked = set()
    for edge in refs.outgoing(banks):
        if edge["kind"] == "inclusion":
            if edge["status"] != "ok" or edge["filter"] != 7 or edge["origin"] != "Manual":
                blocked.add(edge["source"])
            inclusions[edge["source"]].append(edge["target"])
        elif edge["kind"] == "exclusion" or edge["role"] == "GameSyncExclusionList":
            blocked.add(edge["source"])
    folders = _rows(refs, {key for group in inclusions.values() for key in group}, EVENTS, "Folder")
    valid = {}
    for bank, keys in inclusions.items():
        if bank in blocked or len(keys) != len(set(keys)) or any(key not in folders for key in keys):
            continue
        if len(keys) > 1:
            if bank != reuse:
                continue
            node = refs.elements([bank]).get(bank)
            if (node is None or node.findall("ObjectExclusionList/*") or node.findall("GameSyncExclusionList/*")
                    or len(node.findall("ObjectInclusionList/*")) != len(keys)
                    or len(node.findall("ObjectInclusionList/ObjectRef")) != len(keys)):
                continue
        valid[bank] = keys
    return valid


def _plays(refs, seed, reuse):
    """Find Play actions in the requested direction. Never look up by display name."""
    key, tag = seed["id"], seed["type"]
    if seed["hierarchy"] == ACTOR:
        require(tag in {"Folder", actor_type(refs.schema), "Sound", "RandomSequenceContainer"},
                f"Select a {actor_type(refs.schema)}, Sound, Folder or RandomSequenceContainer.")
        nodes = [seed] + refs.descendants([key])
        targets = {r["id"] for r in nodes if r["type"] in ("Sound", "RandomSequenceContainer")}
        if tag == "Sound":
            targets.update(_rows(refs, [seed["parent"]], ACTOR, "RandomSequenceContainer"))
        edges = refs.incoming(targets, kind="action")
    else:
        if tag == "Event" and seed["hierarchy"] == EVENTS:
            event_ids = [key]
        else:
            if tag == "SoundBank" and seed["hierarchy"] == BANKS:
                folders = _bank_folders(refs, [key], reuse).get(key, [])
                require(folders, "Expected manual Event Folder inclusion with Filter=7.")
            else:
                require(tag == "Folder" and seed["hierarchy"] == EVENTS, "Unsupported template root.")
                folders = [key]
            event_ids = [r["id"] for r in refs.children(folders) if r["type"] == "Event"]
        actions = [r["id"] for r in refs.children(event_ids) if r["type"] == "Action"]
        edges = refs.outgoing(actions, kind="action")
    return [edge for edge in edges if edge["status"] == "ok" and edge["action_type"] == 1]


def _templates(refs, seed, reuse):
    """Join each eligible Event to the actual Sound, optional container and Bank."""
    plays = _plays(refs, seed, reuse)
    actions = _rows(refs, [e["source"] for e in plays], EVENTS, "Action")
    events = _rows(refs, [a["parent"] for a in actions.values()], EVENTS, "Event")
    folders = _rows(refs, [e["parent"] for e in events.values()], EVENTS, "Folder")
    banks = defaultdict(set)
    bank_ids = {edge["source"] for edge in refs.incoming(folders, kind="inclusion")}
    known_banks = _rows(refs, bank_ids, BANKS, "SoundBank")
    for bank, keys in _bank_folders(refs, known_banks, reuse).items():
        for key in keys:
            if key in folders:
                banks[key].add(bank)
    targets = _rows(refs, [e["target"] for e in plays], ACTOR, "Sound", "RandomSequenceContainer")
    children = defaultdict(list)
    containers = [key for key, obj in targets.items() if obj["type"] == "RandomSequenceContainer"]
    for row in refs.children(containers):
        if row["type"] == "Sound" and row["hierarchy"] == ACTOR:
            children[row["parent"]].append(row["id"])
    actor_tag = actor_type(refs.schema)
    parents = _rows(refs, [t["parent"] for t in targets.values()], ACTOR, actor_tag, "RandomSequenceContainer")
    ancestors = _rows(refs, [r["parent"] for r in parents.values()
                             if r["type"] == "RandomSequenceContainer"], ACTOR, actor_tag)
    for edge in plays:
        refs._check()
        event = events.get(actions.get(edge["source"], {}).get("parent"))
        target = targets.get(edge["target"])
        if not event or not target or target["parent"] not in parents:
            continue
        owner = parents[target["parent"]]
        if target["type"] == "RandomSequenceContainer":
            actor, container, sounds, policy = owner, target["id"], children[target["id"]], "per_group"
        else:
            sounds, policy = [target["id"]], "per_sound"
            container = owner["id"] if owner["type"] == "RandomSequenceContainer" else ""
            actor = ancestors.get(owner["parent"]) if container else owner
        if not actor or actor["type"] != actor_tag:
            continue
        if seed["type"] == actor_tag and seed["id"] != actor["id"]:
            continue
        if seed["type"] == "RandomSequenceContainer" and seed["id"] != container:
            continue
        for bank in sorted(banks[event["parent"]]):
            if seed["type"] == "SoundBank" and seed["id"] != bank:
                continue
            for sound in sounds:
                if seed["type"] == "Sound" and seed["id"] != sound:
                    continue
                yield dict(actor=actor["id"], template_sound=sound, template_container=container,
                           event=event["id"], event_folder=event["parent"], bank=bank, event_policy=policy)


def _conflict(report, field, code, message, rows=()):
    report["conflicts"].append(dict(
        field=field, code=code, message=message,
        candidates=[{k: r[k] for k in ("id", "name", "path", "type")} for r in rows],
    ))


def _decide(report, field, value, source):
    report["decisions"].append(dict(field=field, value=value, source=source))


def _choose(batch, ids, cfg, report):
    refs = batch.refs
    key = canonical_guid(one(ids, "template root GUID"))
    seed = one(refs.objects([key]), "unambiguous template root")
    require(seed["path"], "Unresolved template root.")
    _decide(report, "root", key, seed["path"])
    reuse = canonical_guid(cfg["reuse_bank"]) if cfg.get("reuse_bank") else ""
    choices = list(_templates(refs, seed, reuse))
    if not choices:
        _conflict(report, "template", "missing_template",
                  "No complete Sound → Play Event → manually included Event Folder → SoundBank chain.")
        return
    for cfg_key, field in (
        ("bank", "bank"),
        ("event_folder", "event_folder"),
        ("template_container", "template_container"),
        ("template_sound", "template_sound"),
        ("template_event", "event"),
        ("event_policy", "event_policy"),
    ):
        if cfg_key not in cfg:
            continue
        value = cfg[cfg_key] if field == "event_policy" else canonical_guid(cfg[cfg_key])
        matching = [c for c in choices if c[field] == value]
        if not matching:
            _conflict(report, cfg_key, "override_mismatch", f"{cfg_key} does not match the selected template.",
                      refs.objects(sorted({c[field] for c in choices if c[field]})) if field != "event_policy" else [])
            return
        choices = matching
    template = report["template"]
    for field in ("actor", "template_container", "template_sound", "event_folder", "bank", "event_policy", "event"):
        values = {choice[field] for choice in choices}
        if len(values) == 1:
            value = values.pop()
            if value:
                template[field] = value
                cfg_source = "template_event" if field == "event" else field
                _decide(report, field, value, "override" if cfg_source in cfg else "wwu")
        elif field not in ("actor", "event") or field == "event" and not report["conflicts"]:
            options = refs.objects(sorted(values - {""})) if field != "event_policy" else []
            message = (
                f"Multiple {field} choices. Select a narrower reference or specify {field}."
                if field != "event"
                else "Multiple Play Events target the same template. Specify template_event to disambiguate."
            )
            _conflict(report, field, "ambiguous_template", message, options)
    if len(choices) > 1 and not report["conflicts"]:
        _conflict(report, "template", "ambiguous_template", "Multiple matching Play actions.")
    if not report["conflicts"]:
        # This also verifies that a container's child selected via an override
        # has a single owning definition in this project.
        for field, wanted in (("actor", actor_type(refs.schema)), ("template_sound", "Sound"),
                              ("template_container", "RandomSequenceContainer")):
            if field in template:
                batch.lookup(template[field], ACTOR, {wanted})


def _destinations(batch, cfg, report, spec):
    for role, hierarchy, field in (("actor", ACTOR, "actor"), ("event", EVENTS, "event_folder"),
                                    ("bank", BANKS, "bank")):
        parent_key = role + "_parent"
        unit_key = role + "_unit"
        try:
            if role == "bank" and cfg.get("reuse_bank"):
                require(not any(cfg.get(k) for k in ("target_dir", parent_key, unit_key)),
                        "Existing Banks retain their target directory, owner and Work Unit.")
                bank = batch.lookup(cfg["reuse_bank"], BANKS, {"SoundBank"})
                spec["reuse_bank"] = bank["id"]
                _decide(report, "reuse_bank", bank["id"], "override")
                report["destinations"]["bank"] = dict(parent=bank["parent"], path=bank["path"],
                                                       unit="", reuse_bank=bank["id"])
                continue
            raw = cfg.get(parent_key)
            if raw and raw.startswith("\\"):
                parent = one(batch.refs.by_paths(raw), f"destination {raw}")["id"]
            elif raw:
                parent = canonical_guid(raw)
            elif field in spec:
                parent = one(batch.refs.objects([spec[field]]), f"{role} template")["parent"]
            else:
                continue
            tags = (
                {"WorkUnit", "Folder", actor_type(batch.refs.schema)}
                if hierarchy == ACTOR
                else {"WorkUnit", "Folder"}
            )
            owner = batch.lookup(parent, hierarchy, tags)
            spec[parent_key] = parent
            _decide(report, parent_key, parent, "override" if raw else "template_parent")
            pieces = [owner["path"]]
            unit = cfg.get(unit_key, "")
            if unit:
                spec[unit_key] = name(unit)
                pieces.append(unit)
                _decide(report, unit_key, unit, "override")
            output = dict(parent=parent, path="\\".join([*pieces, spec["name"]]), unit=unit)
            report["destinations"][role] = output
            if role == "bank":
                target = PureWindowsPath(cfg.get("target_dir", ""))
                require(target.parts and not target.anchor and all(name(part) for part in target.parts),
                        "Supply a relative target_dir for a new SoundBank.")
                spec["target_dir"] = output["target_dir"] = str(target)
                _decide(report, "target_dir", str(target), "override")
        except ValueError as exc:
            key = "reuse_bank" if role == "bank" and cfg.get("reuse_bank") else parent_key
            if role == "bank" and role in report["destinations"]:
                key = "target_dir"
            _conflict(report, key, "invalid_destination", str(exc))


def prepare(batch, ids: list, cfg: dict) -> tuple[dict, dict]:
    """Prepare a generate manifest without allocating IDs or mutating WWU files."""
    report = dict(decisions=[], conflicts=[], template={}, groups=[], destinations={})
    if Path(cfg["project_file"]).resolve() != batch.refs.path:
        _conflict(report, "project_file", "project_mismatch",
                  "Project does not match the prepared WWU reference index.")
        return {"packages": []}, report
    try:
        _choose(batch, ids, cfg, report)
    except ValueError as exc:
        _conflict(report, "template", "invalid_template", str(exc))
    template = report["template"]
    spec = {key: value for key, value in template.items() if key != "event"}
    if "template_event" in cfg and "event" in template:
        spec["template_event"] = template["event"]
    if "template_container" not in spec:
        spec.pop("event_policy", None)
    try:
        spec["name"] = name(cfg["name"])
        _decide(report, "name", spec["name"], "input")
    except ValueError as exc:
        _conflict(report, "name", "invalid_name", str(exc))
    if "name" in spec:
        _destinations(batch, cfg, report, spec)
    spec["sounds"] = recordings(batch, cfg, report)
    return {"packages": [] if report["conflicts"] else [spec]}, report
