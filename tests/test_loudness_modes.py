from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree as ET

import pytest

from watt.agent.schemas import serialize_tool_result
from watt.tools.check_loudness import chain, render
from watt.tools.check_loudness.tool import CheckLoudnessTool
from . import test_audio_checks_wwu as audio_checks_wwu_fixtures
from .test_audio_checks_wwu import guid, offline_tool, params

audio_project = audio_checks_wwu_fixtures.audio_project


def test_usage_example_does_not_request_playback():
    tool = CheckLoudnessTool()
    request = tool.get_cli_capabilities()["usage_example"]
    assert tool.validate_params(request)[0]
    assert "confirm_playback" not in request["tool_params"]


def test_loudness_keeps_incomplete_and_cached_evidence(audio_project):
    tool = offline_tool(CheckLoudnessTool)
    request = params(audio_project, {"mode": "loudness", "sample_peak_threshold": -9})
    raw = serialize_tool_result(tool.run(request, None))
    assert raw["success"] and raw["plan"]["mode"] == "loudness"
    assert raw["plan"]["thresholds"]["lufs_i"] == -23
    first = raw["items"][0]
    assert first["sample_peak"] == pytest.approx(-6.0206, abs=.01)
    assert first["lufs_i"] is None and "too_short" in first["status_codes"]
    assert first["exceeded"] == ["sample_peak"]
    assert len(raw["items"]) == raw["plan"]["incomplete"] == 5
    request["tool_params"]["sample_peak_threshold"] = -1
    repeat = tool.run(request, None)
    assert repeat.items[0]["exceeded"] == []
    assert repeat.plan["wav_cache"]["disk_hits"] == 2
    assert tool.run(params(audio_project, {}), None).headers[1] == "RMS(dBFS)"


def test_wwu_does_not_invent_bus_evidence(audio_project):
    tool = offline_tool(CheckLoudnessTool)
    request = params(audio_project, {"mode": "static"})
    result = tool.run(request, None)
    assert result.success and result.plan["estimate_excludes"]
    row = result.items[0]
    assert row["gain_db"] is None and row["estimated_sample_peak"] is None and row["gain_error"]
    assert row["sample_peak"] is not None
    request["tool_params"]["platform"] = "unknown"
    assert not tool.run(request, None).success


def test_platform_variations_and_dynamic_curves():
    batch = SimpleNamespace(index=SimpleNamespace(project=ET.fromstring(
        '<Project><SharedValues><SharedPropertyList ClassName="Bus"><PropertyList>'
        '<Property Name="Volume" Type="Real64" Value="-3"/>'
        '</PropertyList></SharedPropertyList></SharedValues></Project>')))
    bus = ET.fromstring('<Bus><PropertyList><Property Name="Volume" Type="Real64"><RTPCList/></Property>'
                        '<Property Name="BusVolume" Type="Real64"><ValueList><Value>-1</Value>'
                        '<Value Platform="Android">1</Value></ValueList><RTPCList/></Property></PropertyList></Bus>')
    assert chain._saved_gain(batch, bus, "Volume", None) == -3
    assert chain._saved_gain(batch, bus, "BusVolume", None) is None
    assert chain._saved_gain(batch, bus, "BusVolume", "Android") == 1
    assert chain._saved_gain(batch, bus, "BusVolume", "Windows") == -1


@pytest.mark.parametrize("actor_type", ["ActorMixer", "PropertyContainer"])
def test_live_voice_ancestors_continue_above_bus_override_and_shared_bus_is_fetched_once(actor_type):
    data = {}

    def node(n, parent, kind, **props):
        data[guid(n)] = dict(id=guid(n), parent={"id": guid(parent)} if parent else None,
                             type=kind, **{"@" + k: v for k, v in props.items()})

    node(1, 2, "AudioFileSource", VolumeOffset=-1)
    node(2, 3, "Sound", Volume=2, MakeUpGain=0, OutputBusVolume=-3,
         OverrideOutput=True, OutputBus={"id": guid(5)})
    node(3, 4, actor_type, Volume=1, MakeUpGain=1, OverrideOutput=False, OutputBusVolume=12)
    node(4, None, "WorkUnit")
    node(5, 4, "Bus", Volume=3, MakeUpGain=0, BusVolume=-4)
    tool = CheckLoudnessTool()
    calls = []

    def objects(method, args):
        calls.extend(args["from"]["id"])
        return {"return": [data[gid] for gid in args["from"]["id"]]}

    tool.safe_call_waapi = objects
    rows = [{"guid": guid(2), "source_guid": guid(1)} for _ in range(20)]
    chain.live_chains(tool, rows)
    assert calls.count(guid(5)) == 1 and all(row["gain_db"] == -1 for row in rows)
    data[guid(3)]["parent"] = {"id": guid(2)}
    chain.live_chains(tool, rows)
    assert all(row["gain_db"] is None for row in rows)


@pytest.mark.parametrize("options", [
    {"mode": "render"}, {"mode": "render", "confirm_playback": True, "capture_seconds": 31},
    {"mode": "loudness", "platform": "Android"}, {"mode": "loudness", "confirm_playback": False},
    {"mode": "unknown"}, {"lufs_i_threshold": float("nan")}, {"momentary_max_threshold": True},
    {"sample_peak_threshold": 1}, {"threshold": None},
])
def test_fail_closed_options(options):
    assert not CheckLoudnessTool().validate_params({"tool_params": options})[0]


def test_render_requires_both_gates_and_rejects_unavailable_capture(monkeypatch):
    tool = CheckLoudnessTool()
    request = {"tool_params": {"mode": "render", "confirm_playback": True},
               "target": {"mode": "ids", "ids": [guid(22)]}}
    capture = Mock(return_value={"wav_path": "", "status_codes": ["not_available"]})
    monkeypatch.setattr(render, "render", capture)
    policy = Mock(allow_playback=False)
    ctx = SimpleNamespace(permission_policy=policy)
    tool.require_cli_action_permissions(request, policy)
    policy.require_playback.assert_called_once()
    assert not tool.run(request, ctx).success
    capture.assert_not_called()
    policy.allow_playback = True
    result = tool.run(request, ctx)
    assert not result.success and result.plan["capture"]["status_codes"] == ["not_available"]
    capture.assert_called_once()
