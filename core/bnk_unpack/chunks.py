"""Non-HIRC semantic SoundBank chunk decoders (STMG, ENVS, STID, PLAT, INIT)."""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .binary import _BinaryReader, _DecodeError, _PropertyBudget
from .schema import (
    CURVE_INTERP_NAMES,
    ENVS_X_NAMES,
    ENVS_Y_NAMES,
    FILTER_BEHAVIOR_NAMES,
    RAMP_TYPE_NAMES,
    STRING_MAPPING_TYPE_NAMES,
    builtin_param_table,
    curve_scaling_table,
    format_enum,
    format_plugin_id,
    layout_version,
    rtpc_type_table,
)
from .types import MAX_BNK_OBJECTS, MAX_SEMANTIC_PROPERTIES, ScanCancelled, UnpackError


def decode_stmg_chunk(
    payload: Any,
    bank_version: int,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
) -> List[Dict[str, Any]]:
    """Decode an Init.bnk STMG chunk into normalized STMG:* semantic records."""
    bank_version = layout_version(bank_version)
    r = _BinaryReader(payload, endian=endian, start=start, end=end)
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)

    exports: List[Dict[str, Any]] = []
    global_props: Dict[str, Any] = {}
    if bank_version > 140:
        budget.add(global_props, "uFilterBehavior", format_enum(r.u16(), FILTER_BEHAVIOR_NAMES))
    budget.add(global_props, "fVolumeThreshold", r.f32())
    if bank_version > 53:
        budget.add(global_props, "uMaxNumVoicesLimit", r.u16())
    if bank_version > 126:
        budget.add(global_props, "uMaxNumDangerousVirtVoicesLimitInternal", r.u16())
    if bank_version >= 172:
        budget.add(global_props, "uReservedFlags", r.u32())
    exports.append({
        "ObjectName": "STMG:GlobalSettings",
        "Kind": "STMG",
        "Class": "GlobalSettings",
        "Properties": global_props,
    })

    # State groups & state transitions
    num_state_groups = r.u32()
    r.check_count(num_state_groups, 12)
    seen_state_groups: Set[int] = set()
    for _ in range(num_state_groups):
        if budget.is_cancelled():
            raise ScanCancelled("Scan cancelled")
        sg_id = r.u32()
        if sg_id in seen_state_groups:
            raise UnpackError("Native STMG State Group identity is duplicated")
        seen_state_groups.add(sg_id)
        default_trans = r.u32()
        n_trans = r.u32()
        r.check_count(n_trans, 12)
        group_token = f"0x{sg_id:08X}"
        sg_props: Dict[str, Any] = {}
        budget.add(sg_props, "ulStateGroupID", sg_id)
        budget.add(sg_props, "DefaultTransitionTime", default_trans)
        exports.append({
            "ObjectName": f"STMG:StateGroup:{group_token}",
            "Kind": "STMG",
            "Class": "StateGroup",
            "Id": sg_id,
            "Properties": sg_props,
        })
        seen_trans: Set[str] = set()
        for _ in range(n_trans):
            state_from = r.u32()
            state_to = r.u32()
            trans_time = r.u32()
            token = f"0x{state_from:08X}:0x{state_to:08X}"
            if token in seen_trans:
                raise UnpackError("Native STMG State Transition identity is duplicated")
            seen_trans.add(token)
            t_props: Dict[str, Any] = {}
            budget.add(t_props, "StateFrom", state_from)
            budget.add(t_props, "StateTo", state_to)
            budget.add(t_props, "TransitionTime", trans_time)
            exports.append({
                "ObjectName": f"STMG:StateTransition:{group_token}:{token}",
                "Kind": "STMG",
                "Class": "StateTransition",
                "GroupId": sg_id,
                "Properties": t_props,
            })

    # Switch groups & RTPC switch mapping points
    num_switch_groups = r.u32()
    r.check_count(num_switch_groups, 12)
    seen_switch_groups: Set[int] = set()
    rtpc_types = rtpc_type_table(bank_version)
    for _ in range(num_switch_groups):
        if budget.is_cancelled():
            raise ScanCancelled("Scan cancelled")
        sw_id = r.u32()
        if sw_id in seen_switch_groups:
            raise UnpackError("Native STMG Switch Group identity is duplicated")
        seen_switch_groups.add(sw_id)
        rtpc_id = r.u32()
        rtpc_type = r.u8() if bank_version > 89 else 0
        n_pts = r.u32()
        r.check_count(n_pts, 12)
        group_token = f"0x{sw_id:08X}"
        sw_props: Dict[str, Any] = {}
        budget.add(sw_props, "SwitchGroupID", sw_id)
        budget.add(sw_props, "RTPC_ID", rtpc_id)
        if bank_version > 89:
            budget.add(sw_props, "RTPC_Type", format_enum(rtpc_type, rtpc_types))
        exports.append({
            "ObjectName": f"STMG:SwitchGroup:{group_token}",
            "Kind": "STMG",
            "Class": "SwitchGroup",
            "Id": sw_id,
            "Properties": sw_props,
        })
        seen_points: Set[str] = set()
        for _ in range(n_pts):
            pt_from = r.f32()
            pt_to = r.u32()  # Switch ShortID, unlike the float output of an RTPC curve.
            pt_interp = r.u32()
            if not math.isfinite(pt_from):
                raise UnpackError("Native STMG Switch Point identity is invalid")
            pt_token = format(float(pt_from), ".15g")
            if pt_token in seen_points:
                raise UnpackError("Native STMG Switch Point identity is duplicated")
            seen_points.add(pt_token)
            pt_props: Dict[str, Any] = {}
            budget.add(pt_props, "From", pt_from)
            budget.add(pt_props, "To", pt_to)
            budget.add(pt_props, "Interp", format_enum(pt_interp, CURVE_INTERP_NAMES))
            exports.append({
                "ObjectName": f"STMG:SwitchPoint:{group_token}:{pt_token}",
                "Kind": "STMG",
                "Class": "SwitchPoint",
                "GroupId": sw_id,
                "Properties": pt_props,
            })

    # Game parameters (RTPC ramping)
    if bank_version > 38:
        num_params = r.u32()
        r.check_count(num_params, 8 if bank_version <= 89 else 21)
        seen_params: Set[int] = set()
        builtins = builtin_param_table(bank_version)
        for _ in range(num_params):
            if budget.is_cancelled():
                raise ScanCancelled("Scan cancelled")
            rtpc_id = r.u32()
            if rtpc_id in seen_params:
                raise UnpackError("Native STMG Game Parameter identity is duplicated")
            seen_params.add(rtpc_id)
            default_val = r.f32()
            token = f"0x{rtpc_id:08X}"
            gp_props: Dict[str, Any] = {}
            budget.add(gp_props, "RTPC_ID", rtpc_id)
            budget.add(gp_props, "fValue", default_val)
            if bank_version > 89:
                budget.add(gp_props, "RampType", format_enum(r.u32(), RAMP_TYPE_NAMES))
                budget.add(gp_props, "fRampUp", r.f32())
                budget.add(gp_props, "fRampDown", r.f32())
                budget.add(gp_props, "eBindToBuiltInParam", format_enum(r.u8(), builtins))
            exports.append({
                "ObjectName": f"STMG:GameParameter:{token}",
                "Kind": "STMG",
                "Class": "GameParameter",
                "Id": rtpc_id,
                "Properties": gp_props,
            })

    # Acoustic textures & legacy diffuse reverberators
    if bank_version > 118 and r.remaining > 0:
        if bank_version <= 122:
            num_textures = r.u32()
            r.check_count(num_textures, 56)
            seen_textures: Set[int] = set()
            for _ in range(num_textures):
                tex_id = r.u32()
                if tex_id in seen_textures:
                    raise UnpackError("Native STMG Acoustic Texture identity is duplicated")
                seen_textures.add(tex_id)
                tx_props: Dict[str, Any] = {}
                budget.add(tx_props, "ulID", tex_id)
                for field in (
                    "OnOffBand1", "OnOffBand2", "OnOffBand3",
                    "FilterTypeBand1", "FilterTypeBand2", "FilterTypeBand3",
                ):
                    budget.add(tx_props, field, r.u16())
                for field in (
                    "FrequencyBand1", "FrequencyBand2", "FrequencyBand3",
                    "QFactorBand1", "QFactorBand2", "QFactorBand3",
                    "GainBand1", "GainBand2", "GainBand3", "OutputGain",
                ):
                    budget.add(tx_props, field, r.f32())
                exports.append({
                    "ObjectName": f"STMG:AcousticTexture:0x{tex_id:08X}",
                    "Kind": "STMG",
                    "Class": "AcousticTexture",
                    "Id": tex_id,
                    "Properties": tx_props,
                })
            if r.remaining > 0:
                num_rev = r.u32()
                r.check_count(num_rev, 40)
                for _ in range(num_rev):
                    rev_id = r.u32()
                    rv_props: Dict[str, Any] = {}
                    budget.add(rv_props, "ulID", rev_id)
                    for field in (
                        "Time", "HFRatio", "DryLevel", "WetLevel",
                        "Spread", "Density", "Quality", "Diffusion", "Scale",
                    ):
                        budget.add(rv_props, field, r.f32())
                    exports.append({
                        "ObjectName": f"STMG:DiffuseReverberator:0x{rev_id:08X}",
                        "Kind": "STMG",
                        "Class": "DiffuseReverberator",
                        "Id": rev_id,
                        "Properties": rv_props,
                    })
        else:
            num_textures = r.u32()
            r.check_count(num_textures, 28)
            seen_textures = set()
            for _ in range(num_textures):
                if budget.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                tex_id = r.u32()
                if tex_id in seen_textures:
                    raise UnpackError("Native STMG Acoustic Texture identity is duplicated")
                seen_textures.add(tex_id)
                token = f"0x{tex_id:08X}"
                tx_props = {}
                budget.add(tx_props, "ulID", tex_id)
                budget.add(tx_props, "fAbsorptionOffset", r.f32())
                budget.add(tx_props, "fAbsorptionLow", r.f32())
                budget.add(tx_props, "fAbsorptionMidLow", r.f32())
                budget.add(tx_props, "fAbsorptionMidHigh", r.f32())
                budget.add(tx_props, "fAbsorptionHigh", r.f32())
                budget.add(tx_props, "fScattering", r.f32())
                exports.append({
                    "ObjectName": f"STMG:AcousticTexture:{token}",
                    "Kind": "STMG",
                    "Class": "AcousticTexture",
                    "Id": tex_id,
                    "Properties": tx_props,
                })

    if r.pos != r.end:
        raise _DecodeError(f"STMG unparsed trailing bytes: {r.remaining}")
    if len(exports) > MAX_BNK_OBJECTS:
        raise UnpackError("Native STMG object count exceeds the safety limit")
    return exports


def decode_envs_chunk(
    payload: Any,
    bank_version: int,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
) -> List[Dict[str, Any]]:
    """Decode the environment curves or the reference to their attenuation object."""
    bank_version = layout_version(bank_version)
    r = _BinaryReader(payload, endian=endian, start=start, end=end)
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)
    if bank_version >= 172:
        # Environmental curves moved to an Attenuation object. A zero ID means unassigned.
        if r.remaining != 4:
            raise _DecodeError(f"Expected a 4-byte ENVS attenuation ID, got {r.remaining} bytes")
        reference: Dict[str, Any] = {}
        budget.add(reference, "uAttenuationID", r.u32())
        return [{
            "ObjectName": "ENVS:Attenuation",
            "Kind": "ENVS",
            "Class": "EnvSettings",
            "Properties": reference,
        }]
    if bank_version <= 89:
        max_x, max_y = 2, 2
    elif bank_version <= 150:
        max_x, max_y = 2, 3
    else:
        max_x, max_y = 4, 3

    scaling_table = curve_scaling_table(bank_version)
    exports: List[Dict[str, Any]] = []
    for i in range(max_x):
        for j in range(max_y):
            x_name = ENVS_X_NAMES[i]
            y_name = ENVS_Y_NAMES[j]
            props: Dict[str, Any] = {}
            budget.add(props, "bCurveEnabled", r.u8())
            budget.add(props, "eCurveScaling", format_enum(r.u8(), scaling_table))
            n_pts = r.u16()
            r.check_count(n_pts, 12)
            budget.add(props, "ulCurveSize", n_pts)
            for k in range(n_pts):
                budget.add(props, f"aPoints.AkRTPCGraphPoint[{k}].From", r.f32())
                budget.add(props, f"aPoints.AkRTPCGraphPoint[{k}].To", r.f32())
                budget.add(
                    props,
                    f"aPoints.AkRTPCGraphPoint[{k}].Interp",
                    format_enum(r.u32(), CURVE_INTERP_NAMES),
                )
            exports.append({
                "ObjectName": f"ENVS:{x_name}:{y_name}",
                "Kind": "ENVS",
                "Class": "EnvSettingsCurve",
                "Properties": props,
            })
    if r.pos != r.end:
        raise _DecodeError(f"ENVS unparsed trailing bytes: {r.remaining}")
    return exports


def decode_stid_chunk(
    payload: Any,
    bank_version: int,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
) -> List[Dict[str, Any]]:
    """Decode an STID (StringMappingChunk) BankID -> FileName table."""
    if layout_version(bank_version) <= 26:
        raise _DecodeError("Legacy pre-v27 STID tree format is unsupported")
    r = _BinaryReader(payload, endian=endian, start=start, end=end)
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)
    ui_type = r.u32()
    count = r.u32()
    r.check_count(count, 5)
    exports: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for _ in range(count):
        bank_id = r.u32()
        filename = r.lstr8()
        base = f"STID:Bank:0x{bank_id:08X}"
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        obj_name = base if occ == 0 else f"{base}:duplicate{occ}"
        props: Dict[str, Any] = {}
        budget.add(props, "uiType", format_enum(ui_type, STRING_MAPPING_TYPE_NAMES))
        budget.add(props, "bankID", bank_id)
        budget.add(props, "FileName", filename)
        exports.append({
            "ObjectName": obj_name,
            "Kind": "STID",
            "Class": "StringMapping",
            "Id": bank_id,
            "Properties": props,
        })
    if r.pos != r.end:
        raise _DecodeError(f"STID unparsed trailing bytes: {r.remaining}")
    return exports


def decode_plat_chunk(
    payload: Any,
    bank_version: int,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
) -> List[Dict[str, Any]]:
    """Decode a PLAT (CustomPlatformChunk) platform name."""
    bank_version = layout_version(bank_version)
    r = _BinaryReader(payload, endian=endian, start=start, end=end)
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)
    platform_name = r.lstr32() if bank_version <= 136 else r.cstr()
    if r.pos != r.end:
        raise _DecodeError(f"PLAT unparsed trailing bytes: {r.remaining}")
    props: Dict[str, Any] = {}
    budget.add(props, "pCustomPlatformName", platform_name)
    return [{
        "ObjectName": "PLAT:CustomPlatform",
        "Kind": "PLAT",
        "Class": "CustomPlatform",
        "Properties": props,
    }]


def decode_init_chunk(
    payload: Any,
    bank_version: int,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
) -> List[Dict[str, Any]]:
    """Decode an INIT (PluginChunk) registered plugin DLL list."""
    bank_version = layout_version(bank_version)
    r = _BinaryReader(payload, endian=endian, start=start, end=end)
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)
    count = r.u32()
    r.check_count(count, 5)
    exports: List[Dict[str, Any]] = []
    seen: Dict[str, int] = {}
    for _ in range(count):
        plugin_id = r.u32()
        dll_name = r.lstr32() if bank_version <= 136 else r.cstr()
        base = f"INIT:Plugin:0x{plugin_id:08X}"
        occ = seen.get(base, 0)
        seen[base] = occ + 1
        obj_name = base if occ == 0 else f"{base}:duplicate{occ}"
        props: Dict[str, Any] = {}
        budget.add(props, "ulPluginID", format_plugin_id(plugin_id))
        budget.add(props, "pDLLName", dll_name)
        exports.append({
            "ObjectName": obj_name,
            "Kind": "INIT",
            "Class": "PluginRegistration",
            "Id": plugin_id,
            "Properties": props,
        })
    if r.pos != r.end:
        raise _DecodeError(f"INIT unparsed trailing bytes: {r.remaining}")
    return exports


AUXILIARY_CHUNK_DECODERS: Tuple[Tuple[str, Callable[..., List[Dict[str, Any]]]], ...] = (
    ("STMG", decode_stmg_chunk),
    ("ENVS", decode_envs_chunk),
    ("STID", decode_stid_chunk),
    ("PLAT", decode_plat_chunk),
    ("INIT", decode_init_chunk),
)
