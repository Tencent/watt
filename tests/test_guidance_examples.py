"""Check every Agent example against real preflight without connecting to Wwise or VCS."""
from contextlib import closing
import json
import wave

from watt.agent.guidance_examples import task_examples
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime

from .test_cli_bank_preview import _bank
from .test_wwu_index import guid, write_project


def test_task_examples_cover_offline_tools_and_validate_preview_requests(tmp_path):
    project = write_project(tmp_path / "Audio Project")
    bank = _bank(tmp_path / "Weather.bnk", 123)
    recording = tmp_path / "Rain_01.wav"
    with wave.open(str(recording), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(960))

    with closing(AgentRuntime(connect_waapi=False, artifact_dir=tmp_path / "reports")) as runtime:
        runner = HeadlessToolRunner(runtime)
        tools = [row for row in runner.list_tools() if row["source"] == "builtin"]
        supported = {
            row["tool_id"] for row in tools if "wwu" in (row["cli_capabilities"].get("supported_backends") or ())
        }
        assert len(supported) == 18
        counts = {"wwu": 0, "waapi": 0, "standalone": 0}
        for row in tools:
            key = row["tool_id"]
            examples = runner.describe_tool(key, compact=True)["guidance"]["examples"]
            assert examples == task_examples(key)
            assert bool(examples) == row["cli_supported"], key
            assert ("wwu" in examples) == (key in supported), key
            assert examples == json.loads(json.dumps(examples))
            tool = runtime.manager.create_execution_tool(key)
            for scenario, params in examples.items():
                options = params["tool_params"]
                backend = params.get("behavior", {}).get("backend", "standalone")
                counts[backend] += 1
                assert backend in row["backends"]
                if backend == "standalone":
                    assert set(params) == {"tool_params"}
                    if key == "file_drop_detect":
                        assert options["mode"] == "bank_preview"
                        options["file_paths"] = [str(bank)]
                    elif key == "bank_consistency_scan":
                        assert not options["alert_on_anomaly"]
                        options["root_path"] = str(tmp_path)
                    elif key == "p4_asset_diff" and scenario == "git":
                        assert options["vcs"] == "git"
                        options["p4_workspace"] = str(tmp_path)
                elif backend == "waapi":
                    assert scenario == "waapi"
                    assert key in ("auto_group_sfx", "find_bank")
                else:
                    assert params["behavior"] == {"backend": "wwu"}
                    assert options["project_file"].endswith(".wproj")
                    options["project_file"] = str(project)
                    target = params.get("target", {})
                    if target.get("mode") == "ids":
                        assert target["ids"] == [guid(1)]
                        target["ids"] = [guid(102)]
                    if key == "find_bank":
                        assert options["bank_file"].endswith(".bnk")
                        options["bank_file"] = str(bank)
                    if options.get("mode") == "wizard":
                        assert options["inputs"][0].endswith(".wav")
                        options["inputs"] = [str(recording)]
                valid, error = tool.validate_params(params)
                assert valid, (key, scenario, error)
                action = runner.describe_tool(key, params, compact=True)["resolved"]
                assert action["operation"] == "run" and action["backend"] == backend, (key, scenario)
                assert action["requires_wwise"] is (backend == "waapi"), (key, scenario)
                assert action["flags"] == (["--allow-vcs", "--yes"] if key == "p4_asset_diff" else [])
                assert action["permissions"] == (["vcs"] if key == "p4_asset_diff" else [])
                assert action["effects"] == (["report_file"] if key == "export_list" else []), (key, scenario)
        assert counts == {"wwu": 20, "waapi": 2, "standalone": 5}


def test_specialized_preview_tasks_are_distinct_and_reusable():
    props = task_examples("property_copy")
    assert props["wwu"]["tool_params"]["mode"] == "inspect"
    assert props["wwu_set"]["tool_params"]["mode"] == "set"
    assert props["wwu_set"]["tool_params"]["values"] == {"property:Volume": -6}
    props["wwu"]["target"]["ids"].clear()
    assert task_examples("property_copy")["wwu"]["target"]["ids"]
    assert task_examples("smart_reference_copy")["wwu_wizard"]["tool_params"]["mode"] == "wizard"
    assert task_examples("file_drop_detect")["bank_preview"]["tool_params"]["file_paths"][0].endswith(".bnk")
    assert task_examples("auto_group_sfx")["waapi"]["tool_params"]["auto_move"] is False
    revisions = task_examples("p4_asset_diff")["revisions"]["tool_params"]
    assert revisions["mode"] == "scan" and revisions["compare_mode"] == "revisions"
    assert revisions["base_rev"] != revisions["target_rev"]
    history = task_examples("p4_asset_diff")["history"]["tool_params"]
    assert history["mode"] == "history" and not {"base_rev", "target_rev"}.intersection(history)
    assert task_examples("sound_position_preview") == {}
    assert task_examples("custom_plugin") == {}
