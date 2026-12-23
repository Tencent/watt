# -*- coding: utf-8 -*-
"""Agent-facing usage_example / write_recipe contracts for CLI tools.

Copy-paste examples from tools describe must match real execution mode
(batch arrays, required fields, and serial-one-run notes).
"""

from watt.tools.add_note.tool import AddNoteTool
from watt.tools.auto_group_sfx.tool import AutoGroupSfxTool
from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.check_empty_structures.tool import CheckEmptyStructuresTool
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.platform_unrandomize.tool import PlatformUnrandomizeTool
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.scan_unreferenced.tool import ScanUnreferencedTool
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool


def test_add_note_usage_example_batches_ids_with_nonempty_content():
    tool = AddNoteTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["content"] == "type=WPN; "
    assert len(example["target"]["ids"]) >= 2
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "target.ids" in recipe
    assert "one WATT process per object" in recipe


def test_check_positioning_usage_example_has_required_match():
    tool = CheckPositioningTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["match"] == "_Local"
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "match" in recipe
    assert "not N processes" in recipe


def test_platform_unrandomize_usage_example_batches_platforms_and_ids():
    tool = PlatformUnrandomizeTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["platforms"] == ["Windows", "Android"]
    assert len(example["target"]["ids"]) >= 2
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "platforms" in recipe
    assert "one WATT process per platform" in recipe


def test_scan_unreferenced_usage_example_advertises_full_scan():
    tool = ScanUnreferencedTool()
    example = tool.get_cli_usage_example()
    assert example["target"]["mode"] == "project"
    recipe = tool.get_cli_write_recipe()
    assert "full Originals" in recipe
    assert "target does not narrow" in recipe
    schema = tool.get_param_schema()
    assert "Does not narrow" in schema["properties"]["target"]["description"]


def test_property_copy_usage_example_applies_to_many_ids():
    tool = PropertyCopyTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["mode"] == "apply"
    assert example["tool_params"]["snapshot_name"] == "template"
    assert example["tool_params"]["field_filter"] == "changed"
    assert len(example["target"]["ids"]) >= 2
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "absorb" in recipe
    assert "one process per object" in recipe


def test_smart_reference_copy_usage_example_batches_ids():
    tool = SmartReferenceCopyTool()
    example = tool.get_cli_usage_example()
    assert len(example["target"]["ids"]) >= 2
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "one category" in recipe
    assert "target.ids" in recipe


def test_check_empty_structures_usage_example_limits_event_scope():
    tool = CheckEmptyStructuresTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["event_scope"] == "selection"
    assert tool.validate_params(example) == (True, "")
    recipe = tool.get_cli_write_recipe()
    assert "event_scope defaults to selection" in recipe
    schema = tool.get_param_schema()
    assert "full Events tree" in schema["properties"]["tool_params"]["properties"]["event_scope"]["description"]


def test_check_concurrency_write_recipe_warns_against_project_and_fanout():
    tool = CheckConcurrencyTool()
    example = tool.get_cli_usage_example()
    assert example["target"]["mode"] == "selection"
    assert example["tool_params"]["scope"] == "selection"
    recipe = tool.get_cli_write_recipe()
    assert "full Actor-Mixer" in recipe
    assert "not N processes" in recipe


def test_auto_group_sfx_write_recipe_mentions_descendants_default():
    tool = AutoGroupSfxTool()
    recipe = tool.get_cli_write_recipe()
    assert "selected_and_descendants" in recipe
    assert "target.ids" in recipe
    schema = tool.get_param_schema()
    assert "nested" in schema["properties"]["tool_params"]["properties"]["scope"]["description"]


def test_smart_review_suite_write_recipe_is_one_run():
    tool = SmartReviewSuiteTool()
    recipe = tool.get_cli_write_recipe()
    assert "one `tools run smart_review_suite`" in recipe
    assert "per rule" in recipe


def test_base_target_schema_says_batch_one_run():
    from watt.tools.check_loudness.tool import CheckLoudnessTool

    schema = CheckLoudnessTool().get_param_schema()
    target = schema["properties"]["target"]
    assert "one tools run" in target["description"]
    assert "not N processes" in target["properties"]["ids"]["description"]
    assert "not N processes" in target["properties"]["paths"]["description"]
