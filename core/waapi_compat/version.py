# -*- coding: utf-8 -*-
"""Wwise 版本归一化模型。

WATT 里版本字符串来源很杂：``ak.wwise.core.getInfo`` 返回的
``version`` 对象、``displayName``、``.wproj`` 的 ``WwiseVersion``
属性、用户在设置页手选的年份、以及配置文件里存的档位。本模块把所有
来源统一成一个不可变的 :class:`WwiseVersion`，供能力注册表查询。

设计约束：
* 纯标准库，不依赖 PySide6 / waapi，可供 CLI、GUI、WebUI、离线脚本共用。
* 与旧的 ``WapiConnectionManager.parse_version`` 保持语义一致：该方法
  返回的是「属性映射档位」，不是完整版本信息，因此这里用
  :attr:`WwiseVersion.profile` 复现其 2017/2019/2022 三档分组。
* 对声明范围之后的版本前向兼容：能力按最新档位给出，但标记为 future，
  便于日志与诊断提示「未经真机验证」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Dict, Optional, Tuple

#: 本适配层声明支持的 Wwise 年份区间（含两端）。
MIN_SUPPORTED_YEAR = 2017
MAX_SUPPORTED_YEAR = 2026
SUPPORTED_YEARS: Tuple[int, ...] = tuple(
    range(MIN_SUPPORTED_YEAR, MAX_SUPPORTED_YEAR + 1)
)

#: 属性映射的旧档位名，必须与 core/wwise_version.py 的历史行为一致。
PROFILE_2017 = "2017"
PROFILE_2019 = "2019"
PROFILE_2022 = "2022"


# 兼容 "2017", "v2017.1.9", "2022.1.0.7985", "Wwise 2022.1.0",
# "v2017.1.9.6501 (Branch=...)", "2019.2.3" 等形式。
_VERSION_RE = re.compile(
    r"v?(?P<year>(?:19|20)\d{2})"
    r"(?:\.(?P<major>\d+))?"
    r"(?:\.(?P<minor>\d+))?"
    r"(?:\.(?P<build>\d+))?"
)


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def normalize_year(value: Any) -> Optional[int]:
    """从任意版本表示中提取四位年份；无法识别时返回 ``None``。"""
    if isinstance(value, WwiseVersion):
        return value.year
    if isinstance(value, dict):
        for key in ("year", "Year", "versionYear"):
            year = _to_int(value.get(key))
            if year is not None:
                return year
        for key in ("displayName", "name", "version", "VersionName"):
            year = normalize_year(value.get(key))
            if year is not None:
                return year
        return None
    if value is None:
        return None
    text = str(value).strip()
    match = _VERSION_RE.search(text)
    if not match:
        return None
    return _to_int(match.group("year"))


def legacy_profile(year: Optional[int]) -> str:
    """复现旧 ``parse_version`` 的三档分组，仅供属性映射向后兼容使用。

    2017/2018 -> '2017'；2019/2020/2021 -> '2019'；>=2022 或未知 -> '2022'。
    """
    if year is None or year < 2019:
        return PROFILE_2017
    if year < 2022:
        return PROFILE_2019
    return PROFILE_2022


@dataclass(frozen=True)
class WwiseVersion:
    """归一化后的 Wwise 版本。

    Attributes:
        raw: 原始输入（日志与诊断用）。
        year: 四位年份；无法解析时为 ``None``。
        major/minor/patch/build: 版本号各段；缺失为 ``None``。
        display_name: 形如 ``2022.1.0.7985`` 的可读版本串。
        source: 版本来源标记，如 ``getInfo`` / ``wproj`` / ``manual`` / ``string``。
    """

    raw: str = ""
    year: Optional[int] = None
    major: Optional[int] = None
    minor: Optional[int] = None
    patch: Optional[int] = None
    build: Optional[int] = None
    display_name: str = ""
    source: str = "string"

    @property
    def is_known(self) -> bool:
        return self.year is not None

    @property
    def is_supported(self) -> bool:
        """是否落在声明支持区间内。"""
        return self.year is not None and MIN_SUPPORTED_YEAR <= self.year <= MAX_SUPPORTED_YEAR

    @property
    def is_future(self) -> bool:
        return self.year is not None and self.year > MAX_SUPPORTED_YEAR

    @property
    def is_legacy(self) -> bool:
        return self.year is not None and self.year < MIN_SUPPORTED_YEAR

    @property
    def profile(self) -> str:
        """旧属性映射档位（'2017' / '2019' / '2022'）。"""
        return legacy_profile(self.year)

    @property
    def capability_year(self) -> int:
        """能力查询使用的年份：未知按最早版本保守处理，未来版本钳到最新档。"""
        if self.year is None:
            return MIN_SUPPORTED_YEAR
        if self.year > MAX_SUPPORTED_YEAR:
            return MAX_SUPPORTED_YEAR
        if self.year < MIN_SUPPORTED_YEAR:
            return MIN_SUPPORTED_YEAR
        return self.year

    @property
    def sort_key(self) -> Tuple[int, int, int, int, int]:
        return (
            self.year or 0,
            self.major or 0,
            self.minor or 0,
            self.patch or 0,
            self.build or 0,
        )

    def at_least(self, year: int, major: int = 0, minor: int = 0) -> bool:
        """是否不早于给定的 ``year.major.minor``。未知版本返回 False。"""
        if self.year is None:
            return False
        return self.sort_key[:3] >= (year, major, minor)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "raw": self.raw,
            "year": self.year,
            "major": self.major,
            "minor": self.minor,
            "patch": self.patch,
            "build": self.build,
            "display_name": self.display_name,
            "source": self.source,
            "profile": self.profile,
            "is_supported": self.is_supported,
            "is_future": self.is_future,
            "capability_year": self.capability_year,
        }

    def with_source(self, source: str) -> "WwiseVersion":
        return replace(self, source=source)


#: 无法识别版本时使用的单例，能力查询会走最保守的 2017 档位。
UNKNOWN_VERSION = WwiseVersion(raw="", year=None, source="unknown")


def _display_name(year: Optional[int], parts: Tuple[Optional[int], ...]) -> str:
    if year is None:
        return ""
    tail = ".".join(str(p) for p in parts if p is not None)
    return f"{year}.{tail}" if tail else str(year)


def parse_version(value: Any, *, source: str = "string") -> WwiseVersion:
    """把任意版本表示解析为 :class:`WwiseVersion`。

    支持：
    * ``str``：``"2017"`` / ``"v2019.2.3"`` / ``"2022.1.0.7985"`` /
      ``"Wwise 2025.1"`` / ``"2017.1.9.6501"``
    * ``dict``：``getInfo`` 的 ``version`` 对象，或整体 ``getInfo`` 响应
      （含 ``year`` / ``major`` / ``minor`` / ``build`` / ``displayName``）
    * ``int`` / ``float``：直接当作年份
    * ``None`` / 空串 / 无法识别：返回 :data:`UNKNOWN_VERSION`

    不抛异常：WAAPI 版本探测失败时上层必须仍能连接。
    """
    if isinstance(value, WwiseVersion):
        return value.with_source(source) if source != value.source else value

    if isinstance(value, dict):
        year = normalize_year(value)
        major = _to_int(value.get("major", value.get("Major")))
        minor = _to_int(value.get("minor", value.get("Minor")))
        patch = _to_int(value.get("patch", value.get("Patch")))
        build = _to_int(value.get("build", value.get("Build")))
        label = str(
            value.get("displayName")
            or value.get("name")
            or value.get("version")
            or ""
        ).strip()
        # displayName 常为 "2022.1.0.7985"；用它补齐 dict 里没给的段。
        match = _VERSION_RE.search(label)
        if match:
            if major is None:
                major = _to_int(match.group("major"))
            if minor is None:
                minor = _to_int(match.group("minor"))
            if build is None:
                build = _to_int(match.group("build"))
        if year is None and match:
            year = _to_int(match.group("year"))
        parts: Tuple[Optional[int], ...] = (major, minor, patch, build)
        return WwiseVersion(
            raw=label or str(value),
            year=year,
            major=major,
            minor=minor,
            patch=patch,
            build=build,
            display_name=label or _display_name(year, parts),
            source=source,
        )

    if value is None:
        return UNKNOWN_VERSION.with_source(source)

    text = str(value).strip()
    if not text:
        return UNKNOWN_VERSION.with_source(source)

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        year = _to_int(value)
        if year is None or not (1900 <= year <= 2200):
            return WwiseVersion(raw=text, source=source)
        return WwiseVersion(raw=text, year=year, display_name=str(year), source=source)

    match = _VERSION_RE.search(text)
    if not match:
        return WwiseVersion(raw=text, source=source)

    year = _to_int(match.group("year"))
    major = _to_int(match.group("major"))
    minor = _to_int(match.group("minor"))
    build = _to_int(match.group("build"))
    parts = (major, minor, None, build)
    return WwiseVersion(
        raw=text,
        year=year,
        major=major,
        minor=minor,
        patch=None,
        build=build,
        display_name=_display_name(year, parts),
        source=source,
    )
