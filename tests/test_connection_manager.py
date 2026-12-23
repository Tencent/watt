# -*- coding: utf-8 -*-
"""Tests for WAAPI connection health and stale-client cleanup."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from watt.core.wapi.connection_manager import WapiConnectionManager
from watt.tools.utils import ToolWaapiHelper


class _FakeClient:
    def __init__(self, connected=True, call_result=None, call_error=None):
        self._connected = connected
        self._call_result = call_result if call_result is not None else {"displayName": "Wwise"}
        self._call_error = call_error
        self.disconnect_called = False
        self.calls = []

    def is_connected(self):
        return self._connected

    def call(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self._call_error:
            raise self._call_error
        return self._call_result

    def disconnect(self):
        self.disconnect_called = True
        self._connected = False


def _connected_manager(client):
    manager = WapiConnectionManager()
    manager.client = client
    manager.is_connected = True
    manager.current_project_name = "Demo"
    manager.wwise_version = "2022.1.0"
    manager.wwise_version_year = "2022"
    return manager


def test_health_check_marks_thread_dead_client_as_disconnected():
    client = _FakeClient(connected=False)
    manager = _connected_manager(client)
    statuses = []
    manager.connection_status_changed.connect(statuses.append)

    assert manager.check_connection_alive() is False

    assert manager.client is None
    assert manager.is_connected is False
    assert manager.current_project_name == ""
    assert manager.waapi_transport == ""
    assert manager.waapi_endpoint == ""
    assert client.disconnect_called is True
    assert statuses == [False]


def test_health_probe_marks_failed_waapi_call_as_disconnected():
    client = _FakeClient(connected=True, call_error=ConnectionError("socket closed"))
    manager = _connected_manager(client)

    assert manager.check_connection_alive(probe=True) is False

    assert manager.client is None
    assert manager.is_connected is False


def test_health_probe_keeps_successful_connection():
    client = _FakeClient(connected=True, call_result={"version": {"year": 2022, "displayName": "2022.1.0"}})
    manager = _connected_manager(client)

    assert manager.check_connection_alive(probe=True) is True

    assert manager.client is client
    assert manager.is_connected is True
    assert client.calls[0][0][0] == "ak.wwise.core.getInfo"


def test_safe_call_marks_connection_error_as_lost_before_reraising():
    client = _FakeClient(connected=True, call_error=ConnectionError("connection lost"))
    manager = _connected_manager(client)

    with pytest.raises(ConnectionError):
        manager.safe_call("ak.wwise.core.getInfo")

    assert manager.client is None
    assert manager.is_connected is False


def test_safe_call_locked_error_does_not_disconnect():
    client = _FakeClient(connected=True, call_error=RuntimeError("ak.wwise.locked: exclusive lock"))
    manager = _connected_manager(client)

    assert manager.safe_call("ak.wwise.core.getInfo") is None

    assert manager.client is client
    assert manager.is_connected is True
    assert manager.last_waapi_locked is True


def test_connect_and_wait_reuses_live_connection():
    client = _FakeClient()
    manager = _connected_manager(client)

    assert manager.connect_and_wait(timeout=1) is True
    assert manager.client is client


class _Editor(_FakeClient):
    def __init__(self, port, version="2023.1"):
        super().__init__()
        self._url = f"ws://127.0.0.1:{port}/waapi"
        self.project = f"Game{port}"
        self.info = {"projectName": self.project, "projectPath": f"{self.project}.wproj", "version": version}
        self.ready = threading.Event()
        self.queried = threading.Event()
        self.probed = threading.Event()
        self.ready.set()

    def call(self, uri, *args, **kwargs):
        if uri.endswith(".getInfo"):
            self.queried.set()
            assert self.ready.wait(8)
            return self.info
        if uri.endswith(".getSelectedObjects"):
            return {"objects": [{"id": self.project}]}
        if uri.endswith(".getFunctions"):
            self.probed.set()
            return {"functions": ["ak.wwise.core.getInfo"]}
        raise AssertionError(uri)


@pytest.fixture
def web_connection(monkeypatch, tmp_path):
    from watt.webui.api import ShellApi
    from watt.webui.runtime import WebRuntime

    monkeypatch.setenv("APPDATA", str(tmp_path))
    runtime = WebRuntime()
    runtime._settings["connect_timeout"] = 1
    api = ShellApi(runtime)
    manager = runtime._ensure_connection_manager()
    editors = {8080: _Editor(8080, "2019.2"), 8081: _Editor(8081)}
    monkeypatch.setattr(manager, "_create_waapi_client_for_port", editors.__getitem__)
    try:
        yield api, runtime, manager, editors
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("delay", [False, True], ids=["live", "timeout"])
def test_web_picker_never_reuses_the_previous_editor(web_connection, delay):
    api, runtime, manager, editors = web_connection
    first = editors[8080]
    statuses = []
    manager.connection_status_changed.connect(statuses.append)
    successes = []
    manager.connect_success.connect(lambda name, *_: successes.append(name))
    if delay:
        first.ready.clear()
    try:
        assert api.connect_wwise(8080)["ok"] is not delay
        assert first.queried.is_set()
        if delay:
            assert runtime.get_client() is None
        second = api.connect_wwise(8081)
        first.ready.set()
        manager._thread_pool.shutdown(wait=True)
        assert second["ok"] and second["preferred_port"] == 8081
        assert second["endpoint"] == editors[8081]._url
        assert second["project"] == second["selected"][0]["id"] == "Game8081"
        assert runtime.context.connection_client.inner is editors[8081]
        assert manager.wwise_version_info.year == manager.capability_snapshot.version.year == 2023
        assert first.disconnect_called
        assert successes == (["Game8081"] if delay else ["Game8080", "Game8081"])
        assert statuses == ([True] if delay else [True, False, True])
    finally:
        first.ready.set()


@pytest.mark.parametrize("request_name", ["connect_wwise", "get_connection"])
def test_web_selection_cannot_cross_editor_switch(web_connection, request_name):
    api, runtime, _, editors = web_connection
    entered, release = threading.Event(), threading.Event()
    first = editors[8080]
    if request_name == "get_connection":
        assert api.connect_wwise(8080)["ok"]
    original = first.call

    def read_selection(uri, *args, **kwargs):
        if uri.endswith(".getSelectedObjects"):
            entered.set()
            release.wait(5)
        return original(uri, *args, **kwargs)

    first.call = read_selection
    with ThreadPoolExecutor() as pool:
        pending = (
            pool.submit(api.connect_wwise, 8080)
            if request_name == "connect_wwise"
            else pool.submit(api.get_connection)
        )
        try:
            assert entered.wait(2)
            current = api.connect_wwise(8081)
        finally:
            release.set()
        stale = pending.result(timeout=2)
    assert not stale["ok"] and not stale.get("selected"), stale
    assert current["ok"] and current["project"] == current["selected"][0]["id"] == "Game8081"
    assert api.get_connection() == current
    assert runtime.context.connection_client.inner is editors[8081]


def test_shutdown_releases_queued_reuse_while_both_editors_are_probing(web_connection):
    _, runtime, manager, editors = web_connection
    release = threading.Event()
    probing = threading.Event()

    class ProbingEditor(_Editor):
        def call(self, uri, *args, **kwargs):
            if uri.endswith(".getFunctions"):
                probing.set()
                release.wait(5)
            return super().call(uri, *args, **kwargs)

    try:
        for port in editors:
            editor = editors[port] = ProbingEditor(port)
            editor.disconnect = Mock(wraps=editor.disconnect)
            manager.set_preferred_port(port)
            assert manager.connect_and_wait(1)
            assert probing.wait(1)
            probing.clear()
        manager.connect_async()  # Both connection workers are still in getFunctions.
        runtime.shutdown()
    finally:
        release.set()
        manager._thread_pool.shutdown(wait=True)
    for editor in editors.values():
        editor.disconnect.assert_called_once()


def test_cancelled_factory_never_follows_a_new_port(web_connection, monkeypatch):
    _, _, manager, editors = web_connection
    entered, release = threading.Event(), threading.Event()
    open_client = manager._open_waapi_client
    factory = Mock(side_effect=editors.__getitem__)
    monkeypatch.setattr(manager, "_create_waapi_client_for_port", factory)

    def pause_before_open(*args, **kwargs):
        entered.set()
        release.wait(5)
        return open_client(*args, **kwargs)

    monkeypatch.setattr(manager, "_open_waapi_client", pause_before_open)
    manager.set_preferred_port(8080)
    manager.connect_async()
    try:
        assert entered.wait(1)
        manager.set_preferred_port(8081)
    finally:
        release.set()
        manager._thread_pool.shutdown(wait=True)
    factory.assert_called_once_with(8080)
    assert editors[8080].disconnect_called
    assert manager.client is None


@pytest.mark.parametrize("success", [True, False])
def test_web_connect_result_does_not_wait_for_subscribers(web_connection, success):
    api, _, manager, editors = web_connection
    entered, release = threading.Event(), threading.Event()

    def subscriber(*args):
        entered.set()
        release.wait(5)

    if not success:
        editors[8080]._url = editors[8081]._url
    signal = manager.connect_success if success else manager.connect_failed
    signal.connect(subscriber)
    with ThreadPoolExecutor() as callers:
        pending = callers.submit(api.connect_wwise, 8080)
        try:
            assert entered.wait(2)
            result = pending.result(timeout=0.6)
            assert result["ok"] is success
            if not success:
                assert "端口" in result["error"]
            callers.submit(manager.set_preferred_port, 8081).result(timeout=0.6)
        finally:
            release.set()


def test_slow_window_during_connection_loss_cannot_block_timeout(web_connection):
    api, runtime, manager, editors = web_connection
    entered, release = threading.Event(), threading.Event()
    statuses = []
    manager.connection_status_changed.connect(statuses.append)
    assert api.connect_wwise(8080)["ok"]
    editors[8080]._connected = False

    def run_js(script):
        entered.set()
        release.wait(5)

    runtime._window = Mock(run_js=run_js)
    with ThreadPoolExecutor() as callers:
        pending = callers.submit(manager.connect_and_wait, 0.2)
        try:
            assert entered.wait(2)
            assert not pending.result(timeout=0.8)
            assert statuses == [True, False]
        finally:
            release.set()
    manager._thread_pool.shutdown(wait=True)
    assert not manager.connected and editors[8080].disconnect_called


def test_timed_out_health_probe_does_not_wait_for_failure_subscribers(web_connection):
    api, _, manager, editors = web_connection
    editor = editors[8080]
    entered, release = threading.Event(), threading.Event()
    statuses = []
    manager.connection_status_changed.connect(statuses.append)
    assert api.connect_wwise(8080)["ok"] and editor.probed.wait(1)

    def slow_failure(message):
        entered.set()
        release.wait(5)

    manager.connect_failed.connect(slow_failure)
    editor.ready.clear()
    with ThreadPoolExecutor() as callers:
        try:
            pending = callers.submit(manager.connect_and_wait, 0.1)
            assert entered.wait(1)
            assert not pending.result(timeout=0.6)
            assert statuses == [True, False]
            assert not manager.connected
        finally:
            editor.ready.set()
            release.set()


@pytest.mark.parametrize("signal", ["project_name_changed", "connect_success"])
def test_switch_during_notification_never_probes_the_next_editor_twice(web_connection, signal):
    api, _, manager, editors = web_connection
    entered, release = threading.Event(), threading.Event()
    successes = []
    next_editor = editors[8081]
    next_editor.call = Mock(wraps=next_editor.call)

    def hold_first_project(name, *args):
        if name == "Game8080":
            entered.set()
            release.wait(5)

    manager.connect_success.connect(lambda name, *_: successes.append(name))
    getattr(manager, signal).connect(hold_first_project)
    try:
        assert api.connect_wwise(8080)["ok"] and entered.wait(1)
        assert api.connect_wwise(8081)["ok"] and next_editor.probed.wait(1)
    finally:
        release.set()
        manager._thread_pool.shutdown(wait=True)
    assert successes[-1] == "Game8081"
    assert sum(call.args[0].endswith(".getFunctions") for call in next_editor.call.call_args_list) == 1


def test_wait_budget_preserves_fraction_and_manager_default(monkeypatch):
    manager = WapiConnectionManager()
    default = manager.connect_timeout
    factory = Mock(return_value=_Editor(8080))
    monkeypatch.setattr(manager, "_open_waapi_client", factory)
    try:
        assert manager.connect_and_wait(0.25)
        assert manager.connect_timeout == default
        assert factory.call_args.args[0] == 0.25
    finally:
        manager.shutdown()


@pytest.mark.parametrize("switch", [False, True], ids=["health_probe", "switch_during_probe"])
def test_wait_budget_includes_old_editor_io(monkeypatch, switch):
    manager = WapiConnectionManager()
    old, new = _Editor(8080), _Editor(8081)
    manager._bind_client(old)
    manager.is_connected = True
    manager.waapi_endpoint = old._url
    manager.set_preferred_port(8080)
    old.ready.clear()
    monkeypatch.setattr(manager, "_create_waapi_client_for_port", {8080: old, 8081: new}.__getitem__)
    if switch:
        manager._thread_pool.submit(manager.probe_version_capabilities)
        assert old.queried.wait(1)
        manager.set_preferred_port(8081)

    # Hold the old SDK call past the budget, even when it owns the disconnect lock.
    watchdog = threading.Timer(1, old.ready.set)
    watchdog.start()
    try:
        ok = manager.connect_and_wait(0.05)
        assert not old.ready.is_set(), "request blocked waiting for the old client"
        if not switch:
            assert not ok and old.queried.is_set()
            manager.set_preferred_port(8081)
        if not ok:
            assert manager.connect_and_wait(0.5)
        assert manager.client.inner is new
        old.ready.set()
        manager._thread_pool.shutdown(wait=True)
        assert old.disconnect_called and manager.client.inner is new
        assert manager.current_project_name == "Game8081"
    finally:
        watchdog.cancel()
        old.ready.set()
        manager.shutdown()


def test_project_fallback_publishes_version_before_notifying_tools(monkeypatch):
    from watt.tools.runtime_context import WwiseToolRuntime

    runtime = WwiseToolRuntime()
    manager = runtime.connection_manager = WapiConnectionManager()
    editor = _Editor(8080)
    editor.call = Mock(side_effect=[None, {"return": [{"name": "A", "filePath": "A.wproj"}]},
                                    editor.info, editor.info, {"functions": ["ak.wwise.core.getInfo"]}])
    monkeypatch.setattr(manager, "_create_waapi_client", lambda: editor)
    successes = []
    manager.connect_success.connect(lambda *args: successes.append(args))
    try:
        assert manager.connect_and_wait(1)
        manager._thread_pool.shutdown(wait=True)
        assert successes == [("A", "2023", "2023.1")]
        assert runtime.get_wwise_version() == "2023"
    finally:
        manager.shutdown()


def test_pinned_connection_rejects_a_different_endpoint(monkeypatch):
    manager = WapiConnectionManager()
    manager.set_preferred_port(8081)
    wrong = _Editor(8080)
    monkeypatch.setattr(manager, "_create_waapi_client_for_port", lambda _: wrong)
    try:
        assert not manager.connect_and_wait(1)
        assert manager.client is None and wrong.disconnect_called
    finally:
        manager.shutdown()


def test_short_waiter_does_not_cancel_a_shared_connection(monkeypatch):
    manager = WapiConnectionManager()
    client = _Editor(8080)
    client.ready.clear()
    opened = Mock(return_value=client)
    monkeypatch.setattr(manager, "_create_waapi_client", opened)
    manager.connect_async()
    try:
        assert client.queried.wait(2)
        assert not manager.connect_and_wait(0.05)
        client.ready.set()
        assert manager.connect_and_wait(1)
        opened.assert_called_once()
        assert manager.client.inner is client
    finally:
        client.ready.set()
        manager.shutdown()


def test_async_connection_rejects_project_info_after_deadline(monkeypatch):
    manager = WapiConnectionManager()
    manager.connect_timeout = 1
    late = _Editor(8080)
    monkeypatch.setattr(manager, "_create_waapi_client", lambda: late)
    failed = Mock()
    manager.connect_failed.connect(failed)
    clock = Mock(monotonic=Mock(side_effect=[0, 2]))
    monkeypatch.setattr("watt.core.wapi.connection_manager.time", clock)
    manager.connect_async()
    manager._thread_pool.shutdown(wait=True)
    assert not manager.is_connected and manager.client is None
    assert late.disconnect_called
    failed.assert_called_once()


def test_late_capability_probe_cannot_replace_active_editor_snapshot():
    manager = WapiConnectionManager()
    old = _Editor(8080, "2019.2")
    old.ready.clear()
    manager._bind_client(old)
    pending = manager._thread_pool.submit(manager.probe_version_capabilities)
    try:
        assert old.queried.wait(2)
        manager._bind_client(_Editor(8081))
        current = manager.probe_version_capabilities()
        old.ready.set()
        assert pending.result(timeout=2).version.year == 2019
        assert manager.capability_snapshot is current
        assert current.version.year == 2023
    finally:
        old.ready.set()
        manager.shutdown()


def test_auto_connect_sets_connecting_flag_and_reuses_in_flight_attempt(monkeypatch):
    manager = WapiConnectionManager()
    editor = _Editor(8080)
    editor.ready.clear()
    factory = Mock(return_value=editor)
    monkeypatch.setattr(manager, "_create_waapi_client", factory)
    completed = []
    manager.auto_connect_done.connect(completed.append)
    try:
        manager.auto_connect_and_execute(lambda ctx: None)
        assert editor.queried.wait(1)
        manager.auto_connect_and_execute(lambda ctx: None, "second")
        editor.ready.set()
        manager._thread_pool.shutdown(wait=True)
        factory.assert_called_once()
        assert completed == [True]
        assert manager._pending_task[1] == "second"
    finally:
        editor.ready.set()
        manager.shutdown()


def test_disconnect_cancels_in_flight_connect(monkeypatch):
    manager = WapiConnectionManager()
    client = _Editor(8080)
    client.ready.clear()
    monkeypatch.setattr(manager, "_create_waapi_client", lambda: client)
    manager.connect_async()
    try:
        assert client.queried.wait(2)
        # Closing an uncommitted client must not block on its outstanding getInfo.
        manager._thread_pool.submit(manager.disconnect).result(timeout=1)
    finally:
        client.ready.set()
        manager._thread_pool.shutdown(wait=True)
    assert manager.client is None and not manager.is_connected
    assert client.disconnect_called


def test_handle_connection_lost_clears_shared_client():
    client = _FakeClient()
    manager = _connected_manager(client)
    lost = []
    manager.connection_lost.connect(lost.append)

    manager.handle_connection_lost("socket closed")

    assert manager.client is None
    assert manager.is_connected is False
    assert client.disconnect_called is True
    assert lost == ["socket closed"]


def test_connect_times_out_when_waapi_handshake_hangs(monkeypatch):
    manager = WapiConnectionManager()
    entered = threading.Event()
    release = threading.Event()

    def hang():
        entered.set()
        release.wait(30)
        return None

    monkeypatch.setattr(WapiConnectionManager, "_create_waapi_client", staticmethod(hang))
    started = time.time()
    try:
        assert manager.connect(timeout=1) is False
        assert entered.wait(2)
        assert time.time() - started < 5
        assert manager.is_connected is False
        assert manager.client is None
        assert manager._attempt is None
    finally:
        release.set()


def test_connect_and_wait_times_out_when_handshake_hangs(monkeypatch):
    manager = WapiConnectionManager()
    release = threading.Event()

    def hang():
        release.wait(30)
        return None

    monkeypatch.setattr(WapiConnectionManager, "_create_waapi_client", staticmethod(hang))
    started = time.time()
    try:
        assert manager.connect_and_wait(timeout=1) is False
        assert time.time() - started < 5
        assert manager.is_connected is False
    finally:
        release.set()


def test_get_project_info_falls_back_when_getinfo_has_no_project():
    class _Client2017:
        def call(self, uri, *args, **kwargs):
            if uri == "ak.wwise.core.getInfo":
                return {
                    "displayName": "Wwise",
                    "version": {"year": 2017, "displayName": "v2017.1.9"},
                }
            if uri == "ak.wwise.core.object.get":
                return {
                    "return": [{
                        "name": "Wwise_SampleGame",
                        "filePath": r"D:\Wwise\Wwise_SampleGame.wproj",
                    }]
                }
            return None

    manager = WapiConnectionManager()
    manager.client = _Client2017()

    info = manager._get_project_info()

    assert info is not None
    assert info["name"] == "Wwise_SampleGame"
    assert info["filePath"].endswith("Wwise_SampleGame.wproj")
    assert info["year"] == "2017"
    assert "2017" in info["version"]


def test_file_drop_detect_does_not_require_wwise():
    from watt.tools.file_drop_detect.tool import FileDropDetectTool
    from watt.webui.catalog import OPTIONAL_WWISE, _prefers_wwise, _requires_wwise, execute_connect_policy

    assert FileDropDetectTool._requires_wwise is False
    assert FileDropDetectTool._prefers_wwise is True
    assert "file_drop_detect" in OPTIONAL_WWISE
    assert _requires_wwise("file_drop_detect") is False
    assert _prefers_wwise("file_drop_detect") is True
    assert execute_connect_policy("file_drop_detect", "single") == "try"
    assert execute_connect_policy("file_drop_detect", "batch") == "try"


def test_p4_asset_diff_does_not_require_wwise():
    from watt.tools.p4_asset_diff.tool import P4AssetDiffTool
    from watt.webui.catalog import OPTIONAL_WWISE, _prefers_wwise, _requires_wwise, execute_connect_policy

    assert P4AssetDiffTool._requires_wwise is False
    assert P4AssetDiffTool._prefers_wwise is True
    assert "p4_asset_diff" in OPTIONAL_WWISE
    assert _requires_wwise("p4_asset_diff") is False
    assert _prefers_wwise("p4_asset_diff") is True
    assert execute_connect_policy("p4_asset_diff", "scan") == "try"
    assert execute_connect_policy("p4_asset_diff", "refresh") == "try"
    assert execute_connect_policy("p4_asset_diff", "locate") == "try"
    assert execute_connect_policy("p4_asset_diff", "unpack") == "skip"
    assert execute_connect_policy("p4_asset_diff", "export") == "skip"


def test_default_tools_require_wwise_on_execute():
    from watt.webui.catalog import execute_connect_policy

    assert execute_connect_policy("check_volume", "") == "require"
    assert execute_connect_policy("export_list", "") == "require"
    assert execute_connect_policy("property_copy", "scan") == "require"


def test_tool_waapi_helper_notifies_connection_lost_callback():
    client = _FakeClient(connected=True, call_error=ConnectionError("socket closed"))
    lost_reasons = []
    helper = ToolWaapiHelper(
        client,
        on_connection_lost=lambda reason: lost_reasons.append(str(reason)),
    )

    assert helper.safe_call("ak.wwise.core.getInfo") is None

    assert lost_reasons == ["socket closed"]
