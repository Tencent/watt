"""Read explicitly requested Sounds from saved Work Units."""
import hashlib
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path, PureWindowsPath

from ..wwu_profiles import folder_name, project_schema
from ..wwu_index import ACTOR as ACTOR_FOLDER, Unit, open_index, use_index, work_unit_root
from .planning import EvidenceError, SoundFact, STREAMING, ZERO_LATENCY, longest_source


XML_NAMES = {STREAMING: STREAMING, ZERO_LATENCY: "IsZeroLantency"}


def relative_path(root, name):
    path = PureWindowsPath(name)
    if not path.parts or path.anchor or ".." in path.parts or any(":" in part for part in path.parts):
        raise EvidenceError(f"unsupported_relative_path: {name}")
    result = root.joinpath(*path.parts).resolve()
    if not result.is_relative_to(root):
        raise EvidenceError(f"path_outside_project: {name}")
    return result


def read_xml(path, digests):
    try:
        with path.open("rb") as stream:
            data = stream.read()
        digests[path] = hashlib.sha256(data).hexdigest()
        return ET.fromstring(data)
    except (ET.ParseError, OSError) as error:
        raise ValueError(f"Cannot read {path}: {error}") from error


def wav_digest(path):
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    return digest.hexdigest()


def wire_name(logical_name, schema):
    # Wwise corrected the XML spelling together with the WAAPI key in 2022.1.
    if logical_name == ZERO_LATENCY and int(schema) >= 110:
        return ZERO_LATENCY
    return XML_NAMES[logical_name]


def read_bool(owner, logical_name, schema="80"):
    """None means absent. An unrecognized local value must never use the default."""
    if len(owner.findall("PropertyList")) > 1:
        raise EvidenceError("ambiguous_property_list")
    xml_name = wire_name(logical_name, schema)
    if logical_name == ZERO_LATENCY:
        other = ZERO_LATENCY if xml_name != ZERO_LATENCY else XML_NAMES[ZERO_LATENCY]
        if owner.find(f"PropertyList/Property[@Name='{other}']") is not None:
            raise EvidenceError(f"unexpected_property_spelling: {logical_name}")
    nodes = owner.findall(f"PropertyList/Property[@Name='{xml_name}']")
    if not nodes:
        return None
    if len(nodes) != 1:
        raise EvidenceError(f"ambiguous_property: {logical_name}")
    node = nodes[0]
    if node.get("Type") != "bool":
        raise EvidenceError(f"unsupported_property_type: {logical_name}")
    values = node.findall("ValueList/Value")
    if any("Platform" in value.attrib for value in values):
        raise EvidenceError(f"platform_specific_property: {logical_name}")
    if (set(node.attrib) != {"Name", "Type"} or len(node) != 1 or len(values) != 1
            or len(node[0]) != 1 or node[0].attrib or values[0].attrib or len(values[0]) > 0):
        raise EvidenceError(f"unsupported_property_value: {logical_name}")
    text = values[0].text
    if text not in ("True", "False"):
        raise EvidenceError(f"unsupported_property_value: {logical_name}")
    return text == "True"


def source_path(source, originals, languages):
    language = source.findtext("Language")
    audio_file = source.findtext("AudioFile")
    if len(source.findall("Language")) != 1 or not language or language not in languages:
        raise EvidenceError(f"unknown_source_language: {language}")
    if len(source.findall("AudioFile")) != 1 or not audio_file:
        raise EvidenceError("source_path_missing")
    if language == "SFX":
        folder = relative_path(originals, "SFX")
    elif language in ("External", "Mixed") or PureWindowsPath(language).parts != (language,):
        raise EvidenceError(f"unsupported_source_language: {language}")
    else:
        folder = relative_path(relative_path(originals, "Voices"), language)
    return relative_path(folder, audio_file)


def source_paths(sound, originals, languages):
    children = sound.find("ChildrenList")
    if children is None:
        return
    if children.find("SourcePlugin") is not None:
        raise EvidenceError("plugin_source")
    for source in children.findall("AudioFileSource"):
        yield source_path(source, originals, languages)


def index_folder(folder, project_root, targets, units, references, matches, cancelled, digests, schema):
    for file in sorted(folder.glob("*.wwu")):
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        if not file.resolve().is_relative_to(project_root):
            raise ValueError(f"Work Unit is outside the project: {file}")
        root = read_xml(file, digests)
        unit = work_unit_root(root, ACTOR_FOLDER, schema, file)
        unit_id = unit.get("ID", "").upper()
        if not unit_id or root.get("ID", "").upper() != unit_id or unit_id in units:
            raise ValueError(f"Missing, inconsistent or duplicate Work Unit ID in {file}")
        units[unit_id] = Unit(unit.get("PersistMode", ""), unit.get("Name", ""), file,
                              unit.get("OwnerID", "").upper(), root.get("RootDocumentID", "").upper())
        # Only ChildrenList defines the Authoring hierarchy. ObjectRef/ActiveSource entries are references.
        stack = [(unit, "", "")]
        while stack:
            node, suffix, parent_id = stack.pop()
            guid = node.get("ID", "").upper()
            if node.get("PersistMode") == "Reference" and node.tag == "WorkUnit":
                references[guid].append((unit_id, suffix, parent_id))
                continue
            if guid in targets:
                matches[guid].append((unit_id, suffix, node))
            stack.extend((child, suffix + "\\" + child.get("Name", ""), guid)
                         for child in node.findall("ChildrenList/*"))


def resolve_unit(unit_id, root, units, references, seen, dependencies):
    if unit_id in seen:
        raise EvidenceError("cyclic_work_unit_reference")
    unit = units[unit_id]
    dependencies.add(unit.file)
    dependencies.update(units[owner_unit].file for owner_unit, _, _ in references.get(unit_id, []))
    if unit.mode == "Standalone":
        if references.get(unit_id):
            raise EvidenceError("ambiguous_work_unit_reference")
        physical = unit.file.parent.relative_to(root)
        return "\\" + "\\".join((*physical.parts, unit.name)), unit_id
    refs = references.get(unit_id, [])
    if unit.mode != "Nested" or len(refs) != 1:
        raise EvidenceError("unresolved_work_unit_reference")
    parent_id, suffix, owner = refs[0]
    if owner != unit.owner_id or suffix.rsplit("\\", 1)[-1] != unit.name:
        raise EvidenceError("inconsistent_work_unit_reference")
    parent_path, root_id = resolve_unit(parent_id, root, units, references, seen | {unit_id}, dependencies)
    if unit.root_id != root_id:
        raise EvidenceError("inconsistent_root_work_unit")
    return parent_path + suffix, root_id


def project_sources(project_path, project):
    settings = project.findall("MiscSettings/MiscSettingEntry[@Name='Originals']")
    if len(settings) > 1:
        raise ValueError("Ambiguous Originals setting in the project.")
    originals = relative_path(
        Path(project_path).resolve().parent, (settings[0].text or "") if settings else "Originals"
    )
    return originals, {entry.get("Name") for entry in project.findall("LanguageList/Language")}


def _full_lookup(path, targets, cancelled, digests):
    """Independent scan used for write authorization and post-commit verification."""
    root = read_xml(path, digests)
    project = root.find("ProjectInfo/Project")
    schema = project_schema(root)
    folders = set()
    for entry in project.findall("PhysicalFolderList/PhysicalFolder"):
        physical = PureWindowsPath(entry.get("Path", ""))
        if physical.parts and physical.parts[0].casefold() == folder_name(ACTOR_FOLDER, schema).casefold():
            folder = relative_path(path.parent, str(physical))
            if not folder.is_dir():
                raise ValueError(f"Actor-Mixer physical folder is missing: {folder}")
            folders.add(folder)
    if not folders:
        raise ValueError("No Actor-Mixer physical folders declared in the project.")
    matches, references, units = defaultdict(list), defaultdict(list), {}
    for folder in sorted(folders):
        index_folder(folder, path.parent, targets, units, references, matches, cancelled, digests, schema)
    return project, units, references, matches, schema


def read_object_nodes(project_file, ids, cancelled, *, object_type, inputs=None, index=None):
    """Resolve saved Actor-Mixer definitions by GUID, retaining a row for each skip."""
    path = Path(project_file).resolve()
    targets = set(ids)
    if not use_index():
        digests = {}
        project, units, references, matches, schema = _full_lookup(path, targets, cancelled, digests)
    elif index is None:
        with open_index(path, [ACTOR_FOLDER], cancelled) as shared:
            return read_object_nodes(path, targets, cancelled, object_type=object_type, inputs=inputs, index=shared)
    else:
        if index.path != path:
            raise ValueError("WWU index belongs to another project.")
        project, schema = index.project, index.schema
        digests = {path: index.project_hash, **index.digests()}
        units, references = index.units[ACTOR_FOLDER], index.links[ACTOR_FOLDER]
        matches = index.matches(ACTOR_FOLDER, targets)
    rows = resolve_nodes(path, targets, cancelled, object_type, units, references, matches, digests, inputs, schema)
    return project, rows


def resolve_nodes(path, targets, cancelled, object_type, units, references, matches, digests, inputs, schema):
    """Apply the same GUID, type and nested-owner checks to a shared batch lookup."""
    dependencies = {path}
    rows = []
    for guid in sorted(targets):
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        fact = SoundFact({"id": guid, "name": guid}, schema=schema)
        try:
            if not matches[guid]:
                raise EvidenceError("object_not_found")
            dependencies.update(units[unit_id].file for unit_id, _, _ in matches[guid])
            if len(matches[guid]) != 1:
                raise EvidenceError("duplicate_object_definition")
            unit_id, suffix, node = matches[guid][0]
            fact.work_unit = str(units[unit_id].file)
            unit_path, _ = resolve_unit(unit_id, path.parent, units, references, set(), dependencies)
            fact.obj.update(name=node.get("Name", ""), path=unit_path + suffix, type=node.tag)
            if node.tag != object_type:
                raise EvidenceError(f"explicit_{object_type.lower()}_guid_required")
        except EvidenceError as error:
            fact.reason = str(error)
            node = None
        rows.append((fact, node))
    if inputs is not None:
        inputs.update({str(p): digests[p] for p in dependencies})
    return rows


def read_sound_nodes(project_file, ids, cancelled, *, inputs=None, index=None):
    return read_object_nodes(project_file, ids, cancelled, object_type="Sound", inputs=inputs, index=index)


def read_wwu_facts(project_file, ids, check_zerolatency, cancelled, *, inputs=None, index=None):
    project, rows = read_sound_nodes(project_file, ids, cancelled, inputs=inputs, index=index)
    return streaming_facts(project_file, project, rows, check_zerolatency, cancelled, inputs=inputs)


def streaming_facts(project_file, project, rows, check_zerolatency, cancelled, *, inputs=None):
    """Populate streaming evidence on a batch of already resolved Sound rows."""
    originals, languages = project_sources(project_file, project)
    shared_sound = project.findall("SharedValues/SharedPropertyList[@ClassName='Sound']")
    required = (STREAMING, ZERO_LATENCY) if check_zerolatency else (STREAMING,)
    for fact, node in rows:
        if cancelled():
            raise InterruptedError("Operation cancelled.")
        if node is None:
            continue
        try:
            for name in required:
                try:
                    value = read_bool(node, name, fact.schema)
                    if value is None and len(shared_sound) == 1:
                        value = read_bool(shared_sound[0], name, fact.schema)
                    fact.properties[name] = value
                except EvidenceError as error:
                    fact.reason = str(error)
            sources = list(source_paths(node, originals, languages))
            if inputs is not None:
                for source in sources:
                    key = str(source)
                    if key not in inputs:
                        inputs[key] = wav_digest(source)
            if inputs is not None and any(inputs[str(s)] == "unreadable" for s in sources):
                raise EvidenceError("source_fingerprint_unreadable")
            fact.duration = longest_source(sources)
        except EvidenceError as error:
            fact.reason = str(error)
    return [fact for fact, node in rows]
