"""Verify the public batch contract, including CLI serialization."""
from types import SimpleNamespace

import pytest

from watt.agent.schemas import serialize_tool_result
from watt.tools.event_audio_query import tool
from watt.tools.event_audio_query.core import QueryBackendError, parse_query_input
from . import test_wwu_references as wwu_references_fixtures
from .test_wwu_references import guid

saved = wwu_references_fixtures.saved


def test_batch_cli_results_keep_typed_fields_and_correlate_repeated_inputs(saved):
    inputs = ["play", "play", "/Game/Audio/play.play", "absent", "ambiguous.wem"]
    request = {"behavior": {"backend": "wwu"}, "tool_params": {"project_file": str(saved), "inputs": inputs}}
    result = tool.EventAudioQueryTool().run(request, None)
    data = serialize_tool_result(result)
    assert not data["success"]
    assert [x["input"] for x in data["plan"]["coverage"]] == inputs
    assert [x["input_index"] for x in data["items"]] == [0, 0, 1, 1, 2, 2, 3, 4]
    for row in data["items"][:6]:
        assert row["event_id"] == guid(201) and row["action_type"] == 1
        assert isinstance(row["bank_names"], list)
        assert ("ue_name_inferred" in row["status_codes"]) == (row["input_index"] == 2)
    assert data["items"][-2]["status_codes"] == ["not_found"]
    assert data["items"][-1]["status_codes"] == ["invalid_input"]


@pytest.mark.parametrize("bad", [
    {"behavior": {"apply_fix": True}}, {"behavior": {"dry_run": False}},
    {"behavior": {"backend": "wwu"}}, {"target": {"mode": "selection"}},
    {"tool_params": {"inputs": ["one\ntwo"]}}, {"tool_params": {"inputs": ["x"] * 501}},
    {"tool_params": {"inputs": ["Play"], "project_file": "unbound.wproj"}},
])
def test_reject_mutations_and_ambiguous_requests(bad):
    assert not tool.EventAudioQueryTool().validate_params({"tool_params": {"inputs": ["Play"]}, **bad})[0]


def test_failed_lookup_does_not_hide_other_results_or_truncated_tail(monkeypatch):
    count = []

    def lookup(value):
        count.append(value)
        if value == "unknown":
            raise QueryBackendError("offline")
        return None, [{"sound_name": str(n)} for n in range(10)]

    monkeypatch.setattr(tool, "MAX_ROWS", 4)
    inputs = ["unknown", "many", "last"]
    items, coverage = tool.EventAudioQueryTool()._trace(
        SimpleNamespace(query=lookup), inputs, list(map(parse_query_input, inputs)), "waapi")
    assert count == inputs[:2]
    assert len(items) == 4
    assert [entry["status_codes"] for entry in coverage] == [["query_failed"], ["truncated"], ["truncated"]]
    assert coverage[-1]["matches"] == 0
    assert tool._cell(" =cmd()").startswith("'")
