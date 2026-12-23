# -*- coding: utf-8 -*-
"""Stream E: platform preview/gating + positioning option year filter."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POS_HTML = (ROOT / "tools" / "check_positioning" / "ui" / "index.html").read_text(encoding="utf-8")
PLAT_HTML = (ROOT / "tools" / "platform_unrandomize" / "ui" / "index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "webui" / "static" / "shell.js").read_text(encoding="utf-8")

OPTION_RE = re.compile(
    r'<option\s+value="(?P<value>[^"]+)"(?P<attrs>[^>]*)>',
    re.I,
)


def _attr(attrs: str, name: str):
    m = re.search(rf'{re.escape(name)}="([^"]*)"', attrs)
    return m.group(1) if m else None


def _pos_options():
    block = POS_HTML.split('data-param="pos"', 1)[1]
    block = block.split("</select>", 1)[0]
    return [
        {
            "value": m.group("value"),
            "min": _attr(m.group("attrs"), "data-wwise-min"),
            "max": _attr(m.group("attrs"), "data-wwise-max"),
        }
        for m in OPTION_RE.finditer(block)
    ]


def _visible(opt, year: int) -> bool:
    if opt["min"] and year < int(opt["min"]):
        return False
    if opt["max"] and year > int(opt["max"]):
        return False
    return True


def test_positioning_option_year_attributes():
    by_value = {o["value"]: o for o in _pos_options()}
    assert set(by_value) == {"2d", "3d", "3d_position", "3d_orientation", "3d_any"}
    assert by_value["2d"]["min"] is None and by_value["2d"]["max"] is None
    assert by_value["3d"]["min"] == "2017" and by_value["3d"]["max"] == "2017"
    for key in ("3d_position", "3d_orientation", "3d_any"):
        assert by_value[key]["min"] == "2018"
        assert by_value[key]["max"] is None


def test_positioning_2017_and_disconnected_show_2d_3d_only():
    values = {o["value"] for o in _pos_options() if _visible(o, 2017)}
    assert values == {"2d", "3d"}


def test_positioning_2018_plus_hides_legacy_3d():
    for year in (2018, 2019, 2021, 2022, 2023, 2024):
        values = {o["value"] for o in _pos_options() if _visible(o, year)}
        assert values == {"2d", "3d_position", "3d_orientation", "3d_any"}


def test_online_platform_panel_is_read_only_and_offers_wwu_preview():
    assert 'data-tool-action="apply"' not in PLAT_HTML
    assert 'data-tool-action="scan"' in PLAT_HTML
    assert 'data-wwu-list="platforms"' in PLAT_HTML
    assert 'data-i18n="platform_unrandomize_online_hint"' in PLAT_HTML


def test_shell_platform_list_defaults_unchecked():
    fn = SHELL.split("function renderPlatformList", 1)[1].split("function renderPlatformPlans", 1)[0]
    assert "data-platform=" in fn
    assert " checked>" not in fn
    assert " checked " not in fn


def test_shell_platform_plans_renders_preview_table():
    fn = SHELL.split("function renderPlatformPlans", 1)[1].split("function renderReferenceCopyTables", 1)[0]
    assert 'class="preview-table"' in fn
    assert "container_name" in fn
    assert "container_path" in fn
    assert "disable_count" in fn
    assert "platform_unrandomize_preview_col_kept" in fn


def test_shell_filter_positioning_uses_version_year_and_2017_when_disconnected():
    fn = SHELL.split("function filterPositioningOptions", 1)[1].split("function applyTheme", 1)[0]
    assert "versionYear(state.wwiseVersion)" in fn
    assert '"2017"' in fn
    assert "data-wwise-min" in fn
    assert "data-wwise-max" in fn
    assert "state.connected" in fn
