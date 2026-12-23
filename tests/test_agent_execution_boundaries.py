"""Exercise the live-only and GUI-only CLI boundaries without an editor, UI or network."""
from contextlib import nullcontext
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent import cli
from watt.agent.errors import ExitCode
from watt.agent.runtime import AgentRuntime
from watt.tools.sound_position_preview.tool import SoundPositionPreviewTool

from .test_cli_auto_group_sfx import _LiveTree
from .test_wwu_index import guid


def _forbidden(*args, **kwargs):
    pytest.fail("A CLI boundary test cannot connect to a live editor or perform writes")


@pytest.mark.parametrize("move", [False, True])
def test_auto_group_cli_dry_run_through_read_only_client(monkeypatch, capfd, tmp_path, move):
    tree = _LiveTree()
    tree.sounds = [tree.child(guid(101), "Step_01"), tree.child(guid(102), "Step_02")]
    ids = [s["id"] for s in tree.sounds]
    project = {"id": guid(1), "filePath": str(tmp_path / "Preview.wproj")}

    def read(uri, args, **kwargs):
        if uri != "ak.wwise.core.object.get":
            _forbidden()
        if args["from"] == {"ofType": ["Project"]}:
            return {"return": [project]}
        if args["from"] == {"id": ids}:
            return {"return": deepcopy(tree.sounds)}
        return tree.read(uri, args)

    def connect(runtime):
        client = SimpleNamespace(call=read)
        runtime.connection_manager = SimpleNamespace(
            client=client, wwise_version_year="2023", current_project_file_path=project["filePath"],
            get_capabilities=lambda: None, shutdown=lambda: None,
        )
        runtime.manager.update_client(client)
        return True

    monkeypatch.setattr(AgentRuntime, "_ensure_connection_manager", _forbidden)
    monkeypatch.setattr(AgentRuntime, "connect_waapi", connect)
    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", nullcontext)
    params = {"target": {"mode": "ids", "ids": ids}, "behavior": {"backend": "waapi"},
              "tool_params": {"scope": "selected", "auto_move": move}}
    code = cli.main(["tools", "run", "auto_group_sfx", "--params-json", json.dumps(params),
                     "--artifact-dir", str(tmp_path)])
    result = json.loads(capfd.readouterr().out)
    assert code == result["exit_code"] == 0 and result["ok"] and result["dry_run"], result
    assert result["plan"]["auto_move"] is move and result["plan"]["groups"] == 1
    assert result["plan"]["live_plan_id"]
    item, = result["items"]
    assert item["Group"] == "Step" and item["Members"] == "Step_01, Step_02"
    assert item["Destination"] == tree.parent["path"] + r"\Step"
    assert item["Status"] == "planned" and item["Moved"] == "0"
    assert any(q.get("transform") == [{"select": ["children"]}] for q in tree.queries)


def test_sound_position_cli_rejects_before_connection(monkeypatch, capfd, tmp_path):
    monkeypatch.setattr(AgentRuntime, "connect_waapi", _forbidden)
    monkeypatch.setattr(cli, "exclusive_cli_waapi_lock", _forbidden)
    code = cli.main(["tools", "run", "sound_position_preview", "--artifact-dir", str(tmp_path)])
    result = json.loads(capfd.readouterr().out)
    assert code == result["exit_code"] == ExitCode.TOOL_UNSUPPORTED
    assert result["error"]["code"] == "TOOL_UNSUPPORTED" and "GUI" in result["error"]["message"]
    assert not result["ok"] and not result.get("run_id")


def test_sound_position_panel_filters_selection_and_imports_without_playback(monkeypatch):
    tool = SoundPositionPreviewTool()
    assert tool.has_custom_button_row() and tool.has_custom_output() and not tool.show_auto_fix()
    objects = [
        {"name": "Play_Dock", "type": "Event", "id": guid(201), "path": r"\Events\Play_Dock"},
        {"name": "Surf", "type": "ActorMixer", "id": guid(101), "path": r"\Actor-Mixer Hierarchy\Surf"},
        {"name": "Master", "type": "Bus", "id": guid(401)},
        {"name": "Rejected", "type": "Sound", "id": guid(103)},
    ]
    monkeypatch.setattr(tool, "get_selected_objects", lambda: objects)
    assert tool.import_selected_objects() == []
    tool._panel = Mock(spec=["cleanup"])
    engine = tool._sound_engine = Mock(spec=["register_game_object"])
    engine.register_game_object.side_effect = [True, True, False]
    rows = tool.import_selected_objects()
    assert [(r["name"], r["event"], r["wwise_object_id"]) for r in rows] == [
        ("Play_Dock", "Play_Dock", guid(201)), ("Surf", "", guid(101))
    ]
    calls = engine.register_game_object.call_args_list
    assert [c.args[0] for c in calls] == ["Play_Dock", "Surf", "Rejected"]
    assert all(c.kwargs["position"] == (0, 0, 0) for c in calls)
    tool.cleanup()
    tool._panel.cleanup.assert_called_once_with()
