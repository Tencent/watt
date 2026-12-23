<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="WATT — Use Wwise wisely." src="assets/banner-dark.svg" width="100%">
</picture>

<br/>

**[WATT Community v0.5.1](version.py)** · Windows x64 · [Wwise 2017.1–2026.1](WATT_VERSION_MATRIX.md) · [Apache-2.0](LICENSE)

**English** · [简体中文](README.zh-CN.md)

</div>

---

**WATT (Wwise Automation & Testing Tools)** is an automation, auditing, and asset inspection toolkit for Audiokinetic Wwise.

Use WAAPI to inspect and edit objects in Wwise Authoring. With the project closed, scan saved Work Units and preview supported batch edits. The native Bank reader can inspect generated SoundBanks and compare revisions.

```text
  Interactive UI   ──▶  Desktop GUI (Edge WebView2) / Browser UI (--web)
  Scripts & CI     ──▶  Headless CLI (structured JSON · dry-run by default)
  AI Coding Agent  ──▶  WATT integrate (SKILL.md · --compact · tools compose)
                              │
              ┌───────────────┴───────────────┐
              ▼                               ▼
     [ Online WAAPI Mode ]           [ Offline WWU Mode ]
     Live selection & unsaved state  Project-level SQLite incremental index
     Cross-version property mapping  SHA-256 preview-bound plan_id
     Native Undo & live playback     Atomic cross-file commit & recovery
              │                               │
              └───────────────┬───────────────┘
                              ▼
             [ Built-In .bnk Binary Parser ]
             HIRC · STMG · DIDX · RTPC · Bitflags
             Perforce / SVN / Git SoundBank diffing
```

---

## Quickstart

WATT Community runs on Windows x64. The desktop app uses Microsoft Edge WebView2. Both prebuilt formats include the Python runtime.

1. For a fresh install, download the Windows installer or [portable ZIP](https://github.com/Tencent/watt/releases/download/v0.5.1/WATT_v0.5.1.zip) from [Tencent/watt Releases](https://github.com/Tencent/watt/releases/tag/v0.5.1). Verify its SHA-256 against a trusted copy of `WATT_v0.5.1_SHA256SUMS.txt`.
2. Run `WATT_v0.5.1_Installer.exe` for a per-user installation, or unpack `WATT_v0.5.1.zip` into a new folder and keep `WATT.exe` beside `_internal`.
3. Open **WATT Community → WATT** in the Start menu or double-click `WATT.exe`. Use a new terminal if you chose to add WATT to PATH.

### Install or upgrade from Community v0.5

Use the **v0.5.1** [install.ps1](install.ps1) from the release. Choose one command below. Only `-Repo Tencent/watt` selects GitHub. For offline use, place the script beside the release files or pass `-ReleaseDir .\release`. Upgrades need the portable ZIP, checksum list and [latest.json](https://github.com/Tencent/watt/releases/download/v0.5.1/latest.json) from the same release.

```powershell
.\install.ps1 -Repo Tencent/watt -Version 0.5.1
.\install.ps1 -Version 0.5.1
.\install.ps1 -ReleaseDir .\release -Version 0.5.1 -InstallDir 'D:\Audio\WATT'
.\install.ps1 -Version 0.5.1 -Portable -NoPath -NoSkill -InstallDir "$env:LOCALAPPDATA\WATT Portable 0.5.1"
```

The default installer location is `%LOCALAPPDATA%\Programs\WATT Community`. For a custom or portable installation, set `-InstallDir` to the folder containing the existing `WATT.exe`. A new path requests a fresh installation. If several installations are present, run `Get-Command WATT -All` and check the selected path. WATT installations share settings, plugins and recovery data in `%APPDATA%\WATT`. Complete pending recovery, save your work and close WATT before upgrading.

For the published v0.5 build, the script checks release metadata and displays the old and new versions, build ID and target folder. Enter **Y** to download and verify the ZIP. The candidate checks the target before applying the confirmed build and retaining a backup. Without confirmation the script leaves the installation unchanged. The same build is skipped. Unknown builds are never replaced. Avoid unpacking over an existing installation or using the standalone installer for upgrades.

From v0.5.1, check for updates in Settings or use `WATT.exe update --check`. Community builds read the [latest GitHub release manifest](https://github.com/Tencent/watt/releases/latest/download/latest.json). An available update requires confirmation. Use `WATT.exe update --status` after the app exits to distinguish a completed installation from a scheduled update or rollback. Background version checks are off by default. Set `WATT_AUTO_UPDATE_CHECK=1` to opt in for packaged GUI, CLI and agent runs. `WATT_NO_UPDATE_CHECK=1` overrides this preference. Checks only retrieve version metadata. Downloading an upgrade requires your confirmation.

### First run

```powershell
WATT --version
WATT tools list --compact
WATT tools describe check_streaming --compact
WATT --gui
WATT --web
```

When using the ZIP, run `.\WATT.exe` from the extracted `WATT` folder in place of `WATT`. A live connection requires Wwise Authoring with WAAPI enabled. For offline edits, save and close the project, then preview changes on a backup. Keep the local browser session URL private.

### Run from source

Use 64-bit Python 3.12. Run these commands from the repository root. The checkout can retain the name `watt-community`.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m watt --version
.\.venv\Scripts\python.exe -m watt tools list --compact
.\.venv\Scripts\python.exe -m watt --gui
```

## Choosing an execution mode

- Use WAAPI for unsaved state, the current selection and live playback. Run a preview before authorizing edits.
- Use WWU on a saved project for repeat scans and supported batch operations. The SQLite index reuses unchanged Work Units. [Measure indexing](scripts/benchmark_wwu_index.py) on a temporary copy using an Event GUID from your own project.
- Use the built-in SoundBank reader to inspect generated Banks without launching Wwise. Unknown layouts retain structural evidence. Check the platform and language before drawing conclusions from a media ID.
- Check [the supported builds](WATT_VERSION_MATRIX.md) and the action returned by `tools describe`. Some operations have narrower limits. An offline plan is bound to the previewed inputs. Recheck the plan after the project changes.

---

## CLI & AI Agent Integration

WATT provides a structured JSON CLI and universal `SKILL.md` registration so coding agents can discover available tools, inspect parameter schemas, preview changes, and apply confirmed edits safely:

```powershell
# Detect installed AI agents and register WATT's compact SKILL.md (does not modify project files)
WATT integrate --install

# Inspect registered targets (Claude Code, Cursor, Codex, Antigravity, Gemini CLI, Windsurf, OpenCode, etc.)
WATT integrate --status

# Print the compact CLI / Agent routing guide
WATT guide
```

### Multi-Tool Single-Transaction Example

Example task: audit target sounds offline for non-zero volume faders and streaming settings, update priority, append `[QA_PASS]` to notes, and commit all edits in one atomic transaction:

```powershell
# 1. List tools and inspect parameter schemas in compact mode
WATT tools list --compact
WATT tools describe check_streaming --compact

# 2. Preview multiple tools combined into one offline WWU transaction (dry-run by default)
WATT tools compose --params compose_req.json

# 3. Copy plan.plan_id into behavior.plan_id and commit with --apply
WATT tools compose --params compose_req_with_plan_id.json --apply
```

<details>
<summary><b>Example <code>compose_req.json</code></b></summary>

```json
{
  "behavior": {
    "backend": "wwu"
  },
  "tool_params": {
    "project_file": "path/to/Project.wproj",
    "steps": [
      {
        "tool_id": "check_volume",
        "target": { "mode": "ids", "ids": ["{SOUND-GUID-1}"] }
      },
      {
        "tool_id": "check_streaming",
        "target": { "mode": "ids", "ids": ["{SOUND-GUID-1}"] },
        "tool_params": { "threshold": 4.0, "check_zerolatency": true }
      },
      {
        "tool_id": "property_copy",
        "target": { "mode": "ids", "ids": ["{SOUND-GUID-2}"] },
        "tool_params": { "mode": "set", "values": { "property:Priority": 85 } }
      },
      {
        "tool_id": "add_note",
        "target": { "mode": "ids", "ids": ["{SOUND-GUID-1}", "{SOUND-GUID-2}"] },
        "tool_params": { "content": "[QA_PASS]", "is_prefix": false }
      }
    ]
  }
}
```

For an interrupted composition, close Wwise and review the pending transaction. Save the following as `recover.json` with the correct project path before running recovery.

```json
{"behavior":{"backend":"wwu","recover":true},"tool_params":{"project_file":"path/to/Project.wproj"}}
```

```powershell
WATT tools compose --params recover.json --apply
```

</details>

### Execution Safety Controls

| Control | Behavior |
|---|---|
| **Dry-run by default** | `tools run` and `tools compose` run in preview mode unless `--apply` is explicitly provided. |
| **Granular permission flags** | Grant `--allow-vcs --yes` for VCS queries and `--allow-playback --yes` for authorized playback. Inspect the requested filesystem permissions before applying changes. |
| **Action contract preflight** | `WATT tools describe <id> --params req.json --for-apply` runs the real permission checks and reports scope and potential side effects without executing writes. |
| **Large-plan review receipts** | Large plans offload complete row details to UTF-8 JSONL with a SHA-256 digest; truncated, modified, or replayed plans are rejected. |
| **Localhost browser UI** | `WATT --web` serves the full interface on localhost with a per-session random auth token for environments that restrict WebView2 child processes. |

---

## Built-In Tools (23 Tools + `wwu-history`)

WATT includes 23 tools. Of these, 22 support the CLI and 18 declare WWU support, including 10 that support offline writes. Sound position preview is GUI-only. Run `WATT tools list --compact` to check your installation, then inspect each action with `tools describe`.

### 1. Detection & Auditing (9)

| Tool ID | Name | WAAPI | Offline WWU | Description |
|---|---|:---:|:---:|---|
| `smart_review_suite` | Smart Review Suite | R/W | R/W | Runs volume, streaming, bus routing, and concurrency checks together with per-row selective fixes. |
| `check_positioning` | Auto Positioning Auditor | R/W | R/W | Rule-based 2D/3D spatial positioning audit and fix (`PositioningType` and `3DSpatialization`). |
| `check_streaming` | Smart Streaming Auditor | R/W | R/W | Checks Streaming and Zero Latency settings on long WAVs (`IsZeroLantency` and `IsZeroLatency`). |
| `check_volume` | Volume Fader Inspector | R/W | R/W | Finds non-zero volume faders and resets them to `0 dB`. |
| `check_loudness` | Check Loudness | R | R | Measures WAV RMS, ITU-R BS.1770 integrated LUFS, momentary max, and sample peak; supports per-platform static gain chain estimation and opt-in live playback loopback capture. |
| `check_mono` | Check Mono | R/W | R/W *(WAV)* | Audits WAV channel counts and converts stereo WAVs to mono after checking shared references and creating backups. |
| `check_bus` | Bus Routing Auditor | R | R | Flags objects routed to `Master Audio Bus` (effective inherited or direct-only routes). |
| `check_concurrency` | Concurrency Limit Validator | R | R | Traverses ancestor chains to find sounds with no playback limit protection. |
| `check_empty_structures` | Empty Containers & Events | R/W | R | Detects empty audio containers and Events without valid Actions; online mode can remove verified unreferenced leaves. |

### 2. Batch Processing & Structure Generation (6)

| Tool ID | Name | WAAPI | Offline WWU | Description |
|---|---|:---:|:---:|---|
| `property_copy` | Property Copy | R/W | R/W | Online/offline `inspect`, direct `set` (91 schema-verified non-positioning Sound fields across 2017–2026), and versioned snapshot `absorb`/`apply`. |
| `smart_reference_copy` | Smart Reference Structure Copy | R/W | R/W | Analyzes and clones Sound/Event/Action/Bank reference graphs, or batch-generates new packages from CSV/WAV templates (`scan`/`analyze`/`wizard`/`generate`/`clone`) with random templates, 3-tier Work Unit insertion, and Bank reuse. |
| `clean_redundant` | Redundant Container Cleaner | R/W | R/W | Verifies single-child containers, migrates properties, and retargets Play/Stop Actions across Work Units. |
| `platform_unrandomize` | Platform Unrandomize | R | R/W | Locates Random Containers online and updates WWU Inclusion offline to retain only the first Sound on selected platforms. |
| `add_note` | Batch Update Object Notes | R/W | R/W | Batch-updates `Notes` on Sounds, Events, and SoundBanks by prefix, suffix, or overwrite rule. |
| `auto_group_sfx` | Auto Group SFX | R/W | — | Groups numbered SFX variants by name prefix into Random Containers. |

### 3. Asset Query, Inspection & Revision Diffing (8 + `wwu-history`)

| Tool ID | Name | Mode | Description |
|---|---|:---:|---|
| `event_audio_query` | Event & Audio Source Lookup | WAAPI · WWU | Bidirectional batch lookup across Events, Sounds, source WAVs, Attenuations, and Bank membership (with UE path candidate matching). |
| `p4_asset_diff` | Changed File Diff Analysis | Built-in `.bnk` · VCS | Diffs modified `.bnk` files in Perforce, SVN, or Git (or two P4 revisions of one `.bnk`), decoding RTPC curves, bitflags, and multi-project Wwise sources. |
| `bank_consistency_scan` | Bank Consistency Scan | Built-in `.bnk` · P4 | Audits Standard / High / Low SoundBank coverage across platforms, reports stale or redundant tiers, and optionally sends WeCom/Bark/Webhook alerts. |
| `file_drop_detect` | File Drop Detection | Built-in `.bnk` · WWU | Inspects `.bnk` and `.wem` files, distinguishes in-memory vs streaming media, resolves Wwise owners, and maps P4 depot paths. |
| `find_bank` | ShortID & Bank Media Lookup | WAAPI · WWU | Resolves ShortIDs / WEM IDs in batch and traces generated bank media back to saved sources per platform. |
| `export_list` | Project Data Exporter | WAAPI · WWU | Exports project Event and SoundBank tables (including exclusions) to CSV or XLSX. |
| `scan_unreferenced` | Scan Unreferenced WAV | WAAPI · WWU | Finds audio files in `Originals/` not referenced by any Work Unit; online mode can move candidates to a backup folder. |
| `sound_position_preview` | Sound Position Preview | GUI-only (WAAPI) | Interactive 3D sound emitter preview in Wwise with live Game Object movement and path animation. |
| `wwu-history` *(CLI)* | SVN Field History | Standalone CLI | Traces a Wwise object `{GUID}` and property (e.g., `Inclusion`, `Volume`, `Name`) across local SVN `.wwu` history. |

```powershell
# Revision diff and SVN field history examples
WATT tools run p4_asset_diff --allow-vcs --yes --params diff.json
WATT wwu-history --file "Actor-Mixer Hierarchy/SFX.wwu" --guid "{OBJ-GUID}" --field Inclusion --allow-vcs --yes
```

---

## Verified Wwise Builds (11 Builds · 2017.1 – 2026.1)

The table covers Sound properties and multi-tool transactions on disposable samples. Check each tool before editing a different project.

<details open>
<summary><b>11-Build Verification Matrix (Schema 80 → 139 · Bank v125 → v176)</b></summary>

| Wwise Build | Schema | Positioning Field | Zero-Latency Field | WAAPI & WWU Round-Trip | `tools compose` |
|---|---:|---|---|:---:|:---:|
| `2017.1.3.6377` | 80 | `PositioningType` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2017.1.9.6501` | 80 | `PositioningType` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2018.1.11.6987` | 89 | `3DSpatialization` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2019.1.11.7296` | 94 | `3DSpatialization` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2019.2.15.7667` | 97 | `3DSpatialization` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2021.1.14.8108` | 103 | `3DSpatialization` | `IsZeroLantency` | Verified | Verified (4 tools, 1 tx) |
| `2022.1.18.8567` | 110 | `3DSpatialization` | `IsZeroLatency` | Verified | Verified (4 tools, 1 tx) |
| `2023.1.19.8928` | 119 | `3DSpatialization` | `IsZeroLatency` | Verified | Verified (4 tools, 1 tx) |
| `2024.1.3.8749` | 123 | `3DSpatialization` | `IsZeroLatency` | Verified | Verified (4 tools, 1 tx) |
| `2025.1.13.9318` | 133 | `3DSpatialization` | `IsZeroLatency` | Verified *(Containers / Bank v172)* | Verified (4 tools, 1 tx) |
| `2026.1.5.9357` | 139 | `3DSpatialization` | `IsZeroLatency` | Verified *(PropertyContainer / Bank v176)* | Verified (4 tools, 1 tx) |

</details>

[Review verification commands, coverage and limitations](WATT_VERSION_MATRIX.md).

---

## Writing Custom Tools

WATT discovers tools automatically via `@register_tool`. Place a package under `tools/<tool_id>/` (or bundle it as a `.zip` and import it via **Plugin Manager**) to expose it in the desktop GUI, `--web`, and CLI without modifying core code:

```python
# tools/check_my_rule/tool.py
from watt.tools.base_tool import BaseTool
from watt.tools.registry import register_tool
from watt.tools.utils import ToolResult


@register_tool(
    tool_id="check_my_rule",
    display_name="tool.check_my_rule.name",
    description="tool.check_my_rule.desc",
    help_key="tool.check_my_rule.help",
    category="smart_detect",
    order=199,
    icon="resources/icons/search.svg",
    icon_theme_aware=True,
)
class CheckMyRuleTool(BaseTool):
    _cli_supported = True
    _cli_supported_backends = ("waapi",)
    _cli_read_only = True
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]

    def run(self, params, context) -> ToolResult:
        # Shared logic across desktop GUI, --web, and CLI.
        # WAAPI client, version-mapped properties, logging, cancellation, and i18n
        # are injected by the runtime.
        prop = context.get_property_name("IsZeroLatency")
        return ToolResult(success=True, message=f"Checked {prop}", data={"items": []})
```

See [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md) for the full plugin and CLI contract specification.

---

## Development & Testing

Use a fresh virtual environment and run the commands in the repository root. Browser tests use installed Chrome or a local Playwright Chromium. The installer build needs Inno Setup 6. Use `--mode zip` for a ZIP-only build.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt -r requirements-build.txt
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -rs --tb=short
.\.venv\Scripts\python.exe -m i18n.validator
.\.venv\Scripts\python.exe build_tool.py --cli --output release
```

Verified three-part release builds produce `latest.json` from the packaged executable and ZIP. Publish it alongside the ZIP, installer, `install.ps1` and matching SHA-256 list under the same GitHub release tag. Keep `LICENSE`, `NOTICE` and third-party license texts in the distribution.

Frozen executable tests are opt-in. See the [verification matrix](WATT_VERSION_MATRIX.md) for the commands. Keep SDK mirrors, private projects and generated binaries outside the source repository.

### Documentation

| Document | Contents |
|---|---|
| [docs/CLI_AGENT_PROTOCOL.md](docs/CLI_AGENT_PROTOCOL.md) | CLI / Agent protocol, action preflight, and large-plan JSONL receipts |
| [docs/WATT_SKILL_COMPACT.md](docs/WATT_SKILL_COMPACT.md) | Universal Agent `SKILL.md` quick reference and common usage recipes |
| [docs/AGENT_CAPABILITIES.md](docs/AGENT_CAPABILITIES.md) | Per-tool capability boundaries and read/write safety contracts |
| [WATT_VERSION_MATRIX.md](WATT_VERSION_MATRIX.md) | 11-build Wwise 2017–2026 verification and schema audit |
| [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md) | Authoring new tools, plugins, i18n, and CLI contracts |

---

## Contributing

Contributions and reproducible reports are welcome.

1. Fork the repository and create a feature branch.
2. Follow the plugin contract in [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md) and keep EN/ZH i18n keys in sync.
3. Verify offline regression tests pass (`pytest -m "not e2e"`) before opening a pull request.

## License

WATT is released under the repository [LICENSE](LICENSE) (Apache-2.0, Copyright (C) 2026 Tencent). Unless required by applicable law or agreed to in writing, the software is provided on an "AS IS" BASIS, without warranties or conditions of any kind. See [LICENSE](LICENSE) for the governing terms, including limitation of liability, and [NOTICE](NOTICE) for attribution. Bundled components keep their own licenses; see [third-party notices](THIRD_PARTY_NOTICES.md) and the versioned license texts in `THIRD_PARTY_LICENSES.txt` next to `WATT.exe`. Install Wwise Authoring and the SDK separately if needed.
