"""Versioned Wwise SoundBank (.bnk) binary schema definitions and enum formatters.

Clean-room lookup tables covering Wwise SoundBank versions from legacy (v46+)
through modern Wwise 2026.1 (v176+).
"""
from __future__ import annotations

from typing import Dict, Optional, Set, Tuple


def layout_version(raw_version: int) -> int:
    """Strip the custom-engine marker from a BKHD version for layout selection."""
    return raw_version & 0xFFFF if raw_version >> 16 == 0x8000 else raw_version


# ---------------------------------------------------------------------------
# Generic formatters
# ---------------------------------------------------------------------------


def format_enum(value: int, table: Dict[int, str], *, hex_width: int = 2) -> object:
    """Format an integer enum value as ``N | 0xXX [Label]`` when known."""
    label = table.get(value)
    if label is None:
        return value
    return f"{value} | 0x{value:0{hex_width}X} [{label}]"


def format_bitflags(
    value: int,
    bit_defs: Tuple[Tuple[int, str], ...],
    *,
    hex_width: int = 2,
) -> str:
    """Format a bitmask integer with human-readable set flag names."""
    flags = [name for mask, name in bit_defs if value & mask]
    known_mask = 0
    for mask, _ in bit_defs:
        known_mask |= mask
    unknown = value & ~known_mask
    if unknown:
        flags.append(f"unknown=0x{unknown:0{hex_width}X}")
    label = ", ".join(flags) if flags else "None"
    return f"{value} | 0x{value:0{hex_width}X} [{label}]"


# ---------------------------------------------------------------------------
# HIRC object types (version-aware: v128+ dropped FeedbackBus/FeedbackNode)
# ---------------------------------------------------------------------------

HIRC_TYPE_NAMES_V126: Dict[int, str] = {
    1: "State",
    2: "Sound",
    3: "Action",
    4: "Event",
    5: "RandomSequenceContainer",
    6: "SwitchContainer",
    7: "ActorMixer",
    8: "AudioBus",
    9: "BlendContainer",
    10: "MusicSegment",
    11: "MusicTrack",
    12: "MusicSwitchContainer",
    13: "MusicRandomSequenceContainer",
    14: "Attenuation",
    15: "DialogueEvent",
    16: "FeedbackBus",
    17: "FeedbackNode",
    18: "FxShareSet",
    19: "FxCustom",
    20: "AuxBus",
    21: "LFO",
    22: "Envelope",
    23: "AudioDevice",
}

HIRC_TYPE_NAMES_V128: Dict[int, str] = {
    1: "State",
    2: "Sound",
    3: "Action",
    4: "Event",
    5: "RandomSequenceContainer",
    6: "SwitchContainer",
    7: "ActorMixer",
    8: "AudioBus",
    9: "BlendContainer",
    10: "MusicSegment",
    11: "MusicTrack",
    12: "MusicSwitchContainer",
    13: "MusicRandomSequenceContainer",
    14: "Attenuation",
    15: "DialogueEvent",
    16: "FxShareSet",
    17: "FxCustom",
    18: "AuxBus",
    19: "LFO",
    20: "Envelope",
    21: "AudioDevice",
    22: "TimeMod",
    23: "SidechainMixIndexable",
}

_V128_TO_CANONICAL_KIND: Dict[int, int] = {
    16: 18,  # FxShareSet
    17: 19,  # FxCustom
    18: 20,  # AuxBus
    19: 21,  # LFO
    20: 22,  # Envelope
    21: 23,  # AudioDevice
    22: 24,  # TimeMod
}

HIRC_CLASS_BY_KIND: Dict[int, str] = {
    1: "CAkState",
    2: "CAkSound",
    3: "CAkAction",
    4: "CAkEvent",
    5: "CAkRanSeqCntr",
    6: "CAkSwitchCntr",
    7: "CAkActorMixer",
    8: "CAkBus",
    9: "CAkLayerCntr",
    10: "CAkMusicSegment",
    11: "CAkMusicTrack",
    12: "CAkMusicSwitchCntr",
    13: "CAkMusicRanSeqCntr",
    14: "CAkAttenuation",
    15: "CAkDialogueEvent",
    16: "CAkFeedbackBus",
    17: "CAkFeedbackNode",
    18: "CAkFxShareSet",
    19: "CAkFxCustom",
    20: "CAkAuxBus",
    21: "CAkLFOModulator",
    22: "CAkEnvelopeModulator",
    23: "CAkAudioDevice",
    24: "CAkTimeModulator",
}


def canonical_hirc_kind(type_code: int, bank_version: int) -> int:
    """Map raw HIRC eHircType byte to canonical internal kind (1..24)."""
    if bank_version >= 128 and type_code >= 16:
        return _V128_TO_CANONICAL_KIND.get(type_code, -1)
    return type_code


def hirc_class_name(type_code: int, bank_version: int) -> str:
    """Return the canonical CAk* class name for a raw HIRC type code and version."""
    return HIRC_CLASS_BY_KIND.get(canonical_hirc_kind(type_code, layout_version(bank_version)), "")


def hirc_type_name(type_code: int, bank_version: int) -> str:
    """Return the version-accurate structural HIRC type name."""
    table = HIRC_TYPE_NAMES_V128 if bank_version >= 128 else HIRC_TYPE_NAMES_V126
    return table.get(type_code, f"Type{type_code}")


# ---------------------------------------------------------------------------
# Shared object-reference field semantics (consumed by preview & diff lookups)
# ---------------------------------------------------------------------------

AUDIO_NODE_CLASSES: Set[str] = {
    "Sound",
    "ActorMixer",
    "RanSeqCntr",
    "SwitchCntr",
    "LayerCntr",
    "MusicSegment",
    "MusicTrack",
    "MusicSwitchCntr",
    "MusicRanSeqCntr",
}

MODULATOR_NODE_CLASSES: Set[str] = {
    "LFOModulator",
    "EnvelopeModulator",
    "TimeModulator",
}

TYPED_REFERENCE_FIELDS: Dict[str, Set[str]] = {
    "overridebusid": {"Bus", "AuxBus"},
    "ulbusid": {"Bus", "AuxBus"},
    "uattenuationid": {"Attenuation"},
    "attenuationid": {"Attenuation"},
    "actionid": {"Action"},
    "ulactionid": {"Action"},
    "eventid": {"Event"},
    "auxid": {"AuxBus"},
    "reflectionsauxbus": {"AuxBus"},
    "iddeviceshareset": {"AudioDevice"},
    "ulstategroupid": {"StateGroup"},
    "stategroupid": {"StateGroup"},
    "ulstateid": {"State"},
    "ultargetstateid": {"State"},
    "statefrom": {"State"},
    "stateto": {"State"},
    "switchgroupid": {"SwitchGroup"},
    "ulswitchgroupid": {"SwitchGroup"},
    "ulswitchstateid": {"Switch"},
    "triggerid": {"Trigger"},
    "segmentid": {"MusicSegment"},
    "ugameparamid": {"GameParameter"},
}


# ---------------------------------------------------------------------------
# Core enums
# ---------------------------------------------------------------------------

CURVE_INTERP_NAMES: Dict[int, str] = {
    0: "Log3",
    1: "Sine",
    2: "Log1",
    3: "InvSCurve",
    4: "Linear",
    5: "SCurve",
    6: "Exp1",
    7: "SineRecip",
    8: "Exp3",
    9: "Constant",
}

_CURVE_SCALING_V62: Dict[int, str] = {
    0: "None",
    1: "dB_255",
    2: "dB_96_3",
    3: "Frequency_20_20000",
    4: "dB_96_3_NoCheck",
}

_CURVE_SCALING_V65: Dict[int, str] = {
    0: "None",
    1: "Unsupported",
    2: "dB_96_3",
    3: "Frequency_20_20000",
    4: "dB_96_3_NoCheck",
}

_CURVE_SCALING_V72: Dict[int, str] = {
    0: "None",
    2: "dB",
    3: "Log",
    4: "dBToLin",
}


def curve_scaling_table(bank_version: int) -> Dict[int, str]:
    if bank_version <= 62:
        return _CURVE_SCALING_V62
    if bank_version <= 65:
        return _CURVE_SCALING_V65
    return _CURVE_SCALING_V72


_STREAM_TYPE_V89: Dict[int, str] = {
    0: "Data",
    1: "Streaming",
    2: "PrefetchStreaming",
}

_STREAM_TYPE_V112: Dict[int, str] = {
    0: "Data",
    1: "PrefetchStreaming",
    2: "Streaming",
}


def stream_type_table(bank_version: int) -> Dict[int, str]:
    return _STREAM_TYPE_V89 if bank_version <= 89 else _STREAM_TYPE_V112


_RTPC_TYPE_V140: Dict[int, str] = {
    0: "GameParameter",
    1: "MIDIParameter",
    2: "Modulator",
}

_RTPC_TYPE_V144: Dict[int, str] = {
    0: "GameParameter",
    1: "MIDIParameter",
    2: "Switch",
    3: "State",
    4: "Modulator",
}


def rtpc_type_table(bank_version: int) -> Dict[int, str]:
    return _RTPC_TYPE_V140 if bank_version <= 140 else _RTPC_TYPE_V144


_RTPC_ACCUM_V125: Dict[int, str] = {
    0: "Exclusive",
    1: "Additive",
    2: "Multiply",
}

_RTPC_ACCUM_V128: Dict[int, str] = {
    0: "None",
    1: "Exclusive",
    2: "Additive",
    3: "Multiply",
    4: "Boolean",
    5: "Maximum",
    6: "Filter",
}


def rtpc_accum_table(bank_version: int) -> Dict[int, str]:
    return _RTPC_ACCUM_V125 if bank_version <= 125 else _RTPC_ACCUM_V128


VIRTUAL_QUEUE_BEHAVIOR_NAMES: Dict[int, str] = {
    0: "FromBeginning",
    1: "FromElapsedTime",
    2: "Resume",
}

BELOW_THRESHOLD_BEHAVIOR_NAMES: Dict[int, str] = {
    0: "ContinueToPlay",
    1: "KillVoice",
    2: "SetAsVirtualVoice",
    3: "KillIfOneShotElseVirtual",
}

TRANSITION_MODE_NAMES: Dict[int, str] = {
    0: "Disabled",
    1: "CrossFadeAmp",
    2: "CrossFadePower",
    3: "Delay",
    4: "SampleAccurate",
    5: "TriggerRate",
}

RANDOM_MODE_NAMES: Dict[int, str] = {
    0: "Normal",
    1: "Shuffle",
}

CONTAINER_MODE_NAMES: Dict[int, str] = {
    0: "Random",
    1: "Sequence",
}

GROUP_TYPE_NAMES: Dict[int, str] = {
    0: "Switch",
    1: "State",
}

ON_SWITCH_MODE_NAMES: Dict[int, str] = {
    0: "PlayToEnd",
    1: "Stop",
}

SYNC_TYPE_NAMES: Dict[int, str] = {
    0: "Immediate",
    1: "NextGrid",
    2: "NextBar",
    3: "NextBeat",
    4: "NextMarker",
    5: "NextUserMarker",
    6: "EntryMarker",
    7: "ExitMarker",
    8: "ExitNever",
    9: "LastExitPosition",
}

JUMP_TO_SEL_TYPE_NAMES: Dict[int, str] = {
    0: "StartOfPlaylist",
    1: "SpecificItem",
    2: "LastPlayedSegment",
    3: "NextSegment",
}

ENTRY_TYPE_NAMES: Dict[int, str] = {
    0: "EntryMarker",
    1: "SameTime",
    2: "RandomMarker",
    3: "RandomUserMarker",
    4: "LastExitTime",
}

PATH_MODE_NAMES: Dict[int, str] = {
    0: "StepSequence",
    1: "StepRandom",
    2: "ContinuousSequence",
    3: "ContinuousRandom",
    4: "StepSequencePickNewPath",
    5: "StepRandomPickNewPath",
}

POSITIONING_TYPE_3D_NAMES: Dict[int, str] = {
    0: "Emitter",
    1: "EmitterWithAutomation",
    2: "ListenerWithAutomation",
}

SPATIALIZATION_MODE_NAMES: Dict[int, str] = {
    0: "None",
    1: "PositionOnly",
    2: "PositionAndOrientation",
}

SPEAKER_PANNING_TYPE_NAMES: Dict[int, str] = {
    0: "DirectSpeakerAssignment",
    1: "BalanceFadeHeight",
    2: "SteeringPanner",
}

LEGACY_POSITIONING_TYPE_NAMES: Dict[int, str] = {
    0: "Undefined",
    1: "2DPositioning",
    2: "3DUserDef",
    3: "3DGameDef",
}

_CLIP_AUTO_V89: Dict[int, str] = {
    0: "Volume",
    1: "LPF",
    2: "FadeIn",
    3: "FadeOut",
}

_CLIP_AUTO_V112: Dict[int, str] = {
    0: "Volume",
    1: "LPF",
    2: "HPF",
    3: "FadeIn",
    4: "FadeOut",
}


def clip_automation_table(bank_version: int) -> Dict[int, str]:
    return _CLIP_AUTO_V89 if bank_version <= 89 else _CLIP_AUTO_V112


_MUSIC_TRACK_TYPE_V89: Dict[int, str] = {
    0: "Normal",
    1: "Random",
    2: "Sequence",
}

_MUSIC_TRACK_TYPE_V112: Dict[int, str] = {
    0: "Normal",
    1: "Random",
    2: "Sequence",
    3: "Switch",
}


def music_track_type_table(bank_version: int) -> Dict[int, str]:
    return _MUSIC_TRACK_TYPE_V89 if bank_version <= 89 else _MUSIC_TRACK_TYPE_V112


DECISION_TREE_MODE_NAMES: Dict[int, str] = {
    0: "BestMatch",
    1: "Weighted",
}

MUSIC_RS_TYPE_NAMES: Dict[int, str] = {
    0: "ContinuousSequence",
    1: "StepSequence",
    2: "ContinuousRandom",
    3: "StepRandom",
    0xFFFFFFFF: "None",
}

VALUE_MEANING_NAMES: Dict[int, str] = {
    0: "Default",
    1: "Independent",
    2: "Offset",
}

RAMP_TYPE_NAMES: Dict[int, str] = {
    0: "None",
    1: "SlewRate",
    2: "FilteringOverTime",
}

_BUILTIN_PARAM_V126: Dict[int, str] = {
    0: "None",
    1: "Distance",
    2: "Azimuth",
    3: "Elevation",
    4: "ObjectAngle",
    5: "Obstruction",
    6: "Occlusion",
}

_BUILTIN_PARAM_V128: Dict[int, str] = {
    0: "None",
    1: "Distance",
    2: "Azimuth",
    3: "Elevation",
    4: "EmitterCone",
    5: "Obstruction",
    6: "Occlusion",
    7: "ListenerCone",
    8: "Diffraction",
    9: "TransmissionLoss",
}


def builtin_param_table(bank_version: int) -> Dict[int, str]:
    return _BUILTIN_PARAM_V126 if bank_version <= 126 else _BUILTIN_PARAM_V128


FILTER_BEHAVIOR_NAMES: Dict[int, str] = {
    0: "Additive",
    1: "Maximum",
}

BANK_TYPE_NAMES: Dict[int, str] = {
    0x00: "User",
    0x1E: "Event",
    0x1F: "Bus",
}

STRING_MAPPING_TYPE_NAMES: Dict[int, str] = {
    0: "None",
    1: "Bank",
}

ENVS_X_NAMES: Tuple[str, ...] = ("CurveObs", "CurveOcc", "CurveDiff", "CurveTrans")
ENVS_Y_NAMES: Tuple[str, ...] = ("CurveVol", "CurveLPF", "CurveHPF")

LEGACY_LANGUAGE_NAMES: Dict[int, str] = {
    0x00: "SFX",
    0x01: "Arabic",
    0x02: "Bulgarian",
    0x03: "Chinese(HK)",
    0x04: "Chinese(PRC)",
    0x05: "Chinese(Taiwan)",
    0x06: "Czech",
    0x07: "Danish",
    0x08: "Dutch",
    0x09: "English(Australia)",
    0x0A: "English(India)",
    0x0B: "English(UK)",
    0x0C: "English(US)",
    0x0D: "Finnish",
    0x0E: "French(Canada)",
    0x0F: "French(France)",
    0x10: "German",
    0x11: "Greek",
    0x12: "Hebrew",
    0x13: "Hungarian",
    0x14: "Indonesian",
    0x15: "Italian",
    0x16: "Japanese",
    0x17: "Korean",
    0x18: "Latin",
    0x19: "Norwegian",
    0x1A: "Polish",
    0x1B: "Portuguese(Brazil)",
    0x1C: "Portuguese(Portugal)",
    0x1D: "Romanian",
    0x1E: "Russian",
    0x1F: "Slovenian",
    0x20: "Spanish(Mexico)",
    0x21: "Spanish(Spain)",
    0x22: "Spanish(US)",
    0x23: "Swedish",
    0x24: "Turkish",
    0x25: "Ukrainian",
    0x26: "Vietnamese",
}

# ---------------------------------------------------------------------------
# Bitflag layouts
# ---------------------------------------------------------------------------

SOURCE_BITS_V112: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsLanguageSpecific"),
    (0x02, "bHasSource"),
    (0x04, "bExternallySupplied"),
)

SOURCE_BITS_V113: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsLanguageSpecific"),
    (0x02, "bPrefetch"),
    (0x08, "bNonCachable"),
    (0x80, "bHasSource"),
)

AUX_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bOverrideGameAuxSends"),
    (0x02, "bUseGameAuxSends"),
    (0x04, "bOverrideUserAuxSends"),
    (0x08, "bHasAux"),
    (0x10, "bOverrideReflectionsAuxBus"),
)

MUSIC_NODE_FLAGS: Tuple[Tuple[int, str], ...] = (
    (0x02, "bOverrideParentMidiTempo"),
    (0x04, "bOverrideParentMidiTarget"),
    (0x08, "bMidiTargetTypeBus"),
)

RANSEQ_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsUsingWeight"),
    (0x02, "bResetPlayListAtEachPlay"),
    (0x04, "bIsRestartBackward"),
    (0x08, "bIsContinuous"),
    (0x10, "bIsGlobal"),
)

BUS_BITS_V122: Tuple[Tuple[int, str], ...] = (
    (0x01, "bKillNewest"),
    (0x02, "bUseVirtualBehavior"),
)

BUS_BITS_V125: Tuple[Tuple[int, str], ...] = (
    (0x01, "bKillNewest"),
    (0x02, "bUseVirtualBehavior"),
    (0x04, "bIsMaxNumInstIgnoreParent"),
    (0x08, "bIsBackgroundMusic"),
)

BUS_HDR_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsHdrBus"),
    (0x02, "bHdrReleaseModeExponential"),
)

FX_CHUNK_BITS_V150: Tuple[Tuple[int, str], ...] = (
    (0x01, "bBypass"),
    (0x02, "bShareSet"),
    (0x04, "bRendered"),
)

STOP_ACTION_BITS: Tuple[Tuple[int, str], ...] = (
    (0x02, "bApplyToStateTransitions"),
    (0x04, "bApplyToDynamicSequence"),
)

PAUSE_ACTION_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIncludePendingResume"),
    (0x02, "bApplyToStateTransitions"),
    (0x04, "bApplyToDynamicSequence"),
)

RESUME_ACTION_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsMasterResume"),
    (0x02, "bApplyToStateTransitions"),
    (0x04, "bApplyToDynamicSequence"),
)

SWITCH_NODE_BITS: Tuple[Tuple[int, str], ...] = (
    (0x01, "bIsFirstOnly"),
    (0x02, "bContinuePlayback"),
)

# ---------------------------------------------------------------------------
# Channel configuration decoder
# ---------------------------------------------------------------------------

CHANNEL_CONFIG_TYPE_NAMES: Dict[int, str] = {
    0x0: "Anonymous",
    0x1: "Standard",
    0x2: "Ambisonic",
    0x3: "Objects",
    0xE: "UseDeviceMain",
    0xF: "UseDevicePassthrough",
}

_SPEAKER_BITS: Tuple[Tuple[int, str], ...] = (
    (0x00001, "FL"),
    (0x00002, "FR"),
    (0x00004, "FC"),
    (0x00008, "LFE"),
    (0x00010, "BL"),
    (0x00020, "BR"),
    (0x00040, "FLC"),
    (0x00080, "FRC"),
    (0x00100, "BC"),
    (0x00200, "SL"),
    (0x00400, "SR"),
    (0x00800, "TC"),
    (0x01000, "TFL"),
    (0x02000, "TFC"),
    (0x04000, "TFR"),
    (0x08000, "TBL"),
    (0x10000, "TBC"),
    (0x20000, "TBR"),
)


def format_channel_mask(mask: int) -> str:
    if mask == 0:
        return "None"
    names = [label for bit, label in _SPEAKER_BITS if mask & bit]
    return " ".join(names) if names else f"0x{mask:X}"


def format_channel_config(value: int, *, legacy_16bit: bool = False) -> str:
    """Format a Wwise AkChannelConfig word."""
    if legacy_16bit:
        return f"{value} | 0x{value:04X} [{format_channel_mask(value)}]"
    num_channels = value & 0xFF
    config_type = (value >> 8) & 0xF
    mask = (value >> 12) & 0xFFFFF
    type_name = CHANNEL_CONFIG_TYPE_NAMES.get(config_type, f"Type{config_type}")
    parts = [f"ch={num_channels}", type_name]
    if config_type == 1 and mask:
        parts.append(format_channel_mask(mask))
    elif mask:
        parts.append(f"mask=0x{mask:X}")
    return f"{value} | 0x{value:08X} [{' '.join(parts)}]"


# ---------------------------------------------------------------------------
# Plugin ID / Type / Company definitions
# ---------------------------------------------------------------------------

PLUGIN_TYPE_NAMES: Dict[int, str] = {
    0x0: "None",
    0x1: "Codec",
    0x2: "Source",
    0x3: "Effect",
    0x4: "MotionDevice",
    0x5: "MotionSource",
    0x6: "Mixer",
    0x7: "Sink",
    0x8: "GlobalExtension",
    0x9: "Metadata",
}

PLUGIN_COMPANY_NAMES: Dict[int, str] = {
    0: "Audiokinetic",
    1: "Audiokinetic External",
    256: "McDSP",
    257: "WaveArts",
    258: "Phonetic Arts",
    259: "iZotope",
    261: "Crankcase Audio",
    262: "IOSONO",
    263: "Auro Technologies",
    264: "Dolby",
    265: "Two Big Ears",
    266: "Oculus",
    267: "Blue Ripple Sound",
    268: "Enzien Audio",
    269: "Krotos",
    270: "Nurulize",
    271: "Superpowered",
    272: "Google",
    273: "NVIDIA",
    275: "Microsoft",
    276: "YAMAHA",
    277: "VisiSonics",
}

PLUGIN_ID_NAMES: Dict[int, str] = {
    0x00000000: "None",
    # Codecs (type = 0x1)
    0x00000001: "BANK",
    0x00010001: "PCM",
    0x00020001: "ADPCM",
    0x00030001: "XMA",
    0x00040001: "VORBIS",
    0x00050001: "WIIADPCM",
    0x00070001: "PCMEX",
    0x00080001: "EXTERNAL_SOURCE",
    0x00090001: "XWMA",
    0x000A0001: "AAC",
    0x000B0001: "FILE_PACKAGE",
    0x000C0001: "ATRAC9",
    0x000D0001: "VAG/HE-VAG",
    0x000E0001: "PROFILERCAPTURE",
    0x000F0001: "ANALYSISFILE",
    0x00100001: "MIDI",
    0x00110001: "OPUSNX",
    0x00120001: "CAF",
    0x00130001: "OPUS",
    0x00140001: "OPUS_WEM",
    0x00150001: "MEMORYMGR_DUMP",
    0x00160001: "SONY360",
    0x001E0001: "BANK_EVENT",
    0x001F0001: "BANK_BUS",
    # Audiokinetic Sources / Effects / Sinks / Metadata
    0x00640002: "Wwise Sine",
    0x00650002: "Wwise Silence",
    0x00660002: "Wwise Tone Generator",
    0x00690003: "Wwise Parametric EQ",
    0x006A0003: "Wwise Delay",
    0x006C0003: "Wwise Compressor",
    0x006D0003: "Wwise Expander",
    0x006E0003: "Wwise Peak Limiter",
    0x00730003: "Wwise Matrix Reverb",
    0x00740003: "SoundSeed Impact",
    0x00760003: "Wwise RoomVerb",
    0x00770002: "SoundSeed Air Wind",
    0x00780002: "SoundSeed Air Woosh",
    0x007D0003: "Wwise Flanger",
    0x007E0003: "Wwise Guitar Distortion",
    0x007F0003: "Wwise Convolution Reverb",
    0x00810003: "Wwise Meter",
    0x00820003: "Wwise Time Stretch",
    0x00830003: "Wwise Tremolo",
    0x00840003: "Wwise Recorder",
    0x00870003: "Wwise Stereo Delay",
    0x00880003: "Wwise Pitch Shifter",
    0x008A0003: "Wwise Harmonizer",
    0x008B0003: "Wwise Gain",
    0x00940002: "Wwise Synth One",
    0x00AB0003: "Wwise Reflect",
    0x00AE0007: "System",
    0x00B00007: "Communication",
    0x00B10007: "Controller Headphones",
    0x00B30007: "Controller Speaker",
    0x00B50007: "No Output",
    0x00B70002: "SoundSeed Grain",
    0x00BA0003: "Mastering Suite",
    0x00C80002: "Wwise Audio Input",
    0x01950002: "Wwise Motion Generator",
    0x01950005: "Wwise Motion Generator",
    0x01990002: "Wwise Motion Source",
    0x01990005: "Wwise Motion Source",
    0x01FB0007: "Wwise Motion Sink",
    0x03840009: "Wwise System Output Settings",
    # Well-known third-party plugins
    0x00671003: "McDSP ML1",
    0x006E1003: "McDSP FutzBox",
    0x00021033: "iZotope Hybrid Reverb",
    0x00031033: "iZotope Trash Distortion",
    0x00041033: "iZotope Trash Delay",
    0x00051033: "iZotope Trash Dynamics Mono",
    0x00061033: "iZotope Trash Filters",
    0x00071033: "iZotope Trash Box Modeler",
    0x00091033: "iZotope Trash Multiband Distortion",
    0x00AA1137: "Microsoft Spatial Sound",
    0x044C1073: "Auro Headphone",
}


def format_plugin_id(plugin_id: int) -> str:
    """Format a 32-bit Wwise plugin ID with name, plugin type and company."""
    if plugin_id == 0xFFFFFFFF:
        return f"{plugin_id} | 0xFFFFFFFF [None]"
    name = PLUGIN_ID_NAMES.get(plugin_id)
    ptype = PLUGIN_TYPE_NAMES.get(plugin_id & 0x0F, f"Type{plugin_id & 0x0F}")
    company_id = (plugin_id >> 4) & 0x0FFF
    company = PLUGIN_COMPANY_NAMES.get(company_id, f"Company{company_id}")
    if name:
        return f"{plugin_id} | 0x{plugin_id:08X} [{name} / {ptype}]"
    return f"{plugin_id} | 0x{plugin_id:08X} [{company} {ptype}]"


# ---------------------------------------------------------------------------
# AkPropID tables across Wwise SoundBank generations
# ---------------------------------------------------------------------------

_PROP_ID_V62: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "Priority",
    0x05: "PriorityDistanceOffset",
    0x06: "Loop",
    0x07: "FeedbackVolume",
    0x08: "FeedbackLPF",
    0x09: "MuteRatio",
    0x0A: "PAN_LR",
    0x0B: "PAN_FR",
    0x0C: "CenterPCT",
    0x0D: "DelayTime",
    0x0E: "TransitionTime",
    0x0F: "Probability",
}

_PROP_ID_V65: Dict[int, str] = {
    # v63–65: 0x0F and 0x10 are ambiguous. Leave both as distinct raw property IDs.
    **{pid: name for pid, name in _PROP_ID_V62.items() if pid != 0x0F},
    0x11: "DialogueMode",
    0x12: "UserAuxSendVolume0",
    0x13: "UserAuxSendVolume1",
    0x14: "UserAuxSendVolume2",
    0x15: "UserAuxSendVolume3",
    0x16: "GameAuxSendVolume",
    0x17: "OutputBusVolume",
    0x18: "OutputBusLPF",
}

_PROP_ID_V89: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "BusVolume",
    0x05: "Priority",
    0x06: "PriorityDistanceOffset",
    0x07: "Loop",
    0x08: "FeedbackVolume",
    0x09: "FeedbackLPF",
    0x0A: "MuteRatio",
    0x0B: "PAN_LR",
    0x0C: "PAN_FR",
    0x0D: "CenterPCT",
    0x0E: "DelayTime",
    0x0F: "TransitionTime",
    0x10: "Probability",
    0x11: "DialogueMode",
    0x12: "UserAuxSendVolume0",
    0x13: "UserAuxSendVolume1",
    0x14: "UserAuxSendVolume2",
    0x15: "UserAuxSendVolume3",
    0x16: "GameAuxSendVolume",
    0x17: "OutputBusVolume",
    0x18: "OutputBusLPF",
    0x19: "InitialDelay",
    0x1A: "HDRBusThreshold",
    0x1B: "HDRBusRatio",
    0x1C: "HDRBusReleaseTime",
    0x1D: "HDRBusGameParam",
    0x1E: "HDRBusGameParamMin",
    0x1F: "HDRBusGameParamMax",
    0x20: "HDRActiveRange",
    0x21: "MakeUpGain",
    0x22: "LoopStart",
    0x23: "LoopEnd",
    0x24: "TrimInTime",
    0x25: "TrimOutTime",
    0x26: "FadeInTime",
    0x27: "FadeOutTime",
    0x28: "FadeInCurve",
    0x29: "FadeOutCurve",
    0x2A: "LoopCrossfadeDuration",
    0x2B: "CrossfadeUpCurve",
    0x2C: "CrossfadeDownCurve",
}

_PROP_ID_V113: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "HPF",
    0x05: "BusVolume",
    0x06: "Priority",
    0x07: "PriorityDistanceOffset",
    0x08: "FeedbackVolume",
    0x09: "FeedbackLPF",
    0x0A: "MuteRatio",
    0x0B: "PAN_LR",
    0x0C: "PAN_FR",
    0x0D: "CenterPCT",
    0x0E: "DelayTime",
    0x0F: "TransitionTime",
    0x10: "Probability",
    0x11: "DialogueMode",
    0x12: "UserAuxSendVolume0",
    0x13: "UserAuxSendVolume1",
    0x14: "UserAuxSendVolume2",
    0x15: "UserAuxSendVolume3",
    0x16: "GameAuxSendVolume",
    0x17: "OutputBusVolume",
    0x18: "OutputBusHPF",
    0x19: "OutputBusLPF",
    0x1A: "HDRBusThreshold",
    0x1B: "HDRBusRatio",
    0x1C: "HDRBusReleaseTime",
    0x1D: "HDRBusGameParam",
    0x1E: "HDRBusGameParamMin",
    0x1F: "HDRBusGameParamMax",
    0x20: "HDRActiveRange",
    0x21: "MakeUpGain",
    0x22: "LoopStart",
    0x23: "LoopEnd",
    0x24: "TrimInTime",
    0x25: "TrimOutTime",
    0x26: "FadeInTime",
    0x27: "FadeOutTime",
    0x28: "FadeInCurve",
    0x29: "FadeOutCurve",
    0x2A: "LoopCrossfadeDuration",
    0x2B: "CrossfadeUpCurve",
    0x2C: "CrossfadeDownCurve",
    0x2D: "MidiTrackingRootNote",
    0x2E: "MidiPlayOnNoteType",
    0x2F: "MidiTransposition",
    0x30: "MidiVelocityOffset",
    0x31: "MidiKeyRangeMin",
    0x32: "MidiKeyRangeMax",
    0x33: "MidiVelocityRangeMin",
    0x34: "MidiVelocityRangeMax",
    0x35: "MidiChannelMask",
    0x36: "PlaybackSpeed",
    0x37: "MidiTempoSource",
    0x38: "MidiTargetNode",
    0x39: "AttachedPluginFXID",
    0x3A: "Loop",
    0x3B: "InitialDelay",
}

_PROP_ID_V126: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "HPF",
    0x05: "BusVolume",
    0x06: "MakeUpGain",
    0x07: "Priority",
    0x08: "PriorityDistanceOffset",
    0x09: "FeedbackVolume",
    0x0A: "FeedbackLPF",
    0x0B: "MuteRatio",
    0x0C: "PAN_LR",
    0x0D: "PAN_FR",
    0x0E: "CenterPCT",
    0x0F: "DelayTime",
    0x10: "TransitionTime",
    0x11: "Probability",
    0x12: "DialogueMode",
    0x13: "UserAuxSendVolume0",
    0x14: "UserAuxSendVolume1",
    0x15: "UserAuxSendVolume2",
    0x16: "UserAuxSendVolume3",
    0x17: "GameAuxSendVolume",
    0x18: "OutputBusVolume",
    0x19: "OutputBusHPF",
    0x1A: "OutputBusLPF",
    0x1B: "HDRBusThreshold",
    0x1C: "HDRBusRatio",
    0x1D: "HDRBusReleaseTime",
    0x1E: "HDRBusGameParam",
    0x1F: "HDRBusGameParamMin",
    0x20: "HDRBusGameParamMax",
    0x21: "HDRActiveRange",
    0x22: "LoopStart",
    0x23: "LoopEnd",
    0x24: "TrimInTime",
    0x25: "TrimOutTime",
    0x26: "FadeInTime",
    0x27: "FadeOutTime",
    0x28: "FadeInCurve",
    0x29: "FadeOutCurve",
    0x2A: "LoopCrossfadeDuration",
    0x2B: "CrossfadeUpCurve",
    0x2C: "CrossfadeDownCurve",
    0x2D: "MidiTrackingRootNote",
    0x2E: "MidiPlayOnNoteType",
    0x2F: "MidiTransposition",
    0x30: "MidiVelocityOffset",
    0x31: "MidiKeyRangeMin",
    0x32: "MidiKeyRangeMax",
    0x33: "MidiVelocityRangeMin",
    0x34: "MidiVelocityRangeMax",
    0x35: "MidiChannelMask",
    0x36: "PlaybackSpeed",
    0x37: "MidiTempoSource",
    0x38: "MidiTargetNode",
    0x39: "AttachedPluginFXID",
    0x3A: "Loop",
    0x3B: "InitialDelay",
}

_PROP_ID_V128_145: Dict[int, str] = {
    **_PROP_ID_V126,
    0x3C: "UserAuxSendLPF0",
    0x3D: "UserAuxSendLPF1",
    0x3E: "UserAuxSendLPF2",
    0x3F: "UserAuxSendLPF3",
    0x40: "UserAuxSendHPF0",
    0x41: "UserAuxSendHPF1",
    0x42: "UserAuxSendHPF2",
    0x43: "UserAuxSendHPF3",
    0x44: "GameAuxSendLPF",
    0x45: "GameAuxSendHPF",
    0x46: "AttenuationID",
    0x47: "PositioningTypeBlend",
    0x48: "ReflectionBusVolume",
    0x49: "PAN_UD",
}

_PROP_ID_V150: Dict[int, str] = {
    0x00: "Volume",
    0x01: "Pitch",
    0x02: "LPF",
    0x03: "HPF",
    0x04: "BusVolume",
    0x05: "MakeUpGain",
    0x06: "Priority",
    0x07: "MuteRatio",
    0x08: "UserAuxSendVolume0",
    0x09: "UserAuxSendVolume1",
    0x0A: "UserAuxSendVolume2",
    0x0B: "UserAuxSendVolume3",
    0x0C: "GameAuxSendVolume",
    0x0D: "OutputBusVolume",
    0x0E: "OutputBusHPF",
    0x0F: "OutputBusLPF",
    0x10: "UserAuxSendLPF0",
    0x11: "UserAuxSendLPF1",
    0x12: "UserAuxSendLPF2",
    0x13: "UserAuxSendLPF3",
    0x14: "UserAuxSendHPF0",
    0x15: "UserAuxSendHPF1",
    0x16: "UserAuxSendHPF2",
    0x17: "UserAuxSendHPF3",
    0x18: "GameAuxSendLPF",
    0x19: "GameAuxSendHPF",
    0x1A: "ReflectionBusVolume",
    0x1B: "HDRBusThreshold",
    0x1C: "HDRBusRatio",
    0x1D: "HDRBusReleaseTime",
    0x1E: "HDRActiveRange",
    0x1F: "MidiTransposition",
    0x20: "MidiVelocityOffset",
    0x21: "PlaybackSpeed",
    0x22: "InitialDelay",
    0x23: "Positioning_Pan_X_2D",
    0x24: "Positioning_Pan_Y_2D",
    0x25: "Positioning_Pan_Z_2D",
    0x26: "Positioning_Pan_X_3D",
    0x27: "Positioning_Pan_Y_3D",
    0x28: "Positioning_Pan_Z_3D",
    0x29: "Positioning_CenterPercent",
    0x2A: "Positioning_TypeBlend",
    0x2B: "Positioning_EnableAttenuation",
    0x2C: "Positioning_Cone_AttenuationOnOff",
    0x2D: "Positioning_Cone_Attenuation",
    0x2E: "Positioning_Cone_LPF",
    0x2F: "Positioning_Cone_HPF",
    0x30: "BypassFX",
    0x31: "BypassAllFX",
    0x32: "Available_0",
    0x33: "Available_1",
    0x34: "Available_2",
    0x35: "MaxNumInstances",
    0x36: "BypassAllMetadata",
    0x37: "PlayMechanismSpecialTransitionsValue",
    # Non-RTPC properties (0x38..0x55)
    0x38: "PriorityDistanceOffset",
    0x39: "DelayTime",
    0x3A: "TransitionTime",
    0x3B: "Probability",
    0x3C: "DialogueMode",
    0x3D: "HDRBusGameParam",
    0x3E: "HDRBusGameParamMin",
    0x3F: "HDRBusGameParamMax",
    0x40: "LoopStart",
    0x41: "LoopEnd",
    0x42: "TrimInTime",
    0x43: "TrimOutTime",
    0x44: "FadeInTime",
    0x45: "FadeOutTime",
    0x46: "FadeInCurve",
    0x47: "FadeOutCurve",
    0x48: "LoopCrossfadeDuration",
    0x49: "CrossfadeUpCurve",
    0x4A: "CrossfadeDownCurve",
    0x4B: "MidiTrackingRootNote",
    0x4C: "MidiPlayOnNoteType",
    0x4D: "MidiKeyRangeMin",
    0x4E: "MidiKeyRangeMax",
    0x4F: "MidiVelocityRangeMin",
    0x50: "MidiVelocityRangeMax",
    0x51: "MidiChannelMask",
    0x52: "MidiTempoSource",
    0x53: "MidiTargetNode",
    0x54: "Loop",
    0x55: "AttenuationID",
}

_PROP_ID_V154: Dict[int, str] = {
    **{k: v for k, v in _PROP_ID_V150.items() if k <= 0x37},
    0x38: "AttenuationDistanceScaling",
    # Non-RTPC properties (0x39..0x4B, Wwise 2024.1+)
    0x39: "PriorityDistanceOffset",
    0x3A: "DelayTime",
    0x3B: "TransitionTime",
    0x3C: "Probability",
    0x3D: "DialogueMode",
    0x3E: "HDRBusGameParam",
    0x3F: "HDRBusGameParamMin",
    0x40: "HDRBusGameParamMax",
    0x41: "MidiTrackingRootNote",
    0x42: "MidiPlayOnNoteType",
    0x43: "MidiKeyRangeMin",
    0x44: "MidiKeyRangeMax",
    0x45: "MidiVelocityRangeMin",
    0x46: "MidiVelocityRangeMax",
    0x47: "MidiChannelMask",
    0x48: "MidiTempoSource",
    0x49: "MidiTargetNode",
    0x4A: "Loop",
    0x4B: "AttenuationID",
}

# Wwise 2025.1 added two high-shelf filters, consuming two reserved slots
# before MaxNumInstances (0x35). Higher property IDs retain their v154 values.
_PROP_ID_V172: Dict[int, str] = {
    **_PROP_ID_V154,
    0x10: "OutputBusHSF",
    **{pid + 1: _PROP_ID_V154[pid] for pid in range(0x10, 0x1A)},
    0x1B: "GameAuxSendHSF",
    **{pid + 2: _PROP_ID_V154[pid] for pid in range(0x1A, 0x33)},
}

_MODULATOR_PROP_ID_V145: Dict[int, str] = {
    0x00: "Scope",
    0x01: "Envelope_StopPlayback",
    0x02: "Lfo_Depth",
    0x03: "Lfo_Attack",
    0x04: "Lfo_Frequency",
    0x05: "Lfo_Waveform",
    0x06: "Lfo_Smoothing",
    0x07: "Lfo_PWM",
    0x08: "Lfo_InitialPhase",
    0x09: "Envelope_AttackTime",
    0x0A: "Envelope_AttackCurve",
    0x0B: "Envelope_DecayTime",
    0x0C: "Envelope_SustainLevel",
    0x0D: "Envelope_SustainTime",
    0x0E: "Envelope_ReleaseTime",
    0x0F: "Envelope_TriggerOn",
    0x10: "Time_Duration",
    0x11: "Time_Loops",
    0x12: "Time_PlaybackRate",
    0x13: "Time_InitialDelay",
}

_MODULATOR_PROP_ID_V150: Dict[int, str] = {
    0x00: "Scope",
    0x01: "Envelope_StopPlayback",
    0x02: "Lfo_Depth",
    0x03: "Lfo_Attack",
    0x04: "Lfo_Frequency",
    0x05: "Lfo_Waveform",
    0x06: "Lfo_Smoothing",
    0x07: "Lfo_PWM",
    0x08: "Lfo_InitialPhase",
    0x09: "Lfo_Retrigger",
    0x0A: "Envelope_AttackTime",
    0x0B: "Envelope_AttackCurve",
    0x0C: "Envelope_DecayTime",
    0x0D: "Envelope_SustainLevel",
    0x0E: "Envelope_SustainTime",
    0x0F: "Envelope_ReleaseTime",
    0x10: "Envelope_TriggerOn",
    0x11: "Time_Duration",
    0x12: "Time_Loops",
    0x13: "Time_PlaybackRate",
    0x14: "Time_InitialDelay",
}

UINT_PROP_NAMES: Set[str] = {
    "AttenuationID",
    "AttachedPluginFXID",
    "HDRBusGameParam",
    "Loop",
    "MidiTargetNode",
    "MidiTarget",
    "MidiChannelMask",
    "MidiTrackingRootNote",
    "MidiPlayOnNoteType",
    "MidiKeyRangeMin",
    "MidiKeyRangeMax",
    "MidiVelocityRangeMin",
    "MidiVelocityRangeMax",
    "MidiTempoSource",
    "DialogueMode",
    "FadeInCurve",
    "FadeOutCurve",
    "CrossfadeUpCurve",
    "CrossfadeDownCurve",
    "Scope",
    "Envelope_StopPlayback",
    "Lfo_Waveform",
    "Lfo_Retrigger",
    "Envelope_TriggerOn",
    "Time_Loops",
}


def prop_name(pid: int, bank_version: int, *, modulator: bool = False) -> Optional[str]:
    """Return the version-accurate AkPropID / AkModulatorPropID name."""
    if modulator:
        table = _MODULATOR_PROP_ID_V145 if bank_version <= 145 else _MODULATOR_PROP_ID_V150
        return table.get(pid)
    if bank_version <= 62:
        return _PROP_ID_V62.get(pid)
    if bank_version <= 65:
        return _PROP_ID_V65.get(pid)
    if bank_version <= 89:
        return _PROP_ID_V89.get(pid)
    if bank_version <= 113:
        return _PROP_ID_V113.get(pid)
    if bank_version <= 126:
        return _PROP_ID_V126.get(pid)
    if bank_version <= 145:
        return _PROP_ID_V128_145.get(pid)
    if bank_version <= 150:
        return _PROP_ID_V150.get(pid)
    if bank_version < 172:
        return _PROP_ID_V154.get(pid)
    return _PROP_ID_V172.get(pid)


# ---------------------------------------------------------------------------
# AkRTPC_ParameterID tables (used by RTPC curves and CAkState properties)
# ---------------------------------------------------------------------------

_RTPC_PARAM_V89: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "BusVolume",
    0x05: "PlayMechanismSpecialTransitionsValue",
    0x06: "InitialDelay",
    0x08: "Priority",
    0x09: "MaxNumInstances",
    0x0A: "PositioningType",
    0x0B: "Positioning_Divergence_Center_PCT",
    0x0C: "Positioning_Cone_Attenuation_ON_OFF",
    0x0D: "Positioning_Cone_Attenuation",
    0x0E: "Positioning_Cone_LPF",
    0x0F: "UserAuxSendVolume0",
    0x10: "UserAuxSendVolume1",
    0x11: "UserAuxSendVolume2",
    0x12: "UserAuxSendVolume3",
    0x13: "GameAuxSendVolume",
    0x14: "Position_PAN_X_2D",
    0x15: "Position_PAN_Y_2D",
    0x16: "OutputBusVolume",
    0x17: "OutputBusLPF",
    0x18: "BypassFX0",
    0x19: "BypassFX1",
    0x1A: "BypassFX2",
    0x1B: "BypassFX3",
    0x1C: "BypassAllFX",
    0x1D: "FeedbackVolume",
    0x1E: "FeedbackLowpass",
    0x1F: "FeedbackPitch",
    0x20: "HDRBusThreshold",
    0x21: "HDRBusReleaseTime",
    0x22: "HDRBusRatio",
    0x23: "HDRActiveRange",
    0x24: "MakeUpGain",
    0x25: "Position_PAN_X_3D",
    0x26: "Position_PAN_Y_3D",
}

_RTPC_PARAM_V113: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "HPF",
    0x05: "BusVolume",
    0x06: "InitialDelay",
    0x07: "PlayMechanismSpecialTransitionsValue",
    0x08: "Priority",
    0x09: "MaxNumInstances",
    0x0A: "PositioningType",
    0x0B: "Positioning_Divergence_Center_PCT",
    0x0C: "Positioning_Cone_Attenuation_ON_OFF",
    0x0D: "Positioning_Cone_Attenuation",
    0x0E: "Positioning_Cone_LPF",
    0x0F: "Positioning_Cone_HPF",
    0x13: "GameAuxSendVolume",
    0x14: "Position_PAN_X_2D",
    0x15: "Position_PAN_Y_2D",
    0x18: "BypassFX0",
    0x19: "BypassFX1",
    0x1A: "BypassFX2",
    0x1B: "BypassFX3",
    0x1C: "BypassAllFX",
    0x1D: "FeedbackVolume",
    0x1E: "FeedbackLowpass",
    0x1F: "FeedbackPitch",
    0x20: "HDRBusThreshold",
    0x21: "HDRBusReleaseTime",
    0x22: "HDRBusRatio",
    0x23: "HDRActiveRange",
    0x24: "MakeUpGain",
    0x25: "Position_PAN_X_3D",
    0x26: "Position_PAN_Y_3D",
    0x27: "MidiTransposition",
    0x28: "MidiVelocityOffset",
    0x29: "PlaybackSpeed",
    0x2A: "ModulatorLfoDepth",
    0x2B: "ModulatorLfoAttack",
    0x2C: "ModulatorLfoFrequency",
    0x2D: "ModulatorLfoWaveform",
    0x2E: "ModulatorLfoSmoothing",
    0x2F: "ModulatorLfoPWM",
    0x30: "ModulatorLfoInitialPhase",
    0x31: "ModulatorLfoRetrigger",
    0x32: "ModulatorEnvelopeAttackTime",
    0x33: "ModulatorEnvelopeAttackCurve",
    0x34: "ModulatorEnvelopeDecayTime",
    0x35: "ModulatorEnvelopeSustainLevel",
    0x36: "ModulatorEnvelopeSustainTime",
    0x37: "ModulatorEnvelopeReleaseTime",
    0x38: "UserAuxSendVolume0",
    0x39: "UserAuxSendVolume1",
    0x3A: "UserAuxSendVolume2",
    0x3B: "UserAuxSendVolume3",
    0x3C: "OutputBusVolume",
    0x3D: "OutputBusHPF",
    0x3E: "OutputBusLPF",
    0x3F: "MuteRatio",
}

_RTPC_PARAM_V118: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "HPF",
    0x05: "BusVolume",
    0x06: "InitialDelay",
    0x07: "MakeUpGain",
    0x08: "FeedbackVolume",
    0x09: "FeedbackLowpass",
    0x0A: "FeedbackPitch",
    0x0B: "MidiTransposition",
    0x0C: "MidiVelocityOffset",
    0x0D: "PlaybackSpeed",
    0x0E: "MuteRatio",
    0x0F: "PlayMechanismSpecialTransitionsValue",
    0x10: "Priority",
    0x11: "MaxNumInstances",
    0x12: "Position_PAN_X_2D",
    0x13: "Position_PAN_Y_2D",
    0x14: "Position_PAN_X_3D",
    0x15: "Position_PAN_Y_3D",
    0x16: "Position_PAN_Z_3D",
    0x17: "PositioningType",
    0x18: "Positioning_Divergence_Center_PCT",
    0x19: "Positioning_Cone_Attenuation_ON_OFF",
    0x1A: "Positioning_Cone_Attenuation",
    0x1B: "Positioning_Cone_LPF",
    0x1C: "Positioning_Cone_HPF",
    0x1D: "BypassFX0",
    0x1E: "BypassFX1",
    0x1F: "BypassFX2",
    0x20: "BypassFX3",
    0x21: "BypassAllFX",
    0x22: "HDRBusThreshold",
    0x23: "HDRBusReleaseTime",
    0x24: "HDRBusRatio",
    0x25: "HDRActiveRange",
    0x26: "GameAuxSendVolume",
    0x27: "UserAuxSendVolume0",
    0x28: "UserAuxSendVolume1",
    0x29: "UserAuxSendVolume2",
    0x2A: "UserAuxSendVolume3",
    0x2B: "OutputBusVolume",
    0x2C: "OutputBusHPF",
    0x2D: "OutputBusLPF",
}

_RTPC_PARAM_V120_134: Dict[int, str] = {
    0x00: "Volume",
    0x01: "LFE",
    0x02: "Pitch",
    0x03: "LPF",
    0x04: "HPF",
    0x05: "BusVolume",
    0x06: "InitialDelay",
    0x07: "MakeUpGain",
    0x08: "FeedbackVolume",
    0x09: "FeedbackLowpass",
    0x0A: "FeedbackPitch",
    0x0B: "MidiTransposition",
    0x0C: "MidiVelocityOffset",
    0x0D: "PlaybackSpeed",
    0x0E: "MuteRatio",
    0x0F: "PlayMechanismSpecialTransitionsValue",
    0x10: "MaxNumInstances",
    0x11: "Priority",
    0x12: "Position_PAN_X_2D",
    0x13: "Position_PAN_Y_2D",
    0x14: "Position_PAN_X_3D",
    0x15: "Position_PAN_Y_3D",
    0x16: "Position_PAN_Z_3D",
    0x17: "PositioningTypeBlend",
    0x18: "Positioning_Divergence_Center_PCT",
    0x19: "Positioning_Cone_Attenuation_ON_OFF",
    0x1A: "Positioning_Cone_Attenuation",
    0x1B: "Positioning_Cone_LPF",
    0x1C: "Positioning_Cone_HPF",
    0x1D: "BypassFX0",
    0x1E: "BypassFX1",
    0x1F: "BypassFX2",
    0x20: "BypassFX3",
    0x21: "BypassAllFX",
    0x22: "HDRBusThreshold",
    0x23: "HDRBusReleaseTime",
    0x24: "HDRBusRatio",
    0x25: "HDRActiveRange",
    0x26: "GameAuxSendVolume",
    0x27: "UserAuxSendVolume0",
    0x28: "UserAuxSendVolume1",
    0x29: "UserAuxSendVolume2",
    0x2A: "UserAuxSendVolume3",
    0x2B: "OutputBusVolume",
    0x2C: "OutputBusHPF",
    0x2D: "OutputBusLPF",
    0x2E: "Positioning_EnableAttenuation",
    0x2F: "UserAuxSendLPF0",
    0x30: "UserAuxSendLPF1",
    0x31: "UserAuxSendLPF2",
    0x32: "UserAuxSendLPF3",
    0x33: "UserAuxSendHPF0",
    0x34: "UserAuxSendHPF1",
    0x35: "UserAuxSendHPF2",
    0x36: "UserAuxSendHPF3",
    0x37: "GameAuxSendLPF",
    0x38: "GameAuxSendHPF",
}

_RTPC_PARAM_V135_145: Dict[int, str] = {
    **{k: v for k, v in _RTPC_PARAM_V120_134.items() if k <= 0x2E},
    0x2F: "ReflectionsVolume",
    0x30: "UserAuxSendLPF0",
    0x31: "UserAuxSendLPF1",
    0x32: "UserAuxSendLPF2",
    0x33: "UserAuxSendLPF3",
    0x34: "UserAuxSendHPF0",
    0x35: "UserAuxSendHPF1",
    0x36: "UserAuxSendHPF2",
    0x37: "UserAuxSendHPF3",
    0x38: "GameAuxSendLPF",
    0x39: "GameAuxSendHPF",
    0x3A: "Position_PAN_Z_2D",
    0x3B: "BypassAllMetadata",
}

_RTPC_PARAM_V150: Dict[int, str] = {k: v for k, v in _PROP_ID_V150.items() if k <= 0x37}
_RTPC_PARAM_V154: Dict[int, str] = {k: v for k, v in _PROP_ID_V154.items() if k <= 0x38}
_RTPC_PARAM_V172: Dict[int, str] = {k: v for k, v in _PROP_ID_V172.items() if k <= 0x38}

RTPC_MODULATOR_PARAM_NAMES: Dict[int, str] = {
    0x00: "ModulatorLfoDepth",
    0x01: "ModulatorLfoAttack",
    0x02: "ModulatorLfoFrequency",
    0x03: "ModulatorLfoWaveform",
    0x04: "ModulatorLfoSmoothing",
    0x05: "ModulatorLfoPWM",
    0x06: "ModulatorLfoInitialPhase",
    0x07: "ModulatorLfoRetrigger",
    0x08: "ModulatorEnvelopeAttackTime",
    0x09: "ModulatorEnvelopeAttackCurve",
    0x0A: "ModulatorEnvelopeDecayTime",
    0x0B: "ModulatorEnvelopeSustainLevel",
    0x0C: "ModulatorEnvelopeSustainTime",
    0x0D: "ModulatorEnvelopeReleaseTime",
    0x0E: "ModulatorTimePlaybackSpeed",
    0x0F: "ModulatorTimeInitialDelay",
}

# From v150, RTPC targets share AkModulatorPropID numbering. Scope and
# StopPlayback precede the LFO, and three non-RTPC fields precede Time_PlaybackRate.
_RTPC_MODULATOR_PARAM_V150: Dict[int, str] = {
    **{pid + 2: RTPC_MODULATOR_PARAM_NAMES[pid] for pid in range(0x0E)},
    0x13: "ModulatorTimePlaybackSpeed",
    0x14: "ModulatorTimeInitialDelay",
}


def rtpc_param_table(bank_version: int, *, modulator: bool = False) -> Dict[int, str]:
    """Return the version-accurate AkRTPC_ParameterID table."""
    if modulator:
        return _RTPC_MODULATOR_PARAM_V150 if bank_version >= 150 else RTPC_MODULATOR_PARAM_NAMES
    if bank_version <= 89:
        return _RTPC_PARAM_V89
    if bank_version <= 113:
        return _RTPC_PARAM_V113
    if bank_version == 118:
        return _RTPC_PARAM_V118
    if bank_version <= 134:
        return _RTPC_PARAM_V120_134
    if bank_version <= 145:
        return _RTPC_PARAM_V135_145
    if bank_version <= 150:
        return _RTPC_PARAM_V150
    return _RTPC_PARAM_V154 if bank_version < 172 else _RTPC_PARAM_V172


def state_prop_name(pid: int, bank_version: int) -> Optional[str]:
    """Return the property name for a CAkState or inline StateChunk property."""
    return rtpc_param_table(bank_version, modulator=False).get(pid)


# ---------------------------------------------------------------------------
# Action type codes & dispatch classes (version-aware, incl. v150+ remapping)
# ---------------------------------------------------------------------------

_ACTION_TYPE_NAMES_V62: Dict[int, str] = {
    0x0000: "None",
    0x0102: "Stop_E",
    0x0103: "Stop_E_O",
    0x0104: "Stop_ALL",
    0x0105: "Stop_ALL_O",
    0x0108: "Stop_AE",
    0x0109: "Stop_AE_O",
    0x0202: "Pause_E",
    0x0203: "Pause_E_O",
    0x0204: "Pause_ALL",
    0x0205: "Pause_ALL_O",
    0x0208: "Pause_AE",
    0x0209: "Pause_AE_O",
    0x0302: "Resume_E",
    0x0303: "Resume_E_O",
    0x0304: "Resume_ALL",
    0x0305: "Resume_ALL_O",
    0x0308: "Resume_AE",
    0x0309: "Resume_AE_O",
    0x0403: "Play",
    0x0503: "PlayAndContinue",
    0x0602: "Mute_M",
    0x0603: "Mute_O",
    0x0702: "Unmute_M",
    0x0703: "Unmute_O",
    0x0704: "Unmute_ALL",
    0x0705: "Unmute_ALL_O",
    0x0708: "Unmute_AE",
    0x0709: "Unmute_AE_O",
    0x0802: "SetPitch_M",
    0x0803: "SetPitch_O",
    0x0902: "ResetPitch_M",
    0x0903: "ResetPitch_O",
    0x0904: "ResetPitch_ALL",
    0x0905: "ResetPitch_ALL_O",
    0x0908: "ResetPitch_AE",
    0x0909: "ResetPitch_AE_O",
    0x0A02: "SetVolume_M",
    0x0A03: "SetVolume_O",
    0x0B02: "ResetVolume_M",
    0x0B03: "ResetVolume_O",
    0x0B04: "ResetVolume_ALL",
    0x0B05: "ResetVolume_ALL_O",
    0x0B08: "ResetVolume_AE",
    0x0B09: "ResetVolume_AE_O",
    0x0C02: "SetBusVolume_M",
    0x0C03: "SetBusVolume_O",
    0x0D02: "ResetBusVolume_M",
    0x0D03: "ResetBusVolume_O",
    0x0D04: "ResetBusVolume_ALL",
    0x0D08: "ResetBusVolume_AE",
    0x0E02: "SetLPF_M",
    0x0E03: "SetLPF_O",
    0x0F02: "ResetLPF_M",
    0x0F03: "ResetLPF_O",
    0x0F04: "ResetLPF_ALL",
    0x0F05: "ResetLPF_ALL_O",
    0x0F08: "ResetLPF_AE",
    0x0F09: "ResetLPF_AE_O",
    0x1002: "UseState_E",
    0x1102: "UnuseState_E",
    0x1204: "SetState",
    0x1302: "SetGameParameter",
    0x1303: "SetGameParameter_O",
    0x1402: "ResetGameParameter",
    0x1403: "ResetGameParameter_O",
    0x1511: "StopEvent",
    0x1611: "PauseEvent",
    0x1711: "ResumeEvent",
    0x1820: "Duck",
    0x1901: "SetSwitch",
    0x1A02: "BypassFX_M",
    0x1A03: "BypassFX_O",
    0x1B02: "ResetBypassFX_M",
    0x1B03: "ResetBypassFX_O",
    0x1B04: "ResetBypassFX_ALL",
    0x1B05: "ResetBypassFX_ALL_O",
    0x1B08: "ResetBypassFX_AE",
    0x1B09: "ResetBypassFX_AE_O",
    0x1C02: "Break_E",
    0x1C03: "Break_E_O",
    0x1D00: "Trigger",
    0x1D01: "Trigger_O",
    0x1D02: "Trigger_E",
    0x1D03: "Trigger_E_O",
    0x1E02: "Seek_E",
    0x1E03: "Seek_E_O",
    0x1E04: "Seek_ALL",
    0x1E05: "Seek_ALL_O",
    0x1E08: "Seek_AE",
    0x1E09: "Seek_AE_O",
    0x1F02: "Release",
    0x1F03: "Release_O",
    0x2002: "SetHPF_M",
    0x2003: "SetHPF_O",
    0x2103: "PlayEvent",
    0x2202: "ResetPlaylist_E",
    0x2203: "ResetPlaylist_E_O",
    0x2303: "PlayEventUnknown_O",
    0x3002: "ResetHPF_M",
    0x3003: "ResetHPF_O",
    0x3004: "ResetHPF_ALL",
    0x3005: "ResetHPF_ALL_O",
    0x3008: "ResetHPF_AE",
    0x3009: "ResetHPF_AE_O",
    0x3102: "SetFX_M",
    0x3202: "ResetSetFX_M",
    0x3204: "ResetSetFX_ALL",
    0x3302: "SetBypassFXSlot_M",
    0x3303: "SetBypassFXSlot_O",
    0x3402: "ResetBypassFXSlot_M",
    0x3403: "ResetBypassFXSlot_O",
    0x3404: "ResetBypassFXSlot_ALL",
    0x3405: "ResetBypassFXSlot_ALL_O",
    0x3502: "SetBypassAllFX_M",
    0x3503: "SetBypassAllFX_O",
    0x3602: "ResetBypassAllFX_M",
    0x3603: "ResetBypassAllFX_O",
    0x3604: "ResetBypassAllFX_ALL",
    0x3605: "ResetBypassAllFX_ALL_O",
    0x3702: "ResetAllBypassFX_M",
    0x3703: "ResetAllBypassFX_O",
    0x3704: "ResetAllBypassFX_ALL",
    0x3705: "ResetAllBypassFX_ALL_O",
    0x4000: "NoOp",
}

_ACTION_TYPE_NAMES_V150: Dict[int, str] = {
    # Break and Trigger replaced both BypassFX families, including their scope variants.
    **{code: name for code, name in _ACTION_TYPE_NAMES_V62.items() if code >> 8 not in (0x1A, 0x1B)},
    0x1A02: "Break_E",
    0x1A03: "Break_E_O",
    0x1B00: "Trigger",
    0x1B01: "Trigger_O",
    0x1B02: "Trigger_E",
    0x1B03: "Trigger_E_O",
}

_ACTION_TYPE_NAMES_V172: Dict[int, str] = {
    **_ACTION_TYPE_NAMES_V150,
    0x0D05: "ResetBusVolume_ALL_O",
}

_ACTION_CLASS_V62: Dict[int, str] = {
    0x0100: "CAkActionStop",
    0x0200: "CAkActionPause",
    0x0300: "CAkActionResume",
    0x0400: "CAkActionPlay",
    0x0500: "CAkActionPlayAndContinue",
    0x0600: "CAkActionMute",
    0x0700: "CAkActionMute",
    0x0800: "CAkActionSetAKProp",
    0x0900: "CAkActionSetAKProp",
    0x0A00: "CAkActionSetAKProp",
    0x0B00: "CAkActionSetAKProp",
    0x0C00: "CAkActionSetAKProp",
    0x0D00: "CAkActionSetAKProp",
    0x0E00: "CAkActionSetAKProp",
    0x0F00: "CAkActionSetAKProp",
    0x1000: "CAkActionUseState",
    0x1100: "CAkActionUseState",
    0x1200: "CAkActionSetState",
    0x1300: "CAkActionSetGameParameter",
    0x1400: "CAkActionSetGameParameter",
    0x1500: "CAkActionEvent",
    0x1600: "CAkActionEvent",
    0x1700: "CAkActionEvent",
    0x1800: "CAkActionDuck",
    0x1900: "CAkActionSetSwitch",
    0x1A00: "CAkActionBypassFX",
    0x1B00: "CAkActionBypassFX",
    0x1C00: "CAkActionBreak",
    0x1D00: "CAkActionTrigger",
    0x1E00: "CAkActionSeek",
    0x1F00: "CAkActionRelease",
    0x2000: "CAkActionSetAKProp",
    0x2100: "CAkActionPlayEvent",
    0x2200: "CAkActionResetPlaylist",
    0x2300: "CAkActionPlayEventUnknown",
    0x3000: "CAkActionSetAKProp",
    0x3100: "CAkActionSetFX",
    0x3200: "CAkActionSetFX",
    0x3300: "CAkActionBypassFX",
    0x3400: "CAkActionBypassFX",
    0x3500: "CAkActionBypassFX",
    0x3600: "CAkActionBypassFX",
    0x3700: "CAkActionBypassFX",
    0x4000: "CAkActionNoOp",
}

_ACTION_CLASS_V150: Dict[int, str] = {
    **_ACTION_CLASS_V62,
    0x1A00: "CAkActionBreak",
    0x1B00: "CAkActionTrigger",
}


def action_type_table(bank_version: int) -> Dict[int, str]:
    if bank_version >= 172:
        return _ACTION_TYPE_NAMES_V172
    return _ACTION_TYPE_NAMES_V150 if bank_version >= 150 else _ACTION_TYPE_NAMES_V62


def action_class_name(action_type: int, bank_version: int) -> str:
    table = _ACTION_CLASS_V150 if bank_version >= 150 else _ACTION_CLASS_V62
    return table.get(action_type & 0xFF00, "CAkAction")


# ---------------------------------------------------------------------------
# Attenuation curve slot names (informational)
# ---------------------------------------------------------------------------

ATTENUATION_SLOT_NAMES_V141: Tuple[str, ...] = (
    "VolumeDry",
    "VolumeAuxGame",
    "VolumeAuxUser",
    "LPF",
    "HPF",
    "Spread",
    "Focus",
)

_ATTENUATION_GROUPS = ("Obstruction", "Occlusion", "Diffraction", "Transmission")
ATTENUATION_SLOT_NAMES_V145 = ATTENUATION_SLOT_NAMES_V141 + tuple(
    group + curve for group in _ATTENUATION_GROUPS for curve in ("Volume", "LPF", "HPF")
)
ATTENUATION_SLOT_NAMES_V172 = ATTENUATION_SLOT_NAMES_V141[:5] + ("HighShelf", "Spread", "Focus") + tuple(
    group + curve for group in _ATTENUATION_GROUPS for curve in ("Volume", "LPF", "HPF", "HSF")
)


def attenuation_slot_names(bank_version: int) -> Tuple[str, ...]:
    """Return one label per serialized curve slot, leaving legacy labels blank."""
    if bank_version <= 89:
        return ("",) * (4 if 62 < bank_version <= 72 else 5)
    if bank_version <= 141:
        return ATTENUATION_SLOT_NAMES_V141
    if bank_version < 172:
        return ATTENUATION_SLOT_NAMES_V145
    return ATTENUATION_SLOT_NAMES_V172
