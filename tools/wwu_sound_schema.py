"""Schema-verified Sound property definitions across Wwise 2017.1-2026.1 (Schemas 80-139).

Derived directly from official Wwise Authoring WObjects.xml declarations across 11
installed builds (2017.1.3.6377 through 2026.1.5.9357).
  - linked=True  (SupportLink="true")  -> <Property Name="..." Type="...">\
<ValueList><Value>...</Value></ValueList></Property>
  - linked=False (no SupportLink)      -> <Property Name="..." Type="..." Value="..."/>
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class SoundPropertySpec:
    name: str
    xml_type: str
    default: Any
    linked: bool
    min_schema: int = 80
    max_schema: Optional[int] = None
    min_value: Optional[float] = None
    max_value: Optional[float] = None
    enum_values: Optional[Tuple[int, ...]] = None
    allows_rtpc: bool = False
    allows_modifier: bool = False
    section: str = "basic"

    def available_in(self, schema: int) -> bool:
        if schema < self.min_schema:
            return False
        if self.max_schema is not None and schema > self.max_schema:
            return False
        return True

    def effective_min(self, schema: int) -> Optional[float]:
        # Priority range widened from [1, 100] (schema < 110) to [0, 100] (schema >= 110).
        if self.name == "Priority":
            return 0 if schema >= 110 else 1
        return self.min_value

    def effective_enums(self, schema: int) -> Optional[Tuple[int, ...]]:
        # SpeakerPanning added enum 2 in Wwise 2022.1 (schema >= 110).
        if self.name == "SpeakerPanning":
            return (0, 1, 2) if schema >= 110 else (0, 1)
        return self.enum_values


# Complete safe Sound property catalog for offline WWU inspection and patching.
# Note: 2017-era positioning sub-flags (EnablePositioning/Spatialization/etc.) are
# intentionally excluded from direct offline writes because positioning edits require
# consistent OverridePositioning + PositioningType/3DSpatialization coordination.
SOUND_PROPERTY_LIST: Tuple[SoundPropertySpec, ...] = (
    # --- Core scalar faders (original 5 WWU scalars) ---
    SoundPropertySpec("Volume", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, True, "volume"),
    SoundPropertySpec("Pitch", "int32", 0, True, 80, None, -2400, 2400, None, True, True, "volume"),
    SoundPropertySpec("Lowpass", "int16", 0, True, 80, None, 0, 100, None, True, True, "volume"),
    SoundPropertySpec("Highpass", "int16", 0, True, 80, None, 0, 100, None, True, True, "volume"),
    SoundPropertySpec("MakeUpGain", "Real64", 0.0, True, 80, None, -96.0, 96.0, None, False, False, "volume"),
    # --- Basic & playback ---
    SoundPropertySpec("Inclusion", "bool", True, True, 80, None, None, None, None, False, False, "basic"),
    SoundPropertySpec("InitialDelay", "Real64", 0.0, True, 80, None, 0.0, 3600.0, None, True, True, "basic"),
    SoundPropertySpec("IsVoice", "bool", False, False, 80, None, None, None, None, False, False, "basic"),
    SoundPropertySpec("IsNonCachable", "bool", False, True, 80, None, None, None, None, False, False, "basic"),
    SoundPropertySpec("Weight", "Real64", 50.0, True, 80, None, 0.001, 100.0, None, False, False, "basic"),
    SoundPropertySpec("OverrideColor", "bool", False, False, 89, None, None, None, None, False, False, "basic"),
    SoundPropertySpec("Color", "int16", 0, False, 89, None, 0, 26, None, False, False, "basic"),
    SoundPropertySpec("OverrideMetadata", "bool", False, False, 103, None, None, None, None, False, False, "basic"),
    # --- Streaming ---
    SoundPropertySpec(
        "IsStreamingEnabled", "bool", False, True, 80, None, None, None, None, False, False, "streaming"
    ),
    SoundPropertySpec("IsZeroLantency", "bool", False, True, 80, 103, None, None, None, False, False, "streaming"),
    SoundPropertySpec("IsZeroLatency", "bool", False, True, 110, None, None, None, None, False, False, "streaming"),
    SoundPropertySpec("PreFetchLength", "int16", 100, True, 80, None, 0, 10000, None, False, False, "streaming"),
    # --- Looping ---
    SoundPropertySpec("IsLoopingEnabled", "bool", False, False, 80, None, None, None, None, False, False, "loop"),
    SoundPropertySpec("IsLoopingInfinite", "bool", True, False, 80, None, None, None, None, False, False, "loop"),
    SoundPropertySpec("LoopCount", "int32", 2, False, 80, None, 1, 32767, None, False, True, "loop"),
    # --- Output & conversion ---
    SoundPropertySpec("OverrideOutput", "bool", False, False, 80, None, None, None, None, False, False, "output"),
    SoundPropertySpec("OutputBusVolume", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "output"),
    SoundPropertySpec("OutputBusLowpass", "int16", 0, True, 80, None, 0, 100, None, True, False, "output"),
    SoundPropertySpec("OutputBusHighpass", "int16", 0, True, 80, None, 0, 100, None, True, False, "output"),
    SoundPropertySpec(
        "OutputBusDualshelf", "Real64", 0.0, True, 133, None, -200.0, 200.0, None, True, False, "output"
    ),
    SoundPropertySpec(
        "OverrideConversion", "bool", False, False, 80, None, None, None, None, False, False, "conversion"
    ),
    # --- Positioning ---
    SoundPropertySpec(
        "OverridePositioning", "bool", False, False, 80, None, None, None, None, False, False, "positioning"
    ),
    SoundPropertySpec("PositioningType", "int16", 0, False, 80, 80, None, None, (0, 1), True, False, "positioning"),
    SoundPropertySpec(
        "3DSpatialization", "int16", 0, False, 89, None, None, None, (0, 1, 2), False, False, "positioning"
    ),
    SoundPropertySpec("3DPosition", "int16", 0, False, 89, None, None, None, (0, 1, 2), False, False, "positioning"),
    SoundPropertySpec(
        "SpeakerPanning", "int16", 0, False, 89, None, None, None, (0, 1, 2), False, False, "positioning"
    ),
    SoundPropertySpec(
        "SpeakerPanning3DSpatializationMix", "int32", 100, False, 89, None, 0, 100, None, True, False, "positioning"
    ),
    SoundPropertySpec(
        "ListenerRelativeRouting", "bool", True, False, 89, None, None, None, None, False, False, "positioning"
    ),
    SoundPropertySpec(
        "HoldEmitterPositionOrientation",
        "bool",
        False,
        False,
        89,
        None,
        None,
        None,
        None,
        False,
        False,
        "positioning",
    ),
    SoundPropertySpec(
        "HoldListenerOrientation", "bool", False, False, 89, None, None, None, None, False, False, "positioning"
    ),
    SoundPropertySpec("CenterPercentage", "int32", 0, True, 89, None, 0, 100, None, True, False, "positioning"),
    SoundPropertySpec(
        "EnableAttenuation", "bool", True, False, 94, None, None, None, None, False, False, "positioning"
    ),
    SoundPropertySpec(
        "EnableDiffraction", "bool", False, False, 97, None, None, None, None, False, False, "positioning"
    ),
    SoundPropertySpec(
        "AttenuationDistanceScaling", "Real32", 1.0, False, 123, None, 0.01, 100.0, None, True, False, "positioning"
    ),
    # --- Concurrency / playback limit ---
    SoundPropertySpec(
        "UseMaxSoundPerInstance", "bool", False, True, 80, None, None, None, None, False, False, "limit"
    ),
    SoundPropertySpec("MaxSoundPerInstance", "int16", 50, True, 80, None, 1, 1000, None, False, False, "limit"),
    SoundPropertySpec(
        "IgnoreParentMaxSoundInstance", "bool", False, False, 80, None, None, None, None, False, False, "limit"
    ),
    SoundPropertySpec("IsGlobalLimit", "int16", 0, False, 80, None, None, None, (0, 1), False, False, "limit"),
    SoundPropertySpec("MaxReachedBehavior", "int16", 0, False, 80, None, None, None, (0, 1), False, False, "limit"),
    SoundPropertySpec("OverLimitBehavior", "int16", 0, False, 80, None, None, None, (0, 1), False, False, "limit"),
    # --- Virtual voice & priority ---
    SoundPropertySpec(
        "OverrideVirtualVoice", "bool", False, False, 80, None, None, None, None, False, False, "virtual_voice"
    ),
    SoundPropertySpec(
        "VirtualVoiceQueueBehavior", "int16", 1, False, 80, None, None, None, (0, 1, 2), False, False, "virtual_voice"
    ),
    SoundPropertySpec(
        "BelowThresholdBehavior", "int16", 0, False, 80, None, None, None, (0, 1, 2, 3), False, False, "virtual_voice"
    ),
    SoundPropertySpec("OverridePriority", "bool", False, False, 80, None, None, None, None, False, False, "priority"),
    SoundPropertySpec("Priority", "int16", 50, True, 80, None, 0, 100, None, True, False, "priority"),
    SoundPropertySpec(
        "PriorityDistanceFactor", "bool", False, False, 80, None, None, None, None, False, False, "priority"
    ),
    SoundPropertySpec(
        "PriorityDistanceOffset", "int16", -10, True, 80, None, -100, 100, None, False, False, "priority"
    ),
    # --- HDR & loudness ---
    SoundPropertySpec(
        "EnableLoudnessNormalization", "bool", False, False, 80, None, None, None, None, False, False, "hdr"
    ),
    SoundPropertySpec(
        "LoudnessNormalizationType", "int16", 0, False, 119, None, None, None, (0, 1), False, False, "hdr"
    ),
    SoundPropertySpec(
        "LoudnessNormalizationTarget", "Real64", -23.0, False, 119, None, -96.0, 0.0, None, False, False, "hdr"
    ),
    SoundPropertySpec("OverrideHdrEnvelope", "bool", False, False, 80, None, None, None, None, False, False, "hdr"),
    SoundPropertySpec("HdrEnableEnvelope", "bool", False, False, 80, None, None, None, None, False, False, "hdr"),
    SoundPropertySpec(
        "HdrEnvelopeSensitivity", "Real64", 20.0, False, 80, None, 0.0, 100.0, None, False, False, "hdr"
    ),
    SoundPropertySpec("HdrActiveRange", "Real64", 12.0, True, 80, None, 0.0, 96.0, None, True, False, "hdr"),
    # --- Auxiliary sends & early reflections ---
    SoundPropertySpec("OverrideGameAuxSends", "bool", False, False, 80, None, None, None, None, False, False, "aux"),
    SoundPropertySpec("UseGameAuxSends", "bool", False, False, 80, None, None, None, None, False, False, "aux"),
    SoundPropertySpec("GameAuxSendVolume", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("GameAuxSendLPF", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("GameAuxSendHPF", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("GameAuxSendDSF", "Real64", 0.0, True, 133, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("OverrideUserAuxSends", "bool", False, False, 80, None, None, None, None, False, False, "aux"),
    SoundPropertySpec("UserAuxSendVolume0", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendVolume1", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendVolume2", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendVolume3", "Real64", 0.0, True, 80, None, -200.0, 200.0, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendLPF0", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendLPF1", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendLPF2", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendLPF3", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendHPF0", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendHPF1", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendHPF2", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec("UserAuxSendHPF3", "int16", 0, True, 89, None, 0, 100, None, True, False, "aux"),
    SoundPropertySpec(
        "OverrideEarlyReflections", "bool", False, False, 97, None, None, None, None, False, False, "aux"
    ),
    SoundPropertySpec("ReflectionsVolume", "Real64", 0.0, True, 97, None, -200.0, 200.0, None, True, False, "aux"),
    # --- Effects & analysis ---
    SoundPropertySpec("OverrideEffect", "bool", False, False, 80, None, None, None, None, False, False, "effects"),
    SoundPropertySpec("BypassEffect", "bool", False, True, 80, None, None, None, None, True, False, "effects"),
    SoundPropertySpec("BypassEffect0", "bool", False, True, 80, 110, None, None, None, True, False, "effects"),
    SoundPropertySpec("BypassEffect1", "bool", False, True, 80, 110, None, None, None, True, False, "effects"),
    SoundPropertySpec("BypassEffect2", "bool", False, True, 80, 110, None, None, None, True, False, "effects"),
    SoundPropertySpec("BypassEffect3", "bool", False, True, 80, 110, None, None, None, True, False, "effects"),
    SoundPropertySpec("RenderEffect0", "bool", False, True, 80, 110, None, None, None, False, False, "effects"),
    SoundPropertySpec("RenderEffect1", "bool", False, True, 80, 110, None, None, None, False, False, "effects"),
    SoundPropertySpec("RenderEffect2", "bool", False, True, 80, 110, None, None, None, False, False, "effects"),
    SoundPropertySpec("RenderEffect3", "bool", False, True, 80, 110, None, None, None, False, False, "effects"),
    SoundPropertySpec("OverrideAnalysis", "bool", False, False, 80, None, None, None, None, False, False, "analysis"),
    # --- MIDI ---
    SoundPropertySpec(
        "OverrideMidiEventsBehavior", "bool", False, False, 80, None, None, None, None, False, False, "midi"
    ),
    SoundPropertySpec(
        "OverrideMidiNoteTracking", "bool", False, False, 80, None, None, None, None, False, False, "midi"
    ),
    SoundPropertySpec(
        "EnableMidiNoteTracking", "bool", False, False, 80, None, None, None, None, False, False, "midi"
    ),
    SoundPropertySpec("MidiPlayOnNoteType", "int16", 1, False, 80, None, None, None, (1, 2), False, False, "midi"),
    SoundPropertySpec("MidiBreakOnNoteOff", "bool", False, False, 80, None, None, None, None, False, False, "midi"),
    SoundPropertySpec("MidiChannelFilter", "int32", 65535, False, 80, None, 0, 65535, None, False, False, "midi"),
    SoundPropertySpec("MidiKeyFilterMin", "int32", 0, False, 80, None, 0, 127, None, False, False, "midi"),
    SoundPropertySpec("MidiKeyFilterMax", "int32", 127, False, 80, None, 0, 127, None, False, False, "midi"),
    SoundPropertySpec("MidiVelocityFilterMin", "int32", 0, False, 80, None, 0, 127, None, False, False, "midi"),
    SoundPropertySpec("MidiVelocityFilterMax", "int32", 127, False, 80, None, 0, 127, None, False, False, "midi"),
    SoundPropertySpec("MidiTrackingRootNote", "int32", 60, False, 80, None, 0, 127, None, False, False, "midi"),
    SoundPropertySpec("MidiTransposition", "int32", 0, False, 80, None, -127, 127, None, True, False, "midi"),
    SoundPropertySpec("MidiVelocityOffset", "int32", 0, False, 80, None, -127, 127, None, True, False, "midi"),
)

SPECS_BY_NAME: Dict[str, SoundPropertySpec] = {spec.name: spec for spec in SOUND_PROPERTY_LIST}
ALL_WWU_FIELD_KEYS: Tuple[str, ...] = tuple(f"property:{spec.name}" for spec in SOUND_PROPERTY_LIST)

_INT_RE = re.compile(r"^[+-]?[0-9]{1,10}$")
_FLOAT_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$")


def resolve_spec(name: str, schema: int | str) -> SoundPropertySpec:
    """Resolve a Sound property name (handling schema-version spelling aliases)."""
    schema_int = int(schema)
    target = name
    if name in ("IsZeroLatency", "IsZeroLantency"):
        target = "IsZeroLatency" if schema_int >= 110 else "IsZeroLantency"
    spec = SPECS_BY_NAME.get(target)
    if spec is None or not spec.available_in(schema_int):
        raise ValueError(f"Property '{name}' is not supported in WWU schema {schema_int}.")
    return spec


def parse_xml_value(spec: SoundPropertySpec, text: Optional[str], schema: int | str = 80) -> Any:
    """Parse and range-check an XML text value against the property's Wwise schema."""
    schema_int = int(schema)
    if text is None:
        raise ValueError(f"Missing value for {spec.name}")
    raw = text.strip()
    if spec.xml_type == "bool":
        if raw in ("True", "False"):
            return raw == "True"
        raise ValueError(f"Invalid bool value for {spec.name}: {raw!r}")
    if spec.xml_type in ("int16", "int32"):
        if not _INT_RE.fullmatch(raw):
            raise ValueError(f"Invalid int value for {spec.name}: {raw!r}")
        value = int(raw)
        enums = spec.effective_enums(schema_int)
        if enums is not None:
            if value not in enums:
                raise ValueError(f"Value {value} out of enum {enums} for {spec.name}")
            return value
        lo, hi = spec.effective_min(schema_int), spec.max_value
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            raise ValueError(f"Value {value} out of range [{lo}, {hi}] for {spec.name}")
        return value
    if spec.xml_type in ("Real64", "Real32"):
        if not _FLOAT_RE.fullmatch(raw):
            raise ValueError(f"Invalid float value for {spec.name}: {raw!r}")
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value for {spec.name}")
        lo, hi = spec.effective_min(schema_int), spec.max_value
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            raise ValueError(f"Value {value} out of range [{lo}, {hi}] for {spec.name}")
        return value
    raise ValueError(f"Unsupported xml_type {spec.xml_type} for {spec.name}")


def coerce_target_value(spec: SoundPropertySpec, raw: Any, schema: int | str = 80) -> Any:
    """Validate and normalize a Python/JSON target value for WWU writing."""
    schema_int = int(schema)
    if spec.xml_type == "bool":
        if not isinstance(raw, bool):
            raise ValueError(f"{spec.name} requires a boolean value (true/false).")
        return raw
    if spec.xml_type in ("int16", "int32"):
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ValueError(f"{spec.name} requires an integer value.")
        enums = spec.effective_enums(schema_int)
        if enums is not None:
            if raw not in enums:
                raise ValueError(f"{spec.name} must be one of {list(enums)}.")
            return raw
        lo, hi = spec.effective_min(schema_int), spec.max_value
        if (lo is not None and raw < lo) or (hi is not None and raw > hi):
            raise ValueError(f"{spec.name} must be within [{lo}, {hi}].")
        return raw
    if spec.xml_type in ("Real64", "Real32"):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError(f"{spec.name} requires a numeric value.")
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"{spec.name} requires a finite number.")
        lo, hi = spec.effective_min(schema_int), spec.max_value
        if (lo is not None and val < lo) or (hi is not None and val > hi):
            raise ValueError(f"{spec.name} must be within [{lo}, {hi}].")
        return val
    raise ValueError(f"Unsupported xml_type {spec.xml_type} for {spec.name}")


def format_xml_value(spec: SoundPropertySpec, value: Any) -> bytes:
    """Serialize a validated Python value to Wwise WWU XML bytes."""
    if spec.xml_type == "bool":
        return b"True" if value else b"False"
    if spec.xml_type in ("int16", "int32"):
        return str(int(value)).encode("ascii")
    if value == 0:
        return b"0"
    if float(value).is_integer():
        return str(int(value)).encode("ascii")
    return repr(float(value)).encode("ascii")


def values_equal(spec: SoundPropertySpec, left: Any, right: Any) -> bool:
    if spec.xml_type == "bool":
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if spec.xml_type in ("int16", "int32"):
        return not isinstance(left, bool) and not isinstance(right, bool) and int(left) == int(right)
    return (not isinstance(left, bool) and not isinstance(right, bool)
            and math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9))
