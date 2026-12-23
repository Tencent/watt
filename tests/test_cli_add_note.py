"""CLI note updates with a partially rejected WAAPI batch."""
from types import SimpleNamespace
from uuid import UUID

import pytest

from watt.agent.schemas import serialize_tool_result
from watt.tools.add_note.tool import AddNoteTool
from watt.tools.utils import ToolWaapiHelper


def test_apply_reports_failed_note_writes():
    objects = [{"id": name, "name": name} for name in ("Music", "Wind")]
    notes = {o["id"]: "" for o in objects}

    def call(uri, args, **kwargs):
        if uri == "ak.wwise.ui.getSelectedObjects":
            return {"objects": objects}
        if uri == "ak.wwise.core.object.get":
            return {"return": [{"id": key, "notes": notes[key]} for key in args["from"]["id"]]}
        if uri == "ak.wwise.core.object.setNotes":
            if args["object"] == "Music":
                notes["Music"] = args["value"]
                return {}
            return None
        assert uri in {
            "ak.wwise.core.project.save",
            "ak.wwise.core.undo.beginGroup",
            "ak.wwise.core.undo.endGroup",
        }
        return {}

    tool = AddNoteTool()
    tool.set_waapi_helper(ToolWaapiHelper(SimpleNamespace(call=call)))
    result = tool.run({"tool_params": {"content": "Ready"}, "behavior": {"apply_fix": True}}, None)
    assert result.success is False
    assert [item["updated"] for item in result.items] == [True, False]
    assert result.items[1]["write_error"] and result.items[1]["reason"] == "readback_mismatch"


def guid(i):
    return "{" + str(UUID(int=i)).upper() + "}"


class Notes:
    """A stateful 2017-style object.get/setNotes endpoint, returning rows out of order."""

    def __init__(self, count=2):
        self.tool = AddNoteTool()
        self.tool.set_waapi_helper(ToolWaapiHelper(SimpleNamespace(call=self.call)))
        self.notes = {guid(i + 10): "" for i in range(count)}
        self.ids = list(self.notes)
        self.reads, self.writes, self.transforms, self.mutations = [], [], [], []
        self.on_read = lambda rows: rows
        self.on_write = lambda key, value: self.notes.update({key: value})

    def call(self, uri, args, **kwargs):
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [{"id": key} for key in self.ids]}
        if uri.endswith(".get"):
            if "transform" in args:
                self.transforms.append(args["from"])
                return {"return": [{"id": key} for key in self.notes]}
            ids = args["from"]["id"]
            assert "notes" in args["options"]["return"]
            self.reads.append(ids)
            rows = [{"id": key, "name": key, "type": "Sound", "notes": self.notes[key.upper()]}
                    for key in reversed(ids) if key.upper() in self.notes]
            return {"return": self.on_read(rows)}
        self.mutations.append(uri.rsplit(".", 1)[-1])
        if uri.endswith(".setNotes"):
            self.writes.append(args["object"])
            self.on_write(args["object"].upper(), args["value"])
        else:
            assert self.mutations[-1] in {"save", "beginGroup", "endGroup"}
        return {}

    def run(self, apply=False, *, target=None, content="Ready", prefix=True, descendants=False, plan=None):
        behavior = {"apply_fix": apply}
        if plan:
            behavior["plan_id"] = plan
        return self.tool.run({
            "target": target or {"mode": "ids", "ids": self.ids},
            "tool_params": {"content": content, "is_prefix": prefix, "include_descendants": descendants},
            "behavior": behavior,
        }, None)


def test_batch_boundaries_dedupe_case_and_skip_known_notes():
    api = Notes(401)
    first = api.ids[0]
    api.notes[first] = "already Ready here"
    api.ids += [first, first.lower()]
    preview = api.run()
    assert preview.success and preview.can_fix
    assert list(map(len, api.reads)) == [200, 200, 1]
    assert not api.mutations and len(preview.items) == 400
    assert preview.plan["summary"]["skipped"] == 1
    assert preview.plan["coverage"][0]["reason"] == "already_present"
    api.reads.clear()
    applied = api.run(True, plan=preview.plan["plan_id"])
    assert applied.success and not applied.can_fix
    assert list(map(len, api.reads)) == [200, 200, 1, 200, 200, 200, 200]
    assert api.writes == api.ids[1:401]
    assert applied.plan["summary"]["updated"] == 400
    assert api.mutations.count("beginGroup") == api.mutations.count("endGroup") == 1
    again = api.run(True)
    assert again.success and not again.items and len(api.writes) == 400


@pytest.mark.parametrize("prefix", [False, True])
def test_notes_preserve_original_multiline_and_exact_content(prefix):
    api = Notes(1)
    old, content = "甲\r\n乙\n", "  <a>&\"\n "
    api.notes[api.ids[0]] = old
    result = api.run(True, prefix=prefix, content=content)
    assert result.success
    row = result.items[0]
    assert row["current_note"] == old
    assert row["actual_note"] == row["new_note"] == (content + old if prefix else old + content)
    serialized = serialize_tool_result(result)
    assert serialized["items"][0]["GUID"] == api.ids[0]
    assert serialized["plan"]["coverage"][0]["status"] == "updated"


@pytest.mark.parametrize("failure", ["missing_id", "missing_notes", "duplicate", "unexpected", "malformed"])
def test_incomplete_or_ambiguous_preview_stops_before_any_mutation(failure):
    api = Notes()

    def alter(rows):
        if failure == "missing_id":
            rows.pop()
        elif failure == "missing_notes":
            rows[0].pop("notes")
        elif failure == "duplicate":
            rows.append(rows[0])
        elif failure == "unexpected":
            rows[0]["id"] = guid(1234)
        else:
            return None
        return rows

    api.on_read = alter
    result = api.run(True)
    assert not result.success and not result.can_fix and not api.mutations
    assert result.plan["summary"]["failed"] and "plan_id" not in result.plan
    assert len(result.plan["coverage"]) == 2


@pytest.mark.parametrize("failure", ["conflict", "missing"])
def test_prewrite_rechecks_all_batches_and_blocks_other_objects(failure):
    api = Notes(201)

    def changed(rows):
        if len(api.reads) == 4:
            if failure == "conflict":
                rows[0]["notes"] = "author edit"
            else:
                rows.clear()
        return rows

    api.on_read = changed
    result = api.run(True)
    assert not result.success and not api.mutations
    assert result.plan["summary"]["blocked"] == 200
    if failure == "conflict":
        assert result.items[-1]["actual_note"] == "author edit"
        assert result.items[-1]["status"] == "conflict"
    else:
        assert result.items[-1]["reason"] == "precheck_missing_id"


@pytest.mark.parametrize("failure", ["silent_failure", "missing_id", "missing_notes"])
def test_successful_set_notes_requires_verified_readback(failure):
    api = Notes()
    first, last = api.ids

    def readback(rows):
        if len(api.reads) == 3:
            if failure == "missing_id":
                rows.pop(0)
            elif failure == "missing_notes":
                rows[0].pop("notes")
        return rows

    api.on_read = readback
    if failure == "silent_failure":
        api.on_write = lambda key, value: api.notes.update({key: value}) if key != last else None
    result = api.run(True)
    assert not result.success and api.writes == [first, last]
    assert [r["updated"] for r in result.items] == [True, False]
    status = "failed" if failure == "silent_failure" else "unverified"
    assert result.plan["summary"]["updated"] == result.plan["summary"][status] == 1
    assert result.items[1]["reason"].startswith("readback_")


@pytest.mark.parametrize("can_read", [True, False])
def test_note_reply_lost_after_write_never_appends_the_same_note_twice(can_read):
    api = Notes(1)

    def lose_reply(key, value):
        api.notes[key] = value
        raise TimeoutError("lost note reply")

    api.on_write = lose_reply
    if not can_read:
        api.on_read = lambda rows: rows if not api.writes else []
    result = api.run(True)
    row, = result.plan["coverage"]
    assert result.success is can_read
    assert row["status"] == ("updated" if can_read else "unverified")
    assert row["write_error"] and api.writes == api.ids and len(api.reads) == 3
    assert api.notes[api.ids[0]] == "Ready"


def test_gui_confirmation_rejects_changed_selection_or_note_and_discards_previous_run():
    api = Notes()
    params = {"target": {"mode": "selection"}, "tool_params": {"content": "Ready"}}
    context = SimpleNamespace(interactive=True)
    preview = api.tool.run(params, context)
    assert params["behavior"]["plan_id"] == preview.plan["plan_id"]
    api.notes[api.ids[0]] = "changed after confirmation"
    params["behavior"]["apply_fix"] = True
    result = api.tool.run(params, context)
    assert not result.success and not api.mutations and not api.tool.objects_to_update
    assert all(r["reason"] == "preview_changed" for r in result.items)
    assert api.run(True).success


def test_project_target_does_not_expand_descendants_twice_and_selection_deduplicates():
    api = Notes()
    result = api.run(target={"mode": "project"}, descendants=True)
    assert result.success and len(api.transforms) == 1 and len(api.reads) == 1
    result = api.run(target={"mode": "selection"}, descendants=True)
    assert result.success and len(api.transforms) == 2 and len(api.reads) == 2
    assert api.transforms[-1] == {"id": api.ids} and len(result.items) == 2


def test_cancel_during_first_write_never_reports_unverified_success():
    api = Notes()
    api.on_write = lambda *_: api.tool.cancel()
    result = api.run(True)
    assert not result.success and len(api.writes) == 1
    assert result.plan["summary"]["updated"] == 0
    assert [r["status"] for r in result.items] == ["unverified", "cancelled"]
    assert api.mutations[-1] == "endGroup"
