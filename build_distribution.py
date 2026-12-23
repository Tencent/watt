"""Produce WATT's per-user installer and portable ZIP from a single onedir payload."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
import zipfile

from build_bundle import LICENSE_FILES, discover_tool_modules, resolve_app_icon
from build_notices import publish_notices


@contextmanager
def _staging_directory(output_dir: Path):
    """Allow a bounded grace period for Windows to release verified binaries."""
    scratch = tempfile.TemporaryDirectory(dir=output_dir, prefix=".watt-")
    try:
        yield scratch.name
    finally:
        for delay in (0.1, 0.25, 0.5, 1, 2, 4, None):
            try:
                scratch.cleanup()
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (32, 33) or delay is None:
                    raise
                time.sleep(delay)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(root: Path) -> dict[str, str]:
    return {file.relative_to(root).as_posix(): digest(file)
            for file in root.rglob("*") if file.is_file()}


def _run_cli_command(folder: Path, scratch: Path, *args: str) -> str:
    env = {**os.environ, "APPDATA": str(scratch / "roaming"),
           "LOCALAPPDATA": str(scratch / "local"), "WATT_INSTALLER_MODE": "0",
           "WATT_NO_UPDATE_CHECK": "1"}
    return subprocess.run([str(folder / "WATT.exe"), *args], check=True, timeout=60,
                          capture_output=True, cwd=scratch, env=env).stdout.decode("utf-8").strip()


def run_cli(folder: Path, version: str, scratch: Path) -> list[dict]:
    """Read the final executable, with no access to user plugins or project settings."""
    if _run_cli_command(folder, scratch, "--version") != version:
        raise ValueError("WATT.exe version differs from the requested build")
    payload = json.loads(_run_cli_command(folder, scratch, "tools", "list"))
    if not payload.get("ok") or not payload.get("tools"):
        raise ValueError("Unable to read built-in tool list")
    return payload["tools"]


def _build_identity(folder: Path, version: str, stage: Path) -> dict[str, str]:
    """Use the embedded timestamp, including when packaging crosses a minute boundary."""
    data = json.loads(_run_cli_command(folder, stage, "--json"))
    if not isinstance(data, dict) or data.get("ok") is not True or data.get("cli_version") != version:
        raise ValueError("WATT.exe --json version differs from the requested build")
    stamp = data.get("build_time")
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}", stamp):
        raise ValueError("Invalid WATT.exe build_time")
    build = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    return {"build_time": stamp, "build_id": build.strftime("%Y%m%d%H%M"),
            "executable_sha256": digest(folder / "WATT.exe")}


def _stage_manifest(archive: Path, version: str, identity: dict[str, str]) -> None:
    size = archive.stat().st_size
    if not 0 < size <= 1024 ** 3:
        raise ValueError("Unexpected update archive size")
    manifest = {
        "schema": 1, "channel": "community", "version": version,
        "build_time": identity["build_time"], "build_id": identity["build_id"],
        "notes": f"WATT Community {version} for Windows x64. Save your work and close WATT before updating.",
        "url": f"https://github.com/Tencent/watt/releases/download/{version}/{archive.name}",
        "sha256": digest(archive), "size": size,
    }
    with (archive.parent / "latest.json").open("x", encoding="utf-8", newline="\n") as out:
        json.dump(manifest, out, indent=2)
        out.write("\n")


def verify_tool_list(root: Path, tools: list[dict]) -> None:
    """The executable must expose exactly the built-in tools from the selected checkout."""
    tool_ids = sorted(row["tool_id"] for row in tools if row["source"] == "builtin")
    if tool_ids != discover_tool_modules(root) or len(tool_ids) != len(tools):
        raise ValueError(f"Unexpected built-in tools in WATT.exe: {tool_ids}")


def compile_setup(root: Path, source: Path, output: Path, iscc: str, version: str):
    parts = re.match(r"v?(\d+(?:\.\d+){0,3})", version)
    if not parts:
        raise ValueError("Installer needs a numeric version, e.g. v0.5")
    numbers = parts[1].split(".")
    numeric = ".".join(numbers + ["0"] * (4 - len(numbers)))
    command = [iscc, "/Q", "/O" + str(output.parent), "/F" + output.stem,
               "/DWattSource=" + str(source), "/DWattIcon=" + str(resolve_app_icon(root)),
               "/DWattVersion=" + version, "/DWattNumericVersion=" + numeric,
               str(root / "WATT_Setup.iss")]
    result = subprocess.run(command, cwd=root, capture_output=True, timeout=300)
    if result.returncode or not output.is_file():
        raise RuntimeError("Inno Setup: " + (result.stdout + result.stderr).decode(errors="replace")[-1500:])


def extract_setup(installer: Path, target: Path):
    """Exercise the same file entries without app registration or launching WATT."""
    subprocess.run([str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                    "/NOICONS", "/PORTABLE=1", "/DIR=" + str(target)],
                   cwd=installer.parent, check=True, timeout=180)


def build_distribution(root: Path, output_dir: Path, version: str, *, iscc: str | None,
                       verify: bool, log, stopped) -> Path:
    """Stage both packages and compare extracted contents before publishing any files."""
    root, output_dir = root.resolve(), output_dir.resolve()
    source = root / "dist" / "WATT"
    if not (source / "WATT.exe").is_file() or not (source / "_internal").is_dir():
        raise FileNotFoundError("Missing PyInstaller onedir payload")
    if (source / "WATT_INSTALLER_MODE").exists() or (source / "WATT_Uninstall.exe").exists():
        raise ValueError("Legacy application-directory user data mode in payload")
    if output_dir.is_relative_to(source):
        raise ValueError("Output directory must be outside dist/WATT")
    stem = f"WATT_{version}"
    names = [stem + ".zip"]
    if iscc:
        names.insert(0, stem + "_Installer.exe")
    checksum = stem + ("_SHA256SUMS.txt" if iscc else "_ZIP_SHA256SUMS.txt")
    # Unverified/custom builds must never advertise themselves as a GitHub release.
    feed = ["latest.json"] if verify and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", version) else []
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in [*names, checksum, *feed]:
        if (output_dir / name).exists():
            raise FileExistsError(f"已有同名成品，请更换版本号或输出目录。{output_dir / name}")

    script = root / "install.ps1"
    published_script = output_dir / script.name
    if published_script.exists() and published_script.read_bytes() != script.read_bytes():
        raise FileExistsError("Use a fresh output folder for a different installation script.")
    with _staging_directory(output_dir) as temp:
        stage = Path(temp)
        publish_notices(root, source, LICENSE_FILES)
        tools = run_cli(source, version, stage)
        verify_tool_list(root, tools)
        log(f"已核对 WATT {version} 及 {len(tools)} 个内置工具")
        identity = _build_identity(source, version, stage) if feed else {}
        (source / "tools.json").write_text(json.dumps({"build": version, **identity, "tools": tools},
                                                      ensure_ascii=False, indent=2), encoding="utf-8")
        compact_guide = root / "docs" / "WATT_SKILL_COMPACT.md"
        if compact_guide.is_file():
            (source / "WATT_SKILL_COMPACT.md").write_bytes(compact_guide.read_bytes())
        (source / "START_HERE.txt").write_text(
            f"WATT {version}  Windows x64\n\n"
            "第三方组件说明及许可原文见 THIRD_PARTY_NOTICES.md 和 THIRD_PARTY_LICENSES.txt。\n"
            "本发行包附带 LICENSE 和 NOTICE，SoundBank 使用原生解码器。\n"
            "双击 WATT.exe 启动桌面界面。请保留同目录的 _internal，GUI 需要 WebView2。\n"
            "命令行或 AI Agent 请直接调用本目录的 WATT.exe（若已加入用户 PATH 可直接运行 WATT）：\n"
            "  WATT.exe guide                         打印通用速查手册（同目录亦有 WATT_SKILL_COMPACT.md）\n"
            "  WATT.exe integrate --install           可选：为本机已安装的各类 AI Agent 注册通用 SKILL.md\n"
            "  WATT.exe update --check                检查社区版更新，安装前需确认目标构建\n"
            "  WATT.exe update --status               查看安装或回退结果\n"
            "  WATT.exe tools list --compact          查看 23 个内置工具与 CLI/WWU 能力边界\n"
            "  WATT.exe tools describe <ID> --compact 查看参数 schema、示例与写入步骤\n"
            "  WATT.exe tools compose / wwu-history   离线跨工具单事务编排 / SVN 字段历史追溯\n"
            "旧安装版请先核对待恢复事务。当前用户的数据保存在 %APPDATA%\\WATT。\n"
            "离线 WWU 支持 Wwise 2017.1（schema 80）和以下已验证构建。\n"
            "2018.1.11.6987、2019.1.11.7296、2019.2.15.7667、2021.1.14.8108、\n"
            "2022.1.18.8567、2023.1.19.8928、2024.1.3.8749、2025.1.13.9318、2026.1.5.9357。\n"
            "请先用对应版本完整保存并关闭工程，备份后预览，再确认写入。\n",
            encoding="utf-8-sig")
        files = inventory(source)
        archive = stage / (stem + ".zip")
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as package:
            for rel in sorted(files):
                package.write(source / rel, "WATT/" + rel)
        if iscc:
            log("正在编译当前用户安装程序")
            compile_setup(root, source, stage / names[0], iscc, version)
        if verify:
            for index, name in enumerate(names):
                if stopped():
                    raise RuntimeError("构建已取消")
                target = stage / f"验收 {index}"
                if name.endswith(".zip"):
                    with zipfile.ZipFile(archive) as package:
                        package.extractall(target)
                    target /= "WATT"
                else:
                    extract_setup(stage / name, target)
                if inventory(target) != files or run_cli(target, version, stage) != tools:
                    raise ValueError(f"Extracted files or tools differ: {name}")
                if feed and name == archive.name:
                    if _build_identity(target, version, stage) != identity:
                        raise ValueError("Extracted WATT.exe build identity differs")
                    _stage_manifest(archive, version, identity)
                log(f"{name} 已逐文件核对 {len(files)} 项，CLI 版本及工具清单一致")
        if stopped():
            raise RuntimeError("构建已取消")
        (stage / script.name).write_bytes(script.read_bytes())
        (stage / checksum).write_text("".join(f"{digest(stage / n)}  {n}\n" for n in [*names, script.name, *feed]),
                                      encoding="utf-8")
        # All files are on the same volume. On Windows rename refuses collisions.
        if not published_script.exists():
            names.append(script.name)
        for name in [*names, checksum, *feed]:
            (stage / name).rename(output_dir / name)
            log(str(output_dir / name))
    return output_dir / names[0]
