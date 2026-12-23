from __future__ import annotations

import csv
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "core" / "bnk_unpack" / "engine.py"
SPEC = importlib.util.spec_from_file_location("tool32_p4_asset_diff_core", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

APP_MAIN_PATH = ROOT / "app_main.py"
APP_SPEC = importlib.util.spec_from_file_location("tool32_test_app_main", APP_MAIN_PATH)
assert APP_SPEC is not None and APP_SPEC.loader is not None
APP_MAIN = importlib.util.module_from_spec(APP_SPEC)
sys.modules[APP_SPEC.name] = APP_MAIN
APP_SPEC.loader.exec_module(APP_MAIN)

P4AssetDiffAnalyzer = MODULE.P4AssetDiffAnalyzer
P4Client = MODULE.P4Client
P4CommandError = MODULE.P4CommandError
RevisionInfo = MODULE.RevisionInfo
auto_detect_p4_client = MODULE.auto_detect_p4_client
resolve_p4_executable = MODULE.resolve_p4_executable
select_multiplatform_banks = MODULE.select_multiplatform_banks
UnpackError = MODULE.UnpackError
SafeTool32Workspace = MODULE.SafeTool32Workspace
WwiseBankBackend = MODULE.WwiseBankBackend
from watt.core.bnk_unpack.native_semantic import (
    NATIVE_PARSER_VERSION,
    NativeBankSemanticBackend,
    decode_stmg_chunk,
)
detect_active_p4v_connection = MODULE.detect_active_p4v_connection
discover_p4v_binding_for_workspace = MODULE.discover_p4v_binding_for_workspace
collect_opened_packages = MODULE.collect_opened_packages
diff_json = MODULE.diff_json
parse_p4_json_lines = MODULE.parse_p4_json_lines
parse_p4_tagged = MODULE.parse_p4_tagged
_normalize_semantic_properties = MODULE._normalize_semantic_properties


def _chunk(tag: str, payload: bytes, endian: str = "<") -> bytes:
    return tag.encode("ascii") + struct.pack(f"{endian}I", len(payload)) + payload


def _make_bnk(
    *,
    event_value: int = 10,
    media: bytes = b"wem",
    endian: str = "<",
    version: int = 145,
    bkhd_tail: bytes = b"",
) -> bytes:
    hirc_body = struct.pack(f"{endian}II", 0x12345678, event_value)
    hirc_type = struct.pack(f"{endian}I", 4) if version <= 48 else bytes([4])
    hirc = struct.pack(f"{endian}I", 1) + hirc_type + struct.pack(f"{endian}I", len(hirc_body)) + hirc_body
    didx = struct.pack(f"{endian}III", 0x01020304, 0, len(media))
    return b"".join([
        _chunk("BKHD", struct.pack(f"{endian}III", version, 7, 0) + bkhd_tail, endian),
        _chunk("DIDX", didx, endian),
        _chunk("DATA", media, endian),
        _chunk("HIRC", hirc, endian),
        _chunk("STID", b"names", endian),
    ])


def _make_state_bnk(state_id: int = 826140304, volume: float = -3.0) -> bytes:
    # v145 CAkState: ulID(4) + cProps(u16=1) + pID[0](u16=0 Volume) + pValue[0](f32)
    hirc_body = struct.pack("<IHHf", state_id, 1, 0, volume)
    hirc = struct.pack("<I", 1) + bytes([1]) + struct.pack("<I", len(hirc_body)) + hirc_body
    return _chunk("BKHD", struct.pack("<III", 145, 7, 0)) + _chunk("HIRC", hirc)


def _make_real_event_bnk(*, event_id: int = 0x12345678, action_id: int = 99, media: bytes = b"wem") -> bytes:
    # v145 CAkEvent: ulID(4) + varint(1) + ulActionID(4)
    hirc_body = struct.pack("<IBI", event_id, 1, action_id)
    hirc = struct.pack("<I", 1) + bytes([4]) + struct.pack("<I", len(hirc_body)) + hirc_body
    didx = struct.pack("<III", 0x01020304, 0, len(media))
    return b"".join([
        _chunk("BKHD", struct.pack("<III", 145, 7, 0)),
        _chunk("DIDX", didx),
        _chunk("DATA", media),
        _chunk("HIRC", hirc),
    ])


def _make_stmg_payload(
    *,
    transition_time: int = 100,
    ramp_value: float = 0.5,
    duplicate_state_group: bool = False,
    duplicate_switch_group: bool = False,
) -> bytes:
    # v145 STMG layout: u16 filter + f32 vol + u16 maxVoices + u16 maxVirt
    out = bytearray(struct.pack("<HfHH", 0, -96.3, 256, 50))
    # State groups
    if duplicate_state_group:
        out.extend(struct.pack("<I", 2))
        for _ in range(2):
            out.extend(struct.pack("<III", 0x11111111, 250, 0))
    else:
        out.extend(struct.pack("<I", 1))
        out.extend(struct.pack("<III", 0x11111111, 250, 1))
        out.extend(struct.pack("<III", 0x22222222, 0x33333333, transition_time))
    # Switch groups
    if duplicate_switch_group:
        out.extend(struct.pack("<I", 2))
        for _ in range(2):
            out.extend(struct.pack("<IIBI", 0x44444444, 0x55555555, 0, 0))
    else:
        out.extend(struct.pack("<I", 1))
        out.extend(struct.pack("<IIBI", 0x44444444, 0x55555555, 0, 1))
        out.extend(struct.pack("<fII", 0.0, 0xB29274CF, 4))
    # Game parameters (RTPC ramping)
    out.extend(struct.pack("<I", 1))
    out.extend(struct.pack("<IfIffB", 0x55555555, ramp_value, 1, 0.25, 0.5, 0))
    # Acoustic textures (0)
    out.extend(struct.pack("<I", 0))
    return bytes(out)


def _make_stmg_bnk(payload: bytes | None = None) -> bytes:
    if payload is None:
        payload = _make_stmg_payload()
    return _chunk("BKHD", struct.pack("<III", 145, 7, 0)) + _chunk("STMG", payload)


def test_parse_p4_json_lines_preserves_unicode_and_records():
    text = "\n".join([
        json.dumps({"depotFile": "//depot/内容/A.uasset", "action": "edit"}, ensure_ascii=False),
        json.dumps({"depotFile": "//depot/内容/B.uasset", "action": "add"}, ensure_ascii=False),
    ])
    records = parse_p4_json_lines(text)
    assert [record["action"] for record in records] == ["edit", "add"]
    assert records[0]["depotFile"].endswith("内容/A.uasset")


def test_parse_p4_json_lines_fails_closed_on_invalid_output():
    with pytest.raises(P4CommandError, match="invalid JSON"):
        parse_p4_json_lines("not json")


def test_parse_p4_json_lines_can_keep_error_records_for_optional_files():
    records = parse_p4_json_lines(
        json.dumps({"code": "error", "data": "no such file"}),
        allow_errors=True,
    )
    assert records[0]["code"] == "error"


def test_parse_p4_tagged_handles_multiple_legacy_records_and_unicode():
    records = parse_p4_tagged(
        "... depotFile //depot/内容/A.uasset\n"
        "... action edit\n\n"
        "... depotFile //depot/内容/B.uasset\n"
        "... action add\n\n"
    )
    assert records == [
        {"depotFile": "//depot/内容/A.uasset", "action": "edit"},
        {"depotFile": "//depot/内容/B.uasset", "action": "add"},
    ]


def test_collect_opened_packages_ignores_ue_assets_and_sidecars():
    packages = collect_opened_packages([
        {"depotFile": "//depot/Game/A.bnk", "clientFile": "C:/ws/Game/A.bnk", "action": "edit"},
        {"depotFile": "//depot/Game/A.uasset", "clientFile": "C:/ws/Game/A.uasset", "action": "edit"},
        {"depotFile": "//depot/Game/A.uexp", "clientFile": "C:/ws/Game/A.uexp", "action": "edit"},
        {"depotFile": "//depot/Game/Map.umap", "clientFile": "C:/ws/Game/Map.umap", "action": "edit"},
        {"depotFile": "//depot/Game/readme.txt", "clientFile": "C:/ws/Game/readme.txt", "action": "edit"},
    ])
    assert [package.depot_file for package in packages] == ["//depot/Game/A.bnk"]
    assert packages[0].local_file == "C:/ws/Game/A.bnk"


def test_collect_opened_packages_keeps_move_target_and_skips_move_source():
    packages = collect_opened_packages([
        {"depotFile": "//depot/Game/Old.bnk", "clientFile": "C:/ws/Game/Old.bnk", "action": "move/delete"},
        {"depotFile": "//depot/Game/New.bnk", "clientFile": "C:/ws/Game/New.bnk", "action": "move/add"},
    ])
    assert [(package.depot_file, package.action) for package in packages] == [
        ("//depot/Game/New.bnk", "move/add")
    ]


def test_select_multiplatform_banks_keeps_windows_and_skips_duplicate_platforms():
    records = [
        {
            "depotFile": f"//depot/WwiseAudio/{platform}/Scene.bnk",
            "clientFile": f"C:/ws/WwiseAudio/{platform}/Scene.bnk",
            "action": "edit",
        }
        for platform in (
            "Android", "Android_High", "Android_Low", "iOS", "iOS_High",
            "iOS_Low", "OpenHarmony", "OpenHarmony_High", "OpenHarmony_Low", "Windows",
        )
    ]
    selected, skipped, platforms = select_multiplatform_banks(collect_opened_packages(records))
    assert [package.depot_file for package in selected] == [
        "//depot/WwiseAudio/Windows/Scene.bnk"
    ]
    assert skipped == 9
    assert platforms == ["Windows"]


def test_select_multiplatform_banks_deduplicates_per_logical_bank_without_dropping_unique_banks():
    records = [
        {"depotFile": "//depot/WwiseAudio/Android/A.bnk", "clientFile": "C:/ws/Android/A.bnk", "action": "edit"},
        {"depotFile": "//depot/WwiseAudio/Windows/A.bnk", "clientFile": "C:/ws/Windows/A.bnk", "action": "edit"},
        {"depotFile": "//depot/WwiseAudio/Android/B.bnk", "clientFile": "C:/ws/Android/B.bnk", "action": "edit"},
        {"depotFile": "//depot/CustomPlatform/C.bnk", "clientFile": "C:/ws/CustomPlatform/C.bnk", "action": "edit"},
        {"depotFile": "//depot/Game/D.uasset", "clientFile": "C:/ws/Game/D.uasset", "action": "edit"},
    ]
    selected, skipped, platforms = select_multiplatform_banks(collect_opened_packages(records))
    assert [package.depot_file for package in selected] == [
        "//depot/CustomPlatform/C.bnk",
        "//depot/WwiseAudio/Android/B.bnk",
        "//depot/WwiseAudio/Windows/A.bnk",
    ]
    assert skipped == 1
    assert platforms == ["Windows", "Android"]


def test_wwise_bank_unpacker_extracts_header_hirc_media_and_chunks(tmp_path):
    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_bnk())
    unpacked = WwiseBankBackend().unpack(bank)
    assert unpacked["Header"]["Format"] == "WwiseSoundBank"
    assert unpacked["Header"]["Endian"] == "little"
    assert unpacked["Header"]["Version"] == 145
    assert unpacked["Header"]["BankId"] == 7
    assert unpacked["Header"]["LanguageId"] == 0
    assert unpacked["Header"]["ChunkCount"] == 5
    assert unpacked["Header"]["ObjectCount"] == 1
    assert unpacked["Header"]["MediaCount"] == 1
    assert unpacked["Header"]["BKHD:0:Size"] == 12
    assert len(unpacked["Header"]["BKHD:0:Sha256"]) == 64
    exports = {item["ObjectName"]: item for item in unpacked["Exports"]}
    assert exports["HIRC:Type4:0x12345678"]["Type"] == "Event"
    assert exports["Media:0x01020304"]["Size"] == 3
    assert exports["Chunk:STID:0"]["Size"] == 5
    assert len(exports["Media:0x01020304"]["DataSha256"]) == 64


def test_wwise_bank_unpacker_supports_big_endian_chunk_tables(tmp_path):
    bank = tmp_path / "Big.bnk"
    bank.write_bytes(_make_bnk(endian=">"))
    unpacked = WwiseBankBackend().unpack(bank)
    assert unpacked["Header"]["Endian"] == "big"
    assert unpacked["Header"]["Version"] == 145


def test_wwise_bank_unpacker_supports_legacy_four_byte_hirc_type(tmp_path):
    bank = tmp_path / "Legacy.bnk"
    bank.write_bytes(_make_bnk(version=48))
    unpacked = WwiseBankBackend().unpack(bank)
    exports = {item["ObjectName"]: item for item in unpacked["Exports"]}
    assert unpacked["Header"]["Version"] == 48
    assert exports["HIRC:Type4:0x12345678"]["Type"] == "Event"


@pytest.mark.parametrize("version", [125, 145])
@pytest.mark.parametrize("endian", ["<", ">"])
def test_custom_engine_marker_preserves_raw_version_and_uses_standard_layout(tmp_path, version, endian):
    bank = tmp_path / "Custom.bnk"
    raw_version = version | 0x80000000
    bank.write_bytes(_make_bnk(version=raw_version, endian=endian, bkhd_tail=struct.pack(f"{endian}I", 1)))
    header = WwiseBankBackend().unpack(bank)["Header"]
    assert header["Version"] == raw_version
    assert header["MediaCount"] == 1  # DIDX uses 12 bytes per record.
    if version == 125:
        assert header["FeedbackInBank"] is True
    else:
        assert header["Alignment"] == 1


def test_wwise_bank_diff_reports_bkhd_tail_changes(tmp_path):
    base = tmp_path / "Base.bnk"
    local = tmp_path / "Local.bnk"
    base.write_bytes(_make_bnk(bkhd_tail=b"AAAA"))
    local.write_bytes(_make_bnk(bkhd_tail=b"BBBB"))
    backend = WwiseBankBackend()
    rows, _ = diff_json(backend.unpack(base), backend.unpack(local))
    assert any(row["property_path"] == "Header.BKHD:0:Sha256" for row in rows)


def test_wwise_bank_unpacker_limits_objects_across_all_hirc_chunks(tmp_path, monkeypatch):
    from watt.core.bnk_unpack import container

    monkeypatch.setattr(container, "MAX_BNK_OBJECTS", 1)
    body = struct.pack("<II", 0x12345678, 10)
    hirc = struct.pack("<I", 1) + bytes([4]) + struct.pack("<I", len(body)) + body
    bank = tmp_path / "ManyHirc.bnk"
    bank.write_bytes(
        _chunk("BKHD", struct.pack("<III", 145, 7, 0))
        + _chunk("HIRC", hirc)
        + _chunk("HIRC", hirc)
    )
    with pytest.raises(UnpackError, match="object count"):
        WwiseBankBackend().unpack(bank)


def test_wwise_bank_unpacker_rejects_out_of_bounds_media(tmp_path):
    bank = tmp_path / "Broken.bnk"
    bad_didx = struct.pack("<III", 1, 0, 99)
    bank.write_bytes(_chunk("BKHD", struct.pack("<II", 145, 7)) + _chunk("DIDX", bad_didx) + _chunk("DATA", b"x"))
    with pytest.raises(UnpackError, match="outside"):
        WwiseBankBackend().unpack(bank)


def test_wwise_bank_diff_matches_hirc_by_object_id(tmp_path):
    base = tmp_path / "Base.bnk"
    local = tmp_path / "Local.bnk"
    base.write_bytes(_make_bnk(event_value=10))
    local.write_bytes(_make_bnk(event_value=20))
    backend = WwiseBankBackend()
    rows, truncated = diff_json(backend.unpack(base), backend.unpack(local))
    assert truncated is False
    assert any(
        row["object_path"] == "HIRC:Type4:0x12345678"
        and row["property_path"].endswith("BodySha256")
        for row in rows
    )


class FakeSemanticBankUnpacker:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []
        self._real = NativeBankSemanticBackend(WwiseBankBackend())

    def unpack(self, source):
        self.calls.append(source)
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.fail:
            raise UnpackError("offline")
        return self._real.unpack(source)


def test_semantic_property_bundles_are_keyed_by_semantic_name_not_index():
    first = _normalize_semantic_properties({
        "pProps.AkPropBundle[0].pID": "0 | 0x00 [Volume]",
        "pProps.AkPropBundle[0].pValue": -3,
        "pProps.AkPropBundle[1].pID": "8 | 0x08 [PriorityDistanceOffset]",
        "pProps.AkPropBundle[1].pValue": -40,
    })
    reordered = _normalize_semantic_properties({
        "pProps.AkPropBundle[0].pID": "8 | 0x08 [PriorityDistanceOffset]",
        "pProps.AkPropBundle[0].pValue": -40,
        "pProps.AkPropBundle[1].pID": "0 | 0x00 [Volume]",
        "pProps.AkPropBundle[1].pValue": -3,
    })
    assert first == reordered == {
        "pProps.Volume": -3,
        "pProps.PriorityDistanceOffset": -40,
    }
    rows, _ = diff_json(
        {"Properties": first},
        {"Properties": reordered},
    )
    assert rows == []


def test_semantic_ranged_modifiers_use_readable_property_limits():
    prefix = "pProps.AkPropBundle<RANGED_MODIFIERS<AkPropValue>>"
    first = _normalize_semantic_properties({
        f"{prefix}.AkPropBundle[0].pID": "2 | 0x02 [Pitch]",
        f"{prefix}.AkPropBundle[0].min": -200,
        f"{prefix}.AkPropBundle[0].max": 200,
    })
    reordered = _normalize_semantic_properties({
        f"{prefix}.AkPropBundle[7].max": 200,
        f"{prefix}.AkPropBundle[7].pID": "2 | 0x02 [Pitch]",
        f"{prefix}.AkPropBundle[7].min": -200,
    })

    assert first == reordered == {
        "pProps.Pitch.min": -200,
        "pProps.Pitch.max": 200,
    }
    rows, _ = diff_json({"Properties": first}, {"Properties": reordered})
    assert rows == []

    coexisting = _normalize_semantic_properties({
        "pProps.AkPropBundle[0].pID": "0 | 0x00 [Volume]",
        "pProps.AkPropBundle[0].pValue": -3,
        f"{prefix}.AkPropBundle[0].pID": "2 | 0x02 [Pitch]",
        f"{prefix}.AkPropBundle[0].min": -200,
        f"{prefix}.AkPropBundle[0].max": 200,
    })
    assert coexisting == {
        "pProps.Volume": -3,
        "pProps.Pitch.min": -200,
        "pProps.Pitch.max": 200,
    }


def test_readable_display_hides_internal_bank_paths_and_hashes():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import (
        _asset_name,
        _build_object_index,
        _format_change_sentence,
        _is_technical_row,
        _property_code,
        _readable_id_value,
        _readable_object,
        _readable_value,
        _resolve_object_value,
        _strip_property_path,
    )

    labels = {
        "p4_asset_diff_property_volume": "音量 (Volume)",
        "p4_asset_diff_property_range_min": "随机化下限",
        "p4_asset_diff_property_range_max": "随机化上限",
        "p4_asset_diff_property_transition_time": "过渡时间",
        "p4_asset_diff_object_state_transition": "State 过渡 · 组 {0} · {1} → {2}",
        "p4_asset_diff_object_game_parameter": "Game Parameter · {0}",
        "p4_asset_diff_object_generic": "对象",
        "p4_asset_diff_no_object_reference": "未指定（继承父对象）",
    }

    def translate_label(key, *args):
        return labels.get(key, key).format(*args)

    assert _asset_name("//depot/WwiseAudio/Android/Test.bnk") == "Android / Test.bnk"
    assert _readable_object("Bank:CAkActorMixer:0x12345678", translate_label) == "Actor Mixer · 0x12345678"
    assert _readable_object(
        "STMG:StateTransition:0x11111111:0x22222222:0x33333333",
        translate_label,
    ) == "State 过渡 · 组 0x11111111 · 0x22222222 → 0x33333333"
    assert _readable_object(
        "STMG:GameParameter:0x55555555", translate_label
    ) == "Game Parameter · 0x55555555"
    assert _strip_property_path(
        "Properties.TransitionTime", translate_label
    ) == "过渡时间"
    assert _strip_property_path(
        "Exports[Bank:CAkActorMixer:0x12345678].Properties.pProps.Volume",
        translate_label,
    ) == "音量 (Volume)"
    ranged_path = (
        "Exports[Bank:CAkSound:0x12345678].Properties.pProps."
        "AkPropBundle<RANGED_MODIFIERS<AkPropValue>>.AkPropBundle[0].max"
    )
    assert _strip_property_path(ranged_path, translate_label) == "随机化上限"
    assert _property_code(ranged_path) == "max"
    assert _readable_value("-3 | -3 [dB]", translate=translate_label) == "-3 dB"
    assert _readable_id_value("169056896", "父对象 ID") == "0x0A139A80 (169056896)"
    rows = [
        {
            "asset": "//depot/Audio/Test.bnk",
            "object_display": "Actor Mixer · 0x030E2672",
            "property_display": "子对象 ID",
            "property_code": "ulchildid",
            "change_type": "added",
            "base_display": "—",
            "local_display": "0x2FF36074 (804479092)",
            "base_value": "",
            "local_value": "804479092",
        },
        {
            "asset": "//depot/Audio/Test.bnk",
            "object_display": "Sound · 0x2FF36074",
            "property_display": "父对象 ID",
            "property_code": "directparentid",
            "change_type": "changed",
            "base_display": "0x0A139A80 (169056896)",
            "local_display": "0x030E2672 (51258994)",
            "base_value": "169056896",
            "local_value": "51258994",
        },
    ]
    object_indexes = _build_object_index(rows)
    object_index = object_indexes["//depot/Audio/Test.bnk"]
    assert _resolve_object_value("0x2FF36074 (804479092)", object_index, translate_label) == "Sound 2FF36074"
    assert _resolve_object_value("0x030E2672 (51258994)", object_index, translate_label) == "Actor Mixer 030E2672"
    from watt.tools.p4_asset_diff.tool import _normal_object_value
    assert _normal_object_value("0", {}, set(), translate_label) == "未指定（继承父对象）"

    def translate(key, *args):
        return {
            "p4_asset_diff_sentence_child_added": "{0}：新增子对象",
            "p4_asset_diff_sentence_parent_changed": "{0}：父级已修改",
        }[key].format(*args)

    assert _format_change_sentence(rows[0], object_index, translate) == (
        "Actor Mixer · 0x030E2672：新增子对象"
    )
    assert _format_change_sentence(rows[1], object_index, translate) == (
        "Sound · 0x2FF36074：父级已修改"
    )
    assert _is_technical_row({"property_path": "Exports[x].RawBodySha256"}) is True
    assert _is_technical_row({"property_path": "Header.BankHash"}) is True
    assert _is_technical_row({"property_path": "Properties.byBitVector"}) is True
    assert _is_technical_row({
        "property_path": "Exports[HIRC:Type2:0x2FF36074].Size"
    }) is True
    assert _is_technical_row({
        "property_path": "Exports[Media:0x01020304].Size"
    }) is False


def test_semantic_bnk_changes_hide_streaming_and_attenuation_side_effects():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import (
        _annotate_semantic_bnk_changes,
    )

    asset = "//depot/Windows/Test.bnk"
    sound = "Bank:CAkSound:0x11111111"
    rows = [
        {
            "asset": asset,
            "object_path": sound,
            "property_path": f"Exports[{sound}].Properties.StreamType",
            "change_type": "changed",
            "base_value": "0 | Data/bnk",
            "local_value": "2 | Streaming",
            "wwise_name": "Dragon_Fly",
        },
        {
            "asset": asset,
            "object_path": sound,
            "property_path": f"Exports[{sound}].Properties.uInMemoryMediaSize",
            "change_type": "changed",
            "base_value": "70645",
            "local_value": "1240",
            "wwise_name": "Dragon_Fly",
        },
        {
            "asset": asset,
            "object_path": "Media:0x22222222",
            "property_path": "Exports[Media:0x22222222]",
            "change_type": "removed",
            "base_value": {"ObjectName": "Media:0x22222222"},
            "local_value": "",
            "wwise_name": "Originals\\SFX\\Dragon_Fly.wav",
        },
        {
            "asset": asset,
            "object_path": sound,
            "property_path": f"Exports[{sound}].Properties.uAttenuationID",
            "change_type": "changed",
            "base_value": "286331153",
            "local_value": "572662306",
        },
        {
            "asset": asset,
            "object_path": "Bank:CAkAttenuation:0x11111111",
            "property_path": "Exports[Bank:CAkAttenuation:0x11111111]",
            "change_type": "removed",
            "base_value": {},
            "local_value": "",
        },
        {
            "asset": asset,
            "object_path": "Bank:CAkAttenuation:0x22222222",
            "property_path": "Exports[Bank:CAkAttenuation:0x22222222]",
            "change_type": "added",
            "base_value": "",
            "local_value": {},
        },
    ]

    _annotate_semantic_bnk_changes(rows)

    assert rows[0]["semantic_kind"] == "streaming_enabled"
    assert rows[1]["force_technical"] is True
    assert rows[2]["semantic_kind"] == "embedded_media_moved_to_streaming"
    assert rows[2]["force_technical"] is True
    assert rows[3]["semantic_kind"] == "attenuation_replaced"
    assert rows[4]["semantic_kind"] == "attenuation_replacement_detail"
    assert rows[4]["force_technical"] is True
    assert rows[5]["force_technical"] is True


def test_semantic_streaming_does_not_hide_unmatched_media():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import (
        _annotate_semantic_bnk_changes,
    )

    rows = [
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Bank:CAkSound:0x11111111",
            "property_path": "Properties.StreamType",
            "change_type": "changed",
            "base_value": "0",
            "local_value": "2",
            "wwise_name": "Expected_Sound",
        },
        {
            "asset": "//depot/Windows/Test.bnk",
            "object_path": "Media:0x22222222",
            "property_path": "Exports[Media:0x22222222]",
            "change_type": "removed",
            "wwise_name": "Different_Sound.wav",
        },
    ]

    _annotate_semantic_bnk_changes(rows)

    assert rows[0]["semantic_kind"] == "streaming_enabled"
    assert "force_technical" not in rows[1]
    assert "semantic_kind" not in rows[1]


def _action_bank(version, action_type, props=()):
    body = struct.pack("<IHI", 55, action_type, 1001)
    if version > 65:
        body += b"\0"  # idExt4
    body += bytes([len(props)]) + bytes(pid for pid, _ in props)
    body += b"".join(struct.pack("<f", value) for _, value in props) + b"\0"  # no ranged properties
    return (_chunk("BKHD", struct.pack("<III", version, 7, 0))
            + _chunk("HIRC", struct.pack("<IBI", 1, 3, len(body)) + body))


def _scan_bank_pair(tmp_path, before, after, *, technical=False):
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    local = tmp_path / "Test.bnk"
    local.write_bytes(after)
    client = FakeBnkP4(local, before)
    tool = P4AssetDiffTool()
    tool._resolve_scan_client = lambda *a, **kw: client
    labels = json.loads((ROOT / "tools/p4_asset_diff/i18n/zh.json").read_text(encoding="utf-8"))
    tool.t = lambda key, *args: labels.get(key, key).format(*args)
    result = tool._scan({"technical": technical}, None, interactive=False)
    assert result.success and client.printed, result.message
    return result.items


@pytest.mark.parametrize("before,after,expected", [
    ([(15, 10)], [(16, 10)], [("Prop_15", "10.0", ""), ("Prop_16", "", "10.0")]),
    ([(15, 10), (16, 20)], [(16, 20), (15, 10)], []),
    ([(15, 10), (16, 20)], [(16, 30), (15, 10)], [("Prop_16", "20.0", "30.0")]),
])
def test_legacy_property_diff_follows_ids_not_bundle_order(tmp_path, before, after, expected):
    rows = _scan_bank_pair(tmp_path, _action_bank(65, 0x1C02, before), _action_bank(65, 0x1C02, after))
    assert sorted((r["property_display"].split()[-1], r["base_value"], r["local_value"]) for r in rows) == expected


@pytest.mark.parametrize("version,code", [(150, 0x1B04), (154, 0x1B05), (172, 0x1B08), (176, 0x1B09)])
def test_trigger_diff_does_not_label_unknown_variants_as_reset_bypass(tmp_path, version, code):
    row, = _scan_bank_pair(tmp_path, _action_bank(version, 0x1B00), _action_bank(version, code))
    assert row["object_path"].startswith("Bank:CAkActionTrigger:")
    assert row["base_value"].endswith("[Trigger]")
    assert row["local_value"] == row["local_display"] == str(code)


def _sound_bank(version, mode):
    """One CAkSound with empty node parameters, using the two stream layouts."""
    if version == 89:
        source = struct.pack("<IIII", 0x10001, mode, 1001, 1001)
        if mode != 1:
            source += struct.pack("<I", 0)  # file offset
        source += struct.pack("<IB", 0 if mode == 1 else 1024, 0)
        node = bytes(38)
    else:
        source = struct.pack("<IBIIB", 0x10001, mode, 1001, 0 if mode == 2 else 1024, 0)
        node = bytes(32)
    body = struct.pack("<I", 55) + source + node
    return (_chunk("BKHD", struct.pack("<III", version, 7, 0))
            + _chunk("HIRC", struct.pack("<IBI", 1, 2, len(body)) + body))


@pytest.mark.parametrize("before,after,expected", [
    ((145, 1), (145, 2), "PrefetchStreaming → Streaming"),
    ((145, 2), (145, 1), "Streaming → PrefetchStreaming"),
    ((145, 1), (145, 0), "PrefetchStreaming → 内嵌"),
    ((145, 0), (145, 1), "内嵌 → PrefetchStreaming"),
    ((89, 2), (89, 1), "PrefetchStreaming → Streaming"),
    ((89, 0), (89, 1), "内嵌 → Streaming"),
    ((89, 1), (145, 1), "Streaming → PrefetchStreaming"),
    ((89, 1), (145, 2), None),  # Same meaning, changed wire code.
])
def test_stream_summary_uses_each_bank_version(tmp_path, before, after, expected):
    rows = _scan_bank_pair(tmp_path, _sound_bank(*before), _sound_bank(*after), technical=True)
    row, = [r for r in rows if r["property_code"] == "streamtype"]
    assert row["revision"] == "2 / 3"
    if expected is None:
        assert row["technical"] and not row.get("semantic_kind")
    else:
        assert expected in row["normal_summary_display"]
        assert not row["technical"]
        if "PrefetchStreaming" in expected:
            assert not any(r.get("force_technical") for r in rows
                           if r["property_code"] == "uinmemorymediasize")


def test_deduplicate_display_rows_keeps_each_unique_bnk_change_locatable():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import _deduplicate_display_rows

    common = {
        "asset": "//depot/Audio/Test.bnk", "status_code": "changed",
        "technical": False, "change_type": "changed", "property_display": "Volume",
        "normal_object_display": "Sound ‘FootSteps_Run_Grass_02’",
        "normal_base_display": "7.7 dB", "normal_local_display": "10.9 dB",
        "object_display": "Sound · 0x2FF36074",
        "object_path": "Bank:CAkSound:0x2FF36074",
        "property_path": "Properties.pProps.Volume",
        "base_value": "7.7", "local_value": "10.9",
    }
    common.update({
        "wwise_guid": "{offline-guid}",
        "wwise_resolution_source": "wwu",
        "wwise_path": "\\Actor-Mixer Hierarchy\\FootSteps_Run_Grass_02",
        "wwise_file_path": "D:/Project/Footsteps.wwu",
    })
    duplicate = dict(common)
    duplicate.update({
        "wwise_guid": "{live-guid}",
        "wwise_resolution_source": "waapi",
        "wwise_short_id": 804479092,
        "wwise_type": "Sound",
        "wwise_path": "",
        "wwise_file_path": "",
    })
    distinct = {
        **common,
        "property_display": "Pitch",
        "property_path": "Properties.pProps.Pitch",
        "normal_local_display": "12 st",
        "local_value": "12",
    }
    another_unresolved_sound = {
        **common,
        "object_display": "Sound · 0x12345678",
        "normal_object_display": "Sound（未解析）",
        "object_path": "Bank:CAkSound:0x12345678",
    }
    technical = {**common, "technical": True}

    rows = _deduplicate_display_rows([common, duplicate, distinct, another_unresolved_sound, technical])

    assert rows == [common, distinct, another_unresolved_sound, technical]
    assert common["wwise_guid"] == "{live-guid}"
    assert common["wwise_resolution_source"] == "waapi"
    assert common["wwise_short_id"] == 804479092
    assert common["wwise_path"].endswith("FootSteps_Run_Grass_02")
    assert common["wwise_file_path"] == "D:/Project/Footsteps.wwu"


def test_object_indexes_are_isolated_per_bnk_and_ignore_ue_numeric_ids():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import _build_object_index

    indexes = _build_object_index([
        {"asset": "//depot/A.bnk", "object_display": "Sound · 0x0000002A"},
        {"asset": "//depot/B.bnk", "object_display": "Event · 0x0000002A"},
        {
            "asset": "//depot/Asset.uasset",
            "object_display": "Blueprint · 0x0000002A",
            "base_value": "42",
            "local_value": "43",
        },
    ])
    assert indexes == {
        "//depot/A.bnk": {42: "Sound"},
        "//depot/B.bnk": {42: "Event"},
    }


def test_english_property_labels_and_summary_do_not_depend_on_chinese_text():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT.parent))
    from watt.tools.p4_asset_diff.tool import (
        _format_change_sentence,
        _property_code,
        _strip_property_path,
    )

    english = {
        "p4_asset_diff_property_volume": "Volume",
        "p4_asset_diff_sentence_parameter_changed": "{0}: {1}",
        "p4_asset_diff_sentence_parent_changed": "{0}: parent changed",
    }

    def translate(key, *args):
        return english.get(key, key).format(*args)

    path = "Exports[Bank:CAkSound:0x0000002A].Properties.pProps.Volume"
    assert _property_code(path) == "volume"
    assert _strip_property_path(path, translate) == "Volume"
    row = {
        "object_display": "Sound · 0x0000002A",
        "property_display": "Volume",
        "property_code": "volume",
        "change_type": "changed",
    }
    assert _format_change_sentence(row, {}, translate) == "Sound · 0x0000002A: Volume"
    parent_row = {**row, "property_display": "Parent object ID", "property_code": "directparentid"}
    assert _format_change_sentence(parent_row, {}, translate) == "Sound · 0x0000002A: parent changed"


def test_tool_does_not_fallback_to_registry_when_p4v_is_ambiguous(monkeypatch):
    from watt.tools.p4_asset_diff import tool as tool_module

    monkeypatch.setattr(tool_module, "iter_active_p4v_connections", lambda: [
        ("old.example:1666", "old-client"),
        ("new.example:1666", "new-client"),
    ])
    monkeypatch.setattr(
        tool_module, "discover_p4v_binding_for_workspace", lambda _path: ("", "")
    )
    registry_called = []
    monkeypatch.setattr(
        tool_module,
        "discover_p4_binding_for_workspace",
        lambda _path: registry_called.append(True) or ("registry.example:1666", "registry-client"),
    )

    assert tool_module.P4AssetDiffTool._detect_p4_connection("D:/Content") == ("", "")
    assert registry_called == []


def test_tool_resolves_explicit_p4v_binding_without_workspace(tmp_path, monkeypatch):
    from watt.tools.p4_asset_diff import tool as tool_module

    calls = []

    class FakeP4:
        def where_workspace_root(self, workspace):
            calls.append(("where", workspace))

    def fake_auto_detect(**kwargs):
        calls.append(("detect", kwargs))
        return FakeP4(), {
            "clientName": "audio-client",
            "clientRoot": str(tmp_path),
        }

    monkeypatch.setattr(tool_module, "auto_detect_p4_client", fake_auto_detect)
    tool = object.__new__(tool_module.P4AssetDiffTool)
    tool.is_cancelled = lambda: False

    p4, info = tool._resolve_p4_for_execution({
        "p4_port": "server.example:1666",
        "p4_client": "audio-client",
    })

    assert isinstance(p4, FakeP4)
    assert info["clientRoot"] == str(tmp_path)
    assert calls[0][0] == "detect"
    assert calls[0][1]["workspace_directory"] == ""
    assert calls[1] == ("where", str(tmp_path.resolve()))


def test_tool_requires_workspace_when_p4_binding_is_unknown():
    from watt.tools.p4_asset_diff import tool as tool_module

    tool = object.__new__(tool_module.P4AssetDiffTool)
    tool.is_cancelled = lambda: False

    with pytest.raises(tool_module.P4AssetDiffError, match="server and client are unknown"):
        tool._resolve_p4_for_execution({})


def test_native_semantic_backend_exposes_concrete_property_paths(tmp_path):
    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_real_event_bnk(action_id=99))
    backend = NativeBankSemanticBackend(WwiseBankBackend())
    unpacked = backend.unpack(bank)
    event = next(item for item in unpacked["Exports"] if item["Kind"] == "HIRC")
    assert event["ObjectName"] == "Bank:CAkEvent:0x12345678"
    assert event["TypeCode"] == 4
    assert event["RawSize"] == 9
    assert len(event["RawBodySha256"]) == 64
    assert event["Properties"]["ulID"] == 0x12345678
    assert event["Properties"]["EventInitialValues.ulActionListSize"] == 1
    assert event["Properties"]["EventInitialValues.actions.Action[0].ulActionID"] == 99
    assert unpacked["Header"]["HircParser"] == NATIVE_PARSER_VERSION


def test_native_semantic_backend_decodes_state_properties(tmp_path):
    bank = tmp_path / "State.bnk"
    bank.write_bytes(_make_state_bnk(state_id=826140304, volume=-3.5))
    backend = NativeBankSemanticBackend(WwiseBankBackend())

    unpacked = backend.unpack(bank)

    state = next(item for item in unpacked["Exports"] if item["Kind"] == "HIRC")
    assert state["ObjectName"] == "Bank:CAkState:0x313DE690"
    assert state["TypeCode"] == 1
    assert state["Id"] == 826140304
    assert state["Properties"]["ulID"] == 826140304
    assert state["Properties"]["StateInitialValues.pProps.Volume"] == -3.5


def test_native_semantic_backend_expands_init_stmg_objects(tmp_path):
    bank = tmp_path / "Init.bnk"
    payload = _make_stmg_payload(transition_time=100, ramp_value=0.5)
    bank.write_bytes(_make_stmg_bnk(payload))
    backend = NativeBankSemanticBackend(WwiseBankBackend())

    unpacked = backend.unpack(bank)
    by_name = {item["ObjectName"]: item for item in unpacked["Exports"]}

    assert by_name["Chunk:STMG:0"]["Size"] == len(payload)
    assert unpacked["Header"]["StmgParser"] == NATIVE_PARSER_VERSION
    assert by_name["STMG:GlobalSettings"]["Properties"]["fVolumeThreshold"] == -96.3
    assert by_name["STMG:StateGroup:0x11111111"]["Properties"]["DefaultTransitionTime"] == 250
    assert by_name[
        "STMG:StateTransition:0x11111111:0x22222222:0x33333333"
    ]["Properties"]["TransitionTime"] == 100
    assert by_name["STMG:SwitchGroup:0x44444444"]["Properties"]["RTPC_ID"] == 0x55555555
    assert by_name["STMG:SwitchPoint:0x44444444:0"]["Properties"]["Interp"] == "4 | 0x04 [Linear]"
    assert by_name["STMG:SwitchPoint:0x44444444:0"]["Properties"]["To"] == 0xB29274CF
    assert by_name["STMG:GameParameter:0x55555555"]["Properties"]["fValue"] == 0.5


def test_native_semantic_backend_reports_concrete_stmg_changes(tmp_path):
    old_bank = tmp_path / "old.bnk"
    new_bank = tmp_path / "new.bnk"
    old_payload = _make_stmg_payload(transition_time=100, ramp_value=0.5)
    new_payload = _make_stmg_payload(transition_time=350, ramp_value=0.75)
    old_bank.write_bytes(_make_stmg_bnk(old_payload))
    new_bank.write_bytes(_make_stmg_bnk(new_payload))
    old_dump = NativeBankSemanticBackend(WwiseBankBackend()).unpack(old_bank)
    new_dump = NativeBankSemanticBackend(WwiseBankBackend()).unpack(new_bank)

    rows, _truncated = diff_json(old_dump, new_dump)
    changes = {
        (row["object_path"], row["property_path"]): (
            row["base_value"], row["local_value"]
        )
        for row in rows
    }

    transition_object = "STMG:StateTransition:0x11111111:0x22222222:0x33333333"
    transition_key = (
        transition_object,
        f"Exports[{transition_object}].Properties.TransitionTime",
    )
    ramp_object = "STMG:GameParameter:0x55555555"
    ramp_key = (
        ramp_object,
        f"Exports[{ramp_object}].Properties.fValue",
    )
    assert changes[transition_key] == ("100", "350")
    assert changes[ramp_key] == ("0.5", "0.75")
    assert any(
        row["object_path"] == "Chunk:STMG:0"
        and row["property_path"].endswith(".Sha256")
        for row in rows
    )


def test_native_semantic_backend_keeps_structural_stmg_when_stmg_unrecognized(tmp_path):
    bank = tmp_path / "Init.bnk"
    bank.write_bytes(_make_stmg_bnk(b"stmg"))
    backend = NativeBankSemanticBackend(WwiseBankBackend())
    unpacked = backend.unpack(bank)

    assert "StmgParser" not in unpacked["Header"]
    assert next(
        item for item in unpacked["Exports"]
        if item["ObjectName"] == "Chunk:STMG:0"
    )["Size"] == 4


def test_stmg_semantics_reject_duplicate_identities():
    from watt.core.bnk_unpack import UnpackError as BankUnpackError

    with pytest.raises(BankUnpackError, match="State Group identity is duplicated"):
        decode_stmg_chunk(_make_stmg_payload(duplicate_state_group=True), 145)

    with pytest.raises(BankUnpackError, match="Switch Group identity is duplicated"):
        decode_stmg_chunk(_make_stmg_payload(duplicate_switch_group=True), 145)


def test_display_config_registers_p4_asset_diff():
    config = json.loads((ROOT / "tools" / "display_config.json").read_text(encoding="utf-8"))
    assert config["tool_orders"]["p4_asset_diff"] == 307
    assert config["tool_categories"]["p4_asset_diff"] == "find_test"


def test_safe_workspace_deletes_only_verified_owned_job(tmp_path):
    jobs = tmp_path / "jobs"
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    workspace = SafeTool32Workspace(jobs)
    with workspace as job:
        temporary = workspace.track_flat_file("temporary.bnk")
        temporary.write_bytes(b"temp")
        job_path = job
    assert not job_path.exists()
    assert outside.read_text(encoding="utf-8") == "keep"


def test_safe_workspace_locks_job_identity_until_handle_delete(tmp_path):
    workspace = SafeTool32Workspace(tmp_path / "jobs")
    with workspace as job:
        workspace.track_flat_file("temporary.bnk").write_bytes(b"temp")
        if os.name == "nt":
            with pytest.raises(PermissionError):
                job.rename(job.with_name("rebound"))
    assert not job.exists()


def test_safe_workspace_preserves_unknown_files_instead_of_recursive_delete(tmp_path):
    workspace = SafeTool32Workspace(tmp_path / "jobs")
    job = workspace.__enter__()
    unknown = job / "not-created-by-tool32.txt"
    unknown.write_text("keep", encoding="utf-8")
    assert workspace.cleanup() is False
    assert unknown.read_text(encoding="utf-8") == "keep"
    unknown.unlink()
    assert workspace.cleanup() is True


def test_safe_workspace_refuses_cleanup_when_marker_is_tampered(tmp_path):
    workspace = SafeTool32Workspace(tmp_path / "jobs")
    job = workspace.__enter__()
    marker = job / MODULE._TOOL32_MARKER
    original = marker.read_text(encoding="ascii")
    marker.write_text("tampered", encoding="ascii")
    assert workspace.cleanup() is False
    assert job.exists()
    marker.write_text(original, encoding="ascii")
    assert workspace.cleanup() is True
    assert not job.exists()


def test_diff_json_reports_nested_property_changes_and_ignores_offsets():
    base = {
        "Exports": [{"ObjectName": "AssetA", "Health": 10, "SerialOffset": 100}],
        "Flag": True,
    }
    local = {
        "Exports": [{"ObjectName": "AssetA", "Health": 20, "SerialOffset": 999}],
        "Flag": True,
    }
    rows, truncated = diff_json(base, local)
    assert truncated is False
    assert len(rows) == 1
    assert rows[0]["object_path"] == "AssetA"
    assert rows[0]["property_path"] == "Exports[AssetA].Health"
    assert rows[0]["base_value"] == "10"
    assert rows[0]["local_value"] == "20"


def test_decoder_diagnostics_do_not_turn_object_relocation_into_a_bank_change():
    def bank(offset):
        return {
            "Header": {"StmgDecodeError": str(offset), "ChunkDecodeErrors": {"ENVS": str(offset)}},
            "Exports": [{"ObjectName": "HIRC:Type2:0x00000066", "BodySha256": "same",
                         "DecodeError": f"Truncated payload at {offset}"}],
        }

    assert diff_json(bank(55), bank(59)) == ([], False)


def test_diff_json_reports_added_removed_and_type_change():
    rows, _ = diff_json(
        {"Removed": 1, "Value": 1},
        {"Added": 2, "Value": "1"},
    )
    by_path = {row["property_path"]: row for row in rows}
    assert by_path["Added"]["change_type"] == "added"
    assert by_path["Removed"]["change_type"] == "removed"
    assert by_path["Value"]["change_type"] == "type_changed"


def test_diff_json_matches_exports_by_unique_object_name_not_array_index():
    base = {"Exports": [
        {"ObjectName": "A", "Value": 1},
        {"ObjectName": "B", "Value": 2},
    ]}
    local = {"Exports": [
        {"ObjectName": "B", "Value": 3},
        {"ObjectName": "A", "Value": 1},
    ]}
    rows, _ = diff_json(base, local)
    assert len(rows) == 1
    assert rows[0]["object_path"] == "B"
    assert rows[0]["property_path"] == "Exports[B].Value"


def test_diff_json_labels_root_package_add_and_delete():
    added, _ = diff_json(None, {"Name": "A"})
    removed, _ = diff_json({"Name": "A"}, None)
    assert added[0]["change_type"] == "added"
    assert removed[0]["change_type"] == "removed"


def test_diff_json_aggregates_large_scalar_arrays():
    rows, _ = diff_json({"Data": list(range(300))}, {"Data": list(range(299)) + [999]})
    assert len(rows) == 1
    assert rows[0]["property_path"] == "Data"
    assert "sha256:" in rows[0]["base_value"]


def test_diff_json_honors_row_limit():
    rows, truncated = diff_json(
        {f"K{i}": i for i in range(20)},
        {f"K{i}": i + 1 for i in range(20)},
        max_rows=5,
    )
    assert len(rows) == 5
    assert truncated is True


class FakeP4:
    def __init__(
        self,
        local_main: Path,
        *,
        base_data: bytes | None = None,
        have_rev=3,
        head_rev=5,
        head_action="edit",
        action="edit",
        moved_file="",
        opened=True,
    ):
        self.local_main = local_main
        self.base_data = _make_real_event_bnk(action_id=100) if base_data is None else base_data
        self.have_rev = have_rev
        self.head_rev = head_rev
        self.head_action = head_action
        self.action = action
        self.moved_file = moved_file
        self.has_opened = opened
        self.printed = []

    def info(self):
        return {"clientName": "test-client", "clientRoot": str(self.local_main.parent)}

    def opened(self):
        if not self.has_opened:
            return []
        return [{
            "depotFile": "//depot/Audio/A.bnk",
            "clientFile": str(self.local_main),
            "action": self.action,
            "change": "default",
        }]

    def fstat(self, depot_files):
        result = {}
        for depot_file in depot_files:
            if depot_file.endswith(".bnk"):
                result[depot_file.casefold()] = RevisionInfo(
                    depot_file=depot_file,
                    client_file=str(self.local_main),
                    have_rev=self.have_rev,
                    head_rev=self.head_rev,
                    head_action=self.head_action,
                    action=self.action if depot_file.endswith("/A.bnk") else "move/delete",
                    moved_file=self.moved_file if depot_file.endswith("/A.bnk") else "//depot/Audio/A.bnk",
                    moved_rev=self.head_rev,
                )
        return result

    def print_to(self, depot_file, revision, destination):
        self.printed.append((depot_file, revision))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.base_data)


class FakeBnkP4:
    def __init__(self, local_file: Path, base_data: bytes):
        self.local_file = local_file
        self.base_data = base_data
        self.printed = []

    def info(self):
        return {"clientName": "test-client", "clientRoot": str(self.local_file.parent)}

    def opened(self):
        return [{
            "depotFile": "//depot/Audio/Test.bnk",
            "clientFile": str(self.local_file),
            "action": "edit",
            "change": "default",
        }]

    def fstat(self, depot_files):
        return {
            depot_file.casefold(): RevisionInfo(
                depot_file=depot_file,
                client_file=str(self.local_file),
                have_rev=2,
                head_rev=3,
                head_action="edit",
                action="edit",
            )
            for depot_file in depot_files
        }

    def print_to(self, depot_file, revision, destination):
        self.printed.append((depot_file, revision))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(self.base_data)


def test_analyzer_compares_bnk_natively(tmp_path):
    local = tmp_path / "Test.bnk"
    local.write_bytes(_make_bnk(event_value=20, media=b"local-wem"))
    p4 = FakeBnkP4(local, _make_bnk(event_value=10, media=b"base-wem"))
    rows, summary = P4AssetDiffAnalyzer(p4, baseline="head").scan()
    assert p4.printed == [("//depot/Audio/Test.bnk", 3)]
    assert summary["changed_packages"] == 1
    assert any(row["object_path"] == "HIRC:Type4:0x12345678" for row in rows)
    assert any(row["object_path"] == "Media:0x01020304" for row in rows)


def test_workspace_fallback_hirc_labels_and_lookups_use_the_originating_bank(tmp_path):
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    def bank(version, object_id):
        hirc = struct.pack("<IBII", 1, 16, 4, object_id)
        return _chunk("BKHD", struct.pack("<III", version, 7, 0)) + _chunk("HIRC", hirc)

    local = tmp_path / "Test.bnk"
    local.write_bytes(bank(145, 222))
    p4 = FakeBnkP4(local, bank(0x8000007D, 111))  # marked v125
    rows, _ = P4AssetDiffAnalyzer(p4, temp_root=tmp_path).scan()
    tool = P4AssetDiffTool()
    hirc = [row for row in rows if row["object_path"].startswith("HIRC:")]
    labels = {row["change_type"]: tool._localize_row(row)["object_display"] for row in hirc}
    assert labels == {"removed": "Feedback Bus · 0x0000006F", "added": "Effect ShareSet · 0x000000DE"}
    assert tool._collect_wwise_lookup_requests(hirc) == {111: {"FeedbackBus"}, 222: {"EffectShareSet"}}


def test_analyzer_uses_native_semantic_fields_for_changed_bnk(tmp_path):
    local = tmp_path / "Test.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    p4 = FakeBnkP4(local, _make_real_event_bnk(action_id=100))
    rows, summary = P4AssetDiffAnalyzer(
        p4,
        baseline="head",
        temp_root=tmp_path / "jobs",
    ).scan()
    assert summary["changed_packages"] == 1
    semantic = [row for row in rows if row["object_path"] == "Bank:CAkEvent:0x12345678"]
    assert any(row["property_path"].endswith("EventInitialValues.actions.Action[0].ulActionID") for row in semantic)
    assert any(row["property_path"].endswith("RawBodySha256") for row in semantic)
    assert list((tmp_path / "jobs").glob("job-*")) == []


def test_analyzer_falls_back_consistently_when_semantic_decoder_fails(tmp_path):
    local = tmp_path / "Test.bnk"
    local.write_bytes(_make_bnk(event_value=20))
    p4 = FakeBnkP4(local, _make_bnk(event_value=10))
    rows, summary = P4AssetDiffAnalyzer(
        p4,
        baseline="head",
        semantic_bank_unpacker=FakeSemanticBankUnpacker(fail=True),
        temp_root=tmp_path / "jobs",
    ).scan()
    assert summary["changed_packages"] == 1
    assert any(row["object_path"] == "HIRC:Type4:0x12345678" for row in rows)
    assert "structural fallback" in rows[0]["detail"]


def test_analyzer_falls_back_on_unexpected_semantic_runtime_error(tmp_path):
    local = tmp_path / "Test.bnk"
    local.write_bytes(_make_bnk(event_value=20))
    rows, summary = P4AssetDiffAnalyzer(
        FakeBnkP4(local, _make_bnk(event_value=10)),
        semantic_bank_unpacker=FakeSemanticBankUnpacker(fail=RuntimeError("adapter crash")),
        temp_root=tmp_path / "jobs",
    ).scan()
    assert summary["changed_packages"] == 1
    assert any(row["object_path"] == "HIRC:Type4:0x12345678" for row in rows)
    assert "adapter crash" in rows[0]["detail"]


def test_analyzer_falls_back_when_bank_hirc_layout_is_unsupported(tmp_path):
    local = tmp_path / "Test.bnk"
    local.write_bytes(_make_bnk(event_value=20))
    rows, summary = P4AssetDiffAnalyzer(
        FakeBnkP4(local, _make_bnk(event_value=10)),
        temp_root=tmp_path / "jobs",
    ).scan()
    assert summary["changed_packages"] == 1
    assert any(row["object_path"] == "HIRC:Type4:0x12345678" for row in rows)
    assert "structural fallback" in rows[0]["detail"]


def test_analyzer_skips_semantic_decoder_when_bnk_bytes_are_identical(tmp_path):
    bank_data = _make_real_event_bnk()
    local = tmp_path / "Test.bnk"
    local.write_bytes(bank_data)
    p4 = FakeBnkP4(local, bank_data)
    unpacker = FakeSemanticBankUnpacker()
    rows, summary = P4AssetDiffAnalyzer(
        p4,
        baseline="head",
        semantic_bank_unpacker=unpacker,
        temp_root=tmp_path / "jobs",
    ).scan()
    assert unpacker.calls == []
    assert summary["unchanged_packages"] == 1
    assert rows[0]["status_code"] == "unchanged"


def test_analyzer_defaults_to_pinned_head_revision_and_marks_stale(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    p4 = FakeP4(local, have_rev=3, head_rev=5)
    rows, summary = P4AssetDiffAnalyzer(p4, baseline="head").scan()
    assert p4.printed == [("//depot/Audio/A.bnk", 5)]
    assert rows[0]["stale"] is True
    assert any(row["property_path"].endswith("ulActionID") for row in rows)
    assert summary["changed_packages"] == 1


def test_analyzer_can_compare_checkout_have_revision(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    p4 = FakeP4(local, have_rev=3, head_rev=5)
    P4AssetDiffAnalyzer(p4, baseline="have").scan()
    assert p4.printed == [("//depot/Audio/A.bnk", 3)]


def test_analyzer_move_add_compares_against_pinned_move_source(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    p4 = FakeP4(
        local,
        action="move/add",
        moved_file="//depot/Audio/Old.bnk",
    )
    rows, summary = P4AssetDiffAnalyzer(p4, baseline="head").scan()
    assert ("//depot/Audio/Old.bnk", 5) in p4.printed
    assert any(row["property_path"].endswith("ulActionID") for row in rows)
    assert summary["changed_packages"] == 1


def test_analyzer_treats_deleted_head_as_absent_baseline(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    p4 = FakeP4(local, head_action="delete", action="edit")
    rows, _ = P4AssetDiffAnalyzer(p4, baseline="head").scan()
    assert p4.printed == []
    assert rows[0]["change_type"] == "added"


def test_analyzer_reports_opened_delete_against_existing_head(tmp_path):
    local = tmp_path / "A.bnk"
    p4 = FakeP4(local, head_action="edit", action="delete")
    rows, _ = P4AssetDiffAnalyzer(p4, baseline="head").scan()
    assert p4.printed == [("//depot/Audio/A.bnk", 5)]
    assert rows[0]["change_type"] == "removed"


def test_analyzer_keeps_total_rows_within_limit_and_one_truncation_marker(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))

    class ManyDiffsSemanticUnpacker:
        def unpack(self, source):
            offset = 1 if source.name == "local.bnk" else 0
            return {f"K{i}": i + offset for i in range(20)}

    rows, _ = P4AssetDiffAnalyzer(
        FakeP4(local),
        semantic_bank_unpacker=ManyDiffsSemanticUnpacker(),
        max_rows=3,
    ).scan()
    assert len(rows) == 3
    assert sum(row["status_code"] == "truncated" for row in rows) == 1


def test_analyzer_returns_empty_list_when_no_banks_are_opened(tmp_path):
    local = tmp_path / "A.bnk"
    p4 = FakeP4(local, opened=False)
    rows, summary = P4AssetDiffAnalyzer(p4).scan()
    assert rows == []
    assert summary["packages"] == 0


def test_analyzer_isolates_unpack_failure_per_bank(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(b"corrupted-bank")
    p4 = FakeP4(local, base_data=b"also-corrupted")
    rows, summary = P4AssetDiffAnalyzer(p4).scan()
    assert rows[0]["status_code"] == "error"
    assert rows[0]["detail"]
    assert summary["failed_packages"] == 1


def test_analyzer_stops_between_assets_when_cancelled(tmp_path):
    local = tmp_path / "A.bnk"
    local.write_bytes(_make_real_event_bnk(action_id=200))
    rows, summary = P4AssetDiffAnalyzer(
        FakeP4(local), is_cancelled=lambda: True
    ).scan()
    assert rows == []
    assert summary["cancelled"] == 1


def test_p4_client_binary_print_writes_existing_guarded_file(tmp_path, monkeypatch):
    destination = tmp_path / "asset.bnk"
    destination.write_bytes(b"")

    class Process:
        returncode = 0

        def __init__(self, _command, **kwargs):
            kwargs["stdout"].write(b"bank-data")

        def communicate(self, timeout=None):
            return None, b""

    monkeypatch.setattr(MODULE.subprocess, "Popen", Process)
    P4Client().print_to("//depot/asset.bnk", 3, destination)
    assert destination.read_bytes() == b"bank-data"


def test_p4_client_binary_print_treats_zero_exit_stderr_as_failure(tmp_path, monkeypatch):
    destination = tmp_path / "asset.bnk"
    destination.write_bytes(b"")

    class Process:
        returncode = 0

        def __init__(self, _command, **_kwargs):
            pass

        def communicate(self, timeout=None):
            return None, b"no file(s) at that revision"

    monkeypatch.setattr(MODULE.subprocess, "Popen", Process)
    with pytest.raises(P4CommandError, match="no file"):
        P4Client().print_to("//depot/asset.bnk", 99, destination)


def test_p4_client_fstat_fails_closed_on_command_failure():
    class Result:
        returncode = 1
        stdout = ""
        stderr = "authentication failed"

    with pytest.raises(P4CommandError, match="authentication failed"):
        P4Client(runner=lambda *_args, **_kwargs: Result()).fstat(["//depot/Game/A.uasset"])


def test_resolve_p4_executable_uses_environment_path(tmp_path, monkeypatch):
    executable = tmp_path / "p4.exe"
    executable.write_bytes(b"p4")
    monkeypatch.setenv("WATT_P4_EXE", str(executable))
    monkeypatch.setattr(MODULE.shutil, "which", lambda _name: None)
    assert resolve_p4_executable() == str(executable.resolve())


def test_detect_active_p4v_connection_reads_one_valid_window(monkeypatch):
    monkeypatch.setattr(MODULE, "_iter_p4v_window_titles", lambda: [
        "sample_audio_client, p4.example.com:1666, audio_user - Perforce Helix P4V",
    ])

    assert detect_active_p4v_connection() == (
        "p4.example.com:1666", "sample_audio_client"
    )


def test_detect_active_p4v_connection_fails_closed_for_ambiguous_windows(monkeypatch):
    monkeypatch.setattr(MODULE, "_iter_p4v_window_titles", lambda: [
        "first, p4.example.com:1666, audio_user - Perforce Helix P4V",
        "second, p4-alt.example.com:1667, audio_user - Perforce Helix P4V",
    ])

    assert detect_active_p4v_connection() == ("", "")


def test_discover_p4v_binding_selects_only_candidate_with_opened_assets(tmp_path, monkeypatch):
    anchor = tmp_path / "Content"
    anchor.mkdir()
    monkeypatch.setattr(MODULE, "iter_active_p4v_connections", lambda: [
        ("old.example:9666", "old-client"),
        ("new.example:8666", "new-client"),
    ])

    class FakeClient:
        def __init__(self, opened_count):
            self.opened_count = opened_count

        def where_workspace_root(self, _directory):
            return [{"path": str(anchor / "...")}]

        def opened(self):
            return [
                {"depotFile": f"//depot/Audio/{index}.bnk"}
                for index in range(self.opened_count)
            ]

    def fake_auto_detect(**kwargs):
        client_name = kwargs["client_name"]
        return FakeClient(0 if client_name == "old-client" else 3), {
            "clientName": client_name, "clientRoot": str(tmp_path),
        }

    monkeypatch.setattr(MODULE, "resolve_p4_executable", lambda _configured="": "C:/Perforce/p4.exe")
    monkeypatch.setattr(MODULE, "auto_detect_p4_client", fake_auto_detect)

    assert discover_p4v_binding_for_workspace(str(anchor)) == (
        "new.example:8666", "new-client"
    )


def test_auto_detect_p4_client_locks_detected_client_and_root(tmp_path, monkeypatch):
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            calls.append(kwargs)

        def info(self):
            return {"clientName": "audio-client", "clientRoot": str(tmp_path)}

    monkeypatch.setattr(MODULE, "resolve_p4_executable", lambda _configured="": "C:/Perforce/p4.exe")
    monkeypatch.setattr(MODULE, "P4Client", FakeClient)
    client, info = auto_detect_p4_client(
        port="server.example:1666", client_name="audio-client",
    )
    assert info["clientName"] == "audio-client"
    assert client.kwargs["client_name"] == "audio-client"
    assert client.kwargs["port"] == "server.example:1666"
    assert client.kwargs["cwd"] == str(tmp_path.resolve())
    assert calls[0]["client_name"] == "audio-client"
    assert calls[0]["port"] == "server.example:1666"


def test_auto_detect_p4_client_rejects_partial_or_empty_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(MODULE, "resolve_p4_executable", lambda *_: pytest.fail("invalid binding reached P4 discovery"))
    with pytest.raises(P4CommandError, match="together"):
        auto_detect_p4_client(
            workspace_directory=str(tmp_path), port="server.example:1666",
        )
    with pytest.raises(P4CommandError, match="together"):
        auto_detect_p4_client(
            workspace_directory=str(tmp_path), client_name="audio-client",
        )
    with pytest.raises(P4CommandError, match="required"):
        auto_detect_p4_client(workspace_directory=str(tmp_path))


def test_auto_detect_p4_client_uses_workspace_anchor_and_explicit_client(tmp_path, monkeypatch):
    anchor = tmp_path / "ExampleGame" / "trunk" / "Game" / "Content"
    anchor.mkdir(parents=True)
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            calls.append(kwargs)

        def info(self):
            return {"clientName": "new-p4v-client", "clientRoot": str(tmp_path)}

    monkeypatch.setattr(MODULE, "resolve_p4_executable", lambda _configured="": "C:/Perforce/p4.exe")
    monkeypatch.setattr(MODULE, "P4Client", FakeClient)

    client, info = auto_detect_p4_client(
        workspace_directory=str(anchor),
        port="p4.example.com:1666",
        client_name="new-p4v-client",
    )

    assert info["clientName"] == "new-p4v-client"
    assert calls[0]["cwd"] == str(anchor.resolve())
    assert calls[0]["port"] == "p4.example.com:1666"
    assert calls[0]["client_name"] == "new-p4v-client"
    assert client.kwargs["cwd"] == str(anchor.resolve())
    assert client.kwargs["port"] == "p4.example.com:1666"
    assert client.kwargs["client_name"] == "new-p4v-client"


def test_auto_detect_p4_client_rejects_anchor_outside_client_root(tmp_path, monkeypatch):
    anchor = tmp_path / "other-workspace"
    anchor.mkdir()
    client_root = tmp_path / "client-root"
    client_root.mkdir()

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def info(self):
            return {"clientName": "audio-client", "clientRoot": str(client_root)}

    monkeypatch.setattr(MODULE, "resolve_p4_executable", lambda _configured="": "C:/Perforce/p4.exe")
    monkeypatch.setattr(MODULE, "P4Client", FakeClient)

    with pytest.raises(P4CommandError, match="outside"):
        auto_detect_p4_client(
            workspace_directory=str(anchor),
            port="server.example:1666",
            client_name="audio-client",
        )


def test_root_level_depot_paths_keep_only_banks_on_every_os():
    assets = ["//git/WindBank.bnk", "//git/Sound.uasset", "//git/Sound.uexp"]
    packages = collect_opened_packages([{"depotFile": asset} for asset in assets])
    assert {item.depot_file for item in packages} == {"//git/WindBank.bnk"}


@pytest.mark.skipif(not shutil.which("git"), reason="Git is not installed")
@pytest.mark.parametrize("upstream,baseline,expected", [
    (False, "head", "HEAD"), (True, "head", "audio-base"), (True, "have", "HEAD"),
])
def test_headless_git_diff_reports_root_bank_changes_and_preserves_workspace(
    tmp_path, monkeypatch, upstream, baseline, expected,
):
    from watt.agent.permissions import PermissionPolicy
    from watt.agent.runner import HeadlessToolRunner
    from watt.agent.runtime import AgentRuntime
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    def forbidden(*args, **kwargs):
        pytest.fail("Headless Git scan attempted a GUI, project-settings, Wwise, or P4 operation")

    for method in ("_resolve_wwise_objects", "_project_settings", "_resolve_p4_for_execution", "_publish"):
        monkeypatch.setattr(P4AssetDiffTool, method, forbidden)
    repo = tmp_path / "work"
    repo.mkdir()
    bank = repo / "声音 Bank.bnk"
    bank.write_bytes(_make_bnk())
    for args in (["init"], ["add", "--", bank.name], [
        "-c", "user.name=WATT", "-c", "user.email=watt@example.test", "commit", "-m", "baseline",
    ]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    if upstream:
        # A local tracking branch exercises upstream selection without a network remote.
        for args in (["branch", "audio-base"], ["branch", "--set-upstream-to=audio-base"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        bank.write_bytes(_make_bnk(media=b"newer"))
        subprocess.run(["git", "-c", "user.name=WATT", "-c", "user.email=watt@example.test",
                        "commit", "-am", "newer"], cwd=repo, check=True, capture_output=True)
    current = _make_bnk(media=b"changed wem")
    bank.write_bytes(current)
    index = repo / ".git" / "index"
    index_before = index.read_bytes(), index.stat().st_mtime_ns
    with closing(AgentRuntime(
        artifact_dir=tmp_path / "reports", permission_policy=PermissionPolicy(allow_vcs=True, yes=True),
    )) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        result = HeadlessToolRunner(runtime).run_tool("p4_asset_diff", {
            "tool_params": {"p4_workspace": str(repo), "vcs": "git", "baseline": baseline},
            "output": {"export_csv": True},
        })
    assert result["success"], result["message"]
    changes = [row for row in result["items"] if row["status_code"] == "changed"]
    assert changes
    assert all(row["asset"] == f"//git/{bank.name}" and row["baseline"] == baseline for row in changes)
    assert any(row["base_value"] != row["local_value"] and row["property_path"] for row in changes)
    assert any("sha256" in row["property_path"].casefold() for row in changes)
    size = next(row for row in changes if row["property_path"].endswith("].Size")
                and row["object_path"].startswith("Media:"))
    assert size["base_value"] == ("5" if upstream and baseline == "have" else "3")
    with Path(result["artifacts"][0]["path"]).open(encoding="utf-8-sig") as exported:
        assert {row["revision"] for row in csv.DictReader(exported)} == {f"Git {expected}"}
    assert bank.read_bytes() == current
    assert (index.read_bytes(), index.stat().st_mtime_ns) == index_before


@pytest.mark.parametrize("baseline,expected", [("head", "HEAD"), ("have", "BASE")])
def test_svn_summary_and_export_match_fetched_baseline(tmp_path, baseline, expected):
    from watt.core.vcs_revision import RevisionClientAdapter, SvnRevisionBackend
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    (tmp_path / ".svn").mkdir()
    (tmp_path / "Test.bnk").write_bytes(_make_bnk(media=b"changed"))

    def svn(cmd, **kwargs):
        if cmd[1] == "status":
            xml = '<status><entry path="Test.bnk"><wc-status item="modified"/></entry></status>'
            return subprocess.CompletedProcess(cmd, 0, xml)
        assert cmd[1] == "cat" and cmd[cmd.index("-r") + 1] == expected
        return subprocess.CompletedProcess(cmd, 0, _make_bnk())

    client = RevisionClientAdapter(SvnRevisionBackend(start=tmp_path, runner=svn), baseline=baseline)
    tool = P4AssetDiffTool()
    tool._resolve_scan_client = lambda *a, **kw: client
    tool._resolve_wwise_objects = lambda *args: ({}, "", "")
    result = tool._scan({"baseline": baseline}, None, interactive=True)
    assert result.success and result.items, result.message
    assert result.headers[2] == tool.t("p4_asset_diff_baseline")
    for row in result.items:
        assert row["revision"] == f"SVN {expected}" and not row["stale"]
        assert tool._row_values(row)[2] == tool._technical_row_values(row)[2] == row["revision"]


def test_p4_cli_preflight_blocks_ui_and_vcs_before_discovery(tmp_path, monkeypatch):
    from watt.agent.errors import AgentError
    from watt.agent.runner import HeadlessToolRunner
    from watt.agent.runtime import AgentRuntime
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    def forbidden(*args, **kwargs):
        pytest.fail("Validation attempted to access external state")

    for method in ("_resolve_scan_client", "_project_settings", "prepare_execution"):
        monkeypatch.setattr(P4AssetDiffTool, method, forbidden)
    with closing(AgentRuntime(artifact_dir=tmp_path / "reports")) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        runner = HeadlessToolRunner(runtime)
        for fields in ({"mode": "locate"}, {"mode": "refresh"}, {"mode": "export"}, {"mode": "unpack"},
                       {"technical": "false"}, {"ue_version": "VER_UE4_18"}, {"p4_port": "host:1666"}):
            with pytest.raises(AgentError) as exc:
                runner.run_tool("p4_asset_diff", {"tool_params": fields})
            assert exc.value.code == "PARAM_ERROR"
        with pytest.raises(AgentError) as exc:
            runner.run_tool("p4_asset_diff", {"tool_params": {"vcs": "git"}})
        assert exc.value.code == "PERMISSION_DENIED"
    assert not (tmp_path / "reports").exists()


def test_cli_p4_uses_working_directory_binding_without_p4v(tmp_path, monkeypatch):
    from watt.tools.p4_asset_diff import tool as module

    tool = module.P4AssetDiffTool()
    fields = {"p4_workspace": str(tmp_path)}
    info = {"serverAddress": "port.example:1666", "clientName": "audio", "clientRoot": str(tmp_path)}
    monkeypatch.setattr(tool, "_detect_p4_connection", lambda *_: pytest.fail("P4V was consulted"))
    monkeypatch.setattr(tool, "_p4_info_from_directory", lambda directory: info if directory == str(tmp_path) else {})
    checks = []

    class Client:
        def where_workspace_root(self, workspace):
            checks.append(workspace)

    def detect(**kw):
        assert (kw["port"], kw["client_name"], kw["workspace_directory"]) == (
            "port.example:1666",
            "audio",
            str(tmp_path),
        )
        return Client(), info

    monkeypatch.setattr(module, "auto_detect_p4_client", detect)
    _, actual = tool._resolve_p4_for_execution(fields, interactive=False)
    assert actual == info and checks == [str(tmp_path)]


@pytest.mark.parametrize("kind", ["git", "svn"])
def test_asset_diff_reports_status_command_failure(kind, tmp_path):
    from watt.core.vcs_revision import GitRevisionBackend, SvnRevisionBackend, VcsUnavailableError

    (tmp_path / f".{kind}").mkdir()
    backend_class = {"git": GitRevisionBackend, "svn": SvnRevisionBackend}[kind]
    backend = backend_class(start=tmp_path, runner=lambda command, **_: subprocess.CompletedProcess(
        command, 1, "", "working copy could not be read",
    ))
    with pytest.raises(VcsUnavailableError, match="working copy could not be read"):
        backend.list_modified()


def test_p4_client_explicit_client_is_applied_to_all_commands(tmp_path):
    calls = []

    class Result:
        returncode = 0
        stderr = ""
        stdout = f"... clientName audio-client\n... clientRoot {tmp_path}\n\n"

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return Result()

    P4Client(
        cwd=str(tmp_path),
        port="p4.example.com:1666",
        client_name="audio-client",
        runner=runner,
    ).info()
    assert calls[0][0][:7] == [
        "p4", "-p", "p4.example.com:1666", "-c", "audio-client", "-ztag", "info"
    ]


def test_p4_client_uses_argument_list_and_never_shell(tmp_path):
    calls = []

    class Result:
        returncode = 0
        stderr = ""
        stdout = f"... clientName client\n... clientRoot {tmp_path}\n\n"

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return Result()

    info = P4Client(cwd=str(tmp_path), runner=runner).info()
    assert info["clientName"] == "client"
    assert calls[0][0][:3] == ["p4", "-ztag", "info"]
    assert calls[0][1]["shell"] is False


def test_structural_hirc_size_stays_technical_in_normal_view(tmp_path):
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    def bank_with_hirc_size(size: int) -> bytes:
        body = struct.pack("<I", 0x12345678) + b"\0" * (size - 4)
        hirc = struct.pack("<I", 1) + bytes([2]) + struct.pack("<I", len(body)) + body
        return _chunk("BKHD", struct.pack("<III", 145, 7, 0)) + _chunk("HIRC", hirc)

    local = tmp_path / "Test.bnk"
    local.write_bytes(bank_with_hirc_size(49))
    rows, _summary = P4AssetDiffAnalyzer(
        FakeBnkP4(local, bank_with_hirc_size(44)),
        semantic_bank_unpacker=FakeSemanticBankUnpacker(fail=True),
        temp_root=tmp_path / "jobs",
    ).scan()
    tool = P4AssetDiffTool()
    tool.t = lambda key, *args: key.format(*args) if args else key
    localized = [tool._localize_row(row) for row in rows]
    assert any(row["property_code"] == "size" and row["technical"] for row in localized)


def test_p4_asset_diff_catalog_has_web_ui():
    from watt.webui.catalog import HIDE_EXECUTE, OPTIONAL_WWISE, list_all_tools, load_tool_html

    html = load_tool_html("p4_asset_diff")
    assert "preview-table" in html
    assert 'data-param="baseline"' in html
    assert 'data-param="vcs"' in html
    assert "asset-diff-workspace" in html
    tools = {item["tool_id"]: item for item in list_all_tools("zh")}
    assert tools["p4_asset_diff"]["has_web_ui"] is True
    assert "p4_asset_diff" in HIDE_EXECUTE
    assert "p4_asset_diff" in OPTIONAL_WWISE
    assert tools["p4_asset_diff"]["prefers_wwise"] is True
    assert tools["p4_asset_diff"]["offline_execute_modes"] == ["export", "unpack"]


def test_p4_asset_diff_capabilities_include_export_files_and_preview():
    from watt.core.capabilities import detect_tool_capabilities

    uses = detect_tool_capabilities("p4_asset_diff")
    assert "export.table" in uses
    assert "files.io" in uses
    assert "ui.preview_table" in uses
    assert "bnk.semantic" in uses
    assert "vcs.revision" in uses


@pytest.mark.parametrize("interactive", [False, True])
def test_partial_package_failure_is_reported_on_both_surfaces(monkeypatch, interactive):
    from unittest.mock import Mock

    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool

    tool = P4AssetDiffTool()
    client = Mock()
    client.opened.return_value = []
    tool._resolve_scan_client = lambda *_args, **_kwargs: client
    tool._resolve_wwise_objects = lambda *_: ({}, "", "")
    tool._publish = Mock()
    monkeypatch.setattr("watt.tools.p4_asset_diff.tool.P4AssetDiffAnalyzer.scan", lambda *_: (
        [], {"packages": 2, "changed_packages": 1, "failed_packages": 1},
    ))
    result = tool._scan({}, None, interactive=interactive)
    assert not result.success and not result.can_fix
    if interactive:
        tool._publish.assert_called_once_with([], result.message)


@pytest.mark.parametrize(
    ("validator", "params", "message"),
    [
        ("validate_bank_revision_pair", {"compare_mode": "revisions", "vcs": "p4"}, "Invalid revision settings"),
        ("validate_p4_workspace_directory", {"p4_workspace": "missing"}, "Invalid P4 workspace"),
        ("validate_p4_port", {}, "Invalid P4 server"),
    ],
)
def test_scan_field_validation_rejects_empty_errors(monkeypatch, validator, params, message):
    from watt.tools.p4_asset_diff import tool as tool_module

    def reject(*_args):
        raise tool_module.P4AssetDiffError("")

    monkeypatch.setattr(tool_module, validator, reject)
    monkeypatch.setattr(tool_module, "existing_workspace_directory", lambda _path: False)
    tool = object.__new__(tool_module.P4AssetDiffTool)
    assert tool._validate_scan_fields(params) == (False, message)
