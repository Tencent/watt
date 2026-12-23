"""Local, paged SoundBank details use the exact same preview as the GUI."""
import struct
from contextlib import closing

import pytest

from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.core import bnk_unpack
from watt.core.bnk_unpack import ScanCancelled, UnpackError
from watt.core.bnk_unpack.preview import _tree_from_unpacked
from watt.tools.file_drop_detect.tool import FileDropDetectTool


def _chunk(name, data):
    return struct.pack("<4sI", name, len(data)) + data


def _bank(path, bank_id):
    event = struct.pack("<II", 12345, 1)
    data = (
        _chunk(b"BKHD", struct.pack("<III", 145, bank_id, 0))
        + _chunk(b"DIDX", struct.pack("<III", 67890, 0, 3))
        + _chunk(b"DATA", b"wem")
        + _chunk(b"HIRC", struct.pack("<IBI", 1, 4, len(event)) + event)
    )
    path.write_bytes(data)
    return path


def _params(paths, **options):
    return {"tool_params": {"mode": "bank_preview", "file_paths": [str(p) for p in paths], **options}}


def _use_structural(*args, **kwargs):
    raise UnpackError("No semantic dump for this fixture.")


def test_preview_links_only_unique_references_of_the_expected_type(tmp_path):
    records = [
        {"Kind": "HIRC", "Id": 42, "Class": "CAkActionPlay"},
        {"Kind": "HIRC", "Id": 43, "Class": "CAkEvent", "Properties": {
            "EventInitialValues.ulActionListSize": 42,
            "EventInitialValues.actions.Action[0].ulActionID": 42,
        }},
        {"Kind": "HIRC", "Id": 44, "Class": "CAkSound", "Properties": {
            "AkBankSourceData.sourceID": 42,
            "RTPC[0].RTPCID": 42, "RTPC[0].rtpcType": "0 | 0x00 [GameParameter]",
            "RTPC[1].RTPCID": 42, "RTPC[1].rtpcType": "4 | 0x04 [Modulator]",
            "uAttenuationID": 42,
        }},
        {"Kind": "Media", "Id": 42},
        {"Kind": "STMG", "Id": 42, "Class": "SwitchGroup", "Properties": {"SwitchGroupID": 42}},
        {"Kind": "STMG", "Id": 42, "Class": "GameParameter", "Properties": {"RTPC_ID": 42}},
    ]

    def links():
        tree = _tree_from_unpacked(tmp_path / "Test.bnk", {"Exports": records}, "native-v2")
        return {field["name"]: field["target_id"] for group in tree["groups"]
                for item in group["items"] for field in item["fields"] if "target_id" in field}

    assert links() == {
        "EventInitialValues.actions.Action[0].ulActionID": "hirc-0",
        "AkBankSourceData.sourceID": "media-0",
        "RTPC[0].RTPCID": "stmg-1",
    }
    records.append({"Kind": "HIRC", "Id": 42, "Class": "CAkActionStop"})
    assert "EventInitialValues.actions.Action[0].ulActionID" not in links()

    # Modulator RTPC and StateChunk state references resolve only to matching classes.
    records.extend([
        {"Kind": "HIRC", "Id": 42, "Class": "CAkEnvelopeModulator"},
        {"Kind": "HIRC", "Id": 99, "Class": "CAkState"},
    ])
    records[2]["Properties"]["StateChunk.stateGroups[0].states[0].ulStateID"] = 99
    linked = links()
    assert linked["RTPC[1].RTPCID"] == "hirc-4"
    assert linked["StateChunk.stateGroups[0].states[0].ulStateID"] == "hirc-5"


def test_preview_pages_preserve_identifiers_and_duplicate_inputs(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Local inspection called WAAPI, P4 or a GUI action.")

    for method in ("_inspect_dropped_bank", "_build_p4_local_mapping", "safe_call_waapi", "show_info_bar"):
        monkeypatch.setattr(FileDropDetectTool, method, forbidden)
    monkeypatch.setattr(bnk_unpack.NativeBankSemanticBackend, "unpack", _use_structural)
    first = _bank(tmp_path / "A.bnk", 7)
    second = _bank(tmp_path / "B.bnk", 7)
    paths = [first, first, second]
    source = first.read_bytes()
    with closing(AgentRuntime(artifact_dir=tmp_path / "artifacts")) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        runner = HeadlessToolRunner(runtime)
        action = "file_drop_detect"
        page = runner.run_tool(action, _params(paths, preview_limit=4))
        assert page["success"] and page["dry_run"] and page["plan"]["read_only"]
        plan = page["plan"]
        assert plan["summary"] == {"inputs": 3, "unique_paths": 2, "failed": 0}
        assert plan["total_rows"] == 6 and plan["next_offset"] == 4 and plan["truncated"]
        assert [row["detail_input_index"] for row in plan["coverage"]] == [0, 0, 2]
        assert [row["row_offset"] for row in plan["coverage"]] == [0, 0, 3]
        assert all(row["parser"] == "structural" for row in plan["coverage"])
        assert all(row["header"]["BankId"] == 7 for row in plan["coverage"])
        last = runner.run_tool(action, _params(paths, preview_offset=plan["next_offset"]))
    assert last["plan"]["next_offset"] is None
    rows = page["items"] + last["items"]
    assert [r["kind"] for r in rows] == ["header", "hirc", "media"] * 2
    assert [r["input_index"] for r in rows] == [0, 0, 0, 2, 2, 2]
    assert [r["row_index"] for r in rows] == list(range(6))
    assert rows[1]["object_id"] == 12345 and rows[2]["object_id"] == 67890
    assert all(row["fields"] for row in rows)
    assert first.read_bytes() == source


def test_preview_reports_errors_alongside_success_and_rejects_ambiguous_header(tmp_path, monkeypatch):
    monkeypatch.setattr(bnk_unpack.NativeBankSemanticBackend, "unpack", _use_structural)
    good = _bank(tmp_path / "ok.bnk", 7)
    ambiguous = _bank(tmp_path / "two.bnk", 7)
    ambiguous.write_bytes(ambiguous.read_bytes() + _chunk(b"BKHD", struct.pack("<III", 144, 9, 0)))
    bad = tmp_path / "bad.bnk"
    bad.write_bytes(b"invalid")
    result = FileDropDetectTool().run(_params([bad, good, tmp_path / "absent.bnk", ambiguous]), None)
    assert not result.success
    assert result.plan["summary"]["failed"] == 3
    assert [item["status"] for item in result.plan["coverage"]] == [
        "unpack_failed", "ok", "not_found", "invalid_header",
    ]
    assert len(result.items) == 3 and all(i["input_index"] == 1 for i in result.items)


def test_preview_exposes_per_field_truncation_and_rejects_stale_source(tmp_path, monkeypatch):
    bank = _bank(tmp_path / "test.bnk", 22)
    called = []

    def preview(path, **_):
        called.append(path)
        tree = _tree_from_unpacked(path, {
            "Header": {"Version": 145, "BankId": 22},
            "Exports": [{"Kind": "HIRC", "Id": 42, "Class": "Event", "Properties": {"large": "A" * 401}}],
        }, "native-v1")
        if len(called) > 1:
            path.write_bytes(b"changed")
        return tree

    monkeypatch.setattr(bnk_unpack, "preview_bank", preview)
    result = FileDropDetectTool().run(_params([bank, bank]), None)
    assert result.success and result.plan["fields_truncated"] and len(called) == 1
    assert result.items[1]["object_type"] == "Event"
    assert result.items[1]["fields"][0]["truncated"]
    changed = FileDropDetectTool().run(_params([bank]), None)
    assert not changed.success and changed.plan["coverage"][0]["status"] == "changed"
    assert not changed.items


def test_preview_propagates_cancellation(tmp_path, monkeypatch):
    def cancel(*args, **kwargs):
        raise ScanCancelled("cancel")

    monkeypatch.setattr(bnk_unpack, "preview_bank", cancel)
    result = FileDropDetectTool().run(_params([_bank(tmp_path / "a.bnk", 1)]), None)
    assert not result.success and not result.items


@pytest.mark.parametrize("bad", [
    {"file_paths": []}, {"file_paths": ["a.bnk"] * 65}, {"file_paths": ["11.wem"]},
    {"file_paths": ["//depot/Audio/f.bnk"]}, {"file_paths": [r"\\server\dir\a.bnk"]},
    {"file_paths": ["https://a.bnk"]}, {"file_paths": ["bad\0.bnk"]},
    {"file_paths": ["*.bnk"]}, {"file_paths": ["a.bnk:alt.bnk"]},
    {"preview_offset": -1}, {"preview_limit": True}, {"preview_limit": 0}, {"preview_limit": 5001},
    {"platform": "Android"}, {"file_path": "a.bnk"}, {"soundbanks_info": "manifest.xml"},
    {"mode": "batch", "preview_offset": 1, "file_paths": ["a.wem"]},
    {"depot_paths": ["//depot/a.bnk"]}, {"delete": True},
])
def test_preview_rejects_unsafe_or_mixed_options(bad):
    request = _params(["a.bnk"], **bad)
    tool = FileDropDetectTool()
    assert not tool.validate_params(request)[0]
    assert not tool.run(request, None).success
