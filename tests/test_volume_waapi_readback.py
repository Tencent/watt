"""In-memory WAAPI tests for fader scans, checked rows, and readback failures."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.tools.check_volume.tool import CheckVolumeTool


def _obj(n):
    return {"id": f"{{A0000000-0000-0000-0000-{n:012d}}}", "type": "Sound", "name": f"Sound{n}"}


class Faders:
    def __init__(self, count=1):
        self.objects = [_obj(n) for n in range(count)]
        self.levels = {o["id"]: -6.0 for o in self.objects}
        self.reads = []
        self.writes = []
        self.tool = CheckVolumeTool()
        self.tool._resolve_target_objects = Mock(return_value=self.objects)
        self.tool.safe_call_waapi = self.read
        self.tool.call_waapi = self.write
        self.tool.log = self.tool.update_progress = Mock()
        self.tool.begin_undo_group = Mock()
        self.context = SimpleNamespace(permission_policy=Mock())
        self.read_fault = None

    def read(self, uri, args):
        assert uri.endswith("object.get")
        assert args["options"]["return"] == ["id", "@Volume"]
        ids = args["from"]["id"]
        self.reads.append(ids)
        rows = [{"id": key.lower().strip("{}"), "@Volume": self.levels[key]} for key in reversed(ids)]
        if self.read_fault:
            return self.read_fault(rows)
        return {"return": rows}

    def write(self, uri, args):
        assert uri.endswith("setProperty") and args["property"] == "Volume" and args["value"] == 0
        self.writes.append(args["object"])
        self.levels[args["object"]] = args["value"]
        return {}

    def run(self, apply=True, **behavior):
        params = {"target": {"mode": "ids", "ids": list(self.levels)},
                  "tool_params": {"check_children": False},
                  "behavior": {"apply_fix": apply, **behavior}}
        return self.tool.run(params, self.context)


@pytest.mark.parametrize("bad", ["{A}", ["x", None], ["x", 1], ("x",), {"x"}, {}, False, [""], [" "], [], None])
def test_invalid_selection_never_means_all(bad):
    run = Faders()
    result = run.run(selected_ids=bad)
    assert not result.success and "selected_ids" in result.message
    run.context.permission_policy.require_write.assert_not_called()
    run.tool._resolve_target_objects.assert_not_called()
    run.tool.begin_undo_group.assert_not_called()


def test_checked_rows_are_guid_bound_and_unmatched_picks_block_all():
    run = Faders(3)
    a, b, c = run.levels
    assert not run.run(selected_ids=[a, "other"]).success
    assert not run.writes
    result = run.run(selected_ids=[a.lower().strip("{}"), c])
    assert result.success and run.writes == [a, c] and run.levels[b] == -6
    assert run.reads[-1] == [a, c]
    assert [r["status"] for r in result.items] == ["verified", "verified"]


def test_preview_limits_changes_and_report_to_checked_rows_but_keeps_full_coverage():
    run = Faders(3)
    a, b, c = run.levels
    run.levels[c] = 0
    for invalid in ([a, "missing"], [c]):
        assert not run.run(apply=False, selected_ids=invalid).success
    preview = run.run(apply=False, selected_ids=[b.lower().strip("{}")])
    assert preview.success and preview.can_fix
    assert [r["guid"] for r in preview.plan["changes"]] == [b]
    assert [r["obj"]["id"] for r in preview.items] == [b]
    assert {r["guid"] for r in preview.plan["coverage"]} == {a, b, c}
    assert not run.writes
    assert run.run(selected_ids=[b]).success and run.writes == [b]


def test_batched_read_and_readback_are_guid_bound_and_skip_zero():
    run = Faders(407)
    keys = list(run.levels)
    run.levels[keys[3]] = 0
    preview = run.run(apply=False)
    assert preview.success and len(preview.items) == 406
    assert [len(batch) for batch in run.reads] == [200, 200, 7]
    assert not run.writes
    run.reads.clear()
    result = run.run()
    assert result.success
    assert run.writes == [key for key in keys if key != keys[3]]
    assert [len(batch) for batch in run.reads] == [200, 200, 7, 200, 200, 6]
    assert result.plan["verification"]["changes_verified"] == 406
    assert all(level == 0 for level in run.levels.values())


@pytest.mark.parametrize("reply", [
    None, {}, {"return": []}, {"return": [{}]}, {"return": [{"id": "not-requested", "@Volume": 0}]},
    {"return": [{"id": _obj(0)["id"]}]},
    {"return": [{"id": _obj(0)["id"], "@Volume": 2}] * 2},
    *({"return": [{"id": _obj(0)["id"], "@Volume": v}]} for v in [None, True, "0", float("nan"), float("inf")]),
])
def test_ambiguous_scan_never_reports_no_issues_or_modifies(reply):
    run = Faders()
    run.read_fault = lambda rows: reply
    result = run.run()
    assert not result.success and not result.can_fix
    assert not run.writes
    run.tool.begin_undo_group.assert_not_called()


def test_resolved_explicit_ids_must_equal_requested_scope():
    run = Faders()
    run.tool._resolve_target_objects.return_value = [_obj(3)]
    assert not run.run().success
    assert not run.reads and not run.writes


def test_unverified_and_cancelled_are_distinct_from_rejections_and_noop():
    run = Faders(6)
    a, b, c, d, e, f = run.levels

    def write(uri, args):
        key = args["object"]
        if key == b:
            return {}
        if key == c:
            return {"error": "rejected"}
        return run.write(uri, args)

    def drop_readback(rows):
        if run.writes:
            rows = [r for r in rows if r["id"] not in [key.strip("{}").lower() for key in [d, e]]]
        return {"return": rows}

    run.tool.call_waapi = write
    run.read_fault = drop_readback
    result = run.run()
    assert not result.success
    report = result.plan["verification"]
    assert report["verified"] == 2 and report["failed"] == 2 and report["unverified"] == 2
    assert [d["status"] for d in report["details"]] == [
        "verified", "failed", "failed", "unverified", "unverified", "verified",
    ]
    assert report["details"][1]["actual_value"] == -6.0
    assert result.row_func(result.items[1])[-3:] == ["failed", "-6.0", "Volume readback_mismatch"]
    assert run.reads[-1] == [a, b, c, d, e, f]
    assert "rejected" in report["details"][2]["write_error"]
    assert report["details"][2]["actual_value"] == -6.0


@pytest.mark.parametrize("reply", [None, {"error": "rpc"}, TimeoutError("lost response")])
def test_lost_reply_after_applied_write_is_read_back_once_with_the_batch(reply):
    run = Faders(2)
    first, second = run.levels

    def write(uri, args):
        result = run.write(uri, args)
        if args["object"] == first:
            if isinstance(reply, Exception):
                raise reply
            return reply
        return result

    run.tool.call_waapi = write
    result = run.run()
    assert result.success and run.writes == [first, second]
    assert run.reads == [[first, second], [first, second]]
    report = result.plan["verification"]
    assert report["verified"] == report["changes_verified"] == 2
    a, b = report["details"]
    assert a["actual_value"] == b["actual_value"] == 0
    assert str(reply) in a["write_error"] and "write_error" not in b


def test_lost_reply_and_failed_readback_preserve_both_errors():
    run = Faders()
    run.tool.call_waapi = Mock(side_effect=TimeoutError("lost response"))
    run.tool.safe_call_waapi = Mock(side_effect=[
        {"return": [{"id": next(iter(run.levels)), "@Volume": -6}]}, TimeoutError("lost read"),
    ])
    result = run.run()
    assert not result.success and not result.can_fix
    run.tool.call_waapi.assert_called_once()
    report = result.plan["verification"]
    assert report["failed"] == report["verified"] == 0 and report["unverified"] == 1
    detail, = report["details"]
    assert "lost response" in detail["write_error"] and "lost read" in detail["reason"]
    assert detail["actual_value"] is None


def test_local_authorization_refusal_cannot_be_credited_by_readback():
    run = Faders()
    run.tool.call_waapi = Mock(side_effect=PermissionError("blocked locally"))
    with pytest.raises(PermissionError, match="blocked locally"):
        run.run()
    assert len(run.reads) == 1 and not run.writes
    run.tool.begin_undo_group.return_value.end_group.assert_called_once()


def test_cancel_after_written_item_never_counts_it_without_confirmation():
    run = Faders(205)
    run.tool.is_cancelled = lambda: len(run.writes) == 201
    result = run.run()
    assert not result.success and len(run.writes) == 201 and len(run.reads) == 3
    report = result.plan["verification"]
    assert report["verified"] == 200 and report["unverified"] == 1
    assert report["failed"] == 0 and report["cancelled"] == 4
    run.tool.begin_undo_group.return_value.end_group.assert_called_once()


def test_undo_error_preserves_verified_rows_without_success():
    run = Faders()
    run.tool.begin_undo_group.return_value.end_group.side_effect = RuntimeError("lost confirmation")
    result = run.run()
    assert not result.success
    assert result.plan["verification"]["verified"] == 1
    assert "lost confirmation" in result.plan["verification"]["undo_error"]
