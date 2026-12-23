"""Reverse references to Originals, including inactive and unselected sources.

Actions and Bank membership rules are evidence of possible impact. They do
not prove a Sound plays at runtime or is included in a generated SoundBank.
"""
from collections import Counter, defaultdict
from pathlib import PureWindowsPath


def _key(path):
    return str(PureWindowsPath(path)).casefold()


def _groups(rows, key):
    by_key = defaultdict(list)
    for row in rows:
        by_key[row[key]].append(row)
    return by_key


def _describe_objects(refs, ids):
    """Record ancestry once per object so inherited references remain explainable."""
    objects = refs.objects(ids)
    definitions = _groups(objects + refs.ancestors(ids), "id")
    result = []
    scope = set(ids)
    for obj in sorted(objects, key=lambda row: (row["id"], row["work_unit"])):
        chain = []
        key = obj["parent"]
        while key and key not in chain and key != obj["id"]:
            chain.append(key)
            if len(definitions[key]) != 1:
                break
            key = definitions[key][0]["parent"]
        scope.update(chain)
        result.append(dict(obj, ancestors=chain))
    return result, scope


def _possible_impact(refs, owner_ids):
    """Keep a normalized graph; large shared Events must not be copied per WAV."""
    owners, scope = _describe_objects(refs, owner_ids)
    actions = sorted(refs.incoming(scope, "action"), key=lambda edge: (edge["source"], edge["target"]))
    definitions = _groups(refs.objects({a["source"] for a in actions}), "id")
    for edge in actions:
        rows = definitions[edge["source"]]
        edge["event"] = rows[0]["parent"] if len(rows) == 1 and rows[0]["type"] == "Action" else ""
    events, event_scope = _describe_objects(refs, {edge["event"] for edge in actions if edge["event"]})
    rules = [edge for kind in ("inclusion", "exclusion") for edge in sorted(
        refs.incoming(scope | event_scope, kind), key=lambda row: (row["source"], row["target"]))]
    banks = sorted(refs.objects({rule["source"] for rule in rules}), key=lambda row: row["id"])
    return dict(owners=owners, events=events, actions=actions, banks=banks, bank_rules=rules)


def describe_impact(refs, coverage):
    """Describe every reference to each mismatched file, preserving each source identity."""
    paths = {}
    selected = defaultdict(set)
    for row in coverage:
        if row["status"] != "mismatched":
            continue
        key = _key(row["filepath"])
        paths[key] = row["filepath"]
        selected[key].add((row["guid"], row["source_guid"]))
    sources = refs.sources_for_paths(paths.values())
    unresolved = refs.unresolved_source_paths()
    owner_ids = {src["owner"] for src in sources}
    graph = _possible_impact(refs, owner_ids)
    owners = _groups(graph["owners"], "id")
    definitions = _groups(refs.objects({src["id"] for src in sources}), "id")
    active = _groups(refs.outgoing(owner_ids, "active_source"), "source")
    by_path = defaultdict(list)
    for src in sources:
        by_path[_key(src["path"])].append(src)
    files = []
    counts = Counter()
    outside = set()
    for key in sorted(paths):
        links, reasons, found = [], set(), set()
        if unresolved:
            reasons.add("unresolved_originals_paths")
        for src in sorted(by_path[key], key=lambda s: (s["owner"], s["id"])):
            owner_id, source_id = src["owner"], src["id"]
            pair = owner_id, source_id
            found.add(pair)
            owner = owners[owner_id][0] if len(owners[owner_id]) == 1 else {}
            if (owner.get("type") not in ("Sound", "MusicTrack", "Track") or owner.get("path_issue")
                    or src["status"] != "ok" or len(definitions[source_id]) != 1
                    or owner.get("work_unit_id") != src["work_unit_id"]):
                reasons.add("unresolved_source")
            if owner.get("type") in ("MusicTrack", "Track"):
                reasons.add("music_track")
            if pair not in selected[key]:
                reasons.add("outside_selection")
                outside.add(owner_id)
            platforms = sorted(edge["platform"] for edge in active[owner_id]
                               if edge["target"] == source_id and edge["status"] == "ok")
            if any(edge["status"] != "ok" for edge in active[owner_id]):
                activity = "unknown"
                reasons.add("unresolved_active_source")
            elif platforms:
                activity = "active"
            else:
                activity = "inactive" if active[owner_id] else "unknown"
            counts[activity] += 1
            links.append(dict(owner=owner_id, source_guid=source_id, language=src["language"],
                              selected=pair in selected[key], activity=activity, platforms=platforms))
        if selected[key] - found:
            reasons.add("missing_reverse_reference")
        files.append(dict(filepath=paths[key], sources=links, shared=len(links) > 1, blockers=sorted(reasons)))

    summary = dict(files=len(files), shared_files=sum(row["shared"] for row in files),
                   sources=len(sources), owners=len(owner_ids), outside_owners=len(outside),
                   active=counts["active"], inactive=counts["inactive"], unknown=counts["unknown"],
                   events=len(graph["events"]), banks=len(graph["banks"]), unresolved_paths=len(unresolved))
    return dict(summary=summary, files=files, unresolved_sources=unresolved, **graph)
