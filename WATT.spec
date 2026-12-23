# -*- mode: python ; coding: utf-8 -*-
"""WATT portable onefile spec. Inputs live in build_bundle.py."""
import os
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.abspath('.'))

from build_notices import license_entry
from build_bundle import (
    PRODUCT_PIP_DEPS,
    collect_binaries,
    collect_datas,
    collect_excludes,
    collect_hiddenimports,
    keep_toc,
    package_source,
    resolve_app_icon,
)

datas = collect_datas()
binaries = collect_binaries()
excludes = collect_excludes()
icon = str(resolve_app_icon())

# PyInstaller searches the entry script's import root before pathex.
staging = TemporaryDirectory(prefix="watt-imports-")
package = package_source(staging.name)
a = Analysis(
    [str(package / 'app_main.py')],
    pathex=[str(package.parent), '.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=collect_hiddenimports(package),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
a.binaries = [entry for entry in a.binaries if keep_toc(entry)]
a.datas = [entry for entry in a.datas if keep_toc(entry)]
a.pure = [entry for entry in a.pure if keep_toc(entry)]
a.datas.append(license_entry(staging.name, a, PRODUCT_PIP_DEPS))
pyz = PYZ(a.pure)

# --- begin exe ---
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='WATT',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon,
)
# --- end exe ---
staging.cleanup()
