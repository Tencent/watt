# -*- coding: utf-8 -*-
"""WATT WAAPI 全版本适配层（Wwise 2017-2026）。

公开入口::

    from watt.core.waapi_compat import (
        parse_version, get_default_registry, Capability,
        resolve_property, adapt_call, probe_capabilities, compat_report,
    )

    caps = get_default_registry().for_version("2022.1.0.7985")
    if not caps.supports(Capability.WAQL):
        ...

分层：
* :mod:`version`      — 版本归一化
* :mod:`matrix`       — 版本能力/URI 事实数据（唯一需随新版本维护的文件）
* :mod:`capabilities` — 能力查询引擎
* :mod:`properties`   — 属性名解析（含旧 API 兼容）
* :mod:`procedures`   — 调用降级与执行
* :mod:`probe`        — 运行时能力探测与诊断报告
"""
from __future__ import annotations

from .capabilities import (
    Capability,
    CapabilityRegistry,
    CapabilitySpec,
    ProcedureSpec,
    VersionCapabilities,
    get_default_registry,
)
from .probe import (
    CapabilitySnapshot,
    compat_report,
    format_report,
    probe_capabilities,
)
from .procedures import (
    AdaptedCall,
    UnsupportedProcedure,
    adapt_call,
    call_compat,
)
from .properties import (
    PROPERTY_SPECS,
    WWISE_VERSION_PROPERTIES,
    UnsupportedProperty,
    get_property_name,
    get_version_properties,
    property_keys,
    resolve_property,
)
from .naming import (
    BUS_NAME_ALIASES_2025,
    INNER_OBJECT_ACCESSORS_2025,
    INNER_OBJECT_TYPES_2025,
    ROOT_PATH_ALIASES_2025,
    TYPE_NAME_ALIASES_2025,
    TYPE_NAME_ALIASES_2026,
    denormalize_object_path,
    is_2025_or_newer,
    is_inner_object_type,
    naming_report,
    normalize_object_path,
    normalize_type_name,
    path_candidates,
    type_candidates,
    unwrap_inner_object,
)
from .response import (
    LEGACY_FIELD_ALIASES,
    RESPONSE_FIELD_CANDIDATES,
    get_response_field,
    normalize_response_field,
    normalize_response_object,
    response_field_candidates,
)
from .version import (
    MAX_SUPPORTED_YEAR,
    MIN_SUPPORTED_YEAR,
    SUPPORTED_YEARS,
    UNKNOWN_VERSION,
    WwiseVersion,
    legacy_profile,
    normalize_year,
    parse_version,
)

__all__ = [
    # version
    "WwiseVersion",
    "parse_version",
    "normalize_year",
    "legacy_profile",
    "SUPPORTED_YEARS",
    "MIN_SUPPORTED_YEAR",
    "MAX_SUPPORTED_YEAR",
    "UNKNOWN_VERSION",
    # capabilities
    "Capability",
    "CapabilityRegistry",
    "CapabilitySpec",
    "ProcedureSpec",
    "VersionCapabilities",
    "get_default_registry",
    # properties
    "WWISE_VERSION_PROPERTIES",
    "PROPERTY_SPECS",
    "UnsupportedProperty",
    "get_property_name",
    "get_version_properties",
    "resolve_property",
    "property_keys",
    # procedures
    "AdaptedCall",
    "UnsupportedProcedure",
    "adapt_call",
    "call_compat",
    # probe
    "CapabilitySnapshot",
    "probe_capabilities",
    "compat_report",
    "format_report",
    # response
    "LEGACY_FIELD_ALIASES",
    "RESPONSE_FIELD_CANDIDATES",
    "normalize_response_field",
    "normalize_response_object",
    "get_response_field",
    "response_field_candidates",
    # naming (2025.1)
    "ROOT_PATH_ALIASES_2025",
    "TYPE_NAME_ALIASES_2025",
    "TYPE_NAME_ALIASES_2026",
    "BUS_NAME_ALIASES_2025",
    "INNER_OBJECT_ACCESSORS_2025",
    "INNER_OBJECT_TYPES_2025",
    "is_2025_or_newer",
    "normalize_object_path",
    "denormalize_object_path",
    "path_candidates",
    "normalize_type_name",
    "type_candidates",
    "unwrap_inner_object",
    "is_inner_object_type",
    "naming_report",
]
