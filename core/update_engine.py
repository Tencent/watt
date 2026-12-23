"""Windows onedir replacement. Only WATT-owned entries are moved.

The old directory is never recursively deleted. The caller runs outside the
target, owns the update lock, and has already verified the release identity.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile

from watt.core import update_feed
from watt.core.app_paths import get_user_data_dir

EXE = "WATT.exe"
GUIDE = "WATT_SKILL_COMPACT.md"
PARTS = ("_internal", "tools.json", GUIDE, "START_HERE.txt", "LICENSE", "NOTICE",
         "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.txt", EXE)
MAX_EXPANDED = 1024 ** 3


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def ordinary(path, *, folder=False):
    meta = path.lstat()
    if (not (stat.S_ISDIR if folder else stat.S_ISREG)(meta.st_mode)
            or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"不是普通文件或目录，保留原状：{path}")


def _parts(path, legacy):
    # Community v0.5 had LICENSE and NOTICE, without the two companion files.
    if not legacy:
        return PARTS
    optional = {"THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.txt"}
    return tuple(name for name in PARTS if name not in optional or os.path.lexists(path / name))


def validate_tree(path, *, legacy=False):
    ordinary(path, folder=True)
    if (path / "WATT_INSTALLER_MODE").exists():
        raise ValueError("旧式程序目录内含用户数据，请另选安装目录。")
    for name in _parts(path, legacy):
        ordinary(path / name, folder=name == "_internal")


def check_recovery():
    data = get_user_data_dir()
    for folder, pattern in (("wwu_transactions", "*/pending.json"), ("mono-recovery-v1", "*.json")):
        if any((data / folder).glob(pattern)):
            raise ValueError("发现未完成的 WWU 或 WAV 恢复记录，请先在原版本处理。")


def ensure_idle(target, *, allow_pid=None):
    import psutil
    exe = target / EXE
    for proc in psutil.process_iter(["pid", "exe"]):
        path = proc.info.get("exe")
        if path and proc.pid != allow_pid and Path(path) == exe:
            raise RuntimeError("目标 WATT 仍在运行，请结束任务并关闭所有窗口后重试。")
    check_recovery()


def download(release, archive):
    total, sha = 0, hashlib.sha256()
    deadline = time.monotonic() + 300
    with update_feed.open_release_url(release["url"], timeout=20) as response, archive.open("xb") as dst:
        length = response.headers.get("Content-Length")
        if length is not None and int(length) != release["size"]:
            raise ValueError("更新包大小不匹配。")
        while chunk := response.read(256 * 1024):
            total += len(chunk)
            if total > release["size"] or time.monotonic() > deadline:
                raise ValueError("更新包超出大小或时间限制。")
            sha.update(chunk)
            dst.write(chunk)
    if total != release["size"] or sha.hexdigest() != release["sha256"].lower():
        raise ValueError("更新包大小或 SHA-256 不匹配，未安装。")


def extract(archive, image):
    """Extract into an empty directory. Reject aliases and unowned payloads."""
    image.mkdir()
    with zipfile.ZipFile(archive) as package:
        if len(package.filelist) > 20000 or sum(x.file_size for x in package.filelist) > MAX_EXPANDED:
            raise ValueError("更新包展开后过大。")
        seen = set()
        for entry in package.infolist():
            parts = entry.orig_filename.split("/")
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (len(parts) < 2 or parts[0] != "WATT" or parts[1] not in PARTS
                    or (parts[1] == "_internal") != (len(parts) > 2)
                    or kind not in (0, stat.S_IFREG)
                    or any(not p or p.endswith((".", " ")) or PureWindowsPath(p).is_reserved()
                           or any(c in p for c in '\\:<>"|?*\0') for p in parts)
                    or entry.filename.casefold() in seen):
                raise ValueError("更新包包含无效或重复路径。")
            seen.add(entry.filename.casefold())
            dest = image.joinpath(*parts[1:])
            dest.parent.mkdir(parents=True, exist_ok=True)
            with package.open(entry) as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    validate_tree(image)


def copy_payload(source, image, *, legacy=False):
    validate_tree(source, legacy=legacy)
    image.mkdir()
    for name in _parts(source, legacy):
        origin = source / name
        if name == "_internal":
            for entry in origin.rglob("*"):
                ordinary(entry, folder=entry.is_dir())
            shutil.copytree(origin, image / name)
        else:
            shutil.copyfile(origin, image / name)


def health_check(folder, release):
    """Run the candidate, then the installed files, without user plug-ins or network."""
    validate_tree(folder)
    with tempfile.TemporaryDirectory(prefix="watt-probe-") as temp:
        env = dict(os.environ, APPDATA=temp, LOCALAPPDATA=temp, USERPROFILE=temp, HOME=temp,
                   WATT_INSTALLER_MODE="0", WATT_NO_UPDATE_CHECK="1", PYINSTALLER_RESET_ENVIRONMENT="1")
        def run(*args):
            proc = subprocess.run([str(folder / EXE), *args], cwd=temp, env=env, timeout=45,
                                  stdin=subprocess.DEVNULL, capture_output=True, check=True,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return json.loads(proc.stdout.decode("utf-8-sig"))
        overview = run("--json")
        if (not overview.get("ok") or overview.get("cli_version") != release["version"]
                or overview.get("build_time") != release["build_time"]
                or "update" not in overview.get("commands", [])):
            raise ValueError("启动检查未通过，版本或构建不匹配。")
        actual = run("tools", "list", "--compact")
        expected = json.loads((folder / "tools.json").read_text("utf-8"))
        ids = {r["tool_id"] for r in expected["tools"]}
        if (not actual.get("ok") or len(ids) < 23 or expected["build"] != release["version"]
                or {r["tool_id"] for r in actual["tools"]} != ids):
            raise ValueError("内置工具清单校验失败。")


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def refresh_skills(target, version, changes):
    """Update only existing WATT-managed registrations pointing to this exact install."""
    from watt.agent.integrate import discover_skill_targets, is_managed_skill_file, render_managed_skill
    exe = target / EXE
    data = render_managed_skill((target / GUIDE).read_text("utf-8-sig"),
                                executable_path=exe, version=version).encode("utf8")
    for host in discover_skill_targets():
        path = host.skill_file
        if not is_managed_skill_file(path):
            continue
        ordinary(path)
        before = path.read_bytes()
        if f"Installed executable: `{exe}`".casefold() not in before.decode("utf-8-sig").casefold():
            continue
        if data != before:
            atomic_write(path, data)
            changes.append((path, before, data))


def _move(src, dst):
    # File scanners and a just-finished frozen process can briefly hold a DLL.
    for delay in (0.1, 0.25, 0.5, 1, 2, None):
        if os.path.lexists(dst):
            raise FileExistsError(dst)
        try:
            src.rename(dst)
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)


def replace(target, image, backup, release, *, legacy=False):
    """Withdraw the old launcher first and publish the new one last.

    Reverse all successful moves on any failure including the final smoke test
    or managed skill registration. No other files (including unins*) are moved.
    """
    backup.mkdir()
    moved, skills = [], []
    phase = "files"
    try:
        old_parts = _parts(target, legacy)
        for src, dst, names in ((target, backup, reversed(old_parts)), (image, target, PARTS)):
            for name in names:
                a, b = src / name, dst / name
                _move(a, b)
                moved.append((a, b))
        phase = "health"
        health_check(target, release)
        phase = "skills"
        if not legacy or os.environ.get("WATT_SKIP_SKILL") != "1":
            refresh_skills(target, release["version"], skills)
        return {"ok": True, "status": "installed", "message": "升级完成，启动检查已通过。",
                "skills_updated": len(skills), "backup": str(backup)}
    except Exception as exc:
        failures = []
        for path, old, new in reversed(skills):
            try:
                if path.read_bytes() != new:
                    raise ValueError(f"技能文件已更改，保留当前文件：{path}")
                atomic_write(path, old)
            except Exception as err:
                failures.append(str(err))
        files_failed = False
        for previous, current in reversed(moved):
            if files_failed and previous == target / EXE:
                # Do not expose an old launcher against a mixed runtime.
                failures.append("部分文件无法还原，已暂停恢复启动程序。")
                break
            try:
                _move(current, previous)
            except Exception as err:
                files_failed = True
                failures.append(str(err))
                if current == target / EXE:
                    # A new instance or a scanner may now hold the launcher.
                    # Keep its complete runtime and leave the old backup intact.
                    break
        if failures:
            return {"ok": False, "status": "error", "message": f"回退未完成，请保留备份。{exc}",
                    "backup": str(backup), "recovery_required": True, "failed_phase": phase, "errors": failures}
        return {"ok": False, "status": "rolled_back",
                "failed_phase": phase, "skills_restored": len(skills),
                "message": f"更新失败，已恢复原程序和技能。{exc}"}
