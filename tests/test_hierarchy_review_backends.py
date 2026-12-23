"""Standalone Bus / concurrency calls must match on a saved project and its live equivalent."""
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.wwu_index import ACTOR
from watt.webui.page_adapter import apply_params_to_tool
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_smart_review_wwu as smart_review_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_smart_review_wwu import guid

disk = wwu_sound_properties_fixtures.disk
game = smart_review_wwu_fixtures.game
project = check_streaming_wwu_fixtures.project


def request(*numbers, project_file=None, **options):
    params = {"target": {"mode": "ids", "ids": [guid(n) for n in numbers]},
              "tool_params": {"include_descendants": False, **options},
              "behavior": {"auto_export": False}}
    if project_file:
        params["behavior"]["backend"] = "wwu"
        params["tool_params"]["project_file"] = str(project_file)
    return params


def saved(cls, path, *numbers, **options):
    tool = cls()
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("WWU attempted a WAAPI call"))
    return tool.run(request(*numbers, project_file=path, **options), None)


@pytest.mark.parametrize("cls", [CheckBusTool, CheckConcurrencyTool])
def test_offline_lookups_preserve_unsupported_rows_and_reject_mutating_requests(game, cls):
    tool = cls()
    caps = tool.get_cli_capabilities()
    assert caps["supported_backends"] == ["waapi", "wwu"] and not caps["wwu_can_fix"]
    assert not caps["can_fix"] and caps["read_only"]
    result = saved(cls, game, 1, 9, 101, 300)
    assert not result.success and not result.can_fix and result.plan["read_only"]
    assert result.plan["summary"]["issues"] == 1
    assert result.plan["summary"]["unverified"] == 3
    assert {row["reason"] for row in result.plan["unverified"]} == {
        "duplicate_object_definition", "explicit_sound_guid_required", "object_not_found",
    }
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("Unexpected WAAPI call"))
    for invalid in ({"apply_fix": True}, {"dry_run": False}, {"recover": False}, {"backend": "other"},
                    {"selected_ids": [guid(1)]}, {"plan_id": "a" * 64}, {"live_plan_id": "b" * 64}):
        params = request(1, project_file=game)
        params["behavior"].update(invalid)
        assert not tool.run(params, None).success
    assert not saved(cls, game, 1, scope="project").success
    assert not saved(cls, game, 1, include_descendants=True).success
    assert not saved(cls, game).success
    assert not tool.run({"behavior": {"backend": "wwu"}, "target": {"mode": "project"}}, None).success


def sound(number):
    return {"id": guid(number), "name": f"Sound{number}", "type": "Sound",
            "path": rf"\Actor-Mixer Hierarchy\Main\Actor\Details\Sound{number}"}


@pytest.mark.parametrize("direct_only", [True, False])
def test_effective_and_explicit_master_bus_agree_on_each_backend(game, direct_only):
    tool = CheckBusTool()
    master = {"name": "Master Audio Bus", "id": guid(201)}
    sfx = {"name": "SFX", "id": guid(202)}
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [sound(8), sound(1)]},
        {"return": [
            {"id": guid(8), "parent": {"id": guid(101)}, "@OutputBus": sfx, "@OverrideOutput": True},
            {"id": guid(1), "parent": {"id": guid(101)}, "@OutputBus": sfx,
             "@@OutputBus": master, "@OverrideOutput": False},
        ]},
    ])
    online = tool.run(request(1, 8, bus_direct_only=direct_only), None)
    offline = saved(CheckBusTool, game, 1, 8, bus_direct_only=direct_only)
    assert online.success and offline.success
    assert [online.row_func(r) for r in online.items] == [offline.row_func(r) for r in offline.items]
    for field in ("master", "targets", "correct", "inherited_skipped", "unverified"):
        assert online.plan["summary"][field] == offline.plan["summary"][field]
    assert len(offline.items) == int(not direct_only)
    assert not saved(CheckBusTool, game, 1, bus_direct_only="false").success


def test_gui_bus_option_is_explicit_and_round_trips():
    tool = CheckBusTool()
    apply_params_to_tool(tool, {"scope": "project", "bus_direct_only": True})
    assert tool.build_params_from_gui()["tool_params"]["bus_direct_only"] is True
    tool.apply_params_snapshot({"scope": "selection", "bus_direct_only": False})
    assert tool.get_params_snapshot() == {"scope": "selection", "bus_direct_only": False}
    apply_params_to_tool(tool, {"scope": "selection"})
    assert not tool.build_params_from_gui()["tool_params"]["bus_direct_only"]


@pytest.mark.parametrize("owner_limit", [True, False])
def test_concurrency_compares_sound_and_ancestor_flags_across_nested_units(game, owner_limit):
    if owner_limit:
        from .test_check_streaming_wwu import property_value
        owner = game.parent / ACTOR / "Main.wwu"
        doc = ET.parse(owner)
        property_value(doc.find(".//ActorMixer"), "UseMaxSoundPerInstance", "True")
        doc.write(owner)
    actor = {"name": "Actor", "type": "ActorMixer", "id": guid(101)}
    unit = {"name": "Details", "type": "WorkUnit", "id": guid(102)}
    tool = CheckConcurrencyTool()
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [sound(1), sound(8)]},
        {"return": [unit, actor]}, {"return": [unit, actor]},
        {"return": [
            {"id": guid(102)},
            {"id": guid(8), "@UseMaxSoundPerInstance": True, "@MaxSoundPerInstance": 50},
            {"id": guid(101), "@UseMaxSoundPerInstance": owner_limit, "@MaxSoundPerInstance": 50},
            {"id": guid(1), "@UseMaxSoundPerInstance": False, "@MaxSoundPerInstance": 50},
        ]},
    ])
    online = tool.run(request(1, 8), None)
    offline = saved(CheckConcurrencyTool, game, 1, 8)
    assert online.success and offline.success
    assert [online.row_func(r) for r in online.items] == [offline.row_func(r) for r in offline.items]
    assert len(offline.items) == int(not owner_limit)


def test_concurrency_cannot_silently_accept_partial_guid_scope():
    tool = CheckConcurrencyTool()
    tool.safe_call_waapi = Mock(return_value={"return": [sound(1)]})
    result = tool.run(request(1, 8), None)
    assert not result.success and not result.items
    tool.safe_call_waapi.assert_called_once()


@pytest.mark.parametrize("flag", [None, "False", 2])
def test_concurrency_requires_valid_flag_for_each_audio_ancestor(flag):
    tool = CheckConcurrencyTool()
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [sound(1)]},
        {"return": [{"id": guid(101), "type": "ActorMixer"}]},
        {"return": [{"id": guid(1), "@UseMaxSoundPerInstance": False},
                    {"id": guid(101), "@UseMaxSoundPerInstance": flag}]},
    ])
    result = tool.run(request(1), None)
    assert not result.success and not result.items and guid(101) in result.message


def test_wwu_output_all_includes_protected_sounds_in_log_only(game):
    tool = CheckConcurrencyTool()
    tool.log = Mock()
    for output_all in (False, True):
        tool.log.reset_mock()
        result = tool.run(request(1, 8, project_file=game, output_all=output_all), None)
        assert result.success and [item["id"] for item in result.items] == [guid(1)]
        assert any("Sound8" in call.args[0] for call in tool.log.call_args_list) == output_all
