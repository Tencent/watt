"""Bank Consistency Scan — cross-platform SoundBank tier coverage audit."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from watt.core.bnk_unpack.engine import (
    P4Client,
    P4CommandError,
    ScanCancelled,
    resolve_p4_executable,
)

from ..base_tool import BaseTool
from ..registry import register_tool
from ..utils import ToolResult

from .engine import (
    DEFAULT_MOBILE_PLATFORMS,
    DEFAULT_PLATFORMS,
    DEFAULT_TIERS,
    AnalysisResult,
    BankFileRecord,
    Finding,
    ScanConfig,
    analyze,
    collect_directory_records,
    format_summary,
    parse_csv_names,
)
from .p4_collect import (
    BranchCompare,
    collect_p4_records,
    compare_branch_files,
    describe_changes,
    expected_depot_path,
    filelog_status,
    records_for_findings,
)

_PARAM_KEYS = (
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
)
_RESERVED_SNAPSHOT = {
    "target",
    "tool_params",
    "behavior",
    "output",
    "auto_fix",
    "output_all",
    "auto_clear",
    "waapi_connect_tried",
    "timeout_sec",
}
_HEADER_KEYS = (
    "bank_consistency_scan_col_bank",
    "bank_consistency_scan_col_module",
    "bank_consistency_scan_col_verdict",
    "bank_consistency_scan_col_rule",
    "bank_consistency_scan_col_platforms",
    "bank_consistency_scan_col_evidence",
    "bank_consistency_scan_col_risk",
)
_HEADER_DEFAULTS = (
    "Bank",
    "模块",
    "判定",
    "规则",
    "涉及平台",
    "证据",
    "风险说明",
)


@register_tool(
    tool_id="bank_consistency_scan",
    display_name="tool.bank_consistency_scan.name",
    description="tool.bank_consistency_scan.desc",
    help_key="tool.bank_consistency_scan.help",
    category="find_test",
    order=308,
    icon="resources/icons/bankscan.svg",
    icon_theme_aware=True,
)
class BankConsistencyScanTool(BaseTool):
    """Audit High/Low SoundBank coverage across mobile platforms."""

    _auto_fix_excluded = True
    _cli_supported = True
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _cli_can_export = True
    _cli_mutates_project = False
    _cli_can_fix = False
    _cli_supports_targets = []
    _requires_wwise = False
    _prefers_wwise = False

    def __init__(self) -> None:
        super().__init__()
        self._snapshot: Dict[str, Any] = {}

    def apply_params_snapshot(self, params: dict) -> None:
        incoming = dict(params or {})
        nested = incoming.get("tool_params")
        if isinstance(nested, dict):
            incoming = {**incoming, **nested}
        self._snapshot = incoming

    def get_params_snapshot(self) -> dict:
        return {key: self._snapshot.get(key, _param_default(key)) for key in _PARAM_KEYS}

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        tool_params = {
            key: self._snapshot[key]
            for key in _PARAM_KEYS
            if key in self._snapshot
        }
        for key in _PARAM_KEYS:
            attr = getattr(self, f"_param_{key}", None)
            if attr is None:
                continue
            tool_params[key] = self._read_gui_param_value(attr)
        tool_params.setdefault("mode", "directory")
        return {
            "target": {"mode": "selection"},
            "tool_params": tool_params,
            "behavior": {"apply_fix": False},
        }

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": "Local directories require no VCS access. P4 requires --allow-vcs --yes.",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["directory", "p4"],
                    "default": "directory",
                    "description": "directory = local generated banks; p4 = depot metadata.",
                },
                "root_path": {
                    "type": "string",
                    "default": "",
                    "description": "Local root that contains platform(-tier) directories.",
                },
                "p4_path": {
                    "type": "string",
                    "default": "",
                    "description": "Depot base path. The tool appends ....bnk.",
                },
                "compare_branch_path": {
                    "type": "string",
                    "default": "",
                    "description": "Optional counterpart depot path on another branch.",
                },
                "platforms": {
                    "type": "string",
                    "default": ",".join(DEFAULT_PLATFORMS),
                    "description": "Comma-separated platform directory names.",
                },
                "mobile_platforms": {
                    "type": "string",
                    "default": ",".join(DEFAULT_MOBILE_PLATFORMS),
                    "description": "Platforms that participate in R1 coverage judgment.",
                },
                "tiers": {
                    "type": "string",
                    "default": ",".join(DEFAULT_TIERS),
                    "description": "Extra-tier directory suffixes (not filename suffixes).",
                },
                "stale_days": {
                    "type": "integer",
                    "default": 0,
                    "minimum": 0,
                    "description": "R4 tolerance in days. 0 = strict: any standard-newer-than-tier gap is stale.",
                },
                "check_md5": {
                    "type": "boolean",
                    "default": True,
                    "description": "Directory mode: hash files for R3 redundant-copy hints.",
                },
                "trace_committer": {
                    "type": "boolean",
                    "default": True,
                    "description": "P4 mode: describe involved CLs and unwrap by <user>@.",
                },
                "alert_on_anomaly": {
                    "type": "boolean",
                    "default": False,
                    "description": "Opt in to external notifications above the threshold. CLI requires --yes.",
                },
                "alert_min_anomalies": {
                    "type": "integer",
                    "default": 1,
                    "minimum": 0,
                    "description": "Minimum anomaly count before alerting.",
                },
            },
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {"tool_params": {"mode": "directory", "root_path": ".", "alert_on_anomaly": False}}

    def get_cli_write_recipe(self) -> str:
        return (
            "Reads local banks under root_path (replace . with the platform directory root). "
            "P4 mode requires --allow-vcs --yes. External notifications require "
            "alert_on_anomaly=true and --yes, independently of --apply."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = self._resolved_tool_params(params)
        mode = str(tool_params.get("mode") or "directory").strip().lower()
        if mode not in {"directory", "p4"}:
            return False, "tool_params.mode must be 'directory' or 'p4'."
        if mode == "directory":
            root = str(tool_params.get("root_path") or "").strip()
            if not root:
                return False, self._tx(
                    "bank_consistency_scan_err_root",
                    "directory 模式需要已存在的 root_path 目录。",
                )
            import os

            if not os.path.isdir(root):
                return False, self._tx(
                    "bank_consistency_scan_err_root",
                    "directory 模式需要已存在的 root_path 目录。",
                )
        else:
            p4_path = str(tool_params.get("p4_path") or "").strip()
            if not p4_path.startswith("//"):
                return False, self._tx(
                    "bank_consistency_scan_err_p4",
                    "p4 模式需要以 // 开头的 depot 路径。",
                )
        if "stale_days" in tool_params and not _is_non_negative_int(tool_params.get("stale_days")):
            return False, "tool_params.stale_days must be a non-negative integer."
        if "alert_min_anomalies" in tool_params and not _is_non_negative_int(
            tool_params.get("alert_min_anomalies")
        ):
            return False, "tool_params.alert_min_anomalies must be a non-negative integer."
        if "alert_on_anomaly" in tool_params and type(tool_params["alert_on_anomaly"]) is not bool:
            return False, "tool_params.alert_on_anomaly must be a boolean."
        for flag in ("check_md5", "trace_committer"):
            if flag in tool_params and not isinstance(tool_params.get(flag), (bool, int)):
                coerced = _as_bool(tool_params.get(flag), None)
                if coerced is None:
                    return False, f"tool_params.{flag} must be a boolean."
        return True, ""

    def require_cli_action_permissions(self, params, policy):
        options = self._extract_tool_params(params)
        mode = str(options.get("mode") or params.get("mode") or "directory").strip().lower()
        if mode == "p4":
            policy.require_vcs("Bank consistency scanning reads P4 depot metadata.")
        if options.get("alert_on_anomaly") is True:
            policy.require_notification()

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        self.apply_params_snapshot(params)
        tool_params = self._resolved_tool_params(params)
        ok, error = self.validate_params({"tool_params": tool_params})
        if not ok:
            self._emit(context, error)
            return self._result(error, [], success=False)

        mode = str(tool_params.get("mode") or "directory").strip().lower()
        if not getattr(context, "interactive", False):
            from watt.agent.permissions import PermissionPolicy
            self.require_cli_action_permissions(
                {"tool_params": tool_params}, getattr(context, "permission_policy", None) or PermissionPolicy()
            )
        platforms = parse_csv_names(str(tool_params.get("platforms") or ""), DEFAULT_PLATFORMS)
        mobile = parse_csv_names(
            str(tool_params.get("mobile_platforms") or ""), DEFAULT_MOBILE_PLATFORMS
        )
        tiers = parse_csv_names(str(tool_params.get("tiers") or ""), DEFAULT_TIERS)
        stale_days = _as_int(tool_params.get("stale_days"), 0)
        check_md5 = _as_bool(tool_params.get("check_md5"), True)
        trace_committer = _as_bool(tool_params.get("trace_committer"), True)
        alert_on = tool_params.get("alert_on_anomaly") is True
        alert_min = _as_int(tool_params.get("alert_min_anomalies"), 1)
        config = ScanConfig(
            platforms=platforms,
            mobile_platforms=mobile,
            tiers=tiers,
            stale_days=stale_days,
            check_md5=check_md5 if mode == "directory" else False,
        )

        self._emit(context, "=" * 50)
        self._emit(context, self._tx("bank_consistency_scan_title_line", "Bank 一致性审查"))
        self._emit(context, "=" * 50)
        self._emit(
            context,
            self._tx(
                "bank_consistency_scan_log_mode",
                "模式：{0}",
                mode,
            ),
        )

        try:
            records, deleted, skipped, scan_root, client = self._collect(
                mode, tool_params, config, context
            )
        except ScanCancelled:
            message = self._tx("task_cancelled", "Operation cancelled.")
            self._emit(context, message)
            return self._result(message, [], success=False)
        except P4CommandError as exc:
            message = self._tx("bank_consistency_scan_err_p4_cmd", "P4 命令失败：{0}", exc)
            self._emit(context, message)
            return self._result(message, [], success=False)
        except OSError as exc:
            message = str(exc)
            self._emit(context, message)
            return self._result(message, [], success=False)

        if self.is_cancelled():
            message = self._tx("task_cancelled", "Operation cancelled.")
            self._emit(context, message)
            return self._result(message, [], success=False)

        if mode == "p4" and check_md5:
            self._emit(
                context,
                self._tx(
                    "bank_consistency_scan_log_skip_md5",
                    "p4 模式跳过 md5：P4Client 无法在不落盘的情况下做 print 哈希。",
                ),
            )

        all_records = list(records) + list(deleted)
        result = analyze(all_records, config)
        result.skipped = skipped
        result.stats.skipped = skipped
        if deleted and not result.deleted:
            result.deleted = list(deleted)

        if mode == "p4" and client is not None:
            self._enrich_p4(
                result,
                records,
                deleted,
                client,
                scan_root,
                str(tool_params.get("compare_branch_path") or "").strip(),
                trace_committer,
                context,
            )

        summary = self._summary_line(result)
        self._emit(context, summary)
        if result.deleted:
            self._emit(
                context,
                self._tx(
                    "bank_consistency_scan_log_deleted",
                    "{0} 个 headAction=delete 视为不存在",
                    len(result.deleted),
                ),
            )
        if skipped:
            self._emit(
                context,
                self._tx(
                    "bank_consistency_scan_log_skipped",
                    "{0} 个 .bnk 未识别平台目录，已跳过",
                    skipped,
                ),
            )
        self._log_findings(result.findings, context)

        items = [self._finding_item(finding) for finding in result.findings]
        tool_result = self._result(summary, items, success=True)
        self._maybe_alert(result, summary, mode, alert_on, alert_min)
        return tool_result

    def _collect(
        self,
        mode: str,
        tool_params: Dict[str, Any],
        config: ScanConfig,
        context,
    ):
        if mode == "directory":
            root = str(tool_params.get("root_path") or "").strip()
            self._emit(
                context,
                self._tx("bank_consistency_scan_log_scan_dir", "扫描目录：{0}", root),
            )
            records, skipped = collect_directory_records(
                root,
                config.platforms,
                config.tiers,
                check_md5=config.check_md5,
                is_cancelled=self.is_cancelled,
            )
            return records, [], skipped, root, None

        p4_path = str(tool_params.get("p4_path") or "").strip()
        self._emit(
            context,
            self._tx("bank_consistency_scan_log_scan_p4", "扫描 depot：{0}", p4_path),
        )
        client = P4Client(
            cwd="",
            executable=resolve_p4_executable(),
            timeout=120,
            is_cancelled=self.is_cancelled,
        )
        collected = collect_p4_records(
            client,
            p4_path,
            config.platforms,
            config.tiers,
            log=lambda message: self._emit(context, message),
            is_cancelled=self.is_cancelled,
        )
        return (
            collected.records,
            collected.deleted,
            collected.skipped,
            collected.scan_root,
            client,
        )

    def _enrich_p4(
        self,
        result: AnalysisResult,
        records: Sequence[BankFileRecord],
        deleted: Sequence[BankFileRecord],
        client: P4Client,
        scan_root: str,
        compare_path: str,
        trace_committer: bool,
        context,
    ) -> None:
        interesting = [
            finding
            for finding in result.findings
            if finding.severity in {"anomaly", "exempt"}
        ]
        if trace_committer:
            changes: List[str] = []
            for finding in interesting:
                for cl in finding.changes:
                    if cl not in changes:
                        changes.append(cl)
            if changes:
                self._emit(
                    context,
                    self._tx(
                        "bank_consistency_scan_log_describe",
                        "追溯 {0} 个 changelist 提交人",
                        len(changes),
                    ),
                )
                infos = describe_changes(client, changes, is_cancelled=self.is_cancelled)
                for finding in interesting:
                    authors = []
                    for cl in finding.changes:
                        info = infos.get(cl)
                        if info is None:
                            continue
                        label = info.author or info.user or cl
                        authors.append(f"{label} (CL{info.change or cl})")
                    if authors:
                        finding.evidence = (
                            finding.evidence + "；提交人：" + "、".join(authors)
                        )
                        finding.payload["authors"] = authors

        if interesting:
            self._trace_missing_slots(
                interesting, records, deleted, client, scan_root, context
            )

        if compare_path.startswith("//") and interesting:
            involved: List[BankFileRecord] = []
            seen_paths = set()
            for finding in interesting:
                for record in records_for_findings(records, finding.module, finding.bank):
                    if record.path and record.path not in seen_paths:
                        seen_paths.add(record.path)
                        involved.append(record)
            self._emit(
                context,
                self._tx(
                    "bank_consistency_scan_log_branch",
                    "对照分支：{0}",
                    compare_path,
                ),
            )
            compared = compare_branch_files(
                client,
                scan_root,
                compare_path,
                involved,
                is_cancelled=self.is_cancelled,
            )
            self._attach_branch_evidence(interesting, records, compared)

    def _trace_missing_slots(
        self,
        findings: Sequence[Finding],
        records: Sequence[BankFileRecord],
        deleted: Sequence[BankFileRecord],
        client: P4Client,
        scan_root: str,
        context,
    ) -> None:
        deleted_index = {(item.module, item.bank, item.platform, item.tier) for item in deleted}
        for finding in findings:
            gaps = finding.payload.get("gaps") or []
            notes: List[str] = []
            for gap in gaps:
                tier = str(gap.get("tier") or "")
                for platform in gap.get("missing") or []:
                    key = (finding.module, finding.bank, platform, tier)
                    if key in deleted_index:
                        notes.append(f"{platform}_{tier or 'standard'} 已删除")
                        continue
                    depot = expected_depot_path(
                        scan_root, finding.module, platform, tier, finding.bank
                    )
                    status = filelog_status(client, depot)
                    if status == "never":
                        notes.append(f"{platform}_{tier} 从未存在")
                    elif status == "deleted":
                        notes.append(f"{platform}_{tier} 曾存在后删除")
            if notes:
                finding.evidence = finding.evidence + "；" + "；".join(notes)
                self._emit(context, f"  [{finding.bank}] " + "；".join(notes))

    def _attach_branch_evidence(
        self,
        findings: Sequence[Finding],
        records: Sequence[BankFileRecord],
        compared: Dict[str, BranchCompare],
    ) -> None:
        by_bank = {}
        for record in records:
            by_bank.setdefault((record.module, record.bank), []).append(record)
        for finding in findings:
            infos = [
                compared[record.path]
                for record in by_bank.get((finding.module, finding.bank), [])
                if record.path in compared
            ]
            if not infos:
                continue
            same_change = all(item.same_change for item in infos if item.same_change is not None)
            same_size = all(item.same_size for item in infos if item.same_size is not None)
            existed = any(item.exists for item in infos)
            if not existed:
                finding.evidence += "；对照分支无对应文件"
                continue
            bits = []
            if any(item.same_change is not None for item in infos):
                bits.append("same_change" if same_change else "change_differs")
            if any(item.same_size is not None for item in infos):
                bits.append("same_size" if same_size else "size_differs")
            if bits:
                finding.evidence += "；对照分支 " + "/".join(bits)
            finding.payload["branch_same_change"] = same_change if existed else None
            finding.payload["branch_same_size"] = same_size if existed else None

    def _finding_item(self, finding: Finding) -> Dict[str, str]:
        headers = self._headers()
        return {
            headers[0]: finding.bank,
            headers[1]: finding.module,
            headers[2]: self._severity_label(finding.severity),
            headers[3]: self._rule_label(finding.rule),
            headers[4]: "、".join(finding.platforms),
            headers[5]: finding.evidence,
            headers[6]: finding.risk,
        }

    def _headers(self) -> List[str]:
        return [self._tx(key, default) for key, default in zip(_HEADER_KEYS, _HEADER_DEFAULTS)]

    def _severity_label(self, severity: str) -> str:
        mapping = {
            "anomaly": ("bank_consistency_scan_severity_anomaly", "异常"),
            "exempt": ("bank_consistency_scan_severity_exempt", "豁免（正常但可疑）"),
            "hint": ("bank_consistency_scan_severity_hint", "提示"),
        }
        key, default = mapping.get(severity, ("", severity))
        return self._tx(key, default) if key else severity

    def _rule_label(self, rule: str) -> str:
        mapping = {
            "R1": ("bank_consistency_scan_rule_r1", "R1 覆盖缺失"),
            "R2": ("bank_consistency_scan_rule_r2", "R2 同批豁免"),
            "R3": ("bank_consistency_scan_rule_r3", "R3 冗余拷贝"),
            "R4": ("bank_consistency_scan_rule_r4", "R4 内容过期"),
            "R5": ("bank_consistency_scan_rule_r5", "R5 非移动端信息"),
        }
        key, default = mapping.get(rule, ("", rule))
        return self._tx(key, default) if key else rule

    def _summary_line(self, result: AnalysisResult) -> str:
        stats = result.stats
        return self._tx(
            "bank_consistency_scan_summary",
            format_summary(stats),
            stats.modules,
            stats.banks,
            stats.files,
            stats.anomalies,
            stats.exempt,
            stats.hints,
        )

    def _log_findings(self, findings: Sequence[Finding], context) -> None:
        if not findings:
            self._emit(
                context,
                self._tx("bank_consistency_scan_log_none", "未发现异常、豁免或提示。"),
            )
            return
        for finding in findings:
            self._emit(
                context,
                f"[{self._severity_label(finding.severity)}] {finding.bank}  "
                f"{finding.module}  {self._rule_label(finding.rule)}  "
                f"{'、'.join(finding.platforms)}  {finding.evidence}",
            )

    def _maybe_alert(
        self,
        result: AnalysisResult,
        summary: str,
        mode: str,
        alert_on: bool,
        alert_min: int,
    ) -> None:
        anomaly_count = result.stats.anomalies
        if not alert_on or anomaly_count < max(0, int(alert_min)):
            return
        top = [
            finding
            for finding in result.findings
            if finding.severity == "anomaly"
        ][:5]
        lines = [summary] + [
            f"- {item.bank} ({item.module}): {item.evidence}" for item in top
        ]
        content = "\n".join(lines)
        try:
            from watt.core.notification.service import NotificationService

            NotificationService.instance().send(
                "WATT · Bank 一致性审查",
                content,
            )
        except Exception:
            logging.getLogger(__name__).warning("Bank alert could not be dispatched", exc_info=True)
        try:
            from watt.core.history import record_operation

            record_operation(
                kind="alert",
                tool_id="bank_consistency_scan",
                tool_name=self._tx(
                    "tool.bank_consistency_scan.name", "Bank 一致性审查"
                ),
                status="info",
                message=summary,
                extra={
                    "anomalies": anomaly_count,
                    "exempt": result.stats.exempt,
                    "mode": mode,
                },
            )
        except Exception:
            logging.getLogger(__name__).warning("Bank alert could not be recorded", exc_info=True)

    def _result(
        self,
        message: str,
        items: List[Dict[str, str]],
        *,
        success: bool,
    ) -> ToolResult:
        headers = self._headers()
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=headers,
            row_func=lambda item: [str(item.get(header, "")) for header in headers],
            filename_base="BankConsistencyReport",
            can_fix=False,
        )

    def _resolved_tool_params(self, params: Dict[str, Any] | None) -> Dict[str, Any]:
        extracted = self._extract_tool_params(params if isinstance(params, dict) else {})
        merged: Dict[str, Any] = {}
        for key, value in (self._snapshot or {}).items():
            if key in _RESERVED_SNAPSHOT:
                continue
            merged[key] = value
        merged.update(extracted)
        if not str(merged.get("mode") or "").strip():
            snap_mode = str((self._snapshot or {}).get("mode") or "").strip()
            top_mode = ""
            if isinstance(params, dict):
                top_mode = str(params.get("mode") or "").strip()
            merged["mode"] = snap_mode or top_mode or "directory"
        return merged

    def _emit(self, context, message: str) -> None:
        logged = False
        log = getattr(context, "log", None) if context is not None else None
        if callable(log):
            try:
                log(message)
                logged = True
            except TypeError:
                log(message, None)
                logged = True
        if not logged:
            self.log(message)

    def _tx(self, key: str, default: str, *args: Any) -> str:
        text = self.t(key, *args) if args else self.t(key)
        if not text or text == key:
            if args:
                try:
                    return default.format(*args)
                except (IndexError, KeyError, ValueError):
                    return default
            return default
        return text


def _param_default(key: str) -> Any:
    defaults = {
        "mode": "directory",
        "root_path": "",
        "p4_path": "",
        "compare_branch_path": "",
        "platforms": ",".join(DEFAULT_PLATFORMS),
        "mobile_platforms": ",".join(DEFAULT_MOBILE_PLATFORMS),
        "tiers": ",".join(DEFAULT_TIERS),
        "stale_days": 0,
        "check_md5": True,
        "trace_committer": True,
        "alert_on_anomaly": False,
        "alert_min_anomalies": 1,
    }
    return defaults.get(key, "")


def _as_bool(value: Any, default: Optional[bool]) -> Optional[bool]:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_non_negative_int(value: Any) -> bool:
    try:
        return int(value) >= 0
    except (TypeError, ValueError):
        return False
