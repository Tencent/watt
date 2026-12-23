"""Read-only explanations of individual native SoundBank semantic differences.

Keep identity matching in bnk_unpack and never merge, suppress or rewrite a
diff row here. In particular, an added field need not mean a new binding.
"""
from __future__ import annotations

import math
import re

from watt.core.bnk_unpack.schema import layout_version, rtpc_param_table


# Wwise AdvSettingsParams packs two distinct bit-flag bytes; the native decoder
# suffixes the second occurrence with #2. Only decode verified bit masks.
_FLAGS = {
    ("advsettingsparams", ""): (
        "adv_settings_flags", ("播放限制与虚声部", "Playback limits and virtual voices"), {
            0x01: ("bKillNewest", "超出限制时丢弃最新实例", "Discard newest instance at limit"),
            0x02: ("bUseVirtualBehavior", "超出限制时使用虚声部", "Use virtual voice at limit"),
            0x08: ("bIgnoreParentMaxNumInst", "忽略父级实例上限", "Ignore parent instance limit"),
            0x10: ("bIsVVoicesOptOverrideParent", "覆盖父级虚声部设置", "Override parent virtual voice settings"),
        },
    ),
    ("advsettingsparams", "#2"): (
        "analysis_flags", ("分析与响度归一化", "Analysis and normalization"), {
            0x01: ("bOverrideHdrEnvelope", "覆盖 HDR 包络", "Override HDR envelope"),
            0x02: ("bOverrideAnalysis", "覆盖分析设置", "Override analysis settings"),
            0x04: ("bNormalizeLoudness", "响度归一化", "Normalize loudness"),
            0x08: ("bEnableEnvelope", "启用包络", "Enable envelope"),
        },
    ),
    ("nodebaseparams", ""): (
        "priority_midi_flags", ("优先级与 MIDI", "Priority and MIDI"), {
            0x01: ("bPriorityOverrideParent", "覆盖父级优先级", "Override parent priority"),
            0x02: ("bPriorityApplyDistFactor", "优先级应用距离因子", "Apply distance factor to priority"),
            0x04: ("bOverrideMidiEventsBehavior", "覆盖 MIDI 事件行为", "Override MIDI events behavior"),
            0x08: ("bOverrideMidiNoteTracking", "覆盖 MIDI 音符跟踪", "Override MIDI note tracking"),
            0x10: ("bEnableMidiNoteTracking", "启用 MIDI 音符跟踪", "Enable MIDI note tracking"),
            0x20: ("bIsMidiBreakLoopOnNoteOff", "Note Off 时中断循环", "Break loop on note-off"),
        },
    ),
}
_FLAG_PATH = re.compile(
    r"(?:^|\.)(AdvSettingsParams|NodeBaseParams)\.byBitVector(#2)?(?:\[sha256=[0-9a-f]+\])?$", re.I,
)

# Translate semantic names. The wire IDs change between bank versions.
_PARAMETER_LABELS = {
    "Volume": ("音量", "Volume"),
    "LFE": ("LFE", "LFE"),
    "Pitch": ("音高", "Pitch"),
    "LPF": ("低通滤波", "Low-pass filter"),
    "HPF": ("高通滤波", "High-pass filter"),
    "BusVolume": ("总线音量", "Bus volume"),
    "InitialDelay": ("初始延迟", "Initial delay"),
    "MakeUpGain": ("补偿增益", "Make-up gain"),
    "FeedbackVolume": ("反馈音量（已弃用）", "Feedback volume (deprecated)"),
    "FeedbackLowpass": ("反馈低通（已弃用）", "Feedback low-pass (deprecated)"),
    "FeedbackPitch": ("反馈音高（已弃用）", "Feedback pitch (deprecated)"),
    "MidiTransposition": ("MIDI 移调", "MIDI transposition"),
    "MidiVelocityOffset": ("MIDI 力度偏移", "MIDI velocity offset"),
    "PlaybackSpeed": ("播放速率", "Playback speed"),
    "MuteRatio": ("静音比例", "Mute ratio"),
    "PlayMechanismSpecialTransitionsValue": ("特殊过渡值", "Special transition value"),
    "MaxNumInstances": ("最大实例数", "Max instances"),
    "Priority": ("优先级", "Priority"),
    "PositioningTypeBlend": ("定位混合", "Positioning type blend"),
    "Positioning_Divergence_Center_PCT": ("中置占比", "Center percent"),
    "Positioning_Cone_Attenuation_ON_OFF": ("锥形衰减开关", "Cone attenuation on/off"),
    "Positioning_Cone_Attenuation": ("锥形衰减", "Cone attenuation"),
    "Positioning_Cone_LPF": ("锥形低通", "Cone LPF"),
    "Positioning_Cone_HPF": ("锥形高通", "Cone HPF"),
    "BypassAllFX": ("旁路全部效果", "Bypass all FX"),
    "HDRBusThreshold": ("HDR 阈值", "HDR threshold"),
    "HDRBusReleaseTime": ("HDR 释放时间", "HDR release time"),
    "HDRBusRatio": ("HDR 压缩比", "HDR ratio"),
    "HDRActiveRange": ("HDR 有效范围", "HDR active range"),
    "GameAuxSendVolume": ("游戏辅助发送音量", "Game aux send volume"),
    "OutputBusVolume": ("输出总线音量", "Output bus volume"),
    "OutputBusHPF": ("输出总线高通", "Output bus HPF"),
    "OutputBusLPF": ("输出总线低通", "Output bus LPF"),
    "OutputBusHSF": ("输出总线高架滤波", "Output bus high-shelf filter"),
    "Positioning_EnableAttenuation": ("启用距离衰减", "Enable attenuation"),
    "ReflectionsVolume": ("反射音量", "Reflections volume"),
    "GameAuxSendLPF": ("游戏辅助发送低通", "Game aux send LPF"),
    "GameAuxSendHPF": ("游戏辅助发送高通", "Game aux send HPF"),
    "GameAuxSendHSF": ("游戏辅助发送高架滤波", "Game aux send high-shelf filter"),
    "BypassAllMetadata": ("旁路全部元数据", "Bypass all metadata"),
    "ReflectionBusVolume": ("反射总线音量", "Reflection bus volume"),
    "Positioning_CenterPercent": ("中置占比", "Center percent"),
    "Positioning_TypeBlend": ("定位混合", "Positioning type blend"),
    "Positioning_Cone_AttenuationOnOff": ("锥形衰减开关", "Cone attenuation on/off"),
    "BypassFX": ("旁路效果", "Bypass FX"),
    "AttenuationDistanceScaling": ("衰减距离缩放", "Attenuation distance scaling"),
    "PositioningType": ("定位类型", "Positioning type"),
}
for slot in range(4):
    _PARAMETER_LABELS[f"BypassFX{slot}"] = (f"旁路效果槽 {slot}", f"Bypass FX {slot}")
    _PARAMETER_LABELS[f"UserAuxSendVolume{slot}"] = (f"用户辅助发送音量 {slot}", f"User aux send volume {slot}")
    _PARAMETER_LABELS[f"UserAuxSendLPF{slot}"] = (f"用户辅助发送低通 {slot}", f"User aux send LPF {slot}")
    _PARAMETER_LABELS[f"UserAuxSendHPF{slot}"] = (f"用户辅助发送高通 {slot}", f"User aux send HPF {slot}")
for axis in "XYZ":
    for prefix in ("Position_PAN", "Positioning_Pan"):
        _PARAMETER_LABELS[f"{prefix}_{axis}_2D"] = (f"2D 声像 {axis}", f"2D Pan {axis}")
        _PARAMETER_LABELS[f"{prefix}_{axis}_3D"] = (f"3D 位置 {axis}", f"3D Pan {axis}")

_BINDING = re.compile(r"(?:^|\.)RTPC\[RTPCID=(0x[0-9a-f]{1,8}),\s*ParamID=([0-9]{1,10})\](?=\.|$)", re.I)
_POINT = re.compile(
    r"(?:[a-z_][a-z_0-9]*\.)?AkRTPCGraphPoint\[From=([-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
    r"(?:e[-+]?[0-9]+)?)\](?:\.(From|To|Interp))?", re.I,
)
_COUNT = re.compile(r"(?:^|\.)InitialRTPC\.(ulNumRTPC|uNumCurves|pRTPCMgr\.\$count)$", re.I)
_FIELDS = {
    "rtpcid": ("RTPC 标识", "RTPC ID"),
    "paramid": ("目标参数", "Target parameter"),
    "rtpctype": ("控制源类型", "Control source type"),
    "rtpcaccum": ("叠加方式", "Accumulation"),
    "rtpccurveid": ("曲线标识", "Curve ID"),
    "escaling": ("缩放方式", "Scaling"),
    "ulsize": ("曲线点数量", "Curve point count"),
    "prtpcmgr.$count": ("曲线点数量", "Curve point count"),
    "from": ("输入", "Input"),
    "to": ("输出", "Output"),
    "interp": ("插值方式", "Interpolation"),
}


def _flags(value, layout, en):
    if value is None or value == "":
        return None
    token = str(value).partition("|")[0].strip()
    if not re.fullmatch(r"(?:0[xX][0-9a-fA-F]{1,8}|[0-9]{1,10})", token):
        return None
    number = int(token, 16 if token[:2].lower() == "0x" else 10)
    if number > 255:
        return None
    selected = [entry for bit, entry in layout.items() if number & bit]
    unknown = number & ~sum(layout)
    labels = [entry[1 + en] for entry in selected]
    if unknown:
        labels.append(("Unknown bits " if en else "未识别位 ") + f"0x{unknown:02X}")
    text = (", " if en else "、").join(labels) or ("No flags" if en else "未开启任何开关")
    return {"value": number, "flags": [entry[0] for entry in selected], "unknown_bits": unknown,
            "display": f"{text} (0x{number:02X})"}


def _summary(label, details, en, before, after):
    if details["change_type"] == "added":
        return f"Added {label} · {after}" if en else f"新增{label} · {after}"
    if details["change_type"] == "removed":
        return f"Removed {label} · {before}" if en else f"移除{label} · {before}"
    return f"{label} · {before} → {after}"


def _explain_flags(match, details, en):
    spec = _FLAGS.get((match[1].casefold(), match[2] or ""))
    if not spec:
        return {}
    kind, title, layout = spec
    before = _flags(details["base_value"], layout, en)
    after = _flags(details["local_value"], layout, en)
    change = details["change_type"]
    if (not before and change != "added") or (not after and change != "removed"):
        return {}
    details.update(field="byBitVector" + (match[2] or ""), before=before, after=after)
    if before and after:
        details["enabled"] = [flag for flag in after["flags"] if flag not in before["flags"]]
        details["disabled"] = [flag for flag in before["flags"] if flag not in after["flags"]]
    summary = _summary(title[en], details, en, before and before["display"], after and after["display"])
    return {"kind": kind, "summary": summary, "details": details}


def row_bank_version(row: dict) -> int:
    """Use the side selected by the diff engine, including older media-only rows."""
    raw = row.get("bank_version") or row.get("local_bank_version") or 0
    try:
        return layout_version(int(raw))
    except (TypeError, ValueError, OverflowError):
        return 0


def _parameter_label(row, scope, param_id, en):
    # FX and modulator IDs are local to their own parameter tables.
    owner = (str(row.get("object_path", "")) + scope).casefold()
    fallback = f"Parameter {param_id}" if en else f"参数 {param_id}"
    if any(token in owner for token in ("modulator", "cakfx", "cakaudiodevice", "fxinitialvalues")):
        return row.get("rtpc_parameter") or fallback
    # Reports saved before version metadata was added used the v145 table.
    name = rtpc_param_table(row_bank_version(row) or 145).get(param_id)
    return _PARAMETER_LABELS[name][en] if name in _PARAMETER_LABELS else fallback


def _explain_rtpc(path, row, details, en):
    binding = _BINDING.search(path)
    if not binding:
        count = _COUNT.search(path)
        if not count:
            return {}
        kind, label = "rtpc_count", ("RTPC binding count" if en else "RTPC 绑定数量")
        details["field"] = count[1]
    else:
        rtpc_id, param_id = int(binding[1], 16), int(binding[2])
        if not rtpc_id or param_id > 0xFFFFFFFF:
            return {}
        field = path[binding.end():].removeprefix(".")
        point = _POINT.fullmatch(field)
        parameter = _parameter_label(row, path[:binding.start()], param_id, en)
        details.update(rtpc_id=rtpc_id, param_id=param_id, parameter=parameter)
        label = f"RTPC 0x{rtpc_id:08X} · {parameter}"
        if point:
            if not math.isfinite(float(point[1])):
                return {}
            kind = "rtpc_point"
            details["point_from"] = point[1]
            label += f" · Curve input {point[1]}" if en else f" · 曲线输入 {point[1]}"
            field = point[2] or ""
        else:
            kind = "rtpc_binding"
            label += " binding" if en else "绑定"
        if field:
            name = _FIELDS.get(field.casefold())
            if not name or (not point and field.casefold() in ("from", "to", "interp")):
                return {}
            label += " · " + name[en]
        details["field"] = field
    summary = _summary(label, details, en, details["base_value"], details["local_value"])
    return {"kind": kind, "summary": summary, "details": details}


def explain(row: dict, language: str = "zh") -> dict:
    """Return bilingual semantics only for supported, unambiguous property paths."""
    if not isinstance(row, dict) or row.get("status_code") not in (None, "", "changed"):
        return {}
    asset = str(row.get("asset") or "")
    if asset and not asset.lower().endswith(".bnk"):
        return {}
    path = str(row.get("property_path") or "").strip().replace("\\", ".").replace("/", ".")
    change = row.get("change_type") or "changed"
    if change not in ("changed", "type_changed", "added", "removed"):
        return {}
    before, after = row.get("base_value"), row.get("local_value", row.get("target_value"))
    if (before in (None, "") and change != "added") or (after in (None, "") and change != "removed"):
        return {}
    details = {"change_type": change, "base_value": before, "local_value": after}
    en = str(language).lower().startswith("en")
    flags = _FLAG_PATH.search(path)
    if flags:
        return _explain_flags(flags, details, en)
    return _explain_rtpc(path, row, details, en)
