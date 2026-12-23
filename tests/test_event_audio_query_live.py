"""WAAPI gateway contract tests. No Wwise process or external project is required."""
from __future__ import annotations

from collections import Counter
from uuid import UUID
import wave

import pytest

from watt.tools.event_audio_query import core
from watt.tools.event_audio_query.core import EventAudioQueryEngine, QueryBackendError, parse_query_input


def guid(n):
    return "{" + str(UUID(int=n)).upper() + "}"


@pytest.mark.parametrize("raw, kind, expected", [
    (" Play_Foot ", "event", "Play_Foot"),
    ("/Game/Audio/Play_Foot.Play_Foot", "event", "Play_Foot"),
    ("AkAudioEvent'/Game/Audio/Play_Foot.Play_Foot'", "event", "Play_Foot"),
    ("/Script/AkAudio.AkAudioEvent'/Game/Audio/Play_Foot.Play_Foot'", "event", "Play_Foot"),
    (r"C:\offline\Play_Foot.uasset", "event", "Play_Foot"),
    ("/Game/UI/Play_Foot.uasset", "event", "Play_Foot"),
    ('"未挂载/测试.wav"', "wav", "未挂载/测试.wav"),
    (r"C:\Game\Shared.wav", "wav", r"C:\Game\Shared.wav"),
    (guid(255).lower().strip("{}"), "guid", guid(255)),
])
def test_parse_without_opening_user_paths(raw, kind, expected):
    parsed = parse_query_input(raw)
    assert (parsed.kind, parsed.value) == (kind, expected)


@pytest.mark.parametrize("raw", [None, "", "  ", "A\0B", "A\nB", guid(0), "{bad-guid}", "X" * 257,
                                  "/Game/UI/", r"C:\offline\other.bnk", ".wav"])
def test_invalid_inputs(raw):
    with pytest.raises(ValueError):
        parse_query_input(raw)


class Gateway:
    """Small hierarchy using 2017, 2019 and 2022 path spellings."""
    def __init__(self, tmp_path, year=2022):
        self.calls = []
        self.count = Counter()
        self.year = year
        self.path_key = "originalFilePath" if year >= 2022 else "sound:originalWavFilePath"
        self.return_key = "sound_originalWavFilePath" if year == 2017 else self.path_key
        self.position = "@PositioningType" if year == 2017 else "@3DSpatialization"
        self.rows = {}
        self.block = lambda origin, select, fields: False
        self.event = self.add(1, "Event", "Play_Test", shortId=10)
        self.container = self.add(2, "RandomSequenceContainer", "Steps")
        self.sound = self.add(3, "Sound", "Foot", parent=self.container, **{
            "@OverridePositioning": True, self.position: 1, "@Attenuation": {"id": guid(22), "name": "Audible"},
        })
        self.action = self.add(4, "Action", "Play", parent=self.event,
                               **{"@ActionType": 1, "@Target": {"id": self.container["id"]}})
        self.wav = tmp_path / "Originals" / "Voices" / "French" / "Shared.wav"
        self.wav.parent.mkdir(parents=True)
        with wave.open(str(self.wav), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(b"\0\0" * 16000)
        self.source = self.add(5, "AudioFileSource", "Alias", parent=self.sound, shortId=111, **{
            self.return_key: str(self.wav), "@TrimBegin": 0.25, "@TrimEnd": 1.75,
        })
        self.engine = EventAudioQueryEngine(self.call, wwise_version=f"Wwise {year}.1.3")

    def add(self, number, kind, name, parent=None, **extra):
        row = {"id": guid(number), "type": kind, "name": name,
               "path": (parent or {}).get("path", "") + "\\" + name, **extra}
        if parent:
            row["parent"] = {"id": parent["id"]}
        self.rows[row["id"]] = row
        return row

    def ancestors(self, row):
        while row.get("parent"):
            row = self.rows[row["parent"]["id"]]
            yield row

    def call(self, uri, args):
        self.calls.append((uri, args))
        if uri == "ak.wwise.core.object.getAttenuationCurve":
            self.count["curve"] += 1
            assert args == {"object": guid(22), "curveType": "VolumeDryUsage"}
            return {"points": [{"x": 0, "y": 0}, {"x": 85, "y": -96}, {"x": 100, "y": -96}]}
        assert uri == "ak.wwise.core.object.get"
        origin = args["from"]
        fields = args["options"]["return"]
        select = next((t["select"][0] for t in args.get("transform", []) if "select" in t), "")
        if self.block(origin, select, fields):
            return None
        if "search" in origin:
            self.count["search"] += 1
            rows = [r for r in self.rows.values() if origin["search"][0].lower() in r["name"].lower()]
        elif "ofType" in origin:
            kind = origin["ofType"][0]
            self.count[kind] += 1
            rows = [r for r in self.rows.values() if r["type"] == kind]
        else:
            ids = origin["id"]
            assert len(ids) <= 200
            self.count[select or "id"] += 1
            rows = [self.rows[i] for i in ids if i in self.rows]
            if select == "children":
                rows = [r for r in self.rows.values() if r.get("parent", {}).get("id") in ids]
            elif select == "descendants":
                rows = [r for r in self.rows.values() if any(a["id"] in ids for a in self.ancestors(r))]
            elif select == "ancestors":
                rows = list({a["id"]: a for r in rows for a in self.ancestors(r)}.values())
        for transform in args.get("transform", []):
            if "range" in transform:
                offset, size = transform["range"]
                rows = rows[offset:offset + size]
        if select != "descendants" and any(r["type"] == "AudioFileSource" for r in rows):
            assert self.path_key in fields
        if "@Attenuation" in fields:
            assert self.position in fields
            assert "@OverridePositioning" in fields
        return {"return": [{k: v for k, v in row.items() if k in fields or k == self.return_key} for row in rows]}


@pytest.mark.parametrize("year", [2017, 2018, 2019, 2021, 2022, 2024])
def test_gateway_properties_guid_short_ids_and_curve(tmp_path, year):
    g = Gateway(tmp_path, year)
    _, rows = g.engine.query(guid(1))
    assert len(rows) == 1
    row = rows[0]
    assert (row["event_short_id"], row["source_short_id"]) == (10, 111)
    assert (row["target_id"], row["target_path"]) == (guid(2), "\\Steps")
    assert row["positioning"] == "3D" and row["language"] == "French"
    assert row["source_duration"] == 2 and row["actual_duration"] == 1.5
    assert row["bank_names"] == [] and row["bank_status"] == "unverified"
    assert "bank_unverified" in row["status_codes"]
    assert row["minimum_distance"] == (85 if year >= 2019 else None)
    assert g.count["curve"] == (1 if year >= 2019 else 0)


def test_mixed_event_actions_and_name_collisions(tmp_path):
    g = Gateway(tmp_path)
    g.add(10, "Event", "PLAY_TEST")
    g.add(11, "Event", "Play_Test_Extended")
    g.add(12, "Action", "Stop", g.event, **{"@ActionType": 2, "@Target": {"id": guid(3)}})
    _, rows = g.engine.query("Play_Test")
    assert len(rows) == 3
    assert all("ambiguous_event" in row["status_codes"] for row in rows)
    play, stop, empty = (next(r for r in rows if r["action_type"] == at) for at in (1, 2, None))
    assert play["source_id"] == guid(5)
    assert stop["target_id"] == guid(3) and not stop["sound_id"] and "non_play" in stop["status_codes"]
    assert "no_play_action" in empty["status_codes"] and empty["event_id"] == guid(10)
    assert not g.engine.query("Play_Tes")[1]


def test_reverse_only_returns_matching_language_and_scans_once(tmp_path):
    g = Gateway(tmp_path)
    second = g.wav.parent.parent / "Japanese" / "Shared.wav"
    g.add(6, "AudioFileSource", "Other", g.sound, **{
        g.return_key: str(second), "audioSource:language": {"name": "Japanese"},
        "@TrimBegin": -1, "@TrimEnd": -1,
    })
    g.add(7, "Sound", "Sibling", g.container)
    g.engine.prepare([parse_query_input(str(second)), parse_query_input(str(g.wav))])
    exact = g.engine.query(str(second))[1]
    assert len(exact) == 1 and exact[0]["language"] == "Japanese"
    assert exact[0]["sound_id"] == guid(3) and "duration_unavailable" in exact[0]["status_codes"]
    assert g.engine.query(str(g.wav))[1][0]["language"] == "French"
    ambiguous = g.engine.query("Shared.wav")[1]
    assert len(ambiguous) == 2
    assert all({"wav_name_only", "ambiguous_wav"} <= set(r["status_codes"]) for r in ambiguous)
    assert g.count["AudioFileSource"] == g.count["Action"] == g.count["curve"] == 1


def test_reverse_orphan_and_shared_source_do_not_poison_later_query(tmp_path):
    g = Gateway(tmp_path)
    orphan = g.add(6, "Sound", "Orphan")
    g.add(7, "AudioFileSource", "Alt", orphan, **{g.return_key: str(g.wav)})
    other = g.add(8, "AudioFileSource", "Other", orphan, **{g.return_key: str(g.wav.parent / "Other.wav")})
    g.engine.prepare([parse_query_input(str(g.wav)), parse_query_input("Other.wav")])
    both = g.engine.query(str(g.wav))[1]
    assert {r["source_id"] for r in both} == {guid(5), guid(7)}
    alone = g.engine.query("Other.wav")[1]
    assert len(alone) == 1 and alone[0]["source_id"] == other["id"]
    assert "no_event" in alone[0]["status_codes"] and not alone[0]["event_id"]


def test_legacy_inheritance_skips_non_override_and_resolves_nearest_owner(tmp_path):
    g = Gateway(tmp_path, 2017)
    root = g.add(12, "ActorMixer", "Parent", **{"@OverridePositioning": True, "@PositioningType": 0})
    g.container.update({"path": "\\Parent\\Steps", "parent": {"id": root["id"]},
                        "@OverridePositioning": False, "@PositioningType": 1})
    g.sound["@OverridePositioning"] = False
    row = g.engine.query("Play_Test")[1][0]
    assert row["positioning"] == "2D" and row["positioning_owner_id"] == root["id"]
    assert not row["attenuation_id"]


def test_effective_position_avoids_ancestor_round_trip(tmp_path):
    g = Gateway(tmp_path)
    g.sound.update({"@@3DSpatialization": 0, "@OverridePositioning": False})
    row = g.engine.query("Play_Test")[1][0]
    assert row["positioning"] == "2D" and not row["attenuation_id"]
    assert not g.count["ancestors"]


def test_large_batch_prefetch_uses_bounded_requests(tmp_path):
    g = Gateway(tmp_path)
    inputs = []
    for i in range(210):
        parent = g.add(1000 + i, "Event", f"Play_{i}")
        sound = g.add(2000 + i, "Sound", f"Bird_{i}")
        g.add(3000 + i, "Action", "Play", parent, **{"@ActionType": 1, "@Target": {"id": sound["id"]}})
        inputs.append(parse_query_input(parent["name"]))
    g.engine.prepare(inputs)
    for q in inputs:
        assert g.engine.query(q.value)[1][0]["sound_name"] == "Bird_" + q.value[5:]
    assert g.count["Event"] == 1 and not g.count["search"]
    assert len(g.calls) <= 10


def test_truncation_reported_for_events_and_rows(tmp_path, monkeypatch):
    g = Gateway(tmp_path)
    g.add(10, "Event", "Play_Test")
    g.add(11, "Sound", "Foot2", g.container)
    monkeypatch.setattr(core, "MAX_MATCHED_EVENTS", 1)
    monkeypatch.setattr(core, "MAX_SOUND_RESULTS", 1)
    _, rows = g.engine.query("Play_Test")
    assert len(rows) == 1 and {"ambiguous_event", "truncated", "event_limit", "row_limit"} <= set(
        rows[0]["status_codes"]
    )


def test_failure_and_cancellation_are_not_negative_evidence(tmp_path):
    g = Gateway(tmp_path)
    g.block = lambda *args: True
    with pytest.raises(QueryBackendError, match="event_search_failed"):
        g.engine.query("Play_Test")
    with pytest.raises(QueryBackendError, match="audio_source_scan_failed"):
        g.engine.query("unknown.wav")
    g.engine.is_cancelled = lambda: True
    with pytest.raises(InterruptedError):
        g.engine.query("Play_Test")


def test_failed_child_query_never_means_no_audio(tmp_path):
    g = Gateway(tmp_path)
    g.block = lambda origin, select, fields: select == "children" and g.path_key in fields
    row = g.engine.query("Play_Test")[1][0]
    assert "source_query_failed" in row["status_codes"]
    assert row["actual_duration"] is None and "no_audio_source" not in row["status_codes"]


def test_effective_and_trim_fallback_is_conservative(tmp_path):
    g = Gateway(tmp_path, 2017)
    g.block = lambda origin, select, fields: "@@PositioningType" in fields or "@TrimEnd" in fields
    row = g.engine.query("Play_Test")[1][0]
    assert row["positioning"] == "3D" and row["actual_duration"] is None
    assert "trim_query_failed" in row["status_codes"]


def test_curve_non_finite_and_earliest_minimum():
    assert EventAudioQueryEngine.minimum_volume_distance([
        {"x": float("nan"), "y": -99}, {"x": 80, "y": -96}, {"x": 50, "y": -96},
    ]) == (50, -96)
    assert EventAudioQueryEngine.calculate_trimmed_duration(10, 1.25, 8.75) == (1.25, 8.75, 7.5)


def test_reverse_alias_with_missing_action_owner_cannot_claim_no_event(tmp_path):
    g = Gateway(tmp_path)
    del g.action["parent"]
    with pytest.raises(QueryBackendError, match="incomplete_reverse_action"):
        g.engine.query(str(g.wav))


def test_reverse_rechecks_cached_source_before_associating_changed_file(tmp_path):
    g = Gateway(tmp_path)
    assert g.engine._find_sources_by_wav(str(g.wav), [])
    g.source[g.return_key] = str(g.wav.parent / "replacement.wav")
    with pytest.raises(QueryBackendError, match="reverse_source_changed"):
        g.engine.query(str(g.wav))


def test_missing_detail_id_and_bad_trim_do_not_invite_guesses(tmp_path):
    g = Gateway(tmp_path)
    g.source["@TrimBegin"] = 1.99
    row = g.engine.query("Play_Test")[1][0]
    assert row["actual_duration"] is None and "trim_query_failed" in row["status_codes"]
    g = EventAudioQueryEngine(lambda *_: {"return": [{"id": guid(99), "type": "Event"}]})
    with pytest.raises(QueryBackendError, match="unexpected_event_response"):
        g.query(guid(1))


def test_orphan_overflow_is_never_reported_as_no_result(tmp_path, monkeypatch):
    g = Gateway(tmp_path)
    del g.rows[g.action["id"]]
    g.add(7, "AudioFileSource", "Other", g.sound, **{g.return_key: str(g.wav)})
    monkeypatch.setattr(core, "MAX_SOUND_RESULTS", 1)
    rows = g.engine.query(str(g.wav))[1]
    assert len(rows) == 1 and {"no_event", "truncated", "row_limit"} <= set(rows[0]["status_codes"])
