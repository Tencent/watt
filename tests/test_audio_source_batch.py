"""Shared Sound source discovery, including Wwise 2017 response spelling and incomplete reads."""
from unittest.mock import Mock
from uuid import UUID

import pytest

from watt.tools.audio_source_scan import live_sources
from watt.tools.check_loudness.tool import CheckLoudnessTool
from watt.tools.check_mono.tool import CheckMonoTool


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


def sound(n):
    return {"id": guid(n), "name": f"sound{n}", "type": "Sound"}


def child(n, **kwargs):
    return {"id": guid(1000 + n), "type": "AudioFileSource", "name": f"source{n}",
            "parent": {"id": guid(n).lower().strip("{}")}, "sound_originalWavFilePath": f"{n}.wav", **kwargs}


@pytest.mark.parametrize("kind", [CheckMonoTool, CheckLoudnessTool])
def test_210_sounds_use_four_object_gets_and_keep_every_source_and_owner(kind):
    tool = kind()
    sounds = [sound(i) for i in range(210)]
    tool._get_property_name = lambda name: "sound:originalWavFilePath"

    def query(uri, args):
        assert uri == "ak.wwise.core.object.get"
        indices = [UUID(key).int for key in reversed(args["from"]["id"])]
        if not args.get("transform"):
            assert args["options"]["return"] == ["id", "childrenCount"]
            return {"return": [{"id": guid(i), "childrenCount": 2 if i == 3 else int(i != 4)}
                               for i in indices]}
        assert args["transform"] == [{"select": ["children"]}]
        assert "parent" in args["options"]["return"] and "sound:originalWavFilePath" in args["options"]["return"]
        rows = [child(i) for i in indices if i != 4]
        if 3 in indices:
            rows.append({"id": guid(999), "type": "SourcePlugin", "parent": guid(3)})
        return {"return": rows}

    tool.safe_call_waapi = Mock(side_effect=query)
    groups = list(live_sources(tool, sounds))
    assert [len(call.args[1]["from"]["id"]) for call in tool.safe_call_waapi.call_args_list] == [200, 200, 10, 10]
    assert [group[0]["obj"] for group in groups] == sounds
    assert [group[0]["filepath"] for group in groups] == [f"{i}.wav" if i != 4 else "" for i in range(210)]
    assert groups[3][1]["reason"] == "plugin_source" and groups[4][0]["reason"] == "no_audio_sources"


@pytest.mark.parametrize("case", ["missing", "duplicate", "wrong_owner", "legacy"])
def test_incomplete_batches_retry_only_unproven_groups(case):
    tool = CheckMonoTool()
    sounds = [sound(1), sound(2)]

    def query(uri, args):
        ids = args["from"]["id"]
        if not args.get("transform"):
            return {"return": [{"id": key, **({} if case == "legacy" else {"childrenCount": 1})} for key in ids]}
        if len(ids) == 1:
            row = child(UUID(ids[0]).int)
            row.pop("parent")
            return {"return": [row]}
        rows = {
            "missing": [child(1)], "duplicate": [child(1), child(1)],
            "wrong_owner": [child(1), child(2, parent=guid(9))],
        }
        return {"return": rows[case]}

    tool.safe_call_waapi = Mock(side_effect=query)
    groups = list(live_sources(tool, sounds))
    assert [g[0]["filepath"] for g in groups] == ["1.wav", "2.wav"]
    retries = [
        c.args[1]["from"]["id"] for c in tool.safe_call_waapi.call_args_list if len(c.args[1]["from"]["id"]) == 1
    ]
    assert retries == ([[guid(2)]] if case == "missing" else [[guid(1)], [guid(2)]])


@pytest.mark.parametrize("retry", [
    None, {"error": "incomplete", "return": [child(2)]},
    {"return": []}, {"return": [child(2, parent=guid(1))]}, {"return": [child(2), child(2)]},
])
def test_unconfirmed_children_cannot_authorize_wav_writes(retry):
    tool = CheckMonoTool()
    tool._resolve_target_objects = Mock(return_value=[sound(1), sound(2)])
    tool.safe_call_waapi = Mock(side_effect=[
        {"return": [{"id": guid(i), "childrenCount": 1} for i in (1, 2)]},
        {"return": [child(1, type="SourcePlugin")]}, retry,
    ])
    result = tool.run({"behavior": {"apply_fix": True}}, Mock())
    assert not result.success and not result.can_fix
    assert [row["reason"] for row in result.plan["coverage"]] == ["plugin_source", "source_query_failed"]


def test_conflicting_source_paths_never_choose_one_for_conversion():
    tool = CheckMonoTool()
    tool.safe_call_waapi = Mock(return_value={"return": [child(1, originalFilePath="other.wav")]})
    row, = next(live_sources(tool, [sound(1)]))
    assert row["reason"] == "conflicting_source_paths" and not row["filepath"]


def test_cancellation_between_queries_stops_without_fallback():
    tool = CheckLoudnessTool()
    tool.safe_call_waapi = Mock(return_value={"return": [{"id": guid(1), "childrenCount": 1}]})
    tool.is_cancelled = lambda: tool.safe_call_waapi.called
    with pytest.raises(InterruptedError):
        list(live_sources(tool, [sound(1), sound(2)]))
    tool.safe_call_waapi.assert_called_once()
