"""End-to-end report tests with local project evidence. No P4 connection."""
from types import SimpleNamespace

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.agent.schemas import serialize_tool_result
from watt.tools.p4_asset_diff import tool as module


def _project(directory, kind="Sound", label="Step"):
    directory.mkdir()
    project = directory / "Test.wproj"
    project.write_text("<WwiseProject/>", encoding="utf8")
    path = directory / "Actor-Mixer Hierarchy" / "Work.wwu"
    path.parent.mkdir()
    path.write_text(f'<WwiseDocument><WorkUnit Name="Work"><ChildrenList>'
                    f'<{kind} Name="{label}" ID="{{22222222-2222-2222-2222-222222222222}}" ShortID="42"/>'
                    '</ChildrenList></WorkUnit></WwiseDocument>', encoding="utf8")
    return str(project)


def _run(monkeypatch, paths):
    tool = module.P4AssetDiffTool()
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *a, **kw: SimpleNamespace(opened=lambda: []))
    row = {"asset": "//depot/Android/Bank.bnk", "object_path": "Bank:CAkSound:0x0000002A",
           "property_path": "Properties.SoundInitialValues.NodeBaseParams.byBitVector",
           "change_type": "changed", "status_code": "changed", "base_value": "0", "local_value": "129"}
    monkeypatch.setattr(module.P4AssetDiffAnalyzer, "scan", lambda *a: ([row], {"packages": 1}))
    tool.safe_call_waapi = lambda *a: pytest.fail("Do not join an unrelated live project")
    result = tool.run({"tool_params": {"wwise_projects": paths, "technical": False}},
                      SimpleNamespace(permission_policy=PermissionPolicy(allow_vcs=True, yes=True)))
    assert result.success, result.message
    item, = serialize_tool_result(result)["items"]
    assert (item["base_value"], item["local_value"]) == ("0", "129")
    assert item["explanation_details"]["kind"] == "priority_midi_flags"
    assert item["explanation_details"]["details"]["after"]["unknown_bits"] == 128
    assert item["explanation"] in result.items[0]["normal_summary_display"]
    assert len(tool._headers()) == len(tool._row_values(result.items[0])) == len(tool._technical_row_values(row))
    return item


def test_multiple_projects_never_locate_a_duplicate_even_for_identical_guids(tmp_path, monkeypatch):
    paths = [_project(tmp_path / "A"), _project(tmp_path / "B")]
    item = _run(monkeypatch, paths)
    assert not item["wwise_guid"] and item["wwise_status"] == "ambiguous"
    assert sorted(item["wwise_projects"]) == paths
    assert len(item["wwise_evidence"][0]["candidates"]) == 2


def test_unique_and_unexpected_types_remain_distinguishable(tmp_path, monkeypatch):
    matched = _run(monkeypatch, [_project(tmp_path / "A")])
    assert matched["wwise_status"] == "matched" and matched["wwise_name"] == "Step"
    mismatch = _run(monkeypatch, [_project(tmp_path / "B", "ActorMixer")])
    assert mismatch["wwise_status"] == "type_mismatch" and not mismatch["wwise_name"]
    assert mismatch["wwise_evidence"][0]["candidates"][0]["object_type"] == "ActorMixer"


def test_candidate_schema_cannot_relabel_a_historical_diff(tmp_path):
    path = _project(tmp_path / "A")
    tool = module.P4AssetDiffTool()
    for params in ({"compare_mode": "revisions", "vcs": "p4"}, {"wwise_project": path},
                   {"wwise_projects": path}, {"wwise_projects": []}, {"wwise_projects": [path] * 5}):
        assert not tool.validate_params({"tool_params": {"wwise_projects": [path], **params}})[0]
    assert module._expected_wwise_identity("Bank:CAkSound:0xFFFFFFFF2")[0] is None
    assert module._expected_wwise_identity("Bank:CAkActionPlay:0x01") == (1, {"Action"})
