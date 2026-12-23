"""Serialize headless CLI WAAPI sessions so concurrent processes queue."""

from __future__ import annotations

import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

LOCK_NAME = "watt-waapi.lock"
DEFAULT_WAIT_SEC = 180.0
_POLL_SEC = 0.2


def default_lock_path() -> Path:
    return Path(tempfile.gettempdir()) / LOCK_NAME


def _lock_windows(handle, exclusive: bool) -> None:
    import msvcrt

    mode = msvcrt.LK_NBLCK if exclusive else msvcrt.LK_UNLCK
    handle.seek(0)
    msvcrt.locking(handle.fileno(), mode, 1)


def _lock_posix(handle, exclusive: bool) -> None:
    import fcntl

    if exclusive:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            _lock_windows(handle, True)
        else:
            _lock_posix(handle, True)
        return True
    except OSError:
        return False


def _unlock(handle) -> None:
    try:
        if os.name == "nt":
            _lock_windows(handle, False)
        else:
            _lock_posix(handle, False)
    except OSError:
        pass


@contextmanager
def exclusive_cli_waapi_lock(
    *,
    timeout: float = DEFAULT_WAIT_SEC,
    poll: float = _POLL_SEC,
    path: Optional[Path] = None,
) -> Iterator[Path]:
    """Block until this process owns the CLI WAAPI lock, then release on exit.

    Used by CLI doctor and tools that connect to Wwise.
    """
    lock_path = Path(path) if path is not None else default_lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
    except OSError:
        pass
    deadline = time.monotonic() + max(0.0, float(timeout))
    acquired = False
    try:
        while True:
            if _try_lock(handle):
                acquired = True
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out after {timeout:g}s waiting for another WATT CLI process to finish using WAAPI."
                )
            time.sleep(min(max(0.05, float(poll)), remaining))
        yield lock_path
    finally:
        if acquired:
            _unlock(handle)
        handle.close()
