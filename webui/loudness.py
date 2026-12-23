"""One-run playback consent and presentation for the loudness panel."""
from watt.tools.wwu_request import canonical_guid

from .audio_query import get_single_object


def confirm_playback(runtime, tool, request, page):
    """Bind the dialog to an exact live Event. Never take consent from browser parameters."""
    opts, target = request["tool_params"], request["target"]
    ids = target.get("ids")
    seconds = opts.get("capture_seconds", 5)
    if (request["behavior"].get("backend", "waapi") != "waapi" or opts.get("project_file")
            or target.get("mode") != "ids" or not isinstance(ids, list) or len(ids) != 1
            or not isinstance(ids[0], str) or type(seconds) not in (int, float) or not 1 <= seconds <= 30
            or not runtime.can_prompt() or runtime.is_cancelled() or not runtime.is_connected()):
        return False
    uid = canonical_guid(ids[0])
    client = runtime.get_client()
    if client is None:
        return False

    def current():
        project = get_single_object(client, {"ofType": ["Project"]}, ["filePath"]).get("filePath")
        event = get_single_object(client, {"id": [uid]}, ["type", "id", "path"])
        if (project and event.get("type") == "Event" and event.get("path")
                and canonical_guid(event.get("id", "")) == uid):
            return project, event["path"]

    identity = current()
    if not identity:
        return False
    response = runtime.dialog_manager.show_confirm_dialog(
        title=tool.t("check_loudness_confirm_title"),
        content=tool.t("check_loudness_confirm_message", seconds),
        items=[*identity, uid],
        buttons=[{"key": "cancel", "text": tool.t("check_loudness_cancel")},
                 {"key": "play_once", "text": tool.t("check_loudness_play_once"), "primary": True}],
        page=page,
    )
    if (response != "play_once" or runtime.is_cancelled() or not runtime.is_connected()
            or runtime.get_client() is not client or current() != identity):
        return False
    request["target"] = {"mode": "ids", "ids": [uid]}
    return True


def localize_report(tool, table):
    """Format a copy, retaining machine-readable metrics in the original evidence."""
    plan = table.plan or {}
    mode = plan.get("mode")
    if mode not in ("loudness", "static", "render"):
        return
    keys = table.headers
    headers = [tool.t("check_loudness_col_" + key) for key in keys]
    statuses = {key: tool.t("check_loudness_status_" + key)
                for key in ("within_threshold", "above_threshold", "incomplete")}
    row_func = table.row_func

    def display(row):
        cells = list(row_func(row))
        for index, key in enumerate(keys):
            if key == "status":
                cells[index] = statuses.get(cells[index], cells[index])
            elif key in ("name", "filepath") and str(cells[index]).lstrip().startswith(("=", "+", "-", "@")):
                cells[index] = "'" + str(cells[index])
        return cells

    table.headers = headers
    table.row_func = display
    summary = "check_loudness_summary" if table.success else "check_loudness_partial_summary"
    table.message = tool.t(summary, tool.t("check_loudness_mode_" + mode), len(table.items),
                           plan.get("above_threshold", 0), plan.get("incomplete", 0))
