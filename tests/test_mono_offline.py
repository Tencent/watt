"""Offline WAV-only conversions require exact, independently rechecked ownership."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest
import soundfile as sf

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.core import mono_recovery, mono_wav
from watt.tools.check_mono.tool import CheckMonoTool
from watt.tools.check_streaming import authoring, transaction
from watt.tools.wwu_index import ACTOR, EVENTS, MUSIC
from .test_audio_checks_wwu import offline_tool
from . import test_mono_impact as mono_impact_fixtures
from . import test_wwu_references as wwu_references_fixtures
from .test_mono_impact import request
from .test_wwu_references import guid, _add_source

project = mono_impact_fixtures.project
saved = wwu_references_fixtures.saved


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(mono_recovery, "get_user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(transaction, "get_user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(authoring, "ensure_project_closed", Mock())
    tool = offline_tool(CheckMonoTool)
    tool.log = tool.update_progress = Mock()
    runtime = SimpleNamespace(manager=SimpleNamespace(create_execution_tool=lambda _: tool),
                              permission_policy=PermissionPolicy(allow_filesystem=True, dry_run=False, yes=True),
                              get_client=Mock(side_effect=AssertionError("unexpected WAAPI connection")),
                              context=Mock(), log=Mock(), artifacts=SimpleNamespace(to_list=lambda: []))
    headless = HeadlessToolRunner(runtime)

    def run(params, token=None):
        behavior = dict(params["behavior"])
        if token is not None:
            behavior.update(apply_fix=True, plan_id=token)
        return headless.run_tool("check_mono", {**params, "behavior": behavior})

    return run


@pytest.fixture
def sounds(project):
    (project.parent / MUSIC / "Score.wwu").unlink()
    nested = project.parent / ACTOR / "Nested.wwu"
    doc = ET.parse(nested)
    sound = doc.find(".//Sound")
    ET.SubElement(sound, "ChildrenList")
    _add_source(sound, 108)
    doc.write(nested)
    return request(project, ids=(102, 104))


def _wavs(project):
    return {wav: wav.read_bytes() for wav in project.parent.rglob("*.wav")}


def test_guards_reject_shared_music_partial_selection_and_unapproved_apply(runner, project):
    before = _wavs(project)
    params = request(project)
    result = runner(params)
    assert result["success"] and "plan_id" not in result["plan"]
    assert "music_track" in result["message"]
    assert not runner(params, "f" * 64)["success"]
    (project.parent / MUSIC / "Score.wwu").unlink()
    token = runner(params)["plan"]["plan_id"]
    assert not offline_tool(CheckMonoTool).run(
        {**params, "behavior": dict(params["behavior"], apply_fix=True, plan_id=token)}, None).success
    for changes in (dict(target={"mode": "project"}), dict(behavior={"backend": "wwu", "recover": True}),
                    dict(behavior={"backend": "wwu", "apply_fix": True})):
        with pytest.raises(AgentError, match="PARAM_ERROR"):
            runner({**params, **changes})
    assert before == _wavs(project)


@pytest.mark.parametrize("mode", ["downmix", "left", "right"])
def test_full_scope_converts_each_file_once_keeps_exact_backups_and_never_writes_xml(runner, project, sounds, mode):
    sounds["tool_params"]["convert_mode"] = mode
    before = _wavs(project)
    xml = {p: p.read_bytes() for p in project.parent.rglob("*.ww*")}
    partial = runner(request(project))
    assert "plan_id" not in partial["plan"] and "outside_selection" in partial["message"]
    preview = runner(sounds)
    assert preview["dry_run"] and "plan_id" in preview["plan"] and before == _wavs(project)
    token = preview["plan"]["plan_id"]
    assert token == runner(sounds)["plan"]["plan_id"]
    stereo = runner({**sounds, "tool_params": dict(sounds["tool_params"], target_channels=2)})
    assert stereo["success"] and "plan_id" not in stereo["plan"]
    result = runner(sounds, token)
    assert result["success"] and not result["dry_run"], result["message"]
    assert result["plan"]["conversion_summary"] == {"converted": 2}
    assert sum(len(row["sources"]) for row in result["plan"]["files"]) == 3
    for row in result["plan"]["files"]:
        wav = Path(row["filepath"])
        assert Path(row["backup"]).read_bytes() == before[wav]
        assert sf.info(wav).channels == 1
        samples, sr = sf.read(wav, dtype="int16")
        expected = {"left": 544, "right": 272, "downmix": 408}[mode]
        assert sr == 32000 and set(samples) == {expected}
    assert xml == {p: p.read_bytes() for p in project.parent.rglob("*.ww*")}
    assert not runner(sounds, token)["success"]
    assert authoring.ensure_project_closed.call_count >= 3


@pytest.mark.parametrize("change", ["wwu", "wav", "project", "addition", "mode", "open", "pending", "locked"])
def test_stale_preview_open_or_locked_project_blocks_every_file(project, sounds, runner, change):
    token = runner(sounds)["plan"]["plan_id"]
    if change == "wwu":
        event = project.parent / EVENTS / "Main.wwu"
        event.write_bytes(event.read_bytes() + b"\n")
    elif change == "wav":
        path = next(iter(_wavs(project)))
        path.write_bytes(path.read_bytes()[:-1] + b"\x03")
    elif change == "project":
        project.write_bytes(project.read_bytes() + b"\n")
    elif change == "addition":
        from .test_wwu_index import unit
        unit(700, "Extra")[0].write(project.parent / ACTOR / "Extra.wwu")
    elif change == "mode":
        sounds["tool_params"]["convert_mode"] = "right"
    elif change == "open":
        authoring.ensure_project_closed.side_effect = ValueError("Close Wwise")
    elif change == "pending":
        directory = transaction._transaction_directory(project)
        directory.mkdir(parents=True)
        (directory / "pending.json").write_text("{}")
    before = _wavs(project)
    if change == "locked":
        with transaction._project_lock(project):
            result = runner(sounds, token)
    else:
        result = runner(sounds, token)
    assert not result["success"], result["message"]
    assert _wavs(project) == before and not list(project.parent.rglob("*.bak"))


@pytest.mark.parametrize("point", ["staged", "published"])
def test_change_during_conversion_aborts_or_rolls_back_the_whole_batch(project, runner, sounds, point):
    token = runner(sounds)["plan"]["plan_id"]
    before = _wavs(project)
    authoring.ensure_project_closed.side_effect = [None] * (1 if point == "staged" else 2) + [ValueError("Close Wwise")]
    result = runner(sounds, token)
    assert not result["success"] and "Close Wwise" in result["message"]
    assert before == _wavs(project) and not list(project.parent.rglob("*.bak"))
    if point == "published":
        assert result["plan"]["conversion_summary"] == {"rolled_back": 2}


def test_new_referrer_during_staging_prevents_any_publication(project, runner, sounds, monkeypatch):
    token = runner(sounds)["plan"]["plan_id"]
    before = _wavs(project)
    prepare = mono_wav._prepare

    def edit(*args):
        result = prepare(*args)
        path = project.parent / ACTOR / "Extra.wwu"
        if not path.exists():
            from .test_wwu_index import unit
            doc, children = unit(700, "Extra")
            sound = ET.SubElement(children, "Sound", ID=guid(701), Name="Other")
            ET.SubElement(sound, "ChildrenList")
            _add_source(sound, 702)
            doc.write(path)
        return result

    monkeypatch.setattr(mono_wav, "_prepare", edit)
    result = runner(sounds, token)
    assert not result["success"] and "inventory changed" in result["message"]
    assert "converted" not in result["plan"]["conversion_summary"]
    assert before == _wavs(project) and not list(project.parent.rglob("*.bak"))


def test_interrupted_conversion_lists_and_restores_only_the_exact_pending_sources(runner, project, sounds, monkeypatch):
    token = runner(sounds)["plan"]["plan_id"]
    before = _wavs(project)
    # Simulate a second failure during rollback, leaving the journal intact.
    with monkeypatch.context() as patch:
        patch.setattr(mono_wav, "_rollback", Mock(side_effect=OSError("rollback unavailable")))
        patch.setattr(authoring, "ensure_project_closed", Mock(side_effect=[None, None, ValueError("interrupted")]))
        error = runner(sounds, token)
        assert error["plan"]["conversion_summary"] == {"manual_recovery": 2}
    assert all(sf.info(wav).channels == 1 for wav in before)
    recovery = request(project, ids=(102, 104), recover_wav=True)
    listing = dict(recovery, target={"mode": "project"})
    assert runner(listing)["plan"]["recovery"]["sound_ids"] == [guid(102), guid(104)]
    assert not runner(request(project, recover_wav=True))["success"]
    with pytest.raises(AgentError, match="PARAM_ERROR"):
        runner(listing, token)
    preview = runner(recovery)
    assert preview["success"] and preview["plan"]["recovery"]["status"] == "preview"
    assert offline_tool(CheckMonoTool).run(recovery, None).can_fix
    assert not runner(recovery, token)["success"]
    restored = runner(recovery, preview["plan"]["plan_id"])
    assert restored["success"] and restored["plan"]["recovery"]["status"] == "rolled_back"
    assert _wavs(project) == before
    assert runner(listing)["plan"]["recovery"]["sound_ids"] == []
    assert not runner(sounds, token)["success"]
