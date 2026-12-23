# WATT 的 Agent 调用边界

参见 [CLI 协议](CLI_AGENT_PROTOCOL.md)、[音频工具示例](AUDIO_TOOLS.md)和[版本验证](../WATT_VERSION_MATRIX.md)。

## 决策建议

**查询、分析和计划按业务动作独立调用，写入按需要共同成功或恢复的范围执行。** 保留 GUI 常用流程，也允许 Agent 复用相同实现。一次调用可处理一批目标。大型工程中，逐对象重启 CLI、遍历所有 WWU 或发起单条 WAAPI 请求会重复付出加载和连接开销。

| 谁负责 | 应承担的工作 |
|---|---|
| Agent | 把需求分成目标、筛选条件和策略，选择工具，汇总证据，提出修改建议，列出待确认项 |
| WATT 的查询与分析 | 解析对象和引用，区分精确匹配、多义、缺证和截断，返回 GUID、作用范围、来源与稳定的行标识 |
| WATT 的执行器 | 重新解析目标，验证权限、工程身份和受支持版本，检查原值与冲突，执行受支持的写入，回读，报告失败和恢复状态 |

举例，收到「这批脚步声响度不一，顺便检查 Streaming」时，可以先让 `event_audio_query` 批量反查 WAV，留下明确的 Sound GUID。再用 `check_loudness` 区分文件实测和静态增益，用 `check_streaming` 预览。需要同时看多个配置项时，改用 `smart_review_suite` 一次审查。**响度偏离阈值不能直接推出应该把 Volume 清零。** Agent 可推荐保留、调整或转人工试听。具体可执行行由对应工具提供。

## 已核查的接口

在独立运行目录中执行 `tools list`，逐个执行 `tools describe`，核对工具实现和参数验证。23 个注册工具中，22 个有原生 CLI，18 个声明 WAAPI 和 WWU 双后端。10 个声明离线可修复，其中 9 个可在限定条件下写工程，另一个 `check_mono` 转换 WAV。这些数值按工具去重，不代表所有模式都能写入，也不代表所有版本已经实测。

每次调用前以当前程序的 `cli_capabilities`、参数 schema 和 `write_recipe` 为准。22 个 CLI 示例均通过各自的参数校验。无授权的执行预检会拦截 P4 读取。示例中的 GUID、目录和连接仍须替换或配置。

| 工具 | 可单独请求的动作 | 关键边界 |
|---|---|---|
| `event_audio_query` | Event、WAV、UE 路径的批量正反查 | 双后端只读，UE 名称只能提供候选 |
| `check_loudness` | RMS、LUFS、峰值、静态增益、实播采集 | 工程只读。实播限在线，另需确认和播放权限，会保留本地 WAV |
| `check_bus` | 解析有效总线路由或仅查直连 | 双后端只读 |
| `check_concurrency` | 检查自身和祖先的并发限制 | 双后端只读 |
| `export_list` | 导出工程对象清单 | 双后端读取工程，输出报告 |
| `find_bank` | 批量定位 ShortID 或媒体归属 | WWU 只读。在线选中对象另需执行授权 |
| `check_empty_structures` | 找空结构、入边和待核验项 | WWU 只读。在线仅删除通过验证的无引用叶子 |
| `scan_unreferenced` | 核对 Originals 与已引用文件 | 总是扫描全工程。WWU 只读。在线移动文件需完整覆盖和文件权限 |
| `add_note` | 预览和写入备注 | 双后端可写，WWU 限支持的 Sound |
| `check_positioning` | 按匹配条件检查定位属性 | 双后端可写，范围受对象及属性限制 |
| `check_streaming` | 解析 Event 范围、检查和修复流式属性 | 双后端的 Event 范围都只读。用明确的 Sound 重新预览才可修复 |
| `check_volume` | 查非零推子和预览归零 | 双后端可写，和响度测量分开判断 |
| `check_mono` | 检查通道、共享源和转换计划 | 双后端可转换原 WAV，需要核对所有权和备份 |
| `clean_redundant` | 找单子项容器、提升 Sound 和修正引用 | 双后端可写。在线失败需检查部分修改，离线有事务恢复 |
| `platform_unrandomize` | 查候选并按平台选定保留的 Sound | 在线只读，须重新生成 WWU 计划才可写 Inclusion |
| `property_copy` | 在线/离线 `inspect` 只读查属性、`set` 直接设值、比较与复制（11 个构建共 104 个 Sound 属性名，离线可选 91 个非定位字段，按版本筛选） | 双后端可写。在线 `absorb` 默认只采集；`set`/`apply` 支持 live_plan_id 与 WWU 原子事务。定位类属性仍由 `check_positioning` 专管 |
| `tools compose` | 将 `check_volume`、`check_positioning`、`check_streaming`、`property_copy (set/apply)`、`add_note` 合并为单次预览 + 单事务原子提交 | 仅限 WWU 离线后端。自动做跨步骤冲突检测（含 `CROSS_STEP_CONFLICT` 与不变量校验），支持单次 `plan_id` 确认与 `recover` 恢复 |
| `smart_reference_copy` | 查引用、分析模板、生成清单、复制结构（支持 `template_event` 显式消歧） | 在线可复制。离线 scan、analyze 只读，wizard、generate、clone 支持受限的整包执行 |
| `smart_review_suite` | 合并四类审查，按行预览和执行 | 双后端限音量、Streaming 与 Zero Latency，Bus 与并发只报告 |
| `auto_group_sfx` | 已有 Sound 的编号分组 | 只走在线，创建容器与按选项移动已有对象 |
| `bank_consistency_scan` | 本地或 P4 平台覆盖核查 | 读取 P4 和发送异常通知分别授权 |
| `file_drop_detect` | 批量检查交付文件和媒体映射 | CLI 支持 Bank 详情与 depot 映射。交互定位和删除保留在 GUI |
| `p4_asset_diff` | 工作区差异、指定版本差异、历史查询 | CLI 读取版本库需要 `--allow-vcs --yes`。版本对按历史证据解释 |
| `sound_position_preview` | 实时空间试听 | 保留 GUI，未开放 CLI |

## 为什么保留综合审查

* 音量、总线、流媒体、并发都能独立调用。只关注单项时直接调用对应工具。综合审查提供统一范围、规则开关、共用报告和选行修复，适合固定流程。
* WWU 预览检查 `plan.changes`、`plan.coverage` 和 `plan.unverified`。未核验项阻断执行。确认后使用同一请求和 `behavior.plan_id`、`behavior.selected_ids`、`--apply`，在同一事务内核对选中和未选中的属性。
* 在线审查可用 `behavior.live_plan_id` 绑定预览。发起执行仍需要写入授权。WAAPI 撤销组和回读无法提供进程中断后的离线日志恢复保证。
* 不同工具的结果可以汇总成一份供人阅读的建议。不能合并多个工具的授权 ID 或把 Agent 编辑过的 JSON 直接当成可写计划。修改同一批文件后，后续工具应基于新状态重新预览。
* 创建随机容器、Sound、音源、Play、Event、Bank 收录和对应文件存在共同引用。允许单独分析模板、导出清单和修改参数。实际写入仍以一份经过验证的包执行，避免留下半条引用链。
