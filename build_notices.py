"""Collect license texts for the Windows payload, offline, after PyInstaller filtering."""
from __future__ import annotations

import hashlib
from importlib import metadata
from pathlib import Path
import re
import sys

LICENSE_BUNDLE = "THIRD_PARTY_LICENSES.txt"
HEADER = "WATT third-party licenses"
FOOTER = "End of WATT third-party licenses"
SUPPLEMENTS = Path(__file__).resolve().parent / "third_party"

# Supplemental terms are tied to these binaries, not just their Python wrappers.
# Review upstream notices before accepting a new native payload.
_REVIEWED = {
    "_soundfile_data/libsndfile_x64.dll":
        "22518c16f9d13eda5ae5adf999c4740d7d16cc2d6b178b36dd4ac2f759a38559",
    "webview/lib/Microsoft.Web.WebView2.Core.dll":
        "8219a3135436c147f8eb02fb831e99596103eebc18b6d7b794ca93f4c67018a2",
    "webview/lib/Microsoft.Web.WebView2.WinForms.dll":
        "c48f8d729dc531288d2c53a6241effe7922ed1b947850b2442008a945c098c48",
    "webview/lib/runtimes/win-x64/native/WebView2Loader.dll":
        "eb5335edeaa6f2122c044e82aab2351dc8c9b4e0fe5e578c71922fb61be285e7",
    "webview/lib/runtimes/win-x86/native/WebView2Loader.dll":
        "04814b2c59314c6452d61b821a4a3a5c5f8e8577b55b985f6a7a4b59f8907ec5",
    "webview/lib/runtimes/win-arm64/native/WebView2Loader.dll":
        "0937030efc718f3da77c5e0978fb5046e381d0bb7b01acaad31a535a1b588a33",
}


def _name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _text(path: Path) -> str:
    value = path.read_text(encoding="utf-8-sig").strip()
    if not value or "\x00" in value:
        raise ValueError(f"Invalid license text: {path.name}")
    return value


def _distributions(sources):
    """Resolve exact wheel owners. Never list unrelated packages or dump METADATA."""
    by_site = {}
    for path in sources:
        for parent in path.parents:
            if parent.name.lower() in {"site-packages", "dist-packages"}:
                by_site.setdefault(parent, set()).add(path.relative_to(parent))
                break
    owners = {}
    for site, wanted in by_site.items():
        unmatched = wanted.copy()
        for dist in metadata.distributions(path=[str(site)]):
            files = dist.files or ()
            hits = wanted.intersection(Path(f) for f in files)
            if not hits:
                continue
            name = _name(dist.name)
            if name in owners or not hits.issubset(unmatched):
                raise ValueError(f"Ambiguous package ownership: {dist.name}")
            unmatched.difference_update(hits)
            owners[name] = (dist, files)
        # comtypes.client generates this marker on import. Do not accept other
        # unrecorded modules from a developer's generated type library cache.
        marker = Path("comtypes/gen/__init__.py")
        if marker in unmatched and Path("comtypes/__init__.py") in wanted:
            if _text(site / marker) == "# comtypes.gen package, directory for generated files.":
                unmatched.remove(marker)
        if unmatched:
            raise ValueError(f"No package metadata for frozen file: {min(unmatched)}")
    return owners


def _wheel_texts(dist, files):
    """Include all nested wheel licenses, including NumPy's native dependencies."""
    name = _name(dist.name)
    texts = {}
    primary = False
    for item in sorted(files):
        if ".." in item.parts or item.is_absolute():
            continue
        rel = item.as_posix()
        info = item.parts[0].endswith(".dist-info")
        legal_file = re.match(r"^(license|licence|copying|notice|copyright|authors)(\.|$)", item.name, re.I)
        if info and ("/licenses/" in rel or legal_file):
            if len(item.parts) <= 3 and re.match(r"^(license|licence|copying)(\.|$)", item.name, re.I):
                primary = True
        elif name == "pywin32" and rel == "win32/license.txt":
            primary = True
        elif name != "soundfile" or rel not in {"_soundfile_data/COPYING", "licensing/license_notes.md"}:
            continue
        texts[rel] = _text(Path(dist.locate_file(item)))
    if name == "proxy-tools" and dist.version == "0.1.0":
        texts["upstream LICENSE.txt (BSD)"] = _text(SUPPLEMENTS / "proxy_tools.txt")
        primary = True
    if not primary and name == "flatbuffers" and dist.version == "25.12.19":
        texts["upstream LICENSE (Apache-2.0)"] = _text(SUPPLEMENTS / "FlatBuffers.txt")
        primary = True
    if name == "soundfile":
        if "_soundfile_data/COPYING" not in texts:
            raise ValueError("Missing libsndfile LGPL text")
        if "licensing/license_notes.md" not in texts:
            texts["codec credits for the same libsndfile DLL"] = _text(SUPPLEMENTS / "soundfile-codecs.md")
    if not primary:
        raise ValueError(f"Missing license for {dist.name} {dist.version}")
    return texts


def _runtime_texts(payload: dict[str, Path]):
    for path, sha256 in _REVIEWED.items():
        if path not in payload and ("/win-arm64/" in path or "/win-x86/" in path):
            continue  # Optional loaders in the x64 build.
        if path not in payload or hashlib.sha256(payload[path].read_bytes()).hexdigest() != sha256:
            raise ValueError(f"Missing or changed binary. Review third-party notices for {path}")
    base = Path(sys.base_prefix)
    texts = {"CPython LICENSE.txt": _text(base / "LICENSE.txt")}
    supplements = ["Lucide-Feather.txt", "WebView2.txt", "webview-js.txt", "Xiph.txt", "LAME.txt"]
    if "libcrypto-3.dll" in payload:
        supplements.append("OpenSSL-authors.txt")
    if "zlib1.dll" in payload:
        supplements.append("zlib.txt")
    if "tcl86t.dll" in payload:
        tcl = base / "tcl/tcl8.6/license.terms"
        texts["Tcl license.terms"] = _text(tcl if tcl.is_file() else SUPPLEMENTS / "Tcl.txt")
    if "tk86t.dll" in payload:
        texts["Tk license.terms"] = _text(base / "tcl/tk8.6/license.terms")
    for filename in supplements:
        texts[filename] = _text(SUPPLEMENTS / filename)
    return texts


def license_entry(directory, analysis, required):
    """Build a single UTF-8 data entry shared by onefile and onedir specs."""
    payload = {name.replace("\\", "/"): Path(src)
               for name, src, _ in [*analysis.binaries, *analysis.datas] if src}
    sources = {Path(src) for _, src, _ in [*analysis.pure, *analysis.scripts] if src}
    owners = _distributions(sources.union(payload.values()))
    missing = {_name(name) for name, _ in required} - owners.keys()
    if missing:
        raise ValueError(f"Required packages missing from frozen build: {sorted(missing)}")

    sections = {f"CPython {sys.version.split()[0]} and bundled assets": _runtime_texts(payload)}
    for key in sorted(owners):
        dist, files = owners[key]
        sections[f"{dist.name} {dist.version}"] = _wheel_texts(dist, files)
    lines = [HEADER, "See THIRD_PARTY_NOTICES.md for component scope and source links.", "",
             *(f"- {label}" for label in sections)]
    for label, texts in sections.items():
        lines.extend(["", "=" * 72, label, "=" * 72])
        for origin, text in texts.items():
            lines.extend(["", f"--- {origin} ---", "", text])
    lines.extend(["", FOOTER])
    target = Path(directory) / LICENSE_BUNDLE
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return LICENSE_BUNDLE, str(target), "DATA"


def publish_notices(root: Path, source: Path, license_files):
    """Never publish an old payload with missing, stale or incomplete notices."""
    embedded = source / "_internal"
    bundle = (embedded / LICENSE_BUNDLE).read_bytes()
    content = bundle.decode("utf-8").splitlines()
    if len(content) < 3 or content[0] != HEADER or content[-1] != FOOTER:
        raise ValueError(f"Incomplete {LICENSE_BUNDLE}")
    for filename in license_files:
        data = (root / filename).read_bytes()
        if not data.strip() or data != (embedded / filename).read_bytes():
            raise ValueError(f"Missing or stale distribution notice: {filename}")
        (source / filename).write_bytes(data)
    (source / LICENSE_BUNDLE).write_bytes(bundle)
