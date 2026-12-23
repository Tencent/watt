"""Deletion must have stronger evidence than a failed SFX or Action rule."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.tools.check_empty_structures import references
from watt.tools.execution_context import ToolExecutionContext
from .test_cli_check_empty_structures import _issue, _structure_scan, _tool_with_issues


def guid(n):
    return "{AA000000-0000-0000-0000-%012d}" % n


@pytest.mark.parametrize("voice", [True, False])
def test_filtered_voice_and_sound_without_source_are_protected(voice):
    def query(root, args):
        if args["from"]["id"] == ["root"]:
            return {"return": [{"id": "sound", "type": "Sound", "@IsVoice": voice,
                                "path": root["path"] + r"\Line"}]}
        return {"return": [{"id": "src", "type": "AudioFileSource"}] if voice else []}

    result, deleted = _structure_scan(query)
    assert not deleted and not result.success and not result.can_fix
    assert result.plan["deletions"][0]["detail"] == "contains_sound"


def test_work_units_are_report_only_even_when_explicitly_included():
    item = _issue()
    item.object_type = "WorkUnit"
    tool = _tool_with_issues([item])
    tool.call_waapi = Mock()
    result = tool.run({"behavior": {"apply_fix": True}, "tool_params": {"include_work_units": True}},
                      ToolExecutionContext(headless=True))
    assert not result.success and item.verification_detail == "work_unit"
    tool.call_waapi.assert_not_called()


@pytest.mark.parametrize("source", ["native", "bank", "unavailable", "malformed", "new"])
def test_native_reverse_reference_and_bank_protection(source):
    item = _issue(guid(1))
    tool = _tool_with_issues([item])
    original = tool.safe_call_waapi
    calls = []

    def read(procedure, args):
        if procedure.endswith("getInclusions"):
            if source == "unavailable":
                return None
            return {"inclusions": [{"object": item.object_id}] if source == "bank" else []}
        if args["from"].get("ofType"):
            return {"return": [{"id": guid(3)}]}
        if args.get("transform") == [{"select": ["referencesTo"]}]:
            calls.append(args)
            if source == "malformed":
                return {"return": [], "error": "offline"}
            referenced = source == "native" or (source == "new" and len(calls) == 2)
            return {"return": [{"id": guid(4)}] if referenced else []}
        return original(procedure, args)

    tool.safe_call_waapi = read
    tool.call_waapi = Mock()
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert not result.success and not result.can_fix
    assert item.verification in ("protected", "unverified", "failed")
    tool.call_waapi.assert_not_called()


@pytest.fixture
def legacy(tmp_path):
    project = tmp_path / "Game.wproj"
    project.write_text(f'<WwiseDocument ID="{guid(1)}"/>')
    units = []
    for section, uid in [("Actor-Mixer Hierarchy", 2), ("Events", 3), ("SoundBanks", 4)]:
        path = tmp_path / section / "Unit.wwu"
        path.parent.mkdir()
        child = f'<Event ID="{guid(5)}"/>' if uid == 3 else ""
        path.write_text(f'<WwiseDocument ID="{guid(uid)}">{child}</WwiseDocument>')
        units.append({"id": guid(uid), "filePath": str(path),
                      "workunit:isDirty": False, "workunit:type": "rootFile"})
    rows = {"Project": [{"id": guid(1), "filePath": str(project)}],
            "WorkUnit": units, "Event": [{"id": guid(5), "childrenCount": 0}], "Action": []}
    item = _issue(guid(5))
    tool = _tool_with_issues([item])
    tool._context = SimpleNamespace(wwise_version="2017")
    tool.safe_call_waapi = lambda uri, args: {"return": rows[args["from"]["ofType"][0]]}
    return tool, item, rows, tmp_path


@pytest.mark.parametrize("link", ["bank", "action", "none"])
def test_legacy_checks_clean_bank_and_live_actions(legacy, link):
    tool, item, rows, root = legacy
    if link == "bank":
        (root / "SoundBanks/Unit.wwu").write_text(
            f'<WwiseDocument ID="{guid(4)}"><ObjectRef ID="{guid(5)}"/></WwiseDocument>')
    elif link == "action":
        rows["Event"].append({"id": guid(6), "childrenCount": 1})
        rows["Action"].append({"id": guid(7), "@Target": {"id": guid(5)}, "parent": {"id": guid(6)}})
    tool._classify_candidates([item])
    assert item.verification == ("planned" if link == "none" else "protected")
    if link == "none":
        references.verify_current_references(tool, item, {})
        rows["WorkUnit"][0]["workunit:isDirty"] = True
        with pytest.raises(ValueError, match="Unverified"):
            references.verify_current_references(tool, item, {})


@pytest.mark.parametrize("defect", ["dirty", "missing", "actions", "deleted", "malformed", "definition"])
def test_legacy_unknown_protects_all_candidates(legacy, defect):
    tool, item, rows, root = legacy
    if defect == "dirty":
        rows["WorkUnit"][0]["workunit:isDirty"] = True
    elif defect == "missing":
        rows["WorkUnit"].pop()
    elif defect == "actions":
        rows["Event"][0]["childrenCount"] = 1
    elif defect == "deleted":
        (root / "Events/Unit.wwu").unlink()
    elif defect == "malformed":
        (root / "SoundBanks/Unit.wwu").write_text("<invalid>")
    else:
        item.object_id = guid(99)
    tool._classify_candidates([item])
    assert item.verification == "unverified"


def test_legacy_own_event_deletion_does_not_authorize_unexpected_changes(legacy):
    tool, item, rows, _ = legacy
    tool._classify_candidates([item])
    event = {"id": item.object_id, "name": "Event", "type": "Event", "childrenCount": 0,
             "parent": {"id": item.work_unit_id}}
    current = [event]

    def read(uri, args):
        if "ofType" in args["from"]:
            return {"return": rows["WorkUnit"]}
        if "transform" in args:
            return {"return": current}
        return {"return": [{"id": item.work_unit_id, "type": "WorkUnit", "childrenCount": len(current)}]}

    tool.safe_call_waapi = read
    changed = {}
    references.verify_current_references(tool, item, changed, more=True)
    rows["WorkUnit"][1]["workunit:isDirty"] = True
    current.append({**event, "id": guid(9)})
    with pytest.raises(ValueError, match="outside"):
        references.verify_current_references(tool, item, changed)
