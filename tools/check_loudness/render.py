"""Explicit, local Event audition with a private WASAPI process-loopback capture.

Windows captures the selected process *tree*. This is an audition of Wwise's
stereo output, not a solo, a Master Bus tap, or a prediction of in-game LUFS.
There is deliberately no endpoint-wide fallback and no Wwise recording API.
"""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache
from ipaddress import ip_address
import math
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import getproxies, proxy_bypass

from watt.core.app_paths import get_cache_dir
from watt.core.waapi_compat.client import CompatWaapiClient

from ..event_targets import ZERO_GUID, collect_event_actions, resolve_action_targets
from ..wwu_request import canonical_guid


_TRANSPORT = "ak.wwise.core.transport."
_LOCK = threading.Lock()
_RATE = 48000


class _Failed(Exception):
    """A stable status code suitable for CLI output."""


def _local_process(client, info):
    # Do not use describe_waapi_client: it supplies a default for unknown URLs.
    url = urlsplit(getattr(client, "_url", "") or getattr(client, "url", ""))
    if (url.scheme not in ("ws", "http") or url.hostname not in ("127.0.0.1", "::1")
            or not url.port or url.username is not None or url.path != "/waapi"
            or url.query or url.fragment):
        raise _Failed("unverified_local_endpoint")
    if url.scheme == "http" and getproxies().get("http") and not proxy_bypass(url.netloc):
        raise _Failed("unverified_local_endpoint")

    import psutil

    address = ip_address(url.hostname)
    owners = set()
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status != psutil.CONN_LISTEN or conn.laddr.port != url.port:
            continue
        ip = ip_address(conn.laddr.ip)
        if ip == address or (ip.is_unspecified and ip.version == address.version):
            owners.add(conn.pid)
    if len(owners) != 1 or not next(iter(owners)):
        raise _Failed("unverified_wwise_process")
    pid = owners.pop()
    reported = info.get("processId")
    # Only 2017 lacks processId. Require port ownership even with a reported PID.
    if reported is None:
        if str((info.get("version") or {}).get("year")) != "2017":
            raise _Failed("unverified_wwise_process")
    elif type(reported) is not int or reported != pid:
        raise _Failed("wwise_process_mismatch")
    process = psutil.Process(pid)
    if process.name().casefold() not in {"wwise.exe", "wwisecli.exe"} or not process.is_running():
        raise _Failed("unverified_wwise_process")
    return process


def _check_event(call, event_id, cancelled):
    result = call("ak.wwise.core.object.get", {
        "from": {"id": [event_id]},
        "options": {"return": ["id", "name", "path", "type", "childrenCount"]},
    })
    events = result.get("return")
    if not isinstance(events, list) or len(events) != 1 or events[0].get("type") != "Event" \
            or events[0].get("id", "").upper() != event_id:
        raise _Failed("event_not_found")
    actions = collect_event_actions(events, call, cancelled)
    count = events[0].get("childrenCount")
    if not actions or type(count) is not int or count != len(actions):
        raise _Failed("event_actions_unverified")
    if any(str(a.get("@ActionType")).casefold() not in ("1", "1.0", "play") for a in actions):
        raise _Failed("not_play_only")
    targets = resolve_action_targets(actions, call, cancelled)
    if len(targets) != count or any(t.status != "valid" or t.obj.get("type") in (None, "Event")
                                    for t in targets):
        raise _Failed("event_targets_unverified")
    return events[0].get("name", ""), [t.target_id for t in targets]


def _transports(call):
    rows = call(_TRANSPORT + "getList", {}).get("list")
    if not isinstance(rows, list):
        raise _Failed("transport_list_unverified")
    result = {}
    for row in rows:
        handle = row.get("transport")
        if type(handle) is not int or not 0 <= handle < 2**32 or handle in result:
            raise _Failed("transport_list_unverified")
        result[handle] = canonical_guid(row["object"])
    return result


def _check_idle(call, transports):
    for handle in transports:
        if call(_TRANSPORT + "getState", {"transport": handle}).get("state") != "stopped":
            raise _Failed("other_playback_active")


def _audition(client, process, event_id, seconds, cancelled, path, report):
    def call(uri, args):
        if not process.is_running():
            raise _Failed("wwise_process_changed")
        try:
            response = client.call(uri, args, timeout=4.0)
        except Exception as exc:
            if uri.startswith(_TRANSPORT):
                raise _Failed("transport_unavailable") from exc
            raise
        if not isinstance(response, dict) or "error" in response:
            if uri.startswith(_TRANSPORT):
                raise _Failed("transport_unavailable")
            raise _Failed("waapi_call_failed")
        return response

    def check():
        if cancelled():
            raise _Failed("cancelled")
        if not process.is_running():
            raise _Failed("wwise_process_changed")

    event, targets = _check_event(call, event_id, cancelled)
    report.update(event_name=event, target_ids=targets)
    before = _transports(call)
    if event_id in before.values():
        raise _Failed("event_transport_exists")
    _check_idle(call, before)
    check()
    handle = call(_TRANSPORT + "create", {"object": event_id}).get("transport")
    if type(handle) is not int or not 0 <= handle < 2**32 or handle in before:
        raise _Failed("transport_creation_unverified")
    report["transport_id"] = handle
    attempted = False
    try:
        current = _transports(call)
        if current.get(handle) != event_id:
            raise _Failed("transport_ownership_unverified")
        _check_idle(call, current)
        check()
        with _Capture(process.pid, path) as capture:
            check()
            capture.check()
            attempted = True
            started = time.monotonic()
            call(_TRANSPORT + "executeAction", {"transport": handle, "action": "play"})
            deadline = started + seconds
            while True:
                check()
                capture.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.05))
            # Detect overlapping transports, including ones started during playback.
            after = _transports(call)
            if after.pop(handle, None) != event_id:
                raise _Failed("transport_ownership_unverified")
            _check_idle(call, after)
            check()
    finally:
        # Keep the permission-wrapped original connection. ToolWaapiHelper refuses
        # all ordinary calls after cancellation, including the necessary cleanup.
        try:
            if _transports(call).get(handle) != event_id:
                raise _Failed("transport_ownership_unverified")
        except Exception:
            report["status_codes"].append("transport_cleanup_unverified")
        else:
            if attempted:
                try:
                    call(_TRANSPORT + "executeAction", {"transport": handle, "action": "stop"})
                except Exception:
                    report["status_codes"].append("transport_stop_failed")
            try:
                call(_TRANSPORT + "destroy", {"transport": handle})
            except Exception:
                report["status_codes"].append("transport_destroy_failed")


@lru_cache(maxsize=1)
def _interfaces():
    """Minimal Windows SDK bindings, loaded only for explicit Win32 capture.

    Slot order and signatures follow audioclient.h, mmdeviceapi.h and
    audioclientactivationparams.h. comtypes owns references and callback lifetime.
    """
    from comtypes import COMObject, GUID, HRESULT, IUnknown, STDMETHOD

    ptr, word, dword, void, ticks = ct.POINTER, ct.c_uint16, ct.c_uint32, ct.c_void_p, ct.c_int64

    class IAudioCaptureClient(IUnknown):
        _iid_ = GUID("{C8ADBD64-E71E-48A0-A4DE-185C395CD317}")
        _methods_ = [
            STDMETHOD(HRESULT, "GetBuffer", [ptr(void), ptr(dword), ptr(dword), void, void]),
            STDMETHOD(HRESULT, "ReleaseBuffer", [dword]),
            STDMETHOD(HRESULT, "GetNextPacketSize", [ptr(dword)]),
        ]

    class IAudioClient(IUnknown):
        _iid_ = GUID("{1CB9AD4C-DBFA-4C32-B178-C2F568A703B2}")
        _methods_ = [
            STDMETHOD(HRESULT, "Initialize", [dword, dword, ticks, ticks, void, void]),
            STDMETHOD(HRESULT, "GetBufferSize", [ptr(dword)]),
            STDMETHOD(HRESULT, "GetStreamLatency", [ptr(ticks)]),
            STDMETHOD(HRESULT, "GetCurrentPadding", [ptr(dword)]),
            STDMETHOD(HRESULT, "IsFormatSupported", [dword, void, ptr(void)]),
            STDMETHOD(HRESULT, "GetMixFormat", [ptr(void)]),
            STDMETHOD(HRESULT, "GetDevicePeriod", [ptr(ticks), ptr(ticks)]),
            STDMETHOD(HRESULT, "Start"),
            STDMETHOD(HRESULT, "Stop"),
            STDMETHOD(HRESULT, "Reset"),
            STDMETHOD(HRESULT, "SetEventHandle", [void]),
            STDMETHOD(HRESULT, "GetService", [ptr(GUID), ptr(ptr(IAudioCaptureClient))]),
        ]

    class IActivateAudioInterfaceAsyncOperation(IUnknown):
        _iid_ = GUID("{72A22D78-CDE4-431D-B8CC-843A71199B6D}")
        _methods_ = [STDMETHOD(HRESULT, "GetActivateResult", [ptr(ct.c_long), ptr(ptr(IUnknown))])]

    class IActivateAudioInterfaceCompletionHandler(IUnknown):
        _iid_ = GUID("{41D949AB-9862-444A-80F6-C261334DA5EB}")
        _methods_ = [STDMETHOD(HRESULT, "ActivateCompleted", [void])]

    class IAgileObject(IUnknown):
        _iid_ = GUID("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")
        _methods_ = []

    class Completion(COMObject):
        _com_interfaces_ = [IActivateAudioInterfaceCompletionHandler, IAgileObject]

        def ActivateCompleted(self, this, operation):
            self.ready.set()
            return 0

    class BlobVariant(ct.Structure):
        # PROPVARIANT with vt=VT_BLOB and its native pointer alignment.
        _fields_ = [("vt", word), ("reserved", word * 3), ("size", dword), ("data", void)]

    activate = ct.OleDLL("Mmdevapi.dll").ActivateAudioInterfaceAsync
    activate.argtypes = [ct.c_wchar_p, ptr(GUID), ptr(BlobVariant),
                         ptr(IActivateAudioInterfaceCompletionHandler),
                         ptr(ptr(IActivateAudioInterfaceAsyncOperation))]
    activate.restype = HRESULT

    def open_device(pid):
        params = (dword * 3)(1, pid, 0)  # PROCESS_LOOPBACK / TargetProcessId / INCLUDE_TARGET_PROCESS_TREE
        variant = BlobVariant(vt=65, size=ct.sizeof(params), data=ct.addressof(params))
        completed = Completion()
        completed.ready = threading.Event()
        operation = ptr(IActivateAudioInterfaceAsyncOperation)()
        activate(r"VAD\Process_Loopback", ct.byref(IAudioClient._iid_), ct.byref(variant),
                 completed.QueryInterface(IActivateAudioInterfaceCompletionHandler), ct.byref(operation))
        if not completed.ready.wait(4):
            raise _Failed("capture_activation_timeout")
        status, interface = ct.c_long(), ptr(IUnknown)()
        operation.GetActivateResult(ct.byref(status), ct.byref(interface))
        if status.value < 0 or not interface:
            raise _Failed(f"capture_activation_failed_0x{status.value & 0xffffffff:08x}")
        audio = interface.QueryInterface(IAudioClient)
        # WAVEFORMATEX, shared IEEE float stereo. Polling avoids the event callback
        # requirement and keeps GetBuffer and ReleaseBuffer on one MTA thread.
        fmt = ct.create_string_buffer(struct.pack("<HHIIHHH", 3, 2, _RATE, _RATE * 8, 8, 32, 0))
        audio.Initialize(0, 0x00020000 | 0x80000000, 2_000_000, 0, fmt, None)
        source = ptr(IAudioCaptureClient)()
        audio.GetService(ct.byref(IAudioCaptureClient._iid_), ct.byref(source))
        return audio, source

    return open_device


def _record(pid, path, ready, stop):
    import soundfile as sf

    audio, source = _interfaces()(pid)
    with sf.SoundFile(str(path), "w", _RATE, 2, subtype="FLOAT") as output:
        frames, flags, data = ct.c_uint32(), ct.c_uint32(), ct.c_void_p()
        audio.Start()
        try:
            ready.set()
            while not stop.wait(0.005):
                source.GetNextPacketSize(ct.byref(frames))
                while frames.value and not stop.is_set():
                    source.GetBuffer(ct.byref(data), ct.byref(frames), ct.byref(flags), None, None)
                    try:
                        if flags.value & 1 and output.tell() > 0:
                            raise _Failed("capture_discontinuity")
                        size = frames.value * 8
                        if flags.value & 2:  # AUDCLNT_BUFFERFLAGS_SILENT
                            chunk = bytes(size)
                        elif data.value:
                            chunk = ct.string_at(data, size)
                        else:
                            raise _Failed("capture_empty_packet")
                        output.buffer_write(chunk, dtype="float32")
                    finally:
                        source.ReleaseBuffer(frames.value)
                    source.GetNextPacketSize(ct.byref(frames))
        finally:
            audio.Stop()


class _Capture:
    def __init__(self, pid, path):
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.error = ""
        self.worker = threading.Thread(target=self._run, args=(pid, path), daemon=True)

    def _run(self, pid, path):
        import comtypes

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            try:
                _record(pid, path, self.ready, self.stop)
            finally:
                comtypes.CoUninitialize()
        except _Failed as exc:
            self.error = str(exc)
        except Exception as exc:
            result = getattr(exc, "hresult", None) or getattr(exc, "winerror", None)
            self.error = (f"capture_failed_0x{result & 0xffffffff:08x}" if isinstance(result, int)
                          else "process_loopback_unavailable")
        finally:
            self.ready.set()

    def check(self):
        if self.error or not self.worker.is_alive():
            raise _Failed(self.error or "capture_ended")

    def __enter__(self):
        _interfaces()  # Import comtypes before creating an independent MTA worker.
        self.worker.start()
        if not self.ready.wait(6):
            self.stop.set()
            raise _Failed("capture_start_timeout")
        self.check()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.worker.join(4)
        if self.worker.is_alive():
            raise _Failed("capture_stop_timeout")
        if self.error and not exc[0]:
            raise _Failed(self.error)


def _supported():
    return sys.platform == "win32" and sys.getwindowsversion().build >= 20348


def _verify_wav(path, seconds):
    import numpy as np
    import soundfile as sf

    with sf.SoundFile(str(path)) as stream:
        duration = stream.frames / stream.samplerate
        if (stream.samplerate != _RATE or stream.channels != 2 or stream.format != "WAV"
                or not stream.frames or duration < seconds - 0.1):
            raise _Failed("capture_incomplete")
        audible = False
        for block in stream.blocks(blocksize=65536, dtype="float32"):
            if not np.isfinite(block).all():
                raise _Failed("capture_invalid_samples")
            audible = audible or bool(block.any())
        if not audible:
            raise _Failed("capture_silent")
    return duration


def render(tool, event_id, seconds) -> dict:
    """Return a private WAV for the caller to measure and unlink, or fail closed."""
    report = dict(event_id=event_id, wav_path="", status_codes=[], requested_seconds=seconds,
                  capture_scope="wasapi_process_tree", sample_rate=_RATE, channels=2)
    codes = report["status_codes"]
    path = None
    if not _LOCK.acquire(blocking=False):
        codes.append("render_busy")
        return report
    failure = "invalid_event_id"
    try:
        event_id = canonical_guid(event_id)
        if event_id == ZERO_GUID:
            raise _Failed("invalid_event_id")
        report["event_id"] = event_id
        if type(seconds) not in (int, float) or not 1 <= seconds <= 30 or not math.isfinite(seconds):
            raise _Failed("invalid_render_duration")
        if tool.is_cancelled():
            raise _Failed("cancelled")
        if not _supported():
            raise _Failed("process_loopback_unsupported")
        failure = "unverified_local_endpoint"
        context = tool._context
        if not getattr(context.permission_policy, "allow_playback", False):
            raise _Failed("playback_permission_required")
        # Freeze the guarded client so reconnects cannot redirect stop/destroy.
        client = CompatWaapiClient(context.connection_client, lambda: context.wwise_version)
        info = client.call("ak.wwise.core.getInfo", {}, timeout=4.0)
        process = _local_process(client, info)
        report.update(process_id=process.pid, wwise_version=info.get("version"))
        failure = "capture_file_unavailable"
        with tempfile.NamedTemporaryFile(dir=get_cache_dir(), prefix="watt-event-", suffix=".wav",
                                         delete=False) as temp:
            path = Path(temp.name)
        failure = "render_failed"
        _audition(client, process, event_id, seconds, tool.is_cancelled, path, report)
        if not codes:
            failure = "capture_invalid_wav"
            report["captured_seconds"] = _verify_wav(path, seconds)
            report["wav_path"] = str(path)
    except _Failed as exc:
        codes.insert(0, str(exc))
    except ImportError:
        codes.insert(0, "capture_dependency_missing")
    except PermissionError:
        codes.insert(0, "render_access_denied")
    except Exception:
        codes.insert(0, "cancelled" if tool.is_cancelled() else failure)
    finally:
        _LOCK.release()
        if path is not None and not report["wav_path"]:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                codes.append("capture_temp_cleanup_failed")
    return report
