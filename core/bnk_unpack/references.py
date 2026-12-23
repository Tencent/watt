"""Collect typed Wwise object references before formatting a Bank difference."""
from __future__ import annotations

import re
from typing import Iterable

from .schema import MODULATOR_NODE_CLASSES, TYPED_REFERENCE_FIELDS

MODULATOR_TYPES = frozenset(cls.removesuffix("Modulator") for cls in MODULATOR_NODE_CLASSES)

_ID = r"(?:0x[0-9a-f]{1,8}|[0-9]{1,10})"
_DISPLAY_ID = re.compile(rf"({_ID})(?:\s*\(({_ID})\))?", re.IGNORECASE)
_RTPC = re.compile(rf"\bRTPC\[RTPCID=({_ID}),\s*ParamID=[0-9]+\]", re.IGNORECASE)
_EXPORT = re.compile(r"^Exports\[[^\]]*\]\.?", re.IGNORECASE)
_DIGEST = re.compile(r"\[sha256=[0-9a-f]+\]", re.IGNORECASE)

# Empty sets preserve untyped parent/child lookups. "*" means the reference
# itself is untyped but a more specific owner request can narrow the lookup.
_FIELDS = {
    **TYPED_REFERENCE_FIELDS,
    "directparentid": set(),
    "ulchildid": set(),
    "fxid": {"*"},
    "ufxid": {"*"},
    "attachedpluginfxid": {"*"},
    "rtpcid": {"*"},
    "rtpc_id": {"*"},
}


def extract_wwise_id(value) -> int | None:
    """Parse a complete uint32, including WATT's hex (decimal) display form."""
    if type(value) is int:
        return value if 0 <= value <= 0xffffffff else None
    if not isinstance(value, str) or len(value) > 64:
        return None
    match = _DISPLAY_ID.fullmatch(value.strip())
    if not match:
        return None

    def number(text):
        return int(text, 16 if text.casefold().startswith("0x") else 10)

    result = number(match[1])
    if result > 0xffffffff or (match[2] and number(match[2]) != result):
        return None
    return result


def property_path(raw_path) -> str:
    text = _DIGEST.sub("", str(raw_path or "").strip())
    return _EXPORT.sub("", text).casefold().removeprefix("properties.")


def reference_types_for_property(raw_path, object_path="") -> set[str] | None:
    path = property_path(raw_path)
    code = path.rsplit(".", 1)[-1].split("#", 1)[0].split("[", 1)[0]
    owner = str(object_path or "").casefold()
    if code == "to" and owner.startswith("stmg:switchpoint:"):
        return {"Switch"}
    if code in {"idext", "ultargetid"}:
        if "cakactionsetstate" in owner:
            return None
        if "actioninitialvalues" in path or owner.startswith(("bank:cakaction", "hirc:type3:")):
            return {"*"}
    if code == "ulid" and "exceptparams" in path:
        return {"*"}
    if code in {"nodeid", "ulnodeid", "ulassociatedchildid", "audionodeid"}:
        if any(key in path for key in ("switch", "layer", "pnodes")):
            return {"*"}
    if code in {"srcid", "dstid"} and "akmusictransitionrule" in path:
        return {"*"}
    if code in {"ulgroupid", "ugroupid", "ulgroup", "uldefaultswitch", "udefaultswitch",
                "ulswitchassoc", "ulswitchid", "switchid"}:
        scope = path.rpartition(".")[0]
        if any(key in scope for key in ("switch", "arguments", "akgamesync")):
            return {"*"}
    return _FIELDS[code].copy() if code in _FIELDS else None


def field_references(field, owner, values, *, rtpc_type=None, properties=None) -> Iterable[tuple[int, set[str]]]:
    """Look up the binding's source by its decoded type, even for a point-only change."""
    binding = _RTPC.search(field)
    rtpc_id = field.rsplit(".", 1)[-1].casefold() in {"rtpcid", "rtpc_id"}
    expected = reference_types_for_property(field, owner)
    if binding or rtpc_id:
        if properties is not None:
            if binding:
                companion = field[:binding.end()] + ".rtpcType"
            elif field == "RTPC_ID":
                companion = "RTPC_Type"
            else:
                companion = field[:-6] + "rtpcType"
            rtpc_type = properties.get(companion)
        # The modulator code changes from 2 to 4. MIDI numbers are not Wwise object IDs.
        if str(rtpc_type).endswith("[Modulator]"):
            source_types = set(MODULATOR_TYPES)
        elif rtpc_type is None or str(rtpc_type).split(" ", 1)[0] == "0":
            source_types = {"GameParameter"}
        else:
            return
        if binding:
            number = extract_wwise_id(binding[1])
            if number is not None and 0 < number < 0xffffffff:
                yield number, source_types
            if rtpc_id:
                return
        elif rtpc_type is not None:
            expected = source_types
    if expected is None:
        return
    for value in values:
        number = extract_wwise_id(value)
        if number is not None and 0 < number < 0xffffffff:
            yield number, expected


def object_references(item: dict) -> list[tuple[int, tuple[str, ...]]]:
    """Keep one JSON-safe record per distinct ID and type constraint."""
    props = item.get("Properties")
    if not isinstance(props, dict):
        return []
    owner = item.get("ObjectName", "")
    return list(dict.fromkeys(
        (number, tuple(sorted(types)))
        for field, value in props.items() if isinstance(field, str)
        for number, types in field_references(field, owner, (value,), properties=props)
    ))
