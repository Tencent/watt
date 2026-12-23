"""P4 media rows retain the snapshot side and never inherit a global ShortID label."""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from watt.agent.permissions import PermissionPolicy
from watt.tools.p4_asset_diff import media, tool as tool_module
from watt.tools.p4_asset_diff.core import P4AssetDiffAnalyzer
from watt.tools.p4_asset_diff.wwise_lookup import find_soundbanks_info, scan_soundbanks_info_media
from .test_bank_evidence import _bank
from . import test_bank_media as bank_media_fixtures
from .test_bank_media import guid, sound
from .test_p4_asset_diff import FakeBnkP4

project = bank_media_fixtures.project


class BankP4(FakeBnkP4):
    def opened(self):
        return [{"depotFile": "//depot/WwiseAudio/Android/Forest_Ambience.bnk",
                 "clientFile": "//workspace/WwiseAudio/Android/Forest_Ambience.bnk", "action": "edit"}]


@pytest.fixture
def p4(project, tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    # 30 was embedded at head. The current manifest calls it streamed.
    data = _bank(base, ((10, 7), (20, 3), (30, 1))).read_bytes()
    return BankP4(Path(project["bank_file"]), data)


def diff(p4):
    rows, summary = P4AssetDiffAnalyzer(p4).scan()
    assert summary["changed_packages"] == 1
    return [r for r in rows if r["object_path"].startswith("Media:")]


@pytest.mark.parametrize("failure", ["", "missing", "project", "nearby"])
def test_relocated_bank_requires_explicit_platform_and_matching_project(project, p4, tmp_path, failure):
    target = tmp_path / "Generated" / "Android" / "SoundbanksInfo.xml"
    target.parent.mkdir(parents=True)
    info = Path(project["soundbanks_info"])
    xml = ET.parse(info)
    if failure == "project":
        xml.find("RootPaths/ProjectRoot").text = str(tmp_path / "OtherProject")
    if failure != "missing":
        xml.write(target)
    if failure != "nearby":
        info.unlink()
    rows = diff(p4)
    tool = tool_module.P4AssetDiffTool()
    root = str(target.parent.parent)
    assert not tool.validate_params({"tool_params": {"soundbanks_root": root}})[0]
    assert tool.validate_params({"tool_params": {"soundbanks_root": root, "wwise_project": project["project_file"]}})[0]
    assert tool._apply_media_names(rows, project["project_file"], root) == ""
    current = [r for r in rows if r["media_side"] == "local"]
    if failure:
        assert all(r["media_status"] == "conflict" and "wwise_name" not in r for r in current)
    else:
        assert all(r["media_manifest"] == str(target) and r["wwise_guid"] for r in current)
        assert {r["media_storage"] for r in current} == {"prefetch", "embedded"}


@pytest.mark.parametrize("interactive", [False, True])
def test_media_diff_uses_shared_manifest_and_wwu_in_gui_and_cli(project, p4, monkeypatch, interactive):
    tool = tool_module.P4AssetDiffTool()
    monkeypatch.setattr(tool, "_merge_connection_fields", lambda *a, **kw: None)
    monkeypatch.setattr(tool, "_resolve_scan_client", lambda *a, **kw: p4)
    monkeypatch.setattr(tool_module, "scan_wwu_objects", lambda *a: pytest.fail("Global ShortID lookup"))
    monkeypatch.setattr(tool, "safe_call_waapi", lambda *a: pytest.fail("Unexpected WAAPI call"))
    context = SimpleNamespace(interactive=interactive, permission_policy=PermissionPolicy(allow_vcs=True, yes=True))
    result = tool.run({"tool_params": {"wwise_project": project["project_file"]}}, context)
    assert result.success, result.message
    by_id = {r["media_id"]: r for r in result.items if "media_id" in r}
    assert by_id.keys() == {10, 20, 30}
    assert by_id[10]["media_evidence"] == "short_id"
    assert by_id[20]["media_evidence"] == "generic"
    assert by_id[20]["media_storage"] == "prefetch"
    assert by_id[20]["media_manifest"] == project["soundbanks_info"]
    assert by_id[20]["wwise_guid"] == guid(1103)
    assert by_id[20]["wwise_name"] == "sound_20.wav"
    assert by_id[20]["local_snapshot_sha256"] == hashlib.sha256(p4.local_file.read_bytes()).hexdigest()
    assert by_id[30]["media_side"] == "baseline"
    assert by_id[30]["media_reason"] == "historical_manifest_unavailable"
    assert "wwise_name" not in by_id[30] and not by_id[30].get("force_technical")
    assert p4.printed == [("//depot/WwiseAudio/Android/Forest_Ambience.bnk", 3)]


def test_project_only_didx_never_claims_storage_or_manifest(project, p4):
    Path(project["soundbanks_info"]).unlink()
    rows = diff(p4)
    assert media.apply_media_names(rows, project["project_file"], lambda: False) == ""
    row = next(r for r in rows if r["media_id"] == 20)
    assert row["media_status"] == "matched" and row["media_manifest"] == ""
    assert row["media_storage"] == "unknown" and row["wwise_resolution_source"] == "bank_wwu"


@pytest.mark.parametrize("kind,reason", [
    ("snapshot", "local_bank_changed"), ("bank", "bank_id_mismatch"),
    ("platform", "platform_mismatch"), ("language", "language_mismatch"),
])
def test_conflicts_never_reuse_a_short_id(p4, project, kind, reason):
    rows = diff(p4)
    for row in rows:
        row.update(wwise_name="wrong.wav", wwise_guid=guid(105))
    if kind == "snapshot":
        stat = p4.local_file.stat()
        data = p4.local_file.read_bytes()
        p4.local_file.write_bytes(data[:-1] + b"y")
        os.utime(p4.local_file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    else:
        info = project["soundbanks_info"]
        doc = ET.parse(info)
        if kind == "bank":
            doc.find("SoundBanks/SoundBank").set("Id", "999")
        elif kind == "language":
            doc.find("SoundBanks/SoundBank").set("Language", "English")
        else:
            doc.getroot().set("Platform", "Android_Low")
        doc.write(info)
    media.apply_media_names(rows, project["project_file"], lambda: False)
    assert all("wwise_name" not in r and "wwise_guid" not in r for r in rows)
    assert {r["media_reason"] for r in rows if r["media_side"] == "local"} == {reason}


def test_multiple_sources_inside_bank_remain_ambiguous(project, p4, tmp_path):
    path = tmp_path / "Actor-Mixer Hierarchy" / "Actors.wwu"
    doc = ET.parse(path)
    sound(doc.find(".//ActorMixer/ChildrenList"), 106, 10, 10)
    doc.write(path)
    rows = diff(p4)
    media.apply_media_names(rows, project["project_file"], lambda: False)
    row = next(r for r in rows if r["media_id"] == 10)
    assert row["media_status"] == "ambiguous" and "wwise_name" not in row


def test_duplicate_didx_and_tier_mismatch_do_not_receive_names(project, p4, tmp_path):
    _bank(tmp_path, ((10, 8), (10, 9), (20, 4)))
    rows = diff(p4)
    for row in rows:
        row["asset"] = "//depot/WwiseAudio/Android_Low/Forest_Ambience.bnk"
    media.apply_media_names(rows, project["project_file"], lambda: False)
    assert all("wwise_name" not in row for row in rows)
    assert {r["media_reason"] for r in rows if r["media_id"] == 10} == {"duplicate_didx_id"}
    assert {r["media_reason"] for r in rows if r["media_id"] == 20} == {"platform_mismatch"}


def test_unverified_project_retains_manifest_label_without_wwu_identity(project, p4, tmp_path):
    info = project["soundbanks_info"]
    doc = ET.parse(info)
    doc.find("RootPaths/ProjectRoot").text = str(tmp_path / "different-project")
    doc.write(info)
    rows = diff(p4)
    assert media.apply_media_names(rows, project["project_file"], lambda: False)
    row = next(r for r in rows if r["media_id"] == 20)
    assert row["wwise_name"] == "sound_20.wav" and row["wwise_resolution_source"] == "soundbanks_info"
    assert row["media_wwu_reason"] and not row["wwise_guid"]


def test_banks_sharing_one_manifest_and_media_id_use_independent_names(project, p4, monkeypatch):
    info = project["soundbanks_info"]
    other = p4.local_file.with_name("Other.bnk")
    other.write_bytes(p4.local_file.read_bytes())
    doc = ET.parse(info)
    bank = ET.SubElement(doc.find("SoundBanks"), "SoundBank", Id="42", Language="SFX")
    ET.SubElement(bank, "ShortName").text = "Other"
    file = ET.SubElement(ET.SubElement(bank, "IncludedMemoryFiles"), "File", Id="10", Language="SFX")
    ET.SubElement(file, "ShortName").text = "elsewhere.wav"
    doc.write(info)
    calls = []
    real = media.load_manifest

    def load(path, cancelled):
        calls.append(path)
        return real(path, cancelled)

    monkeypatch.setattr(media, "load_manifest", load)
    rows = [{"object_path": "Media:0x0000000A", "local_file": str(path)} for path in (p4.local_file, other)]
    media.apply_media_names(rows, "", lambda: False)
    assert [r["wwise_name"] for r in rows] == ["sound_10.wav", "elsewhere.wav"]
    assert calls == [info]


def test_legacy_xml_cannot_leak_across_platform_root_even_without_platform_attribute(tmp_path):
    parent = tmp_path / "Android"
    tier = parent / "Android_High"
    bank = tier / "UI" / "Game.bnk"
    bank.parent.mkdir(parents=True)
    bank.write_bytes(b"BKHD")
    info = parent / "SoundbanksInfo.xml"
    info.write_text("""<SoundBanksInfo><SoundBanks><SoundBank><ShortName>Game</ShortName>
        <IncludedMemoryFiles><File Id="11" Name="base.wav"/></IncludedMemoryFiles>
        </SoundBank></SoundBanks></SoundBanksInfo>""", encoding="utf-8")
    assert not find_soundbanks_info(bank)
    conflicts = set()
    assert not scan_soundbanks_info_media(str(info), [11], bank, ambiguous_ids=conflicts)
    assert conflicts == {11}
    current = {"asset": "//depot/Android_High/UI/Game.bnk", "local_file": str(bank),
               "object_path": "Media:0x0000000B", "change_type": "added"}
    historical = dict(current, change_type="removed", wwise_name="stale.wav")
    assert not media.apply_media_names([current, historical], "", lambda: False)
    assert current["media_status"] == "unresolved" and "wwise_name" not in current
    assert historical["media_side"] == "baseline" and "wwise_name" not in historical

    local = tier / info.name
    local.write_text(info.read_text(encoding="utf-8").replace("base.wav", "high.wav"), encoding="utf-8")
    assert find_soundbanks_info(bank) == str(local)
    assert not media.apply_media_names([current, historical], "", lambda: False)
    assert current["wwise_name"] == "high.wav" and current["media_platform"] == "Android_High"
    assert "wwise_name" not in historical


def test_depot_platform_next_to_depot_root_still_protects_against_local_tier_mismatch(tmp_path):
    local = tmp_path / "Android" / "Game.bnk"
    local.parent.mkdir()
    local.write_bytes(b"BKHD")
    row = {"asset": "//depot/Android_High/Game.bnk", "local_file": str(local),
           "object_path": "Media:0x0000000B", "change_type": "added", "wwise_name": "stale.wav"}
    assert not media.apply_media_names([row], "", lambda: False)
    assert row["media_status"] == "conflict" and row["media_reason"] == "depot_local_platform_mismatch"
    assert "wwise_name" not in row


@pytest.mark.parametrize("case", [
    "owner_matches", "different_owner", "manifest_only", "unknown_storage", "prefetch", "historical",
    "unresolved", "duplicate_owner", "same_name_only", "ambiguous_legacy",
])
def test_streaming_changes_do_not_hide_an_unrelated_same_named_wem(case):
    asset = "//depot/Android/Game.bnk"
    sound = dict(asset=asset, object_path="Bank:CAkSound:0x11111111", property_path="Properties.StreamType",
                 change_type="changed", base_value="2", local_value="0", wwise_name="Wind", wwise_guid=guid(110))
    size = dict(sound, property_path="Properties.uInMemoryMediaSize", base_value="42", local_value="420")
    wem = dict(asset=asset, object_path="Media:0x0000000B", property_path="Exports[Media:0x0000000B]",
               change_type="added", wwise_name="Wind.wav", media_owner_guid=guid(110).lower(),
               media_status="matched", media_side="local", media_storage="embedded")
    rows = [sound, size, wem]
    if case == "different_owner":
        wem["media_owner_guid"] = guid(111)
    elif case == "manifest_only":
        wem.pop("media_owner_guid")
        wem["wwise_resolution_source"] = "soundbanks_info"
    elif case in ("unknown_storage", "prefetch"):
        wem["media_storage"] = "unknown" if case == "unknown_storage" else "prefetch"
    elif case == "historical":
        wem["media_side"] = "target"
    elif case == "unresolved":
        wem["media_status"] = "unresolved"
    elif case in ("same_name_only", "ambiguous_legacy"):
        for key in ("media_owner_guid", "media_status", "media_side", "media_storage"):
            wem.pop(key)
        sound.pop("wwise_guid")
        if case == "same_name_only":
            rows.remove(size)
    if case in ("duplicate_owner", "ambiguous_legacy"):
        rows.append(dict(sound, object_path="Bank:CAkSound:0x22222222"))
    tool_module._annotate_semantic_bnk_changes(rows)
    assert sound["semantic_kind"] == "streaming_disabled"
    if case == "owner_matches":
        assert wem["semantic_kind"] == "embedded_media_moved_to_embedded" and wem["force_technical"]
    else:
        assert "semantic_kind" not in wem and "force_technical" not in wem
