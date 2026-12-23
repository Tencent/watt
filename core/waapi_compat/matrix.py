# -*- coding: utf-8 -*-
"""版本能力矩阵（数据层）——Wwise 2017.1 → 2026.1。

本文件是**唯一**需要随新 Wwise 版本维护的事实表；引擎
:mod:`watt.core.waapi_compat.capabilities` 不含任何版本判断。

证据优先级（冲突时按此裁定，并在 note 里记录分歧）：

1. ``sdk-doc`` — 仓库 ``docs/`` 下三套官方 Wwise SDK HTML（2017/2019/2022）；
2. ``official`` — Audiokinetic 官方 SDK / release notes / migration guide；
3. ``project`` — WATT 代码里经真机验证过的兼容分支；
4. ``internal-doc`` — ``unverified references`` 的二手整理稿，
   已核实存在错误（把 WAQL 记为 2019+、把 getProjectInfo 与
   soundbank.generate 记为 2022 NEW），**仅作旁证，不作为裁定依据**。

已裁定的关键分歧：

======================  ==============================  ==============================
议题                    内部/代码里的说法                裁定
======================  ==============================  ==============================
WAQL 可用版本           2019+（内部稿）；仅禁 2019    2021.1 引入（官方）。2019 有
                        （agent/targeting.py:60）      独立的 ``ak.wwise.waql.*``，
                                                       不是 object.get 的 waql 参数
``@``/``@@`` 访问器     「2017 不接受 @/@@」           2017.1 起合法（官方示例
                        （clean_redundant 注释）        ``@Volume``）；真实限制是
                                                       2017 不接受数字开头的属性名
``object.set``          2022.1 新增（release notes）   2017 至 2021 实装声明中缺失，
                                                       2022.1 起可用
``getProjectInfo``      2022 NEW（内部稿）             2022.1 起可用（since=V2022_1）。
                                                       完整字段同为 2022.1；default
                                                       Work Unit 在 2025.1
``soundbank.generate``  2022 NEW（内部稿）             2019.2 新增（WG-43889）
======================  ==============================  ==============================

本地函数页的**取样范围**只有三个快照：真 2017.1.9（54 个 URI）、
2019.1.11（89）、2022.1.18（112）；2019.2 / 2021.1 / 2023+ 的函数页
不在已解包目录里。因此「某 URI 只在 2022 快照出现」是**取样内观察**，
不等于「2022 才引入」。精确 since 一律以本地
``docs/WwiseSDK-Windows-2022/whatsnew_*.html`` 的 WG 条目为准：

* WG-34405（2017.2）→ ``waapi.getFunctions/getTopics/getSchema``、
  ``ui.commands.getCommands``
* WG-34940（2018.1）→ ``log.get`` / ``log.itemAdded`` / ``soundbank.generated``
* WG-43889（2019.2）→ ``soundbank.generate``
* WG-32040（2021.1）→ WAQL
* 2022.1 官方迁移页 → ``IsZeroLantency`` / ``originalWavFilePath`` 等重命名

``since`` / ``until`` 为闭区间 ``(year, major, minor)``；用 ``99`` 表示
「该年度所有 minor」，便于表达「到某年为止」。只给年份时按
:data:`~watt.core.waapi_compat.capabilities.REPRESENTATIVE_MAJOR`
解释为该年最终正式版。
"""
from __future__ import annotations

from typing import Dict, Optional

from .capabilities import Capability, CapabilitySpec, ProcedureSpec, VersionTuple

V = VersionTuple

V2017_1 = (2017, 1, 0)
V2017_2 = (2017, 2, 0)
V2018_1 = (2018, 1, 0)
V2019_1 = (2019, 1, 0)
V2019_2 = (2019, 2, 0)
V2021_1 = (2021, 1, 0)
V2022_1 = (2022, 1, 0)
V2023_1 = (2023, 1, 0)
V2024_1 = (2024, 1, 0)
V2025_1 = (2025, 1, 0)


def _cap(
    capability: Capability,
    since: V = V2017_1,
    until: Optional[V] = None,
    evidence: str = "",
    note: str = "",
) -> CapabilitySpec:
    return CapabilitySpec(capability, since=since, until=until, evidence=evidence, note=note)


def _proc(
    uri: str,
    since: V = V2017_1,
    until: Optional[V] = None,
    fallback: Optional[str] = None,
    evidence: str = "",
    note: str = "",
) -> ProcedureSpec:
    return ProcedureSpec(uri, since=since, until=until, fallback=fallback, evidence=evidence, note=note)


CAPABILITY_MATRIX: Dict[Capability, CapabilitySpec] = {
    spec.capability: spec
    for spec in (
        # ---- 连接与传输 --------------------------------------------------
        _cap(
            Capability.WAMP_TRANSPORT,
            evidence="official:WAAPI overview 2017.1; project:core/wapi/discovery.py:25",
            note="WAMP 默认 8080；Wwise 2017 常只启用 HTTP 8090，必须自动回退。",
        ),
        _cap(
            Capability.HTTP_TRANSPORT,
            evidence="project:core/wapi/http_client.py:1",
            note="HTTP POST /waapi；仅部分旧版/配置下启用。",
        ),
        _cap(
            Capability.SUBSCRIPTIONS,
            evidence="project:core/wapi/http_client.py:57",
            note="仅 WAMP 支持 subscribe；HTTP 客户端显式抛错。",
        ),
        # ---- 版本与工程信息 ----------------------------------------------
        _cap(
            Capability.GETINFO_VERSION_OBJECT,
            evidence="sdk-doc:2017 ak_wwise_core_getinfo.html; project:core/wapi/connection_manager.py:618",
            note="2017 的 version 对象缺 displayName，连接层需从顶层 displayName 兜底；"
                 "2024.1 起另有独立 apiVersion 字段。",
        ),
        _cap(
            Capability.GETINFO_VERSION_DISPLAY_NAME,
            since=V2019_1,
            evidence="sdk-doc:2019 ak_wwise_core_getinfo_result_schema.html",
            note="2019.1 起 version 对象内才有 displayName；2017 只有顶层 displayName。",
        ),
        _cap(
            Capability.GET_PROJECT_INFO,
            since=V2022_1,
            evidence="sdk-doc:2022 ak_wwise_core_getprojectinfo.html（2019 与真 2017 快照均无此页）",
            note="本机 2019.2.15、2021.1.14 的 SDK 头文件及接口声明均无此函数，2022.1.18 已有。",
        ),
        _cap(
            Capability.GET_PROJECT_INFO_FULL,
            since=V2022_1,
            evidence="project:tools/p4_asset_diff/tool.py:1128; internal-doc:version_comparison",
            note="WATT 依赖的 platforms / work units 等完整字段按 2022+ 使用。",
        ),
        _cap(
            Capability.GET_PROJECT_INFO_DEFAULT_WORK_UNITS,
            since=V2025_1,
            evidence="official:2025.1 migration; project:tests/test_p4_asset_diff_wwise_lookup.py",
            note="2025.1 起推荐用 getProjectInfo.defaultWorkUnits 拼根路径。",
        ),
        _cap(
            Capability.WAAPI_GET_FUNCTIONS,
            since=V2017_2,
            evidence="official:WG-34405 2017.2 Added getFunctions/getTopics/getSchema;"
                     " sdk-doc:2019.1.11 快照有该页、真 2017.1.9 快照无",
            note="运行时能力探测主入口。仅 Wwise 2017.1（及反射失败时）需要退化为"
                 "静态矩阵 + 只读特征探测；取样快照缺 2017.2，故页面证据看似 2019 才出现。",
        ),
        _cap(Capability.WAAPI_GET_TOPICS, since=V2017_2, evidence="official:WG-34405 2017.2"),
        _cap(Capability.WAAPI_GET_SCHEMA, since=V2017_2, evidence="official:WG-34405 2017.2"),
        _cap(Capability.CORE_PING, since=(2024, 1, 1), evidence="official:2024.1.1 release notes"),
        # ---- 查询语法 -----------------------------------------------------
        _cap(
            Capability.WAQL,
            since=V2021_1,
            evidence="official:WAQL introduced in 2021.1; internal-doc 误记为 2019+",
            note="指 object.get 的 waql 参数。2019.1 的 return 查询语法（WG-39332）"
                 "被内部稿误当成 WAQL；agent/targeting.py:60 只禁 2019 是错的，"
                 "应按 year < 2021 判定。2019 的 ak.wwise.waql.* 是另一套 API。",
        ),
        _cap(
            Capability.WAQL_LEGACY_NAMESPACE,
            since=V2022_1,
            evidence="sdk-doc:2022 ak_wwise_waql_*.html（10 个参考页）",
            note="纠正：2019 SDK 实测 **没有** 任何 waql* 页面；WAQL 参考页首次出现在"
                 " 2022 SDK，且是文档页而非 WAAPI 函数 URI。WAQL 语言本身仍是 2021.1 引入。",
        ),
        _cap(Capability.WAQL_LIST_FUNCTIONS, since=V2023_1, evidence="official:2023.1 release notes"),
        _cap(Capability.FROM_ID, evidence="project:agent/targeting.py:46"),
        _cap(Capability.FROM_PATH, evidence="project:agent/targeting.py:51"),
        _cap(Capability.FROM_OFTYPE, evidence="project:core/wapi/connection_manager.py:580"),
        _cap(Capability.FROM_SEARCH, since=V2017_2, evidence="official:WG-34291 2017.2 transform.search"),
        _cap(Capability.TRANSFORM_SELECT, evidence="project:agent/targeting.py:40"),
        _cap(Capability.TRANSFORM_DESCENDANTS, evidence="project:agent/targeting.py:40"),
        _cap(
            Capability.TRANSFORM_ANCESTORS,
            evidence="project:tools/check_concurrency/tool.py:532",
            note="Wwise 2017 的 ancestors 不含对象自身，需额外补一层。",
        ),
        _cap(
            Capability.TRANSFORM_WHERE,
            evidence="official:WG-34458 2017.1; sdk-doc:2019 options_schema",
            note="2017.1 起支持；platform_unrandomize/tool.py:584 的「2017 不支持 where」"
                 "应理解为 WAQL 风格 where 表达式，而非 transform.where。",
        ),
        _cap(
            Capability.TRANSFORM_RANGE,
            evidence="sdk-doc:真2017 ak_wwise_core_object_get_options_schema.html 已有 range",
            note="真 2017 文档已含 range；p4_asset_diff/wwise_lookup.py:818 的「2017 忽略 range」"
                 "是真机行为差异，不是语法缺失，仍需保留运行时重试。",
        ),
        _cap(
            Capability.TRANSFORM_DISTINCT,
            since=V2019_1,
            evidence="sdk-doc:2019/2022 options_schema；真 2017 快照无 distinct",
            note="官方 2017.1 release notes 提到 distinct，但真 2017 SDK 页面未列出；"
                 "按本地文档保守取 2019.1。",
        ),
        # ---- 返回表达式 ---------------------------------------------------
        _cap(
            Capability.RETURN_AT_ACCESSOR,
            evidence="official:2017.1 object.get 示例 @Volume",
            note="2017.1 起合法。clean_redundant 的注释应理解为「数字开头属性名」受限。",
        ),
        _cap(
            Capability.RETURN_AT_AT_ACCESSOR,
            evidence="sdk-doc:真2017.1.9 object.get options schema 已含 @@ 引用返回",
            note="纠正：``@@`` 自 2017.1.9 就有；2019.1 WG-39332 新增的是"
                 "点号链/别名/查询表达式，不是 ``@`` 或 ``@@`` 本身。",
        ),
        _cap(
            Capability.RETURN_QUERY_SYNTAX,
            since=V2019_1,
            evidence="official:WG-39332 2019.1 Added query syntax support for return options",
            note="指 ``@OutputBus.name`` 点号链、别名与复杂 return 表达式。",
        ),
        _cap(
            Capability.RETURN_CHAINED_ACCESSOR,
            since=V2019_1,
            evidence="official:WG-39332 2019.1",
            note="``@OutputBus.name`` 之类点号链；2017 需用独立查询拼装。",
        ),
        _cap(
            Capability.RETURN_ACCESSOR_DIGIT_LEADING_FORBIDDEN,
            until=(2017, 99, 99),
            evidence="Authoring/Data/Schemas/WwiseAuthoringAPI.json; WAAPI 2017.1.3, 2017.1.9, 2018.1.11",
            note="2017 访问器首字符仅允许字母或下划线。2018.1 已支持 @3DSpatialization。",
        ),
        _cap(
            Capability.RETURN_ACCESSOR_FALLBACK_CHAIN,
            since=V2022_1,
            evidence="project:property_copy/tool.py:1582",
            note="``@Target`` / ``@@Target`` / ``Target`` 逐级回退在旧版语义不同。",
        ),
        _cap(
            Capability.RETURN_SHORT_ID,
            evidence="project: object.get on 2017.1.3 and 2017.1.9",
            note="2017.1 实测可读取 Sound 的 shortId。对象类型不支持时仍需处理缺失字段。",
        ),
        _cap(
            Capability.RETURN_NAMESPACED_PROPERTY,
            evidence="sdk-doc:2017/2019/2022 三套 options_schema 均列出 sound:originalWavFilePath",
            note="纠正：含冒号旧名在 2022 文档中仍作为兼容项出现（56 个文件），不是 2021 后消失；"
                 "只是 2022.1 起推荐 ``originalFilePath``。WATT 2022+ 用新名即可。",
        ),
        _cap(Capability.NO_COLON_ACCESSOR_ALIAS, since=V2021_1, evidence="official:2021.1"),
        _cap(
            Capability.UNKNOWN_RETURN_PROPERTY_ERROR,
            since=V2021_1,
            evidence="official:2021.1",
            note="2021.1 起 return 里写未知属性会抛 WAAPI error，不能靠静默忽略。",
        ),
        _cap(Capability.RETURN_AS_ALIAS, since=V2023_1, evidence="official:2023.1"),
        # ---- 写入与批处理 -------------------------------------------------
        _cap(
            Capability.OBJECT_SET_BULK,
            since=V2022_1,
            evidence="sdk-doc:2022 ak_wwise_core_object_set.html（2017/2019 SDK 均无此页）",
            note="WATT 在旧版逐项 setProperty / setReference 是正确做法；"
                 "此前记作「2017 已有」是误把 2022 文档副本当成 2017。",
        ),
        _cap(Capability.OBJECT_SET_PROPERTY_PLATFORM, since=V2022_1, evidence="official:2022.1"),
        _cap(Capability.PLATFORM_SETPROPERTY, since=V2022_1, evidence="sdk-doc:2022 setProperty platform 参数"),
        _cap(Capability.OBJECT_GET_PROPERTY_INFO, since=V2019_1, evidence="sdk-doc:2019（真 2017 SDK 无此页）"),
        _cap(
            Capability.OBJECT_GET_PROPERTY_AND_REFERENCE_NAMES,
            since=V2019_1,
            evidence="sdk-doc:2019（真 2017 SDK 无此页）",
        ),
        _cap(
            Capability.OBJECT_GET_PROPERTY_AND_REFERENCE_NAMES_SAFE,
            since=V2019_1,
            evidence="project:tools/clean_redundant/tool.py:1453",
            note="WATT 在 2017 上硬禁此 URI（返回不可靠），按 2019+ 使用。",
        ),
        _cap(Capability.OBJECT_GET_TYPES, since=V2019_1, evidence="sdk-doc:2019 ak_wwise_core_object_gettypes"),
        _cap(Capability.OBJECT_GET_ATTENUATION_CURVE, since=V2019_1, evidence="sdk-doc:2019"),
        _cap(Capability.OBJECT_SET_WORKUNIT, since=V2023_1, evidence="official:2023.1"),
        _cap(Capability.EFFECTS_CHAIN_COPY, since=V2022_1, evidence="project:tools/property_copy"),
        _cap(
            Capability.PROPERTY_ALIASES_2017,
            until=(2018, 99, 99),
            evidence="project:property_copy/tool.py:164-172",
            note="2017 需要 6 条属性别名映射。",
        ),
        _cap(
            Capability.CONCURRENCY_LEGACY_PROPERTY_NAMES,
            until=(2021, 99, 99),
            evidence="project:tools/check_concurrency/tool.py:555-566",
            note="MaxSoundPerInstance / 布尔启用位等 2017 专有属性名。",
        ),
        # ---- 资源与工程操作 -----------------------------------------------
        _cap(Capability.AUDIO_IMPORT, evidence="sdk-doc:2017 ak_wwise_core_audio_import"),
        _cap(Capability.AUDIO_IMPORT_TAB_DELIMITED, evidence="sdk-doc:2017"),
        _cap(Capability.AUDIO_IMPORT_BASE64, since=V2017_2, evidence="official:2017.2"),
        _cap(Capability.AUDIO_MUTE_SOLO, since=V2023_1, evidence="official:2023.1"),
        _cap(Capability.AUDIO_CONVERT, since=V2024_1, evidence="official:2024.1"),
        _cap(
            Capability.SOUNDBANK_GENERATE,
            since=V2019_2,
            evidence="official:WG-43889 2019.2 Added ak.wwise.core.soundbank.generate",
            note="本地 2019 SDK 目录是 2019.1 快照（89 个函数），故无该页；"
                 "与 2019.2 新增并不矛盾，取样缺口已记录。",
        ),
        _cap(Capability.SOUNDBANK_GENERATED_V2, since=V2022_1, evidence="official:2022.1"),
        _cap(Capability.SOUNDBANK_GET_INCLUSIONS, evidence="sdk-doc:2017"),
        _cap(Capability.PROJECT_SAVE, evidence="project:tools/auto_group_sfx"),
        _cap(Capability.UNDO_GROUP, evidence="project:tools/base_tool.py"),
        _cap(
            Capability.UI_COMMANDS,
            evidence="project:tools/p4_asset_diff/tool.py:1378",
            note="Wwise 2017 的 UI 命令可能执行成功但不返回响应载荷，不能依赖返回值判断结果。",
        ),
        _cap(Capability.UI_COMMANDS_GET_COMMANDS, since=V2017_2, evidence="official:2017.2"),
        _cap(
            Capability.PLATFORM_GUID_BARE,
            until=(2017, 99, 99),
            evidence="project:tools/platform_unrandomize/tool.py:904",
            note="Wwise 2017 用裸 GUID 校验 platform 参数。",
        ),
        _cap(Capability.SOURCE_CONTROL, since=V2023_1, evidence="official:2023.1"),
        _cap(Capability.PROFILER_METERS, since=V2024_1, evidence="official:2024.1"),
        _cap(Capability.BLEND_CONTAINER, since=V2024_1, evidence="official:2024.1"),
        _cap(
            Capability.TILDE_REFERENCE,
            until=(2017, 1, 99),
            evidence="official:WG-34415 2017.2",
            note="纠正：``~`` → ``@`` 是 Tab Delimited Import / audio.import 里的**引用赋值**"
                 "语法改写，与 object.get 的 return 访问器无关，不要混为一谈。",
        ),
        # ---- 2025.1 破坏性变更 --------------------------------------------
        _cap(Capability.MEDIA_POOL, since=V2025_1, evidence="official:2025.1"),
        _cap(Capability.ROOT_PATH_RENAMED, since=V2025_1, evidence="official:2025.1 migration"),
        _cap(Capability.TYPE_PROPERTY_CONTAINER, since=V2025_1, evidence="official:2025.1 migration"),
        _cap(Capability.OBJECT_LIST_INNER_OBJECT, since=V2025_1, evidence="official:2025.1 migration"),
        _cap(
            Capability.PATH_ALIAS_TRANSLATION,
            since=V2025_1,
            evidence="official:2025.1 migration",
            note="官方自动翻译旧根路径/旧类型名；WATT 仍应主动规范化，避免依赖隐式兼容。",
        ),
    )
}


PROCEDURE_MATRIX: Dict[str, ProcedureSpec] = {
    spec.uri: spec
    for spec in (
        # 反射与信息
        _proc("ak.wwise.core.getInfo", evidence="project:core/wapi/connection_manager.py:569"),
        _proc(
            "ak.wwise.core.getProjectInfo",
            since=V2022_1,
            fallback="ak.wwise.core.getInfo",
            evidence="sdk-doc:2022（2019/真2017 快照无此页）",
        ),
        _proc("ak.wwise.core.ping", since=(2024, 1, 1), evidence="official:2024.1.1"),
        _proc("ak.wwise.waapi.getFunctions", since=V2017_2, evidence="official:WG-34405 2017.2"),
        _proc("ak.wwise.waapi.getTopics", since=V2017_2, evidence="official:WG-34405 2017.2"),
        _proc("ak.wwise.waapi.getSchema", since=V2017_2, evidence="official:WG-34405 2017.2"),
        # object.get 及属性
        _proc("ak.wwise.core.object.get", evidence="project:core/wapi/connection_manager.py:580"),
        _proc("ak.wwise.core.object.getPropertyInfo", since=V2019_1, evidence="sdk-doc:2019"),
        _proc("ak.wwise.core.object.getPropertyAndReferenceNames", since=V2019_1, evidence="sdk-doc:2019"),
        _proc("ak.wwise.core.object.getTypes", since=V2019_1, evidence="sdk-doc:2019"),
        _proc("ak.wwise.core.object.getAttenuationCurve", since=V2019_1, evidence="sdk-doc:2019"),
        _proc("ak.wwise.core.object.setProperty", evidence="project:tools/property_copy/tool.py:1540"),
        _proc("ak.wwise.core.object.setReference", evidence="project:tools/property_copy/tool.py:1540"),
        _proc(
            "ak.wwise.core.object.set",
            since=V2022_1,
            fallback="ak.wwise.core.object.setProperty",
            evidence="sdk-doc:2022（2019 与真 2017 快照均无此页）",
        ),
        _proc("ak.wwise.core.object.create", evidence="project:tools/auto_group_sfx"),
        _proc("ak.wwise.core.object.delete", evidence="project:tools/clean_redundant"),
        _proc("ak.wwise.core.object.move", evidence="project:tools/auto_group_sfx"),
        _proc("ak.wwise.core.object.copy", evidence="project:tools/smart_reference_copy"),
        _proc("ak.wwise.core.object.diff", since=V2022_1, evidence="sdk-doc:2022"),
        _proc("ak.wwise.core.object.pasteProperties", since=V2022_1, evidence="sdk-doc:2022"),
        _proc("ak.wwise.core.object.setWorkunit", since=V2023_1, evidence="official:2023.1"),
        _proc("ak.wwise.core.object.isLinked", since=V2024_1, evidence="official:2024.1"),
        # 音频与 SoundBank
        _proc("ak.wwise.core.audio.import", evidence="sdk-doc:2017"),
        _proc("ak.wwise.core.audio.importTabDelimited", evidence="sdk-doc:2017"),
        _proc("ak.wwise.core.audio.mute", since=V2023_1, evidence="official:2023.1"),
        _proc("ak.wwise.core.audio.solo", since=V2023_1, evidence="official:2023.1"),
        _proc("ak.wwise.core.audio.convert", since=V2024_1, evidence="official:2024.1"),
        _proc(
            "ak.wwise.core.soundbank.generate",
            since=V2019_2,
            evidence="official:WG-43889 2019.2",
        ),
        _proc("ak.wwise.core.soundbank.getInclusions", evidence="sdk-doc:2017"),
        _proc("ak.wwise.core.soundbank.setInclusions", evidence="sdk-doc:2017"),
        _proc("ak.wwise.core.mediaPool.get", since=V2025_1, evidence="official:2025.1"),
        _proc("ak.wwise.core.mediaPool.getFields", since=V2025_1, evidence="official:2025.1"),
        # 工程、撤销、日志、UI
        _proc("ak.wwise.core.project.save", evidence="project:tools/auto_group_sfx"),
        _proc("ak.wwise.core.undo.beginGroup", evidence="project:tools/base_tool.py"),
        _proc("ak.wwise.core.undo.endGroup", evidence="project:tools/base_tool.py"),
        _proc("ak.wwise.core.log.get", since=V2018_1, evidence="official:2018.1"),
        _proc("ak.wwise.ui.commands.execute", evidence="project:tools/p4_asset_diff/tool.py:1378"),
        _proc("ak.wwise.ui.commands.getCommands", since=V2017_2, evidence="official:2017.2"),
        _proc("ak.wwise.ui.getSelectedObjects", evidence="project:tools/export_list"),
        _proc("ak.wwise.debug.enableAsserts", since=V2019_1, evidence="sdk-doc:2019"),
        _proc("ak.wwise.core.profiler.getMeters", since=V2024_1, evidence="official:2024.1"),
        _proc("ak.wwise.core.blendContainer.addTrack", since=V2024_1, evidence="official:2024.1"),
        _proc("ak.wwise.core.sourceControl.getStatus", since=V2023_1, evidence="official:2023.1"),
    )
}
