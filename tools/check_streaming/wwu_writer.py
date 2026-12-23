"""Patch verified Sound properties at byte offsets supplied by the XML parser."""
from io import BytesIO
import re
from collections import defaultdict
from dataclasses import dataclass, field
from xml.parsers import expat
import xml.etree.ElementTree as ET

from .wwu import read_bool, wire_name


OPEN_TAG = re.compile(rb"""<(?:[^>"']|"[^"]*"|'[^']*')*>""")


@dataclass
class Tag:
    name: str
    attrs: dict
    start: int
    open_end: int
    self_closing: bool
    close_start: int = 0
    children: list = field(default_factory=list)


def locate_sounds(data, requested):
    return locate_definitions(data, {guid: "Sound" for guid in requested})


def locate_definitions(data, requested):
    """Find lexical spans for selected hierarchy definitions. Never match a WorkUnit link."""
    parser = expat.ParserCreate()
    stack, matches = [], {}

    def start(name, attrs):
        start = parser.CurrentByteIndex
        match = OPEN_TAG.match(data, start)
        if match is None:
            raise ValueError("Unsupported WWU encoding (UTF-8 required).")
        tag = Tag(name, attrs, start, match.end(), data[match.end()-2:match.end()] == b"/>")
        if stack:
            stack[-1].children.append(tag)
        stack.append(tag)
        guid = attrs.get("ID", "").upper()
        if (requested.get(guid) == name and len(stack) >= 2
                and ((name == "WorkUnit" and len(stack) == 3 and attrs.get("PersistMode") != "Reference")
                     or (name != "WorkUnit" and stack[-2].name == "ChildrenList"))):
            if guid in matches:
                raise ValueError(f"Duplicate {name} definition: {guid}")
            matches[guid] = tag

    def end(_name):
        tag = stack.pop()
        tag.close_start = tag.open_end - 2 if tag.self_closing else parser.CurrentByteIndex

    def declaration(_version, encoding, _standalone):
        if encoding and encoding.lower() not in ("utf-8", "utf8"):
            raise ValueError(f"Unsupported WWU encoding: {encoding}")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.XmlDeclHandler = declaration
    try:
        # The author's WWUs use UTF-8. Do not introduce a different text encoding.
        data.decode("utf-8-sig")
        parser.Parse(data, True)
    except (UnicodeError, expat.ExpatError) as error:
        raise ValueError(f"Invalid UTF-8 Work Unit: {error}") from error
    if set(matches) != set(requested):
        raise ValueError("Planned Sound GUIDs are missing from the Work Unit.")
    return matches


def indentation(data, pos):
    prefix = data[data.rfind(b"\n", 0, pos) + 1:pos]
    return prefix if not prefix.strip(b" \t") else None


def property_lines(names):
    lines = []
    for name in names:
        lines.extend([(0, f'<Property Name="{name}" Type="bool">'.encode("ascii")),
                      (1, b"<ValueList>"), (2, b"<Value>True</Value>"),
                      (1, b"</ValueList>"), (0, b"</Property>")])
    return lines


def insertion(data, parent, before, lines, step, newline):
    """Insert sibling XML while preserving all existing indentation and comments."""
    where = before.start if before else parent.close_start
    anchor_indent = indentation(data, where)
    parent_indent = indentation(data, parent.start)
    if parent.self_closing:
        # Expand an empty PropertyList in place, retaining its original opening bytes.
        content_indent = (parent_indent or b"") + step
        sep = newline if parent_indent is not None else b""
        body = b"".join(sep + (content_indent + depth * step if sep else b"") + text for depth, text in lines)
        replacement = b">" + body + sep + (parent_indent or b"") + b"</" + parent.name.encode() + b">"
        return where, parent.open_end, replacement
    if anchor_indent is None:
        return where, where, b"".join(text for depth, text in lines)
    content_indent = anchor_indent if before else anchor_indent + step
    first = b"" if before else step
    body = (newline + content_indent).join(step * depth + text for depth, text in lines)
    return where, where, first + body + newline + anchor_indent


def patch_work_unit(data, changes_by_guid):
    _, document = next(ET.iterparse(BytesIO(data), events=("start",)))
    schema = document.get("SchemaVersion", "80")
    sounds = locate_sounds(data, changes_by_guid)
    edits = []
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    for guid, logical_names in changes_by_guid.items():
        sound = sounds[guid]
        props = [child for child in sound.children if child.name == "PropertyList"]
        if len(props) > 1:
            raise ValueError(f"Ambiguous PropertyList for {guid}")
        sound_indent = indentation(data, sound.start) or b""
        child_indent = next((indentation(data, child.start) for child in sound.children
                             if indentation(data, child.start) is not None), None)
        step = child_indent[len(sound_indent):] if child_indent and child_indent.startswith(sound_indent) else b"\t"
        names = sorted(wire_name(name, schema) for name in logical_names)
        if not props:
            before = next((child for child in sound.children if child.name != "Comment"), None)
            lines = [(0, b"<PropertyList>"), *((depth + 1, text) for depth, text in property_lines(names)),
                     (0, b"</PropertyList>")]
            edits.append(insertion(data, sound, before, lines, step, newline))
            continue
        prop_list = props[0]
        properties = [child for child in prop_list.children if child.name == "Property"]
        additions = defaultdict(list)
        for name in names:
            existing = [child for child in properties if child.attrs.get("Name") == name]
            if existing:
                node = existing[0]
                if (len(existing) != 1 or node.attrs != {"Name": name, "Type": "bool"} or len(node.children) != 1
                        or node.children[0].name != "ValueList" or node.children[0].attrs
                        or len(node.children[0].children) != 1):
                    raise ValueError(f"Unrecognized property representation: {guid} {name}")
                value = node.children[0].children[0]
                if (value.name != "Value" or value.attrs or value.children
                        or data[value.open_end:value.close_start] != b"False"):
                    raise ValueError(f"Expected explicit global False: {guid} {name}")
                edits.append((value.open_end, value.close_start, b"True"))
            else:
                index = next((i for i, child in enumerate(properties) if child.attrs.get("Name", "") > name), None)
                additions[index].append(name)
        for index, missing in additions.items():
            before = properties[index] if index is not None else None
            edits.append(insertion(data, prop_list, before, property_lines(missing), step, newline))
    parts, last = [], 0
    for start, end, replacement in sorted(edits):
        if start < last:
            raise ValueError("Overlapping Work Unit edits.")
        parts.extend((data[last:start], replacement))
        last = end
    candidate = b"".join([*parts, data[last:]])
    # Validate candidates independently with the reader's rules before preparing any file replacement.
    parsed = ET.fromstring(candidate)
    verified = set()
    for sound in parsed.iter("Sound"):
        guid = sound.get("ID", "").upper()
        if guid in changes_by_guid:
            if guid in verified or any(read_bool(sound, name, schema) is not True for name in changes_by_guid[guid]):
                raise ValueError(f"Candidate verification failed for {guid}")
            verified.add(guid)
    if verified != set(changes_by_guid):
        raise ValueError("Planned Sound missing from candidate.")
    return candidate
