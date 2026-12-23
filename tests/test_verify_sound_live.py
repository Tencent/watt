"""Safety and oracle tests for the opt-in Sound integration checks."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from watt.scripts import verify_sound_live as live


@pytest.mark.parametrize("relative", ["../file", r"..\file", r"C:\outside", r"\\remote\wav", "a:stream"])
def test_fixture_must_remain_under_the_copy(tmp_path, relative):
    with pytest.raises(RuntimeError, match="Unsafe path"):
        live.contained(tmp_path, relative)


def test_expected_fields_are_not_chosen_via_watt():
    old, middle, new = [live.cases(v, {"sound": "Test"}) for v in ("2017", "2018", "2022")]
    assert "PositioningType" in old["check_positioning"][1]
    assert "3DSpatialization" in middle["check_positioning"][1]
    assert "IsZeroLantency" in middle["smart_review_suite"][1]
    assert "IsZeroLatency" in new["smart_review_suite"][1]


def test_disk_oracle_accepts_omitted_volume_and_requires_correct_spelling(tmp_path):
    file = tmp_path / "x.wwu"
    file.write_text('<WwiseDocument><Sound ID="A"><Comment>&lt;Q&gt;</Comment><PropertyList>'
                    '<Property Name="IsZeroLantency"><ValueList><Value>True</Value></ValueList></Property>'
                    '<Property Name="3DSpatialization" Value="1"/></PropertyList></Sound></WwiseDocument>')
    expected = {"notes": "<Q>", "IsZeroLantency": True, "3DSpatialization": 1, "Volume": 0}
    assert live.read_disk(file, "A", expected) == expected
    with pytest.raises(ValueError):
        live.read_disk(file, "A", {"IsZeroLatency": True})


def test_project_identity_is_pinned_even_if_copy_retains_same_guid(tmp_path):
    run = live.SoundRun.__new__(live.SoundRun)
    run.build = "2019.1.11.7296"
    run.owner = SimpleNamespace(pid=8)
    run.project_id = "P"
    run.project = tmp_path / "copy.wproj"
    run.call = Mock(side_effect=[
        {"version": dict(year=2019, major=1, minor=11, build=7296)},
        {"return": [{"id": "P", "filePath": str(tmp_path / "other.wproj")}]},
    ])
    with pytest.raises(RuntimeError, match="Unexpected project"):
        run.pin()


def test_wwu_call_cannot_use_live_copy():
    run = live.SoundRun.__new__(live.SoundRun)
    run.owner = object()
    with pytest.raises(RuntimeError, match="Close the fixture"):
        run.cli("check_volume", {}, "apply", offline=True, approve="bad")


def test_offline_plan_requires_exact_guid_old_target_and_no_duplicate_rows():
    row = dict(property="IsZeroLatency", guid="S", old_value=False, target_value=True)
    args = ("S", {"IsZeroLantency": False}, {"IsZeroLantency": True})
    live.check_plan(dict(plan_id="id", changes=[row]), *args)
    for changes in ([], [row, row], [dict(row, old_value=True)], [dict(row, guid="T")],
                    [dict(row, target_value=False)]):
        with pytest.raises(RuntimeError):
            live.check_plan(dict(plan_id="id", changes=changes), *args)



def test_offline_matrix_never_reopens_during_a_write_or_claims_a_failed_batch(tmp_path, monkeypatch):
    from threading import Lock

    builds = {"older": 1, "newer": 2}
    events = []
    lock = Lock()

    def groups(base, fixture, build, *args):
        for tool in ("single", "suite"):
            yield SimpleNamespace(directory=base / tool, build=build), [tool]

    def migrate(run, selected):
        events.append("migrate")
        return {selected[0]: {}}, {}

    def write(run, result, targets):
        with lock:
            events.append("write")
        if "suite" in result and run.build == "older":
            raise ValueError("refused write")

    def reopen(run, result, targets):
        events.append("reopen")
        return result

    monkeypatch.setattr(live, "groups", groups)
    monkeypatch.setattr(live, "migrate", migrate)
    monkeypatch.setattr(live, "write_offline", write)
    monkeypatch.setattr(live, "reopen", reopen)
    monkeypatch.setattr(live, "check_sources", Mock())
    assert live.verify_offline_matrix(tmp_path, None, builds, [], ["single", "suite"], tmp_path) == 1
    data = live.load(tmp_path / "results.json")
    assert data["older"]["failed"] == "refused write"
    assert set(data["newer"]) == {"single", "suite"}
    assert events == ["migrate"] * 4 + ["write"] * 4 + ["reopen"] * 3



def test_prepare_fixture_refuses_multiple_projects_and_escaping_units(tmp_path):
    original = tmp_path / "source"
    original.mkdir()
    (original / "game.wproj").touch()
    with pytest.raises(RuntimeError, match="Unsafe path"):
        live.prepare_fixture(tmp_path, original, Path("../outside.wwu"), "x")
    (original / "other.wproj").touch()
    with pytest.raises(RuntimeError, match="one Wwise project"):
        live.prepare_fixture(tmp_path, original, Path("sound.wwu"), "x")
    assert not (tmp_path / "fixture").exists()
