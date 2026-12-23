"""Read-only SoundBank preview tree built from the shared native unpack kernel."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .container import WwiseBankBackend
from .native_semantic import (
    NATIVE_PARSER_VERSION,
    NativeBankSemanticBackend,
)
from .schema import (
    AUDIO_NODE_CLASSES,
    MODULATOR_NODE_CLASSES,
    TYPED_REFERENCE_FIELDS,
)
from .types import InvalidBankHeader, ScanCancelled, UnpackError

_MAX_FIELD_CHARS = 400
_SKIP_KEY_MARKERS = ("sha256", "hash")

# Only references to objects in this bank are navigable. ShortIDs are not
# globally unique across media, HIRC classes and game sync groups.
_LINK_TYPES = {
    **TYPED_REFERENCE_FIELDS,
    "directparentid": AUDIO_NODE_CLASSES,
    "ulchildid": AUDIO_NODE_CLASSES,
    "audionodeid": AUDIO_NODE_CLASSES,
    "ulnodeid": AUDIO_NODE_CLASSES,
    "ulplayid": AUDIO_NODE_CLASSES,
    "ulassociatedchildid": AUDIO_NODE_CLASSES,
    "sourceid": {"Media"},
    "bankid": {"StringMapping"},
    "fxid": {"FxShareSet", "FxCustom"},
    "ufxid": {"FxShareSet", "FxCustom"},
}


def _link_fields(groups: List[Dict[str, Any]]) -> None:
    targets = {}
    for group in groups:
        for item in group["items"]:
            if not item.get("object_id"):
                continue
            cls = item["object_type"].removeprefix("CAk")
            key = ("Action" if cls.startswith("Action") else cls, str(item["object_id"]))
            targets[key] = item["id"] if key not in targets else None

    for group in groups:
        for item in group["items"]:
            fields = item["fields"]
            by_name = {f["name"]: f["value"] for f in fields}
            for field in fields:
                name = field["name"]
                code = name.rsplit(".", 1)[-1].split("[", 1)[0].lower()
                kinds = _LINK_TYPES.get(code)
                if code in {"rtpc_id", "rtpcid"}:
                    companion = "RTPC_Type" if code == "rtpc_id" else name[:-6] + "rtpcType"
                    rtpc_type = by_name.get(companion, "0")
                    if rtpc_type.split(" ", 1)[0] == "0":
                        kinds = {"GameParameter"}
                    elif "[Modulator]" in rtpc_type:
                        kinds = MODULATOR_NODE_CLASSES
                elif code in {"idext", "ultargetid"} and item.get("object_type") == "CAkActionPlay":
                    kinds = AUDIO_NODE_CLASSES
                if not kinds:
                    continue
                hits = [targets[k, field["value"]] for k in kinds if (k, field["value"]) in targets]
                if len(hits) == 1 and hits[0] and hits[0] != item["id"]:
                    field["target_id"] = hits[0]


def preview_bank(source, *, is_cancelled: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
    """Unpack one generated .bnk for inspection. Uses native semantic kernel; falls back structurally."""
    path = Path(source)
    cancel = is_cancelled or (lambda: False)
    fallback_reason = ""
    try:
        unpacked = NativeBankSemanticBackend(is_cancelled=cancel).unpack(path)
        parser = str((unpacked.get("Header") or {}).get("HircParser") or NATIVE_PARSER_VERSION)
    except (InvalidBankHeader, ScanCancelled):
        raise
    except (UnpackError, OSError, ValueError) as exc:
        unpacked = WwiseBankBackend(is_cancelled=cancel).unpack(path)
        parser = "structural"
        fallback_reason = str(exc)
    return _tree_from_unpacked(path, unpacked, parser, fallback_reason=fallback_reason)


def _tree_from_unpacked(
    path: Path,
    unpacked: Dict[str, Any],
    parser: str,
    *,
    fallback_reason: str = "",
) -> Dict[str, Any]:
    header = dict(unpacked.get("Header") or {})
    if fallback_reason and "SemanticError" not in header:
        header["SemanticError"] = fallback_reason
    grouped = {kind: [] for kind in ("HIRC", "Media", "STMG", "ENVS", "STID", "PLAT", "INIT", "Chunk")}
    for item in unpacked.get("Exports") or []:
        if item.get("Kind") in grouped:
            grouped[item["Kind"]].append(item)

    # Resolve this bank's own embedded name from STID when available (zero extra I/O).
    bank_id = header.get("BankId")
    if bank_id is not None and "BankName" not in header:
        for entry in grouped["STID"]:
            props = entry.get("Properties") or {}
            if props.get("bankID") == bank_id and props.get("FileName"):
                header["BankName"] = props["FileName"]
                break

    groups = [{"id": "header", "kind": "header", "items": [_header_item(header)]}]
    for kind, records in grouped.items():
        if records:
            items = [_export_item(item, index) for index, item in enumerate(records)]
            groups.append({"id": kind.lower(), "kind": kind.lower(), "items": items})
    _link_fields(groups)
    preview_header: Dict[str, Any] = {
        "Version": header.get("Version"),
        "BankId": header.get("BankId"),
        "LanguageId": header.get("LanguageId"),
        "Endian": header.get("Endian"),
        "HircParser": header.get("HircParser") or parser,
        "DuplicateBKHD": "BKHD:1:Size" in header,
    }
    for key in ("BankName", "HircFallbackCount", "ChunkDecodeErrors", "StmgDecodeError"):
        if header.get(key):
            preview_header[key] = header[key]
    if fallback_reason:
        preview_header["SemanticError"] = fallback_reason

    return {
        "ok": True,
        "path": str(path),
        "parser": parser,
        "header": preview_header,
        "hirc_count": len(grouped["HIRC"]),
        "media_count": len(grouped["Media"]),
        "groups": groups,
    }


def _header_item(header: Dict[str, Any]) -> Dict[str, Any]:
    fields = _fields_from_mapping(header)
    subtitle = str(header.get("BankName") or "SoundBank header")
    return {
        "id": "header-0",
        "title": "BKHD",
        "subtitle": subtitle,
        "fields": fields,
    }


def _export_item(item: Dict[str, Any], index: int) -> Dict[str, Any]:
    kind = str(item.get("Kind") or "Object")
    label = str(item.get("Class") or item.get("Type") or kind)
    object_id = item.get("Id")
    if object_id in (None, ""):
        title = str(item.get("ObjectName") or label)
    elif isinstance(object_id, int):
        title = f"{label} · {object_id} (0x{object_id:08X})"
    else:
        title = f"{label} · {object_id}"
    properties = item.get("Properties")
    fields = _fields_from_mapping(properties) if isinstance(properties, dict) else []
    if not fields:
        fields = _fields_from_mapping(
            {
                key: value
                for key, value in item.items()
                if key not in {"Properties", "Kind"}
            }
        )
    subtitle = str(item.get("ObjectName") or "")
    decode_error = str(item.get("DecodeError") or "").strip()
    if decode_error:
        subtitle = f"{subtitle} · Fallback: {decode_error}" if subtitle else f"Fallback: {decode_error}"
    return {
        "id": f"{kind.casefold()}-{index}",
        "object_id": object_id,
        "object_type": label,
        "title": title,
        "subtitle": subtitle,
        "fields": fields,
    }


def _fields_from_mapping(mapping: Dict[str, Any]) -> List[Dict[str, Any]]:
    fields: List[Dict[str, Any]] = []
    for key, value in (mapping or {}).items():
        name = str(key)
        if _skip_key(name):
            continue
        text = _display_value(value)
        field: Dict[str, Any] = {"name": name, "value": text}
        if len(text) > _MAX_FIELD_CHARS:
            field.update(value=text[:_MAX_FIELD_CHARS] + "…", truncated=True)
        fields.append(field)
    return fields


def _skip_key(name: str) -> bool:
    lowered = name.casefold()
    return any(marker in lowered for marker in _SKIP_KEY_MARKERS)


def _display_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            text = str(value)
    else:
        text = str(value)
    return text.replace("\x00", "").replace("\r", " ").replace("\n", " ")
