# -*- coding: utf-8 -*-
"""CLI contract tests for check_empty_structures (no live Wwise)."""

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.check_empty_structures.models import EmptyIssue, ScanOptions
from watt.tools.check_empty_structures.tool import CheckEmptyStructuresTool
from watt.tools.event_targets import ZERO_GUID, collect_event_actions, is_global_action, resolve_action_targets
from watt.tools.execution_context import ToolExecutionContext
from watt.tools.threading import ToolExecutionError
from watt.tools.utils import ToolResult


def _issue(object_id="evt-1", name="Play_Empty"):
    return EmptyIssue(
        issue_type="empty_event",
        object_id=object_id,
        object_name=name,
        object_type="Event",
        object_path=f"\\Events\\{name}",
        reason="No Action children",
        detail="Event has no direct Action child objects",
    )


def _with_inventory(read):
    def call(procedure, args):
        if args.get("transform") == [{"select": ["referencesTo"]}] or args.get("from", {}).get("ofType") == [
            "SoundBank"
        ]:
            return {"return": []}
        if args.get("from", {}).get("id") == ["test-parent"]:
            if "transform" in args:
                return {"return": []}
            return {"return": [{"id": "test-parent", "childrenCount": 0}]}
        response = read(procedure, args)
        if "parent" in args["options"]["return"] and response:
            for row in response["return"]:
                row.setdefault("parent", {"id": "test-parent"})
        return response
    return call


def _tool_with_issues(issues):
    tool = CheckEmptyStructuresTool()
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    tool.show_confirm_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show confirm dialogs")
    )
    tool.show_fix_or_export_dialog = lambda *args, **kwargs: (_ for _ in ()).throw(
        AssertionError("CLI run() must not show fix/export dialogs")
    )
    tool._resolve_target_objects = lambda target: [
        {"id": "sel-1", "name": "Sel", "type": "Folder", "path": "\\Actor-Mixer Hierarchy\\Sel"}
    ]
    tool._collect_issues = lambda *args, **kwargs: (list(issues), {}, {"event_count": 1}, "")
    def read(procedure, args):
        if "transform" in args:
            return {"return": []}
        return {"return": [
            {"id": item.object_id, "type": item.object_type, "path": item.object_path, "childrenCount": 0}
            for item in issues if item.object_id in args["from"]["id"]
        ]}
    tool.safe_call_waapi = _with_inventory(read)
    return tool


def test_check_empty_structures_cli_opt_in_and_capabilities():
    tool = CheckEmptyStructuresTool()
    assert tool.supports_cli() is True
    caps = tool.get_cli_capabilities()
    assert caps["cli_mode"] == "native"
    assert caps["migration_status"] == "ready"
    assert caps["read_only"] is False
    assert caps["mutates_project"] is True
    assert caps["can_fix"] is True
    assert "selection" in caps["supports_targets"]
    assert "project" in caps["supports_targets"]


def test_containers_empty_scan_excludes_migrated_music_and_similar_prefixes():
    from watt.tools.check_empty_structures.scanners import EmptyAudioStructureScanner

    objects = [
        {"id": "empty", "type": "PropertyContainer", "path": r"\Containers\SFX\Empty"},
        {"id": "other", "type": "Folder", "path": r"\ContainersOther\Folder"},
        {"id": "music", "type": "Folder", "path": r"\Containers\Music (Migrated)\Folder"},
        {"id": "sdk", "type": "Folder", "path": r"\Containers\Music\Folder"},
    ]
    scanner = EmptyAudioStructureScanner(lambda *_: {"return": objects}, list, str, lambda: False)
    issues, stats = scanner.scan(ScanOptions(structure_scope="project"))
    assert [row.object_id for row in issues] == ["empty"]
    assert stats["structure_count"] == 1


def test_check_empty_structures_schema_reuses_snapshot_defaults():
    tool = CheckEmptyStructuresTool()
    schema = tool.get_param_schema()
    props = schema["properties"]["tool_params"]["properties"]
    snapshot = tool._snapshot_params
    for key in (
        "check_empty_structures",
        "check_empty_events",
        "structure_scope",
        "event_scope",
        "exclude_voice",
        "require_source",
        "require_existing_file",
    ):
        assert key in props
        assert props[key]["default"] == snapshot[key]
    options = tool._options_from_tool_params({})
    assert options == ScanOptions(**snapshot)


def test_check_empty_structures_validate_params():
    tool = CheckEmptyStructuresTool()
    assert tool.validate_params({"tool_params": {}}) == (True, "")
    ok, error = tool.validate_params({
        "tool_params": {"check_empty_structures": False, "check_empty_events": False},
    })
    assert ok is False
    assert "at least one" in error.lower()
    ok, error = tool.validate_params({"tool_params": {"structure_scope": "banks"}})
    assert ok is False
    assert "structure_scope" in error


@pytest.mark.parametrize("field", ["event_scope", "structure_scope", "scope", "scan_scope"])
@pytest.mark.parametrize("invalid", ["all", None, [], 0, False])
def test_bad_scope_stops_before_scan(field, invalid):
    tool = CheckEmptyStructuresTool()
    tool._collect_issues = lambda *a, **kw: pytest.fail("invalid scope reached scanner")
    params = {"tool_params": {field: invalid}, "behavior": {"apply_fix": True}}
    result = tool.run(params, ToolExecutionContext(headless=True))
    assert not result.success and field in result.message


def test_explicit_ids_limit_both_default_scopes():
    tool = _tool_with_issues([])
    assert ScanOptions().event_scope == "selection"
    def collect(options, page, get_selected):
        assert options.event_scope == options.structure_scope == "selection"
        assert [obj["id"] for obj in get_selected()] == ["sel-1"]
        return [], {}, {}, ""
    tool._collect_issues = collect
    assert tool.run({"target": {"mode": "ids", "ids": ["sel-1"]}}, ToolExecutionContext(headless=True)).success


def test_check_empty_structures_run_does_not_call_execute():
    tool = _tool_with_issues([_issue()])
    tool.execute = lambda page: (_ for _ in ()).throw(AssertionError("execute() must not be used by CLI run()"))
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    result = tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": False}}, context)
    assert result.success is True
    assert len(result.items) == 1
    assert result.can_fix is True
    assert result.row_func(result.items[0])[1] == "Play_Empty"


@pytest.mark.parametrize("failed_query", ["descendants", "sources", "actions"])
def test_failed_emptiness_query_aborts_before_delete(failed_query):
    tool = CheckEmptyStructuresTool()
    folder = {"id": "folder", "type": "Folder", "path": r"\Actor-Mixer Hierarchy\Folder"}
    sound = {"id": "sound", "type": "Sound", "path": folder["path"] + r"\Sound"}
    event = {"id": "event", "type": "Event", "path": r"\Events\Play"}
    is_event = failed_query == "actions"
    tool._resolve_target_objects = lambda _: [event if is_event else folder]

    def query(procedure, args):
        assert procedure == "ak.wwise.core.object.get"
        if args["transform"] == [{"select": ["descendants"]}]:
            return None if failed_query == "descendants" else {"return": [] if is_event else [sound]}
        # Reject the source or action lookup, including the simple Action fallback.
        assert args["from"]["id"] == (["event"] if is_event else ["sound"])
        return None

    tool.safe_call_waapi = query
    tool._execute_cleanup = lambda *args, **kwargs: pytest.fail("Incomplete scan reached deletion")
    context = ToolExecutionContext(
        headless=True, permission_policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False),
    )
    params = {
        "behavior": {"apply_fix": True},
        "tool_params": {
            "check_empty_structures": not is_event, "check_empty_events": is_event,
            "structure_scope": "selection", "event_scope": "selection",
        },
    }
    with pytest.raises(ToolExecutionError, match="Could not retrieve"):
        tool.run(params, context)


def test_check_empty_structures_apply_fix_false_does_not_delete():
    tool = _tool_with_issues([_issue()])
    deletes = []
    tool.call_waapi = lambda *args, **kwargs: deletes.append((args, kwargs))
    tool.begin_undo_group = lambda name: (_ for _ in ()).throw(AssertionError("undo group must not start in dry-run"))
    context = ToolExecutionContext(headless=True, permission_policy=PermissionPolicy())
    result = tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": False}}, context)
    assert deletes == []
    assert result.can_fix is True


def test_check_empty_structures_apply_fix_requires_write():
    tool = _tool_with_issues([_issue()])
    deletes = []
    tool.call_waapi = lambda *args, **kwargs: deletes.append((args, kwargs))
    context = ToolExecutionContext(
        headless=True,
        permission_policy=PermissionPolicy(allow_write=False, yes=False, dry_run=True),
    )
    with pytest.raises(AgentError) as exc:
        tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": True}}, context)
    assert exc.value.code == "PERMISSION_DENIED"
    assert deletes == []


def test_check_empty_structures_apply_fix_deletes_inside_undo_group():
    tool = _tool_with_issues([_issue("evt-1"), _issue("evt-2", "Play_Empty_2")])
    deletes = []
    ended = []

    class Undo:
        def end_group(self, name):
            ended.append(name)

    tool.begin_undo_group = lambda name: Undo()
    def delete(procedure, args=None, **kwargs):
        deletes.append((procedure, args))
        return {}
    tool.call_waapi = delete
    context = ToolExecutionContext(
        headless=True,
        permission_policy=PermissionPolicy(allow_write=True, yes=True, dry_run=False),
    )
    result = tool.run({"target": {"mode": "selection"}, "behavior": {"apply_fix": True}}, context)
    assert [item[0] for item in deletes] == ["ak.wwise.core.object.delete", "ak.wwise.core.object.delete"]
    assert {item[1]["object"] for item in deletes} == {"evt-1", "evt-2"}
    assert ended == ["Clean Empty Structures and Events"]
    assert "Deleted 2" in result.message


@pytest.mark.parametrize("children,status", [
    (None, "unverified"), ({"return": []}, "unverified"),
    ({"return": [{"id": "evt-1", "parent": {"id": "test-parent"}}]}, "failed"),
    ({"return": [{"id": "other", "parent": {"id": "wrong"}}]}, "unverified"),
    ({"return": [{"id": "other", "parent": {"id": "test-parent"}}]}, "verified"),
])
def test_delete_requires_complete_parent_inventory(children, status):
    tool = _tool_with_issues([_issue()])
    original = tool.safe_call_waapi
    def read(procedure, args):
        if args["from"].get("id") == ["test-parent"]:
            if "transform" in args:
                return children
            return {"return": [{"id": "test-parent", "childrenCount": 1}]}
        return original(procedure, args)
    tool.safe_call_waapi = read
    tool.call_waapi = lambda *args, **kwargs: {}
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert result.success == (status == "verified")
    assert result.plan["deletions"][0]["status"] == status


def test_partial_deletion_reports_unsuccessful_run():
    tool = _tool_with_issues([_issue("evt-1"), _issue("evt-2")])
    def delete(procedure, args, **kwargs):
        if args["object"] == "evt-2":
            raise RuntimeError("Delete rejected")
        return {}

    tool.call_waapi = delete
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert result.success is False
    assert "Deleted 1 empty object(s); 1 failed." == result.message


@pytest.mark.parametrize("response", [None, {"error": "rejected"}])
def test_unconfirmed_deletion_is_not_counted_as_success(response):
    tool = _tool_with_issues([_issue()])
    tool.call_waapi = lambda *args, **kwargs: response
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert not result.success and result.message == "Deleted 0 empty object(s); 1 failed."


@pytest.mark.parametrize("changed", [
    None, {}, {"childrenCount": 1}, {"childrenCount": False}, {"id": "another"},
    {"type": "Folder"}, {"path": r"\Events\Other"},
])
def test_event_deleted_only_if_its_identity_and_child_count_are_confirmed(changed):
    issue = _issue()
    tool = _tool_with_issues([issue])
    obj = {"id": issue.object_id, "type": "Event", "path": issue.object_path, "childrenCount": 0}
    if changed == {}:
        del obj["childrenCount"]
    elif changed:
        obj.update(changed)
    tool.safe_call_waapi = lambda proc, args: {"return": [] if changed is None or "transform" in args else [obj]}
    tool.call_waapi = lambda *args, **kwargs: pytest.fail("Unverified object was deleted")
    result = tool.run({"behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    assert not result.success


def _event_scan(query, ids, *, apply=False, require_targets=True, child_count=0):
    tool = CheckEmptyStructuresTool()
    tool._resolve_target_objects = lambda _: [
        {"id": event_id, "type": "Event", "name": "Play_" + event_id, "path": "\\Events\\Play_" + event_id}
        for event_id in ids
    ]
    def read(procedure, args):
        if "transform" not in args and "childrenCount" in args["options"]["return"]:
            return {"return": [dict(event, childrenCount=child_count)
                               for event in tool._resolve_target_objects(None) if event["id"] in args["from"]["id"]]}
        return query(procedure, args)
    tool.safe_call_waapi = _with_inventory(read)
    deleted = []
    def call(procedure, args, **kwargs):
        if procedure == "ak.wwise.core.object.get":
            return query(procedure, args)
        assert procedure == "ak.wwise.core.object.delete"
        deleted.append(args["object"])
        return {}

    tool.call_waapi = call
    result = tool.run({
        "tool_params": {"check_empty_structures": False, "event_scope": "selection",
                        "require_valid_action_target": require_targets},
        "behavior": {"apply_fix": apply},
    }, ToolExecutionContext(headless=True))
    return result, deleted


def _action(event, target):
    return {"id": "a-" + event, "type": "Action", "parent": {"id": event}, "@ActionType": 1,
            "@Target": {"id": target, "name": target + "_name"}}


def test_batch_actions_isolate_unknown_guid_and_keep_mixed_events():
    calls = []

    def query(procedure, args):
        ids = args["from"]["id"]
        calls.append(ids)
        if "transform" in args:
            assert ids == ["ok", "shared", "broken", "mixed", "uncertain", "empty"]
            assert set(args["options"]["return"]).intersection({"@Target", "@@Target", "Target"}) == {"@Target"}
            return {"return": [
                _action("ok", "good"), _action("shared", "GOOD"), _action("broken", "missing_032"),
                _action("mixed", "good"), dict(_action("mixed", "missing_032"), id="a-mixed-2"),
                _action("uncertain", "unavailable"),
            ]}
        if "missing_032" in ids:
            if len(ids) == 1:
                return {"return": []}
            error = RuntimeError()
            error.uri = "ak.wwise.query.unknown_object"
            raise error
        if "unavailable" in ids:
            return None
        return {"return": [{"id": "GOOD", "type": "Sound", "name": "Resolved"}]}

    result, deleted = _event_scan(query, ["ok", "shared", "broken", "mixed", "uncertain", "empty"])
    assert calls[1] == ["good", "missing_032", "unavailable"]
    assert calls.count(["good"]) == 1
    assert result.plan["action_counts"] == {"valid": 3, "dangling": 2, "unknown": 1}
    assert result.plan["valid_event_count"] == 3
    assert result.plan["unverified_event_count"] == 1
    assert [(row["event_id"], row["status"]) for row in result.plan["coverage"]] == [
        ("broken", "dangling"), ("mixed", "dangling"), ("uncertain", "unknown")]
    assert [row.object_id for row in result.items] == ["broken", "empty"]
    assert "missing_032_name" in result.items[0].detail
    assert not deleted


def test_action_target_disabled_uses_only_child_presence():
    def query(procedure, args):
        assert "transform" in args
        assert "@Target" not in args["options"]["return"]
        return {"return": [_action("evt", "invalid")]}

    result, deleted = _event_scan(query, ["evt"], apply=True, require_targets=False)
    assert not result.items and not deleted
    assert result.plan["action_counts"] == {"unchecked": 1}


def test_missing_target_fields_and_global_actions_are_protected():
    def query(procedure, args):
        assert "transform" in args
        return {"return": [
            {"type": "Action", "id": "a1", "parent": {"id": "unreadable"}},
            {"type": "Action", "id": "a2", "parent": {"id": "global"}, "@ActionType": "StopAll", "@Target": None},
            {"type": "Action", "id": "a3", "parent": {"id": "name"}, "@Target": {"name": "Unverified"}},
            {"type": "Action", "id": "a4", "parent": {"id": "play"}, "@ActionType": 1, "@Target": None},
        ]}

    result, deleted = _event_scan(query, ["unreadable", "global", "name", "play"], apply=True)
    assert not result.can_fix and not deleted and not result.items
    assert result.plan["action_counts"] == {"no_target": 1, "unknown": 3}


def test_only_documented_global_actions_accept_omitted_or_zero_target():
    global_types = {3, 6, 8, 10, 15, 17, 19, 28, 31, 33, 37}
    assert {kind for kind in range(43) if is_global_action(kind)} == global_types
    assert is_global_action("Stop All") and is_global_action("3")
    actions = [
        {"@ActionType": 3, "@Target": {"id": ZERO_GUID}},
        {"@ActionType": "StopAll"}, {"@ActionType": 2, "@Target": None},
        {"@ActionType": 98765, "@Target": None}, {"@ActionType": 1, "@Target": ZERO_GUID},
        {"@ActionType": 3, "@Target": {"id": "nonzero"}},
    ]
    rows = resolve_action_targets(actions, lambda *args: pytest.fail("No target should be queried"), lambda: False)
    assert [row.status for row in rows] == ["no_target", "no_target", "unknown", "unknown", "unknown", "unknown"]


@pytest.mark.parametrize("kind", [None, 0, False, 98765, "unknown"])
def test_unknown_action_type_cannot_authorize_deletion(kind):
    def query(procedure, args):
        action = _action("evt", "missing")
        action["@ActionType"] = kind
        return {"return": [action] if "transform" in args else []}

    result, deleted = _event_scan(query, ["evt"], apply=True, child_count=1)
    assert not deleted and not result.items
    assert result.plan["action_counts"] == {"unknown": 1}


@pytest.mark.parametrize("row", [
    {"type": "Unknown", "id": "unsupported"}, {"type": "Action"}, {"type": "Action", "id": ""},
    {"type": "Action", "id": "a", "parent": {"id": "another"}},
])
def test_incomplete_event_child_reread_blocks_deletion(row):
    reads = 0

    def query(procedure, args):
        nonlocal reads
        reads += 1
        return {"return": [] if reads == 1 else [row]}

    result, deleted = _event_scan(query, ["evt"], apply=True)
    assert not result.success and not deleted and reads == 2


@pytest.mark.parametrize("reply", [None, {"error": "locked"}, {"return": "invalid"}])
def test_failed_target_batch_is_not_retried_per_guid(reply):
    calls = []
    def query(procedure, args):
        calls.append(args["from"]["id"])
        return reply

    rows = resolve_action_targets([_action("e", str(i)) for i in range(200)], query, lambda: False)
    assert len(calls) == 1 and len(calls[0]) == 200
    assert all(row.status == "unknown" for row in rows)


@pytest.mark.parametrize("later", ["restored", "changed", "unreadable", "same", "type_changed", "wrong_path"])
def test_dangling_event_with_an_action_is_report_only(later):
    reads = 0

    def query(procedure, args):
        nonlocal reads
        if "transform" in args:
            reads += 1
            guid = "second" if reads == 2 and later == "changed" else "first"
            action = _action("evt", guid)
            if reads == 2 and later == "type_changed":
                action["@ActionType"] = 2
            if reads == 2 and later == "wrong_path":
                del action["parent"]
                action["path"] = r"\Events\Play_Other\Action"
            return {"return": [action]}
        if reads == 2 and later == "restored":
            return {"return": [{"id": "first", "type": "Sound"}]}
        if reads == 2 and later == "unreadable":
            return None
        return {"return": []}

    result, deleted = _event_scan(query, ["evt"], apply=True, child_count=1)
    assert reads == 1
    assert not result.success and not deleted
    assert result.plan["deletions"][0]["detail"] == "contains_action"


def test_multi_event_batch_retries_individually_if_ownership_missing():
    calls = []

    def query(procedure, args):
        ids = args["from"]["id"]
        calls.append(ids)
        return {"return": [{"id": "a", "type": "Action"}] if "e1" in ids else []}

    rows = collect_event_actions([{"id": "e1"}, {"id": "e2"}], query, lambda: False)
    assert calls == [["e1", "e2"], ["e1"], ["e2"]]
    assert [row["event_id"] for row in rows] == ["e1"]


def test_resolver_confirms_partial_batch_and_preserves_nonresponse_as_unknown():
    def query(procedure, args):
        ids = args["from"]["id"]
        if len(ids) == 2:
            return {"return": [{"id": "ok"}]}
        assert ids == ["unavailable"]
        return {"return": [{"id": "another-id"}]}

    rows = resolve_action_targets([_action("evt", "ok"), _action("x", "unavailable")], query, lambda: False)
    assert [(row.status, row.target_id) for row in rows] == [("valid", "ok"), ("unknown", "unavailable")]


def test_legacy_event_lookup_retries_target_only_and_uses_direct_parent_path():
    events = [{"id": "e1", "path": r"\Events\Play_One"}, {"id": "e2", "path": r"\Events\Play_Two"}]
    queries = []

    def query(procedure, args):
        fields = args["options"]["return"]
        queries.append(fields)
        if "parent" in fields:
            return None
        assert "@Target" in fields and "@ActionType" not in fields
        return {"return": [{"id": "action", "path": r"\Events\Play_Two\Action", "type": "Action",
                            "@Target": {"id": "sound", "name": "Name"}}]}

    assert collect_event_actions(events, query, lambda: False)[0]["event_id"] == "e2"
    assert len(queries) == 2


def test_explicit_unknown_object_error_is_distinct_from_connection_failure():
    class ObjectNotFound(RuntimeError):
        uri = "ak.wwise.unknown_object"

    def query(procedure, args):
        ids = args["from"]["id"]
        if "gone" in ids:
            raise ObjectNotFound()
        raise ConnectionError("disconnected")

    rows = resolve_action_targets([_action("a", "gone"), _action("b", "offline")], query, lambda: False)
    assert [r.status for r in rows] == ["dangling", "unknown"]


def test_empty_event_gains_an_action_during_apply():
    reads = 0

    def query(procedure, args):
        nonlocal reads
        reads += 1
        return {"return": [] if reads == 1 else [_action("e", "now_valid")]}

    result, deleted = _event_scan(query, ["e"], apply=True)
    assert reads == 2 and not result.success and not deleted


def test_project_event_scan_does_not_expand_actor_mixer_and_batches_distinct_ids():
    events = [{"id": str(i), "type": "Event"} for i in range(401)]
    action_sizes = []
    target_sizes = []

    def query(procedure, args):
        if "path" in args["from"]:
            assert args["from"]["path"] == ["\\Events"]
            return {"return": events}
        ids = args["from"]["id"]
        if "transform" in args:
            action_sizes.append(len(ids))
            return {"return": [_action(i, str(int(i) % 201)) for i in ids]}
        target_sizes.append(len(ids))
        return {"return": [{"id": i, "type": "Sound"} for i in ids]}

    tool = CheckEmptyStructuresTool()
    tool._resolve_target_objects = lambda _: pytest.fail("Project Event scan unnecessarily resolved Actor-Mixer")
    tool.call_waapi = tool.safe_call_waapi = query
    result = tool.run({"target": {"mode": "project"}, "tool_params": {"check_empty_structures": False}},
                      ToolExecutionContext(headless=True))
    assert result.plan["valid_event_count"] == 401
    assert action_sizes == [200, 200, 1]
    assert target_sizes == [200, 1]


def _structure_scan(query, *, reject_id=None, **options):
    tool = CheckEmptyStructuresTool()
    folder = {"id": "root", "type": "Folder", "path": r"\Actor-Mixer Hierarchy\Root"}
    tool._resolve_target_objects = lambda _: [folder]
    deleted = []

    def read(procedure, args):
        assert procedure == "ak.wwise.core.object.get"
        return query(folder, args)

    def delete(procedure, args, **kwargs):
        assert procedure == "ak.wwise.core.object.delete"
        if args["object"] == reject_id:
            return None
        deleted.append(args["object"])
        return {}

    tool.safe_call_waapi = _with_inventory(read)
    tool.call_waapi = delete
    result = tool.run({"tool_params": {"check_empty_events": False, **options},
                       "behavior": {"apply_fix": True}}, ToolExecutionContext(headless=True))
    return result, deleted


@pytest.mark.parametrize("existing_file", [False, True])
def test_generator_plugin_counts_as_valid_sound_without_a_wav(existing_file):
    def query(root, args):
        if args["from"]["id"] == ["root"]:
            return {"return": [{"id": "sound", "type": "Sound", "path": root["path"] + r"\Tone"}]}
        return {"return": [{"id": "osc", "type": "SourcePlugin", "name": "Wwise Sine"}]}

    result, deleted = _structure_scan(query, require_existing_file=existing_file)
    assert result.success and not result.items and not deleted


@pytest.mark.parametrize("malformed", ["id", "type", "path", "source_type", "source_path"])
def test_incomplete_sound_or_source_metadata_cannot_prove_emptiness(malformed):
    def query(root, args):
        if args["from"]["id"] == ["root"]:
            obj = {"id": "sound", "type": "Sound", "path": root["path"] + r"\Tone"}
            obj.pop(malformed, None)
            return {"return": [obj]}
        source = {"id": "audio", "type": "AudioFileSource"}
        if malformed == "source_type":
            del source["type"]
        return {"return": [source]}

    with pytest.raises(ToolExecutionError, match="Could not retrieve"):
        _structure_scan(query, require_existing_file=True)


@pytest.mark.parametrize("later", ["same", "failed", "truncated", "new_sound", "truncated_nested", "lost_source"])
def test_structure_rechecks_hierarchy_and_sources_before_deletion(later):
    rechecking = False
    def query(root, args):
        nonlocal rechecking
        if "transform" not in args:
            assert args["from"]["id"] == ["root"]
            rechecking = True
            return {"return": [dict(root, childrenCount=int(later != "same"))]}
        if not rechecking or later in {"same", "truncated"}:
            return {"return": []}
        if later == "failed":
            return None
        if args["from"]["id"] == ["sound"]:
            return {"return": [] if later == "lost_source" else [{"id": "osc", "type": "SourcePlugin"}]}
        assert "childrenCount" in args["options"]["return"]
        if later == "truncated_nested":
            return {"return": [{"id": "sub", "type": "Folder", "path": root["path"] + r"\Sub",
                                "childrenCount": 1}]}
        sound = {"id": "sound", "type": "Sound", "path": root["path"] + r"\Tone", "childrenCount": 1}
        return {"return": [sound, {"id": "osc", "type": "SourcePlugin", "path": sound["path"] + r"\Osc"}]}

    result, deleted = _structure_scan(query)
    assert rechecking and result.success == (later == "same")
    assert deleted == (["root"] if later == "same" else [])


def test_structure_recheck_preserves_require_existing_file_option(tmp_path):
    def query(root, args):
        sound = {"id": "sound", "type": "Sound", "path": root["path"] + r"\Tone", "childrenCount": 1}
        source = {"id": "wav", "type": "AudioFileSource", "path": sound["path"] + r"\Wav",
                  "originalFilePath": str(tmp_path / "missing.wav")}
        if "transform" not in args:
            return {"return": [dict(root, childrenCount=1)]}
        return {"return": [sound, source] if args["from"]["id"] == ["root"] else [source]}

    result, deleted = _structure_scan(query, require_existing_file=True)
    assert not result.success and not deleted
    assert result.plan["deletions"][0]["detail"] == "contains_sound"


@pytest.mark.parametrize("failure", ["read", "delete", "none"])
def test_child_failure_prevents_indirect_deletion_and_preserves_independent_sibling(failure):
    rechecking = False
    def query(root, args):
        nonlocal rechecking
        first = {"id": "a", "type": "Folder", "path": root["path"] + r"\A"}
        second = {"id": "b", "type": "Folder", "path": root["path"] + r"\B"}
        obj = args["from"]["id"][0]
        if "transform" not in args:
            rechecking = True
            if obj == "a" and failure == "read":
                return None
            return {"return": [dict({"root": root, "a": first, "b": second}[obj], childrenCount=0)]}
        return {"return": [] if rechecking else [first, second]}

    result, deleted = _structure_scan(query, reject_id="a" if failure == "delete" else None)
    assert not result.success
    assert deleted == (["a", "b"] if failure == "none" else ["b"])
    assert result.plan["deletions"][0]["detail"] == "contains_children"


class _Check:
    def __init__(self, checked):
        self._checked = checked

    def isChecked(self):
        return self._checked

    def setChecked(self, value):
        self._checked = bool(value)


class _Combo:
    def __init__(self, index):
        self._index = index

    def currentIndex(self):
        return self._index

    def setCurrentIndex(self, index):
        self._index = int(index)


def test_build_params_from_gui_translates_ignore_and_exclude_flags():
    tool = CheckEmptyStructuresTool()
    tool._param_scan_scope = _Combo(1)
    tool._param_exclude_voice = _Check(True)
    tool._param_ignore_missing_source_file = _Check(True)
    tool._param_exclude_work_units = _Check(True)
    tool._param_ignore_invalid_action_target = _Check(True)
    params = tool.build_params_from_gui(None)
    tool_params = params["tool_params"]
    assert params["target"]["mode"] == "selection"
    assert tool_params["structure_scope"] == "selection"
    assert tool_params["event_scope"] == "selection"
    assert tool_params["exclude_voice"] is True
    assert tool_params["require_existing_file"] is False
    assert tool_params["include_work_units"] is False
    assert tool_params["require_valid_action_target"] is False
    assert "ignore_missing_source_file" not in tool_params
    assert "exclude_work_units" not in tool_params
    assert "ignore_invalid_action_target" not in tool_params


def test_build_params_from_gui_project_scope_and_require_flags():
    tool = CheckEmptyStructuresTool()
    tool._param_scan_scope = _Combo(0)
    tool._param_exclude_voice = _Check(False)
    tool._param_ignore_missing_source_file = _Check(False)
    tool._param_exclude_work_units = _Check(False)
    tool._param_ignore_invalid_action_target = _Check(False)
    params = tool.build_params_from_gui(None)
    tool_params = params["tool_params"]
    assert params["target"]["mode"] == "project"
    assert tool_params["structure_scope"] == "project"
    assert tool_params["event_scope"] == "project"
    assert tool_params["require_existing_file"] is True
    assert tool_params["include_work_units"] is True
    assert tool_params["require_valid_action_target"] is True


def test_execute_delegates_to_run_and_returns_result():
    tool = CheckEmptyStructuresTool()
    seen = {}

    def fake_run(params, context):
        seen["interactive"] = getattr(context, "interactive", False)
        seen["apply_fix"] = params.get("behavior", {}).get("apply_fix")
        return ToolResult(success=True, message="from-run", items=[])

    tool.run = fake_run
    result = tool.execute(None)
    assert result.message == "from-run"
    assert seen["interactive"] is True
    assert seen["apply_fix"] is False
