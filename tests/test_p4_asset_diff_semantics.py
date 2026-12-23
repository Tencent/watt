"""Semantics are additional evidence for a single native BNK row, never a replacement."""
from copy import deepcopy
import json

import pytest

from watt.tools.p4_asset_diff.semantics import explain


OBJECT = "Bank:CAkSound:0x026F4A2C"
NODE = f"Exports[{OBJECT}].Properties.SoundInitialValues.NodeBaseParams"
RTPC = f"{NODE}.InitialRTPC.pRTPCMgr.RTPC[RTPCID=0xFD33A96A,ParamID=2]"


def row(path, before="1", after="2", **changes):
    return dict(asset="//depot/Windows/Test.bnk", object_path=OBJECT, property_path=path,
                base_value=before, local_value=after, change_type="changed", status_code="changed") | changes


@pytest.mark.parametrize("path,kind,known,unknown", [
    ("byBitVector", "priority_midi_flags", "bEnableMidiNoteTracking", 0xC0),
    ("AdvSettingsParams.byBitVector", "adv_settings_flags", "bUseVirtualBehavior", 0xE4),
    ("AdvSettingsParams.byBitVector#2", "analysis_flags", "bNormalizeLoudness", 0xF0),
])
def test_bit_layouts_do_not_bleed_between_adjacent_bytes(path, kind, known, unknown):
    source = row(NODE + "." + path, 0, "255 | 0xFF")
    original = deepcopy(source)
    zh, en = explain(source), explain(source, "en-US")
    assert source == original
    assert zh["kind"] == en["kind"] == kind and zh["summary"] != en["summary"]
    for annotation in zh, en:
        details = annotation["details"]
        assert details["base_value"] == 0 and details["local_value"] == "255 | 0xFF"
        assert details["before"]["flags"] == [] and details["before"]["value"] == 0
        assert details["after"]["unknown_bits"] == unknown
        assert details["disabled"] == [] and known in details["enabled"]
        assert "0x00" in annotation["summary"] and "0xFF" in annotation["summary"]
        assert f"0x{unknown:02X}" in annotation["summary"]


def test_added_flag_byte_has_no_invented_previous_state():
    path = NODE + ".AdvSettingsParams.byBitVector[sha256=95a3115265b0b75b]"
    result = explain(row(path, "", "0x29", change_type="added"))
    assert result["details"]["before"] is None
    assert result["details"]["after"]["flags"] == ["bKillNewest", "bIgnoreParentMaxNumInst"]
    assert "未识别位 0x20" in result["summary"]
    assert "disabled" not in result["details"] and "enabled" not in result["details"]


def test_enables_and_disables_are_independent_of_unknown_bits_and_locale():
    result = explain(row(NODE + ".byBitVector", "0x81", "2"), "en")
    assert result["details"]["disabled"] == ["bPriorityOverrideParent"]
    assert result["details"]["enabled"] == ["bPriorityApplyDistFactor"]
    assert "Unknown bits 0x80" in result["summary"]


@pytest.mark.parametrize("field,description", [
    ("rtpcType", "Control source type"), ("rtpcAccum", "Accumulation"), ("eScaling", "Scaling"),
    ("rtpcCurveID", "Curve ID"), ("ulSize", "Curve point count"),
])
def test_binding_field_keeps_raw_display_and_machine_identity(field, description):
    original = "0 | 0x00 [None]"
    source = row(RTPC + "." + field, original, "", change_type="removed")
    result = explain(source, "en")
    assert result["kind"] == "rtpc_binding"
    assert "Pitch" in result["summary"] and description in result["summary"]
    assert "0xFD33A96A" in result["summary"] and original in result["summary"]
    assert result["details"] == {
        "rtpc_id": 0xFD33A96A, "param_id": 2, "parameter": "Pitch", "field": field,
        "base_value": original, "local_value": "", "change_type": "removed",
    }
    assert json.loads(json.dumps(result)) == result


@pytest.mark.parametrize("vertex", ["0", "-1.5", "1.2e-06"])
@pytest.mark.parametrize("field", ["From", "To", "Interp"])
def test_point_uses_stable_input_including_signed_decimals_and_scientific_notation(vertex, field):
    source = row(RTPC + f".pRTPCMgr.AkRTPCGraphPoint[From={vertex}].{field}", "-0.5", "0.0")
    result = explain(source, "zh-CN")
    assert result["kind"] == "rtpc_point"
    assert result["details"]["field"] == field
    assert result["details"]["point_from"] == vertex
    assert "音高" in result["summary"] and f"曲线输入 {vertex}" in result["summary"]
    assert "-0.5 → 0.0" in result["summary"]


def test_historical_values_do_not_require_an_overwritten_local_file():
    source = row(RTPC + ".AkRTPCGraphPoint[From=2].To", "", change_type="added", target_value=0)
    del source["local_value"]
    result = explain(source)
    assert result["details"]["local_value"] == 0 and result["summary"].endswith("0")
    assert "local_value" not in source


def test_shared_engine_reordered_bindings_keep_the_edited_curve_identity():
    from watt.core.bnk_unpack.engine import _normalize_semantic_properties, diff_json

    def bank(order):
        values = {}
        for index, (param, output) in enumerate(order):
            entry = f"NodeBaseParams.InitialRTPC.pRTPCMgr.RTPC[{index}]."
            point = entry + "pRTPCMgr.AkRTPCGraphPoint[0]."
            values.update({entry + "RTPCID": 0xFD33A96A, entry + "ParamID": param,
                           point + "From": -1.5, point + "To": output})
        return {"Exports": [{"ObjectName": OBJECT, "Properties": _normalize_semantic_properties(values)}]}

    rows, truncated = diff_json(bank([(2, 80), (0, -1)]), bank([(0, -1), (2, 90)]))
    assert len(rows) == 1 and not truncated
    result = explain(rows[0], "en")
    assert result["kind"] == "rtpc_point" and result["details"]["parameter"] == "Pitch"
    assert result["details"]["point_from"] == "-1.5" and "80 → 90" in result["summary"]


@pytest.mark.parametrize("field", ["ulNumRTPC", "uNumCurves", "pRTPCMgr.$count"])
def test_binding_count_accepts_both_bank_version_layouts(field):
    result = explain(row(NODE + ".InitialRTPC." + field))
    assert result["kind"] == "rtpc_count"
    assert "RTPC 绑定数量" in result["summary"]


@pytest.mark.parametrize("param_id,expected", [
    (6, "Initial delay"),
    (7, "Make-up gain"),
    (17, "Priority"),
    (33, "Bypass all FX"),
    (39, "User aux send volume 0"),
    (80, "Parameter 80"),
])
def test_parameter_table_and_numeric_fallback(param_id, expected):
    source = row(RTPC.replace("ParamID=2", f"ParamID={param_id}") + ".rtpcType")
    assert explain(source, "en")["details"]["parameter"] == expected
    source["object_path"] = "Bank:CAkLFOModulator:0x026F4A2C"
    assert explain(source, "en")["details"]["parameter"] == f"Parameter {param_id}"


@pytest.mark.parametrize("param_id,expected_en", [
    (0, "Volume"),
    (1, "Pitch"),
    (2, "Low-pass filter"),
    (3, "High-pass filter"),
    (6, "Priority"),
    (7, "Mute ratio"),
    (34, "Initial delay"),
])
def test_parameter_table_uses_v150_mapping_when_bank_version_is_present(param_id, expected_en):
    source = row(RTPC.replace("ParamID=2", f"ParamID={param_id}") + ".rtpcType", local_bank_version=150)
    assert explain(source, "en")["details"]["parameter"] == expected_en


@pytest.mark.parametrize("version,param_id,expected", [
    (89, 4, "Bus volume"), (113, 8, "Priority"),
    (118, 16, "Priority"), (125, 16, "Max instances"),
    (132, 47, "User aux send LPF 0"), (145, 47, "Reflections volume"),
    (150, 56, "Parameter 56"), (154, 56, "Attenuation distance scaling"),
    (172, 16, "Output bus high-shelf filter"), (176, 27, "Game aux send high-shelf filter"),
    (154, 34, "Initial delay"), (176, 36, "Initial delay"),
    (0x80000091, 2, "Pitch"),
])
def test_rtpc_label_follows_the_native_schema(version, param_id, expected):
    path = RTPC.replace("ParamID=2", f"ParamID={param_id}") + ".rtpcType"
    assert explain(row(path, bank_version=version), "en")["details"]["parameter"] == expected


@pytest.mark.parametrize("owner", ["CAkFxShareSet", "CAkFxCustom", "CAkAudioDevice", "CAkTimeModulator"])
def test_non_node_rtpc_targets_keep_the_numeric_id(owner):
    source = row(RTPC + ".rtpcType", object_path=f"Bank:{owner}:0x00000007", bank_version=150)
    assert explain(source, "en")["details"]["parameter"] == "Parameter 2"


@pytest.mark.parametrize("unsupported", [
    row("Properties.byBitVector"), row(NODE + ".byBitVector#2"), row(NODE + ".AdvSettingsParams.byBitVector#3"),
    row(NODE + ".byBitVector.$type"), row(NODE + ".byBitVector", -1), row(NODE + ".byBitVector", "256"),
    row(NODE + ".byBitVector", "unknown"), row(NODE + ".byBitVector", True),
    row(NODE + ".byBitVector", asset="//depot/Audio.uasset"), row(NODE + ".byBitVector", status_code="truncated"),
    row(NODE + ".Unrelated.uNumCurves"), row("Properties.pRTPCMgr.$count"),
    row(NODE + ".InitialRTPC.RTPC[0].rtpcType"), row(RTPC + ".pRTPCMgr.AkRTPCGraphPoint[0].To"),
    row(RTPC + ".AkRTPCGraphPoint[From=nan].To"), row(RTPC + ".AkRTPCGraphPoint[From=1e999].To"),
    row(RTPC + ".AkRTPCGraphPoint[From=0].To#2"), row(RTPC + ".unknown"),
    row(RTPC.replace("ParamID=2", "ParamID=4294967296") + ".rtpcType"),
    row(RTPC.replace("0xFD33A96A", "0x00000000") + ".rtpcType"), {}, None,
])
def test_ambiguous_or_unrelated_data_stays_raw(unsupported):
    assert explain(unsupported) == {}
