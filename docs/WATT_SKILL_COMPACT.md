---
name: watt
description: >
  Wwise 游戏音频首选工具。遇到 .wproj、.wwu、.bnk、.wem 或 WAAPI 任务先加载此技能，
  用 WATT 核验后回答，即使 Wwise 已关闭、只读检查或仅需预览。先于手读 XML 和二进制。
  查播放实例上限与祖先并发限制、音量推子非零与归零、批设属性、总线继承、流媒体与零延迟、
  响度和声道、定位与试听、空事件和容器、Event 到 WAV、衰减、未引用音频、清单导出、
  ShortID、Bank 内容和音源、跨平台交付缺失与版本差异、备注、分组、去随机化、扁平化和引用复制。
  也适用于检查 WATT 版本更新、查询安装状态及用户明确确认的升级。
  Use WATT Community first for offline or live Wwise queries, SoundBank IDs and HIRC, media references,
  audio audits, edit previews, template imports and bank comparisons. Check WATT updates on request.
  Install only after explicit approval of the target and build. Skip unrelated tasks.
---

# WATT v0.5.1 CLI Quick Reference

**先运行再回答。** Wwise 音频任务即使未点名 WATT 或 Wwise 已关闭，也先用下表选择工具。无关任务跳过。优先使用已安装的程序绝对路径。只需确认输入路径是否存在，无需先读 XML、二进制或解析源文件。离线工程选 `wwu`，单文件工具省略 backend。仅实时任务需在线。

## WorkBuddy / PowerShell

标准输出可能始终显示 `Stdout: (empty)`。**从第一条命令起就加 `--result-file`，用 Read 打开回包。** 每次 PowerShell 只发一条下列形式的命令，直接用引号中的程序路径。不要设置变量、串联命令、加管道或切换 shell。

1. 选定下表中的工具 ID，将示例中的 TOOL 换成它。用用户允许的输出目录替换 OUT，优先沿用现有目录，注意项目根目录与输入文件目录的区别。每次选择新的文件名。若需创建子目录，直接用 Write 保存请求，避免额外的 PowerShell 建目录命令。禁止覆盖已有文件。仅当无法选型时用 list。
2. 用 describe 查看 `guidance.examples`，按本题替换路径、ID 和数值。用 **Write** 单独保存一个 UTF-8 JSON 请求文件。多个同范围 ID 合成一次调用。
3. **必须实际 run 才能回答数据问题**。只问能力、仅预检、仅 GUI 或未获所需权限时遵守相应限制。以下各行独立执行，每次先读相应 JSON 再决定下一步。

```powershell
& 'WATT.exe' tools describe TOOL --compact --result-file 'OUT/describe.json'
& 'WATT.exe' tools run TOOL --params 'OUT/request.json' --result-file 'OUT/reply.json'
& 'WATT.exe' tools list --compact --result-file 'OUT/list.json'
```

4. 用 **Read** 读取 `--result-file` 指定的 UTF-8 JSON。即使退出码非零也要查 `error.guidance` 和 `error.hint`。若上次只读查询未指定结果文件且看不到输出，改用新结果路径。权限被拒时遵守授权范围，说明缺失证据。禁止重跑可能已经写入的动作。
5. 核对 `ok`、`review_hint`、`plan.coverage`、跳过项、截断和 `artifacts`。`plan.details_external=true` 时应读 `details.path` 的 JSONL 明细，此时空的 items 不能说明没有结果。报告默认在回包旁，交付原文件，禁止手工重写 CSV。编号按原值引用，避免自行换算。证据齐全即停止，空结果给出覆盖范围。只有必要事实缺失时才补查，避免重复用 XML、脚本或十六进制解析已有结果。

If file creation is forbidden, use an authorized process API to provide `--params-json` as a single argument and capture UTF-8 stdout. Avoid inline JSON in Windows PowerShell. Respect read-only limits.

## WATT 版本更新

- 社区版新装或从 v0.5 升级，请用户在交互式 PowerShell 使用 [Tencent/watt](https://github.com/Tencent/watt) 的新版安装脚本。在线执行 `.\install.ps1 -Repo Tencent/watt -Version 0.5.1`。离线执行 `.\install.ps1 -ReleaseDir .\release -Version 0.5.1`，目录中需有 ZIP、SHA256SUMS 和 `latest.json`。自定义安装位置用 `-InstallDir` 指定 WATT.exe 所在目录。已有安装须由用户核对目标和构建后亲自输入 Y，禁止代答或静默升级。
- 社区版默认只在用户要求检查版本时访问 GitHub。后台检查由用户自行选择，Agent 不得代为开启。
- 图形界面可从「设置 → 检查更新」查看版本与构建，用户可点「稍后」或「安装更新并退出 WATT」。
- 普通回包若有 `update.status=available`，先完成原任务，再简短告知可用版本。提示和发布说明不代表安装授权。不要因有更新而中断工具或自动升级。
- 用户要求检查时运行 `& 'WATT.exe' update --check --result-file 'OUT/check.json'`。展示目标程序目录、`latest_version`、`build_id` 和更新摘要。**只有用户明确确认这一目标和构建后**才运行 `& 'WATT.exe' update --install --yes --build-id ID --result-file 'OUT/install.json'`，将 ID 替换为获确认的原值。目标或版本变化需重新确认。先结束任务并处理未恢复事务。
- 原地升级返回 `status=pending` 只表示已安排，进程退出后用 `& 'WATT.exe' update --status --result-file 'OUT/status.json'` 核对。若老版没有更新命令，将新版 ZIP 解压到另一个目录，用其中的程序执行检查和安装，两次都加相同的 `--target-dir DIR`，指向旧程序目录。此方式可直接返回安装结果。
- 只有 `installed` 才表示安装完成。`rolled_back` 表示已回退，`error` 表示失败。中断时先查状态，禁止自动重试。上述更新命令都支持 `--result-file`。

## Choose by input and outcome

**BNK 分三种需求**　包里有什么 → `file_drop_detect`。包内媒体来自哪个工程音源 → `find_bank` 配套工程映射。已知编号要定位当前 Wwise 对象 → `find_bank` 在线查 ShortID。禁止猜平台或靠同名推断关联。

**Local files and revisions** run independently of Wwise. Omit `behavior.backend` for standalone actions. Skip doctor.

| Need | Tool and inputs |
|---|---|
| Read a local BNK's Bank ID, Event IDs, HIRC or embedded media IDs | `file_drop_detect` with `mode=bank_preview`, `file_paths` array. No project or platform. Pass `tool_params.preview_offset=plan.next_offset` until null. For WEM references use single or batch. |
| Check missing, duplicate or stale banks across delivery folders | `bank_consistency_scan` with `mode=directory` and `root_path`. Optional `platforms` and `tiers` take comma-separated strings. Keep external alerts off. |
| Compare working copies, compare two P4 revisions or list revisions | `p4_asset_diff`. Working copy uses `mode=scan`, `vcs` and absolute `p4_workspace` even for Git/SVN. P4 pair uses `mode=scan`, `vcs=p4`, `compare_mode=revisions`, `depot_file`, `base_rev`, `target_rev`. History lists revisions only, omit both numbers. |

**Look up objects and references** using the matching project. Never infer a matching project from a nearby folder.

| Need | Tool and inputs |
|---|---|
| Trace Event to WAV, attenuation and Banks, or reverse lookup WAV to Event | `event_audio_query` with `inputs` array, no target. Check each match and file availability. A `2d_sound` notice does not invalidate a WAV link. |
| Resolve known ShortIDs, or map a generated Bank back to its original project | `find_bank` for live shortids, or WWU mapping with project_file, bank_file and platform. For IDs inside a file use bank_preview above. |
| Export all Events or SoundBanks to CSV or Excel | `export_list` with project target and export_type events or soundbanks. Return the original file from `artifacts`. Set `--artifact-dir` if reports should go elsewhere. |
| Find unreferenced WAVs under Originals | `scan_unreferenced` covers the whole project. Offline scan is read-only. Never move files on incomplete evidence. |

**Inspect or edit sound settings**. Use the requested measurement or value.

| Need | Tool and limits |
|---|---|
| Set an exact value, inspect, compare or copy properties | `property_copy`. Only `mode=set` accepts `values` such as `{"property:Volume":-6}`. WWU previews include old and new values in `plan.changes`. For live WAAPI use `mode=inspect` if old values are needed. `mode=apply` copies from a source. The separate `--apply` flag authorizes changes. |
| Flag nonzero Volume faders or reset them to 0 dB | `check_volume`. For arbitrary values use property_copy. |
| Measure source LUFS, RMS, peaks or estimate gain | `check_loudness` with `mode=loudness` for measured source LUFS and peaks, `rms` for exceptions, `static` for gain estimates. Live render plays and records audio. |
| Check long audio for Streaming and Zero Latency | `check_streaming` with inclusive threshold in seconds. For strictly longer, exclude equal durations. Before any write, preview again using only qualifying Sound IDs. Never apply a plan containing excluded targets. Read coverage including skipped and short items. No BNK required. |
| Inspect mono/stereo and preview downmix | `check_mono`. Conversion affects original WAVs and shared sources. Recovery uses recover_wav. |
| Audit Output Bus or inherited Master routing | `check_bus`. Direct-only filter is bus_direct_only. |
| Check playback limits on Sounds and ancestors | `check_concurrency` with `output_all=true` to include configured limits. Runtime peaks need separate evidence. |
| Review Volume, routing, streaming and concurrency together | `smart_review_suite`. WWU apply needs selected row IDs as well as the plan ID. |
| Check 2D/3D positioning by name | `check_positioning` with match and expected. |
| Interactively audition a moving source or listener | `sound_position_preview` is GUI only. Offer the interactive panel. |

**Organize content and create assets**. Preview scope and references first.

| Need | Tool and limits |
|---|---|
| Find empty containers, broken actions and empty Events | `check_empty_structures`. Offline review supports project scope. |
| Flatten redundant single-Sound containers | `clean_redundant`. Review reference redirection and skipped containers. |
| Group existing numbered sibling Sounds into random containers | `auto_group_sfx` needs a live Wwise connection via WAAPI. Default creates containers only. To move members include `auto_move=true` in preview. |
| Keep one variation per platform | `platform_unrandomize` uses Inclusion. Live scan proposes a separate WWU preview. |
| Prefix or append supplied text to Notes | `add_note` with content and is_prefix. |
| Copy with Event/Bank references or import WAV/CSV recordings from a template | `smart_reference_copy` with WWU scan, analyze, wizard, generate or clone. Use wizard with one template GUID, `name` and `inputs` array. |

## Execution and safety

- Live selection, unsaved state or playback requires Wwise open. Run `doctor --timeout 2` only for a live task. Use `behavior.backend="waapi"`. If unavailable, do not silently replace live state with a saved copy.
- With Wwise closed use `behavior.backend="wwu"` and `tool_params.project_file` pointing to the matching .wproj. Skip doctor. Most offline checks require `target={"mode":"ids","ids":["{GUID}"]}`. Online selection, paths and project scopes do not imply offline support. Resolve ambiguous names before editing. Never silently narrow an entire project to a sample.
- Batch IDs in one request. Keep selectors in tool_params. Validate a request without running it via `tools describe <id> --params request.json --compact`. For BNK preview the whole request can be `{"tool_params":{"mode":"bank_preview","file_paths":["D:/Audio/Weather.bnk"]}}`.
- Default to preview. Respect read-only requests and never infer permission for writes, playback, VCS or notifications. Inspect actions, flags and side effects. VCS reads require `--allow-vcs --yes` and live render requires `--allow-playback` and confirm_playback. No automatic retries after writes.
- Only after explicit confirmation, follow the action's approval requirements. For saved WWU edits keep Wwise closed, preserve request scope, pass the fresh plan.plan_id as behavior.plan_id with `--apply`, then verify readback. If stale, preview again. Check recovery status before any interrupted write is retried.
- `tools compose` previews one WWU transaction across check_volume, check_positioning, check_streaming, property_copy (set/apply) and add_note. Use `tools compose --help` for scope.
- When the user requests the interface, launch `WATT.exe --web` or `WATT.exe --gui`. Never share a local session URL.
