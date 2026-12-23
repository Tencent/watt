"""Bounded live reads and the equivalent saved Wwise 2017.1 Event paths."""
import csv
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import pytest

from watt.agent.artifacts import ArtifactManager
from watt.tools.base_tool import ToolContext
from watt.tools.export_list import snapshot
from watt.tools.export_list.tool import ExportListTool


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


def _node(kind, n, name, unit, parent=None, **options):
    return {"id": guid(n), "type": kind, "name": name, "path": "\\" + name,
            "workunit": {"id": guid(unit)}, "parent": {"id": guid(parent)} if parent else None, **options}


def _events():
    return [
        _node("WorkUnit", 1, "Top", 1),
        _node("Folder", 2, "Folder", 1, 1),
        _node("WorkUnit", 3, "Nested", 3, 2),
        _node("Event", 4, "Play", 3, 3, childrenCount=1),
        _node("Action", 8, "", 3, 4, **{"@ActionType": 1, "@Target": {"name": "Explosion"}}),
        _node("Folder", 5, "Folder_extra", 1, 1),
        _node("Event", 6, "Other", 1, 5, childrenCount=0),
    ]


def _bank(n=20, name="Main"):
    return _node("SoundBank", n, name, 10, notes="notes")


def _inc(n, *filters):
    return {"object": guid(n), "filter": list(filters or ["events", "media", "structures"])}


def _setup(tmp_path=None):
    tool = ExportListTool()
    artifacts = ArtifactManager(tmp_path) if tmp_path else None
    tool.set_context(ToolContext(headless=True, artifact_manager=artifacts))
    tool.log = Mock()
    tool.update_progress = Mock()
    return tool, artifacts


def _live(tool, refs, events=None, banks=None):
    events = events if events is not None else _events()
    banks = banks or [_bank()]
    calls = []

    def read(uri, args):
        calls.append((uri, args))
        if uri == "ak.wwise.core.soundbank.getInclusions":
            return refs.get(args["soundbank"])
        assert uri == "ak.wwise.core.object.get"
        if "path" in args["from"]:
            data = events if args["from"]["path"] == ["\\Events"] else banks
            assert args["transform"][0] == {"select": ["descendants"]}
            start, size = args["transform"][1]["range"]
            return {"return": data[start:start + size]}
        # Non-Event inclusion definitions come back out of order.
        return {"return": [{"id": value, "name": value, "type": "Sound"}
                           for value in reversed(args["from"]["id"]) if value != guid(999)]}

    tool.safe_call_waapi = read
    return calls


def _run(tool, kind="events", project=None, fmt="csv", save=False):
    params = {"target": {"mode": "project"}, "tool_params": {"export_type": kind, "format": fmt}}
    if project:
        params["behavior"] = {"backend": "wwu"}
        params["tool_params"]["project_file"] = str(project)
    return tool.run(params, SimpleNamespace(interactive=not save, page=None))


def test_live_paging_batches_actions_and_non_event_references(monkeypatch):
    monkeypatch.setattr(snapshot, "PAGE_SIZE", 3)
    tool, _ = _setup()
    refs = [_inc(2), _inc(4)] + [_inc(i, "media") for i in range(100, 303)]
    calls = _live(tool, {guid(20): {"inclusions": refs}})
    result = _run(tool)
    assert result.success and not result.plan["exclusions_checked"]
    assert result.plan["summary"]["direct"] == result.plan["summary"]["indirect"] == 1
    assert result.plan["summary"]["cross_work_units"] == 1
    assert len(calls) == 3 + 1 + 1 + 3
    assert [len(args["from"]["id"]) for _, args in calls if "id" in args.get("from", {})] == [100, 100, 3]
    other, play = result.items
    assert other["has_banks"] is False and play["banks"] == "Main"
    assert play["direct_banks"] == play["indirect_banks"] == ["Main"]
    assert play["structure"] == "1:Explosion" and not play["issues"]
    assert guid(1) in play["cross_work_units"][0] and guid(3) in play["cross_work_units"][0]
    assert guid(2) in play["via"][0]
    assert result.row_func(play)[:4] == ["Play", "\\Play", "1:Explosion", "Main"]
    assert len(result.headers) == len(result.row_func(play))


def test_live_bank_rows_keep_declared_objects_and_distinguish_filtered_events():
    tool, _ = _setup()
    refs = [_inc(2), _inc(6, "media"), _inc(101, "structures")]
    _live(tool, {guid(20): {"inclusions": refs}})
    result = _run(tool, "soundbanks")
    row = result.items[0]
    assert row["direct_events"] == [] and row["indirect_events"] == ["Play"]
    assert row["excluded_events"] == ["Other"]
    assert row["inclusions"] == ["Folder (Folder)", "Other (Event)", guid(101) + " (Sound)"]
    assert result.row_func(row)[:4] == ["Main", "\\Main", "notes", "3"]
    assert len(result.headers) == len(result.row_func(row))


def test_live_invalid_inclusions_ambiguity_and_empty_responses_are_visible():
    tool, _ = _setup()
    banks = [_bank(), _bank(21, "Also"), _bank(22, "Follow")]
    events = _events() + [_node("Folder", 2, "Another", 1, 1)]
    _live(tool, {guid(20): {"inclusions": [_inc(2), _inc(999)]},
                 guid(21): {"inclusions": [{"object": guid(6)}]}}, events, banks)
    result = _run(tool)
    assert result.success and all(row["has_banks"] is None for row in result.items)
    assert result.plan["summary"]["unreferenced"] == 0
    notes = " ".join(result.plan["issues"])
    for token in ("ambiguous_definition", "unresolved_reference", "unresolved_filter", "inclusions_unavailable"):
        assert token in notes
    assert guid(999) in notes and "Follow" in notes


def test_distinct_same_name_banks_remain_distinct_by_guid():
    tool, _ = _setup()
    _live(tool, {guid(20): {"inclusions": [_inc(2)]}, guid(21): {"inclusions": [_inc(4)]}},
          banks=[_bank(), _bank(21)])
    row = _run(tool).items[1]
    assert guid(20) in row["indirect_banks"][0]
    assert guid(21) in row["direct_banks"][0]


def test_paging_failure_and_cancellation_never_export_a_partial_table(monkeypatch):
    monkeypatch.setattr(snapshot, "PAGE_SIZE", 2)
    tool, _ = _setup()
    tool._save_export_dialog = Mock()
    page = {"return": _events()[:2]}
    tool.safe_call_waapi = Mock(side_effect=[page, page])
    assert not _run(tool, save=True).success

    def stop(uri, args):
        tool.cancel()
        return page

    tool.safe_call_waapi = Mock(side_effect=stop)
    assert not _run(tool, save=True).success
    tool.safe_call_waapi.assert_called_once()
    tool._save_export_dialog.assert_not_called()


def _unit(folder, section, n, name, nested=False):
    doc = ET.Element("WwiseDocument", Type="WorkUnit", ID=guid(n), SchemaVersion="80")
    unit = ET.SubElement(ET.SubElement(doc, section), "WorkUnit", ID=guid(n), Name=name,
                         PersistMode="Nested" if nested else "Standalone")
    if nested:
        doc.set("RootDocumentID", guid(1))
        unit.set("OwnerID", guid(2))
    return ET.ElementTree(doc), ET.SubElement(unit, "ChildrenList"), folder / section / (name + ".wwu")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.tools.wwu_index.get_cache_dir", lambda: tmp_path / "cache")
    doc = ET.Element("WwiseDocument", Type="Project", SchemaVersion="80", WwiseVersion="v2017.1.9")
    p = ET.SubElement(ET.SubElement(doc, "ProjectInfo"), "Project")
    folders = ET.SubElement(p, "PhysicalFolderList")
    for section in ("Events", "SoundBanks"):
        (tmp_path / section).mkdir()
        ET.SubElement(folders, "PhysicalFolder", Path=section)
    file = tmp_path / "Mini.wproj"
    ET.ElementTree(doc).write(file)
    top, children, dest = _unit(tmp_path, "Events", 1, "Top")
    folder = ET.SubElement(children, "Folder", ID=guid(2), Name="Folder")
    ET.SubElement(ET.SubElement(folder, "ChildrenList"), "WorkUnit", ID=guid(3), Name="Nested",
                  PersistMode="Reference")
    ET.SubElement(children, "Event", ID=guid(6), Name="Other")
    top.write(dest)
    nested, children, dest = _unit(tmp_path, "Events", 3, "Nested", True)
    event = ET.SubElement(children, "Event", ID=guid(4), Name="Play")
    action = ET.SubElement(ET.SubElement(event, "ChildrenList"), "Action", ID=guid(8))
    ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Value="1")
    ref = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
    ET.SubElement(ref, "ObjectRef", Name="Explosion", ID=guid(50), WorkUnitID=guid(100))
    nested.write(dest)
    banks, children, dest = _unit(tmp_path, "SoundBanks", 10, "Banks")
    bank = ET.SubElement(children, "SoundBank", ID=guid(20), Name="Main")
    ET.SubElement(bank, "Comment").text = "notes"
    refs = ET.SubElement(bank, "ObjectInclusionList")
    ET.SubElement(refs, "ObjectRef", ID=guid(2), WorkUnitID=guid(1), Filter="7")
    banks.write(dest)
    return file


@pytest.mark.parametrize("kind,fmt", [("events", "csv"), ("soundbanks", "xlsx")])
def test_offline_nested_workunit_export_keeps_legacy_columns_and_artifacts(project, tmp_path, kind, fmt):
    tool, artifacts = _setup(tmp_path / "artifacts")
    tool.safe_call_waapi = Mock(side_effect=AssertionError("No live queries during WWU export"))
    result = _run(tool, kind, project, fmt=fmt, save=True)
    assert result.success and result.plan["read_only"] and result.plan["exclusions_checked"]
    assert result.plan["summary"]["unreferenced"] == 1
    assert len(artifacts.to_list()) == 1
    path = artifacts.to_list()[0]["path"]
    if kind == "events":
        _, play = result.items
        assert play["path"] == r"\Events\Top\Folder\Nested\Play"
        assert play["direct_banks"] == [] and play["indirect_banks"] == ["Main"]
        with open(path, encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        assert rows[2][:4] == ["Play", play["path"], "1:Explosion", "Main"]
    else:
        assert result.items[0]["indirect_events"] == ["Play"]
        with ZipFile(path) as workbook:
            sheet = workbook.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "Play" in sheet and "notes" in sheet and guid(3) in sheet
    assert _run(tool, kind, project).plan["index"]["parsed"] == 0
    tool.safe_call_waapi.assert_not_called()


@pytest.mark.parametrize("mutation", ["exclusion", "wrong_unit", "filter", "missing", "ambiguous", "orphan"])
def test_saved_exclusion_and_unknown_definitions_are_never_confirmed_as_included(project, mutation):
    file = project.parent / "SoundBanks" / "Banks.wwu"
    tree = ET.parse(file)
    node = tree.find(".//ObjectRef")
    if mutation == "exclusion":
        excluded = ET.SubElement(tree.find(".//SoundBank"), "ObjectExclusionList")
        ET.SubElement(excluded, "ObjectRef", ID=guid(4), WorkUnitID=guid(3))
    elif mutation == "wrong_unit":
        node.set("WorkUnitID", guid(3))
    elif mutation == "filter":
        node.set("Filter", "8")
    elif mutation == "missing":
        node.set("ID", guid(333))
    elif mutation == "ambiguous":
        file = project.parent / "Events" / "Top.wwu"
        tree = ET.parse(file)
        ET.SubElement(tree.find(".//ChildrenList"), "Folder", ID=guid(2), Name="Duplicated")
    else:
        file = project.parent / "Events" / "Nested.wwu"
        tree = ET.parse(file)
        tree.find(".//WorkUnit").set("OwnerID", guid(33))
    tree.write(file)
    tool, _ = _setup()
    result = _run(tool, project=project)
    if mutation == "orphan":
        assert not result.success and not result.items
        return
    row = result.items[1]
    assert not row["direct_banks"] and not row["indirect_banks"]
    if mutation == "exclusion":
        assert row["excluded_banks"] == ["Main"] and row["has_banks"] is False
    else:
        assert row["has_banks"] is None and result.plan["issues"]


def test_wwu_rejects_apply_or_missing_project_before_query(project):
    tool, _ = _setup()
    tool.safe_call_waapi = Mock()
    params = {"behavior": {"backend": "wwu", "apply_fix": True}, "tool_params": {"project_file": str(project)}}
    assert not tool.run(params, None).success
    assert not tool.run({"behavior": {"backend": "wwu"}}, None).success
    tool.safe_call_waapi.assert_not_called()


@pytest.mark.parametrize("mask,includes", [(0, False), (3, True), (4, False), (6, False), (7, True)])
def test_2017_filter_masks_agree_with_get_inclusions(project, mask, includes):
    file = project.parent / "SoundBanks" / "Banks.wwu"
    tree = ET.parse(file)
    tree.find(".//ObjectRef").set("Filter", str(mask))
    tree.write(file)
    tool, _ = _setup()
    result = _run(tool, project=project)
    assert result.success and not result.plan["issues"]
    assert result.items[1]["has_banks"] is includes
    assert result.items[1]["excluded_banks"] == ([] if includes else ["Main"])


def test_conflicting_root_id_blocks_only_unverified_cross_unit_paths(project):
    file = project.parent / "Events" / "Nested.wwu"
    tree = ET.parse(file)
    tree.getroot().set("RootDocumentID", guid(42))
    tree.write(file)
    tool, _ = _setup()
    result = _run(tool, project=project)
    assert result.success and "inconsistent_root_work_unit" in result.plan["issues"][0]
    other, play = result.items
    assert other["has_banks"] is False
    assert play["has_banks"] is None and not play["path"] and not play["indirect_banks"]
