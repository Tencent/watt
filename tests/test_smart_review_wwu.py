"""All saved-project rules must operate on the same explicit Sound definitions."""
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.tools import wwu_review
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.smart_review_suite import offline
from watt.tools.smart_review_suite.tool import SmartReviewSuiteTool
from watt.tools.wwu_index import ACTOR, MIXER, WorkUnitIndex
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_check_streaming_wwu import guid, property_value
from .test_wwu_index import unit

disk = wwu_sound_properties_fixtures.disk
project = check_streaming_wwu_fixtures.project


def bus(owner, number):
    ref = ET.SubElement(ET.SubElement(owner, "ReferenceList"), "Reference", Name="OutputBus")
    # The serialized label may be stale. Identity comes from the Bus definition.
    return ET.SubElement(ref, "ObjectRef", ID=guid(number), WorkUnitID=guid(200), Name="stale")


@pytest.fixture
def game(disk, tmp_path_factory, monkeypatch):
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: tmp_path_factory.getbasetemp())
    path, sounds = disk
    doc = ET.parse(path)
    ET.SubElement(doc.find(".//PhysicalFolderList"), "PhysicalFolder", Path=MIXER)
    shared = doc.find(".//SharedValues")
    for defaults in (
        shared.find("SharedPropertyList"),
        ET.SubElement(shared, "SharedPropertyList", ClassName="ActorMixer"),
    ):
        property_value(defaults, "OverrideOutput", "False")
        property_value(defaults, "UseMaxSoundPerInstance", "False")
        props = defaults.find("PropertyList")
        max_prop = ET.SubElement(props, "Property", Name="MaxSoundPerInstance", Type="int16")
        ET.SubElement(ET.SubElement(max_prop, "ValueList"), "Value").text = "50"
    doc.write(path)
    (path.parent / MIXER).mkdir()
    mixer, children = unit(200, "Master", "Busses")
    master = ET.SubElement(children, "Bus", ID=guid(201), Name="Master Audio Bus")
    ET.SubElement(ET.SubElement(master, "ChildrenList"), "Bus", ID=guid(202), Name="SFX")
    mixer.write(path.parent / MIXER / "Master.wwu")
    owner_file = path.parent / ACTOR / "Main.wwu"
    doc = ET.parse(owner_file)
    bus(doc.find(".//ActorMixer"), 201)
    doc.write(owner_file)
    doc = ET.parse(sounds)
    first = doc.find(f".//Sound[@ID='{guid(1)}']")
    bus(first, 202)  # inherited, so this stale local value is ignored
    second = doc.find(f".//Sound[@ID='{guid(8)}']")
    bus(second, 202)
    property_value(second, "UseMaxSoundPerInstance", "True")
    ET.SubElement(second.find("PropertyList"), "Property", Name="OverrideOutput", Type="bool", Value="True")
    doc.write(sounds)
    return path


def run(path, *numbers, cls=SmartReviewSuiteTool, behavior=None, **options):
    tool = cls()
    for method in ("safe_call_waapi", "call_waapi", "_resolve_target_objects", "begin_undo_group",
                   "_execute_fix", "_get_property_name"):
        setattr(tool, method, Mock(side_effect=AssertionError(f"Offline call to {method}")))
    return tool.run({"behavior": {"backend": "wwu", **(behavior or {})},
                     "target": {"mode": "ids", "ids": [guid(n) for n in numbers]},
                     "tool_params": {"project_file": str(path), **options}}, None)


def test_one_lookup_matches_separate_plans_and_traces_nested_work_units(game, monkeypatch):
    requested = []
    original = WorkUnitIndex.matches

    def matches(self, hierarchy, ids, **kwargs):
        requested.append((hierarchy, set(ids)))
        return original(self, hierarchy, ids, **kwargs)

    monkeypatch.setattr(WorkUnitIndex, "matches", matches)
    files = {p: p.read_bytes() for p in game.parent.rglob("*") if p.is_file()}
    result = run(game, 8, 1, 1)
    assert result.success and result.can_fix and sum(issue.fixable for issue in result.items) == 2
    assert requested == [(ACTOR, {guid(1), guid(8)}), (ACTOR, {guid(101)}), (MIXER, {guid(201), guid(202)})]
    plan = result.plan
    assert plan["backend"] == "wwu" and plan["read_only"]
    assert plan["summary"]["issues"] == len(result.items) == 4
    assert plan["summary"]["targets"] == 2
    assert [c["row_id"] for c in plan["changes"]] == [guid(1) + "|Volume", guid(1) + "|IsZeroLatency"]
    combined = [{k: v for k, v in change.items() if k not in {"rule", "row_id"}} for change in plan["changes"]]
    separate = [c for cls in (CheckVolumeTool, CheckStreamingTool) for c in run(game, 1, 8, cls=cls).plan["changes"]]
    assert combined == separate
    first, second = [row["rules"] for row in plan["coverage"]]
    assert first["check_bus"]["route_owner"] == guid(101)
    assert first["check_bus"]["bus_name"] == "Master Audio Bus" and first["check_bus"]["status"] == "issue"
    assert second["check_bus"]["status"] == "correct" and second["check_bus"]["override"]
    assert first["check_concurrency"]["status"] == "issue"
    assert second["check_concurrency"]["status"] == "correct"
    assert run(game, 1, 8).plan["plan_id"] == plan["plan_id"]
    assert all(p.read_bytes() == content for p, content in files.items())


def test_owner_change_invalidates_review_and_effective_routes(game):
    before = run(game, 1)
    path = game.parent / ACTOR / "Main.wwu"
    doc = ET.parse(path)
    actor = doc.find(".//ActorMixer")
    property_value(actor, "UseMaxSoundPerInstance", "True")
    actor.find(".//ObjectRef").set("ID", guid(202))
    doc.write(path)
    after = run(game, 1)
    assert after.success and after.plan["plan_id"] != before.plan["plan_id"]
    rules = after.plan["coverage"][0]["rules"]
    assert rules["check_bus"]["status"] == "correct" and rules["check_bus"]["bus_name"] == "SFX"
    assert rules["check_concurrency"]["status"] == "correct"
    assert rules["check_concurrency"]["ancestors"][-1]["limit_info"] == "Max 50 instances"


def test_inherited_routes_and_duration_options(game):
    result = run(game, 1, check_volume=False, bus_direct_only=True, check_zerolatency=False)
    assert result.success and not result.plan["changes"]
    rules = result.plan["coverage"][0]["rules"]
    assert rules["check_bus"]["status"] == "inherited_skipped"
    assert rules["check_streaming"]["status"] == "correct" and "check_volume" not in rules
    result = run(game, 1, streaming_threshold=6.1)
    assert result.plan["coverage"][0]["rules"]["check_streaming"]["status"] == "below_threshold"


def test_skips_are_per_rule_and_never_reported_as_clean(game):
    result = run(game, 2, 4, 5, 6, 9, 101, 500)
    assert not result.success and not result.can_fix
    rows = {row["guid"]: row for row in result.plan["coverage"]}
    assert rows[guid(2)]["status"] == "partial"
    assert "platform_specific" in rows[guid(2)]["rules"]["check_volume"]["reason"]
    assert rows[guid(2)]["rules"]["check_streaming"]["status"] == "needs_fix"
    assert rows[guid(5)]["rules"]["check_volume"]["status"] == "needs_fix"
    assert rows[guid(6)]["rules"]["check_streaming"]["reason"] == "plugin_source"
    assert rows[guid(6)]["rules"]["check_concurrency"]["status"] == "issue"
    for number, reason in ((9, "duplicate_object_definition"), (101, "explicit_sound_guid_required"),
                           (500, "object_not_found")):
        row = rows[guid(number)]
        assert row["status"] == "skipped" and all(r["reason"] == reason for r in row["rules"].values())
    assert {change["guid"] for change in result.plan["changes"]} == {guid(2), guid(5)}
    assert len([issue for issue in result.items if issue.status == "skipped"]) == result.plan["summary"]["unverified"]


@pytest.mark.parametrize("fault", ["missing_target", "platform_limit", "missing_default", "wrong_unit"])
def test_missing_hierarchy_evidence_is_explicit(game, fault):
    path = game if fault == "missing_default" else game.parent / ACTOR / "Main.wwu"
    doc = ET.parse(path)
    if fault == "missing_default":
        shared = doc.find(".//SharedPropertyList[@ClassName='ActorMixer']/PropertyList")
        shared.remove(shared.find("Property[@Name='UseMaxSoundPerInstance']"))
    elif fault == "platform_limit":
        property_value(doc.find(".//ActorMixer"), "UseMaxSoundPerInstance", "True", Platform="Windows")
    else:
        doc.find(".//ObjectRef").set("ID" if fault == "missing_target" else "WorkUnitID", guid(888))
    doc.write(path)
    result = run(game, 1)
    assert not result.success
    rule = "check_concurrency" if fault in ("missing_default", "platform_limit") else "check_bus"
    failed, = result.plan["unverified"]
    assert failed["rule"] == rule and failed["reason"]
    assert len(result.plan["changes"]) == 2


def test_disabled_hierarchy_rules_do_not_parse_mixer_or_resolve_parents(game, monkeypatch):
    (game.parent / MIXER / "Master.wwu").write_bytes(b"broken")
    monkeypatch.setattr(wwu_review, "_collect_chains", Mock(side_effect=AssertionError("unused hierarchy")))
    result = run(game, 1, check_concurrency=False, check_bus=False)
    assert result.success and len(result.plan["changes"]) == 2


@pytest.mark.parametrize("behavior", [
    {"apply_fix": True}, {"dry_run": False}, {"recover": False}, {"plan_id": "a" * 64},
    {"live_plan_id": "b" * 64}, {"selected_ids": [guid(1) + "|Volume"]},
])
def test_saved_review_cannot_authorize_writes_or_partial_execution(game, behavior, monkeypatch):
    monkeypatch.setattr(offline, "open_review", Mock(side_effect=AssertionError("invalid request")))
    result = run(game, 1, behavior=behavior)
    assert not result.success and result.plan["read_only"] and not result.can_fix


def test_rejects_unknown_scope_and_duplicate_conflicting_changes(game):
    assert not run(game, 1, include_children=True).success
    assert not run(game, 1, include_selected=False).success
    assert not run(game).success
    row = {"guid": guid(1), "scope": "global", "property": "IsZeroLatency", "old_value": False, "target_value": True}
    alias = {**row, "property": "IsZeroLantency"}
    plans = {"first": {"changes": [row]}, "second": {"changes": [alias]}}
    assert len(offline.merge_changes(plans, [guid(1)])) == 1
    alias["target_value"] = False
    with pytest.raises(ValueError, match="Conflicting"):
        offline.merge_changes(plans, [guid(1)])
    with pytest.raises(ValueError, match="Unexpected"):
        offline.merge_changes(plans, [guid(2)])


def test_interrupted_or_stale_scan_never_publishes_a_plan(game, monkeypatch):
    original = offline._review_rules

    def change_project(*args):
        output = original(*args)
        game.write_bytes(game.read_bytes() + b" ")
        return output

    monkeypatch.setattr(offline, "_review_rules", change_project)
    result = run(game, 1)
    assert not result.success and "changed" in result.message and "plan_id" not in result.plan
    monkeypatch.setattr(SmartReviewSuiteTool, "is_cancelled", lambda self: True)
    result = run(game, 1)
    assert not result.success and "cancelled" in result.message and "plan_id" not in result.plan


@pytest.fixture
def approve(game, monkeypatch):
    monkeypatch.setattr(offline.wwu_apply.authoring, "ensure_project_closed", lambda path: None)

    def submit(plan, ids):
        req = {"behavior": {"backend": "wwu", "apply_fix": True, "selected_ids": ids, "plan_id": plan["plan_id"]},
               "tool_params": {"project_file": str(game)}, "target": {"mode": "ids", "ids": [guid(1)]}}
        return SmartReviewSuiteTool().run(req, Mock())
    return submit


def test_apply_single_review_property_and_stale_token(game, approve):
    plan = run(game, 1).plan
    volume, zero = plan["changes"]
    for ids in ([], [volume["row_id"]] * 2, [guid(1) + "|OutputBus"]):
        assert not approve(plan, ids).success
    assert plan == run(game, 1).plan
    result = approve(plan, [volume["row_id"]])
    assert result.success, result.message
    assert result.plan["remaining"] == [zero] == run(game, 1).plan["changes"]
    assert result.plan["verification"]["changes_verified"] == 1
    assert not approve(plan, [zero["row_id"]]).success


def test_one_file_one_transaction_both_rules(game, approve):
    plan = run(game, 1).plan
    result = approve(plan, [c["row_id"] for c in plan["changes"]])
    assert result.success, result.message
    assert result.plan["transaction"]["files"] == 1 and not run(game, 1).plan["changes"]
    assert result.plan["verification"]["changes_verified"] == 2
    assert run(game, 1).plan["summary"]["issues"] == 2


def test_readback_mismatch_rolls_back_all_fields(game, approve, monkeypatch):
    plan = run(game, 1).plan
    monkeypatch.setattr(offline.wwu_apply, "_patch_streaming", lambda data, changes: data)
    result = approve(plan, [c["row_id"] for c in plan["changes"]])
    assert not result.success
    assert run(game, 1).plan["changes"] == plan["changes"]
