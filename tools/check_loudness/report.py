"""Independent thresholds for measured sources, dry gain estimates and explicit captures."""
import json

from ..audio_source_scan import measure_sources, saved_sources
from ..utils import ToolResult
from . import chain

DEFAULTS = {"lufs_i": -23, "momentary_max": -14, "sample_peak": -1}


def _thresholds(opts):
    return {key: opts.get(key + "_threshold", default) for key, default in DEFAULTS.items()}


def _report(opts, plan, rows, interactive, success=True):
    from . import metrics
    mode = opts["mode"]
    thresholds = _thresholds(opts)
    plan.update(mode=mode, thresholds=thresholds, algorithm=metrics.ALGORITHM)
    if mode == "static":
        plan["estimate_excludes"] = chain.LIMITS
        plan["platform"] = opts.get("platform") if plan["backend"] == "wwu" else "current_waapi_platform"
    headers = ["guid", "name", "source_guid", "filepath", "status", "exceeded", "status_codes",
               "lufs_i", "momentary_max", "sample_peak", "duration", "channels", "sample_rate"]
    if mode == "static":
        headers += ["gain_db", "estimated_lufs_i", "estimated_momentary_max",
                    "estimated_sample_peak", "gain_chain"]
    for row in rows:
        data = row.pop("loudness", {})
        codes = list(data.get("status_codes", []))
        if row.get("reason"):
            codes.append(row["reason"])
        row.update(data)
        for key in DEFAULTS:
            row.setdefault(key, None)
        prefix = ""
        if mode == "static":
            prefix = "estimated_"
            if row.get("gain_error"):
                codes.append(row["gain_error"])
            for key in DEFAULTS:
                gain = row.get("gain_db")
                row[prefix + key] = row[key] + gain if row[key] is not None and gain is not None else None
        exceeded = [k for k, v in thresholds.items()
                    if row.get(prefix + k) is not None and row[prefix + k] > v]
        incomplete = any(row.get(prefix + k) is None for k in DEFAULTS)
        status = "above_threshold" if exceeded else "incomplete" if incomplete else "within_threshold"
        row.update(status_codes=codes, status=status, exceeded=exceeded)

    def values(row):
        if not interactive:
            return [row.get(k) for k in headers]
        return [json.dumps(row[k], ensure_ascii=False) if isinstance(row.get(k), (list, dict))
                else "" if row.get(k) is None else str(row[k]) for k in headers]

    plan["coverage"] = rows
    plan["above_threshold"] = sum(bool(row["exceeded"]) for row in rows)
    plan["incomplete"] = sum(bool(row["status_codes"]) for row in rows)
    message = (f"{mode} | {len(rows)} sources, {plan['above_threshold']} above threshold, "
               f"{plan['incomplete']} with missing evidence.")
    if not success:
        message = "Measurement incomplete. " + message
    return ToolResult(success, message, items=rows, headers=headers, row_func=values,
                      filename_base="Loudness_" + mode, can_fix=False, plan=plan)


def scan_files(tool, opts, total, page, interactive, *, ids=None, groups=None):
    from . import metrics
    from ..wwu_review import open_review
    project = opts.get("project_file")

    def scan(groups):
        return measure_sources(tool, groups, total, page, lambda path: metrics.measure(path, tool.is_cancelled),
                               "loudness", lambda value: True)

    try:
        if ids and opts["mode"] == "static":
            with open_review(project, ids, tool.is_cancelled) as batch:
                result = scan(saved_sources(project, ids, tool.is_cancelled, index=batch.index))
                if not result.cancelled:
                    chain.saved_chains(batch, result.coverage, opts.get("platform"))
        else:
            result = scan(saved_sources(project, ids, tool.is_cancelled) if ids else groups)
            if opts["mode"] == "static" and not result.cancelled:
                chain.live_chains(tool, result.coverage)
        return _report(opts, result.plan(project), result.coverage, interactive, not result.cancelled)
    except (OSError, RuntimeError, ValueError) as exc:
        return ToolResult(False, str(exc) or "Measurement cancelled.")


def capture(tool, opts, event, context):
    from . import metrics
    from .render import render
    policy = getattr(context, "permission_policy", None)
    if not policy or not policy.allow_playback:
        return ToolResult(False, "Explicit playback permission required.")
    try:
        capture = render(tool, event, opts.get("capture_seconds", 5))
        plan = {"backend": "waapi", "mode": "render", "capture": capture}
        if not capture.get("wav_path") or capture.get("status_codes"):
            return ToolResult(False, "Capture unavailable. " + ", ".join(capture["status_codes"]), plan=plan)
        data = metrics.measure(capture["wav_path"], tool.is_cancelled)
        row = {"guid": event, "name": capture.get("event_name"), "filepath": capture["wav_path"],
               "loudness": data}
        return _report(opts, plan, [row], getattr(context, "interactive", False), data["lufs_i"] is not None)
    except (OSError, RuntimeError, ValueError) as exc:
        return ToolResult(False, str(exc) or "Measurement cancelled.")
