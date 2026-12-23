"""Preview inputs for tasks not covered by the default CLI usage examples."""
from copy import deepcopy


_PROJECT = "D:/Audio/Game.wproj"
_BANK = "D:/Audio/GeneratedSoundBanks/Windows/Weather.bnk"
_GUID = "{00000000-0000-0000-0000-000000000001}"


def _wwu(target: str | None = "ids", **options) -> dict:
    request = {
        "behavior": {"backend": "wwu"},
        "tool_params": {"project_file": _PROJECT, **options},
    }
    if target is not None:
        request["target"] = {"mode": target}
        if target == "ids":
            request["target"]["ids"] = [_GUID]
    return request


_EXAMPLES = {
    "check_bus": {"wwu": _wwu()},
    "check_concurrency": {"wwu": _wwu()},
    "check_empty_structures": {"wwu": _wwu("project")},
    "check_loudness": {"wwu": _wwu(mode="loudness")},
    "check_mono": {"wwu": _wwu(target_channels=1)},
    "check_positioning": {"wwu": _wwu(match="_Local", expected="2D")},
    "check_streaming": {"wwu": _wwu(threshold=5, check_zerolatency=True)},
    "check_volume": {"wwu": _wwu(check_selected=True, check_children=False)},
    "smart_review_suite": {"wwu": _wwu(include_selected=True, include_children=False)},
    "add_note": {"wwu": _wwu(content="[QA] ", is_prefix=True)},
    "clean_redundant": {"wwu": _wwu()},
    "platform_unrandomize": {"wwu": _wwu(platforms=["Windows"])},
    "property_copy": {
        "wwu": _wwu(mode="inspect", fields=["property:Volume"]),
        "wwu_set": _wwu(mode="set", values={"property:Volume": -6}),
    },
    "smart_reference_copy": {
        "wwu": _wwu(mode="scan"),
        "wwu_wizard": _wwu(mode="wizard", name="Rain", inputs=["D:/Audio/Recordings/Rain_01.wav"]),
    },
    "event_audio_query": {"wwu": _wwu(None, inputs=["Play_Rain"])},
    "export_list": {"wwu": _wwu("project", export_type="events", format="csv")},
    "find_bank": {
        "wwu": _wwu(None, bank_file=_BANK, platform="Windows"),
        "waapi": {"behavior": {"backend": "waapi"}, "tool_params": {"shortids": [123456]}},
    },
    "bank_consistency_scan": {"directory": {"tool_params": {
        "mode": "directory", "root_path": "D:/Audio/Delivery", "alert_on_anomaly": False,
    }}},
    "p4_asset_diff": {
        "git": {"tool_params": {"mode": "scan", "vcs": "git", "p4_workspace": "D:/Audio/Repo"}},
        "revisions": {"tool_params": {
            "vcs": "p4", "mode": "scan", "compare_mode": "revisions",
            "depot_file": "//depot/Audio/Windows/Weather.bnk", "base_rev": 2, "target_rev": 3,
        }},
        "history": {"tool_params": {
            "vcs": "p4", "mode": "history", "compare_mode": "revisions",
            "depot_file": "//depot/Audio/Windows/Weather.bnk",
        }},
    },
    "auto_group_sfx": {"waapi": {
        "behavior": {"backend": "waapi"}, "target": {"mode": "selection"}, "tool_params": {"auto_move": False},
    }},
    "scan_unreferenced": {"wwu": _wwu("project")},
    "file_drop_detect": {"bank_preview": {"tool_params": {"mode": "bank_preview", "file_paths": [_BANK]}}},
}


def task_examples(tool_id: str) -> dict[str, dict]:
    """Return independent requests so callers can fill in real paths and GUIDs."""
    return deepcopy(_EXAMPLES.get(tool_id, {}))
