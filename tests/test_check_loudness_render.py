"""Process capture and transport ownership contracts. Never open a real stream."""
from __future__ import annotations

import ctypes as ct
from itertools import count
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from uuid import UUID

import numpy as np
import pytest
import soundfile as sf

from watt.agent.permissions import PermissionPolicy
from watt.tools.base_tool import ToolContext
from watt.tools.check_loudness import render as r
from watt.tools.check_loudness.render import _Capture as _NativeCapture


def guid(value):
    return "{" + str(UUID(int=value)).upper() + "}"


EVENT, SOUND = guid(1), guid(2)


class Server:
    _url = "http://127.0.0.1:8090/waapi"
    transport = "http"

    def __init__(self):
        self.calls = []
        self.active = {99: guid(99)}
        self.state = "stopped"
        self.actions = [1, "Play"]
        self.info = {"version": {"year": 2017}}
        self.cancelled = False
        self.failure = ""
        self.count = None
        self.next_id = 7

    def call(self, uri, args, **kwargs):
        self.calls.append((uri, args))
        if uri == "ak.wwise.core.getInfo":
            return self.info
        if uri == "ak.wwise.core.object.get":
            if args.get("transform"):
                return {"return": [{"id": guid(i + 3), "type": "Action", "@ActionType": t,
                                    "@Target": {"id": SOUND}} for i, t in enumerate(self.actions)]}
            if args["from"]["id"] == [EVENT]:
                return {"return": [{"type": "Event", "id": EVENT, "name": "Play_A",
                                    "childrenCount": len(self.actions) if self.count is None else self.count}]}
            return {"return": [{"id": SOUND, "type": "Sound"}]}
        assert uri.startswith(r._TRANSPORT), uri
        op = uri.removeprefix(r._TRANSPORT)
        if op == "getList":
            if self.failure == "unavailable":
                raise RuntimeError("ak.wwise.unavailable")
            return {"list": [{"transport": i, "object": obj} for i, obj in self.active.items()]}
        if op == "getState":
            return {"state": self.state}
        if op == "create":
            self.active.setdefault(self.next_id, args["object"])
            return {"transport": self.next_id}
        if op == "executeAction":
            if args["action"] == "play" and self.failure == "cancel":
                self.cancelled = True
            if args["action"] == "play" and self.failure == "replace":
                self.active[7] = guid(45)
            if args["action"] == self.failure:
                return None
            return {}
        assert op == "destroy"
        del self.active[args["transport"]]
        if self.failure == "destroy":
            raise OSError()
        return {}

    @property
    def actions_sent(self):
        return [args for name, args in self.calls if name.endswith(("executeAction", "destroy"))]


@pytest.fixture
def local(tmp_path, monkeypatch):
    server = Server()
    context = ToolContext(connection_client_getter=lambda: server,
                          permission_policy=PermissionPolicy(allow_playback=True))
    tool = SimpleNamespace(_context=context, is_cancelled=lambda: server.cancelled)
    proc = SimpleNamespace(pid=123, name=lambda: "Wwise.exe", is_running=lambda: True)
    listen = [SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(ip="0.0.0.0", port=8090), pid=123)]
    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(
        CONN_LISTEN="LISTEN", net_connections=lambda kind: listen, Process=lambda pid: proc))
    monkeypatch.setattr(r, "_supported", lambda: True)
    monkeypatch.setattr(r, "getproxies", lambda: {})
    monkeypatch.setattr(r, "get_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(r, "time", SimpleNamespace(monotonic=count().__next__, sleep=lambda _: None))

    class Capture:
        def __init__(self, pid, path):
            assert pid == proc.pid and path.parent == tmp_path
            self.path = path

        def __enter__(self):
            self.check()
            return self

        def check(self):
            if server.failure == "capture":
                raise r._Failed("capture_unavailable")

        def __exit__(self, *args):
            if server.failure != "no_file":
                samples = np.ones((48000, 2), "float32") * (0 if server.failure == "silent" else 0.2)
                sf.write(self.path, samples, 48000, subtype="FLOAT")

    monkeypatch.setattr(r, "_Capture", Capture)
    return SimpleNamespace(server=server, proc=proc, listen=listen, tool=tool,
                           run=lambda: r.render(tool, EVENT, 1), folder=tmp_path)


@pytest.mark.parametrize("year", [2017, 2024])
def test_local_render_owns_only_new_transport(local, year):
    server = local.server
    if year == 2024:
        server.info = dict(version={"year": year}, processId=123)
        server._url, server.transport = "ws://127.0.0.1:8090/waapi", "wamp"
        local.proc.name = lambda: "WwiseCLI.exe"
    first = local.run()
    assert first["status_codes"] == [], server.calls
    assert first["event_name"] == "Play_A" and first["process_id"] == 123
    assert first["target_ids"] == [SOUND, SOUND]
    assert first["capture_scope"] == "wasapi_process_tree" and first["captured_seconds"] == 1
    assert server.active == {99: guid(99)}
    assert server.actions_sent == [{"transport": 7, "action": "play"},
                                    {"transport": 7, "action": "stop"}, {"transport": 7}]
    second = local.run()
    assert first["wav_path"] != second["wav_path"]
    assert {Path(x["wav_path"]) for x in [first, second]} == set(local.folder.iterdir())


@pytest.mark.parametrize("case", [
    "unsupported", "no_permission", "remote", "wrong_pid", "missing_pid", "not_wwise", "ambiguous",
    "nobody", "proxy", "wrong_port", "busy", "paused", "already_exists", "collision", "non_play",
    "empty", "partial", "unknown", "capture", "reconnect",
])
def test_refuse_before_playing(local, monkeypatch, case):
    server = local.server
    if case == "unsupported":
        monkeypatch.setattr(r, "_supported", lambda: False)
    elif case == "no_permission":
        local.tool._context._permission_policy = PermissionPolicy()
    elif case == "remote":
        server._url = "http://192.0.2.1:8090/waapi"
    elif case == "wrong_pid":
        server.info["processId"] = 124
    elif case == "missing_pid":
        server.info["version"]["year"] = 2024
    elif case == "not_wwise":
        local.proc.name = lambda: "Other.exe"
    elif case == "ambiguous":
        local.listen.append(SimpleNamespace(pid=999, status="LISTEN", laddr=local.listen[0].laddr))
    elif case == "nobody":
        local.listen.clear()
    elif case == "proxy":
        monkeypatch.setattr(r, "getproxies", lambda: {"http": "http://proxy"})
        monkeypatch.setattr(r, "proxy_bypass", lambda _: False)
    elif case == "wrong_port":
        local.listen[0].laddr.port = 8091
    elif case in ("busy", "paused"):
        server.state = "playing" if case == "busy" else "paused"
    elif case == "already_exists":
        server.active[99] = EVENT
    elif case == "collision":
        server.next_id = 99
    elif case == "non_play":
        server.actions.append(3)
    elif case == "empty":
        server.actions.clear()
    elif case == "partial":
        server.count = 3
    elif case == "unknown":
        server.actions.append(None)
    elif case == "capture":
        server.failure = "capture"
    elif case == "reconnect":
        local.proc.is_running = lambda: False
    result = local.run()
    assert not result["wav_path"] and result["status_codes"] and not list(local.folder.iterdir())
    assert server.actions_sent == ([{"transport": 7}] if case == "capture" else [])
    assert 7 not in server.active


@pytest.mark.parametrize("case,code", [
    ("cancel", "cancelled"), ("play", "transport_unavailable"), ("stop", "transport_stop_failed"),
    ("destroy", "transport_destroy_failed"), ("no_file", "capture_invalid_wav"),
    ("silent", "capture_silent"), ("replace", "transport_cleanup_unverified"),
])
def test_failed_capture_invalidates_output_and_scopes_cleanup(local, case, code):
    local.server.failure = case
    result = local.run()
    assert code in result["status_codes"] and not result["wav_path"]
    assert not list(local.folder.iterdir())
    assert local.server.active[99] == guid(99)
    if case == "replace":
        assert local.server.active[7] == guid(45)
        assert local.server.actions_sent == [{"transport": 7, "action": "play"}]
    else:
        assert local.server.actions_sent[-2:] == [{"transport": 7, "action": "stop"}, {"transport": 7}]


@pytest.mark.parametrize("seconds", [-1, 0, 0.9, 30.01, float("nan"), True])
def test_invalid_window_has_no_side_effects(local, seconds):
    assert r.render(local.tool, EVENT, seconds)["status_codes"] == ["invalid_render_duration"]
    assert not local.server.calls


def test_cli_without_transport_reports_unavailable(local):
    local.proc.name = lambda: "WwiseCLI.exe"
    local.server.failure = "unavailable"
    assert local.run()["status_codes"] == ["transport_unavailable"]
    assert not local.server.actions_sent and not list(local.folder.iterdir())


def test_native_audio_start_failure_is_not_a_ready_capture(local, monkeypatch):
    monkeypatch.setitem(sys.modules, "comtypes", SimpleNamespace(
        CoInitializeEx=lambda _: None, CoUninitialize=lambda: None, COINIT_MULTITHREADED=0))

    def fail():
        raise OSError("simulated Start failure")

    monkeypatch.setattr(r, "_interfaces", lambda: lambda pid: (SimpleNamespace(Start=fail), object()))
    monkeypatch.setattr(r, "_Capture", _NativeCapture)
    assert local.run()["status_codes"] == ["process_loopback_unavailable"]
    assert local.server.actions_sent == [{"transport": 7}]
    assert not list(local.folder.iterdir())


@pytest.mark.skipif(sys.platform != "win32", reason="COM callback ABI")
def test_activation_contract_explicitly_includes_only_the_selected_process_tree(monkeypatch):
    pytest.importorskip("comtypes")
    calls = []

    def activate(device, iid, variant, completion, operation):
        blob = variant._obj
        params = (ct.c_uint32 * 3).from_address(blob.data)
        calls.append((device, blob.vt, blob.size, tuple(params)))
        assert completion.ActivateCompleted(None) == 0
        raise r._Failed("simulated")

    monkeypatch.setattr(ct, "OleDLL", lambda name: SimpleNamespace(ActivateAudioInterfaceAsync=activate))
    r._interfaces.cache_clear()
    try:
        with pytest.raises(r._Failed, match="simulated"):
            r._interfaces()(123)
        assert calls == [(r"VAD\Process_Loopback", 65, 12, (1, 123, 0))]
    finally:
        r._interfaces.cache_clear()


def test_wasapi_loop_handles_silent_packets_without_a_live_device(tmp_path, monkeypatch):
    calls = []
    ready, stop = threading.Event(), threading.Event()
    buf = (ct.c_float * 8)(*[0.3] * 8)

    class Input:
        def GetNextPacketSize(self, p):
            p._obj.value = 4 if len(calls) < 3 else 0
            if not p._obj.value:
                stop.set()

        def GetBuffer(self, data, frames, flags, _, __):
            assert ready.is_set()
            flags._obj.value = 2 if len(calls) == 1 else 0
            data._obj.value = None if flags._obj.value else ct.addressof(buf)

        def ReleaseBuffer(self, frames):
            calls.append(frames)

    audio = SimpleNamespace(Start=lambda: calls.append("start"), Stop=lambda: calls.append("stop"))
    monkeypatch.setattr(r, "_interfaces", lambda: lambda pid: (audio, Input()))
    path = tmp_path / "fake.wav"
    r._record(123, path, ready, stop)
    samples, rate = sf.read(path)
    assert rate == 48000 and samples.shape == (8, 2)
    assert not samples[:4].any() and np.allclose(samples[4:], 0.3)
    assert calls == ["start", 4, 4, "stop"]
