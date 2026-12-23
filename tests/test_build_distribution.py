"""The installer and ZIP must contain one identical, user-data-free WATT."""
import hashlib
import json
import shutil
import sys
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_distribution as dist
from build_notices import FOOTER, HEADER, LICENSE_BUNDLE
from watt import build_tool as builder
from watt.tools.wwu_profiles import VERIFIED_BUILDS


@pytest.fixture
def payload(tmp_path, monkeypatch):
    shutil.copyfile(ROOT / "install.ps1", tmp_path / "install.ps1")
    source = tmp_path / "dist/WATT"
    (source / "_internal").mkdir(parents=True)
    for name in dist.LICENSE_FILES:
        shutil.copyfile(ROOT / name, tmp_path / name)
        shutil.copyfile(ROOT / name, source / "_internal" / name)
    (source / "_internal" / LICENSE_BUNDLE).write_text(
        f"{HEADER}\nLicense text\n{FOOTER}\n", encoding="utf-8")
    (source / "WATT.exe").write_bytes(b"launcher")
    (source / "_internal/part.dll").write_bytes(b"runtime")
    (tmp_path / "docs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs/WATT_SKILL_COMPACT.md").write_text("# WATT Compact Guide\n", encoding="utf-8")
    monkeypatch.setattr(dist, "discover_tool_modules", lambda root: ["check_streaming"])
    monkeypatch.setattr(dist, "run_cli", Mock(return_value=[{"tool_id": "check_streaming", "source": "builtin"}]))
    monkeypatch.setattr(dist, "compile_setup", lambda root, src, out, iscc, v: out.write_bytes(b"setup"))
    monkeypatch.setattr(dist, "extract_setup", lambda exe, target: shutil.copytree(source, target))
    return source


def build(root, compiler="ISCC"):
    return dist.build_distribution(root, root / "out", "v0.5", iscc=compiler, verify=True,
                                   log=lambda text: None, stopped=lambda: False)


@pytest.mark.parametrize("case", ["absent", "empty", "truncated", "stale"])
def test_incomplete_notices_prevent_publication(tmp_path, payload, case):
    bundle = payload / "_internal" / LICENSE_BUNDLE
    if case == "absent":
        bundle.unlink()
    elif case == "stale":
        (tmp_path / "THIRD_PARTY_NOTICES.md").write_text("changed", encoding="utf-8")
    else:
        bundle.write_text(HEADER if case == "truncated" else "", encoding="utf-8")
    with pytest.raises((ValueError, FileNotFoundError), match="THIRD_PARTY"):
        build(tmp_path)
    assert not list((tmp_path / "out").iterdir())
    dist.run_cli.assert_not_called()


@pytest.mark.parametrize("compiler", ["ISCC", None])
def test_paired_and_zip_only_outputs(tmp_path, payload, compiler):
    main = build(tmp_path, compiler)
    assert main.name == ("WATT_v0.5_Installer.exe" if compiler else "WATT_v0.5.zip")
    assert dist.run_cli.call_count == (3 if compiler else 2)
    with ZipFile(main.parent / "WATT_v0.5.zip") as package:
        assert set(package.namelist()) == {
            "WATT/LICENSE",
            "WATT/NOTICE",
            "WATT/THIRD_PARTY_NOTICES.md",
            f"WATT/{LICENSE_BUNDLE}",
            f"WATT/_internal/{LICENSE_BUNDLE}",
            *(f"WATT/_internal/{name}" for name in dist.LICENSE_FILES),
            "WATT/WATT.exe",
            "WATT/_internal/part.dll",
            "WATT/tools.json",
            "WATT/START_HERE.txt",
            "WATT/WATT_SKILL_COMPACT.md",
        }
        for name in ("LICENSE", "NOTICE"):
            assert package.read(f"WATT/{name}") == (ROOT / name).read_bytes()
        assert json.loads(package.read("WATT/tools.json"))["build"] == "v0.5"
        assert "WATT Compact Guide" in package.read("WATT/WATT_SKILL_COMPACT.md").decode("utf-8")
        guide = package.read("WATT/START_HERE.txt").decode("utf-8-sig")
        assert LICENSE_BUNDLE in guide and "THIRD_PARTY_NOTICES.md" in guide
        assert package.read(f"WATT/{LICENSE_BUNDLE}") == package.read(f"WATT/_internal/{LICENSE_BUNDLE}")
        assert package.read("WATT/THIRD_PARTY_NOTICES.md") == (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes()
        assert "WATT.exe guide" in guide and "WATT_SKILL_COMPACT.md" in guide
        assert "2017.1" in guide and "schema 80" in guide
        for version, build_number in VERIFIED_BUILDS:
            assert f"{version[1:]}.{build_number}" in guide
    lines = next(main.parent.glob("*SHA256SUMS.txt")).read_text().splitlines()
    assert len(lines) == (3 if compiler else 2)
    assert (main.parent / "install.ps1").read_bytes() == (ROOT / "install.ps1").read_bytes()
    for line in lines:
        value, name = line.split("  ")
        assert hashlib.sha256((main.parent / name).read_bytes()).hexdigest() == value
    original = dist.inventory(main.parent)
    with pytest.raises(FileExistsError):
        build(tmp_path, compiler)
    assert dist.inventory(main.parent) == original


def test_extracted_file_mismatch_fails_before_any_publication(tmp_path, payload, monkeypatch):
    def broken(exe, target):
        shutil.copytree(payload, target)
        (target / "_internal/part.dll").write_bytes(b"different")

    monkeypatch.setattr(dist, "extract_setup", broken)
    with pytest.raises(ValueError, match="differ"):
        build(tmp_path)
    assert not list((tmp_path / "out").iterdir())


@pytest.mark.parametrize("compiler", ["ISCC", None])
def test_verified_community_manifest_uses_one_executable_and_zip(tmp_path, payload, compiler, monkeypatch):
    response = {"ok": True, "cli_version": "v0.5.1", "build_time": "2026-12-23 19:45"}
    probe = Mock(return_value=json.dumps(response))
    monkeypatch.setattr(dist, "_run_cli_command", probe)
    out = tmp_path / "out"
    dist.build_distribution(tmp_path, out, "v0.5.1", iscc=compiler, verify=True,
                            log=lambda text: None, stopped=lambda: False)
    assert probe.call_count == 2
    assert probe.call_args_list[0].args[0] == payload
    assert probe.call_args_list[1].args[0] != payload
    archive = out / "WATT_v0.5.1.zip"
    feed = json.loads((out / "latest.json").read_text(encoding="utf-8"))
    assert feed == {
        "schema": 1, "channel": "community", "version": "v0.5.1", "build_time": response["build_time"],
        "build_id": "202612231945", "notes": feed["notes"],
        "url": "https://github.com/Tencent/watt/releases/download/v0.5.1/WATT_v0.5.1.zip",
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "size": archive.stat().st_size,
    }
    with ZipFile(archive) as package:
        receipt = json.loads(package.read("WATT/tools.json"))
        assert receipt["build_time"] == feed["build_time"] and receipt["build_id"] == feed["build_id"]
        assert receipt["executable_sha256"] == hashlib.sha256(package.read("WATT/WATT.exe")).hexdigest()
        assert "WATT/latest.json" not in package.namelist()
        assert {f"WATT/{name}" for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", LICENSE_BUNDLE)} <= set(package.namelist())
    sums = next(out.glob("*SHA256SUMS.txt"))
    entries = {name: sha for sha, name in (line.split("  ") for line in sums.read_text().splitlines())}
    assert entries == {file.name: dist.digest(file) for file in out.iterdir() if file != sums}
    assert "latest.json" in entries and "install.ps1" in entries


@pytest.mark.parametrize("case", ["source", "different", "unverified", "preview", "prior"])
def test_no_update_manifest_for_unverified_or_mismatching_build(tmp_path, payload, case, monkeypatch):
    out = tmp_path / "out"
    if case == "prior":
        out.mkdir()
        (out / "latest.json").write_bytes(b"keep")
    version = "v0.5.1-preview" if case == "preview" else "v0.5.1"
    overview = {"ok": True, "cli_version": version, "build_time": "2026-12-23 19:45"}
    changed = dict(overview, build_time="Source" if case == "source" else "2026-12-23 19:46")
    monkeypatch.setattr(dist, "_run_cli_command", Mock(side_effect=[json.dumps(overview), json.dumps(changed)]))

    def package():
        dist.build_distribution(tmp_path, out, version, iscc=None, verify=case != "unverified",
                                log=lambda text: None, stopped=lambda: False)

    if case in ("preview", "unverified"):
        package()
        assert not (out / "latest.json").exists()
    elif case == "prior":
        with pytest.raises(FileExistsError):
            package()
        assert (out / "latest.json").read_bytes() == b"keep"
    else:
        with pytest.raises(ValueError):
            package()
        assert not list(out.iterdir())


def test_marker_or_incorrect_tool_list_block_distribution(tmp_path, payload):
    marker = payload / "WATT_INSTALLER_MODE"
    marker.touch()
    with pytest.raises(ValueError, match="Legacy"):
        build(tmp_path)
    marker.unlink()
    dist.run_cli.return_value = []
    with pytest.raises(ValueError, match="tools"):
        build(tmp_path)


def test_setup_is_per_user_and_has_no_local_developer_paths():
    iss = (ROOT / "WATT_Setup.iss").read_text("utf-8")
    assert "PrivilegesRequired=lowest" in iss
    assert r"DefaultDirName={localappdata}\Programs\WATT Community" in iss
    assert "AppPublisher=Tencent" in iss
    assert "users-modify" not in iss and "commonpf" not in iss
    assert "Uninstallable=not PortableMode" in iss
    assert 'Source: "{#WattSource}' in iss and "WATT_Fluent" not in iss
    assert "[UninstallDelete]" not in iss
    # [InstallDelete] may only wipe the PyInstaller _internal payload on non-portable upgrades, never user data.
    assert 'Name: "{app}\\_internal"; Check: not PortableMode' in iss
    assert "ChangesEnvironment=yes" in iss
    assert 'Name: "addtopath"' in iss and "HKEY_CURRENT_USER, 'Environment', 'Path'" in iss
    assert 'Name: "agentskill"' in iss and 'Parameters: "integrate --install"' in iss
    assert "[UninstallRun]" in iss and 'Parameters: "integrate --remove"' in iss
    assert "userappdata" not in iss and "APPDATA" not in iss


def test_gui_default_and_explicit_legacy_mode(tmp_path):
    config_path = tmp_path / "build_config.json"
    config_path.write_text('{"build_mode":"portable"}')
    config = builder.BuildConfig(str(tmp_path))
    assert config.get("build_mode") == "installer"
    assert builder.preview_output_file(str(tmp_path), {})["filename"].endswith("_Installer.exe")
    assert builder.preview_output_file(str(tmp_path), {"build_mode": "zip"})["filename"].endswith(".zip")
    config.set("build_mode", "portable")
    assert builder.BuildConfig(str(tmp_path)).get("build_mode") == "portable"


def test_build_failure_restores_version_and_does_not_fall_back_to_onefile(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    meta = tmp_path / "version.py"
    original = b'VERSION = "v0.5"\r\n'
    meta.write_bytes(original)
    cfg = builder.BuildConfig(str(tmp_path))
    cfg.config.update(build_mode="zip", custom_version="v0.5-rc.1")
    core = builder.BuildCore(str(tmp_path), cfg, builder.BuildLogger())
    for method in ("_install_dependencies", "_generate_spec", "_run_pyinstaller"):
        monkeypatch.setattr(core, method, Mock(return_value=True))
    monkeypatch.setattr(core, "_find_inno_setup", Mock(side_effect=AssertionError("ZIP uses no compiler")))
    monkeypatch.setattr(builder, "build_distribution", Mock(side_effect=ValueError("bad payload")))
    success, message, path = core.build()
    assert not success and not path and "bad payload" in message
    assert meta.read_bytes() == original


def test_user_preferences_and_exports_are_not_copied_in_local_builds(tmp_path):
    from build_bundle import collect_project_datas
    root = tmp_path / "tools/example"
    root.mkdir(parents=True)
    for filename in ("user_prefs.json", "smartsheet_record_ids.json", "report.xlsx", "tool.py", "run.log",
                     "decoder.pyz", "property_snapshots.json", "property_snapshots.json.lock", "display_state.json"):
        (root / filename).touch()
    assert [Path(src).name for src, _ in collect_project_datas(tmp_path)] == ["tool.py"]


def test_custom_output_keeps_local_report_out_of_release_payload(tmp_path):
    config = builder.BuildConfig(str(tmp_path))
    config.config["output_path"] = str(tmp_path / "out")
    core = builder.BuildCore(str(tmp_path), config, builder.BuildLogger())
    report = Path(core.generate_report("WATT_v0.5_Installer.exe", True, "success"))
    assert report.parent == tmp_path / "release" and report.is_file()


@pytest.mark.parametrize("code,attempts", [(32, 2), (33, 2), (5, 1)])
def test_staging_cleanup_only_retries_windows_sharing_errors(monkeypatch, tmp_path, code, attempts):
    error = PermissionError("locked")
    error.winerror = code
    scratch = Mock()
    scratch.cleanup.side_effect = [error, None]
    monkeypatch.setattr(dist.tempfile, "TemporaryDirectory", lambda **kwargs: scratch)
    monkeypatch.setattr(dist.time, "sleep", Mock())
    if attempts == 1:
        with pytest.raises(PermissionError), dist._staging_directory(tmp_path):
            pass
    else:
        with dist._staging_directory(tmp_path):
            pass
    assert scratch.cleanup.call_count == attempts
