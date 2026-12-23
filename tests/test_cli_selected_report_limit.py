"""A capped CLI review report must still show the rows the user selected."""
from unittest.mock import Mock

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.agent.schemas import DEFAULT_ITEM_LIMIT
from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from .test_cli_runner_contract import _runtime
from .test_cli_smart_review_suite import SOUND, _ready_tool
from .test_smart_review_approval import STREAM, _bus, _stream, _volume
from .test_volume_waapi_readback import Faders


def run_review(tmp_path, count, selected, *, apply=False, output_all=False):
    faders = Faders(count)
    tool = SmartReviewSuiteTool()
    tool.t = lambda key, *args: key
    tool.log = tool.update_progress = Mock()
    tool.begin_undo_group = Mock(return_value=None)
    tool._resolve_target_objects = Mock(return_value=faders.objects)

    def read(uri, args):
        if args["from"].get("ofType") == ["Project"]:
            return {"return": [{"id": "P", "filePath": str(tmp_path / "Game.wproj")}]}
        return faders.read(uri, args)

    tool.safe_call_waapi = read
    tool.call_waapi = faders.write
    policy = PermissionPolicy(allow_write=apply, yes=apply, dry_run=not apply)
    runtime = _runtime(tool, policy=policy)
    runtime.get_client = lambda: object()
    ids = list(faders.levels)
    params = {
        "target": {"mode": "ids", "ids": ids},
        "tool_params": {"include_children": False, "check_bus": False,
                        "check_streaming": False, "check_concurrency": False},
        "behavior": {"apply_fix": apply},
        "output": {"all": output_all},
    }
    if selected is not None:
        params["behavior"]["selected_ids"] = [ids[index] + "|Volume" for index in selected]
    data = HeadlessToolRunner(runtime).run_tool(tool.tool_id, params)
    assert data["success"]
    assert faders.writes == ([ids[index] for index in sorted(selected)] if apply else [])
    return data


def test_selected_last_row_survives_default_cli_cap(tmp_path):
    count = DEFAULT_ITEM_LIMIT + 1
    result = run_review(tmp_path, count, [count - 1])
    assert result["total_items"] == result["summary"]["items"] == count
    assert result["items_truncated"] and len(result["items"]) == DEFAULT_ITEM_LIMIT
    assert result["items"][-1]["smart_review_suite_header_name"] == f"Sound{count - 1}"
    assert len(result["plan"]["changes"]) == 1
    assert result["plan"]["changes"][0]["guid"].endswith(f"{count - 1:012d}}}")


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize(("limit", "output_all", "selected", "visible"), [
    (3, False, [5, 2], [0, 2, 5]),
    (3, False, [4, 3, 2, 1], [1, 2, 3]),
    (3, False, [1, 0], [0, 1, 2]),
    (3, True, [5], [0, 1, 2, 3, 4, 5]),
    (6, False, [5], [0, 1, 2, 3, 4, 5]),
])
def test_cli_cap_preserves_relative_report_order(tmp_path, monkeypatch, apply, limit, output_all, selected, visible):
    monkeypatch.setattr("watt.agent.runner.DEFAULT_ITEM_LIMIT", limit)
    result = run_review(tmp_path, 6, selected, apply=apply, output_all=output_all)
    assert [row["smart_review_suite_header_name"] for row in result["items"]] == [f"Sound{i}" for i in visible]
    assert result.get("items_truncated", False) == (len(visible) < 6)
    for row, index in zip(result["items"], visible):
        expected = ("verified" if apply else "") if index in selected else "not_selected"
        assert row["smart_review_suite_header_status"] == expected
    assert len(result["plan"]["changes"]) == min(len(selected), limit)


def test_unrestricted_preview_keeps_first_rows(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.agent.runner.DEFAULT_ITEM_LIMIT", 2)
    result = run_review(tmp_path, 5, None)
    assert [row["smart_review_suite_header_name"] for row in result["items"]] == ["Sound0", "Sound1"]


def test_cap_matches_property_not_just_sound_id(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.agent.runner.DEFAULT_ITEM_LIMIT", 1)
    monkeypatch.setattr(CheckVolumeTool, "_run_core", Mock(return_value=_volume()))
    monkeypatch.setattr(CheckBusTool, "_run_core", Mock(return_value=_bus()))
    monkeypatch.setattr(CheckStreamingTool, "_run_core", Mock(return_value=_stream()))
    tool, writes, _ = _ready_tool()
    tool.t = lambda key, *args: key
    tool.safe_call_waapi = Mock(return_value={"return": [{"id": "P", "filePath": str(tmp_path / "Game.wproj")}]})
    runtime = _runtime(tool)
    runtime.get_client = lambda: object()
    data = HeadlessToolRunner(runtime).run_tool(tool.tool_id, {
        "target": {"mode": "ids", "ids": [SOUND["id"]]},
        "tool_params": {"check_concurrency": False},
        "behavior": {"selected_ids": [STREAM]},
    })
    assert data["success"] and not writes and data["total_items"] == 3
    assert data["plan"]["changes"][0]["row_id"] == STREAM
    assert data["items"][0]["smart_review_suite_header_rule"] == "smart_review_suite_rule_streaming"
