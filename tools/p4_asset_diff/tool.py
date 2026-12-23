from __future__ import annotations

import json
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from watt.core.app_paths import get_user_config_file
from watt.core.bnk_unpack import UnpackError, preview_bank
from watt.core.bnk_unpack.schema import hirc_class_name, stream_type_table
from watt.i18n import get_language

from ..base_tool import BaseTool
from ..wwise_selection import locate_and_confirm
from ..registry import register_tool
from ..utils import ToolResult
from .core import (
    DEFAULT_BANK_HISTORY,
    MAX_BANK_HISTORY,
    P4AssetDiffAnalyzer,
    P4AssetDiffError,
    P4Client,
    ScanCancelled,
    auto_detect_p4_client,
    detect_active_p4v_connection,
    discover_p4_binding_for_workspace,
    iter_active_p4v_connections,
    discover_p4v_binding_for_workspace,
    validate_bank_history,
    validate_bank_revision_pair,
    validate_p4_port,
    validate_p4_workspace_directory,
)
from .references import extract_wwise_id, reference_requests, reference_types_for_property
from .history_media import HISTORY_MEDIA_COLUMNS, bind_historical_media, history_platform
from .media import MEDIA, apply_media_names
from .semantics import explain, row_bank_version
from .wwise_lookup import (
    WwiseLookupError,
    WwiseObjectInfo,
    canonical_wwise_type, normalize_expected_types, merge_expected_types,
    existing_workspace_directory,
    infer_content_root_from_paths,
    merge_object_info,
    query_waapi_objects,
    resolve_project_path,
    resolve_running_wwise_project,
    scan_wwu_objects,
    usable_project_path,
)


def get_data_dir(source_file: str, subdir: Optional[str] = None) -> Path:
    """Writable tool data directory used by Tool 27 workspace inheritance and tests."""
    name = subdir or Path(source_file).parent.name
    if getattr(sys, "frozen", False):
        from watt.core.app_paths import get_user_data_dir

        target = get_user_data_dir() / "tools" / name
        target.mkdir(parents=True, exist_ok=True)
        return target
    data_dir = Path(source_file).resolve().parent
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


@dataclass
class _ScanLookup:
    objects: Dict[int, WwiseObjectInfo] = field(default_factory=dict)
    project: str = ""
    error: str = ""
    requested: bool = False


class _JsonSettings:
    """JSON store with value/setValue/remove/sync. Tests monkeypatch these methods."""

    def __init__(self, path: Optional[Path] = None):
        self._path = Path(path) if path is not None else get_user_config_file(
            "tools", "p4_asset_diff.json"
        )
        self._data: Dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        try:
            if self._path.is_file():
                payload = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    self._data = payload
                    return
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        self._data = {}

    def value(self, key, default=""):
        return self._data.get(key, default)

    def setValue(self, key, value):
        self._data[key] = value

    def remove(self, key):
        self._data.pop(key, None)

    def sync(self):
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass


_STATUS_KEYS = {
    "changed": "p4_asset_diff_status_changed",
    "unchanged": "p4_asset_diff_status_unchanged",
    "error": "p4_asset_diff_status_error",
    "truncated": "p4_asset_diff_status_truncated",
}
_CHANGE_KEYS = {
    "added": "p4_asset_diff_change_added",
    "removed": "p4_asset_diff_change_removed",
    "changed": "p4_asset_diff_change_changed",
    "type_changed": "p4_asset_diff_change_type_changed",
}
_WWISE_CLASS_LABELS = {
    "CAkState": "State",
    "CAkEvent": "Event",
    "CAkAction": "Action",
    "CAkSound": "Sound",
    "CAkActorMixer": "Actor Mixer",
    "CAkRanSeqCntr": "Random / Sequence Container",
    "CAkSwitchCntr": "Switch Container",
    "CAkLayerCntr": "Blend Container",
    "CAkBus": "Bus",
    "CAkAuxBus": "Aux Bus",
    "CAkAttenuation": "Attenuation",
    "CAkDialogueEvent": "Dialogue Event",
    "CAkMusicTrack": "Music Track",
    "CAkMusicSegment": "Music Segment",
    "CAkMusicSwitchCntr": "Music Switch Container",
    "CAkMusicRanSeqCntr": "Music Random / Sequence Container",
    "CAkFxShareSet": "Effect ShareSet",
    "CAkFxCustom": "Custom Effect",
    "CAkAudioDevice": "Audio Device",
    "CAkLFOModulator": "LFO Modulator",
    "CAkEnvelopeModulator": "Envelope Modulator",
    "CAkTimeModulator": "Time Modulator",
    "CAkFeedbackBus": "Feedback Bus",
    "CAkFeedbackNode": "Feedback Node",
}
_COMMON_PROPERTY_KEYS = {
    "volume": "p4_asset_diff_property_volume",
    "pitch": "p4_asset_diff_property_pitch",
    "lowpass": "p4_asset_diff_property_lowpass",
    "lpf": "p4_asset_diff_property_lowpass",
    "highpass": "p4_asset_diff_property_highpass",
    "hpf": "p4_asset_diff_property_highpass",
    "priority": "p4_asset_diff_property_priority",
    "prioritydistanceoffset": "p4_asset_diff_property_priority_distance",
    "bpriorityapplydistfactor": "p4_asset_diff_property_priority_distance_enabled",
    "directparentid": "p4_asset_diff_property_parent",
    "ulchildid": "p4_asset_diff_property_child",
    "ulnumchilds": "p4_asset_diff_property_child_count",
    "objectcount": "p4_asset_diff_property_object_count",
    "mediacount": "p4_asset_diff_property_media_count",
    "actionid": "p4_asset_diff_property_action_id",
    "ulactionid": "p4_asset_diff_property_action_id",
    "sourceid": "p4_asset_diff_property_source_id",
    "pluginid": "p4_asset_diff_property_plugin_id",
    "min": "p4_asset_diff_property_range_min",
    "max": "p4_asset_diff_property_range_max",
    "pid": "p4_asset_diff_property_id",
    "bpriorityoverrideparent": "p4_asset_diff_property_priority_override_parent",
    "streamtype": "p4_asset_diff_property_stream_type",
    "uinmemorymediasize": "p4_asset_diff_property_in_memory_media_size",
    "usourcebits": "p4_asset_diff_property_source_flags",
    "overridebusid": "p4_asset_diff_property_override_bus_id",
    "uattenuationid": "p4_asset_diff_property_attenuation_id",
    "attenuationid": "p4_asset_diff_property_attenuation_id",
    "ulstategroupid": "p4_asset_diff_property_state_group_id",
    "defaulttransitiontime": "p4_asset_diff_property_default_transition_time",
    "statefrom": "p4_asset_diff_property_state_from",
    "stateto": "p4_asset_diff_property_state_to",
    "transitiontime": "p4_asset_diff_property_transition_time",
    "switchgroupid": "p4_asset_diff_property_switch_group_id",
    "rtpcid": "p4_asset_diff_property_game_parameter_id",
    "rtpc_id": "p4_asset_diff_property_game_parameter_id",
    "rtpctype": "p4_asset_diff_property_game_parameter_type",
    "fvalue": "p4_asset_diff_property_default_value",
    "ramptype": "p4_asset_diff_property_ramp_type",
    "frampup": "p4_asset_diff_property_ramp_up",
    "frampdown": "p4_asset_diff_property_ramp_down",
    "from": "p4_asset_diff_property_curve_from",
    "to": "p4_asset_diff_property_curve_to",
    "interp": "p4_asset_diff_property_curve_interpolation",
}
_TECHNICAL_FIELDS = {
    "rawbodysize", "rawsize", "rawbodysha256", "bodysha256", "datasha256",
    "sha256", "typecode", "kind", "class", "hircparser", "ulid",
    "cprops", "bankhash",
}
_WWISE_LOOKUP_TYPE_BY_CLASS = {
    "CAkState": "State",
    "CAkSound": "Sound",
    "CAkAction": "Action",
    "CAkEvent": "Event",
    "CAkRanSeqCntr": "RandomSequenceContainer",
    "CAkSwitchCntr": "SwitchContainer",
    "CAkActorMixer": "ActorMixer",
    "CAkBus": "Bus",
    "CAkLayerCntr": "BlendContainer",
    "CAkMusicSegment": "MusicSegment",
    "CAkMusicTrack": "MusicTrack",
    "CAkMusicSwitchCntr": "MusicSwitchContainer",
    "CAkMusicRanSeqCntr": "MusicRandomSequenceContainer",
    "CAkAttenuation": "Attenuation",
    "CAkDialogueEvent": "DialogueEvent",
    "CAkFxShareSet": "EffectShareSet",
    "CAkFxCustom": "Effect",
    "CAkAuxBus": "AuxBus",
    "CAkLFO": "LFO",
    "CAkLFOModulator": "LFO",
    "CAkEnvelope": "Envelope",
    "CAkEnvelopeModulator": "Envelope",
    "CAkTime": "Time",
    "CAkTimeModulator": "Time",
    "CAkAudioDevice": "AudioDevice",
    "CAkFeedbackBus": "FeedbackBus",
    "CAkFeedbackNode": "FeedbackNode",
}


def _hirc_class(type_code: str, bank_version: int) -> str:
    return hirc_class_name(int(type_code), bank_version)


def _expected_wwise_identity(object_path: Any, bank_version: int = 0) -> tuple[Optional[int], Set[str]]:
    text = str(object_path or "").strip()
    match = re.match(r"^Bank:([^:]+):(0x[0-9A-Fa-f]{1,8})(?![0-9a-fA-F])", text)
    if match:
        short_id = int(match.group(2), 16)
        expected = _WWISE_LOOKUP_TYPE_BY_CLASS.get(match.group(1))
        if not expected and match.group(1).startswith("CAkAction"):
            expected = "Action"
        return short_id, {expected} if expected else set()
    match = re.match(r"^HIRC:Type(\d+):(0x[0-9A-Fa-f]{1,8})(?![0-9a-fA-F])", text)
    if match:
        short_id = int(match.group(2), 16)
        expected = _WWISE_LOOKUP_TYPE_BY_CLASS.get(_hirc_class(match.group(1), bank_version))
        return short_id, {expected} if expected else set()
    match = re.match(r"^Media:(0x[0-9A-Fa-f]{1,8})$", text)
    if match:
        return int(match.group(1), 16), {"AudioFileSource"}
    match = re.match(
        r"^STMG:(GameParameter|StateGroup|SwitchGroup|AcousticTexture):(0x[0-9A-Fa-f]{1,8})(?![0-9a-fA-F])", text
    )
    if match:
        return int(match.group(2), 16), {match.group(1)}
    return None, set()


def _asset_name(asset: Any) -> str:
    text = str(asset or "").replace("\\", "/")
    parts = [part for part in text.split("/") if part]
    if len(parts) >= 2:
        return f"{parts[-2]} / {parts[-1]}"
    return parts[-1] if parts else text


def _readable_object(raw_object: Any, translate=lambda key: key, bank_version: int = 0) -> str:
    text = str(raw_object or "").strip()
    match = re.match(r"^Bank:([^:]+):(0x[0-9A-Fa-f]+|unknown)(.*)$", text)
    if match:
        class_name, object_id, suffix = match.groups()
        label = _WWISE_CLASS_LABELS.get(class_name)
        if not label:
            label = re.sub(r"^CAk", "", class_name)
            label = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", label) or class_name
        duplicate = " · duplicate" + suffix.rsplit("duplicate", 1)[-1] if "duplicate" in suffix else ""
        return f"{label} · {object_id}{duplicate}"
    match = re.match(r"^HIRC:Type(\d+):(0x[0-9A-Fa-f]+)(.*)$", text)
    if match:
        type_code, object_id, suffix = match.groups()
        label = _WWISE_CLASS_LABELS.get(_hirc_class(type_code, bank_version), f"HIRC Type {type_code}")
        duplicate = " · duplicate" + suffix.rsplit("duplicate", 1)[-1] if "duplicate" in suffix else ""
        return f"{label} · {object_id}{duplicate}"
    match = re.match(r"^Media:(0x[0-9A-Fa-f]+)", text)
    if match:
        return translate("p4_asset_diff_object_media", match.group(1))
    if text == "STMG:GlobalSettings":
        return translate("p4_asset_diff_object_global_settings")
    match = re.match(r"^STMG:StateGroup:([^:]+)", text)
    if match:
        return translate("p4_asset_diff_object_state_group", match.group(1))
    match = re.match(r"^STMG:StateTransition:([^:]+):([^:]+):([^:]+)", text)
    if match:
        return translate(
            "p4_asset_diff_object_state_transition",
            match.group(1), match.group(2), match.group(3),
        )
    match = re.match(r"^STMG:SwitchGroup:([^:]+)", text)
    if match:
        return translate("p4_asset_diff_object_switch_group", match.group(1))
    match = re.match(r"^STMG:SwitchPoint:([^:]+):([^:]+)", text)
    if match:
        return translate("p4_asset_diff_object_switch_point", match.group(1), match.group(2))
    match = re.match(r"^STMG:GameParameter:([^:]+)", text)
    if match:
        return translate("p4_asset_diff_object_game_parameter", match.group(1))
    match = re.match(r"^STMG:AcousticTexture:([^:]+)", text)
    if match:
        return translate("p4_asset_diff_object_acoustic_texture", match.group(1))
    if text == "ENVS:Attenuation":
        return "ENVS · Attenuation"
    match = re.match(r"^ENVS:([^:]+):([^:]+)$", text)
    if match:
        return f"ENVS · {match.group(1)} / {match.group(2)}"
    match = re.match(r"^STID:Bank:(0x[0-9A-Fa-f]+)(.*)$", text)
    if match:
        return f"STID Bank · {match.group(1)}"
    if text == "PLAT:CustomPlatform":
        return "Platform (PLAT)"
    match = re.match(r"^INIT:Plugin:(0x[0-9A-Fa-f]+)(.*)$", text)
    if match:
        return f"Plugin (INIT) · {match.group(1)}"
    match = re.match(r"^Chunk:([^:]+):(\d+)", text)
    if match:
        return translate("p4_asset_diff_object_chunk", match.group(1))
    return text or translate("p4_asset_diff_object_resource")


def _property_code(raw_path: Any) -> str:
    text = str(raw_path or "").strip()
    text = re.sub(r"^Exports\[[^\]]*\]\.?(?:Properties\.)?", "", text)
    text = re.sub(r"^Properties\.", "", text)
    if not text or text == "$" or re.fullmatch(r"Exports\[[^\]]*\]", text):
        return "__object__"
    text = re.sub(r"AkPropBundle<(?:[^<>]|<[^<>]*>)+>\.", "", text)
    text = re.sub(r"AkPropBundle\[\d+\]\.{0,1}", "", text)
    for wrapper in (
        "EventInitialValues.", "SoundInitialValues.", "ActorMixerInitialValues.",
        "NodeBaseParams.", "NodeInitialParams.", "pProps.",
    ):
        text = text.replace(wrapper, "")
    return text.rsplit(".", 1)[-1].split("#", 1)[0].casefold()


def _strip_property_path(raw_path: Any, translate=lambda key: key) -> str:
    text = str(raw_path or "").strip()
    text = re.sub(r"^Exports\[[^\]]*\]\.?(?:Properties\.)?", "", text)
    text = re.sub(r"^Properties\.", "", text)
    if not text or text == "$" or re.fullmatch(r"Exports\[[^\]]*\]", text):
        return translate("p4_asset_diff_property_whole_object")
    text = re.sub(r"AkPropBundle<(?:[^<>]|<[^<>]*>)+>\.", "", text)
    text = re.sub(r"AkPropBundle\[\d+\]\.{0,1}", "", text)
    for wrapper in (
        "EventInitialValues.", "SoundInitialValues.", "ActorMixerInitialValues.",
        "NodeBaseParams.", "NodeInitialParams.", "pProps.",
    ):
        text = text.replace(wrapper, "")
    final_name = text.rsplit(".", 1)[-1].split("#", 1)[0]
    common_key = _COMMON_PROPERTY_KEYS.get(final_name.casefold())
    if common_key:
        common = translate(common_key)
        prefix = text.rsplit(".", 1)[0] if "." in text else ""
        return f"{prefix} / {common}" if prefix else common
    if final_name.casefold() in {"rawbodysha256", "bodysha256"}:
        return translate("p4_asset_diff_property_raw_content")
    if final_name.casefold() == "datasha256":
        return translate("p4_asset_diff_property_media_content")
    if final_name.casefold() == "sha256":
        return translate("p4_asset_diff_property_chunk_content")
    return text.replace(".", " / ")


def _is_technical_row(row: Dict[str, Any]) -> bool:
    path = str(row.get("property_path") or "")
    final_name = path.rsplit(".", 1)[-1].split("#", 1)[0].casefold()
    if final_name == "bybitvector":
        # Native flags carry labels (including unknown bits). Only raw bytes
        # need a separate explanation before they can appear in normal view.
        return not any(" | " in str(row.get(key) or "") for key in ("base_value", "local_value"))
    if final_name in _TECHNICAL_FIELDS or final_name.endswith("sha256"):
        return True
    if path.startswith("Header.BKHD:") and final_name in {"size", "sha256"}:
        return True
    # A fallback HIRC Size is only its encoded body length, not a Wwise
    # authoring property. Keep it available in technical details without
    # presenting mass serialization shifts as user-facing modifications.
    return bool(
        re.match(r"^Exports\[HIRC:Type\d+:0x[0-9A-Fa-f]+[^\]]*\]\.Size$", path)
    )


def _readable_value(value: Any, *, technical: bool = False, translate=lambda key: key) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    if technical and re.fullmatch(r"[0-9a-fA-F]{24,}", text):
        return translate("p4_asset_diff_value_fingerprint_changed")
    if " | " in text:
        raw, display = text.split(" | ", 1)
        bracket = re.search(r"\[([^\[\]]+)\]\s*$", display)
        if bracket:
            label = bracket.group(1).strip()
            if label.casefold() in {"db", "ms", "hz", "percent"}:
                return f"{raw} {label}"
            return f"{label} ({raw})"
        return display
    if len(text) > 64:
        return f"{text[:36]}…{text[-12:]}"
    return text


def _readable_id_value(value: str, property_label: str) -> str:
    if "ID" not in property_label.upper() or not re.fullmatch(r"\d+", value or ""):
        return value
    number = int(value)
    return f"0x{number:08X} ({number})"


def _extract_wwise_id(value: Any) -> Optional[int]:
    return extract_wwise_id(value)


def _reference_types_for_property(raw_path: Any) -> Optional[Set[str]]:
    return reference_types_for_property(raw_path)


def _object_type_name(object_display: Any) -> str:
    text = str(object_display or "").strip()
    return text.split("·", 1)[0].strip() or "对象"


def _object_id_name(object_display: Any) -> str:
    text = str(object_display or "").strip()
    match = re.search(r"0x[0-9A-Fa-f]{8}", text, re.IGNORECASE)
    return match.group(0).upper() if match else ""


def _friendly_wwise_type(raw_type: Any) -> str:
    text = str(raw_type or "").strip()
    known = {
        "ActorMixer": "Actor Mixer",
        "RandomSequenceContainer": "Random / Sequence Container",
        "SwitchContainer": "Switch Container",
        "BlendContainer": "Blend Container",
        "AuxBus": "Aux Bus",
        "MusicTrack": "Music Track",
        "MusicSegment": "Music Segment",
    }
    return known.get(text, re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text) or "Object")


def _build_object_index(
    rows: List[Dict[str, Any]],
    resolved: Optional[Dict[int, WwiseObjectInfo]] = None,
) -> Dict[str, Dict[int, str]]:
    indexes: Dict[str, Dict[int, str]] = {}
    for row in rows:
        asset = str(row.get("asset") or "")
        if not asset.lower().endswith(".bnk"):
            continue
        index = indexes.setdefault(asset, {})
        object_display = str(row.get("object_display") or "")
        object_id = _extract_wwise_id(_object_id_name(object_display))
        if object_id is not None:
            index[object_id] = _object_type_name(object_display)
        if resolved and _reference_types_for_property(
            row.get("property_path") or row.get("property_code")
        ) is not None:
            for value_key in ("base_display", "local_display"):
                referenced_id = _extract_wwise_id(row.get(value_key))
                info = resolved.get(referenced_id) if referenced_id is not None else None
                if not info:
                    continue
                label = _friendly_wwise_type(info.object_type)
                if info.name:
                    label += f" ‘{info.name}’"
                index[referenced_id] = label
    if resolved:
        for index in indexes.values():
            for short_id, info in resolved.items():
                if short_id not in index:
                    continue
                label = _friendly_wwise_type(info.object_type)
                if info.name:
                    label += f" ‘{info.name}’"
                index[short_id] = label
    return indexes


def _resolve_object_value(
    value: Any,
    object_index: Dict[int, str],
    translate=lambda key: key,
) -> str:
    object_id = _extract_wwise_id(value)
    if object_id is None:
        return str(value or "—")
    label = object_index.get(object_id, translate("p4_asset_diff_object_generic"))
    return f"{label} {object_id:08X}"


def _normal_object_display(
    value: Any,
    removed_ids: Set[int],
    translate=lambda key: key,
) -> str:
    text = str(value or "").strip()
    object_id = _extract_wwise_id(_object_id_name(text))
    if object_id is None:
        return text
    label = re.sub(
        r"\s*·\s*0x[0-9A-Fa-f]{1,8}(?=\s|$)",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    if "‘" in label or object_id in removed_ids:
        return label
    return translate("p4_asset_diff_unresolved_object", label)


def _normal_object_value(
    value: Any,
    object_index: Dict[int, str],
    removed_ids: Set[int],
    translate=lambda key: key,
) -> str:
    text = str(value or "").strip()
    object_id = _extract_wwise_id(text)
    if object_id is None:
        trailing_id = re.search(
            r"(?:^|\s)(?:0x)?([0-9A-Fa-f]{8})(?:\s*\(\d+\))?\s*$",
            text,
            re.IGNORECASE,
        )
        object_id = int(trailing_id.group(1), 16) if trailing_id else None
    if object_id is None:
        return text or "—"
    if object_id == 0:
        return translate("p4_asset_diff_no_object_reference")
    label = object_index.get(object_id, translate("p4_asset_diff_object_generic"))
    if object_id in removed_ids:
        return translate("p4_asset_diff_deleted_object", label)
    if "‘" not in label:
        return translate("p4_asset_diff_unresolved_object", label)
    return label


def _format_change_sentence(
    row: Dict[str, Any],
    object_index: Dict[int, str],
    translate,
) -> str:
    object_name = str(row.get("object_display") or "对象")
    property_name = str(row.get("property_display") or "")
    property_code = str(row.get("property_code") or "")
    change_type = str(row.get("change_type") or "changed")
    semantic_kind = str(row.get("semantic_kind") or "")

    if row.get("stream_modes"):
        modes = [translate("p4_asset_diff_embedded") if mode == "Data" else mode for mode in row["stream_modes"]]
        return translate("p4_asset_diff_sentence_loading_changed", object_name, *modes)
    if semantic_kind == "embedded_media_moved_to_streaming":
        return translate("p4_asset_diff_sentence_media_moved_to_streaming", object_name)
    if semantic_kind == "embedded_media_moved_to_embedded":
        return translate("p4_asset_diff_sentence_media_moved_to_embedded", object_name)
    if semantic_kind == "attenuation_replaced":
        return translate("p4_asset_diff_sentence_attenuation_replaced", object_name)
    if semantic_kind == "attenuation_replacement_detail":
        return translate("p4_asset_diff_sentence_attenuation_replacement_detail", object_name)

    if property_code == "__object__":
        if change_type == "added":
            return translate("p4_asset_diff_sentence_object_added", object_name)
        if change_type == "removed":
            return translate("p4_asset_diff_sentence_object_removed", object_name)
    if property_code == "ulchildid":
        if change_type == "added":
            return translate("p4_asset_diff_sentence_child_added", object_name)
        if change_type == "removed":
            return translate("p4_asset_diff_sentence_child_removed", object_name)
    if property_code == "directparentid":
        return translate("p4_asset_diff_sentence_parent_changed", object_name)
    if property_code == "ulnumchilds":
        return translate("p4_asset_diff_sentence_child_count", object_name)
    if change_type == "added":
        return translate("p4_asset_diff_sentence_parameter_added", object_name, property_name)
    if change_type == "removed":
        return translate("p4_asset_diff_sentence_parameter_removed", object_name, property_name)
    return translate("p4_asset_diff_sentence_parameter_changed", object_name, property_name)


def _leading_int(value: Any) -> Optional[int]:
    match = re.match(r"^\s*(-?\d+)", str(value))
    return int(match.group(1)) if match else None


def _stream_mode(value, version):
    # Each bank's decoder has already resolved its own layout (1/2 swapped after v89).
    # Legacy rows may carry only the wire code.
    label = re.search(r"\[(Data|Streaming|PrefetchStreaming)\]$", str(value))
    return label[1] if label else stream_type_table(version or 145).get(_leading_int(value))


def _semantic_name(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    return os.path.splitext(text.rsplit("/", 1)[-1])[0].casefold()


def _annotate_semantic_bnk_changes(rows: List[Dict[str, Any]]) -> None:
    """Collapse structural BNK side effects into conservative user actions."""
    rows_by_asset: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        asset = str(row.get("asset") or "")
        if asset.casefold().endswith(".bnk"):
            rows_by_asset.setdefault(asset, []).append(row)

    for asset_rows in rows_by_asset.values():
        streaming_rows: Dict[str, Dict[str, Any]] = {}
        for row in asset_rows:
            if _property_code(row.get("property_path")) != "streamtype":
                continue
            object_path = str(row.get("object_path") or "")
            version = row_bank_version(row)
            old_mode = _stream_mode(row.get("base_value"), version)
            new_mode = _stream_mode(row.get("local_value"), version)
            if not old_mode or not new_mode:
                continue
            if old_mode == new_mode:
                row["force_technical"] = True
                continue
            row["stream_modes"] = (old_mode, new_mode)
            # A prefetch can still have an embedded prefix. Preserve its media rows.
            if "PrefetchStreaming" in row["stream_modes"]:
                continue
            row["semantic_kind"] = (
                "streaming_enabled" if new_mode == "Streaming" else "streaming_disabled"
            )
            streaming_rows[object_path] = row

        if streaming_rows:
            by_owner, by_name = {}, {}
            for stream in streaming_rows.values():
                owner = str(stream.get("wwise_guid") or "").casefold()
                if owner:
                    by_owner.setdefault(owner, []).append(stream)
                name = _semantic_name(stream.get("wwise_name"))
                if name:
                    by_name.setdefault(name, []).append(stream)
            # Older rows lacked media provenance. Keep their original grouping only
            # when the same Sound's in-memory size also changed in the right direction.
            size_changes = set()
            for detail in asset_rows:
                path = detail.get("object_path")
                if path not in streaming_rows or _property_code(detail.get("property_path")) != "uinmemorymediasize":
                    continue
                before, after = _leading_int(detail.get("base_value")), _leading_int(detail.get("local_value"))
                if before is None or after is None or before == after:
                    continue
                if (before > after) == (streaming_rows[path]["semantic_kind"] == "streaming_enabled"):
                    size_changes.add(path)
            for row in asset_rows:
                object_path = str(row.get("object_path") or "")
                property_code = _property_code(row.get("property_path"))
                if (
                    object_path in streaming_rows
                    and property_code in {"uinmemorymediasize", "usourcebits"}
                ):
                    row["force_technical"] = True
                    continue
                media_match = re.match(
                    r"^Media:0x[0-9A-Fa-f]{1,8}$", object_path
                )
                if not media_match or property_code != "__object__":
                    continue
                owner = str(row.get("media_owner_guid") or "").casefold()
                if owner:
                    if (row.get("media_status") != "matched" or row.get("media_side") != "local"
                            or row.get("media_storage") != "embedded"):
                        continue
                    matches = by_owner.get(owner, [])
                elif not any(key in row for key in ("media_status", "media_side", "wwise_resolution_source")):
                    matches = by_name.get(_semantic_name(row.get("wwise_name")), [])
                else:
                    continue
                if len(matches) != 1:
                    continue
                matched_stream = matches[0]
                if not owner and (
                    matched_stream.get("wwise_guid") or matched_stream["object_path"] not in size_changes
                ):
                    continue
                expected_change = (
                    "removed"
                    if matched_stream.get("semantic_kind") == "streaming_enabled"
                    else "added"
                )
                if row.get("change_type") != expected_change:
                    continue
                row["force_technical"] = True
                row["semantic_kind"] = (
                    "embedded_media_moved_to_streaming"
                    if expected_change == "removed"
                    else "embedded_media_moved_to_embedded"
                )

        attenuation_changes = [
            row for row in asset_rows
            if _property_code(row.get("property_path")) == "uattenuationid"
            and _extract_wwise_id(row.get("base_value"))
            != _extract_wwise_id(row.get("local_value"))
        ]
        for change_row in attenuation_changes:
            old_id = _extract_wwise_id(change_row.get("base_value"))
            new_id = _extract_wwise_id(change_row.get("local_value"))
            change_row["semantic_kind"] = "attenuation_replaced"
            for row in asset_rows:
                object_id, expected_types = _expected_wwise_identity(
                    row.get("object_path"),
                    bank_version=row_bank_version(row),
                )
                if "Attenuation" not in expected_types:
                    continue
                is_old = object_id == old_id and row.get("change_type") == "removed"
                is_new = object_id == new_id and row.get("change_type") == "added"
                if is_old or is_new:
                    row["force_technical"] = True
                    row["semantic_kind"] = "attenuation_replacement_detail"


def _deduplicate_display_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep one directly locatable row for each identical rendered BNK change."""
    deduplicated: List[Dict[str, Any]] = []
    seen: Dict[Tuple[str, str, str, str, str, str, bool], Dict[str, Any]] = {}
    for row in rows:
        if (
            not str(row.get("asset") or "").casefold().endswith(".bnk")
            or row.get("status_code") != "changed"
        ):
            deduplicated.append(row)
            continue
        key = (
            str(row.get("asset") or ""),
            str(row.get("object_path") or row.get("object_display") or ""),
            str(row.get("property_path") or row.get("property_display") or ""),
            str(row.get("change_type") or ""),
            str(row.get("base_value") or row.get("base_display") or ""),
            str(row.get("local_value") or row.get("local_display") or ""),
            bool(row.get("technical")),
        )
        previous = seen.get(key)
        if previous is None:
            seen[key] = row
            deduplicated.append(row)
            continue
        # Preserve the row that carries the strongest Wwise locate metadata.
        source_rank = {"": 0, "soundbanks_info": 1, "wwu": 2, "wwu_connected": 3, "waapi": 4}
        previous_source = str(previous.get("wwise_resolution_source") or "")
        row_source = str(row.get("wwise_resolution_source") or "")
        should_upgrade = (
            source_rank.get(row_source, 0) > source_rank.get(previous_source, 0)
            or not previous.get("wwise_guid") and row.get("wwise_guid")
        )
        if should_upgrade:
            previous["wwise_resolution_source"] = row_source
            for field in (
                "wwise_short_id", "wwise_guid", "wwise_type", "wwise_path",
                "wwise_file_path", "wwise_name",
            ):
                value = row.get(field)
                if value not in (None, ""):
                    previous[field] = value
    return deduplicated


@register_tool(
    tool_id="p4_asset_diff",
    display_name="tool.p4_asset_diff.name",
    description="tool.p4_asset_diff.desc",
    help_key="tool.p4_asset_diff.help",
    category="find_test",
    order=307,
    icon="resources/icons/git-compare.svg",
    icon_theme_aware=True,
    translations={},
)
class P4AssetDiffTool(BaseTool):
    _auto_fix_excluded = True
    _requires_wwise = False
    _prefers_wwise = True
    _cli_supported = True
    _cli_mode = "native"
    _cli_contract_version = "1.0"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_mutates_project = False
    _cli_can_export = True
    _gui_uses_run = True
    _gui_renders_result = False
    _diff_columns = (
        "asset", "action", "baseline", "object_path", "property_path", "change_type",
        "base_value", "local_value", "status_code", "detail", "wwise_name", "wwise_path",
        "media_side", "media_id", "media_platform", "media_language", "media_storage", "media_status",
        "media_reason", "media_wwu_reason", "media_manifest", "media_evidence", "wwise_resolution_source",
        "base_rev", "target_rev", "wwise_short_id", "wwise_type", "wwise_guid",
        "wwise_status", "wwise_projects", "wwise_evidence", "explanation", "explanation_details", "revision",
    )

    def get_cli_capabilities(self) -> dict:
        capabilities = super().get_cli_capabilities()
        capabilities.update(requires_vcs=True, prefers_wwise=False)
        return capabilities

    def get_cli_write_recipe(self) -> str:
        return "Authorize read-only working-copy status and revision queries with --allow-vcs --yes."

    def get_cli_usage_example(self) -> dict:
        return {"tool_params": {"mode": "scan", "vcs": "auto", "baseline": "head"}}

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"].pop("target", None)
        schema["properties"]["output"]["properties"] = {
            "export_csv": {"type": "boolean", "default": False, "description": "Write diff rows to a CSV artifact."},
        }
        schema["properties"]["tool_params"] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "mode": {"type": "string", "enum": ["scan", "history"], "default": "scan"},
                "history_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_BANK_HISTORY,
                    "description": f"Newest direct revisions in history mode. Defaults to {DEFAULT_BANK_HISTORY}.",
                },
                "compare_mode": {"type": "string", "enum": ["workspace", "revisions"], "default": "workspace"},
                "depot_file": {"type": "string", "description": "Single literal P4 depot .bnk path for revisions."},
                "manifest_depot_file": {
                    "type": "string",
                    "description": "Optional same-tier SoundbanksInfo.xml depot path, read as of each Bank change.",
                },
                "base_rev": {"type": "integer", "minimum": 1, "maximum": 2147483647},
                "target_rev": {"type": "integer", "minimum": 1, "maximum": 2147483647},
                "vcs": {"type": "string", "enum": ["auto", "p4", "svn", "git"], "default": "auto"},
                "baseline": {
                    "type": "string",
                    "enum": ["head", "have"],
                    "default": "head",
                    "description": (
                        "Compare with repository head or the checked-out revision. Git uses the local upstream ref"
                        " for head, falling back to HEAD."
                    ),
                },
                "p4_workspace": {
                    "type": "string",
                    "description": (
                        "Existing absolute working-copy directory for any backend. Defaults to the current directory"
                        " or the explicit P4 client root."
                    ),
                },
                "p4_port": {"type": "string", "description": "Explicit P4 server, paired with p4_client."},
                "p4_client": {"type": "string", "description": "Explicit P4 workspace name, paired with p4_port."},
                "wwise_projects": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 4,
                    "description": (
                        "Explicit .wproj candidates for workspace object IDs. "
                        "Mutually exclusive with wwise_project and soundbanks_root."
                    ),
                },
                "wwise_project": {
                    "type": "string",
                    "description": "Optional local .wproj used to resolve Wwise object identities.",
                },
                "soundbanks_root": {
                    "type": "string",
                    "description": (
                        "Optional generated root with <platform>/SoundbanksInfo.xml for relocated Banks. Requires"
                        " wwise_project."
                    ),
                },
                "technical": {
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Include structural fields and content fingerprints. Set false for the panel's normal view."
                    ),
                },
            },
        }
        return schema

    def __init__(self):
        super().__init__()
        self._param_widget: Optional[Any] = None
        self._execution_params: Dict[str, Any] = {}
        self._restored_params: Dict[str, Any] = {}
        self._results_sink = None
        self._history_sink = None
        self._status_sink = None
        self._last_rows: List[Dict[str, Any]] = []
        self._last_revision_request = None
        self._last_message = ""
        self._locate_lock = threading.Lock()
        self._wwise_project_lock = threading.Lock()
        self._auto_wwise_project_path = ""
        self._auto_wwise_project_checked = False

    @staticmethod
    def _project_settings() -> _JsonSettings:
        return _JsonSettings()

    @staticmethod
    def _is_unreliable_remembered_path(path_text: str) -> bool:
        import os
        text = str(path_text or "").strip()
        if not text:
            return False
        lowered = text.casefold()
        for marker in (
            "\\appdata\\local\\temp\\",
            "/appdata/local/temp/",
            "pytest-of-",
            "test_environment_",
        ):
            if marker in lowered:
                return True
        if not os.environ.get("WATT_TOOL32_TESTS", ""):
            return False
        try:
            from pathlib import Path
            from os.path import basename

            path = Path(text)
            parents = list(path.parents)
            parent_names = [basename(str(p)).casefold() for p in parents]
        except OSError:
            return False
        for name in parent_names:
            if name.startswith("pytest-"):
                return True
        return False

    def _load_remembered_wwise_project(self) -> str:
        settings = self._project_settings()
        remembered = str(settings.value("tool32/wwise_project", "") or "").strip()
        if remembered and self._is_unreliable_remembered_path(remembered):
            settings.remove("tool32/wwise_project")
            settings.sync()
            return ""
        resolved = usable_project_path(remembered)
        if remembered and not resolved:
            settings.remove("tool32/wwise_project")
            settings.sync()
        return resolved

    def _remember_wwise_project(self, project_path: str) -> None:
        resolved = usable_project_path(project_path)
        if not resolved:
            return
        if self._is_unreliable_remembered_path(resolved):
            return
        settings = self._project_settings()
        settings.setValue("tool32/wwise_project", resolved)
        settings.sync()

    def _resolve_auto_wwise_project_once(self) -> str:
        with self._wwise_project_lock:
            if self._auto_wwise_project_checked and self._auto_wwise_project_path:
                still_valid = usable_project_path(self._auto_wwise_project_path)
                if not still_valid:
                    self._auto_wwise_project_path = ""
                    self._auto_wwise_project_checked = False
            if not self._auto_wwise_project_checked:
                self._auto_wwise_project_path = (
                    resolve_running_wwise_project()
                    or self._load_remembered_wwise_project()
                )
                if self._auto_wwise_project_path:
                    self._remember_wwise_project(self._auto_wwise_project_path)
                self._auto_wwise_project_checked = True
            return self._auto_wwise_project_path

    @staticmethod
    def _load_tool27_p4_workspace() -> str:
        """Return Tool27's last explicitly saved Content root when it is safe."""
        try:
            tool27_source = (
                Path(__file__).resolve().parents[1]
                / "tool27_ue_audio_bridge"
                / "tool.py"
            )
            path = get_data_dir(
                str(tool27_source), "tool27_ue_audio_bridge"
            ) / "last_used.json"
            if (
                not path.is_file()
                or path.is_symlink()
                or path.stat().st_size > 64 * 1024
            ):
                return ""
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return ""
            raw = str(payload.get("p4_content_root") or "")
            try:
                return validate_p4_workspace_directory(raw)
            except (OSError, P4AssetDiffError):
                return existing_workspace_directory(raw)
        except (OSError, ValueError, P4AssetDiffError, json.JSONDecodeError):
            return ""

    @staticmethod
    def _detect_p4_connection(workspace_directory: str) -> tuple[str, str]:
        """Resolve one verified P4V binding; never fall back to bare CLI state."""
        try:
            p4v_candidates = iter_active_p4v_connections()
            if p4v_candidates:
                return discover_p4v_binding_for_workspace(workspace_directory)
            return discover_p4_binding_for_workspace(workspace_directory)
        except ScanCancelled:
            raise
        except P4AssetDiffError:
            return "", ""

    def _refresh_p4_connection(self) -> None:
        """Update display-only automatic values without blocking the GUI on P4 I/O."""
        if not self._param_widget:
            return
        refresh = getattr(self._param_widget, "refresh_p4v_connection", None)
        if callable(refresh):
            refresh(detect_active_p4v_connection())

    def _resolve_p4_for_execution(self, params: Dict[str, Any], *, interactive: bool = True):
        workspace = str(params.get("p4_workspace") or "").strip()
        port = str(params.get("p4_port") or "").strip()
        client_name = str(params.get("p4_client") or "").strip()
        if not port and not client_name:
            if not workspace:
                raise P4AssetDiffError(
                    "P4 workspace directory is required when the P4 server and client are unknown"
                )
            if interactive:
                port, client_name = self._detect_p4_connection(workspace)
            else:
                info = self._p4_info_from_directory(workspace)
                port = self._port_from_p4_info(info)
                client_name = str(info.get("clientName") or "")
            if not port:
                raise P4AssetDiffError(
                    "P4 workspace binding could not be determined; enter the P4 server and P4 client together"
                )
            params["p4_port"] = port
            params["p4_client"] = client_name
        p4, info = auto_detect_p4_client(
            timeout=30,
            is_cancelled=self.is_cancelled,
            workspace_directory=workspace,
            port=port,
            client_name=client_name,
        )
        mapping_anchor = workspace or validate_p4_workspace_directory(
            str(info.get("clientRoot") or "")
        )
        p4.where_workspace_root(mapping_anchor)
        return p4, info

    def _resolve_scan_client(self, params: Dict[str, Any], *, interactive: bool = True):
        from watt.core.vcs_revision import (
            P4RevisionBackend,
            RevisionClientAdapter,
            VcsConflictError,
            VcsUnavailableError,
            resolve_scan_backend,
        )

        workspace = str(params.get("p4_workspace") or "").strip()
        forced = self._forced_vcs(params)

        def p4_factory():
            p4, _info = self._resolve_p4_for_execution(params, interactive=interactive)
            return p4

        try:
            backend = resolve_scan_backend(
                workspace_hint=workspace,
                forced=forced,
                p4_factory=p4_factory,
            )
        except (VcsConflictError, VcsUnavailableError) as exc:
            raise P4AssetDiffError(str(exc)) from exc

        if isinstance(backend, P4RevisionBackend):
            client = backend.as_p4_client()
            if client is None:
                raise P4AssetDiffError("Perforce client was not available")
            return client
        return RevisionClientAdapter(backend, baseline=params.get("baseline", "head"))

    @staticmethod
    def _forced_vcs(params: Dict[str, Any]) -> str:
        vcs = str((params or {}).get("vcs") or "").strip().casefold()
        if vcs in {"p4", "svn", "git"}:
            return vcs
        env = (os.environ.get("WATT_ASSET_DIFF_VCS") or "").strip().casefold()
        if env in {"p4", "svn", "git"}:
            return env
        if (params or {}).get("p4_port") or (params or {}).get("p4_client"):
            return "p4"
        return ""

    def has_custom_button_row(self) -> bool:
        return True

    def has_custom_output(self) -> bool:
        return False

    def expands_param_area(self) -> bool:
        return True

    def show_auto_fix(self) -> bool:
        return False

    def should_show_stop_button(self) -> bool:
        return True

    def prepare_execution(self, page=None) -> None:
        widget = self._param_widget
        params_fn = getattr(widget, "params", None) if widget is not None else None
        if widget is not None and callable(params_fn):
            self._refresh_p4_connection()
            edit = getattr(widget, "wwise_project_edit", None)
            text_fn = getattr(edit, "text", None) if edit is not None else None
            if (
                params_fn().get("compare_mode") != "revisions"
                and callable(text_fn)
                and not str(text_fn() or "").strip()
            ):
                refresh_auto = getattr(widget, "refresh_auto_wwise_project", None)
                if callable(refresh_auto):
                    refresh_auto(self._load_remembered_wwise_project())
            self._execution_params = params_fn()
            set_enabled = getattr(widget, "set_execute_enabled", None)
            if callable(set_enabled):
                set_enabled(False)
        else:
            self._execution_params = dict(self._restored_params or self._execution_params)
            remembered_project = self._load_remembered_wwise_project()
            if (remembered_project and self._execution_params.get("compare_mode") != "revisions"
                    and not self._execution_params.get("wwise_project")):
                self._execution_params["wwise_project"] = remembered_project
                self._execution_params["wwise_project_auto"] = "1"

    def get_params_snapshot(self) -> dict:
        widget = self._param_widget
        params_fn = getattr(widget, "params", None) if widget is not None else None
        if not callable(params_fn):
            return dict(self._restored_params)
        snapshot = params_fn()
        auto_connection = getattr(self._param_widget, "_auto_p4v_connection", ("", ""))
        port_edit = getattr(self._param_widget, "p4_port_edit", None)
        client_edit = getattr(self._param_widget, "p4_client_edit", None)
        displayed = (
            port_edit.text().strip() if port_edit is not None else "",
            client_edit.text().strip() if client_edit is not None else "",
        )
        # P4V-derived values must execute now, but must not become stale saved
        # preferences that prevent the next P4V workspace switch from refreshing.
        if all(auto_connection) and displayed == auto_connection:
            snapshot.pop("p4_port", None)
            snapshot.pop("p4_client", None)
        if getattr(self._param_widget, "_auto_wwise_project", ""):
            snapshot.pop("wwise_project", None)
            snapshot.pop("wwise_project_auto", None)
        return snapshot

    def apply_params_snapshot(self, params: dict) -> None:
        allowed = {
            "baseline", "vcs", "p4_workspace", "p4_port", "p4_client",
            "wwise_project", "wwise_projects", "wwise_project_auto", "soundbanks_root",
            "compare_mode", "depot_file", "manifest_depot_file", "base_rev", "target_rev", "history_limit",
            "mode", "technical", "wwise_guid", "bnk_path",
        }
        snapshot = {
            key: str(value or "")
            for key, value in (params or {}).items()
            if key in allowed
        }
        remembered_project = self._load_remembered_wwise_project()
        if remembered_project and snapshot.get("compare_mode") != "revisions" and not snapshot.get("wwise_project"):
            snapshot["wwise_project"] = remembered_project
            snapshot["wwise_project_auto"] = "1"
        self._restored_params = snapshot
        apply = getattr(self._param_widget, "apply_params", None) if self._param_widget else None
        if callable(apply):
            apply(self._restored_params)

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict) or ("tool_params" in params and not isinstance(params["tool_params"], dict)):
            return False, "tool_params must be an object"
        if params.get("target"):
            return False, "Use tool_params.p4_workspace to choose the working copy for p4_asset_diff"
        params = self._extract_tool_params(params)
        if params.get("mode", "scan") not in ("scan", "history"):
            return False, "CLI p4_asset_diff only supports mode=scan or mode=history"
        allowed = self.get_param_schema()["properties"]["tool_params"]["properties"]
        for name, value in params.items():
            if name not in allowed:
                return False, f"Unknown p4_asset_diff parameter: {name}"
            if name == "wwise_projects":
                if not isinstance(value, list):
                    return False, "wwise_projects must be a list of .wproj paths"
                continue
            expected = (
                bool if name == "technical" else int if name in ("base_rev", "target_rev", "history_limit") else str
            )
            if type(value) is not expected:
                return False, f"Invalid type for {name}"
        return self._validate_scan_fields(params)

    def _validate_scan_fields(self, params: Dict[str, Any]) -> tuple[bool, str]:
        comparison = params.get("compare_mode", "workspace")
        error = (
            self._candidate_error(params, comparison)
            or self._comparison_error(params, comparison)
            or self._workspace_error(params)
        )
        if error:
            return False, error
        project_path = str(params.get("wwise_project") or "").strip()
        if project_path and not usable_project_path(project_path):
            return False, "Wwise project must be an existing .wproj file"
        return True, ""

    @staticmethod
    def _candidate_error(params, comparison):
        if "wwise_projects" in params:
            paths = params["wwise_projects"]
            if (comparison != "workspace" or params.get("wwise_project") or params.get("soundbanks_root")
                    or not isinstance(paths, list) or not 1 <= len(paths) <= 4
                    or any(not isinstance(p, str) or not usable_project_path(p) for p in paths)):
                return "Use 1-4 existing workspace project candidates without a single project or manifest root."
        return ""

    def _comparison_error(self, params, comparison):
        history = params.get("mode") == "history"
        if history:
            fields = {"mode", "compare_mode", "vcs", "technical", "depot_file", "history_limit",
                      "p4_workspace", "p4_port", "p4_client"}
            if comparison != "revisions" or set(params) - fields:
                return "History requires compare_mode=revisions and a single Bank without revision selectors"
        elif "history_limit" in params:
            return "history_limit is only available in history mode"
        if params.get("manifest_depot_file") and comparison != "revisions":
            return "manifest_depot_file is only available for P4 revision pairs"
        if comparison == "revisions":
            return self._revision_error(params, history)
        if comparison != "workspace" or any(
            params.get(key) is not None for key in ("depot_file", "base_rev", "target_rev")
        ):
            return "Set compare_mode=revisions for an explicit revision pair"
        return ""

    @staticmethod
    def _revision_error(params, history):
        if params.get("vcs") != "p4":
            return "Revision pairs require vcs=p4"
        if params.get("soundbanks_root") or params.get("wwise_project"):
            return "Current project and manifest paths cannot identify historical revisions"
        try:
            if history:
                validate_bank_history(params.get("depot_file"), params.get("history_limit", DEFAULT_BANK_HISTORY))
            else:
                validate_bank_revision_pair(
                    params.get("depot_file"), params.get("base_rev"), params.get("target_rev")
                )
                if params.get("manifest_depot_file"):
                    history_platform(params["depot_file"], params["manifest_depot_file"])
        except P4AssetDiffError as exc:
            return str(exc).strip() or "Invalid revision settings"
        return ""

    def _workspace_error(self, params):
        manifest_root = str(params.get("soundbanks_root") or "").strip()
        if manifest_root and (not Path(manifest_root).is_dir() or not params.get("wwise_project")):
            return "soundbanks_root requires an existing directory and wwise_project"
        if str(params.get("baseline") or "head") not in {"head", "have"}:
            return "Invalid baseline"
        vcs = str(params.get("vcs") or "auto").strip().casefold()
        if vcs not in {"", "auto", "p4", "svn", "git"}:
            return "Invalid VCS"
        workspace_directory = str(params.get("p4_workspace") or "").strip()
        try:
            validate_p4_workspace_directory(workspace_directory)
        except P4AssetDiffError as exc:
            if not existing_workspace_directory(workspace_directory):
                return str(exc).strip() or "Invalid P4 workspace"
        if vcs in {"svn", "git"}:
            return ""
        return self._p4_connection_error(params)

    @staticmethod
    def _p4_connection_error(params):
        p4_port = str(params.get("p4_port") or "").strip()
        p4_client = str(params.get("p4_client") or "").strip()
        if bool(p4_port) != bool(p4_client):
            return "P4 server and P4 client must be provided together"
        try:
            validate_p4_port(p4_port)
        except P4AssetDiffError as exc:
            return str(exc).strip() or "Invalid P4 server"
        if p4_client and not re.fullmatch(r"[A-Za-z0-9_.-]+", p4_client):
            return "Invalid P4 client name"
        return ""

    @staticmethod
    def _collect_wwise_lookup_requests(rows: List[Dict[str, Any]]) -> Dict[int, Set[str]]:
        requests: Dict[int, Set[str]] = {}
        for row in rows:
            if not str(row.get("asset") or "").casefold().endswith(".bnk"):
                continue
            object_id, expected_types = _expected_wwise_identity(
                row.get("object_path"),
                bank_version=row_bank_version(row),
            )
            if object_id is not None:
                requests[object_id] = merge_expected_types(requests.get(object_id, set()), expected_types)
        for row in rows:
            if not str(row.get("asset") or "").casefold().endswith(".bnk"):
                continue
            for referenced, expected in reference_requests(row):
                requests[referenced] = merge_expected_types(requests.get(referenced, set()), expected)
        return requests

    def _resolve_wwise_objects(
        self,
        rows: List[Dict[str, Any]],
        configured_project: str,
        project_is_auto: bool = False,
    ) -> tuple[Dict[int, WwiseObjectInfo], str, str]:
        lookup_requests = self._collect_wwise_lookup_requests(rows)
        if not lookup_requests:
            return {}, "", ""
        explicit_project = bool(
            str(configured_project or "").strip() and not project_is_auto
        )
        configured_resolved = resolve_project_path(
            configured_project,
            None,
            include_environment=False,
        )
        if explicit_project and not configured_resolved:
            raise WwiseLookupError("Explicit Wwise project path failed safety validation")
        if configured_resolved and project_is_auto:
            self._remember_wwise_project(configured_resolved)
        waapi_info = self.safe_call_waapi("ak.wwise.core.getInfo", {}, {}) or {}
        version_info = waapi_info.get("version", {}) if isinstance(waapi_info, dict) else {}
        version_year = str(
            version_info.get("year", "") if isinstance(version_info, dict) else ""
        ).strip()
        # Wwise 2017 does not expose getProjectInfo and reports
        # ak.wwise.invalid_procedure_uri. The running process fallback below
        # supplies the project identity without misclassifying the connection.
        project_info = (
            {}
            if version_year.isdigit() and int(version_year) < 2022
            else self.safe_call_waapi("ak.wwise.core.getProjectInfo", {}, {}) or {}
        )
        live: Dict[int, WwiseObjectInfo] = {}
        lookup_errors: List[str] = []
        connected = bool(waapi_info or project_info)
        connected_project = (
            resolve_project_path("", project_info, include_environment=False)
            or resolve_project_path("", waapi_info, include_environment=False)
        )
        if connected and not connected_project:
            # Older Wwise versions may expose WAAPI but omit the project path.
            # Resolve the running process/title locally before deciding whether
            # a WWU GUID belongs to the connected project.
            connected_project = resolve_running_wwise_project()
        if connected_project and not explicit_project:
            with self._wwise_project_lock:
                self._auto_wwise_project_path = connected_project
                self._auto_wwise_project_checked = True
            self._remember_wwise_project(connected_project)
        elif not connected and not explicit_project:
            self._resolve_auto_wwise_project_once()
        same_project = (
            not explicit_project
            or bool(connected_project) and (
                os.path.normcase(configured_resolved)
                == os.path.normcase(connected_project)
            )
        )
        ambiguous_live_ids: Set[int] = set()
        incomplete_live_ids: Set[int] = set()
        if connected and same_project:
            try:
                live = query_waapi_objects(
                    lookup_requests,
                    lambda procedure, args, options: self.safe_call_waapi(procedure, args, options),
                    self.is_cancelled,
                    ambiguous_live_ids,
                    incomplete_live_ids,
                    version=version_info,
                )
            except WwiseLookupError as exc:
                incomplete_live_ids.update(lookup_requests)
                lookup_errors.append(str(exc))
        unresolved_live_ids = (
            set(lookup_requests) - set(live) - ambiguous_live_ids
        )
        if (
            unresolved_live_ids
            and not explicit_project
            and not connected_project
        ):
            self._resolve_auto_wwise_project_once()
        if ambiguous_live_ids:
            lookup_errors.append(
                self.t("p4_asset_diff_wwise_ambiguous", len(ambiguous_live_ids))
            )
        if connected and not same_project:
            lookup_errors.append(self.t("p4_asset_diff_wwise_project_mismatch"))
        project_path = (
            configured_resolved
            if explicit_project
            else connected_project or configured_resolved
        )
        if (
            not project_path
            and (not connected or unresolved_live_ids or not same_project)
        ):
            project_path = self._resolve_auto_wwise_project_once()
        local: Dict[int, WwiseObjectInfo] = {}
        media_ids = {
            short_id
            for short_id, expected_types in lookup_requests.items()
            if "audiofilesource" in {
                value.casefold() for value in expected_types
            }
        }
        missing = {
            short_id: expected_types
            for short_id, expected_types in lookup_requests.items()
            if (
                short_id not in live
                or short_id in media_ids
            )
            and short_id not in ambiguous_live_ids
        }
        if project_path and missing and not self.is_cancelled():
            try:
                local = scan_wwu_objects(project_path, missing, self.is_cancelled)
                if connected_project and same_project:
                    local = {
                        short_id: WwiseObjectInfo(
                            short_id=info.short_id,
                            name=info.name,
                            object_type=info.object_type,
                            path=info.path,
                            guid=info.guid,
                            file_path=info.file_path,
                            source="wwu_connected",
                        )
                        for short_id, info in local.items()
                    }
            except WwiseLookupError as exc:
                lookup_errors.append(str(exc))
        merged = merge_object_info(live, local)
        for media_id in media_ids:
            merged.pop(media_id, None)
            local_media = local.get(media_id)
            if local_media and local_media.object_type.casefold() == "audiofilesource":
                merged[media_id] = local_media
        return merged, project_path, "; ".join(lookup_errors)

    @staticmethod
    def _apply_wwise_object_info(
        rows: List[Dict[str, Any]],
        resolved: Dict[int, WwiseObjectInfo],
    ) -> None:
        for row in rows:
            object_id, expected_types = _expected_wwise_identity(
                row.get("object_path"),
                bank_version=row_bank_version(row),
            )
            info = resolved.get(object_id) if object_id is not None else None
            if (
                not info
                or expected_types
                and canonical_wwise_type(info.object_type) not in normalize_expected_types(expected_types)
            ):
                continue
            row.update({
                "wwise_short_id": info.short_id,
                "wwise_name": info.name,
                "wwise_type": info.object_type,
                "wwise_path": info.path,
                "wwise_guid": info.guid,
                "wwise_file_path": info.file_path,
                "wwise_resolution_source": info.source,
            })

    def _apply_media_names(self, rows: List[Dict[str, Any]], project: str = "", manifest_root: str = "") -> str:
        return apply_media_names(rows, project, self.is_cancelled, manifest_root)

    def _emit_status(self, message: str) -> None:
        self._last_message = message
        status = getattr(self, "_status_sink", None)
        if callable(status):
            status(message)
            return
        emit = getattr(getattr(self._param_widget, "status_ready", None), "emit", None)
        if callable(emit):
            emit(message)
            return
        self.log(message)

    def _locate_in_wwise(self, object_guid: str) -> bool:
        guid = str(object_guid or "").strip()
        if not re.fullmatch(
            r"(?:\{)?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
            r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}(?:\})?",
            guid,
        ) or (guid.startswith("{") != guid.endswith("}")):
            self._emit_status(self.t("p4_asset_diff_locate_unavailable"))
            return False
        if not self._locate_lock.acquire(blocking=False):
            self._emit_status(self.t("p4_asset_diff_locate_busy"))
            return False
        # run() already executes on a worker. Complete selection verification
        # before its panel action expires or another run switches projects.
        return self._locate_in_wwise_worker(guid)

    def _locate_in_wwise_worker(self, guid: str) -> bool:
        located = False
        try:
            target_guid = guid.strip("{}").casefold()
            live_object = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"id": [guid]}},
                {"return": ["id"]},
            ) or {}
            live_rows = live_object.get("return", []) if isinstance(live_object, dict) else []
            live_guids = {
                str(item.get("id") or "").strip("{}").casefold()
                for item in live_rows
                if isinstance(item, dict)
            }
            if target_guid in live_guids:
                located = locate_and_confirm(self.safe_call_waapi, guid, self.is_cancelled)
        except Exception:
            located = False
        finally:
            key = "p4_asset_diff_locate_success" if located else "p4_asset_diff_locate_failed"
            self._locate_lock.release()
            self._emit_status(self.t(key))
        return located

    def _is_wwise_connected(self) -> bool:
        ctx = getattr(self, "_context", None)
        if ctx is None:
            return False
        return bool(getattr(ctx, "connection_client", None))

    def _context_project_path(self) -> str:
        ctx = getattr(self, "_context", None)
        if ctx is None:
            return ""
        return usable_project_path(getattr(ctx, "project_file_path", "") or "")

    def _connected_project_info(self) -> Dict[str, Any]:
        if not self._is_wwise_connected():
            return {}
        waapi_info = self.safe_call_waapi("ak.wwise.core.getInfo", {}, {}) or {}
        if not isinstance(waapi_info, dict) or not waapi_info:
            return {}
        version_info = waapi_info.get("version") if isinstance(waapi_info.get("version"), dict) else {}
        year = str(version_info.get("year", "")).strip()
        if year.isdigit() and int(year) < 2022:
            return waapi_info
        project_info = self.safe_call_waapi("ak.wwise.core.getProjectInfo", {}, {}) or {}
        if not isinstance(project_info, dict):
            return waapi_info
        merged = dict(project_info)
        for key, value in waapi_info.items():
            merged.setdefault(key, value)
        return merged

    def _waapi_project_path(self, waapi_info: Dict[str, Any]) -> str:
        project = usable_project_path(
            resolve_project_path("", waapi_info, include_environment=False)
        )
        if project:
            return project
        for key in ("projectPath", "filePath", "path"):
            project = usable_project_path(str(waapi_info.get(key) or ""))
            if project:
                return project
        if not self._is_wwise_connected():
            return ""
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {"from": {"ofType": ["Project"]}},
            {"return": ["name", "filePath"]},
        ) or {}
        rows = result.get("return") if isinstance(result, dict) else []
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return usable_project_path(str(rows[0].get("filePath") or ""))
        return ""

    def _waapi_project_object(self) -> Dict[str, Any]:
        if not self._is_wwise_connected():
            return {}
        for fields in (
            ["filePath", "name", "@SoundBankPaths"],
            ["filePath", "name"],
        ):
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"ofType": ["Project"]}},
                {"return": fields},
            ) or {}
            rows = result.get("return") if isinstance(result, dict) else []
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                return rows[0]
        return {}

    def _content_from_p4v(self, port: str, client_name: str) -> str:
        if not port or not client_name:
            return ""
        try:
            probe = P4Client(
                cwd="",
                port=port,
                client_name=client_name,
                timeout=15,
                is_cancelled=getattr(self, "is_cancelled", lambda: False),
            )
            info = probe.info()
        except (P4AssetDiffError, OSError, ValueError):
            return ""
        return self._content_from_p4_info(info)

    def _p4_info_from_directory(self, directory: str) -> Dict[str, Any]:
        root = existing_workspace_directory(directory)
        if not root:
            return {}
        try:
            probe = P4Client(
                cwd=root,
                timeout=12,
                is_cancelled=getattr(self, "is_cancelled", lambda: False),
            )
            info = probe.info()
            # serverAddress may identify an internal commit server behind the
            # endpoint that actually served "info". Pin the working route.
            info = {**info, "configuredPort": probe.configured_port()}
        except ScanCancelled:
            raise
        except (P4AssetDiffError, OSError, ValueError):
            return {}
        return info if isinstance(info, dict) else {}

    def _content_from_p4_info(self, info: Dict[str, Any], project: str = "") -> str:
        root = existing_workspace_directory(str((info or {}).get("clientRoot") or ""))
        if not root:
            return ""
        found = infer_content_root_from_paths([root, project], relative_to=project)
        if found:
            return found
        if Path(root).name.casefold() == "content":
            return root
        return ""

    def _port_from_p4_info(self, info: Dict[str, Any]) -> str:
        try:
            return validate_p4_port(str((info or {}).get("configuredPort") or (info or {}).get("serverAddress") or ""))
        except (P4AssetDiffError, OSError, ValueError):
            return ""

    def _collect_connection_fields(self) -> Dict[str, str]:
        waapi_info: Dict[str, Any] = {}
        project_obj: Dict[str, Any] = {}
        project = ""
        if self._is_wwise_connected():
            waapi_info = self._connected_project_info()
            project_obj = self._waapi_project_object()
            project = (
                self._waapi_project_path(waapi_info)
                or usable_project_path(str(project_obj.get("filePath") or ""))
            )
        project = (
            project
            or self._context_project_path()
            or usable_project_path(resolve_running_wwise_project())
            or self._load_remembered_wwise_project()
        )
        directories = waapi_info.get("directories") if isinstance(waapi_info.get("directories"), dict) else {}
        content = infer_content_root_from_paths(
            [
                project,
                project_obj.get("filePath"),
                project_obj.get("@SoundBankPaths"),
                directories.get("generatedSoundBanks"),
                directories.get("original"),
                directories.get("root"),
            ],
            relative_to=project,
        ) or self._load_tool27_p4_workspace()
        port, client_name = detect_active_p4v_connection()
        p4_info: Dict[str, Any] = {}
        if not content:
            content = self._content_from_p4v(port, client_name)
        if not content and project:
            p4_info = self._p4_info_from_directory(str(Path(project).parent))
            content = self._content_from_p4_info(p4_info, project)
        if not port:
            port = self._port_from_p4_info(p4_info)
        if not client_name:
            client_name = str(p4_info.get("clientName") or "").strip()
        if content:
            try:
                detected_port, detected_client = self._detect_p4_connection(content)
            except (P4AssetDiffError, OSError, ValueError):
                detected_port, detected_client = "", ""
            if detected_port:
                port, client_name = detected_port, detected_client
        if project:
            with self._wwise_project_lock:
                self._auto_wwise_project_path = project
                self._auto_wwise_project_checked = True
            self._remember_wwise_project(project)
        return {
            "wwise_project": project,
            "wwise_project_auto": "1" if project else "",
            "p4_workspace": content,
            "p4_port": port,
            "p4_client": client_name,
        }

    def _emit_fields(self, fields: Dict[str, str]) -> None:
        payload = dict(fields or {})
        apply = getattr(self._param_widget, "apply_params", None) if self._param_widget else None
        if callable(apply):
            apply(payload)
        sink = getattr(self, "_fields_sink", None)
        if callable(sink):
            sink(payload)
            return
        emit = getattr(getattr(self._param_widget, "fields_ready", None), "emit", None)
        if callable(emit):
            emit(payload)

    def _emit_inspect(self, payload: Dict[str, Any]) -> None:
        sink = getattr(self, "_inspect_sink", None)
        if callable(sink):
            sink(payload)
            return
        emit = getattr(getattr(self._param_widget, "inspect_ready", None), "emit", None)
        if callable(emit):
            emit(payload)

    def _merge_connection_fields(self, params: Dict[str, Any], *, overwrite: bool) -> Dict[str, str]:
        collected = self._collect_connection_fields()
        applied: Dict[str, str] = {}
        for key, value in collected.items():
            current = str(params.get(key) or "").strip()
            if overwrite or not current:
                if value or overwrite:
                    params[key] = value
                    applied[key] = value
            else:
                applied[key] = current
        self._emit_fields(applied)
        return applied

    def _refresh_connection_fields(self, params: Dict[str, Any], page=None, *, overwrite: bool = True) -> ToolResult:
        fields = self._merge_connection_fields(params, overwrite=overwrite)
        project = str(fields.get("wwise_project") or "").strip()
        content = str(fields.get("p4_workspace") or "").strip()
        if project and content:
            message = self.t("p4_asset_diff_refresh_done")
        elif project:
            message = self.t("p4_asset_diff_refresh_partial")
        else:
            message = self.t("p4_asset_diff_refresh_failed")
        self._emit_status(message)
        if project:
            self.log(message, page)
        return ToolResult(success=True, message=message, can_fix=False)

    def _unpack_bank_preview(self, params: Dict[str, Any], page=None) -> ToolResult:
        bnk_path = str(params.get("bnk_path") or "").strip()
        if not bnk_path:
            message = self.t("p4_asset_diff_unpack_need_file")
            self._emit_status(message)
            return ToolResult(success=False, message=message, can_fix=False)
        try:
            preview = preview_bank(bnk_path, is_cancelled=self.is_cancelled)
        except ScanCancelled:
            message = self.t("p4_asset_diff_status_cancelled", 0)
            self._emit_status(message)
            return ToolResult(success=False, message=message, can_fix=False)
        except (UnpackError, OSError, ValueError) as exc:
            message = self.t("p4_asset_diff_unpack_fail", str(exc))
            self.log(message, page)
            self._emit_status(message)
            return ToolResult(success=False, message=message, can_fix=False)
        header = preview.get("header") or {}
        message = self.t(
            "p4_asset_diff_unpack_ok",
            header.get("Version", "?"),
            header.get("BankId", "?"),
            preview.get("hirc_count", 0),
            preview.get("media_count", 0),
        )
        self.log(message, page)
        self._emit_status(message)
        self._emit_inspect(preview)
        return ToolResult(success=True, message=message, can_fix=False)

    def build_params_from_gui(self, page=None) -> Dict[str, Any]:
        return {"tool_params": dict(self._execution_params or self.get_params_snapshot())}

    def execute(self, page=None) -> ToolResult:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        page = getattr(context, "page", None)
        if not getattr(context, "interactive", False):
            valid, error = self.validate_params(params)
            if not valid:
                return ToolResult(success=False, message=error)
            from watt.agent.permissions import PermissionPolicy

            policy = getattr(context, "permission_policy", None) or PermissionPolicy()
            policy.require_vcs("Asset diff reads working-copy status and baseline revisions.")
            fields = self._extract_tool_params(params)
            if not fields.get("p4_workspace") and not fields.get("p4_port"):
                fields["p4_workspace"] = str(Path.cwd())
            if fields.get("mode") == "history":
                result = self._history(fields, interactive=False)
            else:
                result = self._scan(fields, page, interactive=False)
            export_csv = (params.get("output") or {}).get("export_csv", False)
            if (params.get("behavior") or {}).get("auto_export", export_csv) and result.items:
                context.artifacts.write_csv(
                    filename_base=result.filename_base, headers=result.headers, items=result.items,
                    row_func=lambda row: [self._safe_cell(value) for value in result.row_func(row)],
                )
            return result

        params = self._extract_tool_params(params)
        mode = str(params.get("mode") or "scan").strip().lower()
        if mode == "run":
            mode = "scan"
        if isinstance(params.get("wwise_projects"), str):
            raw = params.pop("wwise_projects")
            if raw.strip():
                params["wwise_projects"] = [p.strip() for p in raw.split("|")]
                params.pop("wwise_project", None)
                params.pop("wwise_project_auto", None)
        if mode == "history":
            params["mode"] = mode
            limit = params.get("history_limit")
            if isinstance(limit, str) and re.fullmatch("[0-9]{1,3}", limit):
                params["history_limit"] = int(limit)
            return self._history(params, interactive=True)
        if params.get("compare_mode") == "revisions":
            if mode not in ("scan", "export"):
                return ToolResult(success=False, message=self.t("p4_asset_diff_history_actions"))
            params = dict(params)
            for key in ("base_rev", "target_rev"):
                if isinstance(params.get(key), str) and re.fullmatch("[0-9]{1,10}", params[key]):
                    params[key] = int(params[key])
        if mode == "export":
            return self._export_csv(params, page)
        if mode == "locate":
            located = self._locate_in_wwise(str(params.get("wwise_guid") or ""))
            return ToolResult(success=located, message=self._last_message, can_fix=False)
        if mode == "refresh":
            return self._refresh_connection_fields(params, page, overwrite=True)
        if mode == "unpack":
            return self._unpack_bank_preview(params, page)

        if params.get("compare_mode") != "revisions":
            self._merge_connection_fields(params, overwrite=False)
            if params.get("wwise_projects"):
                params.pop("wwise_project", None)
                params.pop("wwise_project_auto", None)

        valid, error = self._validate_scan_fields(params)
        if not valid:
            message = self.t("p4_asset_diff_error_config", error)
            self._publish([], message)
            return ToolResult(success=False, message=message, items=[], can_fix=False)

        return self._scan(params, page, interactive=True)

    def _history(self, params: Dict[str, Any], *, interactive: bool) -> ToolResult:
        """Query one Bank without changing the comparison results or loading a decoder."""
        path = params.get("depot_file", "")
        limit = params.get("history_limit", DEFAULT_BANK_HISTORY)
        rows = []
        success = False
        valid, error = self.validate_params({"tool_params": params})
        if not valid:
            message = self.t("p4_asset_diff_error_config", error)
        else:
            try:
                client = self._resolve_scan_client(dict(params), interactive=interactive)
                rows = client.filelog(path, limit)
                message = self.t("p4_asset_diff_history_loaded", path, len(rows))
                success = True
            except P4AssetDiffError as exc:
                message = self.t("p4_asset_diff_error_scan", str(exc))
        if interactive and callable(self._history_sink):
            connection = {k: params.get(k, "") for k in ("p4_workspace", "p4_port", "p4_client")}
            self._history_sink(dict(connection, depot_file=path, history_limit=limit,
                                    success=success, rows=rows, message=message))
        columns = ["depot_file", "rev", "change", "action", "date", "user", "description", "tapd", "selectable"]
        return ToolResult(success=success, message=message, items=rows, can_fix=False, headers=columns,
                          filename_base="P4BankHistory", row_func=lambda row: [row[k] for k in columns])

    def _scan(self, params: Dict[str, Any], page, *, interactive: bool) -> ToolResult:
        if interactive:
            self._emit_status(self.t("p4_asset_diff_status_scanning"))
        historical = params.get("compare_mode") == "revisions"
        try:
            rows, summary = self._scan_packages(params, historical, interactive)
            # Never mix current editor or local metadata into a historical comparison.
            lookup = _ScanLookup() if historical else self._annotate_workspace(rows, params, interactive)
            if self.is_cancelled():
                summary["cancelled"] = 1
            _annotate_semantic_bnk_changes(rows)
        except P4AssetDiffError as exc:
            return self._scan_failure(str(exc), interactive)
        except Exception as exc:
            if not interactive or getattr(self._context, "debug_mode", False):
                self.log(f"P4 asset diff failed: {exc}", page)
            return self._scan_failure("Unexpected error" if interactive else str(exc), interactive)

        localized_rows = self._display_rows(rows, summary, lookup.objects)
        message = self._scan_message(summary, len(rows), historical, lookup)
        if interactive:
            self._last_revision_request = self._revision_request(params)
            self._publish(localized_rows, message)
        else:
            self.log(message, page)
            if not params.get("technical", True):
                # Keep diagnostics even when the affected object's only evidence is its hash.
                localized_rows = [row for row in localized_rows if not row.get("technical") or row.get("detail")]
        headers, row_func = self._scan_columns(rows, params, historical, interactive)
        return ToolResult(
            success=not summary.get("cancelled") and not summary.get("failed_packages"),
            message=message,
            items=localized_rows,
            headers=headers,
            row_func=row_func,
            filename_base="P4AssetDiff",
            can_fix=False,
        )

    def _scan_columns(self, rows, params, historical, interactive):
        if interactive:
            return self._headers(rows), self._row_values
        columns = ["target_value" if historical and key == "local_value" else key for key in self._diff_columns]
        if historical and params.get("manifest_depot_file"):
            columns.extend(HISTORY_MEDIA_COLUMNS)
        return columns, lambda row: [row.get(key, "") for key in columns]

    def _scan_failure(self, reason, interactive):
        message = self.t("p4_asset_diff_error_scan", reason)
        if interactive:
            self._publish([], message)
        return ToolResult(success=False, message=message, items=[], can_fix=False)

    def _scan_packages(self, params, historical, interactive):
        # Discovery populates connection fields. Keep the user's original export key.
        p4 = self._resolve_scan_client(dict(params) if historical else params, interactive=interactive)
        opened_records = [] if historical else p4.opened()
        analyzer = P4AssetDiffAnalyzer(
            p4,
            baseline=params.get("baseline", "head"),
            is_cancelled=self.is_cancelled,
        )
        if not historical:
            return analyzer.scan(opened_records)
        extra = {}
        if params.get("manifest_depot_file"):
            extra["annotate_media"] = bind_historical_media(params, p4, self.is_cancelled)
        rows, summary = analyzer.scan_revision_pair(
            params["depot_file"], params["base_rev"], params["target_rev"], **extra)
        for row in rows:
            row["target_value"] = row["local_value"]
            match = MEDIA.fullmatch(row["object_path"])
            if match and "media_status" not in row:
                side = {"removed": "baseline", "added": "target"}.get(row["change_type"], "both")
                row.update(media_side=side, media_id=int(match[1], 16), media_status="unresolved",
                           media_reason="historical_manifest_unavailable")
        return rows, summary

    def _annotate_workspace(self, rows, params, interactive) -> _ScanLookup:
        from .evidence import annotate, resolve_candidates

        project = str(params.get("wwise_project") or "")
        # Media IDs are platform- and Bank-scoped. They are not global object ShortIDs.
        object_rows = [row for row in rows if not (
            str(row.get("asset") or "").lower().endswith(".bnk")
            and MEDIA.fullmatch(str(row.get("object_path") or ""))
        )]
        requests = self._collect_wwise_lookup_requests(object_rows)
        projects = params.get("wwise_projects")
        candidates = {}
        lookup = _ScanLookup(requested=bool(requests))
        if projects:
            project = ""
            if requests:
                try:
                    lookup.objects, candidates = resolve_candidates(projects, requests, self.is_cancelled)
                except WwiseLookupError as exc:
                    lookup.error = str(exc)
        elif interactive:
            lookup.objects, lookup.project, lookup.error = self._resolve_wwise_objects(
                object_rows, project, str(params.get("wwise_project_auto") or "") == "1",
            )
        else:
            lookup.project = project
            if requests and project:
                try:
                    lookup.objects = scan_wwu_objects(project, requests, self.is_cancelled)
                except WwiseLookupError as exc:
                    lookup.error = str(exc)

        self._apply_wwise_object_info(object_rows, lookup.objects)
        annotate(object_rows, _expected_wwise_identity, requests, lookup.objects,
                 candidates, lookup.project, lookup.error)
        media_error = self._apply_media_names(
            rows, lookup.project or project, str(params.get("soundbanks_root") or "").strip(),
        )
        if media_error:
            lookup.error = "; ".join(part for part in (lookup.error, media_error) if part)
        return lookup

    def _display_rows(self, rows, summary, resolved_objects):
        language = get_language()
        localized_rows = [self._localize_row(row, summary.get("client", "")) for row in rows]
        object_indexes = _build_object_index(localized_rows, resolved_objects)
        removed_indexes = self._removed_object_ids(localized_rows)
        for row in localized_rows:
            asset = str(row.get("asset") or "")
            self._format_object_values(row, object_indexes.get(asset, {}), removed_indexes.get(asset, set()))
            if asset.casefold().endswith(".bnk"):
                self._explain_bank_row(row, language)
        return _deduplicate_display_rows(localized_rows)

    @staticmethod
    def _removed_object_ids(localized_rows):
        removed_indexes: Dict[str, Set[int]] = {}
        for localized_row in localized_rows:
            if (
                localized_row.get("property_code") != "__object__"
                or localized_row.get("change_type") != "removed"
            ):
                continue
            removed_id = _extract_wwise_id(
                _object_id_name(localized_row.get("object_display"))
            )
            if removed_id is not None:
                removed_indexes.setdefault(
                    str(localized_row.get("asset") or ""), set()
                ).add(removed_id)
        return removed_indexes

    def _format_object_values(self, localized_row, asset_index, removed_ids):
        property_code = str(localized_row.get("property_code") or "")
        is_identifier_property = property_code.casefold().endswith("id")
        if _reference_types_for_property(property_code) is not None:
            for display_key in ("base_display", "local_display"):
                if localized_row.get(display_key) != "—":
                    localized_row[display_key] = _resolve_object_value(
                        localized_row.get(display_key), asset_index, self.t
                    )
        localized_row["summary_display"] = _format_change_sentence(
            localized_row,
            asset_index,
            self.t,
        )
        normal_row = dict(localized_row)
        normal_row["object_display"] = _normal_object_display(
            localized_row.get("object_display"), removed_ids, self.t
        )
        value_removed_ids = (
            set()
            if localized_row.get("semantic_kind") == "attenuation_replaced"
            else removed_ids
        )
        if is_identifier_property:
            for key in ("base_display", "local_display"):
                normal_row[key] = _normal_object_value(localized_row.get(key), asset_index, value_removed_ids, self.t)
        localized_row["normal_object_display"] = normal_row["object_display"]
        localized_row["normal_summary_display"] = _format_change_sentence(
            normal_row,
            asset_index,
            self.t,
        )
        localized_row["normal_base_display"] = normal_row["base_display"]
        localized_row["normal_local_display"] = normal_row["local_display"]

    @staticmethod
    def _explain_bank_row(localized_row, language):
        explanation = explain(localized_row, language)
        if explanation:
            localized_row["explanation"] = explanation["summary"]
            localized_row["explanation_details"] = explanation
            localized_row["technical"] = bool(localized_row.get("force_technical"))
            title = localized_row.get("wwise_path") or localized_row.get("object_display") or ""
            text = f"{title} · {explanation['summary']}"
            localized_row["summary_display"] = localized_row["normal_summary_display"] = text

    def _scan_message(self, summary, raw_row_count, historical, lookup):
        if summary.get("cancelled"):
            message = self.t("p4_asset_diff_status_cancelled", raw_row_count)
        elif not summary.get("packages"):
            message = self.t("p4_asset_diff_status_empty", summary.get("client", ""))
        else:
            message = self.t(
                "p4_asset_diff_history_done" if historical else "p4_asset_diff_status_done",
                summary.get("client", ""),
                summary.get("packages", 0),
                summary.get("changed_packages", 0),
                summary.get("unchanged_packages", 0),
                summary.get("failed_packages", 0),
                raw_row_count,
            )
        if summary.get("skipped_platform_banks"):
            message += " " + self.t(
                "p4_asset_diff_status_platform_dedup",
                ", ".join(summary.get("selected_platforms") or []),
                summary.get("skipped_platform_banks", 0),
            )
        if lookup.objects:
            live_count = sum(1 for info in lookup.objects.values() if info.source == "waapi")
            local_count = sum(
                1 for info in lookup.objects.values()
                if info.source in {"wwu", "wwu_connected"}
            )
            message += " " + self.t(
                "p4_asset_diff_status_wwise_resolved",
                live_count,
                local_count,
            )
        elif lookup.requested:
            message += " " + self.t("p4_asset_diff_status_wwise_unresolved")
        if lookup.project:
            message += " " + self.t("p4_asset_diff_status_wwise_project")
        if lookup.error:
            message += " " + self.t("p4_asset_diff_status_wwise_lookup_error")
        return message

    def _publish(self, rows: List[Dict[str, Any]], message: str):
        self._last_rows = list(rows or [])
        self._last_message = message
        sink = getattr(self, "_results_sink", None)
        if callable(sink):
            sink(rows, message)
        else:
            self.log(message)
        status = getattr(self, "_status_sink", None)
        if callable(status):
            status(message)

    @staticmethod
    def _revision_request(params):
        if params.get("compare_mode") != "revisions":
            return None
        fields = ("vcs", "p4_workspace", "p4_port", "p4_client", "depot_file", "base_rev", "target_rev",
                  "manifest_depot_file")
        return tuple(str(params.get(k) or "") for k in fields)

    def _export_csv(self, params: Dict[str, Any], page=None) -> ToolResult:
        rows = list(self._last_rows or [])
        if not rows:
            return ToolResult(success=False, message=self._last_message, items=[], can_fix=False)
        request = self._revision_request(params)
        if request != self._last_revision_request or bool(request) != bool(rows[0].get("base_rev")):
            return ToolResult(success=False, message=self.t("p4_asset_diff_history_stale"), items=[], can_fix=False)
        technical = bool(params.get("technical"))
        if technical:
            items = rows
            row_func = self._technical_row_values
        else:
            items = [row for row in rows if not row.get("technical")]
            row_func = self._row_values
        if not items:
            return ToolResult(success=False, message=self._last_message, items=[], can_fix=False)

        def on_saved(path: str) -> None:
            self._publish(self._last_rows, self.t("p4_asset_diff_status_exported", path))

        self.show_csv_export_dialog(
            title=self.t("p4_asset_diff_export_title"),
            default_filename="P4AssetDiff",
            headers=self._headers(rows),
            items=items,
            row_func=row_func,
            on_saved=on_saved,
            page=page,
        )
        return ToolResult(success=True, message=self._last_message, items=items, can_fix=False)

    def _pick_wproj_via_host(self, file_types: str = "Wwise Project (*.wproj)"):
        return self.pick_open_paths(file_types)

    @staticmethod
    def _technical_row_values(row: Dict[str, Any]) -> List[str]:
        keys = (
            "asset", "action", "revision", "object_path", "property_path",
            "change_type_text", "base_value", "local_value", "status_text",
            "wwise_path", "wwise_status", "wwise_evidence", "explanation",
        )
        return [P4AssetDiffTool._safe_cell(row.get(key)) for key in keys]

    def _localize_row(self, row: Dict[str, Any], client: str = "") -> Dict[str, Any]:
        localized = dict(row)
        status_code = str(row.get("status_code") or "")
        status_parts = [self.t(_STATUS_KEYS.get(status_code, status_code))]
        if row.get("stale"):
            status_parts.append(self.t("p4_asset_diff_status_stale"))
        if row.get("detail"):
            status_parts.append(str(row["detail"]))
        if row.get("media_reason"):
            status_parts.append(f"{row['media_status']} ({row['media_reason']})")
        if row.get("base_rev") and row.get("media_manifest"):
            status_parts.append(row["media_manifest"])
        if row.get("media_wwu_reason"):
            status_parts.append(self.t("p4_asset_diff_status_wwise_lookup_error"))
        localized["status_text"] = "; ".join(part for part in status_parts if part)
        change_type = str(row.get("change_type") or "")
        localized["change_type_text"] = self.t(_CHANGE_KEYS.get(change_type, change_type)) if change_type else ""
        ref = row.get("head_rev" if row.get("baseline") == "head" else "have_rev")
        if row.get("base_rev"):
            localized["revision"] = f"#{row['base_rev']} → #{row['target_rev']}"
        elif isinstance(ref, str):
            name = ref.removeprefix("refs/heads/").removeprefix("refs/remotes/")
            localized["revision"] = "—" if row.get("action") == "add" else f"{client} {name}".strip()
        else:
            localized["revision"] = f"{row.get('have_rev', 0)} / {row.get('head_rev', 0)}"
        localized["asset_name"] = _asset_name(row.get("asset"))
        localized["object_display"] = _readable_object(
            row.get("object_path"), self.t, bank_version=row_bank_version(row)
        )
        if row.get("base_media_status") or row.get("target_media_status"):
            names = [f"#{row[side + '_rev']} ‘{row.get(side + '_media_name') or '?'}’"
                     for side in ("base", "target") if row.get(side + "_media_status")]
            localized["object_display"] += " · " + " → ".join(names)
        if row.get("wwise_name"):
            object_id = _object_id_name(localized["object_display"])
            object_type = _object_type_name(localized["object_display"])
            localized["object_display"] = f"{object_type} ‘{row.get('wwise_name')}’"
            if object_id:
                localized["object_display"] += f" · {object_id}"
        localized["property_code"] = _property_code(row.get("property_path"))
        localized["property_display"] = _strip_property_path(row.get("property_path"), self.t)
        localized["technical"] = bool(
            row.get("force_technical") or _is_technical_row(row)
        )
        localized["base_display"] = _readable_value(
            row.get("base_value"),
            technical=bool(localized["technical"]),
            translate=self.t,
        )
        localized["local_display"] = _readable_value(
            row.get("local_value"),
            technical=bool(localized["technical"]),
            translate=self.t,
        )
        if _reference_types_for_property(localized["property_code"]) is not None:
            localized["base_display"] = _readable_id_value(
                localized["base_display"], localized["property_display"]
            )
            localized["local_display"] = _readable_id_value(
                localized["local_display"], localized["property_display"]
            )
        if localized["property_code"] == "__object__":
            if change_type == "added":
                localized["base_display"] = "—"
                localized["local_display"] = self.t("p4_asset_diff_object_added")
            elif change_type == "removed":
                localized["base_display"] = self.t("p4_asset_diff_object_removed")
                localized["local_display"] = "—"
        return localized

    def _headers(self, rows=()) -> List[str]:
        historical = rows and rows[0].get("base_rev")
        revision = "p4_asset_diff_history_pair" if historical else "p4_asset_diff_col_revision"
        if rows and isinstance(rows[0].get("have_rev"), str):
            revision = "p4_asset_diff_baseline"
        return [
            self.t("p4_asset_diff_col_asset"), self.t("p4_asset_diff_col_action"),
            self.t(revision),
            self.t("p4_asset_diff_col_object"),
            self.t("p4_asset_diff_col_property"), self.t("p4_asset_diff_col_type"),
            f"#{rows[0]['base_rev']}" if historical else self.t("p4_asset_diff_col_base"),
            f"#{rows[0]['target_rev']}" if historical else self.t("p4_asset_diff_col_local"),
            self.t("p4_asset_diff_col_status"),
            self.t("p4_asset_diff_col_path"), self.t("p4_asset_diff_col_identity"),
            self.t("p4_asset_diff_col_candidates"), self.t("p4_asset_diff_col_explanation"),
        ]

    @staticmethod
    def _row_values(row: Dict[str, Any]) -> List[str]:
        keys = (
            "asset_name", "action", "revision", "normal_summary_display",
            "property_display", "change_type_text", "normal_base_display",
            "normal_local_display", "status_text",
            "wwise_path", "wwise_status", "wwise_evidence", "explanation",
        )
        return [P4AssetDiffTool._safe_cell(row.get(key)) for key in keys]

    @staticmethod
    def _cli_row_values(row: Dict[str, Any]) -> list:
        return [row.get(key, "") for key in P4AssetDiffTool._diff_columns]

    @staticmethod
    def _safe_cell(value: Any) -> str:
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        text = (
            str(value if value is not None else "")
            .replace("\x00", "")
            .replace("\t", " ")
            .replace("\r", " ")
            .replace("\n", " ")
        )
        if text.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + text
        return text
