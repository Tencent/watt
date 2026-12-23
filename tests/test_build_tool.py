from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_build_tool():
    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("watt_build_tool", ROOT / "build_tool.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


build_tool = _load_build_tool()
detect_build_path = build_tool.detect_build_path
find_inno_setup_path = build_tool.find_inno_setup_path
path_status = build_tool.path_status
preview_output_file = build_tool.preview_output_file
read_project_version = build_tool.read_project_version
release_exe_filename = build_tool.release_exe_filename
resolve_output_dir = build_tool.resolve_output_dir
safe_version_token = build_tool.safe_version_token


def test_build_tool_source_does_not_import_qt():
    text = (ROOT / "build_tool.py").read_text(encoding="utf-8")
    assert "from PySide6" not in text
    assert "from qfluentwidgets" not in text
    assert "BuildToolGUI" not in text
    assert "from build_ui.app import main" in text


def test_read_project_version_parses_version_py():
    version = read_project_version(str(ROOT))
    assert version
    assert "VERSION" not in version


@pytest.mark.parametrize("returncode", [0, 1])
def test_builder_installs_both_requirements_from_the_project_directory(tmp_path, returncode):
    config = build_tool.BuildConfig(str(tmp_path))
    core = build_tool.BuildCore(str(tmp_path), config, build_tool.BuildLogger(use_color=False))
    result = subprocess.CompletedProcess([], returncode, stdout="", stderr="resolution failed")
    with patch.object(build_tool.subprocess, "run", return_value=result) as run:
        if returncode:
            with pytest.raises(RuntimeError, match="resolution failed"):
                core._install_dependencies()
        else:
            core._install_dependencies()
    run.assert_called_once_with(
        [sys.executable, "-m", "pip", "install", "-r", "requirements.txt", "-r", "requirements-build.txt"],
        cwd=str(tmp_path), capture_output=True, text=True,
    )


def test_preview_output_file_portable_and_installer(tmp_path):
    (tmp_path / "version.py").write_text('VERSION = "v9.9.9"\n', encoding="utf-8")
    portable = preview_output_file(str(tmp_path), {"build_mode": "portable", "custom_version": ""})
    assert portable["filename"] == "WATT_v9.9.9.exe"
    installer = preview_output_file(
        str(tmp_path),
        {"build_mode": "installer", "custom_version": "v4.0preview", "output_path": "out"},
    )
    assert installer["filename"] == "WATT_v4.0preview_Installer.exe"
    assert installer["output_dir"] == str(tmp_path / "out")


def test_release_exe_filename_omits_portable_suffix():
    assert release_exe_filename("v4.0beta") == "WATT_v4.0beta.exe"
    assert release_exe_filename("v4.0beta", "portable") == "WATT_v4.0beta.exe"
    assert release_exe_filename("v4.0beta", "installer") == "WATT_v4.0beta_Installer.exe"


def test_managed_release_exe_names():
    core = build_tool.BuildCore.__new__(build_tool.BuildCore)
    assert core._is_managed_release_exe("WATT_v4.0beta.exe") is True
    assert core._is_managed_release_exe("WATT_v4.0beta_Portable.exe") is True
    assert core._is_managed_release_exe("WATT_v4.0beta_Installer.exe") is True
    assert core._is_managed_release_exe("WATT_Uninstall.exe") is False
    assert core._is_managed_release_exe("WATT_teamtool.exe") is False
    assert core._is_managed_release_exe("WATT.exe") is False


def test_safe_version_token_strips_invalid_chars():
    assert safe_version_token("v1:2/3") == "v123"


def test_resolve_output_dir_default_relative_and_absolute(tmp_path):
    assert resolve_output_dir(str(tmp_path), "") == str(tmp_path / "release")
    assert resolve_output_dir(str(tmp_path), "dist") == str(tmp_path / "dist")
    abs_path = tmp_path / "abs-out"
    assert resolve_output_dir(str(tmp_path), str(abs_path)) == str(abs_path)


def test_detect_build_path_finds_app_main():
    found = detect_build_path(str(ROOT))
    assert found
    assert (Path(found) / "app_main.py").is_file()


def test_path_status_build_and_output(tmp_path):
    (tmp_path / "app_main.py").write_text("# watt\n", encoding="utf-8")
    ok = path_status("build", str(tmp_path), str(tmp_path))
    assert ok["ok"] is True
    missing = path_status("build", str(tmp_path / "nope"), str(tmp_path))
    assert missing["ok"] is False
    auto_out = path_status("output", "", str(tmp_path))
    assert auto_out["kind"] == "auto"
    missing_out = path_status("output", "not-there-yet", str(tmp_path))
    assert missing_out["kind"] == "missing"
    assert missing_out["ok"] is True


def test_find_inno_setup_path_honors_custom_file(tmp_path):
    fake = tmp_path / "iscc.exe"
    fake.write_bytes(b"")
    assert find_inno_setup_path(str(fake)) == str(fake)
    assert find_inno_setup_path(str(tmp_path / "missing.exe")) != str(tmp_path / "missing.exe")


def test_cli_help_exits_zero():
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(ROOT / "build_tool.py"), "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True, encoding="utf-8",
    )
    assert result.returncode == 0
    assert "--cli" in result.stdout
    assert "portable" in result.stdout


def test_build_ui_static_files_exist():
    static = ROOT / "build_ui" / "static"
    assert (static / "index.html").is_file()
    assert (static / "build.css").is_file()
    assert (static / "build.js").is_file()
    html = (static / "index.html").read_text(encoding="utf-8")
    assert "/webui/static/watt.css" in html
    assert "mode-portable" in html
    assert "log-progress" in html


def test_gui_legacy_generated_version_does_not_downgrade_new_release(tmp_path):
    (tmp_path / "version.py").write_text('VERSION = "v0.5"\n', encoding="utf-8")
    config_file = tmp_path / "build_config.json"
    config_file.write_text('{"custom_version":"v4.0beta","output_path":"archives"}')
    config = build_tool.BuildConfig(str(tmp_path))
    assert config.get("output_path") == "archives"
    assert preview_output_file(str(tmp_path), config.config)["version"] == "v0.5"
    config_file.write_text('{"custom_version":"v0.5-rc.1"}')
    assert build_tool.BuildConfig(str(tmp_path)).get("custom_version") == "v0.5-rc.1"


def test_reject_unsafe_build_version_before_writing_source(tmp_path):
    config = build_tool.BuildConfig(str(tmp_path))
    config.config["custom_version"] = 'v5"\n'
    with pytest.raises(ValueError):
        build_tool.BuildCore(str(tmp_path), config, build_tool.BuildLogger())._update_version_file()
    assert not (tmp_path / "version.py").exists()


@pytest.fixture
def portable(tmp_path, monkeypatch):
    """Exercise the real builder without invoking pip or PyInstaller."""
    builder = build_tool
    monkeypatch.setitem(sys.modules, "build_tool", builder)
    from build_ui import api

    for folder, version in ((tmp_path, "v1.0"), (tmp_path / "other", "v2.0")):
        folder.mkdir(exist_ok=True)
        (folder / "app_main.py").touch()
        (folder / "WATT.spec").touch()
        (folder / "version.py").write_text(f'VERSION = "{version}"\n')

    def freeze(core, *args, **kwargs):
        Path("dist").mkdir(exist_ok=True)
        Path("dist/WATT.exe").write_bytes(Path("version.py").read_bytes())
        return True

    monkeypatch.setattr(builder, "__file__", str(tmp_path / "build_tool.py"))
    monkeypatch.setattr(api, "project_root", lambda: str(tmp_path))
    monkeypatch.setattr(builder.BuildCore, "_install_dependencies", lambda self: None)
    monkeypatch.setattr(builder.BuildCore, "_run_pyinstaller", freeze)
    monkeypatch.setattr(builder, "validate_bundle", lambda root: [])
    monkeypatch.setattr(builder, "resolve_app_icon", lambda root: "test.ico")
    return builder


@pytest.mark.parametrize("entry", ["cli", "gui"])
def test_selected_source_controls_version_output_and_local_report(portable, tmp_path, monkeypatch, entry):
    source = tmp_path / "other"
    output = source / "out/WATT_v2.0.exe"
    before = (source / "version.py").read_bytes()
    if entry == "cli":
        monkeypatch.chdir(source)
        monkeypatch.setattr(sys, "argv", ["build_tool.py", "--cli", "--build-path", ".",
                                         "--mode", "portable", "--output", "out", "--no-verify"])
        assert portable.main() == 0
    else:
        from build_ui.api import BuildApi
        ui = BuildApi()
        state = ui.save_config({"build_path": str(source), "output_path": "out",
                                "build_mode": "portable", "verify_build": False})
        ui._run_build()
        assert state["project_version"] == ui.get_state()["history"][0]["version"] == "v2.0"
        assert Path(state["preview"]["full_path"]) == output
        assert Path(state["output_path_status"]["path"]) == output.parent
        opened = []
        monkeypatch.setattr(portable.os, "startfile", opened.append, raising=False)
        assert ui.open_output()["ok"] and opened == [str(output.parent)]
    assert b'VERSION = "v2.0"' in output.read_bytes()
    assert (source / "version.py").read_bytes() == before
    assert not (tmp_path / "dist").exists()
    entry = portable.BuildHistory(str(tmp_path)).get_latest()
    assert entry["success"] and Path(entry["output_file"]) == output
    report, = (source / "release").glob("build_report_*.json")
    assert json.loads(report.read_text(encoding="utf-8"))["output_file"] == str(output)


def test_invalid_build_path_cannot_clean_other_projects(portable, tmp_path):
    source = tmp_path / "other"
    (source / "WATT.spec").unlink()
    for folder in (tmp_path, source):
        (folder / "build").mkdir()
    cfg = portable.BuildConfig(str(tmp_path))
    cfg.config.update(build_mode="portable", build_path=str(source), verify_build=False)
    ok, _, _ = portable.BuildCore(str(tmp_path), cfg, portable.BuildLogger()).build()
    assert not ok
    assert all((p / "build").is_dir() for p in (tmp_path, source))


def test_cli_defaults_ignore_saved_gui_paths(portable, tmp_path, monkeypatch):
    from build_ui.api import BuildApi

    other = tmp_path / "other"
    marker = other / "dist" / "keep.txt"
    marker.parent.mkdir()
    marker.write_text("other checkout")
    BuildApi().save_config({"build_path": str(other), "output_path": "gui-out"})
    settings = tmp_path / "build_config.json"
    saved = settings.read_bytes()
    monkeypatch.chdir(other)
    monkeypatch.setattr(sys, "argv", ["build_tool.py", "--cli", "--mode", "portable", "--no-verify"])
    assert portable.main() == 0
    assert marker.is_file()
    assert b"v1.0" in (tmp_path / "release/WATT_v1.0.exe").read_bytes()
    assert not list(tmp_path.rglob("gui-out"))
    assert settings.read_bytes() == saved


def test_missing_inno_does_not_generate_spec(portable, tmp_path, monkeypatch):
    (tmp_path / "WATT.spec").write_bytes((ROOT / "WATT.spec").read_bytes())
    monkeypatch.setattr(portable, "find_inno_setup_path", lambda path: None)
    monkeypatch.setattr(sys, "argv", ["build_tool.py", "--cli", "--mode", "installer"])
    assert portable.main() == 1
    assert not (tmp_path / "WATT_Installer.spec").exists()


@pytest.mark.parametrize("version,tool_id", [
    ("v1.0", "check_volume"), ("v0.9", "check_volume"), ("v1.0", "unexpected_tool"),
])
def test_portable_verifies_before_publish_and_only_prunes_owned_history(
    portable, tmp_path, monkeypatch, version, tool_id,
):
    tool = tmp_path / "tools/check_volume"
    tool.mkdir(parents=True)
    (tool / "__init__.py").touch()
    release = tmp_path / "release"
    release.mkdir()
    previous = release / "WATT_v1.0.exe"
    previous.write_bytes(b"working")
    unrelated = release / "WATT_teamtool.exe"
    unrelated.write_bytes(b"unrelated")
    retired = release / "WATT_v0.8.exe"
    retained = release / "WATT_v0.9.exe"
    history = portable.BuildHistory(str(tmp_path))
    for exe in (retired, retained):
        exe.write_bytes(b"old")
        history.add_record({"version": exe.stem[5:], "success": True, "output_file": str(exe)})
    checks = []

    def run(cmd, **kwargs):
        exe = Path(cmd[0])
        assert exe.parent.parent == release and b"v1.0" in exe.read_bytes()
        assert previous.read_bytes() == b"working"
        checks.append(cmd[1:])
        payload = version if cmd[1:] == ["--version"] else json.dumps({
            "ok": True, "tools": [{"source": "builtin", "tool_id": tool_id}],
        })
        return subprocess.CompletedProcess(cmd, 0, payload.encode())

    monkeypatch.setattr(subprocess, "run", run)
    cfg = portable.BuildConfig(str(tmp_path))
    cfg.config.update(build_mode="portable", keep_history=1, verify_build=True)
    ok, _, _ = portable.BuildCore(str(tmp_path), cfg, portable.BuildLogger()).build()
    assert checks == ([["--version"], ["tools", "list"]] if version == "v1.0" else [["--version"]])
    assert ok == (version == "v1.0" and tool_id == "check_volume")
    if ok:
        assert b"v1.0" in previous.read_bytes()
    else:
        assert previous.read_bytes() == b"working"
    assert unrelated.read_bytes() == b"unrelated"
    assert retained.read_bytes() == b"old"
    assert retired.exists() == (not ok)


def test_rebuilding_a_release_keeps_the_previous_distinct_version(portable, tmp_path):
    cfg = portable.BuildConfig(str(tmp_path))
    cfg.config.update(build_mode="portable", keep_history=1, verify_build=False)
    for version in ("nightly", "v1.0", "v1.0", "v2.0", "v2.0"):
        cfg.config["custom_version"] = version
        assert portable.BuildCore(str(tmp_path), cfg, portable.BuildLogger()).build()[0]
    assert {p.name for p in (tmp_path / "release").glob("*.exe")} == {"WATT_v1.0.exe", "WATT_v2.0.exe"}


def test_clean_build_preserves_published_outputs_inside_dist(portable, tmp_path, monkeypatch):
    def fail_verification(*args):
        raise ValueError("broken build")

    monkeypatch.setattr(portable, "run_cli", fail_verification)
    previous = tmp_path / "dist/WATT_v1.0.exe"
    previous.parent.mkdir()
    previous.write_bytes(b"working")
    cfg = portable.BuildConfig(str(tmp_path))
    cfg.config.update(build_mode="portable", output_path="dist")
    ok, _, _ = portable.BuildCore(str(tmp_path), cfg, portable.BuildLogger()).build()
    assert not ok
    assert previous.read_bytes() == b"working"


def test_inno_picker_supplies_valid_webview_filters(portable, tmp_path):
    from build_ui.api import BuildApi
    parse_filter = pytest.importorskip("webview.util").parse_file_type
    picked = str(tmp_path / "ISCC.exe")

    def choose(flag, *, file_types):
        assert [parse_filter(f)[1] for f in file_types] == ["*.exe", "*.*"]
        return [picked]

    ui = BuildApi()
    ui._window = SimpleNamespace(create_file_dialog=choose)
    assert ui.pick_inno_exe() == picked
    assert portable.BuildConfig(str(tmp_path)).get("inno_setup_path") == picked


def test_invalid_build_settings_and_history_safely_fall_back(tmp_path):
    (tmp_path / build_tool.CONFIG_FILE).write_text("[]", encoding="utf-8")
    (tmp_path / build_tool.HISTORY_FILE).write_text("[42]", encoding="utf-8")
    assert isinstance(build_tool.BuildConfig(str(tmp_path)).config, dict)
    assert build_tool.BuildHistory(str(tmp_path)).history == []
