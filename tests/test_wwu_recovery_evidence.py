"""Preserve an interrupted WWU transaction's outcome across the next apply attempt."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os

import pytest

from watt.tools.add_note.tool import AddNoteTool
from watt.tools.check_positioning.tool import CheckPositioningTool
from watt.tools.check_streaming import transaction, wwu_apply
from watt.tools.check_streaming.tool import CheckStreamingTool
from watt.tools.check_volume.tool import CheckVolumeTool
from watt.tools.clean_redundant.tool import CleanRedundantTool
from watt.tools.platform_unrandomize import offline
from . import test_check_streaming_wwu as check_streaming_wwu_fixtures
from . import test_clean_redundant_wwu as clean_redundant_wwu_fixtures
from . import test_platform_unrandomize_wwu as platform_unrandomize_wwu_fixtures
from . import test_wwu_sound_properties as wwu_sound_properties_fixtures
from .test_clean_redundant_wwu import _run as run_clean
from .test_platform_unrandomize_wwu import guid, run
from .test_wwu_sound_properties import run as run_other_writer

clean_disk = clean_redundant_wwu_fixtures.disk
project = check_streaming_wwu_fixtures.project
sample = platform_unrandomize_wwu_fixtures.sample
sound_disk = wwu_sound_properties_fixtures.disk


class InterruptedWrite(BaseException):
    """Simulate process death after one installation without running the usual rollback."""


def interrupt_first_install(sample, monkeypatch, invoke=None):
    def default_invoke(plan_id):
        return run(sample, plan_id=plan_id)

    if invoke is None:
        invoke = default_invoke

    before = {p: p.read_bytes() for p in sample.parent.rglob("*.wwu")}
    result = invoke(None)
    assert result.success and result.plan["changes"], result.message
    preview = result.plan
    publish = transaction._publish

    def crash(source, target, **kwargs):
        publish(source, target, **kwargs)
        if target.suffix == ".wwu":
            raise InterruptedWrite

    with monkeypatch.context() as scoped:
        scoped.setattr(transaction, "_publish", crash)
        with pytest.raises(InterruptedWrite):
            invoke(preview["plan_id"])
    modified = [str(path) for path, original in before.items() if path.read_bytes() != original]
    assert len(modified) == 1
    return before, preview, {"status": "rolled_back", "files": 1, "restored": modified}


def test_intermediate_preview_is_stale_and_reports_what_was_restored(sample, monkeypatch):
    before, original, expected = interrupt_first_install(sample, monkeypatch)
    partial = run(sample).plan
    assert partial["plan_id"] != original["plan_id"]
    result = run(sample, plan_id=partial["plan_id"])
    assert not result.success and "stale" in result.message and "rolled_back" in result.message
    assert result.plan["recovery"] == expected
    assert result.plan["transaction"]["status"] == "failed"
    assert all(path.read_bytes() == data for path, data in before.items())
    assert run(sample).plan["plan_id"] != original["plan_id"]
    # The journal has been consumed, so the same stale request cannot claim another recovery.
    repeat = run(sample, plan_id=partial["plan_id"])
    assert not repeat.success and "recovery" not in (repeat.plan or {})


def test_matching_original_approval_is_stopped_before_loading_or_applying(sample, monkeypatch):
    before, original, expected = interrupt_first_install(sample, monkeypatch)
    with monkeypatch.context() as scoped:
        scoped.setattr("watt.tools.platform_unrandomize.offline.read_plan",
                       lambda *args: pytest.fail("Pending apply should not load a new baseline"))
        result = run(sample, plan_id=original["plan_id"])
    assert not result.success and "new preview" in result.message
    assert result.plan["recovery"] == expected
    assert result.plan["transaction"]["status"] == "failed"
    assert result.plan["transaction"]["details"]["reason"] == "preview_required"
    assert all(path.read_bytes() == data for path, data in before.items())
    repeat = run(sample, plan_id=original["plan_id"])
    assert not repeat.success and "stale" in repeat.message
    assert all(path.read_bytes() == data for path, data in before.items())
    fresh = run(sample).plan
    assert fresh["changes"] == original["changes"]
    assert fresh["plan_id"] != original["plan_id"]
    assert run(sample).plan["plan_id"] == fresh["plan_id"]
    result = run(sample, plan_id=fresh["plan_id"])
    assert result.success and "recovery" not in result.plan
    assert result.plan["transaction"] == {"status": "committed", "files": 2}


@pytest.mark.parametrize("writer, options", [
    (CheckStreamingTool, {}), (CheckVolumeTool, {}), (CheckPositioningTool, {}),
    (AddNoteTool, {"content": "note"}), (CleanRedundantTool, {}),
])
def test_other_writers_report_recovery_before_interpreting_their_targets(sample, monkeypatch, writer, options):
    before, _, expected = interrupt_first_install(sample, monkeypatch)
    result = run_other_writer((sample, None), writer(), ids=(1,), plan_id="0" * 64, **options)
    assert not result.success and "new preview" in result.message
    assert result.plan["recovery"] == expected
    assert result.plan["transaction"]["details"]["reason"] == "preview_required"
    assert all(path.read_bytes() == data for path, data in before.items())


def test_committed_cleanup_also_stops_a_new_apply_without_undoing_previous_commit(sample, monkeypatch):
    original = run(sample).plan
    with monkeypatch.context() as scoped:
        def crash(self, doc):
            assert doc["phase"] == "committed"
            raise InterruptedWrite

        scoped.setattr(transaction.ProjectTransaction, "_cleanup", crash)
        with pytest.raises(InterruptedWrite):
            run(sample, plan_id=original["plan_id"])

    committed = {p: p.read_bytes() for p in sample.parent.rglob("*.wwu")}
    current = run(sample).plan
    assert current["changes"] == []
    result = run(sample, plan_id=current["plan_id"])
    assert not result.success and "new preview" in result.message
    assert result.plan["recovery"] == {"status": "committed", "files": 0, "restored": []}
    assert result.plan["transaction"]["details"]["reason"] == "preview_required"
    assert all(path.read_bytes() == data for path, data in committed.items())
    assert not run(sample, plan_id=current["plan_id"]).success
    assert (transaction._transaction_directory(sample) / "recovery.json").is_file()


def test_concurrent_preview_between_publication_and_cleanup_is_not_an_approval(sample, monkeypatch):
    interrupt_first_install(sample, monkeypatch)
    cleanup = transaction.ProjectTransaction._cleanup
    previews = []

    def observe(self, doc):
        assert (self.directory / "recovery.json").is_file()
        assert self.journal_path.is_file()
        with ThreadPoolExecutor(max_workers=1) as pool:
            previews.append(pool.submit(run, sample).result().plan)
        return cleanup(self, doc)

    monkeypatch.setattr(transaction.ProjectTransaction, "_cleanup", observe)
    assert wwu_apply.recover(sample)["status"] == "rolled_back"
    assert previews[0]["changes"] == run(sample).plan["changes"]
    assert not run(sample, plan_id=previews[0]["plan_id"]).success


def test_unrecovered_project_preserves_existing_plan_format(sample):
    ids = [guid(1), guid(11)]
    snapshot = offline.read_plan(sample, ids, ["Windows", "Android"], lambda: False)
    approved = snapshot.plan.pop("plan_id")
    binding = dict(format="platform_unrandomize-wwu-1", inputs=snapshot.inputs, plan=snapshot.plan, ids=ids)
    original = json.dumps(binding, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert approved == hashlib.sha256(original).hexdigest()
    assert run(sample, plan_id=approved).success
    assert not (transaction._transaction_directory(sample) / "recovery.json").exists()


def check_standalone_recovery(project, invoke, monkeypatch):
    before, original, expected = interrupt_first_install(project, monkeypatch, invoke)
    assert wwu_apply.recover(project) == expected
    assert not invoke(original["plan_id"]).success
    assert all(path.read_bytes() == data for path, data in before.items())
    fresh = invoke(None).plan
    assert fresh["changes"] == original["changes"]
    assert fresh["plan_id"] != original["plan_id"]
    assert wwu_apply.recover(project)["status"] == "none"
    assert invoke(None).plan == fresh
    result = invoke(fresh["plan_id"])
    assert result.success, result.message


@pytest.mark.parametrize("writer, options", [
    (CheckStreamingTool, {}), (CheckVolumeTool, {}), (CheckPositioningTool, {}),
    (AddNoteTool, {"content": "note"}),
])
def test_standalone_recovery_invalidates_sound_approvals(sound_disk, monkeypatch, writer, options):
    def invoke(plan_id):
        return run_other_writer(sound_disk, writer(), plan_id=plan_id, **options)

    check_standalone_recovery(sound_disk[0], invoke, monkeypatch)


def test_standalone_recovery_invalidates_structural_approval(clean_disk, monkeypatch):
    check_standalone_recovery(clean_disk.project, lambda id_: run_clean(clean_disk, plan_id=id_), monkeypatch)


def test_failed_generation_publication_keeps_recovery_retryable(sample, monkeypatch):
    before, original, _ = interrupt_first_install(sample, monkeypatch)
    directory = transaction._transaction_directory(sample)
    publish = transaction._publish

    def fail(source, target, **kwargs):
        if target.name == "recovery.json":
            raise OSError("marker publication failed")
        publish(source, target, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(transaction, "_publish", fail)
        result = run(sample, plan_id=original["plan_id"])
    assert not result.success and "marker publication failed" in result.message
    assert result.plan["transaction"]["status"] == "recovery_required"
    journal = directory / "pending.json"
    doc = json.loads(journal.read_bytes())
    assert doc["phase"] == "rolled_back" and (directory / doc["id"] / "0.old").is_file()
    assert all(path.read_bytes() == data for path, data in before.items())
    assert wwu_apply.recover(sample)["status"] == "rolled_back"
    assert not journal.exists() and (directory / "recovery.json").is_file()
    assert not run(sample, plan_id=original["plan_id"]).success
    assert run(sample, plan_id=run(sample).plan["plan_id"]).success


def test_externally_changed_generation_during_rollback_is_not_overwritten(sample, monkeypatch):
    interrupt_first_install(sample, monkeypatch)
    directory = transaction._transaction_directory(sample)
    marker = directory / "recovery.json"
    changed = json.dumps({"project_key": directory.name, "generation": "e" * 32}).encode()
    publish = transaction._publish

    def edit_during_restore(source, target, **kwargs):
        publish(source, target, **kwargs)
        if target.suffix == ".wwu":
            marker.write_bytes(changed)

    monkeypatch.setattr(transaction, "_publish", edit_during_restore)
    with pytest.raises(transaction.TransactionError, match="changed during recovery"):
        wwu_apply.recover(sample)
    assert marker.read_bytes() == changed
    assert (directory / "pending.json").is_file()


def test_recovery_generation_only_rotates_on_recovery(sample, monkeypatch):
    directory = transaction._transaction_directory(sample)
    assert wwu_apply.recover(sample)["status"] == "none"
    assert run(sample).success and not (directory / "recovery.json").exists()
    prior_ids = set()
    for _ in range(2):
        _, original, expected = interrupt_first_install(sample, monkeypatch)
        prior_ids.add(original["plan_id"])
        assert wwu_apply.recover(sample) == expected
        assert run(sample).plan["plan_id"] not in prior_ids
    marker = directory / "recovery.json"
    generation = marker.read_bytes()
    assert run(sample, plan_id=run(sample).plan["plan_id"]).success
    assert marker.read_bytes() == generation


def test_corrupt_generation_never_reverts_to_pre_recovery_approval(sample, monkeypatch):
    _, original, _ = interrupt_first_install(sample, monkeypatch)
    wwu_apply.recover(sample)
    marker = transaction._transaction_directory(sample) / "recovery.json"
    marker.write_bytes(b"{")
    assert not run(sample).success
    result = run(sample, plan_id=original["plan_id"])
    assert not result.success and "recovery marker" in result.message
    assert marker.read_bytes() == b"{"


@pytest.mark.parametrize("name", ["recovery.json", "recovery.next"])
def test_unsafe_generation_paths_preserve_journal_and_external_file(sample, monkeypatch, name):
    interrupt_first_install(sample, monkeypatch)
    directory = transaction._transaction_directory(sample)
    other = sample.parent.parent / "external.json"
    other.write_bytes(b"keep")
    try:
        os.link(other, directory / name)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")
    with pytest.raises(transaction.TransactionError, match="regular file"):
        wwu_apply.recover(sample)
    assert other.read_bytes() == b"keep"
    assert (directory / "pending.json").exists()
