# Maintaining third-party notices

[The distribution notice](../THIRD_PARTY_NOTICES.md) describes component scope. Keep binary-specific terms with the binary that was reviewed. These supplemental files are text only. Line endings, whitespace, headings and section separators have been normalized.

| File | Origin |
| --- | --- |
| `Lucide-Feather.txt` | `package/LICENSE` from [lucide-static 0.468.0](https://registry.npmjs.org/lucide-static/0.468.0) and [Feather v4.29.2](https://github.com/feathericons/feather/blob/v4.29.2/LICENSE). |
| `Send2Trash.txt` | `licenses/LICENSE` in the [Send2Trash 2.2.0 wheel](https://pypi.org/project/Send2Trash/2.2.0/). The build uses the installed wheel's own text. |
| `FlatBuffers.txt` | Optional [FlatBuffers 25.12.19](https://github.com/google/flatbuffers/blob/v25.12.19/LICENSE). The copyright line is from the module header. Used when that wheel is frozen without a license file. |
| `proxy_tools.txt` | [BSD terms in the upstream repository](https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt). Version 0.1.0 refers to BSD in its source header but omits the license file. |
| `WebView2.txt` | LICENSE.txt and NOTICE.txt from [Microsoft.Web.WebView2 1.0.3856.49](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49). The two .NET Framework assemblies and three native loaders matched the NuGet package by SHA-256. |
| `webview-js.txt` | MIT notices from `webview/js/lib/dom_json.js` and `polyfill.js` in [pywebview 6.2.1](https://pypi.org/project/pywebview/6.2.1/), with the shared [MIT text](https://github.com/rousan/symbol-es6/blob/master/LICENSE). |
| `Tcl.txt`, `zlib.txt`, `OpenSSL-authors.txt` | [Tcl 8.6.15](https://github.com/tcltk/tcl/blob/core-8-6-15/license.terms), [zlib 1.3.1](https://github.com/madler/zlib/blob/v1.3.1/LICENSE) and [OpenSSL 3.0.16](https://github.com/openssl/openssl/blob/openssl-3.0.16/AUTHORS.md). The reviewed Windows CPython 3.12.10 installation includes OpenSSL's Apache-2.0 terms in LICENSE.txt. |
| `soundfile-codecs.md` | `licensing/license_notes.md` from the [SoundFile 0.14.0 wheel](https://pypi.org/project/soundfile/0.14.0/). Used only if a wheel supplies the same reviewed DLL without these credits. The DLL's LGPL v2.1 text comes from `_soundfile_data/COPYING`. |
| `Xiph.txt` | [libFLAC](https://github.com/xiph/flac/blob/1.4.3/COPYING.Xiph), [libogg](https://github.com/xiph/ogg/blob/v1.3.5/COPYING), [libvorbis](https://github.com/xiph/vorbis/blob/v1.3.7/COPYING) and [Opus](https://github.com/xiph/opus/blob/v1.5.2/COPYING) notices. |
| `LAME.txt` | [LAME COPYING](https://github.com/lameproject/lame/blob/master/COPYING), GNU Library General Public License v2. |

## Reviewing a new build

1. Build in a clean Windows environment. `build_notices.py` matches the final PyInstaller inputs to installed wheel records, including runtime hooks and native libraries. It does not use the entire development environment as an inventory. Missing owners and license files require investigation.
2. Compare the versions, license exceptions, source links and notices for embedded code after any dependency, interpreter, icon or SDK upgrade. For WebView2 and libsndfile, compare the actual DLLs with the upstream packages before updating the reviewed SHA-256 values. Inspect new native and script dependencies separately. Wheel metadata cannot identify all code compiled into a binary.
3. Verify the license bundle in both extracted packages. Keep the corresponding LGPL sources, patches, build scripts and required relinking materials available under the applicable terms before binary redistribution. Test replacing the shared library in the intended layout. Review single-file distribution separately because it extracts files at launch.
4. Run `python -m pytest -q tests/test_build_notices.py tests/test_build_bundle.py tests/test_build_distribution.py` and build the installer with verification enabled. The generator reads local files only.
