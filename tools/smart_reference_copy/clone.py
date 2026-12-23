"""Copy explicit SFX, Event and Bank subtrees with shared Originals."""
from collections import Counter
from xml.etree import ElementTree as ET

from ..bank_media import _effective_media
from ..check_streaming.wwu import source_path
from .offline import PARENTS
from .package import ACTOR, EVENTS, BANKS, PLAYABLE, canonical_guid, checked_ids, name, one, require


_ROLES = {ACTOR: "actor", EVENTS: "event", BANKS: "bank"}
_TYPES = {
    ACTOR: PLAYABLE | {"Folder"},
    EVENTS: {"Folder", "Event"},
    BANKS: {"SoundBank"},
}
_INNER = {"AudioFileSource", "Action", "Curve", "RTPC", "Modifier", "Attenuation"}
_LINKS = {"ObjectRef", "ItemRef", "ActiveSource"}


def _preserve_media(project, source, schema):
    """An omitted platform File uses the OLD source ShortID, not our newly allocated ID."""
    platforms = [p.get("Name") for p in project.findall("Platforms/Platform")]
    require(all(platforms) and len({p.casefold() for p in platforms}) == len(platforms),
            "Invalid project platform list.")
    platforms = platforms or ["Linked"]
    modern = int(schema) >= 97
    group, kind = ("MediaIDList", "MediaID") if modern else ("ConvertedFileIDList", "File")
    rows = source.findall(f"{group}/{kind}")
    require(all(set(r.attrib) in ({"ID"}, {"Platform", "ID"}) and
                ("Platform" not in r.attrib or r.get("Platform") in platforms) for r in rows),
            "Unknown conversion platform or field.")
    require(len(source.findall(f"{group}/*")) == len(rows), "Unknown converted file entry.")
    resolved = {p: str(_effective_media(source, p, schema)[0]) for p in platforms}
    if modern:
        require("ShortID" not in source.attrib, "Unexpected ShortID on a modern audio source.")
        return resolved
    for old in source.findall("ConvertedFileIDList"):
        source.remove(old)
    listing = ET.SubElement(source, "ConvertedFileIDList")
    if len(set(resolved.values())) == 1:
        ET.SubElement(listing, "File", ID=next(iter(resolved.values())))
    else:
        for platform, value in resolved.items():
            ET.SubElement(listing, "File", Platform=platform, ID=value)
    return resolved


def _branches(batch, section, ids, cfg):
    roots = []
    for key in ids:
        if section == EVENTS and batch.lookup(key, section, _TYPES[section] | {"WorkUnit"})["type"] == "WorkUnit":
            children = batch.refs.children([key])
            require(children, f"Empty Event Work Unit: {key}")
            roots.extend(row["id"] for row in children)
        else:
            roots.append(key)
    destination = cfg.get(PARENTS[section])
    dest_id = one(batch.refs.by_paths(destination), destination)["id"] if destination else None
    unit = cfg.get(_ROLES[section] + "_unit")
    dests = {}
    for key in sorted(roots):
        source = batch.lookup(key, section, _TYPES[section])
        parent = dest_id or source["parent"]
        if parent not in dests:
            require(not (dests and unit), "A new Work Unit requires one explicit parent.")
            dests[parent] = batch.target(section, parent, unit)
        yield source, dests[parent], batch.element(key)


def _validate(node, section):
    media = set(node.iterfind(".//AudioFileSource/MediaIDList/MediaID"))
    playlist = set()
    for owner in node.iter("RandomSequenceContainer"):
        children = {x.get("ID") for x in owner.findall("ChildrenList/*") if x.tag in PLAYABLE}
        for item in owner.findall("Playlist/ItemRef"):
            require(item.get("ID") in children, "Playlist references an object outside its own children.")
            playlist.add(item)
    for element in node.iter():
        if element.tag == "ItemRef":
            require(element in playlist, "Unverified playlist item.")
        if element.tag == "WorkUnit" or any(key.endswith("ID") and key not in ("ID", "ShortID", "WorkUnitID")
                                            for key in element.attrib):
            raise ValueError(f"Unsupported nested link or ID on {element.tag}.")
        if element.tag == "Reference":
            allowed = {"Target"} if section == EVENTS else {"OutputBus", "Conversion", "Attenuation", "ControlInput"}
            require(element.get("Name") in allowed, "Unsupported reference role.")
        if element.tag == "Action":
            action = one(element.findall("PropertyList/Property[@Name='ActionType']"), "action type")
            require(action.get("Value") in {"1", "2", "12"} and all(
                p.get("Name") in {"ActionType", "Scope", "FadeTime", "Volume", "Delay"}
                for p in element.findall("PropertyList/Property")), "Unsupported Action type or modifier.")
            one(element.findall("ReferenceList/Reference[@Name='Target']/ObjectRef"), "Action Target")
        if element.tag == "Sound":
            children = element.findall("ChildrenList/*")
            active = element.findall("ActiveSourceList/*")
            require(children and len(active) == 1 and active[0].get("Platform") == "Linked"
                    and all(c.tag == "AudioFileSource" and c.findtext("Language") == "SFX"
                                                for c in children)
                    and all(a.tag == "ActiveSource" and a.get("ID") in {c.get("ID") for c in children}
                            for a in active), "Only SFX Sounds with a verified active source can be cloned.")
        if element.tag == "SoundBank":
            includes = element.findall("ObjectInclusionList/*")
            require(includes and all(e.tag == "ObjectRef" and e.get("Filter") == "7" and e.get("Origin") == "Manual"
                                     for e in includes) and not element.findall("ObjectExclusionList/*")
                    and not element.findall("GameSyncExclusionList/*"), "Unsupported Bank inclusion or exclusion.")
        if element.tag == "MediaID":
            require(element in media, "Unexpected media identity outside an AudioFileSource.")
        if element.tag in ("File", "MediaID"):
            require(element.get("ID", "").isdecimal(), "Invalid converted file ID.")
        elif element.tag in _TYPES[section] | _INNER:
            require(bool(element.get("ID")), f"Missing {element.tag} definition ID.")
        elif element.tag not in _LINKS and element.get("ID"):
            raise ValueError(f"Unsupported clone definition: {element.tag}")


def clone(batch, ids, cfg):
    selections = {ACTOR: ids, EVENTS: checked_ids(cfg["event_scope_ids"]), BANKS: checked_ids(cfg["bank_scope_ids"])}
    branches = [branch for section, roots in selections.items() for branch in _branches(batch, section, roots, cfg)]
    mapping = {}
    definitions = []
    for source, dest, node in branches:
        section = source["hierarchy"]
        _validate(node, section)
        for child in node.iter():
            if "ID" not in child.attrib or child.tag in _LINKS | {"File", "MediaID"}:
                continue
            old = canonical_guid(child.get("ID"))
            require(old not in mapping, f"Overlapping roots or duplicated definition: {old}")
            original = child.get("Name", "")
            label = original.replace(cfg["search"], cfg["replace"])
            if original != label:
                name(label)
            elif child is node:
                raise ValueError(f"Search does not rename root {original}.")
            key = batch.allocate("clone/" + dest["id"] + "/" + old + "/" + cfg["replace"] + "/" + label)
            mapping[old] = (key, label, source["work_unit_id"], dest["work_unit_id"], section, child.tag)
            child.set("ID", key)
            if "Name" in child.attrib:
                child.set("Name", label)
            if child.tag in _TYPES[section] | {"Action", "AudioFileSource"}:
                definitions.append(old)
            if child.tag == "AudioFileSource":
                batch.media_ids[key] = _preserve_media(batch.refs.project, child, batch.refs.schema)
                path = source_path(child, batch.refs.originals, batch.refs.languages)
                if str(path) not in batch.shared_media:
                    batch.file_input(path)
                    batch.shared_media.add(str(path))
            if "ShortID" in child.attrib:
                child.set("ShortID", batch.short(key))
    issues = batch.refs.issues(definitions)
    require(not issues, f"Unverified source references: {issues[:2]}")
    require(any(data[-1] == "Sound" for data in mapping.values()), "Select at least one Sound.")
    for source, dest, node in branches:
        require(dest["id"] not in mapping, "Cannot insert a clone into its source subtree.")
        for obj in node.iter():
            if obj.tag == "ChildrenList":
                names = Counter(c.get("Name", "").casefold() for c in obj if c.get("Name"))
                require(all(count == 1 for count in names.values()), "Rename causes duplicate siblings.")
            if obj.tag not in _LINKS:
                continue
            target = canonical_guid(obj.get("ID", ""))
            section = source["hierarchy"]
            if target not in mapping:
                require(section == ACTOR and obj.tag == "ObjectRef", f"Target outside explicit scope: {target}")
                continue
            new, label, old_unit, new_unit, target_section, kind = mapping[target]
            require(target_section == (EVENTS if section == BANKS else ACTOR),
                    f"Invalid reference across sections: {target}")
            if obj.tag == "ObjectRef":
                require(obj.get("WorkUnitID") == old_unit, f"Mismatched Work Unit: {target}")
                obj.set("WorkUnitID", new_unit)
            elif obj.tag == "ActiveSource":
                require(kind == "AudioFileSource", "Invalid active source.")
            obj.attrib.update(ID=new, Name=label)
        batch.append(dest, node)
    batch.mapping = {old: data[0] for old, data in mapping.items()}
