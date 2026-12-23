"""Offline WebUI requests, plan confirmation and complete table exports."""
import csv
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from watt.agent.schemas import DEFAULT_ITEM_LIMIT
from watt.tools.add_note.tool import AddNoteTool
from watt.tools.check_bus.tool import CheckBusTool
from watt.tools.check_concurrency.tool import CheckConcurrencyTool
from watt.tools.check_empty_structures.tool import CheckEmptyStructuresTool
from watt.tools.export_list.tool import ExportListTool
from watt.tools.property_copy.tool import PropertyCopyTool
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from watt.tools.utils import ToolResult
from watt.webui.api import ShellApi
from watt.webui.page_adapter import apply_params_to_tool
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_empty_offline as empty_offline_fixtures
from . import test_property_copy_wwu as property_copy_wwu_fixtures
from . import test_reference_package as reference_package_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from . import test_smart_review_wwu as smart_review_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid
from .test_gui_run_pilot import _runtime_stub
from .test_property_copy_wwu import params as property_params
from .test_reference_package import clone_request
from .test_smart_reference_offline import params as reference_params

commit = reference_package_fixtures.commit
disk = wwu_sound_properties_fixtures.disk
empties = empty_offline_fixtures.project
game = smart_review_wwu_fixtures.game
project = check_streaming_wwu_fixtures.project
sample = smart_reference_offline_fixtures.sample
saved = property_copy_wwu_fixtures.saved
voice = reference_package_fixtures.voice


@pytest.mark.parametrize("kind", [CheckBusTool, CheckConcurrencyTool])
def test_wwu_hierarchy_review_uses_explicit_ids_instead_of_online_project_scope(kind):
    runtime = _runtime_stub()
    tool = kind()
    params = {"scope": "project", "target": {"mode": "ids", "ids": [guid(1)]},
              "behavior": {"backend": "wwu"}, "tool_params": {"project_file": "copy.wproj"}}
    if kind == CheckBusTool:
        params["bus_direct_only"] = True
        params["tool_params"]["include_descendants"] = False
    apply_params_to_tool(tool, params, runtime, None)
    mapped = runtime._merged_cli_params(tool, None, params)
    assert mapped["target"] == params["target"]
    assert "scope" not in mapped["tool_params"] and not mapped["behavior"]["apply_fix"]
    if kind == CheckBusTool:
        assert mapped["tool_params"]["bus_direct_only"] and not mapped["tool_params"]["include_descendants"]


def test_saved_suite_retains_rule_switches_and_requires_checked_fields(disk):
    project, _ = disk
    tool = SmartReviewSuiteTool()
    runtime = _preview(tool, {
        "include_selected": False, "include_children": True, "streaming_threshold": 15,
        "check_volume": True, "check_streaming": False, "check_bus": False, "check_concurrency": False,
        "target": {"mode": "ids", "ids": [guid(1)]}, "tool_params": {"project_file": str(project)},
    })
    request = tool.run.call_args.args[0]
    options = request["tool_params"]
    assert request["target"]["ids"] == [guid(1)]
    assert options["include_selected"] and not options["include_children"]
    assert options["check_volume"] and not options["check_streaming"] and not options["check_bus"]
    assert options["streaming_threshold"] == 15
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    runtime.dialog_manager.show_fix_or_export_dialog.assert_called_once()
    assert tool.run.call_count == 1


def _preview(tool, params, choice="cancel"):
    runtime = _runtime_stub()
    runtime._window = object()
    runtime.auto_fix = True
    runtime.connect_wwise = Mock(side_effect=AssertionError("WWU attempted to connect"))
    runtime.dialog_manager.show_confirm_dialog = Mock(return_value=choice)
    runtime.dialog_manager.show_fix_or_export_dialog = Mock(return_value=choice)
    runtime.dialog_manager.show_csv_export_dialog = Mock()
    request = {**params, "behavior": {"backend": "wwu", "apply_fix": False}, "auto_fix": False}
    assert runtime._prepare_wwise_for_run(tool, tool.tool_id, request) is None
    apply_params_to_tool(tool, request, runtime, None)
    tool.run = Mock(wraps=tool.run)
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert runtime.events[-1][1]["ok"], runtime.events[-1]
    assert tool.run.call_args_list[0].args[0]["behavior"] == request["behavior"]
    assert not runtime.last_tool_result()["can_fix"]
    return runtime


@pytest.mark.parametrize("action", ["fix", "export", "bare", "empty", "foreign", "duplicate"])
def test_suite_replays_only_confirmed_property_ids_and_exports_only_checked_rows(game, action):
    key = guid(1) + "|Volume"
    answer = {"choice": "fix", "selected_ids": [key]}
    if action == "export":
        answer["choice"] = "export"
    elif action == "bare":
        answer = "fix"
    elif action == "empty":
        answer["selected_ids"] = []
    elif action == "foreign":
        answer["selected_ids"] = [guid(1) + "|Bus"]
    elif action == "duplicate":
        answer["selected_ids"] = [key, key]
    tool = SmartReviewSuiteTool()
    tool.safe_call_waapi = Mock(side_effect=AssertionError("WWU attempted WAAPI"))
    path = game.parent / "Actor-Mixer Hierarchy/Details.wwu"
    before = path.read_bytes()
    runtime = _preview(tool, {
        "target": {"mode": "ids", "ids": [guid(1), guid(8)]},
        "tool_params": {"project_file": str(game)},
    }, answer)
    prompt = runtime.dialog_manager.show_fix_or_export_dialog.call_args.kwargs
    assert prompt["selectable"] and all(row["work_unit"] for row in prompt["items"])
    assert [prompt["item_id"](r) for r in prompt["items"]] == [key, guid(1) + "|IsZeroLatency"]
    if action == "fix":
        assert tool.run.call_count == 2
        approved = tool.run.call_args.args[0]
        assert approved["behavior"]["selected_ids"] == [key]
        assert approved["behavior"]["plan_id"] in prompt["content"]
        assert approved["target"] == tool.run.call_args_list[0].args[0]["target"]
        assert path.read_bytes() != before
        assert "not_selected" in str(runtime.last_tool_result()["items"])
    else:
        assert tool.run.call_count == 1 and path.read_bytes() == before
    if action == "export":
        rows = runtime.dialog_manager.show_csv_export_dialog.call_args.kwargs["items"]
        assert [r["id"] for r in rows] == [key]
    else:
        runtime.dialog_manager.show_csv_export_dialog.assert_not_called()


@pytest.mark.parametrize("mode", ["project", "ids"])
def test_empty_review_uses_the_saved_scope_and_exports_incoming_links(empties, mode):
    target = {"mode": mode}
    if mode == "ids":
        target["ids"] = [guid(110)]
    tool = CheckEmptyStructuresTool()
    runtime = _preview(tool, {"scan_scope": "project" if mode == "ids" else "selection",
                              "target": target, "tool_params": {"project_file": str(empties)}})
    request = tool.run.call_args.args[0]
    assert request["target"] == target and "structure_scope" not in request["tool_params"]
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    rows = runtime.last_tool_result()["items"]
    assert (len(rows) == 1) == (mode == "ids")
    leaf = next(row for row in rows if row["GUID"] == guid(110))
    assert "Main.wwu" in leaf["WWU"] and guid(202) in leaf["Incoming"]


@pytest.mark.parametrize("mode", ["compare", "apply"])
def test_property_copy_never_imports_online_snapshot_fields(saved, mode):
    params = property_params(saved, ids=(5,), fields=["property:Pitch"], mode=mode)
    tool = PropertyCopyTool()
    tool.execute = Mock(side_effect=AssertionError("Offline run used execute(page)"))
    tool._snapshot_store = Mock(get=Mock(side_effect=AssertionError("Offline run used snapshot")))
    original = saved[1].read_bytes()
    runtime = _preview(tool, {**params, "mode": "absorb", "fields": ["property:Volume"]}, "apply")
    assert tool.run.call_args.args[0]["tool_params"] == params["tool_params"]
    if mode == "compare":
        runtime.dialog_manager.show_confirm_dialog.assert_not_called()
        assert saved[1].read_bytes() == original
    else:
        lines = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs["items"]
        assert guid(1) in lines[0] and guid(5) in lines[1] and "Pitch" in lines[1]
        assert tool.run.call_count == 2 and saved[1].read_bytes() != original


def test_reference_analysis_displays_feature_differences_and_ignores_online_values(sample):
    tool = SmartReferenceCopyTool()
    request = reference_params(sample, 101, 102, mode="analyze")
    runtime = _preview(tool, {**request, "execute_copy": True, "mode": "apply", "search": "ignored"})
    assert tool.run.call_args.args[0]["tool_params"] == request["tool_params"]
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    rows = runtime.last_tool_result()["items"]
    assert any(row["Observation"] == "differences" and "IsZeroLantency" in row["Value"] for row in rows)


@pytest.mark.parametrize("mode,choice", [("clone", "cancel"), ("generate", "apply"), ("generate", "cancel")])
def test_reference_package_requires_approval_including_media(voice, sample, commit, mode, choice):
    params = voice if mode == "generate" else clone_request(voice)
    if mode == "clone":
        params["tool_params"].update(search="_", replace="_New_")
        file = sample.parent / "Events/Main.wwu"
        doc = ET.parse(file)
        doc.find(".//Folder").set("Name", "Voice_Shared")
        doc.write(file)
    tool = SmartReferenceCopyTool()
    runtime = _preview(tool, params, choice)
    lines = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs["items"]
    assert any("Main.wwu" in line for line in lines)
    assert any("Shared.wav" in line for line in lines)
    if mode == "generate":
        assert any("Hello.wav" in line and "SHA256" in line for line in lines)
    assert tool.run.call_count == (2 if choice == "apply" else 1)
    assert (sample.parent / "Originals/SFX/Hello.wav").exists() == (choice == "apply")


def test_saved_preview_bypasses_a_legacy_online_execute_panel():
    class LegacyPanel(PropertyCopyTool):
        _gui_uses_run = False
        tool_id = "property_copy"

    tool, runtime = LegacyPanel(), _runtime_stub()
    tool.execute = Mock(return_value=ToolResult(True, "online"))
    tool.run = Mock(return_value=ToolResult(True, "saved"))
    runtime._execute_worker(tool, None, tool.tool_id, {"behavior": {"backend": "wwu"}})
    tool.run.assert_called_once()
    tool.execute.assert_not_called()
    runtime._execute_worker(tool, None, tool.tool_id, {"behavior": {"backend": "waapi"}})
    tool.execute.assert_called_once_with(None)
    tool.run.assert_called_once()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is optional")
def test_wwu_form_modes_do_not_leak_hidden_or_online_values():
    source = (Path(__file__).resolve().parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    script = "var document = {addEventListener() {}}, window = document;\n"
    script += source[:source.index("  function tryBoot()")]
    script += r"""
    const assert = require("node:assert/strict");
    const project = {project_file:"Saved.wproj"}, mode = {value:""};
    const fields = {"[data-wwu-mode]":mode, "[data-wwu-project]":{value:" Saved.wproj "},
                    "[data-wwu-ids]":{value:"A, B\nC"}};
    const field = (name, value, modes) => ({value, getAttribute: () => name,
        closest: () => !modes.includes(mode.value), hasAttribute: () => false});
    const groups = {
      "[data-wwu-option]":[field("manifest_file","C:/story.json",["generate"]),
        field("search","A",["clone"]),field("replace","B",["clone"]),field("actor_unit","Story",["clone"]),
        field("bank_scope","folders",["analyze"]),field("source_id","D",["compare","apply"])],
      "[data-wwu-list]":[field("event_scope_ids","E1 E2",["clone","analyze"]),
                          field("bank_scope_ids","B1;B2",["clone","analyze"])],
      "[data-wwu-field]:checked":[field("property:Volume"), field("property:Highpass")]
    };
    $ = key => fields[key];
    $$ = key => groups[key] || [];
    const request = (id, value) => {
      mode.value = value;
      const r = wwuPreviewRequest({},id);
      assert.deepEqual(r.behavior,{backend:"wwu",apply_fix:false});
      assert.equal(r.auto_fix,false);
      return r;
    };
    const ref = mode => request("smart_reference_copy", mode).tool_params;
    assert.deepEqual(ref("generate"),{...project,mode:"generate",manifest_file:"C:/story.json"});
    const scopes = {event_scope_ids:["E1","E2"],bank_scope_ids:["B1","B2"]};
    assert.deepEqual(ref("clone"),{...project,mode:"clone",...scopes,search:"A",replace:"B",actor_unit:"Story"});
    assert.deepEqual(ref("analyze"),{...project,mode:"analyze",...scopes});
    assert.deepEqual(ref("scan"),{...project,mode:"scan"});
    for (const mode of ["compare","apply"]) {
      assert.deepEqual(request("property_copy",mode).tool_params,
        {...project,mode,source_id:"D",fields:["property:Volume","property:Highpass"]});
    }
    const roots = {mode:"ids",ids:["A","B","C"]};
    assert.deepEqual(request("check_empty_structures","ids").target,roots);
    assert.deepEqual(request("check_empty_structures","project").target,{mode:"project"});
    assert.deepEqual(request("check_mono","pending").target,{mode:"project"});
    assert.deepEqual(request("check_mono","restore").target,roots);
    assert.deepEqual(request("check_mono","restore").tool_params,{...project,recover_wav:true});
    assert.deepEqual(request("check_mono","check").tool_params,{...project,include_descendants:false});
    })();
    """
    result = subprocess.run(["node", "-"], input=script, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("position,choice", [("prefix", "cancel"), ("suffix", "apply")])
def test_notes_show_exact_text_and_only_write_after_confirmation(disk, position, choice):
    project, file = disk
    doc = ET.parse(file)
    old = ET.Element("Comment")
    old.text = "before "
    xpath = f".//Sound[@ID='{guid(1)}']"
    doc.find(xpath).insert(0, old)
    doc.write(file, encoding="utf-8")
    original = file.read_bytes()
    text = '  首行 & <>\n  "second"  '
    target = text + old.text if position == "prefix" else old.text + text
    tool = AddNoteTool()
    runtime = _preview(tool, {
        "scope": "descendants", "position": position, "content": text,
        "target": {"mode": "ids", "ids": [guid(1)]},
        "tool_params": {"project_file": str(project), "include_descendants": False},
    }, choice)
    preview = tool.run.call_args_list[0].args[0]
    assert preview["tool_params"] == dict(project_file=str(project), include_descendants=False,
                                          content=text, is_prefix=position == "prefix")
    lines = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs["items"]
    assert len(lines) == 1 and guid(1) in lines[0]
    assert lines[0].endswith('"before " → ' + json.dumps(target, ensure_ascii=False))
    assert runtime.last_tool_result()["items"][0]["Target"] == target
    if choice == "cancel":
        assert tool.run.call_count == 1 and original == file.read_bytes()
    else:
        approved = tool.run.call_args.args[0]
        assert approved["tool_params"] == preview["tool_params"]
        assert approved["behavior"]["apply_fix"] and approved["behavior"]["plan_id"]
        assert ET.parse(file).find(xpath + "/Comment").text == target


def test_online_note_defaults_and_descendant_scope_still_use_gui_values():
    runtime, tool = _runtime_stub(), AddNoteTool()
    request = {"scope": "descendants", "content": "  note \n"}
    apply_params_to_tool(tool, request, runtime, None)
    assert runtime._merged_cli_params(tool, None, request)["tool_params"] == {
        "is_prefix": True, "include_descendants": True, "content": request["content"],
    }


@pytest.mark.parametrize("kind,fmt", [("events", "csv"), ("soundbanks", "xlsx")])
def test_project_list_preview_is_bounded_but_export_keeps_every_row(tmp_path, kind, fmt):
    file = tmp_path / "Test.wproj"
    file.touch()
    tool = ExportListTool()
    size = DEFAULT_ITEM_LIMIT + 2
    tool._export = Mock(return_value=ToolResult(
        True, "ok", items=list(range(size)), headers=["ID"], row_func=lambda value: [str(value)],
        filename_base="List", plan={"backend": "wwu", "read_only": True},
    ))
    runtime = _preview(tool, {
        "export_type": kind, "export_format": fmt, "target": {"mode": "project"},
        "tool_params": {"project_file": str(file)},
    })
    mapped = tool.run.call_args.args[0]
    assert mapped["target"] == {"mode": "project"}
    assert mapped["tool_params"] == {"project_file": str(file), "export_type": kind, "format": fmt}
    tool._export.assert_called_once_with(None, False, kind == "events", str(file))
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    preview = json.loads(runtime.last_tool_result_json())
    assert preview["item_count"] == size and len(preview["items"]) == 300
    event = next(payload for name, payload in runtime.events if name == "tool_result")
    assert json.loads(event["payload_json"]) == preview
    api = ShellApi(runtime)
    output = tmp_path / ("List." + fmt)
    api.pick_save_path = Mock(return_value=str(output))
    assert not api.export_tool_result(preview["run_id"] + 1)["ok"]
    api.pick_save_path.assert_not_called()
    assert api.export_tool_result(preview["run_id"])["ok"]
    assert api.pick_save_path.call_args.args[0] == output.name
    if fmt == "csv":
        with output.open(encoding="utf-8-sig", newline="") as stream:
            rows = [row[0] for row in csv.reader(stream)]
    else:
        with ZipFile(output) as archive:
            sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            rows = [cell.text for cell in sheet.findall(".//{*}t")]
    assert rows == ["ID", *map(str, range(size))]
