from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from watt.core.bnk_unpack.container import WwiseBankBackend, bank_snapshot_sha256
from watt.core.bnk_unpack.diff import _diff_banks, diff_json
from watt.core.bnk_unpack.types import (
    ASSET_EXTENSIONS,
    BANK_EXTENSIONS,
    MAX_BNK_CHUNKS,
    MAX_BNK_HASH_BYTES,
    MAX_BNK_MEDIA,
    MAX_BNK_OBJECTS,
    MAX_CELL_CHARS,
    MAX_DIFF_ROWS,
    InvalidBankHeader,
    P4AssetDiffError,
    P4CommandError,
    SUPPORTED_EXTENSIONS,
    ScanCancelled,
    UnpackError,
    _safe_error,
)


__all__ = [
    "ASSET_EXTENSIONS", "BANK_EXTENSIONS", "DEFAULT_BANK_HISTORY", "InvalidBankHeader",
    "MAX_BANK_HISTORY", "MAX_BANK_MANIFEST_BYTES", "MAX_BNK_CHUNKS", "MAX_BNK_HASH_BYTES",
    "MAX_BNK_MEDIA", "MAX_BNK_OBJECTS", "MAX_CELL_CHARS", "MAX_DIFF_ROWS", "MAX_OPENED_FILES",
    "OpenedPackage", "P4AssetDiffAnalyzer", "P4AssetDiffError", "P4Client", "P4CommandError",
    "RevisionInfo", "SUPPORTED_EXTENSIONS", "SafeTool32Workspace", "ScanCancelled", "UnpackError",
    "WWISE_PLATFORM_PRIORITY", "WwiseBankBackend", "auto_detect_p4_client", "bank_snapshot_sha256",
    "collect_opened_packages", "detect_active_p4v_connection", "diff_json",
    "discover_p4_binding_for_workspace", "discover_p4v_binding_for_workspace",
    "iter_active_p4v_connections", "iter_registered_p4_ports", "parse_p4_json_lines", "parse_p4_tagged",
    "resolve_p4_executable", "select_multiplatform_banks", "validate_bank_history",
    "validate_bank_revision_pair", "validate_manifest_depot_path", "validate_p4_port",
    "validate_p4_workspace_directory",
]

# Keep legacy direct imports working without folding the private diff helpers
# into the public wildcard exports.
_LEGACY_DIFF_HELPERS = frozenset({
    "_PROP_BUNDLE_RE", "_RTPC_ENTRY", "_RTPC_POINT", "_is_large_scalar_list", "_node_label",
    "_normalize_rtpc_properties", "_normalize_semantic_properties", "_rtpc_identity", "_rtpc_uint",
    "_semantic_enum_label", "_stable_value", "_unique_rtpc_paths",
})


def __getattr__(name: str):
    if name in _LEGACY_DIFF_HELPERS:
        from watt.core.bnk_unpack import diff
        return getattr(diff, name)
    if name == "_NOISE_KEYS":
        from watt.core.bnk_unpack.types import _NOISE_KEYS
        return _NOISE_KEYS
    raise AttributeError(name)


WWISE_PLATFORM_PRIORITY = (
    "windows",
    "android",
    "android_high",
    "android_low",
    "ios",
    "ios_high",
    "ios_low",
    "openharmony",
    "openharmony_high",
    "openharmony_low",
    "mac",
    "linux",
)
MAX_OPENED_FILES = 5000
DEFAULT_BANK_HISTORY = 50
MAX_BANK_HISTORY = 200
MAX_BANK_MANIFEST_BYTES = 128 * 1024 * 1024
_P4_CONTENT_ACTIONS = {"add", "branch", "edit", "import", "integrate", "move/add"}
_TOOL32_MARKER = ".watt_tool32_owned"


@dataclass(frozen=True)
class OpenedPackage:
    depot_file: str
    local_file: str
    action: str
    change: str = "default"


@dataclass(frozen=True)
class RevisionInfo:
    depot_file: str
    client_file: str
    have_rev: int | str
    head_rev: int | str
    head_action: str = ""
    action: str = ""
    moved_file: str = ""
    moved_rev: int = 0


def _int_value(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _extension(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).suffix.lower()


def _package_key(path: str) -> str:
    normalized = path.replace("\\", "/").casefold()
    return f"bank:{normalized}"


def parse_p4_json_lines(text: str, *, allow_errors: bool = False) -> List[Dict[str, Any]]:
    """Compatibility parser kept for tests and newer P4 clients."""
    records: List[Dict[str, Any]] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise P4CommandError("P4 returned invalid JSON output") from exc
        if not isinstance(record, dict):
            raise P4CommandError("P4 returned an unexpected JSON record")
        if record.get("code") == "error" and not allow_errors:
            raise P4CommandError(_safe_error(record.get("data") or record.get("generic") or "P4 command failed"))
        records.append(record)
    return records


def parse_p4_tagged(text: str) -> List[Dict[str, Any]]:
    """Parse legacy-compatible ``p4 -ztag`` records without locale assumptions."""
    records: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            if current:
                records.append(current)
                current = {}
            continue
        if not line.startswith("... "):
            continue
        tagged = line[4:]
        key, separator, value = tagged.partition(" ")
        # A tagged "where" exclusion can be a valueless marker. Dropping it
        # would silently turn an excluded path into a positive mapping.
        if not key or (not separator and key != "unmap"):
            continue
        if key in current:
            existing = current[key]
            current[key] = existing + "\n" + value if isinstance(existing, str) else value
        else:
            current[key] = value
    if current:
        records.append(current)
    return records


def _run_cancellable_process(
    command: Sequence[str],
    *,
    cwd: Optional[str],
    timeout: int,
    is_cancelled: Callable[[], bool],
    env: Optional[Dict[str, str]] = None,
) -> subprocess.CompletedProcess:
    try:
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            shell=False,
        )
    except OSError:
        raise
    deadline = time.monotonic() + timeout
    while True:
        if is_cancelled():
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            raise ScanCancelled("Scan cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            process.kill()
            stdout, stderr = process.communicate()
            raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
        try:
            stdout, stderr = process.communicate(timeout=min(0.2, remaining))
            return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            continue


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and getattr(info, "st_file_attributes", 0) & flag)


def _open_locked_directory(path: Path):
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    create_file = ctypes.windll.kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        0x80000000 | 0x00010000,  # GENERIC_READ | DELETE
        0x00000001 | 0x00000002,  # share read/write, deliberately not delete
        None,
        3,
        0x02000000 | 0x00200000,  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise P4AssetDiffError(f"Tool32 job directory could not be locked: {ctypes.WinError()}")
    return handle


def _close_windows_handle(handle) -> None:
    if os.name == "nt" and handle:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(handle)


def _mark_directory_delete_on_close(handle) -> None:
    if os.name != "nt" or not handle:
        return
    import ctypes
    from ctypes import wintypes

    set_info = ctypes.windll.kernel32.SetFileInformationByHandle
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    delete = wintypes.BOOL(True)
    if not set_info(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)):
        raise P4AssetDiffError(f"Tool32 job directory could not be marked for deletion: {ctypes.WinError()}")


def _windows_file_identity(handle) -> Tuple[int, int, int]:
    import ctypes
    from ctypes import wintypes

    class FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation_low", wintypes.DWORD), ("creation_high", wintypes.DWORD),
            ("access_low", wintypes.DWORD), ("access_high", wintypes.DWORD),
            ("write_low", wintypes.DWORD), ("write_high", wintypes.DWORD),
            ("volume_serial", wintypes.DWORD),
            ("size_high", wintypes.DWORD), ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD),
        ]

    get_info = ctypes.windll.kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileInformation)]
    get_info.restype = wintypes.BOOL
    info = FileInformation()
    if not get_info(handle, ctypes.byref(info)):
        raise P4AssetDiffError(f"Tool32 file identity could not be read: {ctypes.WinError()}")
    return info.volume_serial, info.index_high, info.index_low


def _create_guarded_flat_file(path: Path):
    if os.name != "nt":
        stream = path.open("xb")
        info = os.fstat(stream.fileno())
        return stream, (info.st_dev, info.st_ino)
    import ctypes
    from ctypes import wintypes

    create_file = ctypes.windll.kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(path),
        0x80000000,  # GENERIC_READ
        0x00000001 | 0x00000002,  # share read/write, never delete
        None,
        1,  # CREATE_NEW
        0x00200000,  # OPEN_REPARSE_POINT
        None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise P4AssetDiffError(f"Tool32 temporary file could not be created: {ctypes.WinError()}")
    try:
        identity = _windows_file_identity(handle)
        if _is_reparse_point(path):
            raise P4AssetDiffError("Tool32 temporary file is a reparse point")
        return handle, identity
    except Exception:
        _close_windows_handle(handle)
        raise


def _delete_guarded_flat_file(path: Path, guard, identity) -> bool:
    if os.name != "nt":
        try:
            current = path.stat()
            expected = identity
            guard.close()
            if (current.st_dev, current.st_ino) != expected:
                return False
            path.unlink()
            return True
        except (FileNotFoundError, OSError):
            return not path.exists()

    import ctypes
    from ctypes import wintypes

    if _windows_file_identity(guard) != identity:
        _close_windows_handle(guard)
        return False
    _close_windows_handle(guard)
    create_file = ctypes.windll.kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    delete_handle = create_file(
        str(path),
        0x80000000 | 0x00010000,  # GENERIC_READ | DELETE
        0x00000001 | 0x00000002,  # no delete sharing after this exact open
        None,
        3,
        0x00200000,
        None,
    )
    if delete_handle == wintypes.HANDLE(-1).value:
        return not path.exists()
    try:
        # CreateFile binds one exact object atomically. A replaced/reparse path has a
        # different identity and is preserved; a matching object cannot be swapped now.
        if _is_reparse_point(path) or _windows_file_identity(delete_handle) != identity:
            return False
        _mark_directory_delete_on_close(delete_handle)
        return True
    except (OSError, P4AssetDiffError):
        return False
    finally:
        _close_windows_handle(delete_handle)


def _reap_stale_tool32_jobs(root: Path, *, max_age_seconds: float = 86400.0) -> None:
    """Best-effort cleanup of abandoned ``job-*`` workspaces older than *max_age_seconds*.

    Only removes verified regular files directly inside non-reparse ``job-*`` folders
    carrying ``_TOOL32_MARKER``; active locked workspaces are skipped silently.
    """
    now = time.time()
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for entry in entries:
        if not entry.name.startswith("job-"):
            continue
        job_dir = Path(entry.path)
        try:
            if not entry.is_dir(follow_symlinks=False) or job_dir.is_symlink() or _is_reparse_point(job_dir):
                continue
            stat = entry.stat(follow_symlinks=False)
            if (now - stat.st_mtime) < max_age_seconds:
                continue
            marker = job_dir / _TOOL32_MARKER
            if not marker.is_file() or marker.is_symlink() or _is_reparse_point(marker):
                continue
            for child in os.scandir(job_dir):
                child_path = Path(child.path)
                if (
                    child.is_file(follow_symlinks=False)
                    and not child_path.is_symlink()
                    and not _is_reparse_point(child_path)
                ):
                    try:
                        child_path.unlink()
                    except OSError:
                        pass
            job_dir.rmdir()
        except OSError:
            pass


class SafeTool32Workspace:
    """Deletes only explicitly registered files, never recursively scans a tree."""

    def __init__(self, root: Optional[Path] = None):
        default_root = Path(tempfile.gettempdir()) / "WATT" / "tool32" / "jobs"
        self.root = (root or default_root).expanduser().resolve()
        self.path: Optional[Path] = None
        self._token = uuid.uuid4().hex
        self._files: set[Path] = set()
        self._file_guards: Dict[Path, Tuple[Any, Any]] = {}
        self._dir_handle = None

    def __enter__(self) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        _reap_stale_tool32_jobs(self.root)
        path = Path(tempfile.mkdtemp(prefix="job-", dir=str(self.root))).resolve()
        if path.parent != self.root or path.is_symlink() or _is_reparse_point(path):
            raise P4AssetDiffError("Unsafe Tool32 temporary workspace")
        self._dir_handle = _open_locked_directory(path)
        if path.is_symlink() or _is_reparse_point(path):
            _close_windows_handle(self._dir_handle)
            self._dir_handle = None
            raise P4AssetDiffError("Unsafe Tool32 temporary workspace")
        marker = path / _TOOL32_MARKER
        with marker.open("x", encoding="ascii") as stream:
            stream.write(self._token)
            stream.flush()
            os.fsync(stream.fileno())
        self.path = path
        self._files.add(marker)
        return path

    def track_file(self, path: Path) -> Path:
        tracked = self._validate_member(path)
        self._files.add(tracked)
        return tracked

    def track_flat_file(self, name: str) -> Path:
        if self.path is None or not re.fullmatch(r"[A-Za-z0-9_.-]+", name or ""):
            raise P4AssetDiffError("Invalid flat Tool32 temporary filename")
        path = self.track_file(self.path / name)
        guard, identity = _create_guarded_flat_file(path)
        self._file_guards[path] = (guard, identity)
        return path

    def _validate_member(self, path: Path) -> Path:
        if self.path is None:
            raise P4AssetDiffError("Tool32 temporary workspace is not active")
        candidate = path if path.is_absolute() else self.path / path
        absolute = Path(os.path.abspath(candidate))
        try:
            relative = absolute.relative_to(self.path)
        except ValueError as exc:
            raise P4AssetDiffError("Temporary path escaped the Tool32 job directory") from exc
        if (
            len(relative.parts) != 1
            or any(part in {"", ".", ".."} for part in relative.parts)
        ):
            raise P4AssetDiffError("Tool32 temporary files must be flat job members")
        return absolute

    def cleanup(self) -> bool:
        path = self.path
        if path is None:
            return True
        if not path.exists():
            _close_windows_handle(self._dir_handle)
            self._dir_handle = None
            self.path = None
            return True
        try:
            resolved = path.resolve(strict=True)
            marker = resolved / _TOOL32_MARKER
            if (
                resolved.parent != self.root
                or resolved.is_symlink()
                or _is_reparse_point(resolved)
                or marker not in self._files
                or not marker.is_file()
                or marker.read_text(encoding="ascii") != self._token
            ):
                return False
            for file_path in sorted(self._files - {marker}, key=lambda item: item.name.casefold()):
                guarded = self._file_guards.pop(file_path, None)
                if guarded is None:
                    return False
                guard, identity = guarded
                if not _delete_guarded_flat_file(file_path, guard, identity):
                    return False
            marker.unlink()
            try:
                if os.name == "nt":
                    _mark_directory_delete_on_close(self._dir_handle)
                    _close_windows_handle(self._dir_handle)
                else:
                    resolved.rmdir()
            except (OSError, P4AssetDiffError):
                marker.write_text(self._token, encoding="ascii")
                return False
            self._dir_handle = None
            self.path = None
            return True
        except OSError:
            return False

    def __exit__(self, exc_type, exc_value, traceback):
        cleaned = self.cleanup()
        if not cleaned:
            for guard, _identity in self._file_guards.values():
                if os.name == "nt":
                    _close_windows_handle(guard)
                else:
                    guard.close()
            self._file_guards.clear()
            _close_windows_handle(self._dir_handle)
            self._dir_handle = None
            if exc_type is None:
                raise P4AssetDiffError("Tool32 temporary cleanup was refused; unverified files were preserved")
        return False


def resolve_p4_executable(configured_path: str = "") -> str:
    candidates: List[str] = []
    if configured_path:
        candidates.append(configured_path)
    environment_path = os.environ.get("WATT_P4_EXE", "").strip()
    if environment_path:
        candidates.append(environment_path)
    found = shutil.which("p4.exe") or shutil.which("p4")
    if found:
        candidates.append(found)
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable, "").strip()
        if root:
            candidates.append(str(Path(root) / "Perforce" / "p4.exe"))
    for raw_path in candidates:
        path = Path(raw_path).expanduser()
        if path.is_file() and path.name.casefold() in {"p4", "p4.exe"}:
            return str(path.resolve())
    raise P4CommandError("p4 executable was not found")


def validate_p4_workspace_directory(value: str) -> str:
    """Validate an explicit workspace anchor used only as P4 command cwd."""
    text = str(value or "").strip()
    if not text:
        return ""
    if "\x00" in text or len(text) > 4096:
        raise P4CommandError("Invalid P4 workspace directory")
    try:
        raw_path = Path(text).expanduser()
        if not raw_path.is_absolute() or not raw_path.is_dir():
            raise P4CommandError("P4 workspace directory must be an existing absolute directory")
        if raw_path.is_symlink() or _is_reparse_point(raw_path):
            raise P4CommandError("P4 workspace directory must not be a link or junction")
        resolved = raw_path.resolve()
    except OSError as exc:
        raise P4CommandError("P4 workspace directory could not be resolved") from exc
    if not resolved.is_dir() or resolved.is_symlink() or _is_reparse_point(resolved):
        raise P4CommandError("P4 workspace directory is unsafe")
    return str(resolved)


def _is_path_inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([
            os.path.normcase(os.path.abspath(path)),
            os.path.normcase(os.path.abspath(root)),
        ]) == os.path.normcase(os.path.abspath(root))
    except ValueError:
        return False


def validate_p4_port(value: str) -> str:
    """Validate a direct P4 endpoint without accepting command-line syntax."""
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.fullmatch(
        r"(?:(ssl):)?([A-Za-z0-9](?:[A-Za-z0-9_.-]{0,252}[A-Za-z0-9])?):(\d{1,5})",
        text,
    )
    if not match or not 0 < int(match.group(3)) <= 65535:
        raise P4CommandError("Invalid P4 server address")
    return text


def _iter_p4v_window_titles() -> List[str]:
    """Return P4V titles, including a minimized P4V window, from this desktop."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        process_query_limited_information = 0x1000
        titles: List[str] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def is_p4v_process(handle) -> bool:
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(handle, ctypes.byref(process_id))
            if not process_id.value:
                return False
            process = kernel32.OpenProcess(
                process_query_limited_information, False, process_id.value
            )
            if not process:
                return False
            try:
                size = wintypes.DWORD(32768)
                buffer = ctypes.create_unicode_buffer(size.value)
                if not kernel32.QueryFullProcessImageNameW(
                    process, 0, buffer, ctypes.byref(size)
                ):
                    return False
                return Path(buffer.value).name.casefold() == "p4v.exe"
            finally:
                kernel32.CloseHandle(process)

        @callback_type
        def visitor(handle, _lparam):
            # Do not require IsWindowVisible: P4V remains the user's active
            # workspace while minimized, and the process identity is verified.
            length = user32.GetWindowTextLengthW(handle)
            if not 0 < length <= 512 or not is_p4v_process(handle):
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            if user32.GetWindowTextW(handle, buffer, len(buffer)):
                title = buffer.value.strip()
                if title.endswith(" - Perforce Helix P4V"):
                    titles.append(title)
            return True

        user32.EnumWindows(visitor, 0)
        return titles
    except (AttributeError, OSError):
        return []


def iter_active_p4v_connections() -> List[Tuple[str, str]]:
    """Return validated server/client candidates shown by real P4V windows."""
    candidates: set[Tuple[str, str]] = set()
    for title in _iter_p4v_window_titles():
        match = re.fullmatch(
            r"\s*([^,]{1,128}),\s*([^,]{1,255}),\s*[^,]{1,128}\s+-\s+Perforce Helix P4V\s*",
            title,
        )
        if not match:
            continue
        client_name = match.group(1).strip()
        try:
            port = validate_p4_port(match.group(2))
        except P4CommandError:
            continue
        if re.fullmatch(r"[A-Za-z0-9_.-]+", client_name):
            candidates.add((port, client_name))
    return sorted(candidates, key=lambda item: (item[0].casefold(), item[1].casefold()))


def detect_active_p4v_connection() -> Tuple[str, str]:
    """Read one unambiguous visible P4V connection; return ``(port, client)``."""
    candidates = iter_active_p4v_connections()
    return candidates[0] if len(candidates) == 1 else ("", "")


def iter_registered_p4_ports() -> List[str]:
    """Return validated Perforce server candidates remembered by this user."""
    if os.name != "nt":
        return []
    try:
        import winreg

        ports: set[str] = set()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Perforce\Environment") as key:
            index = 0
            while index < 64:
                try:
                    name, _value, value_type = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                match = re.fullmatch(r"P4_(.+)_CHARSET", str(name or ""))
                if value_type == winreg.REG_SZ and match:
                    try:
                        ports.add(validate_p4_port(match.group(1)))
                    except P4CommandError:
                        pass
        return sorted(ports, key=str.casefold)
    except OSError:
        return []


class P4Client:
    """P4 command adapter. All revisions are pinned before download."""

    def __init__(
        self,
        cwd: str = "",
        executable: str = "p4",
        port: str = "",
        client_name: str = "",
        timeout: int = 30,
        runner: Optional[Callable[..., subprocess.CompletedProcess]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ):
        self.cwd = str(Path(cwd).resolve()) if cwd else None
        self.executable = executable or "p4"
        self.port = validate_p4_port(port)
        self.client_name = (client_name or "").strip()
        if self.client_name and not re.fullmatch(r"[A-Za-z0-9_.-]+", self.client_name):
            raise P4CommandError("Invalid P4 client name")
        self.timeout = max(1, min(int(timeout), 120))
        self._runner = runner
        self._is_cancelled = is_cancelled or (lambda: False)

    def _command_prefix(self) -> List[str]:
        command = [self.executable]
        if self.port:
            command.extend(["-p", self.port])
        if self.client_name:
            command.extend(["-c", self.client_name])
        return command

    def _run(self, arguments: Sequence[str], *, tagged: bool = True, allow_failure: bool = False):
        command = self._command_prefix()
        if tagged:
            command.append("-ztag")
        command.extend(str(arg) for arg in arguments)
        try:
            if self._runner is not None:
                result = self._runner(
                    command,
                    cwd=self.cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    shell=False,
                )
            else:
                result = _run_cancellable_process(
                    command,
                    cwd=self.cwd,
                    timeout=self.timeout,
                    is_cancelled=self._is_cancelled,
                )
        except FileNotFoundError as exc:
            raise P4CommandError("p4 executable was not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise P4CommandError("P4 command timed out") from exc
        except OSError as exc:
            raise P4CommandError(f"P4 command could not start: {_safe_error(exc)}") from exc
        if result.returncode != 0 and not allow_failure:
            raise P4CommandError(_safe_error(result.stderr or result.stdout or "P4 command failed"))
        return result

    def records(self, arguments: Sequence[str], *, allow_failure: bool = False) -> List[Dict[str, Any]]:
        result = self._run(arguments, tagged=True, allow_failure=allow_failure)
        records = parse_p4_tagged(result.stdout)
        if result.returncode != 0 and not records and not allow_failure:
            raise P4CommandError(_safe_error(result.stderr or result.stdout or "P4 command failed"))
        return records

    def info(self) -> Dict[str, Any]:
        records = self.records(["info"])
        if len(records) != 1:
            raise P4CommandError("P4 did not return a unique workspace")
        record = records[0]
        if not record.get("clientName") or not record.get("clientRoot"):
            raise P4CommandError("P4 workspace information is incomplete")
        return record

    def configured_port(self) -> str:
        """Preserve this workspace's proxy, broker or SSL route when pinning the client."""
        if self.port:
            return self.port
        result = self._run(["set", "-q", "P4PORT"], tagged=False)
        value = result.stdout.strip()
        if not value:
            return ""
        if not value.startswith("P4PORT="):
            raise P4CommandError("Invalid workspace P4PORT response")
        return validate_p4_port(value[len("P4PORT="):])

    def opened(self) -> List[Dict[str, Any]]:
        result = self._run(["opened"], tagged=True, allow_failure=True)
        records = parse_p4_tagged(result.stdout)
        if result.returncode != 0:
            error = _safe_error(result.stderr or result.stdout)
            if "not opened" not in error.casefold() and "file(s) not opened" not in error.casefold():
                raise P4CommandError(error or "P4 opened failed")
        if len(records) > MAX_OPENED_FILES:
            raise P4CommandError(f"Too many opened files ({len(records)} > {MAX_OPENED_FILES})")
        return records

    def filelog(self, depot_file: str, limit: int = DEFAULT_BANK_HISTORY) -> List[Dict[str, Any]]:
        """Read direct revisions only. JSON keeps multiline descriptions separate from tagged fields."""
        validate_bank_history(depot_file, limit)
        if self._is_cancelled():
            raise ScanCancelled("History query cancelled")
        result = self._run(["-Mj", "filelog", "-l", "-m", str(limit), depot_file])
        if self._is_cancelled():
            raise ScanCancelled("History query cancelled")
        records = parse_p4_json_lines(result.stdout)
        for record in records:
            if _int_value(record.get("severity")) >= 3:
                raise P4CommandError(_safe_error(record.get("data") or "P4 filelog failed"))
        # Perforce may also report prior paths after a move. Those revision numbers
        # cannot be used to print a revision of the requested file.
        direct = [record for record in records if record.get("depotFile") == depot_file]
        if len(direct) != 1:
            raise P4CommandError("P4 did not return a unique history for the requested Bank")
        return _bank_history_rows(direct[0], limit)

    def where(self, file_spec: str) -> List[Dict[str, Any]]:
        if not file_spec.startswith("//") or "\x00" in file_spec or len(file_spec) > 1024:
            raise P4CommandError("Invalid P4 where file specification")
        result = self._run(["where", file_spec], tagged=True, allow_failure=True)
        records = [record for record in parse_p4_tagged(result.stdout) if record.get("code") != "error"]
        if result.returncode != 0 and not records:
            raise P4CommandError(_safe_error(result.stderr or result.stdout or "P4 where failed"))
        return records

    def where_workspace_root(self, workspace_directory: str) -> List[Dict[str, Any]]:
        root = validate_p4_workspace_directory(workspace_directory)
        local_spec = str(Path(root) / "...")
        result = self._run(["where", local_spec], tagged=True, allow_failure=True)
        records = [record for record in parse_p4_tagged(result.stdout) if record.get("code") != "error"]
        if result.returncode != 0 or not records:
            raise P4CommandError(_safe_error(result.stderr or result.stdout or "P4 workspace path is not mapped"))
        if not any(_is_path_inside(str(record.get("path") or ""), root) for record in records):
            raise P4CommandError("P4 workspace path mapping is unsafe")
        return records

    def fstat(self, depot_files: Sequence[str]) -> Dict[str, RevisionInfo]:
        if not depot_files:
            return {}
        result: Dict[str, RevisionInfo] = {}
        fields = "depotFile,clientFile,haveRev,headRev,headAction,action,movedFile,movedRev"
        for index, requested_file in enumerate(depot_files):
            result_cmd = self._run(
                ["fstat", "-Ol", "-T", fields, requested_file],
                tagged=True,
                allow_failure=True,
            )
            records = parse_p4_tagged(result_cmd.stdout)
            error = _safe_error(result_cmd.stderr or result_cmd.stdout or "P4 fstat failed")
            optional_sidecar_missing = index > 0 and any(
                marker in error.casefold()
                for marker in ("no such file", "not in client view", "not on client")
            )
            if result_cmd.returncode != 0 and not optional_sidecar_missing:
                raise P4CommandError(error)
            if not records:
                if optional_sidecar_missing:
                    continue
                raise P4CommandError(error)
            for record in records:
                depot_file = str(record.get("depotFile") or "")
                if not depot_file.startswith("//"):
                    continue
                result[depot_file.casefold()] = RevisionInfo(
                    depot_file=depot_file,
                    client_file=str(record.get("clientFile") or ""),
                    have_rev=_int_value(record.get("haveRev")),
                    head_rev=_int_value(record.get("headRev")),
                    head_action=str(record.get("headAction") or ""),
                    action=str(record.get("action") or ""),
                    moved_file=str(record.get("movedFile") or ""),
                    moved_rev=_int_value(record.get("movedRev")),
                )
        return result

    def bank_revision_change(self, depot_file: str, revision: int) -> int:
        """Get the submitted change of one exact file revision, independent of filelog limits."""
        _validate_bank_depot_path(depot_file)
        if type(revision) is not int or not 0 < revision <= 2147483647:
            raise P4CommandError("Invalid Bank file revision")
        if self._is_cancelled():
            raise ScanCancelled("History mapping cancelled")
        records = self.records(["files", f"{depot_file}#{revision}"])
        record = records[0] if len(records) == 1 else {}
        change = str(record.get("change", ""))
        if (record.get("depotFile") != depot_file or str(record.get("rev")) != str(revision)
                or record.get("action") not in _P4_CONTENT_ACTIONS
                or not re.fullmatch("[1-9][0-9]{0,9}", change) or int(change) > 2147483647):
            raise P4CommandError("Unverified Bank revision change")
        return int(change)

    def print_manifest_to(self, depot_file: str, change: int, destination: Path) -> None:
        """Read the manifest as of the Bank's change, never the workspace or head."""
        validate_manifest_depot_path(depot_file)
        if type(change) is not int or not 0 < change <= 2147483647:
            raise P4CommandError("Invalid manifest changelist")
        if self._is_cancelled():
            raise ScanCancelled("History mapping cancelled")
        spec = f"{depot_file}@{change}"
        records = self.records(["sizes", spec])
        if self._is_cancelled():
            raise ScanCancelled("History mapping cancelled")
        record = records[0] if len(records) == 1 else {}
        size = str(record.get("fileSize", ""))
        if (record.get("depotFile") != depot_file or not re.fullmatch("[1-9][0-9]{0,9}", size)
                or int(size) > MAX_BANK_MANIFEST_BYTES):
            raise P4CommandError("Missing or oversized historical SoundBanksInfo.xml")
        self._print_spec_to(spec, destination, max_bytes=MAX_BANK_MANIFEST_BYTES)

    def print_to(self, depot_file: str, revision: int, destination: Path) -> None:
        if not depot_file.startswith("//") or revision <= 0:
            raise P4CommandError("Invalid pinned depot revision")
        self._print_spec_to(f"{depot_file}#{revision}", destination)

    def _print_spec_to(self, spec: str, destination: Path, *, max_bytes: Optional[int] = None) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and (
            destination.is_symlink()
            or _is_reparse_point(destination)
            or destination.stat().st_nlink != 1
        ):
            raise P4CommandError("Unsafe P4 print destination")
        if self._runner is not None:
            raise P4CommandError("Injected P4 runner does not support binary print")
        command = self._command_prefix() + ["print", "-q", spec]
        deadline = time.monotonic() + self.timeout
        try:
            with destination.open("r+b") as output_stream:
                output_stream.seek(0)
                output_stream.truncate()
                process = subprocess.Popen(
                    command,
                    cwd=self.cwd,
                    stdout=output_stream,
                    stderr=subprocess.PIPE,
                    text=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    shell=False,
                )
                while True:
                    if self._is_cancelled():
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=2)
                        raise ScanCancelled("Scan cancelled")
                    if max_bytes is not None and os.fstat(output_stream.fileno()).st_size > max_bytes:
                        process.kill()
                        process.wait(timeout=2)
                        raise P4CommandError("P4 print exceeds the size limit")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        process.kill()
                        process.wait(timeout=2)
                        raise P4CommandError("P4 print timed out")
                    try:
                        _stdout, stderr = process.communicate(timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                output_stream.flush()
                if max_bytes is not None and os.fstat(output_stream.fileno()).st_size > max_bytes:
                    raise P4CommandError("P4 print exceeds the size limit")
                os.fsync(output_stream.fileno())
        except FileNotFoundError as exc:
            raise P4CommandError("p4 executable was not found") from exc
        except ScanCancelled:
            raise
        except P4CommandError:
            raise
        except OSError as exc:
            raise P4CommandError(f"P4 print failed: {_safe_error(exc)}") from exc
        error = (stderr or b"").decode("utf-8", errors="replace").strip()
        if process.returncode != 0 or error or not destination.is_file():
            raise P4CommandError(_safe_error(error or f"p4 print failed: {spec}"))


def discover_p4v_binding_for_workspace(
    workspace_directory: str,
    *,
    timeout: int = 15,
    is_cancelled: Optional[Callable[[], bool]] = None,
    executable: str = "",
) -> Tuple[str, str]:
    """Resolve multiple P4V windows using the one with scannable opened assets."""
    anchor = validate_p4_workspace_directory(workspace_directory)
    resolved_executable = resolve_p4_executable(executable)
    candidates: List[Tuple[int, str, str]] = []
    for port, client_name in iter_active_p4v_connections():
        try:
            client, _info = auto_detect_p4_client(
                timeout=timeout,
                is_cancelled=is_cancelled,
                executable=resolved_executable,
                workspace_directory=anchor,
                port=port,
                client_name=client_name,
            )
            client.where_workspace_root(anchor)
            scannable_count = sum(
                _extension(str(record.get("depotFile") or "")) in SUPPORTED_EXTENSIONS
                for record in client.opened()
            )
        except P4CommandError:
            continue
        candidates.append((scannable_count, port, client_name))
    active = [candidate for candidate in candidates if candidate[0] > 0]
    if len(active) == 1:
        _count, port, client_name = active[0]
        return port, client_name
    return ("", "")


def discover_p4_binding_for_workspace(
    workspace_directory: str,
    *,
    timeout: int = 15,
    is_cancelled: Optional[Callable[[], bool]] = None,
    executable: str = "",
) -> Tuple[str, str]:
    """Find one registered P4 binding that maps the selected Content root.

    The CLI's current P4PORT is deliberately deprioritized: this helper is used
    specifically when P4V switched to another server but CLI configuration is
    stale. Every candidate is verified with explicit ``-p`` and ``-c`` flags.
    """
    anchor = validate_p4_workspace_directory(workspace_directory)
    user = str(os.environ.get("P4USER") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", user):
        return "", ""
    resolved_executable = resolve_p4_executable(executable)
    default_port = ""
    try:
        default_port = validate_p4_port(os.environ.get("P4PORT") or "")
    except P4CommandError:
        pass
    ports = iter_registered_p4_ports()
    alternatives = [port for port in ports if port != default_port]
    if alternatives:
        ports = alternatives
    candidates: List[Tuple[int, str, str]] = []
    for port in ports[:16]:
        if is_cancelled and is_cancelled():
            raise ScanCancelled("Scan cancelled")
        probe = P4Client(
            cwd=anchor,
            executable=resolved_executable,
            port=port,
            timeout=timeout,
            is_cancelled=is_cancelled,
        )
        try:
            records = probe.records(["clients", "-u", user], allow_failure=True)
        except P4CommandError:
            continue
        for record in records[:128]:
            client_name = str(record.get("client") or "").strip()
            root = str(record.get("Root") or "").strip()
            if (
                not re.fullmatch(r"[A-Za-z0-9_.-]+", client_name)
                or not root
            ):
                continue
            try:
                client_root = validate_p4_workspace_directory(root)
            except P4CommandError:
                continue
            if not _is_path_inside(anchor, client_root):
                continue
            try:
                verified, _info = auto_detect_p4_client(
                    timeout=timeout,
                    is_cancelled=is_cancelled,
                    executable=resolved_executable,
                    workspace_directory=anchor,
                    port=port,
                    client_name=client_name,
                )
                verified.where_workspace_root(anchor)
                scannable_count = sum(
                    _extension(str(opened.get("depotFile") or "")) in SUPPORTED_EXTENSIONS
                    for opened in verified.opened()
                )
            except P4CommandError:
                continue
            candidates.append((scannable_count, port, client_name))
    active = [candidate for candidate in candidates if candidate[0] > 0]
    if len(active) == 1:
        _count, port, client_name = active[0]
        return port, client_name
    return "", ""


def auto_detect_p4_client(
    *,
    timeout: int = 30,
    is_cancelled: Optional[Callable[[], bool]] = None,
    executable: str = "",
    workspace_directory: str = "",
    port: str = "",
    client_name: str = "",
) -> Tuple[P4Client, Dict[str, Any]]:
    """Resolve and lock one P4 client for the entire read-only scan.

    An optional workspace directory anchors the initial ``p4 info`` cwd so a
    workspace-local P4CONFIG can be used. An explicit client is needed when
    P4V selected a different client while the CLI's persisted P4CLIENT still
    points at an older one.
    """
    anchor = validate_p4_workspace_directory(workspace_directory)
    requested_port = validate_p4_port(port)
    requested_client = str(client_name or "").strip()
    if bool(requested_port) != bool(requested_client):
        raise P4CommandError("P4 server and P4 client must be provided together")
    if not requested_port:
        raise P4CommandError("P4 server and P4 client are required for scanning")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", requested_client):
        raise P4CommandError("Invalid P4 client name")
    resolved_executable = resolve_p4_executable(executable)
    probe = P4Client(
        cwd=anchor,
        executable=resolved_executable,
        port=requested_port,
        client_name=requested_client,
        timeout=timeout,
        is_cancelled=is_cancelled,
    )
    info = probe.info()
    detected_client = str(info.get("clientName") or "").strip()
    if requested_client and detected_client != requested_client:
        raise P4CommandError("Explicit P4 client could not be verified")
    client_root = validate_p4_workspace_directory(str(info.get("clientRoot") or ""))
    if anchor and not _is_path_inside(anchor, client_root):
        raise P4CommandError("P4 workspace directory is outside the resolved P4 client root")
    client = P4Client(
        cwd=anchor or client_root,
        executable=resolved_executable,
        port=requested_port,
        client_name=detected_client,
        timeout=timeout,
        is_cancelled=is_cancelled,
    )
    verified = client.info()
    if str(verified.get("clientName") or "") != detected_client:
        raise P4CommandError("P4 client changed during automatic detection")
    return client, verified


def collect_opened_packages(records: Sequence[Dict[str, Any]]) -> List[OpenedPackage]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for record in records:
        depot_file = str(record.get("depotFile") or "")
        if not depot_file.startswith("//") or _extension(depot_file) not in BANK_EXTENSIONS:
            continue
        if str(record.get("action") or "").casefold() == "move/delete":
            continue
        grouped.setdefault(_package_key(depot_file), record)

    packages: List[OpenedPackage] = []
    for main_record in grouped.values():
        main_depot = str(main_record.get("depotFile") or "")
        local_path = str(main_record.get("clientFile") or "")
        packages.append(OpenedPackage(
            depot_file=main_depot,
            local_file=local_path,
            action=str(main_record.get("action") or "edit"),
            change=str(main_record.get("change") or "default"),
        ))
    return sorted(packages, key=lambda package: package.depot_file.casefold())


def select_multiplatform_banks(
    packages: Sequence[OpenedPackage],
) -> Tuple[List[OpenedPackage], int, List[str]]:
    """Keep one deterministic platform copy for each logical Wwise Bank."""
    priorities = {name: index for index, name in enumerate(WWISE_PLATFORM_PRIORITY)}
    grouped_banks: Dict[str, List[Tuple[int, str, OpenedPackage]]] = {}
    passthrough: List[OpenedPackage] = []

    for package in packages:
        if _extension(package.depot_file) not in BANK_EXTENSIONS:
            passthrough.append(package)
            continue
        normalized = package.depot_file.replace("\\", "/")
        parts = normalized.split("/")
        if len(parts) < 3:
            passthrough.append(package)
            continue
        platform = parts[-2]
        platform_key = platform.casefold()
        if platform_key not in priorities:
            passthrough.append(package)
            continue
        logical_key = "/".join(parts[:-2] + [parts[-1]]).casefold()
        grouped_banks.setdefault(logical_key, []).append(
            (priorities[platform_key], platform, package)
        )

    selected: List[OpenedPackage] = list(passthrough)
    skipped = 0
    selected_platforms: set[str] = set()
    for candidates in grouped_banks.values():
        candidates.sort(key=lambda item: (item[0], item[2].depot_file.casefold()))
        _priority, platform, package = candidates[0]
        selected.append(package)
        selected_platforms.add(platform)
        skipped += len(candidates) - 1
    return (
        sorted(selected, key=lambda package: package.depot_file.casefold()),
        skipped,
        sorted(selected_platforms, key=lambda name: priorities.get(name.casefold(), 999)),
    )


def _literal_depot_file(depot_file):
    if (not isinstance(depot_file, str) or not depot_file.startswith("//")
            or len(depot_file) > 4096
            or "..." in depot_file or re.search(r"[\x00-\x1f\x7f@#*%\\]", depot_file)
            or len(depot_file[2:].split("/")) < 2
            or any(part in {"", ".", ".."} or part != part.strip() for part in depot_file[2:].split("/"))):
        return False
    return True


def _validate_bank_depot_path(depot_file):
    if not _literal_depot_file(depot_file) or not depot_file.lower().endswith(".bnk"):
        raise P4AssetDiffError("Expected one literal //depot/path/Bank.bnk without revision selectors")


def validate_manifest_depot_path(depot_file):
    if not _literal_depot_file(depot_file) or not depot_file.lower().endswith("/soundbanksinfo.xml"):
        raise P4AssetDiffError("Expected one literal //depot/path/SoundbanksInfo.xml without revision selectors")


def validate_bank_history(depot_file, limit):
    _validate_bank_depot_path(depot_file)
    if type(limit) is not int or not 1 <= limit <= MAX_BANK_HISTORY:
        raise P4AssetDiffError(f"history_limit must be an integer between 1 and {MAX_BANK_HISTORY}")


def _bank_history_rows(record: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    indices = {key[3:] for key in record if re.fullmatch(r"rev[0-9]+", key)}
    if not 1 <= len(indices) <= limit or indices != {str(i) for i in range(len(indices))}:
        raise P4CommandError("P4 returned an incomplete or oversized revision history")

    def number(field, maximum=2147483647):
        raw = str(record.get(field, ""))
        if not re.fullmatch(r"[0-9]{1,12}", raw) or not 0 < int(raw) <= maximum:
            raise P4CommandError(f"P4 returned an invalid {field}")
        return int(raw)

    rows = []
    for i in range(len(indices)):
        rev = number(f"rev{i}")
        if rows and rev >= rows[-1]["rev"]:
            raise P4CommandError("P4 returned duplicate or unordered revisions")
        stamp = number(f"time{i}", 253402300799)
        try:
            date = datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (OverflowError, OSError, ValueError) as exc:
            raise P4CommandError("P4 returned an invalid revision timestamp") from exc
        user = record.get(f"user{i}")
        action = record.get(f"action{i}")
        description = record.get(f"desc{i}", "")
        if (not isinstance(user, str) or not user.strip() or not isinstance(action, str) or not action.strip()
                or not isinstance(description, str)):
            raise P4CommandError("P4 returned invalid revision metadata")
        issues = re.findall(r"(?i)\b(bug|story)\s*=\s*([0-9]{1,20})\b", description)
        rows.append(dict(
            depot_file=record["depotFile"], rev=rev, change=number(f"change{i}"), action=action,
            date=date, user=user, description=description.strip(),
            tapd=" ".join(dict.fromkeys(f"{kind.lower()}={ticket}" for kind, ticket in issues)),
            selectable=action in _P4_CONTENT_ACTIONS,
        ))
    return rows


def validate_bank_revision_pair(depot_file, base_rev, target_rev):
    """Accept only a single literal Bank path. Revision selectors are separate integers."""
    _validate_bank_depot_path(depot_file)
    if (any(type(v) is not int or not 0 < v <= 2147483647 for v in (base_rev, target_rev))
            or base_rev == target_rev):
        raise P4AssetDiffError("base_rev and target_rev must be distinct positive P4 revision numbers")


class P4AssetDiffAnalyzer:
    def __init__(
        self,
        p4: P4Client,
        baseline: str = "head",
        is_cancelled: Optional[Callable[[], bool]] = None,
        max_rows: int = MAX_DIFF_ROWS,
        semantic_bank_unpacker: Optional[Any] = None,
        enable_semantic_banks: bool = True,
        temp_root: Optional[Path] = None,
    ):
        if baseline not in {"head", "have"}:
            raise ValueError("baseline must be head or have")
        self.p4 = p4
        self.bank_unpacker = WwiseBankBackend(is_cancelled=is_cancelled)
        if semantic_bank_unpacker is not None:
            self.semantic_bank_unpacker = semantic_bank_unpacker
        elif enable_semantic_banks:
            from watt.core.bnk_unpack.native_semantic import NativeBankSemanticBackend

            self.semantic_bank_unpacker = NativeBankSemanticBackend(
                self.bank_unpacker, is_cancelled=is_cancelled
            )
        else:
            self.semantic_bank_unpacker = None
        self.baseline = baseline
        self.is_cancelled = is_cancelled or (lambda: False)
        self.max_rows = max(1, min(int(max_rows), MAX_DIFF_ROWS))
        self.temp_root = temp_root

    def scan(
        self,
        opened_records: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        info = self.p4.info()
        records = self.p4.opened() if opened_records is None else opened_records
        packages, skipped_platform_banks, selected_platforms = select_multiplatform_banks(
            collect_opened_packages(records)
        )
        rows: List[Dict[str, Any]] = []
        summary = {
            "packages": len(packages),
            "skipped_platform_banks": skipped_platform_banks,
            "selected_platforms": selected_platforms,
            "changed_packages": 0,
            "unchanged_packages": 0,
            "failed_packages": 0,
            "rows": 0,
            "client": str(info.get("clientName") or ""),
        }
        remaining = self.max_rows
        for package_index, package in enumerate(packages):
            if self.is_cancelled():
                summary["cancelled"] = 1
                break
            if remaining <= 1 and package_index < len(packages):
                rows.append(self._metadata_row(package, status_code="truncated", detail="Diff row limit reached"))
                break
            try:
                package_rows = self._analyze_package(package, remaining)
            except ScanCancelled:
                summary["cancelled"] = 1
                break
            rows.extend(package_rows[:remaining])
            remaining = max(0, self.max_rows - len(rows))
            statuses = {row.get("status_code") for row in package_rows}
            if "error" in statuses:
                summary["failed_packages"] += 1
            elif "unchanged" in statuses:
                summary["unchanged_packages"] += 1
            else:
                summary["changed_packages"] += 1
            if remaining == 0:
                break
        summary["rows"] = len(rows)
        return rows, summary

    def _analyze_package(self, package: OpenedPackage, remaining: int) -> List[Dict[str, Any]]:
        try:
            return self._analyze_package_checked(package, remaining)
        except ScanCancelled:
            raise
        except (P4AssetDiffError, OSError, ValueError) as exc:
            return [self._metadata_row(package, status_code="error", detail=_safe_error(exc))]
        except Exception as exc:
            return [
                self._metadata_row(
                    package, status_code="error", detail=f"Unexpected analysis error: {_safe_error(exc)}"
                )
            ]

    def scan_revision_pair(self, depot_file, base_rev, target_rev, *, annotate_media=None):
        """Read both sides from pinned revisions. No opened/have or local checkout is consulted."""
        validate_bank_revision_pair(depot_file, base_rev, target_rev)
        workspace = SafeTool32Workspace(self.temp_root)
        with workspace:
            base, target = [workspace.track_flat_file(name) for name in ("base.bnk", "local.bnk")]
            for rev, destination in ((base_rev, base), (target_rev, target)):
                if self.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                self.p4.print_to(depot_file, rev, destination)
            if self.is_cancelled():
                raise ScanCancelled("Scan cancelled")
            left, right, detail = self._unpack_bank_pair(
                base, target, labels=(f"{depot_file}#{base_rev}", f"{depot_file}#{target_rev}")
            )
            if self.is_cancelled():
                raise ScanCancelled("Scan cancelled")
            changes, truncated = _diff_banks(left, right, max_rows=max(1, self.max_rows - 1))
            if changes and annotate_media is not None:
                annotate_media(changes, left, right, workspace)
                if self.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
        metadata = dict(asset=depot_file, local_file="", action="revisions", change="", baseline=f"#{base_rev}",
                        base_rev=base_rev, target_rev=target_rev, stale=False)
        rows = self._package_rows(metadata, changes, truncated, detail)
        summary = dict(packages=1, changed_packages=int(bool(changes)), unchanged_packages=int(not changes),
                       failed_packages=0, rows=len(rows), client=f"{depot_file}#{base_rev} → #{target_rev}",
                       base_rev=base_rev, target_rev=target_rev)
        return rows, summary

    def _analyze_package_checked(self, package: OpenedPackage, remaining: int) -> List[Dict[str, Any]]:
        main_ext = _extension(package.depot_file)
        if main_ext not in BANK_EXTENSIONS:
            raise UnpackError(f"Unsupported asset extension: {main_ext}")
        revisions = self.p4.fstat([package.depot_file])
        main_info = revisions.get(package.depot_file.casefold())
        action_text = package.action.casefold().strip()
        is_add = action_text == "add"
        is_move_add = action_text == "move/add"
        is_delete = action_text == "delete"
        if not main_info:
            raise P4AssetDiffError("P4 did not return revision metadata")

        local_file = package.local_file
        if not local_file or local_file.startswith("//"):
            local_file = main_info.client_file
        if local_file and _extension(local_file) != main_ext:
            local_file = str(Path(local_file).with_suffix(main_ext))
        if not local_file and not is_delete:
            raise P4AssetDiffError("P4 did not return the local asset path")

        base_info = main_info
        if is_move_add:
            if (
                not main_info.moved_file.startswith("//")
                or _extension(main_info.moved_file) not in BANK_EXTENSIONS
                or _extension(main_info.moved_file) != main_ext
            ):
                raise P4AssetDiffError("P4 did not return a compatible move source asset")
            base_depot = main_info.moved_file
            base_revisions = self.p4.fstat([base_depot])
            base_info = base_revisions.get(base_depot.casefold())
            if not base_info:
                raise P4AssetDiffError("P4 did not return move source revision metadata")

        have_rev, head_rev = base_info.have_rev, base_info.head_rev
        revision = head_rev if self.baseline == "head" else have_rev
        # Only numbered P4 revisions can be ordered. Git and SVN use symbolic refs.
        stale = isinstance(have_rev, int) and isinstance(head_rev, int) and 0 < have_rev < head_rev
        metadata = {
            "asset": package.depot_file,
            "local_file": local_file,
            "action": package.action,
            "change": package.change,
            "have_rev": have_rev,
            "head_rev": head_rev,
            "baseline": self.baseline,
            "stale": stale,
        }

        head_is_deleted = base_info.head_action.casefold() in {"delete", "move/delete"}
        base_exists = not is_add and not (self.baseline == "head" and head_is_deleted)
        if base_exists and (not revision or isinstance(revision, int) and revision < 0):
            raise P4AssetDiffError(f"No {self.baseline} revision is available")
        base_json: Any = None
        local_json: Any = None
        fallback_detail = ""

        workspace = SafeTool32Workspace(self.temp_root)
        with workspace:
            local_main = workspace.track_flat_file(f"local{main_ext}")
            base_main = workspace.track_flat_file(f"base{main_ext}")

            if not is_delete:
                if self.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                source_main = Path(local_file)
                if not source_main.is_file():
                    raise P4AssetDiffError("Local checked-out asset was not found")
                self._copy_local_package(source_main, local_main)

            if base_exists:
                if self.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                self.p4.print_to(base_info.depot_file, revision, base_main)

            base_json, local_json, fallback_detail = self._unpack_bank_pair(
                base_main if base_exists else None,
                local_main if not is_delete else None,
            )

            if self.is_cancelled():
                raise ScanCancelled("Scan cancelled")
            diff_budget = max(1, remaining - 1)
            diff_rows, truncated = _diff_banks(base_json, local_json, max_rows=diff_budget)
            if local_json:
                media = [row for row in diff_rows if row["object_path"].startswith("Media:")
                         and row["change_type"] != "removed"]
                if media:
                    header = local_json.get("Header", {})
                    duplicates = {item["ObjectName"].split(":duplicate")[0] for item in local_json.get("Exports", [])
                                  if item.get("Kind") == "Media" and ":duplicate" in item["ObjectName"]}
                    digest = bank_snapshot_sha256(local_main, self.is_cancelled)
                    for row in media:
                        row.update(local_snapshot_sha256=digest, local_bank_language_id=header.get("LanguageId"),
                                   local_bank_version=header.get("Version"),
                                   local_bank_id=header.get("BankId"),
                                   duplicate_media_id=row["object_path"].split(":duplicate")[0] in duplicates)

        return self._package_rows(metadata, diff_rows, truncated, fallback_detail)

    @staticmethod
    def _package_rows(metadata, diff_rows, truncated, fallback_detail):
        if not diff_rows:
            return [
                {
                    **metadata,
                    "object_path": "",
                    "property_path": "",
                    "change_type": "",
                    "base_value": "",
                    "local_value": "",
                    "status_code": "unchanged",
                    "detail": fallback_detail,
                }
            ]
        output = [
            {**metadata, **row, "status_code": "changed",
             "detail": row.get("detail") or (fallback_detail if index == 0 else "")}
            for index, row in enumerate(diff_rows)
        ]
        if truncated:
            output.append(
                {
                    **metadata,
                    "object_path": "",
                    "property_path": "",
                    "change_type": "",
                    "base_value": "",
                    "local_value": "",
                    "status_code": "truncated",
                    "detail": "Diff row limit reached",
                }
            )
        return output

    @staticmethod
    def _copy_local_package(
        source_main: Path,
        destination_main: Path,
    ) -> None:
        destination_main.parent.mkdir(parents=True, exist_ok=True)

        def snapshot() -> Optional[Tuple[int, int]]:
            if not source_main.is_file():
                return None
            st = source_main.stat()
            return (st.st_size, st.st_mtime_ns)

        for _attempt in range(3):
            before = snapshot()
            if before is None:
                raise P4AssetDiffError("Local checked-out asset was not found")
            with source_main.open("rb") as input_stream, destination_main.open("r+b") as output_stream:
                output_stream.seek(0)
                output_stream.truncate()
                shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
                output_stream.flush()
                os.fsync(output_stream.fileno())
            if before == snapshot():
                return
        raise P4AssetDiffError("Local asset changed repeatedly while the snapshot was being copied")

    def _unpack_bank_pair(
        self,
        base: Optional[Path],
        local: Optional[Path],
        *,
        labels: Tuple[str, str] = ("baseline", "local"),
    ) -> Tuple[Any, Any, str]:
        def read(backend, path, label):
            if path is None:
                return None
            try:
                return backend.unpack(path)
            except InvalidBankHeader as exc:
                raise InvalidBankHeader(f"{exc} ({label})") from exc

        if base is not None and local is not None and self._files_equal(base, local):
            # Equal bytes can still be two copies of a malformed Bank.
            read(self.bank_unpacker, base, labels[0])
            return {}, {}, ""
        if self.semantic_bank_unpacker is not None:
            try:
                base_data = read(self.semantic_bank_unpacker, base, labels[0])
                local_data = read(self.semantic_bank_unpacker, local, labels[1])
                return base_data, local_data, ""
            except (InvalidBankHeader, ScanCancelled):
                raise
            except Exception as exc:
                fallback_detail = (
                    f"Native semantic BNK decoder unavailable; structural fallback used: {_safe_error(exc)}"
                )
        else:
            fallback_detail = ""
        base_data = read(self.bank_unpacker, base, labels[0])
        local_data = read(self.bank_unpacker, local, labels[1])
        return base_data, local_data, fallback_detail

    def _files_equal(self, first: Path, second: Path) -> bool:
        if first.stat().st_size != second.stat().st_size:
            return False
        with first.open("rb") as left, second.open("rb") as right:
            while True:
                if self.is_cancelled():
                    raise ScanCancelled("Scan cancelled")
                left_chunk = left.read(1024 * 1024)
                right_chunk = right.read(1024 * 1024)
                if left_chunk != right_chunk:
                    return False
                if not left_chunk:
                    return True

    @staticmethod
    def _metadata_row(package: OpenedPackage, *, status_code: str, detail: str) -> Dict[str, Any]:
        return {
            "asset": package.depot_file,
            "local_file": package.local_file,
            "action": package.action,
            "change": package.change,
            "have_rev": 0,
            "head_rev": 0,
            "baseline": "",
            "stale": False,
            "object_path": "",
            "property_path": "",
            "change_type": "",
            "base_value": "",
            "local_value": "",
            "status_code": status_code,
            "detail": detail,
        }
