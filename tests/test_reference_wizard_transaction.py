"""A reviewed recording set stays one indivisible project transaction."""
from pathlib import Path
from unittest.mock import Mock
import json
import xml.etree.ElementTree as ET

import pytest

from watt.tools.check_streaming import transaction as tx
from watt.tools.smart_reference_copy.tool import SmartReferenceCopyTool
from . import test_reference_package as reference_package_fixtures
from . import test_smart_reference_offline as smart_reference_offline_fixtures
from .test_smart_reference_offline import guid, run, params

commit = reference_package_fixtures.commit
sample = smart_reference_offline_fixtures.sample
voice = reference_package_fixtures.voice


@pytest.fixture
def recording(voice):
    root = Path(voice["tool_params"]["project_file"])
    csv = root.parent / "takes.csv"
    csv.write_text("wav,name\nOriginals/SFX/Shared.wav,Greeting\n", encoding="utf8")
    return params(root, 111, mode="wizard", name="NewDialog", inputs=[str(csv)], reuse_bank=guid(301))


def _project_state(request):
    root = Path(request["tool_params"]["project_file"]).parent
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_preview_binds_csv_and_displays_inherited_bus(recording, commit):
    result = run(recording)
    assert result.success and result.can_fix, result.message
    plan = result.plan
    assert plan["operations"]["move"] == [] and guid(301) in plan["operations"]["reuse"]
    assert plan["wizard"]["observations"]["roles"]["Sound"]["inheritance"]["output_bus"][0]["value"]["inherited"]
    assert plan["summary"]["objects"] == 6 and plan["summary"]["bank_inclusions"] == 1
    assert plan["manifest"]["packages"][0]["sounds"][0]["name"] == "Greeting"
    assert run(recording).plan["plan_id"] == plan["plan_id"]
    csv = Path(recording["tool_params"]["inputs"][0])
    csv.write_bytes(csv.read_bytes() + b"\n")
    before = _project_state(recording)
    assert not commit(recording, plan).success
    assert _project_state(recording) == before


def test_existing_bank_keeps_original_inclusion_and_rejects_duplicate(recording, commit):
    plan = run(recording).plan
    result = commit(recording, plan)
    assert result.success, result.message
    assert result.plan["verification"]["changes_verified"] == 7
    bank_path = Path(recording["tool_params"]["project_file"]).parent / "SoundBanks/Main.wwu"
    refs = ET.parse(bank_path).findall(f".//SoundBank[@ID='{guid(301)}']/ObjectInclusionList/ObjectRef")
    folder, = [g for g in plan["generated_objects"] if g["type"] == "Folder"]
    assert [r.get("ID") for r in refs] == [guid(201), folder["id"]]
    assert refs[-1].get("Filter") == "7" and refs[-1].get("Origin") == "Manual"
    after = _project_state(recording)
    assert not commit(recording, plan).success
    assert _project_state(recording) == after


def test_interrupt_recover_and_stale_plan(recording, commit, monkeypatch):
    class Interrupted(BaseException):
        pass

    before = _project_state(recording)
    plan = run(recording).plan
    original = tx.ProjectTransaction._install

    def interrupt(writer, document, index, **options):
        original(writer, document, index, **options)
        if index == 1 and not options.get("restore"):
            raise Interrupted

    with monkeypatch.context() as changes:
        changes.setattr(tx.ProjectTransaction, "_install", interrupt)
        with pytest.raises(Interrupted):
            commit(recording, plan)
    assert _project_state(recording) != before
    recovery = {"tool_params": {"project_file": recording["tool_params"]["project_file"]},
                "behavior": {"backend": "wwu", "apply_fix": True, "recover": True}}
    restored = SmartReferenceCopyTool().run(recovery, Mock())
    assert restored.success and _project_state(recording) == before
    assert not commit(recording, plan).success
    assert _project_state(recording) == before
    assert run(recording).plan["plan_id"] != plan["plan_id"]


def test_unconfirmed_paths_and_unsupported_presets_have_no_write_plan(recording):
    before = _project_state(recording)
    for changes in ({"inputs": ["/Game/Audio/Play_Greeting.Play_Greeting"]},
                    {"inputs": []}, {"target_dir": "NewDir"}, {"extra": True},
                    {"event_policy": "per_group"}, {"reuse_bank": guid(111)}):
        request = dict(recording, tool_params={**recording["tool_params"], **changes})
        result = run(request)
        assert not result.success and not result.can_fix, changes
        assert "plan_id" not in (result.plan or {})
    assert _project_state(recording) == before


def test_explicit_unit_paths_and_manifest_can_be_reviewed_separately(recording):
    cfg = recording["tool_params"]
    cfg.pop("reuse_bank")
    cfg.update(target_dir="Audio/Dialogue", actor_unit="NewVoice", event_unit="NewEvents", bank_unit="NewBanks")
    result = run(recording)
    assert result.success, result.message
    manifest = Path(cfg["project_file"]).parent / "generated.json"
    manifest.write_text(json.dumps(result.plan["manifest"]), encoding="utf8")
    again = run(params(Path(cfg["project_file"]), 101, mode="generate", manifest_file=str(manifest)))
    assert again.success and again.plan["files"] == result.plan["files"]
    assert again.plan["plan_id"] != result.plan["plan_id"]
