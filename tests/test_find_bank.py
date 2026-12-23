# -*- coding: utf-8 -*-
"""Live ShortID lookup and saved Bank media mapping share a read-only entry point."""

from contextlib import closing
import csv
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from watt.agent.errors import AgentError
from watt.agent.runner import HeadlessToolRunner
from watt.agent.runtime import AgentRuntime
from watt.tools.find_bank.tool import FindBankTool


@pytest.fixture
def bank_request(tmp_path):
    fields = {"platform": "Android"}
    for key, file in (("project_file", "Game.wproj"), ("bank_file", "UI.bnk"),
                      ("soundbanks_info", "SoundbanksInfo.xml")):
        path = tmp_path / file
        path.touch()
        fields[key] = str(path)
    return {"behavior": {"backend": "wwu"}, "tool_params": fields}


@pytest.fixture
def bank_mapper(monkeypatch):
    plan = {
        "backend": "wwu",
        "read_only": True,
        "bank_name": "UI",
        "bank_id": 42,
        "platform": "Android",
        "issues": ["inconsistent bank data"],
        "index": {"files": 3},
        "summary": {"media": 4},
        "coverage": [
            {
                "id": 11,
                "size": 20,
                "storage": "prefetch",
                "status": "matched",
                "evidence": "platform",
                "source_name": "Hit",
                "audio_file": "Hit.wav",
                "owner_name": "HitSound",
                "source_guid": "{A}",
                "owner_guid": "{B}",
                "source_short_id": 991,
                "language": "SFX",
            },
            {
                "id": 12,
                "size": 4,
                "storage": "embedded",
                "status": "ambiguous",
                "reason": "multiple_active_sources",
                "candidates": [{"source_guid": "{C}"}, {"source_guid": "{D}"}],
            },
            {
                "id": 13,
                "size": 0,
                "storage": "streamed",
                "status": "unresolved",
                "reason": "no_active_source_in_bank_scope",
            },
            {"id": 14, "size": 17, "storage": "conflict", "status": "conflict", "reason": "size mismatch"},
        ],
    }
    mapper = Mock(return_value=plan)
    monkeypatch.setattr("watt.tools.bank_media.map_bank_media", mapper)
    return mapper


def test_bank_media_cli_offline_permissions_and_full_export(bank_request, bank_mapper, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline bank mapping reached a live Wwise operation")

    tool = FindBankTool()
    capabilities = tool.get_cli_capabilities()
    assert capabilities["supported_backends"] == ["waapi", "wwu"] and not capabilities["wwu_can_fix"]
    schema = tool.get_param_schema()["properties"]
    assert set(bank_request["tool_params"]).issubset(schema["tool_params"]["properties"])
    assert "target" not in schema
    monkeypatch.setattr(FindBankTool, "_select_objects", forbidden)
    monkeypatch.setattr(FindBankTool, "_lookup_waapi_call", forbidden)
    with closing(AgentRuntime(artifact_dir=tmp_path / "artifacts")) as runtime:
        monkeypatch.setattr(runtime, "connect_waapi", forbidden)
        runner = HeadlessToolRunner(runtime)
        result = runner.run_tool(
            "find_bank", {**bank_request, "output": {"all": True, "export_csv": True}},
            acquire_waapi_lock=forbidden,
        )
    assert result["success"] and result["dry_run"] and not result["summary"]["fix_available"]
    assert result["plan"] == bank_mapper.return_value and len(result["items"]) == 4
    fields = bank_request["tool_params"]
    assert bank_mapper.call_args.args == (fields["project_file"], fields["bank_file"], fields["platform"])
    assert bank_mapper.call_args.kwargs["soundbanks_info"] == fields["soundbanks_info"]
    assert callable(bank_mapper.call_args.kwargs["cancelled"])
    with Path(result["artifacts"][0]["path"]).open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert header == result["headers"]
    assert [row[0] for row in rows] == ["11", "12", "13", "14"]
    assert {"HitSound", "Hit.wav", "{B}", "{A}", "991", "Android"}.issubset(rows[0])
    assert "{C}" in str(rows[1]) and "0" in rows[2] and "size mismatch" in rows[3]


@pytest.mark.parametrize("language", ["en", "zh"])
def test_bank_media_report_distinguishes_status_and_evidence(bank_request, bank_mapper, language):
    del bank_request["tool_params"]["soundbanks_info"]
    bank_mapper.return_value["evidence_scope"] = "didx_only"
    messages = json.loads((Path(__file__).parents[1] / "tools" / "find_bank" / "i18n" / f"{language}.json")
                          .read_text(encoding="utf-8"))
    tool = FindBankTool()
    tool.t = lambda key, *args: messages[key].format(*args)
    logs = []
    tool.log = lambda msg, page: logs.append(msg)
    result = tool.run(bank_request, None)
    assert bank_mapper.call_args.kwargs["soundbanks_info"] is None
    assert result.plan is bank_mapper.return_value and not result.can_fix
    report = [result.row_func(row) for row in result.items]
    assert [values[1] for values in report] == [
        messages["find_bank_media_status_" + kind] for kind in ("matched", "ambiguous", "unresolved", "conflict")
    ]
    assert report[0][4] == messages["find_bank_media_evidence_platform"]
    assert messages["find_bank_media_evidence_platform"] in "\n".join(logs)
    assert messages["find_bank_media_didx_only"] in result.message
    assert "Android" in result.message and "inconsistent bank data" in logs
    assert all(str(row["id"]) in "\n".join(logs) for row in result.items)


@pytest.mark.parametrize("invalid", [
    {"shortid": "101"}, {"shortids": [101]}, {"scope": "bank"}, {"select_in_wwise": True},
    {"platform": " "}, {"platform": 3}, {"bank_file": "other.wem"}, {"project_file": "missing.wproj"},
    {"soundbanks_info": "missing.xml"},
])
def test_invalid_bank_request_rejected_before_lookup(bank_request, bank_mapper, invalid):
    bank_request["tool_params"].update(invalid)
    tool = FindBankTool()
    assert not tool.validate_params(bank_request)[0]
    assert not tool.run(bank_request, None).success
    bank_mapper.assert_not_called()


@pytest.mark.parametrize("change", [
    {"backend": "waapi"}, {"backend": "invalid"}, {"apply_fix": True}, {"dry_run": False},
    {"recover": True}, {"plan_id": "x"}, {"selected_ids": ["1"]},
])
def test_bank_media_write_or_wrong_backend_is_blocked(bank_request, bank_mapper, change):
    bank_request["behavior"].update(change)
    assert not FindBankTool().run(bank_request, None).success
    bank_mapper.assert_not_called()


def test_cli_rejects_wwu_apply_before_permissions_and_mapping(bank_request, bank_mapper, tmp_path):
    bank_request["behavior"]["apply_fix"] = True
    with closing(AgentRuntime(artifact_dir=tmp_path / "artifacts")) as runtime:
        with pytest.raises(AgentError) as error:
            HeadlessToolRunner(runtime).run_tool("find_bank", bank_request)
        assert error.value.code == "PARAM_ERROR" and "read-only" in error.value.message
    bank_mapper.assert_not_called()


@pytest.mark.parametrize("error", [InterruptedError(), ValueError("Wrong platform")])
def test_cancelled_or_invalid_bank_never_falls_back_to_live_lookup(bank_request, bank_mapper, error):
    bank_mapper.side_effect = error
    tool = FindBankTool()
    tool._run_core = lambda *args, **kwargs: pytest.fail("Unexpected live lookup")
    result = tool.run(bank_request, None)
    assert not result.success and not result.items and not result.can_fix
    if isinstance(error, ValueError):
        assert result.message == "Wrong platform"


def _tool_with_lookup(waapi_call):
    tool = FindBankTool()
    tool._lookup_waapi_call = waapi_call
    tool.is_cancelled = lambda: False
    tool.log = lambda *args, **kwargs: None
    tool.update_progress = lambda *args, **kwargs: None
    return tool


def test_validate_params_accepts_shortids_without_shortid():
    tool = FindBankTool()
    ok, message = tool.validate_params({
        "tool_params": {"shortids": ["11", "22"], "object_scope": "actor_mixer"},
    })
    assert ok is True, message


def test_validate_params_requires_a_shortid():
    tool = FindBankTool()
    ok, message = tool.validate_params({"tool_params": {"object_scope": "all"}})
    assert ok is False
    assert "shortid" in message


def test_find_bank_batch_keeps_all_matches_from_one_scan():
    calls = []

    def waapi_call(_procedure, args, _options):
        calls.append(args["from"]["path"][0])
        return {
            "return": [
                {
                    "id": "{11111111-1111-1111-1111-111111111111}",
                    "name": "Wind_01",
                    "type": "Sound",
                    "path": "\\Actor-Mixer Hierarchy\\Wind_01",
                    "shortId": 11,
                },
                {
                    "id": "{22222222-2222-2222-2222-222222222222}",
                    "name": "Wind_01_Source",
                    "type": "AudioFileSource",
                    "path": "\\Actor-Mixer Hierarchy\\Wind_01\\Wind_01_Source",
                    "shortId": 11,
                },
                {
                    "id": "{33333333-3333-3333-3333-333333333333}",
                    "name": "Wind_03",
                    "type": "Sound",
                    "path": "\\Actor-Mixer Hierarchy\\Wind_03",
                    "shortId": 33,
                },
            ]
        }

    tool = _tool_with_lookup(waapi_call)
    result = tool._run_core([11, 33, 99], scope="actor_mixer")
    assert result.success is True
    names = {item["name"] for item in result.items}
    assert names == {"Wind_01", "Wind_01_Source", "Wind_03"}
    assert {item["shortId"] for item in result.items} == {11, 33}
    assert calls == ["\\Actor-Mixer Hierarchy"]


@pytest.mark.parametrize(("scope", "wanted"), [
    ("actor_mixer", {"Sound"}), ("music", {"AudioFileSource", "MusicSegment", "Track"}),
])
def test_find_bank_can_separate_music_from_merged_container_results(scope, wanted):
    from watt.tools.base_tool import ToolContext

    def lookup(_procedure, args, _options):
        assert args["from"]["path"] == [r"\Containers"]
        return {"return": [
            {"id": f"id{i}", "name": kind, "type": kind, "shortId": i, "path": rf"\Containers\{folder}\{kind}"}
            for i, (kind, folder) in enumerate((
                ("Sound", "Music Stingers"), ("AudioFileSource", "Music (Migrated)"),
                ("MusicSegment", "Music"), ("Track", "Another Work Unit"),
            ), 1)
        ]}

    tool = _tool_with_lookup(lookup)
    tool._context = ToolContext(wwise_version_getter=lambda: "2026.1.5.9357")
    result = tool._run_core([1, 2, 3, 4], scope=scope)
    assert result.success
    assert {row["type"] for row in result.items} == wanted


def test_find_bank_falls_back_when_range_transform_fails():
    def waapi_call(_procedure, args, _options):
        if any("range" in item for item in args.get("transform") or []):
            return None
        return {
            "return": [
                {
                    "id": "{aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa}",
                    "name": "Snowstorm",
                    "type": "Sound",
                    "path": "\\Actor-Mixer Hierarchy\\Snowstorm",
                    "shortId": 373319181,
                }
            ]
        }

    tool = _tool_with_lookup(waapi_call)
    result = tool._run_core([373319181], scope="actor_mixer")
    assert result.success is True
    assert result.items[0]["name"] == "Snowstorm"


def test_cli_usage_example_batches_shortids_on_actor_mixer():
    tool = FindBankTool()
    example = tool.get_cli_usage_example()
    assert example["tool_params"]["object_scope"] == "actor_mixer"
    assert example["tool_params"]["shortids"] == ["725005890", "523468329"]
    recipe = tool.get_cli_write_recipe()
    assert "shortids" in recipe
    assert "one process per ID" in recipe or "one WATT process per ID" in recipe


@pytest.mark.parametrize("first_reply,selected", [({}, 501), (None, 1)])
def test_select_in_wwise_counts_all_batches(first_reply, selected):
    tool = FindBankTool()
    tool.t = lambda key, *args: " ".join(map(str, (key, *args)))
    matches = [{"id": str(index), "shortId": 11} for index in range(501)]
    tool._collect_matches_for_scope = lambda *_: matches
    batch_sizes = []
    replies = iter([first_reply, {}])

    def select_objects(uri, args):
        assert uri == "ak.wwise.ui.desktop.selectObjects"
        batch_sizes.append(len(args["objects"]))
        return next(replies)

    tool.safe_call_waapi = select_objects
    result = tool.run({
        "tool_params": {"shortid": "11", "select_in_wwise": True},
        "behavior": {"apply_fix": True},
    }, None)
    assert batch_sizes == [500, 1]
    assert result.success is (selected == 501)
    assert result.items == matches
    expected_summary = "find_bank_select_success 501" if selected == 501 else "find_bank_select_incomplete 1 501"
    assert result.message.endswith(expected_summary)


def test_http_client_receives_object_get_timeout():
    from watt.tools.utils import ToolWaapiHelper

    class _Http:
        transport = "http"

        def __init__(self):
            self.kwargs = None

        def call(self, procedure, args, **kwargs):
            self.kwargs = kwargs
            return {}

    client = _Http()
    ToolWaapiHelper._invoke_client(client, "ak.wwise.core.object.get", {}, {"return": ["id"]}, 60)
    assert client.kwargs["timeout"] == 60.0

    class _Wamp:
        transport = "wamp"

        def __init__(self):
            self.kwargs = None

        def call(self, procedure, args, **kwargs):
            self.kwargs = kwargs
            return {}

    wamp = _Wamp()
    ToolWaapiHelper._invoke_client(wamp, "ak.wwise.core.object.get", {}, {"return": ["id"]}, 60)
    assert wamp.kwargs == {"options": {"return": ["id"]}}
