"""A malformed Bank must not become a successful preview or an unchanged diff."""
import struct
from types import SimpleNamespace

import pytest

from watt.core.bnk_unpack import (
    NativeBankSemanticBackend,
    UnpackError,
    WwiseBankBackend,
    preview_bank,
    summarize_bank,
)
from watt.core.bnk_unpack.engine import P4AssetDiffAnalyzer, P4AssetDiffError
from watt.tools.file_drop_detect.tool import FileDropDetectTool
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
from .test_p4_asset_diff import FakeP4, _chunk
from .test_p4_asset_diff_revisions import FILE, Revisions


HEADER = _chunk("BKHD", struct.pack("<II", 145, 7))
INVALID_HEADERS = [
    pytest.param(_chunk("DATA", b""), id="missing"),
    pytest.param(_chunk("BKHD", b""), id="empty"),
    pytest.param(_chunk("BKHD", struct.pack("<I", 145)), id="no-bank-id"),
    pytest.param(_chunk("BKHD", struct.pack("<II", 145, 0)), id="zero-id"),
    pytest.param(_chunk("BKHD", struct.pack("<II", 0, 7)), id="zero-version"),
    pytest.param(_chunk("BKHD", struct.pack("<II", 0x80000000, 7)), id="marker-only"),
    pytest.param(HEADER + HEADER, id="duplicate"),
]


@pytest.mark.parametrize("payload", INVALID_HEADERS)
def test_invalid_identity_rejected_across_preview_surfaces(tmp_path, payload):
    bank = tmp_path / "Scene.bnk"
    bank.write_bytes(payload)
    for read in (summarize_bank, preview_bank, NativeBankSemanticBackend().unpack):
        with pytest.raises(UnpackError, match="BKHD"):
            read(bank)
    tool = FileDropDetectTool()
    single = tool.run({"tool_params": {"file_path": str(bank)}}, None)
    assert not single.success and not single.items
    batch = tool.run({"tool_params": {"mode": "bank_preview", "file_paths": [str(bank)]}}, None)
    assert not batch.success and batch.plan["coverage"][0]["status"] == "invalid_header"
    panel = P4AssetDiffTool()._unpack_bank_preview({"bnk_path": str(bank)})
    assert not panel.success


@pytest.mark.parametrize("payload", INVALID_HEADERS)
@pytest.mark.parametrize("side", ["base", "target", "both"])
def test_invalid_identity_rejected_in_workspace_and_history(tmp_path, payload, side):
    base = HEADER if side == "target" else payload
    target = HEADER if side == "base" else payload
    bank = tmp_path / "Scene.bnk"
    bank.write_bytes(target)
    rows, summary = P4AssetDiffAnalyzer(FakeP4(bank, base_data=base), temp_root=tmp_path).scan()
    assert summary["failed_packages"] == 1
    assert rows[0]["status_code"] == "error" and "BKHD" in rows[0]["detail"]
    client = Revisions()
    client.data = {7: base, 8: target}
    with pytest.raises(P4AssetDiffError, match="BKHD") as error:
        P4AssetDiffAnalyzer(client, temp_root=tmp_path).scan_revision_pair(FILE, 7, 8)
    assert ("#8" if side == "target" else "#7") in str(error.value)


def test_external_metadata_cannot_mask_an_invalid_bank(tmp_path, monkeypatch):
    bank = tmp_path / "Scene.bnk"
    bank.write_bytes(_chunk("BKHD", b""))
    tool = FileDropDetectTool()
    monkeypatch.setattr(tool, "_query_bnk_via_waapi", lambda *args: {"id": "live"})
    monkeypatch.setattr(tool, "show_info_bar", lambda *args: None)
    request = {"tool_params": {"file_path": str(bank)}}
    assert not tool.run(request, SimpleNamespace(interactive=True, page=None)).success
    xml = tmp_path / "SoundbanksInfo.xml"
    xml.write_text('<SoundBanksInfo><SoundBanks><SoundBank Id="7" Name="Scene"/></SoundBanks></SoundBanksInfo>')
    request["tool_params"]["soundbanks_info"] = str(xml)
    assert not tool.run(request, None).success


def test_supplied_structural_summary_cannot_bypass_current_header(tmp_path):
    bank = tmp_path / "Scene.bnk"
    bank.write_bytes(HEADER)
    basic = WwiseBankBackend().unpack(bank)
    bank.write_bytes(_chunk("BKHD", b""))
    with pytest.raises(UnpackError, match="BKHD"):
        NativeBankSemanticBackend().unpack(bank, basic=basic)


def test_header_and_media_are_read_from_the_current_snapshot(tmp_path):
    bank = tmp_path / "Scene.bnk"
    bank.write_bytes(HEADER + _chunk("DIDX", struct.pack("<III", 42, 0, 1)) + _chunk("DATA", b"a"))
    old = WwiseBankBackend().unpack(bank)
    # Same path, regenerated under a new ID. DATA without DIDX is opaque.
    bank.write_bytes(_chunk("BKHD", struct.pack("<II", 145, 9)) + _chunk("DATA", b"b"))
    current = NativeBankSemanticBackend().unpack(bank)
    assert current["Header"]["MediaCount"] == summarize_bank(bank)["header"]["MediaCount"] == 0
    assert current["Header"]["BankId"] == 9
    assert current["Exports"][0]["Kind"] == "Chunk"
    assert NativeBankSemanticBackend().unpack(bank, basic=old) == current
