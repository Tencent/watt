# -*- coding: utf-8 -*-
"""版本能力注册表（引擎）。

把「某个 Wwise 版本能不能做某件事」从散落在工具里的 ``if year == ...``
抽成一份声明式矩阵。矩阵数据见 :mod:`watt.core.waapi_compat.matrix`，
本模块只负责解析、比较与运行时覆盖，不含任何版本事实判断。

两类查询：
* 能力查询：``registry.for_version(v).supports(Capability.WAQL)``
* URI 查询：``registry.for_version(v).supports_procedure("ak.wwise.core.object.get")``

运行时探测（``ak.wwise.waapi.getFunctions`` 等）得到的真实 URI 集合可经
``available_procedures`` 注入，覆盖静态矩阵的推断，用于应对
「同一版本号但 WAAPI 被插件/补丁改变」的情况。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, FrozenSet, Mapping, Optional, Sequence, Tuple

from .version import WwiseVersion, parse_version

VersionTuple = Tuple[int, int, int]

#: 只给年份（无 major）时按该年度最后一个正式版解释，避免
#: ``for_version("2021")`` 被 ``since=(2021,1,0)`` 误判为不支持。
#: 2019.2 之后直接跳到 2021.1（Audiokinetic 没有发布 2020 版）。
REPRESENTATIVE_MAJOR = {
    2017: 2,
    2018: 1,
    2019: 2,
    2020: 2,
    2021: 1,
    2022: 1,
    2023: 1,
    2024: 1,
    2025: 1,
    2026: 1,
}


class Capability(str, Enum):
    """WATT 需要按版本区分的能力枚举。

    命名规则：能力域 + 具体行为，全部 snake_case。新增能力必须同时在
    ``matrix.CAPABILITY_MATRIX`` 里给出 since/until 与证据，否则
    ``supports()`` 会按「未知能力 = 不支持」保守处理。
    """

    # 连接与传输
    WAMP_TRANSPORT = "wamp_transport"
    HTTP_TRANSPORT = "http_transport"
    SUBSCRIPTIONS = "subscriptions"

    # 版本与工程信息
    GETINFO_VERSION_OBJECT = "getinfo_version_object"
    GETINFO_VERSION_DISPLAY_NAME = "getinfo_version_display_name"
    GET_PROJECT_INFO = "get_project_info"
    WAAPI_GET_FUNCTIONS = "waapi_get_functions"
    WAAPI_GET_TOPICS = "waapi_get_topics"

    # object.get 查询语法
    WAQL = "waql"
    FROM_ID = "from_id"
    FROM_PATH = "from_path"
    FROM_OFTYPE = "from_oftype"
    FROM_SEARCH = "from_search"
    TRANSFORM_SELECT = "transform_select"
    TRANSFORM_WHERE = "transform_where"
    TRANSFORM_RANGE = "transform_range"
    TRANSFORM_DISTINCT = "transform_distinct"
    TRANSFORM_ANCESTORS = "transform_ancestors"
    TRANSFORM_DESCENDANTS = "transform_descendants"

    # 返回表达式
    RETURN_AT_ACCESSOR = "return_at_accessor"
    RETURN_AT_AT_ACCESSOR = "return_at_at_accessor"
    RETURN_NAMESPACED_PROPERTY = "return_namespaced_property"

    # 写入与批处理
    OBJECT_SET_BULK = "object_set_bulk"
    OBJECT_SET_PROPERTY_PLATFORM = "object_set_property_platform"
    OBJECT_GET_PROPERTY_INFO = "object_get_property_info"
    OBJECT_GET_PROPERTY_AND_REFERENCE_NAMES = "object_get_property_and_reference_names"
    OBJECT_GET_TYPES = "object_get_types"

    # 资源与工程操作
    AUDIO_IMPORT = "audio_import"
    AUDIO_IMPORT_TAB_DELIMITED = "audio_import_tab_delimited"
    SOUNDBANK_GENERATE = "soundbank_generate"
    SOUNDBANK_GET_INCLUSIONS = "soundbank_get_inclusions"
    PROJECT_SAVE = "project_save"
    UNDO_GROUP = "undo_group"
    UI_COMMANDS = "ui_commands"
    PLATFORM_GUID_BARE = "platform_guid_bare"

    # 语法与返回表达式的演进
    TILDE_REFERENCE = "tilde_reference"
    RETURN_QUERY_SYNTAX = "return_query_syntax"
    NO_COLON_ACCESSOR_ALIAS = "no_colon_accessor_alias"
    UNKNOWN_RETURN_PROPERTY_ERROR = "unknown_return_property_error"
    RETURN_AS_ALIAS = "return_as_alias"
    RETURN_CHAINED_ACCESSOR = "return_chained_accessor"
    WAQL_LIST_FUNCTIONS = "waql_list_functions"

    # 各 MAJOR 引入的能力域
    WAAPI_GET_SCHEMA = "waapi_get_schema"
    UI_COMMANDS_GET_COMMANDS = "ui_commands_get_commands"
    AUDIO_IMPORT_BASE64 = "audio_import_base64"
    PLATFORM_SETPROPERTY = "platform_setproperty"
    SOUNDBANK_GENERATED_V2 = "soundbank_generated_v2"
    SOURCE_CONTROL = "source_control"
    OBJECT_SET_WORKUNIT = "object_set_workunit"
    AUDIO_MUTE_SOLO = "audio_mute_solo"
    AUDIO_CONVERT = "audio_convert"
    PROFILER_METERS = "profiler_meters"
    BLEND_CONTAINER = "blend_container"
    CORE_PING = "core_ping"

    # 2025.1 破坏性变更相关
    MEDIA_POOL = "media_pool"
    ROOT_PATH_RENAMED = "root_path_renamed"
    TYPE_PROPERTY_CONTAINER = "type_property_container"
    OBJECT_LIST_INNER_OBJECT = "object_list_inner_object"
    GET_PROJECT_INFO_DEFAULT_WORK_UNITS = "get_project_info_default_work_units"
    PATH_ALIAS_TRANSLATION = "path_alias_translation"

    # 证据冲突与版本特异行为
    WAQL_LEGACY_NAMESPACE = "waql_legacy_namespace"
    RETURN_ACCESSOR_DIGIT_LEADING_FORBIDDEN = "return_accessor_digit_leading_forbidden"
    RETURN_ACCESSOR_FALLBACK_CHAIN = "return_accessor_fallback_chain"
    RETURN_SHORT_ID = "return_short_id"
    GET_PROJECT_INFO_FULL = "get_project_info_full"
    OBJECT_GET_PROPERTY_AND_REFERENCE_NAMES_SAFE = "object_get_property_and_reference_names_safe"
    OBJECT_GET_ATTENUATION_CURVE = "object_get_attenuation_curve"
    EFFECTS_CHAIN_COPY = "effects_chain_copy"
    PROPERTY_ALIASES_2017 = "property_aliases_2017"
    CONCURRENCY_LEGACY_PROPERTY_NAMES = "concurrency_legacy_property_names"


@dataclass(frozen=True)
class CapabilitySpec:
    """一条能力的生效区间。

    ``since`` / ``until`` 为闭区间 ``(year, major, minor)``。
    ``evidence`` 记录事实来源（本地 SDK 文档页、官方文档 URL 或仓库内
    已验证的注释），便于后续复核与更新。
    """

    capability: Capability
    since: VersionTuple = (2017, 0, 0)
    until: Optional[VersionTuple] = None
    evidence: str = ""
    note: str = ""


@dataclass(frozen=True)
class ProcedureSpec:
    """一条 WAAPI URI 的生效区间与降级目标。"""

    uri: str
    since: VersionTuple = (2017, 0, 0)
    until: Optional[VersionTuple] = None
    fallback: Optional[str] = None
    evidence: str = ""
    note: str = ""


@dataclass(frozen=True)
class VersionCapabilities:
    """某个具体版本的能力视图（不可变、可缓存）。"""

    version: WwiseVersion
    specs: Mapping[Capability, CapabilitySpec] = field(default_factory=dict)
    procedures: Mapping[str, ProcedureSpec] = field(default_factory=dict)
    #: 运行时探测得到的 URI 集合；空集合表示「未探测，仅用静态矩阵」。
    available_procedures: FrozenSet[str] = frozenset()
    #: 运行时探测明确不可用的 URI。
    unavailable_procedures: FrozenSet[str] = frozenset()
    probed: bool = False
    #: True 表示 available_procedures 是 getFunctions 给出的**完整**清单；
    #: False 表示只是若干只读探针的部分结果，未列出的 URI 不能判为不支持。
    probe_complete: bool = False

    @property
    def key(self) -> Tuple[int, int, int]:
        """能力比较键；只给年份时按该年度最终正式版解释。"""
        year, major, minor = self.version.sort_key[:3]
        if self.version.major is None:
            major = REPRESENTATIVE_MAJOR.get(year, 1)
        return (year, major, minor)

    def supports(self, capability: Capability) -> bool:
        """该版本是否具备某项能力。未知能力一律按不支持处理。"""
        spec = self.specs.get(capability)
        if spec is None:
            return False
        return spec.since <= self.key and (
            spec.until is None or self.key <= spec.until
        )

    def reason(self, capability: Capability) -> str:
        """返回能力可用/不可用的可读原因，用于日志与 CLI 报错。"""
        spec = self.specs.get(capability)
        if spec is None:
            return f"capability '{capability.value}' is not declared"
        if self.key < spec.since:
            return (
                f"'{capability.value}' requires Wwise {_fmt(spec.since)}, "
                f"connected version is {self.version.display_name or self.version.raw or 'unknown'}"
            )
        if spec.until is not None and self.key > spec.until:
            return f"'{capability.value}' was removed after Wwise {_fmt(spec.until)}"
        return f"'{capability.value}' is available"

    def supports_procedure(self, uri: str) -> bool:
        """该版本是否可调用某 URI。运行时探测结果优先于静态矩阵。"""
        if uri in self.unavailable_procedures:
            return False
        if uri in self.available_procedures:
            return True
        if self.probed and self.probe_complete:
            # getFunctions 给出了完整清单，未列出即不支持。
            return False
        # 仅做了部分特征探测（如 Wwise 2017 无 getFunctions）或未探测时，
        # 其余 URI 仍以静态矩阵为准。
        spec = self.procedures.get(uri)
        if spec is None:
            return False
        return spec.since <= self.key and (
            spec.until is None or self.key <= spec.until
        )

    def fallback_for(self, uri: str) -> Optional[str]:
        """返回某 URI 的替代 URI（若声明了降级目标）。"""
        spec = self.procedures.get(uri)
        return spec.fallback if spec else None

    def declared_procedures(self) -> Sequence[str]:
        return tuple(sorted(self.procedures))

    def as_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version.as_dict(),
            "probed": self.probed,
            "probe_complete": self.probe_complete,
            "probed_procedure_count": len(self.available_procedures),
            "capabilities": {
                cap.value: self.supports(cap) for cap in sorted(self.specs, key=lambda c: c.value)
            },
        }


def _fmt(value: VersionTuple) -> str:
    return ".".join(str(part) for part in value)


class CapabilityRegistry:
    """版本能力查询入口。

    典型用法::

        registry = CapabilityRegistry()
        caps = registry.for_version("2022.1.0.7985")
        if not caps.supports(Capability.WAQL):
            ...  # 退回 ofType + transform

    也可以注入运行时探测结果::

        caps = registry.for_version("2019.2", probe=snapshot)
    """

    def __init__(
        self,
        specs: Optional[Mapping[Capability, CapabilitySpec]] = None,
        procedures: Optional[Mapping[str, ProcedureSpec]] = None,
    ):
        from .matrix import CAPABILITY_MATRIX, PROCEDURE_MATRIX

        self._specs: Mapping[Capability, CapabilitySpec] = (
            CAPABILITY_MATRIX if specs is None else specs
        )
        self._procedures: Mapping[str, ProcedureSpec] = (
            PROCEDURE_MATRIX if procedures is None else procedures
        )
        self._cache: Dict[WwiseVersion, VersionCapabilities] = {}

    def for_version(self, version: Any, *, probe: Any = None) -> VersionCapabilities:
        """返回 ``version`` 的能力视图。

        ``probe`` 可选，接受 :class:`~watt.core.waapi_compat.probe.CapabilitySnapshot`
        或任何带 ``available_procedures`` / ``unavailable_procedures`` 属性的对象。
        """
        parsed = parse_version(version)
        available: FrozenSet[str] = frozenset()
        unavailable: FrozenSet[str] = frozenset()
        probed = False
        probe_complete = False
        if probe is not None:
            probed = True
            probe_complete = bool(getattr(probe, "probe_complete", False))
            raw_available = getattr(probe, "available_procedures", None)
            raw_unavailable = getattr(probe, "unavailable_procedures", None)
            if raw_available:
                available = frozenset(str(u) for u in raw_available)
            if raw_unavailable:
                unavailable = frozenset(str(u) for u in raw_unavailable)

        # A year-only release and an explicit .0 have different capabilities.
        if not probed and parsed in self._cache:
            return self._cache[parsed]

        caps = VersionCapabilities(
            version=parsed,
            specs=self._specs,
            procedures=self._procedures,
            available_procedures=available,
            unavailable_procedures=unavailable,
            probed=probed,
            probe_complete=probe_complete,
        )
        if not probed:
            self._cache[parsed] = caps
        return caps

    def clear_cache(self) -> None:
        self._cache.clear()


#: 进程级共享实例，惰性构造以避开 capabilities <-> matrix 的循环导入。
_DEFAULT_REGISTRY: Optional[CapabilityRegistry] = None


def get_default_registry() -> CapabilityRegistry:
    """返回进程级共享注册表（首次调用时构造）。"""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = CapabilityRegistry()
    return _DEFAULT_REGISTRY
