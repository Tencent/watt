"""Wwise 2017 Sound Notes. Preserve bytes outside the direct Comment element."""
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from ..check_streaming import wwu, wwu_apply
from ..check_streaming.wwu_writer import insertion, locate_sounds


def _comment(sound):
    nodes = sound.findall("Comment")
    if not nodes:
        return ""
    if len(nodes) != 1 or nodes[0].attrib or len(nodes[0]) > 0:
        raise ValueError(f"Unsupported Sound Comment structure: {sound.get('ID')}")
    return nodes[0].text or ""


def _encode(text):
    data = b"<Comment>" + escape(text).encode("utf-8") + b"</Comment>"
    try:
        if ET.fromstring(data).text != text:
            raise ValueError("WWU Notes would change during XML parsing. Use LF for line breaks.")
    except ET.ParseError as exc:
        raise ValueError("Invalid character in WWU Notes.") from exc
    return data


def snapshot(tool_id, project, ids, options, cancelled):
    inputs, coverage, changes = {}, [], []
    content = options["content"]
    _encode(content)
    _, nodes = wwu.read_sound_nodes(project, ids, cancelled, inputs=inputs)
    for fact, node in nodes:
        guid = fact.obj["id"]
        if fact.reason or node is None:
            raise ValueError(f"Cannot verify the requested Sound {guid}: {fact.reason}")
        old = _comment(node)
        target = old if content in old else content + old if options["is_prefix"] else old + content
        coverage.append(dict(guid=guid, name=fact.obj.get("name", ""), path=fact.obj.get("path", ""),
                             work_unit=fact.work_unit, properties={"Notes": old}, reason="",
                             status="correct" if old == target else "needs_fix"))
        if old != target:
            changes.append(dict(guid=guid, property="Notes", scope="global", old_value=old, target_value=target))
    plan = dict(backend="wwu", tool=tool_id, scope="global", project_file=str(project),
                options=options, changes=changes, coverage=coverage)
    return wwu_apply.bind_plan("add_note-wwu-1", [], plan, inputs, ids)


def patch_notes(data, requested):
    sounds = locate_sounds(data, requested)
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    edits = []
    for guid, changes in requested.items():
        if len(changes) != 1 or changes[0]["property"] != "Notes":
            raise ValueError("Invalid Notes patch.")
        change = changes[0]
        sound = sounds[guid]
        comments = [node for node in sound.children if node.name == "Comment"]
        if len(comments) > 1:
            raise ValueError(f"Duplicate Comment: {guid}")
        replacement = _encode(change["target_value"])
        if comments:
            node = comments[0]
            end = node.open_end if node.self_closing else data.index(b">", node.close_start) + 1
            original = data[node.start:end]
            if node.attrs or node.children or b"<!" in original or b"<?" in original:
                raise ValueError(f"Complex Comment cannot be replaced: {guid}")
            if (ET.fromstring(original).text or "") != change["old_value"]:
                raise ValueError(f"Comment differs from the approved Notes: {guid}")
            edits.append((node.start, end, replacement))
        else:
            if change["old_value"]:
                raise ValueError(f"Missing original Comment: {guid}")
            before = sound.children[0] if sound.children else None
            edits.append(insertion(data, sound, before, [(0, replacement)], b"\t", newline))
    chunks, last = [], 0
    for start, end, replacement in sorted(edits):
        if last > start:
            raise ValueError("Overlapping Sound Notes edits.")
        chunks.extend([data[last:start], replacement])
        last = end
    candidate = b"".join([*chunks, data[last:]])
    verified = set()
    for node in ET.fromstring(candidate).iter("Sound"):
        guid = node.get("ID", "").upper()
        if guid in requested:
            if guid in verified or _comment(node) != requested[guid][0]["target_value"]:
                raise ValueError(f"Candidate Notes differ from approved plan: {guid}")
            verified.add(guid)
    if verified != set(requested):
        raise ValueError("Missing Sound in WWU Notes candidate.")
    return candidate
