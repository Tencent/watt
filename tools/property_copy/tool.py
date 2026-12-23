"""
Property Copy
Absorb properties from a selected Wwise object and apply them to other objects.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from watt.core.app_paths import get_legacy_package_file, get_user_data_file
from watt.core.waapi_compat import normalize_response_field, normalize_year, resolve_property
from watt.core.waapi_compat.procedures import check_property_version

from ..base_tool import BaseTool
from ..live_approval import LiveApproval, StalePreview
from ..live_properties import check_scope, write_once
from ..registry import register_tool
from ..utils import ToolResult, finish_undo_group, report_undo_failure
from ..wwu_request import validate_request


# ---------------------------------------------------------------------------
# Copyable property/reference definitions
# ---------------------------------------------------------------------------

PROPERTY_KIND = "property"
REFERENCE_KIND = "reference"
FIELD_KEY_SEPARATOR = ":"
_OBJECT_BATCH = 100
_FIELD_BATCH = 32

# Format: (api_name, section_key, display_label).  These names are valid for
# Wwise 2017 object.setProperty/object.get and intentionally avoid WAQL or
# pasteProperties so the tool can work on older Authoring versions.
COPYABLE_PROPERTIES_2017: List[Tuple[str, str, str]] = [
    # Common hierarchy properties
    ("Inclusion", "basic", "Inclusion"),
    ("InitialDelay", "basic", "Initial Delay"),
    ("IsVoice", "basic", "Voice"),
    ("IsNonCachable", "basic", "Non-cacheable"),
    ("Weight", "basic", "Weight"),
    ("Volume", "volume", "Volume"),
    ("VolumeOffset", "volume", "Volume Offset"),
    ("Pitch", "volume", "Pitch"),
    ("Lowpass", "volume", "Low-pass Filter"),
    ("Highpass", "volume", "High-pass Filter"),
    ("MakeUpGain", "volume", "Make-Up Gain"),

    # Output and conversion
    ("OverrideOutput", "output", "Override Output"),
    ("OutputBusVolume", "output", "Output Bus Volume"),
    ("OutputBusLowpass", "output", "Output Bus Low-pass"),
    ("OutputBusHighpass", "output", "Output Bus High-pass"),
    ("OverrideConversion", "conversion", "Override Conversion"),

    # Positioning
    ("OverridePositioning", "positioning", "Override Positioning"),
    ("EnablePositioning", "positioning", "Enable Positioning"),
    ("PositioningType", "positioning", "Positioning Type"),
    ("Spatialization", "positioning", "Spatialization"),
    ("3DPositionSource", "positioning", "3D Position Source"),
    ("EnablePanner", "positioning", "Enable Panner"),
    ("DynamicPositioning", "positioning", "Dynamic Positioning"),
    ("FollowListenerOrientation", "positioning", "Follow Listener Orientation"),
    ("DivergenceCenter", "positioning", "Divergence Center"),

    # Playback and looping
    ("IsLoopingEnabled", "loop", "Loop Enabled"),
    ("IsLoopingInfinite", "loop", "Infinite Loop"),
    ("LoopCount", "loop", "Loop Count"),
    ("OverrideWavLoop", "loop", "Override WAV Loop"),
    ("LoopBegin", "loop", "Loop Begin"),
    ("LoopEnd", "loop", "Loop End"),
    ("TrimBegin", "loop", "Trim Begin"),
    ("TrimEnd", "loop", "Trim End"),
    ("FadeInDuration", "loop", "Fade-in Duration"),
    ("FadeInShape", "loop", "Fade-in Shape"),
    ("FadeOutDuration", "loop", "Fade-out Duration"),
    ("FadeOutShape", "loop", "Fade-out Shape"),

    # Streaming and voice limit
    ("IsStreamingEnabled", "streaming", "Enable Streaming"),
    ("IsZeroLantency", "streaming", "Zero Latency"),
    ("PreFetchLength", "streaming", "Pre-fetch Length"),
    ("UseMaxSoundPerInstance", "limit", "Use Playback Limit"),
    ("MaxSoundPerInstance", "limit", "Playback Limit"),
    ("IgnoreParentMaxSoundInstance", "limit", "Ignore Parent Playback Limit"),
    ("IsGlobalLimit", "limit", "Global Playback Limit"),
    ("MaxReachedBehavior", "limit", "Max Reached Behavior"),
    ("OverLimitBehavior", "limit", "Over-limit Behavior"),

    # Virtual voice and priority
    ("OverrideVirtualVoice", "virtual_voice", "Override Virtual Voice"),
    ("VirtualVoiceQueueBehavior", "virtual_voice", "Virtual Voice Queue Behavior"),
    ("BelowThresholdBehavior", "virtual_voice", "Below Threshold Behavior"),
    ("OverridePriority", "priority", "Override Priority"),
    ("Priority", "priority", "Priority"),
    ("PriorityDistanceFactor", "priority", "Priority Distance Factor"),
    ("PriorityDistanceOffset", "priority", "Priority Distance Offset"),

    # HDR / loudness
    ("EnableLoudnessNormalization", "hdr", "Enable Loudness Normalization"),
    ("OverrideHdrEnvelope", "hdr", "Override HDR Envelope"),
    ("HdrEnableEnvelope", "hdr", "HDR Enable Envelope"),
    ("HdrEnvelope", "hdr", "HDR Envelope"),
    ("HdrEnvelopeSensitivity", "hdr", "HDR Envelope Sensitivity"),
    ("HdrActiveRange", "hdr", "HDR Active Range"),

    # Auxiliary sends
    ("OverrideGameAuxSends", "aux", "Override Game Aux Sends"),
    ("UseGameAuxSends", "aux", "Use Game Aux Sends"),
    ("GameAuxSendVolume", "aux", "Game Aux Send Volume"),
    ("OverrideUserAuxSends", "aux", "Override User Aux Sends"),
    ("UserAuxSendVolume0", "aux", "User Aux Send 0 Volume"),
    ("UserAuxSendVolume1", "aux", "User Aux Send 1 Volume"),
    ("UserAuxSendVolume2", "aux", "User Aux Send 2 Volume"),
    ("UserAuxSendVolume3", "aux", "User Aux Send 3 Volume"),

    # Effects bypass/render flags. Effect slot objects themselves are copied as references.
    ("OverrideEffect", "effects", "Override Effects"),
    ("BypassEffect", "effects", "Bypass Effects"),
    ("BypassEffect0", "effects", "Bypass Effect 0"),
    ("BypassEffect1", "effects", "Bypass Effect 1"),
    ("BypassEffect2", "effects", "Bypass Effect 2"),
    ("BypassEffect3", "effects", "Bypass Effect 3"),
    ("RenderEffect0", "effects", "Render Effect 0"),
    ("RenderEffect1", "effects", "Render Effect 1"),
    ("RenderEffect2", "effects", "Render Effect 2"),
    ("RenderEffect3", "effects", "Render Effect 3"),

    # MIDI
    ("OverrideMidiEventsBehavior", "midi", "Override MIDI Events Behavior"),
    ("OverrideMidiNoteTracking", "midi", "Override MIDI Note Tracking"),
    ("EnableMidiNoteTracking", "midi", "Enable MIDI Note Tracking"),
    ("MidiPlayOnNoteType", "midi", "MIDI Play On Note Type"),
    ("MidiBreakOnNoteOff", "midi", "MIDI Break On Note Off"),
    ("MidiChannelFilter", "midi", "MIDI Channel Filter"),
    ("MidiKeyFilterMin", "midi", "MIDI Key Filter Min"),
    ("MidiKeyFilterMax", "midi", "MIDI Key Filter Max"),
    ("MidiVelocityFilterMin", "midi", "MIDI Velocity Filter Min"),
    ("MidiVelocityFilterMax", "midi", "MIDI Velocity Filter Max"),
    ("MidiTrackingRootNote", "midi", "MIDI Tracking Root Note"),
    ("MidiTransposition", "midi", "MIDI Transposition"),
    ("MidiVelocityOffset", "midi", "MIDI Velocity Offset"),

    # Motion and analysis
    ("OverrideMotionOutput", "motion", "Override Motion Output"),
    ("MotionVolume", "motion", "Motion Volume"),
    ("MotionLowpass", "motion", "Motion Low-pass"),
    ("OverrideAnalysis", "analysis", "Override Analysis"),
]

# Sound properties added in Wwise 2018.1-2026.1, verified against the installed WObjects.xml files.
COPYABLE_PROPERTIES_MODERN: List[Tuple[str, str, str]] = [
    ("OverrideColor", "basic", "Override Color"),
    ("Color", "basic", "Color"),
    ("OverrideMetadata", "basic", "Override Metadata"),
    ("OutputBusDualshelf", "output", "Output Bus DSF"),
    # Modern positioning (2018.1+)
    ("3DSpatialization", "positioning", "3D Spatialization"),
    ("3DPosition", "positioning", "3D Position"),
    ("SpeakerPanning", "positioning", "Speaker Panning"),
    ("SpeakerPanning3DSpatializationMix", "positioning", "Speaker Panning / 3D Mix"),
    ("ListenerRelativeRouting", "positioning", "Listener Relative Routing"),
    ("HoldEmitterPositionOrientation", "positioning", "Hold Emitter Position & Orientation"),
    ("HoldListenerOrientation", "positioning", "Hold Listener Orientation"),
    ("CenterPercentage", "positioning", "Center %"),
    ("EnableAttenuation", "positioning", "Enable Attenuation"),
    ("EnableDiffraction", "positioning", "Enable Diffraction"),
    ("AttenuationDistanceScaling", "positioning", "Attenuation Distance Scaling"),
    # Modern HDR / loudness normalization (2023.1+)
    ("LoudnessNormalizationType", "hdr", "Loudness Normalization Type"),
    ("LoudnessNormalizationTarget", "hdr", "Loudness Normalization Target"),
    # Modern auxiliary send filters & early reflections (2018.1 / 2019.2+)
    ("GameAuxSendLPF", "aux", "Game Aux Send LPF"),
    ("GameAuxSendHPF", "aux", "Game Aux Send HPF"),
    ("GameAuxSendDSF", "aux", "Game Aux Send DSF"),
    ("UserAuxSendLPF0", "aux", "User Aux Send 0 LPF"),
    ("UserAuxSendLPF1", "aux", "User Aux Send 1 LPF"),
    ("UserAuxSendLPF2", "aux", "User Aux Send 2 LPF"),
    ("UserAuxSendLPF3", "aux", "User Aux Send 3 LPF"),
    ("UserAuxSendHPF0", "aux", "User Aux Send 0 HPF"),
    ("UserAuxSendHPF1", "aux", "User Aux Send 1 HPF"),
    ("UserAuxSendHPF2", "aux", "User Aux Send 2 HPF"),
    ("UserAuxSendHPF3", "aux", "User Aux Send 3 HPF"),
    ("OverrideEarlyReflections", "aux", "Override Early Reflections"),
    ("ReflectionsVolume", "aux", "Early Reflections Volume"),
]

COPYABLE_PROPERTIES_ALL: List[Tuple[str, str, str]] = (
    COPYABLE_PROPERTIES_2017 + COPYABLE_PROPERTIES_MODERN
)

# 2017-only properties removed in Wwise 2018.1+ (excluded from 2018+ fallback probing).
_LEGACY_2017_ONLY_PROPERTIES: Set[str] = {
    "EnablePositioning", "PositioningType", "Spatialization", "3DPositionSource",
    "EnablePanner", "DynamicPositioning", "FollowListenerOrientation", "DivergenceCenter",
    "OverrideMotionOutput", "MotionVolume", "MotionLowpass",
}

COPYABLE_REFERENCES_2017: List[Tuple[str, str, str]] = [
    ("OutputBus", "output", "Output Bus"),
    ("Conversion", "conversion", "Conversion Settings"),
    ("Attenuation", "positioning", "Attenuation"),
    ("UserAuxSend0", "aux", "User Aux Send 0"),
    ("UserAuxSend1", "aux", "User Aux Send 1"),
    ("UserAuxSend2", "aux", "User Aux Send 2"),
    ("UserAuxSend3", "aux", "User Aux Send 3"),
    ("Effect0", "effects", "Effect 0"),
    ("Effect1", "effects", "Effect 1"),
    ("Effect2", "effects", "Effect 2"),
    ("Effect3", "effects", "Effect 3"),
    ("MixerInput", "output", "Mixer Input"),
    ("MotionOutputBus", "motion", "Motion Output Bus"),
]

PROPERTY_ALIASES_2017: Dict[str, str] = {
    # Backward compatibility with older snapshots and 2022-style labels.
    "IsZeroLatency": "IsZeroLantency",
    "LowPassFilter": "Lowpass",
    "HighPassFilter": "Highpass",
    "LoopingBehavior": "IsLoopingEnabled",
    "MaxSoundPerStream": "MaxSoundPerInstance",
    "VirtualVoiceBehavior": "VirtualVoiceQueueBehavior",
}

PROPERTY_DEFINITION_LOOKUP: Dict[str, Tuple[str, str]] = {
    name: (section, label) for name, section, label in COPYABLE_PROPERTIES_ALL
}
REFERENCE_DEFINITION_LOOKUP: Dict[str, Tuple[str, str]] = {
    name: (section, label) for name, section, label in COPYABLE_REFERENCES_2017
}
_FIELD_NAMES = {name.casefold(): name for name in (*PROPERTY_DEFINITION_LOOKUP, *REFERENCE_DEFINITION_LOOKUP)}
_FIELD_NAMES.update({alias.casefold(): name for alias, name in PROPERTY_ALIASES_2017.items()})


def _canonical_name(name: str) -> str:
    """Keep 2017 snapshot keys stable across accessor spelling and case variants."""
    return _FIELD_NAMES.get(normalize_response_field(name).casefold(), name)


SECTION_ORDER = [
    "basic", "volume", "output", "conversion", "positioning", "loop",
    "streaming", "limit", "virtual_voice", "priority", "hdr", "aux",
    "effects", "midi", "motion", "analysis", "other",
]

# If the source object has not enabled the corresponding Override Parent switch,
# the effective value comes from the nearest ancestor that does.  Wwise exposes
# these switches as normal 2017 property names, so keep the mapping explicit and
# version-neutral.
INHERITANCE_OVERRIDE_BY_SECTION: Dict[str, str] = {
    "output": "OverrideOutput",
    "conversion": "OverrideConversion",
    "positioning": "OverridePositioning",
    "effects": "OverrideEffect",
    "virtual_voice": "OverrideVirtualVoice",
    "priority": "OverridePriority",
    "hdr": "OverrideHdrEnvelope",
    "aux": "OverrideUserAuxSends",
    "midi": "OverrideMidiEventsBehavior",
    "motion": "OverrideMotionOutput",
    "analysis": "OverrideAnalysis",
}

INHERITANCE_OVERRIDE_BY_FIELD: Dict[str, str] = {
    "OutputBus": "OverrideOutput",
    "Conversion": "OverrideConversion",
    "Attenuation": "OverridePositioning",
    "MaxSoundPerInstance": "UseMaxSoundPerInstance",
    "IsGlobalLimit": "UseMaxSoundPerInstance",
    "MaxReachedBehavior": "UseMaxSoundPerInstance",
    "OverLimitBehavior": "UseMaxSoundPerInstance",
    "UseGameAuxSends": "OverrideGameAuxSends",
    "GameAuxSendVolume": "OverrideGameAuxSends",
    "GameAuxSendLPF": "OverrideGameAuxSends",
    "GameAuxSendHPF": "OverrideGameAuxSends",
    "GameAuxSendDSF": "OverrideGameAuxSends",
    "UserAuxSendVolume0": "OverrideUserAuxSends",
    "UserAuxSendVolume1": "OverrideUserAuxSends",
    "UserAuxSendVolume2": "OverrideUserAuxSends",
    "UserAuxSendVolume3": "OverrideUserAuxSends",
    "UserAuxSendLPF0": "OverrideUserAuxSends",
    "UserAuxSendLPF1": "OverrideUserAuxSends",
    "UserAuxSendLPF2": "OverrideUserAuxSends",
    "UserAuxSendLPF3": "OverrideUserAuxSends",
    "UserAuxSendHPF0": "OverrideUserAuxSends",
    "UserAuxSendHPF1": "OverrideUserAuxSends",
    "UserAuxSendHPF2": "OverrideUserAuxSends",
    "UserAuxSendHPF3": "OverrideUserAuxSends",
    "UserAuxSend0": "OverrideUserAuxSends",
    "UserAuxSend1": "OverrideUserAuxSends",
    "UserAuxSend2": "OverrideUserAuxSends",
    "UserAuxSend3": "OverrideUserAuxSends",
    "ReflectionsVolume": "OverrideEarlyReflections",
    "Color": "OverrideColor",
    "LoudnessNormalizationTarget": "EnableLoudnessNormalization",
    "LoudnessNormalizationType": "EnableLoudnessNormalization",
    "Effect0": "OverrideEffect",
    "Effect1": "OverrideEffect",
    "Effect2": "OverrideEffect",
    "Effect3": "OverrideEffect",
}

OVERRIDE_SWITCH_FIELDS: Set[str] = set(INHERITANCE_OVERRIDE_BY_SECTION.values()) | set(
    INHERITANCE_OVERRIDE_BY_FIELD.values()
)

OBJECT_IDENTITY_RETURN_FIELDS = ["id", "name", "type", "path", "parent"]

READ_ONLY_OR_UNSAFE_PROPERTIES: Set[str] = {
    "id", "name", "type", "path", "parent", "children", "notes", "shortId",
    "originalFilePath", "sound:originalFilePath", "sound:originalWavFilePath",
    # WAAPI 2017 returnExpression requires @ accessors to start with a letter or
    # underscore.  This Wwise property exists in project XML, but cannot be read
    # or written safely through object.get/setProperty schemas.
    "3DPositionSource",
    # Wwise 2018.1 WAAPI HTTP drops the socket when querying @@OverrideAttachableMixerInput.
    "OverrideAttachableMixerInput",
}


def _field_key(kind: str, name: str) -> str:
    return f"{kind}{FIELD_KEY_SEPARATOR}{name}"


def _split_field_key(field_key: str) -> Tuple[str, str]:
    if FIELD_KEY_SEPARATOR not in field_key:
        return PROPERTY_KIND, field_key
    kind, name = field_key.split(FIELD_KEY_SEPARATOR, 1)
    if kind not in (PROPERTY_KIND, REFERENCE_KIND):
        return PROPERTY_KIND, name
    return kind, name


def _is_cli_field_key(field_key: Any) -> bool:
    """CLI field keys must be property:Name or reference:Name. Bare names are rejected."""
    if not isinstance(field_key, str) or FIELD_KEY_SEPARATOR not in field_key:
        return False
    kind, name = field_key.split(FIELD_KEY_SEPARATOR, 1)
    return kind in (PROPERTY_KIND, REFERENCE_KIND) and bool(name.strip())


def _normalize_cli_field_key(field_key: str) -> str:
    kind, name = field_key.split(FIELD_KEY_SEPARATOR, 1)
    return _field_key(kind, _canonical_name(name.strip()))


def _display_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(value.get("name") or value.get("path") or value.get("id") or value)
    if isinstance(value, list):
        return ", ".join(_display_value(v) for v in value)
    return str(value)


def _batches(values, size):
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _same_value(field_key: str, expected: Any, actual: Any) -> bool:
    if _split_field_key(field_key)[0] == REFERENCE_KIND:
        # Compare reference identities, not display names (multiple buses can share one).
        left, right = _reference_target(expected), _reference_target(actual)
        if not left or not right:
            return left == right
        return left.casefold() == right.casefold()
    if isinstance(expected, bool) != isinstance(actual, bool):
        return False
    return expected == actual


def _snapshot_fields(kind, fields):
    result = {}
    for raw, value in fields.items():
        name = _canonical_name(str(raw))
        if name in result and not _same_value(_field_key(kind, name), result[name], value):
            raise ValueError(f"Conflicting snapshot aliases for {kind}:{name}.")
        result[name] = value
    return result


def _index_aliases(row):
    aliases = {}
    for raw, value in row.items():
        if isinstance(raw, str):
            name = raw.lstrip("@")
            marker = raw[:len(raw) - len(name)]
            aliases.setdefault((marker, _canonical_name(name)), []).append(value)
    return aliases


def _reference_target(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        target = value.get("id") or value.get("path") or value.get("name")
        return str(target) if target else None
    if isinstance(value, list):
        for item in value:
            target = _reference_target(item)
            if target:
                return target
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

class PropertySnapshot:
    """One named snapshot of a Wwise object's hierarchy properties/references."""

    def __init__(
        self,
        name: str,
        source_name: str,
        source_type: str,
        properties: Optional[Dict[str, Any]] = None,
        references: Optional[Dict[str, Any]] = None,
        source_id: str = "",
        source_path: str = "",
        created_at: Optional[str] = None,
    ):
        self.name = name
        self.source_name = source_name
        self.source_type = source_type
        self.source_id = source_id
        self.source_path = source_path
        self.properties = properties or {}    # {property_name: value}
        self.references = references or {}    # {reference_name: object/value}
        # Preserve the empty timestamp in older files for a stable version across CLI calls.
        self.created_at = (
            created_at if created_at is not None else datetime.now().isoformat(sep=" ", timespec="microseconds")
        )

    def to_dict(self) -> Dict:
        return {
            "name": self.name,
            "source_name": self.source_name,
            "source_type": self.source_type,
            "source_id": self.source_id,
            "source_path": self.source_path,
            "properties": self.properties,
            "references": self.references,
            "created_at": self.created_at,
        }

    @staticmethod
    def from_dict(d: Dict) -> "PropertySnapshot":
        properties = dict(d.get("properties", {}) or {})
        references = dict(d.get("references", {}) or {})

        # Older snapshots stored special markers in properties.  Keep loading them
        # safely, but drop 2022-only placeholders from the 2017-compatible model.
        legacy_effect_source = properties.pop("__effects__source_id", None)
        properties.pop("__effects__", None)
        if legacy_effect_source and "Effect0" not in references:
            references["Effect0"] = {"id": legacy_effect_source}

        # Keep contradictory entries intact for inspection. Raising while loading
        # would prevent loading every snapshot, including valid ones.
        try:
            properties = _snapshot_fields(PROPERTY_KIND, properties)
            references = _snapshot_fields(REFERENCE_KIND, references)
        except ValueError:
            pass

        return PropertySnapshot(
            name=d.get("name", ""),
            source_name=d.get("source_name", ""),
            source_type=d.get("source_type", ""),
            source_id=d.get("source_id", ""),
            source_path=d.get("source_path", ""),
            properties=properties,
            references=references,
            created_at=d.get("created_at") or "",
        )

    def version(self) -> str:
        canonical = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False, allow_nan=False,
                               separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def iter_field_keys(self) -> List[str]:
        keys = [_field_key(PROPERTY_KIND, name) for name in self.properties]
        keys.extend(_field_key(REFERENCE_KIND, name) for name in self.references)
        return keys

    def get_field_value(self, field_key: str) -> Any:
        kind, name = _split_field_key(field_key)
        if kind == REFERENCE_KIND:
            return self.references.get(name)
        return self.properties.get(name)

    def count(self) -> int:
        return len(self.properties) + len(self.references)


def _distinct_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Ambiguous snapshot data with repeated keys")
    return result


class SnapshotStore:
    """Read legacy snapshots in place, write only to the per-user data file."""

    def __init__(self, path: Path, legacy: Optional[Path] = None):
        self.path = path
        self._items = {}
        self._error = None
        self._legacy = legacy
        self._legacy_bytes = None
        try:
            self._previous = self.path.read_bytes() if self.path.exists() else None
            raw = self._previous
            if raw is None and legacy is not None and legacy.is_file():
                raw = self._legacy_bytes = legacy.read_bytes()
            if raw is None:
                return
            rows = json.loads(raw, object_pairs_hook=_distinct_fields)["snapshots"]
            if not isinstance(rows, list):
                raise ValueError("Invalid snapshot list")
            if any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows):
                raise ValueError("Invalid snapshot name")
            items = {row["name"]: PropertySnapshot.from_dict(row) for row in rows}
            if len(items) != len(rows):
                raise ValueError("Duplicate snapshot names")
            self._items = items
        except (OSError, TypeError, KeyError, ValueError) as exc:
            # Do not replace unreadable snapshots with an empty library.
            self._error = exc

    def check_readable(self):
        if self._error is not None:
            raise OSError(f"Cannot read snapshot library: {self._error}")

    def version(self, name: str) -> Optional[str]:
        self.check_readable()
        current = self.get(name)
        return current.version() if current is not None else None

    def check_version(self, name, expected_version):
        actual = self.version(name)
        if actual != expected_version:
            if expected_version is None:
                raise ValueError(f"Snapshot '{name}' exists. Review mode=snapshot_info before overwriting.")
            raise ValueError(f"Snapshot '{name}' is stale or missing. Review mode=snapshot_info again.")

    @contextmanager
    def _writer(self):
        """Serialize cooperating writers from the revision check through final verification."""
        self.check_readable()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_name(self.path.name + ".lock")
        with lock.open("a+b") as handle:
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise OSError("Another process is saving snapshots. Reload before saving.") from exc
            yield

    def save(self):
        with self._writer():
            self._commit(self._items)

    def _commit(self, items):
        data = json.dumps({"snapshots": [s.to_dict() for s in items.values()]},
                          indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as out:
            temp = Path(out.name)
        try:
            temp.write_bytes(data)
            if (self.path.read_bytes() if self.path.exists() else None) != self._previous:
                raise OSError("Snapshot library changed. Reload before saving.")
            if self._previous is None and self._legacy is not None:
                legacy = self._legacy.read_bytes() if self._legacy.is_file() else None
                if legacy != self._legacy_bytes:
                    raise OSError("Legacy snapshot library changed. Reload before saving.")
            temp.replace(self.path)
            if self.path.read_bytes() != data:
                raise OSError("Cannot verify saved snapshots.")
        finally:
            temp.unlink(missing_ok=True)
        self._items, self._previous = items, data

    def names(self) -> List[str]:
        return list(self._items)

    def get(self, name: str) -> Optional[PropertySnapshot]:
        return self._items.get(name)

    def put(self, snapshot: PropertySnapshot, *, expected_version: Optional[str] = None):
        with self._writer():
            self.check_version(snapshot.name, expected_version)
            self._commit({**self._items, snapshot.name: snapshot})

    def delete(self, name: str):
        with self._writer():
            if name in self._items:
                self._commit({key: item for key, item in self._items.items() if key != name})

    def all(self) -> List[PropertySnapshot]:
        return list(self._items.values())


# ---------------------------------------------------------------------------
# Comparison tree widget
# ---------------------------------------------------------------------------

@register_tool(
    tool_id="property_copy",
    display_name="tool.property_copy.name",
    description="tool.property_copy.desc",
    help_key="tool.property_copy.help",
    category="smart_batch",
    order=204,
    icon="resources/icons/propcopy.svg",
    icon_theme_aware=True,
)
class PropertyCopyTool(BaseTool):
    """Property Copy — absorb & apply Wwise object properties."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = True
    _cli_can_fix = True
    _cli_can_export = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_wwu_can_fix = True
    _cli_supports_targets = ["selection", "ids", "paths"]
    _gui_uses_run = True
    _gui_renders_result = False  # GUI panel is the result surface (absorb/compare)
    _CLI_MODES = ("absorb", "compare", "apply", "snapshot_info", "set", "inspect")
    _SNAPSHOT_ACTIONS = ("inspect", "create", "overwrite")
    _CLI_FIELD_FILTERS = ("explicit", "all", "changed")

    def __init__(self):
        super().__init__()
        self._param_widget: Optional[Any] = None
        self._mode: str = "absorb"
        self._comparison: Optional[LiveApproval] = None
        self._snapshot_store = SnapshotStore(get_user_data_file("property_snapshots.json"),
                                             get_legacy_package_file("property_snapshots.json"))
        self._property_reference_discovery_supported: Optional[bool] = None

    def reset(self):
        super().reset()
        self._mode = "absorb"

    def _is_waapi_procedure_marked_unsupported(self, procedure: str) -> bool:
        unsupported = getattr(self._waapi_helper, "_unsupported_procedures", None)
        return isinstance(unsupported, set) and procedure in unsupported

    def has_custom_button_row(self) -> bool:
        """Use panel-level Help/Absorb/Apply buttons instead of the shared button row."""
        return True

    def hide_default_execute_button(self) -> bool:
        """Use panel-level Absorb/Apply buttons instead of the generic Execute button."""
        return True

    # ------------------------------------------------------------------
    # BaseTool required methods
    # ------------------------------------------------------------------

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def build_params_from_gui(self, page=None) -> dict:
        mode = self._mode
        tool_params: Dict[str, Any] = {"mode": mode}
        if mode in ("compare", "apply") and self._param_widget is not None:
            snapshot = self._param_widget.get_current_snapshot()
            tool_params["snapshot"] = snapshot.to_dict() if snapshot is not None else None
            if mode == "apply":
                tool_params["fields"] = self._param_widget.get_checked_field_keys()
                tool_params["field_filter"] = "explicit"
        return {
            "target": {"mode": "selection"},
            "tool_params": tool_params,
            "behavior": {"apply_fix": mode == "apply"},
        }

    def run(self, params: Dict[str, Any], context) -> Optional[ToolResult]:
        """Absorb, compare, or apply a snapshot using the active surface's inputs."""
        valid, error = self._validate_backend(params)
        if not valid:
            return ToolResult(False, error)
        if params.get("behavior", {}).get("backend") == "wwu":
            from .offline import run_saved
            return run_saved(self, params, context)
        tool_params = self._extract_tool_params(params)
        mode = str(tool_params.get("mode") or "").strip().lower()
        interactive = bool(getattr(context, "interactive", False))
        if interactive and mode == "save_snapshot":
            self._save_named_snapshot(context.page)
            return None
        if interactive and mode == "delete_snapshot":
            self._delete_named_snapshot(context.page)
            return None
        snapshot_name = str(tool_params.get("snapshot_name") or "").strip()
        fields = tool_params.get("fields")
        field_filter = str(tool_params.get("field_filter") or "").strip().lower()
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))

        self.log("=" * 50, None)
        self.log(self.t("tool_title_format", self.t("property_copy_title")), None)
        self.log("=" * 50, None)

        if not interactive:
            valid, error = self.validate_params(params)
            if not valid:
                return ToolResult(False, error)
            if mode == "snapshot_info":
                return self._snapshot_info(snapshot_name)
            if mode == "absorb" and apply_fix:
                policy = getattr(context, "permission_policy", None)
                if policy is None:
                    return ToolResult(False, "Saving a snapshot requires filesystem permission with --apply.")
                self.require_cli_action_permissions(params, policy)

        if mode not in self._CLI_MODES or mode == "snapshot_info":
            return self._cli_result(
                mode="compare",
                success=False,
                message="tool_params.mode is required and must be one of: absorb, compare, apply.",
                items=[],
                can_fix=False,
            )
        if field_filter and field_filter not in self._CLI_FIELD_FILTERS:
            return self._cli_result(
                mode=mode,
                success=False,
                message="tool_params.field_filter must be one of: explicit, all, changed.",
                items=[],
                can_fix=False,
            )
        if mode == "apply" and not fields and field_filter not in ("all", "changed"):
            message = self.t("property_copy_apply_no_fields") if interactive else (
                "tool_params.fields is required for apply unless field_filter is 'all' or 'changed'."
            )
            self.log(message, None)
            return self._cli_result(
                mode="apply",
                success=False,
                message=message,
                items=[],
                can_fix=False,
            )
        if not interactive and mode in ("compare", "apply") and not snapshot_name:
            return self._cli_result(
                mode=mode,
                success=False,
                message="tool_params.snapshot_name is required for compare and apply.",
                items=[],
                can_fix=False,
            )

        if (
            mode in ("apply", "set")
            and apply_fix
            and context is not None
            and getattr(context, "permission_policy", None)
        ):
            context.permission_policy.require_write(
                "Applying property values writes Wwise object properties and references."
            )

        target = self._current_cli_target = self._target_from_params(params, tool_params)
        approval = None
        try:
            if interactive and mode in ("compare", "apply"):
                approval = LiveApproval(self, params)
                if mode == "compare":
                    self._comparison = approval
            objects = self._unique_targets(target, context)
        except (ValueError, StalePreview) as exc:
            self.log(str(exc), None)
            return self._cli_result(mode=mode, success=False, message=str(exc), items=[], can_fix=False)
        if self.is_cancelled():
            return self._cli_result(mode=mode, success=False, message=self.t("task_cancelled"), items=[], can_fix=False)

        if mode == "absorb":
            if interactive:
                self._comparison = None
            return self._cli_absorb(
                objects, snapshot_name, self._emit_snapshot if interactive else None,
                action="inspect" if interactive else tool_params.get("snapshot_action", "inspect"),
                expected_version=tool_params.get("expected_snapshot_version"),
                persist=apply_fix and not interactive,
                legacy=not interactive and "snapshot_action" not in tool_params,
            )

        if mode == "inspect":
            return self._cli_inspect(objects, fields)

        if mode == "set":
            raw_values = tool_params.get("values") or {}
            props_map, refs_map, ordered_keys = {}, {}, []
            for raw_key, val in raw_values.items():
                norm_key = _normalize_cli_field_key(raw_key)
                kind, fname = _split_field_key(norm_key)
                if kind == REFERENCE_KIND:
                    refs_map[fname] = val
                else:
                    props_map[fname] = val
                ordered_keys.append(norm_key)
            inline_snap = PropertySnapshot(
                name="<direct-set>", source_name="<direct-set>", source_type="",
                properties=props_map, references=refs_map, created_at="",
            )
            return self._cli_apply(objects, inline_snap, ordered_keys, "explicit", apply_fix=apply_fix)

        if interactive:
            raw = tool_params.get("snapshot")
            snapshot = PropertySnapshot.from_dict(raw) if raw is not None else None
        else:
            snapshot = self._snapshot_store.get(snapshot_name)
        if snapshot is None:
            message = (
                self.t("property_copy_select_snapshot")
                if interactive
                else f"Snapshot '{snapshot_name}' was not found."
            )
            self.log(message, None)
            return self._cli_result(mode=mode, success=False, message=message, items=[], can_fix=False)
        try:
            snapshot.properties = _snapshot_fields(PROPERTY_KIND, snapshot.properties)
            snapshot.references = _snapshot_fields(REFERENCE_KIND, snapshot.references)
        except ValueError as exc:
            self.log(str(exc), None)
            return self._cli_result(mode=mode, success=False, message=str(exc), items=[], can_fix=False)
        try:
            if mode == "compare":
                return self._cli_compare(objects, snapshot, fields, field_filter, approval)
            if interactive and apply_fix:
                return self._panel_apply(params, context, objects, snapshot, fields, approval)
        except StalePreview:
            message = self.t("property_copy_stale_preview")
            self.log(message, None)
            return self._cli_result(mode=mode, success=False, message=message, items=[], can_fix=False)
        return self._cli_apply(objects, snapshot, fields, field_filter, apply_fix=apply_fix)

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["target"]["properties"]["mode"]["enum"] = list(self._cli_supports_targets)
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "WWU compares or copies selected scalar fields from one saved Sound to explicit target.ids. "
                "Preview mode=apply before --apply. WAAPI supports absorb, compare and apply. "
                "Use snapshot_info to inspect a named local snapshot without connecting to Wwise. "
                "Absorb once, then apply to many targets in one tools run with target.ids. "
                "Do not start one WATT process per object."
            ),
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": list(self._CLI_MODES),
                    "description": (
                        "absorb reads one target. snapshot_info reads the local snapshot. "
                        "compare diffs a snapshot against current values; "
                        "apply writes snapshot fields when behavior.apply_fix is true. "
                        "Apply to several objects in one tools run, not N processes."
                    ),
                },
                "snapshot_name": {
                    "type": "string",
                    "description": "Required for local snapshot_info, create, overwrite and WAAPI compare or apply.",
                },
                "snapshot_action": {
                    "type": "string",
                    "enum": list(self._SNAPSHOT_ACTIONS),
                    "default": "inspect",
                    "description": (
                        "Only for mode=absorb. inspect returns plan.snapshot without saving it. "
                        "create requires a new name. overwrite requires a matching expected_snapshot_version. "
                        "Preview with dry-run. Saving needs --apply and writes only the local snapshot library."
                    ),
                },
                "expected_snapshot_version": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": "For overwrite only. Copy plan.snapshot_version from mode=snapshot_info.",
                },
                "project_file": {"type": "string", "description": "WWU only. Saved .wproj from a supported build."},
                "source_id": {"type": "string", "description": "WWU only. Source Sound GUID in the saved project."},
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "WWU compare/apply accepts explicit 'property:Name' entries from the verified Sound schema"
                        " (e.g. property:Volume, property:Pitch, property:Priority, property:InitialDelay,"
                        " property:IsStreamingEnabled). WWU inspect accepts optional fields. WAAPI accepts"
                        " property:Name or reference:Name."
                    ),
                },
                "values": {
                    "type": "object",
                    "description": (
                        "For mode=set only. Map of 'property:Name' (or 'reference:Name' on WAAPI) to explicit target"
                        " values, e.g. {\"property:Volume\": -6.0, \"property:Priority\": 80}."
                    ),
                },
                "field_filter": {
                    "type": "string",
                    "enum": list(self._CLI_FIELD_FILTERS),
                    "description": (
                        "explicit uses fields; all uses every snapshot field; changed keeps fields whose current"
                        " value differs from the snapshot. Used by compare and apply."
                    ),
                },
            },
            "required": ["mode"],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {
                "mode": "ids",
                "ids": [
                    "{00000000-0000-0000-0000-000000000001}",
                    "{00000000-0000-0000-0000-000000000002}",
                ],
            },
            "tool_params": {
                "mode": "apply",
                "snapshot_name": "template",
                "field_filter": "changed",
            },
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            'For direct values use mode=set with values={"property:Volume":-6} and target.ids. '
            "WWU: include project_file. Copy from another Sound with mode=apply, source_id, fields and target.ids. "
            "Use the preview plan.plan_id as behavior.plan_id with --apply. "
            "WAAPI: mode=absorb now defaults to snapshot_action=inspect. Read plan.snapshot without saving. "
            "Migrate old absorb calls to snapshot_action=create, snapshot_name and --apply to save locally. "
            "For snapshot_action=overwrite, first review the local mode=snapshot_info result and pass "
            "plan.snapshot_version as expected_snapshot_version with --apply. "
            "Then apply to many targets in one `tools run property_copy` with target.ids. "
            "apply writes only with --apply. Do not spawn one process per object."
        )

    def _validate_backend(self, params):
        valid, error = validate_request(params, can_write=True)
        if not valid:
            return False, error
        if params.get("behavior", {}).get("backend") == "wwu":
            from .offline import validate_saved
            return validate_saved(params)
        if {"source_id", "project_file"} & self._extract_tool_params(params).keys():
            return False, "source_id and project_file require behavior.backend=wwu."
        return True, ""

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        valid, error = self._validate_backend(params)
        if not valid or params.get("behavior", {}).get("backend") == "wwu":
            return valid, error
        tool_params = self._extract_tool_params(params)
        mode = tool_params.get("mode")
        if not isinstance(mode, str) or mode not in self._CLI_MODES:
            return (
                False,
                "tool_params.mode is required and must be one of: absorb, compare, apply, snapshot_info, set, inspect.",
            )

        snapshot_name = tool_params.get("snapshot_name")
        if snapshot_name is not None and not isinstance(snapshot_name, str):
            return False, "tool_params.snapshot_name must be a string."
        behavior = params.get("behavior", {})
        action = tool_params.get("snapshot_action", "inspect")
        if mode != "absorb" and {"snapshot_action", "expected_snapshot_version"} & tool_params.keys():
            return False, "snapshot_action and expected_snapshot_version require mode=absorb."
        if mode not in ("absorb", "set", "inspect") and not (snapshot_name or "").strip():
            return False, f"tool_params.snapshot_name is required for {mode}."
        if mode == "absorb" and action != "inspect" and not (snapshot_name or "").strip():
            return False, f"tool_params.snapshot_name is required for {action}."
        if mode in ("set", "inspect") and snapshot_name:
            return False, f"tool_params.snapshot_name is not used by mode={mode}."
        if mode == "snapshot_info" and params.get("target"):
            return False, "snapshot_info reads a named local snapshot. Omit target."
        if mode in ("absorb", "snapshot_info", "set") and {"fields", "field_filter"} & tool_params.keys():
            return False, "fields and field_filter require mode=compare, apply, or inspect."
        if mode == "inspect" and "field_filter" in tool_params:
            return False, "field_filter is not used by mode=inspect."
        if mode != "set" and "values" in tool_params:
            return False, "tool_params.values is only supported for mode=set."
        if mode == "set":
            raw_values = tool_params.get("values")
            if not isinstance(raw_values, dict) or not raw_values:
                return False, "tool_params.values must be a non-empty JSON object for mode=set."
            for k in raw_values:
                if not _is_cli_field_key(k):
                    return False, "tool_params.values keys must use 'property:Name' or 'reference:Name'."
        if mode == "absorb":
            if action not in self._SNAPSHOT_ACTIONS:
                return False, "snapshot_action must be inspect, create or overwrite."
            if action == "overwrite":
                version = tool_params.get("expected_snapshot_version")
                if not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version):
                    return False, "Overwrite requires expected_snapshot_version from mode=snapshot_info."
            elif "expected_snapshot_version" in tool_params:
                return False, "expected_snapshot_version requires snapshot_action=overwrite."
        if behavior.get("apply_fix"):
            if behavior.get("dry_run") or behavior["apply_fix"] is not True:
                return False, "A confirmed write cannot use dry-run."
            if mode in ("compare", "snapshot_info", "inspect") or (mode == "absorb" and action == "inspect"):
                return False, "Read-only request. To save an absorb, specify snapshot_action=create or overwrite."

        fields = tool_params.get("fields")
        if fields is not None:
            if not isinstance(fields, list) or not all(isinstance(item, str) for item in fields):
                return False, "tool_params.fields must be an array of strings."
            for item in fields:
                if not _is_cli_field_key(item):
                    return False, "tool_params.fields entries must use 'property:Name' or 'reference:Name'."

        field_filter = tool_params.get("field_filter")
        if field_filter is not None and field_filter not in self._CLI_FIELD_FILTERS:
            return False, "tool_params.field_filter must be one of: explicit, all, changed."

        if mode == "apply" and not fields and field_filter not in ("all", "changed"):
            return False, "tool_params.fields is required for apply unless field_filter is 'all' or 'changed'."
        return True, ""

    def requires_cli_connection(self, params: dict) -> bool:
        return (params.get("behavior", {}).get("backend") != "wwu"
                and self._extract_tool_params(params).get("mode") != "snapshot_info")

    def requires_cli_project_write(self, params: dict) -> bool:
        mode = self._extract_tool_params(params).get("mode")
        return (params.get("behavior", {}).get("backend") == "wwu"
                or mode in ("apply", "set"))

    def require_cli_action_permissions(self, params: dict, policy) -> None:
        if (self._extract_tool_params(params).get("mode") == "absorb"
                and params.get("behavior", {}).get("apply_fix")):
            policy.require_filesystem("Saving a named snapshot writes the local WATT library.")

    def requires_cli_write_permission(self, params: Dict[str, Any]) -> str:
        tool_params = self._extract_tool_params(params)
        mode = str(tool_params.get("mode") or "").strip().lower()
        behavior = params.get("behavior", {}) if isinstance(params.get("behavior", {}), dict) else {}
        apply_fix = bool(behavior.get("apply_fix", False))
        if apply_fix and behavior.get("backend") == "wwu":
            return "Write or recover saved Sound properties in Work Units."
        if mode in ("apply", "set") and apply_fix:
            return "Applying property values writes Wwise object properties and references."
        return ""

    def _target_from_params(self, params: Dict[str, Any], tool_params: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(params.get("target"), dict):
            target = dict(params["target"])
        else:
            target = {"mode": "selection"}
        target.setdefault("mode", "selection")
        return target

    def _unique_targets(self, target: Dict[str, Any], context) -> List[Dict]:
        mode = target.get("mode")
        objects = {}
        entries = target.get(mode) if mode in ("ids", "paths") else None
        if mode in ("ids", "paths") and (not isinstance(entries, list) or not entries):
            raise ValueError(f"target.{mode} must be a non-empty list.")
        batches = _batches(entries, _OBJECT_BATCH) if entries else [None]
        for batch in batches:
            if self.is_cancelled():
                break
            query = {**target, mode: batch} if batch else target
            rows = self._resolve_target_objects(query, context)
            rows = check_scope(query, rows)
            for row in rows:
                objects.setdefault(row["id"].casefold(), row)
        if entries and len(entries) > _OBJECT_BATCH and not self.is_cancelled():
            # A duplicated GUID under different paths can cross a query boundary.
            return check_scope(target, list(objects.values()))
        return list(objects.values())

    def _resolve_target_objects(self, target: Dict[str, Any], context=None) -> List[Dict]:
        resolver = None
        if context is not None:
            tool_ctx = getattr(context, "tool_context", None)
            if tool_ctx is not None:
                resolver = getattr(tool_ctx, "target_resolver", None)
        if resolver is None and self._context is not None:
            resolver = self._context.target_resolver
        if resolver is not None:
            return list(resolver.resolve(target) or [])

        mode = str(target.get("mode") or "selection")
        if mode == "selection":
            return self.get_selected_objects()
        if mode == "ids":
            ids = target.get("ids") or []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"id": ids}, "options": {"return": OBJECT_IDENTITY_RETURN_FIELDS}},
            )
            return result.get("return", []) if isinstance(result, dict) and "error" not in result else []
        if mode == "paths":
            paths = target.get("paths") or []
            result = self.safe_call_waapi(
                "ak.wwise.core.object.get",
                {"from": {"path": paths}, "options": {"return": OBJECT_IDENTITY_RETURN_FIELDS}},
            )
            return result.get("return", []) if isinstance(result, dict) and "error" not in result else []
        return []

    def _effective_field_filter(self, fields: Optional[List[str]], field_filter: str) -> str:
        if field_filter in self._CLI_FIELD_FILTERS:
            return field_filter
        return "explicit" if fields else "all"

    def _select_cli_field_keys(
        self,
        snapshot: PropertySnapshot,
        fields: Optional[List[str]],
        field_filter: str,
        current_values: Optional[Dict[str, Any]] = None,
    ) -> List[str]:
        field_filter = self._effective_field_filter(fields, field_filter)
        if field_filter == "all" or not fields:
            keys = list(snapshot.iter_field_keys())
        else:
            keys = []
            seen: Set[str] = set()
            for raw in fields:
                if not _is_cli_field_key(raw):
                    continue
                key = _normalize_cli_field_key(raw)
                if key in seen:
                    continue
                seen.add(key)
                keys.append(key)
        if field_filter != "changed":
            return keys
        if current_values is None:
            return keys
        changed: List[str] = []
        for key in keys:
            snap_val = snapshot.get_field_value(key)
            cur_val = current_values.get(key)
            if key not in current_values or not _same_value(key, snap_val, cur_val):
                changed.append(key)
        return changed

    def _wire_name(self, name: str, *, for_write: bool = False) -> str:
        logical = normalize_response_field(name)
        version = self._get_wwise_version()
        if normalize_year(version) is None:
            if for_write:
                check_property_version("ak.wwise.core.object.setProperty", {"property": logical})
            return name
        return resolve_property(version, logical) or name

    def _read_field_maps(self, ids: List[str], keys: List[str], *, verify=False, absorb=False) -> Dict[str, Dict]:
        """Read one bounded GUID batch. Missing keys are unreadable, distinct from unset references."""
        values = {guid: {} for guid in ids}
        expected = {guid.casefold(): guid for guid in ids}
        accessors = {}
        for key in keys:
            kind, name = _split_field_key(key)
            wire = self._wire_name(name)
            if not self._can_use_waapi_accessor(wire):
                continue
            # @@ reads the effective value. For inherited fields a matching ancestor
            # alone cannot prove that setProperty/setReference changed this object.
            inherited = bool(self._get_inheritance_override_name(kind, name))
            names = ["@@" + wire, "@" + wire] if verify and inherited else ["@@" + wire]
            accessors[key] = (names, inherited)

        def read(fields):
            if self.is_cancelled():
                return
            names = [expr for key in fields for expr in accessors[key][0]]
            reply = self.safe_call_waapi("ak.wwise.core.object.get", {
                "from": {"id": ids}, "options": {"return": ["id", *dict.fromkeys(names)]},
            })
            rows = reply.get("return") if isinstance(reply, dict) and not reply.get("error") else None
            if not isinstance(rows, list):
                # Discovery on some 2017 builds falls back to probing the built-in
                # field list. Isolate a rejected accessor only on this single source.
                if absorb and len(fields) > 1:
                    middle = len(fields) // 2
                    read(fields[:middle])
                    read(fields[middle:])
                elif absorb:
                    raise ValueError(self.t("property_copy_compare_failed", fields[0]))
                return
            indexed = {}
            for row in rows:
                raw = row.get("id") if isinstance(row, dict) else None
                guid = expected.get(raw.casefold()) if isinstance(raw, str) else None
                if not guid or guid in indexed:
                    indexed.clear()
                    break  # Never associate a value by response position.
                indexed[guid] = row
            if absorb and not indexed:
                raise ValueError(self.t("property_copy_compare_failed", ids[0]))
            for guid, row in indexed.items():
                aliases = _index_aliases(row)
                for key in fields:
                    kind, _ = _split_field_key(key)
                    _, inherited = accessors[key]
                    found, value = self._alias_value(aliases, key, strict=inherited, absorb=absorb)
                    if not found or (kind == PROPERTY_KIND and value is None):
                        continue
                    if verify and inherited:
                        present, local = self._alias_value(aliases, key, strict=True, prefix="@")
                        if not present or not _same_value(key, value, local):
                            continue
                    values[guid][key] = value

        for fields in _batches(list(accessors), _FIELD_BATCH):
            read(fields)
        return values

    def _snapshot_info(self, name: str) -> ToolResult:
        try:
            version = self._snapshot_store.version(name)
        except (OSError, ValueError, TypeError) as exc:
            return ToolResult(False, str(exc))
        snapshot = self._snapshot_store.get(name)
        plan = {
            "snapshot_name": name, "snapshot_version": version, "exists": snapshot is not None,
            "snapshot": snapshot.to_dict() if snapshot is not None else None,
        }
        message = f"Read local snapshot '{name}'." if snapshot else f"Snapshot '{name}' was not found."
        return ToolResult(True, message, plan=plan)

    def _cli_absorb(
        self, objects: List[Dict], snapshot_name: str,
        on_snapshot: Optional[Callable[[PropertySnapshot], None]] = None,
        *, action: str = "inspect", expected_version: Optional[str] = None,
        persist: bool = False, legacy: bool = False,
    ) -> ToolResult:
        if not objects or (len(objects) > 1 and on_snapshot is None):
            message = self.t("property_copy_no_selection") if not objects else "Select exactly one snapshot source."
            self.log(message, None)
            return self._cli_result(mode="absorb", success=False, message=message, items=[], can_fix=False)
        if len(objects) > 1:
            self.log(self.t("property_copy_multi_selection", objects[0].get("name", "")), None)
        obj = objects[0]
        obj_id = obj.get("id") or ""
        obj_name = obj.get("name", obj_id)
        obj_type = obj.get("type", "Unknown")
        obj_path = obj.get("path", "")
        name = snapshot_name or obj_name
        self.log(self.t("property_copy_absorbing", obj_name), None)

        props_to_read, refs_to_read = self._discover_copyable_fields(obj_id, obj_type, obj_name, None)
        if not props_to_read and not refs_to_read:
            self.log(self.t("property_copy_absorbed_zero"), None)
            return self._cli_result(
                mode="absorb",
                success=False,
                message=self.t("property_copy_absorbed_zero"),
                items=[],
                can_fix=False,
            )

        try:
            prop_values, ref_values = self._read_object_fields(obj_id, props_to_read, refs_to_read, obj)
        except ValueError as exc:
            self.log(str(exc), None)
            return self._cli_result(mode="absorb", success=False, message=str(exc), items=[], can_fix=False)
        if self.is_cancelled() or (not prop_values and not ref_values):
            message = self.t("task_cancelled" if self.is_cancelled() else "property_copy_absorbed_zero")
            self.log(message, None)
            return self._cli_result(
                mode="absorb",
                success=False,
                message=message,
                items=[],
                can_fix=False,
            )

        snapshot = PropertySnapshot(
            name=name,
            source_name=obj_name,
            source_type=obj_type,
            source_id=obj_id,
            source_path=obj_path,
            properties=prop_values,
            references=ref_values,
        )
        store = self._snapshot_store
        plan = {
            "snapshot_action": action, "snapshot_name": name, "snapshot": snapshot.to_dict(),
            "persisted": False, "snapshot_version": None,
        }
        if legacy:
            plan["migration"] = (
                "Absorb no longer saves by default. Use snapshot_action=create with snapshot_name and --apply. "
                "Review mode=snapshot_info before using overwrite with expected_snapshot_version and --apply."
            )
        try:
            plan["snapshot_version"] = store.version(name)
            if persist:
                if self.is_cancelled():
                    return ToolResult(False, self.t("task_cancelled"), plan=plan)
                store.put(snapshot, expected_version=expected_version)
                plan.update(persisted=True, previous_snapshot_version=plan["snapshot_version"],
                            snapshot_version=snapshot.version())
            elif action != "inspect":
                store.check_version(name, expected_version)
        except (OSError, ValueError, TypeError) as exc:
            if action != "inspect":
                self.log(str(exc), None)
                return ToolResult(False, str(exc), plan=plan)
            # Local snapshot corruption must not prevent pure WAAPI inspection.
            plan["snapshot_library_error"] = str(exc)
        self.log(
            self.t(
                "property_copy_absorbed_ok", snapshot.count(), len(prop_values), len(ref_values), obj_name, obj_type
            ),
            None,
        )
        if on_snapshot is not None:
            on_snapshot(snapshot)
        item = {
            "snapshot_name": snapshot.name,
            "field_count": snapshot.count(),
            "source_name": snapshot.source_name,
            "source_type": snapshot.source_type,
            "source_id": snapshot.source_id,
            "source_path": snapshot.source_path,
        }
        if persist:
            message = f"Saved {snapshot.count()} field(s) in local snapshot '{name}'."
        else:
            message = f"Read {snapshot.count()} field(s). No snapshot was saved."
            if legacy:
                message += " " + plan["migration"]
        result = self._cli_result(mode="absorb", success=True, message=message, items=[item], can_fix=False)
        result.plan = plan
        return result

    def _targets_with_values(self, objects, keys):
        for batch in _batches(objects, _OBJECT_BATCH):
            if self.is_cancelled():
                break
            current = self._read_field_maps([obj["id"] for obj in batch], keys) if keys else {}
            for obj in batch:
                if self.is_cancelled():
                    return
                yield obj, current.get(obj["id"])

    def _cli_compare(
        self,
        objects: List[Dict],
        snapshot: PropertySnapshot,
        fields: Optional[List[str]],
        field_filter: str,
        approval: Optional[LiveApproval] = None,
    ) -> ToolResult:
        if not objects:
            self.log(self.t("property_copy_no_selection"), None)
            return self._cli_result(mode="compare", message="No target objects found.", items=[], can_fix=False)

        items: List[Dict[str, Any]] = []
        values = {}
        candidates = self._select_cli_field_keys(snapshot, fields, field_filter)
        failures = 0
        for index, (obj, current) in enumerate(self._targets_with_values(objects, candidates), 1):
            self.update_progress(index, len(objects), None)
            obj_name = obj.get("name", obj["id"])
            current = current or {}
            if approval is not None:
                values[obj["id"]] = current
            self.log(self.t("property_copy_compare_loading", obj_name, obj.get("type", ""),
                            len(snapshot.properties), len(snapshot.references)), None)
            for key in self._select_cli_field_keys(snapshot, fields, field_filter, current):
                value = snapshot.get_field_value(key)
                readable = key in current
                if not readable:
                    failures += 1
                    self.log(self.t("property_copy_compare_failed", f"{obj_name} {key}"), None)
                items.append({
                    "object": obj_name, "object_id": obj["id"], "path": obj.get("path", ""),
                    "type": obj.get("type", ""), "field": key,
                    "snapshot_value": _display_value(value), "current_value": _display_value(current.get(key)),
                    "diff": not _same_value(key, value, current[key]) if readable else None,
                })
        self.update_progress(0, 0, None)
        diff_count = sum(1 for item in items if item["diff"])
        message = f"Compared {len(items) - failures} field(s); {diff_count} differ."
        if failures:
            message += f" {failures} unreadable."
        if self.is_cancelled():
            message = self.t("task_cancelled")
        elif approval is not None:
            approval.check([objects, values], ())
            if self._param_widget is not None:
                # A field is common only when every target has the same value,
                # including reference identity. Mixed fields remain selectable.
                summary = {}
                for key in candidates:
                    cells = [row[key] for row in values.values() if key in row]
                    if len(cells) == len(objects) and all(_same_value(key, cells[0], v) for v in cells):
                        summary[key] = cells[0]
                    elif cells:
                        summary[key] = self.t("property_copy_mixed")
                names = [obj.get("name") or obj["id"] for obj in objects]
                label = " · ".join(names) if len(names) <= 3 else self.t("property_copy_targets", len(names))
                self._param_widget.current_values_ready.emit(summary, label)
        return self._cli_result(mode="compare", success=not failures and not self.is_cancelled(),
                                message=message, items=items, can_fix=False)

    def _panel_apply(self, params, context, objects, snapshot, fields, approval):
        """Confirm every target and checked field, including direct Apply without Compare."""
        if (not objects or not isinstance(fields, list) or not fields
                or not all(isinstance(k, str) and k in snapshot.iter_field_keys() for k in fields)
                or len(fields) != len(set(fields))):
            raise StalePreview()
        keys = snapshot.iter_field_keys() if self._comparison else fields

        def collect(targets):
            values, rows = {}, []
            for obj, current in self._targets_with_values(targets, keys):
                values[obj["id"]] = current or {}
                rows.extend(self._plan_fields(obj, fields, snapshot, values[obj["id"]]))
            if (self.is_cancelled() or len(rows) != len(targets) * len(fields)
                    or any(row["status"] == "fail" for row in rows)):
                raise StalePreview()
            return values, rows

        values, rows = collect(objects)
        if self._comparison:
            # Compare covers the whole snapshot. Only the checked subset is
            # authorized by the final dialog, so a field may be unchecked later.
            comparison = {**params, "tool_params": {"mode": "compare", "snapshot": params["tool_params"]["snapshot"]}}
            self._comparison.confirm(comparison, ())
            self._comparison.check([objects, values], ())
        approval.check([objects, values, rows], ())

        def describe(row):
            key, obj_id = row["field"], row["object_id"]
            current = values[obj_id].get(key)
            wanted = snapshot.get_field_value(key)
            display = _reference_target if key.startswith("reference:") else _display_value
            change = (f"{display(current)} → {display(wanted)}" if row["status"] == "would_apply"
                      else self.t("property_copy_diff_skipped"))
            return f"{row['path'] or row['object']} {obj_id} · {key} · {change}"

        choices = []
        self.show_confirm_dialog(
            title=self.t("property_copy_apply_btn"),
            content=self.t("property_copy_confirm", snapshot.name, len(objects), len(fields)),
            items=rows, item_formatter=describe, max_display=len(rows), page=context.page,
            on_result=choices.append,
        )
        if choices != ["confirm"] or self.is_cancelled():
            return self._cli_result(mode="apply", success=False, message=self.t("task_cancelled"),
                                    items=[], can_fix=False)
        approval.confirm(params, ())
        fresh = self._unique_targets(params["target"], context)
        current, planned = collect(fresh)
        approval.check([fresh, current, planned], ())
        return self._cli_apply(fresh, snapshot, fields, "explicit", apply_fix=True, approved=planned)

    def _cli_apply(
        self,
        objects: List[Dict],
        snapshot: PropertySnapshot,
        fields: Optional[List[str]],
        field_filter: str,
        *,
        apply_fix: bool,
        approved: Optional[List[Dict[str, Any]]] = None,
    ) -> ToolResult:
        if not objects:
            self.log(self.t("property_copy_apply_no_targets"), None)
            return self._cli_result(mode="apply", message="No target objects found.", items=[], can_fix=False)

        self.log(self.t("property_copy_applying", snapshot.name, len(objects)), None)
        self.log(self.t("property_copy_apply_2017_mode"), None)
        results = [] if approved is None else approved
        outcome = {}
        # A matching readback after a lost reply proves a change only when the
        # preflight saw a different value. Use the same check for explicit fields.
        candidates = self._select_cli_field_keys(snapshot, fields, field_filter)
        try:
            if approved is None:
                for index, (obj, current) in enumerate(self._targets_with_values(objects, candidates), 1):
                    self.update_progress(index, len(objects), None)
                    keys = self._select_cli_field_keys(snapshot, fields, field_filter, current)
                    if keys:
                        results.extend(self._plan_fields(obj, keys, snapshot, current))
            self.verify_live_plan([objects, snapshot.to_dict(), results])
            if apply_fix and not self.is_cancelled():
                self._write_and_verify(results, snapshot, outcome=outcome)
        finally:
            self.update_progress(0, 0, None)

        done = "ok" if apply_fix else "would_apply"
        success_total = sum(r["status"] == done for r in results)
        skip_total = sum(r["status"] == "skip" for r in results)
        unverified = sum(r["status"] == "unverified" for r in results)
        fail_total = sum(r["status"] == "fail" for r in results)
        if self.is_cancelled():
            message = self.t("task_cancelled")
            self.log(message, None)
        elif apply_fix:
            self.log(self.t("property_copy_apply_summary", success_total, fail_total, skip_total), None)
            message = f"Applied {success_total} field(s); {fail_total} failed; {skip_total} skipped."
        else:
            message = f"Dry run: {success_total} field(s) would be applied; {fail_total} failed; {skip_total} skipped."
        if unverified:
            message += f" {unverified} unverified. Check actual values before retrying."
        success = success_total + skip_total == len(results) and not self.is_cancelled()
        result = self._cli_result(mode="apply", success=success, message=message, items=results,
                                  can_fix=success and not apply_fix and success_total > 0)
        if apply_fix:
            states = {"ok": "verified", "fail": "failed", "would_apply": "cancelled"}
            details = [
                {"guid": row["object_id"], "field": row["field"],
                 "status": states.get(row["status"], row["status"]), "reason": row["error"],
                 "old_value": row["old_value"], "target_value": snapshot.get_field_value(row["field"]),
                 "actual_value": row.get("actual_value"),
                 **({"write_error": row["write_error"]} if "write_error" in row else {})}
                for row in results if row["status"] != "skip"
            ]
            result.plan = {"backend": "waapi", "verification": {
                "changes_verified": success_total, "failed": fail_total, "unverified": unverified,
                "cancelled": sum(d["status"] == "cancelled" for d in details), "details": details,
            }}
        return report_undo_failure(result, outcome)

    def _cli_result(
        self,
        *,
        mode: str,
        message: str,
        items: List[Dict[str, Any]],
        can_fix: bool,
        success: bool = True,
    ) -> ToolResult:
        if mode == "absorb":
            headers = ["Snapshot", "Fields", "Source", "Type"]
            row_func = self._absorb_row
            filename = "PropertyCopy_Absorb"
        elif mode == "compare":
            headers = ["Object", "Path", "Field", "Snapshot", "Current", "Diff"]
            row_func = self._compare_row
            filename = "PropertyCopy_Compare"
        else:
            headers = ["Object", "Path", "Field", "Status", "Value", "Error"]
            row_func = self._apply_row
            filename = "PropertyCopy_Apply"
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=headers,
            row_func=row_func,
            filename_base=filename,
            can_fix=can_fix,
        )

    def _absorb_row(self, item: Dict[str, Any]) -> List[str]:
        return [
            str(item.get("snapshot_name", "")),
            str(item.get("field_count", "")),
            str(item.get("source_name", "")),
            str(item.get("source_type", "")),
        ]

    def _compare_row(self, item: Dict[str, Any]) -> List[str]:
        return [
            str(item.get("object", "")),
            str(item.get("path", "")),
            str(item.get("field", "")),
            str(item.get("snapshot_value", "")),
            str(item.get("current_value", "")),
            "unreadable" if item.get("diff") is None else "changed" if item["diff"] else "same",
        ]

    def _apply_row(self, item: Dict[str, Any]) -> List[str]:
        return [
            str(item.get("object", "")),
            str(item.get("path", "")),
            str(item.get("field", "")),
            str(item.get("status", "")),
            str(item.get("value", "")),
            str(item.get("error", "")),
        ]

    # ------------------------------------------------------------------
    # Panel snapshot library
    # ------------------------------------------------------------------

    def _clone_snapshot(self, snapshot: PropertySnapshot, name: str) -> PropertySnapshot:
        return PropertySnapshot(
            name=name,
            source_name=snapshot.source_name,
            source_type=snapshot.source_type,
            source_id=snapshot.source_id,
            source_path=snapshot.source_path,
            properties=dict(snapshot.properties),
            references=dict(snapshot.references),
        )

    def _emit_snapshot(self, snapshot: Optional[PropertySnapshot]) -> None:
        if self._param_widget is None:
            return
        if snapshot is None:
            snapshot = PropertySnapshot(name="", source_name="", source_type="")
        self._param_widget.absorbed_snapshot_ready.emit(snapshot)

    def _save_named_snapshot(self, page) -> None:
        t = self.t
        snapshot = None if self._param_widget is None else self._param_widget.get_current_snapshot()
        if snapshot is None:
            self.log(t("property_copy_select_snapshot"), page)
            return
        name = ""
        if self._param_widget is not None:
            name = str(self._param_widget.get_snapshot_name() or "").strip()
        if not name:
            name = str(snapshot.name or "").strip()
        if not name:
            self.log(t("property_copy_snapshot_name_required"), page)
            return
        saved = self._clone_snapshot(snapshot, name)
        try:
            expected = self._snapshot_store.version(name)
            if expected is not None:
                choices = []
                self.show_confirm_dialog(
                    title=t("property_copy_save_snapshot"),
                    content=t("property_copy_confirm_overwrite", name, snapshot.source_name),
                    on_result=choices.append, page=page,
                )
                if choices != ["confirm"] or self.is_cancelled():
                    return
            self._snapshot_store.put(saved, expected_version=expected)
        except (OSError, ValueError, TypeError) as exc:
            self.log(str(exc), page)
            return
        self.log(t("property_copy_snapshot_saved", name), page)
        self._emit_snapshot(saved)

    def _delete_named_snapshot(self, page) -> None:
        t = self.t
        name = ""
        if self._param_widget is not None:
            getter = getattr(self._param_widget, "get_selected_snapshot_name", None)
            if callable(getter):
                name = str(getter() or "").strip()
            if not name:
                name = str(self._param_widget.get_snapshot_name() or "").strip()
        if not name:
            self.log(t("property_copy_snapshot_name_required"), page)
            return
        if self._snapshot_store.get(name) is None:
            self.log(t("property_copy_snapshot_not_found"), page)
            return
        try:
            self._snapshot_store.delete(name)
        except (OSError, ValueError, TypeError) as exc:
            self.log(str(exc), page)
            return
        self.log(t("property_copy_snapshot_deleted", name), page)
        remaining = self._snapshot_store.all()
        self._emit_snapshot(remaining[0] if remaining else None)

    # ------------------------------------------------------------------
    # Apply
    # ------------------------------------------------------------------

    def _plan_fields(self, obj, keys, snapshot, current):
        obj_id = obj["id"]
        name, obj_type = obj.get("name", obj_id), obj.get("type", "")
        if obj_type and snapshot.source_type and obj_type != snapshot.source_type:
            self.log(self.t("property_copy_object_type_mismatch", snapshot.source_type, obj_type), None)
        props, refs = self._discover_copyable_fields(obj_id, obj_type, name, None)
        props, refs = set(props), set(refs)
        for key in keys:
            if self.is_cancelled():
                return
            kind, field = _split_field_key(key)
            label = self._get_field_label(kind, field)
            value = snapshot.get_field_value(key)
            status, error = "would_apply", ""
            if field not in (props if kind == PROPERTY_KIND else refs):
                status, error = "skip", "unsupported"
                self.log(self.t("property_copy_apply_prop_skip_unsupported", name, label), None)
            elif kind == REFERENCE_KIND and not _reference_target(value):
                status, error = "skip", "empty_reference"
                self.log(self.t("property_copy_apply_ref_skip_empty", name, label), None)
            elif value is None:
                status, error = "skip", "empty_value" if field in snapshot.properties else "missing_in_snapshot"
                self.log(self.t("property_copy_apply_prop_skip", name, label), None)
            elif current is not None and key not in current:
                status, error = "fail", "unreadable"
                self.log(self.t("property_copy_compare_failed", f"{name} {label}"), None)
            yield {
                "object": name, "object_id": obj_id, "path": obj.get("path", ""), "type": obj_type,
                "field": key, "value": _display_value(value), "status": status, "error": error,
                "old_value": current.get(key) if current is not None else None,
            }

    def _write_and_verify(self, results, snapshot, *, outcome=None):
        planned = [row for row in results if row["status"] == "would_apply"]
        if not planned:
            return
        # Resolve every distinct property before opening undo or dispatching any
        # part of a mixed batch. A late invalid alias must not leave partial edits.
        properties = {}
        for key in dict.fromkeys(row["field"] for row in planned):
            kind, name = _split_field_key(key)
            if kind == PROPERTY_KIND:
                properties[key] = self._wire_name(name, for_write=True)
        pending = {}
        undo = self.begin_undo_group("Property Copy Apply")
        try:
            for row in planned:
                if self.is_cancelled():
                    row.update(status="cancelled", error="not_written")
                    continue
                key, guid = row["field"], row["object_id"]
                kind, name = _split_field_key(key)
                value = snapshot.get_field_value(key)
                if kind == PROPERTY_KIND:
                    write_once(self, "ak.wwise.core.object.setProperty", {
                        "object": guid, "property": properties[key], "value": value,
                    }, row)
                else:
                    write_once(self, "ak.wwise.core.object.setReference", {
                        "object": guid, "reference": name, "value": _reference_target(value),
                    }, row)
                row.update(status="unverified", error="readback_pending")
                pending.setdefault(guid, []).append(row)
        finally:
            finish_undo_group(undo, "Property Copy Apply", outcome)

        # Verify after all writes, including changes to parents in a later batch.
        for ids in _batches(list(pending), _OBJECT_BATCH):
            keys = list(dict.fromkeys(row["field"] for guid in ids for row in pending[guid]))
            try:
                values = self._read_field_maps(ids, keys, verify=True)
            except Exception as exc:
                for guid in ids:
                    for row in pending[guid]:
                        row["error"] = f"readback_failed: {exc}"
                continue
            for guid in ids:
                for row in pending[guid]:
                    key = row["field"]
                    label = self._get_field_label(*_split_field_key(key))
                    if self.is_cancelled():
                        row["error"] = "cancelled_before_readback"
                        continue
                    if key not in values[guid]:
                        row["error"] = "readback_unverified"
                    else:
                        actual = row["actual_value"] = values[guid][key]
                        if not _same_value(key, snapshot.get_field_value(key), actual):
                            row.update(status="fail", error=f"readback_mismatch: {_display_value(actual)}")
                        elif "write_error" in row and _same_value(key, row["old_value"], actual):
                            row.update(status="fail", error="already_matched_before_write_error")
                        else:
                            row.update(status="ok", error="")
                            self.log(self.t("property_copy_apply_prop_ok", row["object"], label, row["value"]), None)
                            continue
                    self.log(self.t("property_copy_apply_prop_fail", row["object"], label, row["error"]), None)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _cli_inspect(self, objects: List[Dict], fields: Optional[List[str]]) -> ToolResult:
        if not objects:
            return self._cli_result(mode="compare", message="No target objects found.", items=[], can_fix=False)
        items: List[Dict[str, Any]] = []
        for obj in objects:
            if self.is_cancelled():
                break
            obj_id = obj["id"]
            obj_name = obj.get("name", obj_id)
            obj_type = obj.get("type", "")
            if fields:
                req_props, req_refs = [], []
                for raw in fields:
                    norm = _normalize_cli_field_key(raw)
                    kind, fname = _split_field_key(norm)
                    (req_refs if kind == REFERENCE_KIND else req_props).append(fname)
            else:
                req_props, req_refs = self._discover_copyable_fields(obj_id, obj_type, obj_name, None)
            props, refs = self._read_object_fields(obj_id, req_props, req_refs, obj)
            items.append({
                "guid": obj_id, "name": obj_name, "path": obj.get("path", ""), "type": obj_type,
                "status": "inspected", "properties": props, "references": refs,
            })
        return ToolResult(
            success=not self.is_cancelled(),
            message=f"Inspected {len(items)} object(s) via WAAPI.",
            items=items,
            headers=["Name", "GUID", "Type", "Path", "Status"],
            row_func=lambda r: [str(r.get("name", "")), str(r.get("guid", "")), str(r.get("type", "")),
                                str(r.get("path", "")), str(r.get("status", ""))],
            filename_base="PropertyCopy_Inspect",
            can_fix=False,
            plan={"tool": "property_copy", "backend": "waapi", "mode": "inspect", "read_only": True, "coverage": items},
        )

    def _discover_copyable_fields(
        self,
        obj_id: str,
        obj_type: str,
        obj_name: str = "",
        page=None,
    ) -> Tuple[List[str], List[str]]:
        """Return copyable property/reference names supported by this object."""
        from watt.core.waapi_compat.version import parse_version

        # The legacy context string often contains just the year. The active
        # connection's capability view retains the actual release.
        caps = getattr(self._context, "capabilities", None)
        version_info = caps.version if caps is not None else parse_version(self._get_wwise_version())
        year = version_info.capability_year
        known_2017 = [name for name, _, _ in COPYABLE_PROPERTIES_2017 if name not in READ_ONLY_OR_UNSAFE_PROPERTIES]
        known_all = [name for name, _, _ in COPYABLE_PROPERTIES_ALL if name not in READ_ONLY_OR_UNSAFE_PROPERTIES]
        known_refs = [name for name, _, _ in COPYABLE_REFERENCES_2017]

        supported_props: Optional[Set[str]] = None
        supported_refs: Optional[Set[str]] = None
        if self._property_reference_discovery_supported is not False:
            supported_props, supported_refs = self._get_property_reference_names(obj_id, obj_type, obj_name, page)

        # Some Wwise versions/object types either do not support
        # getPropertyAndReferenceNames or return an empty/partial shape.
        if not supported_props:
            if year is not None and year >= 2018:
                from .. import wwu_sound_schema as _sound_schema

                if year == 2019 and version_info.at_least(2019, 2):
                    fallback_schema = 97
                else:
                    schema_by_year = {
                        2018: 89, 2019: 94, 2020: 97, 2021: 103, 2022: 110,
                        2023: 119, 2024: 123, 2025: 133, 2026: 139,
                    }
                    fallback_schema = schema_by_year.get(year, 139)

                def _supported_in_fallback(prop_name: str) -> bool:
                    if prop_name in _LEGACY_2017_ONLY_PROPERTIES:
                        return False
                    if prop_name not in _sound_schema.SPECS_BY_NAME:
                        return True
                    try:
                        _sound_schema.resolve_spec(prop_name, fallback_schema)
                        return True
                    except ValueError:
                        return False

                props = [name for name in known_all if _supported_in_fallback(name)]
            else:
                props = known_2017
        else:
            # Keep snapshot keys stable when Wwise advertises a renamed property,
            # while discovering all supported copyable properties.
            discovered = {_canonical_name(name) for name in supported_props}
            props = [name for name in known_all if name in discovered]

        if not supported_refs:
            refs = known_refs
        else:
            discovered = {_canonical_name(name) for name in supported_refs}
            refs = [name for name in known_refs if name in discovered]

        if self._property_reference_discovery_supported is False:
            self._debug_log(
                self.t(
                    "property_copy_debug_discovery_fallback",
                    obj_name or obj_id,
                    obj_type or "Unknown",
                    self._get_wwise_version(),
                    len(props),
                    len(refs),
                ),
                page,
            )

        return props, refs

    def _get_property_reference_names(
        self,
        obj_id: str,
        obj_type: str,
        obj_name: str = "",
        page=None,
    ) -> Tuple[Optional[Set[str]], Optional[Set[str]]]:
        """Use the live object schema when this version supports discovery."""
        procedure = "ak.wwise.core.object.getPropertyAndReferenceNames"
        for object_ref in (obj_id, obj_type):
            if not object_ref:
                continue
            if self._is_waapi_procedure_marked_unsupported(procedure):
                self._property_reference_discovery_supported = False
                return None, None

            self._debug_log(
                self.t(
                    "property_copy_debug_discovery_call",
                    procedure,
                    object_ref,
                    obj_name or obj_id,
                    obj_type or "Unknown",
                    self._get_wwise_version(),
                ),
                page,
            )
            result = self.safe_call_waapi(
                procedure,
                {"object": object_ref}
            )
            if self._is_waapi_procedure_marked_unsupported(procedure):
                self._property_reference_discovery_supported = False
                self._debug_log(
                    self.t(
                        "property_copy_debug_discovery_unsupported",
                        procedure,
                        obj_name or obj_id,
                        obj_type or "Unknown",
                        self._get_wwise_version(),
                    ),
                    page,
                )
                return None, None
            if not result:
                self._debug_log(
                    self.t(
                        "property_copy_debug_discovery_empty",
                        procedure,
                        object_ref,
                        obj_name or obj_id,
                        obj_type or "Unknown",
                    ),
                    page,
                )
                continue

            # 2019+ returns both kinds in a single string array. The two
            # allowlists above keep property and reference roles distinct.
            combined = result.get("return")
            if isinstance(combined, list) and combined and all(isinstance(n, str) and n for n in combined):
                supported = set(combined)
                self._property_reference_discovery_supported = True
                return supported, supported
            prop_names = (
                result.get("propertyNames") or result.get("propertyName") or
                result.get("properties") or result.get("property")
            )
            ref_names = (
                result.get("referenceNames") or result.get("referenceName") or
                result.get("references") or result.get("reference")
            )

            prop_set = self._normalize_name_set(prop_names)
            ref_set = self._normalize_name_set(ref_names)
            if prop_set or ref_set:
                self._property_reference_discovery_supported = True
                self._debug_log(
                    self.t(
                        "property_copy_debug_discovery_ok",
                        object_ref,
                        len(prop_set or set()),
                        len(ref_set or set()),
                    ),
                    page,
                )
                return prop_set, ref_set

        return None, None

    def _normalize_name_set(self, names: Any) -> Optional[Set[str]]:
        """Normalize WAAPI property/reference name responses into a string set."""
        if isinstance(names, list):
            result: Set[str] = set()
            for item in names:
                if isinstance(item, str):
                    result.add(item)
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("property") or item.get("reference")
                    if name:
                        result.add(str(name))
            return result or None
        if isinstance(names, dict):
            return {str(key) for key in names.keys()} or None
        return None

    def _read_object_fields(
        self,
        obj_id: str,
        prop_names: List[str],
        ref_names: List[str],
        obj_data: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """Absorb readable effective values, omitting unset references."""
        keys = [_field_key(PROPERTY_KIND, name) for name in prop_names]
        keys += [_field_key(REFERENCE_KIND, name) for name in ref_names]
        values = self._read_field_maps([obj_id], keys, absorb=True)[obj_id]
        props, refs = {}, {}
        for key, value in values.items():
            kind, name = _split_field_key(key)
            if kind == PROPERTY_KIND:
                props[name] = value
            elif _reference_target(value):
                refs[name] = value
        return props, refs

    def _can_use_waapi_accessor(self, field_name: str) -> bool:
        if not field_name or not all(ch == "_" or ch.isalnum() for ch in field_name):
            return False
        first = field_name[0]
        if first == "_" or first.isalpha():
            return True
        # Wwise 2018.1+ supports digit-leading @/@@ accessors such as @3DSpatialization and @3DPosition.
        year = normalize_year(self._get_wwise_version())
        return year is not None and year >= 2018

    def _get_inheritance_override_name(self, kind: str, field_name: str) -> Optional[str]:
        if field_name in OVERRIDE_SWITCH_FIELDS:
            return None
        override_name = INHERITANCE_OVERRIDE_BY_FIELD.get(field_name)
        if not override_name:
            if kind == REFERENCE_KIND:
                section_key = REFERENCE_DEFINITION_LOOKUP.get(field_name, ("other", field_name))[0]
            else:
                section_key = PROPERTY_DEFINITION_LOOKUP.get(field_name, ("other", field_name))[0]
            override_name = INHERITANCE_OVERRIDE_BY_SECTION.get(section_key)
        if not override_name or override_name == field_name:
            return None
        return override_name

    def _extract_return_value(self, row, name, *, strict=False, prefix="@@"):
        kind = REFERENCE_KIND if _canonical_name(name) in REFERENCE_DEFINITION_LOOKUP else PROPERTY_KIND
        return self._alias_value(_index_aliases(row), _field_key(kind, name), strict=strict, prefix=prefix)

    def _alias_value(self, aliases, key, *, strict=False, prefix="@@", absorb=False):
        name = _canonical_name(_split_field_key(key)[1])
        for marker in (prefix,) if strict else ("@@", "@", ""):
            matches = aliases.get((marker, name))
            if matches:
                if any(not _same_value(key, matches[0], value) for value in matches[1:]):
                    if absorb:
                        raise ValueError(f"Conflicting WAAPI aliases for {marker}{name}.")
                    return False, None
                return True, matches[0]
        return False, None

    def _get_field_label(self, kind: str, name: str) -> str:
        if kind == REFERENCE_KIND:
            return REFERENCE_DEFINITION_LOOKUP.get(name, ("other", name))[1]
        return PROPERTY_DEFINITION_LOOKUP.get(name, ("other", name))[1]

    def _get_wwise_version(self) -> str:
        if self._context is None:
            return ""
        return self._context.wwise_version or ""
