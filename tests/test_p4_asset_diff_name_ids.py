"""The saved-project lookup may use verified names only on owning definitions."""
from uuid import UUID

import pytest

from watt.tools.bank_evidence import name_id
from watt.tools.p4_asset_diff import wwise_lookup as lookup
from watt.tools.p4_asset_diff.tool import P4AssetDiffTool


def _id(value):
    return "{" + str(UUID(int=value)).upper() + "}"


@pytest.fixture
def project(tmp_path):
    file = tmp_path / "Game.wproj"
    file.write_text("<WwiseDocument/>", encoding="utf-8")
    return file


def _wwu(project, root, contents, *, uid=1, name="Game", owner=None, root_id=None):
    path = project.parent / root / "Group" / f"{name}.wwu"
    path.parent.mkdir(parents=True, exist_ok=True)
    section = "AudioObjects" if root == "Actor-Mixer Hierarchy" else root
    root_attr = f' RootDocumentID="{_id(root_id)}"' if root_id else ""
    attrs = f'PersistMode="Nested" OwnerID="{_id(owner)}"' if owner else 'PersistMode="Standalone"'
    path.write_text(
        f'<WwiseDocument Type="WorkUnit" ID="{_id(uid)}"{root_attr} SchemaVersion="80"><{section}>'
        f'<WorkUnit Name="{name}" ID="{_id(uid)}" {attrs}><ChildrenList>{contents}</ChildrenList>'
        f'</WorkUnit></{section}></WwiseDocument>', encoding="utf-8",
    )
    return path


def test_generated_android_ids_resolve_in_nested_units_and_label_typed_event_rows(project):
    _wwu(project, "Events",
         f'<Folder ID="{_id(10)}" Name="Amb"><ChildrenList>'
         f'<WorkUnit ID="{_id(11)}" Name="Child" PersistMode="Reference"/></ChildrenList></Folder>')
    child = _wwu(project, "Events", f'<Event ID="{_id(12)}" Name="Play_Example_Pickup"/>',
                 uid=11, owner=10, root_id=1, name="Child")
    _wwu(project, "SoundBanks", f'<SoundBank ID="{_id(13)}" Name="Character_Footstep_Fall_Heavy"/>')
    event_id, bank_id = 2741242759, 685845
    rows = [dict(asset="//depot/Game.bnk", object_path=f"Bank:CAkEvent:{event_id:#x}")]
    request = P4AssetDiffTool._collect_wwise_lookup_requests(rows)
    request[bank_id] = {"SoundBank"}
    result = lookup.scan_wwu_objects(str(project), request)
    assert result[event_id].path == r"\Events\Group\Game\Amb\Child\Play_Example_Pickup"
    assert result[event_id].file_path == str(child) and result[event_id].guid == _id(12)
    assert result[bank_id].path == r"\SoundBanks\Group\Game\Character_Footstep_Fall_Heavy"
    P4AssetDiffTool._apply_wwise_object_info(rows, result)
    assert rows[0]["wwise_name"] == "Play_Example_Pickup"
    assert rows[0]["wwise_resolution_source"] == "wwu"
    _wwu(project, "Events", f'<Event ID="{_id(12)}" Name="Play_Example_Pickup"/>',
         uid=11, owner=10, root_id=99, name="Child")
    assert set(lookup.scan_wwu_objects(str(project), request)) == {bank_id}


def test_explicit_ids_override_the_name_and_invalid_ids_do_not_fallback(project):
    _wwu(project, "Events",
         f'<Event Name="Custom" ID="{_id(2)}" ShortID="42"/>'
         f'<Event Name="Empty" ID="{_id(3)}" ShortID=""/>'
         f'<Event Name="Bad" ID="{_id(4)}" ShortID="invalid"/>'
         f'<Event Name="Zero" ID="{_id(5)}" ShortID="0"/>')
    numbers = {42} | {name_id(n) for n in ("Custom", "Empty", "Bad", "Zero")}
    result = lookup.scan_wwu_objects(str(project), numbers)
    assert list(result) == [42] and result[42].name == "Custom"


def test_no_hashing_unowned_references_invalid_guids_or_other_object_types(project, monkeypatch):
    _wwu(project, "Events", f'<Action Name="Act" ID="{_id(2)}"/><Event Name="Missing"/>'
         f'<Event Name="Invalid" ID="bad"/><SoundBank Name="Bank" ID="{_id(3)}"/>'
         f'<ReferenceList><Event Name="Lookup" ID="{_id(4)}"/></ReferenceList>'
         f'<ObjectRef Name="Ref" ID="{_id(5)}"/>')
    _wwu(project, "Actor-Mixer Hierarchy", f'<Sound Name="Sound" ID="{_id(6)}"/>'
         f'<AudioFileSource Name="Source" ID="{_id(7)}"/><Event Name="Elsewhere" ID="{_id(8)}"/>')
    monkeypatch.setattr(lookup, "name_id", lambda name: pytest.fail(f"Unexpected hash for {name}"))
    assert lookup.scan_wwu_objects(str(project), {1}) == {}


@pytest.mark.parametrize("other", [
    f'<Event Name="PLAY" ID="{_id(3)}"/>',
    f'<Event Name="Different" ID="{_id(2)}"/>',
    f'<Event Name="Different" ID="{_id(3)}" ShortID="{name_id("Play")}"/>',
])
def test_name_guid_and_numeric_collisions_are_not_guessed(project, other):
    _wwu(project, "Events", f'<Event Name="Play" ID="{_id(2)}"/>{other}')
    assert lookup.scan_wwu_objects(str(project), {name_id("Play"): {"Event"}}) == {}


def test_cross_type_collision_requires_one_type_and_cache_tracks_new_roots(project):
    _wwu(project, "Events", f'<Event Name="Shared" ID="{_id(2)}"/>')
    key = name_id("Shared")
    assert lookup.scan_wwu_objects(str(project), {key: {"SoundBank"}}) == {}
    _wwu(project, "SoundBanks", f'<SoundBank Name="Shared" ID="{_id(3)}"/>')
    assert lookup.scan_wwu_objects(str(project), {key: {"SoundBank"}})[key].guid == _id(3)
    assert lookup.scan_wwu_objects(str(project), {key: {"Event"}})[key].guid == _id(2)
    assert lookup.scan_wwu_objects(str(project), {key: {"Event", "SoundBank"}}) == {}
    assert lookup.scan_wwu_objects(str(project), {key}) == {}


def test_typed_cache_must_not_hide_conflicts_from_the_untyped_search(project):
    key = name_id("Play")
    _wwu(project, "Events", f'<Event Name="Play" ID="{_id(2)}"/>')
    _wwu(project, "Actor-Mixer Hierarchy", f'<Sound Name="Other" ID="{_id(3)}" ShortID="{key}"/>')
    assert lookup.scan_wwu_objects(str(project), {key: {"Event"}})[key].name == "Play"
    assert lookup.scan_wwu_objects(str(project), {key}) == {}
    assert lookup.scan_wwu_objects(str(project), {key: {"Sound"}})[key].name == "Other"
    assert lookup.scan_wwu_objects(str(project), {key}, is_cancelled=lambda: True) == {}
