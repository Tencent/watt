"""Semantic property normalization and structured JSON diff for SoundBanks."""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any, Dict, List, Tuple

from .plugins import plugin_param_table
from .references import object_references
from .schema import hirc_class_name, layout_version, rtpc_param_table, rtpc_type_table
from .types import MAX_CELL_CHARS, MAX_DIFF_ROWS, _NOISE_KEYS

_PROP_BUNDLE_RE = re.compile(
    r"^(?P<prefix>.*?)(?:\.)?AkPropBundle\[(?P<index>\d+)\]\."
    r"(?P<field>pID|pValue|min|max)$"
)
_RTPC_ENTRY = re.compile(r"(?:^|\.)RTPC\[([^\]]+)\]\.")
_RTPC_POINT = re.compile(r"\.AkRTPCGraphPoint\[([^\]]+)\]\.")


def _rtpc_uint(value: Any):
    text = str(value).split(" | ", 1)[0].strip()
    if re.fullmatch(r"0[xX][0-9a-fA-F]{1,8}", text):
        return int(text, 16)
    if re.fullmatch(r"[0-9]{1,10}", text) and int(text) <= 0xFFFFFFFF:
        return int(text)
    return None


def _rtpc_identity(fields: Dict[str, Any], *, point: bool):
    if point:
        text = str(fields.get("from")).split(" | ", 1)[0].strip()
        if len(text) > 64 or not re.fullmatch(r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?", text):
            return None
        number = float(text)
        if not math.isfinite(number):
            return None
        return "From=" + (repr(number).removesuffix(".0") if number else "0")
    rtpc_id = _rtpc_uint(fields.get("rtpcid"))
    param_id = _rtpc_uint(fields.get("paramid"))
    if rtpc_id and param_id is not None:
        return f"RTPCID=0x{rtpc_id:08X},ParamID={param_id}"
    return None


def _unique_rtpc_paths(groups: Dict[str, Dict[str, Any]], *, point: bool) -> Dict[str, str]:
    """Only rename a node when its identity is unique among siblings."""
    sources: Dict[str, Any] = {}
    for path, fields in groups.items():
        token = _rtpc_identity(fields, point=point)
        if token is None:
            continue
        target = f"{path.rsplit('[', 1)[0]}[{token}]."
        # Even disjoint leaf names must not merge two nodes with the same ID.
        sources[target] = None if target in groups or target in sources else path
    return {path: target for target, path in sources.items() if path is not None}


def _normalize_rtpc_properties(properties: Dict[str, Any]) -> Dict[str, Any]:
    """Match RTPC bindings and their graph points independently of list order.

    Keep flattened raw fields, including RTPCID/ParamID/From. Other graph
    types (e.g. attenuation curves) are outside the scope of this mapping.
    """
    entries: Dict[str, Dict[str, Any]] = {}
    points: Dict[str, Dict[str, Any]] = {}
    paths: Dict[str, Tuple[str, str]] = {}
    for path, value in properties.items():
        if "RTPC[" not in path:
            continue
        match = _RTPC_ENTRY.search(path)
        if not match:
            continue
        entry = path[:match.end()]
        fields = entries.setdefault(entry, {})
        if not match[1].isdecimal():
            continue
        point = ""
        graph = _RTPC_POINT.search(path, match.end() - 1)
        if graph:
            point = path[:graph.end()]
            fields = points.setdefault(point, {})
            if not graph[1].isdecimal():
                fields = None
        paths[path] = entry, point
        name, suffix, _ = path[len(point or entry):].casefold().partition("#")
        if fields is not None and name in {"rtpcid", "paramid", "from"}:
            # Repeated field names receive a #2 suffix; treat duplicates as ambiguous.
            fields[name] = None if suffix or name in fields else value
    if not paths:
        return properties
    bindings = _unique_rtpc_paths(entries, point=False)
    vertices = _unique_rtpc_paths(points, point=True)
    result: Dict[str, Any] = {}
    for path, value in properties.items():
        entry, point = paths.get(path, ("", ""))
        if entry in bindings:
            if point in vertices:
                path = vertices[point] + path[len(point):]
            path = bindings[entry] + path[len(entry):]
        result[path] = value
    return result if len(result) == len(properties) else properties


def _semantic_enum_label(value: Any) -> str:
    text = str(value or "").strip()
    match = re.search(r"\[([^\[\]]+)\]\s*$", text)
    if match:
        return match.group(1).strip()
    raw = text.split("|", 1)[0].strip()
    return raw or "UnknownProperty"


def _normalize_semantic_properties(properties: Dict[str, Any]) -> Dict[str, Any]:
    """Key property bundles and RTPC bindings by identity instead of list position."""
    normalized: Dict[str, Any] = {}
    bundles: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for path, value in _normalize_rtpc_properties(properties).items():
        match = _PROP_BUNDLE_RE.fullmatch(path)
        if not match:
            normalized[path] = value
            continue
        raw_prefix = match.group("prefix").rstrip(".")
        key = (raw_prefix, match.group("index"))
        bundles.setdefault(key, {})[match.group("field")] = value

    for (raw_prefix, index), fields in sorted(bundles.items()):
        prefix = re.sub(
            r"AkPropBundle<(?:[^<>]|<[^<>]*>)+>\.?", "", raw_prefix
        ).rstrip(".")
        property_id = fields.get("pID")
        value_fields = [field for field in ("pValue", "min", "max") if field in fields]
        if property_id is None or not value_fields:
            for field_name, value in fields.items():
                original = ".".join(
                    part for part in (prefix, f"AkPropBundle[{index}]", field_name) if part
                )
                normalized[original] = value
            continue
        label = _semantic_enum_label(property_id)
        label = re.sub(r"[^A-Za-z0-9_ -]", "_", label)[:128] or "UnknownProperty"
        readable_path = ".".join(part for part in (prefix, label) if part)
        for field_name in value_fields:
            base_candidate = (
                readable_path
                if field_name == "pValue"
                else f"{readable_path}.{field_name}"
            )
            candidate = base_candidate
            suffix = 2
            while candidate in normalized:
                candidate = f"{base_candidate}#{suffix}"
                suffix += 1
            normalized[candidate] = fields[field_name]
    return normalized


def _stable_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
    text = text.replace("\x00", "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
    if len(text) > MAX_CELL_CHARS:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]
        return f"{text[:MAX_CELL_CHARS]}… [sha256:{digest}]"
    return text


def _node_label(value: Any, fallback: str) -> str:
    if not isinstance(value, dict):
        return fallback
    for key in ("ObjectPath", "ObjectName", "Name", "$type", "Type"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
        if isinstance(candidate, dict):
            for nested_key in ("Value", "Name", "value"):
                nested = candidate.get(nested_key)
                if isinstance(nested, str) and nested.strip():
                    return nested.strip()
    return fallback


def _is_large_scalar_list(value: Any) -> bool:
    return isinstance(value, list) and len(value) > 256 and all(
        item is None or isinstance(item, (bool, int, float, str)) for item in value
    )


def _bank_version(document: Any) -> int:
    header = document.get("Header") if isinstance(document, dict) else None
    version = header.get("Version") if isinstance(header, dict) else None
    return layout_version(version) if isinstance(version, int) else 0


def _export_identity(item: Any, version: int) -> str:
    """Use the same HIRC kind and occurrence whether or not the body decoded."""
    name = _node_label(item, "")
    if version and name and item.get("Kind") == "HIRC" and isinstance(item.get("TypeCode"), int):
        kind = hirc_class_name(item["TypeCode"], version)
        if kind and isinstance(item.get("Id"), int):
            suffix = name.partition(":duplicate")[2]
            return f"Bank:{kind}:0x{item['Id']:08X}" + (f":duplicate{suffix}" if suffix else "")
    return name


def _body_fields(item: dict) -> dict:
    return {
        "RawSize": item.get("RawSize", item.get("Size")),
        "RawBodySha256": item.get("RawBodySha256", item.get("BodySha256")),
    }


_RTPC_ALIASES = {
    "PositioningTypeBlend": "Positioning_TypeBlend",
    "Positioning_Divergence_Center_PCT": "Positioning_CenterPercent",
    "Positioning_Cone_Attenuation_ON_OFF": "Positioning_Cone_AttenuationOnOff",
    "ReflectionsVolume": "ReflectionBusVolume",
}


def _rtpc_field_index(props: dict, version: int) -> dict:
    """Index comparison fields by meaning. Keep each side's wire path for display."""
    index = {}
    bindings = {}
    plugin = _rtpc_uint(props.get("FxInitialValues.fxID"))
    source_types = rtpc_type_table(version)
    for field in props:
        match = _RTPC_ENTRY.search(field) if isinstance(field, str) and "RTPC[RTPCID=" in field else None
        if not match:
            index[field] = field
            continue
        prefix = field[:match.end()]
        if prefix not in bindings:
            source_id = _rtpc_uint(props.get(prefix + "RTPCID"))
            source = _rtpc_uint(props.get(prefix + "rtpcType", 0))
            param = _rtpc_uint(props.get(prefix + "ParamID"))
            if not source_id or source is None or param is None:
                index[field] = field
                continue
            table = (plugin_param_table(plugin, version) if plugin is not None
                     else rtpc_param_table(version, modulator=field.startswith("ModulatorInitialValues.")))
            # Unknown numeric IDs are only comparable within their own layout.
            source_kind = source_types.get(source, (version, source))
            target = table.get(param, (version, param))
            if plugin is None and isinstance(target, str):
                target = _RTPC_ALIASES.get(target, target).replace("Position_PAN_", "Positioning_Pan_")
            bindings[prefix] = (field[:match.start()], source_kind, source_id, plugin, target)
        key = bindings[prefix], field[match.end():]
        if key in index:
            # Do not coalesce ambiguous aliases or overwrite any raw field.
            return {name: name for name in props}
        index[key] = field
    return index


def _field_pairs(before, after, versions):
    if not versions or not any("RTPC[RTPCID=" in str(k) for fields in (before, after) for k in fields):
        for key in sorted(before.keys() | after.keys(), key=lambda k: str(k).casefold()):
            yield key, key
        return
    left, right = _rtpc_field_index(before, versions[0]), _rtpc_field_index(after, versions[1])
    # If a number was reassigned, emit the removal before the addition at that path.
    def order(key):
        return str(right.get(key, left.get(key))).casefold(), key in right

    for key in sorted(left.keys() | right.keys(), key=order):
        old, new = left.get(key), right.get(key)
        if old and new and isinstance(key, tuple) and key[1] in ("ParamID", "rtpcType"):
            # Matching semantic identities already account for enum renumbering.
            continue
        yield old, new


def _annotate_rtpc(row: dict, field: str, props: dict) -> None:
    """Read the binding before its unchanged siblings are discarded by the diff."""
    binding = _RTPC_ENTRY.search(field)
    if not binding:
        return
    prefix = field[:binding.end()]
    source = props.get(prefix + "rtpcType")
    if source is not None:
        row["rtpc_type"] = source
    if field.startswith(("FxInitialValues.", "ModulatorInitialValues.")):
        param = props.get(prefix + "ParamID")
        if isinstance(param, str) and param.endswith("]"):
            row["rtpc_parameter"] = _semantic_enum_label(param)


def diff_json(base: Any, local: Any, *, max_rows: int = MAX_DIFF_ROWS) -> Tuple[List[Dict[str, Any]], bool]:
    rows: List[Dict[str, Any]] = []
    truncated = False
    versions = _bank_version(base), _bank_version(local)

    def add_row(path: str, change_type: str, before: Any, after: Any, object_path: str):
        nonlocal truncated
        if len(rows) >= max_rows:
            truncated = True
            return
        row: Dict[str, Any] = {
            "object_path": object_path,
            "property_path": path or "$",
            "change_type": change_type,
        }
        if object_path and path == f"Exports[{object_path}]":
            item = before if change_type == "removed" else after
            if isinstance(item, dict) and "Properties" in item:
                row["object_references"] = object_references(item)
        row["base_value"] = _stable_value(before)
        row["local_value"] = _stable_value(after)
        rows.append(row)

    def walk(before: Any, after: Any, path: str, object_path: str):
        if truncated or before == after:
            return
        if isinstance(before, dict) and isinstance(after, dict):
            properties = path.endswith("].Properties") and all(versions)
            for old, new in _field_pairs(before, after, versions if properties else None):
                if truncated:
                    break
                key = old if new is None else new
                if str(key).casefold() in _NOISE_KEYS:
                    continue
                child_path = f"{path}.{key}" if path else str(key)
                start = len(rows)
                if old not in before:
                    add_row(child_path, "added", None, after[new], object_path)
                elif new not in after:
                    add_row(child_path, "removed", before[old], None, object_path)
                else:
                    walk(before[old], after[new], child_path, object_path)
                if properties and len(rows) > start and isinstance(key, str) and "RTPC[" in key:
                    _annotate_rtpc(rows[start], key, after if new in after else before)
                    if old != new and old in before and new in after:
                        rows[start]["base_property_path"] = f"{path}.{old}"
            return
        if isinstance(before, list) and isinstance(after, list):
            if _is_large_scalar_list(before) or _is_large_scalar_list(after):
                add_row(path, "changed", before, after, object_path)
                return
            if path.casefold().endswith(("exports", "imports")):
                before_labels = [_export_identity(value, versions[0]) for value in before]
                after_labels = [_export_identity(value, versions[1]) for value in after]
                labels_are_unique = (
                    all(before_labels) and all(after_labels)
                    and len(set(before_labels)) == len(before_labels)
                    and len(set(after_labels)) == len(after_labels)
                )
                if labels_are_unique:
                    before_by_label = dict(zip(before_labels, before))
                    after_by_label = dict(zip(after_labels, after))
                    for key in sorted(before_by_label.keys() | after_by_label.keys(), key=str.casefold):
                        if truncated:
                            break
                        left, right = before_by_label.get(key), after_by_label.get(key)
                        label = _node_label(right or left, key)
                        if left is None or right is None:
                            change = "added" if left is None else "removed"
                            add_row(f"{path}[{label}]", change, left, right, label)
                        elif left.get("Kind") == "HIRC" and (left.get("DecodeError") or right.get("DecodeError")):
                            # A partial decode only reduces precision for this particular object.
                            start = len(rows)
                            walk(_body_fields(left), _body_fields(right), f"{path}[{key}]", key)
                            if len(rows) > start:
                                reason = left.get("DecodeError") or right["DecodeError"]
                                rows[start]["detail"] = f"{key} · structural fallback ({reason})"
                        else:
                            walk(left, right, f"{path}[{label}]", label)
                    return
            count = max(len(before), len(after))
            for index in range(count):
                child_path = f"{path}[{index}]" if path else f"[{index}]"
                child_object = object_path
                if path.casefold().endswith(("exports", "imports")):
                    source = after[index] if index < len(after) else before[index]
                    child_object = _node_label(source, child_path)
                if index >= len(before):
                    add_row(child_path, "added", None, after[index], child_object)
                elif index >= len(after):
                    add_row(child_path, "removed", before[index], None, child_object)
                else:
                    walk(before[index], after[index], child_path, child_object)
            return
        if before is None and after is not None:
            change_type = "added"
        elif before is not None and after is None:
            change_type = "removed"
        else:
            change_type = "type_changed" if type(before) is not type(after) else "changed"
        add_row(path, change_type, before, after, object_path)

    walk(base, local, "", "")
    return rows, truncated


def _diff_banks(base, target, *, max_rows):
    """Keep the raw bank version of the side that owns each public field path."""
    rows, truncated = diff_json(base, target, max_rows=max_rows)
    for row in rows:
        bank = base if row["change_type"] == "removed" else target
        if bank:
            row["bank_version"] = (bank.get("Header") or {}).get("Version")
    return rows, truncated
