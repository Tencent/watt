"""Bound WWU previews for copying only scalar Sound properties."""
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools.property_copy.offline import FIELDS
from watt.tools.property_copy.tool import PropertyCopyTool
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project


def _set_scalar(owner, name, kind, value):
    props = owner.find("PropertyList")
    node = ET.SubElement(props, "Property", Name=name, Type=kind)
    ET.SubElement(ET.SubElement(node, "ValueList"), "Value").text = str(value)


@pytest.fixture
def saved(disk, monkeypatch, tmp_path_factory):
    cache = tmp_path_factory.mktemp("copy_cache")
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: cache)
    project_file, unit = disk
    doc = ET.parse(project_file)
    tree = ET.parse(unit)
    shared = doc.find(".//SharedPropertyList")
    source = tree.find(f".//Sound[@ID='{guid(1)}']")
    target = tree.find(f".//Sound[@ID='{guid(5)}']")
    for name, kind, value in [("Pitch", "int32", -240), ("Lowpass", "int16", 15),
                              ("Highpass", "int16", 0), ("MakeUpGain", "Real64", 3.75)]:
        _set_scalar(shared, name, kind, 0)
        if value:
            _set_scalar(source, name, kind, value)
    _set_scalar(target, "Highpass", "int16", 32)
    # Empty PropertyList and no PropertyList are distinct supported layouts.
    empty = tree.find(f".//Sound[@ID='{guid(6)}']")
    empty.remove(empty.find("PropertyList"))
    doc.write(project_file)
    ET.indent(tree, space="\t")
    tree.write(unit, encoding="utf-8")
    return project_file, unit


def params(saved, ids=(5, 6, 7), source=1, fields=FIELDS, mode="apply", token=None):
    request = {"target": {"mode": "ids", "ids": [guid(i) for i in ids]}, "behavior": {"backend": "wwu"},
               "tool_params": {"source_id": guid(source), "fields": list(fields), "mode": mode,
                               "project_file": str(saved[0])}}
    if token:
        request["behavior"].update(apply_fix=True, plan_id=token)
    return request


def execute(request, *, allow=True):
    tool = PropertyCopyTool()
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("Unexpected WAAPI request"))
    tool._snapshot_store = Mock(get=Mock(side_effect=AssertionError("Unexpected local snapshot read")))
    context = SimpleNamespace(permission_policy=PermissionPolicy(allow_write=True, allow_filesystem=True,
                                                               yes=True, dry_run=False) if allow else None)
    return tool.run(request, context)


def test_copy_wwu_multiple_sounds_and_mixed_add_remove_replace(saved):
    _, unit = saved
    original = unit.read_bytes()
    compare = execute(params(saved, mode="compare"))
    assert compare.success and not compare.can_fix and compare.plan["read_only"]
    assert "plan_id" not in compare.plan
    preview = execute(params(saved))
    assert preview.success and preview.can_fix
    plan = preview.plan
    assert plan["source"]["properties"] == {"Volume": -3.25, "Pitch": -240, "Lowpass": 15,
                                            "Highpass": 0, "MakeUpGain": 3.75}
    assert len(plan["changes"]) == 13
    assert compare.plan["changes"] == plan["changes"]
    assert unit.read_bytes() == original
    request = params(saved, token=plan["plan_id"])
    assert not execute(request, allow=False).success
    result = execute(request)
    assert result.success, result.message
    assert result.plan["verification"] == {"changes_verified": 13, "remaining_changes": 0, "work_units_written": 1}
    current = unit.read_bytes()
    assert current != original
    # Everything outside the selected objects, including complex values, is byte-identical.
    assert original.split(b'<Sound Name="Sound5"')[0] == current.split(b'<Sound Name="Sound5"')[0]
    assert original.split(b'<Sound Name="Sound8"')[1] == current.split(b'<Sound Name="Sound8"')[1]
    target = ET.fromstring(current).find(f".//Sound[@ID='{guid(5)}']")
    assert target.find("PropertyList/Property[@Name='Highpass']") is None
    assert target.find("PropertyList/Property[@Name='IsZeroLantency']/ValueList/Value").get("Platform") == "Windows"
    assert execute(params(saved)).plan["changes"] == []
    assert not execute(request).success


def test_explicit_field_can_preserve_unrelated_modulation(saved):
    unit = saved[1]
    fields = ["property:Pitch"]
    plan = execute(params(saved, (3,), fields=fields)).plan
    result = execute(params(saved, (3,), fields=fields, token=plan["plan_id"]))
    assert result.success
    target = ET.parse(unit).find(f".//Sound[@ID='{guid(3)}']")
    assert target.find("PropertyList/Property[@Name='Volume']/RTPCList") is not None
    assert target.findtext("PropertyList/Property[@Name='Pitch']/ValueList/Value") == "-240"


@pytest.mark.parametrize("problem", [2, 3, 4, 9, 99, 101])
@pytest.mark.parametrize("source", [True, False])
def test_unsupported_or_missing_sound_blocks_entire_batch(saved, problem, source):
    before = saved[1].read_bytes()
    request = params(saved, (5, 6), source=problem) if source else params(saved, (5, problem))
    result = execute(request)
    assert not result.success and guid(problem) in result.message
    assert not (result.plan or {}).get("plan_id")
    assert saved[1].read_bytes() == before


@pytest.mark.parametrize("bad", ["bad", "nan", "1_2", "1e9999", "inf"])
def test_malformed_source_cannot_create_a_plan(saved, bad):
    unit = saved[1]
    unit.write_bytes(unit.read_bytes().replace(b"<Value>-3.25</Value>", f"<Value>{bad}</Value>".encode()))
    result = execute(params(saved))
    assert not result.success and "unsupported_property_value" in result.message


@pytest.mark.parametrize("problem", ["state", "duplicate", "wrong_type", "out_of_range", "bad_default"])
def test_invalid_scalar_or_state_settings_block_preview(saved, problem):
    project_file, unit = saved
    doc = ET.parse(unit)
    source = doc.find(f".//Sound[@ID='{guid(1)}']")
    if problem == "state":
        ET.SubElement(source, "StateInfo")
    if problem == "duplicate":
        _set_scalar(source, "Pitch", "int32", 1)
    if problem == "wrong_type":
        source.find("PropertyList/Property[@Name='Pitch']").set("Type", "Real64")
    if problem == "out_of_range":
        source.find("PropertyList/Property[@Name='Lowpass']/ValueList/Value").text = "101"
    if problem == "bad_default":
        shared = ET.parse(project_file)
        shared.find(".//Property[@Name='Pitch']/ValueList/Value").text = "5"
        shared.write(project_file)
    doc.write(unit)
    assert not execute(params(saved)).success


@pytest.mark.parametrize("section,override", [
    ("tool_params", {"source_id": guid(5)}), ("tool_params", {"source_id": None}),
    ("tool_params", {"fields": ["property:Volume", "property:Volume"]}), ("tool_params", {"fields": []}),
    ("tool_params", {"fields": ["reference:OutputBus"]}), ("tool_params", {"fields": ["property:PositioningType"]}),
    ("tool_params", {"field_filter": "all"}), ("tool_params", {"snapshot_name": "external"}),
    ("tool_params", {"mode": "absorb"}), ("target", {"mode": "selection"}),
    ("target", {"ids": [guid(6), guid(6)]}), ("target", {"paths": ["a"]}),
    ("behavior", {"apply_fix": True}), ("behavior", {"live_plan_id": "a" * 64}),
    ("behavior", {"backend": "waapi"}), ("behavior", {"unknown": True}),
])
def test_validation_rejects_broad_or_mixed_scope(saved, section, override):
    request = params(saved)
    request[section].update(override)
    assert not PropertyCopyTool().validate_params(request)[0]
    assert not execute(request).success


def test_bind_source_fields_and_targets_to_confirmation(saved):
    unit = saved[1]
    token = execute(params(saved)).plan["plan_id"]
    before = unit.read_bytes()
    for change in (dict(ids=(5,)), dict(source=8), dict(fields=["property:Volume"]), dict(mode="compare")):
        assert not execute(params(saved, token=token, **change)).success
    assert before == unit.read_bytes()
    changed = before.replace(b"<Value>-3.25</Value>", b"<Value>-2</Value>")
    unit.write_bytes(changed)
    result = execute(params(saved, token=token))
    assert not result.success and "stale" in result.message
    assert unit.read_bytes() == changed


def test_recovery_uses_shared_journal_and_accepts_no_options(saved):
    request = {"behavior": {"backend": "wwu", "recover": True, "apply_fix": True},
               "tool_params": {"project_file": str(saved[0])}}
    assert execute(request).plan["recovery"]["status"] == "none"
    request["tool_params"]["fields"] = ["property:Volume"]
    assert not execute(request).success
