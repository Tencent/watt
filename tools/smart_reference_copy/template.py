"""Compare observed WWU structures without interpreting a majority as policy."""
from collections import defaultdict
import json
import re

from ..wwu_index import ACTOR
from ..wwu_review import ReviewBatch, _bus_ref
from .offline import _by_id, _walk


def _patterns(rows):
    """Show only token boundaries actually shared by equally shaped names."""
    groups = defaultdict(list)
    for row in rows:
        tokens = re.split(r"([_\-. ])", row["name"])
        groups[tuple(tokens[1::2])].append((row["id"], tokens))
    result = []
    for group in groups.values():
        pattern = []
        for values in zip(*(tokens for _, tokens in group)):
            if len(set(values)) == 1:
                pattern.append(values[0])
            elif all(v.isdecimal() for v in values):
                pattern.append("{number}")
            else:
                pattern.append("{token}")
        result.append(dict(pattern="".join(pattern), count=len(group), sources=[key for key, _ in group]))
    return result


def _distribution(values):
    buckets = {}
    for guid, value in values.items():
        key = json.dumps(value, ensure_ascii=False, sort_keys=True)
        buckets.setdefault(key, {"value": value, "sources": []})["sources"].append(guid)
    return [dict(entry, count=len(entry["sources"])) for entry in buckets.values()]


def _features(rows):
    """Keep a separate absent bucket, including explicit False and zero values."""
    return {name: _distribution({key: row.get(name) for key, row in rows.items()})
            for name in sorted({key for row in rows.values() for key in row})}


def _properties(element):
    observations = defaultdict(list)
    for prop in element.findall("PropertyList/Property"):
        entry = {"type": prop.get("Type", "")}
        if "Value" in prop.attrib and len(prop) == 0:
            entry["value"] = prop.get("Value")
        else:
            entry["values"] = [dict(value=v.text, platform=v.get("Platform", ""))
                               for v in prop.findall("ValueList/Value")]
            # A scalar with RTPCs is not interchangeable with a plain scalar.
            entry["modifiers"] = [c.tag for c in prop if c.tag != "ValueList"]
        observations[prop.get("Name", "")].append(entry)
    return dict(observations)


def _links(edges, objects):
    observations = defaultdict(lambda: defaultdict(list))
    for edge in edges:
        target = edge["target"]
        item = {"kind": edge["kind"], "disposition": edge["disposition"]}
        if edge["disposition"] == "remap":
            item["target_type"] = objects[target]["type"]
        else:
            item.update(target=target, name=edge["name"])
        for key in ("filter", "origin", "action_type", "platform"):
            if edge[key] is not None and edge[key] != "":
                item[key] = edge[key]
        observations[edge["source"]][edge["role"]].append(item)
    return observations


def _inheritance(rows, all_objects, elements, batch, buses):
    """Only OutputBus has verified inheritance semantics here.

    Expose the nearest serialized ancestor separately. In particular a Sound's
    stored Master bus can be inactive while the parent routes to Dialogue.
    """
    owners, routes = {}, {}
    for row in rows:
        guid = row["id"]
        branch = [key for key in _walk(all_objects, guid)
                  if all_objects[key]["type"] not in ("Folder", "WorkUnit")]
        owners[guid] = branch[1] if len(branch) > 1 else None
        if any(key not in elements for key in branch):
            routes[guid] = {"status": "unknown", "reason": "missing_ancestor"}
            continue
        try:
            (target, unit, owner), override = _bus_ref(batch, [elements[k] for k in branch], False)
        except ValueError as exc:
            routes[guid] = {"status": "unknown", "reason": str(exc)}
            continue
        resolved = buses.get(owner.upper())
        if not resolved or resolved["target"] != target or resolved["work_unit_id"] != unit:
            routes[guid] = {"status": "unknown", "reason": "unresolved_output_bus"}
            continue
        routes[guid] = {"status": "resolved", "target": target, "name": resolved["resolved_name"],
                        "override": override, "inherited": owner.upper() != guid}
    return {"nearest_audio_parent": _distribution(owners), "output_bus": _distribution(routes)}


def analyze(refs, roots, objects, edges, problem):
    """Group observations by object role, preserving GUID-level provenance."""
    ancestors = _by_id(refs.ancestors(sorted(objects)))
    all_objects = {**ancestors, **objects}
    elements = refs.elements(sorted(all_objects))
    batch = ReviewBatch(refs.index, [], [], {}, {}, {})
    buses = {link["source"]: link for link in refs.outgoing(sorted(all_objects), kind="reference")
             if link["role"] == "OutputBus" and link["status"] == "ok"}
    destinations = _by_id(refs.objects({link["target"] for link in buses.values()}))
    buses = {owner: dict(edge, resolved_name=destinations[edge["target"]]["name"])
             for owner, edge in buses.items() if destinations.get(edge["target"], {}).get("type") in ("Bus", "AuxBus")}
    links = _links(edges, objects)
    by_role = defaultdict(list)
    for obj in sorted(objects.values(), key=lambda row: (row["path"], row["id"])):
        if obj["id"] not in elements:
            problem(obj["id"], "unverified_sample")
            continue
        role = obj["type"]
        if role in ("Folder", "WorkUnit"):
            role = obj["hierarchy"] + "." + role
        by_role[role].append(obj)
    roles = {}
    for role, rows in by_role.items():
        ids = [row["id"] for row in rows]
        properties = _features({guid: _properties(elements[guid]) for guid in ids})
        references = _features({guid: links[guid] for guid in ids})
        observation = dict(count=len(rows), naming=_patterns(rows), properties=properties,
                           references=references)
        if role == "SoundBank":
            observation["comments"] = _distribution({key: elements[key].findtext("Comment") for key in ids})
        if rows[0]["hierarchy"] == ACTOR and role in (
            "ActorMixer",
            "PropertyContainer",
            "Sound",
            "RandomSequenceContainer",
            "BlendContainer",
            "SwitchContainer",
        ):
            observation["inheritance"] = _inheritance(rows, all_objects, elements, batch, buses)
        observation["differences"] = [
            f"{category}.{field}" for category in ("properties", "references", "inheritance")
            for field, values in observation.get(category, {}).items() if len(values) > 1
        ]
        if len(observation.get("comments", ())) > 1:
            observation["differences"].append("comments")
        if len(observation["naming"]) > 1:
            observation["differences"].append("naming")
        roles[role] = observation
    return {
        "sample_count": len(roots), "samples": list(roots), "roles": roles,
        "ancestors": [dict(obj, properties=_properties(elements[key])) for key, obj in ancestors.items()
                      if key not in objects and key in elements and obj["hierarchy"] == ACTOR],
        "basis": "stored_values_and_resolved_output_bus", "policy": "observations_only",
    }
