"""Atomic file publication and write exclusion shared by WWU and WAV transactions."""
from contextlib import contextmanager
import os


def _sync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _publish(source, target, *, preserve_metadata=False):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        if preserve_metadata:
            # ReplaceFile retains the original file's ACL, alternate streams and creation time.
            replace = api.ReplaceFileW
            replace.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
            ok = replace(str(target), str(source), None, 0, None, None)
        else:
            move = api.MoveFileExW
            move.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
            ok = move(str(source), str(target), 0x1 | 0x8)  # REPLACE_EXISTING | WRITE_THROUGH
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        os.replace(source, target)
        _sync_directory(target.parent)


@contextmanager
def _target_handle(path):
    if os.name == "nt":
        import ctypes
        import msvcrt
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = api.CreateFileW
        open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_file.restype = wintypes.HANDLE
        # Deny other writers. DELETE sharing lets ReplaceFile publish while this handle is held.
        handle = open_file(str(path), 0xC0000000, 0x1 | 0x4, None, 3, 0x00200000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        stream = os.fdopen(fd, "rb")
    else:
        import fcntl
        stream = os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "rb")
    with stream:
        if os.name != "nt":
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield stream
