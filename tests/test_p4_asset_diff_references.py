"""Read-only evidence tests using synthetic BNK rows and isolated projects."""
from __future__ import annotations

import json
import struct
from uuid import UUID

import pytest

from watt.core.bnk_unpack import NativeBankSemanticBackend
from watt.core.bnk_unpack.diff import _diff_banks
from watt.tools.bank_evidence import name_id
from watt.tools.p4_asset_diff import references as refs, wwise_lookup as lookup
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from .test_bnk_native_semantic import _build_event_body, _chunk


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


@pytest.mark.parametrize("raw, expected", [
    (123, 123), ("0123", 123), ("0XaB", 171), ("0x0000002A (42)", 42),
    ("42 (0x2a)", 42), ("0xFF (254)", None), ("0x123456789", None), ("4294967296", None),
    ("1e2", None), ("5.2", None), ("42 suffix", None), ("0x02more", None),
    (True, None), (-1, None), (1.2, None), ("9" * 5000, None), (None, None),
])
def test_id_requires_complete_and_consistent_uint32(raw, expected):
    assert refs.extract_wwise_id(raw) == expected


@pytest.mark.parametrize("path, expected", [
    ("ActionInitialValues.idExt", {"*"}), ("ActionInitialValues.ulTargetID", {"*"}),
    ("ExceptParams.Exceptions.ulID", {"*"}), ("OverrideBusId", {"Bus", "AuxBus"}),
    ("PositioningParams.uAttenuationID", {"Attenuation"}), ("AuxParams.auxID", {"AuxBus"}),
    ("EventInitialValues.ulActionID[1]", {"Action"}), ("EventID", {"Event"}),
    ("Effects.fxID", {"*"}), ("Stinger.SegmentID", {"MusicSegment"}),
    ("Stinger.TriggerID", {"Trigger"}), ("StateActionParams.ulTargetStateID", {"State"}),
    ("SwitchActionParams.ulSwitchGroupID", {"SwitchGroup"}), ("ulStateGroupID", {"StateGroup"}),
    ("AkMusicTransitionRule.srcID", {"*"}), ("AkMusicTransitionRule.dstID", {"*"}),
    ("AkDecisionTree.pNodes.Node.audioNodeId", {"*"}), ("idDeviceShareSet", {"AudioDevice"}),
    ("DirectParentID", set()), ("ulChildID", set()), ("AkMusicTransDstRule.uJumpToID", None),
    ("Source.ulPluginID", None), ("Curves.CurveID", None), ("Media.mediaID", None),
    ("AkBankSourceData.sourceID", None), ("ulID", None), ("dstID", None), ("ulNodeID", None),
])
def test_reference_is_scoped_to_supported_properties(path, expected):
    field = "Exports[Bank:CAkAction:0xA].Properties." + path
    assert refs.reference_types_for_property(field, "Bank:CAkAction:0xA") == expected
    row = dict(asset="sound.BNK", property_path=field, base_value="0x2A (42)", local_value="43")
    assert list(refs.reference_requests(row)) == ([] if expected is None else [(42, expected), (43, expected)])


def test_switch_point_output_is_a_switch_reference_only_for_stmg():
    row = {"object_path": "STMG:SwitchPoint:0x13D6E7E8:0", "property_path": "Properties.To",
           "base_value": "750239152", "local_value": "2995942607"}
    assert list(refs.reference_requests(row)) == [(750239152, {"Switch"}), (2995942607, {"Switch"})]
    assert not list(refs.reference_requests(dict(row, object_path="Bank:CAkSound:0x1")))


def test_whole_objects_extract_both_sides_and_curve_identity_without_media():
    row = {
        "asset": "//depot/Windows/A.bnk", "object_path": "Bank:CAkActionPlay:0x1",
        "property_path": "Exports[Bank:CAkActionPlay:0x1]",
        "base_value": json.dumps({"Properties": {
            "idExt": "0xAA", "sourceID": 9, "ulPluginID": 8, "eventID": 0,
            "EventInitialValues.ulActionID": "0xFFFFFFFF", "auxID": True,
        }}),
        "local_value": json.dumps({"Properties": {
            "ActionInitialValues.idExt": 22, "OverrideBusID": 77, "mediaID": 444,
            "Curves.RTPC[RTPCID=0x0000002B, ParamID=4].AkRTPCGraphPoint[From=2.0].To": 99,
        }}),
    }
    assert list(refs.reference_requests(row)) == [
        (170, {"*"}), (22, {"*"}), (77, {"Bus", "AuxBus"}), (43, {"GameParameter"}),
    ]
    row.update(asset="//depot/A.uasset")
    assert not list(refs.reference_requests(row))


@pytest.mark.parametrize("change", ["added", "removed"])
def test_long_event_diff_preserves_distinct_action_references_after_serialization(tmp_path, change):
    # The last action is beyond the display limit. Repeated IDs should cost one lookup.
    body = _build_event_body(150, oid=7, actions=[11] * 50 + [42])
    header = _chunk(b"BKHD", struct.pack("<III", 150, 3, 0))
    path = tmp_path / "Test.bnk"
    path.write_bytes(header)
    empty = NativeBankSemanticBackend().unpack(path)
    path.write_bytes(header + _chunk(b"HIRC", struct.pack("<IBI", 1, 4, len(body)) + body))
    full = NativeBankSemanticBackend().unpack(path)
    pair = (empty, full) if change == "added" else (full, empty)
    rows, truncated = _diff_banks(*pair, max_rows=100)
    assert not truncated
    event, = [row for row in rows if row["object_path"]]
    assert event["change_type"] == change
    assert "[sha256:" in event["local_value" if change == "added" else "base_value"]
    event = json.loads(json.dumps(dict(event, asset=str(path))))
    assert list(refs.reference_requests(event)) == [(11, {"Action"}), (42, {"Action"})]
    assert P4AssetDiffTool._collect_wwise_lookup_requests([event]) == {
        7: {"Event"}, 11: {"Action"}, 42: {"Action"},
    }


@pytest.mark.parametrize("rtpc_type, expected", [
    ("0 | 0x00 [GameParameter]", [(42, {"GameParameter"})]),
    ("1 | 0x01 [MIDIParameter]", []),
    ("2 | 0x02 [Modulator]", [(42, {"LFO", "Envelope", "Time"})]),
    ("4 | 0x04 [Modulator]", [(42, {"LFO", "Envelope", "Time"})]),
])
def test_rtpc_lookup_uses_source_type_for_curves_and_whole_objects(rtpc_type, expected):
    binding = "InitialRTPC.pRTPCMgr.RTPC[RTPCID=0x0000002A,ParamID=3]."
    curve = binding + "AkRTPCGraphPoint[From=0].To"
    version = 140 if rtpc_type.startswith("2 ") else 150

    def bank(level):
        props = {curve: level, binding + "RTPCID": 42, binding + "rtpcType": rtpc_type, binding + "ParamID": 3}
        return {"Header": {"Version": version}, "Exports": [{"ObjectName": "Voice", "Properties": props}]}

    rows, _ = _diff_banks(bank(50), bank(70), max_rows=10)
    row, = rows
    assert list(refs.reference_requests(row)) == expected
    obj, = bank(70)["Exports"]
    assert list(refs.reference_requests(dict(property_path="$", local_value=json.dumps(obj)))) == expected


def test_contextual_ids_require_valid_scope_and_reject_bad_json():
    assert refs.reference_types_for_property("idExt", "Bank:CAkActionPlay:0x1") == {"*"}
    assert refs.reference_types_for_property("idExt", "Bank:CAkSound:0x1") is None
    assert refs.reference_types_for_property("ActionInitialValues.idExt", "Bank:CAkActionSetState:0x1") is None
    for text in ["{", "[]", '{"Properties":{"EventID":12,"EventID":42}}',
                 '{"Properties":{"EventID":42}}' + " " * refs.MAX_OBJECT_JSON, "[" * 2000]:
        assert not list(refs.reference_requests(dict(property_path="$", base_value=text)))
    assert list(refs.reference_requests(dict(
        property_path="RTPC[RTPCID=0xCA, ParamID=3].Value", local_value=3))) == [(202, {"GameParameter"})]


def project(root, xml, folder="Actor-Mixer Hierarchy"):
    units = root / folder
    units.mkdir(parents=True)
    file = root / "Game.wproj"
    file.write_text("<WwiseDocument/>", encoding="utf-8")
    unit = units / "Test.wwu"
    unit.write_text(
        f'<WwiseDocument><WorkUnit ID="{guid(100)}" Name="Test"><ChildrenList>{xml}'
        '</ChildrenList></WorkUnit></WwiseDocument>', encoding="utf-8")
    return str(file), unit


def test_all_candidates_keep_every_project_and_conflict_on_cache_hits(tmp_path, monkeypatch):
    obj = f'<Sound ID="{guid(1)}" ShortID="42" Name="A"/>'
    a, first_unit = project(tmp_path / "A", obj + f'<ActorMixer ID="{guid(2)}" ShortID="42" Name="B"/>')
    b, second_unit = project(tmp_path / "B", obj)
    rows = lookup.project_candidates([a, b, a], {42: {"Sound"}})
    assert [(x["name"], x["guid"], x["project_file"]) for x in rows[42]] == [
        ("A", guid(1), a), ("B", guid(2), a), ("A", guid(1), b)]
    assert rows[42][0]["path"] == r"\Actor-Mixer Hierarchy\Test\A"
    assert rows[42][0]["file_path"] == str(first_unit)
    assert rows[42][2]["file_path"] == str(second_unit)
    assert all(x["source"] == "wwu" and x["short_id"] == 42 for x in rows[42])
    monkeypatch.setattr(lookup.ET, "iterparse", lambda *_a, **_k: pytest.fail("reparsed cached WWU"))
    assert rows == lookup.project_candidates([a, b], {42: set()})
    monkeypatch.setattr(lookup, "MAX_WWISE_OBJECTS", 2)
    with pytest.raises(lookup.WwiseLookupError, match="safety limit"):
        lookup.project_candidates([a, b], {42})


def test_named_collisions_are_evidence_and_not_unique_answers(tmp_path):
    event_id = name_id("Play")
    a, _ = project(tmp_path, f'<Event ID="{guid(1)}" Name="Play"/>'
                   f'<Event ID="{guid(2)}" Name="Other" ShortID="{event_id}"/>', "Events")
    request = {event_id: {"Event"}}
    assert not lookup.scan_wwu_objects(a, request)
    rows = lookup.project_candidates([a], request)
    assert {x["name"] for x in rows[event_id]} == {"Play", "Other"}
    assert not lookup.scan_wwu_objects(a, request)


def test_nested_music_alias_and_independent_type_conflict(tmp_path):
    a, _ = project(tmp_path, f'<MusicPlaylistContainer ID="{guid(1)}" Name="Theme" ShortID="42">'
                   f'<ChildrenList><MusicSegment ID="{guid(2)}" Name="Theme" ShortID="43"/>'
                   '</ChildrenList></MusicPlaylistContainer>', "Interactive Music Hierarchy")
    requests = {42: {"*", "MusicRandomSequenceContainer"}, 43: {"MusicSegment"}}
    result = lookup.scan_wwu_objects(a, requests)
    assert result[43].path == result[42].path + "\\Theme"
    assert result[42].object_type == "MusicPlaylistContainer"
    assert lookup.scan_wwu_objects(a, {42: {"MusicPlaylistContainer", "Sound"}}) == {}


def test_override_bus_allows_one_bus_or_aux_bus_and_rejects_collisions(tmp_path):
    bus = f'<Bus ID="{guid(1)}" Name="Bus" ShortID="42"/>'
    aux = f'<AuxBus ID="{guid(2)}" Name="Aux" ShortID="42"/>'
    request = {42: {"Bus", "AuxBus"}}
    for index, xml in enumerate((bus, aux, bus + aux)):
        a, _ = project(tmp_path / str(index), xml, "Master-Mixer Hierarchy")
        result = lookup.scan_wwu_objects(a, request)
        rows = lookup.project_candidates([a], request)[42]
        assert len(rows) == (2 if index == 2 else 1)
        if index < 2:
            assert result[42].name == ("Bus" if index == 0 else "Aux")
        else:
            assert result == {}
    assert not lookup.has_conflicting_expected_types(request[42])
    assert lookup.has_conflicting_expected_types({"Bus", "Event"})


def test_independent_bus_types_never_turn_into_override_bus_alternatives(tmp_path):
    a, _ = project(tmp_path, f'<Bus Name="Bus" ID="{guid(1)}" ShortID="42"/>', "Master-Mixer Hierarchy")
    alternatives = refs.reference_types_for_property("OverrideBusID")
    merge = lookup.merge_expected_types
    assert merge({"*"}, {"Sound"}) == {"Sound"}
    assert merge({"Bus"}, alternatives) == {"Bus"}
    assert merge(alternatives, {"AuxBus"}) == {"AuxBus"}
    for independent in (merge({"Bus"}, {"AuxBus"}), merge({"AuxBus"}, {"Bus"})):
        conflict = merge(merge(independent, {"*"}), alternatives)
        assert sorted(conflict) == ["AuxBus", "Bus"]
        assert lookup.has_conflicting_expected_types(lookup.normalize_expected_types(conflict))
        assert not lookup.scan_wwu_objects(a, {42: conflict})
        assert lookup.project_candidates([a], {42: conflict})[42][0]["name"] == "Bus"
        ambiguous = set()
        result = lookup.query_waapi_objects({42: conflict}, lambda *_: {"return": [
            {"type": "Bus", "name": "Bus", "shortId": 42, "id": guid(1)}
        ]}, ambiguous_ids=ambiguous)
        assert result == {} and ambiguous == {42}


def test_modulator_alternatives_narrow_only_with_unambiguous_evidence(tmp_path):
    family = {"LFO", "Envelope", "Time"}
    merge = lookup.merge_expected_types
    assert not lookup.has_conflicting_expected_types(family)
    assert merge(family, {"Envelope"}) == merge({"Envelope"}, family) == {"Envelope"}
    conflict = merge({"LFO"}, {"Envelope"})
    assert lookup.has_conflicting_expected_types(merge(conflict, {"Time"}))
    assert lookup.has_conflicting_expected_types(merge(family, conflict))
    single, _ = project(tmp_path / "one", '<ModulatorTime Name="Clock" ShortID="42"/>', "Modulators")
    assert lookup.scan_wwu_objects(single, {42: family})[42].object_type == "ModulatorTime"
    double, _ = project(tmp_path / "two", '<ModulatorEnvelope Name="E" ShortID="42"/>'
                        '<ModulatorLfo Name="L" ShortID="42"/>', "Modulators")
    assert lookup.scan_wwu_objects(double, {42: family}) == {}


def test_invalid_second_project_and_cancellation_never_leave_partial_evidence(tmp_path, monkeypatch):
    a, _ = project(tmp_path / "A", '<SwitchGroup Name="Switch" ShortID="5"/>', "Switches")
    b, unit = project(tmp_path / "B", '<StateGroup Name="State" ShortID="6"/>', "States")
    assert not lookup.project_candidates([a, b], {5, 6}, lambda: True)
    with pytest.raises(lookup.WwiseLookupError):
        lookup.project_candidates([a, str(tmp_path / "missing.wproj")], {5})
    with monkeypatch.context() as patch:
        patch.setattr(lookup, "MAX_WWU_FILES", 1)
        with pytest.raises(lookup.WwiseLookupError, match="safety limit"):
            lookup.project_candidates([a, b], {5, 6})
    unit.write_text('<!DOCTYPE x><x/>', encoding="utf-8")
    with pytest.raises(lookup.WwiseLookupError, match="forbidden"):
        lookup.project_candidates([a, b], {5, 6})
