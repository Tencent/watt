"""Per-class Wwise HIRC object decoders and dispatch table (Types 1-24)."""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from .binary import _BinaryReader, _DecodeError, _PropertyBudget
from .hirc_common import (
    _format_fade_bitvector,
    _read_aux_params,
    _read_bank_source_data,
    _read_children,
    _read_decision_tree,
    _read_effect_slots,
    _read_except_params,
    _read_initial_rtpc,
    _read_music_node_params,
    _read_music_playlist_tree,
    _read_music_trans_node_params,
    _read_node_base_params,
    _read_positioning_params,
    _read_prop_bundle,
    _read_state_chunk,
)
from .plugins import decode_plugin_params, plugin_param_table
from .schema import (
    BANK_TYPE_NAMES,
    BUS_BITS_V122,
    BUS_BITS_V125,
    BUS_HDR_BITS,
    CONTAINER_MODE_NAMES,
    CURVE_INTERP_NAMES,
    DECISION_TREE_MODE_NAMES,
    GROUP_TYPE_NAMES,
    HIRC_CLASS_BY_KIND,
    MUSIC_NODE_FLAGS,
    ON_SWITCH_MODE_NAMES,
    PAUSE_ACTION_BITS,
    RANDOM_MODE_NAMES,
    RANSEQ_BITS,
    RESUME_ACTION_BITS,
    STOP_ACTION_BITS,
    SWITCH_NODE_BITS,
    SYNC_TYPE_NAMES,
    TRANSITION_MODE_NAMES,
    VALUE_MEANING_NAMES,
    action_class_name,
    action_type_table,
    attenuation_slot_names,
    canonical_hirc_kind,
    clip_automation_table,
    curve_scaling_table,
    format_bitflags,
    format_channel_config,
    format_enum,
    format_plugin_id,
    layout_version,
    music_track_type_table,
    prop_name,
    rtpc_accum_table,
    rtpc_param_table,
    rtpc_type_table,
    state_prop_name,
)
from .types import MAX_SEMANTIC_PROPERTIES

_HircDecoder = Callable[
    [_BinaryReader, int, int, Dict[str, Any], _PropertyBudget, bool],
    str,
]


def _decode_state(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    count = r.u8() if ver <= 126 else r.u16()
    r.check_count(count, 5 if ver <= 126 else 6)
    pids = [r.u8() if ver <= 126 else r.u16() for _ in range(count)]
    for i, pid in enumerate(pids):
        name = state_prop_name(pid, ver)
        pid_display = f"{pid} [{name}]" if name else f"Prop_{pid}"
        budget.add(props, f"StateInitialValues.pProps.AkPropBundle[{i}].pID", pid_display)
        budget.add(props, f"StateInitialValues.pProps.AkPropBundle[{i}].pValue", r.f32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_sound(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_bank_source_data(r, ver, "SoundInitialValues.AkBankSourceData", props, budget)
    _read_node_base_params(
        r, ver, "SoundInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    return HIRC_CLASS_BY_KIND[kind]


def _decode_action(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    atype = r.u16()
    cls_name = action_class_name(atype, ver)
    budget.add(
        props,
        "ActionInitialValues.ulActionType",
        format_enum(atype, action_type_table(ver), hex_width=4),
    )
    if ver <= 65:
        budget.add(props, "ActionInitialValues.ulTargetID", r.u32())
    else:
        budget.add(props, "ActionInitialValues.idExt", r.u32())
        budget.add(props, "ActionInitialValues.idExt4", r.u8())
    _read_prop_bundle(r, ver, "ActionInitialValues.pProps", props, budget, ranged=False)
    _read_prop_bundle(r, ver, "ActionInitialValues.pRangedProps", props, budget, ranged=True)

    if cls_name in ("CAkActionPlay", "CAkActionPlayAndContinue", "CAkActionPlayEventUnknown"):
        budget.add(
            props,
            "ActionInitialValues.PlayActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        budget.add(props, "ActionInitialValues.PlayActionParams.bankID", r.u32())
        if ver >= 144:
            budget.add(
                props,
                "ActionInitialValues.PlayActionParams.bankType",
                format_enum(r.u32(), BANK_TYPE_NAMES),
            )
        return cls_name

    if cls_name == "CAkActionStop":
        budget.add(
            props,
            "ActionInitialValues.StopActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        if ver > 122:
            budget.add(
                props,
                "ActionInitialValues.StopActionParams.byBitVector2",
                format_bitflags(r.u8(), STOP_ACTION_BITS),
            )
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionPause":
        budget.add(
            props,
            "ActionInitialValues.PauseActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        if ver <= 62:
            budget.add(props, "ActionInitialValues.PauseActionParams.bIsMaster", r.u8())
        else:
            budget.add(
                props,
                "ActionInitialValues.PauseActionParams.byBitVector2",
                format_bitflags(r.u8(), PAUSE_ACTION_BITS),
            )
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionResume":
        budget.add(
            props,
            "ActionInitialValues.ResumeActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        if ver <= 62:
            budget.add(props, "ActionInitialValues.ResumeActionParams.bIsMaster", r.u8())
        else:
            budget.add(
                props,
                "ActionInitialValues.ResumeActionParams.byBitVector2",
                format_bitflags(r.u8(), RESUME_ACTION_BITS),
            )
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionResetPlaylist":
        budget.add(
            props,
            "ActionInitialValues.ResetPlaylistActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionMute":
        budget.add(
            props,
            "ActionInitialValues.ActiveActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionSetAKProp":
        budget.add(
            props,
            "ActionInitialValues.PropActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        budget.add(
            props,
            "ActionInitialValues.PropActionParams.eValueMeaning",
            format_enum(r.u8(), VALUE_MEANING_NAMES),
        )
        budget.add(props, "ActionInitialValues.PropActionParams.base", r.f32())
        budget.add(props, "ActionInitialValues.PropActionParams.min", r.f32())
        budget.add(props, "ActionInitialValues.PropActionParams.max", r.f32())
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionSetState":
        budget.add(props, "ActionInitialValues.ulStateGroupID", r.u32())
        budget.add(props, "ActionInitialValues.ulTargetStateID", r.u32())
        return cls_name

    if cls_name == "CAkActionSetGameParameter":
        # Both SetGameParameter (0x1300) and ResetGameParameter (0x1400) serialize
        # GameParameterActionSpecificParams followed by ExceptParams.
        budget.add(
            props,
            "ActionInitialValues.GameParamActionParams.byBitVector",
            _format_fade_bitvector(r.u8()),
        )
        if ver > 89:
            budget.add(props, "ActionInitialValues.GameParamActionParams.bBypassTransition", r.u8())
        budget.add(
            props,
            "ActionInitialValues.GameParamActionParams.eValueMeaning",
            format_enum(r.u8(), VALUE_MEANING_NAMES),
        )
        budget.add(props, "ActionInitialValues.GameParamActionParams.base", r.f32())
        budget.add(props, "ActionInitialValues.GameParamActionParams.min", r.f32())
        budget.add(props, "ActionInitialValues.GameParamActionParams.max", r.f32())
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionSetSwitch":
        budget.add(props, "ActionInitialValues.ulSwitchGroupID", r.u32())
        budget.add(props, "ActionInitialValues.ulSwitchStateID", r.u32())
        return cls_name

    if cls_name == "CAkActionSetFX":
        budget.add(props, "ActionInitialValues.SetFXActionParams.bIsAudioDeviceElement", r.u8())
        budget.add(props, "ActionInitialValues.SetFXActionParams.uSlotIndex", r.u8())
        budget.add(props, "ActionInitialValues.SetFXActionParams.uFXID", r.u32())
        budget.add(props, "ActionInitialValues.SetFXActionParams.bIsShared", r.u8())
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionBypassFX":
        budget.add(props, "ActionInitialValues.bIsBypass", r.u8())
        slot_field = "uTargetMask" if ver <= 145 else "byFxSlot"
        budget.add(props, f"ActionInitialValues.{slot_field}", r.u8())
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    if cls_name == "CAkActionSeek":
        budget.add(props, "ActionInitialValues.SeekActionParams.bIsSeekRelativeToDuration", r.u8())
        budget.add(props, "ActionInitialValues.SeekActionParams.fSeekValue", r.f32())
        budget.add(props, "ActionInitialValues.SeekActionParams.fSeekValueMin", r.f32())
        budget.add(props, "ActionInitialValues.SeekActionParams.fSeekValueMax", r.f32())
        budget.add(props, "ActionInitialValues.SeekActionParams.bSnapToNearestMarker", r.u8())
        _read_except_params(r, ver, "ActionInitialValues.ExceptParams", props, budget)
        return cls_name

    # Parameterless actions: Break, Trigger, Release, UseState, Event, Duck, PlayEvent, NoOp.
    return cls_name


def _decode_event(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    if ver >= 172:
        r.skip(7)
    n_act = r.varint() if ver > 122 else r.u32()
    r.check_count(n_act, 4)
    budget.add(props, "EventInitialValues.ulActionListSize", n_act)
    for i in range(n_act):
        budget.add(props, f"EventInitialValues.actions.Action[{i}].ulActionID", r.u32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_ranseq_cntr(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_node_base_params(
        r, ver, "RanSeqCntrInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    budget.add(props, "RanSeqCntrInitialValues.sLoopCount", r.u16())
    if ver > 72:
        budget.add(props, "RanSeqCntrInitialValues.sLoopModMin", r.u16())
        budget.add(props, "RanSeqCntrInitialValues.sLoopModMax", r.u16())
    budget.add(props, "RanSeqCntrInitialValues.fTransitionTime", r.f32())
    budget.add(props, "RanSeqCntrInitialValues.fTransitionTimeModMin", r.f32())
    budget.add(props, "RanSeqCntrInitialValues.fTransitionTimeModMax", r.f32())
    budget.add(props, "RanSeqCntrInitialValues.wAvoidRepeatCount", r.u16())
    budget.add(props, "RanSeqCntrInitialValues.eTransitionMode", format_enum(r.u8(), TRANSITION_MODE_NAMES))
    budget.add(props, "RanSeqCntrInitialValues.eRandomMode", format_enum(r.u8(), RANDOM_MODE_NAMES))
    budget.add(props, "RanSeqCntrInitialValues.eMode", format_enum(r.u8(), CONTAINER_MODE_NAMES))
    if ver <= 89:
        budget.add(props, "RanSeqCntrInitialValues.bIsUsingWeight", r.u8())
        budget.add(props, "RanSeqCntrInitialValues.bResetPlayListAtEachPlay", r.u8())
        budget.add(props, "RanSeqCntrInitialValues.bIsRestartBackward", r.u8())
        budget.add(props, "RanSeqCntrInitialValues.bIsContinuous", r.u8())
        budget.add(props, "RanSeqCntrInitialValues.bIsGlobal", r.u8())
    else:
        budget.add(
            props,
            "RanSeqCntrInitialValues.byBitVector",
            format_bitflags(r.u8(), RANSEQ_BITS),
        )
    _read_children(r, "RanSeqCntrInitialValues.Children", props, budget)
    n_pl = r.u16()
    r.check_count(n_pl, 8)
    budget.add(props, "RanSeqCntrInitialValues.CAkPlayList.ulPlayListItem", n_pl)
    for i in range(n_pl):
        budget.add(props, f"RanSeqCntrInitialValues.CAkPlayList.pPlayList[{i}].ulPlayID", r.u32())
        budget.add(props, f"RanSeqCntrInitialValues.CAkPlayList.pPlayList[{i}].weight", r.i32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_switch_cntr(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_node_base_params(
        r, ver, "SwitchCntrInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    group_type = r.u32() if ver <= 89 else r.u8()
    budget.add(props, "SwitchCntrInitialValues.eGroupType", format_enum(group_type, GROUP_TYPE_NAMES))
    budget.add(props, "SwitchCntrInitialValues.ulGroupID", r.u32())
    budget.add(props, "SwitchCntrInitialValues.ulDefaultSwitch", r.u32())
    budget.add(props, "SwitchCntrInitialValues.bIsContinuousValidation", r.u8())
    _read_children(r, "SwitchCntrInitialValues.Children", props, budget)
    n_sw = r.u32()
    r.check_count(n_sw, 8)
    for i in range(n_sw):
        sw_id = r.u32()
        n_nodes = r.u32()
        r.check_count(n_nodes, 4)
        budget.add(props, f"SwitchCntrInitialValues.SwitchList[{i}].ulSwitchID", sw_id)
        for j in range(n_nodes):
            budget.add(props, f"SwitchCntrInitialValues.SwitchList[{i}].NodeList[{j}].ulNodeID", r.u32())
    n_params = r.u32()
    min_param_bytes = 18 if ver <= 89 else (14 if ver <= 150 else 13)
    r.check_count(n_params, min_param_bytes)
    for i in range(n_params):
        pp = f"SwitchCntrInitialValues.SwitchParams[{i}]"
        budget.add(props, f"{pp}.ulNodeID", r.u32())
        if ver <= 89:
            budget.add(props, f"{pp}.bIsFirstOnly", r.u8())
            budget.add(props, f"{pp}.bContinuePlayback", r.u8())
            budget.add(props, f"{pp}.eOnSwitchMode", format_enum(r.u32(), ON_SWITCH_MODE_NAMES))
        elif ver <= 150:
            budget.add(props, f"{pp}.byBitVector", format_bitflags(r.u8(), SWITCH_NODE_BITS))
            mode_byte = r.u8()
            budget.add(props, f"{pp}.byBitVector2", format_enum(mode_byte & 0x07, ON_SWITCH_MODE_NAMES))
        else:
            # Wwise 2024.1+ (v152/v154/v172/v176) removed byBitVector2.
            budget.add(props, f"{pp}.byBitVector", format_bitflags(r.u8(), SWITCH_NODE_BITS))
        budget.add(props, f"{pp}.FadeOutTime", r.i32())
        budget.add(props, f"{pp}.FadeInTime", r.i32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_actor_mixer(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_node_base_params(
        r, ver, "ActorMixerInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    _read_children(r, "ActorMixerInitialValues.Children", props, budget)
    return HIRC_CLASS_BY_KIND[kind]


def _decode_bus(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    ov_bus = r.u32()
    budget.add(props, "BusInitialValues.OverrideBusId", ov_bus)
    if ver > 126 and ov_bus == 0:
        budget.add(props, "BusInitialValues.idDeviceShareset", r.u32())

    _read_prop_bundle(r, ver, "BusInitialValues.BusInitialParams.pProps", props, budget, ranged=False)
    if ver > 122:
        _read_positioning_params(r, ver, "BusInitialValues.BusInitialParams.PositioningParams", props, budget)
        _read_aux_params(r, ver, "BusInitialValues.BusInitialParams.AuxParams", props, budget)

    is_env_bus = False
    if ver <= 65:
        budget.add(props, "BusInitialValues.BusInitialParams.bKillNewest", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bUseVirtualBehavior", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.uMaxNumInstance", r.u16())
        budget.add(props, "BusInitialValues.BusInitialParams.bIsMaxNumInstOverrideParent", r.u8())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.uChannelConfig",
            format_channel_config(r.u16(), legacy_16bit=True),
        )
        r.skip(2)
        is_env_bus = r.u8() != 0
        budget.add(props, "BusInitialValues.BusInitialParams.bIsEnvBus", int(is_env_bus))
    elif ver <= 77:
        budget.add(props, "BusInitialValues.BusInitialParams.bKillNewest", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bUseVirtualBehavior", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.uMaxNumInstance", r.u16())
        budget.add(props, "BusInitialValues.BusInitialParams.bIsMaxNumInstOverrideParent", r.u8())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.uChannelConfig",
            format_channel_config(r.u16(), legacy_16bit=True),
        )
        r.skip(2)
    elif ver <= 89:
        budget.add(props, "BusInitialValues.BusInitialParams.bPositioningEnabled", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bPositioningEnablePanner", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bKillNewest", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bUseVirtualBehavior", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.uMaxNumInstance", r.u16())
        budget.add(props, "BusInitialValues.BusInitialParams.bIsMaxNumInstOverrideParent", r.u8())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.uChannelConfig",
            format_channel_config(r.u16(), legacy_16bit=True),
        )
        r.skip(2)
        budget.add(props, "BusInitialValues.BusInitialParams.bIsHdrBus", r.u8())
        budget.add(props, "BusInitialValues.BusInitialParams.bHdrReleaseModeExponential", r.u8())
    elif ver <= 122:
        budget.add(props, "BusInitialValues.BusInitialParams.byMainBitVector", r.u8())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.byBitVector",
            format_bitflags(r.u8(), BUS_BITS_V122),
        )
        budget.add(props, "BusInitialValues.BusInitialParams.uMaxNumInstance", r.u16())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.uChannelConfig",
            format_channel_config(r.u32()),
        )
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.byHdrBitVector",
            format_bitflags(r.u8(), BUS_HDR_BITS),
        )
    else:
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.byBitVector",
            format_bitflags(r.u8(), BUS_BITS_V125),
        )
        budget.add(props, "BusInitialValues.BusInitialParams.uMaxNumInstance", r.u16())
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.uChannelConfig",
            format_channel_config(r.u32()),
        )
        budget.add(
            props,
            "BusInitialValues.BusInitialParams.byHdrBitVector",
            format_bitflags(r.u8(), BUS_HDR_BITS),
        )

    budget.add(props, "BusInitialValues.RecoveryTime", r.i32())
    budget.add(props, "BusInitialValues.fMaxDuckVolume", r.f32())
    n_ducks = r.u32()
    r.check_count(n_ducks, 17 if ver <= 65 else 18)
    budget.add(props, "BusInitialValues.ulDucks", n_ducks)
    for i in range(n_ducks):
        dp = f"BusInitialValues.pDucks[{i}]"
        budget.add(props, f"{dp}.ulBusID", r.u32())
        budget.add(props, f"{dp}.fDuckVolume", r.f32())
        budget.add(props, f"{dp}.FadeOutTime", r.i32())
        budget.add(props, f"{dp}.FadeInTime", r.i32())
        budget.add(props, f"{dp}.eFadeCurve", format_enum(r.u8(), CURVE_INTERP_NAMES))
        if ver > 65:
            tprop = r.u8()
            tname = prop_name(tprop, ver)
            budget.add(props, f"{dp}.TargetProp", f"{tprop} | 0x{tprop:02X} [{tname}]" if tname else tprop)

    if ver <= 65 and is_env_bus:
        u_num_fx = r.u8()
        budget.add(props, "BusInitialValues.BusInitialFxParams.uNumFx", u_num_fx)
        budget.add(props, "BusInitialValues.BusInitialFxParams.bitsFXBypass", r.u8())
        r.check_count(u_num_fx, 7)
        for i in range(u_num_fx):
            budget.add(props, f"BusInitialValues.BusInitialFxParams.pFXChunk[{i}].uFXIndex", r.u8())
            budget.add(props, f"BusInitialValues.BusInitialFxParams.pFXChunk[{i}].fxID", r.u32())
            budget.add(props, f"BusInitialValues.BusInitialFxParams.pFXChunk[{i}].bIsShareSet", r.u8())
            budget.add(props, f"BusInitialValues.BusInitialFxParams.pFXChunk[{i}].bIsRendered", r.u8())
    else:
        _read_effect_slots(r, ver, "BusInitialValues.BusInitialFxParams", props, budget)

    if 90 <= ver <= 145:
        budget.add(props, "BusInitialValues.BusInitialFxParams.fxID_0", r.u32())
        budget.add(props, "BusInitialValues.BusInitialFxParams.bIsShareSet_0", r.u8())
        budget.add(props, "BusInitialValues.bOverrideAttachmentParams", r.u8())

    if ver > 136:
        n_meta = r.u8()
        r.check_count(n_meta, 6)
        budget.add(props, "BusInitialValues.uNumFxMetadata", n_meta)
        for i in range(n_meta):
            idx = r.u8()
            fx_id = r.u32()
            is_ss = r.u8()
            budget.add(props, f"BusInitialValues.pFXChunkMetadata[{i}].uFXIndex", idx)
            budget.add(props, f"BusInitialValues.pFXChunkMetadata[{i}].fxID", fx_id)
            budget.add(props, f"BusInitialValues.pFXChunkMetadata[{i}].bIsShareSet", is_ss)

    _read_initial_rtpc(r, ver, "BusInitialValues.InitialRTPC", props, budget)
    _read_state_chunk(r, ver, "BusInitialValues.StateChunk", props, budget)
    if ver <= 126 and has_feedback:
        budget.add(props, "BusInitialValues.FeedbackInfo.usBusId", r.u32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_layer_cntr(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_node_base_params(
        r, ver, "LayerCntrInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    _read_children(r, "LayerCntrInitialValues.Children", props, budget)
    n_layers = r.u32()
    r.check_count(n_layers, 14 if ver <= 89 else 15)
    rtpc_types = rtpc_type_table(ver)
    for i in range(n_layers):
        lp = f"LayerCntrInitialValues.pLayers[{i}]"
        budget.add(props, f"{lp}.ulLayerID", r.u32())
        _read_initial_rtpc(r, ver, f"{lp}.InitialRTPC", props, budget)
        budget.add(props, f"{lp}.rtpcID", r.u32())
        if ver > 89:
            budget.add(props, f"{lp}.rtpcType", format_enum(r.u8(), rtpc_types))
        n_assoc = r.u32()
        r.check_count(n_assoc, 8)
        for j in range(n_assoc):
            ap = f"{lp}.pAssociatedChildren[{j}]"
            budget.add(props, f"{ap}.ulAssociatedChildID", r.u32())
            n_pts = r.u32()
            r.check_count(n_pts, 12)
            for k in range(n_pts):
                budget.add(props, f"{ap}.AkRTPCGraphPoint[{k}].From", r.f32())
                budget.add(props, f"{ap}.AkRTPCGraphPoint[{k}].To", r.f32())
                budget.add(
                    props,
                    f"{ap}.AkRTPCGraphPoint[{k}].Interp",
                    format_enum(r.u32(), CURVE_INTERP_NAMES),
                )
    if ver > 118:
        budget.add(props, "LayerCntrInitialValues.bIsContinuousValidation", r.u8())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_music_segment(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_music_node_params(
        r, ver, "MusicSegmentInitialValues.MusicNodeParams", props, budget, has_feedback=has_feedback
    )
    budget.add(props, "MusicSegmentInitialValues.fDuration", r.f64())
    n_markers = r.u32()
    r.check_count(n_markers, 12 if ver <= 62 else 13)
    for i in range(n_markers):
        mp = f"MusicSegmentInitialValues.pArrayMarkers[{i}]"
        budget.add(props, f"{mp}.id", r.u32())
        budget.add(props, f"{mp}.fPosition", r.f64())
        if ver > 62:
            name_str = r.lstr32() if ver <= 136 else r.cstr()
            budget.add(props, f"{mp}.pszName", name_str)
    return HIRC_CLASS_BY_KIND[kind]


def _decode_music_track(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    if 90 <= ver <= 152:
        budget.add(props, "MusicTrackInitialValues.uFlags", format_bitflags(r.u8(), MUSIC_NODE_FLAGS))
    n_src = r.u32()
    r.check_count(n_src, 14)
    for i in range(n_src):
        _read_bank_source_data(r, ver, f"MusicTrackInitialValues.pSource[{i}]", props, budget)
    if ver > 152:
        # Wwise 2024.1+ (v154/v172/v176) moved uFlags after pSource.
        budget.add(props, "MusicTrackInitialValues.uFlags", format_bitflags(r.u8(), MUSIC_NODE_FLAGS))
    n_pl = r.u32()
    r.check_count(n_pl, 40)
    for i in range(n_pl):
        pp = f"MusicTrackInitialValues.pPlaylist[{i}]"
        budget.add(props, f"{pp}.trackID", r.u32())
        budget.add(props, f"{pp}.sourceID", r.u32())
        if ver > 150:
            budget.add(props, f"{pp}.cacheID", r.u32())
        if ver > 132:
            budget.add(props, f"{pp}.eventID", r.u32())
        budget.add(props, f"{pp}.fPlayAt", r.f64())
        budget.add(props, f"{pp}.fBeginTrimOffset", r.f64())
        budget.add(props, f"{pp}.fEndTrimOffset", r.f64())
        budget.add(props, f"{pp}.fSrcDuration", r.f64())
    if n_pl > 0:
        budget.add(props, "MusicTrackInitialValues.numSubTrack", r.u32())
    if ver > 62:
        n_auto = r.u32()
        r.check_count(n_auto, 12)
        auto_table = clip_automation_table(ver)
        for i in range(n_auto):
            ap = f"MusicTrackInitialValues.pItems[{i}]"
            budget.add(props, f"{ap}.uClipIndex", r.u32())
            budget.add(props, f"{ap}.eAutoType", format_enum(r.u32(), auto_table))
            n_pts = r.u32()
            r.check_count(n_pts, 12)
            for j in range(n_pts):
                budget.add(props, f"{ap}.AkRTPCGraphPoint[{j}].From", r.f32())
                budget.add(props, f"{ap}.AkRTPCGraphPoint[{j}].To", r.f32())
                budget.add(
                    props,
                    f"{ap}.AkRTPCGraphPoint[{j}].Interp",
                    format_enum(r.u32(), CURVE_INTERP_NAMES),
                )
    _read_node_base_params(
        r, ver, "MusicTrackInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    track_type = r.u32() if ver <= 89 else r.u8()
    budget.add(
        props,
        "MusicTrackInitialValues.eTrackType",
        format_enum(track_type, music_track_type_table(ver)),
    )
    if ver > 89 and track_type == 3:
        budget.add(
            props,
            "MusicTrackInitialValues.SwitchParams.eGroupType",
            format_enum(r.u8(), GROUP_TYPE_NAMES),
        )
        budget.add(props, "MusicTrackInitialValues.SwitchParams.uGroupID", r.u32())
        budget.add(props, "MusicTrackInitialValues.SwitchParams.uDefaultSwitch", r.u32())
        n_assoc = r.u32()
        r.check_count(n_assoc, 4)
        for i in range(n_assoc):
            budget.add(props, f"MusicTrackInitialValues.SwitchParams.ulSwitchAssoc[{i}]", r.u32())
        budget.add(props, "MusicTrackInitialValues.TransParams.srcFadeTime", r.i32())
        budget.add(
            props,
            "MusicTrackInitialValues.TransParams.srcFadeCurve",
            format_enum(r.u32(), CURVE_INTERP_NAMES),
        )
        budget.add(props, "MusicTrackInitialValues.TransParams.srcFadeOffset", r.i32())
        budget.add(
            props,
            "MusicTrackInitialValues.TransParams.eSyncType",
            format_enum(r.u32(), SYNC_TYPE_NAMES),
        )
        budget.add(props, "MusicTrackInitialValues.TransParams.uCueFilterHash", r.u32())
        budget.add(props, "MusicTrackInitialValues.TransParams.dstFadeTime", r.i32())
        budget.add(
            props,
            "MusicTrackInitialValues.TransParams.dstFadeCurve",
            format_enum(r.u32(), CURVE_INTERP_NAMES),
        )
        budget.add(props, "MusicTrackInitialValues.TransParams.dstFadeOffset", r.i32())
    if ver < 176:
        budget.add(props, "MusicTrackInitialValues.iLookAheadTime", r.i32())
    return HIRC_CLASS_BY_KIND[kind]


def _decode_music_switch_cntr(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_music_trans_node_params(
        r, ver, "MusicSwitchCntrInitialValues.MusicTransNodeParams", props, budget,
        has_feedback=has_feedback,
    )
    if ver <= 72:
        budget.add(props, "MusicSwitchCntrInitialValues.eGroupType", format_enum(r.u32(), GROUP_TYPE_NAMES))
        budget.add(props, "MusicSwitchCntrInitialValues.ulGroupID", r.u32())
        budget.add(props, "MusicSwitchCntrInitialValues.ulDefaultSwitch", r.u32())
        budget.add(props, "MusicSwitchCntrInitialValues.bIsContinuousValidation", r.u8())
        n_assoc = r.u32()
        r.check_count(n_assoc, 8)
        for i in range(n_assoc):
            budget.add(props, f"MusicSwitchCntrInitialValues.pAssocs[{i}].switchID", r.u32())
            budget.add(props, f"MusicSwitchCntrInitialValues.pAssocs[{i}].nodeID", r.u32())
        return HIRC_CLASS_BY_KIND[kind]

    budget.add(props, "MusicSwitchCntrInitialValues.bIsContinuePlayback", r.u8())
    u_tree_depth = r.u32()
    r.check_count(u_tree_depth, 5)
    budget.add(props, "MusicSwitchCntrInitialValues.uTreeDepth", u_tree_depth)
    for i in range(u_tree_depth):
        budget.add(props, f"MusicSwitchCntrInitialValues.Arguments[{i}].ulGroup", r.u32())
    for i in range(u_tree_depth):
        budget.add(
            props,
            f"MusicSwitchCntrInitialValues.Arguments[{i}].eGroupType",
            format_enum(r.u8(), GROUP_TYPE_NAMES),
        )
    tree_bytes = r.u32()
    budget.add(props, "MusicSwitchCntrInitialValues.uTreeDataSize", tree_bytes)
    budget.add(
        props,
        "MusicSwitchCntrInitialValues.uMode",
        format_enum(r.u8(), DECISION_TREE_MODE_NAMES),
    )
    _read_decision_tree(
        r, tree_bytes, u_tree_depth, "MusicSwitchCntrInitialValues", props, budget
    )
    return HIRC_CLASS_BY_KIND[kind]


def _decode_music_ranseq_cntr(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_music_trans_node_params(
        r, ver, "MusicRanSeqCntrInitialValues.MusicTransNodeParams", props, budget,
        has_feedback=has_feedback,
    )
    n_items = r.u32()
    budget.add(props, "MusicRanSeqCntrInitialValues.numPlaylistItems", n_items)
    _read_music_playlist_tree(
        r, ver, n_items, "MusicRanSeqCntrInitialValues", props, budget
    )
    return HIRC_CLASS_BY_KIND[kind]


def _decode_attenuation(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    if ver > 136:
        budget.add(props, "AttenuationInitialValues.bIsHeightSpreadEnabled", r.u8())
    cone = r.u8()
    budget.add(props, "AttenuationInitialValues.bIsConeEnabled", cone)
    if cone & 1:
        budget.add(props, "AttenuationInitialValues.ConeParams.fInsideDegrees", r.f32())
        budget.add(props, "AttenuationInitialValues.ConeParams.fOutsideDegrees", r.f32())
        budget.add(props, "AttenuationInitialValues.ConeParams.fOutsideVolume", r.f32())
        budget.add(props, "AttenuationInitialValues.ConeParams.LoPass", r.f32())
        if ver > 89:
            budget.add(props, "AttenuationInitialValues.ConeParams.HiPass", r.f32())
    for i, slot_name in enumerate(attenuation_slot_names(ver)):
        slot = r.i8()
        value = f"{slot} [{slot_name}]" if slot_name else slot
        budget.add(props, f"AttenuationInitialValues.curveToUse[{i}]", value)
    n_curves = r.u8()
    r.check_count(n_curves, 3)
    budget.add(props, "AttenuationInitialValues.uNumCurves", n_curves)
    scaling_table = curve_scaling_table(ver)
    for i in range(n_curves):
        cp = f"AttenuationInitialValues.Curves[{i}]"
        budget.add(props, f"{cp}.eScaling", format_enum(r.u8(), scaling_table))
        n_pts = r.u16()
        r.check_count(n_pts, 12)
        budget.add(props, f"{cp}.ulSize", n_pts)
        for j in range(n_pts):
            budget.add(props, f"{cp}.AkRTPCGraphPoint[{j}].From", r.f32())
            budget.add(props, f"{cp}.AkRTPCGraphPoint[{j}].To", r.f32())
            budget.add(
                props,
                f"{cp}.AkRTPCGraphPoint[{j}].Interp",
                format_enum(r.u32(), CURVE_INTERP_NAMES),
            )
    _read_initial_rtpc(r, ver, "AttenuationInitialValues.InitialRTPC", props, budget)
    return HIRC_CLASS_BY_KIND[kind]


def _decode_dialogue_event(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    if ver > 72:
        budget.add(props, "DialogueEventInitialValues.uProbability", r.u8())
    u_tree_depth = r.u32()
    r.check_count(u_tree_depth, 4 if ver <= 72 else 5)
    budget.add(props, "DialogueEventInitialValues.uTreeDepth", u_tree_depth)
    for i in range(u_tree_depth):
        budget.add(props, f"DialogueEventInitialValues.Arguments[{i}].ulGroup", r.u32())
    if ver > 72:
        for i in range(u_tree_depth):
            budget.add(
                props,
                f"DialogueEventInitialValues.Arguments[{i}].eGroupType",
                format_enum(r.u8(), GROUP_TYPE_NAMES),
            )
    tree_bytes = r.u32()
    budget.add(props, "DialogueEventInitialValues.uTreeDataSize", tree_bytes)
    if ver <= 72:
        budget.add(props, "DialogueEventInitialValues.uProbability", r.u8())
    budget.add(
        props,
        "DialogueEventInitialValues.uMode",
        format_enum(r.u8(), DECISION_TREE_MODE_NAMES),
    )
    _read_decision_tree(
        r, tree_bytes, u_tree_depth, "DialogueEventInitialValues", props, budget
    )
    if ver > 118:
        _read_prop_bundle(r, ver, "DialogueEventInitialValues.pProps", props, budget, ranged=False)
        _read_prop_bundle(r, ver, "DialogueEventInitialValues.pRangedProps", props, budget, ranged=True)
    return HIRC_CLASS_BY_KIND[kind]


def _decode_feedback_node(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    n_src = r.u32()
    r.check_count(n_src, 22)
    for i in range(n_src):
        budget.add(props, f"FeedbackNodeInitialValues.pSource[{i}].usCompany", r.u16())
        budget.add(props, f"FeedbackNodeInitialValues.pSource[{i}].usDevice", r.u16())
        budget.add(props, f"FeedbackNodeInitialValues.pSource[{i}].fVolumeOffset", r.f32())
        _read_bank_source_data(
            r, ver, f"FeedbackNodeInitialValues.pSource[{i}].AkBankSourceData", props, budget
        )
    _read_node_base_params(
        r, ver, "FeedbackNodeInitialValues.NodeBaseParams", props, budget, has_feedback=has_feedback
    )
    return HIRC_CLASS_BY_KIND[kind]


def _decode_fx_object(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    fx_id = r.u32()
    u_size = r.u32()
    budget.add(props, "FxInitialValues.fxID", format_plugin_id(fx_id))
    budget.add(props, "FxInitialValues.uSize", u_size)
    if u_size > 0:
        decode_plugin_params(r, fx_id, u_size, ver, "FxInitialValues", props, budget)
    n_media = r.u8()
    r.check_count(n_media, 5)
    for i in range(n_media):
        budget.add(props, f"FxInitialValues.media[{i}].index", r.u8())
        budget.add(props, f"FxInitialValues.media[{i}].sourceId", r.u32())
    param_table = plugin_param_table(fx_id, ver)
    _read_initial_rtpc(r, ver, "FxInitialValues.InitialRTPC", props, budget, param_table=param_table)

    if 89 < ver <= 126:
        if ver > 122:
            r.skip(2)
        n_init = r.u16()
        r.check_count(n_init, 5)
        for i in range(n_init):
            pid = r.u8() if ver <= 113 else r.varint()
            budget.add(props, f"FxInitialValues.rtpcInit[{i}].ParamID", format_enum(pid, param_table))
            budget.add(props, f"FxInitialValues.rtpcInit[{i}].fInitValue", r.f32())
    elif ver > 126:
        _read_state_chunk(r, ver, "FxInitialValues.StateChunk", props, budget, param_table=param_table)
        n_pv = r.u16()
        r.check_count(n_pv, 6)
        accum_table = rtpc_accum_table(ver)
        for i in range(n_pv):
            pid = r.varint()
            accum = r.u8()
            budget.add(props, f"FxInitialValues.propertyValues[{i}].id", format_enum(pid, param_table))
            budget.add(props, f"FxInitialValues.propertyValues[{i}].accumType", format_enum(accum, accum_table))
            budget.add(props, f"FxInitialValues.propertyValues[{i}].value", r.f32())

    if kind == 23 and ver > 136:
        # Wwise 2021.1+ (v140+) CAkAudioDevice appends CAkEffectSlots, NOT metadata.
        _read_effect_slots(r, ver, "AudioDeviceInitialValues.EffectSlots", props, budget)

    return HIRC_CLASS_BY_KIND[kind]


def _decode_modulator(
    r: _BinaryReader,
    ver: int,
    kind: int,
    props: Dict[str, Any],
    budget: _PropertyBudget,
    has_feedback: bool,
) -> str:
    _read_prop_bundle(
        r, ver, "ModulatorInitialValues.pProps", props, budget, ranged=False, modulator=True
    )
    _read_prop_bundle(
        r, ver, "ModulatorInitialValues.pRangedProps", props, budget, ranged=True, modulator=True
    )
    _read_initial_rtpc(
        r, ver, "ModulatorInitialValues.InitialRTPC", props, budget,
        param_table=rtpc_param_table(ver, modulator=True),
    )
    return HIRC_CLASS_BY_KIND[kind]


_HIRC_DECODERS: Dict[int, _HircDecoder] = {
    1: _decode_state,
    2: _decode_sound,
    3: _decode_action,
    4: _decode_event,
    5: _decode_ranseq_cntr,
    6: _decode_switch_cntr,
    7: _decode_actor_mixer,
    8: _decode_bus,
    9: _decode_layer_cntr,
    10: _decode_music_segment,
    11: _decode_music_track,
    12: _decode_music_switch_cntr,
    13: _decode_music_ranseq_cntr,
    14: _decode_attenuation,
    15: _decode_dialogue_event,
    16: _decode_bus,
    17: _decode_feedback_node,
    18: _decode_fx_object,
    19: _decode_fx_object,
    20: _decode_bus,
    21: _decode_modulator,
    22: _decode_modulator,
    23: _decode_fx_object,
    24: _decode_modulator,
}


def decode_hirc_object(
    type_code: int,
    bank_version: int,
    body: Any,
    *,
    endian: str = "<",
    start: int = 0,
    end: Optional[int] = None,
    budget: Optional[_PropertyBudget] = None,
    has_feedback: bool = False,
) -> Tuple[str, int, Dict[str, Any], int, int]:
    """Decode one raw HIRC object body. Returns (class_name, object_id, props, pos, end)."""
    bank_version = layout_version(bank_version)
    r = _BinaryReader(body, endian=endian, start=start, end=end)
    props: Dict[str, Any] = {}
    if budget is None:
        budget = _PropertyBudget(MAX_SEMANTIC_PROPERTIES, lambda: False)
    oid = r.u32()
    budget.add(props, "ulID", oid)

    kind = canonical_hirc_kind(type_code, bank_version)
    decoder = _HIRC_DECODERS.get(kind)
    if decoder is None:
        raise _DecodeError(
            f"Unsupported HIRC object type {type_code} for bank version {bank_version}"
        )
    cls_name = decoder(r, bank_version, kind, props, budget, has_feedback)
    return cls_name, oid, props, r.pos, r.end
