"""Task selection and scope limits for WATT's nine review tools."""

CHECKS: dict[str, dict[str, str]] = {
    "check_bus": {
        "use": "查 Output Bus 路由，找出直连或继承 Master Audio Bus 的音效。",
        "route": (
            "WAAPI 可查选区及子级。WWU 用 project_file 和 Sound 的 target.ids，省略 scope，不展开子级。"
            "只查直连设 bus_direct_only=true。两端只读。"
        ),
        "avoid": "无法解析的总线要单列待核验。连同音量、并发或流媒体一起审查用 smart_review_suite。",
    },
    "check_concurrency": {
        "use": "查 Sound SFX 和祖先容器的播放实例数限制，找出缺少并发上限的音效。",
        "route": (
            "WAAPI 优先选区或批量 ID。WWU 用 project_file 和 Sound 的 target.ids，省略 scope，不展开子级。"
            "output_all=true 也记录已有限制的对象。"
        ),
        "avoid": "两端只读。只检查工程中的限制设置，不能测量运行时的并发峰值。多项审查用 smart_review_suite。",
    },
    "check_empty_structures": {
        "use": "找空容器、缺有效音源的结构和空 Event，检查 Action 目标与引用，预览可删除的叶子。",
        "route": (
            "WWU 用 project_file 和 target.mode=project 或 ids，只读。"
            "WAAPI 默认查选区，确认后仅可删除已核实无引用的空叶子。检查 plan.coverage 中的悬空引用。"
        ),
        "avoid": "有一个 Sound 的冗余容器用 clean_redundant。找未引用的 WAV 用 scan_unreferenced。",
    },
    "check_loudness": {
        "use": "测源 WAV 的 LUFS、峰值或 RMS，估算静态增益，或实播采集单个 Event 的响度。",
        "route": (
            "WWU 用 Sound GUID。mode=loudness 实测，rms 筛超限，static 估算。"
            "render 仅 WAAPI，需 confirm_playback=true 和 --allow-playback。"
        ),
        "avoid": "实播要求单个 Event GUID，会播放并保存录音。只查非零 Volume 推子用 check_volume。",
    },
    "check_mono": {
        "use": "核对原始 WAV 的单声道或立体声、共享音源，预览转单声道和备份，恢复中断的转换。",
        "route": (
            "WAAPI 可查选区。WWU 转换需关闭工程并指定全部共享该 WAV 的 Sound GUID。"
            "target_channels=1 可转单声道，2 只检查。恢复用 recover_wav=true。"
        ),
        "avoid": "授权转换会改原始 WAV 并保留备份，先核对 plan.files。测响度用 check_loudness。",
    },
    "check_positioning": {
        "use": "按名称检查或修正 2D、3D 定位与 OverridePositioning 设置。",
        "route": (
            "WAAPI 可传多个文件夹，WWU 指定 Sound GUID。必填 match，match_mode 默认 suffix。"
            "expected 默认 2D，Wwise 2017 仅支持 2D 或 3D。"
        ),
        "avoid": "预览轨迹用 GUI 的 sound_position_preview。查 Event 音源与衰减用 event_audio_query。",
    },
    "check_streaming": {
        "use": "检查长音效是否开启流媒体 Streaming 与零延迟 Zero Latency，预览修复。",
        "route": (
            "WAAPI 支持全工程。WWU 用 target.ids 指定 Sound GUID。threshold 默认 5 秒，时长等于阈值也命中。"
            "event_actions=play 或 all 按 Event 或文件夹追踪，仅可读。"
        ),
        "avoid": "修复需改用 Sound ID 和 event_actions=off 重新预览。核对 plan.coverage，短音频和跳过项不计为合格。",
    },
    "check_volume": {
        "use": "找出 Volume 推子非零的对象，预览将音量属性重置为 0 dB。",
        "route": (
            "WAAPI 可查选区及子级，behavior.selected_ids 可限定归零对象。"
            "WWU 指定 Sound GUID，保留 check_selected=true、check_children=false。"
        ),
        "avoid": "设为指定值如 −6 dB 用 property_copy 的 mode=set。测 LUFS 或 RMS 用 check_loudness。",
    },
    "smart_review_suite": {
        "use": "一次批量审查音量、总线路由、流媒体和并发，可组合规则并按行预览修复。",
        "route": (
            "WAAPI 可查选区及子级。WWU 指定 Sound GUID，不展开子级。"
            "离线写入需 behavior.plan_id 和 behavior.selected_ids，后者填预览中的变更 row_id。"
        ),
        "avoid": "仅能修复音量归零、流媒体和零延迟。总线与并发只报告。单项检测用对应 check 工具，测响度用 check_loudness。",
    },
}
