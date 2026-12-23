"""Bridge the saved reference wizard through the existing plan/confirm/apply protocol."""
import json
from pathlib import Path
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from watt.webui.api import ShellApi
from watt.webui.catalog import load_tool_i18n
from watt.i18n import get_language
from .test_gui_run_pilot import _runtime_stub
from . import test_reference_package as reference_package_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_smart_reference_offline import params, guid
from .test_webui_wwu import _preview

commit = reference_package_fixtures.commit
sample = smart_reference_offline_fixtures.sample
voice = reference_package_fixtures.voice


def _request(project, root=101):
    csv = project.parent / "takes.csv"
    csv.write_text("wav,name,event\nOriginals/SFX/Shared.wav,Hello,Play_Hello\n", encoding="utf-8")
    return params(project, root, mode="wizard", name="Story", target_dir="Vo/Story",
                  actor_unit="Dialog", inputs=[str(csv)])


@pytest.mark.parametrize("choice", ["cancel", "apply"])
def test_wizard_full_draft_and_manifest_share_one_signed_request(voice, sample, commit, choice):
    tool = SmartReferenceCopyTool()
    request = _request(sample)
    runtime = _preview(tool, {**request, "search": "stale", "mode": "apply", "execute_copy": True}, choice)
    command = tool.run.call_args_list[0].args[0]
    assert command["tool_params"] == request["tool_params"] and command["target"] == request["target"]
    prompt = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs
    lines = "\n".join(prompt["items"])
    assert "Play_Hello" in lines and "Hello" in lines and "Shared.wav" in lines
    assert "Dialog" in lines and "Story" in lines and guid(301) in lines
    assert guid(401) in lines and "SHA256" in lines
    pack = load_tool_i18n(tool.tool_id, get_language())
    assert pack["refwizard_no_move"] in lines and "ActionType" in lines
    assert "output_bus" in lines and "Dialogue" in lines and '"inherited": true' in lines
    assert pack["refwizard_play_target"] in lines
    created = sample.parent / "Originals/SFX/Hello.wav"
    if choice == "apply":
        assert tool.run.call_count == 2 and created.is_file()
        approved = tool.run.call_args.args[0]
        assert approved["behavior"]["apply_fix"] and approved["behavior"]["plan_id"] in prompt["content"]
        assert command["target"] == approved["target"] and command["tool_params"] == approved["tool_params"]
    else:
        assert tool.run.call_count == 1 and not created.exists()
    result, browser = runtime.last_tool_result(), json.loads(runtime.last_tool_result_json())
    assert browser["has_manifest"] and "wizard_manifest" not in browser and not browser["can_fix"]
    assert "Play_Hello" in json.dumps(browser["items"])
    report = json.dumps(browser["items"], ensure_ascii=False)
    assert pack["refwizard_no_move"] in report and "output_bus" in report and "ActionType" in report
    api = ShellApi(runtime)
    target = sample.parent / "approved.json"
    api.pick_save_path = Mock(return_value=str(target))
    assert not api.export_tool_result(result["run_id"] + 1, "manifest")["ok"]
    api.pick_save_path.assert_not_called()
    assert api.export_tool_result(result["run_id"], "manifest")["ok"]
    manifest = json.loads(target.read_text(encoding="utf-8"))
    assert manifest == result["wizard_manifest"]
    assert manifest["packages"][0]["actor"] == guid(101)
    if choice == "cancel":
        # The generated JSON can be loaded as an ordinary recording manifest.
        _preview(SmartReferenceCopyTool(), params(sample, 101, mode="generate", manifest_file=str(target)))
    api.pick_save_path = Mock(return_value=str(sample))
    assert not api.export_tool_result(result["run_id"], "manifest")["ok"]


@pytest.mark.parametrize("problem", ["ambiguous", "ue"])
def test_conflicts_are_visible_without_approval_and_cannot_export_a_manifest(voice, sample, problem):
    runtime = _runtime_stub()
    runtime._window = object()
    runtime.dialog_manager.show_confirm_dialog = Mock(side_effect=AssertionError("Unexpected approval"))
    tool = SmartReferenceCopyTool()
    tool.run = Mock(wraps=tool.run)
    request = _request(sample, 201 if problem == "ambiguous" else 101)
    if problem == "ue":
        request["tool_params"]["inputs"] = ["/Game/Audio/Play_Missing.Play_Missing"]
    runtime._execute_worker(tool, None, tool.tool_id, request)
    assert not runtime.events[-1][1]["ok"]
    runtime.dialog_manager.show_confirm_dialog.assert_not_called()
    assert tool.run.call_count == 1
    browser = json.loads(runtime.last_tool_result_json())
    assert not browser["can_fix"] and "has_manifest" not in browser
    assert not ShellApi(runtime).export_tool_result(browser["run_id"], "manifest")["ok"]
    if problem == "ambiguous":
        assert {(c["field"], c["id"]) for c in browser["wizard_choices"]} == {
            ("template_sound", guid(111)), ("template_sound", guid(112)),
        }
    else:
        assert "ue_name_only" in json.dumps(browser["items"])


def test_reused_bank_folder_reference_in_approval(voice, sample):
    request = _request(sample)
    del request["tool_params"]["target_dir"]
    request["tool_params"]["reuse_bank"] = guid(301)
    runtime = _preview(SmartReferenceCopyTool(), request)
    lines = runtime.dialog_manager.show_confirm_dialog.call_args.kwargs["items"]
    assert any("Include Event folder" in line and guid(301) in line for line in lines)
    spec = runtime.last_tool_result()["wizard_manifest"]["packages"][0]
    assert spec["reuse_bank"] == guid(301)
    assert not {"bank_unit", "bank_parent", "target_dir"} & spec.keys()


def test_browser_cannot_recover_or_replay_a_plan_without_review(voice, sample):
    runtime, tool = _runtime_stub(), SmartReferenceCopyTool()
    for key, value in (("recover", True), ("plan_id", "old"), ("apply_fix", True)):
        request = _request(sample)
        request["behavior"][key] = value
        assert not runtime._prepare_wwise_for_run(tool, tool.tool_id, request)["ok"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_bank_mode_and_template_policy_do_not_leak_stale_options():
    shell = (Path(__file__).parents[1] / "webui/static/shell.js").read_text(encoding="utf-8")
    script = shell[shell.index("  function wwuPreviewRequest("):shell.index("  function bindToolPanelActions(")]
    script += r"""
const assert=require("node:assert/strict");
const bank={value:"new"}, policy={value:"",closest:()=>false,hasAttribute:()=>true,getAttribute:()=>"event_policy"};
const fields={"#refwizard-bank-mode":bank,"[data-wwu-ids]":{value:"A"},"[data-wwu-project]":{value:"P.wproj"},
              "[data-wwu-mode]":{value:"wizard"}};
const field=(k,value)=>({value,getAttribute:()=>k,closest:()=>false,hasAttribute:()=>false});
const options=[field("name","Story"),field("target_dir","Vo/Story"),field("bank_unit","V"),
               field("bank_parent","P"),field("reuse_bank","B"),policy];
function $(k){return fields[k];}
function $$(k){return k==="[data-wwu-option]"?options:[field("inputs","D:/a b.wav\n/Game/C.C\n\nD:/c.csv")];}
function usesProjectWwuScope(){return false;}
const request=()=>wwuPreviewRequest({},"smart_reference_copy");
const common={mode:"wizard",project_file:"P.wproj",name:"Story",inputs:["D:/a b.wav","/Game/C.C","D:/c.csv"]};
assert.deepEqual(request().tool_params,{...common,target_dir:"Vo/Story",bank_unit:"V",bank_parent:"P"});
bank.value="reuse";policy.value="per_group";
assert.deepEqual(request().tool_params,{...common,reuse_bank:"B",event_policy:"per_group"});
assert.deepEqual(request().target,{mode:"ids",ids:["A"]});
assert.deepEqual(request().behavior,{backend:"wwu",apply_fix:false});
"""
    subprocess.run(["node", "-"], text=True, encoding="utf-8", input=script, check=True)
