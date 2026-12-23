"""Resolve a pending WAV batch against the current project's live Sound sources."""
from pathlib import Path

from watt.core.mono_recovery import pending_sources, recover_batch
from ..audio_source_scan import live_sources
from ..check_streaming.planning import object_key
from ..utils import ToolResult


def current_project(tool):
    response = tool.safe_call_waapi("ak.wwise.core.object.get", {
        "from": {"ofType": ["Project"]}, "options": {"return": ["id", "filePath"]},
    })
    rows = response.get("return") if isinstance(response, dict) and "error" not in response else None
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise ValueError("Cannot bind the WAV batch to a single live Wwise project.")
    project = rows[0]
    path = project.get("filePath")
    expected = getattr(tool._context, "project_file_path", "")
    if (not project.get("id") or not isinstance(path, str) or not Path(path).is_absolute()
            or (expected and Path(expected) != Path(path))):
        raise ValueError("Unconfirmed Wwise project identity.")
    return project


def _rows(tool, target, expected):
    ids = [object_key(value) for value in target["ids"]]
    if len(set(ids)) != len(ids) or set(ids) != {sound for sound, _ in expected}:
        raise ValueError("Supply all and only the Sound IDs from the pending WAV recovery.")
    sounds = tool._resolve_target_objects(target)
    if (len(sounds) != len(ids) or any(s.get("type") != "Sound" for s in sounds)
            or {object_key(s.get("id")) for s in sounds} != set(ids)):
        raise ValueError("WAV recovery requires a complete set of Sound targets.")
    rows, seen = {}, set()
    for group in live_sources(tool, sounds):
        for source in group:
            pair = (object_key(source["obj"]["id"]), source["source_guid"])
            if pair not in expected:
                continue  # e.g. a mono source that was excluded from conversion
            if pair in seen or source["reason"] or not source["filepath"]:
                raise ValueError("Cannot verify a WAV source in the pending batch.")
            seen.add(pair)
            path = Path(source["filepath"])
            if not path.is_absolute() or path.is_symlink():
                raise ValueError("Unsafe source path for WAV recovery.")
            row = rows.setdefault(path, {"filepath": str(path), "sources": []})
            row["sources"].append({"sound_guid": pair[0], "source_guid": pair[1]})
    if seen != expected:
        raise ValueError("Missing or changed source in the pending WAV batch.")
    return list(rows.values())


def run_recovery(tool, params, context):
    project = current_project(tool)
    expected = set(pending_sources(project))
    target = params["target"]
    if target["mode"] == "project":
        ids = sorted({sound for sound, _ in expected})
        return ToolResult(True, f"{len(ids)} Sound(s) in pending WAV recovery.",
                          plan={"backend": "waapi", "read_only": True, "recovery": {"sound_ids": ids}})
    if not expected:
        raise ValueError("No pending WAV recovery for the current project.")
    files = _rows(tool, target, expected)
    plan = recover_batch(files, project=project, cancelled=tool.is_cancelled)
    tool.verify_live_plan(plan)
    behavior = params.get("behavior", {})
    if behavior.get("apply_fix"):
        policy = getattr(context, "permission_policy", None)
        approval = tool._live_approval
        if (policy is None or not approval or not approval.verified
                or approval.expected_id != behavior.get("live_plan_id")):
            raise ValueError("WAV recovery requires a confirmed CLI preview and filesystem permission.")
        policy.require_filesystem("Restore the exact interrupted WAV batch.")
        plan = recover_batch(files, project=project, cancelled=tool.is_cancelled, recovery_id=plan["recovery_id"])
    # Keep the potentially large file list under the CLI's normal truncation policy.
    details = plan.pop("files")
    return ToolResult(True, f"WAV recovery {plan['status']} ({len(files)} files).",
                      plan={"backend": "waapi", "recovery": plan, "files": details}, items=details,
                      headers=["WAV", "Status"], row_func=lambda item: [item["filepath"], item["status"]])
