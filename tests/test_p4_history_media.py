"""Compare archive snapshots with one pinned manifest per changed Bank side."""
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.core.bnk_unpack import engine
from watt.tools.p4_asset_diff import tool as module
from watt.tools.p4_asset_diff.history_media import bind_historical_media
from .test_bank_evidence import _bank, _manifest


BANK = "//depot/Mod/Android/Forest_Ambience.bnk"
XML = "//depot/Generated/Android/SoundbanksInfo.xml"
PARAMS = dict(compare_mode="revisions", vcs="p4", depot_file=BANK, manifest_depot_file=XML,
              base_rev=7, target_rev=9)


class Archive:
    def __init__(self, folder):
        old = _manifest(folder).read_bytes()
        self.manifests = {101: old, 150: old.replace(b"sound_10", b"new_wind")}
        self.banks = {7: _bank(folder).read_bytes(), 9: _bank(folder, [(10, 6), (20, 4)]).read_bytes()}
        self.changes = {7: 101, 9: 150}
        self.calls = []

    def print_to(self, path, rev, destination):
        assert path == BANK and destination.exists()
        self.calls.append(("bank", rev))
        destination.write_bytes(self.banks[rev])

    def bank_revision_change(self, path, rev):
        assert path == BANK
        self.calls.append(("files", rev))
        if rev not in self.changes:
            raise engine.P4CommandError("Missing metadata")
        return self.changes[rev]

    def print_manifest_to(self, path, change, destination):
        assert path == XML and destination.exists()
        self.calls.append(("xml", change))
        if change not in self.manifests:
            raise engine.P4CommandError("Missing XML")
        destination.write_bytes(self.manifests[change])


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path)


def _run(archive, monkeypatch, *, interactive=False, **edits):
    tool = module.P4AssetDiffTool()
    tool.t = lambda key, *args: " ".join([key, *map(str, args)])
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *a, **kw: archive)
    for name in ("_apply_media_names", "_resolve_wwise_objects", "_merge_connection_fields"):
        monkeypatch.setattr(tool, name, Mock(side_effect=AssertionError("Used current project")))
    context = SimpleNamespace(interactive=interactive, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    result = tool.run({"tool_params": {**PARAMS, **edits}}, context)
    assert result.success, result.message
    return tool, result


@pytest.mark.parametrize("reverse", [False, True])
def test_maps_each_side_by_its_own_pinned_change(archive, monkeypatch, reverse):
    lo, hi = (9, 7) if reverse else (7, 9)
    _, result = _run(archive, monkeypatch, base_rev=lo, target_rev=hi)
    assert archive.calls == [("bank", lo), ("bank", hi), ("files", lo), ("xml", archive.changes[lo]),
                             ("files", hi), ("xml", archive.changes[hi])]
    rows = [r for r in result.items if r.get("media_id") == 10]
    assert rows
    for row in rows:
        assert row["media_side"] == "both" and row["media_status"] == "matched"
        assert not row.get("wwise_guid") and not row.get("wwise_name")
        cli = dict(zip(result.headers, result.row_func(row)))
        assert cli["media_evidence"] == "soundbanks_info_at_bank_change"
        for side, rev in (("base", lo), ("target", hi)):
            name = "sound_10.wav" if rev == 7 else "new_wind.wav"
            assert cli[side + "_media_name"] == name
            assert cli[side + "_media_storage"] == "embedded"
            assert cli[side + "_media_manifest"] == f"{XML}@{archive.changes[rev]}"
            assert f"#{rev} ‘{name}’" in row["normal_summary_display"]


def test_no_mapping_without_xml_and_no_xml_fetch_without_changed_media(archive, monkeypatch):
    _, result = _run(archive, monkeypatch, manifest_depot_file="")
    assert any(row.get("media_reason") == "historical_manifest_unavailable" for row in result.items)
    archive.banks[9] = archive.banks[7]
    _, unchanged = _run(archive, monkeypatch)
    assert unchanged.items[0]["status_code"] == "unchanged"
    assert archive.calls == [("bank", 7), ("bank", 9)] * 2


def test_removed_and_added_ids_are_labelled_only_on_their_own_side(archive, monkeypatch, tmp_path):
    archive.banks[9] = _bank(tmp_path, [(40, 6), (20, 4)]).read_bytes()
    archive.manifests[150] = archive.manifests[150].replace(b'Id="10"', b'Id="40"')
    _, result = _run(archive, monkeypatch)
    removed, added = (next(r for r in result.items if r.get("media_id") == key) for key in (10, 40))
    assert removed["media_side"] == "baseline" and removed["base_media_name"] == "sound_10.wav"
    assert "target_media_name" not in removed and removed["media_status"] == "matched"
    assert added["media_side"] == "target" and added["target_media_name"] == "new_wind.wav"
    assert "base_media_name" not in added and added["media_status"] == "matched"


@pytest.mark.parametrize("replace", [
    (b'Platform="Android"', b'Platform="Android_High"'), (b'SoundbankVersion="125"', b''),
    (b'SoundbankVersion="125"', b'SoundbankVersion="122"'), (b'Id="2084169529"', b'Id="1"'),
    (b'Language="SFX"', b'Language="French"'), (b"Forest_Ambience.bnk", b"Other.bnk"),
    (b"Forest_Ambience.bnk", b"Android_Low/Forest_Ambience.bnk"),
    (b'<StreamedFiles><File Id="20"', b'<StreamedFiles><File Id="25"'),
    (b'Id="20"', b'Id="30"'), (b'<PrefetchSize>4', b'<PrefetchSize>3'),
    (b'Id="10"', b'Id="20"'), (b"<SoundBanksInfo ", b"<SoundBanksInfo xmlns='other' "),
    (b'<StreamedFiles>', b'<StreamedFiles><Unknown><File Id="1"/></Unknown>'),
])
def test_manifest_must_agree_with_bank_and_entire_didx(archive, monkeypatch, replace):
    assert replace[0] in archive.manifests[101]
    archive.manifests[101] = archive.manifests[101].replace(*replace)
    _, result = _run(archive, monkeypatch)
    row = next(r for r in result.items if r.get("media_id") == 10)
    assert row["media_status"] == "partial" and row["base_media_status"] == "conflict"
    assert row["base_media_reason"] and not row.get("base_media_name")
    assert row["target_media_name"] == "new_wind.wav" and row["target_media_status"] == "matched"


@pytest.mark.parametrize("which", ["change", "file", "invalid", "both", "duplicate_didx"])
def test_missing_or_invalid_snapshots_keep_raw_differences(archive, monkeypatch, tmp_path, which):
    if which == "change":
        del archive.changes[7]
    elif which == "file":
        del archive.manifests[101]
    elif which == "invalid":
        archive.manifests[101] = b"<!DOCTYPE SoundBanksInfo><SoundBanksInfo/>"
    elif which == "duplicate_didx":
        archive.banks[7] = _bank(tmp_path, [(10, 8), (20, 4), (10, 2)]).read_bytes()
    else:
        archive.manifests.clear()
    _, result = _run(archive, monkeypatch)
    row = next(r for r in result.items if r.get("media_id") == 10 and r["property_path"].endswith("Size"))
    assert row["base_value"] == "8" and row["target_value"] == "6"
    assert row["media_status"] == ("unresolved" if which == "both" else "partial")
    assert not row.get("base_media_name") and row["base_media_reason"]
    assert "#7" in row["status_text"]
    assert bool(row.get("target_media_name")) == (which != "both")


@pytest.mark.parametrize("bad", [
    dict(manifest_depot_file="D:/Android/SoundbanksInfo.xml"),
    dict(manifest_depot_file="//other/Android/SoundbanksInfo.xml"),
    dict(manifest_depot_file=XML + "@9"), dict(manifest_depot_file="//depot/Android/*.xml"),
    dict(manifest_depot_file="//depot/Android_High/SoundbanksInfo.xml"),
    dict(manifest_depot_file="//depot/Android/Other/SoundbanksInfo.xml"),
    dict(depot_file="//depot/Unknown/Scene.bnk"), dict(depot_file="//depot/Android_Low/Scene.bnk"),
    dict(manifest_depot_file="//depot/../Android/SoundbanksInfo.xml"),
    dict(manifest_depot_file="//depot/.../Android/SoundbanksInfo.xml"),
])
def test_metadata_paths_must_be_same_depot_and_known_tier(bad):
    tool = module.P4AssetDiffTool()
    assert not tool.validate_params({"tool_params": {**PARAMS, **bad}})[0]
    assert not tool.validate_params({"tool_params": dict(vcs="p4", manifest_depot_file=XML)})[0]


def test_manifest_changes_also_invalidate_interactive_exports(archive, monkeypatch):
    tool, result = _run(archive, monkeypatch, interactive=True)
    assert XML + "@101" in next(r for r in result.items if r.get("media_id"))["status_text"]
    tool.show_csv_export_dialog = Mock()
    export = dict(PARAMS, mode="export")
    assert tool._export_csv(export).success
    assert not tool._export_csv(dict(export, manifest_depot_file="")).success
    assert tool.show_csv_export_dialog.call_count == 1


def test_cancelled_manifest_fetch_propagates_and_guarded_files_are_cleaned(archive, tmp_path):
    client = engine.P4AssetDiffAnalyzer(archive, temp_root=tmp_path / "job")

    def cancel():
        return ("xml", 101) in archive.calls

    with pytest.raises(engine.ScanCancelled):
        client.scan_revision_pair(BANK, 7, 9, annotate_media=bind_historical_media(PARAMS, archive, cancel))
    assert not list((tmp_path / "job").iterdir()) and ("xml", 150) not in archive.calls


def test_p4_client_queries_bank_revision_and_prints_manifest_at_that_change(tmp_path, monkeypatch):
    def runner(cmd, **kwargs):
        assert cmd[:2] == ["p4", "-ztag"]
        if cmd[2] == "files":
            assert cmd[3:] == [BANK + "#9"]
            return subprocess.CompletedProcess(
                cmd, 0, f"... depotFile {BANK}\n... rev 9\n... change 150\n... action edit\n", ""
            )
        assert cmd[2:] == ["sizes", XML + "@150"]
        return subprocess.CompletedProcess(cmd, 0, f"... depotFile {XML}\n... rev 5\n... fileSize 32\n", "")

    client = engine.P4Client()
    monkeypatch.setattr(engine, "_run_cancellable_process", runner)
    assert client.bank_revision_change(BANK, 9) == 150
    target = tmp_path / "target.xml"
    target.touch()

    def print_file(cmd, **kwargs):
        assert cmd == ["p4", "print", "-q", XML + "@150"] and not kwargs["shell"]
        kwargs["stdout"].write(b"<SoundBanksInfo/>")
        return SimpleNamespace(returncode=0, communicate=lambda timeout: (None, b""))

    monkeypatch.setattr(engine.subprocess, "Popen", print_file)
    client.print_manifest_to(XML, 150, target)
    assert target.read_bytes() == b"<SoundBanksInfo/>"


@pytest.mark.parametrize("record", [
    {}, {"depotFile": XML, "fileSize": "0"}, {"depotFile": XML, "fileSize": "134217729"},
    {"depotFile": BANK, "fileSize": "123"},
])
def test_size_or_identity_conflict_blocks_print(record, tmp_path):
    client = engine.P4Client()
    client.records = Mock(return_value=[record])
    client._print_spec_to = Mock()
    with pytest.raises(engine.P4CommandError):
        client.print_manifest_to(XML, 101, tmp_path / "test.xml")
    client._print_spec_to.assert_not_called()


@pytest.mark.parametrize("bad", [dict(rev="1"), dict(depotFile=XML), dict(change="0"), dict(action="delete")])
def test_wrong_revision_metadata_never_selects_a_manifest(bad):
    client = engine.P4Client()
    metadata = dict(depotFile=BANK, rev="7", change="123", action="edit")
    client.records = Mock(return_value=[{**metadata, **bad}])
    with pytest.raises(engine.P4CommandError):
        client.bank_revision_change(BANK, 7)


def test_cancel_after_manifest_size_validation_stops_before_print(tmp_path):
    client = engine.P4Client(is_cancelled=Mock(side_effect=[False, True]))
    client.records = Mock(return_value=[dict(depotFile=XML, fileSize="22")])
    client._print_spec_to = Mock()
    with pytest.raises(engine.ScanCancelled):
        client.print_manifest_to(XML, 101, tmp_path / "test.xml")
    client._print_spec_to.assert_not_called()


def test_actual_print_size_also_has_a_limit(tmp_path, monkeypatch):
    client = engine.P4Client()
    client.records = Mock(return_value=[dict(depotFile=XML, fileSize="1")])
    target = tmp_path / "test.xml"
    target.touch()

    def unexpected_large_output(_cmd, **kwargs):
        def communicate(timeout):
            kwargs["stdout"].write(b"oversized output")
            return None, b""
        return SimpleNamespace(communicate=communicate, returncode=0)

    monkeypatch.setattr(engine.subprocess, "Popen", unexpected_large_output)
    monkeypatch.setattr(engine, "MAX_BANK_MANIFEST_BYTES", 8)
    with pytest.raises(engine.P4CommandError, match="size limit"):
        client.print_manifest_to(XML, 101, target)
