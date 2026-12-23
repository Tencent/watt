from pathlib import Path
from unittest.mock import patch

from watt.version import BUILD_TIME, VERSION
from watt.webui.api import ShellApi

ROOT = Path(__file__).resolve().parents[1]


def test_bootstrap_includes_build_time():
    data = ShellApi().get_bootstrap("zh")
    assert data["version"] == VERSION
    assert data["build_time"] == BUILD_TIME
    assert "Apache-2.0" in data["i18n"]["about_license_brief"]
    assert data["i18n"]["about_description"]
    assert not any(key.startswith("about_btn_") for key in data["i18n"])
    assert "about_native_bnk" not in data["i18n"]
    assert "SoundBank" in data["i18n"]["about_ack_wwiser"]
    assert "about_deps_note" not in data["i18n"]
    assert "第三方库" in data["i18n"]["about_deps_intro"]
    assert data["i18n"]["about_dep_python"]
    assert data["i18n"]["about_dep_pywebview"]
    assert data["i18n"]["about_dep_pythonnet"]
    assert data["i18n"]["about_dep_send2trash"]
    assert data["i18n"]["about_dep_pyinstaller"]
    assert "Contributer" not in data["i18n"]["about_contributors"]
    meta = ShellApi().get_about_meta()
    assert meta["build_time"] == BUILD_TIME
    assert meta["buildTime"] == BUILD_TIME


def test_about_separates_dependencies_from_acknowledgments():
    html = (ROOT / "webui" / "static" / "index.html").read_text(encoding="utf-8")
    dep_marker = html.index('data-i18n="about_opensource"')
    ack_marker = html.index('data-i18n="about_acknowledgements"')
    deps = html[dep_marker:ack_marker]
    credits = html[ack_marker:html.index("</details>", ack_marker)]
    assert "wwiser" not in deps
    assert 'data-i18n="about_ack_wwiser"' in credits
    api = ShellApi()
    translations = [api.get_bootstrap(language)["i18n"] for language in ("zh", "en")]
    for name in ("python", "pywebview", "pythonnet", "waapi", "soundfile", "numpy", "send2trash", "pyinstaller"):
        key = f"about_dep_{name}"
        assert f'data-i18n="{key}"' in deps
        assert all(strings[key] for strings in translations)


def test_open_url_rejects_unlisted_exact_targets():
    api = ShellApi()
    urls = (
        "https://license.example.org/gpl",
        "https://git.example.org/watt",
        "https://chat.example.org/join?id=example",
        "https://download.example.org/watt",
    )
    with patch("watt.webui.api.webbrowser.open", return_value=True) as mock_open:
        for url in urls:
            assert api.open_url(url)["ok"] is False
    mock_open.assert_not_called()


def test_open_url_rejects_unknown():
    api = ShellApi()
    with patch("watt.webui.api.webbrowser.open") as mock_open:
        result = api.open_url("https://evil.example/steal")
    assert result["ok"] is False
    assert result["error"] == "url not allowed"
    mock_open.assert_not_called()


def test_open_url_rejects_non_https():
    api = ShellApi()
    with patch("watt.webui.api.webbrowser.open") as mock_open:
        result = api.open_url("javascript:alert(1)")
    assert result["ok"] is False
    mock_open.assert_not_called()
