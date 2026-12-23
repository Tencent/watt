"""Stateful, disconnected WAAPI checks including the real 2017 saved dependency planner."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

from watt.tools.clean_redundant.tool import CleanRedundantTool
from . import test_clean_redundant_wwu as clean_redundant_wwu_fixtures
from .test_clean_redundant_wwu import _save, guid

disk = clean_redundant_wwu_fixtures.disk


class Authoring:
    """A void RPC may succeed, be rejected, or silently leave the object unchanged."""

    def __init__(self, disk=None):
        self.tool = CleanRedundantTool()
        self.tool.safe_call_waapi = self.read
        self.tool.call_waapi = self.write
        self.tool.begin_undo_group = Mock()
        self.tool.log = self.tool.update_progress = Mock()
        if disk:
            self.tool._context = SimpleNamespace(wwise_version="2017.1.9", project_file_path=str(disk.project),
                                                 target_resolver=None, waapi_delay=0, translator=None)
        self.writes = []
        self.fault = self.reject = None
        self.objects = {}

        def add(n, name, kind, parent=None, **fields):
            row = dict(id=guid(n), name=name, type=kind, **fields)
            if parent:
                row["parent"] = {"id": guid(parent)}
            self.objects[guid(n)] = row
        add(101, "Outdoor", "ActorMixer")
        for n, name in [(110, "Wind"), (120, "River")]:
            add(n, name, "RandomSequenceContainer", 101, **{"@Volume": -6, "@PlayMechanismLoop": n == 120})
            add(n + 1, name + "_01", "Sound", n, **{"@Volume": 0})
        add(202, "Play_Wind", "Event")
        for n, kind, target in [(203, 1, 110), (204, 2, 110), (205, 1, 120)]:
            add(n, "Action", "Action", 202, **{"@ActionType": kind, "@Target": {"id": guid(target)}})

    def _path(self, obj):
        parent = obj.get("parent")
        root = self._path(self.objects[parent["id"]]) if parent else ""
        return root + "\\" + obj["name"]

    def read(self, uri, args):
        assert uri.endswith("object.get")
        ids = args["from"].get("id", [guid(202)])
        relation = args.get("transform", [{}])[0].get("select", [""])[0]

        def children(keys):
            return [o for o in self.objects.values() if o.get("parent", {}).get("id") in keys]
        if relation == "descendants":
            return {"return": []}
        rows = children(ids) if relation else [self.objects[k] for k in ids if k in self.objects]
        output = []
        for row in rows:
            data = dict(row, path=self._path(row), childrenCount=len(children([row["id"]])))
            if self.fault == "wrong_empty" and relation and ids == [guid(101)] and "delete" in self.writes:
                return {"return": []}
            if self.fault == "changed_target" and not relation and row["id"] == guid(203):
                data["@Target"] = {"id": guid(120)}
            if self.fault == "reverted_target" and "delete" in self.writes and row["id"] == guid(203):
                data["@Target"] = {"id": guid(110)}
            if self.fault == "lost_property" and "setReference" in self.writes and row["id"] == guid(111):
                data["@Volume"] = 0
            if self.fault == "added_child" and row["id"] == guid(110) and "move" in self.writes:
                data["childrenCount"] += 1
            if (
                self.fault == "stale_properties"
                and row["id"] == guid(111)
                and "childrenCount" in args["options"]["return"]
            ):
                data["@Volume"] = -3
            output.append({k: v for k, v in data.items() if k in args["options"]["return"]})
        if self.fault == "after_delete_timeout" and "delete" in self.writes:
            return None
        return {"return": deepcopy(list(reversed(output)))}

    def write(self, uri, args, **kwargs):
        op = uri.rsplit(".", 1)[-1]
        self.writes.append(op)
        if self.reject == op:
            return None
        if self.fault == op:
            return {}
        row = self.objects[args["object"]]
        if op == "setProperty":
            row["@" + args["property"]] = args["value"]
        elif op == "setReference":
            row["@" + args["reference"]] = {"id": args["value"]}
        elif op == "setName":
            row["name"] = args["value"]
        elif op == "move":
            assert args["onNameConflict"] == "fail"
            row["parent"] = {"id": args["parent"]}
            if self.fault == "cancel":
                self.tool.cancel()
        elif op == "delete":
            del self.objects[args["object"]]
        else:
            pytest.fail(uri)
        return {}

    def run(self, *, apply=True, rename=True, merge=True, ids=(110, 120)):
        return self.tool.run({"target": {"mode": "ids", "ids": [guid(i) for i in ids]},
                              "behavior": {"apply_fix": apply},
                              "tool_params": {"rename_audio": rename, "apply_properties": merge}}, None)


@pytest.mark.parametrize("supported", [True, False])
@pytest.mark.parametrize(("version", "parent_type"), [
    ("2021.1", "ActorMixer"), ("2025.1.13.9318", "PropertyContainer"), ("2026.1.5.9357", "PropertyContainer"),
])
def test_modern_builds_use_both_real_object_schemas_or_abort(supported, version, parent_type):
    app = Authoring()
    app.objects[guid(101)]["type"] = parent_type
    app.tool._context = SimpleNamespace(wwise_version=version, translator=None, target_resolver=None,
                                        project_file_path="", waapi_delay=0)
    discovered, reads = [], []

    def read(uri, args):
        if uri.endswith(".getPropertyAndReferenceNames"):
            discovered.append(args["object"])
            if args["object"] == guid(110):
                return {"return": ["Volume", "PlayMechanismLoop", "MaxSoundPerInstance"]}
            return {"return": ["Volume", "IsZeroLantency", "OutputBus"]} if supported else {"return": []}
        fields = args["options"]["return"]
        if "@Volume" in fields:
            reads.append(set(fields))
        return app.read(uri, args)

    app.tool.safe_call_waapi = read
    result = app.run(apply=False)
    assert discovered == [guid(110), guid(111)]
    assert result.success is supported
    if supported:
        assert reads == [{"id", "@Volume", "@PlayMechanismLoop", "@MaxSoundPerInstance",
                          "@IsZeroLatency", "@OutputBus"}]
        assert result.plan["coverage"][0]["status"] == "planned"
    else:
        assert not reads
    assert not app.writes


@pytest.mark.parametrize("rename", [True, False])
def test_verified_2017_promotion_uses_saved_rules_and_confirms_actual_changes(disk, rename):
    client = Authoring(disk)
    before = {p: p.read_bytes() for p in (disk.actor, disk.events)}
    preview = client.run(apply=False, rename=rename)
    assert preview.success and preview.can_fix and not client.writes
    result = client.run(rename=rename)
    assert result.success, result.message
    assert [row["status"] for row in result.plan["coverage"]] == ["verified", "skipped"]
    assert result.plan["coverage"][1]["reason"] == "container_only_property:PlayMechanismLoop"
    assert guid(110) not in client.objects and guid(120) in client.objects
    sound = client.objects[guid(111)]
    assert sound["name"] == ("Wind" if rename else "Wind_01")
    assert sound["parent"]["id"] == guid(101) and sound["@Volume"] == -6
    assert [client.objects[guid(n)]["@Target"]["id"] for n in (203, 204, 205)] == [guid(111), guid(111), guid(120)]
    assert client.writes[-1] == "delete"
    steps = result.plan["coverage"][0]["steps"]
    assert [s["method"] for s in steps] == client.writes
    assert all(s["status"] == "verified" and s["verified_at"] for s in steps)
    assert result.plan["undo"] == {"name": "Clean Redundant Containers", "status": "closed"}
    assert all(p.read_bytes() == raw for p, raw in before.items())
    client.tool.begin_undo_group.return_value.end_group.assert_called_once()


@pytest.mark.parametrize("method", ["setName", "setProperty", "move", "setReference", "delete"])
@pytest.mark.parametrize("failure", ["reject", "fault"])
def test_rejected_and_silent_writes_never_count_as_verified(method, failure):
    client = Authoring()
    setattr(client, failure, method)
    result = client.run()
    assert not result.success and not result.can_fix
    assert result.plan["coverage"][0]["status"] == "failed"
    assert guid(110) in client.objects
    assert client.writes.count(method) >= 1
    assert ("delete" in client.writes) is (method == "delete")
    if method in {"setName", "setProperty"}:
        assert "move" not in client.writes
    if method == "move":
        assert "setReference" not in client.writes
    if failure == "reject":
        assert client.writes.count(method) == 1
    steps = result.plan["coverage"][0]["steps"]
    assert [s["method"] for s in steps] == client.writes
    if failure == "reject" and method in {"setProperty", "setReference"}:
        assert steps[-1]["status"] == "failed" and steps[-1]["reason"] == "readback_mismatch"
    else:
        assert steps[-1]["status"] == ("unconfirmed" if failure == "reject" else "acknowledged")
    client.tool.begin_undo_group.return_value.end_group.assert_called_once()


@pytest.mark.parametrize("method", ["setProperty", "setReference"])
@pytest.mark.parametrize("can_read", [True, False])
def test_lost_field_reply_records_effect_without_authorizing_delete(method, can_read):
    client = Authoring()

    def write(uri, args, **kwargs):
        result = client.write(uri, args, **kwargs)
        if uri.endswith(method):
            if not can_read:
                client.tool.safe_call_waapi = Mock(side_effect=TimeoutError("lost read"))
            raise TimeoutError("lost reply")
        return result

    client.tool.call_waapi = write
    result = client.run()
    assert not result.success and guid(110) in client.objects
    assert client.writes.count(method) == 1 and client.writes[-1] == method
    row = result.plan["coverage"][0]
    assert row["status"] == ("failed" if can_read else "unverified")
    step = row["steps"][-1]
    assert step["status"] == ("verified" if can_read else "unverified")
    assert "lost reply" in step["write_error"]
    if can_read:
        assert step["actual_value"] == (-6 if method == "setProperty" else {"id": guid(111)})
    else:
        assert "lost read" in step["reason"]
    client.tool.begin_undo_group.return_value.end_group.assert_called_once()


@pytest.mark.parametrize("fault", ["changed_target", "stale_properties", "added_child", "cancel",
                                    "lost_property", "wrong_empty", "after_delete_timeout", "reverted_target"])
def test_unverified_state_and_cancellation_stop_at_the_affected_stage(fault):
    client = Authoring()
    client.fault = fault
    result = client.run()
    assert not result.success and result.plan["coverage"][0]["status"] == "failed"
    assert ("delete" in client.writes) is (fault in {"wrong_empty", "after_delete_timeout", "reverted_target"})
    if fault in {"changed_target", "stale_properties"}:
        assert not client.writes


@pytest.mark.parametrize("case", ["loop", "unknown_loop", "action", "name", "conflict", "merge_disabled",
                                  "same_additive", "holding_conflict", "unsupported_container"])
def test_unsafe_candidates_are_skipped_in_preview_and_apply(case):
    client = Authoring()
    if case == "loop":
        client.objects[guid(110)]["@PlayMechanismLoop"] = True
    elif case == "unknown_loop":
        del client.objects[guid(110)]["@PlayMechanismLoop"]
    elif case == "action":
        client.objects[guid(204)]["@ActionType"] = 4
    elif case == "name":
        client.objects[guid(120)]["name"] = "wInD"
    elif case == "conflict":
        client.objects[guid(111)]["@Volume"] = 1
    elif case == "same_additive":
        client.objects[guid(111)]["@Volume"] = -6
    elif case == "holding_conflict":
        client.objects[guid(120)]["name"] = "_WATT_" + guid(110).strip("{}").replace("-", "").lower()
    elif case == "unsupported_container":
        client.objects[guid(110)]["type"] = "SwitchContainer"
    for apply in (False, True):
        result = client.run(apply=apply, merge=case != "merge_disabled")
        assert not result.can_fix and not client.writes
        assert all(row["status"] == "skipped" and row["reason"] for row in result.plan["coverage"])
    client.tool.begin_undo_group.assert_not_called()


def test_2017_waapi_skips_randomizer_instead_of_migrating_only_the_base_value(disk):
    tree = ET.parse(disk.actor)
    prop = tree.find(".//RandomSequenceContainer/PropertyList/Property")
    info = ET.SubElement(ET.SubElement(prop, "ModifierList"), "ModifierInfo")
    modifier = ET.SubElement(info, "Modifier", Name="", ID=guid(800), ShortID="800")
    ET.SubElement(ET.SubElement(modifier, "PropertyList"), "Property", Name="Enabled", Type="bool", Value="True")
    _save(tree, disk.actor)
    client = Authoring(disk)
    result = client.run()
    assert result.plan["coverage"][0]["reason"] == "use_wwu_for_randomizer:Volume"
    assert not client.writes


@pytest.mark.parametrize("active, silent", [(False, False), (True, False), (True, True)])
def test_2017_inactive_positioning_requires_wwu_and_active_references_are_verified(disk, active, silent):
    tree = ET.parse(disk.actor)
    container = tree.find(".//RandomSequenceContainer")
    if active:
        ET.SubElement(container.find("PropertyList"), "Property", Name="OverridePositioning", Type="bool", Value="True")
    ET.SubElement(container.find("PropertyList"), "Property", Name="PositioningType", Type="int16", Value="1")
    refs = ET.Element("ReferenceList")
    container.insert(1, refs)
    attenuation = ET.SubElement(refs, "Reference", Name="Attenuation")
    ET.SubElement(attenuation, "ObjectRef", Name="Wind_Att", ID=guid(800), WorkUnitID=guid(500))
    _save(tree, disk.actor)
    client = Authoring(disk)
    client.objects[guid(110)].update(
        {"@PositioningType": 1, "@Attenuation": {"id": guid(800)}, "@OverridePositioning": active}
    )
    client.objects[guid(111)].update(
        {"@PositioningType": 0, "@Attenuation": {"id": guid(0)}, "@OverridePositioning": False}
    )
    if silent:
        client.fault = "setReference"
    result = client.run()
    if not active:
        assert not result.can_fix and not client.writes
        assert result.plan["coverage"][0]["reason"] == "use_wwu_for_inactive_positioning"
        client.tool.begin_undo_group.assert_not_called()
        return
    assert result.success is (not silent)
    assert ("delete" in client.writes) is (not silent)
    assert client.objects[guid(111)]["@PositioningType"] == 1
    if silent:
        assert "move" not in client.writes
        assert "Attenuation" in result.plan["coverage"][0]["reason"]
    else:
        assert client.objects[guid(111)]["@Attenuation"]["id"] == guid(800)
        assert client.objects[guid(111)]["@OverridePositioning"] is True


def test_2017_unrelated_reference_blocks_waapi_even_when_event_count_matches(disk):
    entries = ET.Element("WwiseDocument", Type="WorkUnit", SchemaVersion="80", ID=guid(800))
    ET.SubElement(entries, "ObjectRef", Name="Wind", ID=guid(110))
    _save(ET.ElementTree(entries), disk.bank)
    client = Authoring(disk)
    result = client.run()
    assert not result.can_fix and not client.writes
    assert result.plan["coverage"][0]["reason"] == "unsupported_reference"


def test_failed_action_does_not_hide_verified_independent_container():
    client = Authoring()
    client.objects[guid(120)]["@PlayMechanismLoop"] = False
    client.fault = "changed_target"
    result = client.run()
    assert not result.success
    assert [row["status"] for row in result.plan["coverage"]] == ["failed", "verified"]
    assert guid(110) in client.objects and guid(120) not in client.objects
    assert client.objects[guid(205)]["@Target"]["id"] == guid(121)


def test_reordered_live_rows_and_temporary_names_are_stable_approval_evidence(disk):
    client = Authoring(disk)
    evidence = []
    client.tool.verify_live_plan = lambda value: evidence.append(json.dumps(value, sort_keys=True))
    assert client.run(apply=False).can_fix
    original = client.read
    def reversed_rows(uri, args):
        return {"return": original(uri, args)["return"][::-1]}
    client.tool.safe_call_waapi = reversed_rows
    assert client.run().success
    assert len(evidence) == 2 and evidence[0] == evidence[1]


def test_changed_2017_work_unit_after_presave_aborts_before_any_write(disk):
    client = Authoring(disk)
    client.tool._waapi_helper = Mock()
    client.tool._ensure_project_saved_before_mutation = lambda _: disk.events.write_bytes(
        disk.events.read_bytes() + b"\n"
    )
    result = client.run()
    assert not result.success and not client.writes
    client.tool.begin_undo_group.assert_not_called()


def test_end_group_error_preserves_partial_results():
    client = Authoring()
    client.tool.begin_undo_group.return_value.end_group.side_effect = RuntimeError("disconnected")
    result = client.run()
    assert not result.success and "delete" in client.writes
    row = result.plan["coverage"][0]
    assert row["status"] == "unverified" and "endGroup" in row["reason"] and row["writes"] > 0
    assert result.plan["undo"]["status"] == "close_unconfirmed"


def test_unacknowledged_undo_group_prevents_mutations():
    client = Authoring()
    client.tool.begin_undo_group.side_effect = RuntimeError("locked")
    result = client.run()
    assert not result.success and not client.writes
    assert result.plan["undo"]["status"] == "not_opened"
    assert "beginGroup" in result.plan["coverage"][0]["reason"]
