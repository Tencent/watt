# -*- coding: utf-8 -*-
"""CLI contract tests for scan_unreferenced (no live Wwise)."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from watt.agent.artifacts import ArtifactManager
from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.scan_unreferenced.tool import ScanUnreferencedTool
from watt.tools.threading import ToolExecutionError


def _project_tree(tmp_path: Path):
    project = tmp_path / "Game.wproj"
    project.write_text(
        '<WwiseDocument Type="Project" SchemaVersion="80" WwiseVersion="v2017.1.9">'
        '<ProjectInfo><Project><LanguageList><Language Name="SFX"/><Language Name="English(US)"/>'
        '</LanguageList><PhysicalFolderList><PhysicalFolder Path="Actor-Mixer Hierarchy"/>'
        '<PhysicalFolder Path="Interactive Music Hierarchy"/></PhysicalFolderList>'
        '</Project></ProjectInfo></WwiseDocument>', encoding="utf-8",
    )
    (tmp_path / "Actor-Mixer Hierarchy").mkdir()
    (tmp_path / "Interactive Music Hierarchy").mkdir()
    originals = tmp_path / "Originals"
    sfx = originals / "SFX"
    plugins = originals / "plugins"
    sfx.mkdir(parents=True)
    plugins.mkdir()
    used = sfx / "used.wav"
    orphan = sfx / "orphan.wav"
    preset = plugins / "preset.wav"
    used.write_bytes(b"used")
    orphan.write_bytes(b"orphan-bytes")
    preset.write_bytes(b"preset")
    return project, originals, used, orphan, preset


def _save_sources(project, originals):
    for relative in ("SFX/multi.wav", "Voices/English(US)/line.wav", "SFX/theme.wav", "_Unreferenced/old.wav"):
        path = originals / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")
    (project.parent / "Actor-Mixer Hierarchy" / "actors.wwu").write_text(
        '<WwiseDocument Type="WorkUnit" ID="actors" SchemaVersion="80"><AudioObjects>'
        '<WorkUnit ID="actors" PersistMode="Standalone"><ChildrenList><Sound><ChildrenList>'
        '<AudioFileSource><Language>SFX</Language><AudioFile>Multi.WAV</AudioFile></AudioFileSource>'
        '<AudioFileSource><Language>English(US)</Language><AudioFile>line.wav</AudioFile></AudioFileSource>'
        '</ChildrenList></Sound></ChildrenList></WorkUnit></AudioObjects></WwiseDocument>', encoding="utf-8",
    )
    (project.parent / "Interactive Music Hierarchy" / "music.wwu").write_text(
        '<WwiseDocument Type="WorkUnit" ID="music" SchemaVersion="80"><InteractiveMusic>'
        '<WorkUnit ID="music" PersistMode="Standalone"><ChildrenList><MusicTrack><ChildrenList>'
        '<AudioFileSource><Language>SFX</Language><AudioFile>theme.wav</AudioFile></AudioFileSource>'
        '</ChildrenList></MusicTrack></ChildrenList></WorkUnit></InteractiveMusic></WwiseDocument>', encoding="utf-8",
    )


def _tool(project: Path, used: Path):
    tool = ScanUnreferencedTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool.show_confirm_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show confirm dialogs")
    )
    tool.show_fix_or_export_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show fix/export dialogs")
    )

    def fake_safe_call(procedure, args=None, options=None, delay=0.0):
        source = (args or {}).get("from", {})
        if source.get("ofType") == ["Project"]:
            return {"return": [{"filePath": str(project)}]}
        if source.get("ofType") == ["AudioFileSource"]:
            return {
                "return": [{
                    "id": "source-used",
                    "sound_originalWavFilePath": str(used),
                }]
            }
        raise AssertionError(f"Unexpected WAAPI query: {source}")

    tool.safe_call_waapi = fake_safe_call
    return tool


def test_scan_unreferenced_cli_opt_in_and_capabilities():
    tool = ScanUnreferencedTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["read_only"] is False
    assert caps["mutates_project"] is False
    assert caps["can_fix"] is True
    assert caps["can_export"] is True
    schema = tool.get_param_schema()
    assert "tool_params" in schema["properties"]
    assert tool.validate_params({"tool_params": {}}) == (True, "")
    assert tool.validate_params({}) == (True, "")


def test_scan_unreferenced_run_does_not_call_execute(tmp_path):
    project, _originals, used, orphan, _preset = _project_tree(tmp_path)
    tool = _tool(project, used)
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("execute() must not be used by CLI run()"))
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    result = tool.run({"target": {"mode": "project"}, "behavior": {"apply_fix": False}}, context)
    assert result.success is True
    names = {item["filename"] for item in result.items}
    assert names == {orphan.name}
    assert result.can_fix is True
    row = result.row_func(result.items[0])
    assert row[0] == "orphan.wav"


def test_scan_unreferenced_apply_fix_false_does_not_move_files(tmp_path):
    project, _originals, used, orphan, preset = _project_tree(tmp_path)
    tool = _tool(project, used)
    moved = []
    tool._move_files_to_trash = lambda *args, **kwargs: moved.append((args, kwargs)) or (0, 0)
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    result = tool.run({"behavior": {"apply_fix": False}, "tool_params": {}}, context)
    assert moved == []
    assert orphan.exists()
    assert used.exists()
    assert preset.exists()
    assert [item["filename"] for item in result.items] == ["orphan.wav"]


def test_scan_unreferenced_apply_fix_requires_filesystem(tmp_path):
    project, _originals, used, orphan, _preset = _project_tree(tmp_path)
    tool = _tool(project, used)
    moved = []
    tool._move_files_to_trash = lambda *args, **kwargs: moved.append((args, kwargs)) or (0, 0)
    context = ToolExecutionContext(
        headless=True,
        permission_policy=PermissionPolicy(allow_filesystem=False, yes=False),
    )
    with pytest.raises(AgentError) as exc:
        tool.run({"behavior": {"apply_fix": True}}, context)
    assert exc.value.code == "PERMISSION_DENIED"
    assert moved == []
    assert orphan.exists()


@pytest.mark.parametrize("response", [None, {}, {"return": None}])
def test_failed_source_query_aborts_before_moving_wavs(tmp_path, response):
    project, _, used, orphan, _ = _project_tree(tmp_path)
    tool = _tool(project, used)
    tool.safe_call_waapi = Mock(side_effect=[{"return": [{"filePath": str(project)}]}, response])
    tool._move_files_to_trash = Mock()
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False),
    )
    with pytest.raises(ToolExecutionError, match="scan_unreferenced_sound_query_failed"):
        tool.run({"behavior": {"apply_fix": True}}, context)
    tool._move_files_to_trash.assert_not_called()
    assert used.exists() and orphan.exists()


def test_successful_empty_source_query_lists_unreferenced_wavs(tmp_path):
    project, _, used, orphan, _ = _project_tree(tmp_path)
    tool = _tool(project, used)
    tool.safe_call_waapi = Mock(side_effect=[{"return": [{"filePath": str(project)}]}, {"return": []}])
    result = tool.run({}, ToolExecutionContext(headless=True))
    assert result.success
    assert {item["filename"] for item in result.items} == {used.name, orphan.name}


@pytest.mark.parametrize("move_succeeded", [True, False])
def test_scan_unreferenced_apply_fix_reports_move_outcome(tmp_path, move_succeeded):
    project, originals, used, orphan, _preset = _project_tree(tmp_path)
    tool = _tool(project, used)
    moved = []

    def fake_move(files, originals_path, total_size_mb, page, *, signatures, show_dialog=True):
        assert set(signatures) == {str(orphan)}
        moved.append({"files": files, "originals": originals_path, "show_dialog": show_dialog})
        return (len(files), 0) if move_succeeded else (0, len(files))

    tool._move_files_to_trash = fake_move
    artifacts = ArtifactManager(tmp_path / "artifacts")
    context = ToolExecutionContext(
        headless=True,
        permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False),
        artifacts=artifacts,
    )
    result = tool.run({"behavior": {"apply_fix": True}}, context)
    assert len(moved) == 1
    assert moved[0]["show_dialog"] is False
    assert originals == Path(moved[0]["originals"])
    assert moved[0]["files"][0][0] == str(orphan)
    assert result.success is move_succeeded
    assert f"{int(not move_succeeded)} failed" in result.message
    assert artifacts.to_list()
    assert artifacts.to_list()[0]["format"] == "csv"
    assert artifacts.to_list()[0]["rows"] == 1


def test_online_apply_protects_saved_music_all_sound_sources_and_unsaved_audio(tmp_path):
    project, originals, used, orphan, _ = _project_tree(tmp_path)
    _save_sources(project, originals)
    tool = _tool(project, used)
    tool._move_files_to_trash = Mock(return_value=(1, 0))
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )
    result = tool.run({"target": {"mode": "project"}, "behavior": {"apply_fix": True}}, context)
    assert result.success
    assert result.plan["complete"] and result.plan["backend"] == "waapi"
    assert result.plan["saved_sources"] == 3 and result.plan["music_paths"] == 1
    assert result.plan["multi_source_sounds"] == 1
    assert result.plan["referenced_wavs"] == 4
    assert [path for path, _ in tool._move_files_to_trash.call_args.args[0]] == [str(orphan)]


def test_offline_preview_uses_saved_references_only_and_never_connects(tmp_path):
    project, originals, used, orphan, _ = _project_tree(tmp_path)
    _save_sources(project, originals)
    tool = _tool(project, used)
    tool.safe_call_waapi = Mock(side_effect=AssertionError("WWU must not connect to WAAPI"))
    tool._move_files_to_trash = Mock()
    params = {"tool_params": {"project_file": str(project)}, "behavior": {"backend": "wwu"}}
    context = ToolExecutionContext(headless=True)
    result = tool.run(params, context)
    assert result.success and not result.can_fix
    assert result.plan["backend"] == "wwu" and result.plan["complete"]
    assert result.plan["work_units"] == 2 and result.plan["referenced_wavs"] == 3
    assert {item["filename"] for item in result.items} == {used.name, orphan.name}
    for option in ({"apply_fix": True}, {"dry_run": False}, {"recover": True}):
        params["behavior"] = {"backend": "wwu", **option}
        denied = tool.run(params, context)
        assert not denied.success and not denied.can_fix
    tool.safe_call_waapi.assert_not_called()
    tool._move_files_to_trash.assert_not_called()


@pytest.mark.parametrize("failure", ["invalid_wwu", "unknown_language", "live_missing_path", "live_relative_path"])
def test_incomplete_coverage_cannot_offer_or_move_candidates(tmp_path, failure):
    project, originals, used, orphan, _ = _project_tree(tmp_path)
    _save_sources(project, originals)
    tool = _tool(project, used)
    tool._move_files_to_trash = Mock()
    music = tmp_path / "Interactive Music Hierarchy" / "music.wwu"
    if failure == "invalid_wwu":
        music.write_text("<damaged", encoding="utf-8")
    elif failure == "unknown_language":
        music.write_text(music.read_text(encoding="utf-8").replace("SFX", "Unknown"), encoding="utf-8")
    else:
        source = {"id": "unreadable"}
        if failure == "live_relative_path":
            source["originalFilePath"] = "orphan.wav"
        tool.safe_call_waapi = Mock(side_effect=[
            {"return": [{"filePath": str(project)}]}, {"return": [source]},
        ])
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )
    result = tool.run({"behavior": {"apply_fix": True}}, context)
    assert not result.success and not result.can_fix and not result.items
    assert not result.plan["complete"]
    assert ("unreadable" if failure.startswith("live") else "music.wwu") in result.plan["issues"][0]
    tool._move_files_to_trash.assert_not_called()
    assert orphan.exists()


def test_cancelled_candidate_scan_stops_before_move(tmp_path):
    project, _, used, orphan, _ = _project_tree(tmp_path)
    tool = _tool(project, used)
    tool.update_progress = lambda *args: tool.cancel()
    tool._move_files_to_trash = Mock()
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )
    result = tool.run({"behavior": {"apply_fix": True}}, context)
    assert not result.success and not result.can_fix
    assert result.message == "task_cancelled"
    tool._move_files_to_trash.assert_not_called()
    assert orphan.exists()


@pytest.mark.parametrize("change", ["new_source", "changed_wav", "other_project", "outside_originals"])
def test_scan_rechecks_candidates_before_any_move(tmp_path, change):
    project, _, used, orphan, _ = _project_tree(tmp_path)
    tool = _tool(project, used)
    scan = tool._scan_unreferenced

    def change_during_scan(*args):
        snapshot = scan(*args)
        if change == "changed_wav":
            orphan.write_bytes(b"new recording")
        elif change == "new_source":
            tool.safe_call_waapi = _tool(project, orphan).safe_call_waapi
        elif change == "other_project":
            other = tmp_path / "Other.wproj"
            other.write_bytes(project.read_bytes())
            tool.safe_call_waapi = _tool(other, used).safe_call_waapi
        else:
            tool.safe_call_waapi = _tool(project, tmp_path / "external.wav").safe_call_waapi
        return snapshot

    tool._scan_unreferenced = change_during_scan
    tool._move_files_to_trash = Mock()
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )
    result = tool.run({"behavior": {"apply_fix": True}}, context)
    assert not result.success and not result.can_fix
    tool._move_files_to_trash.assert_not_called()
    assert orphan.exists()


def test_backup_fallback_preserves_relative_paths_and_excludes_previous_scans(tmp_path, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "send2trash", None)
    project, originals, used, orphan, _ = _project_tree(tmp_path)
    for i in range(3):
        path = originals / "SFX" / str(i) / "orphan.wav"
        path.parent.mkdir()
        path.write_bytes(bytes([i]))
    tool = _tool(project, used)
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)
    )
    result = tool.run({"behavior": {"apply_fix": True}}, context)
    assert result.success and len(result.items) == 4
    backup, = (originals / "_Unreferenced").iterdir()
    assert (backup / "SFX" / orphan.name).read_bytes() == b"orphan-bytes"
    for i in range(3):
        assert (backup / "SFX" / str(i) / orphan.name).read_bytes() == bytes([i])
    assert not tool.run({}, context).items
