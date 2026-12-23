from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The checkout shim must win over a sibling directory named watt.
if sys.path[0] != str(ROOT):
    sys.path.insert(0, str(ROOT))

from build_bundle import (
    BUILD_PIP_DEPS,
    PRODUCT_PIP_DEPS,
    collect_project_datas,
    discover_tool_modules,
    render_installer_spec,
    resolve_app_icon,
    validate_bundle,
)
from watt.core.app_paths import get_legacy_package_file


def test_product_deps_do_not_require_qt():
    names = {pip_name.lower() for pip_name, _display in PRODUCT_PIP_DEPS}
    assert "pyside6" not in names
    assert "pyinstaller" not in names
    assert "pyinstaller" in {pip_name.lower() for pip_name, _display in BUILD_PIP_DEPS}
    assert "pywebview" in names
    assert "pythonnet" in names
    assert {"send2trash", "psutil", "comtypes"} <= names


def test_every_direct_third_party_import_is_declared():
    declared = {
        name.lower().replace("-", "_")
        for deps in (PRODUCT_PIP_DEPS, BUILD_PIP_DEPS)
        for name, _display in deps
    }
    module_to_distribution = {
        "waapi": "waapi-client",
        "webview": "pywebview",
    }
    stdlib = set(sys.stdlib_module_names)
    local_roots = {
        "watt", "app_main", "build_bundle", "build_tool", "build_distribution", "build_notices", "config", "version",
        "utils", "core", "tools", "webui", "agent", "i18n", "scripts", "build_ui",
    }
    source_files = list(ROOT.glob("*.py"))
    for package in ("agent", "build_ui", "core", "i18n", "scripts", "tools", "utils", "webui"):
        source_files.extend((ROOT / package).rglob("*.py"))
    local_roots.update(p.stem for p in (ROOT / "scripts").glob("*.py"))
    missing = set()

    for path in source_files:
        rel = path.relative_to(ROOT)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module.split(".")[0]]
            else:
                continue
            for module in modules:
                if module in stdlib or module in local_roots:
                    continue
                distribution = module_to_distribution.get(module, module)
                if distribution.lower().replace("-", "_") not in declared:
                    missing.add(f"{module} imported by {rel.as_posix()}")

    assert not missing


def test_runtime_launcher_does_not_auto_install_dependencies(monkeypatch, capsys):
    from watt.webui.app import main

    monkeypatch.setitem(sys.modules, "webview", None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected installer"))
    assert main() == 1
    assert "pip install -r requirements.txt" in capsys.readouterr().out


@pytest.mark.parametrize(("filename", "inventory"), [
    ("requirements.txt", PRODUCT_PIP_DEPS),
    ("requirements-build.txt", BUILD_PIP_DEPS),
])
def test_direct_requirements_are_pinned(filename, inventory):
    pinned = []
    for line in (ROOT / filename).read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        spec = line.partition(";")[0].strip()
        match = re.fullmatch(r"([\w.-]+)==(\d+[\w.+-]*)", spec)
        assert match, line
        pinned.append(match[1].lower())
    assert sorted(pinned) == sorted(name.lower() for name, _ in inventory)


def test_unused_desktop_dependency_is_not_collected():
    names = {pip_name.lower() for pip_name, _display in PRODUCT_PIP_DEPS}
    source = (ROOT / "build_bundle.py").read_text(encoding="utf-8")
    assert "darkdetect" not in names
    assert '"darkdetect"' not in source


def test_validate_bundle_passes_for_this_repo():
    assert validate_bundle(ROOT) == []


def test_portable_datas_exclude_build_ui():
    from build_bundle import DATA_TREES

    assert "build_ui" not in DATA_TREES
    datas = collect_project_datas(ROOT)
    rels = {os.path.relpath(src, ROOT).replace("\\", "/") for src, _dest in datas}
    assert not any(rel == "build_ui" or rel.startswith("build_ui/") for rel in rels)


def test_onefile_guide_resolves_from_extracted_bundle(tmp_path, monkeypatch):
    from watt.agent.cli import load_compact_guide

    bundle = tmp_path / "_MEI"
    guide = ROOT / "docs/WATT_SKILL_COMPACT.md"
    for src, dest in collect_project_datas(ROOT):
        if Path(src) == guide:
            (bundle / dest).mkdir(parents=True)
            (bundle / dest / guide.name).write_bytes(guide.read_bytes())
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "WATT.exe"))
    text, path = load_compact_guide()
    assert path and Path(path).is_relative_to(bundle)
    assert text == guide.read_text(encoding="utf-8")


def test_portable_datas_include_webview_tools_and_exclude_vendor():
    datas = collect_project_datas(ROOT)
    rels = {os.path.relpath(src, ROOT).replace("\\", "/") for src, _dest in datas}
    assert not any(rel.startswith("vendor/") for rel in rels)
    assert "THIRD_PARTY_NOTICES.md" in rels
    assert "webui/static/index.html" in rels
    assert {"LICENSE", "NOTICE", "docs/WATT_SKILL_COMPACT.md"} <= rels
    assert "webui/static/watt.css" in rels
    assert "webui/static/shell.js" in rels
    assert "webui/i18n/zh.json" in rels
    assert "i18n/zh/common.json" in rels
    tools = discover_tool_modules(ROOT)
    assert "p4_asset_diff" in tools
    assert len(tools) >= 21
    for name in tools:
        assert f"tools/{name}/tool.py" in rels
        assert f"tools/{name}/ui/index.html" in rels


def test_hiddenimports_include_agent_and_native_bank_runtime():
    from build_bundle import collect_excludes, collect_hiddenimports

    hidden = collect_hiddenimports(ROOT)
    assert "watt.core.bnk_unpack.engine" in hidden
    assert "watt.tools.p4_asset_diff.tool" in hidden
    assert "tkinter" in hidden and "tkinter" not in collect_excludes()
    assert not (ROOT / "vendor").exists()
    assert "watt.agent" in hidden or any(item.startswith("watt.agent.") for item in hidden)
    assert any(item == "watt.agent.cli" or item.endswith("watt.agent.cli") for item in hidden)
    assert "watt.agent" not in collect_excludes()
    assert not any(item == "build_ui" or item.startswith("build_ui.") for item in hidden)


def test_spec_is_onefile_and_delegates_to_bundle():
    spec = (ROOT / "WATT.spec").read_text(encoding="utf-8")
    assert "from build_bundle import" in spec
    assert "collect_hiddenimports" in spec
    assert "a.datas.append(license_entry(" in spec
    assert "a.binaries, a.datas" in spec
    assert "COLLECT(" not in spec
    assert "# --- begin exe ---" in spec
    assert "# --- end exe ---" in spec
    assert "PySide6" not in spec or "collect_excludes" in spec


def test_spec_uses_selected_package_even_beside_another_checkout(tmp_path, monkeypatch):
    from importlib.machinery import PathFinder
    import runpy
    from types import SimpleNamespace
    from PyInstaller.building.build_main import get_path_to_toplevel_modules
    import build_bundle

    source = tmp_path / "feature"
    for folder in (source, tmp_path / "watt"):
        (folder / "core").mkdir(parents=True)
        (folder / "__init__.py").touch()
        (folder / "app_main.py").touch()
        (folder / "core/version.py").write_text(folder.name)
    monkeypatch.chdir(source)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(build_bundle, "PROJECT_ROOT", source)
    monkeypatch.setattr("build_notices.license_entry", lambda *args: ("licenses", "test", "DATA"))
    monkeypatch.setattr(build_bundle, "collect_datas", list)
    monkeypatch.setattr(build_bundle, "collect_binaries", list)
    monkeypatch.setattr(build_bundle, "resolve_app_icon", lambda: "icon.ico")
    monkeypatch.setattr(build_bundle, "collect_hiddenimports", build_bundle.ensure_import_path)

    def analyze(scripts, *, pathex, **kwargs):
        # PyInstaller prepends the entry script's import root to pathex.
        script_root = get_path_to_toplevel_modules(scripts[0])
        for paths in (sys.path, [script_root, *pathex]):
            package = PathFinder.find_spec("watt", paths)
            assert (Path(package.origin).parent / "core/version.py").read_text() == "feature"
        return SimpleNamespace(binaries=[], datas=[], pure=[], scripts=scripts)

    def build_exe(pyz, scripts, *args, **kwargs):
        assert Path(scripts[0]).is_file()

    runpy.run_path(str(ROOT / "WATT.spec"), init_globals={
        "Analysis": analyze, "PYZ": lambda code: code, "EXE": build_exe,
    })


def test_installer_spec_keeps_analysis_and_switches_to_onedir():
    portable = (ROOT / "WATT.spec").read_text(encoding="utf-8")
    installer = render_installer_spec(portable)
    assert "from build_bundle import" in installer
    assert "coll = COLLECT(" in installer
    assert "a.binaries, a.datas, []" not in installer
    assert installer.count("# --- begin exe ---") == 1


def test_app_icon_resolves():
    icon = resolve_app_icon(ROOT)
    assert icon.is_file()
    assert icon.suffix.lower() == ".ico"
    assert icon.name == "WATTv3.ico"


def test_legacy_package_files_use_app_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("watt.core.app_paths.get_app_dir", lambda: tmp_path)
    path = get_legacy_package_file("tools", "display_state.json")
    assert path == tmp_path / "tools" / "display_state.json"


def test_failed_webview_hook_aborts_incomplete_package(monkeypatch):
    import pytest
    import build_bundle

    hooks = pytest.importorskip("PyInstaller.utils.hooks")

    def fail_loader(package):
        if package == "clr_loader":
            raise OSError("runtime collector failed")
        return []

    monkeypatch.setattr(hooks, "collect_data_files", fail_loader)
    monkeypatch.setattr(hooks, "collect_dynamic_libs", fail_loader)
    monkeypatch.setattr(build_bundle, "collect_project_datas", lambda _root: [])
    for collect in (build_bundle.collect_datas, build_bundle.collect_binaries):
        with pytest.raises(OSError, match="runtime collector failed"):
            collect()
