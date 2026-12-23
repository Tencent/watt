"""Bounded, identity-checked WAAPI hierarchy reads for the existing cleanup."""
from typing import Callable


FIELDS = ["id", "name", "type", "path"]
BATCH_SIZE = 100


class IncompleteRead(ValueError):
    """Object or relationship evidence is insufficient to allow cleanup."""


def object_key(value):
    if isinstance(value, dict):
        value = value.get("id")
    return value.strip("{}").casefold() if isinstance(value, str) and value.strip() else ""


def batches(values, size=BATCH_SIZE):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def check_cancelled(cancelled):
    if cancelled():
        raise InterruptedError("Operation cancelled.")


def query(call, cancelled, source, fields=None, relation=None):
    check_cancelled(cancelled)
    args = {"from": source, "options": {"return": list(FIELDS if fields is None else fields)}}
    if relation:
        args["transform"] = [{"select": [relation]}]
    response = call("ak.wwise.core.object.get", args)
    check_cancelled(cancelled)
    rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
    if not isinstance(rows, list) or any(not object_key(row) or not isinstance(row, dict) for row in rows):
        raise IncompleteRead(f"Invalid WAAPI {relation or 'object'} response.")
    return rows


def by_id(call, cancelled, ids, fields=None):
    """A partial/de-duplicated server response never proves that a target is absent."""
    result = {}
    for group in batches(ids):
        expected = {object_key(guid) for guid in group}
        rows = query(call, cancelled, {"id": group}, fields)
        received = {object_key(row) for row in rows}
        if received != expected or len(rows) != len(received) or "" in expected:
            raise IncompleteRead(f"Missing, duplicate or unexpected object in batch starting with {group[0]}.")
        result.update((object_key(row), row) for row in rows)
    return result


def _verify_object(row):
    if any(not isinstance(row.get(k), str) or not row[k] for k in FIELDS):
        raise IncompleteRead(f"Incomplete object metadata for {row.get('id')}.")


def _verify_parent(obj, owner):
    if (object_key(obj.get("parent")) != object_key(owner)
            or obj["path"].rpartition("\\")[0].casefold() != owner["path"].casefold()):
        raise IncompleteRead(f"Parent mismatch for {obj['id']}.")


def read_candidates(containers, audio_types, call: Callable, cancelled, progress):
    """Read only children of count-one containers and resolve distinct parents together."""
    container_ids = {object_key(obj) for obj in containers}
    candidates = []
    parents = {}
    seen = set()
    checked = 0
    for group in batches(containers):
        metadata = by_id(call, cancelled, [row["id"] for row in group], FIELDS + ["parent", "childrenCount"])
        singles = {}
        for original in group:
            guid = object_key(original)
            row = metadata[guid]
            _verify_object(row)
            if any(original.get(k) != row[k] for k in ("name", "type", "path") if original.get(k)):
                raise IncompleteRead(f"Container changed during scan: {row['id']}.")
            count = row.get("childrenCount")
            if type(count) is not int or count < 0:
                raise IncompleteRead(f"Invalid childrenCount for {row['id']}.")
            if count == 1:
                singles[guid] = row
        if singles:
            child_ids = [row["id"] for row in singles.values()]
            children = query(call, cancelled, {"id": child_ids}, FIELDS + ["parent"], "children")
            grouped = {}
            for child in children:
                _verify_object(child)
                owner = object_key(child.get("parent"))
                if owner not in singles or owner in grouped or object_key(child) in seen:
                    raise IncompleteRead(f"Unexpected child or parent for {child['id']}.")
                _verify_parent(child, singles[owner])
                grouped[owner] = child
                seen.add(object_key(child))
            if set(grouped) != set(singles):
                raise IncompleteRead("Missing child of a single-child container.")
            for guid, container in singles.items():
                child = grouped[guid]
                if child["type"] not in audio_types:
                    continue
                parent = container.get("parent")
                parent_id = object_key(parent)
                if not parent_id or parent_id in (guid, object_key(child)) or object_key(child) in container_ids:
                    raise IncompleteRead(f"Missing or invalid parent for {container['id']}.")
                parents[parent_id] = parent["id"] if isinstance(parent, dict) else parent
                candidates.append((container, child, parent_id))
        checked += len(group)
        progress(checked, len(containers))
    ancestors = by_id(call, cancelled, list(parents.values()))
    result = []
    for container, child, parent_id in candidates:
        check_cancelled(cancelled)
        parent = ancestors[parent_id]
        _verify_object(parent)
        _verify_parent(container, parent)
        result.append({"container": container, "child": child, "parent": parent, "event_refs": [],
                       "name_differs": child["name"] != container["name"]})
    return result


def signatures(items):
    return [tuple((object_key(item[k]), item[k]["type"], item[k]["name"], item[k]["path"])
                  for k in ("container", "child", "parent")) for item in items]
