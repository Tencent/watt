<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="WATT — Use Wwise wisely." src="assets/banner-dark.svg" width="100%">
</picture>

<br/>

**[WATT Community v0.5.1](version.py)** · Windows x64 · [Wwise 2017.1–2026.1](WATT_VERSION_MATRIX.md) · [Apache-2.0](LICENSE)

[English](README.md) · **简体中文**

</div>

---

**WATT（Wwise Automation & Testing Tools）** 是一款面向 Audiokinetic Wwise 的自动化检查、批处理与资源分析工具集。

打开 Wwise Authoring 时可通过 WAAPI 查询与修改对象。关闭工程后，可直接扫描已保存的 WWU 并预览受支持的批量改动。内置解析器可以检查 SoundBank 和版本库中的差异。

```text
  交互使用         ──▶  桌面 GUI (Edge WebView2) / 本地浏览器界面 (--web)
  脚本与 CI        ──▶  无头 CLI（结构化 JSON 输出 · 默认 dry-run）
  AI Coding Agent  ──▶  WATT integrate（SKILL.md · --compact · tools compose）
                              │
              ┌───────────────┴───────────────┐
              ▼                               ▼
     [ 在线 WAAPI 模式 ]             [ 离线 WWU 模式 ]
     实时读取选中与未保存状态        项目级 SQLite 增量索引
     跨版本属性自动映射              SHA-256 预览绑定 plan_id
     原生 Undo 与实播响度采集        跨文件原子提交与中断恢复
              │                               │
              └───────────────┬───────────────┘
                              ▼
             [ 内置 .bnk 二进制解析模块 ]
             HIRC · STMG · DIDX · RTPC · 位标志
             Perforce / SVN / Git 资源差异对比
```

---

## 快速开始

WATT Community 适用于 Windows x64。桌面界面依赖 Microsoft Edge WebView2，安装包和 ZIP 都已包含 Python 运行环境。

1. 首次安装请从 [Tencent/watt Releases](https://github.com/Tencent/watt/releases/tag/v0.5.1) 下载 Windows 安装包或 [便携 ZIP](https://github.com/Tencent/watt/releases/download/v0.5.1/WATT_v0.5.1.zip)，使用可信的 `WATT_v0.5.1_SHA256SUMS.txt` 核对 SHA-256。
2. 运行 `WATT_v0.5.1_Installer.exe` 安装到当前用户目录。也可以把 `WATT_v0.5.1.zip` 解压到新目录，保留 `WATT.exe` 旁边的 `_internal`。
3. 从开始菜单的 **WATT Community → WATT** 或双击 `WATT.exe` 启动。勾选了添加到 PATH 的用户请新开终端。

### 脚本安装与社区版 v0.5 升级

请使用 **v0.5.1** 发布的 [install.ps1](install.ps1)，按需选择下面一条命令。只有指定 `-Repo Tencent/watt` 才会从 GitHub 取包。离线使用时把脚本放在发布文件旁，或通过 `-ReleaseDir .\release` 指定目录。升级需要同次发布的便携 ZIP、校验清单和 [latest.json](https://github.com/Tencent/watt/releases/download/v0.5.1/latest.json)。

```powershell
.\install.ps1 -Repo Tencent/watt -Version 0.5.1
.\install.ps1 -Version 0.5.1
.\install.ps1 -ReleaseDir .\release -Version 0.5.1 -InstallDir 'D:\Audio\WATT'
.\install.ps1 -Version 0.5.1 -Portable -NoPath -NoSkill -InstallDir "$env:LOCALAPPDATA\WATT Portable 0.5.1"
```

默认安装位置为 `%LOCALAPPDATA%\Programs\WATT Community`。升级便携版或自定义安装时，请将 `-InstallDir` 指向原 `WATT.exe` 所在目录。指定新目录会触发首次安装。如有多个版本，请用 `Get-Command WATT -All` 核对命令实际指向。各版本共享 `%APPDATA%\WATT` 中的设置、插件和恢复数据，升级前请完成恢复、保存工程并关闭 WATT。

识别到正式社区版 v0.5 后，脚本先读取版本清单并展示新旧版本、构建号和目标目录。输入 **Y** 才会下载并校验 ZIP。新程序核对目标后安装已确认的构建并保留备份。未确认则保持原样，同一构建跳过，未知构建拒绝替换。请勿直接解压覆盖旧目录或使用独立安装包覆盖升级。

从 v0.5.1 起，可在设置中检查更新，或运行 `WATT.exe update --check`。社区版读取 [GitHub 最新发布清单](https://github.com/Tencent/watt/releases/latest/download/latest.json)，安装前需要确认。退出 WATT 后运行 `WATT.exe update --status`，核实更新是已安排、已安装还是已回退。默认不会在后台联网检查版本。设置 `WATT_AUTO_UPDATE_CHECK=1` 可为打包版 GUI、CLI 和 Agent 开启自动检查，`WATT_NO_UPDATE_CHECK=1` 优先关闭自动检查。检查只读取版本清单，确认升级后才下载更新包。

### 首次运行

```powershell
WATT --version
WATT tools list --compact
WATT tools describe check_streaming --compact
WATT --gui
WATT --web
```

使用 ZIP 时，在解压后的 `WATT` 目录下把命令开头的 `WATT` 换成 `.\WATT.exe`。在线模式需要打开 Wwise Authoring 并启用 WAAPI。离线写入前先保存并关闭工程，在备份副本上预览改动。浏览器模式的本地地址带会话凭据，请勿转发。

### 从源码运行

在仓库根目录使用 64 位 Python 3.12 执行以下命令。克隆目录可以保留默认名称 `watt-community`。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m watt --version
.\.venv\Scripts\python.exe -m watt tools list --compact
.\.venv\Scripts\python.exe -m watt --gui
```

## 如何选择执行方式

- 需要未保存的工程状态、当前选区或实时播放时用 WAAPI。授权写入前先预览。
- 重复扫描和大批量处理已保存的工程时，可按工具能力选择 WWU。SQLite 索引复用未改动的工作单元。可用自己工程中的 Event GUID 运行[增量索引基准脚本](scripts/benchmark_wwu_index.py)，它会自动建立临时副本。
- 检查已生成的 SoundBank 可直接用内置解析器。遇到未知布局时，工具会保留结构证据。通过媒体 ID 归因前，请核对平台和语言。
- 先查看[支持的工程版本](WATT_VERSION_MATRIX.md)和 `tools describe` 返回的动作限制。离线写入计划绑定到预览时的输入，工程变化后要重新预览。

---

## CLI 与 AI Agent 接入

WATT 提供结构化 JSON 命令行接口与通用 `SKILL.md` 注册命令，便于各类 AI Coding Agent 直接发现工具、查询参数约束并在确认后安全执行：

```powershell
# 检测本机已安装的 AI Agent 并注册通用 SKILL.md（不修改任何工程仓库文件）
WATT integrate --install

# 查看已支持的 Agent 注册状态（Claude Code、Cursor、Codex、Antigravity、Gemini CLI、Windsurf、OpenCode 等）
WATT integrate --status

# 输出精简通用速查手册
WATT guide
```

### 多工具单事务执行示例

例如：在关闭 Wwise 的状态下，检查指定对象的音量推子与流媒体配置、调整优先级并追加 `[QA_PASS]` 备注，将所有修改合并为单次离线事务提交：

```powershell
# 1. 精简列出工具并查看目标工具的参数契约
WATT tools list --compact
WATT tools describe check_streaming --compact

# 2. 预览多工具编排计划（默认 dry-run，检查跨步骤冲突并生成 64 个十六进制字符的 SHA-256 plan_id）
WATT tools compose --params compose_req.json

# 3. 将 plan_id 写入请求参数并加上 --apply 执行原子提交与写后回读核验
WATT tools compose --params compose_req_with_plan_id.json --apply
```

<details>
<summary><b>展开查看 <code>compose_req.json</code> 示例</b></summary>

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

如果组合写入中断，先确认 Wwise 已关闭，并查看未完成事务的恢复信息。准备只含工程路径和恢复标志的 `recover.json`，确认对应的工程副本无误后再执行恢复。

```json
{"behavior":{"backend":"wwu","recover":true},"tool_params":{"project_file":"path/to/Project.wproj"}}
```

```powershell
WATT tools compose --params recover.json --apply
```

</details>

### 执行安全机制

| 机制 | 说明 |
|---|---|
| **默认 Dry-Run** | `tools run` 与 `tools compose` 默认只执行只读预览，显式传入 `--apply` 才会写入工程或文件。 |
| **分级权限控制** | 读取版本库需传入 `--allow-vcs --yes`，在线实播测量需传入 `--allow-playback --yes`，移动孤立文件需传入 `--allow-filesystem`。 |
| **动作契约预检** | `WATT tools describe <id> --params req.json --for-apply` 经由实际权限门禁预检，返回目标范围、所需权限与潜在副作用，不执行真实写入。 |
| **大计划校验回执** | 大批量计划自动将完整明细输出为 UTF-8 JSONL 并附带 SHA-256 摘要，文件篡改、缺行、截断或重复回放均会拒绝执行。 |
| **本地浏览器 UI 模式** | `WATT --web` 在本地回环地址提供带单次会话随机 Token 鉴权的完整界面，便于在限制 WebView2 子进程的沙盒环境中打开图形界面。 |

---

## 内置工具列表（23 个内置工具 + `wwu-history`）

共 23 个内置工具，22 个支持 CLI，18 个声明支持 WWU，其中 10 个支持离线写入。`sound_position_preview` 只提供图形界面。运行 `WATT tools list --compact` 查看当前安装的能力，具体操作以 `tools describe` 为准。

### 1. 智能检测与审查（9）

| 工具 ID | 名称 | WAAPI | 离线 WWU | 功能说明 |
|---|---|:---:|:---:|---|
| `smart_review_suite` | 配置综合智能审查 | 读写 | 读写 | 一次性执行音量、流媒体、总线、并发四项审查，支持按行勾选修复。 |
| `check_positioning` | 空间定位方式审查 | 读写 | 读写 | 按命名规则检查并修复 2D/3D 空间定位设置（自动适配 `PositioningType` 与 `3DSpatialization`）。 |
| `check_streaming` | 流媒体配置审查 | 读写 | 读写 | 检查超过时长阈值的音频是否启用 Streaming 与 Zero Latency（自动适配 `IsZeroLantency` 与 `IsZeroLatency`）。 |
| `check_volume` | 音量推子位置审查 | 读写 | 读写 | 检测非 `0 dB` 的音量推子，支持批量重置为默认值。 |
| `check_loudness` | 音频资源响度审查 | 只读 | 只读 | 计算 WAV 的 RMS、ITU-R BS.1770 综合 LUFS、最大瞬时响度与采样峰值，支持分平台静态增益链估算及显式授权后的在线实播回环采集。 |
| `check_mono` | 音频资源声道数审查 | 读写 | 读写 *(WAV)* | 检测音频声道数，支持在核对共享引用与备份原件后将立体声 WAV 转换为单声道。 |
| `check_bus` | 顶层总线错误发送审查 | 只读 | 只读 | 检测路由至 `Master Audio Bus` 的对象（支持检查有效继承路由或仅直连路由）。 |
| `check_concurrency` | 并发限制审查 | 只读 | 只读 | 沿父级链路递归检查从自身到顶层缺少并发限制保护的对象。 |
| `check_empty_structures` | 空容器及事件清理 | 读写 | 只读 | 扫描空音频容器以及不包含有效 Action 的空 Event，在线模式支持删除经核验的无引用叶子节点。 |

### 2. 批量处理与结构生成（6）

| 工具 ID | 名称 | WAAPI | 离线 WWU | 功能说明 |
|---|---|:---:|:---:|---|
| `property_copy` | 对象属性批量复制 | 读写 | 读写 | 支持在线/离线 `inspect` 属性读取、`set` 直接设值（跨版本 91 项非定位 Sound 属性），以及带版本校验的快照 `absorb` 与 `apply`。 |
| `smart_reference_copy` | 智能引用结构复制 | 读写 | 读写 | 分析并复制 Sound、Event、Action 与 SoundBank 间的关联结构，并支持通过录音向导（CSV/WAV + 模板）批量生成新资源包（支持随机模板、三层 Work Unit 插层与复用既有 Bank）。 |
| `clean_redundant` | 冗余容器智能清理 | 读写 | 读写 | 核验仅包含单个子 Sound 的容器，迁移其属性并跨 WWU 重定向相关 Play / Stop Action 引用。 |
| `platform_unrandomize` | 按平台去随机化 | 只读 | 读写 | 在线定位随机容器，离线通过 WWU 事务修改 Inclusion，为指定平台仅保留首个 Sound。 |
| `add_note` | 批量修改对象备注 | 读写 | 读写 | 按前缀、后缀或覆盖规则批量更新 Sound、Event 与 SoundBank 的 Notes 字段。 |
| `auto_group_sfx` | 随机对象智能归类 | 读写 | — | 按命名前缀自动将同组编号音效归类并创建 Random Container。 |

### 3. 资源查询、分析与差异对比（8 + `wwu-history`）

| 工具 ID | 名称 | 运行模式 | 功能说明 |
|---|---|:---:|---|
| `event_audio_query` | 事件与音源查询 | WAAPI · WWU | 批量双向查询 Event、Sound、源 WAV、衰减设置与 Bank 收录关系，支持 UE 资源路径候选匹配。 |
| `p4_asset_diff` | 改动文件差异分析 | 内置 `.bnk` · VCS | 对比 Perforce、SVN 或 Git 工作区中已修改的 `.bnk`（或同一 `.bnk` 的两个 P4 历史版本），解析 RTPC 曲线、位标志及多工程 Wwise 对象归属。 |
| `bank_consistency_scan` | Bank 一致性审查 | 内置 `.bnk` · P4 | 检查各平台标准 / High / Low 档位 SoundBank 的覆盖一致性与冗余项，支持企业微信、Bark 与 Webhook 通知。 |
| `file_drop_detect` | 引用关系拖放检测 | 内置 `.bnk` · WWU | 解析 `.bnk` 与 `.wem` 文件，区分内存媒体与流式媒体、反查归属 Wwise 对象并映射 P4 depot 路径。 |
| `find_bank` | ShortID 与 Bank 媒体查询 | WAAPI · WWU | 批量按 ShortID / WEM ID 定位 Wwise 对象，并按平台反查生成后 Bank 内的媒体来源。 |
| `export_list` | 工程数据全量导出 | WAAPI · WWU | 导出工程全部 Event 与 SoundBank 清单（含排除列表）至 CSV 或 XLSX。 |
| `scan_unreferenced` | 冗余音频资源清理 | WAAPI · WWU | 扫描 `Originals/` 目录中未被任何 Work Unit 引用的音频文件，在线模式支持移入备份目录。 |
| `sound_position_preview` | 声源位置模拟预览 | 仅 GUI (WAAPI) | 在 Wwise 中注册临时 Game Object，实时调整 3D 声源位置与运动轨迹进行试听。 |
| `wwu-history` *(独立 CLI)* | SVN 字段历史追溯 | 独立只读 CLI | 按对象 `{GUID}` 与字段名（如 `Inclusion`、`Volume`、`Name`）追溯本地 SVN `.wwu` 的历史修改记录。 |

```powershell
# 版本库差异分析与 SVN 字段历史追溯示例
WATT tools run p4_asset_diff --allow-vcs --yes --params diff.json
WATT wwu-history --file "Actor-Mixer Hierarchy/SFX.wwu" --guid "{OBJ-GUID}" --field Inclusion --allow-vcs --yes
```

---

## 已验证的 Wwise 版本（11 个构建 · 2017.1 – 2026.1）

下表列出样例副本上核验的 Sound 属性与多工具事务。不同工具的操作范围可能更窄。

<details open>
<summary><b>完整 11 构建验证矩阵（Schema 80 → 139 · Bank v125 → v176）</b></summary>

| Wwise 构建 | Schema | 定位属性 | 零延迟属性 | WAAPI 与 WWU 读写回读 | `tools compose` |
|---|---:|---|---|:---:|:---:|
| `2017.1.3.6377` | 80 | `PositioningType` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2017.1.9.6501` | 80 | `PositioningType` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2018.1.11.6987` | 89 | `3DSpatialization` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2019.1.11.7296` | 94 | `3DSpatialization` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2019.2.15.7667` | 97 | `3DSpatialization` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2021.1.14.8108` | 103 | `3DSpatialization` | `IsZeroLantency` | 通过 | 通过（4 工具单事务） |
| `2022.1.18.8567` | 110 | `3DSpatialization` | `IsZeroLatency` | 通过 | 通过（4 工具单事务） |
| `2023.1.19.8928` | 119 | `3DSpatialization` | `IsZeroLatency` | 通过 | 通过（4 工具单事务） |
| `2024.1.3.8749` | 123 | `3DSpatialization` | `IsZeroLatency` | 通过 | 通过（4 工具单事务） |
| `2025.1.13.9318` | 133 | `3DSpatialization` | `IsZeroLatency` | 通过 *(Containers / Bank v172)* | 通过（4 工具单事务） |
| `2026.1.5.9357` | 139 | `3DSpatialization` | `IsZeroLatency` | 通过 *(PropertyContainer / Bank v176)* | 通过（4 工具单事务） |

</details>

[查看验证命令、支持范围和限制](WATT_VERSION_MATRIX.md)。

---

## 自定义工具开发

WATT 采用插件式架构。将新工具放入 `tools/<tool_id>/`（或打包为 `.zip` 通过界面中的**插件管理器**导入），无需修改主程序即可同时在桌面界面、`--web` 与 CLI 中加载：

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
        # 同一份逻辑同时服务于桌面界面、--web 与 CLI，
        # WAAPI 连接、跨版本属性映射、日志、取消状态与多语言翻译由框架注入。
        prop = context.get_property_name("IsZeroLatency")
        return ToolResult(success=True, message=f"Checked {prop}", data={"items": []})
```

完整插件与 CLI 契约开发规范见 [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md)。

---

## 开发与测试

在仓库根目录使用独立虚拟环境。浏览器测试需要本机 Chrome 或 Playwright Chromium。编译安装程序需要 Inno Setup 6，单独生成 ZIP 可加 `--mode zip`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt -r requirements-build.txt
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -rs --tb=short
.\.venv\Scripts\python.exe -m i18n.validator
.\.venv\Scripts\python.exe build_tool.py --cli --output release
```

完成验收的三段版本号正式构建会根据包内程序和 ZIP 自动生成 `latest.json`。请将它与 ZIP、安装包、`install.ps1` 及配套的 SHA-256 清单发布在同一 GitHub 版本标签下。发行包中请保留 `LICENSE`、`NOTICE` 和第三方许可原文。

打包后测试需要单独启用。命令见[版本验证说明](WATT_VERSION_MATRIX.md)。不要将 SDK 镜像、私人工程或构建产物加入源码仓库。

### 相关文档

| 文档 | 内容 |
|---|---|
| [docs/CLI_AGENT_PROTOCOL.md](docs/CLI_AGENT_PROTOCOL.md) | CLI / Agent 完整协议、动作预检与大计划 JSONL 审阅回执 |
| [docs/WATT_SKILL_COMPACT.md](docs/WATT_SKILL_COMPACT.md) | 通用 Agent `SKILL.md` 速查手册与常用调用示例 |
| [docs/AGENT_CAPABILITIES.md](docs/AGENT_CAPABILITIES.md) | 各工具能力边界与读写安全契约 |
| [WATT_VERSION_MATRIX.md](WATT_VERSION_MATRIX.md) | 11 个 Wwise 构建（2017–2026）验收与 Schema 核对记录 |
| [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md) | 新工具插件、i18n 与 CLI 契约开发指南 |

---

## 参与贡献

欢迎提交问题、合并请求、审查规则插件或 Wwise 兼容性报告。

1. Fork 本仓库并创建特性分支。
2. 遵循 [guides/tool_and_cli_development_guide.md](guides/tool_and_cli_development_guide.md) 中的插件接口规范，保持中英文 i18n 同步。
3. 提交前确认离线回归测试全部通过（`pytest -m "not e2e"`）。

## 许可

WATT 按仓库根目录 [LICENSE](LICENSE) 发布（Apache-2.0，版权归 Tencent）。除适用法律要求或书面约定外，本软件按“现状”提供，不附带任何明示或默示担保。具体条款（含责任限制）以 LICENSE 为准，署名见 [NOTICE](NOTICE)。随包组件仍适用各自许可，详见[第三方组件声明](THIRD_PARTY_NOTICES.md)，各版本对应的许可原文在 `WATT.exe` 旁的 `THIRD_PARTY_LICENSES.txt` 中。Wwise Authoring 与 SDK 请单独安装。
