"""Plugin-local IDs, bounded parameter payloads and versioned effect layouts."""
import hashlib
import struct

import pytest

from watt.core.bnk_unpack import ScanCancelled, UnpackError, decode_hirc_object
from watt.core.bnk_unpack.binary import _BinaryReader, _DecodeError, _PropertyBudget
from watt.core.bnk_unpack.plugins import decode_plugin_params, plugin_param_table


EQ = 0x00690003
EQ_PATH = "FxInitialValues.AkParameterEQFXParams"
# Wwise IntegrationDemo GravelEQ, 2025.1 and 2026.1, with bands 1 and 3 enabled.
GRAVEL_EQ = bytes.fromhex(
    "00000000 00 00000000 00 03 05000000 00000000 "
    "04 0c 00009643 00000000 0000803f "
    "06 0c 00007a44 00000000 0000803f "
    "05 0c 00803b46 00000000 0000803f"
)


@pytest.mark.parametrize("version", [172, 176])
def test_gravel_eq_with_plugin_local_rtpc(version):
    body = (
        struct.pack("<III", 1, EQ, len(GRAVEL_EQ)) + GRAVEL_EQ
        + struct.pack("<BHIBB", 0, 1, 42, 0, 2)  # no media, one RTPC
        + b"\x82\x2f" + struct.pack("<IBH", 7, 2, 0)  # ParamID 303
        + b"\x01\x82\x2f\x02\x01\x00"  # one State property, no groups
        + struct.pack("<H", 1) + b"\x82\x2f" + struct.pack("<Bf", 2, 1.0)
    )
    _, _, props, pos, end = decode_hirc_object(16, version, body)
    assert pos == end
    assert props[f"{EQ_PATH}.uNumBands"] == 3
    assert [props[f"{EQ_PATH}.Band[{i}].bOnOff"] for i in range(3)] == [1, 0, 1]
    assert [props[f"{EQ_PATH}.Band[{i}].fFrequency"] for i in range(3)] == [300, 1000, 12000]
    assert props[f"{EQ_PATH}.Band[1].eFilterType"].endswith("[PEAKINGEQ]")
    for field in ("InitialRTPC.pRTPCMgr.RTPC[0].ParamID", "StateChunk.stateProps[0].id", "propertyValues[0].id"):
        assert props[f"FxInitialValues.{field}"].endswith("[GainBand3]")


@pytest.mark.parametrize("endian", ["<", ">"])
def test_dynamic_eq_has_separate_array_for_all_bands(endian):
    payload = (
        struct.pack(endian + "fBIBBII", -7.5, 1, 1234, 1, 2, 3, 2)
        + struct.pack(endian + "BBfff", 7, 24, 300, -8.5, 2.25)
        + struct.pack(endian + "BBfff", 5, 12, 13000, 0, 1)
        + struct.pack(endian + "4f", 0, 0, 0.1, 0.1)
        + struct.pack(endian + "4f", -30, -12, 0.06, 0.07)
    )
    props = {}
    reader = _BinaryReader(payload, endian)
    budget = _PropertyBudget(100, lambda: False)
    assert decode_plugin_params(reader, EQ, len(payload), 176, "FxInitialValues", props, budget)
    assert props[f"{EQ_PATH}.fOutputLevel"] == -7.5
    assert props[f"{EQ_PATH}.uSidechainMixID"] == 1234
    assert props[f"{EQ_PATH}.Band[0].bDynamicsEnable"] == 0
    assert props[f"{EQ_PATH}.Band[0].uRolloffRate"] == 24
    assert props[f"{EQ_PATH}.Band[0].fGain"] == -8.5
    assert props[f"{EQ_PATH}.Band[1].bDynamicsEnable"] == 1
    assert props[f"{EQ_PATH}.Band[1].fThreshold"] == -30
    assert props[f"{EQ_PATH}.Band[1].fReleaseTime"] == 0.07


@pytest.mark.parametrize("version", [172, 176])
def test_meter_moved_game_parameter_before_rtpc_values(version):
    payload = struct.pack("<BBIBB", 1, 0, 16641, 1, 0)
    if version == 176:
        payload += bytes(4)
    payload += struct.pack("<I5f", 0x0EAE3E02, 0.01, 0.2, 0.25, -60.0, 2.0)
    if version == 176:
        payload += struct.pack("<f", 1.5)
    props = {}
    budget = _PropertyBudget(100, lambda: False)
    assert decode_plugin_params(_BinaryReader(payload), 0x00810003, len(payload), version, "FX", props, budget)
    assert props["FX.AkMeterFXParams.NonRTPC.uGameParamID"] == 0x0EAE3E02
    assert props["FX.AkMeterFXParams.NonRTPC.eMode"].endswith("[RMS]")
    assert props["FX.AkMeterFXParams.RTPC.fHold"] == 0.2
    assert props["FX.AkMeterFXParams.RTPC.fRelease"] == 0.25
    assert props.get("FX.AkMeterFXParams.RTPC.fGain") == (1.5 if version == 176 else None)


def test_plugin_ids_are_independent_of_node_parameters():
    assert plugin_param_table(0x00940002, 125)[4] == "OutputLevel"
    assert plugin_param_table(0x01990002, 176)[4] == "DriverD"
    assert plugin_param_table(EQ, 154)[11] == "GainBand3"
    assert plugin_param_table(EQ, 172)[103] == "GainBand1"
    assert plugin_param_table(0x00810003, 154)[4] == "Min"
    assert plugin_param_table(0x00810003, 172)[4] == "InfiniteHold"
    assert plugin_param_table(0x12340003, 176) == {}


@pytest.mark.parametrize("plugin_id,expected", [(0x00940002, "4 | 0x04 [OutputLevel]"), (0x12340003, 4)])
def test_legacy_fx_rtpc_and_init_use_plugin_ids(plugin_id, expected):
    body = (
        struct.pack("<III", 1, plugin_id, 0)
        + struct.pack("<BHIBBBIBH", 0, 1, 42, 0, 1, 4, 7, 2, 0)
        + struct.pack("<HHBf", 0, 1, 4, -3.0)
    )
    _, _, props, pos, end = decode_hirc_object(18, 125, body)
    assert pos == end
    assert props["FxInitialValues.InitialRTPC.pRTPCMgr.RTPC[0].ParamID"] == expected
    assert props["FxInitialValues.rtpcInit[0].ParamID"] == expected


@pytest.mark.parametrize("payload", [
    bytes(19), GRAVEL_EQ[:-1], GRAVEL_EQ + b"?", GRAVEL_EQ[:11] + b"\x80" + GRAVEL_EQ[12:],
])
def test_unrecognized_eq_layout_hashes_only_the_declared_slice(payload):
    reader = _BinaryReader(b"<" + payload + b">", start=1)
    budget = _PropertyBudget(100, lambda: False)
    props = {}
    assert not decode_plugin_params(reader, EQ, len(payload), 172, "EQ", props, budget)
    assert props == {"EQ.pParamBlockSha256": hashlib.sha256(payload).hexdigest()}
    assert budget.count == 1
    assert reader.u8() == ord(">")


def test_declared_length_must_fit_in_object():
    with pytest.raises(_DecodeError):
        decode_plugin_params(_BinaryReader(bytes(8)), EQ, 61, 172, "EQ", {}, _PropertyBudget(100, lambda: False))


def test_plugin_fallback_does_not_swallow_safety_errors():
    for limit, count, error in ((2, 0, UnpackError), (500, 254, ScanCancelled)):
        cancellation = iter([error is ScanCancelled, False])
        budget = _PropertyBudget(limit, lambda: next(cancellation))
        budget.count = count
        with pytest.raises(error):
            decode_plugin_params(_BinaryReader(bytes(12)), 0x00650002, 12, 145, "Source", {}, budget)


def test_unknown_plugin_can_cancel_during_hashing():
    ticks = iter([False, True])
    budget = _PropertyBudget(100, lambda: next(ticks))
    payload = bytes(1024 * 1024 + 1)
    with pytest.raises(ScanCancelled):
        decode_plugin_params(_BinaryReader(payload), 0x12340003, len(payload), 172, "Fx", {}, budget)
