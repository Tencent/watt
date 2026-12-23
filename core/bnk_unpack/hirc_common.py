"""Shared Wwise HIRC binary sub-structure decoders.

Decodes reusable Wwise structures embedded across HIRC classes:
property bundles, RTPC curves, state chunks, bank source media headers,
FX slot tables, positioning/3D automation paths, aux/advanced settings,
NodeBaseParams, child/exception lists, decision trees, and music node params.
"""
from __future__ import annotations

import math
import struct
from typing import Any, Dict, List, Optional, Tuple

from .binary import _BinaryReader, _DecodeError, _PropertyBudget, _clean_f32
from .plugins import decode_plugin_params
from .schema import (
    AUX_BITS,
    BELOW_THRESHOLD_BEHAVIOR_NAMES,
    CURVE_INTERP_NAMES,
    ENTRY_TYPE_NAMES,
    FX_CHUNK_BITS_V150,
    JUMP_TO_SEL_TYPE_NAMES,
    LEGACY_POSITIONING_TYPE_NAMES,
    MUSIC_NODE_FLAGS,
    MUSIC_RS_TYPE_NAMES,
    PATH_MODE_NAMES,
    POSITIONING_TYPE_3D_NAMES,
    SOURCE_BITS_V112,
    SOURCE_BITS_V113,
    SPATIALIZATION_MODE_NAMES,
    SPEAKER_PANNING_TYPE_NAMES,
    SYNC_TYPE_NAMES,
    UINT_PROP_NAMES,
    VIRTUAL_QUEUE_BEHAVIOR_NAMES,
    curve_scaling_table,
    format_bitflags,
    format_enum,
    format_plugin_id,
    prop_name,
    rtpc_accum_table,
    rtpc_param_table,
    rtpc_type_table,
    stream_type_table,
)
from .types import MAX_DECISION_TREE_DEPTH, ScanCancelled


def _decode_union_u32(raw: int, prop_label: Optional[str]) -> Any:
    """Decode a 32-bit AkPropValue union as uint32 or IEEE-754 f32."""
    if prop_label in UINT_PROP_NAMES:
        return raw
    fval = struct.unpack("<f", struct.pack("<I", raw))[0]
    if raw != 0 and ((raw & 0x7F800000) == 0 or not math.isfinite(fval)):
        return raw
    return _clean_f32(fval, raw)


def _format_fade_bitvector(value: int) -> Any:
    curve = value & 0x1F
    label = CURVE_INTERP_NAMES.get(curve)
    if label is None:
        return value
    extra = value & ~0x1F
    if extra:
        return f"{value} | 0x{value:02X} [eFadeCurve={label}, flags=0x{extra:02X}]"
    return f"{value} | 0x{value:02X} [eFadeCurve={label}]"


def _read_prop_bundle(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    ranged: bool = False,
    modulator: bool = False,
) -> None:
    count = r.u8()
    r.check_count(count, 9 if ranged else 5)
    pids = [r.u8() for _ in range(count)]
    if ranged:
        for i, pid in enumerate(pids):
            name = prop_name(pid, ver, modulator=modulator)
            fallback = f"ModulatorProp_{pid}" if modulator else f"Prop_{pid}"
            pid_display = f"{pid} [{name}]" if name else fallback
            lo = _decode_union_u32(r.u32(), name)
            hi = _decode_union_u32(r.u32(), name)
            budget.add(props, f"{prefix}.AkPropBundle[{i}].pID", pid_display)
            budget.add(props, f"{prefix}.AkPropBundle[{i}].min", lo)
            budget.add(props, f"{prefix}.AkPropBundle[{i}].max", hi)
        return
    for i, pid in enumerate(pids):
        name = prop_name(pid, ver, modulator=modulator)
        fallback = f"ModulatorProp_{pid}" if modulator else f"Prop_{pid}"
        pid_display = f"{pid} [{name}]" if name else fallback
        val = _decode_union_u32(r.u32(), name)
        budget.add(props, f"{prefix}.AkPropBundle[{i}].pID", pid_display)
        budget.add(props, f"{prefix}.AkPropBundle[{i}].pValue", val)


def _read_rtpc_graph(
    r: _BinaryReader,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    count: Optional[int] = None,
    list_name: str = "pRTPCMgr",
    emit_size: bool = True,
) -> None:
    ul_size = r.u16() if count is None else count
    r.check_count(ul_size, 12)
    if emit_size:
        budget.add(props, f"{prefix}.ulSize", ul_size)
    for j in range(ul_size):
        x = r.f32()
        y = r.f32()
        interp = r.u32()
        p = f"{prefix}.{list_name}.AkRTPCGraphPoint[{j}]"
        budget.add(props, f"{p}.From", x)
        budget.add(props, f"{p}.To", y)
        budget.add(props, f"{p}.Interp", format_enum(interp, CURVE_INTERP_NAMES))


def _read_initial_rtpc(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    param_table: Optional[Dict[int, str]] = None,
) -> None:
    count = r.u16()
    r.check_count(count, 15 if ver <= 89 else 14)
    budget.add(props, f"{prefix}.ulNumRTPC", count)
    type_table = rtpc_type_table(ver)
    accum_table = rtpc_accum_table(ver)
    if param_table is None:
        param_table = rtpc_param_table(ver)
    scaling_table = curve_scaling_table(ver)
    for i in range(count):
        ep = f"{prefix}.pRTPCMgr.RTPC[{i}]"
        budget.add(props, f"{ep}.RTPCID", r.u32())
        if ver <= 89:
            param_id = r.u32()
        else:
            budget.add(props, f"{ep}.rtpcType", format_enum(r.u8(), type_table))
            budget.add(props, f"{ep}.rtpcAccum", format_enum(r.u8(), accum_table))
            param_id = r.u8() if ver <= 113 else r.varint()
        budget.add(props, f"{ep}.ParamID", format_enum(param_id, param_table))
        budget.add(props, f"{ep}.rtpcCurveID", r.u32())
        budget.add(props, f"{ep}.eScaling", format_enum(r.u8(), scaling_table))
        _read_rtpc_graph(r, ep, props, budget)


def _read_state_chunk(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    param_table: Optional[Dict[int, str]] = None,
) -> None:
    if param_table is None:
        param_table = rtpc_param_table(ver)
    if ver > 122:
        n_props = r.varint()
        r.check_count(n_props, 3 if ver > 126 else 2)
        accum_table = rtpc_accum_table(ver)
        for i in range(n_props):
            pid = r.varint()
            accum = r.u8()
            budget.add(props, f"{prefix}.stateProps[{i}].id", format_enum(pid, param_table))
            budget.add(props, f"{prefix}.stateProps[{i}].accumType", format_enum(accum, accum_table))
            if ver > 126:
                budget.add(props, f"{prefix}.stateProps[{i}].inDb", r.u8())
        n_groups = r.varint()
    else:
        n_groups = r.u32()
    r.check_count(n_groups, 10 if ver >= 172 else (6 if ver > 122 else 7))
    for gi in range(n_groups):
        sg_id = r.u32()
        gp = f"{prefix}.pStateGroups[{gi}]"
        budget.add(props, f"{gp}.ulStateGroupID", sg_id)
        if ver >= 172:
            budget.add(props, f"{gp}.ulStateGroupHash", r.u32())
        sync_type = r.u8()
        n_states = r.varint() if ver > 122 else r.u16()
        r.check_count(n_states, 6 if ver >= 150 else 8)
        budget.add(props, f"{gp}.eStateSyncType", format_enum(sync_type, SYNC_TYPE_NAMES))
        for si in range(n_states):
            st_id = r.u32()
            budget.add(props, f"{gp}.states[{si}].ulStateID", st_id)
            if ver >= 150:
                c_p = r.u16()
                r.check_count(c_p, 6)
                pids = [r.u16() for _ in range(c_p)]
                for pi, pid in enumerate(pids):
                    name = param_table.get(pid)
                    pid_display = f"{pid} [{name}]" if name else f"Prop_{pid}"
                    budget.add(props, f"{gp}.states[{si}].pProps.AkPropBundle[{pi}].pID", pid_display)
                    budget.add(props, f"{gp}.states[{si}].pProps.AkPropBundle[{pi}].pValue", r.f32())
            else:
                budget.add(props, f"{gp}.states[{si}].ulStateInstanceID", r.u32())


def _read_bank_source_data(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    plugin_id = r.u32()
    stream_type = r.u32() if ver <= 89 else r.u8()
    source_id = r.u32()

    budget.add(props, f"{prefix}.ulPluginID", format_plugin_id(plugin_id))
    budget.add(props, f"{prefix}.StreamType", format_enum(stream_type, stream_type_table(ver)))
    budget.add(props, f"{prefix}.sourceID", source_id)

    if ver <= 88:
        budget.add(props, f"{prefix}.uFileID", r.u32())
        if stream_type != 1:
            budget.add(props, f"{prefix}.uFileOffset", r.u32())
            budget.add(props, f"{prefix}.uInMemoryMediaSize", r.u32())
    elif ver <= 89:
        budget.add(props, f"{prefix}.uFileID", r.u32())
        if stream_type != 1:
            budget.add(props, f"{prefix}.uFileOffset", r.u32())
        budget.add(props, f"{prefix}.uInMemoryMediaSize", r.u32())
    elif ver <= 112:
        budget.add(props, f"{prefix}.uFileID", r.u32())
        if stream_type != 2:
            budget.add(props, f"{prefix}.uFileOffset", r.u32())
        budget.add(props, f"{prefix}.uInMemoryMediaSize", r.u32())
    elif ver <= 150:
        budget.add(props, f"{prefix}.uInMemoryMediaSize", r.u32())
    else:
        # Wwise 2024.1+ (v152/v154/v172/v176) stores cacheID before uInMemoryMediaSize.
        budget.add(props, f"{prefix}.uCacheID", r.u32())
        budget.add(props, f"{prefix}.uInMemoryMediaSize", r.u32())

    source_bits = r.u8()
    bits_layout = SOURCE_BITS_V112 if ver <= 112 else SOURCE_BITS_V113
    budget.add(props, f"{prefix}.uSourceBits", format_bitflags(source_bits, bits_layout))

    plugin_type = plugin_id & 0x0F
    has_param = (plugin_type in (2, 5)) if ver <= 126 else (plugin_type == 2)
    if has_param:
        u_size = r.u32()
        budget.add(props, f"{prefix}.uPluginParamSize", u_size)
        if u_size > 0:
            decode_plugin_params(r, plugin_id, u_size, ver, prefix, props, budget)


def _read_effect_slots(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    """Read CAkEffectSlots / AkOwnedEffectSlots (used by Bus v136+ and AudioDevice v140+)."""
    u_num_fx = r.u8()
    budget.add(props, f"{prefix}.uNumFx", u_num_fx)
    if u_num_fx > 0:
        bypass_key = "bitsFXBypass" if ver <= 145 else "bBypassAll"
        budget.add(props, f"{prefix}.{bypass_key}", r.u8())
        r.check_count(u_num_fx, 7 if ver <= 145 else 6)
        for i in range(u_num_fx):
            idx = r.u8()
            fx_id = r.u32()
            budget.add(props, f"{prefix}.pFXChunk[{i}].uFXIndex", idx)
            budget.add(props, f"{prefix}.pFXChunk[{i}].fxID", fx_id)
            if ver <= 145:
                budget.add(props, f"{prefix}.pFXChunk[{i}].bIsShareSet", r.u8())
                budget.add(props, f"{prefix}.pFXChunk[{i}].bIsRendered", r.u8())
            else:
                budget.add(
                    props,
                    f"{prefix}.pFXChunk[{i}].bitVector",
                    format_bitflags(r.u8(), FX_CHUNK_BITS_V150),
                )


def _read_node_initial_fx(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    override_fx = r.u8()
    budget.add(props, f"{prefix}.bIsOverrideParentFX", override_fx)
    _read_effect_slots(r, ver, prefix, props, budget)
    if ver > 136:
        ov_meta = r.u8()
        n_meta = r.u8()
        r.check_count(n_meta, 6)
        budget.add(props, f"{prefix}.bIsOverrideParentMetadata", ov_meta)
        budget.add(props, f"{prefix}.uNumFxMetadata", n_meta)
        for i in range(n_meta):
            idx = r.u8()
            fx_id = r.u32()
            is_ss = r.u8()
            budget.add(props, f"{prefix}.pFXChunkMetadata[{i}].uFXIndex", idx)
            budget.add(props, f"{prefix}.pFXChunkMetadata[{i}].fxID", fx_id)
            budget.add(props, f"{prefix}.pFXChunkMetadata[{i}].bIsShareSet", is_ss)


def _format_positioning_bits(bits_pos: int, ver: int) -> str:
    parts: List[str] = []
    if bits_pos & 0x01:
        parts.append("bPositioningInfoOverrideParent")
    if ver > 129:
        if bits_pos & 0x02:
            parts.append("bHasListenerRelativeRouting")
        panner = (bits_pos >> 2) & 0x03
        pos3d = (bits_pos >> 5) & 0x03
        parts.append(f"ePannerType={SPEAKER_PANNING_TYPE_NAMES.get(panner, panner)}")
        parts.append(f"e3DPositionType={POSITIONING_TYPE_3D_NAMES.get(pos3d, pos3d)}")
    elif ver > 122:
        if bits_pos & 0x10:
            parts.append("cbIs3DPositioningAvailable")
    elif ver > 89:
        if bits_pos & 0x08:
            parts.append("cbIs3DPositioningAvailable")
    else:
        if bits_pos & 0x02:
            parts.append("bHasListenerRelativeRouting")
    return f"{bits_pos} | 0x{bits_pos:02X} [{', '.join(parts) if parts else 'None'}]"


def _format_3d_bits(bits_3d: int, ver: int) -> str:
    parts: List[str] = []
    if ver <= 126:
        spat = bits_3d & 0x01
    else:
        spat = bits_3d & 0x03
    parts.append(f"eSpatializationMode={SPATIALIZATION_MODE_NAMES.get(spat, spat)}")
    if ver <= 132:
        if bits_3d & 0x08:
            parts.append("bHoldEmitterPosAndOrient")
        if bits_3d & 0x10:
            parts.append("bHoldListenerOrient")
    else:
        if bits_3d & 0x08:
            parts.append("bEnableAttenuation")
        if bits_3d & 0x10:
            parts.append("bHoldEmitterPosAndOrient")
        if bits_3d & 0x20:
            parts.append("bHoldListenerOrient")
        if ver >= 135 and (bits_3d & 0x40):
            parts.append("bEnableDiffraction")
    return f"{bits_3d} | 0x{bits_3d:02X} [{', '.join(parts)}]"


def _read_positioning_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    bits_pos = r.u8()
    budget.add(props, f"{prefix}.uBitsPositioning", _format_positioning_bits(bits_pos, ver))
    has_positioning = bool(bits_pos & 0x01)
    if not has_positioning:
        return

    has_3d = False
    if ver <= 72:
        cb_3d = r.u8()
        budget.add(props, f"{prefix}.cbIs3DPositioningAvailable", cb_3d)
        has_3d = bool(cb_3d)
        if not has_3d:
            budget.add(props, f"{prefix}.bIsPannerEnabled", r.u8())
    elif ver <= 89:
        cb_2d = r.u8()
        cb_3d = r.u8()
        budget.add(props, f"{prefix}.cbIs2DPositioningAvailable", cb_2d)
        budget.add(props, f"{prefix}.cbIs3DPositioningAvailable", cb_3d)
        has_3d = bool(cb_3d)
        if cb_2d:
            budget.add(props, f"{prefix}.bPositioningEnablePanner", r.u8())
    elif ver <= 122:
        has_3d = bool((bits_pos >> 3) & 1)
    elif ver <= 129:
        has_3d = bool((bits_pos >> 4) & 1)
    else:
        has_3d = bool((bits_pos >> 1) & 1)

    if not has_3d:
        return

    e_type = 0
    bits_3d = 0
    if ver <= 89:
        e_type = r.u32()
        budget.add(props, f"{prefix}.eType", format_enum(e_type, LEGACY_POSITIONING_TYPE_NAMES))
        budget.add(props, f"{prefix}.uAttenuationID", r.u32())
        budget.add(props, f"{prefix}.bIsSpatialized", r.u8())
    elif ver <= 129:
        bits_3d = r.u8()
        budget.add(props, f"{prefix}.uBits3d", _format_3d_bits(bits_3d, ver))
        budget.add(props, f"{prefix}.uAttenuationID", r.u32())
    else:
        bits_3d = r.u8()
        budget.add(props, f"{prefix}.uBits3d", _format_3d_bits(bits_3d, ver))

    has_dynamic = False
    if ver <= 72:
        has_automation = e_type == 2
        has_dynamic = e_type == 3
    elif ver <= 89:
        has_automation = (e_type & 3) != 1
        has_dynamic = not has_automation
    elif ver <= 122:
        has_automation = (bits_3d & 3) != 1
    elif ver <= 126:
        has_automation = ((bits_3d >> 4) & 1) != 1
    elif ver <= 129:
        has_automation = ((bits_3d >> 6) & 1) != 1
    else:
        # Wwise 2018.1+ (v132+): e3DPositionType lives in bits 5-6 of uBitsPositioning.
        has_automation = ((bits_pos >> 5) & 0x03) != 0

    if has_dynamic:
        budget.add(props, f"{prefix}.bIsDynamic", r.u8())

    if has_automation:
        if ver <= 89:
            budget.add(props, f"{prefix}.ePathMode", format_enum(r.u32(), PATH_MODE_NAMES))
            budget.add(props, f"{prefix}.bIsLooping", r.u8())
            budget.add(props, f"{prefix}.TransitionTime", r.i32())
            budget.add(props, f"{prefix}.bFollowOrientation", r.u8())
        else:
            budget.add(props, f"{prefix}.ePathMode", format_enum(r.u8(), PATH_MODE_NAMES))
            budget.add(props, f"{prefix}.TransitionTime", r.i32())

        n_verts = r.u32()
        r.check_count(n_verts, 16)
        budget.add(props, f"{prefix}.ulNumVertices", n_verts)
        for i in range(n_verts):
            vp = f"{prefix}.pVertices[{i}]"
            budget.add(props, f"{vp}.Vertex.X", r.f32())
            budget.add(props, f"{vp}.Vertex.Y", r.f32())
            budget.add(props, f"{vp}.Vertex.Z", r.f32())
            budget.add(props, f"{vp}.Duration", r.i32())

        n_pl = r.u32()
        r.check_count(n_pl, 16 if ver <= 89 else 20)
        budget.add(props, f"{prefix}.ulNumPlayListItem", n_pl)
        for i in range(n_pl):
            pp = f"{prefix}.pPlayListItems[{i}]"
            budget.add(props, f"{pp}.ulVerticesOffset", r.u32())
            budget.add(props, f"{pp}.iNumVertices", r.u32())
        for i in range(n_pl):
            ap = f"{prefix}.Params[{i}]"
            budget.add(props, f"{ap}.fXRange", r.f32())
            budget.add(props, f"{ap}.fYRange", r.f32())
            if ver > 89:
                budget.add(props, f"{ap}.fZRange", r.f32())


def _read_aux_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    if ver <= 65:
        return
    if ver <= 89:
        budget.add(props, f"{prefix}.bOverrideGameAuxSends", r.u8())
        budget.add(props, f"{prefix}.bUseGameAuxSends", r.u8())
        budget.add(props, f"{prefix}.bOverrideUserAuxSends", r.u8())
        has_aux_byte = r.u8()
        budget.add(props, f"{prefix}.bHasAux", has_aux_byte)
        has_aux = has_aux_byte != 0
    else:
        bits = r.u8()
        budget.add(props, f"{prefix}.byBitVector", format_bitflags(bits, AUX_BITS))
        has_aux = bool(bits & 0x08)
    if has_aux:
        for i in range(4):
            budget.add(props, f"{prefix}.auxID[{i}]", r.u32())
    if ver >= 135:
        budget.add(props, f"{prefix}.reflectionsAuxBus", r.u32())


def _read_adv_settings(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    if ver <= 89:
        budget.add(props, f"{prefix}.eVirtualQueueBehavior", format_enum(r.u8(), VIRTUAL_QUEUE_BEHAVIOR_NAMES))
        budget.add(props, f"{prefix}.bKillNewest", r.u8())
        budget.add(props, f"{prefix}.bUseVirtualBehavior", r.u8())
        budget.add(props, f"{prefix}.u16MaxNumInstance", r.u16())
        budget.add(props, f"{prefix}.bIsGlobalLimit", r.u8())
        budget.add(props, f"{prefix}.eBelowThresholdBehavior", format_enum(r.u8(), BELOW_THRESHOLD_BEHAVIOR_NAMES))
        budget.add(props, f"{prefix}.bIsMaxNumInstOverrideParent", r.u8())
        budget.add(props, f"{prefix}.bIsVVoicesOptOverrideParent", r.u8())
        if ver > 72:
            budget.add(props, f"{prefix}.bOverrideHdrEnvelope", r.u8())
            budget.add(props, f"{prefix}.bOverrideAnalysis", r.u8())
            budget.add(props, f"{prefix}.bNormalizeLoudness", r.u8())
            budget.add(props, f"{prefix}.bEnableEnvelope", r.u8())
        return
    # Keep raw uint8 values on AdvSettingsParams.byBitVector (#1 and #2) so
    # tools/p4_asset_diff/semantics.py and downstream consumers stay exact.
    budget.add(props, f"{prefix}.byBitVector", r.u8())
    budget.add(props, f"{prefix}.eVirtualQueueBehavior", format_enum(r.u8(), VIRTUAL_QUEUE_BEHAVIOR_NAMES))
    budget.add(props, f"{prefix}.u16MaxNumInstance", r.u16())
    budget.add(props, f"{prefix}.eBelowThresholdBehavior", format_enum(r.u8(), BELOW_THRESHOLD_BEHAVIOR_NAMES))
    budget.add(props, f"{prefix}.byBitVector", r.u8())


def _read_node_base_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    has_feedback: bool = False,
) -> None:
    _read_node_initial_fx(r, ver, f"{prefix}.NodeInitialFxParams", props, budget)
    if 90 <= ver <= 145:
        budget.add(props, f"{prefix}.bOverrideAttachmentParams", r.u8())
    budget.add(props, f"{prefix}.OverrideBusId", r.u32())
    budget.add(props, f"{prefix}.DirectParentID", r.u32())
    if ver <= 89:
        budget.add(props, f"{prefix}.bPriorityOverrideParent", r.u8())
        budget.add(props, f"{prefix}.bPriorityApplyDistFactor", r.u8())
    else:
        # Keep raw uint8 value on NodeBaseParams.byBitVector for semantics.py.
        budget.add(props, f"{prefix}.byBitVector", r.u8())
    _read_prop_bundle(r, ver, f"{prefix}.NodeInitialParams.pProps", props, budget, ranged=False)
    _read_prop_bundle(r, ver, f"{prefix}.NodeInitialParams.pRangedProps", props, budget, ranged=True)
    _read_positioning_params(r, ver, f"{prefix}.PositioningParams", props, budget)
    _read_aux_params(r, ver, f"{prefix}.AuxParams", props, budget)
    _read_adv_settings(r, ver, f"{prefix}.AdvSettingsParams", props, budget)
    _read_state_chunk(r, ver, f"{prefix}.StateChunk", props, budget)
    _read_initial_rtpc(r, ver, f"{prefix}.InitialRTPC", props, budget)
    if ver <= 126 and has_feedback:
        budget.add(props, f"{prefix}.FeedbackInfo.usBusId", r.u32())


def _read_children(
    r: _BinaryReader,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    count = r.u32()
    r.check_count(count, 4)
    budget.add(props, f"{prefix}.ulNumChilds", count)
    for i in range(count):
        budget.add(props, f"{prefix}.ulChildID[{i}]", r.u32())


def _read_except_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    count = r.varint() if ver > 122 else r.u32()
    r.check_count(count, 4 if ver <= 65 else 5)
    budget.add(props, f"{prefix}.ulExceptionListSize", count)
    for i in range(count):
        budget.add(props, f"{prefix}.pExceptionList[{i}].ulID", r.u32())
        if ver > 65:
            budget.add(props, f"{prefix}.pExceptionList[{i}].bIsBus", r.u8())


def _read_decision_tree(
    r: _BinaryReader,
    tree_bytes: int,
    max_depth: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    """Resolve child indices before emitting any properties from the node array."""
    if not tree_bytes:
        return
    node = struct.Struct(f"{r.endian}IHHHH")
    count, remainder = divmod(tree_bytes, node.size)
    if remainder:
        raise _DecodeError(f"Invalid AkDecisionTree size {tree_bytes}")
    r.check_count(count, node.size)
    root = f"{prefix}.AkDecisionTree.pNodes"
    paths: Dict[int, Tuple[str, bool]] = {}

    def visit(index: int, depth: int, path: str) -> None:
        if depth > MAX_DECISION_TREE_DEPTH or index in paths:
            raise _DecodeError("Invalid AkDecisionTree depth or repeated node")
        if len(paths) % 256 == 0 and budget.is_cancelled():
            raise ScanCancelled("Scan cancelled")
        # The union is either two ordered uint16s or a single audio node ID.
        # Some branches end before the last argument (wildcards).
        _, first, size, _, _ = node.unpack_from(r.buf, r.pos + index * node.size)
        branch = depth < max_depth and 0 < first < count and 0 < size <= count - first
        paths[index] = (path, branch)
        if branch:
            for child in range(size):
                visit(first + child, depth + 1, f"{path}.pNodes[{child}]")

    try:
        visit(0, 0, f"{root}[0]")
    except _DecodeError:
        paths.clear()
    # An irregular tree still has fixed-width records. Preserve the union as
    # raw data instead of inventing links or mixing flat and nested paths.
    nested = len(paths) == count
    for i in range(count):
        path, branch = paths[i] if nested else (f"{root}[{i}]", False)
        budget.add(props, f"{path}.key", r.u32())
        if branch:
            budget.add(props, f"{path}.children.uIdx", r.u16())
            budget.add(props, f"{path}.children.uCount", r.u16())
        else:
            field = "audioNodeId" if nested else "idOrChildren"
            budget.add(props, f"{path}.{field}", r.u32())
        budget.add(props, f"{path}.uWeight", r.u16())
        budget.add(props, f"{path}.uProbability", r.u16())


def _read_music_playlist_tree(
    r: _BinaryReader,
    ver: int,
    n_items: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
) -> None:
    """Decode CAkMusicRanSeqCntr pre-order playlist tree."""
    if n_items == 0:
        return
    item_min = 26 if ver <= 89 else 30
    r.check_count(n_items, item_min)
    consumed = 0

    def read_nodes(count: int, path_prefix: str, depth: int) -> None:
        nonlocal consumed
        if depth > MAX_DECISION_TREE_DEPTH:
            raise _DecodeError("MusicRanSeq playlist depth exceeds safety limit")
        for i in range(count):
            if consumed >= n_items:
                raise _DecodeError("MusicRanSeq playlist node count mismatch")
            consumed += 1
            ip = f"{path_prefix}[{i}]"
            budget.add(props, f"{ip}.SegmentID", r.u32())
            budget.add(props, f"{ip}.playlistItemID", r.u32())
            num_children = r.u32()
            budget.add(props, f"{ip}.NumChildren", num_children)
            budget.add(props, f"{ip}.eRSType", format_enum(r.u32(), MUSIC_RS_TYPE_NAMES))
            budget.add(props, f"{ip}.Loop", r.i16())
            if ver > 89:
                budget.add(props, f"{ip}.LoopMin", r.i16())
                budget.add(props, f"{ip}.LoopMax", r.i16())
            budget.add(props, f"{ip}.Weight", r.u32())
            budget.add(props, f"{ip}.wAvoidRepeatCount", r.u16())
            budget.add(props, f"{ip}.bIsUsingWeight", r.u8())
            budget.add(props, f"{ip}.bIsShuffle", r.u8())
            if num_children > 0:
                read_nodes(num_children, f"{ip}.pPlayList", depth + 1)

    read_nodes(1, f"{prefix}.pPlayList", 0)
    if consumed != n_items:
        raise _DecodeError(f"MusicRanSeq playlist consumed {consumed}/{n_items} items")


def _read_music_node_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    has_feedback: bool = False,
) -> None:
    if ver > 89:
        budget.add(props, f"{prefix}.uFlags", format_bitflags(r.u8(), MUSIC_NODE_FLAGS))
    _read_node_base_params(
        r, ver, f"{prefix}.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    _read_children(r, f"{prefix}.Children", props, budget)
    budget.add(props, f"{prefix}.AkMeterInfo.fGridPeriod", r.f64())
    budget.add(props, f"{prefix}.AkMeterInfo.fGridOffset", r.f64())
    budget.add(props, f"{prefix}.AkMeterInfo.fTempo", r.f32())
    budget.add(props, f"{prefix}.AkMeterInfo.uTimeSigNumBeatsBar", r.u8())
    budget.add(props, f"{prefix}.AkMeterInfo.uTimeSigBeatValue", r.u8())
    budget.add(props, f"{prefix}.bMeterInfoFlag", r.u8())
    n_stingers = r.u32()
    r.check_count(n_stingers, 20 if ver <= 62 else 24)
    budget.add(props, f"{prefix}.NumStingers", n_stingers)
    for i in range(n_stingers):
        sp = f"{prefix}.pStingers[{i}]"
        budget.add(props, f"{sp}.TriggerID", r.u32())
        budget.add(props, f"{sp}.SegmentID", r.u32())
        budget.add(props, f"{sp}.SyncPlayAt", format_enum(r.u32(), SYNC_TYPE_NAMES))
        if ver > 62:
            budget.add(props, f"{sp}.uCueFilterHash", r.u32())
        budget.add(props, f"{sp}.DontRepeatTime", r.i32())
        budget.add(props, f"{sp}.numSegmentLookAhead", r.u32())


def _read_music_trans_node_params(
    r: _BinaryReader,
    ver: int,
    prefix: str,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    *,
    has_feedback: bool = False,
) -> None:
    _read_music_node_params(
        r, ver, f"{prefix}.MusicNodeParams", props, budget, has_feedback=has_feedback
    )
    n_rules = r.u32()
    r.check_count(n_rules, 40)
    budget.add(props, f"{prefix}.numRules", n_rules)
    for i in range(n_rules):
        rp = f"{prefix}.pRules[{i}].AkMusicTransitionRule"
        if ver <= 72:
            n_src = 1
        else:
            n_src = r.u32()
            r.check_count(n_src, 4)
        for j in range(n_src):
            budget.add(props, f"{rp}.srcID[{j}]", r.i32())
        if ver <= 72:
            n_dst = 1
        else:
            n_dst = r.u32()
            r.check_count(n_dst, 4)
        for j in range(n_dst):
            budget.add(props, f"{rp}.dstID[{j}]", r.i32())
        budget.add(props, f"{rp}.srcRule.transitionTime", r.i32())
        budget.add(props, f"{rp}.srcRule.eFadeCurve", format_enum(r.u32(), CURVE_INTERP_NAMES))
        budget.add(props, f"{rp}.srcRule.iFadeOffset", r.i32())
        budget.add(props, f"{rp}.srcRule.eSyncType", format_enum(r.u32(), SYNC_TYPE_NAMES))
        if ver > 62:
            budget.add(props, f"{rp}.srcRule.uCueFilterHash", r.u32())
        budget.add(props, f"{rp}.srcRule.bPlayPostExit", r.u8())
        budget.add(props, f"{rp}.dstRule.transitionTime", r.i32())
        budget.add(props, f"{rp}.dstRule.eFadeCurve", format_enum(r.u32(), CURVE_INTERP_NAMES))
        budget.add(props, f"{rp}.dstRule.iFadeOffset", r.i32())
        budget.add(props, f"{rp}.dstRule.uCueFilterHash", r.u32())
        budget.add(props, f"{rp}.dstRule.uJumpToID", r.u32())
        if ver > 132:
            budget.add(props, f"{rp}.dstRule.eJumpToType", format_enum(r.u16(), JUMP_TO_SEL_TYPE_NAMES))
        budget.add(props, f"{rp}.dstRule.eEntryType", format_enum(r.u16(), ENTRY_TYPE_NAMES))
        budget.add(props, f"{rp}.dstRule.bPlayPreEntry", r.u8())
        if ver > 62:
            budget.add(props, f"{rp}.dstRule.bDestMatchSourceCueName", r.u8())
        alloc_trans = r.u8()
        budget.add(props, f"{rp}.bAllocTransObjectFlag", alloc_trans)
        if ver <= 72 or alloc_trans:
            budget.add(props, f"{rp}.transObj.segmentID", r.u32())
            budget.add(props, f"{rp}.transObj.fadeInTime", r.i32())
            budget.add(props, f"{rp}.transObj.fadeInCurve", format_enum(r.u32(), CURVE_INTERP_NAMES))
            budget.add(props, f"{rp}.transObj.fadeInOffset", r.i32())
            budget.add(props, f"{rp}.transObj.fadeOutTime", r.i32())
            budget.add(props, f"{rp}.transObj.fadeOutCurve", format_enum(r.u32(), CURVE_INTERP_NAMES))
            budget.add(props, f"{rp}.transObj.fadeOutOffset", r.i32())
            budget.add(props, f"{rp}.transObj.bPlayPreEntry", r.u8())
            budget.add(props, f"{rp}.transObj.bPlayPostExit", r.u8())
