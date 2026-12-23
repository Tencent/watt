"""In-memory Wwise 2017 readback. No authoring process or project is required."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from watt.tools.event_targets import is_global_action
from watt.tools.smart_reference_copy.tool import ScanPlan, SmartReferenceCopyTool
from watt.tools.threading import ToolExecutionError


@pytest.fixture(autouse=True)
def _flat_copy(monkeypatch):
    monkeypatch.setenv("WATT_SRC_FLAT_COPY", "1")


def _id(n):
    return f"{{ABCDEFAB-1234-4567-8901-{n:012d}}}"


def test_soundbank_names_are_reserved_across_folders_and_reset_for_apply():
    tool = SmartReferenceCopyTool()
    plan = ScanPlan()
    tool.safe_call_waapi = MagicMock(return_value={"return": [
        {"type": "SoundBank", "name": "Game", "id": _id(1)},
        {"type": "SoundBank", "name": "GAME_COPY", "id": _id(2)},
        {"type": "Folder", "name": "Game_Copy_2", "id": _id(3)},
    ]})
    tool._bank_inventory(plan)
    tool._find_existing_child_id = MagicMock(return_value="")
    for _ in range(2):
        reserved = plan.reserved_names()
        for parent, suffix in (("A", 2), ("B", 3)):
            assert tool._make_unique_child_name(parent, "Game", "SoundBank", reserved=reserved) == f"Game_Copy_{suffix}"
        assert tool._make_unique_child_name("A", "Game", "Sound", reserved=reserved) == "Game"
    tool.safe_call_waapi.assert_called_once()


ACTOR, CLONE, EXTERNAL, EXTRA = map(_id, (1, 2, 3, 4))
EVENT, BANK = _id(10), _id(20)
NEW_EVENT, NEW_BANK = _id(100), _id(200)
EVENT_PARENT, BANK_PARENT = r"\Events\New", r"\SoundBanks\New"


def _object(key, kind, name, parent):
    return {"id": key, "name": name, "type": kind, "path": f"{parent}\\{name}"}


def _action(key, event, target, kind=1):
    item = {"id": key, "type": "Action", "parent": {"id": event}, "@ActionType": kind}
    if target:
        item["@Target"] = {"id": target}
    return item


class _Authoring:
    def __init__(self, fault=""):
        self.fault = fault
        self.actor = _object(ACTOR, "Sound", "Hit", r"\Actor-Mixer Hierarchy\Old")
        event = _object(EVENT, "Event", "Play", r"\Events\Old")
        bank = _object(BANK, "SoundBank", "Game", r"\SoundBanks\Old")
        self.objects = {EVENT: event, BANK: bank}
        self.actions = {EVENT: [_action(_id(11), EVENT, ACTOR.lower()), _action(_id(12), EVENT, EXTERNAL),
                                _action(_id(13), EVENT, None, 3)]}
        self.inclusions = {BANK: [{"object": EVENT.lower(), "filter": ["events", "structures"]},
                                  {"object": EXTERNAL, "filter": ["media"]}]}
        self.plan = ScanPlan(source_objects=[self.actor], object_by_id={ACTOR: self.actor},
                             related_events=[event], event_by_id={EVENT: event}, event_actions=deepcopy(self.actions),
                             related_banks=[bank], bank_by_id={BANK: bank}, bank_inclusions=deepcopy(self.inclusions))
        self.calls = []
        self.writes = []
        self.undo = MagicMock()
        tool = self.tool = SmartReferenceCopyTool()
        tool.begin_undo_group = MagicMock(return_value=self.undo)
        tool._resolve_cli_source_objects = lambda *args: [self.actor]
        tool._build_scan_plan = lambda *args, **kwargs: self.plan
        tool._validate_target_paths = MagicMock()
        tool._copy_actor_roots = self.copy_actors
        tool.safe_call_waapi = self.read
        tool._write_waapi = self.write

    def copy_actors(self, plan, params, mapping, *args):
        if self.fault != "missing_actor":
            mapping[ACTOR] = CLONE

    def run(self):
        return self.tool.run({"behavior": {"apply_fix": True}, "tool_params": {
            "event_parent_path": EVENT_PARENT, "bank_parent_path": BANK_PARENT,
        }}, None)

    def read(self, procedure, args):
        self.calls.append((procedure, args))
        if procedure.endswith("getInclusions"):
            key = args["soundbank"]
            if self.fault == "unreadable_before" or (self.fault == "unreadable_after" and self.replacements):
                return None
            return {"inclusions": deepcopy(self.inclusions[key])}
        assert procedure.endswith("object.get")
        if "path" in args["from"]:
            parent = args["from"]["path"][0]
            if self.fault == "existing_bank" and parent == BANK_PARENT:
                return {"return": [{"id": NEW_BANK.lower()}]}
            if self.fault == "existing_event" and parent == EVENT_PARENT:
                return {"return": [{"id": NEW_EVENT.lower()}]}
            return {"return": []}
        ids = args["from"]["id"]
        if "transform" in args:
            if NEW_EVENT in ids and self.fault == "event_read_error":
                return None
            children = [a for key in ids for a in self.actions[key]]
            if NEW_EVENT in ids and self.fault == "partial_actions":
                children = children[:-1]
            return {"return": deepcopy(children[::-1])}
        results = []
        for key in ids:
            obj = self.objects[key]
            count = len(self.actions.get(key, []))
            if self.fault == "partial_header" and key == NEW_EVENT:
                count += 1
            results.append(dict(obj, childrenCount=count))
        return {"return": results}

    @property
    def replacements(self):
        return [args for proc, args in self.writes if proc.endswith("setInclusions")]

    def write(self, procedure, args):
        self.writes.append((procedure, deepcopy(args)))
        if procedure.endswith("object.create") and args["type"] == "Event":
            if self.fault == "source_event":
                return {"id": EVENT.lower()}
            key = _id(100 + sum(k not in self.plan.event_actions for k in self.actions))
            self.objects[key] = _object(key, "Event", args["name"], args["parent"])
            self.actions[key] = []
            return {"id": key.lower()}
        if procedure.endswith("object.create"):
            assert args["type"] == "Action"
            parent = args["parent"]
            actions = self.actions[parent]
            index = len(actions)
            if self.fault == "action_failed" and index == 1:
                return None
            key = _id(1000 + len(self.actions) * 10 + index)
            action = _action(key, parent, args.get("@Target"), args["@ActionType"])
            if self.fault == "wrong_target" and index == 0 and parent == NEW_EVENT:
                action["@Target"] = {"id": ACTOR}
            if self.fault == "swapped" and index < 2:
                action["@Target"] = {"id": [EXTERNAL, CLONE][index]}
            if self.fault == "wrong_kind" and index == 1:
                action["@ActionType"] = 2
            if self.fault == "incomplete_target" and index == 1:
                action.pop("@Target")
            actions.append(action)
            if self.fault == "extra_action" and index == 2:
                actions.append(_action(_id(999), parent, EXTRA))
            if self.fault == "cancel_action":
                self.tool.cancel()
            return {"id": key}
        if procedure.endswith("object.copy"):
            assert args["object"] == BANK
            if self.fault == "source_bank":
                return {"id": BANK}
            self.objects[NEW_BANK] = _object(NEW_BANK, "SoundBank", "Game", BANK_PARENT)
            self.inclusions[NEW_BANK] = deepcopy(self.inclusions[BANK])
            if self.fault == "unexpected_existing":
                self.inclusions[NEW_BANK].append({"object": EXTRA, "filter": ["media"]})
            if self.fault == "empty_copy":
                self.inclusions[NEW_BANK] = []
            return {"id": NEW_BANK}
        assert procedure.endswith("setInclusions") and args["operation"] == "replace"
        assert args["soundbank"] == NEW_BANK
        if self.fault == "silent":
            return {}
        if self.fault == "rejected":
            return None
        if self.fault == "locked":
            raise RuntimeError("locked")
        items = deepcopy(args["inclusions"])
        if self.fault == "extra_inclusion":
            items.append({"object": EXTRA, "filter": ["events"]})
        if self.fault == "missing_inclusion":
            items.pop()
        if self.fault == "wrong_filters":
            items[0]["filter"].remove("events")
        if self.fault == "duplicate_inclusion":
            items.append(items[0])
        for item in items:
            item["filter"].reverse()
            item["object"] = item["object"].lower()
        self.inclusions[NEW_BANK] = items[::-1]
        if self.fault == "cancel_bank":
            self.tool.cancel()
        return {}


@pytest.mark.parametrize("fault", ["", "empty_copy"])
def test_reordered_readback_preserves_external_references_and_global_action(fault):
    authoring = _Authoring(fault)
    result = authoring.run()
    assert result.success and [row.status for row in result.items] == ["Copied", "Copied"]
    assert [row.target_id for row in result.items] == [NEW_EVENT, NEW_BANK]
    assert [a.get("@Target") for a in authoring.actions[NEW_EVENT]] == [{"id": CLONE}, {"id": EXTERNAL}, None]
    assert authoring.replacements[0]["inclusions"] == [
        {"object": NEW_EVENT, "filter": ["events", "structures"]}, {"object": EXTERNAL, "filter": ["media"]}]
    assert authoring.inclusions[BANK] == authoring.plan.bank_inclusions[BANK]
    assert authoring.actions[EVENT] == authoring.plan.event_actions[EVENT]
    authoring.undo.end_group.assert_called_once()


@pytest.mark.parametrize("fault", [
    "wrong_target", "swapped", "wrong_kind", "incomplete_target", "extra_action", "partial_actions",
    "partial_header", "event_read_error", "action_failed", "source_event", "existing_event", "missing_actor",
])
def test_bad_event_never_becomes_a_bank_redirect(fault):
    authoring = _Authoring(fault)
    result = authoring.run()
    assert not result.success and [row.status for row in result.items] == ["Failed", "Failed"]
    assert EVENT in result.items[0].detail
    assert not any(proc.endswith("object.copy") for proc, args in authoring.writes)
    assert authoring.actions[EVENT] == authoring.plan.event_actions[EVENT]
    if fault == "wrong_target":
        assert NEW_EVENT in result.items[0].detail and CLONE in result.items[0].detail
    if fault == "missing_actor":
        assert not authoring.writes


@pytest.mark.parametrize("fault", [
    "silent", "rejected", "locked", "unreadable_after", "extra_inclusion", "missing_inclusion",
    "wrong_filters", "duplicate_inclusion", "unexpected_existing", "source_bank", "existing_bank", "unreadable_before",
])
def test_bad_bank_readback_reports_partial_failure_and_keeps_original(fault):
    authoring = _Authoring(fault)
    result = authoring.run()
    assert not result.success and [row.status for row in result.items] == ["Copied", "Failed"]
    assert BANK in result.items[1].detail
    assert authoring.inclusions[BANK] == authoring.plan.bank_inclusions[BANK]
    if fault in {"unexpected_existing", "source_bank", "existing_bank", "unreadable_before"}:
        assert not authoring.replacements
    if fault == "extra_inclusion":
        assert EXTRA in result.items[1].detail


@pytest.mark.parametrize("fault", ["cancel_action", "cancel_bank"])
def test_cancelled_copy_stops_writes_and_keeps_auditable_rows(fault):
    authoring = _Authoring(fault)
    result = authoring.run()
    assert not result.success and result.message == "task_cancelled"
    assert len(result.items) == 2
    if fault == "cancel_action":
        assert len(authoring.writes) == 2 and not authoring.replacements
        assert result.items[0].status == "Failed" and result.items[0].target_id == NEW_EVENT
    else:
        assert result.items[0].status == "Copied" and result.items[1].target_id == NEW_BANK
    assert result.items[1].status == "Failed"
    authoring.undo.end_group.assert_called_once()


def test_changed_source_actions_do_not_create_event_or_bank():
    authoring = _Authoring()
    authoring.actions[EVENT][1]["@Target"] = {"id": EXTRA}
    result = authoring.run()
    assert not result.success and not authoring.writes
    assert EXTRA in result.items[0].detail


def test_verification_batches_multiple_events_and_keeps_only_successful_copies():
    authoring = _Authoring("wrong_target")
    event = _object(_id(30), "Event", "Second", r"\Events\Old")
    authoring.objects[event["id"]] = event
    authoring.plan.related_events.append(event)
    authoring.plan.event_by_id[event["id"]] = event
    authoring.actions[event["id"]] = [_action(_id(31), event["id"], ACTOR)]
    authoring.plan.event_actions = deepcopy(authoring.actions)
    result = authoring.run()
    assert not result.success and [row.status for row in result.items] == ["Failed", "Copied", "Failed"]
    batches = [args["from"]["id"] for proc, args in authoring.calls
               if "transform" in args and "id" in args["from"]]
    assert batches == [[EVENT, _id(30)], [NEW_EVENT, _id(101)]]


@pytest.mark.parametrize("response", [None, {}, {"inclusions": None}, {"inclusions": [{"object": EVENT}]},
                                      {"inclusions": [{"object": EVENT, "filter": ["bogus"]}]}])
def test_failed_read_is_never_an_empty_inclusion_list(response):
    tool = SmartReferenceCopyTool()
    tool.safe_call_waapi = MagicMock(return_value=response)
    with pytest.raises(ToolExecutionError):
        tool._get_bank_inclusions(BANK)


def test_returning_source_actor_guid_never_renames_or_references_it():
    authoring = _Authoring()
    tool = authoring.tool
    authoring.plan.roots = [authoring.actor]
    del tool._copy_actor_roots
    tool._write_waapi = MagicMock(return_value={"id": ACTOR.lower()})
    result = authoring.run()
    assert not result.success and all(row.status == "Failed" for row in result.items)
    tool._write_waapi.assert_called_once()
    assert tool._write_waapi.call_args.args[0].endswith("object.copy")


def test_no_mapping_is_published_for_an_incomplete_copied_subtree():
    authoring = _Authoring()
    authoring.plan.source_objects.append(_object(_id(9), "Sound", "Child", authoring.actor["path"]))
    authoring.tool.safe_call_waapi = MagicMock(return_value={"return": []})
    mapping = {}
    with pytest.raises(ValueError, match="Missing Actor copy"):
        authoring.tool._map_copied_subtree(
            authoring.actor, _object(CLONE, "Sound", "Hit", r"\Actor-Mixer Hierarchy\New"),
            authoring.plan, mapping)
    assert mapping == {}


def test_bulk_resolution_handles_guid_aliases_and_rejects_missing_references():
    authoring = _Authoring()
    authoring.tool.safe_call_waapi = MagicMock(return_value={"return": [authoring.actor]})
    rows = authoring.tool._get_objects_by_ids({ACTOR, ACTOR.lower()}, ["id"])
    assert rows[ACTOR] == rows[ACTOR.lower()] == authoring.actor
    assert authoring.tool.safe_call_waapi.call_args.args[1]["from"]["id"] == [ACTOR]
    with pytest.raises(ToolExecutionError, match="Unverified references"):
        authoring.tool._get_objects_by_ids({ACTOR, EXTERNAL}, ["id"])


def test_waapi_transport_failure_preserves_already_created_ids():
    authoring = _Authoring()
    tool = authoring.tool
    del tool._write_waapi
    tool.call_waapi = MagicMock(side_effect=[{"id": NEW_EVENT}, Exception("disconnected")])
    result = authoring.run()
    assert not result.success and result.items[0].target_id == NEW_EVENT
    assert "disconnected" in result.items[0].detail
    authoring.undo.end_group.assert_called_once()


@pytest.mark.parametrize("fault", ["", "mismatch", "missing", "partial_create", "source_changed"])
@pytest.mark.parametrize("kind", [1, 2])
@pytest.mark.parametrize("version", ["2017.1.9", "2018.1", "2019.1", "2019.2"])
def test_legacy_play_and_stop_omit_defaults_but_recheck_every_source_property(fault, kind, version):
    authoring = _Authoring()
    tool = authoring.tool
    tool._context = SimpleNamespace(wwise_version=version, output_all=False)
    tool.t = lambda key, *args: key
    defaults = {"@Volume": 0., "@Scope": 0, "@FadeTime": 0., "@Delay": 0.}
    first = authoring.actions[EVENT][0]
    first["@ActionType"] = kind
    first.update(defaults)
    authoring.plan.event_actions[EVENT][0] = deepcopy(first)
    if fault == "source_changed":
        first["@Delay"] = 1.
    attempted = []

    def write(proc, args):
        reply = authoring.write(proc, args)
        if args.get("type") == "Action" and args.get("@Target") == CLONE:
            attempted.append(args)
            action = authoring.actions[NEW_EVENT][0]
            action.update(defaults)
            if fault == "partial_create":
                raise ToolExecutionError("invalid_property")
            if fault == "mismatch":
                action["@Volume"] = 1.
            if fault == "missing":
                action.pop("@Scope")
        return reply

    tool._write_waapi = write
    result = authoring.run()
    if fault == "source_changed":
        assert not result.success and not authoring.writes
        return
    assert attempted == [{"parent": NEW_EVENT, "type": "Action", "name": "", "@ActionType": kind, "@Target": CLONE}]
    if not fault:
        assert result.success and authoring.replacements
    else:
        assert not result.success and not authoring.replacements
        detail = result.items[0].detail
        if fault == "partial_create":
            assert "smart_reference_copy_partial_action" in detail and "invalid_property" in detail
            assert authoring.actions[NEW_EVENT][0]["id"] in detail
        else:
            assert ("@Volume" if fault == "mismatch" else "@Scope") in detail


@pytest.mark.parametrize("version,kind", [("2017", 1), ("2018", 2), ("2019", 2), ("2021", 1), ("2022.1", 1)])
def test_action_creation_preserves_nondefaults_and_later_versions(version, kind):
    tool = SmartReferenceCopyTool()
    tool._context = SimpleNamespace(wwise_version=version)
    source = _action(_id(11), EVENT, ACTOR, kind)
    source.update({"@Volume": 0., "@Scope": 0, "@FadeTime": 1.5, "@Delay": .25})
    prepared, _, _ = tool._prepare_actions([source], {ACTOR}, {ACTOR: CLONE})
    args, signature = prepared[0]
    assert args["@FadeTime"] == 1.5 and args["@Delay"] == .25
    assert ("@Volume" in args) == ("@Scope" in args) == (int(version[:4]) >= 2021)
    assert len(signature[2]) == 4


def test_zero_values_for_other_2017_actions_are_never_assumed_to_be_defaults():
    tool = SmartReferenceCopyTool()
    tool._context = SimpleNamespace(wwise_version="2017")
    properties = {"@Volume": 0., "@Scope": 0, "@FadeTime": 0., "@Delay": 0.}
    for kind in range(3, 43):
        source = _action(_id(11), EVENT, None if is_global_action(kind) else ACTOR, kind)
        source.update(properties)
        prepared, _, _ = tool._prepare_actions([source], {ACTOR}, {ACTOR: CLONE})
        args, signature = prepared[0]
        assert {k: args[k] for k in properties} == dict(signature[2]) == properties


@pytest.mark.parametrize("fault", [
    "", "error", "rejected", "silent", "wrong_guid", "missing", "duplicate", "cancelled",
    "reused_id", "wrong_parent", "empty_name",
])
def test_descendant_rename_is_required_before_publishing_actor_mapping(fault):
    authoring = _Authoring()
    tool = authoring.tool
    del tool._copy_actor_roots
    authoring.actor["type"] = "ActorMixer"
    authoring.plan.roots = [authoring.actor]
    child = _object(_id(9), "Sound", "Old", authoring.actor["path"])
    authoring.plan.source_objects.append(child)
    authoring.plan.object_by_id[child["id"]] = child
    destination = r"\Actor-Mixer Hierarchy\New"
    root = _object(CLONE, "ActorMixer", "Hit", destination)
    clone = _object(EXTRA, "Sound", "Old", root["path"])
    clone["parent"] = {"id": ACTOR if fault == "wrong_parent" else CLONE}
    names = []

    def write(proc, args):
        if proc.endswith("object.copy") and args["object"] == ACTOR:
            return {"id": CLONE}
        if proc.endswith("setName"):
            names.append(args)
            assert args == {"object": EXTRA, "value": "New"}
            if fault == "error":
                raise ToolExecutionError("locked")
            if fault != "silent":
                clone["name"] = args["value"]
            if fault == "cancelled":
                tool.cancel()
            return {"error": "rejected"} if fault == "rejected" else {}
        return authoring.write(proc, args)

    def read(proc, args):
        ids = args.get("from", {}).get("id", [])
        if ids == [CLONE]:
            if args.get("transform"):
                return {"return": [dict(clone, id=ACTOR if fault == "reused_id" else EXTRA)]}
            return {"return": [root]}
        if ids == [EXTRA]:
            if names and fault in ("wrong_guid", "missing", "duplicate"):
                return {"return": {"wrong_guid": [dict(clone, id=EXTERNAL)],
                                   "missing": [], "duplicate": [clone, clone]}[fault]}
            return {"return": [clone]}
        return authoring.read(proc, args)

    tool._write_waapi = write
    tool.safe_call_waapi = read
    result = tool.run({"behavior": {"apply_fix": True}, "tool_params": {
        "actor_parent_path": destination, "event_parent_path": EVENT_PARENT,
        "bank_parent_path": BANK_PARENT, "search": "Old", "replace": "" if fault == "empty_name" else "New",
    }}, None)
    row = result.items[0]
    assert row.item_type == "Actor-Mixer Root" and row.target_id == CLONE
    assert row.source_id == ACTOR and row.target_path == root["path"]
    authoring.undo.end_group.assert_called_once()
    if not fault:
        assert result.success and row.status == "Copied" and authoring.replacements
        return
    assert not result.success and all(item.status == "Failed" for item in result.items)
    assert not authoring.writes  # no dependent Event or SoundBank was created
    if fault != "reused_id":
        assert child["id"] in row.detail and EXTRA in row.detail
    assert len(names) == int(fault not in ("reused_id", "wrong_parent", "empty_name"))


def test_failed_action_and_failed_diagnostics_keep_primary_error_without_retry(monkeypatch):
    from unittest.mock import Mock

    tool = SmartReferenceCopyTool()
    create = Mock(side_effect=RuntimeError("create reply lost"))
    read = Mock(side_effect=OSError("read failed"))
    monkeypatch.setattr(tool, "_write_waapi", create)
    monkeypatch.setattr(tool, "_source_actions_by_owner", read)
    with pytest.raises(ValueError, match="readback failed: OSError") as caught:
        tool._create_action(EVENT, {}, None)
    assert "create reply lost" in str(caught.value)
    assert isinstance(caught.value.__cause__, RuntimeError)
    create.assert_called_once()
    read.assert_called_once()
