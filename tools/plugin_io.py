"""UI-less plugin ZIP import used by the WebView plugin manager."""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Tuple

from watt.core.app_paths import get_app_dir, get_user_plugin_dir
from watt.tools.registry import get_registry

_MAX_MEMBER_BYTES = 10 * 1024 * 1024
_MAX_TOTAL_BYTES = 50 * 1024 * 1024
_COPY_CHUNK_BYTES = 64 * 1024


class PluginInstallError(Exception):
    """Raised when a plugin ZIP cannot be imported."""


def install_plugin_zip(zip_path: str) -> dict[str, Any]:
    """Validate and install a tool ZIP. Returns {ok, tool_id, error}."""
    owned: Path | None = None
    identity = None
    tool_id = ""
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            top_dir, init_file = _validate_zip_members(zf)
            manifest = _read_manifest(zf, top_dir)
            module_name = _validate_module_name(top_dir, manifest)
            init_content = zf.read(init_file).decode("utf-8")
            tool_id = _validate_plugin_entry(zf, top_dir, init_content, manifest)

            registry = get_registry()
            if registry.get_metadata(tool_id) is not None:
                raise PluginInstallError(f"tool already registered: {tool_id}")

            plugin_root = get_user_plugin_dir()
            dest = plugin_root / module_name
            if dest.exists():
                raise PluginInstallError(f"tool already installed: {module_name}")

            owned = Path(tempfile.mkdtemp(dir=plugin_root, prefix=f"_installing_{module_name}_"))
            identity = owned.lstat()
            stage_name = owned.name

            with tempfile.TemporaryDirectory() as tmp_dir:
                extract_root = Path(tmp_dir)
                _safe_extract(zf, extract_root)
                shutil.copytree(extract_root / top_dir, owned, dirs_exist_ok=True)

            new_tool_ids = registry.import_user_plugin(owned, manifest)
            if tool_id not in new_tool_ids:
                for new_tid in new_tool_ids:
                    registry.unregister(new_tid)
                registry.unload_user_plugin(stage_name)
                raise PluginInstallError(
                    f"plugin registered {new_tool_ids or 'no tools'}, expected {tool_id}"
                )

            for new_tool_id in new_tool_ids:
                registry.unregister(new_tool_id)
            registry.unload_user_plugin(stage_name)

            # A failed rename leaves ownership at the staging path. Never infer
            # ownership from the absence of a registry entry for the destination.
            owned.rename(dest)
            owned = dest
            registry.import_user_plugin(dest, manifest)
            owned = None
        return {"ok": True, "tool_id": tool_id, "error": ""}
    except Exception as exc:
        errors = [str(exc) or type(exc).__name__]
        if owned is not None and identity is not None:
            _rollback_plugin(owned, identity, errors)
        return {"ok": False, "tool_id": tool_id, "error": " / ".join(errors)}


def _rollback_plugin(owned: Path, identity: os.stat_result, errors: list[str]) -> None:
    """An unregistered plugin can still contain user files. Only remove our own directory."""
    try:
        if not os.path.samestat(identity, owned.lstat()):
            errors.append(f"Rollback skipped: {owned.name} was replaced")
            return
        try:
            get_registry().unload_user_plugin(owned.name)
        except Exception as exc:
            errors.append(f"Unload failed: {exc}")
        if os.path.samestat(identity, owned.lstat()):
            shutil.rmtree(owned)
        else:
            errors.append(f"Rollback skipped: {owned.name} was replaced")
    except FileNotFoundError:
        if owned.exists():
            errors.append(f"Incomplete cleanup of {owned.name}")
    except OSError as exc:
        errors.append(f"Cleanup failed: {exc}")


def _validate_zip_members(zf: zipfile.ZipFile) -> Tuple[str, str]:
    infos = zf.infolist()
    if not infos:
        raise ValueError("empty ZIP archive")
    if len(infos) > 500:
        raise ValueError("too many files in archive")

    total_size = 0
    top_dirs: set[str] = set()
    for info in infos:
        raw_name = info.filename.replace("\\", "/")
        if not raw_name or raw_name.endswith("/"):
            continue
        if info.file_size > 10 * 1024 * 1024:
            raise ValueError(f"file too large: {raw_name}")
        total_size += info.file_size
        if total_size > 50 * 1024 * 1024:
            raise ValueError("archive is too large")
        path = PurePosixPath(raw_name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"unsafe path: {raw_name}")
        if re.match(r"^[A-Za-z]:", raw_name):
            raise ValueError(f"unsafe drive path: {raw_name}")
        if not path.parts or not path.parts[0]:
            raise ValueError(f"invalid path: {raw_name}")
        top_dirs.add(path.parts[0])

    if len(top_dirs) != 1:
        raise ValueError("must contain exactly one top-level directory")
    top_dir = next(iter(top_dirs))
    init_file = f"{top_dir}/__init__.py"
    if init_file not in {info.filename.replace("\\", "/") for info in infos}:
        raise ValueError(f"missing {init_file}")
    return top_dir, init_file


def _validate_module_name(top_dir: str, manifest: Dict) -> str:
    module_name = str(manifest.get("module") or top_dir)
    if module_name != top_dir:
        raise ValueError("manifest module must match the top-level directory")
    if not module_name.isidentifier() or module_name.startswith("_"):
        raise ValueError("top-level directory must be a valid public Python package name")
    builtin_dir = get_app_dir() / "tools" / module_name
    if builtin_dir.exists() or (Path(__file__).resolve().parent / module_name).exists():
        raise ValueError(f"cannot overwrite built-in tool package: {module_name}")
    return module_name


def _read_manifest(zf: zipfile.ZipFile, top_dir: str) -> Dict:
    manifest_file = f"{top_dir}/plugin.json"
    if manifest_file not in {name.replace("\\", "/") for name in zf.namelist()}:
        return {}
    data = json.loads(zf.read(manifest_file).decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plugin.json must be a JSON object")
    _validate_manifest(data)
    return data


def _validate_manifest(manifest: Dict) -> None:
    plugin_id = str(manifest.get("plugin_id") or "")
    tool_id = str(manifest.get("tool_id") or "")
    entrypoint = str(manifest.get("entrypoint") or "__init__.py")
    permissions = manifest.get("permissions", [])
    if plugin_id and not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]*$", plugin_id):
        raise ValueError("plugin_id contains invalid characters")
    if not tool_id:
        raise ValueError("plugin.json missing tool_id")
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_:-]*$", tool_id):
        raise ValueError("tool_id contains invalid characters")
    if manifest.get("version") is not None and not isinstance(manifest.get("version"), str):
        raise ValueError("version must be a string")
    if not isinstance(permissions, list) or not all(isinstance(item, str) for item in permissions):
        raise ValueError("permissions must be a list of strings")
    if Path(entrypoint).is_absolute() or ".." in PurePosixPath(entrypoint.replace("\\", "/")).parts:
        raise ValueError("entrypoint must stay inside the plugin package")


def _validate_plugin_entry(
    zf: zipfile.ZipFile,
    top_dir: str,
    init_content: str,
    manifest: Dict,
) -> str:
    if manifest:
        tool_id = str(manifest.get("tool_id") or "")
        entrypoint = str(manifest.get("entrypoint") or "__init__.py")
        if not tool_id:
            raise ValueError("plugin.json missing tool_id")
        safe_entry = entrypoint.replace("\\", "/")
        if safe_entry in {"", ".", "__init__"}:
            safe_entry = "__init__.py"
        if safe_entry.endswith(".py"):
            entry_path = PurePosixPath(top_dir) / safe_entry
            if entry_path.is_absolute() or ".." in entry_path.parts:
                raise ValueError("unsafe manifest entrypoint")
            if str(entry_path) not in {name.replace("\\", "/") for name in zf.namelist()}:
                raise ValueError(f"manifest entrypoint not found: {entrypoint}")
        return tool_id

    if "@register_tool" not in init_content:
        raise ValueError("__init__.py does not contain @register_tool decorator")
    match = re.search(r'@register_tool\s*\(\s*["\']([^"\']+)["\']', init_content)
    if not match:
        raise ValueError("cannot parse tool_id from @register_tool decorator")
    return match.group(1)


def _safe_extract(zf: zipfile.ZipFile, target_dir: Path) -> None:
    target_dir = target_dir.resolve()
    total_written = 0
    for info in zf.infolist():
        raw_name = info.filename.replace("\\", "/")
        if not raw_name or raw_name.endswith("/"):
            continue
        relative = Path(*PurePosixPath(raw_name).parts)
        target = (target_dir / relative).resolve()
        if target != target_dir and target_dir not in target.parents:
            raise ValueError(f"unsafe path: {raw_name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        member_written = 0
        with zf.open(info, "r") as src, open(target, "wb") as dst:
            while True:
                chunk = src.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                member_written += len(chunk)
                total_written += len(chunk)
                if member_written > _MAX_MEMBER_BYTES:
                    raise ValueError(f"file exceeds decompressed size limit: {raw_name}")
                if total_written > _MAX_TOTAL_BYTES:
                    raise ValueError("archive exceeds decompressed size limit")
                dst.write(chunk)
