"""Stable RTPC identities for the shared native SoundBank diff pipeline."""
import struct

import pytest

from watt.core.bnk_unpack.engine import (
    WwiseBankBackend, _normalize_semantic_properties, diff_json,
)
from watt.core.bnk_unpack.native_semantic import NativeBankSemanticBackend


PREFIX = "SoundInitialValues.NodeBaseParams.InitialRTPC.pRTPCMgr."
BINDING = "RTPC[RTPCID=0xFD33A96A,ParamID=2]."


def _chunk(tag: bytes, payload: bytes) -> bytes:
    return tag + struct.pack("<I", len(payload)) + payload


def _build_sound_bnk(path, curves, *, bank_version: int = 145):
    """Build a minimal valid Wwise SoundBank containing one CAkSound with RTPC curves."""
    # AkBankSourceData (v145): ulPluginID(4) + StreamType(1) + sourceID(4) + memSize(4) + bits(1)
    src = struct.pack("<IBIIB", 0x00010001, 0, 1001, 2048, 0)
    # NodeBaseParams (v145):
    # NodeInitialFx(ovFx=0, nFx=0, ovMeta=0, nMeta=0) + bOverrideAttachment(1) +
    # OverrideBusId(4) + DirectParentID(4) + byBitVector(1) +
    # pProps(0) + pRangedProps(0) + Positioning(0) + Aux(0, reflections=0) +
    # AdvSettings(6B) + StateChunk(0, 0)
    node = (
        struct.pack("<BBBB", 0, 0, 0, 0)
        + struct.pack("<BIIB", 0, 0, 0, 0)
        + b"\x00\x00"  # pProps, pRangedProps
        + b"\x00"  # PositioningParams
        + struct.pack("<BI", 0, 0)  # AuxParams + reflectionsAuxBus
        + struct.pack("<BBHBB", 0, 0, 1, 0, 0)  # AdvSettingsParams
        + b"\x00\x00"  # StateChunk
    )
    rtpc = bytearray(struct.pack("<H", len(curves)))
    for param, points in curves:
        rtpc.extend(struct.pack("<IBBBIB", 0xFD33A96A, 0, 2, param, 99, 0))
        rtpc.extend(struct.pack("<H", len(points)))
        for x, y in points:
            rtpc.extend(struct.pack("<ffI", float(x), float(y), 4))
    body = struct.pack("<I", 55) + src + node + bytes(rtpc)
    hirc = struct.pack("<I", 1) + struct.pack("<BI", 2, len(body)) + body
    bkhd = struct.pack("<III", bank_version, 7, 0)
    path.write_bytes(_chunk(b"BKHD", bkhd) + _chunk(b"HIRC", hirc))
    return path


def parsed(tmp_path, curves):
    bank = _build_sound_bnk(tmp_path / f"rtpc_{len(curves)}_{id(curves)}.bnk", curves)
    backend = NativeBankSemanticBackend(WwiseBankBackend())
    return backend.unpack(bank)


def test_reordering_bindings_and_points_does_not_count_as_edits(tmp_path):
    pitch = [(0.0, 50), (-1.5, 25)]
    volume = [(0.0, -10), (1.0, 0)]
    before = parsed(tmp_path, [(2, pitch), (0, volume)])
    after = parsed(tmp_path, [(0, volume), (2, pitch[::-1])])
    # Ignore RawBodySha256 which reflects wire order; compare Properties directly.
    b_props = {
        "Exports": [
            {"ObjectName": e["ObjectName"], "Properties": e["Properties"]}
            for e in before["Exports"]
            if e.get("Kind") == "HIRC"
        ]
    }
    a_props = {
        "Exports": [
            {"ObjectName": e["ObjectName"], "Properties": e["Properties"]}
            for e in after["Exports"]
            if e.get("Kind") == "HIRC"
        ]
    }
    assert diff_json(b_props, a_props) == ([], False)
    props = b_props["Exports"][0]["Properties"]
    root = PREFIX + BINDING
    assert props[root + "RTPCID"] == 0xFD33A96A
    assert props[root + "ParamID"] == "2 | 0x02 [Pitch]"
    assert props[root + "pRTPCMgr.AkRTPCGraphPoint[From=-1.5].To"] == 25.0
    assert props[root + "pRTPCMgr.AkRTPCGraphPoint[From=0].To"] == 50.0
    assert props[PREFIX + "RTPC[RTPCID=0xFD33A96A,ParamID=0].pRTPCMgr.AkRTPCGraphPoint[From=0].To"] == -10.0


def test_deleting_one_binding_does_not_mask_a_simultaneous_point_edit(tmp_path):
    before = parsed(tmp_path, [(0, [(0, -10)]), (2, [(0, 50), (1, 100)])])
    after = parsed(tmp_path, [(2, [(1, 100), (0, 75)])])
    b_props = {
        "Exports": [
            {"ObjectName": e["ObjectName"], "Properties": e["Properties"]}
            for e in before["Exports"]
            if e.get("Kind") == "HIRC"
        ]
    }
    a_props = {
        "Exports": [
            {"ObjectName": e["ObjectName"], "Properties": e["Properties"]}
            for e in after["Exports"]
            if e.get("Kind") == "HIRC"
        ]
    }
    rows, truncated = diff_json(b_props, a_props)
    assert not truncated
    retained = [r for r in rows if BINDING in r["property_path"]]
    assert len(retained) == 1 and retained[0]["change_type"] == "changed"
    assert retained[0]["property_path"].endswith(".pRTPCMgr.AkRTPCGraphPoint[From=0].To")
    assert (retained[0]["base_value"], retained[0]["local_value"]) == ("50.0", "75.0")
    assert all(r["change_type"] == "removed" for r in rows if "ParamID=0]" in r["property_path"])
    assert len([r for r in rows if "ParamID=0]" in r["property_path"]]) == 10


def test_duplicate_binding_identity_preserves_both_raw_paths_and_scopes_conflicts():
    source = {}
    for parent, index in [("A", 0), ("A", 1), ("B", 0)]:
        prefix = f"{parent}.RTPC[{index}]."
        source[prefix + "RTPCID"] = "0xFD33A96A"
        source[prefix + "ParamID"] = "2 | 0x02 [Pitch]"
        source[prefix + "AkRTPCGraphPoint[3].From"] = 1
        source[prefix + "AkRTPCGraphPoint[3].To"] = 10 + index
    normalized = _normalize_semantic_properties(source)
    assert len(normalized) == len(source)
    assert all(normalized[k] == v for k, v in source.items() if k.startswith("A."))
    assert normalized["B." + BINDING + "AkRTPCGraphPoint[From=1].To"] == 10


@pytest.mark.parametrize("invalid", [
    {"RTPCID": None}, {"RTPCID": -1}, {"RTPCID": 0x100000000}, {"ParamID": "2 [Pitch]"},
    {"RTPCID#2": 42}, {"ParamID#2": 2}, {"ParamID": None}, {"ParamID": 1.5},
])
def test_invalid_or_repeated_direct_identity_fields_leave_indexed_paths(invalid):
    fields = {"RTPCID": 88, "ParamID": 2, "Nested.ParamID": 3, "eScaling": 0, **invalid}
    source = {"RTPC[0]." + k: v for k, v in fields.items() if v is not None}
    assert _normalize_semantic_properties(source) == source


def test_repeated_missing_and_nonfinite_point_inputs_do_not_merge_or_erase_fields():
    fields = {
        "RTPCID": 0xFD33A96A, "ParamID": 2,
        "AkRTPCGraphPoint[0].From": 0, "AkRTPCGraphPoint[0].To": 1,
        "AkRTPCGraphPoint[1].From": -0.0, "AkRTPCGraphPoint[1].To": 2,
        "AkRTPCGraphPoint[2].From": "nan", "AkRTPCGraphPoint[3].To": 3,
        "AkRTPCGraphPoint[4].From": "1e9999", "AkRTPCGraphPoint[5].From": 5,
        "AkRTPCGraphPoint[5].From#2": 6,
    }
    source = {"RTPC[0]." + k: v for k, v in fields.items()}
    assert _normalize_semantic_properties(source) == {BINDING + k: v for k, v in fields.items()}


def test_occupied_stable_paths_and_non_rtpc_curves_stay_untouched():
    source = {
        "RTPC[0].RTPCID": 0xFD33A96A, "RTPC[0].ParamID": 2,
        BINDING + "eScaling": 33,
        "Attenuation.AkRTPCGraphPoint[3].From": 4,
        "Attenuation.AkRTPCGraphPoint[3].To": 5,
        "OtherRTPC[0].RTPCID": 17, "OtherRTPC[0].ParamID": 3,
        "EventInitialValues.actions.Action[0].ActionID": 90,
    }
    assert _normalize_semantic_properties(source) == source


def test_legacy_analysis_exports_preserve_identity_and_hide_internal_helpers():
    from watt.core.bnk_unpack import diff, engine, types
    from watt.tools.p4_asset_diff import core

    for name in engine.__all__:
        assert getattr(core, name) is getattr(engine, name)
    assert core.diff_json is diff.diff_json
    assert core._normalize_semantic_properties is diff._normalize_semantic_properties
    assert core._NOISE_KEYS is types._NOISE_KEYS
    assert "_normalize_semantic_properties" not in core.__all__
    assert core.NativeBankSemanticBackend is NativeBankSemanticBackend
    with pytest.raises(AttributeError):
        getattr(core, "missing_member")
