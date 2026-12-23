# -*- coding: utf-8 -*-
"""运行时 WAAPI 能力探测。

静态矩阵回答「这个版本号理论上支持什么」，探测回答「这次连上的
Wwise 实际提供什么」。两者结合可覆盖：
* 版本号识别失败（2017 的 getInfo 结构不同、HTTP 回退等）；
* 同版本号下的补丁/插件差异；
* 未来版本尚未写入矩阵时的优雅降级。

探测全程 best-effort：任何一步失败都不得阻断连接或工具执行。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional

from .client import call_probe
from .version import SUPPORTED_YEARS, WwiseVersion, parse_version

GET_INFO = "ak.wwise.core.getInfo"
GET_FUNCTIONS = "ak.wwise.waapi.getFunctions"
GET_TOPICS = "ak.wwise.waapi.getTopics"

# Each read-only trial must return its own result shape. A false ping value
# still proves that the URI exists (Wwise can have a modal dialog open).
TRIAL_PROBE_URIS = {
    "ak.wwise.core.object.getTypes": ("return", list),
    "ak.wwise.core.getProjectInfo": ("path", str),
    "ak.wwise.core.ping": ("isAvailable", bool),
}
_PROCEDURE_URI = re.compile(r"(?:[\w-]+\.)+[\w-]+")


@dataclass(frozen=True)
class CapabilitySnapshot:
    """一次连接的真实能力快照。"""

    version: WwiseVersion
    available_procedures: FrozenSet[str] = frozenset()
    unavailable_procedures: FrozenSet[str] = frozenset()
    get_info: Dict[str, Any] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)
    source: str = "getInfo"
    probed_functions: bool = False
    #: True = available_procedures 是 getFunctions 的完整清单；
    #: False = 只是部分只读探针结果（Wwise 2017 无 getFunctions）。
    probe_complete: bool = False

    @property
    def version_text(self) -> str:
        return self.version.display_name or self.version.raw

    def as_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version.as_dict(),
            "available_procedure_count": len(self.available_procedures),
            "unavailable_procedure_count": len(self.unavailable_procedures),
            "probed_functions": self.probed_functions,
            "probe_complete": self.probe_complete,
            "get_info": self.get_info,
            "errors": self.errors,
            "source": self.source,
        }


def _extract_uris(payload: Any) -> FrozenSet[str]:
    """从 getFunctions 的多种返回形态中提取 URI 集合。"""
    if payload is None:
        return frozenset()
    if isinstance(payload, dict):
        if "error" in payload:
            return frozenset()
        for key in ("functions", "return", "uris", "procedures"):
            if key in payload:
                return _extract_uris(payload[key])
        # 形如 {"ak.wwise.core.object.get": {...}} 的字典
        payload = [k for k in payload if str(k).startswith("ak.")]
    if isinstance(payload, (list, tuple, set)):
        uris = set()
        for item in payload:
            if isinstance(item, dict):
                item = item.get("uri") or item.get("name") or item.get("procedure")
            # A partial list cannot prove that all omitted procedures are absent.
            if not isinstance(item, str) or not _PROCEDURE_URI.fullmatch(item):
                return frozenset()
            uris.add(item)
        return frozenset(uris)
    if isinstance(payload, str):
        try:
            return _extract_uris(json.loads(payload))
        except (ValueError, TypeError):
            return _extract_uris(payload.splitlines())
    return frozenset()


def _version_from_get_info(info: Dict[str, Any]) -> WwiseVersion:
    """从 getInfo 响应中解析版本，兼容 2017 的扁平结构。"""
    if not isinstance(info, dict):
        return parse_version(None, source="getInfo")
    version_field = info.get("version")
    if isinstance(version_field, dict):
        return parse_version(version_field, source="getInfo.version")
    if isinstance(version_field, str):
        return parse_version(version_field, source="getInfo.version")
    # 老版本把字段平铺在顶层
    flat = {
        key: info.get(key)
        for key in ("year", "major", "minor", "patch", "build", "displayName", "name")
        if info.get(key) is not None
    }
    if flat:
        return parse_version(flat, source="getInfo.flat")
    for key in ("displayName", "name", "versionName"):
        if info.get(key):
            return parse_version(str(info[key]), source=f"getInfo.{key}")
    return parse_version(None, source="getInfo")


def probe_capabilities(
    client: Any,
    *,
    declared_version: Any = None,
    enable_trial_probe: bool = True,
) -> CapabilitySnapshot:
    """对一个已连接的 WAAPI client 做能力探测。

    2017.2+ 走 ``ak.wwise.waapi.getFunctions`` 得到完整 URI 清单；
    Wwise 2017.1（无该 URI）或反射调用失败时，退化为若干无参只读 URI 的
    特征探测。此时 ``probe_complete=False``，未探测到的 URI 仍按静态矩阵
    判断，不会被误判为不支持。

    Args:
        client: ``WaapiClient`` 或兼容 ``call`` 的对象（含 HttpWaapiClient）。
        declared_version: 上层已识别的版本（如用户手选），探测失败时兜底。
        enable_trial_probe: getFunctions 不可用时是否做特征探测。

    Returns:
        :class:`CapabilitySnapshot`，任何异常都写入 ``errors`` 而不抛出。
    """
    errors: Dict[str, str] = {}
    info: Dict[str, Any] = {}

    try:
        response = call_probe(client, GET_INFO)
        if isinstance(response, dict) and "error" not in response:
            info = response
        else:
            errors[GET_INFO] = "empty or unrecognized response"
    except Exception as exc:  # 连接层必须容忍探测失败
        errors[GET_INFO] = f"{type(exc).__name__}: {exc}"

    version = _version_from_get_info(info)
    if not version.is_known and declared_version is not None:
        fallback = parse_version(declared_version, source="declared")
        if fallback.is_known:
            version = fallback
    if not version.is_known:
        errors.setdefault("version", "Wwise version could not be determined; using conservative 2017 profile")

    available: set = set()
    unavailable: set = set()
    probe_complete = False

    # WG-34405：getFunctions 自 2017.2 起才有；2017.1 直接跳过以免无谓报错。
    is_2017_1 = version.year == 2017 and version.major is not None and version.major < 2
    if not is_2017_1:
        try:
            uris = _extract_uris(call_probe(client, GET_FUNCTIONS))
            if uris:
                available.update(uris)
                probe_complete = True
            else:
                errors[GET_FUNCTIONS] = "empty or unrecognized response"
        except Exception as exc:
            errors[GET_FUNCTIONS] = f"{type(exc).__name__}: {exc}"
    else:
        errors[GET_FUNCTIONS] = "skipped: Wwise 2017.1 has no waapi.getFunctions"

    if not probe_complete:
        unavailable.add(GET_FUNCTIONS)
    if not probe_complete and enable_trial_probe:
        for uri, (key, expected) in TRIAL_PROBE_URIS.items():
            try:
                result = call_probe(client, uri)
                if not isinstance(result, dict) or "error" in result or not isinstance(result.get(key), expected):
                    raise ValueError("empty or unrecognized response")
                available.add(uri)
            except Exception as exc:
                unavailable.add(uri)
                errors.setdefault(uri, f"trial probe: {type(exc).__name__}: {exc}")

    return CapabilitySnapshot(
        version=version,
        available_procedures=frozenset(available),
        unavailable_procedures=frozenset(unavailable),
        probe_complete=probe_complete,
        get_info=info,
        errors=errors,
        source=version.source,
        probed_functions=probe_complete,
    )


def compat_report(version: Any, snapshot: Optional[CapabilitySnapshot] = None) -> Dict[str, Any]:
    """生成可打印/可序列化的兼容性诊断报告（供 doctor / CLI 使用）。"""
    from .capabilities import Capability, get_default_registry

    caps = get_default_registry().for_version(version, probe=snapshot)
    declared = {
        cap.value: caps.supports(cap)
        for cap in sorted(Capability, key=lambda c: c.value)
    }
    return {
        "version": caps.version.as_dict(),
        "probe": snapshot.as_dict() if snapshot else None,
        "capabilities": declared,
        "declared_procedures": list(caps.declared_procedures()),
        "supported_years": list(SUPPORTED_YEARS),
    }


def format_report(report: Dict[str, Any]) -> str:
    """把 :func:`compat_report` 结果格式化为纯文本，便于日志输出。"""
    v = report.get("version", {})
    lines = [
        "WATT WAAPI compatibility report",
        f"  detected   : {v.get('display_name') or v.get('raw') or 'unknown'}",
        f"  profile    : {v.get('profile')}  supported={v.get('is_supported')}  future={v.get('is_future')}",
    ]
    probe = report.get("probe")
    if probe:
        lines.append(
            f"  probe      : functions={probe.get('available_procedure_count', 0)} "
            f"probed={probe.get('probed_functions')}"
        )
    caps = report.get("capabilities", {})
    enabled = [name for name, ok in caps.items() if ok]
    disabled = [name for name, ok in caps.items() if not ok]
    lines.append(f"  enabled    : {len(enabled)}/{len(caps)} capabilities")
    if disabled:
        lines.append("  disabled   : " + ", ".join(disabled))
    if probe and probe.get("errors"):
        lines.append("  probe errors:")
        for uri, message in probe["errors"].items():
            lines.append(f"    - {uri}: {message}")
    return "\n".join(lines)
