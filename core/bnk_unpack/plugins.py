"""Clean-room parameter block decoders for built-in Wwise Source and Effect plugins.

Each decoder operates strictly on a bounded sub-reader slice of the plugin's
parameter payload. Unknown plugins or unrecognized payload lengths safely fall
back to a SHA-256 digest without affecting the surrounding HIRC object.
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable, Dict

from .binary import _DecodeError
from .schema import format_channel_mask, format_enum
from .types import ScanCancelled


# AudioEnginePropertyID is local to each plugin, independent of AkPropID.
_EQ_PARAMS_V172 = {
    0: "OutputLevel", 1: "ProcessLFE", 2: "DynamicsSidechainRef", 3: "SidechainScope",
    4: "NumBands", 5: "BandListen", 6: "DynamicsListen",
    **{
        100 * band + index: f"{name}Band{band}"
        for band in range(1, 9)
        for index, name in enumerate((
            "OnOff", "FilterType", "Frequency", "Gain", "QFactor", "RolloffRate",
            "DynamicsEnable", "Threshold", "Range", "AttackTime", "ReleaseTime",
        ))
    },
}

_METER_PARAMS_V140 = {0: "AttackTime", 1: "ReleaseTime", 4: "Min", 5: "Max", 6: "Hold"}
_METER_PARAMS_V172 = {
    4: "InfiniteHold", 100: "GameParameter", 101: "AttackTime", 102: "Hold",
    103: "ReleaseTime", 104: "Min", 105: "Max",
}
_METER_PARAMS_V176 = {**_METER_PARAMS_V172, 106: "Gain"}
_DYNAMICS_PARAMS = {
    0: "Threshold", 1: "Ratio", 2: "AttackTime", 3: "ReleaseTime", 4: "OutputGain",
}

_PLUGIN_PARAMS: Dict[int, Dict[int, str]] = {
    0x00640002: {0: "SineFrequency", 1: "SineGain", 2: "SineDuration"},
    0x00650002: {0: "Length", 1: "LengthMin", 2: "LengthMax"},
    0x00660002: {0: "WaveGain", 1: "StartFreq", 6: "StopFreq"},
    0x00690003: {
        **{
            5 * band + index: f"{name}Band{band + 1}"
            for band in range(3)
            for index, name in enumerate(("FilterType", "Gain", "Frequency", "QFactor", "OnOff"))
        },
        15: "OutputLevel", 16: "ProcessLFE",
    },
    0x006A0003: {1: "Feedback", 2: "WetDryMix", 3: "OutputLevel", 4: "FeedbackEnabled"},
    0x006C0003: _DYNAMICS_PARAMS,
    0x006D0003: _DYNAMICS_PARAMS,
    0x006E0003: {0: "Threshold", 1: "Ratio", 3: "ReleaseTime", 4: "OutputGain"},
    0x00730003: {0: "ReverbTime", 1: "HFRatio", 3: "DryLevel", 4: "WetLevel", 5: "PreDelay"},
    0x00760003: {
        1: "PreDelay", 10: "DecayTime", 11: "HFDamping", 15: "Diffusion", 16: "StereoWidth",
        23: "Filter1Gain", 24: "Filter1Freq", 25: "Filter1Q",
        28: "Filter2Gain", 29: "Filter2Freq", 30: "Filter2Q",
        33: "Filter3Gain", 34: "Filter3Freq", 35: "Filter3Q",
        50: "FrontLevel", 51: "RearLevel", 52: "CenterLevel", 53: "LFELevel",
        60: "DryLevel", 61: "ERLevel", 62: "ReverbLevel",
    },
    0x007D0003: {
        1: "WetDryMix", 5: "DryLevel", 6: "FeedForwardLevel", 7: "FeedBackLevel",
        8: "ModWaveform", 9: "ModFrequency", 10: "ModDepth", 16: "OutputLevel",
        18: "ModSmoothing", 19: "ModPWM", 20: "ModPhaseOffset", 21: "ModPhaseMode", 22: "ModPhaseSpread",
    },
    0x007E0003: {
        **{
            10 * band + index: f"{stage}Band{band % 3 + 1}{name}"
            for band, stage in enumerate(("PreEQ",) * 3 + ("PostEQ",) * 3)
            for index, name in enumerate(("FilterType", "Gain", "Frequency", "QFactor", "Enable"))
        },
        60: "DistortionType", 61: "DistortionDrive", 62: "DistortionTone",
        63: "Rectification", 64: "OutputLevel", 65: "WetDryMix",
    },
    0x007F0003: {
        2: "StereoWidth", 10: "InputCenterLevel", 11: "InputLFELevel",
        20: "FrontLevel", 21: "RearLevel", 22: "CenterLevel", 23: "LFELevel",
        30: "DryLevel", 31: "WetLevel", 33: "InputStereoWidth",
    },
    0x00810003: {**_METER_PARAMS_V140, 9: "InfiniteHold"},
    0x00870003: {
        0: "EnableCrossFeed", 1: "EnableFeedback", 2: "DryLevel", 3: "WetLevel", 4: "FrontRearBalance",
        5: "FilterType", 6: "FilterGain", 7: "FilterFrequency", 8: "FilterQFactor",
        11: "LeftFeedback", 12: "LeftCrossfeed", 15: "RightFeedback", 16: "RightCrossfeed",
    },
    0x008A0003: {
        3: "DryLevel", 4: "WetLevel",
        8: "Voice1Gain", 9: "Voice1FilterType", 10: "Voice1FilterGain",
        11: "Voice1FilterFrequency", 12: "Voice1FilterQFactor",
        15: "Voice2Gain", 16: "Voice2FilterType", 17: "Voice2FilterGain",
        18: "Voice2FilterFrequency", 19: "Voice2FilterQFactor",
    },
    0x008B0003: {0: "FullBandGain", 1: "LFEGain"},
    0x00940002: dict(enumerate((
        "FrequencyMode", "BaseFrequency", "OperationMode", "OutputLevel", "NoiseShape", "NoiseLevel",
        "Osc1Waveform", "Osc1Transpose", "Osc1Level", "Osc1Pwm", "Osc1Invert",
        "Osc2Waveform", "Osc2Transpose", "Osc2Level", "Osc2Pwm", "Osc2Invert",
        "FmAmount", "OverSampling",
    ), start=1)),
    0x00C80002: {1: "AudioInputGain"},
    0x01990002: {i: f"Driver{letter}" for i, letter in enumerate("ABCDEFGH", start=1)},
}


def plugin_param_table(plugin_id: int, bank_version: int) -> Dict[int, str]:
    """Look up verified plugin-local property names. Keep unknown IDs numeric."""
    if plugin_id == 0x00690003 and bank_version >= 172:
        return _EQ_PARAMS_V172
    if plugin_id == 0x00810003:
        if bank_version <= 140:
            return _METER_PARAMS_V140
        if bank_version >= 172:
            return _METER_PARAMS_V176 if bank_version >= 176 else _METER_PARAMS_V172
    return _PLUGIN_PARAMS.get(plugin_id, {})


_TONE_GEN_TYPE: Dict[int, str] = {
    0: "SINE",
    1: "TRIANGLE",
    2: "SQUARE",
    3: "SAWTOOTH",
    4: "WHITENOISE",
    5: "PINKNOISE",
}

_TONE_GEN_MODE: Dict[int, str] = {
    0: "FIX",
    1: "ENV",
}

_TONE_GEN_SWEEP: Dict[int, str] = {
    0: "LIN",
    1: "LOG",
}

_PARAM_EQ_FILTER: Dict[int, str] = {
    0: "LOWPASS",
    1: "HIPASS",
    2: "BANDPASS",
    3: "NOTCH",
    4: "LOWSHELF",
    5: "HISHELF",
    6: "PEAKINGEQ",
}

_PARAM_EQ_FILTER_V172 = {
    **_PARAM_EQ_FILTER,
    0: "LOWPASS_FLAT", 1: "HIGHPASS_FLAT", 7: "LOWPASS_Q", 8: "HIGHPASS_Q",
}

_STEREO_DELAY_FILTER: Dict[int, str] = {
    0: "NONE",
    1: "LOWSHELF",
    2: "PEAKINGEQ",
    3: "HIGHSHELF",
    4: "LOWPASS",
    5: "HIGHPASS",
    6: "BANDPASS",
    7: "NOTCH",
}

_STEREO_DELAY_INPUT: Dict[int, str] = {
    0: "LEFT_OR_RIGHT",
    1: "CENTER",
    2: "DOWNMIX",
    3: "NONE",
}

_FDN_DELAY_MODE: Dict[int, str] = {
    0: "DEFAULT",
    1: "CUSTOM",
}

_ROOMVERB_FILTER_POS: Dict[int, str] = {
    0: "OFF",
    1: "ERONLY",
    2: "REVERBONLY",
    3: "ERANDREVERB",
}

_ROOMVERB_FILTER_CURVE: Dict[int, str] = {
    0: "LOWSHELF",
    1: "PEAKING",
    2: "HIGHSHELF",
}

_FLANGER_WAVEFORM: Dict[int, str] = {
    0: "SINE",
    1: "TRIANGLE",
    2: "SQUARE",
    3: "SAW_UP",
    4: "SAW_DOWN",
    5: "RND",
}

_FLANGER_PHASE_MODE: Dict[int, str] = {
    0: "LEFT_RIGHT",
    1: "FRONT_REAR",
    2: "CIRCULAR",
    3: "RANDOM",
}

_GUITAR_FILTER: Dict[int, str] = {
    0: "LOWSHELF",
    1: "PEAKINGEQ",
    2: "HIGHSHELF",
    3: "LOWPASS",
    4: "HIGHPASS",
    5: "BANDPASS",
    6: "NOTCH",
}

_GUITAR_DISTORTION: Dict[int, str] = {
    0: "NONE",
    1: "OVERDRIVE",
    2: "HEAVY",
    3: "FUZZ",
    4: "CLIP",
}

_CONVOLUTION_ALGO: Dict[int, str] = {
    0: "DOWNMIX",
    1: "DIRECT",
}

_METER_MODE: Dict[int, str] = {
    0: "Peak",
    1: "RMS",
}

_PLUGIN_SCOPE: Dict[int, str] = {
    0: "Global",
    1: "GameObject",
}

_HARMONIZER_INPUT: Dict[int, str] = {
    0: "ASINPUT",
    1: "CENTER",
    2: "STEREO",
    3: "3POINT0",
    4: "4POINT0",
    5: "5POINT0",
    6: "LEFTONLY",
}

_SYNTH_WAVE: Dict[int, str] = {
    0: "Sine",
    1: "Triangle",
    2: "Square",
    3: "Sawtooth",
}

_SYNTH_NOISE: Dict[int, str] = {
    0: "White",
    1: "Pink",
    2: "Red",
    3: "Purple",
}

_SYNTH_OP: Dict[int, str] = {
    0: "Mix",
    1: "Ring",
}

_SYNTH_FREQ_MODE: Dict[int, str] = {
    0: "Specify",
    1: "MidiNote",
}


def _decode_sine(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkSineFXParams"
    budget.add(props, f"{p}.fFrequency", r.f32())
    budget.add(props, f"{p}.fGain", r.f32())
    budget.add(props, f"{p}.fDuration", r.f32())
    mask = r.u32()
    budget.add(props, f"{p}.uChannelMask", f"{mask} | 0x{mask:08X} [{format_channel_mask(mask)}]")


def _decode_silence(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkFXSrcSilenceParams"
    budget.add(props, f"{p}.fDuration", r.f32())
    budget.add(props, f"{p}.fRandomizedLengthMinus", r.f32())
    budget.add(props, f"{p}.fRandomizedLengthPlus", r.f32())


def _decode_tone_gen(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    size = r.remaining
    p = f"{prefix}.AkToneGenParams"
    budget.add(props, f"{p}.fGain", r.f32())
    budget.add(props, f"{p}.fStartFreq", r.f32())
    budget.add(props, f"{p}.fStopFreq", r.f32())
    budget.add(props, f"{p}.fStartFreqRandMin", r.f32())
    budget.add(props, f"{p}.fStartFreqRandMax", r.f32())
    budget.add(props, f"{p}.bFreqSweep", r.u8())
    budget.add(props, f"{p}.eGenSweep", format_enum(r.u32(), _TONE_GEN_SWEEP))
    budget.add(props, f"{p}.fStopFreqRandMin", r.f32())
    budget.add(props, f"{p}.fStopFreqRandMax", r.f32())
    budget.add(props, f"{p}.eGenType", format_enum(r.u32(), _TONE_GEN_TYPE))
    budget.add(props, f"{p}.eGenMode", format_enum(r.u32(), _TONE_GEN_MODE))
    budget.add(props, f"{p}.fFixDur", r.f32())
    budget.add(props, f"{p}.fAttackDur", r.f32())
    budget.add(props, f"{p}.fDecayDur", r.f32())
    budget.add(props, f"{p}.fSustainDur", r.f32())
    budget.add(props, f"{p}.fSustainVal", r.f32())
    budget.add(props, f"{p}.fReleaseDur", r.f32())
    if size == 0x45:
        mask = r.u32()
        budget.add(props, f"{p}.uChannelMask", f"{mask} | 0x{mask:08X} [{format_channel_mask(mask)}]")


def _decode_parametric_eq(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkParameterEQFXParams"
    if ver >= 172:
        _decode_parametric_eq_v172(r, p, props, budget)
        return
    for i in range(3):
        bp = f"{p}.Band[{i}]"
        budget.add(props, f"{bp}.eFilterType", format_enum(r.u32(), _PARAM_EQ_FILTER))
        budget.add(props, f"{bp}.fGain", r.f32())
        budget.add(props, f"{bp}.fFrequency", r.f32())
        budget.add(props, f"{bp}.fQFactor", r.f32())
        budget.add(props, f"{bp}.bOnOff", r.u8())
    budget.add(props, f"{p}.fOutputLevel", r.f32())
    if ver > 26 and r.remaining >= 1:
        budget.add(props, f"{p}.bProcessLFE", r.u8())


def _decode_parametric_eq_v172(r, p: str, props: Dict[str, Any], budget) -> None:
    output, process_lfe = r.f32(), r.u8()
    sidechain, scope = r.u32(), r.u8()
    count, enabled, dynamics = r.u8(), r.u32(), r.u32()
    if not 1 <= count <= 8 or (enabled | dynamics) >> count:
        raise _DecodeError("Invalid Parametric EQ band count or mask")
    # Any active dynamics bit adds a second array, with one record per band.
    if r.remaining != count * (30 if dynamics else 14):
        raise _DecodeError("Unexpected Parametric EQ band data size")
    budget.add(props, f"{p}.fOutputLevel", output)
    budget.add(props, f"{p}.bProcessLFE", process_lfe)
    budget.add(props, f"{p}.uSidechainMixID", sidechain)
    budget.add(props, f"{p}.eSidechainScope", format_enum(scope, _PLUGIN_SCOPE))
    budget.add(props, f"{p}.uNumBands", count)
    for i in range(count):
        bp = f"{p}.Band[{i}]"
        budget.add(props, f"{bp}.bOnOff", (enabled >> i) & 1)
        budget.add(props, f"{bp}.bDynamicsEnable", (dynamics >> i) & 1)
        budget.add(props, f"{bp}.eFilterType", format_enum(r.u8(), _PARAM_EQ_FILTER_V172))
        budget.add(props, f"{bp}.uRolloffRate", r.u8())
        budget.add(props, f"{bp}.fFrequency", r.f32())
        budget.add(props, f"{bp}.fGain", r.f32())
        budget.add(props, f"{bp}.fQFactor", r.f32())
    if dynamics:
        for i in range(count):
            for name in ("fThreshold", "fRange", "fAttackTime", "fReleaseTime"):
                budget.add(props, f"{p}.Band[{i}].{name}", r.f32())


def _decode_delay(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    size = r.remaining
    p = f"{prefix}.AkDelayFXParams"
    budget.add(props, f"{p}.NonRTPC.fDelayTime", r.f32())
    budget.add(props, f"{p}.RTPC.fFeedback", r.f32())
    budget.add(props, f"{p}.RTPC.fWetDryMix", r.f32())
    budget.add(props, f"{p}.RTPC.fOutputLevel", r.f32())
    budget.add(props, f"{p}.RTPC.bFeedbackEnabled", r.u8())
    if size == 0x12:
        budget.add(props, f"{p}.NonRTPC.bProcessLFE", r.u8())


def _decode_peak_limiter(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkPeakLimiterFXParams"
    budget.add(props, f"{p}.RTPC.fThreshold", r.f32())
    budget.add(props, f"{p}.RTPC.fRatio", r.f32())
    budget.add(props, f"{p}.NonRTPC.fLookAhead", r.f32())
    budget.add(props, f"{p}.RTPC.fRelease", r.f32())
    budget.add(props, f"{p}.RTPC.fOutputLevel", r.f32())
    budget.add(props, f"{p}.NonRTPC.bProcessLFE", r.u8())
    budget.add(props, f"{p}.NonRTPC.bChannelLink", r.u8())


def _decode_matrix_reverb(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkFDNReverbFXParams"
    budget.add(props, f"{p}.RTPC.fReverbTime", r.f32())
    budget.add(props, f"{p}.RTPC.fHFRatio", r.f32())
    delays = r.u32()
    budget.add(props, f"{p}.NonRTPC.uNumberOfDelays", delays)
    budget.add(props, f"{p}.RTPC.fDryLevel", r.f32())
    budget.add(props, f"{p}.RTPC.fWetLevel", r.f32())
    budget.add(props, f"{p}.NonRTPC.fPreDelay", r.f32())
    budget.add(props, f"{p}.NonRTPC.uProcessLFE", r.u8())
    delay_mode = r.u32()
    budget.add(props, f"{p}.NonRTPC.uDelayLengthsMode", format_enum(delay_mode, _FDN_DELAY_MODE))
    if delay_mode == 1 and delays:
        r.check_count(delays, 4)
        for i in range(delays):
            budget.add(props, f"{p}.RTPC.fDelayTime[{i}]", r.f32())


def _decode_room_verb(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkRoomVerbFXParams"
    rtpc = f"{p}.RTPCParams"
    for name in (
        "fDecayTime", "fHFDamping", "fDiffusion", "fStereoWidth",
        "fFilter1Gain", "fFilter1Freq", "fFilter1Q",
        "fFilter2Gain", "fFilter2Freq", "fFilter2Q",
        "fFilter3Gain", "fFilter3Freq", "fFilter3Q",
        "fFrontLevel", "fRearLevel", "fCenterLevel", "fLFELevel",
        "fDryLevel", "fERLevel", "fReverbLevel",
    ):
        budget.add(props, f"{rtpc}.{name}", r.f32())

    inv = f"{p}.InvariantParams"
    budget.add(props, f"{inv}.bEnableEarlyReflections", r.u8())
    budget.add(props, f"{inv}.uERPattern", r.u32())
    budget.add(props, f"{inv}.fReverbDelay", r.f32())
    budget.add(props, f"{inv}.fRoomSize", r.f32())
    budget.add(props, f"{inv}.fERFrontBackDelay", r.f32())
    budget.add(props, f"{inv}.fDensity", r.f32())
    budget.add(props, f"{inv}.fRoomShape", r.f32())
    budget.add(props, f"{inv}.uNumReverbUnits", r.u32())
    budget.add(props, f"{inv}.bEnableToneControls", r.u8())
    for idx in (1, 2, 3):
        budget.add(props, f"{inv}.eFilter{idx}Pos", format_enum(r.u32(), _ROOMVERB_FILTER_POS))
        budget.add(props, f"{inv}.eFilter{idx}Curve", format_enum(r.u32(), _ROOMVERB_FILTER_CURVE))
    budget.add(props, f"{inv}.fInputCenterLevel", r.f32())
    budget.add(props, f"{inv}.fInputLFELevel", r.f32())

    algo = f"{p}.AlgorithmTunings"
    for name in (
        "fDensityDelayMin", "fDensityDelayMax", "fDensityDelayRdmPerc",
        "fRoomShapeMin", "fRoomShapeMax",
        "fDiffusionDelayScalePerc", "fDiffusionDelayMax", "fDiffusionDelayRdmPerc",
        "fDCFilterCutFreq", "fReverbUnitInputDelay", "fReverbUnitInputDelayRmdPerc",
    ):
        budget.add(props, f"{algo}.{name}", r.f32())


def _decode_flanger(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkFlangerFXParams"
    budget.add(props, f"{p}.NonRTPC.fDelayTime", r.f32())
    budget.add(props, f"{p}.RTPC.fDryLevel", r.f32())
    budget.add(props, f"{p}.RTPC.fFfwdLevel", r.f32())
    budget.add(props, f"{p}.RTPC.fFbackLevel", r.f32())
    budget.add(props, f"{p}.RTPC.fModDepth", r.f32())
    budget.add(props, f"{p}.RTPC.modParams.lfoParams.fFrequency", r.f32())
    budget.add(props, f"{p}.RTPC.modParams.lfoParams.eWaveform", format_enum(r.u32(), _FLANGER_WAVEFORM))
    budget.add(props, f"{p}.RTPC.modParams.lfoParams.fSmooth", r.f32())
    budget.add(props, f"{p}.RTPC.modParams.lfoParams.fPWM", r.f32())
    budget.add(props, f"{p}.RTPC.modParams.phaseParams.fPhaseOffset", r.f32())
    budget.add(props, f"{p}.RTPC.modParams.phaseParams.ePhaseMode", format_enum(r.u32(), _FLANGER_PHASE_MODE))
    budget.add(props, f"{p}.RTPC.modParams.phaseParams.fPhaseSpread", r.f32())
    budget.add(props, f"{p}.RTPC.fOutputLevel", r.f32())
    budget.add(props, f"{p}.RTPC.fWetDryMix", r.f32())
    budget.add(props, f"{p}.NonRTPC.bEnableLFO", r.u8())
    budget.add(props, f"{p}.NonRTPC.bProcessCenter", r.u8())
    budget.add(props, f"{p}.NonRTPC.bProcessLFE", r.u8())


def _decode_guitar_distortion(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkGuitarDistortionFXParams"
    for stage in ("PreEQ", "PostEQ"):
        for i in range(3):
            bp = f"{p}.{stage}[{i}]"
            budget.add(props, f"{bp}.eFilterType", format_enum(r.u32(), _GUITAR_FILTER))
            budget.add(props, f"{bp}.fGain", r.f32())
            budget.add(props, f"{bp}.fFrequency", r.f32())
            budget.add(props, f"{bp}.fQFactor", r.f32())
            budget.add(props, f"{bp}.bOnOff", r.u8())
    dp = f"{p}.AkDistortionParams"
    budget.add(props, f"{dp}.eDistortionType", format_enum(r.u32(), _GUITAR_DISTORTION))
    budget.add(props, f"{dp}.fDrive", r.f32())
    budget.add(props, f"{dp}.fTone", r.f32())
    budget.add(props, f"{dp}.fRectification", r.f32())
    budget.add(props, f"{dp}.fOutputLevel", r.f32())
    budget.add(props, f"{dp}.fWetDryMix", r.f32())


def _decode_convolution_reverb(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    size = r.remaining
    p = f"{prefix}.AkConvolutionReverbFXParams"
    budget.add(props, f"{p}.fPreDelay", r.f32())
    budget.add(props, f"{p}.fFrontRearDelay", r.f32())
    budget.add(props, f"{p}.fStereoWidth", r.f32())
    budget.add(props, f"{p}.fInputCenterLevel", r.f32())
    budget.add(props, f"{p}.fInputLFELevel", r.f32())
    if size >= 0x34:
        budget.add(props, f"{p}.fInputStereoWidth", r.f32())
    budget.add(props, f"{p}.fFrontLevel", r.f32())
    budget.add(props, f"{p}.fRearLevel", r.f32())
    budget.add(props, f"{p}.fCenterLevel", r.f32())
    budget.add(props, f"{p}.fLFELevel", r.f32())
    budget.add(props, f"{p}.fDryLevel", r.f32())
    budget.add(props, f"{p}.fWetLevel", r.f32())
    budget.add(props, f"{p}.eAlgoType", format_enum(r.u32(), _CONVOLUTION_ALGO))
    if size >= 0x38:
        budget.add(props, f"{p}.fInputThreshold", r.f32())
    if size >= 0x39:
        budget.add(props, f"{p}.bProcessLFE", r.u8())


def _decode_meter(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    size = r.remaining
    p = f"{prefix}.AkMeterFXParams"
    if ver >= 172:
        if size != (40 if ver >= 176 else 32):
            raise _DecodeError("Unexpected Meter data size")
        budget.add(props, f"{p}.NonRTPC.eMode", format_enum(r.u8(), _METER_MODE))
        budget.add(props, f"{p}.NonRTPC.eScope", format_enum(r.u8(), _PLUGIN_SCOPE))
        budget.add(props, f"{p}.NonRTPC.uMixdownCfg", r.u32())
        budget.add(props, f"{p}.NonRTPC.bApplyDownstreamVolume", r.u8())
        budget.add(props, f"{p}.RTPC.bInfiniteHold", r.u8())
        if ver >= 176:
            # Preserve the extra header word without assigning it an unverified meaning.
            budget.add(props, f"{p}.uHeaderExtension", r.u32())
        budget.add(props, f"{p}.NonRTPC.uGameParamID", r.u32())
        for name in ("fAttack", "fHold", "fRelease", "fMin", "fMax"):
            budget.add(props, f"{p}.RTPC.{name}", r.f32())
        if ver >= 176:
            budget.add(props, f"{p}.RTPC.fGain", r.f32())
        return
    budget.add(props, f"{p}.RTPC.fAttack", r.f32())
    budget.add(props, f"{p}.RTPC.fRelease", r.f32())
    budget.add(props, f"{p}.RTPC.fMin", r.f32())
    budget.add(props, f"{p}.RTPC.fMax", r.f32())
    budget.add(props, f"{p}.RTPC.fHold", r.f32())
    if size >= 0x1C:
        budget.add(props, f"{p}.RTPC.bInfiniteHold", r.u8())
    if size != 0x19:
        budget.add(props, f"{p}.NonRTPC.eMode", format_enum(r.u8(), _METER_MODE))
    if size > 0x1A:
        budget.add(props, f"{p}.NonRTPC.eScope", format_enum(r.u8(), _PLUGIN_SCOPE))
    budget.add(props, f"{p}.NonRTPC.bApplyDownstreamVolume", r.u8())
    budget.add(props, f"{p}.NonRTPC.uGameParamID", r.u32())


def _decode_stereo_delay(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkStereoDelayFXParams"
    for i in range(2):
        cp = f"{p}.StereoDelayParams[{i}]"
        budget.add(props, f"{cp}.eInputType", format_enum(r.u32(), _STEREO_DELAY_INPUT))
        budget.add(props, f"{cp}.fDelayTime", r.f32())
        budget.add(props, f"{cp}.fFeedback", r.f32())
        budget.add(props, f"{cp}.fCrossFeed", r.f32())
    budget.add(props, f"{p}.eFilterType", format_enum(r.u32(), _STEREO_DELAY_FILTER))
    fp = f"{p}.AkStereoDelayFilterParams"
    budget.add(props, f"{fp}.fFilterGain", r.f32())
    budget.add(props, f"{fp}.fFilterFrequency", r.f32())
    budget.add(props, f"{fp}.fFilterQFactor", r.f32())
    budget.add(props, f"{p}.fDryLevel", r.f32())
    budget.add(props, f"{p}.fWetLevel", r.f32())
    budget.add(props, f"{p}.fFrontRearBalance", r.f32())
    budget.add(props, f"{p}.bEnableFeedback", r.u8())
    budget.add(props, f"{p}.bEnableCrossFeed", r.u8())


def _decode_gain(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkGainFXParams"
    budget.add(props, f"{p}.fFullbandGain", r.f32())
    budget.add(props, f"{p}.fLFEGain", r.f32())


def _decode_harmonizer(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkHarmonizerFXParams"
    for i in range(2):
        vp = f"{p}.Voice[{i}]"
        budget.add(props, f"{vp}.bEnable", r.u8())
        budget.add(props, f"{vp}.fPitchFactor", r.f32())
        budget.add(props, f"{vp}.fGain", r.f32())
        budget.add(props, f"{vp}.AkVoiceFilterParams.eFilterType", format_enum(r.u32(), _STEREO_DELAY_FILTER))
        budget.add(props, f"{vp}.AkVoiceFilterParams.fFilterGain", r.f32())
        budget.add(props, f"{vp}.AkVoiceFilterParams.fFilterFrequency", r.f32())
        budget.add(props, f"{vp}.AkVoiceFilterParams.fFilterQFactor", r.f32())
    budget.add(props, f"{p}.eInputType", format_enum(r.u32(), _HARMONIZER_INPUT))
    budget.add(props, f"{p}.fDryLevel", r.f32())
    budget.add(props, f"{p}.fWetLevel", r.f32())
    budget.add(props, f"{p}.uWindowSize", r.u32())
    budget.add(props, f"{p}.bProcessLFE", r.u8())
    budget.add(props, f"{p}.bSyncDry", r.u8())


def _decode_synth_one(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkSynthOneParams"
    budget.add(props, f"{p}.eFreqMode", format_enum(r.u8(), _SYNTH_FREQ_MODE))
    budget.add(props, f"{p}.fBaseFreq", r.f32())
    budget.add(props, f"{p}.eOpMode", format_enum(r.u8(), _SYNTH_OP))
    budget.add(props, f"{p}.fOutputLevel", r.f32())
    budget.add(props, f"{p}.eNoiseType", format_enum(r.u8(), _SYNTH_NOISE))
    budget.add(props, f"{p}.fNoiseLevel", r.f32())
    budget.add(props, f"{p}.fFmAmount", r.f32())
    budget.add(props, f"{p}.bOverSampling", r.u8())
    for osc in (1, 2):
        budget.add(props, f"{p}.eOsc{osc}Waveform", format_enum(r.u8(), _SYNTH_WAVE))
        budget.add(props, f"{p}.bOsc{osc}Invert", r.u8())
        budget.add(props, f"{p}.iOsc{osc}Transpose", r.i32())
        budget.add(props, f"{p}.fOsc{osc}Level", r.f32())
        budget.add(props, f"{p}.fOsc{osc}Pwm", r.f32())


def _decode_audio_input(r, ver: int, prefix: str, props: Dict[str, Any], budget) -> None:
    p = f"{prefix}.AkFXSrcAudioInputParams"
    budget.add(props, f"{p}.fGain", r.f32())


_PLUGIN_DECODERS: Dict[int, Callable] = {
    0x00640002: _decode_sine,
    0x00650002: _decode_silence,
    0x00660002: _decode_tone_gen,
    0x00690003: _decode_parametric_eq,
    0x006A0003: _decode_delay,
    0x006E0003: _decode_peak_limiter,
    0x00730003: _decode_matrix_reverb,
    0x00760003: _decode_room_verb,
    0x007D0003: _decode_flanger,
    0x007E0003: _decode_guitar_distortion,
    0x007F0003: _decode_convolution_reverb,
    0x00810003: _decode_meter,
    0x00870003: _decode_stereo_delay,
    0x008A0003: _decode_harmonizer,
    0x008B0003: _decode_gain,
    0x00940002: _decode_synth_one,
    0x00C80002: _decode_audio_input,
}


def decode_plugin_params(
    r,
    plugin_id: int,
    size: int,
    bank_version: int,
    prefix: str,
    props: Dict[str, Any],
    budget,
) -> bool:
    """Decode a plugin parameter block of *size* bytes and advance *r* past it.

    Returns True when a structured decoder matched the exact payload length;
    otherwise records a deterministic SHA-256 digest and returns False.
    """
    if size == 0:
        return True
    r.need(size)
    block_start = r.pos
    block_end = block_start + size
    decoder = _PLUGIN_DECODERS.get(plugin_id)
    if decoder is not None:
        sub = type(r)(r.buf, endian=r.endian, start=block_start, end=block_end)
        temp_props: Dict[str, Any] = {}
        start_count = budget.count
        try:
            decoder(sub, bank_version, prefix, temp_props, budget)
            if sub.pos == sub.end:
                props.update(temp_props)
                r.pos = block_end
                return True
        except _DecodeError:
            pass
        budget.count = start_count

    digest = hashlib.sha256()
    block_size = 1024 * 1024
    with memoryview(r.buf) as view:
        for offset in range(block_start, block_end, block_size):
            if budget.is_cancelled():
                raise ScanCancelled("Scan cancelled")
            digest.update(view[offset:min(offset + block_size, block_end)])
    r.pos = block_end
    budget.add(props, f"{prefix}.pParamBlockSha256", digest.hexdigest())
    return False
