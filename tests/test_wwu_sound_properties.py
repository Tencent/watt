from types import SimpleNamespace
from xml.etree import ElementTree as ET
from unittest.mock import Mock

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.wwu_sound_properties import patch_work_unit
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from .test_check_streaming_wwu import guid

project = check_streaming_wwu_fixtures.project


@pytest.fixture
def disk(project, tmp_path_factory, monkeypatch):
    journals = tmp_path_factory.mktemp("property-journals")
    monkeypatch.setattr("watt.tools.check_streaming.transaction.get_user_data_dir", lambda: journals)
    monkeypatch.setattr("watt.tools.check_streaming.authoring.ensure_project_closed", lambda p: None)
    doc = ET.parse(project)
    shared = doc.find(".//SharedPropertyList").find("PropertyList")
    for name, kind, value in (("Volume", "Real64", "0"), ("OverridePositioning", "bool", "False"),
                              ("PositioningType", "int16", "0")):
        node = ET.SubElement(shared, "Property", Name=name, Type=kind)
        ET.SubElement(ET.SubElement(node, "ValueList"), "Value").text = value
    doc.write(project)
    unit = project.parent / "Actor-Mixer Hierarchy" / "Details.wwu"
    doc = ET.parse(unit)
    for i in range(1, 9):
        sound = doc.find(f".//Sound[@ID='{guid(i)}']")
        props = sound.find("PropertyList")
        if props is None:
            props = ET.SubElement(sound, "PropertyList")
        if i in (1, 2, 3, 4, 5):
            node = ET.SubElement(props, "Property", Name="Volume", Type="Real64")
            value = ET.SubElement(ET.SubElement(node, "ValueList"), "Value")
            value.text = str(-3.25 * i)
            if i == 2:
                value.set("Platform", "Windows")
            elif i == 3:
                ET.SubElement(node, "RTPCList")
            elif i == 4:
                ET.SubElement(node, "ModifierList")
        if i in (3, 4):
            ET.SubElement(props, "Property", Name="PositioningType", Type="int16", Value="1")
        if i == 6:
            ET.SubElement(sound, "PositioningInfo")
    doc.write(unit, encoding="utf-8")
    return project, unit


def run(disk, tool, *, ids=(1, 2, 3, 4, 5, 6), plan_id=None, **options):
    project, _ = disk
    behavior = {"backend": "wwu"}
    if plan_id:
        behavior.update(apply_fix=True, plan_id=plan_id)
    if isinstance(tool, CheckPositioningTool):
        options = {"match": "Sound", "match_mode": "prefix", **options}
    params = {"target": {"mode": "ids", "ids": [guid(i) for i in ids]}, "behavior": behavior,
              "tool_params": {"project_file": str(project), **options}}
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                                yes=True, dry_run=False))
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("WWU called WAAPI"))
    return tool.run(params, context)


def test_volume_plan_skips_complex_values_and_resets_only_two_local_faders(disk):
    tool = CheckVolumeTool()
    plan = run(disk, tool).plan
    assert [(c["guid"], c["old_value"], c["target_value"]) for c in plan["changes"]] == [
        (guid(1), -3.25, 0), (guid(5), -16.25, 0)]
    assert "platform" in plan["coverage"][1]["reason"]
    assert [r["status"] for r in plan["coverage"]] == [
        "needs_fix",
        "skipped",
        "skipped",
        "skipped",
        "needs_fix",
        "correct",
    ]
    saved = run(disk, tool, plan_id=plan["plan_id"])
    assert saved.success, saved.message
    assert saved.plan["verification"]["changes_verified"] == 2
    assert run(disk, tool).plan["changes"] == []
    assert not run(disk, tool, plan_id=plan["plan_id"]).success
    assert not run(disk, tool, check_children=True).success


@pytest.mark.parametrize("attachments", [
    '<RTPCList><RTPC ID="r"><Curve>sample</Curve></RTPC></RTPCList>',
    '<ModifierList><ModifierInfo><Modifier ID="m"/></ModifierInfo></ModifierList>',
    '<ModifierList><ModifierInfo><Modifier ID="m"/></ModifierInfo></ModifierList>'
    '<RTPCList><RTPC ID="r"><Curve>sample</Curve></RTPC></RTPCList>',
])
def test_volume_patch_preserves_all_other_bytes_with_modulation(disk, attachments):
    _, unit = disk
    raw = unit.read_bytes()
    anchor = b"<Value>-3.25</Value></ValueList>"
    assert raw.count(anchor) == 1
    before = raw.replace(anchor, anchor + attachments.encode())
    unit.write_bytes(before)
    tool = CheckVolumeTool()
    plan = run(disk, tool, ids=(1,)).plan
    assert len(plan["changes"]) == 1
    result = run(disk, tool, ids=(1,), plan_id=plan["plan_id"])
    assert result.success, result.message
    assert unit.read_bytes() == before.replace(anchor, b"<Value>0</Value></ValueList>")
    assert run(disk, tool, ids=(1,)).plan["changes"] == []


@pytest.mark.parametrize("invalid", [
    b"<RTPCList><RTPC/></RTPCList>", b"<ValueList><Value>5</Value></ValueList>",
    b"<Unknown/>", b"<ModifierList><ModifierInfo/></ModifierList>",
])
def test_malformed_extra_volume_elements_remain_unsupported(disk, invalid):
    _, unit = disk
    anchor = b"<Value>-3.25</Value></ValueList>"
    unit.write_bytes(unit.read_bytes().replace(anchor, anchor + invalid))
    plan = run(disk, CheckVolumeTool(), ids=(1,)).plan
    assert plan["changes"] == [] and plan["coverage"][0]["status"] == "skipped"


def test_positioning_promotes_override_only_when_live_fix_would(disk):
    tool = CheckPositioningTool()
    ids = (3, 4, 5, 6)
    assert run(disk, tool, ids=ids, match="absent").plan["changes"] == []
    plan = run(disk, tool, ids=ids, check_override=False).plan
    assert [r["status"] for r in plan["coverage"]] == ["needs_fix", "needs_fix", "correct", "skipped"]
    assert [(c["property"], c["old_value"], c["target_value"]) for c in plan["changes"][:2]] == [
        ("OverridePositioning", False, True), ("PositioningType", 1, 0)]
    assert not run(disk, tool, ids=ids, expected="3D", plan_id=plan["plan_id"]).success
    # Changing one file after preview also invalidates the decision, even if property values are identical.
    path = disk[1]
    original = path.read_bytes()
    path.write_bytes(original + b"\n<!-- outside edit -->")
    assert not run(disk, tool, ids=ids, check_override=False, plan_id=plan["plan_id"]).success
    assert path.read_bytes().endswith(b"<!-- outside edit -->")
    path.write_bytes(original)
    result = run(disk, tool, ids=ids, check_override=False, plan_id=plan["plan_id"])
    assert result.success, result.message
    assert result.plan["verification"]["changes_verified"] == 4
    assert run(disk, tool, ids=ids, check_override=False).plan["changes"] == []
    assert ET.parse(path).find(f".//Sound[@ID='{guid(3)}']/PropertyList/Property[@Name='PositioningType']") is None


def test_patch_preserves_other_bytes_and_native_default_omission():
    prefix = b'\xef\xbb\xbf<R><ChildrenList>\r\n  <Sound ID="S">\r\n'
    suffix = b'    <!-- retained -->\r\n    <ChildrenList/>\r\n  </Sound>\r\n</ChildrenList></R>'
    volume = (b'    <PropertyList>\r\n      <Property Name="Volume" Type="Real64">\r\n'
              b'        <ValueList><Value>3</Value></ValueList>\r\n      </Property>\r\n    </PropertyList>\r\n')
    assert patch_work_unit(prefix+volume+suffix, {"S": [{"property": "Volume", "target_value": 0}]}) == prefix+suffix
    # Positioning properties use inline Value attributes in Wwise 2017 (unlike Volume).
    original = prefix+b'    <PropertyList/>\r\n'+suffix
    result = patch_work_unit(original, {"S": [{"property": "OverridePositioning", "target_value": True},
                                             {"property": "PositioningType", "target_value": 1}]})
    expected = (b'    <PropertyList>\r\n      <Property Name="OverridePositioning" Type="bool" Value="True"/>\r\n'
                b'      <Property Name="PositioningType" Type="int16" Value="1"/>\r\n    </PropertyList>\r\n')
    assert result == prefix+expected+suffix


def test_volume_approval_cannot_be_reused_for_positioning_and_recovery_omits_match(disk):
    approved = run(disk, CheckVolumeTool()).plan["plan_id"]
    tool = CheckPositioningTool()
    assert not run(disk, tool, plan_id=approved).success
    context = SimpleNamespace(
        permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    )
    request = {"tool_params": {"project_file": str(disk[0])},
               "behavior": {"backend": "wwu", "recover": True, "apply_fix": True}}
    assert tool.run(request, None).success is False
    assert tool.run(request, context).plan["recovery"]["status"] == "none"


@pytest.mark.parametrize("expected,value", [("3D", 1), ("3D_ORIENTATION", 2), ("3D_ANY", 2), ("2D", 0)])
def test_modern_saved_positioning_is_inline_and_preserves_any_orientation(disk, monkeypatch, expected, value):
    from watt.tools.wwu_profiles import VERIFIED_BUILDS

    monkeypatch.setitem(VERIFIED_BUILDS, ("v2022.1.18", "8567"), "110")
    project, unit = disk
    for path in [project, *project.parent.rglob("*.wwu")]:
        doc = ET.parse(path)
        doc.getroot().set("SchemaVersion", "110")
        if path == project:
            doc.getroot().attrib.update(WwiseVersion="v2022.1.18", WwiseBuild="8567")
            doc.find(".//Property[@Name='PositioningType']").set("Name", "3DSpatialization")
        if path == unit:
            prop = doc.find(f".//Sound[@ID='{guid(3)}']/PropertyList/Property[@Name='PositioningType']")
            prop.attrib.update(Name="3DSpatialization", Value="2" if expected != "3D_ORIENTATION" else "1")
        doc.write(path, encoding="utf-8")
    tool = CheckPositioningTool()
    result = run(disk, tool, ids=(3, 4), expected=expected)
    assert result.success, result.message
    assert result.plan["coverage"][1]["reason"] == "custom_positioning_settings"
    assert all(row["guid"] == guid(3) for row in result.plan["changes"])
    saved = run(disk, tool, ids=(3, 4), expected=expected, plan_id=result.plan["plan_id"])
    assert saved.success, saved.message
    node = ET.parse(unit).find(f".//Sound[@ID='{guid(3)}']/PropertyList")
    assert node.find("Property[@Name='OverridePositioning']").get("Value") == "True"
    prop = node.find("Property[@Name='3DSpatialization']")
    assert (int(prop.get("Value")) if prop is not None else 0) == value
    assert not run(disk, tool, ids=(3,), expected=expected).plan["changes"]
