"""Unit tests for WATT's clean-room native SoundBank HIRC + STMG semantic decoder."""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from watt.core.bnk_unpack import (
    NATIVE_PARSER_VERSION,
    NativeBankSemanticBackend,
    ScanCancelled,
    UnpackError,
    WwiseBankBackend,
    preview_bank,
)
from watt.core.bnk_unpack.native_semantic import (
    decode_hirc_object,
    decode_stmg_chunk,
)
from watt.tools.p4_asset_diff import references, semantics


def _chunk(tag: bytes, payload: bytes, endian: str = "<") -> bytes:
    return tag + struct.pack(f"{endian}I", len(payload)) + payload


def _build_node_base(
    ver: int,
    *,
    endian: str = "<",
    parent_id: int = 0x22222222,
    bus_id: int = 0x33333333,
    props: list[tuple[int, bytes]] | None = None,
    aux_bits: int = 0,
    adv_bits1: int = 0x02,
    adv_bits2: int = 0x04,
    rtpc_curves: list[tuple[int, int, list[tuple[float, float, int]]]] | None = None,
    attenuation_v125: int = 0,
    has_feedback: bool = False,
) -> bytes:
    e = endian
    out = bytearray()
    # NodeInitialFxParams: ovFx=0, nFx=0
    out.extend(struct.pack(f"{e}BB", 0, 0))
    if ver >= 136:
        out.extend(struct.pack(f"{e}BB", 0, 0))  # ovMeta=0, nMeta=0
    if ver <= 145:
        out.extend(struct.pack(f"{e}B", 0))  # bOverrideAttachmentParams
    out.extend(struct.pack(f"{e}IIB", bus_id, parent_id, 0x01))  # OverrideBus, DirectParent, byBitVector
    # pProps
    props = props or []
    out.extend(struct.pack(f"{e}B", len(props)))
    for pid, _ in props:
        out.extend(struct.pack(f"{e}B", pid))
    for _, raw in props:
        out.extend(raw)
    # pRangedProps (empty)
    out.extend(struct.pack(f"{e}B", 0))
    # PositioningParams
    if ver <= 125 and attenuation_v125:
        out.extend(struct.pack(f"{e}BBI", 0x11, 0x10, attenuation_v125))
    else:
        out.extend(struct.pack(f"{e}B", 0))
    # AuxParams
    out.extend(struct.pack(f"{e}B", aux_bits))
    if ver >= 135:
        out.extend(struct.pack(f"{e}I", 0))
    # AdvSettingsParams
    out.extend(struct.pack(f"{e}BBHBB", adv_bits1, 0, 10, 0, adv_bits2))
    # StateChunk (empty)
    out.extend(struct.pack(f"{e}BB", 0, 0))
    # InitialRTPC
    curves = rtpc_curves or []
    out.extend(struct.pack(f"{e}H", len(curves)))
    for rtpc_id, param_id, pts in curves:
        out.extend(struct.pack(f"{e}IBBBIB", rtpc_id, 0, 2, param_id, 7, 0))
        out.extend(struct.pack(f"{e}H", len(pts)))
        for x, y, interp in pts:
            out.extend(struct.pack(f"{e}ffI", x, y, interp))
    if ver <= 126 and has_feedback:
        out.extend(struct.pack(f"{e}I", 0))  # FeedbackInfo.usBusId
    return bytes(out)


def _build_sound_body(
    ver: int,
    *,
    endian: str = "<",
    oid: int = 0x026F4A2C,
    source_id: int = 0x11111111,
    volume: float = -3.5,
    attenuation_id: int = 0x1D07602B,
    aux_bits: int = 0,
    rtpc_curves=None,
) -> bytes:
    e = endian
    # AkBankSourceData
    src = bytearray(struct.pack(f"{e}IBI", 0x00010001, 0, source_id))
    if ver > 150:
        src.extend(struct.pack(f"{e}I", 0xCAFEBABE))  # uCacheID
    src.extend(struct.pack(f"{e}IB", 4096, 0))

    props: list[tuple[int, bytes]] = [(0, struct.pack(f"{e}f", volume))]
    att_v125 = 0
    if ver <= 125:
        att_v125 = attenuation_id
        props.append((58, struct.pack(f"{e}I", 0)))  # Loop
    elif ver <= 145:
        props.append((58, struct.pack(f"{e}I", 0)))  # Loop
        props.append((70, struct.pack(f"{e}I", attenuation_id)))  # AttenuationID
    elif ver <= 150:
        props.append((84, struct.pack(f"{e}I", 0)))  # Loop
        props.append((85, struct.pack(f"{e}I", attenuation_id)))  # AttenuationID
    else:
        props.append((74, struct.pack(f"{e}I", 0)))  # Loop
        props.append((75, struct.pack(f"{e}I", attenuation_id)))  # AttenuationID

    node = _build_node_base(
        ver,
        endian=e,
        props=props,
        aux_bits=aux_bits,
        rtpc_curves=rtpc_curves,
        attenuation_v125=att_v125,
    )
    return struct.pack(f"{e}I", oid) + bytes(src) + node


def _build_event_body(
    ver: int, *, endian: str = "<", oid: int = 0x44444444, actions: list[int] = (0x55555555,)
) -> bytes:
    e = endian
    out = bytearray(struct.pack(f"{e}I", oid))
    if ver >= 172:
        out.extend(b"\x00" * 7)
    out.extend(struct.pack(f"{e}B", len(actions)))
    for aid in actions:
        out.extend(struct.pack(f"{e}I", aid))
    return bytes(out)


def _build_stmg_bytes(ver: int, *, endian: str = "<", with_texture: bool = True) -> bytes:
    e = endian
    out = bytearray()
    if ver >= 145:
        out.extend(struct.pack(f"{e}H", 0))
    out.extend(struct.pack(f"{e}fH", -96.3, 256))
    if ver >= 126:
        out.extend(struct.pack(f"{e}H", 50))
    if ver >= 172:
        out.extend(struct.pack(f"{e}I", 0))
    # 1 state group with 1 transition
    out.extend(struct.pack(f"{e}IIII", 1, 0x11111111, 200, 1))
    out.extend(struct.pack(f"{e}III", 0x22222222, 0x33333333, 150))
    # 1 switch group with 1 point
    out.extend(struct.pack(f"{e}IIIBI", 1, 0x44444444, 0x55555555, 0, 1))
    out.extend(struct.pack(f"{e}fII", 10.0, 2995942607, 4))
    # 1 game parameter
    out.extend(struct.pack(f"{e}IIfIffB", 1, 0x55555555, 0.5, 1, 0.25, 0.75, 0))
    if with_texture:
        out.extend(struct.pack(f"{e}IIffffff", 1, 0x66666666, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6))
    return bytes(out)


@pytest.mark.parametrize("ver", [125, 132, 145, 150, 152, 154, 172, 176])
@pytest.mark.parametrize("endian", ["<", ">"])
def test_native_sound_and_event_decode_across_versions_and_endianness(tmp_path: Path, ver: int, endian: str):
    curves = [(0xFD33A96A, 2, [(0.0, 50.0, 4), (1.0, 100.0, 9)])]
    sound_body = _build_sound_body(ver, endian=endian, volume=-3.5, attenuation_id=0x1D07602B, rtpc_curves=curves)
    event_body = _build_event_body(ver, endian=endian, oid=0x44444444, actions=[0x55555555])

    hirc = (
        struct.pack(f"{endian}I", 2)
        + struct.pack(f"{endian}BI", 2, len(sound_body)) + sound_body
        + struct.pack(f"{endian}BI", 4, len(event_body)) + event_body
    )
    bkhd = struct.pack(f"{endian}III", ver, 99, 0)
    stmg = _build_stmg_bytes(ver, endian=endian, with_texture=(ver >= 132))
    bank = tmp_path / f"v{ver}_{'le' if endian == '<' else 'be'}.bnk"
    bank.write_bytes(
        _chunk(b"BKHD", bkhd, endian)
        + _chunk(b"STMG", stmg, endian)
        + _chunk(b"HIRC", hirc, endian)
    )

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["HircParser"] == NATIVE_PARSER_VERSION
    assert unpacked["Header"]["StmgParser"] == NATIVE_PARSER_VERSION

    by_name = {item["ObjectName"]: item for item in unpacked["Exports"]}
    sound = by_name["Bank:CAkSound:0x026F4A2C"]
    props = sound["Properties"]
    assert props["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.Volume"] == -3.5
    assert props["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.Loop"] == 0
    if ver <= 125:
        assert props["SoundInitialValues.NodeBaseParams.PositioningParams.uAttenuationID"] == 0x1D07602B
    else:
        assert props["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.AttenuationID"] == 0x1D07602B

    # RTPC normalized path works with semantics.explain and references.reference_requests
    rtpc_to = (
        "SoundInitialValues.NodeBaseParams.InitialRTPC.pRTPCMgr.RTPC[RTPCID=0xFD33A96A,ParamID=2]"
        ".pRTPCMgr.AkRTPCGraphPoint[From=1].To"
    )
    assert props[rtpc_to] == 100.0
    row = {
        "asset": "//depot/Windows/Test.bnk",
        "bank_version": unpacked["Header"]["Version"],
        "object_path": "Bank:CAkSound:0x026F4A2C",
        "property_path": f"Exports[Bank:CAkSound:0x026F4A2C].Properties.{rtpc_to}",
        "change_type": "changed",
        "base_value": "50.0",
        "local_value": "100.0",
    }
    explained = semantics.explain(row, "en")
    assert explained["kind"] == "rtpc_point"
    assert explained["details"]["parameter"] == ("Low-pass filter" if ver >= 150 else "Pitch")
    assert (0xFD33A96A, {"GameParameter"}) in list(references.reference_requests(row))

    # AdvSettings bit vector #1 and #2 both decoded cleanly
    assert props["SoundInitialValues.NodeBaseParams.AdvSettingsParams.byBitVector"] == 0x02
    assert props["SoundInitialValues.NodeBaseParams.AdvSettingsParams.byBitVector#2"] == 0x04

    # Event & STMG decoded cleanly
    event = by_name["Bank:CAkEvent:0x44444444"]
    assert event["Properties"]["EventInitialValues.actions.Action[0].ulActionID"] == 0x55555555
    assert by_name["STMG:GlobalSettings"]["Properties"]["fVolumeThreshold"] == -96.3
    assert by_name["STMG:SwitchPoint:0x44444444:10"]["Properties"]["To"] == 2995942607
    assert by_name["STMG:GameParameter:0x55555555"]["Properties"]["fValue"] == 0.5
    if ver >= 132:
        assert by_name["STMG:AcousticTexture:0x66666666"]["Properties"]["fScattering"] == 0.6


def test_native_music_track_v172_vs_v176_lookahead():
    # Minimal CAkMusicTrack with 0 sources, 0 playlist items, 0 automations, trackType=0
    node_172 = _build_node_base(172)
    body_172 = struct.pack("<IIBI", 0x2A4AE09B, 0, 0, 0) + struct.pack("<I", 0) + node_172 + struct.pack("<Bi", 0, 100)
    cls, oid, props, pos, end = decode_hirc_object(11, 172, body_172)
    assert cls == "CAkMusicTrack" and oid == 0x2A4AE09B and pos == end
    assert props["MusicTrackInitialValues.iLookAheadTime"] == 100

    # Wwise 2026.1 (v176) removes trailing iLookAheadTime
    body_176 = struct.pack("<IIBI", 0x2A4AE09B, 0, 0, 0) + struct.pack("<I", 0) + node_172 + struct.pack("<B", 0)
    cls, oid, props, pos, end = decode_hirc_object(11, 176, body_176)
    assert cls == "CAkMusicTrack" and oid == 0x2A4AE09B and pos == end
    assert "MusicTrackInitialValues.iLookAheadTime" not in props


def test_native_modulator_properties_do_not_inherit_node_labels():
    # TypeCode 19 in v145 = CAkLFOModulator
    body = (
        struct.pack("<I", 0x1F0A73AA)
        + struct.pack("<BBf", 1, 0, 2.5)  # pProps: pid=0 -> Scope (AkModulatorPropID), NOT Volume
        + struct.pack("<B", 0)  # pRangedProps
        + struct.pack("<H", 0)  # InitialRTPC
    )
    cls, oid, props, pos, end = decode_hirc_object(19, 145, body)
    assert cls == "CAkLFOModulator" and oid == 0x1F0A73AA and pos == end
    assert props["ModulatorInitialValues.pProps.AkPropBundle[0].pID"] == "0 [Scope]"
    assert "Volume" not in props["ModulatorInitialValues.pProps.AkPropBundle[0].pID"]


def test_native_partial_fallback_preserves_unknown_future_hirc_object(tmp_path: Path):
    event_body = _build_event_body(150, oid=0x11111111, actions=[0x22222222])
    unknown_body = struct.pack("<III", 0x99999999, 1, 2)
    hirc = (
        struct.pack("<I", 2)
        + struct.pack("<BI", 4, len(event_body)) + event_body
        + struct.pack("<BI", 99, len(unknown_body)) + unknown_body
    )
    bank = tmp_path / "Mixed.bnk"
    bank.write_bytes(_chunk(b"BKHD", struct.pack("<III", 150, 7, 0)) + _chunk(b"HIRC", hirc))

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["HircParser"] == f"{NATIVE_PARSER_VERSION}-partial"
    by_name = {item["ObjectName"]: item for item in unpacked["Exports"]}
    assert "Bank:CAkEvent:0x11111111" in by_name
    assert "HIRC:Type99:0x99999999" in by_name
    assert len(by_name["HIRC:Type99:0x99999999"]["BodySha256"]) == 64


def test_native_rejects_crafted_huge_counts_without_allocating():
    # Crafted CAkEvent claiming 0xFFFFFFFF actions in a 9-byte payload
    crafted = struct.pack("<I", 1) + b"\x8f\xff\xff\xff\x7f"
    with pytest.raises(Exception):
        decode_hirc_object(4, 145, crafted)

    # Crafted STMG claiming 0xFFFFFFFF state groups
    crafted_stmg = struct.pack("<HfHHI", 0, -96.0, 256, 50, 0xFFFFFFFF)
    with pytest.raises(Exception):
        decode_stmg_chunk(crafted_stmg, 145)


def test_native_preview_bank_and_cancellation(tmp_path: Path):
    sound_body = _build_sound_body(150, oid=0x01020304, volume=-6.0)
    hirc = struct.pack("<I", 1) + struct.pack("<BI", 2, len(sound_body)) + sound_body
    bank = tmp_path / "Preview.bnk"
    bank.write_bytes(
        _chunk(b"BKHD", struct.pack("<III", 150, 42, 0))
        + _chunk(b"STMG", _build_stmg_bytes(150))
        + _chunk(b"HIRC", hirc)
    )

    preview = preview_bank(bank)
    assert preview["ok"] is True
    assert preview["parser"] == NATIVE_PARSER_VERSION
    assert preview["hirc_count"] == 1
    kinds = {group["kind"] for group in preview["groups"]}
    assert {"header", "hirc", "stmg"} <= kinds

    with pytest.raises(ScanCancelled):
        NativeBankSemanticBackend(is_cancelled=lambda: True).unpack(bank)


def _varint(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))


@pytest.mark.parametrize("ver", [125, 126])
@pytest.mark.parametrize("feedback_flag", [0, 1])
def test_native_v125_v126_feedback_flag_gating(tmp_path: Path, ver: int, feedback_flag: int):
    src = struct.pack("<IBIIB", 0x00010001, 0, 0x1111, 2048, 0)
    node = _build_node_base(ver, has_feedback=bool(feedback_flag))
    snd = struct.pack("<I", 0x1001) + src + node

    bus = bytearray(struct.pack("<II", 0x2001, 0))
    bus += struct.pack("<BBB", 0, 0, 0)  # props, pos, aux
    bus += struct.pack("<BHIB", 0x01, 10, 0x00003102, 0)
    bus += struct.pack("<ifI", 500, -96.0, 0)  # ducks=0
    bus += struct.pack("<BIBB", 0, 0, 0, 0)  # fx=0, fxID_0, bIsShareSet_0, bOverrideAttachmentParams
    bus += struct.pack("<H", 0) + b"\x00\x00"  # rtpc + state
    if feedback_flag:
        bus += struct.pack("<I", 0xFEED0001)

    hirc = (
        struct.pack("<I", 2)
        + struct.pack("<BI", 2, len(snd)) + snd
        + struct.pack("<BI", 8, len(bus)) + bytes(bus)
    )
    bkhd = struct.pack("<IIIII", ver, 77, 0, feedback_flag, 1)
    bank = tmp_path / f"v{ver}_fb{feedback_flag}.bnk"
    bank.write_bytes(_chunk(b"BKHD", bkhd) + _chunk(b"HIRC", hirc))

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["HircParser"] == NATIVE_PARSER_VERSION
    assert unpacked["Header"]["FeedbackInBank"] == feedback_flag
    by_name = {it["ObjectName"]: it for it in unpacked["Exports"]}
    bus_props = by_name["Bank:CAkBus:0x00002001"]["Properties"]
    if feedback_flag:
        assert bus_props["BusInitialValues.FeedbackInfo.usBusId"] == 0xFEED0001
    else:
        assert "BusInitialValues.FeedbackInfo.usBusId" not in bus_props


@pytest.mark.parametrize("ver", [135, 145, 154])
def test_native_v132_plus_3d_diffraction_and_automation(ver: int):
    def _build_snd_with_pos(pos_bytes: bytes) -> bytes:
        src = bytearray(struct.pack("<IBI", 0x00010001, 0, 0x1111))
        if ver > 150:
            src += struct.pack("<I", 0xCAFE0001)
        src += struct.pack("<IB", 1024, 0)
        node = bytearray(struct.pack("<BB", 0, 0))
        if ver > 136:
            node += struct.pack("<BB", 0, 0)
        if ver <= 145:
            node += struct.pack("<B", 0)
        node += struct.pack("<IIB", 0, 0, 0)
        node += struct.pack("<BB", 0, 0)  # props, ranged
        node += pos_bytes
        node += struct.pack("<BI", 0, 0)  # aux + reflections
        node += struct.pack("<BBHBB", 0, 0, 10, 0, 0)
        node += b"\x00\x00" + struct.pack("<H", 0)
        return struct.pack("<I", 0x3001) + bytes(src) + bytes(node)

    # Case 1: bEnableDiffraction + bHoldListenerOrient set in bits_3d (0x6A), bits_pos=0x03 (NO automation)
    cls, oid, props, pos, end = decode_hirc_object(2, ver, _build_snd_with_pos(struct.pack("<BB", 0x03, 0x6A)))
    assert cls == "CAkSound" and oid == 0x3001 and pos == end
    assert "bEnableDiffraction" in props["SoundInitialValues.NodeBaseParams.PositioningParams.uBits3d"]
    assert "bHoldListenerOrient" in props["SoundInitialValues.NodeBaseParams.PositioningParams.uBits3d"]

    # Case 2: EmitterWithAutomation (bits 5-6 of bits_pos == 1 -> 0x23) with vertices + playlist + 3D ranges
    pos_auto = (
        struct.pack("<BB", 0x23, 0x02)
        + struct.pack("<Bi", 1, 250)  # ePathMode, TransitionTime
        + struct.pack("<Ifffi", 1, 1.5, 2.5, 3.5, 500)  # 1 vertex
        + struct.pack("<IIIfff", 1, 0, 1, 0.25, 0.5, 0.75)  # 1 playlist + 1 range
    )
    cls, oid, props, pos, end = decode_hirc_object(2, ver, _build_snd_with_pos(pos_auto))
    assert cls == "CAkSound" and pos == end
    pp = "SoundInitialValues.NodeBaseParams.PositioningParams"
    assert props[f"{pp}.pVertices[0].Vertex.X"] == 1.5
    assert props[f"{pp}.pVertices[0].Duration"] == 500
    assert props[f"{pp}.pPlayListItems[0].iNumVertices"] == 1
    assert props[f"{pp}.Params[0].fZRange"] == 0.75


def test_native_wwise_2024_1_v154_full_decode(tmp_path: Path):
    ver = 154
    # 1. CAkSound with uCacheID + AkPropID_154 (Loop=74, AttenuationID=75, AttenuationDistanceScaling=56)
    src = struct.pack("<IBIIIB", 0x00010001, 0, 0x2001, 0xCAFE1111, 4096, 0)
    node = _build_node_base(
        ver,
        props=[
            (0, struct.pack("<f", -2.5)),
            (56, struct.pack("<f", 1.25)),
            (74, struct.pack("<I", 2)),
            (75, struct.pack("<I", 0xA77E0001)),
        ],
    )
    snd = struct.pack("<I", 0x1001) + src + node

    # 2. CAkMusicTrack (v154: uFlags moved after pSource, cacheID present in pPlaylist)
    mt = (
        struct.pack("<II", 0x1002, 1) + src
        + struct.pack("<B", 0x01)  # uFlags after pSource
        + struct.pack("<IIIII", 1, 0, 0x2001, 0xCAFE1111, 0)
        + struct.pack("<ddddII", 0.0, 0.0, 0.0, 1000.0, 1, 0)
        + _build_node_base(ver)
        + struct.pack("<Bi", 0, 120)
    )

    # 3. CAkSwitchCntr (v154: single-byte byBitVector in SwitchParams)
    sw = (
        struct.pack("<I", 0x1003) + _build_node_base(ver)
        + struct.pack("<BIIB", 0, 0x1111, 0x2222, 0)
        + struct.pack("<I", 0)  # Children
        + struct.pack("<IIII", 1, 0x2222, 1, 0x3333)
        + struct.pack("<IIBii", 1, 0x3333, 0x02, 50, 100)
    )

    # 4. CAkAttenuation (v154: 19 curve slots, NOT 24)
    att = (
        struct.pack("<IBB", 0x1004, 1, 0)
        + bytes([0xFF] * 19)
        + struct.pack("<BH", 0, 0)
    )

    hirc = (
        struct.pack("<I", 4)
        + struct.pack("<BI", 2, len(snd)) + snd
        + struct.pack("<BI", 11, len(mt)) + mt
        + struct.pack("<BI", 6, len(sw)) + sw
        + struct.pack("<BI", 14, len(att)) + att
    )
    bkhd = struct.pack("<IIIIII", ver, 2024, 0, 0, 1, 0) + bytes(16)
    bank = tmp_path / "Wwise2024_1.bnk"
    bank.write_bytes(_chunk(b"BKHD", bkhd) + _chunk(b"HIRC", hirc))

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["HircParser"] == NATIVE_PARSER_VERSION
    by_name = {it["ObjectName"]: it for it in unpacked["Exports"]}
    sprops = by_name["Bank:CAkSound:0x00001001"]["Properties"]
    assert sprops["SoundInitialValues.AkBankSourceData.uCacheID"] == 0xCAFE1111
    assert sprops["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.Loop"] == 2
    assert sprops["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.AttenuationID"] == 0xA77E0001
    assert sprops["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.AttenuationDistanceScaling"] == 1.25
    mprops = by_name["Bank:CAkMusicTrack:0x00001002"]["Properties"]
    assert mprops["MusicTrackInitialValues.pPlaylist[0].cacheID"] == 0xCAFE1111
    assert "Bank:CAkSwitchCntr:0x00001003" in by_name
    assert "Bank:CAkAttenuation:0x00001004" in by_name


def test_native_actions_v145_vs_v150_plus():
    # ResetGameParameter (0x1402): idExt4, nProps, nRanged, byBitVector, bBypassTransition, eValueMeaning,
    #   base/min/max, Exceptions
    act_rstgp = (
        struct.pack("<IHIBBBBBBfff", 0xA001, 0x1402, 0x5001, 0, 0, 0, 4, 0, 0, 0.0, 0.0, 0.0)
        + _varint(0)
    )
    cls, _, props, pos, end = decode_hirc_object(3, 145, act_rstgp)
    assert cls == "CAkActionSetGameParameter" and pos == end
    assert "ResetGameParameter" in props["ActionInitialValues.ulActionType"]

    # ResetPlaylist (0x2202)
    act_rstpl = struct.pack("<IHIBBBB", 0xA002, 0x2202, 0x5001, 0, 0, 0, 4) + _varint(0)
    cls, _, props, pos, end = decode_hirc_object(3, 145, act_rstpl)
    assert cls == "CAkActionResetPlaylist" and pos == end

    # v145: 0x1A02 is CAkActionBypassFX (with bIsBypass + uTargetMask + Exceptions)
    act_byp_145 = struct.pack("<IHIBBBBB", 0xA003, 0x1A02, 0x5001, 0, 0, 0, 1, 0x05) + _varint(0)
    cls, _, props, pos, end = decode_hirc_object(3, 145, act_byp_145)
    assert cls == "CAkActionBypassFX" and pos == end
    assert props["ActionInitialValues.uTargetMask"] == 0x05

    # v150+: 0x1A02 is CAkActionBreak (no extra params), 0x1B00 is CAkActionTrigger, 0x3102 is CAkActionSetFX,
    #   0x3502 is BypassAllFX
    cls, _, _, pos, end = decode_hirc_object(3, 150, struct.pack("<IHIBBB", 0xA004, 0x1A02, 0x5001, 0, 0, 0))
    assert cls == "CAkActionBreak" and pos == end

    cls, _, _, pos, end = decode_hirc_object(3, 150, struct.pack("<IHIBBB", 0xA005, 0x1B00, 0x5001, 0, 0, 0))
    assert cls == "CAkActionTrigger" and pos == end

    act_setfx = struct.pack("<IHIBBBBBIB", 0xA006, 0x3102, 0x5001, 0, 0, 0, 0, 0, 0xF001, 1) + _varint(0)
    cls, _, props, pos, end = decode_hirc_object(3, 150, act_setfx)
    assert cls == "CAkActionSetFX" and pos == end
    assert props["ActionInitialValues.SetFXActionParams.uFXID"] == 0xF001

    act_bypall = struct.pack("<IHIBBBBB", 0xA007, 0x3502, 0x5001, 0, 0, 0, 1, 0) + _varint(0)
    cls, _, props, pos, end = decode_hirc_object(3, 150, act_bypall)
    assert cls == "CAkActionBypassFX" and pos == end


@pytest.mark.parametrize("ver", [145, 150])
def test_native_audio_device_with_fx_slots(ver: int):
    # CAkAudioDevice (TypeCode 21 in v128+) with Wwise Gain params + 1 FX slot
    gain_blob = struct.pack("<ff", -3.0, -6.0)
    body = bytearray(struct.pack("<III", 0xD001, 0x008B0003, len(gain_blob)) + gain_blob)
    body += struct.pack("<BH", 0, 0)  # media=0, rtpc=0
    body += b"\x00\x00" + struct.pack("<H", 0)  # state=0, propValues=0
    # CAkEffectSlots: 1 slot
    body += struct.pack("<BBBI", 1, 0, 0, 0xF001)
    body += struct.pack("<BB", 1, 0) if ver <= 145 else struct.pack("<B", 2)

    cls, oid, props, pos, end = decode_hirc_object(21, ver, bytes(body))
    assert cls == "CAkAudioDevice" and oid == 0xD001 and pos == end
    assert props["FxInitialValues.AkGainFXParams.fFullbandGain"] == -3.0
    assert props["AudioDeviceInitialValues.EffectSlots.pFXChunk[0].fxID"] == 0xF001


def test_native_prop_tables_and_state_and_rtpc_enums():
    from watt.core.bnk_unpack.engine import _normalize_semantic_properties

    # v145 AkPropID off-by-one check: 17=Probability, 24=OutputBusVolume
    src = struct.pack("<IBIIB", 0x00010001, 0, 0x1111, 1024, 0)
    node = _build_node_base(
        145,
        props=[
            (17, struct.pack("<f", 75.0)),
            (24, struct.pack("<f", -4.0)),
        ],
    )
    _, _, props, pos, end = decode_hirc_object(2, 145, struct.pack("<I", 0x1001) + src + node)
    assert pos == end
    norm = _normalize_semantic_properties(props)
    assert norm["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.Probability"] == 75.0
    assert norm["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.OutputBusVolume"] == -4.0

    # v150 AkPropID: 7=MuteRatio, 12=GameAuxSendVolume
    node_150 = _build_node_base(
        150,
        props=[
            (7, struct.pack("<f", 0.5)),
            (12, struct.pack("<f", -8.0)),
        ],
    )
    _, _, props_150, pos, end = decode_hirc_object(2, 150, struct.pack("<I", 0x1002) + src + node_150)
    assert pos == end
    norm_150 = _normalize_semantic_properties(props_150)
    assert norm_150["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.MuteRatio"] == 0.5
    assert norm_150["SoundInitialValues.NodeBaseParams.NodeInitialParams.pProps.GameAuxSendVolume"] == -8.0

    # CAkState uses RTPC parameter names (v145 pid=2 -> Pitch, v150 pid=1 -> Pitch, pid=2 -> LPF)
    # and never falls back to non-RTPC AkPropID labels for unknown/plugin-local IDs.
    _, _, st_145, pos, end = decode_hirc_object(1, 145, struct.pack("<IHHf", 0x5001, 1, 2, 100.0))
    assert pos == end and st_145["StateInitialValues.pProps.AkPropBundle[0].pID"] == "2 [Pitch]"
    _, _, st_150, pos, end = decode_hirc_object(1, 150, struct.pack("<IHHf", 0x5002, 1, 2, 35.0))
    assert pos == end and st_150["StateInitialValues.pProps.AkPropBundle[0].pID"] == "2 [LPF]"
    _, _, st_unk, pos, end = decode_hirc_object(1, 145, struct.pack("<IHHf", 0x5003, 1, 60, -6.0))
    assert pos == end and st_unk["StateInitialValues.pProps.AkPropBundle[0].pID"] == "Prop_60"

    # rtpcType v144+ (2=Switch, 3=State, 4=Modulator)
    node_rtpc = bytearray(_build_node_base(145)[:-2])  # strip 0-count RTPC u16
    node_rtpc += struct.pack("<HIBBBIBHffI", 1, 0xAAAA, 4, 2, 0, 99, 0, 1, 0.0, 1.0, 4)
    _, _, props_rtpc, pos, end = decode_hirc_object(2, 145, struct.pack("<I", 0x1003) + src + bytes(node_rtpc))
    assert pos == end
    assert "Modulator" in props_rtpc["SoundInitialValues.NodeBaseParams.InitialRTPC.pRTPCMgr.RTPC[0].rtpcType"]
    assert "Additive" in props_rtpc["SoundInitialValues.NodeBaseParams.InitialRTPC.pRTPCMgr.RTPC[0].rtpcAccum"]


def test_native_decision_tree_music_switch_and_dialogue_event():
    # CAkMusicSwitchCntr with 1-level DecisionTree -> 2 audioNodeId leaves
    tree = (
        struct.pack("<IHHHH", 0, 1, 2, 50, 100)
        + struct.pack("<IIHH", 0x1111, 0xAAAA0001, 50, 100)
        + struct.pack("<IIHH", 0x2222, 0xAAAA0002, 50, 100)
    )
    msw = (
        struct.pack("<IB", 0xC001, 0x02) + _build_node_base(145)
        + struct.pack("<I", 0)
        + struct.pack("<ddfBBBI", 1.0, 0.0, 120.0, 4, 4, 1, 0)
        + struct.pack("<I", 0)
        + struct.pack("<BIIBIB", 1, 1, 0x5555, 0, len(tree), 0)
        + tree
    )
    cls, oid, props, pos, end = decode_hirc_object(12, 145, msw)
    assert cls == "CAkMusicSwitchCntr" and oid == 0xC001 and pos == end
    leaf_key = "MusicSwitchCntrInitialValues.AkDecisionTree.pNodes[0].pNodes[0].audioNodeId"
    assert props[leaf_key] == 0xAAAA0001
    assert props["MusicSwitchCntrInitialValues.AkDecisionTree.pNodes[0].pNodes[1].audioNodeId"] == 0xAAAA0002

    # Verify p4_asset_diff references.py extracts audioNodeId from our decision tree path
    row = {
        "asset": "//depot/Windows/Music.bnk",
        "object_path": "Bank:CAkMusicSwitchCntr:0x0000C001",
        "property_path": f"Exports[Bank:CAkMusicSwitchCntr:0x0000C001].Properties.{leaf_key}",
        "change_type": "changed",
        "base_value": str(0xAAAA0001),
        "local_value": str(0xAAAA0002),
    }
    reqs = list(references.reference_requests(row))
    assert any(sid == 0xAAAA0001 for sid, _ in reqs)
    assert any(sid == 0xAAAA0002 for sid, _ in reqs)

    # CAkDialogueEvent with DecisionTree
    de = (
        struct.pack("<IBIIBIB", 0xD001, 100, 1, 0x5555, 0, len(tree), 0)
        + tree
        + struct.pack("<BB", 0, 0)
    )
    cls, oid, props, pos, end = decode_hirc_object(15, 145, de)
    assert cls == "CAkDialogueEvent" and oid == 0xD001 and pos == end
    assert props["DialogueEventInitialValues.AkDecisionTree.pNodes[0].pNodes[0].audioNodeId"] == 0xAAAA0001


@pytest.mark.parametrize("endian", ["<", ">"])
def test_decision_tree_resolves_child_indices_and_keeps_short_ids(endian):
    # Sibling subtrees point to their leaves in reverse storage order.
    tree = b"".join(struct.pack(endian + "IHHHH", key, first, count, 50, 100)
                    for key, first, count in [(0, 1, 2), (11, 4, 1), (22, 3, 1)])
    tree += struct.pack(endian + "IIHHIIHH", 33, 5555, 50, 100, 44, 6666, 50, 100)
    body = struct.pack(endian + "IBIIIBBIB", 1, 100, 2, 123, 456, 0, 0, len(tree), 0) + tree + bytes(2)
    _, _, props, pos, end = decode_hirc_object(15, 145, body, endian=endian)
    assert pos == end
    root = "DialogueEventInitialValues.AkDecisionTree.pNodes[0]"
    assert props[f"{root}.pNodes[0].pNodes[0].audioNodeId"] == 6666
    assert props[f"{root}.pNodes[1].pNodes[0].audioNodeId"] == 5555
    assert sum(k.endswith(".audioNodeId") for k in props) == 2


def test_irregular_tree_has_no_stale_links_or_uncounted_properties():
    from watt.core.bnk_unpack.binary import _BinaryReader, _PropertyBudget
    from watt.core.bnk_unpack.native_semantic import _read_decision_tree

    # Both branches claim the same children. Keep all five records exactly once.
    tree = b"".join(struct.pack("<IHHHH", key, first, count, 50, 100)
                    for key, first, count in [(0, 1, 2), (11, 3, 2), (22, 3, 2), (33, 1, 0), (44, 2, 0)])
    budget = _PropertyBudget(20, lambda: False)
    props = {}
    _read_decision_tree(_BinaryReader(tree), len(tree), 2, "test", props, budget)
    assert budget.count == len(props) == 20
    assert sum(k.endswith(".idOrChildren") for k in props) == 5
    assert all(k.count("pNodes[") == 1 for k in props)
    with pytest.raises(UnpackError):
        _read_decision_tree(_BinaryReader(tree), len(tree), 2, "test", {}, _PropertyBudget(19, lambda: False))


def test_native_music_ranseq_nested_playlist_tree():
    body = bytearray(struct.pack("<IB", 0xC002, 0) + _build_node_base(145))
    body += struct.pack("<I", 0)  # Children
    body += struct.pack("<ddfBBBI", 1.0, 0.0, 120.0, 4, 4, 1, 0)
    body += struct.pack("<I", 0)  # numRules
    body += struct.pack("<I", 2)  # root (NumChildren=1) + 1 child (NumChildren=0)
    for seg_id, item_id, nch in ((0, 1, 1), (0x7777, 2, 0)):
        body += struct.pack("<IIIIhhhIHBB", seg_id, item_id, nch, 0, 1, 0, 0, 1000, 0, 0, 0)

    cls, oid, props, pos, end = decode_hirc_object(13, 145, bytes(body))
    assert cls == "CAkMusicRanSeqCntr" and oid == 0xC002 and pos == end
    assert props["MusicRanSeqCntrInitialValues.pPlayList[0].pPlayList[0].SegmentID"] == 0x7777


def test_native_builtin_plugins_and_unknown_fallback():
    # Built-in Parametric EQ (0x00690003) decodes all 3 bands cleanly
    eq = bytearray()
    for freq in (120.0, 1500.0, 9000.0):
        eq += struct.pack("<IfffB", 6, 2.5, freq, 1.2, 1)
    eq += struct.pack("<fB", -1.0, 1)
    fx_eq = (
        struct.pack("<III", 0xF001, 0x00690003, len(eq))
        + bytes(eq)
        + struct.pack("<BH", 0, 0)
        + b"\x00\x00"
        + struct.pack("<H", 0)
    )
    cls, _, props, pos, end = decode_hirc_object(16, 145, fx_eq)
    assert cls == "CAkFxShareSet" and pos == end
    assert props["FxInitialValues.AkParameterEQFXParams.Band[1].fFrequency"] == 1500.0
    assert "PEAKINGEQ" in props["FxInitialValues.AkParameterEQFXParams.Band[0].eFilterType"]
    assert "FxInitialValues.pParamBlockSha256" not in props

    # Built-in Wwise Meter (0x00810003) 28-byte payload
    meter = struct.pack("<5fBBBBI", 0.01, 0.2, -48.0, 0.0, 0.0, 0, 1, 0, 1, 0x12345678)
    fx_m = (
        struct.pack("<III", 0xF002, 0x00810003, len(meter))
        + meter
        + struct.pack("<BH", 0, 0)
        + b"\x00\x00"
        + struct.pack("<H", 0)
    )
    cls, _, props, pos, end = decode_hirc_object(16, 145, fx_m)
    assert cls == "CAkFxShareSet" and pos == end
    assert props["FxInitialValues.AkMeterFXParams.NonRTPC.uGameParamID"] == 0x12345678
    assert "RMS" in props["FxInitialValues.AkMeterFXParams.NonRTPC.eMode"]

    # Unknown third-party plugin safely records SHA-256 without failing the object
    custom = b"\xDE\xAD\xBE\xEF" * 4
    fx_unk = (
        struct.pack("<III", 0xF003, 0x12340003, len(custom))
        + custom
        + struct.pack("<BH", 0, 0)
        + b"\x00\x00"
        + struct.pack("<H", 0)
    )
    cls, _, props, pos, end = decode_hirc_object(16, 145, fx_unk)
    assert cls == "CAkFxShareSet" and pos == end
    assert len(props["FxInitialValues.pParamBlockSha256"]) == 64


def test_native_extra_chunks_envs_stid_plat_init_and_preview(tmp_path: Path):
    ver = 145
    envs = bytearray()
    for _ in range(6):  # 2x3 for v145
        envs += struct.pack("<BBHffI", 1, 0, 1, 0.0, 1.0, 4)
    stid = struct.pack("<IIIB", 1, 1, 42, 8) + b"MainBank"
    plat = b"Windows\x00"
    init = struct.pack("<II", 1, 0x00690003) + b"AkParametricEQ\x00"
    # Include 1 valid event + 1 malformed sound to verify DecodeError & HircFallbackCount
    evt = _build_event_body(ver, oid=0x4444, actions=[0x5555])
    bad_snd = struct.pack("<II", 0x9999, 0x00010001)  # truncated CAkSound
    hirc = (
        struct.pack("<I", 2)
        + struct.pack("<BI", 4, len(evt)) + evt
        + struct.pack("<BI", 2, len(bad_snd)) + bad_snd
    )
    bkhd = struct.pack("<IIIIII", ver, 42, 0, 0, 1, 0) + bytes(16)
    bank = tmp_path / "FullChunks.bnk"
    bank.write_bytes(
        _chunk(b"BKHD", bkhd)
        + _chunk(b"HIRC", hirc)
        + _chunk(b"ENVS", bytes(envs))
        + _chunk(b"STID", stid)
        + _chunk(b"PLAT", plat)
        + _chunk(b"INIT", init)
    )

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["HircParser"] == f"{NATIVE_PARSER_VERSION}-partial"
    assert unpacked["Header"]["HircFallbackCount"] == 1
    by_name = {it["ObjectName"]: it for it in unpacked["Exports"]}
    assert by_name["STID:Bank:0x0000002A"]["Properties"]["FileName"] == "MainBank"
    assert by_name["PLAT:CustomPlatform"]["Properties"]["pCustomPlatformName"] == "Windows"
    assert by_name["INIT:Plugin:0x00690003"]["Properties"]["pDLLName"] == "AkParametricEQ"
    assert "ENVS:CurveObs:CurveVol" in by_name
    assert by_name["HIRC:Type2:0x00009999"].get("DecodeError")

    preview = preview_bank(bank)
    assert preview["ok"] is True
    assert preview["header"]["BankName"] == "MainBank"
    assert preview["header"]["HircFallbackCount"] == 1
    kinds = {g["kind"] for g in preview["groups"]}
    assert {"header", "hirc", "envs", "stid", "plat", "init"} <= kinds
    hirc_group = next(g for g in preview["groups"] if g["kind"] == "hirc")
    bad_preview = next(it for it in hirc_group["items"] if it["object_id"] == 0x9999)
    assert "Fallback:" in bad_preview["subtitle"]


@pytest.mark.parametrize("ver", [172, 176])
@pytest.mark.parametrize("endian", ["<", ">"])
def test_envs_attenuation_reference_and_auxiliary_diagnostics(tmp_path, ver, endian):
    bank = tmp_path / "Init.bnk"
    attenuation = struct.pack(endian + "I", 688283441)
    body = attenuation + bytes(2) + bytes([255] * 24) + bytes(3)
    hirc = struct.pack(endian + "IBI", 1, 14, len(body)) + body
    bank.write_bytes(
        _chunk(b"BKHD", struct.pack(endian + "II", ver, 42), endian)
        + _chunk(b"HIRC", hirc, endian)
        + _chunk(b"ENVS", attenuation, endian)
        + _chunk(b"PLAT", b"unterminated", endian)
    )
    raw = NativeBankSemanticBackend().unpack(bank)
    by_name = {item["ObjectName"]: item for item in raw["Exports"]}
    assert by_name["ENVS:Attenuation"]["Properties"]["uAttenuationID"] == 688283441
    assert by_name["Chunk:PLAT:0"]["Size"] == 12
    preview = preview_bank(bank)
    assert "Unterminated" in preview["header"]["ChunkDecodeErrors"]["PLAT"]
    env = next(group for group in preview["groups"] if group["kind"] == "envs")
    assert env["items"][0]["fields"][0]["target_id"] == "hirc-0"


def test_envs_distinguishes_legacy_curves_unassigned_and_invalid_references(tmp_path):
    from watt.core.bnk_unpack import decode_envs_chunk

    assert len(decode_envs_chunk(bytes(24), 0x80000091)) == 6
    assert len(decode_envs_chunk(bytes(48), 154)) == 12
    assert decode_envs_chunk(bytes(4), 172)[0]["Properties"] == {"uAttenuationID": 0}
    bank = tmp_path / "Init.bnk"
    bank.write_bytes(_chunk(b"BKHD", struct.pack("<II", 176, 42)) + _chunk(b"ENVS", bytes(48)))
    assert "ENVS" in preview_bank(bank)["header"]["ChunkDecodeErrors"]


def test_v128_vs_legacy_hirc_fallback_labels(tmp_path: Path):
    from watt.tools.p4_asset_diff import tool as diff_tool

    # TypeCode 16: FeedbackBus on v125 vs FxShareSet on v145; TypeCode 21: ModulatorLfo on v125 vs AudioDevice on v145
    dummy16 = struct.pack("<II", 0x1616, 0)
    dummy21 = struct.pack("<II", 0x2121, 0)
    hirc = (
        struct.pack("<I", 2)
        + struct.pack("<BI", 16, len(dummy16))
        + dummy16
        + struct.pack("<BI", 21, len(dummy21))
        + dummy21
    )

    b125 = tmp_path / "v125.bnk"
    b125.write_bytes(_chunk(b"BKHD", struct.pack("<III", 125, 1, 0)) + _chunk(b"HIRC", hirc))
    u125 = WwiseBankBackend().unpack(b125)
    by_125 = {it["ObjectName"]: it for it in u125["Exports"]}
    assert by_125["HIRC:Type16:0x00001616"]["Type"] == "FeedbackBus"
    assert by_125["HIRC:Type21:0x00002121"]["Type"] == "LFO"

    b145 = tmp_path / "v145.bnk"
    b145.write_bytes(_chunk(b"BKHD", struct.pack("<III", 145, 2, 0)) + _chunk(b"HIRC", hirc))
    u145 = WwiseBankBackend().unpack(b145)
    by_145 = {it["ObjectName"]: it for it in u145["Exports"]}
    assert by_145["HIRC:Type16:0x00001616"]["Type"] == "FxShareSet"
    assert by_145["HIRC:Type21:0x00002121"]["Type"] == "AudioDevice"

    label_v125 = diff_tool._readable_object("HIRC:Type16:0x00001616", "en", bank_version=125)
    label_v145 = diff_tool._readable_object("HIRC:Type16:0x00001616", "en", bank_version=145)
    assert "Feedback Bus" in label_v125
    assert "Feedback Bus" in diff_tool._readable_object("HIRC:Type16:0x00001616", "en", bank_version=0x8000007D)
    assert "Effect ShareSet" in label_v145
    assert "STID Bank" in diff_tool._readable_object("STID:Bank:0x0000002A", "en")
    assert "ENVS" in diff_tool._readable_object("ENVS:CurveObs:CurveVol", "en")
    assert diff_tool._readable_object("ENVS:Attenuation", "en") == "ENVS · Attenuation"
