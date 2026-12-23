"""Bounded property copy, with acknowledgements independent from actual WAAPI values."""
from unittest.mock import Mock
from uuid import UUID

import pytest

from watt.tools.property_copy.tool import COPYABLE_PROPERTIES_2017, SnapshotStore
from .test_cli_property_copy import BUS_REF, SOUND, _make_tool, _params, _snapshot


def targets(n):
    return [{**SOUND, "id": "{" + str(UUID(int=i)) + "}"} for i in range(1, n + 1)]


def test_changed_only_batch_reads_guid_dedup_and_no_stale_reuse(tmp_path):
    objects = targets(205)
    tool, context, _, calls = _make_tool(tmp_path, objects + objects[:1], allow_write=True)
    tool._snapshot_store.put(_snapshot())
    apply = _params("apply", apply_fix=True, field_filter="changed")
    result = tool.run(apply, context)
    assert result.success and len(result.items) == 205
    assert all(row["field"] == "property:Volume" and row["status"] == "ok" for row in result.items)
    reads = [args for uri, args in calls if uri.endswith(".get")]
    assert [len(args["from"]["id"]) for args in reads] == [100, 100, 5] * 2
    assert reads[0]["options"]["return"] == ["id", "@@Volume", "@@Pitch", "@@OutputBus"]
    assert reads[-1]["options"]["return"] == ["id", "@@Volume"]
    assert sum(uri.endswith(".setProperty") for uri, _ in calls) == 205

    calls.clear()
    result = tool.run(_params("compare", field_filter="changed"), context)
    assert result.success and not result.items
    assert len(calls) == 3


def test_many_fields_bounded_for_each_guid_batch_and_results_matched_by_id(tmp_path):
    objects = targets(101)
    tool, context, resolver, _ = _make_tool(tmp_path, objects)
    resolver.resolve = Mock(side_effect=lambda q: [item for item in objects if item["id"] in q["ids"]])
    snapshot = _snapshot()
    snapshot.properties = {key: 0 for key, *_ in COPYABLE_PROPERTIES_2017 if key[0].isalpha()}
    snapshot.references = {}
    tool._snapshot_store.put(snapshot)

    def get(uri, args):
        fields = args["options"]["return"][1:]
        assert 0 < len(fields) <= 32
        assert all(field.startswith("@@") for field in fields)
        return {"return": [
            {"id": guid.upper(), **dict.fromkeys(fields, 1 if guid == objects[2]["id"] else 0)}
            for guid in reversed(args["from"]["id"])
        ]}

    tool.safe_call_waapi = Mock(side_effect=get)
    result = tool.run(_params("compare", field_filter="changed",
                             target={"mode": "ids", "ids": [o["id"] for o in objects]}), context)
    assert result.success and len(result.items) == len(snapshot.properties)
    assert all(row["object_id"] == objects[2]["id"] for row in result.items)
    assert [len(call.args[0]["ids"]) for call in resolver.resolve.call_args_list] == [100, 1]
    assert tool.safe_call_waapi.call_count == 2 * ((len(snapshot.properties) + 31) // 32)


def test_property_batch_reads_raw_or_normalized_2017_flags_and_rejects_conflicting_aliases(tmp_path):
    tool, *_ = _make_tool(tmp_path)
    tool._get_wwise_version = lambda: "2017.1.9"
    guid = SOUND["id"]
    key = "property:IsZeroLatency"
    row = {"id": guid, "@@IsZeroLantency": False}
    tool.safe_call_waapi = Mock(return_value={"return": [row]})
    assert tool._read_field_maps([guid], [key])[guid] == {key: False}
    row["@@IsZeroLatency"] = True
    assert tool._read_field_maps([guid], [key])[guid] == {}


@pytest.mark.parametrize("name,first,second", [
    ("IsZeroLantency", "isZeroLantency", "IsZeroLatency"),
    ("IsZeroLatency", "ISZEROLANTENCY", "iszerolatency"),
    ("Lowpass", "LowPassFilter", "LOWPASS"),
    ("Volume", "Volume", "volume"),
])
def test_same_accessor_aliases_must_agree_even_if_bool_equals_integer(tmp_path, name, first, second):
    tool, *_ = _make_tool(tmp_path)
    row = {"@@" + first: False, "@@" + second: 0, "@" + name: False}
    assert tool._extract_return_value(row, name) == (False, None)
    row["@@" + second] = False
    assert tool._extract_return_value(row, name) == (True, False)
    row["@" + name] = True  # local and inherited accessors are separate evidence
    assert tool._extract_return_value(row, name, strict=True, prefix="@") == (True, True)


def test_alias_conflict_prevents_absorb_changed_write_and_verified_success(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    snapshot = _snapshot()
    snapshot.properties["IsZeroLantency"] = True
    tool._snapshot_store.put(snapshot)
    tool._discover_copyable_fields = Mock(return_value=(["IsZeroLantency", "Volume"], []))
    tool.safe_call_waapi = Mock(return_value={"return": [{
        "id": SOUND["id"], "@@isZeroLantency": False, "@@IsZeroLatency": True, "@@Volume": 5,
    }]})
    tool.call_waapi = Mock(return_value={})
    failed = tool.run(_params("absorb"), context)
    assert not failed.success and tool._snapshot_store.get("GunShot").properties["Volume"] == -6
    fields = ["property:isZeroLantency", "property:ISZEROLATENCY"]
    changed = tool.run(_params("apply", apply_fix=True, field_filter="changed", fields=fields), context)
    assert not changed.success and changed.items[0]["error"] == "unreadable"
    tool.call_waapi.assert_not_called()
    explicit = tool.run(_params("apply", apply_fix=True, fields=fields), context)
    assert not explicit.success and explicit.items[0]["error"] == "unreadable"
    tool.call_waapi.assert_not_called()


def test_conflicting_saved_aliases_do_not_overwrite_or_hide_other_snapshots(tmp_path):
    tool, context, _, calls = _make_tool(tmp_path, allow_write=True)
    good = _snapshot()
    good.name = "Other"
    tool._snapshot_store.put(good)
    bad = _snapshot()
    bad.properties = {"IsZeroLantency": True, "isZeroLatency": False}
    tool._snapshot_store.put(bad)
    tool._snapshot_store = SnapshotStore(tmp_path / "property_snapshots.json")
    result = tool.run(_params("apply", field_filter="all", apply_fix=True), context)
    assert not result.success and "Conflicting snapshot aliases" in result.message
    assert tool._snapshot_store.get("GunShot").properties == bad.properties
    assert tool._snapshot_store.get("Other").properties == good.properties
    assert not calls


def test_reference_aliases_compare_by_identity(tmp_path):
    tool, *_ = _make_tool(tmp_path)
    row = {"@@OutputBus": BUS_REF, "@@OUTPUTBUS": BUS_REF["id"].upper()}
    assert tool._extract_return_value(row, "OutputBus") == (True, BUS_REF)
    row["@@OUTPUTBUS"] = {**BUS_REF, "id": "other"}
    assert tool._extract_return_value(row, "OutputBus") == (False, None)


@pytest.mark.parametrize("version,wire", [("2017.1.9", "IsZeroLantency"), ("2022.1", "IsZeroLatency")])
def test_aliases_use_the_same_version_mapping_for_compare_write_and_readback(tmp_path, version, wire):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._get_wwise_version = lambda: version
    snapshot = _snapshot()
    snapshot.properties = {"IsZeroLantency": True}
    tool._snapshot_store.put(snapshot)
    tool._discover_copyable_fields = Mock(return_value=(["IsZeroLantency"], []))
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [{"id": SOUND["id"], "@@IsZeroLatency": state}]} for state in [False, True]
    ])
    tool.call_waapi = Mock(return_value={})
    result = tool.run(_params("apply", apply_fix=True, field_filter="changed",
                             fields=["property:IsZeroLatency", "property:IsZeroLantency"]), context)
    assert result.success and result.items[0]["field"] == "property:IsZeroLantency"
    assert [call.args[1]["options"]["return"] for call in tool.safe_call_waapi.call_args_list] == [
        ["id", "@@" + wire], ["id", "@@" + wire],
    ]
    tool.call_waapi.assert_called_once_with("ak.wwise.core.object.setProperty",
                                            {"object": SOUND["id"], "property": wire, "value": True})


@pytest.mark.parametrize("reply", [
    None, {"return": []}, {"return": [{"id": SOUND["id"]}]},
    {"return": [{"id": "another", "@@Volume": -6}]},
    {"return": [{"id": SOUND["id"], "@@Volume": -6}] * 2},
])
def test_unreadable_or_ambiguous_is_never_a_diff_or_successful_write(tmp_path, reply):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.safe_call_waapi = Mock(return_value=reply)
    tool.call_waapi = Mock(return_value={})
    fields = ["property:Volume"]
    comparison = tool.run(_params("compare", fields=fields), context)
    assert not comparison.success and comparison.items[0]["diff"] is None
    result = tool.run(_params("apply", apply_fix=True, field_filter="changed", fields=fields), context)
    assert not result.success and result.items[0]["error"] == "unreadable"
    tool.call_waapi.assert_not_called()
    tool.begin_undo_group.assert_not_called()
    result = tool.run(_params("apply", apply_fix=True, fields=fields), context)
    assert not result.success and result.items[0]["error"] == "unreadable"
    tool.call_waapi.assert_not_called()
    assert "Applied 0 field(s); 1 failed" in result.message


def test_silent_failure_isolated_and_inherited_bus_does_not_hide_local_mismatch(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.call_waapi = Mock(return_value={})
    tool.safe_call_waapi = Mock(return_value={"return": [{
        "id": SOUND["id"], "@@Volume": -3.0, "@@Pitch": 0,
        "@@OutputBus": BUS_REF, "@OutputBus": {**BUS_REF, "id": "other"},
    }]})
    result = tool.run(_params("apply", apply_fix=True, field_filter="all"), context)
    assert not result.success
    assert [r["status"] for r in result.items] == ["fail", "ok", "unverified"]
    assert result.items[0]["error"].startswith("readback_mismatch")
    assert "@OutputBus" in tool.safe_call_waapi.call_args.args[1]["options"]["return"]
    assert "Applied 1 field(s); 1 failed" in result.message and "1 unverified" in result.message


def test_real_reference_identity_and_unsupported_fields(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.call_waapi = Mock(return_value={})
    tool.safe_call_waapi = Mock(return_value={"return": [{
        "id": SOUND["id"], "@@OutputBus": BUS_REF, "@OutputBus": BUS_REF["id"].upper(),
    }]})
    result = tool.run(_params("apply", fields=["property:Weight", "reference:OutputBus"], apply_fix=True), context)
    assert result.success and [r["status"] for r in result.items] == ["skip", "ok"]
    tool.call_waapi.assert_called_once_with("ak.wwise.core.object.setReference",
                                            {"object": SOUND["id"], "reference": "OutputBus", "value": BUS_REF["id"]})


def test_cancel_after_first_write_closes_group_without_claiming_success(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    undo = Mock()
    tool.begin_undo_group = Mock(return_value=undo)
    tool.call_waapi = Mock(side_effect=lambda *_: tool.cancel() or {})
    tool.safe_call_waapi = Mock(wraps=tool.safe_call_waapi)
    result = tool.run(_params("apply", apply_fix=True, field_filter="all"), context)
    assert not result.success and not result.can_fix
    assert [r["status"] for r in result.items] == ["unverified", "cancelled", "cancelled"]
    tool.call_waapi.assert_called_once()
    undo.end_group.assert_called_once_with("Property Copy Apply")
    tool.safe_call_waapi.assert_called_once()  # preflight only


def test_absorb_accepts_a_split_query_but_does_not_overwrite_snapshot_on_read_failure(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path)
    tool._snapshot_store.put(_snapshot())
    tool.safe_call_waapi = Mock(side_effect=[
        None, {"return": [{"id": SOUND["id"], "@@Volume": 7}]}, None, None,
    ])
    failed = tool.run(_params("absorb"), context)
    assert not failed.success and tool._snapshot_store.get("GunShot").properties["Volume"] == -6.0
    tool.safe_call_waapi = Mock(side_effect=[
        None, {"return": [{"id": SOUND["id"], "@@Volume": 7}]},
        {"return": [{"id": SOUND["id"], "@@Pitch": 10, "@@OutputBus": BUS_REF}]},
    ])
    inspected = tool.run(_params("absorb"), context)
    assert inspected.success and inspected.plan["snapshot"]["properties"] == {"Volume": 7, "Pitch": 10}
    assert tool._snapshot_store.get("GunShot").properties["Volume"] == -6.0


def test_incomplete_explicit_ids_fail_before_undo(tmp_path):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    result = tool.run(_params("apply", apply_fix=True, field_filter="all",
                             target={"mode": "ids", "ids": [SOUND["id"], "missing"]}), context)
    assert not result.success
    tool.begin_undo_group.assert_not_called()


@pytest.mark.parametrize("reply", [None, {"error": "locked"}])
def test_write_rejection_never_counts_as_ok_even_if_target_already_matches(tmp_path, reply):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.call_waapi = Mock(return_value=reply)
    result = tool.run(_params("apply", apply_fix=True, fields=["property:Pitch"]), context)
    assert not result.success and result.items[0]["status"] == "fail"
    detail, = result.plan["verification"]["details"]
    assert detail["write_error"] and detail["actual_value"] == detail["old_value"] == 0


@pytest.mark.parametrize("field_filter", ["explicit", "changed", "all"])
def test_lost_property_and_reference_replies_verified_only_after_real_change(tmp_path, field_filter):
    tool, context, _, calls = _make_tool(tmp_path, allow_write=True)
    snapshot = _snapshot()
    snapshot.properties.pop("Pitch")
    snapshot.references["OutputBus"] = {**BUS_REF, "id": "{cccccccc-cccc-cccc-cccc-cccccccccccc}"}
    tool._snapshot_store.put(snapshot)
    write = tool.call_waapi

    def lose_reply(uri, args):
        write(uri, args)
        raise TimeoutError("lost reply")

    tool.call_waapi = lose_reply
    result = tool.run(_params("apply", apply_fix=True, field_filter=field_filter,
                              fields=["property:Volume", "reference:OutputBus"]), context)
    assert result.success
    assert [uri.split(".")[-1] for uri, _ in calls] == ["get", "setProperty", "setReference", "get"]
    report = result.plan["verification"]
    assert report["changes_verified"] == 2 and report["unverified"] == report["failed"] == 0
    for detail in report["details"]:
        assert "lost reply" in detail["write_error"] and detail["status"] == "verified"
        assert detail["actual_value"] != detail["old_value"]


@pytest.mark.parametrize("reply", [None, TimeoutError("lost read"), {"return": []}])
def test_ambiguous_property_copy_after_write_error_is_unverified(tmp_path, reply):
    tool, context, _, _ = _make_tool(tmp_path, allow_write=True)
    tool._snapshot_store.put(_snapshot())
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [{"id": SOUND["id"], "@@Volume": -3}]}, reply,
    ])
    tool.call_waapi = Mock(side_effect=TimeoutError("lost write"))
    result = tool.run(_params("apply", apply_fix=True, fields=["property:Volume"]), context)
    assert not result.success and result.items[0]["status"] == "unverified"
    tool.call_waapi.assert_called_once()
    detail, = result.plan["verification"]["details"]
    assert detail["actual_value"] is None and "lost write" in detail["write_error"]
    assert (
        "lost read" in detail["reason"] if isinstance(reply, Exception) else detail["reason"] == "readback_unverified"
    )


@pytest.mark.parametrize("value", ["", "invalid", None])
def test_unknown_version_must_not_guess_a_legacy_alias(tmp_path, value):
    from watt.core.waapi_compat.procedures import WaapiPreparationError
    from watt.tools.base_tool import ToolContext

    tool, _, _, calls = _make_tool(tmp_path, allow_write=True)
    tool._context = ToolContext(wwise_version_getter=(lambda: value) if value is not None else None)
    assert tool._wire_name("Volume") == "Volume"
    with pytest.raises(WaapiPreparationError, match="IsZeroLatency"):
        tool._wire_name("IsZeroLatency", for_write=True)
    assert not calls


def test_failed_version_getter_stops_property_plan_before_write(tmp_path):
    from watt.tools.base_tool import ToolContext

    def failed():
        raise RuntimeError("version unavailable")

    tool, context, _, calls = _make_tool(tmp_path, allow_write=True)
    tool._context = ToolContext(wwise_version_getter=failed)
    tool._snapshot_store.put(_snapshot())
    with pytest.raises(RuntimeError, match="version unavailable"):
        tool.run(_params("apply", apply_fix=True, field_filter="changed"), context)
    assert not calls


def test_unknown_alias_stops_entire_property_batch_before_undo(tmp_path):
    from watt.core.waapi_compat.procedures import WaapiPreparationError

    tool, _, _, calls = _make_tool(tmp_path, allow_write=True)
    rows = [{"object_id": SOUND["id"], "field": "property:" + name, "status": "would_apply"}
            for name in ("Volume", "IsZeroLantency")]
    with pytest.raises(WaapiPreparationError, match="IsZeroLatency"):
        tool._write_and_verify(rows, _snapshot())
    tool.begin_undo_group.assert_not_called()
    assert not calls
