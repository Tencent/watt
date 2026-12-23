"""Small, bounded GUI links for audio reports, independent of translated columns."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from watt.tools.wwu_request import canonical_guid


def event_inputs(rows):
    """Only confirmed Bank owners or actual Event objects can supply Event GUIDs."""
    inputs = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ids = [row.get("id")] if row.get("type") == "Event" else []
        if row.get("status") == "matched":
            ids.extend(ref.get("event_guid") for ref in row.get("references") or [] if isinstance(ref, dict))
        for guid in ids:
            if isinstance(guid, str) and guid:
                try:
                    inputs[canonical_guid(guid)] = None
                except ValueError:
                    continue
    return list(inputs)


def report_links(tool_id, items, plan):
    """Keep only actionable metadata for rows actually visible in the shared dialog."""
    rows = []
    for row in items[:300]:
        if tool_id == "find_bank":
            rows.append({"inputs": event_inputs([row])})
        else:
            rows.append({k: row[k] for k in (
                "event_id", "event_path", "sound_id", "sound_path", "source_id", "wav_path",
                "event_short_id", "source_short_id", "bank_file", "wem_path",
            ) if isinstance(row, dict) and row.get(k)})
    return {"audio_links": rows, "project_file": str(plan.get("project_file") or ""),
            "backend": plan.get("backend", "waapi")}


def get_single_object(client, source, fields):
    result = client.call("ak.wwise.core.object.get", {"from": source, "options": {"return": fields}})
    rows = result.get("return") if isinstance(result, dict) and not result.get("error") else None
    return rows[0] if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else {}


def activate_row(runtime, run_id, index, action):
    """Use only trusted result metadata. A browser cannot supply paths or object IDs."""
    if (not runtime or runtime.is_running() or type(run_id) is not int or type(index) is not int
            or action not in ("event", "sound", "wav")):
        return False
    payload = runtime.last_tool_result(run_id)
    if not payload or payload["tool_id"] != "event_audio_query":
        return False
    links = payload.get("audio_links", [])
    if not 0 <= index < len(links):
        return False
    row = links[index]
    if action == "wav":
        path = Path(row.get("wav_path", ""))
        if (sys.platform != "win32" or not row.get("source_id") or not path.is_absolute()
                or len(path.drive) != 2 or path.suffix.lower() != ".wav" or not path.is_file()):
            return False
        subprocess.Popen(["explorer.exe", "/select,", str(path)])
        return True

    # A copied .wproj can share every object GUID with the original. Check the
    # active file (not the cached project name) before changing the UI selection.
    project = Path(payload.get("project_file", ""))
    if not project.is_absolute() or not runtime.is_connected():
        return False
    client = runtime.get_client()
    current = get_single_object(client, {"ofType": ["Project"]}, ["filePath"])
    if not current.get("filePath") or Path(current["filePath"]).resolve() != project.resolve():
        return False
    uid = canonical_guid(row.get(action + "_id", ""))
    obj = get_single_object(client, {"id": [uid]}, ["id", "type", "path"])
    expected_path = row.get(action + "_path")
    if (obj.get("type") != action.title() or canonical_guid(obj.get("id", "")) != uid
            or (expected_path and obj.get("path") != expected_path)
            or runtime.is_running() or runtime.last_tool_result(run_id) is not payload):
        return False
    response = client.call("ak.wwise.ui.desktop.selectObjects",
                           {"objects": [{"id": uid, "@SelectionType": "selected"}]})
    return isinstance(response, dict) and not response.get("error")
