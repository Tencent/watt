# WATT 国际化 (i18n) 结构

WATT 的本地化资源分为两类：

- **框架级文本**：只放在 `i18n/zh/` 与 `i18n/en/`，用于应用框架、导航、设置、连接、通用按钮和通用状态消息。
- **工具级文本**：每个工具自己维护，放在 `tools/<tool_id>/i18n/zh.json` 与 `tools/<tool_id>/i18n/en.json`。

旧的全局工具文件 `tool-*.json` 与 `tools-common.json` 已移除；工具名称、描述、帮助文案、参数文案和运行日志都应由工具目录自己提供。

## 目录结构

```text
i18n/
├── zh/
│   ├── categories.json
│   ├── common.json
│   ├── connection.json
│   ├── messages.json
│   ├── navigation.json
│   ├── scheduler.json
│   ├── settings.json
│   └── svn_review.json
├── en/
│   └── ... 与 zh/ 保持同名文件
├── loader.py
├── translator.py
├── validator.py
└── README.md

tools/
└── <tool_id>/
    ├── __init__.py
    ├── tool.py
    └── i18n/
        ├── zh.json
        └── en.json
```

## 归属规则

- **框架级 key**：应用框架共享的 UI 或状态，例如 `btn_confirm`、`nav_home`、`connected_to_wwise`、`task_completed`。
- **工具级 key**：任何只服务于单个工具的文案，例如 `tool.check_volume.name`、`check_volume_title`、`property_copy_apply_btn`。
- **共享命名空间**：所有 key 最终注册到同一个翻译表，因此 key 必须全局唯一。
- **新增工具**：不得再向 `i18n/zh/` 或 `i18n/en/` 添加工具私有 key，必须放入工具自己的 `i18n/` 目录。

## 加载机制

1. 应用启动时，`TranslationLoader` 只加载 `i18n/<lang>/*.json` 中的框架级文本。
2. `ToolRegistry` 自动发现 `tools/<tool_id>/` 后，加载该工具的 `i18n/*.json` 并注册到全局翻译器。
3. 开发环境和 PyInstaller 打包环境都会加载工具目录里的本地化文件。
4. 用户插件同样可以通过插件目录内的 `i18n/zh.json` 与 `i18n/en.json` 提供自己的文本。

## 工具本地化示例

`tools/my_tool/i18n/zh.json`：

```json
{
  "tool.my_tool.name": "我的工具",
  "tool.my_tool.desc": "工具描述",
  "tool.my_tool.help": "工具使用说明",
  "my_tool_execute_btn": "执行"
}
```

`tools/my_tool/i18n/en.json`：

```json
{
  "tool.my_tool.name": "My Tool",
  "tool.my_tool.desc": "Tool description",
  "tool.my_tool.help": "Tool usage guide",
  "my_tool_execute_btn": "Execute"
}
```

## 校验

运行：

```bash
python -m i18n.validator
```

校验内容包括：

- `i18n/zh/` 与 `i18n/en/` 框架级 key 是否一致。
- 每个 `tools/<tool_id>/i18n/zh.json` 与 `en.json` 是否一致。
- 框架级文件中是否残留工具私有 key。
- 是否存在空翻译值。

## 开发规范

- 代码中只使用 i18n key，不硬编码展示文本。
- 工具显示名使用 `tool.<tool_id>.name`。
- 工具描述使用 `tool.<tool_id>.desc`。
- 工具帮助使用 `tool.<tool_id>.help`。
- 工具运行文案使用 `<tool_id>_<purpose>` 前缀。
- 修改或新增翻译后必须执行 `python -m i18n.validator`。

---

**维护者**：WATT 开发团队
**最后更新**：2026-02-08
