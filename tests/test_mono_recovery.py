"""Process termination leaves either a recoverable WAV batch or untouched originals."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.core import mono_recovery as recovery
from watt.core import mono_wav as wav
from watt.tools.check_mono.tool import CheckMonoTool


def batch_data(directory, paths, *, project=True):
    return dict(directory=str(directory), paths=[str(path) for path in paths],
                project={"filePath": str(directory / "Test.wproj"), "id": "project"} if project else None)


def start_process(batch, point):
    script = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from watt.core import mono_recovery as recovery
from watt.core import mono_wav as wav
data = json.loads(sys.argv[2])
point = sys.argv[3]
recovery.get_user_data_dir = lambda: Path(data["directory"])
rows = []
for i, filename in enumerate(data["paths"]):
    row = {"filepath": filename}
    if data["project"]:
        row["sources"] = [{"sound_guid": f"sound{i}", "source_guid": f"src{i}"}]
    rows.append(row)
if point == "restore":
    plan = recovery.recover_batch(rows, project=data["project"])
    publish = recovery._publish
    def stop(*args, **kwargs):
        publish(*args, **kwargs)
        os._exit(78)
    recovery._publish = stop
    recovery.recover_batch(rows, project=data["project"], recovery_id=plan["recovery_id"])
else:
    for row in rows:
        row.update(wav.inspect_wav(Path(row['filepath'])))
    replace = os.replace
    def stop(src, dst):
        if point == "ready":
            os._exit(78)
        replace(src, dst)
        if str(dst) == data["paths"][int(point)]:
            os._exit(78)
    wav.os.replace = stop
    wav.convert_batch(rows, "downmix", project=data["project"])
"""
    proc = subprocess.run([sys.executable, "-c", script, str(Path(__file__).resolve().parents[2]),
                           json.dumps(batch), point], capture_output=True, text=True, timeout=25)
    assert proc.returncode == 78, proc.stderr


@pytest.fixture
def originals(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "get_user_data_dir", lambda: tmp_path)
    (tmp_path / "Test.wproj").write_text("project")
    paths = [tmp_path / f"dir{i}" / "same.wav" for i in range(2)]
    for i, path in enumerate(paths):
        path.parent.mkdir()
        sf.write(path, np.array([[0.5, -0.25], [0.25, 0.25 * i]]), 48000, subtype="PCM_24")
    return {p: p.read_bytes() for p in paths}


@pytest.mark.parametrize("point", ["ready", "0", "1", "restore"])
def test_recover_exact_standalone_scope_after_process_exit(tmp_path, originals, point):
    batch = batch_data(tmp_path, originals, project=False)
    paths = list(originals)
    rows = [{"filepath": str(path)} for path in paths]
    legacy = paths[0].with_suffix(".wav.watt-mono-legacy.bak")
    legacy.write_bytes(b"preserve me")
    start_process(batch, "1" if point == "restore" else point)
    if point == "restore":
        start_process(batch, point)
    before = [path.read_bytes() for path in paths]
    preview = recovery.recover_batch(rows)
    assert preview["status"] == "preview" and [p.read_bytes() for p in paths] == before
    assert len([row for row in preview["files"] if row["status"] == "restore"]) == {
        "ready": 0, "0": 1, "1": 2, "restore": 1,
    }[point]
    with pytest.raises(ValueError, match="Stale"):
        recovery.recover_batch(rows, recovery_id="0" * 64)
    assert [p.read_bytes() for p in paths] == before
    recovered = recovery.recover_batch(rows, recovery_id=preview["recovery_id"])
    assert recovered["status"] == "rolled_back"
    assert all(path.read_bytes() == raw for path, raw in originals.items())
    assert legacy.read_bytes() == b"preserve me" and not list(tmp_path.rglob("*.tmp"))
    with pytest.raises(FileNotFoundError):
        recovery.recover_batch(rows)


@pytest.mark.parametrize(
    "fault", ["source", "backup", "journal", "foreign_path", "identity", "other_project", "subset"]
)
def test_changed_or_untrusted_recovery_data_never_touches_any_wav(tmp_path, originals, fault):
    batch = batch_data(tmp_path, originals)
    start_process(batch, "0")
    project = dict(batch["project"])
    a, b = originals
    rows = [{"filepath": p, "sources": [{"sound_guid": f"sound{i}", "source_guid": f"src{i}"}]}
            for i, p in enumerate(originals)]
    plan = recovery.recover_batch(rows, project=project)
    journal, = (tmp_path / "mono-recovery-v1").glob("*.json")
    if fault == "source":
        b.write_bytes(b"edited externally")
    elif fault == "backup":
        next(a.parent.glob("*.bak")).write_bytes(b"not an original")
    elif fault == "journal":
        journal.write_bytes(b"{")
    elif fault == "foreign_path":
        envelope = json.loads(journal.read_bytes())
        files = envelope["data"]["files"]
        files[str(tmp_path / "foreign.wav")] = files.pop(next(iter(files)))
        envelope["sha256"] = recovery._hash(envelope["data"])
        journal.write_text(json.dumps(envelope))
    elif fault == "identity":
        rows[0]["sources"][0]["source_guid"] = "other"
    elif fault == "other_project":
        other = tmp_path / "Copy.wproj"
        other.write_text("project")
        project["filePath"] = str(other)
    elif fault == "subset":
        rows.pop()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises((ValueError, OSError)):
        recovery.recover_batch(rows, project=project, recovery_id=plan["recovery_id"])
    with pytest.raises(ValueError, match="Pending WAV recovery"):
        wav.convert_batch([{"filepath": b}], "left", project=batch["project"])
    assert all(p.read_bytes() == data for p, data in before.items())


def test_cli_recovery_discovers_sound_ids_and_requires_fresh_exact_approval(tmp_path, originals):
    batch = batch_data(tmp_path, originals)
    start_process(batch, "0")
    project = batch["project"]
    tool = CheckMonoTool()
    tool.log = tool.update_progress = Mock()
    ids = ["sound0", "sound1"]
    sounds = [{"type": "Sound", "id": key} for key in ids]
    tool._resolve_target_objects = Mock(return_value=sounds)

    def read(uri, args):
        if args["from"].get("ofType"):
            return {"return": [project]}
        if args.get("transform"):
            return {"return": [{"id": f"src{i}", "parent": ids[i], "type": "AudioFileSource",
                                "sound_originalWavFilePath": str(path)} for i, path in enumerate(originals)]}
        return {"return": [{"id": key, "childrenCount": 1} for key in ids]}

    tool.safe_call_waapi = read
    tool.call_waapi = Mock(side_effect=AssertionError("no Wwise mutations"))
    runtime = SimpleNamespace(manager=SimpleNamespace(create_execution_tool=lambda _: tool),
                              permission_policy=PermissionPolicy(allow_filesystem=True, dry_run=False, yes=True),
                              get_client=lambda: object(), context=Mock(), log=Mock(),
                              artifacts=SimpleNamespace(to_list=lambda: []))
    runner = HeadlessToolRunner(runtime)

    def run(target, **behavior):
        return runner.run_tool("check_mono", {"target": target, "behavior": behavior,
                                              "tool_params": {"recover_wav": True}})

    assert run({"mode": "project"})["plan"]["recovery"]["sound_ids"] == ids
    target = {"mode": "ids", "ids": ids}
    preview = run(target)
    token = preview["plan"]["live_plan_id"]
    before = [p.read_bytes() for p in originals]
    assert not run({"mode": "ids", "ids": ids[:1]})["success"]
    with pytest.raises(AgentError, match="PARAM_ERROR"):
        run(target, apply_fix=True)
    with pytest.raises(AgentError, match="STALE_PREVIEW"):
        run(target, apply_fix=True, live_plan_id="0" * 64)
    assert [p.read_bytes() for p in originals] == before
    result = run(target, apply_fix=True, live_plan_id=token)
    assert result["success"] and result["plan"]["recovery"]["status"] == "rolled_back"
    assert all(p.read_bytes() == raw for p, raw in originals.items())
    assert not run({"mode": "project"})["plan"]["recovery"]["sound_ids"]
    tool.call_waapi.assert_not_called()


def test_connected_mono_conversion_records_origin_and_excludes_concurrent_recovery(tmp_path, originals, monkeypatch):
    project = batch_data(tmp_path, originals)["project"]
    tool = CheckMonoTool()
    tool._waapi_helper = Mock()
    tool.log = tool.update_progress = Mock()
    tool._resolve_target_objects = Mock(return_value=[{"type": "Sound", "id": "sound", "name": "sound"}])

    def read(uri, args):
        if args["from"].get("ofType"):
            return {"return": [project]}
        return {"return": [{"id": f"src{i}", "type": "AudioFileSource", "originalFilePath": str(path)}
                            for i, path in enumerate(originals)]}

    tool.safe_call_waapi = read
    tool.call_waapi = Mock(side_effect=AssertionError("no Wwise mutations"))
    replace = os.replace
    observed = []

    def inspect(source, target):
        if target in originals:
            with pytest.raises(ValueError, match="already running"):
                recovery.pending_sources(project)
            journal, = (tmp_path / "mono-recovery-v1").glob("*.json")
            observed.append(json.loads(journal.read_bytes())["data"])
        replace(source, target)

    monkeypatch.setattr(wav.os, "replace", inspect)
    result = tool.run(
        {"behavior": {"apply_fix": True}},
        SimpleNamespace(permission_policy=PermissionPolicy(allow_filesystem=True, yes=True, dry_run=False)),
    )
    assert result.success, result.message
    assert len(observed) == 2 and observed[0] == observed[1]
    assert observed[0]["project"]["id"] == "project"
    assert sorted(rec["sources"] for rec in observed[0]["files"].values()) == [
        [["sound", "src0"]], [["sound", "src1"]],
    ]
    assert recovery.pending_sources(project) == []
    assert all(sf.info(path).channels == 1 for path in originals)
    assert len(list(tmp_path.rglob("*.bak"))) == 2


@pytest.mark.parametrize("options", [
    {"tool_params": {"recover_wav": "yes"}},
    {"tool_params": {"recover_wav": True, "convert_mode": "left"}},
    {"tool_params": {"recover_wav": True}, "target": {"mode": "selection"}},
    {"tool_params": {"recover_wav": True}, "target": {"mode": "project"}, "behavior": {"apply_fix": True}},
    {"tool_params": {"recover_wav": True}, "target": {"mode": "ids", "ids": ["a"]},
     "behavior": {"backend": "wwu"}},
])
def test_invalid_recovery_intent_fails_before_any_resolution(options):
    tool = CheckMonoTool()
    tool.safe_call_waapi = Mock()
    result = tool.run(options, None)
    assert not result.success
    tool.safe_call_waapi.assert_not_called()
