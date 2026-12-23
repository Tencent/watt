"""Inventory local Wwise SDK and Authoring declarations without opening Wwise.

    python -X utf8 scripts/inspect_wwise_sdk.py --install-root C:/Audiokinetic

Output is JSON keyed by full install version. Missing sources remain null. No
other patch's SDK is substituted. 7-Zip reads just the CHM index and Sound pages
to stdout. These declarations are separate from WATT compatibility evidence.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
from xml.etree import ElementTree as ET


PROPERTIES = {"IsStreamingEnabled", "IsZeroLatency", "IsZeroLantency",
              "OverridePositioning", "PositioningType", "3DSpatialization"}
URIS = {"ak.wwise.core.getInfo", "ak.wwise.waapi.getFunctions", "ak.wwise.core.getProjectInfo",
        "ak.wwise.core.object.get", "ak.wwise.core.object.setProperty", "ak.wwise.core.object.set"}
ACCESSORS = {"sound:originalWavFilePath", "originalWavFilePath", "originalFilePath"}


def sound_properties(path):
    """Follow the Sound inheritance chain, ignoring unrelated objects and dependencies."""
    doc = ET.parse(path)
    bases = {node.attrib["Name"]: node for node in doc.findall("ObjectBase")}
    sound = doc.find('WwiseObject[@Name="Sound"]')
    if sound is None:
        raise ValueError("No Sound class in WObjects.xml")
    result = {}
    visited = set()

    def visit(node):
        if node in visited:
            return
        visited.add(node)
        for ref in node.findall("ObjectBaseRef"):
            visit(bases[ref.attrib["Name"]])
        for prop in node.findall("Properties/Property"):
            name = prop.attrib["Name"]
            if name in PROPERTIES:
                enum = prop.findall("Restrictions/ValueRestriction/Enumeration/Value")
                result[name] = {"type": prop.get("Type"), "default": prop.findtext("DefaultValue"),
                                "values": [v.text for v in enum]}

    visit(sound)
    return result


def read_chm(path, seven_zip):
    if not path.is_file():
        return None
    if not seven_zip:
        return {"error": "Install 7-Zip or specify --seven-zip to inspect SDK help"}
    html = subprocess.check_output(
        [str(seven_zip), "e", "-so", str(path), "index.html",
         "wwiseobject__sound.html", "wwiseobject_sound.html"], timeout=30,
    ).decode("utf-8", errors="replace")
    title = re.search(r"<title>Wwise SDK (\d+\.\d+\.\d+)\b", html)
    sound = html.partition("<title>Sound</title>")[2].partition("</html>")[0]
    names = set(re.findall(r"<td><b>(\w+)</b></td>", sound)) & PROPERTIES
    if not title or not names:
        raise ValueError("Missing SDK version or Sound table in CHM")
    return {"version": title[1], "sound_properties": sorted(names)}


def read_waapi(folder):
    """Wwise 2023+ splits procedures and common definitions into separate files."""
    sources = ("WwiseAuthoringAPI.json", "WAAPI/waapi_definitions.json", "Definitions/waapi_definitions.json")
    source = next((name for name in sources if (folder / name).is_file()), None)
    if not source:
        return None

    def read(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    data = read(folder / source)
    if source == sources[0]:
        functions = data["functions"]
    else:
        functions = []
        for uri in sorted(URIS):
            path = folder / "WAAPI" / (uri + ".json")
            if path.is_file():
                functions.extend(read(path)["functions"])
    options = data["definitions"]["returnExpression"]["items"]["anyOf"]
    patterns = [option["pattern"] for option in options if "pattern" in option]
    # Absence of a pattern (newer schemas) does not establish runtime support.
    matches = any(re.fullmatch(pat, "@3DSpatialization") for pat in patterns) if patterns else None
    get = next((f for f in functions if f["id"] == "ak.wwise.core.object.get"), None)
    return {"source": source, "functions": sorted(URIS.intersection(f["id"] for f in functions)),
            "object_get_waql": "waql" in get["argsSchema"]["properties"] if get else None,
            "original_path_enum": sorted(ACCESSORS & {v for item in options for v in item.get("enum", [])}),
            "return_pattern_matches_3d": matches}


def inspect_install(root, seven_zip=None):
    version = root.name.removeprefix("Wwise")
    authoring = root / "Authoring"
    binary = authoring / "x64/Release/bin"
    schemas = authoring / "Data/Schemas"
    schemas_found = [int(m[1]) for f in schemas.glob("ObjectDataSchema.*.xsd")
                     if (m := re.fullmatch(r"ObjectDataSchema\.(\d+)\.xsd", f.name))]
    sdk = root / "SDK"
    header = sdk / "include/AK/AkWwiseSDKVersion.h"
    sdk_version = None
    if header.is_file():
        parts = dict(re.findall(r"#define\s+AK_WWISESDK_VERSION_(\w+)\s+(\d+)", header.read_text("utf-8-sig")))
        sdk_version = ".".join(parts[key] for key in ("MAJOR", "MINOR", "SUBMINOR", "BUILD"))
    api = sdk / "include/AK/WwiseAuthoringAPI/waapi.h"
    sdk_functions = None
    if api.is_file():
        sdk_functions = sorted(URIS.intersection(re.findall(r'"(ak\.wwise\.[\w.]+)"', api.read_text("utf-8-sig"))))
    xml = next((p for p in (authoring / "Data/WObjects/WObjects.xml", binary / "WObjects.xml")
                if p.is_file()), None)
    props = sound_properties(xml) if xml else None
    waapi = read_waapi(schemas)
    chm = read_chm(sdk / "Help/WwiseSDK-Windows.chm", seven_zip)
    errors = []
    if sdk_version and sdk_version != version:
        errors.append("SDK header version differs from installation")
    if chm:
        if "error" in chm:
            errors.append(chm["error"])
        elif chm["version"] != version.rsplit(".", 1)[0]:
            errors.append("CHM version differs from installation")
        elif props is not None and sorted(props) != chm["sound_properties"]:
            errors.append("Sound properties differ between CHM and WObjects.xml")
    if sdk_functions is not None and waapi and sdk_functions != waapi["functions"]:
        errors.append("Selected procedures differ between SDK and Authoring")
    return {
        "authoring_x64": [name for name in ("Wwise.exe", "WwiseCLI.exe", "WwiseConsole.exe")
                          if (binary / name).is_file()],
        "max_object_schema": max(schemas_found, default=None),
        "wobjects": xml.relative_to(root).as_posix() if xml else None,
        "sound_properties": props, "waapi": waapi,
        "sdk_version": sdk_version, "sdk_functions": sdk_functions, "sdk_chm": chm, "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", type=Path, default=Path("C:/Audiokinetic"))
    parser.add_argument("--seven-zip", type=Path)
    args = parser.parse_args()
    default = Path("C:/Program Files/7-Zip/7z.exe")
    seven_zip = args.seven_zip or (default if default.is_file() else shutil.which("7z"))
    rows = {}
    for root in sorted(args.install_root.glob("Wwise*")):
        if not root.is_dir() or not re.fullmatch(r"Wwise\d{4}(\.\d+){3}", root.name):
            continue
        version = root.name.removeprefix("Wwise")
        try:
            rows[version] = inspect_install(root, seven_zip)
        except (OSError, ValueError, KeyError, ET.ParseError, subprocess.SubprocessError) as exc:
            rows[version] = {"errors": [str(exc)]}
    if not rows:
        parser.error("No versioned Wwise installations found")
    print(json.dumps(rows, indent=2))
    return int(any(row["errors"] for row in rows.values()))


if __name__ == "__main__":
    raise SystemExit(main())
