# -*- coding: utf-8 -*-
"""Pure-engine tests for bank_consistency_scan. No real Perforce."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from watt.agent.errors import AgentError
from watt.agent.permissions import PermissionPolicy
from watt.agent.runner import HeadlessToolRunner

from watt.tools.bank_consistency_scan.engine import (
    DEFAULT_MOBILE_PLATFORMS,
    DEFAULT_PLATFORMS,
    DEFAULT_TIERS,
    BankFileRecord,
    ScanConfig,
    analyze,
    collect_directory_records,
    format_summary,
    match_platform_tier,
    parse_csv_names,
    relative_module_and_bank,
)
from watt.tools.bank_consistency_scan.p4_collect import (
    collect_p4_records,
    normalize_depot_spec,
    parse_author,
    remap_depot_path,
)
from watt.tools.bank_consistency_scan.tool import BankConsistencyScanTool

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400
T0 = 1_700_000_000


def _record(**kwargs) -> BankFileRecord:
    data = {
        "module": "Escape/Audio/WwiseAudio",
        "bank": "Foo.bnk",
        "platform": "Android",
        "tier": "",
        "size": 100,
        "mtime": float(T0),
        "change": "",
        "action": "",
        "path": "",
        "md5": "",
    }
    data.update(kwargs)
    return BankFileRecord(**data)


def _mobile_standard(bank="Foo.bnk", module="Escape/Audio/WwiseAudio", mtime=T0, **extra):
    rows = []
    for platform in DEFAULT_MOBILE_PLATFORMS:
        payload = dict(extra)
        payload.setdefault("mtime", mtime)
        rows.append(_record(bank=bank, module=module, platform=platform, tier="", **payload))
    rows.append(_record(bank=bank, module=module, platform="Windows", tier="", mtime=mtime))
    return rows


def _write_bnk(path: Path, content: bytes = b"BKHD", mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _config(**kwargs) -> ScanConfig:
    return ScanConfig(
        platforms=DEFAULT_PLATFORMS,
        mobile_platforms=DEFAULT_MOBILE_PLATFORMS,
        tiers=DEFAULT_TIERS,
        **kwargs,
    )


def test_match_platform_tier_suffix_not_filename():
    assert match_platform_tier("Android", DEFAULT_PLATFORMS, DEFAULT_TIERS) == ("Android", "")
    assert match_platform_tier("Android_High", DEFAULT_PLATFORMS, DEFAULT_TIERS) == ("Android", "High")
    assert match_platform_tier("ios_low", DEFAULT_PLATFORMS, DEFAULT_TIERS) == ("iOS", "Low")
    assert match_platform_tier("Windows_High", DEFAULT_PLATFORMS, DEFAULT_TIERS) == ("Windows", "High")
    assert match_platform_tier("English(US)", DEFAULT_PLATFORMS, DEFAULT_TIERS) is None


def test_r1_ios_high_only():
    records = _mobile_standard()
    records.append(_record(platform="iOS", tier="High", mtime=T0 + 100, change="9"))
    result = analyze(records, _config())
    r1 = [item for item in result.findings if item.rule == "R1"]
    assert len(r1) == 1
    assert r1[0].severity == "anomaly"
    gaps = r1[0].payload["gaps"]
    high = next(item for item in gaps if item["tier"] == "High")
    assert high["have"] == ["iOS"]
    assert high["missing"] == ["Android", "OpenHarmony"]
    assert result.stats.anomalies >= 1


def test_r1_low_tier_gap_is_anomaly():
    records = _mobile_standard()
    records.append(_record(platform="Android", tier="Low", mtime=T0 + 100, change="9"))
    result = analyze(records, _config())
    r1 = [item for item in result.findings if item.rule == "R1"]
    assert len(r1) == 1
    assert r1[0].severity == "anomaly"
    low = next(item for item in r1[0].payload["gaps"] if item["tier"] == "Low")
    assert low["have"] == ["Android"]
    assert low["missing"] == ["iOS", "OpenHarmony"]


def test_r2_exemption_same_mtime_batch():
    records = _mobile_standard(mtime=T0, change="100")
    records.append(_record(platform="iOS", tier="High", mtime=T0, change="100"))
    result = analyze(records, _config())
    r1 = [item for item in result.findings if item.rule == "R1"]
    r2 = [item for item in result.findings if item.rule == "R2"]
    assert r1 == []
    assert len(r2) == 1
    assert r2[0].severity == "exempt"
    assert "正常但可疑" in r2[0].risk
    assert result.stats.exempt == 1
    assert result.stats.anomalies == 0


def test_r2_requires_same_change_in_p4():
    records = _mobile_standard(mtime=T0, change="100")
    records.append(_record(platform="iOS", tier="High", mtime=T0, change="200"))
    result = analyze(records, _config())
    assert any(item.rule == "R1" and item.severity == "anomaly" for item in result.findings)
    assert not any(item.rule == "R2" for item in result.findings)


def test_r4_stale_standard_newer_than_tier():
    records = _mobile_standard(mtime=T0 + 10 * DAY)
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(_record(platform=platform, tier="High", mtime=T0))
    result = analyze(records, _config(stale_days=7))
    r4 = [item for item in result.findings if item.rule == "R4"]
    assert len(r4) == 1
    assert r4[0].severity == "anomaly"
    assert "内容过期" in r4[0].evidence
    gaps = r4[0].payload["items"]
    assert {item["platform"] for item in gaps} == set(DEFAULT_MOBILE_PLATFORMS)
    assert all(item["gap_days"] > 7 for item in gaps)


def test_r4_within_threshold_is_not_stale():
    records = _mobile_standard(mtime=T0 + 3 * DAY)
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(_record(platform=platform, tier="High", mtime=T0))
    result = analyze(records, _config(stale_days=7))
    assert not any(item.rule == "R4" for item in result.findings)


def test_r4_strict_mode_any_gap_is_stale():
    records = _mobile_standard(mtime=T0 + 3600)
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(_record(platform=platform, tier="High", mtime=T0))
    result = analyze(records, _config(stale_days=0))
    r4 = [item for item in result.findings if item.rule == "R4"]
    assert len(r4) == 1
    assert r4[0].severity == "anomaly"
    assert all(item["gap_days"] > 0 for item in r4[0].payload["items"])


def test_r4_strict_mode_same_batch_is_clean():
    records = _mobile_standard(mtime=T0)
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(_record(platform=platform, tier="High", mtime=T0))
    result = analyze(records, _config(stale_days=0))
    assert not any(item.rule == "R4" for item in result.findings)


def test_r5_windows_excluded_from_r1():
    records = _mobile_standard()
    records.append(_record(platform="Windows", tier="High", mtime=T0))
    result = analyze(records, _config())
    assert not any(item.rule == "R1" for item in result.findings)
    r5 = [item for item in result.findings if item.rule == "R5"]
    assert len(r5) == 1
    assert r5[0].severity == "hint"
    assert r5[0].platforms == ["Windows"]
    assert "High" in r5[0].payload["have"]
    assert "Low" in r5[0].payload["missing"]


def test_delete_action_treated_as_absent():
    records = _mobile_standard()
    records.append(_record(platform="iOS", tier="High", mtime=T0 + 50))
    records.append(_record(platform="Android", tier="High", mtime=T0 + 50, action="delete"))
    result = analyze(records, _config())
    r1 = [item for item in result.findings if item.rule == "R1"]
    assert len(r1) == 1
    high = next(item for item in r1[0].payload["gaps"] if item["tier"] == "High")
    assert "iOS" in high["have"]
    assert "Android" in high["missing"]
    assert len(result.deleted) == 1
    assert result.deleted[0].platform == "Android"


def test_module_nesting_grouping(tmp_path):
    nested = tmp_path / "Zone05" / "Forest" / "Audio" / "WwiseAudio"
    _write_bnk(nested / "Android" / "Bar.bnk", mtime=T0)
    _write_bnk(nested / "iOS" / "Bar.bnk", mtime=T0)
    _write_bnk(nested / "iOS_High" / "Bar.bnk", mtime=T0 + 20)
    _write_bnk(nested / "OpenHarmony" / "Bar.bnk", mtime=T0)
    records, skipped = collect_directory_records(
        str(tmp_path), DEFAULT_PLATFORMS, DEFAULT_TIERS, check_md5=False
    )
    assert skipped == 0
    modules = {item.module for item in records}
    assert modules == {"Zone05/Forest/Audio/WwiseAudio"}
    result = analyze(records, _config(check_md5=False))
    r1 = [item for item in result.findings if item.rule == "R1"]
    assert len(r1) == 1
    assert r1[0].module == "Zone05/Forest/Audio/WwiseAudio"
    assert r1[0].bank == "Bar.bnk"


def test_localized_banks_keep_relative_path_and_only_comparable_sizes_are_hashed(tmp_path):
    from watt.tools.bank_consistency_scan.p4_collect import expected_depot_path

    for path, data in {
        "Android/English/X.bnk": b"foo",
        "Android_High/English/X.bnk": b"foo",
        "Android_Low/English/X.bnk": b"bar",
        "Android/French/X.bnk": b"foo",
        "Android_High/French/X.bnk": b"different size",
        "Windows/English/X.bnk": b"foo",
        "iOS_High/French/X.bnk": b"foo",
    }.items():
        _write_bnk(tmp_path / path, data)
    records, skipped = collect_directory_records(str(tmp_path))
    assert not skipped and len(records) == 7
    assert {row.bank for row in records} == {"English/X.bnk", "French/X.bnk"}
    assert {(row.platform, row.tier, row.bank) for row in records if row.md5} == {
        ("Android", tier, "English/X.bnk") for tier in ("", "High", "Low")}
    optimized = analyze(records).findings
    assert [f.bank for f in optimized if f.rule == "R3"] == ["English/X.bnk"]
    for record in records:
        record.md5 = hashlib.md5(Path(record.path).read_bytes()).hexdigest()
    assert analyze(records).findings == optimized
    path = "//depot/Mod/Audio/Android_Low/French/X.bnk"
    parsed = relative_module_and_bank(path, "//depot/Mod", DEFAULT_PLATFORMS, DEFAULT_TIERS)
    module, bank, platform, tier = parsed
    assert expected_depot_path("//depot/Mod", module, platform, tier, bank) == path


def test_bank_changed_before_hash_is_not_reported_as_redundant(tmp_path, monkeypatch):
    from watt.tools.bank_consistency_scan import engine

    for platform in ("Android", "Android_Low"):
        _write_bnk(tmp_path / platform / "X.bnk")
    original = engine._file_md5

    def changed(path, expected, cancelled):
        Path(path).write_bytes(b"changed")
        return original(path, expected, cancelled)

    monkeypatch.setattr(engine, "_file_md5", changed)
    with pytest.raises(OSError, match="Bank changed"):
        collect_directory_records(str(tmp_path))


def test_summary_severity_counts():
    records = _mobile_standard(mtime=T0, change="1")
    records.append(_record(platform="iOS", tier="High", mtime=T0, change="1"))
    records.append(_record(bank="Stale.bnk", platform="Android", tier="", mtime=T0 + 20 * DAY))
    records.append(_record(bank="Stale.bnk", platform="iOS", tier="", mtime=T0 + 20 * DAY))
    records.append(_record(bank="Stale.bnk", platform="OpenHarmony", tier="", mtime=T0 + 20 * DAY))
    records.append(_record(bank="Stale.bnk", platform="Windows", tier="", mtime=T0 + 20 * DAY))
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(
            _record(bank="Stale.bnk", platform=platform, tier="High", mtime=T0, change="2")
        )
    result = analyze(records, _config(stale_days=7, check_md5=False))
    assert result.stats.exempt == 1
    assert result.stats.anomalies == 1
    assert result.stats.banks == 2
    line = format_summary(result.stats)
    assert "2 个 bank" in line
    assert "1 个异常" in line
    assert "1 个豁免" in line


def test_r3_identical_md5_is_hint_not_anomaly():
    records = _mobile_standard(md5="aaa")
    for platform in DEFAULT_MOBILE_PLATFORMS:
        records.append(_record(platform=platform, tier="High", md5="aaa"))
    result = analyze(records, _config(check_md5=True))
    assert not any(item.severity == "anomaly" for item in result.findings)
    r3 = [item for item in result.findings if item.rule == "R3"]
    assert len(r3) == 1
    assert r3[0].severity == "hint"


def test_directory_collect_and_tool_run(tmp_path):
    base = tmp_path / "Audio" / "WwiseAudio"
    for platform in ("Android", "iOS", "OpenHarmony", "Windows"):
        _write_bnk(base / platform / "Play.bnk", content=b"std", mtime=T0)
    _write_bnk(base / "iOS_High" / "Play.bnk", content=b"high", mtime=T0 + 5)
    tool = BankConsistencyScanTool()
    logs: list[str] = []
    context = SimpleNamespace(log=logs.append, is_cancelled=lambda: False)
    result = tool.run(
        {
            "tool_params": {
                "mode": "directory",
                "root_path": str(tmp_path),
                "check_md5": False,
                "alert_on_anomaly": False,
            }
        },
        context,
    )
    assert result.success is True
    assert result.filename_base == "BankConsistencyReport"
    assert result.can_fix is False
    assert any("Play.bnk" in "".join(str(v) for v in item.values()) for item in result.items)
    assert logs


def test_bank_permissions_are_specific_to_the_requested_action(tmp_path):
    tool = BankConsistencyScanTool()
    policy = PermissionPolicy()
    runner = HeadlessToolRunner(SimpleNamespace(permission_policy=policy))
    directory = {"tool_params": {"root_path": str(tmp_path)}}
    runner._require_permissions_before_connection("bank_consistency_scan", tool, directory, {})
    assert tool.get_params_snapshot()["alert_on_anomaly"] is False
    assert tool.get_param_schema()["properties"]["tool_params"]["properties"]["alert_on_anomaly"]["default"] is False
    for options in ({"mode": "p4", "p4_path": "//depot/x"},
                    {"root_path": str(tmp_path), "alert_on_anomaly": True}):
        request = {"tool_params": options}
        with pytest.raises(AgentError, match="--yes"):
            runner._require_permissions_before_connection("bank_consistency_scan", tool, request, {})
        with pytest.raises(AgentError, match="--yes"):
            tool.run(request, SimpleNamespace(permission_policy=policy))
        tool.require_cli_action_permissions(request, PermissionPolicy(yes=True, allow_vcs=True))
    with pytest.raises(AgentError, match="--allow-vcs"):
        tool.require_cli_action_permissions({"mode": "p4"}, PermissionPolicy(yes=True, allow_write=True))
    assert not tool.validate_params({"tool_params": {"root_path": str(tmp_path), "alert_on_anomaly": "yes"}})[0]


def test_validate_params_directory_and_p4(tmp_path):
    tool = BankConsistencyScanTool()
    ok, _msg = tool.validate_params({"tool_params": {"mode": "directory", "root_path": str(tmp_path)}})
    assert ok is True
    ok, msg = tool.validate_params({"tool_params": {"mode": "directory", "root_path": ""}})
    assert ok is False
    assert "root_path" in msg
    ok, msg = tool.validate_params({"tool_params": {"mode": "p4", "p4_path": "not-depot"}})
    assert ok is False
    assert "//" in msg
    ok, _msg = tool.validate_params(
        {"tool_params": {"mode": "p4", "p4_path": "//depot/ExampleGame/trunk/Game/Content/Mod/"}}
    )
    assert ok is True


def test_gui_mode_survives_reserved_top_level_mode():
    tool = BankConsistencyScanTool()
    tool.apply_params_snapshot({"mode": "p4", "p4_path": "//depot/x", "root_path": ""})
    built = tool.build_params_from_gui(None)
    assert built["tool_params"]["mode"] == "p4"
    merged = tool._resolved_tool_params({"tool_params": {"p4_path": "//depot/x"}})
    assert merged["mode"] == "p4"


def test_p4_run_mocks_collector_boundary(monkeypatch):
    records = _mobile_standard()
    records.append(
        _record(platform="iOS", tier="High", mtime=T0 + 100, change="9", path="//depot/mod/iOS_High/Foo.bnk")
    )
    sent = {}

    fake_result = SimpleNamespace(
        records=records,
        deleted=[],
        skipped=0,
        scan_root="//depot/mod",
    )

    def fake_collect(*_args, **_kwargs):
        sent["called"] = True
        return fake_result

    monkeypatch.setattr(
        "watt.tools.bank_consistency_scan.tool.collect_p4_records", fake_collect
    )
    monkeypatch.setattr(
        "watt.tools.bank_consistency_scan.tool.resolve_p4_executable", lambda: "p4"
    )

    class _FakeP4:
        def __init__(self, **_kwargs):
            pass

        def records(self, arguments, allow_failure=False):
            return []

    monkeypatch.setattr("watt.tools.bank_consistency_scan.tool.P4Client", _FakeP4)

    tool = BankConsistencyScanTool()
    result = tool.run(
        {
            "tool_params": {
                "mode": "p4",
                "p4_path": "//depot/mod/",
                "trace_committer": False,
                "alert_on_anomaly": False,
            }
        },
        SimpleNamespace(log=lambda *_a, **_k: None, permission_policy=PermissionPolicy(allow_vcs=True, yes=True)),
    )
    assert sent.get("called") is True
    assert result.success is True
    assert any(item.rule == "R1" for item in analyze(records, _config()).findings)


def test_normalize_depot_spec_appends_recursive_wildcard():
    root, spec = normalize_depot_spec("//depot/ExampleGame/trunk/Game/Content/Mod/")
    assert root == "//depot/ExampleGame/trunk/Game/Content/Mod"
    assert spec == "//depot/ExampleGame/trunk/Game/Content/Mod/....bnk"
    root2, spec2 = normalize_depot_spec("//depot/foo/....bnk")
    assert root2 == "//depot/foo"
    assert spec2.endswith("....bnk")
    root3, spec3 = normalize_depot_spec("//depot/foo/...")
    assert root3 == "//depot/foo"
    assert spec3 == "//depot/foo/....bnk"


def test_parse_author_unwraps_bot_description():
    assert parse_author("hpbuilder", "submit by tngctang@BUILDHOST story#1") == "tngctang"
    assert parse_author("jjuncai", "plain description") == "jjuncai"


def test_remap_depot_path_preserves_relative_module():
    src = "//depot/ExampleGame/trunk/Game/Content/Mod"
    dst = "//depot/ExampleGame/Release/Game/Content/Mod"
    file_path = src + "/Escape/Audio/WwiseAudio/iOS_High/Foo.bnk"
    assert remap_depot_path(file_path, src, dst) == (
        dst + "/Escape/Audio/WwiseAudio/iOS_High/Foo.bnk"
    )


def test_collect_p4_records_filters_empty_and_delete():
    class FakeClient:
        def records(self, arguments, allow_failure=False):
            if arguments[0] == "fstat":
                return [
                    {},
                    {"depotFile": "", "headAction": "edit"},
                    {
                        "depotFile": "//depot/mod/Audio/WwiseAudio/Android/Foo.bnk",
                        "headAction": "edit",
                        "headTime": str(T0),
                        "headChange": "10",
                    },
                    {
                        "depotFile": "//depot/mod/Audio/WwiseAudio/Android_High/Foo.bnk",
                        "headAction": "delete",
                        "headTime": str(T0),
                        "headChange": "11",
                    },
                    {
                        "depotFile": "//depot/mod/Audio/WwiseAudio/iOS/Foo.bnk",
                        "headAction": "edit",
                        "headTime": str(T0),
                        "headChange": "10",
                    },
                ]
            if arguments[0] == "sizes":
                return [
                    {
                        "depotFile": "//depot/mod/Audio/WwiseAudio/Android/Foo.bnk",
                        "fileSize": "2048",
                    }
                ]
            return []

    collected = collect_p4_records(
        FakeClient(),
        "//depot/mod",
        DEFAULT_PLATFORMS,
        DEFAULT_TIERS,
    )
    assert [item.path for item in collected.records] == [
        "//depot/mod/Audio/WwiseAudio/Android/Foo.bnk",
        "//depot/mod/Audio/WwiseAudio/iOS/Foo.bnk",
    ]
    assert collected.records[0].size == 2048
    assert len(collected.deleted) == 1
    assert collected.deleted[0].action == "delete"


def test_relative_module_under_scan_root():
    parsed = relative_module_and_bank(
        "//depot/Modules/Zone05/Forest/Audio/WwiseAudio/Android_High/X.bnk",
        "//depot/Modules",
        DEFAULT_PLATFORMS,
        DEFAULT_TIERS,
    )
    assert parsed == (
        "Zone05/Forest/Audio/WwiseAudio",
        "X.bnk",
        "Android",
        "High",
    )


def test_parse_csv_names_fallback():
    assert parse_csv_names("", DEFAULT_TIERS) == DEFAULT_TIERS
    assert parse_csv_names("High, Low", DEFAULT_TIERS) == ("High", "Low")


def test_i18n_and_display_config_parse():
    zh = json.loads(
        (ROOT / "tools" / "bank_consistency_scan" / "i18n" / "zh.json").read_text(
            encoding="utf-8"
        )
    )
    en = json.loads(
        (ROOT / "tools" / "bank_consistency_scan" / "i18n" / "en.json").read_text(
            encoding="utf-8"
        )
    )
    for key in (
        "tool.bank_consistency_scan.name",
        "tool.bank_consistency_scan.desc",
        "tool.bank_consistency_scan.help",
    ):
        assert zh[key].strip()
        assert en[key].strip()
    assert set(zh) == set(en)
    config = json.loads((ROOT / "tools" / "display_config.json").read_text(encoding="utf-8"))
    assert config["tool_orders"]["bank_consistency_scan"] == 308
    assert config["tool_categories"]["bank_consistency_scan"] == "find_test"


def test_cli_capabilities():
    tool = BankConsistencyScanTool()
    assert tool.supports_cli() is True
    assert tool.requires_wwise() is False
    assert tool.prefers_wwise() is False
    caps = tool.get_cli_capabilities()
    assert caps["cli_mode"] == "native"
    assert caps["read_only"] is True
    assert caps["can_export"] is True
    schema = tool.get_param_schema()["properties"]["tool_params"]["properties"]
    assert set(schema) >= {
        "mode",
        "root_path",
        "p4_path",
        "compare_branch_path",
        "platforms",
        "mobile_platforms",
        "tiers",
        "stale_days",
        "check_md5",
        "trace_committer",
        "alert_on_anomaly",
        "alert_min_anomalies",
    }


def test_catalog_offline_modes_skip_waapi():
    from watt.webui.catalog import OPTIONAL_WWISE, OFFLINE_EXECUTE_MODES, execute_connect_policy

    assert "bank_consistency_scan" in OPTIONAL_WWISE
    assert OFFLINE_EXECUTE_MODES["bank_consistency_scan"] == frozenset({"directory", "p4"})
    assert execute_connect_policy("bank_consistency_scan", "directory") == "skip"
    assert execute_connect_policy("bank_consistency_scan", "p4") == "skip"
    assert execute_connect_policy("bank_consistency_scan", "") == "skip"
