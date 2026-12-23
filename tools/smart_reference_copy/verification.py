"""Identity checks for Wwise 2017 Event and SoundBank copies."""
from __future__ import annotations

from collections import Counter
import math

from ..event_targets import ZERO_GUID, is_global_action
from ..wwu_request import canonical_guid


def guid(ref):
    if isinstance(ref, dict) and ref.get("error"):
        raise ValueError(f"Invalid WAAPI response: {ref['error']}")
    value = ref.get("id") if isinstance(ref, dict) else ref
    if isinstance(value, str) and value:
        key = canonical_guid(value)
        if key != ZERO_GUID:
            return key
    raise ValueError(f"Missing or invalid GUID: {value!r}")


ACTION_PROPERTIES = ("@Scope", "@FadeTime", "@Volume", "@Delay")


def action_signature(action):
    """A global action has no explicit target. Other Actions need an actual GUID."""
    kind = action.get("@ActionType")
    if isinstance(kind, str) and kind.isdecimal():
        kind = int(kind)
    if type(kind) is not int or kind <= 0:
        raise ValueError(f"Action {action.get('id')} missing @ActionType")
    properties = tuple((key, action[key]) for key in ACTION_PROPERTIES if key in action)
    for key, value in properties:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"Action {action.get('id')} invalid {key}: {value!r}")
    target = action.get("@Target")
    if is_global_action(kind):
        key = target.get("id") if isinstance(target, dict) else target
        if ((key and (not isinstance(key, str) or canonical_guid(key) != ZERO_GUID))
                or (isinstance(target, dict) and target.get("name"))):
            raise ValueError(f"Action {action.get('id')} unexpected global target {target}")
        return kind, "", properties
    try:
        return kind, guid(target), properties
    except ValueError as exc:
        raise ValueError(f"Action {action.get('id')} invalid @Target {target!r}") from exc


def verify_actions(expected, actions):
    """Pair by the GUID returned by object.create, never by path or listing order."""
    actual = {}
    for action in actions:
        key = guid(action)
        if key in actual:
            raise ValueError(f"Duplicate Action {key}")
        actual[key] = action_signature(action)
    issues = [f"Action {key} expected {expected.get(key)}, got {actual.get(key)}"
              for key in sorted(expected.keys() | actual.keys()) if expected.get(key) != actual.get(key)]
    if issues:
        raise ValueError(" / ".join(issues))


def inclusion_signature(items):
    """getInclusions requires object GUID and filter array in Wwise 2017.1."""
    if not isinstance(items, list):
        raise ValueError("Missing SoundBank inclusions")
    result = Counter()
    for item in items:
        filters = item.get("filter") if isinstance(item, dict) else None
        if (not isinstance(filters, list) or any(f not in ("events", "structures", "media") for f in filters)
                or len(set(filters)) != len(filters)):
            raise ValueError(f"Invalid SoundBank inclusion filter: {item!r}")
        result[guid(item.get("object")), tuple(sorted(filters))] += 1
    return result


def verify_inclusions(expected, items):
    actual = inclusion_signature(items)
    if actual != expected:
        missing = list((expected - actual).elements())
        extra = list((actual - expected).elements())
        raise ValueError(f"SoundBank inclusions missing {missing}, extra {extra}")
