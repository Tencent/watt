from shutil import copytree
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID
from xml.etree import ElementTree as ET

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools.check_streaming import authoring, transaction
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


def value(name, kind, text):
    return f'<Property Name="{name}" Type="{kind}"><ValueList>{text}</ValueList></Property>'


def inclusion(*values):
    return '<PropertyList>' + value("Inclusion", "bool", "".join(values)) + '</PropertyList>'


@pytest.fixture
def sample(tmp_path, monkeypatch):
    folder = tmp_path / "session" / "Actor-Mixer Hierarchy"
    folder.mkdir(parents=True)
    project = folder.parent / "Game.wproj"
    mode_default = value("RandomOrSequence", "int16", "<Value>1</Value>")
    project.write_text(
        '<WwiseDocument Type="Project" SchemaVersion="80" WwiseVersion="v2017.1.9"><ProjectInfo>'
        f'<Project ID="{guid(99)}"><Platforms><Platform Name="Windows" ID="{guid(501)}"/>'
        f'<Platform Name="Android" ID="{guid(502)}"/><Platform Name="iOS" ID="{guid(503)}"/></Platforms>'
        '<SharedValues><SharedPropertyList ClassName="RandomSequenceContainer">'
        f'<PropertyList>{mode_default}</PropertyList></SharedPropertyList><SharedPropertyList ClassName="Sound">'
        f'{inclusion("<Value>True</Value>")}</SharedPropertyList></SharedValues>'
        '<PhysicalFolderList><PhysicalFolder Path="Actor-Mixer Hierarchy"/></PhysicalFolderList>'
        '</Project></ProjectInfo></WwiseDocument>', encoding="utf8")
    for n, name in ((0, "Main"), (10, "Other")):
        kept = inclusion('<Value Platform="Android">False</Value>')
        changed = inclusion('<Value>True</Value>', '<Value Platform="Windows">True</Value>',
                            '<Value Platform="iOS">False</Value>')
        fragment = f'''<WwiseDocument Type="WorkUnit" SchemaVersion="80" ID="{guid(n+80)}">
  <AudioObjects><WorkUnit Name="{name}" ID="{guid(n+80)}" PersistMode="Standalone"><ChildrenList>
    <RandomSequenceContainer Name="Random" ID="{guid(n+1)}"><ChildrenList>
      <Sound Name="Kept" ID="{guid(n+2)}">{kept}</Sound>
      <Sound Name="Other" ID="{guid(n+3)}">{changed}</Sound>
      <Sound Name="Empty" ID="{guid(n+4)}"><Comment>retain</Comment><PropertyList/></Sound>
      <Sound Name="NoProps" ID="{guid(n+5)}"/>
      <Sound Name="Disabled" ID="{guid(n+6)}">{inclusion("<Value>False</Value>")}</Sound>
    </ChildrenList></RandomSequenceContainer>
    <!-- <Sound ID="{guid(n+4)}"><PropertyList/></Sound> -->
  </ChildrenList></WorkUnit></AudioObjects></WwiseDocument>'''
        (folder / (name + ".wwu")).write_bytes(b"\xef\xbb\xbf" + fragment.replace("\n", "\r\n").encode())
    monkeypatch.setattr(authoring, "ensure_project_closed", lambda _: None)
    monkeypatch.setattr(transaction, "get_user_data_dir", lambda: tmp_path / "WATT")
    return project


def run(project, *, ids=(1, 11), platforms=("Windows", "Android"), plan_id=None):
    tool = PlatformUnrandomizeTool()
    tool.safe_call_waapi = Mock(side_effect=AssertionError("Offline mode touched WAAPI"))
    request = {"behavior": {"backend": "wwu"}, "target": {"mode": "ids", "ids": [guid(n) for n in ids]},
               "tool_params": {"project_file": str(project), "platforms": list(platforms)}}
    if plan_id:
        request["behavior"].update(apply_fix=True, plan_id=plan_id)
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                                yes=True, dry_run=False))
    return tool.run(request, context)


def test_two_units_only_change_approved_platforms_and_preserve_other_inputs(sample):
    preview = run(sample)
    assert preview.success and preview.can_fix, preview.message
    plan = preview.plan
    assert [(r["guid"], r["platform"]) for r in plan["changes"]] == [
        (guid(n), "Windows") for n in (3, 4, 5, 13, 14, 15)]
    assert len(plan["coverage"]) == 10
    assert all(r["skipped_platforms"] == ["Android"] for r in plan["coverage"])
    assert run(sample, platforms=(guid(502), guid(501), "windows")).plan["plan_id"] == plan["plan_id"]
    before = {p: p.read_bytes() for p in sample.parent.rglob("*.wwu")}
    result = run(sample, plan_id=plan["plan_id"])
    assert result.success and result.plan["verification"] == {
        "changes_verified": 6, "remaining_changes": 0, "work_units_written": 2}, result.message
    after = run(sample).plan
    assert after["changes"] == []
    for old, new in zip(plan["coverage"], after["coverage"]):
        assert old["guid"] == new["guid"]
        assert old["inclusion"]["Android"] == new["inclusion"]["Android"]
        assert old["inclusion"]["iOS"] == new["inclusion"]["iOS"]
        assert new["inclusion"]["Windows"] is old["kept_child"]
    for path, data in before.items():
        new = path.read_bytes()
        assert new.startswith(b"\xef\xbb\xbf")
        assert b"\n" not in new.replace(b"\r\n", b"")
        assert data[data.index(b"<!--"):] == new[new.index(b"<!--"):]
        assert b"<Comment>retain</Comment>" in new


def test_changed_selection_or_file_rejects_whole_preview(sample):
    planned = run(sample).plan["plan_id"]
    assert not run(sample, platforms=["iOS"], plan_id=planned).success
    assert not run(sample, ids=[1], plan_id=planned).success
    other = sample.parent / "Actor-Mixer Hierarchy" / "Other.wwu"
    other.write_bytes(other.read_bytes() + b" ")
    before = {p: p.read_bytes() for p in sample.parent.rglob("*.wwu")}
    assert not run(sample, plan_id=planned).success
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize(("kind", "reason"), [
    ("nested", "requires_direct_sound_children"), ("mode", "sequence_container"),
    ("unknown_override", "unsupported_property_value"), ("duplicate", "duplicate_object_definition"),
    ("playlist", "custom_playlist_or_states"), ("states", "unsupported_sound_children_or_states")])
def test_ambiguous_or_nonrandom_container_is_skipped_as_a_unit(sample, kind, reason):
    folder = sample.parent / "Actor-Mixer Hierarchy"
    path = folder / "Main.wwu"
    doc = ET.parse(path)
    if kind == "nested":
        doc.find(".//Sound").tag = "BlendContainer"
    elif kind == "mode":
        props = ET.SubElement(doc.find(".//RandomSequenceContainer"), "PropertyList")
        ET.SubElement(props, "Property", Name="RandomOrSequence", Type="int16", Value="0")
    elif kind == "unknown_override":
        doc.find(".//Sound/PropertyList/Property/ValueList/Value").set("Platform", "NoSuchPlatform")
    elif kind == "playlist":
        ET.SubElement(doc.find(".//RandomSequenceContainer"), "Playlist")
    elif kind == "states":
        ET.SubElement(doc.find(".//Sound"), "StateInfo")
    else:
        other = ET.parse(folder / "Other.wwu")
        other.find(".//Sound").set("ID", guid(2))
        other.write(folder / "Other.wwu", encoding="utf-8")
    doc.write(path, encoding="utf-8")
    result = run(sample, ids=[1])
    assert result.success and not result.plan["changes"] and not result.can_fix
    assert reason in result.plan["coverage"][0]["reason"]


def test_readonly_preview_validation_and_separate_recovery(sample):
    assert not run(sample, platforms=["unrecognized"]).success
    tool = PlatformUnrandomizeTool()
    request = {"behavior": {"backend": "wwu", "recover": True}, "tool_params": {"project_file": str(sample)}}
    assert not tool.run(request, None).success
    request["behavior"]["apply_fix"] = True
    assert not tool.run(request, None).success
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                                yes=True, dry_run=False))
    result = tool.run(request, context)
    assert result.success and result.plan["recovery"]["status"] == "none"
    request["tool_params"]["platforms"] = ["Windows"]
    assert not tool.run(request, context).success


def test_approved_plan_cannot_cross_copies_or_write_stale_inputs(sample):
    other = copytree(sample.parent, sample.parent.parent / "copy") / sample.name
    approved = run(sample).plan["plan_id"]
    before = {path: path.read_bytes() for path in other.parent.rglob("*.wwu")}
    attempted = run(other, plan_id=approved)
    assert not attempted.success and "stale" in attempted.message
    assert all(path.read_bytes() == data for path, data in before.items())
    changed = sample.parent / "Actor-Mixer Hierarchy" / "Main.wwu"
    changed.write_bytes(changed.read_bytes() + b"\r\n")
    before = {path: path.read_bytes() for path in sample.parent.rglob("*.wwu")}
    attempted = run(sample, plan_id=approved)
    assert not attempted.success and "stale" in attempted.message
    assert all(path.read_bytes() == data for path, data in before.items())


def test_second_wwu_failure_restores_the_first_and_requires_new_preview(sample, monkeypatch):
    before = {path: path.read_bytes() for path in sample.parent.rglob("*.wwu")}
    approved = run(sample).plan["plan_id"]
    publish = transaction._publish
    writes = []

    def fail_second(source, target, **kwargs):
        if target.suffix == ".wwu":
            writes.append(target)
            if len(writes) == 2:
                raise OSError("second file failed")
        return publish(source, target, **kwargs)

    monkeypatch.setattr(transaction, "_publish", fail_second)
    result = run(sample, plan_id=approved)
    assert not result.success and result.plan["transaction"]["status"] == "rolled_back"
    assert len(writes) == 3 and writes[0] == writes[2] and writes[1] != writes[0]
    assert all(path.read_bytes() == data for path, data in before.items())
    result = run(sample, plan_id=approved)
    assert not result.success and "stale" in result.message
    assert len(writes) == 3
    result = run(sample, plan_id=run(sample).plan["plan_id"])
    assert result.success and result.plan["verification"]["changes_verified"] == 6
    assert not run(sample).plan["changes"]


@pytest.mark.parametrize("verified", [False, True])
def test_waapi_offers_preview_only_for_a_verified_project_header(sample, verified, monkeypatch):
    from watt.tools import wwu_profiles

    header = ET.parse(sample)
    header.getroot().attrib.update(WwiseVersion="v2024.1.3", WwiseBuild="8749", SchemaVersion="123")
    header.write(sample)
    profiles = {("v2024.1.3", "8749"): "123"} if verified else {}
    monkeypatch.setattr(wwu_profiles, "VERIFIED_BUILDS", profiles)
    discovery = _discover(sample)
    assert discovery.success and not discovery.can_fix and "plan_id" not in discovery.plan
    assert ("wwu_preview" in discovery.plan) is verified


def _discover(sample):
    tool = PlatformUnrandomizeTool()
    params = {"target": {"mode": "ids", "ids": [guid(1)]}, "tool_params": {"platforms": ["Windows"]}}
    project = {"return": [{"id": guid(99), "filePath": str(sample)}]}
    container = {"id": guid(1), "type": "RandomSequenceContainer"}
    # The live discovery sees a different order and fewer children than the saved project.
    tool.safe_call_waapi = Mock(side_effect=[
        project, {"return": [container]}, {"return": []},
        {"return": [{"id": guid(1), "@RandomOrSequence": 1}]},
        {"return": [{"id": guid(3), "type": "Sound"}, {"id": guid(2), "type": "Sound"}]}, project,
    ])
    return tool.run(params, None)


def test_waapi_discovery_must_be_replanned_from_saved_wwus_before_approval(sample):
    discovery = _discover(sample)
    assert discovery.success and not discovery.can_fix and "plan_id" not in discovery.plan
    request = discovery.plan["wwu_preview"]
    tool = PlatformUnrandomizeTool()
    tool.safe_call_waapi = Mock(side_effect=AssertionError("Offline mode touched WAAPI"))
    assert not tool.run({**request, "behavior": {"backend": "wwu", "apply_fix": True}}, None).success
    preview = tool.run(request, None)
    assert preview.success and preview.can_fix
    assert [change["guid"] for change in preview.plan["changes"]] == [guid(i) for i in (3, 4, 5)]
    request["behavior"].update(apply_fix=True, plan_id=preview.plan["plan_id"])
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                                yes=True, dry_run=False))
    result = tool.run(request, context)
    assert result.success and result.plan["verification"]["changes_verified"] == 3
