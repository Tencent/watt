"""Task descriptions for WATT's batch tools, independent of their GUI names."""

BATCH: dict[str, dict[str, str]] = {
    "add_note": {
        "use": "批量给对象的 Notes 备注加前缀或后缀，跳过已含该文本的对象。",
        "route": (
            "content 默认前置，is_prefix=false 追加。WAAPI 可设 include_descendants=true。"
            "WWU 用 project_file 和 Sound 的 target.ids，不含子级。"
        ),
        "avoid": "只添加指定文本。要查 Event、WAV 或所属 Bank，先用 event_audio_query。",
    },
    "auto_group_sfx": {
        "use": "把同一父级下已有的同前缀编号 Sound（如 Step_01、Step_02）分组到新随机容器。",
        "route": (
            "仅 WAAPI。至少两个“前缀_数字”变体，scope 默认含后代。先预览同名冲突。"
            "确认执行默认只建容器，需移动成员时预览就设 auto_move=true。"
        ),
        "avoid": "不跨父级合并。从 WAV 或 CSV 按模板新建音效用 smart_reference_copy 的 wizard。",
    },
    "clean_redundant": {
        "use": "扁平化只有一个 Sound 的随机或序列容器，提升子项并重定向受支持的 Play/Stop 引用。",
        "route": (
            "先保存。WAAPI 扫选区或工程。WWU 用 project_file 和容器的 target.ids。"
            "核对 plan.coverage，按需设 rename_audio 或 apply_properties。"
        ),
        "avoid": "空容器或空 Event 用 check_empty_structures。在线执行失败可能已有部分改动，需核对撤销组。",
    },
    "platform_unrandomize": {
        "use": "按平台去随机化，保留随机容器首个直接 Sound，关闭其余项的 Inclusion。",
        "route": (
            "platforms 填平台名或 GUID 数组。WAAPI 只扫描，按 plan.wwu_preview 重做离线预览。"
            "WWU 用 project_file 和容器的 target.ids，写入需新 plan_id。"
        ),
        "avoid": "要求同一工作单元内至少两个直接 Sound。首项已排除的平台会跳过。不会删除音源或修改随机权重。",
    },
    "property_copy": {
        "use": "查看、比较、复制属性或批量设定明确值，如把多个 Sound 的 Volume 设为 −6 dB。",
        "route": (
            'inspect 查值，mode=set 配 values={"property:Volume":-6}。'
            "compare/apply 用 WWU source_id 和 fields 或 WAAPI snapshot_name。"
        ),
        "avoid": "只有 set 接受 values。mode=apply 复制属性，和授权写入的 --apply 不同。检查非零推子用 check_volume。",
    },
    "smart_reference_copy": {
        "use": "连同 Event、SoundBank 复制对象与引用，或按模板批量导入 WAV/CSV 录音。",
        "route": (
            "WAAPI 同类源一起复制。WWU 的 scan 和 analyze 只读。mode=wizard 用单模板 GUID、name、inputs，"
            "generate 用 manifest_file，clone 复制指定范围。"
        ),
        "avoid": "仅复制属性用 property_copy。只查 Event 播放哪些 WAV 用 event_audio_query。",
    },
}
