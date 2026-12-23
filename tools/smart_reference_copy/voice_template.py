"""Instantiate an explicitly chosen SFX voice package from an Artist WAV manifest."""
from copy import deepcopy
from pathlib import PureWindowsPath
import xml.etree.ElementTree as ET

from .package import ACTOR, EVENTS, BANKS, VARIANT_SCHEMAS, canonical_guid, keys, name, one, require
from ..wwu_profiles import actor_type


def _definitions(node, allowed):
    for field in node.iter():
        if any(key.endswith("ID") and key not in {"ID", "ShortID", "WorkUnitID"} for key in field.attrib):
            raise ValueError(f"Unsupported template identity on {field.tag}.")
        if field.tag == "Reference":
            roles = {"Target"} if node.tag == "Event" else {"OutputBus", "Conversion", "Attenuation"}
            require(field.get("Name") in roles and len(field) == 1 and field[0].tag == "ObjectRef",
                    "Unsupported template reference.")
        if field.tag == "ActiveSource" and (node.tag != "Sound" or field.get("Platform") != "Linked"):
            raise ValueError("Template requires a single linked source.")
        if field.get("ID") and field.tag not in allowed | {"ObjectRef", "ActiveSource"}:
            raise ValueError(f"Unsupported template definition: {field.tag}")


def _retarget(ref, obj, parent):
    ref.attrib.update(Name=obj.get("Name"), ID=obj.get("ID"), WorkUnitID=parent["work_unit_id"])


def _owned(batch, node, parent, section):
    row = batch.lookup(node.get("ID"), section, {node.tag})
    require(row["parent"] == parent.get("ID"), f"Unexpected owner of template {node.tag}.")


def _check_sound(batch, sound, owner):
    source = one(sound.findall("ChildrenList/*"), "SFX audio source")
    active = one(sound.findall("ActiveSourceList/*"), "active source")
    modern = int(batch.refs.schema) >= 97
    group = "MediaIDList" if modern else "ConvertedFileIDList"
    require(source.tag == "AudioFileSource" and source.findtext("Language") == "SFX"
            and len(source.findall("Language")) == len(list(sound.iter("ActiveSource"))) == 1
            and active.tag == "ActiveSource" and source.get("ID") == active.get("ID")
            and not any(c.tag not in {"Language", "AudioFile", group} for c in source)
            and len(source.findall("AudioFile")) == 1, "Unsupported audio source or ActiveSource.")
    _owned(batch, sound, owner, ACTOR)
    _owned(batch, source, sound, ACTOR)
    if modern:
        from .clone import _preserve_media
        _preserve_media(batch.refs.project, source, batch.refs.schema)
    _definitions(sound, {"Sound", "AudioFileSource", "MediaID" if modern else "File"})


def _play(batch, actor, folder, by_target, playable, template_event=None):
    candidates = by_target.get(playable.get("ID"), [])
    if template_event:
        wanted = canonical_guid(template_event)
        candidates = [e for e in candidates if e.get("ID") == wanted]
    event = one(candidates, "matching template Event")
    action = one(event.findall("ChildrenList/*"), "template Play action")
    target = one(action.findall("ReferenceList/Reference[@Name='Target']/ObjectRef"), "Play target")
    prop = one(action.findall("PropertyList/Property"), "Play property")
    require(target.get("WorkUnitID") == actor["work_unit_id"] and action.tag == "Action"
            and prop.get("Name") == "ActionType" and prop.get("Value") == "1" and len(prop) == 0,
            "Template requires a direct Play action without modifiers.")
    _owned(batch, event, folder, EVENTS)
    _owned(batch, action, event, EVENTS)
    _definitions(event, {"Event", "Action"})
    return event


def _shape(template):
    """Compare every retained field and reference, ignoring only values regenerated for each recording."""
    node = deepcopy(template)
    if node.tag == "Sound":
        source = node.find("ChildrenList/AudioFileSource")
        source.find("AudioFile").text = ""
        for converted in source.findall("ConvertedFileIDList"):
            source.remove(converted)
        # Starting at schema 97 media identity lives on MediaID instead of
        # the source ShortID. Compare the verified platform layout and every
        # playback setting, but ignore IDs regenerated for each recording.
        for media in source.findall("MediaIDList/MediaID"):
            media.attrib.pop("ID", None)
        fields = (node, source, node.find("ActiveSourceList/ActiveSource"))
    else:
        action = node.find("ChildrenList/Action")
        fields = (node, action, action.find("ReferenceList/Reference[@Name='Target']/ObjectRef"))
    for field in fields[:2]:
        field.attrib.pop("ShortID", None)
    for field in fields:
        for key in ("ID", "Name"):
            field.attrib.pop(key, None)
    node.tail = None
    return ET.canonicalize(ET.tostring(node, encoding="unicode"), strip_text=True)


def _random_template(batch, spec, actor, actor_xml, folder_xml, children, by_target):
    from ..platform_unrandomize.offline import CONTAINER, _default, _simple_children

    guid = canonical_guid(spec["template_container"])
    require(all(x.tag == CONTAINER for x in children), "Expected direct RandomSequenceContainer children.")
    container = one([x for x in children if x.get("ID") == guid], "direct template container")
    _owned(batch, container, actor_xml, ACTOR)
    default = None
    if not container.findall("PropertyList/Property[@Name='RandomOrSequence']"):
        default = _default(batch.refs.project, CONTAINER, "RandomOrSequence", "int16", {"0": 0, "1": 1})
    _simple_children(container, default)
    if int(batch.refs.schema) >= 110:
        # Authoring can otherwise silently reroute the generated container
        # to the Master Audio Bus and resave both parent and nested WWUs.
        one(container.findall("ReferenceList/Reference[@Name='OutputBus']/ObjectRef"),
            "explicit random container OutputBus")
    members = container.find("ChildrenList")
    sound_id = canonical_guid(spec["template_sound"])
    sound = one([s for s in members if s.get("ID") == sound_id], "container template Sound")
    for child in members:
        batch.refs._check()
        _check_sound(batch, child, container)
    require(len({_shape(child) for child in members}) == 1, "Random template Sound settings differ.")
    if spec.get("event_policy", "per_group") == "per_group":
        play = _play(batch, actor, folder_xml, by_target, container, spec.get("template_event"))
    else:
        # A container-level Play is not evidence that individual sounds should
        # be targeted. Every original child needs its own equivalent Play.
        plays = [_play(batch, actor, folder_xml, by_target, child) for child in members]
        require(len({_shape(event) for event in plays}) == 1, "Per-Sound template Events differ.")
        play = plays[0]
    members.clear()
    _definitions(container, {CONTAINER})
    return container, sound, play


def _check_template_bank(batch, spec, bank, folder):
    refs = one(bank.findall("ObjectInclusionList"), "template Bank inclusion list")
    # After an earlier batch, the same Bank also contains the newly created
    # folders. Those links stay in place and must never seed a different Bank.
    same_bank = "reuse_bank" in spec and canonical_guid(spec["reuse_bank"]) == bank.get("ID")
    require(len(refs) == 1 or same_bank, "A multi-folder template Bank can only be reused in place.")
    require(not bank.findall("ObjectExclusionList/*") and not bank.findall("GameSyncExclusionList/*"),
            "Unsupported template Bank exclusions.")
    seen = set()
    for ref in refs:
        require(
            ref.tag == "ObjectRef"
            and len(ref) == 0
            and ref.get("Filter") == "7"
            and ref.get("Origin") == "Manual"
            and set(ref.attrib) <= {"ID", "Name", "WorkUnitID", "Filter", "Origin"},
            "Only manual, unfiltered Event folder inclusions are supported.",
        )
        row = folder if ref.get("ID") == folder["id"] else batch.lookup(ref.get("ID"), EVENTS, {"Folder"})
        require(row["id"] not in seen and ref.get("ID") == row["id"]
                and ref.get("WorkUnitID") == row["work_unit_id"] and ref.get("Name", row["name"]) == row["name"],
                "Duplicate or mismatched template Bank folder inclusion.")
        seen.add(row["id"])
    require(folder["id"] in seen, "Missing template Event folder inclusion.")


def _template(batch, spec):
    actor = batch.lookup(spec["actor"], ACTOR, {actor_type(batch.refs.schema)})
    folder = batch.lookup(spec["event_folder"], EVENTS, {"Folder"})
    bank = batch.lookup(spec["bank"], BANKS, {"SoundBank"})
    actor_xml, folder_xml, bank_xml = [batch.element(r["id"]) for r in (actor, folder, bank)]
    _check_template_bank(batch, spec, bank_xml, folder)
    children = one(actor_xml.findall("ChildrenList"), "actor child list")
    events = one(folder_xml.findall("ChildrenList"), "event child list")
    # Resolve all child Plays in one pass. Never let the last of two
    # matching Events silently win when a folder is ambiguous.
    by_target = {}
    for event in events:
        require(event.tag == "Event", "Template requires direct Event children.")
        for ref in event.findall("ChildrenList/Action/ReferenceList/Reference[@Name='Target']/ObjectRef"):
            by_target.setdefault(ref.get("ID"), []).append(event)
    container = None
    if "template_container" in spec:
        container, sound, event = _random_template(batch, spec, actor, actor_xml, folder_xml, children, by_target)
    else:
        require(all(x.tag == "Sound" for x in children), "Template requires direct Sound children.")
        sound_id = canonical_guid(spec["template_sound"])
        sound = one([x for x in children if x.get("ID") == sound_id], "direct template Sound")
        _check_sound(batch, sound, actor_xml)
        event = _play(batch, actor, folder_xml, by_target, sound, spec.get("template_event"))
    children.clear()
    events.clear()
    _definitions(actor_xml, {actor["type"]})
    _definitions(folder_xml, {"Folder"})
    _definitions(bank_xml, {"SoundBank"})
    return actor, folder, bank, actor_xml, folder_xml, bank_xml, container, sound, event


def _recordings(batch, spec):
    grouped = "template_container" in spec
    policy = spec.get("event_policy", "per_group" if grouped else "per_sound")
    require(policy == "per_sound" or (grouped and policy == "per_group"), "Unsupported event_policy for template.")
    require(isinstance(spec["sounds"], list) and spec["sounds"], "Provide at least one recording.")
    required = {"name", "wav", "group"} if grouped else {"name", "wav"}
    recordings, groups, labels, events = [], {}, set(), {}
    for item in spec["sounds"]:
        batch.refs._check()
        keys(item, required | {"event"}, required)
        label = name(item["name"])
        require(label.casefold() not in labels, f"Duplicate recording name: {label}")
        labels.add(label.casefold())
        group = name(item["group"]) if grouped else None
        target = group if policy == "per_group" else label
        event = name(item.get("event", "Play_" + target))
        require(events.setdefault(event.casefold(), target) == target, f"Duplicate Event name: {event}")
        if grouped:
            original, existing = groups.setdefault(group.casefold(), (group, event))
            require(original == group, "Group names differ only by case.")
            require(policy != "per_group" or existing == event, "Conflicting Event names within a group.")
        recordings.append((label, item["wav"], group, event))
    return recordings


def _instance(batch, spec):
    recordings = _recordings(batch, spec)
    actor, folder, bank, am, ev, sb, container, prototype, play = _template(batch, spec)
    package = name(spec["name"])
    prefix = "voice/" + package + "/"
    dest_am = batch.target(ACTOR, spec.get("actor_parent", actor["parent"]), spec.get("actor_unit"))
    if int(batch.refs.schema) >= 110 and dest_am["type"] != actor["type"]:
        # Authoring can silently route an unparented ActorMixer to the default
        # bus and save the project on open. verify_refs also checks bus identity.
        one(am.findall("ReferenceList/Reference[@Name='OutputBus']/ObjectRef"),
            f"explicit {actor['type']} OutputBus for this destination")
    dest_ev = batch.target(EVENTS, spec.get("event_parent", folder["parent"]), spec.get("event_unit"))

    def assign(obj, label, key):
        guid = batch.allocate(prefix + key)
        obj.attrib.update(ID=guid, Name=label)
        if obj.tag == "AudioFileSource" and int(batch.refs.schema) >= 97:
            # New audio needs a fresh media identity, independent of the template.
            obj.remove(one(obj.findall("MediaIDList"), "template media list"))
            media_id = batch.short(guid)
            ET.SubElement(ET.SubElement(obj, "MediaIDList"), "MediaID", ID=media_id)
            batch.media_ids[guid] = {"generic": media_id}
        elif "ShortID" in obj.attrib or obj.tag in (
                "Sound", "AudioFileSource", actor["type"], "Action", "Folder", "RandomSequenceContainer"):
            obj.set("ShortID", batch.short(guid))

    assign(am, package, "actor")
    assign(ev, package, "folder")

    def append(parent, node, unit):
        parent.find("ChildrenList").append(node)
        batch.expected[node.get("ID")] = (parent.get("ID"), unit["work_unit_id"])

    def make_event(label, target, key):
        event = deepcopy(play)
        assign(event, label, "event/" + key)
        action = event.find("ChildrenList/Action")
        assign(action, "", "action/" + key)
        batch.expected[action.get("ID")] = (event.get("ID"), dest_ev["work_unit_id"])
        _retarget(action.find("ReferenceList/Reference[@Name='Target']/ObjectRef"), target, dest_am)
        append(ev, event, dest_ev)

    if "reuse_bank" not in spec:
        dest_sb = batch.target(BANKS, spec.get("bank_parent", bank["parent"]), spec.get("bank_unit"))
        assign(sb, package, "bank")
        target = spec["target_dir"]
        require(isinstance(target, str) and PureWindowsPath(target).parts and not PureWindowsPath(target).anchor
                and all(name(part) for part in PureWindowsPath(target).parts), "Invalid Bank target_dir.")
        comment = sb.find("Comment")
        if comment is None:
            comment = ET.Element("Comment")
            sb.insert(0, comment)
        require(len(sb.findall("Comment")) == 1 and len(comment) == 0, "Unsupported Bank comment.")
        comment.text = f'targetdir="{PureWindowsPath(target)}"'
        _retarget(sb.find("ObjectInclusionList/ObjectRef"), ev, dest_ev)

    groups = {}
    per_group = container is not None and spec.get("event_policy", "per_group") == "per_group"
    for label, wav, group, event_name in recordings:
        batch.refs._check()
        batch.new_audio(wav, label)
        if group is not None and group not in groups:
            owner = deepcopy(container)
            assign(owner, group, "container/" + group)
            append(am, owner, dest_am)
            groups[group] = owner
            if per_group:
                make_event(event_name, owner, group)
        snd = deepcopy(prototype)
        assign(snd, label, "sound/" + label)
        audio = snd.find("ChildrenList/AudioFileSource")
        assign(audio, label, "source/" + label)
        batch.expected[audio.get("ID")] = (snd.get("ID"), dest_am["work_unit_id"])
        for converted in audio.findall("ConvertedFileIDList"):
            audio.remove(converted)
        audio.find("AudioFile").text = label + ".wav"
        snd.find("ActiveSourceList/ActiveSource").attrib.update(Name=label, ID=audio.get("ID"))
        append(groups.get(group, am), snd, dest_am)
        if not per_group:
            make_event(event_name, snd, label)

    batch.append(dest_am, am)
    batch.append(dest_ev, ev)
    if "reuse_bank" in spec:
        batch.include_folder(spec["reuse_bank"], ev, dest_ev)
    else:
        batch.append(dest_sb, sb)


def instantiate(batch, ids, manifest):
    keys(manifest, {"packages"}, {"packages"})
    specs = manifest["packages"]
    require(isinstance(specs, list) and specs, "Expected a nonempty packages list.")
    required = {"name", "actor", "template_sound", "event_folder", "bank", "sounds"}
    optional = {f"{role}_{key}" for role in ("actor", "event", "bank") for key in ("parent", "unit")}
    optional.update({"template_container", "template_event", "event_policy", "reuse_bank", "target_dir"})
    for spec in specs:
        keys(spec, required | optional, required)
        require(all(isinstance(spec[k], str) for k in set(spec) - {"sounds"}), "Invalid package parameters.")
        if "template_container" in spec or "reuse_bank" in spec:
            require(batch.refs.schema in VARIANT_SCHEMAS, f"Unverified recording schema {batch.refs.schema}.")
        if "reuse_bank" in spec:
            require(not (set(spec) & {"target_dir", "bank_parent", "bank_unit"}),
                    "Bank reuse cannot change its target_dir, parent or Work Unit.")
            canonical_guid(spec["reuse_bank"])
        else:
            require("target_dir" in spec, "Provide target_dir for a new Bank.")
    require({canonical_guid(s["actor"]) for s in specs} == set(ids),
            "Template Actor GUIDs must match target.ids exactly.")
    for spec in specs:
        _instance(batch, spec)
