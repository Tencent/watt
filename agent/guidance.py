"""Task-level navigation layered on the executable action contracts."""
from __future__ import annotations

from watt.agent.guidance_batch import BATCH
from watt.agent.guidance_checks import CHECKS
from watt.agent.guidance_lookup import LOOKUP


TASKS = {**CHECKS, **BATCH, **LOOKUP}

# These are evidence requirements, not a claim that a particular run is complete.
EVIDENCE = {
    "check_bus": "逐个报告实际总线、直连或继承、无法解析的对象。查继承时不要只筛直连。",
    "check_concurrency": "核对对象和祖先的实例上限及限制来源。区分未设上限和没有数据。",
    "check_empty_structures": "按空容器、空 Event、无效 Action 分类。区分可删除、受引用保护和无法判断的条目。",
    "check_loudness": "列出各音源的实测指标、单位和失败项。把增益估算与实测值分开，静音不等于 0 LUFS。",
    "check_mono": "核对各 WAV 的声道数、共享该文件的对象、可转换和跳过的原因。预览不代表已转换。",
    "check_positioning": "区分名称未命中、定位不符合、继承和无法判定。按对象给出现值及预期。",
    "check_streaming": "按 plan.coverage 的 duration、properties、status 逐个作答。threshold 含等号。严格超过时排除相等项，写入前仅用符合条件的 Sound ID 重新预览。不要沿用含相等项的计划。不推断所属 Bank。",
    "check_volume": "列出非零推子、原值、拟归零值和跳过项。不要推断音频响度。",
    "smart_review_suite": "按规则和对象汇总，分别列出可修复项和仅报告项。不要把问题条数当作对象数。",
    "add_note": "核对原备注、拟追加或前置的内容、已包含而跳过的对象。",
    "auto_group_sfx": "确认分组父级、成员、冲突和 plan.auto_move。创建容器不等于已移动成员。",
    "clean_redundant": "核对提升目标、需要重定向的引用和跳过原因。保留无法安全处理的容器。",
    "platform_unrandomize": "按平台列出保留、排除和跳过的成员。未指定平台保持原状。",
    "property_copy": "WWU 定值预览从 plan.changes 读原值和目标值。WAAPI 如需原值，先用 mode=inspect。区分未变项与跳过项。",
    "smart_reference_copy": "核对模板、关联的 Event 与 Bank、匹配的输入和冲突。scan 或预览不能证明已创建对象。",
    "event_audio_query": "逐项报告 Event、Sound、WAV 路径及可用性。2d_sound 本身不否定音源链路。覆盖完整时无需再查 XML。",
    "export_list": "直接交付 artifacts 中的原始报告。核对文件、表头和行列数，不要从 items 另拼 CSV。输出目录不可读时说明限制。",
    "file_drop_detect": "BNK 按 Bank 头、HIRC Event 和内嵌媒体分别统计。核对截断，逐页传 preview_offset=plan.next_offset 直到 next_offset 为空。包内 ID 不证明对应工程来源。",
    "find_bank": "映射时按 coverage 区分命中、冲突、歧义和未命中，说明平台与证据范围。不要猜平台或按相邻文件名推断关联。",
    "scan_unreferenced": "报告完整性、候选文件及大小。扫描不完整时不能断定文件无用。",
    "bank_consistency_scan": "按平台和档位报告缺失、重复或过期的包。说明未扫描范围，默认不外发。",
    "p4_asset_diff": "核对实际版本对或工作区基线，区分新增、删除、修改与无法比较。历史列表不能代替差异。",
    "sound_position_preview": "仅 GUI，说明 Wwise 连接和选择要求。未交互试听前不能断言听感。",
}


def task_label(key: str) -> str:
    return TASKS.get(key, {}).get("use", "")


def describe_task(key: str) -> dict:
    """Keep examples out of the short list. Plug-ins retain their own metadata."""
    if key not in TASKS:
        return {}
    from watt.agent.guidance_examples import task_examples

    return {"guidance": {**TASKS[key], "verify": EVIDENCE[key], "examples": task_examples(key)}}


def explain_failure(payload: dict, key: str | None) -> None:
    """Suggest alternatives, never retry a request or change its permissions."""
    error = payload.get("error")
    if key not in TASKS or not isinstance(error, dict) or not error.get("recoverable"):
        return
    if error.get("code") not in {"PARAM_ERROR", "TOOL_FAILED", "WAAPI_CONNECT_FAILED", "TOOL_UNSUPPORTED"}:
        return
    task = TASKS[key]
    error["guidance"] = {"route": task["route"], "avoid": task["avoid"]}
    if key == "find_bank" and error["code"] in {"PARAM_ERROR", "TOOL_FAILED"}:
        from watt.agent.guidance_examples import task_examples

        error["guidance"]["alternative"] = {
            "when": "Only for inspecting a local BNK's IDs. Replace the example path with the requested file.",
            "tool_id": "file_drop_detect",
            "params": task_examples("file_drop_detect")["bank_preview"],
        }
