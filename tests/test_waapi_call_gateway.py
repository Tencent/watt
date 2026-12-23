# -*- coding: utf-8 -*-
"""调用收口：按已保存的 SDK 页面改写 object.get，并归一化响应字段。"""
from pathlib import Path

import pytest

from watt.core.waapi_compat import adapt_call, call_compat, denormalize_object_path, path_candidates
from watt.tools.utils import ToolWaapiHelper

ROOT = Path(__file__).resolve().parents[1]
SDK_PUBLIC = ROOT / "docs" / "sdk_public"
SDK_2017 = ROOT / "docs" / "WwiseSDK_Windows_2017_old_backup" / "ak__wwise__core__object__get.html"


class _RecordingClient:
    def __init__(self, result=None):
        self.calls = []
        self.result = result if result is not None else {"return": []}

    def call(self, procedure, args=None, options=None):
        self.calls.append((procedure, args, options))
        return self.result


@pytest.mark.parametrize(
    ("version", "keeps_waql", "rewrites_root"),
    [
        ("2017.1.9", False, False),
        ("2018.1", False, False),
        ("2019.2", False, False),
        ("2020", False, False),
        ("2021.1", True, False),
        ("2022.1.19", True, False),
        ("2023.1", True, False),
        ("2024.1", True, False),
        ("2025.1.12", True, True),
        ("2025.1.13.9318", True, True),
        ("2026.1.5.9357", True, True),
    ],
)
def test_year_matrix_for_waql_and_root_path(version, keeps_waql, rewrites_root):
    adapted = adapt_call(
        version,
        "ak.wwise.core.object.get",
        {
            "waql": "$ Sound",
            "from": {"path": ["\\Actor-Mixer Hierarchy\\Work"]},
        },
    )
    assert ("waql" in adapted.args) is keeps_waql
    path = adapted.args["from"]["path"][0]
    if rewrites_root:
        assert path.startswith("\\Containers\\")
    else:
        assert path.startswith("\\Actor-Mixer Hierarchy\\")


@pytest.mark.parametrize(
    ("version", "return_name"),
    [
        ("2017", "sound:originalWavFilePath"),
        ("2018", "sound:originalWavFilePath"),
        ("2019", "sound:originalWavFilePath"),
        ("2020", "sound:originalWavFilePath"),
        ("2021", "sound:originalWavFilePath"),
        ("2022", "originalFilePath"),
        ("2023", "originalFilePath"),
        ("2024", "originalFilePath"),
        ("2025", "originalFilePath"),
        ("2026", "originalFilePath"),
    ],
)
def test_original_file_path_return_name_by_year(version, return_name):
    adapted = adapt_call(
        version,
        "ak.wwise.core.object.get",
        options={"return": ["originalFilePath"]},
    )
    assert adapted.options["return"] == [return_name]


@pytest.mark.parametrize("version,legacy", [
    ("2017.1.9", True), ("2018.1", False), ("2019.1", False), ("2022.1", False), ("2025.1", False),
])
def test_digit_leading_accessors_warn_only_for_legacy_return_schema(version, legacy):
    direct = {"return": ["id", "@OverridePositioning", "@3DSpatialization"]}
    nested = {"return": ["@@3DPositionSource", "@@Volume"]}
    adapted = adapt_call(version, "ak.wwise.core.object.get", {"options": nested}, direct)
    assert adapted.options == direct and adapted.args["options"] == nested
    assert not adapted.downgrades
    if legacy:
        assert len(adapted.warnings) == 2
        assert "digit-leading accessor '@3DSpatialization'" in adapted.warnings[0]
        assert "digit-leading accessor '@@3DPositionSource'" in adapted.warnings[1]
    else:
        assert not adapted.warnings


def test_connection_manager_binds_compat_client():
    from watt.core.wapi.compat_client import CompatWaapiClient
    from watt.core.wapi.connection_manager import WapiConnectionManager

    manager = WapiConnectionManager()
    raw = _RecordingClient()
    manager._bind_client(raw)
    assert isinstance(manager.client, CompatWaapiClient)
    assert manager.client.inner is raw


def test_wamp_reports_2017_unknown_objects_only_for_target_lookups(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from autobahn.wamp import ApplicationError
    from waapi import WaapiClient, WaapiRequestFailed
    from watt.core.waapi_compat.client import report_unknown_objects
    from watt.core.wapi.discovery import open_wamp_client
    from watt.tools.event_targets import resolve_action_targets

    def initialize(self, url, allow_exception=False):
        assert allow_exception
        self._decoupler = None  # No network worker for the SDK destructor to disconnect.

    def request(self, uri, args=None, **kwargs):
        ids = (args or {}).get("from", {}).get("id", [])
        if "bad" in ids:
            raise WaapiRequestFailed(ApplicationError("ak.wwise.query.unknown_object"))
        if "blocked" in ids:
            raise WaapiRequestFailed(ApplicationError("ak.wwise.locked"))
        return {"return": [{"id": guid, "type": "Sound"} for guid in ids]}

    def subscribe(self, *args, **kwargs):
        raise WaapiRequestFailed(ApplicationError("ak.wwise.query.unknown_object"))

    monkeypatch.setattr(WaapiClient, "__init__", initialize)
    monkeypatch.setattr(WaapiClient, "call", request)
    monkeypatch.setattr(WaapiClient, "subscribe", subscribe)
    client = open_wamp_client("ws://127.0.0.1:8080/waapi")
    helper = ToolWaapiHelper(client, version_getter=lambda: "2017.1.9")
    get = "ak.wwise.core.object.get"
    bad = {"from": {"id": ["bad"]}}
    assert client.call(get, bad) is None
    actions = [{"@Target": {"id": guid}} for guid in ("good", "bad", "blocked")]
    checked = resolve_action_targets(actions, helper.call, lambda: False)
    assert [target.status for target in checked] == ["valid", "dangling", "unknown"]
    assert client.call(get, bad) is None

    with report_unknown_objects(), ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(WaapiRequestFailed) as exc:
            client.call(get, bad)
        assert exc.value.uri == "ak.wwise.query.unknown_object"
        assert pool.submit(client.call, get, bad).result() is None
        assert client.call("ak.wwise.core.object.setName", bad) is None
        assert client.call(get, {"from": {"id": ["blocked"]}}) is None
        assert client.subscribe("topic", lambda: None) is None
    assert client.call(get, bad) is None


@pytest.mark.parametrize("supplied", ["IsZeroLatency", "IsZeroLantency"])
@pytest.mark.parametrize(("version", "wire_name"), [
    ("2017.1.9", "IsZeroLantency"),
    ("2021.1", "IsZeroLantency"),
    ("2022.1", "IsZeroLatency"),
])
def test_zero_latency_reads_and_writes_use_the_same_wire_name(version, wire_name, supplied):
    query = adapt_call(version, "ak.wwise.core.object.get", options={"return": [f"@@{supplied}"]})
    args = {"object": "{id}", "property": supplied, "value": False, "platform": "Windows"}
    write = adapt_call(version, "ak.wwise.core.object.setProperty", args)

    assert query.options["return"] == [f"@@{wire_name}"]
    assert write.args == {**args, "property": wire_name}
    assert args["property"] == supplied


@pytest.mark.parametrize("legacy_first", [True, False])
@pytest.mark.parametrize("legacy,canonical,old,new", [
    ("@IsZeroLantency", "@IsZeroLatency", True, False),
    ("@@isZeroLantency", "@@IsZeroLatency", False, True),
    ("sound_originalWavFilePath", "originalFilePath", "legacy.wav", "current.wav"),
])
def test_compat_client_preserves_both_explicit_alias_values(legacy_first, legacy, canonical, old, new):
    from watt.core.waapi_compat.client import CompatWaapiClient

    fields = [(legacy, old), (canonical, new)]
    response = {"return": [dict(fields if legacy_first else reversed(fields)), {legacy: old}]}
    client = CompatWaapiClient(_RecordingClient(response), lambda: "2017.1.9")
    rows = client.call("ak.wwise.core.object.get", {"from": {"id": ["a", "b"]}})["return"]
    assert rows == [{legacy: old, canonical: new}, {legacy: old, canonical: old}]
    assert response["return"] == [dict(fields), {legacy: old}]


def test_unregistered_write_property_is_forwarded_verbatim():
    args = {"object": "{id}", "property": "CustomPluginProperty", "value": "IsZeroLatency"}
    assert adapt_call("2017.1", "ak.wwise.core.object.setProperty", args).args == args


def test_simple_waql_becomes_oftype_on_2019():
    adapted = adapt_call(
        "2019.1.11",
        "ak.wwise.core.object.get",
        {"waql": "$ Sound"},
    )
    assert "waql" not in adapted.args
    assert adapted.args["from"] == {"ofType": ["Sound"]}
    assert adapted.downgrades


def test_simple_waql_stays_on_2021():
    adapted = adapt_call(
        "2021.1.14",
        "ak.wwise.core.object.get",
        {"waql": "$ Sound"},
    )
    assert adapted.args["waql"] == "$ Sound"
    assert not adapted.downgrades


def test_complex_waql_is_not_rewritten():
    query = '$ from type Sound where Volume < 0'
    adapted = adapt_call("2017.1", "ak.wwise.core.object.get", {"waql": query})
    assert adapted.args["waql"] == query
    assert adapted.warnings


def test_2025_root_path_and_type_follow_migration_page():
    adapted = adapt_call(
        "2025.1.12",
        "ak.wwise.core.object.get",
        {
            "from": {
                "path": ["\\Actor-Mixer Hierarchy\\Default Work Unit"],
                "ofType": ["Actor-Mixer"],
            }
        },
    )
    assert adapted.args["from"]["path"] == ["\\Containers\\Default Work Unit"]
    assert adapted.args["from"]["ofType"] == ["Property Container"]


@pytest.mark.parametrize("version", ["2025.1.13.9318", "2026.1.5.9357"])
def test_renamed_project_roots_work_without_a_trailing_separator(version):
    roots = [r"\Actor-Mixer Hierarchy", r"\Master-Mixer Hierarchy", r"\Interactive Music Hierarchy",
             r"\Audio Devices", "Actor-Mixer Hierarchy", r"\Actor-Mixer Hierarchy Extra"]
    adapted = adapt_call(version, "ak.wwise.core.object.get", {"from": {"path": roots}})
    assert adapted.args["from"]["path"] == [
        r"\Containers", r"\Busses", r"\Containers\Music (Migrated)", r"\Devices",
        "Containers", r"\Actor-Mixer Hierarchy Extra",
    ]
    assert path_candidates(version, r"\Containers\Music (Migrated)") == (
        r"\Containers\Music (Migrated)", r"\Interactive Music Hierarchy"
    )
    assert path_candidates("2024.1", r"\Actor-Mixer Hierarchy") == (r"\Actor-Mixer Hierarchy",)


def test_2026_music_object_type_changes_do_not_affect_2025():
    from watt.core.waapi_compat import type_candidates

    query = {"from": {"ofType": ["ActorMixer", "MusicSegment", "MusicTrack", "MusicClip", "Sound"]}}
    old = adapt_call("2025.1.13.9318", "ak.wwise.core.object.get", query)
    new = adapt_call("2026.1.5.9357", "ak.wwise.core.object.get", query)
    assert old.args["from"]["ofType"] == ["PropertyContainer", "MusicSegment", "MusicTrack", "MusicClip", "Sound"]
    assert new.args["from"]["ofType"] == ["PropertyContainer", "Segment", "Track", "AudioClip", "Sound"]
    assert type_candidates(2026, "Track") == ("Track", "MusicTrack")
    assert type_candidates(2025, "MusicTrack") == ("MusicTrack",)


def test_2024_path_is_unchanged():
    path = "\\Actor-Mixer Hierarchy\\Default Work Unit"
    adapted = adapt_call(
        "2024.1.18",
        "ak.wwise.core.object.get",
        {"from": {"path": [path]}},
    )
    assert adapted.args["from"]["path"] == [path]
    assert not any(note.startswith("path ") for note in adapted.downgrades)


def test_master_audio_bus_is_not_renamed():
    adapted = adapt_call(
        "2025.1",
        "ak.wwise.core.object.get",
        {"from": {"path": ["\\Master-Mixer Hierarchy\\Default Work Unit\\Master Audio Bus"]}},
    )
    assert adapted.args["from"]["path"] == [
        "\\Busses\\Default Work Unit\\Master Audio Bus"
    ]


def test_nested_return_name_follows_2017_property_table():
    adapted = adapt_call(
        "2017.1.9",
        "ak.wwise.core.object.get",
        {"from": {"ofType": ["Sound"]}, "options": {"return": ["originalFilePath"]}},
    )
    assert adapted.args["options"]["return"] == ["sound:originalWavFilePath"]


def test_helper_sends_downgraded_waql_and_keeps_legacy_response_field():
    client = _RecordingClient(
        {"return": [{"sound_originalWavFilePath": "C:/a.wav", "name": "Hit"}]}
    )
    helper = ToolWaapiHelper(client, version_getter=lambda: "2017.1.9")

    result = helper.call(
        "ak.wwise.core.object.get",
        {"waql": "$ Sound", "options": {"return": ["originalFilePath", "name"]}},
    )

    procedure, args, options = client.calls[0]
    assert procedure == "ak.wwise.core.object.get"
    assert args["from"]["ofType"] == ["Sound"]
    assert "waql" not in args
    assert args["options"]["return"][0] == "sound:originalWavFilePath"
    assert options is None
    assert result["return"][0]["originalFilePath"] == "C:/a.wav"
    assert result["return"][0]["sound_originalWavFilePath"] == "C:/a.wav"


def test_compat_client_rewrites_project_root_for_2025_and_is_idempotent():
    from watt.core.wapi.compat_client import CompatWaapiClient

    client = _RecordingClient()
    wrapped = CompatWaapiClient(client, lambda: "2025.1.12")
    wrapped.call(
        "ak.wwise.core.object.get",
        {"from": {"path": ["\\Actor-Mixer Hierarchy\\Default Work Unit"]}},
        options={"return": ["id", "path"]},
    )
    procedure, args, options = client.calls[0]
    assert procedure == "ak.wwise.core.object.get"
    assert args["from"]["path"] == ["\\Containers\\Default Work Unit"]
    assert options == {"return": ["id", "path"]}

    again = adapt_call("2025.1.12", procedure, args, options)
    assert again.args["from"]["path"] == ["\\Containers\\Default Work Unit"]


def test_compat_client_skips_adapt_before_version_is_known():
    from watt.core.wapi.compat_client import CompatWaapiClient

    client = _RecordingClient()
    wrapped = CompatWaapiClient(client, lambda: "")
    wrapped.call("ak.wwise.core.getInfo")
    procedure, args, options = client.calls[0]
    assert procedure == "ak.wwise.core.getInfo"
    assert args == {}
    assert options is None


def test_helper_leaves_call_unchanged_when_version_is_unknown():
    client = _RecordingClient()
    helper = ToolWaapiHelper(client, version_getter=lambda: "")
    helper.call("ak.wwise.core.object.get", {"waql": "$ Sound"})
    _, args, _ = client.calls[0]
    assert args["waql"] == "$ Sound"


@pytest.mark.skipif(not SDK_2017.is_file(), reason="local 2017 SDK snapshot is not present")
def test_2017_snapshot_has_no_waql_argument():
    text = SDK_2017.read_text(encoding="utf-8", errors="replace")
    assert "waql" not in text.lower()


@pytest.mark.skipif(
    not (SDK_PUBLIC / "2021.1.14_8108" / "ak_wwise_core_object_get.html").is_file(),
    reason="downloaded 2021 SDK snapshot is not present",
)
def test_2021_snapshot_documents_waql_and_actor_mixer_path():
    text = (SDK_PUBLIC / "2021.1.14_8108" / "ak_wwise_core_object_get.html").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "Wwise SDK 2021.1.14" in text
    assert ">waql<" in text
    assert "Actor-Mixer Hierarchy" in text
    assert "originalFilePath" not in text


@pytest.mark.skipif(
    not (SDK_PUBLIC / "2025.1.12_9287" / "whatsnew_2025_1_migration.html").is_file(),
    reason="downloaded 2025 SDK snapshot is not present",
)
def test_2025_migration_page_documents_path_and_type_renames():
    text = (SDK_PUBLIC / "2025.1.12_9287" / "whatsnew_2025_1_migration.html").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "Wwise SDK 2025.1.12" in text
    assert "Actor-Mixer Hierarchy" in text and "Containers" in text
    assert "Property Container" in text
    assert "Main Audio Bus" in text
    assert "defaultWorkUnits" in text


def test_denormalize_music_migrated_path_before_actor_mixer():
    music = r"\Containers\Music (Migrated)\Work"
    restored = denormalize_object_path("2025.1", music)
    assert restored == r"\Interactive Music Hierarchy\Work"
    assert path_candidates("2025.1", music)[1] == restored
    assert denormalize_object_path("2025.1", r"\Containers\Work") == r"\Actor-Mixer Hierarchy\Work"
    assert denormalize_object_path("2024.1", music) == music
    assert denormalize_object_path("2024.1.10", music) == music


class _RejectingClient:
    def __init__(self, reject):
        self.reject = reject
        self.calls = []

    def call(self, procedure, args=None, options=None):
        self.calls.append((procedure, args, options))
        if self.reject(args or {}):
            raise RuntimeError("rejected")
        return {"ok": True}


def test_call_compat_retries_remaining_path_candidate_on_2025():
    music = r"\Containers\Music (Migrated)\Work"
    client = _RejectingClient(
        lambda args: (args.get("from") or {}).get("path") == [music]
    )
    result = call_compat(
        client,
        "2025.1",
        "ak.wwise.core.object.get",
        {"from": {"path": [music]}},
    )
    assert result == {"ok": True}
    assert len(client.calls) == 2
    assert client.calls[1][1]["from"]["path"] == [r"\Interactive Music Hierarchy\Work"]


def test_call_compat_retries_remaining_type_candidate_on_2025():
    client = _RejectingClient(
        lambda args: (args.get("from") or {}).get("ofType") == ["Property Container"]
    )
    result = call_compat(
        client,
        "2025.1",
        "ak.wwise.core.object.get",
        {"from": {"ofType": ["Actor-Mixer"]}},
    )
    assert result == {"ok": True}
    assert len(client.calls) == 2
    assert client.calls[0][1]["from"]["ofType"] == ["Property Container"]
    assert client.calls[1][1]["from"]["ofType"] == ["Actor-Mixer"]


def test_call_compat_2024_1_10_sends_exactly_one_call_when_it_fails():
    music = r"\Containers\Music (Migrated)\Work"
    client = _RejectingClient(lambda args: True)
    with pytest.raises(RuntimeError, match="rejected"):
        call_compat(
            client,
            "2024.1.10",
            "ak.wwise.core.object.get",
            {"from": {"path": [music], "ofType": ["Actor-Mixer"]}},
        )
    assert len(client.calls) == 1
    assert client.calls[0][1]["from"]["path"] == [music]
    assert client.calls[0][1]["from"]["ofType"] == ["Actor-Mixer"]


@pytest.mark.parametrize("entry", ["connection", "tool", "tool_with_connection"])
@pytest.mark.parametrize("transport", ["http", "wamp"])
def test_object_query_retries_through_runtime_entries(entry, transport):
    from watt.core.wapi.compat_client import CompatWaapiClient

    old_path = r"\Interactive Music Hierarchy\Work"
    new_path = r"\Containers\Music (Migrated)\Work"
    attempts = []

    class Client:
        def call(self, uri, args, **kwargs):
            attempts.append((uri, args["from"]["path"], args["from"]["ofType"], kwargs))
            if args["from"] == {"path": [old_path], "ofType": ["Actor-Mixer"]}:
                return {"return": [{"sound_originalWavFilePath": "audio.wav"}]}
            if transport == "http":
                raise RuntimeError("unknown Wwise selector")
            return None  # waapi-client defaults to suppressing WAMP application errors.

    raw = Client()
    raw.transport = transport

    def version():
        return "2025.1.12"

    client = raw if entry == "tool" else CompatWaapiClient(raw, version)
    if entry.startswith("tool"):
        client = ToolWaapiHelper(client, version_getter=version)
    uri = "ak.wwise.core.object.get"
    selectors = {"from": {"path": [old_path], "ofType": ["Actor-Mixer"]}}
    options = {"return": ["originalFilePath"]}
    result = client.call(uri, selectors, options=options, timeout=1.5)

    expected_kwargs = {"options": options}
    if transport == "http":
        expected_kwargs["timeout"] = 1.5
    assert attempts == [
        (uri, [new_path], ["Property Container"], expected_kwargs),
        (uri, [old_path], ["Actor-Mixer"], expected_kwargs),
    ]
    assert result["return"][0]["originalFilePath"] == "audio.wav"
    assert selectors["from"] == {"path": [old_path], "ofType": ["Actor-Mixer"]}


def test_versioned_query_keeps_empty_results_and_propagates_transport_errors():
    from watt.core.wapi.compat_client import CompatWaapiClient

    payload = {"from": {"ofType": ["Property Container"]}}
    empty = _RecordingClient({"return": []})
    assert CompatWaapiClient(empty, lambda: "2025.1").call("ak.wwise.core.object.get", payload) == {"return": []}
    assert len(empty.calls) == 1

    class Disconnected(_RecordingClient):
        def call(self, *args, **kwargs):
            super().call(*args, **kwargs)
            raise ConnectionError("connection lost")

    offline = Disconnected()
    with pytest.raises(ConnectionError):
        CompatWaapiClient(offline, lambda: "2025.1").call("ak.wwise.core.object.get", payload)
    assert len(offline.calls) == 1


def test_aliases_are_bounded_for_batches_and_never_replay_writes():
    # Some callers already use the canonical type spelling.
    client = _RejectingClient(lambda args: args["from"]["ofType"] == ["Property Container"])
    query = "ak.wwise.core.object.get"
    assert call_compat(client, "2025.1", query, {"from": {"ofType": ["Property Container"]}}) == {"ok": True}
    assert client.calls[-1][1]["from"]["ofType"] == ["Actor-Mixer"]

    batch = {"from": {"path": [rf"\Actor-Mixer Hierarchy\Item{i}" for i in range(10)]}}
    failed = _RejectingClient(lambda args: True)
    with pytest.raises(RuntimeError, match="rejected"):
        call_compat(failed, "2025.1", query, batch)
    assert 1 < len(failed.calls) <= 9
    assert failed.calls[1][1]["from"]["path"] == batch["from"]["path"]

    failed.calls.clear()
    with pytest.raises(RuntimeError, match="rejected"):
        call_compat(failed, "2025.1", "ak.wwise.core.object.set", batch)
    assert len(failed.calls) == 1


@pytest.mark.parametrize("procedure", [
    "ak.wwise.core.object.setProperty", "ak.wwise.core.object.set",
    "ak.wwise.core.object.delete", "ak.wwise.core.project.save", "plugin.custom.write",
])
@pytest.mark.parametrize("phase", ["version", "adapter"])
def test_preparation_failure_blocks_writes_even_through_safe_helper(monkeypatch, procedure, phase):
    from watt.core.waapi_compat import client as compat

    wire = _RecordingClient()
    args = {"object": "{id}", "property": "IsZeroLatency", "value": True}

    def broken(*_args, **_kwargs):
        raise ValueError("adapter unavailable")

    version = broken if phase == "version" else lambda: "2017.1.9"
    if phase == "adapter":
        monkeypatch.setattr(compat, "adapt_call", broken)
    wrapped = compat.CompatWaapiClient(wire, version)
    for send in (wrapped.call, ToolWaapiHelper(wrapped).safe_call):
        with pytest.raises(RuntimeError, match="not sent") as caught:
            send(procedure, args)
        assert procedure in str(caught.value) and isinstance(caught.value.__cause__, ValueError)
        assert not wire.calls


def test_adapter_error_allows_diagnostic_reads_with_warning(monkeypatch):
    from watt.core.waapi_compat import client as compat

    def broken(*_args, **_kwargs):
        raise ValueError("probe")

    wire = _RecordingClient()
    monkeypatch.setattr(compat, "adapt_call", broken)
    warnings = []
    monkeypatch.setattr(compat._log, "warning", lambda fmt, *args: warnings.append(fmt % args))
    wrapper = compat.CompatWaapiClient(wire, lambda: "2017.1")
    wrapper.call("ak.wwise.core.getInfo")
    assert wire.calls == [("ak.wwise.core.getInfo", {}, None)]
    assert len(warnings) == 1 and "getInfo" in warnings[0] and "ValueError" in warnings[0]


@pytest.mark.parametrize("name", ["IsZeroLatency", "IsZeroLantency"])
def test_version_dependent_write_needs_a_known_version(name):
    from watt.core.waapi_compat import client as compat

    wire = _RecordingClient()
    wrapped = compat.CompatWaapiClient(wire, lambda: "")
    args = {"object": "{id}", "property": name, "value": True}
    with pytest.raises(RuntimeError, match="version"):
        wrapped.call("ak.wwise.core.object.setProperty", args)
    with pytest.raises(RuntimeError, match="version"):
        call_compat(wire, "", "ak.wwise.core.object.setProperty", args)
    assert not wire.calls
    wrapped.call("ak.wwise.core.getInfo")
    assert len(wire.calls) == 1
