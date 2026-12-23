"""Read typed Wwise object references from native and legacy Bank differences."""
from __future__ import annotations

import json
from typing import Iterable

from watt.core.bnk_unpack.references import (
    extract_wwise_id,
    field_references,
    object_references,
    property_path,
    reference_types_for_property,
)

__all__ = ["MAX_OBJECT_JSON", "extract_wwise_id", "reference_requests", "reference_types_for_property"]

MAX_OBJECT_JSON = 1024 * 1024


def _unique_fields(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate key in object diff")
    return obj


def _legacy_references(raw, owner):
    if not isinstance(raw, str) or len(raw) > MAX_OBJECT_JSON:
        return []
    try:
        payload = json.loads(raw, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        return []
    if not isinstance(payload, dict):
        return []
    payload["ObjectName"] = owner
    return object_references(payload)


def reference_requests(row: dict) -> Iterable[tuple[int, set[str]]]:
    """Yield references only. The owner and embedded media are handled separately."""
    if row.get("asset") and not str(row["asset"]).casefold().endswith(".bnk"):
        return
    if "object_references" in row:
        for number, types in row["object_references"]:
            yield number, set(types)
        return
    path = str(row.get("property_path") or row.get("property_code") or "")
    owner = row.get("object_path") or ""
    values = [row.get(side + "_value", row.get(side + "_display")) for side in ("base", "local")]
    if property_path(path) in ("", "$", "__object__"):
        for raw in values:
            for number, types in _legacy_references(raw, owner):
                yield number, set(types)
        return
    yield from field_references(path, owner, values, rtpc_type=row.get("rtpc_type"))
