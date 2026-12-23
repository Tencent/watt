# -*- coding: utf-8 -*-
"""Tests for top-level bus review."""

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from watt.tools.base_tool import ToolContext
from watt.tools.check_bus.tool import CheckBusTool


MASTER_AUDIO_BUS_ID = "{1514A4D8-1DA6-412A-A17E-75CA0C2149F3}"


def _run_bus_check(return_data):
    tool = CheckBusTool()
    logs = []
    calls = []

    def fake_safe_call(*args, **kwargs):
        calls.append((args, kwargs))
        return {"return": [return_data]}

    tool.safe_call_waapi = fake_safe_call
    tool.update_progress = lambda *args, **kwargs: None
    tool.log = lambda message, page=None: logs.append(str(message))
    result = tool._run_core(
        [{"id": "obj-1", "name": "Explosion", "type": "Sound", "path": "\\Actor-Mixer Hierarchy\\Explosion"}]
    )
    return result, logs, calls


def test_master_audio_bus_id_is_reported_as_direct_route():
    result, logs, _calls = _run_bus_check(
        {
            "id": "obj-1",
            "name": "Explosion",
            "type": "Sound",
            "path": "\\Actor-Mixer Hierarchy\\Explosion",
            "@OutputBus": {
                "id": MASTER_AUDIO_BUS_ID,
                "name": "Master Audio Bus",
                "path": "\\Master-Mixer Hierarchy\\Default Work Unit\\Master Audio Bus",
            },
            "@OverrideOutput": True,
            "parent": {"id": "parent-1"},
        }
    )

    assert len(result.items) == 1
    assert result.items[0]["bus_name"] == "Master Audio Bus"
    assert "Master Audio Bus" in "\n".join(logs)


@pytest.mark.parametrize("version", ["2025.1.13.9318", "2026.1.5.9357"])
def test_main_audio_bus_name_only_fallback_for_new_projects(version):
    tool = CheckBusTool()
    tool._context = ToolContext(wwise_version_getter=lambda: version)
    main = r"\Busses\Default Work Unit\Main Audio Bus"
    assert tool._is_master_audio_bus({"name": "Main Audio Bus"})
    assert tool._is_master_audio_bus({"path": main})
    assert tool._is_master_audio_bus(main)
    assert tool._is_master_audio_bus("Master Audio Bus")
    assert not tool._is_master_audio_bus({"id": "custom", "name": "Main Audio Bus"})
    assert not tool._is_master_audio_bus(main + r"\SFX")
    tool._context = ToolContext(wwise_version_getter=lambda: "2024")
    assert not tool._is_master_audio_bus("Main Audio Bus")


def test_master_audio_bus_guid_string_is_reported_as_direct_route():
    result, logs, _calls = _run_bus_check({
        "id": "obj-1",
        "name": "Explosion",
        "type": "Sound",
        "path": "\\Actor-Mixer Hierarchy\\Explosion",
        "@OutputBus": MASTER_AUDIO_BUS_ID,
        "@OverrideOutput": True,
        "parent": {"id": "parent-1"},
    })

    assert len(result.items) == 1
    assert result.items[0]["bus_name"] == MASTER_AUDIO_BUS_ID
    assert MASTER_AUDIO_BUS_ID in "\n".join(logs)


def test_non_master_bus_log_shows_actual_bus():
    result, logs, _calls = _run_bus_check({
        "id": "obj-1",
        "name": "Explosion",
        "type": "Sound",
        "path": "\\Actor-Mixer Hierarchy\\Explosion",
        "@OutputBus": {"id": "bus-sfx", "name": "SFX Bus", "path": "\\Master-Mixer Hierarchy\\SFX Bus"},
        "@OverrideOutput": True,
        "parent": {"id": "parent-1"},
    })

    assert result.items == []
    assert "SFX Bus" in "\n".join(logs)


def test_query_requests_effective_output_bus_for_actual_bus_display():
    _result, _logs, calls = _run_bus_check({
        "id": "obj-1",
        "name": "Explosion",
        "type": "Sound",
        "path": "\\Actor-Mixer Hierarchy\\Explosion",
        "@@OutputBus": {"id": "bus-sfx", "name": "SFX Bus"},
        "@OverrideOutput": False,
        "parent": {"id": "parent-1"},
    })

    return_fields = calls[0][0][1]["options"]["return"]
    assert "@@OutputBus" in return_fields
    assert "OutputBus" not in return_fields


def test_effective_master_audio_bus_is_reported_even_without_override():
    result, logs, _calls = _run_bus_check({
        "id": "obj-1",
        "name": "Explosion",
        "type": "Sound",
        "path": "\\Actor-Mixer Hierarchy\\Explosion",
        "@@OutputBus": {"id": MASTER_AUDIO_BUS_ID, "name": "Master Audio Bus"},
        "@OverrideOutput": False,
        "parent": {"id": "parent-1"},
    })

    assert len(result.items) == 1
    assert result.items[0]["bus_name"] == "Master Audio Bus"
    assert "Master Audio Bus" in "\n".join(logs)


def _sound(i):
    return {"id": f"{{A0000000-1111-2222-3333-{i:012d}}}", "name": f"Sound {i}", "type": "Sound"}


def _direct(obj, bus=MASTER_AUDIO_BUS_ID):
    return {"id": obj["id"], "@OverrideOutput": True, "@OutputBus": bus, "parent": {"id": "parent"}}


def _tool(*responses):
    tool = CheckBusTool()
    tool.safe_call_waapi = Mock(side_effect=responses)
    tool.log = Mock()
    tool.update_progress = Mock()
    return tool


def test_project_batches_guid_queries_and_preserves_order_on_wwise_2017():
    objects = [_sound(i) for i in range(231)]
    root = r"\Actor-Mixer Hierarchy\Music"
    lookup = ToolContext(wwise_version_getter=lambda: "2017.1.9")
    mapper = Mock(wraps=lookup.get_property_name)
    tool = _tool()
    tool._context = ToolContext(get_property_name=mapper)
    batches = []

    def read(uri, args):
        assert uri == "ak.wwise.core.object.get"
        if args.get("transform"):
            assert args["from"] == {"path": [root]}
            return {"return": objects + [
                dict(objects[0], id=objects[0]["id"].lower().strip("{}")),
                {"id": "src", "type": "AudioFileSource"}, {"id": "wu", "type": "WorkUnit"},
                {"id": "sine", "name": "Wwise Sine", "type": "SourcePlugin"},
            ]}
        ids = args["from"]["id"]
        batches.append(ids)
        fields = args["options"]["return"]
        assert {"@OutputBus", "@@OutputBus", "@OverrideOutput", "@@OverrideOutput", "parent"} <= set(fields)
        assert all("." not in field for field in fields)
        return {"return": [_direct({"id": guid.strip("{}").lower()}) for guid in reversed(ids)]}

    tool.safe_call_waapi = read
    result = tool.run({"target": {"mode": "project", "root": root}}, SimpleNamespace())
    assert result.success and [item["obj"] for item in result.items] == objects
    assert [len(batch) for batch in batches] == [100, 100, 31]
    assert [guid for batch in batches for guid in batch] == [obj["id"] for obj in objects]
    assert mapper.call_args_list == [call("OutputBus"), call("OverrideOutput")]


@pytest.mark.parametrize("direct_only,expected", [(False, [1, 2, 3]), (True, [2, 3])])
def test_local_placeholders_do_not_mask_inheritance_or_trigger_false_positives(direct_only, expected):
    objects = [_sound(i) for i in range(5)]
    first = {**_direct(objects[0]), "@OverrideOutput": False, "@@OverrideOutput": True,
             "@@OutputBus": r"\Master-Mixer Hierarchy\Master Audio Bus\SFX"}
    second = {**_direct(objects[1], "SFX"), "@OverrideOutput": False, "@@OutputBus": MASTER_AUDIO_BUS_ID}
    top_level = {**_direct(objects[3]), "@OverrideOutput": False, "parent": None}
    rows = [first, second, _direct(objects[2]), top_level, _direct(objects[4], "Master Audio Bus Copy")]
    result = _tool({"return": rows})._run_core(objects, direct_only=direct_only)
    assert result.success and [item["obj"] for item in result.items] == [objects[i] for i in expected]
    assert result.plan["summary"]["inherited_skipped"] == (2 if direct_only else 0)


def test_legacy_batch_fallback_uses_mapped_names_and_cannot_prove_inherited_output():
    objects = [_sound(i) for i in range(2)]
    rows = [{"id": obj["id"], "parent": {"id": "parent"}, "@LegacyBus": MASTER_AUDIO_BUS_ID,
             "@LegacySwitch": i == 0} for i, obj in enumerate(objects)]
    tool = _tool(None, {"return": rows})
    tool._context = ToolContext(get_property_name={"OutputBus": "LegacyBus",
                                                  "OverrideOutput": "LegacySwitch"}.get)
    result = tool._run_core(objects)
    assert not result.success and [item["obj"] for item in result.items] == [objects[0]]
    assert result.plan["unverified"][0]["guid"] == objects[1]["id"]
    first, second = [c.args[1] for c in tool.safe_call_waapi.call_args_list]
    assert first["from"]["id"] == second["from"]["id"] == [obj["id"] for obj in objects]
    assert {"@@LegacyBus", "@@LegacySwitch"} <= set(first["options"]["return"])
    assert {"@LegacyBus", "@LegacySwitch"} <= set(second["options"]["return"])
    assert all(not field.startswith("@@") for field in second["options"]["return"])


def test_subset_retries_only_missing_ids_without_dropping_or_duplicating_rows():
    objects = [_sound(i) for i in range(5)]
    tool = _tool({"return": [_direct(objects[i]) for i in (4, 2, 0)]},
                 {"return": [_direct(objects[i]) for i in (3, 1)]})
    result = tool._run_core(objects)
    assert result.success and [item["obj"] for item in result.items] == objects
    assert tool.safe_call_waapi.call_args_list[1].args[1]["from"]["id"] == [
        objects[1]["id"], objects[3]["id"]]


def test_incomplete_duplicates_or_unreadable_fields_stay_unverified():
    objects = [_sound(i) for i in range(6)]
    rows = [_direct(objects[4]), _direct(objects[0]), _direct(objects[1]),
            _direct({"id": objects[1]["id"].lower().strip("{}")}, "SFX"),
            _direct(objects[2], None), {**_direct(objects[3]), "@OverrideOutput": "false"}]
    tool = _tool({"return": rows}, {"return": []})
    result = tool._run_core(objects)
    assert not result.success and "4 unverified" in result.message
    assert [item["obj"] for item in result.items] == [objects[0], objects[4]]
    assert [item["reason"] for item in result.plan["unverified"]] == [
        "duplicate_response_id", "missing_output_bus", "invalid_override", "missing_response"]
    assert tool.safe_call_waapi.call_args_list[1].args[1]["from"]["id"] == [objects[5]["id"]]


@pytest.mark.parametrize("response", [None, {}, {"return": []}, {"return": [None]},
                                      {"return": [{"id": "foreign"}]}, RuntimeError("transport")])
def test_failed_queries_are_bounded_and_do_not_report_a_clean_scan(response):
    tool = _tool(*([response] * 4))
    result = tool._run_core([_sound(i) for i in range(198)])
    assert not result.success and not result.items and "unverified" in result.message
    assert result.plan["summary"]["unverified"] == 198
    assert tool.safe_call_waapi.call_count <= 4
    assert all(len(c.args[1]["from"]["id"]) >= 98 for c in tool.safe_call_waapi.call_args_list)
    tool.update_progress.assert_called_with(0, 0, None)


def test_cancelled_during_batch_stops_immediately_and_discards_partial_findings():
    tool = _tool()

    def read(uri, args):
        if args["from"]["id"][0] == _sound(0)["id"]:
            return {"return": [_direct({"id": guid}) for guid in args["from"]["id"]]}
        tool.cancel()
        return None

    tool.safe_call_waapi = Mock(side_effect=read)
    result = tool._run_core([_sound(i) for i in range(270)])
    assert not result.success and not result.items and "cancelled" in result.message
    assert tool.safe_call_waapi.call_count == 2
    tool.update_progress.assert_called_with(0, 0, None)


@pytest.mark.parametrize("include", [True, False])
def test_shared_resolver_keeps_roots_and_groups_descendant_requests(include):
    roots = [_sound(0), _sound(1)]
    resolver = Mock()
    resolver.resolve.return_value = roots
    expected = roots + ([_sound(2)] if include else [])
    responses = [{"return": [roots[0], _sound(2)]}] if include else []
    tool = _tool(*responses, {"return": [_direct(obj) for obj in expected]})
    result = tool.run({"target": {"mode": "selection"}, "tool_params": {"include_descendants": include}},
                      SimpleNamespace(tool_context=ToolContext(target_resolver=resolver)))
    assert result.success and [item["obj"] for item in result.items] == expected
    assert tool.safe_call_waapi.call_count == 1 + int(include)
    if include:
        request = tool.safe_call_waapi.call_args_list[0].args[1]
        assert request["from"]["id"] == [obj["id"] for obj in roots]
        assert request["transform"] == [{"select": ["descendants"]}]


@pytest.mark.parametrize("responses", [
    [None], [{"return": [{}]}], [{"return": [_sound(0)]}, None],
])
def test_unverified_scope_never_produces_clean_result(responses):
    tool = _tool(*responses)
    result = tool.run({"target": {"mode": "ids", "ids": [_sound(0)["id"]]}}, None)
    assert not result.success and "Unverified" in result.message and not result.items


def test_explicit_guid_scope_chunks_root_lookup_and_descendant_queries_too():
    objects = [_sound(i) for i in range(105)]
    resolver = Mock()
    resolver.resolve.side_effect = [objects[:100][::-1], objects[100:][::-1]]
    tool = _tool({"return": []}, {"return": []}, {"return": [_direct(o) for o in objects[:100]]},
                 {"return": [_direct(o) for o in objects[100:]]})
    target = {"mode": "ids", "ids": [o["id"] for o in objects]}
    result = tool.run({"target": target}, SimpleNamespace(tool_context=ToolContext(target_resolver=resolver)))
    assert result.success and [item["obj"] for item in result.items] == objects
    assert [len(c.args[0]["ids"]) for c in resolver.resolve.call_args_list] == [100, 5]
    assert [len(c.args[1]["from"]["id"]) for c in tool.safe_call_waapi.call_args_list] == [100, 5, 100, 5]


def test_waapi_cancellation_exception_stops_the_remaining_batches():
    tool = _tool(RuntimeError("Operation cancelled"))
    result = tool._run_core([_sound(i) for i in range(220)])
    assert not result.success and not result.items and "cancelled" in result.message
    assert tool.safe_call_waapi.call_count == 1
