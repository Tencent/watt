"""User-confirmed WATT upgrades. No update is installed by an advisory check."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from watt.agent.waapi_lock import exclusive_cli_waapi_lock as _lock
from watt.core import update_engine as engine
from watt.core import update_feed as feed
from watt.core.app_paths import _local_base_dir, get_executable_dir
from watt.version import BUILD_TIME, VERSION

# WATT Community v0.5 ZIP and installer share the same onedir executable.
# Identify it by bytes, without starting a program supplied via --target-dir.
_LEGACY = {
    "7392b97703f5937ec2e3a84c42fe1f6ef65b1105559b9287ef8f37d04d6c3c9b": "2026-12-20 15:54",
}


def check_update(force=False):
    return {**feed.check_update(force=force), "target_dir": str(get_executable_dir())}


def automatic_notice():
    notice = feed.automatic_notice()
    return {**notice, "target_dir": str(get_executable_dir())} if notice else None


def _error(message):
    return {"ok": False, "status": "error", "message": str(message)}


def _release_dir():
    if not getattr(sys, "frozen", False) or Path(sys.executable).name.lower() != "watt.exe":
        raise ValueError("仅支持正式目录版 WATT，源码和旧单文件版请另行安装。")
    source = get_executable_dir()
    engine.validate_tree(source)
    return source


def _target(source, target_dir):
    given = Path(target_dir)
    if not given.is_absolute() or given.resolve() != given or given.anchor.startswith("\\\\"):
        raise ValueError("请指定本机旧版 WATT 的实际绝对目录。")
    if given.is_relative_to(source) or source.is_relative_to(given):
        raise ValueError("请将新包解压到旧版以外的独立目录。")
    return given


def _bootstrap(source, target_dir):
    target = _target(source, target_dir)
    engine.validate_tree(target, legacy=True)
    original = engine.digest(target / engine.EXE)
    if original not in _LEGACY:
        raise ValueError("无法识别目标为 WATT Community 0.5 正式构建，未执行替换。")
    current = _LEGACY[original]
    if feed._version(VERSION) <= (0, 5, 0) or feed._build_id(BUILD_TIME) <= feed._build_id(current):
        raise ValueError("升级引导包不是更新版本。")
    return target, original, {
        "ok": True, "status": "available", "target_dir": str(target),
        "current_version": "v0.5", "current_build": current, "latest_version": VERSION,
        "latest_build": BUILD_TIME, "build_id": feed._build_id(BUILD_TIME),
        "message": "可从当前已解压的 WATT 目录升级指定的 0.5 安装。",
        "notes": "保留配置及旧程序备份，启动检查失败自动回退。请关闭旧程序后确认。",
    }


def check_target(target_dir):
    try:
        return _bootstrap(_release_dir(), target_dir)[2]
    except Exception as exc:
        return _error(exc)


def _state_path(target):
    key = hashlib.sha256(os.path.normcase(str(target)).encode()).hexdigest()[:24]
    return _local_base_dir() / "WATT" / "updates" / "installations" / key / "result.json"


def _save(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {**result, "result_id": str(time.time_ns())}
    engine.atomic_write(path, json.dumps(payload, ensure_ascii=False).encode("utf8"))


def _read(path):
    try:
        with path.open("rb") as handle:
            data = json.loads(handle.read(64 * 1024))
        if not isinstance(data, dict) or "status" not in data:
            raise ValueError("更新记录无效。")
        return data
    except FileNotFoundError:
        return {"ok": True, "status": "idle", "message": "无安装记录。"}


def _expire(state):
    """Called with the target lock held. Do not overwrite a live worker's state."""
    raw = _read(state)
    if raw["status"] != "pending" or time.time() - raw["started"] <= 900:
        return raw
    raw.pop("ticket", None)
    if raw.get("backup"):
        raw.update(_error("升级被中断，请先检查备份和目标目录，勿直接重试。"), recovery_required=True)
    else:
        raw.update(_error("更新助手在替换前中断，原程序未更换。可重新检查更新。"))
    _save(state, raw)
    return raw


def update_status():
    try:
        state = _state_path(get_executable_dir())
        raw = _read(state)
        if raw["status"] == "pending" and time.time() - raw["started"] > 900:
            try:
                with _lock(path=state.with_suffix(".lock"), timeout=0):
                    raw = _expire(state)
            except TimeoutError:
                pass
        return {"current_version": VERSION, "current_build": BUILD_TIME,
                **{k: v for k, v in raw.items() if k != "ticket"}}
    except Exception as exc:
        return _error(exc)


def _perform(target, original, release, *, source=None):
    # Staging on the destination volume makes each move a filesystem rename.
    # Only this run's newly-created scratch folder may be discarded.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".watt-stage-", ignore_cleanup_errors=True) as tmp:
        image = Path(tmp) / "image"
        if source is not None:
            engine.copy_payload(source, image)
        else:
            archive = Path(tmp) / "release.zip"
            engine.download(release, archive)
            engine.extract(archive, image)
        engine.health_check(image, release)
        engine.ensure_idle(target)
        legacy = source is not None and original in _LEGACY
        engine.validate_tree(target, legacy=legacy)
        if engine.digest(target / engine.EXE) != original:
            raise ValueError("目标程序在等待时已改变，请重新检查。")
        backup = target.parent / f".watt-backup-{release['build_id']}-{secrets.token_hex(5)}"
        # Never use the only saved copy for the rollback moves. Record the
        # complete backup before the first rename, even if the worker crashes.
        engine.copy_payload(target, backup, legacy=legacy)
        state = _state_path(target)
        _save(state, {**_read(state), "backup": str(backup), "phase": "replacing"})
        engine.ensure_idle(target)
        result = engine.replace(target, image, Path(tmp) / "retired", release, legacy=legacy)
        result["backup"] = str(backup)
        return {**result, "target_dir": str(target), "latest_version": release["version"],
                "build_id": release["build_id"], "latest_build": release["build_time"]}


def _retire_helpers(directory):
    """Under the install lock, discard only complete, inactive helper copies."""
    for root in directory.glob("runner-*"):
        try:
            if (not re.fullmatch("runner-[a-z0-9_]{8}", root.name)
                    or root.resolve().parent != directory.resolve()
                    or {p.name for p in root.iterdir()} != {"WATT", "helper.id"}):
                continue
            engine.ordinary(root, folder=True)
            runner = root / "WATT"
            engine.validate_tree(runner)
            engine.ordinary(root / "helper.id")
            if ((root / "helper.id").read_text("ascii") != engine.digest(runner / engine.EXE)
                    or set(p.name for p in runner.iterdir()) != set(engine.PARTS)):
                continue
            engine.ensure_idle(runner)
            shutil.rmtree(root)
        except (OSError, ValueError, RuntimeError):
            continue


def _schedule(target, state, release):
    # Do not run the helper from the installation being replaced. A new private
    # directory is used every time. No reused executable is ever trusted.
    if state.parent.resolve().is_relative_to(target):
        raise ValueError("程序目录不能包含更新助手缓存。")
    _retire_helpers(state.parent)
    runner = Path(tempfile.mkdtemp(prefix="runner-", dir=state.parent)) / "WATT"
    engine.copy_payload(target, runner)
    (runner.parent / "helper.id").write_text(engine.digest(runner / engine.EXE), "ascii")
    ticket = secrets.token_hex(16)
    job = {"ok": True, "status": "pending", "message": "已安排更新，退出后请查询安装结果。",
           "target_dir": str(target), "latest_version": release["version"],
           "build_id": release["build_id"], "started": time.time(), "ticket": ticket,
           "sha256": release["sha256"], "parent_pid": os.getpid()}
    _save(state, job)
    try:
        subprocess.Popen([str(runner / engine.EXE), "--internal-update-worker", str(target), ticket],
                         cwd=runner, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                         env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1", "WATT_NO_UPDATE_CHECK": "1"})
    except OSError as exc:
        _save(state, _error(exc))
        raise
    return {k: v for k, v in job.items() if k != "ticket"}


def request_install(build_id: str, *, confirmed: bool, target_dir=None):
    if confirmed is not True or not isinstance(build_id, str) or not re.fullmatch("[0-9]{12}", build_id):
        return _error("需要用户明确确认目标构建编号。")
    try:
        source = _release_dir()
        if target_dir is not None:
            target, original, offer = _bootstrap(source, target_dir)
            if offer["build_id"] != build_id:
                return _error("引导包与已确认的构建不符，请重新检查。")
        else:
            target = source
        state = _state_path(target)
        with _lock(path=state.with_suffix(".lock"), timeout=0):
            previous = _expire(state)
            if previous.get("recovery_required") or previous["status"] == "pending":
                return _error("已有更新或恢复任务。请先检查 update --status。")
            engine.ensure_idle(target, allow_pid=os.getpid())
            if target_dir is None:
                return _schedule(target, state, feed.get_verified_release(build_id))
            release = {"build_id": build_id, "version": VERSION, "build_time": BUILD_TIME}
            _save(state, {"ok": True, "status": "pending", "started": time.time(),
                          "target_dir": str(target), "build_id": build_id})
            try:
                result = _perform(target, original, release, source=source)
            except Exception as exc:
                result = _error(exc)
            _save(state, result)
            return result
    except Exception as exc:
        return _error(exc)


def worker_main(args):
    """Only operate on the same frozen executable that launched this helper."""
    import psutil
    if len(args) != 2 or not re.fullmatch("[a-f0-9]{32}", args[1]):
        return 2
    runner = _release_dir()
    target = Path(args[0])
    state = _state_path(target)
    if runner.parent.parent != state.parent or not runner.parent.name.startswith("runner-"):
        return 2
    with _lock(path=state.with_suffix(".lock"), timeout=20):
        job = _read(state)
        if (job.get("ticket") != args[1] or job["status"] != "pending"
                or str(target) != job.get("target_dir")):
            return 2
        try:
            target = _target(runner, args[0])
            engine.validate_tree(target)
            original = engine.digest(runner / engine.EXE)
            if original != engine.digest(target / engine.EXE):
                raise ValueError("目标程序与更新助手不匹配。")
            try:
                parent = psutil.Process(job["parent_pid"])
                if Path(parent.exe()) == target / engine.EXE:
                    parent.wait(timeout=60)
            except psutil.NoSuchProcess:
                pass
            engine.ensure_idle(target)
            release = feed.get_verified_release(job["build_id"])
            if release["sha256"] != job["sha256"]:
                raise ValueError("更新包在确认后已更改，已取消安装。")
            result = _perform(target, original, release)
        except Exception as exc:
            result = _error(exc)
        _save(state, {**result, "target_dir": str(target), "build_id": job["build_id"]})
        return 0 if result["ok"] else 1
