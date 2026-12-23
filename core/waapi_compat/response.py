# -*- coding: utf-8 -*-
"""WAAPI 响应字段名归一化。

离线官方 SDK 文档显示，``ak.wwise.core.object.get`` 的 ``options.return``
**请求名**与**响应对象字段名**并不是同一套命名法，且随版本变化：

==========  ==============================  ==================================
版本        请求 accessor                    响应对象里的字段名
==========  ==============================  ==================================
2017        ``sound:originalWavFilePath``   ``sound_originalWavFilePath``（下划线）
2019        ``sound:originalWavFilePath``   ``sound:originalWavFilePath``（冒号）
2022+       ``originalFilePath``            ``originalFilePath`` / 扁平驼峰
==========  ==============================  ==================================

WATT 现有工具把两者混用（例如拿请求名去读响应），在老版本上会静默取到
``None``。本模块提供统一读取入口，让工具只认逻辑名。

另含 2022.1 的属性重命名（WG-54050 等）：
``IsZeroLantency`` → ``IsZeroLatency``、
``originalWavFilePath`` → ``originalFilePath``、
``convertedWemFilePath`` → ``convertedFilePath``。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Tuple

from .version import parse_version

#: 响应/属性旧名 -> 逻辑名。跨版本通用，按最长前缀精确匹配。
LEGACY_FIELD_ALIASES: Dict[str, str] = {
    "sound_originalWavFilePath": "originalFilePath",
    "sound:originalWavFilePath": "originalFilePath",
    "originalWavFilePath": "originalFilePath",
    "sound_convertedWemFilePath": "convertedFilePath",
    "sound:convertedWemFilePath": "convertedFilePath",
    "convertedWemFilePath": "convertedFilePath",
    "IsZeroLantency": "IsZeroLatency",
    "isZeroLantency": "IsZeroLatency",
    "MaxSoundPerInstance": "MaxSoundPerInstance",
}

#: 按档位列出某逻辑字段在响应里可能出现的键（优先级从高到低）。
RESPONSE_FIELD_CANDIDATES: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "originalFilePath": {
        "2017": ("originalFilePath", "sound_originalWavFilePath", "sound:originalWavFilePath", "originalWavFilePath"),
        "2019": ("originalFilePath", "sound:originalWavFilePath", "sound_originalWavFilePath", "originalWavFilePath"),
        "2022": ("originalFilePath", "originalWavFilePath", "sound:originalWavFilePath", "sound_originalWavFilePath"),
    },
    "convertedFilePath": {
        "2017": ("convertedFilePath", "sound_convertedWemFilePath", "convertedWemFilePath"),
        "2019": ("convertedFilePath", "sound:convertedWemFilePath", "convertedWemFilePath"),
        "2022": ("convertedFilePath", "convertedWemFilePath", "sound:convertedWemFilePath"),
    },
    "IsZeroLatency": {
        "2017": ("IsZeroLatency", "IsZeroLantency", "isZeroLantency"),
        "2019": ("IsZeroLatency", "IsZeroLantency", "isZeroLantency"),
        "2022": ("IsZeroLatency", "IsZeroLantency", "isZeroLantency"),
    },
}


def normalize_response_field(field: str) -> str:
    """把响应字段名归一化为逻辑名；未登记的字段原样返回。"""
    if not isinstance(field, str):
        return field
    # 访问器前缀与链式后缀（如 @Volume.name）不参与别名匹配
    stripped = field.lstrip("@")
    if stripped in LEGACY_FIELD_ALIASES:
        prefix = field[: len(field) - len(stripped)]
        return prefix + LEGACY_FIELD_ALIASES[stripped]
    return field


def normalize_response_object(
    obj: Mapping[str, Any],
    *,
    recursive: bool = True,
) -> Dict[str, Any]:
    """返回一份字段名归一化后的新字典（不修改入参）。

    若归一化后与已有键冲突，保留原值优先（不覆盖显式的新版字段）。
    """
    result: Dict[str, Any] = {}
    for key, value in obj.items():
        target = normalize_response_field(key)
        if recursive and isinstance(value, Mapping):
            value = normalize_response_object(value, recursive=True)
        elif recursive and isinstance(value, list):
            value = [
                normalize_response_object(item, recursive=True)
                if isinstance(item, Mapping)
                else item
                for item in value
            ]
        # An explicit canonical field can follow its alias on the wire. Keep
        # both original values so callers can reject contradictory evidence.
        if key == target or target not in result:
            result[target] = value
        if target != key and key not in result:
            result[key] = value
    return result


def get_response_field(
    version: Any,
    obj: Mapping[str, Any],
    logical_field: str,
    default: Any = None,
) -> Any:
    """按版本从响应对象里读取逻辑字段，自动尝试该版本所有可能的键名。

    ``normalize_response_object`` 之后调用也可以，但本函数对「调用方直接
    拿到原始 WAAPI 响应」的场景更省事，且不产生额外字典。
    """
    if not isinstance(obj, Mapping):
        return default
    profile = parse_version(version).profile
    candidates = RESPONSE_FIELD_CANDIDATES.get(logical_field, {}).get(profile)
    keys: Iterable[str] = candidates or (logical_field,)
    for key in keys:
        if key in obj:
            return obj[key]
    # 兜底：扫描归一化后相等的任意键
    for key, value in obj.items():
        if normalize_response_field(key) == logical_field:
            return value
    return default


def response_field_candidates(version: Any, logical_field: str) -> Tuple[str, ...]:
    """返回该版本某逻辑字段可能的响应键名，便于日志与诊断。"""
    profile = parse_version(version).profile
    return RESPONSE_FIELD_CANDIDATES.get(logical_field, {}).get(profile, (logical_field,))
