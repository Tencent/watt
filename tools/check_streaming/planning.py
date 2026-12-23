"""Shared inputs and rule for the live and saved-project streaming checks."""
from dataclasses import dataclass, field
from typing import Optional

from watt.core.audio_utils import get_wav_duration
from ..wwu_request import canonical_guid


STREAMING = "IsStreamingEnabled"
ZERO_LATENCY = "IsZeroLatency"


def object_key(value):
    try:
        return canonical_guid(value)
    except (ValueError, AttributeError, TypeError):
        return value


class EvidenceError(ValueError):
    """A requested Sound cannot be evaluated from the available evidence."""


def longest_source(paths):
    longest = 0.0
    for path in paths:
        if not path:
            raise EvidenceError("source_path_missing")
        duration = get_wav_duration(str(path))
        if duration <= 0:
            raise EvidenceError(f"source_unreadable: {path}")
        longest = max(longest, duration)
    if not longest:
        raise EvidenceError("no_audio_sources")
    return longest


@dataclass
class SoundFact:
    obj: dict
    duration: Optional[float] = None
    properties: dict = field(default_factory=dict)
    reason: str = ""
    work_unit: str = ""
    schema: str = "80"


def plan_streaming(facts, *, threshold, check_zerolatency, backend, project_file):
    required = (STREAMING, ZERO_LATENCY) if check_zerolatency else (STREAMING,)
    # WAAPI defaults to the editor's current platform on both get and setProperty.
    # The WWU reader accepts only global values and skips platform-specific entries.
    scope = "current_platform" if backend == "waapi" else "global"
    changes, coverage = [], []
    for fact in sorted(facts, key=lambda fact: object_key(fact.obj["id"])):
        guid = object_key(fact.obj["id"])
        reason = fact.reason
        if fact.duration is None:
            status = "skipped"
            reason = reason or "duration_unknown"
        elif fact.duration < threshold:
            status, reason = "below_threshold", ""
        elif reason:
            status = "skipped"
        else:
            unknown = [name for name in required if type(fact.properties.get(name)) is not bool]
            if unknown:
                status, reason = "skipped", "unknown_property: " + ", ".join(unknown)
            else:
                missing = [name for name in required if not fact.properties[name]]
                status = "needs_fix" if missing else "correct"
                changes.extend({
                    "guid": guid, "property": name, "scope": scope,
                    "old_value": False, "target_value": True,
                } for name in missing)
        row = {"guid": guid, "name": fact.obj.get("name", ""), "path": fact.obj.get("path", ""),
               "duration": fact.duration, "properties": {name: fact.properties.get(name) for name in required},
               "status": status, "reason": reason}
        if fact.work_unit:
            row["work_unit"] = fact.work_unit
        coverage.append(row)
    return {"backend": backend, "scope": scope, "project_file": project_file, "threshold": threshold,
            "check_zerolatency": check_zerolatency, "changes": changes, "coverage": coverage}
