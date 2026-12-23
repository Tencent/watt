"""No real Wwise session or cleanup calls are used by these scan tests."""
from collections import Counter
from unittest.mock import Mock

import pytest

from watt.tools.clean_redundant.tool import CleanRedundantTool


def _scan(size=2, *, counts=None, mutate=None, apply=False, merge=False, target=None):
    tool = CleanRedundantTool()
    tool.log = Mock()
    tool.update_progress = Mock()
    tool._execute_cleanup = Mock(side_effect=lambda rows, *a: (len(rows), 0))
    parent = dict(id="P", name="SFX", type="ActorMixer", path=r"\Actor-Mixer Hierarchy\SFX")
    containers = {}
    children = {}
    for i in range(size):
        guid = f"C{i}"
        path = parent["path"] + f"\\Random_{i}"
        containers[guid] = dict(id=guid, name=f"Random_{i}", type="RandomSequenceContainer",
                                path=path, parent={"id": "P"}, childrenCount=counts[i] if counts else 1)
        children[guid] = dict(id=f"S{i}", name=f"Child_{i}", type="Sound",
                              path=path + f"\\Child_{i}", parent={"id": guid.lower()})
    calls, occurrences = [], Counter()

    def read(uri, args):
        assert uri == "ak.wwise.core.object.get"
        source = args["from"]
        ids = source.get("id", [])
        fields = args["options"]["return"]
        relation = args.get("transform", [{}])[0].get("select", [""])[0]
        if source.get("path"):
            assert relation == "descendants"
            kind = "scope"
            rows = list(containers.values()) + list(children.values()) + [parent]
        elif source.get("ofType"):
            kind = "events"
            rows = [{"id": "E", "name": "Play", "path": r"\Events\Play", "childrenCount": 1}]
        elif relation == "descendants":
            kind = "descendants"
            rows = []
        elif relation == "children" and "@Target" in fields:
            kind = "actions"
            rows = [{"id": "A", "name": "Play", "type": "Action", "parent": {"id": "E"},
                     "@ActionType": 1, "@Target": {"id": "c0"}}]
        elif relation == "children" and ids == ["P"]:
            kind = "siblings"
            rows = list(containers.values())
        elif relation == "children":
            kind = "children"
            rows = [children[guid] for guid in reversed(ids)]
        elif "childrenCount" in fields and ids == ["P"]:
            kind = "parent_count"
            rows = [dict(parent, childrenCount=len(containers))]
        elif "childrenCount" in fields:
            kind = "metadata"
            rows = [containers[guid] for guid in reversed(ids)]
        elif "@Volume" in fields:
            kind = "properties"
            rows = [{"id": guid, "@Volume": 0, "@PlayMechanismLoop": False} for guid in reversed(ids)]
        elif ids == ["P"]:
            kind = "parents"
            rows = [parent]
        else:
            kind = "roots"
            rows = [containers[guid] for guid in ids]
        calls.append((kind, ids))
        occurrences[kind] += 1
        response = {"return": [dict(row) for row in rows]}
        if mutate:
            mutate(kind, occurrences[kind], response, tool)
        return response

    tool.safe_call_waapi = read
    result = tool.run({"target": target or {"mode": "project"}, "behavior": {"apply_fix": apply},
                       "tool_params": {"apply_properties": merge}}, None)
    return result, tool, calls


def test_project_batches_container_children_unique_parent_and_merge_values():
    result, tool, calls = _scan(211, merge=True)
    assert result.success and result.can_fix
    assert Counter(k for k, _ in calls) == {
        "scope": 1, "metadata": 3, "children": 3, "parents": 1, "events": 1, "actions": 1, "properties": 5,
        "parent_count": 1, "siblings": 1,
    }
    assert [len(ids) for k, ids in calls if k == "metadata"] == [100, 100, 11]
    assert [len(ids) for k, ids in calls if k == "properties"] == [100, 100, 100, 100, 22]
    candidates = [row for row in result.items if row["operation"] == "Candidate"]
    assert {row["container_name"]: row["child_name"] for row in candidates} == {
        f"Random_{i}": f"Child_{i}" for i in range(211)}
    assert [r["event_ref_count"] for r in candidates[:2]] == [1, 0]
    tool._execute_cleanup.assert_not_called()


def test_empty_or_multi_child_only_scope_skips_children_and_event_scan():
    result, tool, calls = _scan(201, counts=[0, 4, 3] * 67, apply=True)
    assert result.success and not result.can_fix and not result.items
    assert [k for k, _ in calls] == ["scope", "metadata", "metadata", "metadata"]
    tool._execute_cleanup.assert_not_called()


def test_selected_scopes_deduplicate_and_only_expand_single_child_containers():
    target = {"mode": "ids", "ids": [f"C{i}" for i in range(102)] + ["C0"]}

    def non_sound(kind, count, response, tool):
        if kind == "children" and count == 1:
            response["return"][0]["type"] = "ActorMixer"

    result, tool, calls = _scan(102, counts=[1] + [2] * 100 + [1], target=target, mutate=non_sound)
    assert result.success
    assert [len(ids) for k, ids in calls if k == "descendants"] == [100, 2]
    assert [ids for k, ids in calls if k == "children"] == [["C0"], ["C101"]]
    assert {r["container_name"] for r in result.items} == {"Random_101"}
    tool._execute_cleanup.assert_not_called()


@pytest.mark.parametrize("stage,fault", [
    ("scope", "error"), ("metadata", "missing"), ("metadata", "extra"),
    ("metadata", "duplicate"), ("metadata", "count"), ("metadata", "parent"),
    ("children", "missing"), ("children", "duplicate"), ("children", "extra"),
    ("children", "owner"), ("children", "path"), ("children", "bad_id"),
    ("children", "other_container"),
    ("children", "same_owner"), ("parents", "missing"), ("parents", "extra"),
    ("parents", "path"), ("parents", "error"), ("parents", "exception"),
    ("siblings", "missing"), ("siblings", "duplicate"), ("parent_count", "count"),
    ("events", "bad_id"), ("events", "count"), ("actions", "missing"),
    ("actions", "duplicate"), ("actions", "bad_target"), ("actions", "owner"),
    ("actions", "path"),
    ("properties", "missing"), ("properties", "duplicate"), ("properties", "volume"),
])
def test_any_unverified_read_blocks_entire_cleanup(stage, fault):
    def corrupt(kind, count, response, tool):
        if kind != stage:
            return
        rows = response["return"]
        if fault == "error":
            response.clear()
        elif fault == "exception":
            raise RuntimeError("transport interrupted")
        elif fault == "missing":
            rows.pop()
        elif fault == "duplicate":
            rows.append(dict(rows[0]))
        elif fault == "extra":
            rows[0]["id"] = "foreign"
            if kind == "children":
                rows[0]["parent"] = {"id": "foreign_parent"}
        elif fault == "count":
            rows[0]["childrenCount"] = True
        elif fault == "path":
            rows[0]["path"] = r"\Other\Path"
        elif fault == "bad_id":
            rows[0].pop("id")
        elif fault == "other_container":
            rows[0]["id"] = "C0"
        elif fault == "parent":
            rows[0].pop("parent")
        elif fault == "owner":
            rows[0]["parent"] = {"id": "wrong"}
        elif fault == "same_owner":
            rows[1]["parent"] = rows[0]["parent"]
        elif fault == "bad_target":
            rows[0].pop("@Target")
        elif fault == "volume":
            rows[0].pop("@Volume")

    result, tool, calls = _scan(mutate=corrupt, apply=True, merge=stage == "properties")
    assert not result.success and not result.can_fix and not result.items
    assert "Unverified" in result.message
    tool._execute_cleanup.assert_not_called()
    assert not getattr(tool, "_event_refs_cache", {})
    assert sum(k == stage for k, _ in calls) == 1


@pytest.mark.parametrize("stage", ["metadata", "children", "parents", "events", "actions", "properties"])
def test_cancellation_during_read_does_not_proceed_to_next_phase(stage):
    def cancel(kind, count, response, tool):
        if kind == stage:
            tool.cancel()

    result, tool, calls = _scan(mutate=cancel, apply=True, merge=True)
    assert not result.success and "cancelled" in result.message
    assert calls[-1][0] == stage
    tool._execute_cleanup.assert_not_called()


@pytest.mark.parametrize("change", ["child", "count", "parent"])
def test_apply_rechecks_same_candidate_set_after_event_scan(change):
    def stale(kind, count, response, tool):
        if count != 2:
            return
        if change == "child" and kind == "children":
            response["return"][0]["id"] = "replacement"
        if change == "count" and kind == "metadata":
            response["return"][0]["childrenCount"] = 2
        if change == "parent" and kind == "parents":
            response["return"][0]["path"] = r"\New\Parent"

    result, tool, calls = _scan(mutate=stale, apply=True)
    assert not result.success and sum(k == "metadata" for k, _ in calls) == 2
    tool._execute_cleanup.assert_not_called()


def test_verified_apply_preserves_action_references_and_excludes_non_candidates():
    result, tool, calls = _scan(3, counts=[1, 2, 1], apply=True)
    assert result.success
    items = tool._execute_cleanup.call_args.args[0]
    assert [c["container"]["id"] for c in items] == ["C0", "C2"]
    assert items[0]["event_refs"][0]["action_id"] == "A"
    assert [ids for k, ids in calls if k == "metadata"] == [["C0", "C1", "C2"], ["C0", "C2"]]


def test_global_action_without_target_is_not_a_missing_reference():
    def stop_all(kind, count, response, tool):
        if kind == "actions":
            action = response["return"][0]
            action["@ActionType"] = 3
            action.pop("@Target")

    result, tool, _ = _scan(mutate=stop_all)
    assert result.success and all(row["event_ref_count"] == 0 for row in result.items)
    tool._execute_cleanup.assert_not_called()


def test_template_stop_with_explicit_zero_guid_is_not_a_missing_reference():
    def unassigned_stop(kind, count, response, tool):
        if kind == "actions":
            response["return"][0].update({"@ActionType": 2,
                                          "@Target": {"id": "{00000000-0000-0000-0000-000000000000}"}})
    result, tool, _ = _scan(mutate=unassigned_stop)
    assert result.success and all(row["event_ref_count"] == 0 for row in result.items)
    tool._execute_cleanup.assert_not_called()


def test_selection_query_failure_is_not_an_empty_selection():
    tool = CleanRedundantTool()
    tool.safe_call_waapi = Mock(return_value=None)
    tool._execute_cleanup = Mock()
    result = tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": True}}, None)
    assert not result.success and not result.can_fix
    tool._execute_cleanup.assert_not_called()


def test_query_fields_are_owned_by_each_request():
    from watt.tools.clean_redundant.batch import by_id

    seen = []

    def mutating_client(_uri, args):
        fields = args["options"]["return"]
        seen.append(list(fields))
        fields.clear()
        return {"return": [{"id": value} for value in args["from"]["id"]]}

    explicit = ["id", "path"]
    by_id(mutating_client, lambda: False, [str(i) for i in range(101)])
    by_id(mutating_client, lambda: False, ["sound"], explicit)
    by_id(mutating_client, lambda: False, ["sound"], [])
    assert seen == [["id", "name", "type", "path"]] * 2 + [["id", "path"], []]
    assert explicit == ["id", "path"]
