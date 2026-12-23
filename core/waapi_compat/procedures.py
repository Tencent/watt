# -*- coding: utf-8 -*-
"""WAAPI 调用适配：把一次「理想版本」的调用降级成目标版本能接受的形态。

原则：
* 纯函数，不碰网络，方便离线单测覆盖 2017-2026 全版本；
* 能安全降级的才改（URI 替身、属性名、返回访问器、不支持的 transform），
  不能安全降级的**只记录 warning**，绝不静默丢弃语义；
* ``strict=True`` 时遇到不可用能力直接抛错，供 CLI 的 dry-run 使用。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from itertools import chain, islice, product
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from .capabilities import Capability, VersionCapabilities, get_default_registry
from .naming import (
    is_2025_or_newer,
    normalize_object_path,
    normalize_type_name,
    path_candidates,
    type_candidates,
)
from .properties import PROPERTY_SPECS, resolve_property
from .version import WwiseVersion

READ_ONLY_PROCEDURES = frozenset({
    "ak.wwise.core.getInfo",
    "ak.wwise.core.getProjectInfo",
    "ak.wwise.core.ping",
    "ak.wwise.core.log.get",
    "ak.wwise.core.mediaPool.get",
    "ak.wwise.core.mediaPool.getFields",
    "ak.wwise.core.object.diff",
    "ak.wwise.core.object.get",
    "ak.wwise.core.object.getAttenuationCurve",
    "ak.wwise.core.object.getPropertyAndReferenceNames",
    "ak.wwise.core.object.getPropertyInfo",
    "ak.wwise.core.object.getTypes",
    "ak.wwise.core.object.isLinked",
    "ak.wwise.core.profiler.getMeters",
    "ak.wwise.core.soundbank.getInclusions",
    "ak.wwise.core.sourceControl.getStatus",
    "ak.wwise.ui.commands.getCommands",
    "ak.wwise.ui.getSelectedObjects",
    "ak.wwise.waapi.getFunctions",
    "ak.wwise.waapi.getSchema",
    "ak.wwise.waapi.getTopics",
})


#: object.get 的 transform 操作名 -> 对应能力
_TRANSFORM_CAPABILITY = {
    "select": Capability.TRANSFORM_SELECT,
    "where": Capability.TRANSFORM_WHERE,
    "range": Capability.TRANSFORM_RANGE,
    "distinct": Capability.TRANSFORM_DISTINCT,
}

#: from 子句的选择器 -> 对应能力
_FROM_CAPABILITY = {
    "id": Capability.FROM_ID,
    "path": Capability.FROM_PATH,
    "ofType": Capability.FROM_OFTYPE,
    "search": Capability.FROM_SEARCH,
}

_WAQL_TYPE_RE = re.compile(r'^\s*\$\s*(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z][A-Za-z0-9]*))\s*$')


class UnsupportedProcedure(RuntimeError):
    """目标 Wwise 版本不支持该 URI，且没有可用的降级目标。"""

    def __init__(self, uri: str, version: WwiseVersion, reason: str = ""):
        self.uri = uri
        self.version = version
        self.reason = reason
        super().__init__(
            f"WAAPI procedure '{uri}' is unavailable for Wwise "
            f"{version.display_name or version.raw or 'unknown'}"
            + (f": {reason}" if reason else "")
        )


@dataclass(frozen=True)
class AdaptedCall:
    """适配后的调用描述。"""

    uri: str
    args: Dict[str, Any] = field(default_factory=dict)
    options: Dict[str, Any] = field(default_factory=dict)
    downgrades: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return bool(self.downgrades)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "args": self.args,
            "options": self.options,
            "downgrades": list(self.downgrades),
            "warnings": list(self.warnings),
        }


def _resolve_uri(
    uri: str,
    caps: VersionCapabilities,
    downgrades: List[str],
    warnings: List[str],
    strict: bool,
) -> str:
    current = uri
    seen = set()
    while not caps.supports_procedure(current):
        spec = caps.procedures.get(current)
        fallback = caps.fallback_for(current)
        reason = (
            f"{current} requires Wwise {spec.since[0]}+"
            if spec is not None and caps.key < spec.since
            else f"{current} is not declared/available for this version"
        )
        if fallback and fallback not in seen:
            downgrades.append(f"{current} -> {fallback} ({reason})")
            seen.add(current)
            current = fallback
            continue
        if strict:
            raise UnsupportedProcedure(uri, caps.version, reason)
        warnings.append(f"{reason}; call will be attempted as-is")
        return uri
    return current


def _adapt_waql(args: Dict[str, Any], caps: VersionCapabilities, downgrades: List[str], warnings: List[str]) -> None:
    query = args.get("waql")
    if not query or caps.supports(Capability.WAQL):
        return
    match = _WAQL_TYPE_RE.match(str(query))
    if match and not isinstance(args.get("from"), dict):
        object_type = match.group(1) or match.group(2) or match.group(3)
        args.pop("waql", None)
        args["from"] = {"ofType": [object_type]}
        downgrades.append(f"waql '$ {object_type}' -> from.ofType (WAQL unsupported)")
        return
    if match and isinstance(args.get("from"), dict):
        args.pop("waql", None)
        downgrades.append("removed waql because this version has no waql argument; kept from")
        return
    warnings.append(
        "WAQL is unsupported on this Wwise version and the query cannot be "
        "mechanically downgraded; caller must supply from/transform instead"
    )


def _adapt_from(args: Dict[str, Any], caps: VersionCapabilities, downgrades: List[str]) -> None:
    source = args.get("from")
    if not isinstance(source, dict):
        return
    for key in list(source):
        capability = _FROM_CAPABILITY.get(key)
        if capability is not None and not caps.supports(capability):
            del source[key]
            downgrades.append(f"removed unsupported from.{key}")


def _adapt_transform(args: Dict[str, Any], caps: VersionCapabilities, downgrades: List[str]) -> None:
    transforms = args.get("transform")
    if not isinstance(transforms, list):
        return
    kept = []
    for step in transforms:
        if not isinstance(step, dict):
            kept.append(step)
            continue
        removed = False
        for operation, capability in _TRANSFORM_CAPABILITY.items():
            if operation in step and not caps.supports(capability):
                downgrades.append(f"removed unsupported transform.{operation}")
                removed = True
        if not removed:
            kept.append(step)
    args["transform"] = kept


# A caller can supply a logical key or the wire spelling from an older project.
_PROPERTY_KEYS_BY_NAME = {
    name: spec.key for spec in PROPERTY_SPECS.values() for name in (spec.key, *spec.by_profile.values())
}


class WaapiPreparationError(RuntimeError):
    """The request failed before dispatch and must not be retried as raw input."""


def check_property_version(uri: str, args: Optional[dict]) -> None:
    """Without a known version the wire spelling must be unambiguous."""
    if uri != "ak.wwise.core.object.setProperty":
        return
    name = (args or {}).get("property")
    logical = _PROPERTY_KEYS_BY_NAME.get(name) if isinstance(name, str) else None
    if logical and len(set(PROPERTY_SPECS[logical].by_profile.values())) > 1:
        raise WaapiPreparationError(f"{uri} not sent. Wwise version required for {logical}.")


def _adapt_return_field(field_name: str, caps: VersionCapabilities) -> Tuple[str, Optional[str]]:
    """返回 (适配后的字段, 降级说明)。

    双向归一化：输入既可以是现代名 ``originalFilePath``，也可以是旧名
    ``sound:originalWavFilePath``，输出始终是目标版本需要的写法。
    """
    prefix = ""
    body = field_name
    while body.startswith("@"):
        prefix += "@"
        body = body[1:]

    if prefix:
        capability = (
            Capability.RETURN_AT_AT_ACCESSOR if len(prefix) > 1 else Capability.RETURN_AT_ACCESSOR
        )
        if not caps.supports(capability):
            return body, f"stripped '{prefix}' accessor from '{field_name}'"

    # 旧版只告警，保留原访问器。2018.1 起表达式允许 @3DSpatialization。
    if prefix and body[:1].isdigit() and caps.supports(Capability.RETURN_ACCESSOR_DIGIT_LEADING_FORBIDDEN):
        return f"{prefix}{body}", (
            "warning: digit-leading accessor "
            f"'{field_name}' violates the WAAPI accessor schema; use a property alias"
        )

    # 真 2017.1.9 的 options.return 只接受两条简单标识符正则 + 内置 enum；
    # 点号链、函数式表达式是 2019.1 (WG-39332) 才加入的第三条正则。
    if not caps.supports(Capability.RETURN_QUERY_SYNTAX) and any(
        token in body for token in (".", "(", ")")
    ):
        return f"{prefix}{body}", (
            "warning: chained/functional return expression "
            f"'{field_name}' requires Wwise 2019.1+ (WG-39332); "
            "split it into separate object.get calls on older versions"
        )

    logical = _PROPERTY_KEYS_BY_NAME.get(body)
    if logical:
        resolved = resolve_property(caps.version, logical, strict=False)
        if resolved:
            new_value = f"{prefix}{resolved}"
            if new_value != field_name:
                return new_value, f"mapped '{field_name}' -> '{new_value}'"
            return new_value, None

    if ":" in body and not caps.supports(Capability.RETURN_NAMESPACED_PROPERTY):
        flattened = body.split(":", 1)[-1]
        return f"{prefix}{flattened}", f"flattened namespaced property '{field_name}'"

    return f"{prefix}{body}", None


def _rewrite_named_list(items: Any, rewrite, label: str, downgrades: List[str]) -> Any:
    if not isinstance(items, list):
        return items
    rewritten = []
    for item in items:
        if not isinstance(item, str):
            rewritten.append(item)
            continue
        new_item = rewrite(item)
        if new_item != item:
            downgrades.append(f"{label} '{item}' -> '{new_item}'")
        rewritten.append(new_item)
    return rewritten


def _adapt_paths_and_types(
    args: Dict[str, Any],
    caps: VersionCapabilities,
    downgrades: List[str],
) -> None:
    """2025.1 迁移页写明的根路径和类型名。只改 ``from.path`` / ``from.ofType``。

    Master Audio Bus 不在这里改：迁移页写的是新建工程才叫 Main Audio Bus，
    已有工程仍用旧名。
    """
    if not caps.supports(Capability.ROOT_PATH_RENAMED):
        return
    source = args.get("from")
    if not isinstance(source, dict):
        return
    if "path" in source:
        source["path"] = _rewrite_named_list(
            source.get("path"),
            lambda item: normalize_object_path(caps.version, item),
            "path",
            downgrades,
        )
    if "ofType" in source:
        source["ofType"] = _rewrite_named_list(
            source.get("ofType"),
            lambda item: normalize_type_name(caps.version, item),
            "type",
            downgrades,
        )


def _adapt_options(
    options: Dict[str, Any],
    caps: VersionCapabilities,
    downgrades: List[str],
    warnings: List[str],
) -> None:
    returned = options.get("return")
    if not isinstance(returned, list):
        return
    adapted = []
    for item in returned:
        if isinstance(item, str):
            new_item, note = _adapt_return_field(item, caps)
            adapted.append(new_item)
            if note:
                if note.startswith("warning:"):
                    warnings.append(note[len("warning:") :].strip())
                else:
                    downgrades.append(note)
        else:
            adapted.append(item)
    options["return"] = adapted


def adapt_call(
    version: Any,
    uri: str,
    args: Optional[Dict[str, Any]] = None,
    options: Optional[Dict[str, Any]] = None,
    *,
    probe: Any = None,
    strict: bool = False,
) -> AdaptedCall:
    """把一次 WAAPI 调用适配到目标 Wwise 版本。

    Args:
        version: 任意版本表示；未知版本按最保守的 2017 档位处理。
        uri: 期望调用的 WAAPI URI。
        args / options: 原始参数，函数内部深拷贝，不修改调用方对象。
        probe: 可选的运行时 :class:`CapabilitySnapshot`。
        strict: 不可用时抛 :class:`UnsupportedProcedure` 而非仅记录 warning。
    """
    caps = get_default_registry().for_version(version, probe=probe)
    if not caps.version.is_known:
        check_property_version(uri, args)
    downgrades: List[str] = []
    warnings: List[str] = []
    adapted_args = copy.deepcopy(args or {})
    adapted_options = copy.deepcopy(options or {})

    target_uri = _resolve_uri(uri, caps, downgrades, warnings, strict)

    if target_uri == "ak.wwise.core.object.get" or uri == "ak.wwise.core.object.get":
        _adapt_waql(adapted_args, caps, downgrades, warnings)
        _adapt_from(adapted_args, caps, downgrades)
        _adapt_transform(adapted_args, caps, downgrades)
        _adapt_paths_and_types(adapted_args, caps, downgrades)
    elif target_uri == "ak.wwise.core.object.setProperty":
        name = adapted_args.get("property")
        logical = _PROPERTY_KEYS_BY_NAME.get(name) if isinstance(name, str) else None
        if logical:
            resolved = resolve_property(caps.version, logical, strict=True)
            if resolved != name:
                adapted_args["property"] = resolved
                downgrades.append(f"mapped property '{name}' -> '{resolved}'")
    _adapt_options(adapted_options, caps, downgrades, warnings)
    nested = adapted_args.get("options")
    if isinstance(nested, dict):
        _adapt_options(nested, caps, downgrades, warnings)

    return AdaptedCall(
        uri=target_uri,
        args=adapted_args,
        options=adapted_options,
        downgrades=tuple(downgrades),
        warnings=tuple(warnings),
    )


# Try the supplied spellings and the full legacy batch before mixed combinations.
_MAX_ALIAS_RETRIES = 8


def _retry_args(version: Any, uri: str, original_args: Optional[dict], sent_args: dict) -> Iterator[dict]:
    if uri != "ak.wwise.core.object.get" or not is_2025_or_newer(version):
        return
    sent = sent_args.get("from")
    original = (original_args or {}).get("from")
    if not isinstance(sent, dict) or not isinstance(original, dict):
        return

    positions = []
    choices = []
    supplied = []
    for key, expand in (("path", path_candidates), ("ofType", type_candidates)):
        before, after = original.get(key), sent.get(key)
        if not isinstance(before, list) or not isinstance(after, list) or len(before) != len(after):
            continue
        for index, (item, current) in enumerate(zip(before, after)):
            if not isinstance(item, str) or not isinstance(current, str):
                continue
            spellings = tuple(dict.fromkeys((current, *expand(version, item))))
            if len(spellings) > 1:
                positions.append((key, index))
                choices.append(spellings)
                supplied.append(item)
    if not choices:
        return

    seen = {tuple(axis[0] for axis in choices)}
    legacy = tuple(axis[1] for axis in choices)
    for combination in chain((tuple(supplied), legacy), product(*choices)):
        if combination in seen:
            continue
        seen.add(combination)
        variant = copy.deepcopy(sent_args)
        for (key, index), spelling in zip(positions, combination):
            variant["from"][key][index] = spelling
        yield variant


def call_with_alias_fallback(
    send: Callable[[dict], Any], version: Any, uri: str, original_args: Optional[dict],
    sent_args: dict, logger: Any = None,
) -> Any:
    """Dispatch a read with bounded name fallbacks. WAMP can report a failed RPC as None."""
    variants = islice(_retry_args(version, uri, original_args, sent_args), _MAX_ALIAS_RETRIES)
    last_error = None
    for candidate in chain((sent_args,), variants):
        if logger is not None and candidate is not sent_args:
            logger.debug("WAAPI compat retry candidates: %s", candidate["from"])
        try:
            result = send(candidate)
        except (OSError, EOFError):
            raise
        except Exception as exc:
            message = str(exc).lower()
            if any(marker in message for marker in ("ak.wwise.locked", "exclusive lock", "invalid_procedure_uri")):
                raise
            last_error = exc
        else:
            if result is not None:
                return result
            last_error = None
    if last_error is not None:
        raise last_error
    return None


def invoke_client(client: Any, uri: str, args: Optional[dict], options: Optional[dict] = None,
                  timeout: Optional[float] = None) -> Any:
    """Forward transport options without putting an HTTP timeout in a WAMP payload."""
    forwarded = {}
    if options:
        forwarded["options"] = options
    if timeout is not None and str(getattr(client, "transport", "")).lower() == "http":
        forwarded["timeout"] = float(timeout)
    if args is None and not forwarded:
        return client.call(uri)
    return client.call(uri, args or {}, **forwarded)


def call_compat(
    client: Any,
    version: Any,
    uri: str,
    args: Optional[Dict[str, Any]] = None,
    options: Optional[Dict[str, Any]] = None,
    *,
    probe: Any = None,
    strict: bool = False,
    logger: Any = None,
) -> Any:
    """适配并执行 WAAPI 调用。2025.1+ 的对象读取可重试旧路径或类型名。"""
    adapted = adapt_call(version, uri, args, options, probe=probe, strict=strict)
    if logger is not None:
        for note in adapted.downgrades:
            logger.debug("WAAPI compat: %s", note)
        for note in adapted.warnings:
            logger.debug("WAAPI compat warning: %s", note)
    return call_with_alias_fallback(
        lambda candidate: invoke_client(client, adapted.uri, candidate or None, adapted.options),
        version, adapted.uri, args, adapted.args, logger,
    )
