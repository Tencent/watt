"""Unit tests for Sound schemas and extended property_copy (inspect, set, modern WAAPI)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools import wwu_sound_schema as schema_defs
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.wwu_sound_properties import inspect_sound_node, patch_work_unit
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project


def _add_shared_defaults(project_file, names):
    doc = ET.parse(project_file)
    shared = doc.find(".//SharedPropertyList")
    props = shared.find("PropertyList")
    existing = {p.get("Name") for p in props.findall("Property")}
    for name in names:
        if name in existing:
            continue
        spec = schema_defs.SPECS_BY_NAME[name]
        node = ET.SubElement(props, "Property", Name=spec.name, Type=spec.xml_type)
        val = schema_defs.format_xml_value(spec, spec.default).decode("ascii")
        ET.SubElement(ET.SubElement(node, "ValueList"), "Value").text = val
    ET.indent(doc, space="\t")
    doc.write(project_file, encoding="utf-8")


def _execute(request, *, allow=True):
    tool = PropertyCopyTool()
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("Unexpected WAAPI request"))
    tool._snapshot_store = Mock(get=Mock(side_effect=AssertionError("Unexpected snapshot read")))
    policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False) if allow else None
    return tool.run(request, SimpleNamespace(permission_policy=policy))


def test_sound_schema_aliases_and_version_rules():
    assert len(schema_defs.SOUND_PROPERTY_LIST) >= 95

    # Alias resolution across Wwise 2017 (schema 80) vs 2022+ (schema 110)
    assert schema_defs.resolve_spec("IsZeroLatency", 80).name == "IsZeroLantency"
    assert schema_defs.resolve_spec("IsZeroLantency", 80).name == "IsZeroLantency"
    assert schema_defs.resolve_spec("IsZeroLatency", 110).name == "IsZeroLatency"
    assert schema_defs.resolve_spec("IsZeroLantency", 110).name == "IsZeroLatency"

    # Priority range shift at schema 110: [1, 100] -> [0, 100]
    prio = schema_defs.resolve_spec("Priority", 80)
    with pytest.raises(ValueError):
        schema_defs.coerce_target_value(prio, 0, schema=80)
    assert schema_defs.coerce_target_value(prio, 1, schema=80) == 1
    assert schema_defs.coerce_target_value(prio, 0, schema=110) == 0

    # SpeakerPanning introduced at schema 89; enum shift at schema 110: (0, 1) -> (0, 1, 2)
    with pytest.raises(ValueError):
        schema_defs.resolve_spec("SpeakerPanning", 80)
    pan = schema_defs.resolve_spec("SpeakerPanning", 89)
    with pytest.raises(ValueError):
        schema_defs.coerce_target_value(pan, 2, schema=89)
    assert schema_defs.coerce_target_value(pan, 2, schema=110) == 2

    # Introduced in Wwise 2024.1
    with pytest.raises(ValueError):
        schema_defs.resolve_spec("AttenuationDistanceScaling", 80)
    ads = schema_defs.resolve_spec("AttenuationDistanceScaling", 123)
    assert ads.xml_type == "Real32"
    assert ads.linked is False


@pytest.mark.parametrize("schema", [133, 139])
def test_dual_shelf_filters_are_linked_and_round_trip(schema):
    values = {"OutputBusDualshelf": -5.5, "GameAuxSendDSF": -3.25}
    assert sum(spec.available_in(schema) for spec in schema_defs.SOUND_PROPERTY_LIST) == 94
    for name in values:
        with pytest.raises(ValueError, match="not supported"):
            schema_defs.resolve_spec(name, 123)
        spec = schema_defs.resolve_spec(name, schema)
        assert spec.xml_type == "Real64" and spec.linked and spec.default == 0
        assert spec.allows_rtpc and not spec.allows_modifier
        for limit in (-200, 200):
            assert schema_defs.coerce_target_value(spec, limit, schema) == limit
            with pytest.raises(ValueError, match="within"):
                schema_defs.coerce_target_value(spec, limit * 1.01, schema)

    unit = (f'<WwiseDocument SchemaVersion="{schema}"><ChildrenList>'
            f'<Sound ID="{guid(1)}"><PropertyList/></Sound></ChildrenList></WwiseDocument>')
    changes = [{"property": name, "target_value": value} for name, value in values.items()]
    sound = ET.fromstring(patch_work_unit(unit.encode(), {guid(1): changes})).find(".//Sound")
    for name, value in values.items():
        assert sound.findtext(f"PropertyList/Property[@Name='{name}']/ValueList/Value") == str(value)
    assert inspect_sound_node(sound, [], schema, names=values)["properties"] == values


@pytest.mark.parametrize("version,available", [
    ("2024.1.3.8749", False), ("2025.1.13.9318", True), ("2026.1.5.9357", True),
])
def test_dual_shelf_filters_waapi_fallback_and_inheritance(version, available):
    tool = PropertyCopyTool()
    tool._context = SimpleNamespace(wwise_version=version)
    tool._get_property_reference_names = Mock(return_value=(None, None))
    props, _ = tool._discover_copyable_fields(guid(1), "Sound")
    for field, override in [("GameAuxSendDSF", "OverrideGameAuxSends"), ("OutputBusDualshelf", "OverrideOutput")]:
        assert (field in props) is available
        assert tool._get_inheritance_override_name("property", field) == override


def test_wwu_property_copy_inspect_and_set_mixed_linked_and_inline(disk, monkeypatch, tmp_path_factory):
    cache = tmp_path_factory.mktemp("ext_cache")
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: cache)
    project_file, unit = disk
    _add_shared_defaults(
        project_file,
        ["Priority", "OverridePriority", "InitialDelay", "IsLoopingEnabled", "LoopCount", "Lowpass", "OutputBusVolume"],
    )

    # 1. Read-only inspect (no source_id needed)
    inspect_req = {
        "target": {"mode": "ids", "ids": [guid(1), guid(6)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "mode": "inspect",
            "project_file": str(project_file),
            "fields": ["property:Volume", "property:Priority", "property:OverridePriority"],
        },
    }
    ins = _execute(inspect_req)
    assert ins.success and not ins.can_fix and ins.plan["read_only"] is True
    by_id = {row["guid"]: row for row in ins.items}
    assert by_id[guid(1)]["properties"]["Volume"] == -3.25
    assert by_id[guid(6)]["properties"]["Priority"] == 50
    assert by_id[guid(6)]["properties"]["OverridePriority"] is False

    # 2. Direct mode=set across both linked (<ValueList>) and inline (Value="...") properties
    set_req = {
        "target": {"mode": "ids", "ids": [guid(6)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "mode": "set",
            "project_file": str(project_file),
            "values": {
                "property:Volume": -4.5,
                "property:Priority": 85,
                "property:OverridePriority": True,
                "property:InitialDelay": 0.25,
                "property:IsLoopingEnabled": True,
                "property:LoopCount": 3,
                "property:Lowpass": 20,
                "property:OutputBusVolume": -2.0,
            },
        },
    }
    preview = _execute(set_req)
    assert preview.success and preview.can_fix, preview.message
    assert len(preview.plan["changes"]) == 8
    plan_id = preview.plan["plan_id"]

    apply_req = {
        **set_req,
        "behavior": {"backend": "wwu", "apply_fix": True, "plan_id": plan_id},
    }
    applied = _execute(apply_req)
    assert applied.success, applied.message
    assert applied.plan["verification"] == {"changes_verified": 8, "remaining_changes": 0, "work_units_written": 1}

    # Verify exact XML serialization: linked uses <ValueList><Value>, inline uses Value="..."
    root = ET.parse(unit).getroot()
    sound6 = root.find(f".//Sound[@ID='{guid(6)}']")
    override_el = sound6.find("PropertyList/Property[@Name='OverridePriority']")
    assert override_el.get("Value") == "True" and len(override_el) == 0
    loop_el = sound6.find("PropertyList/Property[@Name='IsLoopingEnabled']")
    assert loop_el.get("Value") == "True" and len(loop_el) == 0
    prio_el = sound6.find("PropertyList/Property[@Name='Priority']")
    assert prio_el.findtext("ValueList/Value") == "85"
    delay_el = sound6.find("PropertyList/Property[@Name='InitialDelay']")
    assert float(delay_el.findtext("ValueList/Value")) == pytest.approx(0.25)

    # 3. Copy extended properties from Sound6 -> Sound7 via compare & apply
    copy_req = {
        "target": {"mode": "ids", "ids": [guid(7)]},
        "behavior": {"backend": "wwu"},
        "tool_params": {
            "mode": "apply",
            "project_file": str(project_file),
            "source_id": guid(6),
            "fields": ["property:Priority", "property:OverridePriority", "property:LoopCount"],
        },
    }
    copy_prev = _execute(copy_req)
    assert copy_prev.success and len(copy_prev.plan["changes"]) == 3
    copy_res = _execute({
        **copy_req,
        "behavior": {"backend": "wwu", "apply_fix": True, "plan_id": copy_prev.plan["plan_id"]},
    })
    assert copy_res.success, copy_res.message
    sound7 = ET.parse(unit).getroot().find(f".//Sound[@ID='{guid(7)}']")
    assert sound7.findtext("PropertyList/Property[@Name='Priority']/ValueList/Value") == "85"
    assert sound7.find("PropertyList/Property[@Name='OverridePriority']").get("Value") == "True"


def test_waapi_property_copy_digit_accessor_version_gate_and_set_inspect():
    tool = PropertyCopyTool()

    # Digit-leading accessors rejected on 2017, allowed on 2019+
    tool._context = SimpleNamespace(wwise_version="2017", connection_client=Mock())
    assert tool._can_use_waapi_accessor("3DSpatialization") is False
    tool._context = SimpleNamespace(wwise_version="2019", connection_client=Mock())
    assert tool._can_use_waapi_accessor("3DSpatialization") is True
    tool._context = SimpleNamespace(wwise_version="2024", connection_client=Mock())
    assert tool._can_use_waapi_accessor("3DPosition") is True

    # Mock WAAPI client for mode=inspect and mode=set on Wwise 2022
    tool._context = SimpleNamespace(
        wwise_version="2022",
        connection_client=Mock(),
        translator=None,
        task_coordinator=None,
        target_resolver=None,
        debug_mode=False,
    )
    state = {"{S1}": {"Volume": 0.0, "Priority": 50}}

    def fake_call(proc, args=None, options=None):
        if proc == "ak.wwise.core.object.getPropertyAndReferenceNames":
            return {"return": ["Volume", "Priority"]}
        if proc == "ak.wwise.core.object.get":
            opts = options or (args or {}).get("options") or {}
            rets = opts.get("return", [])
            objs = []
            for oid in (args or {}).get("from", {}).get("id", []):
                row = {"id": oid, "name": "S1", "type": "Sound", "path": r"\Actor-Mixer Hierarchy\Default Work Unit\S1"}
                for r in rets:
                    if r.startswith("@"):
                        prop = r.lstrip("@")
                        if prop in state.get(oid, {}):
                            row[r] = state[oid][prop]
                objs.append(row)
            return {"return": objs}
        if proc == "ak.wwise.core.object.setProperty":
            state[args["object"]][args["property"]] = args["value"]
            return {}
        if proc in ("ak.wwise.core.undo.beginGroup", "ak.wwise.core.undo.endGroup"):
            return {}
        return {}

    tool.call_waapi = Mock(side_effect=fake_call)
    tool.safe_call_waapi = Mock(side_effect=fake_call)

    # Online inspect
    ins = tool.run(
        {
            "target": {"mode": "ids", "ids": ["{S1}"]},
            "tool_params": {"mode": "inspect", "fields": ["property:Volume", "property:Priority"]},
        },
        SimpleNamespace(permission_policy=PermissionPolicy()),
    )
    assert ins.success and ins.items[0]["properties"]["Volume"] == 0.0
    assert ins.items[0]["properties"]["Priority"] == 50

    # Online direct set (preview then apply)
    set_params = {
        "target": {"mode": "ids", "ids": ["{S1}"]},
        "tool_params": {"mode": "set", "values": {"property:Volume": -6.0, "property:Priority": 80}},
    }
    prev = tool.run(set_params, SimpleNamespace(permission_policy=PermissionPolicy()))
    assert prev.success and prev.can_fix is True
    assert state["{S1}"]["Volume"] == 0.0  # dry-run did not mutate

    policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    applied = tool.run(
        {**set_params, "behavior": {"apply_fix": True, "dry_run": False}},
        SimpleNamespace(permission_policy=policy),
    )
    assert applied.success, applied.message
    assert state["{S1}"] == {"Volume": -6.0, "Priority": 80}
