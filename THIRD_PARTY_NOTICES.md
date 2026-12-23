# Third-party notices / 第三方组件声明

The components below retain their own copyrights and licenses. The terms for WATT's own code do not replace them. Keep the accompanying notices when redistributing this software.

Windows ZIP and installer builds include `THIRD_PARTY_LICENSES.txt` next to `WATT.exe`. The file begins with the versions found in the frozen application, followed by copyright notices, license texts and exceptions. The optional single-file executable embeds the same text as a data file. In a source checkout, see `third_party/` for supplemental notices and the individual projects for their complete terms.

第三方组件适用各自的许可。安装版和 ZIP 版在 `WATT.exe` 旁提供 `THIRD_PARTY_LICENSES.txt`，开头是本次打包实际使用的版本，后面是版权声明、许可原文和例外条款。再分发时请保留这些材料，尤其要核对音频库的对应源码及替换条件。

## Runtime dependencies

| Project | Use | License of the Python package |
| --- | --- | --- |
| [pywebview](https://pypi.org/project/pywebview/) | Desktop WebView host | BSD-3-Clause |
| [pythonnet](https://pypi.org/project/pythonnet/) | .NET interop | MIT |
| [waapi-client](https://pypi.org/project/waapi-client/) | Wwise Authoring API client | Apache-2.0 |
| [SoundFile](https://pypi.org/project/soundfile/) | Python audio interface | BSD-3-Clause |
| [NumPy](https://numpy.org/doc/stable/license.html) | Sample processing | BSD-3-Clause plus the wheel's bundled notices, including OpenBLAS and applicable runtime exceptions |
| [Send2Trash](https://pypi.org/project/Send2Trash/) | Move files to the recycle bin | BSD-3-Clause, copyright (c) 2017, Virgil Dupras. See `third_party/Send2Trash.txt` in the source tree. |
| [psutil](https://pypi.org/project/psutil/) | Process information | BSD-3-Clause |
| [comtypes](https://pypi.org/project/comtypes/) | Windows COM integration | MIT |

The release inventory also covers indirect dependencies found in the build. For `proxy_tools` 0.1.0, the package metadata says MIT but the module header and [upstream LICENSE.txt](https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt) identify BSD terms. We retain the upstream BSD notice for Armin Ronacher and Jonathan Tushman.

## Audio libraries

WATT loads **libsndfile 1.2.2** (Erik de Castro Lopo and contributors) under the GNU Lesser General Public License. The Windows SoundFile wheel supplies `_soundfile_data/libsndfile_x64.dll`. The LGPL v2.1 text is included as `_soundfile_data/COPYING` in the license bundle. The Python wrapper's BSD terms do not cover this DLL.

The DLL incorporates [LAME](https://lame.sourceforge.io/) (LGPL v2 or later), [mpg123](https://www.mpg123.de/) (LGPL v2.1), and the BSD-licensed [FLAC](https://xiph.org/flac/), [Ogg](https://xiph.org/ogg/), [Vorbis](https://xiph.org/vorbis/) and [Opus](https://opus-codec.org/) libraries. The bundle includes the codec credits, BSD terms and the GNU Library General Public License v2 text for LAME.

See the [libsndfile source](https://github.com/libsndfile/libsndfile/tree/1.2.2), [binary build project](https://github.com/bastibe/libsndfile-binaries) and [SoundFile sources](https://github.com/bastibe/python-soundfile). In the ZIP and installer layouts, an ABI-compatible replacement DLL can be placed in `_internal/_soundfile_data/` while WATT is closed. Preserve the rights to modify, replace and debug the LGPL components. Before redistributing binaries, verify the corresponding sources and build instructions for the actual library and codecs, the delivery method and the ability to relink or replace them. These links alone are not a corresponding source distribution or written offer.

## Interface and runtime

- [Lucide](https://lucide.dev/license) static icons 0.468.0 include artwork derived from [Feather](https://github.com/feathericons/feather). The ISC and MIT terms are preserved together.
- pywebview includes domJSON (Alex Zaslavsky), Native Promise Only (Kyle Simpson) and symbol-es6 (Rousan Ali), under MIT terms. The [Microsoft.Web.WebView2 SDK 1.0.3856.49](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49) assemblies and loaders have their own LICENSE and NOTICE. The Microsoft Edge WebView2 Runtime is installed separately.
- The Windows build includes [CPython](https://docs.python.org/3/license.html) and applicable runtime notices, including libffi, OpenSSL, zlib and Tcl/Tk. [SQLite](https://www.sqlite.org/copyright.html) is in the public domain. Microsoft Visual C++ and Universal CRT files are subject to Microsoft's redistribution terms.
- [PyInstaller](https://pyinstaller.org/en/stable/license.html) supplies the bootloader and runtime hooks. See the bundled license, exception and separate community hook terms. The Windows installer is built with [Inno Setup](https://jrsoftware.org/), copyright Jordan Russell and Martijn Laan.
- Wwise Authoring and the Wwise SDK are separate products supplied by Audiokinetic. Their licenses are independent of the Python WAAPI client.
