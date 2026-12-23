"""Read-only review of a saved project. No report row authorizes deletion."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from ..wwu_index import ACTOR, EVENTS
from ..wwu_references import open_references
from ..wwu_request import canonical_guid
from .models import EmptyIssue
from .scanners import EmptyAudioStructureScanner


_STRUCTURES = EmptyAudioStructureScanner.DEFAULT_STRUCTURE_TYPES | {"WorkUnit"}


def _scope(refs, target, options):
    allowed = {}
    if options.check_empty_structures:
        allowed[ACTOR] = _STRUCTURES
    if options.check_empty_events:
        allowed[EVENTS] = {"Event", "Folder", "WorkUnit"}
    if target["mode"] == "project":
        for section in allowed:
            if section not in refs.units:
                raise ValueError(f"Missing project hierarchy: {section}")
        tags = set().union(*allowed.values())
        rows = (obj for tag in sorted(tags) for obj in refs.by_type(tag))
    else:
        ids = {canonical_guid(key) for key in target["ids"]}
        roots = refs.objects(ids)
        if Counter(row["id"] for row in roots) != Counter(ids):
            raise ValueError("Missing or ambiguous WWU target.")
        for row in roots:
            if row["type"] not in allowed.get(row["hierarchy"], ()):
                raise ValueError(f"Unsupported WWU target or disabled scan rule: {row['id']}")
        rows = roots + refs.descendants(ids)
    objects = {}
    for obj in rows:
        if obj["type"] not in allowed.get(obj["hierarchy"], ()):
            continue
        key = obj["id"]
        if not key or key in objects:
            raise ValueError(f"Missing or ambiguous object identity in WWU scan: {key}")
        objects[key] = obj
    return objects


def _sound_states(refs, sound_ids, options):
    """Only test WAV existence on request. Resolve it relative to the project's Originals."""
    voices, valid, uncertain = set(), set(), set()
    if options.exclude_voice or options.require_source:
        for src in refs.sources(sound_ids):
            key = src["owner"]
            if src["language"] and src["language"] != "SFX":
                voices.add(key)
            if src["status"] != "ok":
                uncertain.add(key)
            elif not options.require_existing_file or Path(src["path"]).is_file():
                valid.add(key)
    if options.require_source:
        # Plugin and external Sources do not need an AudioFileSource child.
        for child in refs.children(sound_ids - valid):
            tag = child["type"]
            if tag != "AudioFileSource" and (tag.endswith("Source") or tag == "SourcePlugin"):
                valid.add(child["parent"])
    for key in sound_ids:
        if options.exclude_voice and key in voices:
            yield key, "voice"
        elif not options.require_source or key in valid:
            yield key, "valid"
        else:
            yield key, "unverified_source" if key in uncertain else "invalid_source"


def _issue(row, reason, detail, protection="", **counts):
    event = row["type"] == "Event"
    return EmptyIssue(
        issue_type="empty_event" if event else "empty_audio_structure",
        object_id=row["id"], object_name=row["name"], object_type=row["type"],
        object_path=row["path"], parent_id=row["parent"], work_unit_id=row["work_unit_id"],
        reason=reason, detail=detail, verification="protected" if protection else "review_only",
        verification_detail=protection or "saved_project_only", **counts,
    )


def _structures(refs, objects, options):
    structures = {key: row for key, row in objects.items() if row["hierarchy"] == ACTOR}
    leaves = {key for key, row in structures.items() if row["type"] != "WorkUnit"}
    sounds = {}
    for child in refs.children(structures):
        leaves.discard(child["parent"])
        if child["type"] == "Sound":
            if not child["id"] or child["id"] in sounds:
                raise ValueError(f"Missing or ambiguous Sound identity: {child['id']}")
            sounds[child["id"]] = child["parent"]
    # A broken nested Work Unit link is still evidence of a child.
    missing = {parent for uid, links in refs.links.get(ACTOR, {}).items()
               if uid not in refs.units[ACTOR] for _, _, parent in links}
    leaves.difference_update(missing)
    states = defaultdict(Counter)
    summary = Counter()
    for key, state in _sound_states(refs, sounds.keys(), options):
        summary[state] += 1
        parent = sounds[key]
        seen = set()
        while parent in structures:
            if parent in seen:
                raise ValueError(f"Cyclic WWU parent chain: {parent}")
            seen.add(parent)
            states[parent][state] += 1
            parent = structures[parent]["parent"]
    issues = []
    for key, row in structures.items():
        if row["type"] == "WorkUnit" and not options.include_work_units:
            continue
        counts = states[key]
        if counts["valid"]:
            continue
        reason = ("work_unit" if row["type"] == "WorkUnit" else "contains_sound" if counts
                  else "contains_children" if key not in leaves else "")
        detail = ", ".join(f"{name}={n}" for name, n in sorted(counts.items()))
        item = _issue(row, "No valid Sound SFX in subtree", detail or "No descendant Sound",
                      reason, invalid_sound_count=sum(counts.values()))
        if key in missing or counts["unverified_source"]:
            item.verification = "unverified"
            item.verification_detail = "missing_nested_unit" if key in missing else "unverified_source"
        issues.append(item)
    return issues, leaves, {"sound_count": len(sounds), "sound_states": dict(summary),
                            "empty_structure_count": len(issues), "leaf_structures": len(leaves)}


def _events(refs, objects, options):
    events = {key: row for key, row in objects.items() if row["type"] == "Event"}
    actions, children = defaultdict(list), set()
    for row in refs.children(events):
        children.add(row["parent"])
        if row["type"] == "Action":
            actions[row["parent"]].append(row["id"])
    links = defaultdict(list)
    if options.require_valid_action_target:
        for edge in refs.outgoing([key for group in actions.values() for key in group], "action"):
            links[edge["source"]].append(edge)
    counts, coverage, issues = Counter(), [], []
    unknown_events = 0
    for key, event in events.items():
        statuses = set()
        for action in actions[key]:
            edges = links[action]
            status = "unchecked"
            if options.require_valid_action_target:
                status = ({"ok": "valid", "no_target": "no_target", "missing": "dangling"}
                          .get(edges[0]["status"], "unknown") if len(edges) == 1 else "unknown")
            if status in ("unknown", "dangling"):
                for edge in edges or [{}]:
                    coverage.append({"event_id": key, "event_name": event["name"], "action_id": action,
                                     "target_id": edge.get("target", ""), "target_name": edge.get("name", ""),
                                     "status": status, "reason": edge.get("reason") or "ambiguous_action"})
            counts[status] += 1
            statuses.add(status)
        if "unknown" in statuses:
            unknown_events += 1
        if statuses - {"dangling"}:
            continue
        if actions[key]:
            issues.append(_issue(event, "No valid Action target", "Dangling Action targets", "contains_action",
                                 action_count=len(actions[key])))
        else:
            issues.append(_issue(event, "No Action children", "Event has no direct Action child objects",
                                 "contains_children" if key in children else ""))
    return issues, coverage, {"event_count": len(events), "unverified_event_count": unknown_events,
                              "empty_event_count": len(issues), "action_counts": dict(counts)}


def _evidence(refs, objects, issues, leaves):
    incoming = defaultdict(list)
    edges = refs.incoming([item.object_id for item in issues])
    sources = {obj["id"]: obj for obj in refs.objects({edge["source"] for edge in edges})}
    events = {obj["id"]: obj for obj in refs.objects({obj["parent"] for obj in sources.values()
                                                      if obj["type"] == "Action"})}
    for edge in edges:
        source = sources.get(edge["source"], {})
        edge.update(source_name=source.get("name", ""), source_wwu=source.get("work_unit", ""))
        if edge["kind"] == "action":
            event = events.get(source.get("parent"), {})
            edge.update(event_id=event.get("id", ""), event_name=event.get("name", ""))
        incoming[edge["target"]].append(edge)
    result = []
    for item in issues:
        key = item.object_id
        obj = objects[key]
        links = sorted(incoming[key], key=lambda edge: (edge["kind"], edge["source"]))
        if obj["path_issue"]:
            item.verification, item.verification_detail = "unverified", obj["path_issue"]
        elif any(edge["status"] != "ok" for edge in links):
            item.verification, item.verification_detail = "unverified", "unresolved_incoming_reference"
        elif links:
            item.verification = "protected"
            item.verification_detail = "incoming_reference: " + ", ".join(sorted({e["kind"] for e in links}))
        result.append({"guid": key, "name": item.object_name, "type": item.object_type, "path": item.object_path,
                       "work_unit": obj["work_unit"], "work_unit_id": item.work_unit_id,
                       "status": item.verification, "reason": item.verification_detail,
                       "leaf_structure": key in leaves, "incoming": links})
    actions = [edge for edge in edges if edge["kind"] == "action" and edge["target"] in leaves]
    return result, {"incoming_leaf_actions": len(actions),
                    "action_referenced_leaves": len({edge["target"] for edge in actions})}


def review_saved(tool, project, target, options):
    try:
        with open_references(project, tool.is_cancelled) as refs:
            objects = _scope(refs, target, options)
            issues, leaves, summary = _structures(refs, objects, options)
            events, coverage, event_counts = _events(refs, objects, options)
            issues.extend(events)
            issues.sort(key=lambda item: (item.object_path, item.object_id))
            candidates, references = _evidence(refs, objects, issues, leaves)
            summary.update(event_counts, **references)
            summary["statuses"] = dict(Counter(item.verification for item in issues))
    except (ValueError, OSError) as exc:
        return tool._result(str(exc), [], can_fix=False, success=False)
    message = tool.t("check_empty_structures_offline", len(issues), len(leaves),
                     summary["action_referenced_leaves"], summary["unverified_event_count"])
    result = tool._result(message, issues, can_fix=False)
    result.plan = {"backend": "wwu", "read_only": True, "project_file": str(refs.path), "index": refs.stats,
                   "summary": summary, "coverage": coverage, "candidates": candidates, "eligible_count": 0,
                   "changes": []}
    return result
