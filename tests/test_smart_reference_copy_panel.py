# -*- coding: utf-8 -*-
"""Stream D: smart_reference_copy Web panel contracts (reset + HTML + gating stub)."""

from pathlib import Path

from watt.tools.smart_reference_copy.tool import ScanPlan, SmartReferenceCopyTool
from watt.webui.page_adapter import WebReferenceCopyWidget


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "tools" / "smart_reference_copy" / "ui" / "index.html").read_text(encoding="utf-8")
SHELL = (ROOT / "webui" / "static" / "shell.js").read_text(encoding="utf-8")


def test_reset_keeps_last_plan():
    tool = SmartReferenceCopyTool()
    plan = ScanPlan(selection_category="actor")
    tool._last_plan = plan
    tool._last_rows = ["row"]
    tool._apply_pending = True

    tool.reset()

    assert tool._last_plan is plan
    assert tool._last_rows == []
    assert tool._execute_pending is True
    assert tool._apply_pending is False


def test_update_copy_button_state_is_noop():
    widget = WebReferenceCopyWidget({})
    assert widget._update_copy_button_state() is None
    widget._update_copy_button_state()
    assert widget.actor_parent_edit.text() == ""


def test_html_has_get_path_tables_full_info_and_disabled_apply():
    assert HTML.count('data-tool-action="get-path"') == 3
    assert 'data-target="actor"' in HTML
    assert 'data-target="event"' in HTML
    assert 'data-target="bank"' in HTML
    assert 'id="refcopy-objects"' in HTML
    assert 'id="refcopy-events"' in HTML
    assert 'id="refcopy-banks"' in HTML
    assert HTML.count('class="preview-table"') == 3
    assert 'data-tool-action="full-info"' in HTML
    assert 'data-tool-action="apply"' in HTML
    assert "disabled" in HTML
    assert 'id="refcopy-apply"' in HTML


def test_shell_uses_tool_root_prefixes_and_get_connection():
    assert '\\Actor-Mixer Hierarchy' in SHELL
    assert '\\Events' in SHELL
    assert '\\SoundBanks' in SHELL
    assert 'apiCall("get_connection")' in SHELL
    assert "state.referenceScanned = true" in SHELL
    assert 'type: "result"' in SHELL
    assert "showReferenceCopyFullInfo" in SHELL
    assert "function renderReferenceCopyTables" in SHELL
    assert "function fillParentPathFromSelection" in SHELL
    assert "function filterPositioningOptions" in SHELL
