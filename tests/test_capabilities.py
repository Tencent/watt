from watt.core.capabilities import (
    CAPABILITY_IDS,
    detect_tool_capabilities,
    list_platform_capabilities,
    python_symbols,
)
from watt.webui.api import ShellApi


EXPECTED_IDS = (
    "waapi.session",
    "bnk.semantic",
    "vcs.revision",
    "audio.wav",
    "export.table",
    "dialog.decision",
    "files.io",
    "ui.preview_table",
    "persist.named_store",
    "runtime.chrome",
    "i18n.packs",
    "events.panel",
    "cli.describe",
    "ui.apply_gate",
    "plugin.lifecycle",
)


def test_registry_ids_are_stable():
    assert CAPABILITY_IDS == EXPECTED_IDS


def test_list_platform_capabilities_has_i18n_and_entries():
    caps = list_platform_capabilities("zh")
    assert [c["id"] for c in caps] == list(EXPECTED_IDS)
    export = next(c for c in caps if c["id"] == "export.table")
    assert export["layer"] == "export"
    assert export["status"] == "available"
    assert export["name"]
    assert export["summary"]
    assert "show_csv_export_dialog" in export["python"]
    preview = next(c for c in caps if c["id"] == "ui.preview_table")
    assert preview["js"] == "renderPreviewTable"
    waapi = next(c for c in caps if c["id"] == "waapi.session")
    assert waapi["name"] == "WAAPI"
    assert "wwise.selection" not in [c["id"] for c in caps]
    bnk_cap = next(c for c in caps if c["id"] == "bnk.semantic")
    assert bnk_cap["python"] == "preview_bank"
    assert bnk_cap["name"]
    assert bnk_cap["summary"]
    assert "platform.catalog" not in [c["id"] for c in caps]
    hidden = {c["id"] for c in caps if c.get("show_tag") is False}
    assert hidden == {
        "waapi.session",
        "dialog.decision",
        "runtime.chrome",
        "i18n.packs",
        "events.panel",
        "ui.apply_gate",
    }
    tagged = {c["id"] for c in caps if c.get("show_tag") is not False}
    assert {"bnk.semantic", "vcs.revision", "cli.describe", "audio.wav"} <= tagged


def test_get_platform_capabilities_api():
    caps = ShellApi().get_platform_capabilities("en")
    assert [c["id"] for c in caps] == list(EXPECTED_IDS)
    assert any(c["id"] == "export.table" and c["name"] for c in caps)


def test_export_list_uses_table_and_cli():
    uses = detect_tool_capabilities("export_list")
    assert uses == sorted(uses)
    assert "export.table" in uses
    assert "cli.describe" in uses
    assert "runtime.chrome" in uses
    assert "plugin.lifecycle" not in uses


def test_property_copy_uses_store_preview_and_apply():
    uses = detect_tool_capabilities("property_copy")
    assert "persist.named_store" in uses
    assert "ui.preview_table" in uses
    assert "ui.apply_gate" in uses
    assert "cli.describe" in uses


def test_only_writable_online_panel_exposes_apply_button():
    for tool_id in ("smart_reference_copy", "platform_unrandomize"):
        uses = detect_tool_capabilities(tool_id)
        assert "ui.preview_table" in uses, tool_id
        assert ("ui.apply_gate" in uses) == (tool_id == "smart_reference_copy"), tool_id
        assert "cli.describe" in uses, tool_id


def test_file_drop_detect_uses_files_io_and_bnk_semantic():
    uses = detect_tool_capabilities("file_drop_detect")
    assert "files.io" in uses
    assert "bnk.semantic" in uses
    assert "cli.describe" in uses


def test_p4_asset_diff_uses_export_files_preview_bnk_semantic_and_vcs():
    uses = detect_tool_capabilities("p4_asset_diff")
    assert "export.table" in uses
    assert "files.io" in uses
    assert "ui.preview_table" in uses
    assert "bnk.semantic" in uses
    assert "vcs.revision" in uses
    assert "waapi.session" in uses
    assert "cli.describe" in uses


def test_check_volume_export_waapi_and_cli():
    uses = detect_tool_capabilities("check_volume")
    assert "export.table" in uses
    assert "waapi.session" in uses
    assert "cli.describe" in uses
    assert "runtime.chrome" in uses
    assert "wwise.selection" not in uses


def test_audio_analysis_tools_use_wav_utils():
    for tool_id in ("check_streaming", "check_mono", "check_loudness"):
        uses = detect_tool_capabilities(tool_id)
        assert "audio.wav" in uses, tool_id
        assert "waapi.session" in uses, tool_id
        assert "cli.describe" in uses, tool_id


def test_wav_detection_follows_only_imported_siblings_and_refreshes_cache(tmp_path):
    (tmp_path / "tool.py").write_text("from .reader import measure\n", encoding="utf-8")
    (tmp_path / "reader.py").write_text("from . import duration\nmeasure = duration.measure\n", encoding="utf-8")
    duration = tmp_path / "duration.py"
    duration.write_text("def measure(path):\n    return 0\n", encoding="utf-8")
    unused = tmp_path / "unused.py"
    unused.write_text(
        "from watt.core.audio_utils import get_wav_duration\n"
        "def measure(path):\n    return get_wav_duration(path)\n",
        encoding="utf-8",
    )
    assert "audio.wav" not in detect_tool_capabilities("demo", plugin_path=tmp_path)

    unused.replace(duration)
    assert "audio.wav" in detect_tool_capabilities("demo", plugin_path=tmp_path)


def test_cli_opt_in_tools_use_cli_describe():
    for tool_id in (
        "check_positioning",
        "check_empty_structures",
        "scan_unreferenced",
        "auto_group_sfx",
        "clean_redundant",
        "smart_review_suite",
        "check_bus",
        "find_bank",
        "add_note",
        "check_concurrency",
        "export_list",
        "property_copy",
    ):
        uses = detect_tool_capabilities(tool_id)
        assert "cli.describe" in uses, tool_id


def test_gui_only_tools_omit_cli_describe():
    assert "cli.describe" not in detect_tool_capabilities("sound_position_preview")


def test_detects_current_and_soon_to_land_python_symbols():
    names = python_symbols(
        "\n".join(
            [
                "class T:",
                "    def run(self):",
                "        self.show_csv_export_dialog()",
                "        self.show_xlsx_export_dialog()",
                "        self.show_table_export_dialog()",
                "        write_xlsx(path)",
                "        NamedStore(path)",
                "        SnapshotStore(path)",
                "        self.show_save_file_dialog()",
                "        read_text_file(p)",
                "        pick_open_paths()",
            ]
        )
    )
    for symbol in (
        "show_csv_export_dialog",
        "show_xlsx_export_dialog",
        "show_table_export_dialog",
        "write_xlsx",
        "NamedStore",
        "SnapshotStore",
        "show_save_file_dialog",
        "read_text_file",
        "pick_open_paths",
    ):
        assert symbol in names


def test_getattr_is_not_treated_as_a_call():
    names = python_symbols('getattr(self, "show_csv_export_dialog")()')
    assert "show_csv_export_dialog" not in names


def test_synthetic_plugin_detects_html_and_lifecycle(tmp_path):
    (tmp_path / "tool.py").write_text(
        "class Demo:\n"
        "    _cli_supported = True\n"
        "    def run(self):\n"
        "        NamedStore(self.path)\n"
        "        self.show_xlsx_export_dialog()\n",
        encoding="utf-8",
    )
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text(
        '<div id="drop-batch"></div>'
        '<table class="preview-table"></table>'
        '<button data-tool-action="apply">Apply</button>',
        encoding="utf-8",
    )
    (tmp_path / "i18n").mkdir()
    (tmp_path / "i18n" / "zh.json").write_text("{}", encoding="utf-8")
    uses = detect_tool_capabilities(
        "synthetic_cap_tool",
        plugin_path=tmp_path,
        source="user_plugin",
    )
    for cap_id in (
        "export.table",
        "persist.named_store",
        "files.io",
        "ui.preview_table",
        "ui.apply_gate",
        "cli.describe",
        "i18n.packs",
        "plugin.lifecycle",
        "runtime.chrome",
        "events.panel",
    ):
        assert cap_id in uses


def test_catalog_sends_uses_as_csv_for_webview():
    from watt.webui.catalog import list_categories

    tools = [tool for cat in list_categories("zh") for tool in cat["tools"]]
    export = next(tool for tool in tools if tool["id"] == "export_list")
    parts = [part for part in str(export["uses"]).split(",") if part]
    assert "export.table" in parts
    assert "cli.describe" in parts
    assert export["uses_csv"] == export["uses"]
