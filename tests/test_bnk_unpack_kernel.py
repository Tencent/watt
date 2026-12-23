from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from watt.core.bnk_unpack import UnpackError, summarize_bank


def _chunk(tag: str, payload: bytes, endian: str = "<") -> bytes:
    return tag.encode("ascii") + struct.pack(f"{endian}I", len(payload)) + payload


def _make_bnk(*, event_value: int = 10, media: bytes = b"wem") -> bytes:
    hirc_body = struct.pack("<II", 0x12345678, event_value)
    hirc = struct.pack("<I", 1) + bytes([4]) + struct.pack("<I", len(hirc_body)) + hirc_body
    didx = struct.pack("<III", 0x01020304, 0, len(media))
    return b"".join([
        _chunk("BKHD", struct.pack("<III", 145, 7, 0)),
        _chunk("DIDX", didx),
        _chunk("DATA", media),
        _chunk("HIRC", hirc),
    ])


def test_summarize_bank_returns_hirc_and_media(tmp_path):
    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_bnk())
    summary = summarize_bank(bank)
    assert summary["header"]["Version"] == 145
    assert summary["header"]["BankId"] == 7
    assert len(summary["hirc"]) == 1
    assert summary["hirc"][0]["Id"] == 0x12345678
    assert len(summary["media"]) == 1
    assert summary["media"][0]["Id"] == 0x01020304


@pytest.mark.parametrize("version,count", [(172, 4), (176, 3)])
def test_didx_record_size_is_selected_by_bank_version(tmp_path, version, count):
    # Both tables occupy 48 bytes. Include padding between the media payloads.
    index = b"".join(struct.pack("<III", 100 + i, 4 * i, 3) + (bytes(4) if version == 176 else b"")
                     for i in range(count))
    payloads = [bytes([i + 1]) * 3 for i in range(count)]
    bank = tmp_path / "Multi.bnk"
    bank.write_bytes(_chunk("BKHD", struct.pack("<III", version, 7, 0))
                     + _chunk("DIDX", index) + _chunk("DATA", bytes(1).join(payloads)))
    summary = summarize_bank(bank)
    assert summary["header"]["MediaCount"] == count
    assert [(m["Id"], m["Size"], m["DataSha256"]) for m in summary["media"]] == [
        (100 + i, len(payload), hashlib.sha256(payload).hexdigest()) for i, payload in enumerate(payloads)
    ]


@pytest.mark.parametrize("version,index,reason", [
    (172, struct.pack("<IIII", 100, 0, 3, 0), "Invalid DIDX chunk size"),
    (176, struct.pack("<III", 100, 0, 3), "Invalid DIDX chunk size"),
    (176, struct.pack("<IIII", 100, 0, 3, 1), "Unsupported DIDX extension"),
    (176, struct.pack("<IIII", 100, 1, 3, 0), "outside the DATA chunk"),
])
def test_didx_rejects_wrong_layout_or_invalid_bounds(tmp_path, version, index, reason):
    bank = tmp_path / "Invalid.bnk"
    bank.write_bytes(_chunk("BKHD", struct.pack("<III", version, 7, 0))
                     + _chunk("DIDX", index) + _chunk("DATA", b"wem"))
    with pytest.raises(UnpackError, match=reason):
        summarize_bank(bank)


def test_file_drop_kernel_logs_structural_summary(tmp_path, monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from watt.tools.file_drop_detect.tool import FileDropDetectTool

    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_bnk())
    logs = []
    tool = object.__new__(FileDropDetectTool)
    tool._context = None
    tool.log = lambda message, _page=None: logs.append(str(message))
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool._log_bnk_kernel_summary(str(bank), None, xml_bank_info={
        "included_memory": [{"id": "999", "name": "missing.wem"}],
    })
    joined = "\n".join(logs)
    assert "file_drop_detect_bnk_kernel_header" in joined
    assert "file_drop_detect_bnk_kernel_hirc" not in joined
    assert "file_drop_detect_bnk_kernel_media" not in joined
    assert "HIRC:Type4:0x12345678" not in joined
    assert "file_drop_detect_bnk_xml_mismatch" in joined


def test_file_drop_emits_bank_inspect_preview(tmp_path, monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from watt.tools.file_drop_detect.tool import FileDropDetectTool

    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_bnk())
    captured = []
    tool = object.__new__(FileDropDetectTool)
    tool._context = None
    tool.log = lambda message, _page=None: None
    tool.t = lambda key, *args: key.format(*args) if args else key
    tool._inspect_sink = captured.append
    monkeypatch.setattr(
        "watt.core.bnk_unpack.preview_bank",
        lambda _path, is_cancelled=None: {"ok": True, "parser": "native-v1", "path": str(bank)},
    )
    tool._log_bnk_kernel_summary(str(bank), None)
    assert captured == [{"ok": True, "parser": "native-v1", "path": str(bank)}]


def test_preview_bank_falls_back_to_structural(tmp_path, monkeypatch):
    from watt.core.bnk_unpack import UnpackError, preview_bank
    from watt.core.bnk_unpack.preview import NativeBankSemanticBackend

    bank = tmp_path / "Test.bnk"
    bank.write_bytes(_make_bnk())

    def fail(self, source, *, basic=None):
        raise UnpackError("native decoder skipped")

    monkeypatch.setattr(NativeBankSemanticBackend, "unpack", fail)
    preview = preview_bank(bank)
    assert preview["ok"] is True
    assert preview["parser"] == "structural"
    assert preview["hirc_count"] == 1
    assert preview["media_count"] == 1
    kinds = {group["kind"] for group in preview["groups"]}
    assert {"header", "hirc", "media"} <= kinds
    field_names = [
        field["name"].casefold()
        for group in preview["groups"]
        for item in group["items"]
        for field in item["fields"]
    ]
    assert all("sha256" not in name and "hash" not in name for name in field_names)


def test_bnk_unpack_kernel_imports_without_p4_engine():
    import subprocess

    script = (
        "import sys; "
        "sys.path.insert(0, %r); "
        "import watt.core.bnk_unpack, watt.core.bnk_unpack.preview, "
        "watt.core.bnk_unpack.native_semantic, watt.core.bnk_unpack.container, "
        "watt.core.bnk_unpack.diff, watt.core.bnk_unpack.hirc_common, "
        "watt.core.bnk_unpack.hirc_decoders, watt.core.bnk_unpack.chunks, "
        "watt.core.bnk_unpack.plugins, watt.core.bnk_unpack.binary, "
        "watt.core.bnk_unpack.schema, watt.core.bnk_unpack.types; "
        "assert 'watt.core.bnk_unpack.engine' not in sys.modules, list(sys.modules)"
    ) % str(ROOT.parent)
    result = subprocess.run(
        [sys.executable, "-B", "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_native_semantic_unpack_and_preview_use_single_mmap_pass(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from watt.core.bnk_unpack import (
        NativeBankSemanticBackend,
        WwiseBankBackend,
        preview_bank,
    )

    hirc_body = struct.pack("<IBI", 0x12345678, 1, 99)
    hirc = struct.pack("<I", 1) + bytes([4]) + struct.pack("<I", len(hirc_body)) + hirc_body
    bank = tmp_path / "SinglePass.bnk"
    bank.write_bytes(_chunk("BKHD", struct.pack("<III", 145, 7, 0)) + _chunk("HIRC", hirc))

    counts = {"open_mapped": 0, "basic_unpack": 0, "structural_hirc": 0}
    real_open = WwiseBankBackend.open_mapped
    real_unpack = WwiseBankBackend.unpack
    real_build = WwiseBankBackend.build_structural_hirc_item

    @contextmanager
    def counted_open(self, source):
        counts["open_mapped"] += 1
        with real_open(self, source) as mapped:
            yield mapped

    def counted_unpack(self, source):
        counts["basic_unpack"] += 1
        return real_unpack(self, source)

    def counted_build(self, data, bank_version, frame, *, body_sha256=None):
        counts["structural_hirc"] += 1
        return real_build(self, data, bank_version, frame, body_sha256=body_sha256)

    monkeypatch.setattr(WwiseBankBackend, "open_mapped", counted_open)
    monkeypatch.setattr(WwiseBankBackend, "unpack", counted_unpack)
    monkeypatch.setattr(WwiseBankBackend, "build_structural_hirc_item", counted_build)

    unpacked = NativeBankSemanticBackend().unpack(bank)
    assert unpacked["Header"]["ObjectCount"] == 1
    assert counts == {"open_mapped": 1, "basic_unpack": 0, "structural_hirc": 0}

    counts["open_mapped"] = 0
    preview = preview_bank(bank)
    assert preview["ok"] is True
    assert counts == {"open_mapped": 1, "basic_unpack": 0, "structural_hirc": 0}


def test_boundary_version_normalization_for_custom_engine_marker(tmp_path):
    from watt.core.bnk_unpack import (
        NativeBankSemanticBackend,
        WwiseBankBackend,
        decode_envs_chunk,
        decode_hirc_object,
    )

    marked_v125 = 0x8000007D
    # State object in v125 uses u8 count + u8 prop id (1 byte) + f32 value.
    state_body = struct.pack("<IBBf", 0x11223344, 1, 0, -2.5)
    cls_name, oid, props, pos, end = decode_hirc_object(1, marked_v125, state_body)
    assert cls_name == "CAkState"
    assert oid == 0x11223344
    assert pos == end
    assert props["StateInitialValues.pProps.AkPropBundle[0].pID"] == "0 [Volume]"

    # ENVS in v125 has 2x3 curves (6 empty curves = 6 * 4 = 24 bytes).
    envs_exports = decode_envs_chunk(bytes(24), marked_v125)
    assert len(envs_exports) == 6

    # Bank header exposes raw Version while normalizing layout_version for decoding.
    hirc = struct.pack("<I", 1) + bytes([1]) + struct.pack("<I", len(state_body)) + state_body
    bank = tmp_path / "MarkedV125.bnk"
    bank.write_bytes(
        _chunk("BKHD", struct.pack("<IIII", marked_v125, 7, 0, 1))
        + _chunk("HIRC", hirc)
    )
    basic = WwiseBankBackend().unpack(bank)
    assert basic["Header"]["Version"] == marked_v125
    assert basic["Header"]["FeedbackInBank"] is True
    semantic = NativeBankSemanticBackend().unpack(bank)
    state = next(item for item in semantic["Exports"] if item["Kind"] == "HIRC")
    assert state["Properties"]["StateInitialValues.pProps.Volume"] == -2.5
