"""Verified project headers and saved hierarchy names."""
from pathlib import PureWindowsPath
import re

# Exact Authoring builds verified on migrated test projects. Schema alone is insufficient.
VERIFIED_BUILDS = {
    ("v2018.1.11", "6987"): "89",
    ("v2019.1.11", "7296"): "94",
    ("v2019.2.15", "7667"): "97",
    ("v2021.1.14", "8108"): "103",
    ("v2022.1.18", "8567"): "110",
    ("v2023.1.19", "8928"): "119",
    ("v2024.1.3", "8749"): "123",
    ("v2025.1.13", "9318"): "133",
    ("v2026.1.5", "9357"): "139",
}

# Keep stable hierarchy keys for callers. Since 2025, Containers also owns
# music, including migrated music folders, so it must be indexed only once.
ACTOR = "Actor-Mixer Hierarchy"
MIXER = "Master-Mixer Hierarchy"
MUSIC = "Interactive Music Hierarchy"
CONTAINER_SCHEMAS = frozenset({"133", "139"})
_NEW_FOLDERS = {ACTOR: "Containers", MIXER: "Busses", "Audio Devices": "Devices"}


def folder_name(hierarchy, schema):
    if schema in CONTAINER_SCHEMAS:
        return _NEW_FOLDERS.get(hierarchy, hierarchy)
    return hierarchy


def actor_type(schema):
    return "PropertyContainer" if schema in CONTAINER_SCHEMAS else "ActorMixer"


def validate_audio_layout(project, schema):
    # Do not silently ignore half the audio tree during an incomplete migration.
    if schema in CONTAINER_SCHEMAS:
        incompatible = (*_NEW_FOLDERS, MUSIC)
    else:
        incompatible = _NEW_FOLDERS.values()
    invalid = {name.casefold() for name in incompatible}
    for entry in project.findall("PhysicalFolderList/PhysicalFolder"):
        parts = PureWindowsPath(entry.get("Path", "")).parts
        if parts and parts[0].casefold() in invalid:
            raise ValueError(
                f"Physical folder {parts[0]} does not match SchemaVersion {schema}. Finish migration in Wwise."
            )


def project_schema(document):
    version = document.get("WwiseVersion", "")
    build = document.get("WwiseBuild", "")
    schema = document.get("SchemaVersion", "")
    if (document.tag != "WwiseDocument" or document.get("Type") != "Project"
            or len(document.findall("ProjectInfo/Project")) != 1):
        raise ValueError("WWU preview requires one Wwise Project definition.")
    # Original 2017.1 projects and templates do not always carry a build number.
    legacy = schema == "80" and re.fullmatch(r"v2017\.1(?:\.\d+)?", version)
    if not legacy and VERIFIED_BUILDS.get((version, build)) != schema:
        raise ValueError(f"Unsupported Wwise project {version} build {build}, SchemaVersion {schema}.")
    validate_audio_layout(document.find("ProjectInfo/Project"), schema)
    return schema
