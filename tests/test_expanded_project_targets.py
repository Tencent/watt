"""An already expanded project scope must not fan out into per-object queries."""
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.targeting import TargetResolver
from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.utils import ToolResult


TOOLS = [CheckVolumeTool, CheckPositioningTool, CheckMonoTool, CheckLoudnessTool]
ROOT = r"\Actor-Mixer Hierarchy\Root"
FOLDER = dict(id="folder", name="Group", type="Folder", path=ROOT + r"\Group")
SOUNDS = [dict(id=f"s{i}", type="Sound", name=f"Asset{i}", path=FOLDER["path"] + f"\\Asset{i}")
          for i in range(210)]


def project(tool_type, response, **options):
    tool = tool_type()
    tool.log = tool.update_progress = Mock()
    tool.safe_call_waapi = Mock(return_value=response)
    tool._run_core = Mock(return_value=ToolResult(True, "ok"))
    if tool_type is CheckPositioningTool:
        options.update(match="Asset", match_mode="prefix", expected="2D")
    result = tool.run({"target": {"mode": "project", "root": ROOT}, "tool_params": options},
                      ToolExecutionContext(headless=True))
    assert tool.safe_call_waapi.call_count == 1
    request = tool.safe_call_waapi.call_args.args[1]
    assert request["from"] == {"path": [ROOT]} and request["transform"] == [{"select": ["descendants"]}]
    return result, tool


@pytest.mark.parametrize("tool_type", TOOLS)
def test_one_query_for_project_with_duplicate_sound(tool_type):
    result, tool = project(tool_type, {"return": [FOLDER, *SOUNDS, dict(SOUNDS[0], id="S0")]})
    assert result.success, result.message
    args = tool._run_core.call_args.args
    if tool_type is CheckVolumeTool:
        assert args[0] == [FOLDER, *SOUNDS]
    elif tool_type is CheckPositioningTool:
        assert args[0] == SOUNDS
    else:
        assert args[1] == len(SOUNDS)


@pytest.mark.parametrize("tool_type", TOOLS)
@pytest.mark.parametrize("bad", [None, {}, {"error": "failed", "return": []}, {"return": [{}]},
                                  {"return": [FOLDER, dict(FOLDER, name="Changed")]}])
def test_missing_or_ambiguous_results_never_reach_processing(tool_type, bad):
    result, tool = project(tool_type, bad)
    assert not result.success
    tool._run_core.assert_not_called()


def test_resolver_rejects_error_even_when_empty_list_is_present():
    with pytest.raises(AgentError):
        TargetResolver._query_rows({"error": "incomplete", "return": []}, "project")


def test_descendants_only_excludes_resolved_top_level_self():
    direct = dict(SOUNDS[0], path=ROOT + r"\Asset0")
    result, tool = project(CheckVolumeTool, {"return": [direct, FOLDER, *SOUNDS[1:]]},
                           check_selected=False, check_children=True)
    assert result.success
    assert tool._run_core.call_args.args[0] == SOUNDS[1:]


@pytest.mark.parametrize("tool_type", TOOLS)
def test_sound_leaves_need_no_descendant_requests(tool_type):
    tool = tool_type()
    tool.log = tool.update_progress = Mock()
    tool.safe_call_waapi = Mock(side_effect=AssertionError("unexpected descendant read"))
    if tool_type is CheckVolumeTool:
        rows = tool._collect_objects(SOUNDS, True, True, None)
    elif tool_type is CheckPositioningTool:
        rows = tool._match_objects(SOUNDS, "prefix", "Asset", None)
    elif tool_type is CheckMonoTool:
        rows = tool._find_sounds(SOUNDS, True)
    else:
        rows = tool._find_sounds(SOUNDS, None)
    assert rows == SOUNDS
    tool.safe_call_waapi.assert_not_called()
