# WATT 工具与 CLI 开发指导文档

> 适用对象：接入 WATT 项目的工具开发者、维护者、自动化/Agent 调用方。
>
> 文档目标：让开发者基于现有生产级工具完成新工具开发、GUI 接入、CLI/Agent 接入、权限门禁、结果导出与提交前自检。
>
> 重要约定：旧 `docs/` 目录后续弃用。新增或更新开发规范时优先维护 `guides/`。

## 1. 开发者需要先理解的项目模型

WATT 的工具系统不是脚本集合，而是一个面向 GUI、插件和 CLI/Agent 的统一工具运行框架。工具作者应始终按同一套核心契约开发：

- `tools/<tool_id>/tool.py` 定义工具类。
- `@register_tool` 注册工具元数据。
- `BaseTool` 提供 WAAPI、日志、取消、导出、i18n、GUI/CLI 兼容能力。
- `ToolResult` 描述结构化执行结果。
- `ToolManager` 负责创建独立工具实例。
- `agent/` 目录提供 CLI/Agent headless runtime。

核心源码入口：

| 位置 | 作用 |
| --- | --- |
| `app_main.py` | GUI 应用初始化、日志、主题、主窗口启动 |
| `__main__.py` | `python -m watt` 入口，按参数分发 GUI 或 CLI |
| `tools/base_tool.py` | 工具基类、GUI/CLI 统一契约 |
| `tools/registry.py` | 工具注册器与 `@register_tool` |
| `tools/manager.py` | 工具实例创建和上下文注入 |
| `tools/utils.py` | `ToolResult`、WAAPI helper、undo helper |
| `agent/cli.py` | CLI 命令解析与 JSON 输出入口 |
| `agent/runner.py` | Headless 工具发现、描述和执行 |
| `agent/runtime.py` | Headless runtime、WAAPI 连接、上下文组装 |
| `agent/permissions.py` | CLI 权限门禁 |
| `agent/schemas.py` | CLI JSON envelope 与 `ToolResult` 序列化 |
| `agent/artifacts.py` | CLI artifact 输出管理 |
| `agent/targeting.py` | CLI target 解析 |
| `agent/dialogs.py` | Headless 对话框兼容层 |

## 2. 推荐阅读的生产级工具

项目内已有生产级工具，接入开发者应优先阅读这些工具，而不是依赖单独的示例工具。

| 工具 | 路径 | 推荐学习点 | 注意事项 |
| --- | --- | --- | --- |
| `check_bus` | `tools/check_bus/tool.py` | 只读检查、扫描范围参数、WAAPI 查询、`run()` + 壳渲染 `ToolResult` | `execute(page)` 是薄封装；Web 壳在 `_gui_renders_result` 且 `supports_cli()` 时直接调 `run()` |
| `add_note` | `tools/add_note/tool.py` | 参数面板、参数快照、写操作、undo group、导出报告 | 写操作接入 CLI 时必须走 `PermissionPolicy.require_write()`，不能只依赖 GUI 确认弹窗 |
| `check_empty_events` | `tools/check_empty_events/tool.py` | 典型只读检查工具结构 | 可作为批量扫描工具参考 |
| `check_streaming` | `tools/check_streaming/tool.py` | 检查 + 明细输出 + 导出类工具 | CLI 模式应避免阻塞式文件对话框 |
| `export_list` | `tools/export_list/tool.py` | 导出类工具 | CLI 模式应统一走 artifact 输出 |
| `auto_group_sfx` | `tools/auto_group_sfx/tool.py` | 批处理/写操作类工具 | 必须明确 dry-run、apply-fix 与权限边界 |

阅读顺序建议：

1. 先读 `check_bus`：理解最基本的注册、WAAPI 查询、日志和参数面板。
2. 再读 `add_note`：理解参数快照、写入、undo group 和确认流程。
3. 再读 `agent/cli.py`、`agent/runner.py`：理解工具如何被 CLI 发现、描述和运行。
4. 最后读 `tools/base_tool.py` 中 `run()`、`get_cli_capabilities()`、`get_param_schema()`、`validate_params()`。

## 3. 新工具目录结构

新工具默认放在 `tools/<tool_id>/` 下：

```text
tools/<tool_id>/
├── __init__.py
├── tool.py
├── ui/
│   └── index.html
├── i18n/
│   ├── zh.json
│   └── en.json
└── resources/
    └── icons/
        └── my_tool.svg
```

最低要求：

- `__init__.py` 必须导入 `tool.py`，确保注册装饰器被执行。
- `tool.py` 必须定义一个继承 `BaseTool` 的工具类。
- 参数面板放在 `ui/index.html`，使用项目现有 HTML/CSS 组件与 `data-param` 绑定。
- 用户可见文本必须进入 i18n。
- 支持 CLI 的工具必须提供 CLI 能力声明和参数说明。

推荐 `__init__.py`：

```python
"""Tool package entry."""

from .tool import MyTool

__all__ = ["MyTool"]
```

## 4. 工具注册规范

所有工具使用 `@register_tool` 注册。注册信息是 GUI、CLI、插件管理和工具发现的统一元数据来源。

推荐结构：

```python
from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult


@register_tool(
    tool_id="my_tool",
    display_name="tool.my_tool.name",
    description="tool.my_tool.desc",
    help_key="tool.my_tool.help",
    category="smart_detect",
    order=100,
    icon="resources/icons/my_tool.svg",
    icon_theme_aware=True,
)
class MyTool(BaseTool):
    """Short English description."""
```

注册字段要求：

| 字段 | 要求 |
| --- | --- |
| `tool_id` | 全局唯一，使用小写 snake_case，与目录名一致 |
| `display_name` | i18n key，不直接写用户可见文本 |
| `description` | i18n key，不直接写用户可见文本 |
| `help_key` | i18n key，用于帮助入口 |
| `category` | 使用现有分类，新增分类需同步维护显示配置 |
| `order` | 同分类内排序值，避免随意插入导致 UI 抖动 |
| `icon` | 使用工具目录内的 SVG 相对路径；单色图标可设置 `icon_theme_aware=True` |

不推荐：

```python
@register_tool(
    tool_id="TestTool",
    display_name="检查工具",
    description="这个工具用于检查",
)
```

原因：

- `tool_id` 不符合 snake_case。
- 用户可见文本没有进入 i18n。
- 元数据不利于 CLI/Agent 稳定消费。

## 5. 工具类标准结构

新工具推荐按以下顺序组织方法：

```python
class MyTool(BaseTool):
    _auto_fix_excluded = True
    _cli_supported = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_mutates_project = False
    _cli_can_export = True
    _cli_can_fix = False

    def __init__(self):
        super().__init__()
        self._reset_state()

    def reset(self):
        super().reset()
        self._reset_state()

    def build_params_from_gui(self, page=None) -> dict:
        ...

    def get_params_snapshot(self) -> dict:
        ...

    def apply_params_snapshot(self, params: dict) -> None:
        ...

    def execute(self, page):
        ...

    def run(self, params, context):
        ...

    def validate_params(self, params: dict) -> tuple[bool, str]:
        ...

    def get_param_schema(self) -> dict:
        ...

    def get_cli_capabilities(self) -> dict:
        ...

    def _run_core(self, config: dict, target_objects: list[dict], page=None):
        ...
```

核心原则：

- 规范入口是 `run(params, context)`。GUI 壳和 CLI 都调用它，业务逻辑只写一次（`_run_core`）。
- 共用 `run()` 的工具在兼容入口 `execute(page)` 中调用 `self.run_from_gui(page)`。GUI 和 CLI 的 `ToolContext` 通过 `WwiseToolRuntime.build_tool_context()` 绑定当前连接。
- 自定义面板可设置 `_gui_uses_run=True` 和 `_gui_renders_result=False`，共用 `run()` 并自行处理预览、确认和结果展示。
- 真正业务逻辑放入 `_run_core(...)` 或其他纯业务私有方法。
- 每次执行前清理工具实例状态，避免跨执行污染。

## 6. Web UI 开发规范

### 6.1 `ui/index.html`

每个工具的参数面板是独立 HTML 片段，由 WebView2 壳加载。新工具应复用现有控件、样式和事件绑定，不引入另一套桌面控件框架。

最小示例：

```html
<div class="sentence">
  <span data-i18n="my_tool_param_prefix">检查</span>
  <select data-param="scope">
    <option value="selection" selected data-i18n="scope_selected">选中对象</option>
    <option value="project" data-i18n="scope_project">整个工程</option>
  </select>
</div>
```

要求：

- 用户可见文本使用 `data-i18n`，并补齐中英文翻译。
- 参数控件使用 `data-param`，通过壳提供的参数读取机制传给 Python。
- 不在 HTML 中执行 WAAPI 查询或放入耗时业务逻辑。
- 复杂交互参考同类型生产工具的 `ui/index.html`，不要直接引用主窗口私有字段。

参考：`tools/check_bus/ui/index.html`、`tools/add_note/ui/index.html`。

### 6.2 `execute(page)` 与参数映射

对实现原生 `run()` 的工具，直接调用 `execute(page)` 的旧调用方可使用以下适配器：

```python
def execute(self, page):
    return self.run_from_gui(page)
```

Web 壳会直接调用支持 CLI 且使用通用结果表的工具的 `run()`。例如 `property_copy` 使用自定义面板，通过 `_gui_uses_run=True` 加入同一执行路径。此时 `build_params_from_gui(page)` 负责读取面板动作和参数，面板继续处理自己的展示和确认。尚未迁移的自定义面板和仅支持 GUI 的工具继续使用 `execute(page)`。

注意：

- 不要在 Python 后台线程直接操作 DOM；通过壳提供的日志、进度和结果接口更新界面。
- 不要在工具内部创建未经上下文管理的长期线程。
- 可取消任务必须周期性调用 `self.is_cancelled()`。

### 6.3 参数快照

`build_params_from_gui()` 应输出与 CLI 一致的 `target`、`tool_params` 和 `behavior` 结构。需要保存/恢复面板状态时，实现 `get_params_snapshot()` 与 `apply_params_snapshot()`，并让它们读写可序列化的 Python 参数模型。

```python
def build_params_from_gui(self, page=None) -> dict:
    snapshot = self.get_params_snapshot()
    return {
        "target": {"mode": "selection"},
        "tool_params": {
            "content": snapshot.get("content", ""),
            "include_descendants": bool(snapshot.get("include_descendants", False)),
        },
        "behavior": {"apply_fix": bool(self.auto_fix)},
    }
```

用途：

- 让调度器保存和恢复参数。
- 让 Web UI 与 CLI 共用同一份参数契约。
- 降低两种入口的参数分叉风险。

## 7. CLI / Agent 开发规范

### 7.1 命令入口

当前 CLI 入口由 `agent/cli.py` 提供，常用命令：

```bash
python -m watt doctor --json
python -m watt tools list --json
python -m watt tools describe check_bus --json
python -m watt tools run check_bus --params params.json --json
python -m watt tools run check_bus --params-json "{\"target\":{\"mode\":\"selection\"}}" --json
```

入口行为：

- `python -m watt` 或 `python -m watt gui` 启动 GUI。
- `python -m watt doctor` 进入 CLI 诊断。
- `python -m watt tools ...` 进入 CLI 工具接口。
- CLI stdout 必须保持 JSON；工具内部 `print()` 噪声会被转发到 stderr，但新代码仍不应依赖 `print()`。

### 7.2 CLI 能力声明

`BaseTool` 默认不支持 CLI。支持 CLI 的工具必须显式声明能力。可以优先使用类属性配合 `BaseTool.get_cli_capabilities()`，只有需要补充特殊字段时才覆写方法。

推荐类属性：

```python
_cli_supported = True
_cli_contract_version = "1.0"
_cli_mode = "native"  # unsupported | legacy_adapter | native
_cli_migration_status = "ready"  # not_started | partial | ready
_cli_read_only = True
_cli_mutates_project = False
_cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
_cli_can_export = True
_cli_can_fix = False
```

推荐覆写：

```python
def get_cli_capabilities(self) -> dict:
    capabilities = super().get_cli_capabilities()
    capabilities.update({
        "requires_wwise": True,
    })
    return capabilities
```

不支持 CLI 的工具必须显式说明：

```python
def supports_cli(self) -> bool:
    return False


def get_cli_capabilities(self) -> dict:
    capabilities = super().get_cli_capabilities()
    capabilities.update({
        "cli_supported": False,
        "unsupported_reason": "This tool requires interactive GUI preview.",
    })
    return capabilities
```

注意：

- `supports_cli()` 和 `supports_scheduled()` 是两个不同概念。
- 不要用 `supports_scheduled()` 代替 CLI 能力判断。
- 实时预览、必须人工选择文件、必须阻塞弹窗确认的工具默认不应声明 CLI-ready。

### 7.3 CLI 参数协议

推荐 CLI 参数结构：

```json
{
  "target": {
    "mode": "selection"
  },
  "tool_params": {
    "include_descendants": false
  },
  "output": {
    "export_csv": true,
    "artifact_dir": ".watt-agent/artifacts"
  },
  "behavior": {
    "dry_run": true,
    "apply_fix": false,
    "auto_export": true
  },
  "timeout_sec": 300
}
```

保留字段：

| 字段 | 用途 |
| --- | --- |
| `target` | 目标对象范围 |
| `tool_params` | 工具私有参数 |
| `output` | 输出和 artifact 选项 |
| `behavior` | 执行行为，如 `dry_run`、`apply_fix`、`auto_export` |
| `timeout_sec` | 工具级协作式超时秒数，工具长循环应周期性检查取消状态 |

工具私有参数必须优先放入 `tool_params`。`BaseTool._extract_tool_params()` 当前兼容顶层额外字段，但新工具文档和调用方都应使用 `tool_params`。

### 7.4 `get_param_schema()`

支持 CLI 的工具必须让 `tools describe <tool_id>` 能输出可读的参数说明。

推荐：

```python
def get_param_schema(self) -> dict:
    schema = super().get_param_schema()
    schema["properties"]["tool_params"] = {
        "type": "object",
        "description": "Tool-specific options.",
        "properties": {
            "include_descendants": {
                "type": "boolean",
                "default": False,
                "description": "Include descendants of target objects.",
            }
        },
        "required": [],
        "additionalProperties": False,
    }
    return schema
```

要求：

- 每个字段写 `type`。
- 有默认值就写 `default`。
- 枚举值写 `enum`。
- 文档文本使用英文，便于 Agent 和外部工具消费。
- 不要把运行时字段写进 `tool_params`。

### 7.5 `validate_params(params)`

`validate_params()` 在真正连接 Wwise 和执行工具前运行，用于快速失败。

推荐：

```python
def validate_params(self, params: dict) -> tuple[bool, str]:
    if not isinstance(params, dict):
        return False, "Params must be a JSON object."

    tool_params = params.get("tool_params", {})
    if not isinstance(tool_params, dict):
        return False, "tool_params must be an object."

    mode = params.get("target", {}).get("mode", "selection")
    if mode not in {"selection", "project", "ids", "paths", "waql"}:
        return False, f"Unsupported target mode: {mode}"

    return True, ""
```

要求：

- 不在 `validate_params()` 中做 WAAPI 查询。
- 不在 `validate_params()` 中修改项目。
- 错误信息使用英文，便于 CLI/Agent 消费。
- 参数缺失时优先给出可恢复错误。

### 7.6 `run(params, context)`

`run(params, context)` 是规范执行入口（GUI 壳与 CLI 共用）。

默认 `BaseTool.run()` 是迁移期 adapter，会：

1. 从 `params` 提取 `tool_params`。
2. 调用 `apply_params_snapshot(tool_params)`。
3. 在 `behavior.apply_fix=true` 且 headless 时要求写权限。
4. 调用旧的 `execute(page)`。

默认 adapter 只用于迁移和兼容验证，不代表工具已经 CLI-ready。正式支持 CLI 的工具应显式 `_cli_supported = True`，并覆写 `run()`，避免读取 Web UI 状态或弹交互式对话框。

推荐结构：

```python
def run(self, params, context):
    tool_params = params.get("tool_params", {}) if isinstance(params, dict) else {}
    target = params.get("target", {"mode": "selection"})
    objects = context.tool_context.target_resolver.resolve(target)
    config = self._build_config_from_params(tool_params)
    return self._run_core(config, objects, page=None, context=context)
```

要求：

- 不读取 `self._param_xxx` 等 Web UI 参数状态。
- 不弹阻塞式文件或确认对话框。
- 使用 `context.log(...)` 或 `self.log(..., page=None)` 输出日志。
- 写操作必须使用 `context.permission_policy`。
- 导出产物优先使用 `context.artifacts` 或返回带 `items` 的 `ToolResult` 交给 runtime 处理。

## 8. Target 目标解析规范

CLI target 结构由 `agent/targeting.py` 负责解析。工具作者应把 target 当成运行时输入，不要自行发明新的 target 协议。

推荐 target：

```json
{"mode": "selection"}
```

```json
{"mode": "project"}
```

```json
{"mode": "ids", "ids": ["{GUID}"]}
```

```json
{"mode": "paths", "paths": ["\\Actor-Mixer Hierarchy\\Default Work Unit\\SFX"]}
```

```json
{"mode": "waql", "query": "$ from type Sound"}
```

工具声明 `supports_targets` 时，只列出真正测试过的模式。

## 9. 结果返回与导出规范

### 9.1 `ToolResult`

工具执行结果应优先返回 `ToolResult`：

```python
return ToolResult(
    success=True,
    message="Check completed.",
    items=issues,
    headers=["Name", "Path", "Reason"],
    row_func=lambda item: [item["name"], item["path"], item["reason"]],
    filename_base="MyTool_Report",
    can_fix=False,
)
```

字段说明：

| 字段 | 用途 |
| --- | --- |
| `success` | 业务执行是否成功 |
| `message` | 简短结果消息 |
| `items` | 明细对象列表 |
| `headers` | 导出/CLI 表格列名 |
| `row_func` | 明细对象转行数据 |
| `filename_base` | 默认导出文件名 |
| `can_fix` | 是否有修复动作 |
| `fix_callback` | GUI 修复回调，CLI 不应依赖它 |

### 9.2 CLI JSON 输出

`agent/schemas.py` 会把 `ToolResult` 序列化成标准 JSON：

```json
{
  "ok": true,
  "command": "tools run",
  "tool_id": "check_bus",
  "run_id": "20260506-161200-check_bus",
  "message": "Tool completed.",
  "duration_ms": 1234,
  "success": true,
  "summary": {
    "items": 3,
    "fix_available": false
  },
  "headers": ["Name", "Path", "Reason"],
  "items": [],
  "artifacts": [],
  "logs": []
}
```

失败输出：

```json
{
  "ok": false,
  "error": {
    "code": "WAAPI_CONNECT_FAILED",
    "message": "Cannot connect to Wwise. Please ensure Wwise is running and WAAPI is enabled.",
    "recoverable": true
  },
  "logs": []
}
```

要求：

- stdout 只输出 JSON。
- 大量明细优先写 artifact，不要无限塞入 `items`。
- 导出类工具必须提供稳定的 `headers` 和 `row_func`。
- GUI 的保存文件对话框不能作为 CLI 的唯一导出路径。

## 10. 写操作与权限门禁

写操作包括但不限于：

- 修改 Wwise 对象属性。
- 新建、移动、删除 Wwise 对象。
- 批量导入音频。
- 修改 Notes、Bus、RTPC、Switch、State、Event Action。
- 执行 VCS 命令。
- 写入非 artifact 目录文件。
- 控制播放或 SoundEngine 状态。

### 10.1 能力声明

写操作工具必须声明：

```python
_cli_read_only = False
_cli_mutates_project = True
_cli_can_fix = True
```

### 10.2 CLI 授权条件

CLI 写 Wwise / 写磁盘默认是 dry-run。真实修改只需要：

```bash
python -m watt tools run add_note --params params.apply.json --apply
```

`--apply` 等价于授权 Wwise 写入、文件系统写入、确认（`--yes`）、关闭 dry-run，并把 `behavior.apply_fix=true`。

VCS 仍需额外的 `--allow-vcs --yes`；播放仍需 `--allow-playback`。

未授权时应返回 `PERMISSION_DENIED`（`error.hint` 会指向 `--apply`），而不是静默跳过或弹 GUI 对话框。

高级拆分旗标 `--allow-write --yes --no-dry-run` 仍可用，但不作为推荐入口。

### 10.3 工具内部门禁

推荐：

```python
def run(self, params, context):
    behavior = params.get("behavior", {}) if isinstance(params, dict) else {}
    apply_fix = bool(behavior.get("apply_fix", False))

    if apply_fix:
        context.permission_policy.require_write("This tool updates Wwise object notes.")

    return self._run_core(..., apply_fix=apply_fix, context=context)
```

### 10.4 Undo Group

写 Wwise 时必须使用 undo group，并放在 `try/finally` 中关闭。

推荐：

```python
undo_helper = self.begin_undo_group("My Tool Operation")
try:
    for obj in objects:
        self.call_waapi("ak.wwise.core.object.setNotes", {...})
finally:
    if undo_helper:
        undo_helper.end_group("My Tool Operation")
```

参考：`tools/add_note/tool.py` 的 `execute_update()`。

## 11. WAAPI 调用规范

工具内 WAAPI 调用优先使用 `BaseTool` 提供的方法：

| 方法 | 用途 |
| --- | --- |
| `safe_call_waapi(...)` | 查询类或允许失败的调用，失败返回 `None` |
| `call_waapi(...)` | 必须成功的调用，失败抛出异常 |
| `get_selected_objects()` | 获取当前选择，支持上下文注入 |
| `begin_undo_group(...)` | 写操作 undo group |
| `self._context.get_property_name(...)` | Wwise 版本差异属性名映射 |

要求：

- 查询失败要能跳过或返回结构化错误。
- 写操作失败要记录对象名和路径。
- 循环内支持 `self.is_cancelled()`。
- 版本差异属性不要硬编码，优先通过上下文映射。
- 不要直接创建新的 WAAPI client 绕过上下文。

## 12. 线程与取消规范

项目线程规范：

- 使用项目现有任务协调器或执行上下文管理任务。
- 禁止工具直接启动不受管理的后台线程。
- 线程间 UI 更新必须通过项目 Signal 或框架提供的日志/进度接口。
- 长循环必须周期性检查 `self.is_cancelled()`。

工具内推荐：

```python
for index, obj in enumerate(objects):
    if self.is_cancelled():
        self.log(self.t("task_cancelled"), page)
        return None

    self.update_progress(index + 1, len(objects), page)
```

执行结束或提前退出时，应恢复进度：

```python
self.update_progress(0, 0, page)
```

## 13. i18n 规范

用户可见文本必须进入 i18n。

要求：

- 新增 key 必须同时补 `i18n/zh/` 和 `i18n/en/`，或工具私有 `i18n/zh.json` 和 `i18n/en.json`。
- 代码中使用 `self.t(...)` 或项目 i18n helper。
- `display_name`、`description`、`help_key` 使用 i18n key。
- 日志、对话框、按钮、参数标签、导出表头都应可翻译。

推荐 key 命名：

```text
tool.<tool_id>.name
tool.<tool_id>.desc
tool.<tool_id>.help
<tool_id>_title
<tool_id>_scope_selection
<tool_id>_scope_project
<tool_id>_header_name
<tool_id>_header_path
```

CLI schema 的 `description` 建议使用英文，因为它主要给 Agent、脚本和外部自动化工具消费。

## 14. 日志规范

工具内使用 `self.log(...)`，不要使用裸 `print()`。

推荐：

```python
self.log(self.t("found_count", len(objects), "objects"), page)
```

要求：

- GUI 下日志进入工具页面。
- CLI 下日志进入 JSON `logs` 字段或 stderr 捕获。
- 错误日志应包含对象名、路径和失败原因。
- 大量重复日志应做节流，避免 CLI 输出过大。

应用入口和全局日志由 `LogManager` 管理，工具作者通常不需要直接创建新的日志管理器。

## 15. HTML/CSS 与 UI 风格规范

工具作者通常不需要修改应用全局样式。确需新增样式时遵守：

- 复用 Web 壳现有 CSS 变量、控件类和布局，不另建桌面控件样式。
- 不要在工具内硬编码大面积颜色；颜色应随亮色/暗色主题切换。
- 优先复用现有 HTML 组件和项目 SVG 图标。
- 新增面板要检查窄窗口、长文本和中英文布局。
- 新增自定义样式要同时验证亮色和暗色主题。

## 16. 插件与内置工具提交规范

### 16.1 内置工具

内置工具放在 `tools/<tool_id>/`，并由工具注册器发现。

提交前确认：

- 目录名、`tool_id`、类名语义一致。
- `__init__.py` 导入工具类。
- i18n key 完整。
- GUI 可执行。
- CLI `tools list` 能看到。
- CLI `tools describe` 能看到能力声明和 schema。

### 16.2 插件工具

插件工具应尽量遵守同样结构。插件包要求：

- ZIP 顶层是一个插件目录。
- 插件目录包含 `__init__.py`。
- 工具模块导入时会触发 `@register_tool`。
- 插件不要修改全局路径或猴子补丁核心模块。
- 插件内依赖需要明确说明，避免污染主程序运行环境。

## 17. 生产工具 CLI-ready 改造建议

现有生产工具可分批改造。

### 17.1 只读检查类

候选：

- `check_bus`
- `check_empty_events`
- `check_empty_structures`
- `check_mono`
- `check_loudness`

改造重点：

- 补 `get_cli_capabilities()`。
- 补 `get_param_schema()`。
- 补 `validate_params()`。
- 将 GUI scope 参数抽成 config。
- 覆写 `run()`，避免读取 Web UI 参数状态。
- 返回 `ToolResult`，不要只通过 GUI 对话框输出。

### 17.2 导出类

候选：

- `export_list`
- `check_streaming`
- `check_concurrency`

改造重点：

- 返回带 `items`、`headers`、`row_func` 的 `ToolResult`。
- CLI 大文件输出走 artifact。
- GUI 导出对话框和 CLI artifact 分离。

### 17.3 写操作类

候选：

- `add_note`
- `auto_group_sfx`
- `clean_redundant`
- `property_copy`
- `smart_reference_copy`

改造重点：

- 声明 `_cli_read_only = False`、`_cli_mutates_project = True`、`_cli_can_fix = True`。
- dry-run 先输出计划，不修改项目。
- `apply_fix=true` 时要求权限。
- 写操作用 undo group。
- CLI 不弹确认对话框。

### 17.4 不适合 CLI 的工具

实时预览、复杂交互、必须人工操作的工具应明确不支持 CLI。

改造重点：

- `supports_cli()` 返回 `False`。
- `get_cli_capabilities()` 提供 `unsupported_reason`。
- `tools describe` 能解释为什么不能运行。

## 18. 开发者自检命令

### 18.1 检查 CLI runtime

```bash
python -m watt doctor --json
```

预期：

- 输出合法 JSON。
- 能报告当前 runtime 状态。
- Wwise 未启动时也应结构化返回，不应崩溃。

### 18.2 查看工具列表

```bash
python -m watt tools list --json
```

检查：

- 新工具出现在列表中。
- `tool_id` 正确。
- `cli_supported` 与工具声明一致。
- `category` 和 `order` 符合预期。

### 18.3 查看工具描述

```bash
python -m watt tools describe <tool_id> --json
```

检查：

- 有 `cli_capabilities`。
- 有 `param_schema`。
- schema 能解释所有必需参数。
- 不支持 CLI 的工具有 `unsupported_reason`。

### 18.4 执行只读工具

```bash
python -m watt tools run <tool_id> --params-json "{\"target\":{\"mode\":\"selection\"}}" --json
```

检查：

- Wwise 未连接时返回 `WAAPI_CONNECT_FAILED`。
- Wwise 已连接时返回 `ok=true` 或业务级失败。
- stdout 是合法 JSON。

### 18.5 执行写操作权限拒绝测试

```bash
python -m watt tools run <tool_id> --params params.apply.json --json
```

预期：

- 返回 `ok=false`。
- 错误码为 `PERMISSION_DENIED`。
- 不修改 Wwise 项目。

### 18.6 执行写操作授权测试

```bash
python -m watt tools run <tool_id> --params params.apply.json --apply
```

预期：

- 只有 `behavior.apply_fix=true` 时才写入。
- undo group 正常关闭。
- 返回结构化 JSON。
- 不弹 GUI 对话框。

## 19. Code Review 清单

提交新工具或改造工具前，开发者和 reviewer 应逐项检查。

### 19.1 注册与目录

- [ ] 工具目录名与 `tool_id` 一致。
- [ ] `__init__.py` 正确导入工具类。
- [ ] 使用 `@register_tool`。
- [ ] `display_name`、`description`、`help_key` 是 i18n key。
- [ ] `category` 和 `order` 符合现有分类。

### 19.2 Web UI

- [ ] `ui/index.html` 只负责面板与交互，不做耗时业务操作。
- [ ] `build_params_from_gui()` 与 CLI 参数契约一致。
- [ ] `execute(page)` 不依赖主窗口私有字段。
- [ ] 参数控件文本走 i18n。
- [ ] 长循环支持取消。
- [ ] 进度结束后复位。

### 19.3 CLI

- [ ] 支持 CLI 的工具显式声明 `get_cli_capabilities()` 或类属性。
- [ ] 不支持 CLI 的工具显式给出 `unsupported_reason`。
- [ ] 有 `get_param_schema()`。
- [ ] 有 `validate_params()`。
- [ ] CLI-ready 工具覆写 `run()`；默认 `BaseTool.run()` 仅作为迁移期 adapter。
- [ ] `run()` 不读取 Web UI 参数状态。
- [ ] `run()` 不弹 GUI 阻塞对话框。

### 19.4 WAAPI 与权限

- [ ] 查询使用 `safe_call_waapi()` 或 `call_waapi()`。
- [ ] 写操作声明 `_cli_mutates_project = True`。
- [ ] CLI 写操作调用 `PermissionPolicy.require_write()`。
- [ ] 文件写入调用 `require_filesystem()`，artifact 输出除外。
- [ ] VCS 调用调用 `require_vcs()`。
- [ ] 播放控制调用 `require_playback()`。
- [ ] 写操作使用 undo group，并在 `finally` 中关闭。

### 19.5 结果与导出

- [ ] 返回 `ToolResult` 或明确说明为什么返回 `None`。
- [ ] 导出类工具提供 `items`、`headers`、`row_func`。
- [ ] CLI 输出不依赖 GUI 文件保存对话框。
- [ ] 大量结果优先 artifact。

### 19.6 i18n、日志、风格

- [ ] 新增中文和英文翻译 key。
- [ ] 用户可见文本不硬编码在注册元数据中。
- [ ] 工具内不用裸 `print()`。
- [ ] 不直接使用 `threading.Thread`。
- [ ] UI 样式符合亮色/暗色主题。

## 20. 常见错误与修正方式

### 20.1 工具能在 GUI 跑，但 CLI 失败

常见原因：

- `run()` 读取了 Web UI 参数状态。
- CLI 参数没有映射到面板参数快照。
- 工具弹出了交互式对话框。
- 没有返回 `ToolResult`。

修正：

- 把业务逻辑抽到 `_run_core(...)`。
- `run(params, context)` 调用 `_run_core(...)`；`execute(page)` 若存在则只做 `build_params_from_gui` → `run`。
- CLI 使用 `tool_params` 构造 config。
- CLI 通过 `ToolResult` 或 artifact 输出。

### 20.2 `tools describe` 没有参数说明

原因：没有覆写 `get_param_schema()`。

修正：为 `tool_params` 补 schema，列出字段类型、默认值和枚举。

### 20.3 写操作绕过 dry-run

原因：工具内部没有检查 `behavior.apply_fix` 和 `PermissionPolicy`。

修正：

- dry-run 只返回计划。
- apply-fix 前调用 `context.permission_policy.require_write(...)`。
- 命令行加 `--apply`（或等价的高级拆分旗标）。

### 20.4 CLI stdout 被污染

原因：工具或依赖使用 `print()`。

修正：使用 `self.log(...)`，必要时让 CLI 捕获噪声到 stderr，但不要把 `print()` 当成正式日志渠道。

### 20.5 i18n key 缺失

原因：只补了中文或只补了英文。

修正：新增 key 时同时补齐 `zh` 和 `en`，并运行 i18n 校验脚本或人工检查。

## 21. 新工具推荐落地流程

1. 确定工具类型：只读检查、导出、写操作、实时交互。
2. 阅读同类型生产工具。
3. 创建 `tools/<tool_id>/`。
4. 写 `@register_tool` 和 `BaseTool` 子类。
5. 实现 GUI 参数面板和 `execute(page)`。
6. 抽取 `_run_core(...)`。
7. 实现 `run(params, context)`。
8. 实现 `get_cli_capabilities()`。
9. 实现 `get_param_schema()`。
10. 实现 `validate_params()`。
11. 补齐中英文 i18n。
12. GUI 手动执行一次。
13. CLI 执行 `tools list`、`tools describe`、`tools run`。
14. 写操作执行权限拒绝测试和授权测试。
15. 按 Code Review 清单自查。

## 22. 维护者建议

为了让后续接入更稳定，维护者应逐步推进：

- 将所有生产工具标注 CLI 能力。
- 将只读检查类工具优先改造成真正 CLI-ready。
- 将导出类工具统一到 `ToolResult` + artifact。
- 将写操作统一到 dry-run + permission policy + undo group。
- 新增工具默认要求 `tools describe` 输出可被 Agent 使用。
- 不再维护旧 `docs/` 中的工具开发规范，统一更新 `guides/`。

## 23. CLI/Agent 修复实施路线

当前 CLI/Agent 接入应按“先防误报，再硬化框架，再迁移工具，最后建立回归门禁”的顺序推进。维护者和工具作者应按以下阶段落地，避免未完成改造的 GUI 工具被误判为可被 Agent 稳定调用。

### 23.1 阶段 0：CLI-ready 显式 opt-in

目标：让 `tools list` 和 `tools describe` 不再把未完成改造的工具标成正式 CLI-ready。

要求：

- `BaseTool.supports_cli()` 默认返回 `False`。
- 支持 CLI 的工具必须显式声明 `_cli_supported = True`。
- CLI 能力中必须区分 `cli_mode`：`unsupported`、`legacy_adapter`、`native`。
- CLI 能力中必须包含 `contract_version` 和 `migration_status`。
- 不适合 CLI 的工具必须给出 `unsupported_reason`。
- `legacy_adapter` 只用于迁移期，不代表生产级 CLI-ready。

推荐声明：

```python
_cli_supported = True
_cli_contract_version = "1.0"
_cli_mode = "native"
_cli_migration_status = "ready"
_cli_read_only = True
_cli_mutates_project = False
_cli_can_export = True
_cli_can_fix = False
```

### 23.2 阶段 1：CLI 框架硬化

目标：统一参数错误、权限错误、业务错误、日志和超时语义，让 Agent 可以稳定判断失败原因。

必须完成：

- `--params` 和 `--params-json` 都必须解析为 JSON object。
- `HeadlessToolRunner.run_tool()` 必须在连接 WAAPI 前完成 preflight。
- preflight 必须校验 `target.mode` 是否在工具声明的 `supports_targets` 内。
- `behavior.apply_fix=true` 且工具会修改项目时，必须先执行权限门禁，再连接 WAAPI。
- `ToolExecutionError` 必须映射为结构化 CLI 错误，不能落成 `INTERNAL_ERROR`。
- CLI runtime 必须接入工具日志，确保 `self.log(...)` 能进入 JSON `logs`。
- `timeout_sec` 至少实现协作式取消语义，长循环工具应周期性检查取消状态。

### 23.3 阶段 2：迁移代表性生产工具

目标：形成开发者可以直接参考的生产级样板，而不是额外维护示例工具。

优先迁移：

- `check_bus`：只读检查类样板。
- `find_bank`：参数校验类样板。
- `add_note`：写操作权限类样板。

每个样板工具必须具备：

- 显式 CLI 能力声明。
- `get_param_schema()`。
- `validate_params()`。
- 覆写 `run(params, context)`。
- 返回 `ToolResult` 或 artifact。
- 不读取 Web UI 参数状态，不弹阻塞式交互对话框。

### 23.4 阶段 3：批量迁移现有工具

目标：按工具类型逐步推广成熟模式。

推荐顺序：

1. 只读检查类：优先返回结构化 `ToolResult`。
2. 导出类：统一走 artifact，不依赖交互式文件对话框。
3. 写操作类：统一 dry-run、apply-fix、权限、undo group。
4. 实时交互类：明确不支持 CLI 并提供原因。

任何工具不得只因为能通过默认 `execute(page)` 运行就声明为 `native`。

### 23.5 阶段 4：验收与回归门禁

目标：防止后续工具再次出现“声明支持 CLI，但实际不可稳定调用”的问题。

最低验收：

- `python -m watt doctor --json` 输出合法 JSON。
- `python -m watt tools list --json` 能准确显示 `cli_supported`。
- `python -m watt tools describe <tool_id> --json` 能显示能力和 schema。
- 参数错误返回 `PARAM_ERROR`。
- 不支持 CLI 返回 `TOOL_UNSUPPORTED`。
- 未授权写操作返回 `PERMISSION_DENIED`。
- 工具业务错误返回 `TOOL_FAILED` 或 `PARAM_ERROR`，不返回 `INTERNAL_ERROR`。
- stdout 不被工具日志污染。

## 24. 最低合格标准

一个新工具至少应满足：

- GUI 可用。
- 能被 `tools list` 发现。
- `tools describe <tool_id>` 有合理输出。
- 支持 CLI 时，`tools run <tool_id>` 可结构化返回。
- 不支持 CLI 时，能说明原因。
- 写操作有权限门禁。
- 用户可见文本有中英文 i18n。
- 不直接创建线程。
- 不污染 CLI stdout。

满足以上标准后，工具才适合合入主分支或分发给其他开发者使用。
