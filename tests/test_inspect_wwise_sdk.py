import json

import pytest

from watt.scripts import inspect_wwise_sdk as sdk


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_authoring_without_sdk_reads_sound_inheritance_and_numeric_schema(tmp_path):
    root = tmp_path / "Wwise2017.1.3.6377"
    binary = root / "Authoring/x64/Release/bin"
    write(binary / "WwiseCLI.exe", "")
    for number in (9, 80, 79):
        write(root / f"Authoring/Data/Schemas/ObjectDataSchema.{number}.xsd", "")
    write(binary / "WObjects.xml", """
    <PluginModule>
      <ObjectBase Name="Shared"><Properties>
        <Property Name="IsZeroLantency" Type="bool"><DefaultValue>false</DefaultValue>
          <Dependencies><PropertyDependency Name="IsStreamingEnabled">
            <Condition><Enumeration><Value>true</Value></Enumeration></Condition>
          </PropertyDependency></Dependencies>
        </Property>
      </Properties></ObjectBase>
      <ObjectBase Name="Audio"><ObjectBaseRef Name="Shared"/></ObjectBase>
      <WwiseObject Name="Sound"><ObjectBaseRef Name="Audio"/></WwiseObject>
      <WwiseObject Name="Other"><Properties><Property Name="IsZeroLatency"/></Properties></WwiseObject>
    </PluginModule>""")
    row = sdk.inspect_install(root)
    assert row["authoring_x64"] == ["WwiseCLI.exe"]
    assert row["max_object_schema"] == 80
    assert row["sound_properties"] == {"IsZeroLantency": {"type": "bool", "default": "false", "values": []}}
    assert row["sdk_version"] is row["sdk_chm"] is None
    assert not row["errors"]


@pytest.mark.parametrize("source,pattern,expected", [
    ("WwiseAuthoringAPI.json", "^@@?[_a-zA-Z][_a-zA-Z0-9]*$", False),
    ("WwiseAuthoringAPI.json", "^@@?[:_a-zA-Z0-9]+$", True),
    ("WAAPI/waapi_definitions.json", None, None),
    ("Definitions/waapi_definitions.json", None, None),
])
def test_schema_layouts_and_no_inference_when_pattern_missing(tmp_path, source, pattern, expected):
    uri = "ak.wwise.core.object.get"
    split = "/" in source
    functions = [{"id": uri, "argsSchema": {"properties": {"waql": {}} if split else {}}}]
    options = [{"enum": ["name", "sound:originalWavFilePath"]}, {"pattern": pattern} if pattern else {}]
    data = {"definitions": {"returnExpression": {"items": {"anyOf": options}}}}
    if split:
        write(tmp_path / "WAAPI" / (uri + ".json"), json.dumps({"functions": functions}))
    else:
        data["functions"] = functions
    write(tmp_path / source, json.dumps(data))
    waapi = sdk.read_waapi(tmp_path)
    assert waapi["functions"] == [uri]
    assert waapi["object_get_waql"] is split
    assert waapi["return_pattern_matches_3d"] is expected
    assert waapi["original_path_enum"] == ["sound:originalWavFilePath"]


def test_sdk_only_build_detects_wrong_chm_and_missing_extractor(tmp_path, monkeypatch):
    root = tmp_path / "Wwise2019.1.11.7296"
    write(root / "SDK/Help/WwiseSDK-Windows.chm", "")
    write(root / "SDK/include/AK/AkWwiseSDKVersion.h", "\n".join(
        f"#define AK_WWISESDK_VERSION_{k} {v}" for k, v in zip(
            ("MAJOR", "MINOR", "SUBMINOR", "BUILD"), (2019, 1, 11, 7296))))
    assert "7-Zip" in sdk.inspect_install(root)["errors"][0]

    def extract(command, timeout):
        assert command[1:3] == ["e", "-so"]
        return (b"<title>Sound</title><td><b>IsZeroLatency</b></td></html>"
                b"<title>Wwise SDK 2022.1.18 Windows</title><td><b>PositioningType</b></td>")

    monkeypatch.setattr(sdk.subprocess, "check_output", extract)
    row = sdk.inspect_install(root, "7z")
    assert row["authoring_x64"] == []
    assert row["waapi"] is row["sound_properties"] is None
    assert row["sdk_version"] == "2019.1.11.7296"
    assert row["sdk_chm"]["sound_properties"] == ["IsZeroLatency"]
    assert row["errors"] == ["CHM version differs from installation"]
