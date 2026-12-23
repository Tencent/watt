"""Task guidance for project queries, local bank inspection and revision comparisons."""

LOOKUP: dict[str, dict[str, str]] = {
    "event_audio_query": {
        "use": "查 Event 播放的 Sound、WAV 路径、衰减与 Bank，或从 WAV 反查 Event。",
        "route": (
            "只读。inputs 数组传 1–500 个 Event 名、GUID、WAV 或 UE 路径，省略 target。"
            "WAAPI 查当前工程，WWU 加 project_file。核对 plan.coverage 和截断状态。"
        ),
        "avoid": "UE 路径仅按名称匹配。查 WEM 或解析本地 BNK 用 file_drop_detect，全工程清单用 export_list。",
    },
    "export_list": {
        "use": "导出全工程 Event 或 SoundBank 清单及相互引用，检查未入 Bank 的事件。",
        "route": (
            "target.mode=project，export_type 选 events 或 soundbanks，format 选 csv 或 xlsx。"
            "WAAPI 查当前工程，WWU 加 project_file 可查排除项。生成报告，不改工程。"
        ),
        "avoid": "不按选区筛选，不支持 export_type=sounds。逐个追溯 Event 的音源用 event_audio_query。",
    },
    "file_drop_detect": {
        "use": "离线解析 .bnk 的 Bank ID、Event ID、HIRC 和内嵌媒体 ID，或查 .wem 引用。",
        "route": (
            "省略 behavior.backend。BNK 用 mode=bank_preview 和 file_paths 数组，无需工程。"
            "WEM 用 single + file_path 或 batch + file_paths。"
        ),
        "avoid": "查工程来源首选 find_bank。旧版 single 加配套工程走同一映射逻辑，不必两边重复查。P4 路径映射用 p4_where + depot_paths，需 --allow-vcs --yes。",
    },
    "find_bank": {
        "use": "用已知 ShortID 反查 Wwise 对象，或把生成的 Bank 媒体映射回工程音源。",
        "route": (
            "WAAPI 用 shortids 数组批查，select_in_wwise=true 需 --apply。"
            "WWU 只读映射需配套的 project_file、bank_file、platform。"
        ),
        "avoid": "只读 .bnk 里的 ID、结构或媒体清单用 file_drop_detect 的 mode=bank_preview，无需配对工程。反查来源缺少平台时先补信息，禁止猜平台。",
    },
    "scan_unreferenced": {
        "use": "找出 Originals 中没有被工程音源引用的 WAV，统计可回收空间。",
        "route": (
            "target.mode=project。WWU 加 project_file 只读。WAAPI 合并已保存与实时引用，"
            "仅在 plan.complete 为真且确认移动后用 --apply 将文件移至回收站或备份目录。"
        ),
        "avoid": "选区和 GUID 不缩小范围。查 WAV 对应事件用 event_audio_query，查空容器用 check_empty_structures。",
    },
    "bank_consistency_scan": {
        "use": "检查交付目录跨平台和高低档 Bank 的缺失、冗余副本、过期等一致性问题。",
        "route": (
            "省略 behavior.backend。mode=directory 传平台目录的父目录 root_path。platforms、tiers 各用逗号分隔的字符串。"
            "mode=p4 传 p4_path，需 --allow-vcs --yes。"
        ),
        "avoid": "外发告警须授权后设 alert_on_anomaly=true 并传 --yes。查单份 BNK 内容用 file_drop_detect。",
    },
    "p4_asset_diff": {
        "use": "比较 P4、SVN、Git 工作区 .bnk 的对象和媒体变化，查 P4 Bank 历史和版本差异。",
        "route": (
            "只读。省略 behavior.backend，需 --allow-vcs --yes。工作区用 mode=scan，p4_workspace 填现存绝对目录，Git/SVN 也一样。"
            "历史或版本对需 vcs=p4、compare_mode=revisions 和 depot_file。"
        ),
        "avoid": "版本对用 scan 加 base_rev、target_rev，mode=history 不传版本号。SVN 的 WWU 字段历史用 wwu-history。",
    },
    "sound_position_preview": {
        "use": "交互预览 3D 声源与听者位置，试听移动路径。",
        "route": "仅 GUI。连接 Wwise，在「声源位置模拟预览」面板导入选中的 Event 或 Actor-Mixer。tools run 不支持实时交互预览。",
        "avoid": "检查或调整定位属性用 check_positioning，查 Event 音源与衰减用 event_audio_query。",
    },
}
