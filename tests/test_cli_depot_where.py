"""Read-only, anchored P4 mapping without Wwise, mutations or depot path expansion."""
from contextlib import closing
import subprocess
from types import SimpleNamespace

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.core.bnk_unpack import engine
from watt.tools.file_drop_detect import depot
from watt.tools.file_drop_detect.tool import FileDropDetectTool


ALLOWED = PermissionPolicy(allow_vcs=True, yes=True)
A = "//depot/Audio/UI SFX/1.wem"
B = "//depot/Audio/1.wem"
C = "//depot/other/1.wem"


def _request(paths, **options):
    return {"tool_params": {"mode": "p4_where", "depot_paths": paths, **options}}


def _fake(root, monkeypatch, records, *, switch=False):
    calls = []

    def run(cmd, *, cwd, **_):
        calls.append(cmd)
        assert cwd in (None, str(root.resolve()))
        if cmd == ["p4", "set", "-q", "P4PORT"]:
            text = "P4PORT=ssl:proxy:1666"
        elif cmd[-1] == "info":
            name = "other" if switch and "-c" in cmd else "work"
            text = f"... clientName {name}\n... clientRoot {root}\n... serverAddress main:1666\n"
        else:
            assert cmd[:7] == ["p4", "-p", "ssl:proxy:1666", "-c", "work", "-ztag", "where"]
            text = records(cmd[7:]) if callable(records) else records
        return subprocess.CompletedProcess(cmd, 0, text, "")

    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: "p4")
    monkeypatch.setattr(engine, "_run_cancellable_process", run)
    return calls


def _row(root, original, rel="z/1.wem", client="work", exclude=False):
    tag = "... unmap\n" if exclude else ""
    return f"{tag}... depotFile {original}\n... clientFile //{client}/{rel}\n... path {root / rel}\n\n"


def _run(paths, **options):
    return FileDropDetectTool().run(_request(paths, **options), SimpleNamespace(permission_policy=ALLOWED))


@pytest.mark.parametrize("policy", [
    PermissionPolicy(), PermissionPolicy(yes=True), PermissionPolicy(allow_vcs=True),
    PermissionPolicy(allow_write=True, allow_filesystem=True, dry_run=False, yes=True),
])
def test_requires_vcs_and_yes_before_probe_in_runner_and_direct_run(tmp_path, monkeypatch, policy):
    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: pytest.fail("unexpected P4 invocation"))
    tool = FileDropDetectTool()
    assert not tool.run(_request([A]), None).success
    with pytest.raises(AgentError) as exc:
        tool.run(_request([A]), SimpleNamespace(permission_policy=policy))
    assert exc.value.code == "PERMISSION_DENIED"
    with closing(AgentRuntime(artifact_dir=tmp_path / "out", permission_policy=policy)) as runtime:
        with pytest.raises(AgentError) as exc:
            HeadlessToolRunner(runtime).run_tool("file_drop_detect", _request([A]))
    assert exc.value.code == "PERMISSION_DENIED"
    assert "--allow-vcs --yes" in exc.value.message


def test_only_exact_where_and_no_automatic_actions(tmp_path, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail("Mapping should not invoke WAAPI or GUI actions")

    for name in ("_build_p4_local_mapping", "_show_batch_result_dialog", "_move_batch_wems_to_trash"):
        monkeypatch.setattr(FileDropDetectTool, name, forbidden)
    calls = _fake(tmp_path, monkeypatch, _row(tmp_path, A) + _row(tmp_path, C, exclude=True))
    with closing(AgentRuntime(artifact_dir=tmp_path / "out", permission_policy=ALLOWED)) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        result = HeadlessToolRunner(runtime).run_tool(
            "file_drop_detect", _request([A, B, C, A], p4_workspace=str(tmp_path)))
    assert [c[7:] for c in calls if "where" in c] == [[A, B, C]]
    assert result["dry_run"] and result["success"]
    assert result["plan"]["workspace"]["client"] == "work"
    assert [x["input_index"] for x in result["items"]] == [0, 1, 2, 3]
    assert [x["status"] for x in result["items"]] == ["mapped", "unmapped", "unmapped", "mapped"]
    assert result["items"][0]["local_path"] == str(tmp_path / "z/1.wem")
    assert result["items"][1]["reason"] == "no_record"
    assert result["items"][2]["reason"] == "excluded"
    assert all("cleanup_verified" not in r for r in result["items"])


def test_duplicate_records_and_cross_batch_collisions_do_not_resolve(tmp_path, monkeypatch):
    paths = [A, B, *[f"//depot/{i}.bnk" for i in range(48)], C]
    records = {A: _row(tmp_path, A), B: _row(tmp_path, B, "other/1.wem") * 2, C: _row(tmp_path, C)}
    calls = _fake(tmp_path, monkeypatch, lambda batch: "".join(records.get(p, "") for p in batch))
    result = _run(paths)
    assert result.success and len([c for c in calls if "where" in c]) == 2
    assert result.plan["summary"]["ambiguous"] == 3
    assert not any(row["local_path"] for row in result.items)
    assert result.items[0]["reason"] == result.items[-1]["reason"] == "shared_destination"
    assert len(result.items[1]["candidates"]) == 2


def test_excessive_candidates_marked_ambiguous_and_limited(tmp_path, monkeypatch):
    _fake(tmp_path, monkeypatch, _row(tmp_path, A) * 32)
    result = _run([A])
    row, = result.items
    assert row["status"] == "ambiguous" and not row["local_path"]
    assert len(row["candidates"]) == 16 and row["candidate_count"] == 32 and row["candidates_truncated"]


@pytest.mark.parametrize("bad", ["outside", "wrong_client", "basename", "client_file", "absent_client"])
def test_out_of_scope_or_conflicting_destination_never_selected(tmp_path, monkeypatch, bad):
    record = {
        "outside": _row(tmp_path.parent, A),
        "wrong_client": _row(tmp_path, A, client="other"),
        "basename": _row(tmp_path, A, "z/2.wem"),
        "client_file": _row(tmp_path, A).replace("//work/z", "//work/q"),
        "absent_client": _row(tmp_path, A).replace("... clientFile //work/z/1.wem\n", ""),
    }[bad]
    _fake(tmp_path, monkeypatch, record)
    result = _run([A])
    assert not result.success
    assert result.items[0]["status"] == "invalid_mapping" and not result.items[0]["local_path"]


@pytest.mark.parametrize("bad", ["unexpected", "timeout", "switched", "tagged_error"])
def test_no_mapping_after_command_or_binding_errors(tmp_path, monkeypatch, bad):
    def records(_):
        if bad == "timeout":
            raise subprocess.TimeoutExpired("p4", 10)
        if bad == "tagged_error":
            return "... code error\n... data not in client view\n"
        return _row(tmp_path, B if bad == "unexpected" else A)

    _fake(tmp_path, monkeypatch, records, switch=bad == "switched")
    result = _run([A])
    assert not result.success and result.items[0]["status"] == "query_failed"
    assert result.items[0]["error"] and not result.items[0]["local_path"]


def test_reject_wrong_workspace_before_where(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    calls = _fake(root, monkeypatch, _row(root, A))
    _fake_orig = engine._run_cancellable_process

    def redirect(cmd, **opts):
        opts["cwd"] = str(root.resolve())
        return _fake_orig(cmd, **opts)

    monkeypatch.setattr(engine, "_run_cancellable_process", redirect)
    result = _run([A], p4_workspace=str(tmp_path))
    assert not result.success and not any("where" in cmd for cmd in calls)


def test_cancel_before_probe(monkeypatch):
    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: pytest.fail("unexpected P4 invocation"))
    tool = FileDropDetectTool()
    tool.is_cancelled = lambda: True
    assert not tool.run(_request([A]), SimpleNamespace(permission_policy=ALLOWED)).success


@pytest.mark.parametrize("extra", [
    {"depot_paths": []}, {"depot_paths": [A] * 1001}, {"depot_paths": "wrong"}, {"depot_paths": [None]},
    {"mode": "single", "file_path": "11.wem"}, {"mode": "batch", "file_paths": ["11.wem"]},
    {"mode": "bank_preview", "file_paths": ["a.bnk"]}, {"file_path": "11.wem"}, {"file_paths": ["11.wem"]},
    {"p4_workspace": "."}, {"p4_workspace": "//server/share"}, {"p4_port": "rsh:test"},
    {"p4_client": "other"}, {"delete": True}, {"project_file": "Game.wproj"}, {"platform": "Android"},
    {"preview_limit": 10}, {"soundbanks_info": "manifest.xml"}, {"command": "sync"},
])
def test_reject_mixed_options(extra):
    p = _request([A], **extra)
    assert not FileDropDetectTool().validate_params(p)[0]


@pytest.mark.parametrize("bad", [
    "relative", "--version", "//depot", "///depot/a", "//depot//a", "//a/../foo", "//x/dir/./a",
    A + "#head", A + "@123", A + "...", A + "*", A + "%23", A + "\n", A + "\0", A + '"',
    A + "\\bad", "//depot/ a", A + "|echo", A + ";x", A + "?", A + "\uFFFD",
])
def test_inexact_paths_fail_before_command(bad, monkeypatch):
    monkeypatch.setattr(depot, "resolve_p4_executable", lambda: pytest.fail("unexpected P4 invocation"))
    assert not _run([A, bad]).success


@pytest.mark.parametrize("reverse", ["same", "different", "missing", "duplicate"])
def test_view_exclusions_need_unique_reverse_lookup(tmp_path, monkeypatch, reverse):
    forward = _row(tmp_path, A, "old/1.wem", exclude=True) + _row(tmp_path, A)
    answer = {"same": _row(tmp_path, A), "different": _row(tmp_path, B),
              "missing": "", "duplicate": _row(tmp_path, A) * 2}
    calls = _fake(tmp_path, monkeypatch, lambda batch: forward if batch == [A] else answer[reverse])
    result = _run([A, A])
    assert [c[7:] for c in calls if "where" in c] == [[A], ["//work/z/1.wem"]]
    for row in result.items:
        assert row["candidate_count"] == 2 and row["candidates"][0]["status"] == "unmapped"
        if reverse == "same":
            assert row["reverse_verified"] and row["local_path"] == str(tmp_path / "z/1.wem")
        else:
            assert not row["local_path"] and row["status"] == "ambiguous"
