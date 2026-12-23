# -*- coding: utf-8 -*-
"""
Sound Engine Tests
Tests for core/wapi/sound_engine.py
"""

import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from unittest.mock import Mock, MagicMock
from urllib.parse import urlsplit

import pytest

# Import the module to test
from watt.core.wapi.sound_engine import (
    SoundEngineManager, GameObject, PathPoint
)


class _PreviewEditor:
    """Only the external WAAPI endpoint is simulated."""

    def __init__(self, port):
        self.project = f"Game{port}"
        self.path = f"C:/{self.project}.wproj"
        self.session = f"session-{port}"
        self.registrations = []
        self.unregistered = []
        self.released = Event()
        self.positions = []
        self.commands = []
        self.selected = []
        self.transports = set()
        self.actions = []
        self.pause_at = ""
        self.fail_at = ""
        self.started = Event()
        self.release = Event()
        self.release.set()

    def call(self, uri, args):
        if uri == self.fail_at:
            raise RuntimeError(uri)
        if uri.endswith(".getInfo"):
            # WwiseConsole reports its process here, and its project separately.
            return {"sessionId": self.session, "processId": 42, "version": {"year": 2023}}
        if uri == "ak.wwise.core.object.get" and args.get("from") == {"ofType": ["Project"]}:
            return {"return": [{"name": self.project, "filePath": self.path}]}
        if uri.endswith(".getFunctions"):
            return {"functions": ["ak.wwise.core.getInfo"]}
        if uri.startswith("ak.soundengine."):
            self.commands.append((uri, args))
        if uri == "ak.soundengine.registerGameObj":
            self.registrations.append((args["name"], args["gameObject"]))
        if uri == "ak.soundengine.unregisterGameObj":
            self.unregistered.append(args["gameObject"])
            if len(self.unregistered) == len(self.registrations):
                self.released.set()
        if uri == "ak.soundengine.setPosition":
            self.positions.append(args["gameObject"])
        if uri == "ak.wwise.core.transport.create":
            handle = max(self.transports, default=-1) + 1
            self.transports.add(handle)
        if uri == "ak.wwise.core.transport.executeAction":
            self.actions.append((args["transport"], args["action"]))
        if uri == "ak.wwise.core.transport.destroy":
            self.transports.remove(args["transport"])
        if uri == self.pause_at:
            self.started.set()
            if not self.release.wait(5):
                raise TimeoutError(uri)
        if uri.endswith(".getSelectedObjects"):
            return {"objects": self.selected}
        if uri == "ak.wwise.core.transport.create":
            return {"transport": handle}
        if uri == "ak.soundengine.postEvent":
            return {"return": 7}
        return {}


@pytest.fixture
def preview(monkeypatch, tmp_path):
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime

    monkeypatch.setenv("APPDATA", str(tmp_path))
    runtime = WebRuntime()
    api = ShellApi(runtime)
    editors = {port: _PreviewEditor(port) for port in (8080, 8081)}

    def respond(request, timeout):
        body = json.loads(request.data)
        editor = editors[urlsplit(request.full_url).port]
        reply = editor.call(body["uri"], body["args"])
        return BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr("watt.core.wapi.discovery._probe_transport", lambda *a, **kw: ("http", {}))
    monkeypatch.setattr("urllib.request.urlopen", respond)
    try:
        assert api.connect_wwise(8080)["ok"]
        assert api.preview_state()["connected"]
        yield api, editors[8080], editors[8081]
    finally:
        runtime.shutdown()


def test_preview_state_follows_the_connected_editor(preview):
    api, first, second = preview
    name = api.preview_add_object()["created"]
    assert api.preview_start_path(name, [[0, 0], [10, 10]], loop=True)["ok"]
    assert api.preview_state()["animation_running"]
    assert [item[0] for item in first.registrations] == ["Default_Listener", name]

    assert api.connect_wwise(8081)["project"] == second.project
    assert not api.preview_set_position(name, 1, 2)["ok"]
    state = api.preview_state()
    assert not state["animation_running"]
    assert [obj["name"] for obj in state["objects"]] == ["Listener"]
    assert [name for name, _ in second.registrations] == ["Default_Listener"]
    assert not second.positions


@pytest.mark.parametrize("switch", [False, True], ids=["shared_listener", "detach_while_waiting"])
def test_concurrent_preview_state_waits_for_listener(preview, switch):
    """The page and an API client can both query state immediately after switching."""
    api, _, editor = preview
    connection = api.connect_wwise(8081)["connection_id"]
    editor.pause_at = "ak.soundengine.setDefaultListeners"
    editor.release.clear()
    started = Event()

    def read_again():
        started.set()
        return api.preview_state(connection)

    with ThreadPoolExecutor(max_workers=2) as pool:
        initial = pool.submit(api.preview_state, connection)
        try:
            assert editor.started.wait(2)
            other = pool.submit(read_again)
            assert started.wait(2)
            with pytest.raises(TimeoutError):
                other.result(timeout=0.15)
            if switch:
                assert api.connect_wwise(8080)["ok"]
                assert api.preview_state()["objects"][0]["is_listener"]
                assert not other.result(timeout=2)["connected"]
        finally:
            editor.release.set()
        replies = [future.result(timeout=2) for future in (initial, other)]
    assert [name for name, _ in editor.registrations] == ["Default_Listener"]
    for reply in replies:
        assert reply["ok"] is not switch
        assert [o["name"] for o in reply["objects"]] == ([] if switch else ["Listener"])


def test_cleanup_continues_after_failed_stop_and_reports_it(monkeypatch):
    manager = SoundEngineManager()
    editor = Mock()
    errors = []
    manager.error_occurred.connect(errors.append)
    objects = {"source": GameObject("source", id=72)}

    def failed_stop(_client, _obj):
        raise RuntimeError("stop failed")

    monkeypatch.setattr(manager, "_stop_object", failed_stop)
    manager._release_objects(objects, set(), editor)
    editor.call.assert_called_once_with("ak.soundengine.unregisterGameObj", {"gameObject": 72})
    assert len(errors) == 1 and "stop failed" in errors[0]


def test_rapid_return_does_not_unregister_new_listener(preview):
    api, first, _ = preview
    assert api.preview_add_object()["ok"]
    first.pause_at = "ak.soundengine.stopAll"
    first.release.clear()
    try:
        assert api.connect_wwise(8081)["ok"]
        assert first.started.wait(2)
        assert api.connect_wwise(8080)["ok"]
        assert api.preview_state()["objects"][0]["is_listener"]
        new_listener = first.registrations[-1][1]
    finally:
        first.release.set()
    api._runtime.connection_manager._thread_pool.shutdown(wait=True)
    assert new_listener not in first.unregistered
    assert sorted(first.unregistered) == sorted(i for _, i in first.registrations[:-1])


@pytest.mark.parametrize("change", ["session", "path"])
def test_http_reconnect_compares_authoring_and_project_before_reuse(preview, change):
    api, editor, _ = preview
    name = api.preview_add_object()["created"]
    assert api.connect_wwise(8080)["ok"]
    assert api.preview_set_position(name, 1, 2)["ok"]
    # Same endpoint, same version and display name. The old IDs no longer belong here.
    if change == "session":
        editor.session = "restarted"
    else:
        editor.path = "D:/Other/Game8080.wproj"
    editor.commands.clear()
    assert api.connect_wwise(8080)["ok"]
    assert not api.preview_set_position(name, 3, 4)["ok"]
    assert [o["name"] for o in api.preview_state()["objects"]] == ["Listener"]
    assert [uri for uri, _ in editor.commands] == [
        "ak.soundengine.registerGameObj", "ak.soundengine.setDefaultListeners",
    ]


@pytest.fixture
def preview_page(preview, open_shell):
    from watt.webui.server import WebEventBus

    api, _, _ = preview
    name = api.preview_add_object("Play_A")["created"]
    bus = WebEventBus()
    api._runtime.attach_event_bus(bus)
    api.set_web_mode(api._runtime.shutdown)
    with open_shell(api, bus) as page:
        page.locator('.nav-item[data-tool="sound_position_preview"]').first.click()
        page.locator("#pos-obj-list").get_by_text(name).first.wait_for()
        yield page, name


def test_browser_play_request_in_transit_cannot_target_next_project(preview, preview_page):
    """Switch projects between the page sending play-all and the server receiving it."""
    api, _, second = preview
    page, name = preview_page

    def switch(route):
        assert api.connect_wwise(8081)["project"] == second.project
        api.preview_state()
        assert api.preview_add_object("Play_B")["created"] == name
        assert api.preview_update_object(name, "OnlyOnB", "Play_B")["ok"]
        route.continue_()

    page.route("**/api/preview_play_all", switch, times=1)
    with page.expect_response("**/api/preview_play_all") as sent:
        page.click("#pos-play-all")
    assert not [cmd for cmd in second.commands if cmd[0].endswith(".postEvent")]
    assert not sent.value.json()["result"]["ok"]
    page.locator("#pos-obj-list").get_by_text("OnlyOnB").first.wait_for()
    with page.expect_response("**/api/preview_play_all") as new_play:
        page.click("#pos-play-all")
    assert new_play.value.json()["result"]["ok"]
    assert [args["event"] for uri, args in second.commands if uri.endswith(".postEvent")] == ["Play_B"]


def test_browser_discards_position_queued_by_previous_session(preview, open_shell):
    from playwright.sync_api import expect
    from watt.webui.server import WebEventBus

    api, _, _ = preview
    bus = WebEventBus()
    api._runtime.attach_event_bus(bus)
    queue = bus.subscribe()
    name = api.preview_add_object("Play_A", 121)["created"]
    delayed = queue.get(timeout=2)
    bus.unsubscribe(queue)
    assert delayed["name"] == "pos-preview-pos" and delayed["payload"]["z"] == 121

    assert api.connect_wwise(8081)["ok"]
    api.preview_state()
    assert api.preview_add_object("Play_B", 867)["created"] == name
    api.set_web_mode(api._runtime.shutdown)
    with open_shell(api, bus) as page:
        page.locator('.nav-item[data-tool="sound_position_preview"]').first.click()
        page.locator(f'.pos-chip[data-name="{name}"] .pos-chip-name').click()
        z = page.locator("#pos-insp-z")
        expect(z).to_have_value("867.0")
        assert api.preview_set_position(name, 1, 2, 321)["ok"]
        expect(z).to_have_value("321.0")
        bus.publish(delayed)
        # The next SSE message confirms the queued position has been consumed.
        api._runtime.push_event("toast", {"type": "info", "content": "Position delivered"})
        expect(page.get_by_text("Position delivered")).to_be_visible()
        expect(z).to_have_value("321.0")


def test_browser_removing_path_target_resets_play_button(preview_page):
    from playwright.sync_api import expect

    page, name = preview_page
    chip = page.locator(f'.pos-chip[data-name="{name}"]')
    chip.locator(".pos-chip-name").click()
    page.click('.pos-insp-tab[data-insp="path"]')
    page.click("#pos-path-add")
    for x in (80, 160):
        page.locator("#pos-canvas").click(position={"x": x, "y": 120})
    button = page.locator("#pos-path-play")
    start = button.inner_text()
    with page.expect_response("**/api/preview_start_path") as play:
        button.click()
    assert play.value.json()["result"]["animation_running"]
    expect(button).not_to_have_text(start)
    with page.expect_response("**/api/preview_remove") as remove:
        chip.locator('[data-act="remove"]').click()
    assert not remove.value.json()["result"]["animation_running"]
    chip.wait_for(state="detached")
    expect(button).to_have_text(start)


@pytest.mark.parametrize("action", ["switch", "disconnect", "lost", "shutdown"])
def test_departing_editor_releases_its_own_objects(preview, action):
    api, first, second = preview
    name = api.preview_add_object("Play_A")["created"]
    assert api.preview_play(name)["ok"]
    if action == "switch":
        assert api.connect_wwise(8081)["ok"]
    elif action == "lost":
        api._runtime.connection_manager.handle_connection_lost("editor closed")
    elif action == "shutdown":
        api._runtime.shutdown()
    else:
        api.disconnect_wwise()
    assert first.released.wait(2)
    assert sorted(first.unregistered) == sorted(i for _, i in first.registrations)
    assert ("ak.soundengine.stopAll", {"gameObject": first.registrations[-1][1]}) in first.commands
    assert not second.commands


@pytest.mark.parametrize("shutdown", [False, True])
def test_http_disconnect_never_cleans_up_on_replacement_process(preview, shutdown):
    api, first, _ = preview
    assert api.preview_add_object()["ok"]
    first.session = "replacement"
    first.commands.clear()
    if shutdown:
        api._runtime.shutdown()
    else:
        api.disconnect_wwise()
    assert not first.commands


@pytest.mark.parametrize("action", ["registration", "listeners", "clear", "transport"])
def test_inflight_preview_does_not_release_on_replacement_process(preview, action):
    api, first, _ = preview
    if action == "clear":
        assert api.preview_add_object("Play_A")["ok"]
        first.pause_at = "ak.soundengine.stopAll"
        command = api.preview_cleanup
    elif action == "transport":
        first.selected = [{"type": "Sound", "name": "Clip", "id": "audio"}]
        assert api.preview_import_selected()["imported"] == 1
        assert api.preview_play("Clip")["ok"]
        first.pause_at = "ak.wwise.core.transport.executeAction"
        command = api.preview_cleanup
    else:
        first.pause_at = "ak.soundengine." + ("setListeners" if action == "listeners" else "registerGameObj")
        command = api.preview_add_object
    first.release.clear()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(command)
        try:
            assert first.started.wait(2)
            first.session = "replacement"
            first.transports = {0}
            first.commands.clear()
            assert api.connect_wwise(8081)["ok"]
        finally:
            first.release.set()
        assert not pending.result(timeout=2)["ok"]
    assert not first.commands
    assert first.transports == {0}


def test_wamp_rejections_cannot_publish_objects_or_start_playback(monkeypatch, tmp_path):
    from autobahn.wamp import ApplicationError
    from waapi import WaapiClient, WaapiRequestFailed
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime

    editor = _PreviewEditor(8080)

    def connect(self, url, allow_exception):
        assert allow_exception
        self._url, self._decoupler = url, None

    def request(self, uri, args=None, **kwargs):
        if uri == editor.fail_at:
            raise WaapiRequestFailed(ApplicationError("ak.wwise.unavailable"))
        if uri == "ak.soundengine.postEvent":
            if args["event"] == "Missing":
                raise WaapiRequestFailed(ApplicationError("ak.wwise.invalid_object"))
            if args["event"] == "Rejected":
                return {"return": 0}
        return editor.call(uri, args or {})

    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr("watt.core.wapi.discovery._probe_transport", lambda *a, **kw: ("wamp", {}))
    monkeypatch.setattr(WaapiClient, "__init__", connect)
    monkeypatch.setattr(WaapiClient, "call", request)
    monkeypatch.setattr(WaapiClient, "is_connected", lambda self: True)
    monkeypatch.setattr(WaapiClient, "disconnect", lambda self: None)
    runtime = WebRuntime()
    api = ShellApi(runtime)
    try:
        assert api.connect_wwise(8080)["ok"]
        editor.fail_at = "ak.soundengine.registerGameObj"
        assert not api.preview_add_object("Valid")["ok"]
        assert api.preview_state()["objects"] == []
        editor.fail_at = ""
        for event, accepted in (("Missing", False), ("Rejected", False), ("Valid", True)):
            name = api.preview_add_object(event)["created"]
            result = api.preview_play(name)
            assert result["ok"] is accepted
            assert next(o["is_playing"] for o in result["objects"] if o["name"] == name) is accepted
    finally:
        runtime.shutdown()


def test_recreating_an_animated_object_does_not_transfer_its_path(preview, monkeypatch):
    api, first, _ = preview
    name = api.preview_add_object()["created"]
    # Include a timer callback already queued at deletion.
    ticks = []
    monkeypatch.setattr("watt.core.wapi.sound_engine.RepeatingTimer.start", lambda timer: ticks.append(timer._callback))
    assert api.preview_start_path(name, [[100, 0], [200, 0]], loop=True)["ok"]
    ticks[0]()
    assert first.positions[-1] == first.registrations[-1][1]
    removed = api.preview_remove(name)
    assert api.preview_add_object("", 543)["created"] == name
    ticks[0]()
    obj, = [o for o in api.preview_state()["objects"] if o["name"] == name]
    assert obj["z"] == 543 and first.positions.count(first.registrations[-1][1]) == 1
    assert not removed["animation_running"]


def test_failed_removal_keeps_the_original_path_and_reports_failure(preview):
    api, editor, _ = preview
    name = api.preview_add_object()["created"]
    assert api.preview_start_path(name, [[0, 0], [10, 10]], loop=True)["ok"]
    editor.fail_at = "ak.soundengine.unregisterGameObj"
    result = api.preview_remove(name)
    editor.fail_at = ""
    assert not result["ok"] and result["animation_running"]
    assert result["objects"][-1]["name"] == name
    assert api.preview_remove(name)["ok"]


@pytest.mark.parametrize("switch", [False, True], ids=["concurrent_add", "switch_during_add"])
def test_preview_registration_in_flight(preview, switch):
    api, first, second = preview
    first.pause_at = "ak.soundengine.registerGameObj"
    first.release.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(api.preview_add_object, "Play_A")
        try:
            assert first.started.wait(2)
            if switch:
                assert api.connect_wwise(8081)["ok"]
                api.preview_state()
            other = pool.submit(api.preview_add_object, "Play_B").result(timeout=2)
        finally:
            first.release.set()
        original = pending.result(timeout=2)
    assert original["ok"] is not switch
    assert other["ok"] is switch
    objects = [obj for obj in api.preview_state()["objects"] if not obj["is_listener"]]
    assert [obj["event"] for obj in objects] == ["Play_B" if switch else "Play_A"]
    assert len(first.registrations) == 2
    assert len(second.registrations) == (2 if switch else 0)
    if switch:
        assert first.released.wait(2)
        assert sorted(first.unregistered) == sorted(i for _, i in first.registrations)
    assert not second.unregistered


def test_failed_clear_preserves_ownership_for_retry(preview):
    api, editor, _ = preview
    name = api.preview_add_object()["created"]
    editor.fail_at = "ak.soundengine.unregisterGameObj"
    failed = api.preview_cleanup()
    assert not failed["ok"] and failed["objects"][-1]["name"] == name
    editor.fail_at = ""
    assert api.preview_cleanup()["ok"]
    assert sorted(editor.unregistered) == sorted(i for _, i in editor.registrations[:-1])


def test_failed_preview_setup_releases_the_registered_id_and_name(preview):
    api, first, _ = preview
    first.fail_at = "ak.soundengine.setListeners"
    assert not api.preview_add_object()["ok"]
    name, obj_id = first.registrations[-1]
    assert first.unregistered == [obj_id]
    first.fail_at = ""
    assert api.preview_add_object()["created"] == name


def test_clear_waits_for_pending_registration_and_keeps_connection(preview, monkeypatch):
    api, editor, _ = preview
    connection_id = api.get_connection()["connection_id"]
    name = api.preview_add_object()["created"]
    stopped = Event()
    monkeypatch.setattr("watt.core.wapi.sound_engine.RepeatingTimer.start", lambda timer: None)
    monkeypatch.setattr("watt.core.wapi.sound_engine.RepeatingTimer.stop", lambda timer: stopped.set())
    assert api.preview_start_path(name, [[0, 0], [10, 10]], loop=True)["ok"]
    editor.pause_at = "ak.soundengine.registerGameObj"
    editor.release.clear()
    with ThreadPoolExecutor(2) as pool:
        adding = pool.submit(api.preview_add_object, "Late")
        try:
            assert editor.started.wait(2)
            clearing = pool.submit(api.preview_cleanup, connection_id)
            assert stopped.wait(2)
            assert not clearing.done()
        finally:
            editor.release.set()
        assert not adding.result(timeout=2)["ok"]
        result = clearing.result(timeout=2)
    assert result["ok"] and not result["animation_running"]
    assert [obj["name"] for obj in result["objects"]] == ["Listener"]
    assert sorted(editor.unregistered) == sorted(i for _, i in editor.registrations[:-1])
    assert api.preview_add_object("New", 987, connection_id)["created"] == name
    assert api.preview_state(connection_id)["objects"][-1]["z"] == 987


@pytest.mark.parametrize("action", ["play", "cleanup", "stop_all", "events"])
def test_delayed_preview_command_leaves_new_editor_intact(preview, action):
    api, first, second = preview
    name = api.preview_add_object("Play_A")["created"]
    connection_id = api.get_connection()["connection_id"]
    first.pause_at, command, args = {
        "play": ("ak.soundengine.postEvent", api.preview_play, (name,)),
        "cleanup": ("ak.soundengine.stopAll", api.preview_cleanup, ()),
        "stop_all": ("ak.soundengine.stopAll", api.preview_stop_all, ()),
        "events": ("ak.wwise.core.object.get", api.preview_events, ()),
    }[action]
    first.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(command, *args, connection_id)
        try:
            assert first.started.wait(2)
            assert api.connect_wwise(8081)["ok"]
            api.preview_state()
            assert api.preview_add_object("Play_B")["created"] == name
        finally:
            first.release.set()
        result = pending.result(timeout=2)
    assert not result["ok"] and not result.get("objects")
    assert first.released.wait(2)
    assert sorted(first.unregistered) == sorted(i for _, i in first.registrations)
    assert not second.unregistered
    obj, = [row for row in api.preview_state()["objects"] if row["name"] == name]
    assert obj["event"] == "Play_B" and not obj["is_playing"]


def test_queued_position_is_dropped_after_detach(preview, monkeypatch):
    from watt.core.waapi_compat.client import CompatWaapiClient

    api, first, second = preview
    name = api.preview_add_object("Play_A")["created"]
    initial = list(first.positions)
    queued = Event()
    send = CompatWaapiClient.call_prepared

    def observe(client, version, adapted, *args):
        if adapted.uri == "ak.soundengine.setPosition":
            queued.set()
        return send(client, version, adapted, *args)

    monkeypatch.setattr(CompatWaapiClient, "call_prepared", observe)
    first.pause_at = "ak.soundengine.postEvent"
    first.release.clear()
    with ThreadPoolExecutor(2) as pool:
        playing = pool.submit(api.preview_play, name)
        try:
            assert first.started.wait(2)
            moving = pool.submit(api.preview_set_position, name, 1, 2, 3)
            assert queued.wait(2) and not moving.done()
            assert api.connect_wwise(8081)["ok"]
        finally:
            first.release.set()
        assert not moving.result(timeout=2)["ok"]
        assert not playing.result(timeout=2)["ok"]
    assert first.positions == initial and not second.positions


def test_accepted_stop_stays_bound_when_editor_changes(preview, monkeypatch):
    api, _, second = preview
    name = api.preview_add_object("Play_A")["created"]
    entered, resume = Event(), Event()
    stop = SoundEngineManager.stop_all_sounds

    def delayed_stop(engine, *args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return stop(engine, *args, **kwargs)

    monkeypatch.setattr(SoundEngineManager, "stop_all_sounds", delayed_stop)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(api.preview_stop_all, api.get_connection()["connection_id"])
        try:
            assert entered.wait(2)
            assert api.connect_wwise(8081)["ok"]
            api.preview_state()
            assert api.preview_add_object("Play_B")["created"] == name
            assert api.preview_play(name)["ok"]
        finally:
            resume.set()
        result = pending.result(timeout=2)
    assert not any(uri.endswith(".stopAll") for uri, _ in second.commands)
    assert api.preview_state()["objects"][-1]["is_playing"]
    assert not result["ok"]


@pytest.mark.parametrize("operation", ["play_all", "switch_all", "import", "rename", "remove"])
def test_preview_operation_cannot_continue_on_a_new_editor(preview, operation):
    api, first, second = preview
    name = api.preview_add_object("Play_A1")["created"]
    assert api.preview_add_object("Play_A2")["ok"]
    first.selected = [{"type": "Event", "id": "source", "name": "A_selected"}]
    first.pause_at, command, args = {
        "play_all": ("ak.soundengine.postEvent", api.preview_play_all, ()),
        "switch_all": ("ak.soundengine.setSwitch", api.preview_set_switch, ("Floor", "Stone")),
        "import": ("ak.wwise.ui.getSelectedObjects", api.preview_import_selected, ()),
        "rename": ("ak.soundengine.stopAll", api.preview_update_object, (name, "A_renamed")),
        "remove": ("ak.soundengine.unregisterGameObj", api.preview_remove, (name,)),
    }[operation]
    first.release.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(command, *args)
        try:
            assert first.started.wait(2)
            assert api.connect_wwise(8081)["ok"]
            api.preview_state()
            # Even recycled names belong to B after switching editors.
            assert api.preview_add_object("Play_B1")["created"] == name
            assert api.preview_add_object("Play_B2")["ok"]
            before = list(second.commands)
        finally:
            first.release.set()
        result = pending.result(timeout=2)
    assert second.commands == before
    assert not result["ok"]
    assert first.released.wait(2)
    assert sorted(first.unregistered) == sorted(i for _, i in first.registrations)


@pytest.mark.parametrize("action", ["stop", "replay", "clear", "failure", "disconnect"])
def test_direct_audition_releases_only_owned_transports(preview, action):
    api, first, _ = preview
    first.selected = [{"type": "Sound", "name": "Clip", "id": "audio"}]
    assert api.preview_import_selected()["imported"] == 1
    if action == "failure":
        first.fail_at = "ak.wwise.core.transport.executeAction"
        assert not api.preview_play("Clip")["ok"]
        assert not first.transports
        return

    assert api.preview_play("Clip")["ok"]
    assert first.transports == {0}  # Zero is a valid Transport handle.
    first.transports.add(7)  # Another tool owns this handle.
    if action == "stop":
        assert api.preview_stop("Clip")["ok"]
    elif action == "replay":
        assert api.preview_play_all()["ok"]
        assert len(first.transports) == 2
        assert api.preview_remove("Clip")["ok"]
    elif action == "clear":
        assert api.preview_cleanup()["ok"]
    else:
        api.disconnect_wwise()
    assert first.transports == {7}
    assert all(handle != 7 for handle, _ in first.actions)


def test_switch_during_transport_creation_never_starts_late_playback(preview):
    api, first, second = preview
    first.selected = [{"type": "Sound", "name": "Clip", "id": "audio"}]
    assert api.preview_import_selected()["imported"] == 1
    first.pause_at = "ak.wwise.core.transport.create"
    first.release.clear()
    with ThreadPoolExecutor(1) as pool:
        playing = pool.submit(api.preview_play, "Clip")
        try:
            assert first.started.wait(2)
            assert api.connect_wwise(8081)["ok"]
            second.selected = first.selected
            assert api.preview_import_selected()["imported"] == 1
            assert api.preview_play("Clip")["ok"]
        finally:
            first.release.set()
        assert not playing.result(timeout=2)["ok"]
    assert first.released.wait(2)
    assert not first.transports and (0, "play") not in first.actions
    assert second.transports == {0} and second.actions == [(0, "play")]


def test_stale_preview_target_does_not_set_a_global_rtpc(preview):
    api, _, second = preview
    name = api.preview_add_object()["created"]
    assert api.connect_wwise(8081)["ok"]
    assert not api.preview_set_rtpc("Volume", 3, name)["ok"]
    assert not second.commands
    assert api.preview_set_rtpc("Volume", 3)["ok"]
    assert second.commands == [("ak.soundengine.setRTPCValue", {"rtpc": "Volume", "value": 3})]


def test_preview_commands_use_the_renamed_object_on_the_same_editor(preview):
    api, first, second = preview
    first.selected = [{"type": "Event", "id": "source", "name": "Play_A"}]
    assert api.preview_import_selected()["imported"] == 1
    assert api.preview_update_object("Play_A", "Hero", "Play_A")["renamed"] == "Hero"
    name, obj_id = first.registrations[-1]
    assert name == "Hero"
    assert api.preview_play_all()["ok"]
    assert api.preview_set_switch("Floor", "Stone")["ok"]
    assert api.preview_set_rtpc("Volume", 3, name)["ok"]
    assert first.commands[-3:] == [
        ("ak.soundengine.postEvent", {"event": "Play_A", "gameObject": obj_id}),
        ("ak.soundengine.setSwitch", {"switchGroup": "Floor", "switchState": "Stone", "gameObject": obj_id}),
        ("ak.soundengine.setRTPCValue", {"rtpc": "Volume", "value": 3, "gameObject": obj_id}),
    ]
    assert not second.commands


class TestPathPoint:
    """Tests for PathPoint dataclass"""

    def test_path_point_creation(self):
        """Test creating a path point"""
        point = PathPoint(x=10.0, y=20.0, z=5.0)
        assert point.x == 10.0
        assert point.y == 20.0
        assert point.z == 5.0

    def test_path_point_default_z(self):
        """Test path point with default z value"""
        point = PathPoint(x=10.0, y=20.0)
        assert point.z == 0.0

    def test_path_point_to_tuple(self):
        """Test converting path point to tuple"""
        point = PathPoint(x=10.0, y=20.0, z=5.0)
        assert point.to_tuple() == (10.0, 20.0, 5.0)


class TestGameObject:
    """Tests for GameObject dataclass"""

    def test_game_object_creation(self):
        """Test creating a game object"""
        obj = GameObject(name="TestObject", event="Play_Test")
        assert obj.name == "TestObject"
        assert obj.event == "Play_Test"
        assert obj.x == 0.0
        assert obj.y == 0.0
        assert obj.z == 0.0

    def test_game_object_with_position(self):
        """Test creating a game object with position"""
        obj = GameObject(name="TestObject", event="Play_Test", x=10.0, y=20.0, z=5.0)
        assert obj.x == 10.0
        assert obj.y == 20.0
        assert obj.z == 5.0

    def test_game_object_to_dict(self):
        """Test converting game object to dict"""
        obj = GameObject(name="TestObject", event="Play_Test", x=10.0, y=20.0, z=5.0)
        result = obj.to_dict()
        assert result['name'] == "TestObject"
        assert result['event'] == "Play_Test"
        assert result['x'] == 10.0
        assert result['y'] == 20.0
        assert result['z'] == 5.0


class TestSoundEngineManager:
    """Tests for SoundEngineManager class"""

    @pytest.fixture
    def mock_client(self):
        """Create a mock WAAPI client"""
        client = MagicMock()
        client.call = MagicMock(return_value={"return": 7})
        client.call_async = MagicMock(return_value=True)
        return client

    @pytest.fixture
    def sound_engine(self, mock_client):
        """Create a SoundEngineManager instance with mock client"""
        engine = SoundEngineManager()
        engine.set_external_client(mock_client)
        return engine

    def test_initialization(self):
        """Test SoundEngineManager initialization"""
        engine = SoundEngineManager()
        assert not engine.has_client
        assert engine.get_all_game_objects() == {}
        assert not engine.is_animation_running()

    def test_get_persistent_client_does_not_auto_connect(self):
        manager = Mock()
        manager.is_connected = False
        manager.connect_async = Mock()
        engine = SoundEngineManager()
        engine.set_connection_manager(manager)
        errors = []
        engine.error_occurred.connect(errors.append)

        assert engine.get_persistent_client() is None
        manager.connect_async.assert_not_called()
        assert errors == []

    def test_set_listeners_uses_current_listener(self, sound_engine, mock_client):
        assert sound_engine.register_game_object("Test")
        listener = sound_engine.get_game_object("Listener").id
        emitter = sound_engine.get_game_object("Test").id
        mock_client.call.assert_any_call("ak.soundengine.setDefaultListeners", {"listeners": [listener]})
        mock_client.call.assert_any_call("ak.soundengine.setListeners", {"emitter": emitter, "listeners": [listener]})

    def test_register_game_object(self, sound_engine, mock_client):
        """Test registering a game object"""
        result = sound_engine.register_game_object("TestObj", position=(10.0, 20.0, 5.0))

        assert result is True
        assert sound_engine.get_game_object("TestObj").x == 10.0

        # Verify WAAPI call was made
        mock_client.call.assert_called()

    def test_register_game_object_with_event(self, sound_engine, mock_client):
        """Test registering a game object with event"""
        result = sound_engine.register_game_object("TestObj", event="Play_Test", position=(0, 0, 0))

        assert result is True
        assert sound_engine.get_game_object("TestObj").event == "Play_Test"

    def test_unregister_game_object(self, sound_engine, mock_client):
        """Test unregistering a game object"""
        # First register
        sound_engine.register_game_object("TestObj", position=(0, 0, 0))

        # Then unregister
        result = sound_engine.unregister_game_object("TestObj")

        assert result is True
        assert sound_engine.get_game_object("TestObj") is None

    def test_unregister_nonexistent_object(self, sound_engine):
        """Test unregistering a non-existent game object"""
        result = sound_engine.unregister_game_object("NonExistent")
        assert result is False

    def test_set_position(self, sound_engine, mock_client):
        """Test setting position of a game object"""
        # Register first
        sound_engine.register_game_object("TestObj", position=(0, 0, 0))

        # Set new position
        result = sound_engine.set_position("TestObj", 10.0, 20.0, 5.0)

        assert result is True
        obj = sound_engine.get_game_object("TestObj")
        assert (obj.x, obj.y, obj.z) == (10.0, 20.0, 5.0)

    def test_get_all_game_objects(self, sound_engine):
        """Test getting all game objects"""
        sound_engine.register_game_object("Obj1", position=(0, 0, 0))
        sound_engine.register_game_object("Obj2", position=(10, 10, 0))

        objects = sound_engine.get_all_game_objects()

        # register_game_object auto-registers the default Listener as well
        assert "Obj1" in objects
        assert "Obj2" in objects

    def test_post_event(self, sound_engine, mock_client):
        """Test posting an event"""
        assert sound_engine.register_game_object("TestObj")
        result = sound_engine.post_event("Play_Test", "TestObj")

        assert result is True
        mock_client.call.assert_called()

    def test_post_event_no_client(self):
        """Test posting an event without client connection"""
        engine = SoundEngineManager()
        result = engine.post_event("Play_Test", "TestObj")
        assert result is False

    def test_stop_all(self, sound_engine, mock_client):
        """Test stopping all sounds"""
        sound_engine.register_game_object("TestObj", position=(0, 0, 0))
        mock_client.call.reset_mock()

        result = sound_engine.stop_all_sounds()

        assert result is True
        # Wwise requires "gameObject" for ak.soundengine.stopAll — the
        # manager must stop each registered object individually.
        stop_all_calls = [
            c for c in mock_client.call.call_args_list
            if c.args[0] == "ak.soundengine.stopAll"
        ]
        assert stop_all_calls, "expected at least one stopAll call"
        for c in stop_all_calls:
            assert "gameObject" in c.args[1]

    def test_set_rtpc(self, sound_engine, mock_client):
        """Test setting RTPC value"""
        assert sound_engine.register_game_object("TestObj")
        result = sound_engine.set_rtpc("Volume", 50.0, "TestObj")

        assert result is True
        mock_client.call.assert_called()

    def test_missing_target_never_falls_back_to_global(self, sound_engine, mock_client):
        assert not sound_engine.post_event("Play_Test", "Missing")
        assert not sound_engine.set_rtpc("Volume", 1, "Missing")
        assert not sound_engine.reset_rtpc("Volume", "Missing")
        mock_client.call.assert_not_called()
        assert sound_engine.post_event("Play_Test")
        assert sound_engine.reset_rtpc("Volume")

    def test_set_switch(self, sound_engine, mock_client):
        """Test setting switch"""
        sound_engine.register_game_object("TestObj", position=(0, 0, 0))
        result = sound_engine.set_switch("Surface", "Grass", "TestObj")

        assert result is True
        mock_client.call.assert_called()

    def test_set_state(self, sound_engine, mock_client):
        """Test setting state"""
        result = sound_engine.set_state("MusicState", "Combat")

        assert result is True
        mock_client.call.assert_called()

    def test_cleanup(self, sound_engine, mock_client):
        """Test cleanup all objects"""
        # Register some objects
        sound_engine.register_game_object("Obj1", position=(0, 0, 0))
        sound_engine.register_game_object("Obj2", position=(10, 10, 0))

        sound_engine.cleanup()

        assert not sound_engine.get_all_game_objects()

    def test_cleanup_does_not_disconnect_injected_client(self, mock_client):
        engine = SoundEngineManager()
        engine.set_external_client(mock_client)
        engine.register_game_object("Obj1", position=(0, 0, 0))

        engine.cleanup()

        assert engine.get_all_game_objects() == {}
        mock_client.disconnect.assert_not_called()


class TestSoundEngineManagerPathAnimation:
    """Tests for path animation functionality"""

    @pytest.fixture
    def sound_engine(self):
        """Create a SoundEngineManager instance with mock client"""
        engine = SoundEngineManager()
        engine.set_external_client(MagicMock())
        return engine

    def test_start_and_stop_path_animation(self, sound_engine):
        assert sound_engine.register_game_object("TestObj")
        path = [PathPoint(0, 0), PathPoint(10, 10)]
        assert not sound_engine.is_animation_running()
        assert sound_engine.start_path_animation([("TestObj", path)], total_duration=5.0)
        assert sound_engine.is_animation_running()
        sound_engine.stop_path_animation()
        assert not sound_engine.is_animation_running()

    def test_path_animation_without_objects(self, sound_engine):
        """Test path animation with no objects"""
        result = sound_engine.start_path_animation([], total_duration=5.0)
        assert result is False

    @pytest.mark.parametrize("duration,fps", [(0, 30), (5, 0)])
    def test_invalid_timing_does_not_start_animation(self, sound_engine, duration, fps):
        assert sound_engine.register_game_object("Test")
        path = [PathPoint(0, 0), PathPoint(1, 1)]
        try:
            assert not sound_engine.start_path_animation([("Test", path)], duration, fps=fps)
            assert not sound_engine.is_animation_running()
        finally:
            sound_engine.stop_path_animation()


class TestSoundEngineManagerProjectQueries:
    """Tests for Wwise project query functions"""

    @pytest.fixture
    def sound_engine(self):
        """Create a SoundEngineManager instance with mock client"""
        engine = SoundEngineManager()
        engine.set_external_client(MagicMock())
        return engine

    def test_get_selected_objects(self, sound_engine):
        """Test getting selected objects from Wwise"""
        sound_engine.get_persistent_client().call = MagicMock(return_value={
            'objects': [
                {'id': 'obj1', 'name': 'Object1', 'path': '\\Events\\Object1', 'type': 'Event'}
            ]
        })

        result = sound_engine.get_selected_objects()

        assert len(result) == 1
        assert result[0]['name'] == 'Object1'

    def test_get_all_events(self, sound_engine):
        """Test getting all events from Wwise"""
        sound_engine.get_persistent_client().call = MagicMock(return_value={
            'return': [
                {'id': 'evt1', 'name': 'Play_Test', 'path': '\\Events\\Play_Test'}
            ]
        })

        result = sound_engine.get_all_events()

        assert len(result) == 1
        assert result[0]['name'] == 'Play_Test'

    def test_find_events_uses_the_direct_parent_path(self, sound_engine):
        events = [{"id": name, "name": name, "path": "\\Events\\" + name} for name in ("Play", "Play_Long")]
        action = {"path": r"\Events\Play_Long\Action", "@Target": {"id": "sound"}}
        sound_engine.get_persistent_client().call.side_effect = [{"return": events}, {"return": [action, action]}]
        assert sound_engine.find_events_for_object("sound") == [events[1]]

    def test_get_all_switch_groups(self, sound_engine):
        """Test getting all switch groups from Wwise"""
        sound_engine.get_persistent_client().call = MagicMock(return_value={
            'return': [
                {'id': 'sg1', 'name': 'Surface', 'path': '\\Switches\\Surface'}
            ]
        })

        result = sound_engine.get_all_switch_groups()

        assert len(result) == 1
        assert result[0]['name'] == 'Surface'

    def test_get_all_rtpcs(self, sound_engine):
        """Test getting all RTPCs from Wwise"""
        sound_engine.get_persistent_client().call = MagicMock(return_value={
            'return': [
                {'id': 'rtpc1', 'name': 'Volume', 'path': '\\Game Parameters\\Volume'}
            ]
        })

        result = sound_engine.get_all_rtpcs()

        assert len(result) == 1
        assert result[0]['name'] == 'Volume'


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
