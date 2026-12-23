# -*- coding: utf-8 -*-
"""Wwise 2025.1 起的命名与路径规范化。

2025.1 更改了根路径、对象类型名及 ObjectList 内部结构。
2026.1 又更改了一组音乐对象的类型名。

1. 由本模块按目标版本生成规范名；
2. 通过 :func:`path_candidates` / :func:`type_candidates` 同时给出
   「新名 + 旧名」候选。活的回退在 :func:`watt.core.waapi_compat.procedures.call_compat`：
   2025.1+ 调用失败后再按这些候选重试；
3. :func:`unwrap_inner_object` 仍能剥掉 InnerObject，但没有接入调用链，
   响应里的包装不会被它改掉。

根路径来源为本机迁移后的工程。对象类型名按各版 WObjects.xml 中
CompanyID、PluginID 相同的 WwiseObject 对照。显示名与 ObjectList
常量来自 2025.1 迁移指南。
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Tuple

from .version import MAX_SUPPORTED_YEAR, parse_version

#: 2025.1 根路径：旧前缀 → 新前缀（注意保留反斜杠，Wwise 路径以 ``\`` 开头）。
ROOT_PATH_ALIASES_2025: Dict[str, str] = {
    "\\Audio Devices\\": "\\Devices\\",
    "\\Master-Mixer Hierarchy\\": "\\Busses\\",
    "\\Actor-Mixer Hierarchy\\": "\\Containers\\",
    "\\Interactive Music Hierarchy\\": "\\Containers\\Music (Migrated)\\",
}

#: 2025.1 对象类型名：旧 → 新。
TYPE_NAME_ALIASES_2025: Dict[str, str] = {
    "Actor-Mixer": "Property Container",
    "ActorMixer": "PropertyContainer",
}

#: 2025.1.13.9318 → 2026.1.5.9357, Authoring/Data/WObjects/WObjects.xml.
TYPE_NAME_ALIASES_2026: Dict[str, str] = {
    "MusicTransition": "Transition",
    "MusicFade": "Fade",
    "MusicCue": "Cue",
    "MusicStinger": "Stinger",
    "MusicClip": "AudioClip",
    "MusicClipMidi": "MidiClip",
    "MusicEventCue": "EventCue",
    "MusicSegment": "Segment",
    "MusicTrack": "Track",
    "MusicTrackSequence": "TrackSequence",
}

#: 仅对 2025.1 之后**新建**的工程生效；已有工程仍叫 Master Audio Bus。
BUS_NAME_ALIASES_2025: Dict[str, str] = {
    "Master Audio Bus": "Main Audio Bus",
}

#: ObjectList 的 InnerObject 包装字段（2025.1 起）。
INNER_OBJECT_ACCESSORS_2025: Tuple[str, ...] = (
    "@Argument",
    "@EntryPathObject",
    "@Metadata",
    "@PlaylistObject",
)

#: ObjectList 槽位类型（2025.1 起）；与上面的字段不强行一一配对，
#: 待真机验证后再建立精确映射。
INNER_OBJECT_TYPES_2025: Tuple[str, ...] = (
    "ArgumentsSlot",
    "MusicArgumentsSlot",
    "EntryPathSlot",
    "MetadataSlot",
    "PlaylistSlot",
)


def is_2025_or_newer(version: Any) -> bool:
    """是否落在 2025.1+ 的破坏性变更区间（未来版本也按 2025 规则处理）。"""
    parsed = parse_version(version)
    if parsed.year is None:
        return False
    return parsed.capability_year >= 2025


def is_music_container_path(path: str) -> bool:
    """Recognize the SDK sample folder and the folder created on migration."""
    return any(path == root or path.startswith(root + "\\")
               for root in (r"\Containers\Music", r"\Containers\Music (Migrated)"))


def _replace_root(path: str, old: str, new: str) -> str:
    # Project scans usually pass the root itself, without a trailing separator.
    if not path.startswith("\\"):
        old, new = old.lstrip("\\"), new.lstrip("\\")
    if path == old.rstrip("\\"):
        return new.rstrip("\\")
    if path.startswith(old):
        return new + path[len(old):]
    return path


def normalize_object_path(version: Any, path: str) -> str:
    """把旧根路径前缀改写成 2025.1 规范名；非 2025+ 或未知输入原样返回。

    只替换**开头的**根前缀，不碰路径中段可能出现的同名字符串。
    """
    if not isinstance(path, str) or not path or not is_2025_or_newer(version):
        return path
    for old, new in ROOT_PATH_ALIASES_2025.items():
        result = _replace_root(path, old, new)
        if result != path:
            return result
    return path


def denormalize_object_path(version: Any, path: str) -> str:
    """把 2025.1 规范名还原成旧根路径，用于回退重试。

    Actor-Mixer 与 Interactive Music 的新前缀都落在 ``\\Containers\\`` 下。
    按新前缀从长到短匹配，``\\Containers\\Music (Migrated)\\`` 先于
    ``\\Containers\\``，否则音乐路径会被还原成 Actor-Mixer Hierarchy。
    """
    if not isinstance(path, str) or not path or not is_2025_or_newer(version):
        return path
    ranked = sorted(
        ROOT_PATH_ALIASES_2025.items(),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    for old, new in ranked:
        result = _replace_root(path, new, old)
        if result != path:
            return result
    return path


def path_candidates(version: Any, path: str) -> Tuple[str, ...]:
    """返回按优先级排列的路径候选：规范名优先，旧名兜底。

    官方对旧路径提供别名自动翻译，因此两个候选通常都能用；把新名放前面
    可以避免依赖隐式兼容行为。
    """
    if not isinstance(path, str) or not path:
        return (path,)
    normalized = normalize_object_path(version, path)
    legacy = denormalize_object_path(version, normalized)
    candidates = []
    for item in (normalized, legacy, path):
        if item and item not in candidates:
            candidates.append(item)
    return tuple(candidates)


def _type_aliases(version: Any) -> Dict[str, str]:
    year = parse_version(version).capability_year
    if year >= 2026:
        return {**TYPE_NAME_ALIASES_2025, **TYPE_NAME_ALIASES_2026}
    return TYPE_NAME_ALIASES_2025 if year >= 2025 else {}


def normalize_type_name(version: Any, type_name: str) -> str:
    """把旧对象类型名改写成目标版本的规范名。"""
    if not isinstance(type_name, str):
        return type_name
    return _type_aliases(version).get(type_name, type_name)


def type_candidates(version: Any, type_name: str) -> Tuple[str, ...]:
    """返回类型名候选（新名 + 旧名），用于 ofType / getTypes 回退。"""
    if not isinstance(type_name, str):
        return (type_name,)
    for legacy, current in _type_aliases(version).items():
        if type_name in (legacy, current):
            return (current, legacy)
    return (type_name,)


def unwrap_inner_object(version: Any, obj: Any, field: str = "InnerObject") -> Any:
    """剥掉 2025.1 ObjectList 的 InnerObject 包装，返回内部对象。

    非 2025+ 版本、无该字段或字段值不是 Mapping 时原样返回。

    这不是活的调用链。2025.1 的新旧名回退在 ``call_compat`` 里：调用失败后
    按 ``path_candidates`` / ``type_candidates`` 再试。本函数没有被调用，
    响应中的 InnerObject 包装保持原样。
    """
    if not is_2025_or_newer(version) or not isinstance(obj, Mapping):
        return obj
    inner = obj.get(field)
    return inner if isinstance(inner, Mapping) else obj


def is_inner_object_type(type_name: Any) -> bool:
    """是否为 2025.1 引入的 ObjectList 槽位类型。"""
    return isinstance(type_name, str) and type_name in INNER_OBJECT_TYPES_2025


def naming_report(version: Any) -> Dict[str, Any]:
    """诊断用：输出该版本的命名规则是否启用及各映射表内容。"""
    enabled = is_2025_or_newer(version)
    return {
        "version": parse_version(version).as_dict(),
        "renames_enabled": enabled,
        "root_path_aliases": dict(ROOT_PATH_ALIASES_2025) if enabled else {},
        "type_name_aliases": dict(_type_aliases(version)),
        "inner_object_accessors": list(INNER_OBJECT_ACCESSORS_2025) if enabled else [],
        "evidence": "2025.1 migration guide, migrated projects and 2025.1.13/2026.1.5 WObjects.xml",
        "max_declared_year": MAX_SUPPORTED_YEAR,
    }
