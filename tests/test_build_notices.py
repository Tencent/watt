"""License inventory must describe the frozen binaries, without build machine details."""
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build_notices as notices


def wheel(site, name="example", version="1.0", *, extra=None, license_text="example terms"):
    """Construct just enough of a wheel for importlib.metadata, including RECORD."""
    info = f"{name}-{version}.dist-info"
    files = {
        f"{info}/METADATA": f"Name: {name}\nVersion: {version}\nSummary: do-not-copy\n",
        f"{info}/direct_url.json": "do-not-copy",
        f"{name}/__init__.py": "",
        **(extra or {}),
    }
    if license_text is not None:
        files[f"{info}/licenses/LICENSE"] = license_text
    files[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in files)
    for filename, text in files.items():
        path = site / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return site / name / "__init__.py"


def test_offline_manifest_includes_only_frozen_inputs_and_runtime_hooks(tmp_path, monkeypatch):
    site = tmp_path / "Lib/site-packages"
    example = wheel(site, extra={"example-1.0.dist-info/licenses/nested/COPYING": "nested terms"})
    hook = wheel(site, "runtime_hook", license_text="hook terms")
    wheel(site, "unused", license_text="do-not-copy")
    monkeypatch.setattr(notices, "_runtime_texts", lambda payload: {"license": "runtime terms"})
    toc = SimpleNamespace(pure=[("example", str(example), "PYMODULE")],
                          scripts=[("hook", str(hook), "PYSOURCE")], binaries=[], datas=[])
    name, path, kind = notices.license_entry(tmp_path, toc, [("example", "")])
    text = Path(path).read_text(encoding="utf-8")
    assert (name, kind) == (notices.LICENSE_BUNDLE, "DATA")
    assert text.startswith(notices.HEADER) and text.rstrip().endswith(notices.FOOTER)
    assert "- example 1.0" in text and "- runtime_hook 1.0" in text
    assert "nested terms" in text and "hook terms" in text and "example terms" in text
    assert "do-not-copy" not in text and str(tmp_path) not in text
    with pytest.raises(ValueError, match="unused"):
        notices.license_entry(tmp_path, toc, [("unused", "")])


@pytest.mark.parametrize("content", [None, "", "  ", "\x00"])
def test_no_silent_missing_package_license(tmp_path, content):
    site = tmp_path / "site-packages"
    module = wheel(site, license_text=content, extra={
        "example-1.0.dist-info/licenses/third_party/NOTICE": "nested credits"})
    with pytest.raises(ValueError, match="license"):
        notices._wheel_texts(*notices._distributions([module])["example"])


def test_proxy_tools_fallback_is_limited_to_reviewed_version(tmp_path):
    for version in ("0.1.0", "0.2.0"):
        site = tmp_path / version / "site-packages"
        module = wheel(site, "proxy_tools", version, license_text=None)
        owner = notices._distributions([module])["proxy-tools"]
        if version == "0.1.0":
            text = "\n".join(notices._wheel_texts(*owner).values())
            assert "Armin Ronacher" in text and "Jonathan Tushman" in text
        else:
            with pytest.raises(ValueError, match="proxy_tools"):
                notices._wheel_texts(*owner)


def test_flatbuffers_supplement_matches_the_reviewed_wheel_only(tmp_path):
    site = tmp_path / "site-packages"
    module = wheel(site, "flatbuffers", "25.12.19", license_text=None)
    owner = notices._distributions([module])["flatbuffers"]
    text = "\n".join(notices._wheel_texts(*owner).values())
    assert "Google Inc." in text and "Apache License" in text
    other = wheel(tmp_path / "other/site-packages", "flatbuffers", "26.0", license_text=None)
    with pytest.raises(ValueError, match="flatbuffers"):
        notices._wheel_texts(*notices._distributions([other])["flatbuffers"])


def test_soundfile_requires_both_wrapper_and_native_licenses(tmp_path):
    site = tmp_path / "site-packages"
    module = wheel(site, "soundfile")
    with pytest.raises(ValueError, match="LGPL"):
        notices._wheel_texts(*notices._distributions([module])["soundfile"])
    module = wheel(site, "soundfile", extra={"_soundfile_data/COPYING": "LGPL"})
    texts = notices._wheel_texts(*notices._distributions([module])["soundfile"])
    assert "LGPL" in texts.values() and "example terms" in texts.values()
    assert "libmp3lame" in "\n".join(texts.values())


def test_unrecorded_generated_code_cannot_enter_the_build(tmp_path):
    site = tmp_path / "site-packages"
    module = wheel(site, "comtypes")
    marker = site / "comtypes/gen/__init__.py"
    marker.parent.mkdir()
    marker.write_text("# comtypes.gen package, directory for generated files.\n", encoding="utf-8")
    assert "comtypes" in notices._distributions([module, marker])
    marker.write_text("import local_module\n", encoding="utf-8")
    with pytest.raises(ValueError, match="No package metadata"):
        notices._distributions([module, marker])


def test_reviewed_native_notices_cannot_be_reused_for_a_different_dll(monkeypatch, tmp_path):
    dll = tmp_path / "demo.dll"
    dll.write_bytes(b"new version")
    monkeypatch.setattr(notices, "_REVIEWED", {dll.name: hashlib.sha256(b"old").hexdigest()})
    with pytest.raises(ValueError, match="demo.dll"):
        notices._runtime_texts({dll.name: dll})


def test_checked_in_attribution_for_icons_and_recycle_bin():
    public = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for filename, terms in {
        "Lucide-Feather.txt": ("Lucide Contributors", "Cole Bemis", "MIT", "ISC"),
        "Send2Trash.txt": ("Virgil Dupras", "Redistribution and use"),
        "WebView2.txt": ("1.0.3856.49", "Microsoft Corporation", "NOTICES AND INFORMATION"),
    }.items():
        text = (notices.SUPPLEMENTS / filename).read_text(encoding="utf-8")
        assert all(term in text for term in terms)
    assert "Send2Trash" in public and "BSD-3-Clause" in public and "libsndfile" in public
