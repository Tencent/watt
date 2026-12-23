# -*- coding: utf-8 -*-
"""按 Wwise 版本解析 Wwise 对象属性/引用名。

历史背景：旧 ``core/wwise_version.py`` 只有 8 个键、3 个档位，而且
``core/wapi/wwise_version.py`` 是它的一份重复拷贝。工具里另有若干
绕过映射表的硬编码（如 ``check_positioning`` 直接用 ``3DSpatialization``）。
本模块把这些规则收拢到一处，同时**原样保留**旧 API 的三个导出符号，
确保既有测试与第三方调用不受影响。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional

from .version import WwiseVersion, parse_version

#: 旧档位键（与 core/wwise_version.py 完全一致，勿改顺序或值）。
#:
#: 注意：这里存的是**请求时 options.return 用到的属性/引用名**，不是响应
#: 对象里的字段名。官方 SDK 文档显示响应字段名有三套命名法（2017 下划线 /
#: 2019 冒号 / 2022 扁平），见 :mod:`watt.core.waapi_compat.response`。
#: 三档的值因向后兼容原因保持历史原样，不要「顺手修正」。
WWISE_VERSION_PROPERTIES: Dict[str, Dict[str, str]] = {
    "2017": {
        # IsZeroLantency 是 2017/2019 的官方原名，不是拼写错误；
        # 2022.1 (WG-54050) 才重命名为 IsZeroLatency。
        "IsZeroLatency": "IsZeroLantency",
        "IsStreamingEnabled": "IsStreamingEnabled",
        "OverridePositioning": "OverridePositioning",
        "PositioningType": "PositioningType",
        "originalFilePath": "sound:originalWavFilePath",
        "Volume": "Volume",
        "OutputBus": "OutputBus",
        "OverrideOutput": "OverrideOutput",
    },
    "2019": {
        "IsZeroLatency": "IsZeroLantency",
        "IsStreamingEnabled": "IsStreamingEnabled",
        "OverridePositioning": "OverridePositioning",
        "PositioningType": "PositioningType",
        "3DSpatialization": "3DSpatialization",
        "originalFilePath": "sound:originalWavFilePath",
        "Volume": "Volume",
        "OutputBus": "OutputBus",
        "OverrideOutput": "OverrideOutput",
    },
    "2022": {
        "IsZeroLatency": "IsZeroLatency",
        "IsStreamingEnabled": "IsStreamingEnabled",
        "OverridePositioning": "OverridePositioning",
        "PositioningType": "PositioningType",
        "3DSpatialization": "3DSpatialization",
        "originalFilePath": "originalFilePath",
        "Volume": "Volume",
        "OutputBus": "OutputBus",
        "OverrideOutput": "OverrideOutput",
    },
}


@dataclass(frozen=True)
class PropertySpec:
    """一个逻辑属性在各档位下的真实名字。"""

    key: str
    by_profile: Dict[str, str]
    evidence: str = ""
    note: str = ""

    def for_profile(self, profile: str) -> Optional[str]:
        return self.by_profile.get(profile)


#: 扩展属性表：键为逻辑名，值为各档位真实名。
PROPERTY_SPECS: Dict[str, PropertySpec] = {
    key: PropertySpec(
        key=key,
        by_profile={
            "2017": WWISE_VERSION_PROPERTIES["2017"].get(key, key),
            "2019": WWISE_VERSION_PROPERTIES["2019"].get(key, key),
            "2022": WWISE_VERSION_PROPERTIES["2022"].get(key, key),
        },
        evidence="project:core/wwise_version.py:8",
    )
    for key in set(
        list(WWISE_VERSION_PROPERTIES["2017"])
        + list(WWISE_VERSION_PROPERTIES["2019"])
        + list(WWISE_VERSION_PROPERTIES["2022"])
    )
}


def legacy_profile_from_raw(value: Any) -> str:
    """逐字复现旧 ``core/wwise_version.py::_version_key`` 的前缀判断。

    注意其历史行为与 :func:`parse_version` 不同：空串/无法识别的字符串
    会落到 ``'2022'`` 档（老实现的默认分支），而新版模型把未知版本按
    ``2017`` 保守处理。旧 API 必须维持原行为，故单独保留此函数。
    """
    text = str(value or "")
    if text.startswith("2017") or text.startswith("2018"):
        return "2017"
    if text.startswith("2019") or text.startswith("2020") or text.startswith("2021"):
        return "2019"
    return "2022"


class UnsupportedProperty(ValueError):
    """某属性在目标 Wwise 版本中没有对应名字。"""

    def __init__(self, key: str, version: WwiseVersion, reason: str = ""):
        self.key = key
        self.version = version
        self.reason = reason
        super().__init__(
            f"Property '{key}' is unavailable for Wwise "
            f"{version.display_name or version.raw or 'unknown'}"
            + (f": {reason}" if reason else "")
        )


def get_version_properties(version: Any) -> Dict[str, str]:
    """返回该版本的完整属性映射字典（旧 API，行为保持不变）。

    未知/未来版本回落到 2022 档位；返回的是字典副本，调用方可安全修改。
    """
    return dict(WWISE_VERSION_PROPERTIES.get(legacy_profile_from_raw(version), WWISE_VERSION_PROPERTIES["2022"]))


def get_property_name(version: Any, property_key: str) -> Optional[str]:
    """解析属性名（旧 API，行为保持不变）。

    未声明的键返回 ``None``，由 ``ToolContext.get_property_name`` 回退为原键。
    """
    return WWISE_VERSION_PROPERTIES.get(legacy_profile_from_raw(version), {}).get(property_key)


def resolve_property(
    version: Any,
    property_key: str,
    *,
    positioning_mode: str = "legacy",
    strict: bool = False,
) -> Optional[str]:
    """新 API：带上下文的属性解析。

    Args:
        version: 任意版本表示。
        property_key: 逻辑属性名，如 ``'originalFilePath'``。
        positioning_mode: ``'legacy'`` 用 ``PositioningType``，
            ``'modern'`` 用 ``3DSpatialization``（Wwise 2018.1+ 的定位模型）。
        strict: 为 True 时，遇到该版本不支持的属性抛
            :class:`UnsupportedProperty`；否则返回 ``None``。
    """
    parsed = parse_version(version)
    # 未知版本：属性名按旧 get_property_name 的历史默认（2022 档）解析，
    # 与「能力查询用 2017 保守档」分开处理——前者是名字映射（宁可按现代名），
    # 后者是能力判定（宁可少报）。避免 webui/runtime 未连接时行为突变。
    profile = parsed.profile if parsed.is_known else legacy_profile_from_raw(version)

    if positioning_mode == "modern" and property_key in ("PositioningType", "3DSpatialization"):
        # 2018 keeps 2017 streaming names, but its Sound schema already uses spatialization.
        if parsed.capability_year < 2018:
            if strict:
                raise UnsupportedProperty(property_key, parsed, "modern positioning needs Wwise 2018.1+")
            return None
        return "3DSpatialization"

    spec = PROPERTY_SPECS.get(property_key)
    if spec is None:
        # 未登记的属性按「原样透传」处理，保持与历史工具行为一致。
        return property_key
    name = spec.for_profile(profile)
    if name is None:
        if strict:
            raise UnsupportedProperty(property_key, parsed, f"no mapping for profile {profile}")
        return None
    return name


def property_keys() -> tuple:
    """返回所有已登记的逻辑属性名（排序后）。"""
    return tuple(sorted(PROPERTY_SPECS))
