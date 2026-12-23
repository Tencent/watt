"""Byte patches for conservative single-Sound promotions on saved Wwise data.

The child has no local properties. Move the container's additive properties
and enabled overrides intact, including supported randomizers and embedded
attenuation. Keep inactive positioning settings with the original override
state. Dependency checks and project-wide conflict handling are performed by
the caller before committing these in-memory candidates.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from xml.parsers import expat
from xml.sax.saxutils import quoteattr

CONTAINER = "RandomSequenceContainer"
SOUND = "Sound"

ADDITIVE = ("Volume", "Pitch", "Lowpass", "Highpass", "MakeUpGain")

OVERRIDE_GROUPS = {
    "OverrideOutput": {
        "properties": ("OutputBusVolume", "OutputBusLowpass", "OutputBusHighpass"),
        "references": ("OutputBus", "MixerInput"),
    },
    "OverrideConversion": {"properties": (), "references": ("Conversion",)},
    "OverridePositioning": {
        "properties": (
            "EnablePositioning", "PositioningType", "3DSpatialization", "Spatialization",
            "3DPositionSource", "EnablePanner", "DynamicPositioning",
            "FollowListenerOrientation", "DivergenceCenter",
        ),
        "references": ("Attenuation",),
    },
    "OverridePriority": {
        "properties": ("Priority", "PriorityDistanceFactor", "PriorityDistanceOffset"),
        "references": (),
    },
    "UseMaxSoundPerInstance": {
        "properties": (
            "IsMaxNumInstOverrideParent", "MaxSoundPerInstance", "MaxNumInstance",
            "MaxSoundInstance", "IgnoreParentMaxSoundInstance", "IsGlobalLimit",
            "MaxReachedBehavior", "OverLimitBehavior",
        ),
        "references": (),
    },
}

GROUP_PROPERTIES = {name: flag for flag, group in OVERRIDE_GROUPS.items() for name in group["properties"]}
GROUP_REFERENCES = {name: flag for flag, group in OVERRIDE_GROUPS.items() for name in group["references"]}
CONTAINER_ONLY = ("PlayMechanismLoop", "RandomOrSequence", "AvoidRepeating",
                  "PlayMechanismSpecialTransitions", "GroupRef", "Playlist")
SOUND_ORDER = ("Comment", "PropertyList", "ReferenceList", "ChildrenList",
               "ObjectLists", "PositioningInfo", "ActiveSourceList")
ATTRIBUTE = re.compile(rb"""(\s+[\w:.-]+\s*=\s*)("[^"]*"|'[^']*')""")
OPEN_TAG = re.compile(rb"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")


class UnwrapError(Exception):
    """A container cannot be proven safe to unwrap."""


@dataclass
class Tag:
    name: str
    attrs: dict
    start: int
    open_end: int
    self_closing: bool
    close_start: int = 0
    close_end: int = 0
    children: list = field(default_factory=list)

    def find(self, name):
        return [c for c in self.children if c.name == name]

    def one(self, name):
        found = self.find(name)
        return found[0] if len(found) == 1 else None

    def raw(self, data):
        return data[self.start:self.close_end]


def parse_tags(data: bytes):
    parser = expat.ParserCreate()
    stack, roots = [], []

    def start(name, attrs):
        pos = parser.CurrentByteIndex
        match = OPEN_TAG.match(data, pos)
        if match is None:
            raise UnwrapError("unsupported_encoding")
        if len(stack) >= 256:
            raise UnwrapError("work_unit_too_deep")
        tag = Tag(name, attrs, pos, match.end(), data[match.end() - 2:match.end()] == b"/>")
        (stack[-1].children if stack else roots).append(tag)
        stack.append(tag)

    def end(name):
        tag = stack.pop()
        if tag.self_closing:
            tag.close_start = tag.open_end - 2
            tag.close_end = tag.open_end
        else:
            tag.close_start = parser.CurrentByteIndex
            tag.close_end = data.index(b">", tag.close_start) + 1

    def reject_doctype(*args):
        raise UnwrapError("doctype_not_supported")

    def declaration(version, encoding, standalone):
        if encoding and encoding.lower() not in ("utf-8", "utf8"):
            raise UnwrapError("unsupported_encoding")

    parser.XmlDeclHandler = declaration
    parser.StartDoctypeDeclHandler = reject_doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        data.decode("utf-8-sig")
        parser.Parse(data, True)
    except (UnicodeError, expat.ExpatError) as error:
        raise UnwrapError(f"invalid_work_unit: {error}") from error
    return roots


def iter_tags(tag):
    yield tag
    for child in tag.children:
        yield from iter_tags(child)


def indentation(data: bytes, pos: int):
    prefix = data[data.rfind(b"\n", 0, pos) + 1:pos]
    return prefix if not prefix.strip(b" \t") else None


def _head(data, node, **updates):
    """Replace only requested attributes. Ignore lookalikes inside quoted values."""
    missing = set(updates)

    def replace(match):
        name = match[1].split(b"=", 1)[0].strip().decode("ascii")
        if name not in missing:
            return match[0]
        missing.remove(name)
        if node.attrs[name] == updates[name]:
            return match[0]
        return match[1] + quoteattr(updates[name]).encode("utf-8")

    head = ATTRIBUTE.sub(replace, data[node.start:node.open_end])
    probe = head if node.self_closing else head[:-1] + b"/>"
    try:
        attributes = ET.fromstring(probe).attrib
    except ET.ParseError as error:
        raise UnwrapError(f"invalid_attribute_edit:{node.name}") from error
    if missing or attributes != {**node.attrs, **updates}:
        raise UnwrapError(f"unsupported_attributes:{sorted(missing)}")
    return head


def _promote(data, node, step):
    """Remove indentation only at element boundaries, never inside leaf text."""
    last, parts = node.start, []
    offsets = []
    for child in iter_tags(node):
        if child is not node:
            offsets.append(child.start)
        if child.children:
            offsets.append(child.close_start)
    for offset in sorted(offsets):
        prefix = indentation(data, offset)
        if prefix and prefix.startswith(step):
            start = offset - len(prefix)
            parts.append(data[last:start])
            last = start + len(step)
    return b"".join([*parts, data[last:node.close_end]])


def _only_elements(data, parent):
    """Rebuilding a list must never discard interleaved comments, text or PIs."""
    last = parent.open_end
    for child in parent.children:
        if data[last:child.start].strip():
            raise UnwrapError(f"unexpected_content:{parent.name}")
        last = child.close_end
    if data[last:parent.close_start].strip():
        raise UnwrapError(f"unexpected_content:{parent.name}")


def _sections(data, obj):
    allowed = SOUND_ORDER if obj.name == SOUND else SOUND_ORDER[:-1]
    if [node.name for node in obj.children] != [name for name in allowed if obj.find(name)]:
        raise UnwrapError(f"unsupported_or_duplicate_sections:{obj.name}")
    _only_elements(data, obj)
    for child in obj.children:
        if child.name in ("ReferenceList", "PropertyList", "ChildrenList", "ActiveSourceList"):
            if child.attrs:
                raise UnwrapError(f"unsupported_attributes:{child.name}")
            _only_elements(data, child)


def _by_name(obj, tag):
    section = obj.one(tag + "List")
    result = {}
    for entry in section.children if section else ():
        name = entry.attrs.get("Name")
        if entry.name != tag or not name or name in result:
            raise UnwrapError(f"invalid_or_duplicate_{tag}:{name}")
        result[name] = entry
    return result


def _number(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _check_modifier(data, modifiers):
    info = modifiers.one("ModifierInfo")
    node = info.one("Modifier") if info else None
    props = node.one("PropertyList") if node else None
    if (not props or not node.attrs.get("ID") or not props.children
            or any(len(x.children) != 1 for x in (modifiers, info, node))):
        raise UnwrapError("unsupported_randomizer")
    for section in (modifiers, info, node, props):
        _only_elements(data, section)
    for name, prop in _by_name(node, "Property").items():
        _only_elements(data, prop)
        value = prop.attrs.get("Value")
        if (prop.children or set(prop.attrs) - {"Name", "Type", "Value"}
                or name not in ("Enabled", "Max", "Min")
                or (value not in ("True", "False") if name == "Enabled" else not _number(value))):
            raise UnwrapError("unsupported_randomizer")


def check_simple_property(data, prop):
    """Accept one global scalar and the native additive randomizer shape."""
    name = prop.attrs["Name"]
    _only_elements(data, prop)
    if (set(prop.attrs) - {"Name", "Type", "Value"}
            or any(c.name not in ("ModifierList", "ValueList") for c in prop.children)
            or len(prop.find("ModifierList")) > 1 or len(prop.find("ValueList")) > 1):
        raise UnwrapError(f"unsupported_property:{name}")
    modifiers = prop.one("ModifierList")
    if modifiers:
        if name not in ADDITIVE:
            raise UnwrapError(f"unsupported_randomizer:{name}")
        _check_modifier(data, modifiers)
    value = prop.attrs.get("Value")
    values = prop.one("ValueList")
    if values:
        _only_elements(data, values)
        node = values.one("Value")
        if (value is not None or not node or values.attrs or len(values.children) != 1
                or node.attrs or node.children):
            raise UnwrapError(f"platform_or_multiple_values:{name}")
        value = data[node.open_end:node.close_start].decode("utf-8").strip()
    if value is None and modifiers:
        return None
    if name in OVERRIDE_GROUPS and prop.attrs.get("Type", "bool") != "bool":
        raise UnwrapError(f"invalid_boolean:{name}")
    if name in ADDITIVE and prop.attrs.get("Type") == "bool":
        raise UnwrapError(f"invalid_value:{name}")
    if name in OVERRIDE_GROUPS or prop.attrs.get("Type") == "bool":
        if value not in ("True", "False"):
            raise UnwrapError(f"invalid_boolean:{name}")
    elif not _number(value):
        raise UnwrapError(f"invalid_value:{name}")
    return value


def _check_reference(data, ref):
    name = ref.attrs["Name"]
    if name not in GROUP_REFERENCES or set(ref.attrs) != {"Name"} or len(ref.children) != 1:
        raise UnwrapError(f"unsupported_reference:{name}")
    node = ref.children[0]
    if (node.name == "ObjectRef" and node.attrs.get("ID") and not node.children
            and not set(node.attrs) - {"Name", "ID", "WorkUnitID"}):
        _only_elements(data, ref)
        _only_elements(data, node)
        return
    if (name == "Attenuation" and node.name == "Custom" and len(node.children) == 1
            and node.one("Attenuation") and node.one("Attenuation").attrs.get("ID")):
        return
    raise UnwrapError(f"unsupported_reference_shape:{name}")


@dataclass
class ContainerPlan:
    container_id: str
    container_name: str
    sound_id: str
    sound_name: str
    new_name: str
    property_names: list = field(default_factory=list)
    reference_names: list = field(default_factory=list)
    dropped: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    status: str = "ready"
    reason: str = ""


def plan_container(data: bytes, container: Tag, rename: bool, *, schema=None) -> ContainerPlan:
    children = container.one("ChildrenList")
    if children is None or len(children.children) != 1:
        raise UnwrapError("not_single_child")
    sound = children.children[0]
    if sound.name != SOUND:
        raise UnwrapError(f"child_is_{sound.name.lower()}")

    plan = ContainerPlan(
        container_id=container.attrs.get("ID", ""),
        container_name=container.attrs.get("Name", ""),
        sound_id=sound.attrs.get("ID", ""),
        sound_name=sound.attrs.get("Name", ""),
        new_name=container.attrs.get("Name", "") if rename else sound.attrs.get("Name", ""),
    )

    if (not all((plan.container_id, plan.container_name, plan.sound_id, plan.sound_name))
            or set(container.attrs) - {"Name", "ID", "ShortID"}):
        raise UnwrapError("unsupported_container_identity")
    if sound.find("PropertyList"):
        raise UnwrapError("sound_has_own_properties")
    if sound.find("PositioningInfo"):
        raise UnwrapError("sound_has_own_positioning_info")
    if sound.find("Comment") and container.find("Comment"):
        raise UnwrapError("conflicting_comments")
    _sections(data, container)
    _sections(data, sound)
    # Wwise 2021.1 emits empty ObjectLists on both objects. Preserve the
    # Sound's section verbatim. Never flatten actual object lists.
    lists = container.find("ObjectLists") + sound.find("ObjectLists")
    if lists and (schema != "103" or len(lists) != 2
                  or any(n.attrs or not n.self_closing for n in lists)):
        raise UnwrapError("unsupported_object_lists")
    info = container.one("PositioningInfo")
    if info:
        position = info.one("Position")
        if not position or len(info.children) != 1 or not position.attrs.get("ID") or position.children:
            raise UnwrapError("unsupported_positioning_info")
    sources, active = sound.one("ChildrenList"), sound.one("ActiveSourceList")
    source = sources.one("AudioFileSource") if sources else None
    linked = active.one("ActiveSource") if active else None
    if (not source or not linked or len(sources.children) != 1 or len(active.children) != 1
            or not source.attrs.get("ID") or source.attrs["ID"].upper() != linked.attrs.get("ID", "").upper()
            or linked.attrs.get("Platform", "Linked") != "Linked"):
        raise UnwrapError("unsupported_active_source")

    props = _by_name(container, "Property")
    refs = _by_name(container, "Reference")
    sound_refs = _by_name(sound, "Reference")
    for name in props:
        if name in CONTAINER_ONLY:
            raise UnwrapError(f"container_only_property:{name}")
        if name not in ADDITIVE and name not in OVERRIDE_GROUPS and name not in GROUP_PROPERTIES:
            raise UnwrapError(f"unmodelled_property:{name}")
    for item in iter_tags(container):
        if item.name in ("StateInfo", "StateList", "RTPCList") or item.attrs.get("Platform", "Linked") != "Linked":
            raise UnwrapError(f"unsupported_state_or_platform:{item.name}")
    values = {name: check_simple_property(data, prop) for name, prop in props.items()}
    enabled = {name for name in OVERRIDE_GROUPS if values.get(name) == "True"}
    for ref in (*refs.values(), *sound_refs.values()):
        _check_reference(data, ref)

    # Preserve even inactive settings where there is no collision. The child
    # has no flags of its own, so these remain inactive after the promotion.
    plan.property_names.extend(props)
    for name, ref in refs.items():
        owner = GROUP_REFERENCES[name]
        previous = sound_refs.get(name)
        if previous and owner not in enabled:
            if ref.one("Custom"):
                raise UnwrapError(f"conflicting_custom_reference:{name}")
            plan.dropped.append(f"reference {name} ({owner} disabled, kept Sound reference)")
            continue
        if previous:
            if previous.one("Custom"):
                raise UnwrapError(f"conflicting_custom_reference:{name}")
            plan.dropped.append(f"Sound reference {name} replaced by {owner}")
        plan.reference_names.append(name)
        plan.notes.append(f"copy reference {name}")
    for name in sound_refs.keys() - refs.keys():
        if GROUP_REFERENCES[name] in enabled:
            raise UnwrapError(f"would_activate_child_reference:{name}")
    if container.one("Comment"):
        plan.notes.append("move Comment")
    if container.one("PositioningInfo"):
        plan.notes.append("move PositioningInfo")
    return plan


def build_sound(data: bytes, container: Tag, sound: Tag, plan: ContainerPlan, newline: bytes) -> bytes:
    outer = indentation(data, container.start)
    inner = indentation(data, sound.start)
    if outer is None or inner is None or not inner.startswith(outer) or len(inner) <= len(outer):
        raise UnwrapError("unsupported_indentation")
    shift = inner[len(outer):]
    first = indentation(data, container.children[0].start)
    if not first or not first.startswith(outer) or not first[len(outer):]:
        raise UnwrapError("unsupported_indentation")
    unit = first[len(outer):]
    child_indent = outer + unit
    parent_refs = _by_name(container, "Reference")
    sound_refs = _by_name(sound, "Reference")
    promoted = {name: _promote(data, ref, shift) for name, ref in sound_refs.items()}
    for name in plan.reference_names:
        promoted[name] = parent_refs[name].raw(data)

    # data[:container.start] already holds the leading indentation.
    parts = [_head(data, sound, Name=plan.new_name)]
    for name in SOUND_ORDER:
        node = sound.one(name)
        inherited = container.one(name)
        if name == "ReferenceList":
            if promoted:
                parts.append(child_indent + b"<ReferenceList>")
                parts.extend(child_indent + unit + promoted[key] for key in sorted(promoted))
                parts.append(child_indent + b"</ReferenceList>")
        elif node is not None:
            parts.append(child_indent + _promote(data, node, shift))
        elif inherited is not None:
            parts.append(child_indent + inherited.raw(data))
    parts.append(outer + b"</Sound>")
    return newline.join(parts)


def _identity(element):
    return (element.get("ID") or "").upper()


def _signature(element):
    """Compare complete migrated subtrees, ignoring only formatting between nodes."""
    if element is None:
        return None
    text = element.text
    if len(element) > 0 and not (text or "").strip():
        text = None
    return (element.tag, element.attrib, text, tuple(_signature(child) for child in element))


def verify_candidate(original: bytes, candidate: bytes, plans):
    try:
        before = ET.fromstring(original)
        root = ET.fromstring(candidate)
    except ET.ParseError as error:
        raise UnwrapError(f"candidate_invalid_xml: {error}") from error

    previous = Counter(_identity(e) for e in before.iter() if e.get("ID"))
    current = Counter(_identity(e) for e in root.iter() if e.get("ID"))
    if current - previous:
        raise UnwrapError("duplicate_or_unknown_id_introduced")
    parents = {_identity(e): e for e in before.iter(CONTAINER)}
    sounds = {_identity(e): e for e in root.iter(SOUND)}
    for plan in plans:
        old = parents[plan.container_id.upper()]
        if plan.container_id.upper() in current:
            raise UnwrapError(f"container_survived:{plan.container_name}")
        source = old.find("ChildrenList/Sound")
        sound = sounds.get(plan.sound_id.upper())
        if sound is None or sound.attrib != dict(source.attrib, Name=plan.new_name):
            raise UnwrapError(f"sound_identity_changed:{plan.sound_name}")
        tags = [child.tag for child in sound]
        if tags != [name for name in SOUND_ORDER if name in tags]:
            raise UnwrapError(f"child_order:{plan.sound_name}")
        for name in SOUND_ORDER:
            if name == "ReferenceList":
                continue
            expected = source.find(name)
            if expected is None:
                expected = old.find(name)
            if _signature(expected) != _signature(sound.find(name)):
                raise UnwrapError(f"changed_sound_section:{plan.sound_name}:{name}")
        expected_refs = {r.get("Name"): r for r in source.findall("ReferenceList/Reference")}
        for ref in old.findall("ReferenceList/Reference"):
            if ref.get("Name") in plan.reference_names:
                expected_refs[ref.get("Name")] = ref
        expected = [_signature(expected_refs[name]) for name in sorted(expected_refs)]
        if expected != [_signature(r) for r in sound.findall("ReferenceList/Reference")]:
            raise UnwrapError(f"changed_references:{plan.sound_name}")
    return root


def prepare_work_unit(data: bytes, container_ids, rename: bool):
    """Defer assembly until all references, including same-file references, have been checked."""
    roots = parse_tags(data)
    wanted = {guid.upper() for guid in container_ids}
    newline = b"\r\n" if b"\r\n" in data else b"\n"

    targets = []
    for root in roots:
        for tag in iter_tags(root):
            if tag.name == CONTAINER and tag.attrs.get("ID", "").upper() in wanted:
                targets.append(tag)
    found = {t.attrs.get("ID", "").upper() for t in targets}
    if len(found) != len(targets):
        raise UnwrapError("duplicate_container_id")
    if found != wanted:
        raise UnwrapError(f"missing_containers:{sorted(wanted - found)}")

    edits, plans, skipped = [], [], []
    for container in targets:
        try:
            plan = plan_container(data, container, rename, schema=roots[0].attrs.get("SchemaVersion"))
            sound = container.one("ChildrenList").children[0]
            replacement = build_sound(data, container, sound, plan, newline)
        except UnwrapError as error:
            skipped.append({
                "container_id": container.attrs.get("ID", ""),
                "container_name": container.attrs.get("Name", ""),
                "reason": str(error),
            })
            continue
        edits.append((container.start, container.close_end, replacement))
        plans.append(plan)

    return list(zip(plans, edits)), skipped


def assemble_work_unit(data: bytes, prepared):
    if not prepared:
        return data
    plans, edits = zip(*prepared)

    parts, last = [], 0
    for start, end, replacement in sorted(edits):
        if start < last:
            raise UnwrapError("overlapping_edits")
        parts.extend((data[last:start], replacement))
        last = end
    candidate = b"".join([*parts, data[last:]])
    verify_candidate(data, candidate, plans)
    return candidate


def rewrite_work_unit(data: bytes, container_ids, rename: bool):
    """Return (candidate_bytes, plans, skipped) for one Actor-Mixer Work Unit."""
    prepared, skipped = prepare_work_unit(data, container_ids, rename)
    return assemble_work_unit(data, prepared), [plan for plan, _ in prepared], skipped


def _action_targets(event, lookup):
    children = event.find("ChildrenList")
    for section in children:
        for action in section.find("Action"):
            lists = action.find("ReferenceList")
            targets = [ref for refs in lists for ref in refs.find("Reference")
                       if ref.attrs.get("Name") == "Target"]
            for ref in targets:
                for node in ref.find("ObjectRef"):
                    if node.attrs.get("ID", "").upper() not in lookup:
                        continue
                    if (len(children) != 1 or len(lists) != 1 or len(targets) != 1
                            or len(ref.children) != 1 or node.children):
                        raise UnwrapError("ambiguous_action_target")
                    yield node


def rewrite_events(data: bytes, mapping):
    """Patch only Event/ChildrenList/Action/ReferenceList/Reference[Target]/ObjectRef."""
    roots = parse_tags(data)
    lookup = {old.upper(): (new, name) for old, (new, name) in mapping.items()}
    if len(lookup) != len(mapping):
        raise UnwrapError("duplicate_target_mapping")
    edits = []
    for root in roots:
        for event in iter_tags(root):
            if event.name != "Event":
                continue
            for node in _action_targets(event, lookup):
                new_guid, new_name = lookup[node.attrs["ID"].upper()]
                head = _head(data, node, ID=new_guid, Name=new_name)
                edits.append((node.start, node.open_end, head))
    if not edits:
        return data, 0

    parts, last = [], 0
    for start, end, replacement in sorted(edits):
        if start < last:
            raise UnwrapError("overlapping_event_edits")
        parts.extend((data[last:start], replacement))
        last = end
    candidate = b"".join([*parts, data[last:]])
    try:
        ET.fromstring(candidate)
    except ET.ParseError as error:
        raise UnwrapError(f"events_invalid_xml: {error}") from error
    return candidate, len(edits)
