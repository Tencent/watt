# -*- coding: utf-8 -*-
"""Wwise 版本属性映射（``core.wapi`` 命名空间下的兼容入口）。

历史上本文件是 ``core/wwise_version.py`` 的一份逐字拷贝，两份表各自维护，
容易出现漂移。现统一转发到 :mod:`watt.core.wwise_version`，
数据真源在 :mod:`watt.core.waapi_compat.properties`。

保留此文件是为了不破坏 ``webui/runtime.py`` 等直接
``from watt.core.wapi.wwise_version import get_property_name`` 的调用方。
"""
from __future__ import annotations

from watt.core.wwise_version import (  # noqa: F401
    WWISE_VERSION_PROPERTIES,
    _version_key,
    get_property_name,
    get_property_name_compat,
    get_version_properties,
)

__all__ = [
    "WWISE_VERSION_PROPERTIES",
    "get_property_name",
    "get_version_properties",
    "get_property_name_compat",
    "_version_key",
]
