"""Exercise clean_redundant through Tool.run with actual saved-project bytes and the disk journal."""
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.tools.check_streaming import authoring, transaction
from watt.tools.clean_redundant.tool import CleanRedundantTool
from watt.tools.wwu_index import ACTOR, BANKS, EVENTS
from .test_wwu_index import guid, unit


def _save(tree, file):
    ET.indent(tree, space="\t")
    data = ET.tostring(tree.getroot(), encoding="unicode", xml_declaration=True)
    file.write_bytes(data.replace("\n", "\r\n").encode("utf-8-sig"))


def _container(objects, number, name, *, looping=False):
    container = ET.SubElement(objects, "RandomSequenceContainer", Name=name, ID=guid(number), ShortID=str(number))
    properties = ET.SubElement(container, "PropertyList")
    if looping:
        ET.SubElement(properties, "Property", Name="PlayMechanismLoop", Type="bool", Value="True")
    volume = ET.SubElement(properties, "Property", Name="Volume", Type="Real64")
    ET.SubElement(ET.SubElement(volume, "ValueList"), "Value").text = "-6"
    sound = ET.SubElement(ET.SubElement(container, "ChildrenList"), "Sound",
                          Name=f"{name}_01", ID=guid(number + 1), ShortID=str(number + 1))
    ET.SubElement(sound, "Comment").text = "保留 <&> 注释"
    source = ET.SubElement(ET.SubElement(sound, "ChildrenList"), "AudioFileSource",
                           Name=f"{name}_01", ID=guid(number + 2), ShortID=str(number + 2))
    ET.SubElement(source, "Language").text = "SFX"
    ET.SubElement(source, "AudioFile").text = f"{name}_01.wav"
    ET.SubElement(ET.SubElement(sound, "ActiveSourceList"), "ActiveSource",
                  Name=source.get("Name"), ID=source.get("ID"), Platform="Linked")


def _action(parent, number, kind, target, name):
    action = ET.SubElement(parent, "Action", Name="", ID=guid(number), ShortID=str(number))
    ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Type="int16", Value=kind)
    ref = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
    ET.SubElement(ref, "ObjectRef", Name=name, ID=guid(target), WorkUnitID=guid(100))


@pytest.fixture
def disk(tmp_path, monkeypatch, request):
    monkeypatch.setattr(transaction, "get_user_data_dir", lambda: tmp_path / "journal")
    monkeypatch.setattr(authoring, "ensure_project_closed", lambda p: None)
    root = tmp_path / "Game"
    project = root / "Game.wproj"
    doc = ET.Element("WwiseDocument", Type="Project", SchemaVersion="80", WwiseVersion="v2017.1.9")
    game = ET.SubElement(ET.SubElement(doc, "ProjectInfo"), "Project", Name="Game", ID=guid(1))
    ET.SubElement(ET.SubElement(game, "LanguageList"), "Language", Name="SFX")
    folders = ET.SubElement(game, "PhysicalFolderList")
    for hierarchy in (ACTOR, EVENTS, BANKS):
        ET.SubElement(folders, "PhysicalFolder", Path=hierarchy)
        (root / hierarchy).mkdir(parents=True)
    _save(ET.ElementTree(doc), project)

    actors, children = unit(100, "Shared")
    parent = getattr(request, "param", "ActorMixer")
    if parent != "WorkUnit":
        children = ET.SubElement(ET.SubElement(children, parent, Name="Outdoor", ID=guid(101)), "ChildrenList")
    _container(children, 110, "Wind")
    _container(children, 120, "River", looping=True)
    actor = root / ACTOR / "Shared.wwu"
    _save(actors, actor)

    events, children = unit(200, "Shared", "Events")
    folder = ET.SubElement(children, "Folder", Name="Nature", ID=guid(201))
    event = ET.SubElement(ET.SubElement(folder, "ChildrenList"), "Event", Name="Play_Wind", ID=guid(202))
    actions = ET.SubElement(event, "ChildrenList")
    _action(actions, 203, "1", 110, "Wind")
    _action(actions, 204, "2", 110, "Wind")
    _action(actions, 205, "1", 120, "River")
    events_file = root / EVENTS / "Shared.wwu"
    _save(events, events_file)
    return SimpleNamespace(project=project, actor=actor, events=events_file, bank=root / BANKS / "Bank.wwu")


def _run(disk, *, ids=(110, 120), rename=True, merge=True, plan_id=None, recover=False, policy=None):
    behavior = {"backend": "wwu"}
    opts = {"project_file": str(disk.project)}
    params = {"tool_params": opts, "behavior": behavior}
    if recover:
        behavior.update(apply_fix=True, recover=True)
    else:
        params["target"] = {"mode": "ids", "ids": [guid(i) for i in ids]}
        opts.update(rename_audio=rename, apply_properties=merge)
        if plan_id:
            behavior.update(apply_fix=True, plan_id=plan_id)
    if policy is None:
        policy = PermissionPolicy(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
    tool = CleanRedundantTool()
    tool.call_waapi = tool.safe_call_waapi = Mock(side_effect=AssertionError("WWU called WAAPI"))
    return tool.run(params, SimpleNamespace(permission_policy=policy))


def _files(disk):
    return {path: path.read_bytes() for path in disk.project.parent.rglob("*") if path.is_file()}


@pytest.mark.parametrize("disk", ["WorkUnit", "ActorMixer", "Folder"], indirect=True)
@pytest.mark.parametrize("rename", [True, False])
def test_two_same_named_units_readback_and_exact_scope(disk, rename):
    before = _files(disk)
    preview = _run(disk, rename=rename)
    assert preview.success and preview.can_fix, preview.message
    assert _files(disk) == before
    plan = preview.plan
    assert Counter(c["property"] for c in plan["changes"]) == {"Unwrap": 1, "Target": 2}
    coverage = {r["guid"]: r for r in plan["coverage"]}
    assert coverage[guid(110)]["status"] == "needs_fix"
    assert coverage[guid(120)]["status"] == "skipped" and "Loop" in coverage[guid(120)]["reason"]
    assert _run(disk, rename=rename).plan["plan_id"] == plan["plan_id"]

    saved = _run(disk, rename=rename, plan_id=plan["plan_id"])
    assert saved.success and not saved.can_fix, saved.message
    assert saved.plan["transaction"] == {"status": "committed", "files": 2}
    assert saved.plan["verification"]["changes_verified"] == 3
    assert saved.plan["verification"]["work_units_written"] == 2
    after = _files(disk)
    assert after.keys() == before.keys()
    assert {p for p in before if before[p] != after[p]} == {disk.actor, disk.events}
    for file in (disk.actor, disk.events):
        assert after[file].startswith(b"\xef\xbb\xbf")
        assert guid(110).encode() not in after[file]
    name = "Wind" if rename else "Wind_01"
    actor = ET.parse(disk.actor)
    assert [c.get("ID") for c in actor.iter("RandomSequenceContainer")] == [guid(120)]
    sound = actor.find(f".//Sound[@ID='{guid(111)}']")
    assert sound.get("Name") == name and sound.get("ShortID") == "111"
    assert sound.findtext("Comment") == "保留 <&> 注释"
    assert sound.findtext("PropertyList/Property[@Name='Volume']/ValueList/Value") == "-6"
    assert sound.findtext("ChildrenList/AudioFileSource/AudioFile") == "Wind_01.wav"
    assert sound.find("ActiveSourceList/ActiveSource").get("ID") == guid(112)
    refs = {
        a.get("ID"): a.find("ReferenceList/Reference/ObjectRef").attrib for a in ET.parse(disk.events).iter("Action")
    }
    assert refs == {
        guid(203): dict(Name=name, ID=guid(111), WorkUnitID=guid(100)),
        guid(204): dict(Name=name, ID=guid(111), WorkUnitID=guid(100)),
        guid(205): dict(Name="River", ID=guid(120), WorkUnitID=guid(100)),
    }
    assert not _run(disk, rename=rename, plan_id=plan["plan_id"]).success
    assert _files(disk) == after


@pytest.mark.parametrize("mismatch", [True, False])
def test_migrated_project_requires_matching_events_schema(disk, monkeypatch, mismatch):
    from watt.tools.wwu_profiles import VERIFIED_BUILDS
    monkeypatch.setitem(VERIFIED_BUILDS, ("v2024.1.3", "8749"), "123")
    for path in (disk.project, disk.actor, disk.events):
        if mismatch and path == disk.events:
            continue
        tree = ET.parse(path)
        tree.getroot().set("SchemaVersion", "123")
        if path == disk.project:
            tree.getroot().attrib.update(WwiseVersion="v2024.1.3", WwiseBuild="8749")
        _save(tree, path)
    before = _files(disk)
    preview = _run(disk, ids=(110,))
    if mismatch:
        assert not preview.success and "Unknown Work Unit format" in preview.message
        assert _files(disk) == before
    else:
        assert preview.success, preview.message
        result = _run(disk, ids=(110,), plan_id=preview.plan["plan_id"])
        assert result.success, result.message
        assert result.plan["verification"]["work_units_written"] == 2
        for path in (disk.events, disk.actor):
            assert ET.parse(path).getroot().get("SchemaVersion") == "123"
            assert guid(110).encode() not in path.read_bytes()


@pytest.mark.parametrize("variant", ("empty", "attributes", "data", "one", "unexpected_schema"))
def test_2021_only_accepts_paired_empty_object_lists(disk, monkeypatch, variant):
    from watt.tools.wwu_profiles import VERIFIED_BUILDS
    monkeypatch.setitem(VERIFIED_BUILDS, ("v2021.1.14", "8108"), "103")
    for path in (disk.project, disk.actor, disk.events):
        tree = ET.parse(path)
        if variant != "unexpected_schema":
            tree.getroot().set("SchemaVersion", "103")
            if path == disk.project:
                tree.getroot().attrib.update(WwiseVersion="v2021.1.14", WwiseBuild="8108")
        if path == disk.actor:
            container = tree.find(".//RandomSequenceContainer")
            obj = ET.SubElement(container, "ObjectLists")
            if variant != "one":
                container.find("ChildrenList/Sound").insert(-1, ET.Element("ObjectLists"))
            if variant == "attributes":
                obj.set("Unknown", "1")
            if variant == "data":
                ET.SubElement(obj, "Unknown")
        _save(tree, path)
    before = _files(disk)
    preview = _run(disk, ids=(110,))
    assert preview.success, preview.message
    if variant == "empty":
        saved = _run(disk, ids=(110,), plan_id=preview.plan["plan_id"])
        assert saved.success, saved.message
        assert len(ET.parse(disk.actor).findall(".//Sound/ObjectLists")) == 1
    else:
        assert preview.plan["coverage"][0]["reason"] == "unsupported_object_lists"
        assert not preview.plan["changes"]
        assert _files(disk) == before


def _add_bank_reference(disk):
    banks, children = unit(300, "Bank", BANKS)
    bank = ET.SubElement(children, "SoundBank", Name="Forest", ID=guid(301))
    ET.SubElement(ET.SubElement(bank, "ObjectInclusionList"), "ObjectRef", ID=guid(110),
                  Name="Wind", WorkUnitID=guid(100), Filter="7", Origin="Manual")
    _save(banks, disk.bank)


@pytest.mark.parametrize("change", ["project", "actor", "events", "new_bank", "options", "targets"])
def test_approval_binds_files_options_and_requested_targets(disk, change):
    approval = _run(disk).plan["plan_id"]
    if change == "new_bank":
        _add_bank_reference(disk)
    elif change not in ("options", "targets"):
        path = getattr(disk, change)
        path.write_bytes(path.read_bytes() + b"<!-- external edit -->")
    before = _files(disk)
    result = _run(disk, plan_id=approval, rename=change != "options", ids=(110,) if change == "targets" else (110, 120))
    assert not result.success
    assert _files(disk) == before


@pytest.mark.parametrize("case", ["reference", "child", "wrong_unit", "stale_name", "unsupported_action",
                                  "bank", "encoded_bank"])
def test_unmigratable_references_block_deletion_and_redirects(disk, case):
    if case in ("bank", "encoded_bank"):
        _add_bank_reference(disk)
        if case == "encoded_bank":
            # The GUID prefilter must not overlook character references in an XML attribute.
            encoded = guid(110).replace("0", "&#48;", 1)
            disk.bank.write_bytes(disk.bank.read_bytes().replace(guid(110).encode(), encoded.encode()))
    else:
        events = ET.parse(disk.events)
        action = events.find(".//Action")
        ref = action.find("ReferenceList/Reference")
        if case == "reference":
            ref.set("Name", "OutputBus")
        elif case == "child":
            ref[0].attrib.update(ID=guid(111), Name="Wind_01")
        elif case == "wrong_unit":
            ref[0].set("WorkUnitID", guid(9000))
        elif case == "stale_name":
            ref[0].set("Name", "OldName")
        else:
            action.find("PropertyList/Property").set("Value", "99")
        _save(events, disk.events)
    before = _files(disk)
    result = _run(disk, ids=(110,))
    assert result.success and not result.can_fix, result.message
    assert not result.plan["changes"]
    row, = result.plan["coverage"]
    assert row["status"] == "skipped" and row["reason"] and row["blocked_references"]
    assert _files(disk) == before


def test_same_actor_file_reference_also_blocks_migration(disk):
    tree = ET.parse(disk.actor)
    ET.SubElement(tree.find(".//ActorMixer"), "ObjectRef", ID=guid(110), Name="Wind")
    _save(tree, disk.actor)
    result = _run(disk, ids=(110,))
    assert result.success and not result.can_fix and result.plan["changes"] == []
    row, = result.plan["coverage"]
    assert row["reason"] == "unsupported_reference"
    assert row["blocked_references"][0]["work_unit"] == str(disk.actor)


def test_case_insensitive_sibling_name_collision_is_not_a_safe_promotion(disk):
    actors = ET.parse(disk.actor)
    ET.SubElement(actors.find(".//ActorMixer/ChildrenList"), "Sound", ID=guid(140), Name="wIND_01")
    _save(actors, disk.actor)
    before = _files(disk)
    blocked = _run(disk, ids=(110,), rename=False)
    assert blocked.success and not blocked.can_fix and not blocked.plan["changes"]
    row, = blocked.plan["coverage"]
    assert row["status"] == "skipped" and row["reason"]
    assert _run(disk, ids=(110,), rename=True).can_fix
    assert _files(disk) == before


def test_omitted_cleanup_options_match_schema_and_unchecked_gui(disk):
    tool = CleanRedundantTool()
    params = {"behavior": {"backend": "wwu"}, "tool_params": {"project_file": str(disk.project)},
              "target": {"mode": "ids", "ids": [guid(110)]}}
    preview = tool.run(params, None)
    assert preview.success and not preview.can_fix
    assert preview.plan["options"] == {"rename_audio": False, "apply_properties": False}
    assert preview.plan["coverage"][0]["reason"] == "property_migration_required"
    explicit = _run(disk, ids=(110,), rename=False, merge=False)
    assert preview.plan["plan_id"] == explicit.plan["plan_id"]
    params["target"]["ids"] = ["invalid"]
    assert "object GUIDs" in tool.validate_params(params)[1]


def test_merge_disabled_cannot_drop_properties_and_wrong_target_type_is_not_expanded(disk):
    before = _files(disk)
    result = _run(disk, ids=(110, 111), merge=False)
    assert result.success and not result.can_fix and not result.plan["changes"]
    blocked = {row["guid"]: row["reason"] for row in result.plan["coverage"] if row["status"] == "skipped"}
    assert blocked[guid(110)] == "property_migration_required" and blocked[guid(111)]
    assert _files(disk) == before


@pytest.mark.parametrize("missing", [ACTOR, EVENTS])
def test_cleanup_requires_declared_actor_and_event_roots(disk, missing):
    doc = ET.parse(disk.project)
    folders = doc.find(".//PhysicalFolderList")
    folders.remove(folders.find(f"PhysicalFolder[@Path='{missing}']"))
    _save(doc, disk.project)
    before = _files(disk)
    assert not _run(disk).success
    assert _files(disk) == before


@pytest.mark.parametrize("hierarchy", [ACTOR, EVENTS, BANKS])
def test_undeclared_wwu_subdirectory_blocks_cleanup_under_registered_roots(disk, hierarchy):
    cache = disk.project.parent / ".cache" / "unrelated.wwu"
    cache.parent.mkdir()
    cache.write_bytes(b"out of scope")
    approval = _run(disk).plan["plan_id"]
    other = disk.project.parent / hierarchy / "Unregistered" / "External.WWU"
    other.parent.mkdir()
    section = {ACTOR: "AudioObjects", EVENTS: "Events", BANKS: "SoundBanks"}[hierarchy]
    tree, _ = unit(500, "External", section)
    _save(tree, other)
    before = _files(disk)
    assert not _run(disk).success
    assert not _run(disk, plan_id=approval).success
    assert _files(disk) == before


@pytest.mark.parametrize("case", ["valid", "missing", "duplicate", "wrong_owner", "wrong_root"])
def test_nested_event_unit_must_resolve_to_exactly_one_parent(disk, case):
    top, children = unit(250, "Top", EVENTS)
    folder = ET.SubElement(children, "Folder", Name="Outdoor", ID=guid(251))
    items = ET.SubElement(folder, "ChildrenList")
    for _ in range({"missing": 0, "duplicate": 2}.get(case, 1)):
        ET.SubElement(items, "WorkUnit", Name="Shared", ID=guid(200), PersistMode="Reference")
    _save(top, disk.events.with_name("Top.wwu"))
    nested = ET.parse(disk.events)
    nested.getroot().set("RootDocumentID", guid(999 if case == "wrong_root" else 250))
    nested.find("Events/WorkUnit").attrib.update(
        PersistMode="Nested", OwnerID=guid(999 if case == "wrong_owner" else 251))
    _save(nested, disk.events)
    before = _files(disk)
    result = _run(disk)
    assert _files(disk) == before
    if case != "valid":
        assert not result.success and not result.can_fix
        return
    assert result.success and result.can_fix, result.message
    applied = _run(disk, plan_id=result.plan["plan_id"])
    assert applied.success, applied.message
    assert {path for path, data in _files(disk).items() if data != before[path]} == {disk.actor, disk.events}
    assert guid(110).encode() not in disk.events.read_bytes()


def test_both_permissions_and_closed_project_are_required(disk, monkeypatch):
    before = _files(disk)
    approval = _run(disk).plan["plan_id"]
    for permission in ("allow_write", "allow_filesystem"):
        grants = dict(allow_write=True, allow_filesystem=True, yes=True, dry_run=False)
        grants[permission] = False
        with pytest.raises(AgentError):
            _run(disk, plan_id=approval, policy=PermissionPolicy(**grants))
    monkeypatch.setattr(authoring, "ensure_project_closed", lambda p: False)
    assert not _run(disk, plan_id=approval).success
    assert _files(disk) == before


@pytest.mark.parametrize("crash", [False, True])
def test_second_publish_failure_and_explicit_recovery_use_distinct_backups(disk, monkeypatch, crash):
    class PowerLoss(BaseException):
        pass

    before = _files(disk)
    approval = _run(disk).plan["plan_id"]
    original = transaction._publish
    targets = []

    def publish(source, target, **kwargs):
        if target in (disk.actor, disk.events):
            targets.append(target)
        if target == disk.events:
            assert disk.actor.read_bytes() != before[disk.actor]
            if crash:
                raise PowerLoss()
            raise OSError("injected Events replacement failure")
        return original(source, target, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(transaction, "_publish", publish)
        if crash:
            with pytest.raises(PowerLoss):
                _run(disk, plan_id=approval)
        else:
            result = _run(disk, plan_id=approval)
            assert not result.success and "injected" in result.message
            assert _files(disk) == before
    assert targets[:2] == [disk.actor, disk.events]
    if crash:
        assert disk.actor.read_bytes() != before[disk.actor]
        assert disk.events.read_bytes() == before[disk.events]
        recovery = _run(disk, recover=True)
        assert recovery.success, recovery.message
        assert recovery.plan["recovery"]["status"] == "rolled_back"
        assert recovery.plan["recovery"]["files"] == 1
    assert _files(disk) == before
    assert _run(disk, recover=True).plan["recovery"]["status"] == "none"
    assert not _run(disk, plan_id=approval).success
    assert _files(disk) == before
    assert _run(disk, plan_id=_run(disk).plan["plan_id"]).success


def test_reference_created_during_publish_rolls_back_both_wwus_and_preserves_external_bank(disk, monkeypatch):
    before = _files(disk)
    approval = _run(disk).plan["plan_id"]
    original = transaction._publish
    created = []

    def publish(source, target, **kwargs):
        original(source, target, **kwargs)
        if target == disk.events and not created:
            assert all(path.read_bytes() != before[path] for path in (disk.actor, disk.events))
            _add_bank_reference(disk)
            created.append(disk.bank.read_bytes())

    monkeypatch.setattr(transaction, "_publish", publish)
    result = _run(disk, plan_id=approval)
    assert not result.success and created
    assert _files(disk) == {**before, disk.bank: created[0]}
    assert _run(disk, recover=True).plan["recovery"]["status"] == "none"
