# -*- coding: utf-8 -*-
"""Wwise 版本属性映射（向后兼容入口）。

本文件历史上是唯一映射表，且与 ``core/wapi/wwise_version.py`` 内容重复。
现在统一由 :mod:`watt.core.waapi_compat.properties` 提供数据，这里只保留
原有公开 API（``WWISE_VERSION_PROPERTIES`` / ``get_property_name`` /
``get_version_properties`` / ``_version_key``），确保既有调用方与测试不变。

需要完整版本能力查询时，请改用新适配层::

    from watt.core.waapi_compat import get_default_registry, Capability
    caps = get_default_registry().for_version("2024.1")
    caps.supports(Capability.WAQL)
"""
from __future__ import annotations

from typing import Optional

from watt.core.waapi_compat.properties import (
    WWISE_VERSION_PROPERTIES,
    get_property_name,
    get_version_properties,
    legacy_profile_from_raw,
)


def _version_key(version: str) -> str:
    """把任意版本字符串映射到旧的三档键（保留历史行为）。

    2017/2018 -> '2017'；2019/2020/2021 -> '2019'；其余（含 2022+ 与
    无法识别）-> '2022'。
    """
    return legacy_profile_from_raw(version)


def get_property_name_compat(version: str, property_key: str) -> Optional[str]:
    """显式转发，供需要区分新旧入口的调用方使用。"""
    return get_property_name(version, property_key)


__all__ = [
    "WWISE_VERSION_PROPERTIES",
    "get_property_name",
    "get_version_properties",
    "get_property_name_compat",
    "_version_key",
]
