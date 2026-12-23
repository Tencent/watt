"""Saved-project index regressions using isolated Wwise 2017.1 work units."""
import os
from uuid import UUID
import xml.etree.ElementTree as ET

import pytest

from watt.tools.check_streaming import wwu
from watt.tools.wwu_index import open_index, uncached_reads, use_index


ACTOR = "Actor-Mixer Hierarchy"
EVENTS = "Events"


def guid(number):
    return "{" + str(UUID(int=number)).upper() + "}"


def unit(number, name, section="AudioObjects", *, owner=None):
    doc = ET.Element("WwiseDocument", Type="WorkUnit", ID=guid(number), SchemaVersion="80")
    node = ET.SubElement(ET.SubElement(doc, section), "WorkUnit", ID=guid(number), Name=name,
                         PersistMode="Nested" if owner else "Standalone")
    if owner:
        doc.set("RootDocumentID", guid(100))
        node.set("OwnerID", guid(owner))
    return ET.ElementTree(doc), ET.SubElement(node, "ChildrenList")


def migrate_container_layout(project, schema):
    """Apply the folder/section/type changes of a migrated 2025 or 2026 fixture."""
    if int(schema) < 133:
        return
    folders = {ACTOR: "Containers", "Master-Mixer Hierarchy": "Busses",
               "Interactive Music Hierarchy": r"Containers\Music (Migrated)", "Audio Devices": "Devices"}
    tags = {"AudioObjects": "Containers", "InteractiveMusic": "Containers", "AudioDevices": "Devices",
            "ActorMixer": "PropertyContainer"}
    if schema == "139":
        tags["MusicTrack"] = "Track"
    for old, new in folders.items():
        path = project.parent / old
        if path.is_dir():
            path.rename(project.parent.joinpath(*new.split("\\")))
    for path in [project, *project.parent.rglob("*.wwu")]:
        doc = ET.parse(path)
        for node in doc.iter():
            node.tag = tags.get(node.tag, node.tag)
            if node.tag == "PhysicalFolder" and node.get("Path") in folders:
                node.set("Path", folders[node.get("Path")])
            if node.get("ClassName") in tags:
                node.set("ClassName", tags[node.get("ClassName")])
        doc.write(path)


def write_project(root, sound="Rain"):
    """Copies deliberately have the same project GUID and work unit names."""
    project = root / "Game.wproj"
    doc = ET.Element("WwiseDocument", Type="Project", SchemaVersion="80", WwiseVersion="v2017.1.9")
    node = ET.SubElement(ET.SubElement(doc, "ProjectInfo"), "Project", Name="Game", ID=guid(1))
    ET.SubElement(ET.SubElement(node, "LanguageList"), "Language", Name="SFX")
    folders = ET.SubElement(node, "PhysicalFolderList")
    for name in (ACTOR, EVENTS):
        (root / name).mkdir(parents=True)
        ET.SubElement(folders, "PhysicalFolder", Path=name)
    ET.ElementTree(doc).write(project)

    main, children = unit(100, "Main")
    mixer = ET.SubElement(children, "ActorMixer", ID=guid(101), Name="Outdoor")
    objects = ET.SubElement(mixer, "ChildrenList")
    ET.SubElement(objects, "Sound", ID=guid(102), Name=sound, ShortID="500")
    ET.SubElement(objects, "WorkUnit", ID=guid(103), Name="Nested", PersistMode="Reference")
    main.write(root / ACTOR / "Main.wwu")

    nested, children = unit(103, "Nested", owner=101)
    ET.SubElement(children, "Sound", ID=guid(104), Name="Wind", ShortID="501")
    nested.write(root / ACTOR / "Nested.wwu")

    events, children = unit(200, "Main", "Events")
    event = ET.SubElement(children, "Event", ID=guid(201), Name="Play")
    action = ET.SubElement(ET.SubElement(event, "ChildrenList"), "Action", ID=guid(202), Name="")
    target = ET.SubElement(ET.SubElement(action, "ReferenceList"), "Reference", Name="Target")
    ET.SubElement(target, "ObjectRef", ID=guid(102), Name=sound, WorkUnitID=guid(100))
    events.write(root / EVENTS / "Main.wwu")
    return project


@pytest.fixture
def project(tmp_path):
    return write_project(tmp_path / "Project")


def lookup(project, cancelled=lambda: False):
    return open_index(project, [ACTOR, EVENTS], cancelled=cancelled, cache_dir=project.parent.parent / "cache")


def sound_name(index, number=102):
    ((_, _, node),) = index.matches(ACTOR, {guid(number)})[guid(number)]
    return node.get("Name")


def test_reopen_reuses_work_units_and_distinguishes_references_from_definitions(project):
    total = sum(path.stat().st_size for path in project.parent.rglob("*.wwu"))
    with uncached_reads():
        assert not use_index()
        _, full_rows = wwu.read_object_nodes(project, [guid(104)], lambda: False, object_type="Sound")
    assert use_index()
    for attempt in range(2):
        with lookup(project) as index:
            assert index.stats["files"] == 3
            assert index.stats["bytes_hashed"] == total
            assert index.stats["parsed"] == (0 if attempt else 3)
            assert index.stats["reused"] == (3 if attempt else 0)
            assert index.stats["added"] == (0 if attempt else 3)
            assert index.stats["modified"] == index.stats["removed"] == 0
            assert index.project.tag == "Project" and index.project.get("ID") == guid(1)
            rows = index.matches(ACTOR, {guid(n) for n in (102, 103, 104)})
            ((owner, suffix, sound),) = rows[guid(102)]
            assert (owner, suffix, sound.get("Name")) == (guid(100), r"\Outdoor\Rain", "Rain")
            ((owner, _, nested),) = rows[guid(103)]
            assert owner == guid(103) and nested.get("PersistMode") == "Nested"
            ((owner, suffix, sound),) = rows[guid(104)]
            assert (owner, suffix, sound.tag) == (guid(103), r"\Wind", "Sound")
            unit_path, _ = wwu.resolve_unit(owner, project.parent, index.units[ACTOR],
                                            index.links[ACTOR], set(), set())
            assert (
                unit_path + suffix
                == full_rows[0][0].obj["path"]
                == r"\Actor-Mixer Hierarchy\Main\Outdoor\Nested\Wind"
            )
            events = index.matches(EVENTS, {guid(201), guid(102)})
            assert not events.get(guid(102))  # Only an ObjectRef in Events.
            ((_, _, event),) = events[guid(201)]
            assert event.find("ChildrenList/Action/ReferenceList/Reference/ObjectRef").get("ID") == guid(102)
            if not attempt:
                digest = index.digest()
            else:
                assert index.digest() == digest


def test_project_copies_with_identical_guids_do_not_share_results(tmp_path):
    first = write_project(tmp_path / "First", "Rain")
    second = write_project(tmp_path / "Second", "Snow")
    for path, expected, reused in ((first, "Rain", 0), (second, "Snow", 0), (first, "Rain", 3)):
        with lookup(path) as index:
            assert sound_name(index) == expected
            assert index.stats["reused"] == reused


def test_refresh_of_one_hierarchy_leaves_others_cached_but_out_of_scope(project):
    with lookup(project) as index:
        original = index.digest()
    cache = project.parent.parent / "cache"
    with open_index(project, [EVENTS, EVENTS], cache_dir=cache) as index:
        assert index.stats["files"] == index.stats["reused"] == 1
        assert index.stats["removed"] == 0
        with pytest.raises(ValueError):
            index.matches(ACTOR, {guid(102)})
    with open_index(project, [EVENTS, ACTOR], cache_dir=cache) as index:
        assert index.digest() == original
        assert index.stats["reused"] == 3


def test_content_change_with_identical_size_and_mtime_only_reparses_affected_unit(project):
    with lookup(project) as index:
        before = index.digest()
    path = project.parent / ACTOR / "Main.wwu"
    stat = path.stat()
    path.write_bytes(path.read_bytes().replace(b'Name="Rain"', b'Name="Snow"'))
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert (path.stat().st_size, path.stat().st_mtime_ns) == (stat.st_size, stat.st_mtime_ns)
    with lookup(project) as index:
        assert index.stats["parsed"] == index.stats["modified"] == 1
        assert index.stats["reused"] == 2
        assert index.stats["added"] == index.stats["removed"] == 0
        assert index.digest() != before
        assert sound_name(index) == "Snow"
        assert sound_name(index, 104) == "Wind"


def test_added_duplicate_object_guid_is_reported_and_deletion_removes_only_that_definition(project):
    with lookup(project) as index:
        original = index.digest()
    file = project.parent / ACTOR / "Extra.wwu"
    doc, children = unit(300, "Extra")
    ET.SubElement(children, "Sound", ID=guid(102), Name="Other")
    doc.write(file)
    with lookup(project) as index:
        assert index.stats["added"] == index.stats["parsed"] == 1
        assert index.stats["reused"] == 3
        assert index.duplicate_ids(ACTOR, {guid(102)}, "Sound") == {guid(102)}
        hits = index.matches(ACTOR, {guid(102)})[guid(102)]
        assert sorted((owner, node.get("Name")) for owner, _, node in hits) == [
            (guid(100), "Rain"), (guid(300), "Other"),
        ]
        assert index.digest() != original
    file.unlink()
    with lookup(project) as index:
        assert index.stats["removed"] == 1
        assert index.stats["reused"] == 3 and index.stats["parsed"] == 0
        assert index.digest() == original
        assert not index.duplicate_ids(ACTOR, {guid(102)}, "Sound")
        assert sound_name(index) == "Rain"


def test_project_file_updates_and_same_basename_in_other_physical_folder(project):
    with lookup(project) as index:
        original = index.digest()
    doc = ET.parse(project)
    doc.find("ProjectInfo/Project").set("Name", "Renamed")
    doc.write(project)
    with lookup(project) as index:
        assert index.project.get("Name") == "Renamed"
        assert index.digest() != original
        assert index.stats["reused"] == 3 and index.stats["parsed"] == 0

    folder = project.parent / ACTOR / "DLC"
    folder.mkdir()
    ET.SubElement(doc.find(".//PhysicalFolderList"), "PhysicalFolder", Path=ACTOR + r"\DLC")
    doc.write(project)
    extra, children = unit(300, "Main")
    ET.SubElement(children, "Sound", Name="Drip", ID=guid(301))
    extra.write(folder / "Main.wwu")
    with lookup(project) as index:
        assert index.stats["files"] == 4 and index.stats["added"] == 1
        assert index.stats["parsed"] == 1 and index.stats["reused"] == 3
        assert sound_name(index) == "Rain"
        assert sound_name(index, 301) == "Drip"


@pytest.mark.parametrize("failure", ["broken_xml", "duplicate_unit", "cancelled", "cancelled_at_commit"])
def test_failed_refresh_never_publishes_a_partial_index(project, failure):
    with lookup(project) as index:
        original = index.digest()
    actor = project.parent / ACTOR / "Main.wwu"
    events = project.parent / EVENTS / "Main.wwu"
    old_actor, old_events = actor.read_bytes(), events.read_bytes()
    actor.write_bytes(old_actor.replace(b"Rain", b"Snow"))
    if failure == "broken_xml":
        events.write_bytes(b"<WwiseDocument")
    elif failure == "duplicate_unit":
        actor.write_bytes(old_actor.replace(guid(100).encode(), guid(103).encode()))

    checks = 0
    finished = False

    def cancelled():
        nonlocal checks
        checks += 1
        return failure == "cancelled" and checks >= 3 or failure == "cancelled_at_commit" and finished

    with pytest.raises(InterruptedError if failure.startswith("cancelled") else ValueError):
        with lookup(project, cancelled) as index:
            assert failure == "cancelled_at_commit"
            assert sound_name(index) == "Snow"
            finished = True
    actor.write_bytes(old_actor)
    events.write_bytes(old_events)
    with lookup(project) as index:
        assert index.digest() == original
        assert index.stats["parsed"] == 0 and index.stats["reused"] == 3
        assert sound_name(index) == "Rain"


def test_target_changed_after_refresh_is_not_returned_as_a_verified_match(project):
    with lookup(project) as index:
        original = index.digest()
    path = project.parent / ACTOR / "Main.wwu"
    saved = path.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        with lookup(project) as index:
            path.write_bytes(saved.replace(b"Rain", b"Snow"))
            index.matches(ACTOR, {guid(102)})
    path.write_bytes(saved)
    with lookup(project) as index:
        assert index.stats["reused"] == 3 and index.digest() == original
        assert sound_name(index) == "Rain"


def test_large_lookup_batches_and_repeated_reads_parse_only_requested_target_files(project):
    with lookup(project) as index:
        assert index.stats["target_files"] == 0
        wanted = {guid(n).lower() for n in range(1000, 3000)}
        wanted.add(guid(104))
        rows = index.matches(ACTOR, wanted)
        assert [key for key in rows if rows[key]] == [guid(104)]
        assert sound_name(index, 104) == "Wind"
        assert index.stats["target_files"] == 1


def test_corrupt_disk_cache_is_ignored_without_overwriting_it(project):
    with lookup(project) as first:
        expected = first.digest()
    db, = (project.parent.parent / "cache").glob("*.sqlite3")
    db.write_bytes(b"broken cache")
    with lookup(project) as index:
        assert index.stats["memory_fallback"] and index.digest() == expected
        assert sound_name(index) == "Rain"
    assert db.read_bytes() == b"broken cache"


def test_parent_unit_changed_while_reading_nested_sound_is_rejected(project):
    parent = project.parent / ACTOR / "Main.wwu"
    with pytest.raises(ValueError, match="changed"):
        with lookup(project) as index:
            assert sound_name(index, 104) == "Wind"
            parent.write_bytes(parent.read_bytes().replace(b"Outdoor", b"Changed"))


def test_serialized_short_ids_keep_every_candidate_and_refresh(project):
    actor = project.parent / ACTOR / "Main.wwu"
    with lookup(project) as index:
        assert index.short_id_matches(ACTOR, [500], tag="Sound")[500][0]["guid"] == guid(102)
        assert not index.short_id_matches(ACTOR, [500], tag="AudioFileSource")
    actor.write_bytes(actor.read_bytes().replace(b'ShortID="500"', b'ShortID="501"'))
    with lookup(project) as index:
        rows = index.short_id_matches(ACTOR, [500, 501])
        assert 500 not in rows and [row["guid"] for row in rows[501]] == [guid(102), guid(104)]
        assert not index.short_id_matches(EVENTS, [501])


def test_project_upgrade_cannot_reuse_mixed_schema_cache(project, monkeypatch):
    from watt.tools.wwu_profiles import VERIFIED_BUILDS

    with lookup(project) as index:
        assert index.schema == "80"
    monkeypatch.setitem(VERIFIED_BUILDS, ("v2019.1.11", "7296"), "94")
    doc = ET.parse(project)
    doc.getroot().attrib.update(WwiseVersion="v2019.1.11", SchemaVersion="94", WwiseBuild="7296")
    doc.write(project)
    with pytest.raises(ValueError, match="Work Unit schema"), lookup(project):
        pass
    with uncached_reads(), pytest.raises(ValueError, match="Work Unit schema"):
        wwu.read_sound_nodes(project, [guid(102)], lambda: False)
    for path in project.parent.rglob("*.wwu"):
        doc = ET.parse(path)
        doc.getroot().set("SchemaVersion", "94")
        doc.write(path)
    with lookup(project) as index:
        assert index.schema == "94" and index.stats["parsed"] == 3
    with lookup(project) as index:
        assert index.stats["reused"] == 3
    with uncached_reads():
        _, [(fact, _)] = wwu.read_sound_nodes(project, [guid(102)], lambda: False)
        assert fact.schema == "94"


@pytest.mark.parametrize("build,schema", [("", "94"), ("7297", "94"), ("7296", "80")])
def test_unknown_or_mismatched_header_is_rejected(project, build, schema):
    doc = ET.parse(project)
    doc.getroot().attrib.update(WwiseVersion="v2019.1.11", WwiseBuild=build, SchemaVersion=schema)
    doc.write(project)
    with pytest.raises(ValueError, match="Unsupported Wwise project"), lookup(project):
        pass


@pytest.mark.parametrize("version,build,schema,zero", [
    ("v2017.1.3", "6377", "80", "IsZeroLantency"),
    ("v2017.1.9", "6501", "80", "IsZeroLantency"),
    ("v2018.1.11", "6987", "89", "IsZeroLantency"),
    ("v2019.1.11", "7296", "94", "IsZeroLantency"),
    ("v2019.2.15", "7667", "97", "IsZeroLantency"),
    ("v2021.1.14", "8108", "103", "IsZeroLantency"),
    ("v2022.1.18", "8567", "110", "IsZeroLatency"),
    ("v2023.1.19", "8928", "119", "IsZeroLatency"),
    ("v2024.1.3", "8749", "123", "IsZeroLatency"),
    ("v2025.1.13", "9318", "133", "IsZeroLatency"),
    ("v2026.1.5", "9357", "139", "IsZeroLatency"),
])
def test_verified_build_resolves_same_saved_facts_with_or_without_index(project, version, build, schema, zero):
    from watt.tools.check_streaming.event_wwu import read_event_scope

    for path in [project, *project.parent.rglob("*.wwu")]:
        doc = ET.parse(path)
        doc.getroot().set("SchemaVersion", schema)
        if path == project:
            doc.getroot().attrib.update(WwiseVersion=version, WwiseBuild=build)
        for action in doc.iter("Action"):
            ET.SubElement(ET.SubElement(action, "PropertyList"), "Property", Name="ActionType", Value="1")
            if int(schema) >= 133:
                action.find(".//ObjectRef").attrib.update(ID=guid(101), Name="Outdoor")
        doc.write(path)
    migrate_container_layout(project, schema)
    with lookup(project) as index:
        assert index.schema == schema
        _, [(fact, _)] = wwu.read_sound_nodes(project, [guid(102)], lambda: False, index=index)
        assert fact.schema == schema
        event = read_event_scope(project, [guid(201)], "all", lambda: False, index=index)
    with uncached_reads():
        _, [(direct, _)] = wwu.read_sound_nodes(project, [guid(102)], lambda: False)
        assert direct == fact and wwu.wire_name("IsZeroLatency", direct.schema) == zero
        assert read_event_scope(project, [guid(201)], "all", lambda: False) == event
    assert guid(102) in event[0]
    if int(schema) >= 133:
        assert guid(104) in event[0]
        assert fact.obj["path"] == r"\Containers\Main\Outdoor\Rain"


@pytest.mark.parametrize("version,build,schema", [
    ("v2025.1.13", "9319", "133"), ("v2025.1.13", "9318", "139"),
    ("v2026.1.5", "9318", "139"), ("v2026.1.5", "9357", "133"),
])
def test_containers_require_exact_project_build_and_schema(project, version, build, schema):
    doc = ET.parse(project)
    doc.getroot().attrib.update(WwiseVersion=version, WwiseBuild=build, SchemaVersion=schema)
    doc.write(project)
    with pytest.raises(ValueError, match="Unsupported Wwise project"), lookup(project):
        pass
    with uncached_reads(), pytest.raises(ValueError, match="Unsupported Wwise project"):
        wwu.read_sound_nodes(project, [guid(102)], lambda: False)


def test_mixed_layout_rejected_in_both_read_paths(project):
    doc = ET.parse(project)
    doc.getroot().attrib.update(WwiseVersion="v2026.1.5", WwiseBuild="9357", SchemaVersion="139")
    ET.SubElement(doc.find(".//PhysicalFolderList"), "PhysicalFolder", Path="Containers")
    doc.write(project)
    with pytest.raises(ValueError, match="Physical folder"), lookup(project):
        pass
    with uncached_reads(), pytest.raises(ValueError, match="Physical folder"):
        wwu.read_sound_nodes(project, [guid(102)], lambda: False)


@pytest.mark.parametrize("fault", ["legacy_section", "duplicate_section", "legacy_actor"])
def test_containers_refuse_mixed_work_unit_tags(project, fault):
    for path in [project, *project.parent.rglob("*.wwu")]:
        doc = ET.parse(path)
        doc.getroot().set("SchemaVersion", "133")
        if path == project:
            doc.getroot().attrib.update(WwiseVersion="v2025.1.13", WwiseBuild="9318")
        doc.write(path)
    migrate_container_layout(project, "133")
    unit_file = project.parent / "Containers" / "Main.wwu"
    doc = ET.parse(unit_file)
    if fault == "legacy_section":
        doc.find("Containers").tag = "AudioObjects"
    elif fault == "duplicate_section":
        ET.SubElement(doc.getroot(), "AudioObjects")
    else:
        doc.find(".//PropertyContainer").tag = "ActorMixer"
    doc.write(unit_file)
    with pytest.raises(ValueError, match="Work Unit schema|Unexpected ActorMixer"), lookup(project):
        pass
    with uncached_reads(), pytest.raises(ValueError, match="Work Unit schema|Unexpected ActorMixer"):
        wwu.read_sound_nodes(project, [guid(102)], lambda: False)
