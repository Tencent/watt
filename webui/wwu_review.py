"""Render saved-project evidence independently of the connected editor."""
from copy import copy
import json

from watt.i18n import get_language
from .catalog import load_tool_i18n


def _change_line(change, row):
    guid = change["guid"]
    scope = change["scope"]
    if "platform" in change:
        scope += f" {change['platform']}"
    label = f"{row.get('path') or row.get('name') or guid} {guid}"
    if row.get("container_name"):
        label += f" | {row['container_name']} {row.get('container_guid', '')}".rstrip()
    old, new = change["old_value"], change["target_value"]
    if change["property"] == "Notes":
        old, new = json.dumps(old, ensure_ascii=False), json.dumps(new, ensure_ascii=False)
    return f"{label} | {change['property']} ({scope}): {old} → {new}"


def _pick_review_rows(runtime, plan, coverage, content, page):
    rows = []
    for change in plan["changes"]:
        obj = coverage[change["guid"]]
        rows.append({"id": change["row_id"], "work_unit": obj["work_unit"],
                     "label": _change_line(change, obj)})
    allowed = {row["id"] for row in rows}
    if len(allowed) != len(rows) or plan.get("unverified"):
        return False, None
    reply = runtime.dialog_manager.show_fix_or_export_dialog(
        title=runtime.translate("wwu_confirm_title"), content=content, page=page,
        fix_button_text=runtime.translate("wwu_apply"), selectable=True, items=rows,
        item_formatter=lambda row: row["label"], item_id=lambda row: row["id"],
    )
    if not isinstance(reply, dict) or runtime.is_cancelled():
        return False, None
    picked = reply.get("selected_ids")
    if (not isinstance(picked, list) or not picked or not all(isinstance(k, str) and k in allowed for k in picked)
            or len(set(picked)) != len(picked)):
        return False, None
    if reply.get("choice") == "export":
        selected = set(picked)
        runtime.dialog_manager.show_csv_export_dialog(
            title=runtime.translate("save_report"), default_filename="WWU_Review",
            headers=["Row ID", "Work Unit", "Change"], items=[r for r in rows if r["id"] in selected],
            row_func=lambda row: [row["id"], row["work_unit"], row["label"]], page=page,
        )
    return reply.get("choice") == "fix", picked


def _wav_lines(plan):
    """Require the complete conversion or recovery footprint before offering approval."""
    files = plan.get("files") or []
    impact = plan.get("impact") or {}
    rows = {item["filepath"]: item for item in impact.get("files", [])}
    if (not files or len(rows) != len(files) or len(rows) != len(impact["files"])
            or rows.keys() != {item["filepath"] for item in files}
            or impact.get("summary", {}).get("files") != len(files)):
        return []
    recovery = "recovery" in plan
    lines = []
    for item in files:
        path = item["filepath"]
        row = rows[path]
        if row["blockers"] or not row["sources"]:
            return []
        if recovery:
            if item["status"] not in ("restore", "original"):
                return []
            detail = f"{item['status']} | {item['backup']}"
        else:
            if item["status"] != "planned":
                return []
            detail = f"{item['channels']} → 1 | {plan['convert_mode']}"
        lines.append(f"WAV | {path} | {detail} | SHA256 {item['sha256']}")
        for link in row["sources"]:
            lines.append(f"{link['owner']} | {link['source_guid']} | {link['language']} | "
                         f"{link['activity']} | {', '.join(link['platforms'])} | {path}")
    for key in ("owners", "events", "banks"):
        for obj in impact.get(key, []):
            lines.append(f"{obj['type']} | {obj['id']} | {obj.get('path') or obj['name']}")
    return lines


def confirm_plan(runtime, tool_id, plan, page):
    """Return confirmation and, only for the suite, explicitly selected property row IDs."""
    tr = runtime.translate
    project, token = plan["project_file"], plan["plan_id"]
    changes = plan.get("changes") or []
    if tool_id == "check_mono":
        lines = _wav_lines(plan)
        if not lines:
            return False, None
        pack = load_tool_i18n(tool_id, get_language())
        content = pack["check_mono_wwu_impact"].format(project, token, **plan["impact"]["summary"])
    elif changes:
        coverage = {row["guid"]: row for row in plan["coverage"]}
        content = tr("wwu_confirm_plan", project, len(changes), token)
        if tool_id == "smart_review_suite":
            return _pick_review_rows(runtime, plan, coverage, content, page)
        lines = [_change_line(change, coverage[change["guid"]]) for change in changes]
        for row in coverage.values():
            if row["status"] != "needs_fix":
                lines.append(f"{row.get('path') or row.get('name')} {row['guid']} | "
                             f"{row['status']} {row.get('reason', '')}".rstrip())
        if tool_id == "property_copy":
            source = plan["source"]
            lines.insert(0, f"Source | {source['path']} | {source['guid']} | {source['work_unit']}")
        elif tool_id == "smart_reference_copy":
            if plan.get("mode") not in ("clone", "generate", "wizard") or not plan.get("files"):
                return False, None
            pack = load_tool_i18n(tool_id, get_language())
            if plan["mode"] == "wizard":
                from .reference_wizard import draft_rows, has_manifest
                if not has_manifest(plan):
                    return False, None
                draft = [" | ".join(str(value) for value in row if value) for row in draft_rows(plan, pack)]
                lines = draft + lines
            confirm_key = "refwizard_confirm" if plan["mode"] == "wizard" else "smart_reference_copy_wwu_confirm"
            content = pack[confirm_key].format(
                project, token, len(changes), len(plan["files"]), len(plan["media"]), len(plan["shared_media"]))
            lines.extend(f"{row['action']} | {row['path']}" for row in plan["files"])
            lines.extend(f"WAV | {row['input']} → {row['path']} | SHA256 {row['sha256']}" for row in plan["media"])
            lines.extend(f"Shared WAV | {path}" for path in plan["shared_media"])
            lines.extend(f"Shared | {key}" for key in plan["shared"])
    else:
        return False, None
    choice = runtime.dialog_manager.show_confirm_dialog(
        title=tr("wwu_confirm_title"), content=content, items=lines, max_display=min(100, len(lines)),
        paged_report=True, page=page,
        buttons=[{"key": "apply", "text": tr("wwu_apply"), "primary": True},
                 {"key": "cancel", "text": tr("btn_cancel")}],
    )
    return choice == "apply", None


def report_table(tool_id, result):
    """Keep evidence visible on cancel and in exports without altering the original signed plan."""
    plan = result.plan
    table = copy(result)
    if tool_id == "check_mono":
        recovery = plan.get("recovery") or {}
        if recovery.get("sound_ids"):
            table.headers = ["Sound GUID"]
            table.items = recovery["sound_ids"]
            table.row_func = lambda key: [key]
            table.filename_base = "Pending_WAV_Recovery"
        elif plan.get("impact"):
            files = {row["filepath"]: row for row in plan["impact"]["files"]}
            decisions = {row["filepath"]: row for row in plan.get("files", [])}

            def wav_row(item):
                row = files.get(item.get("filepath"), {})
                decision = decisions.get(item.get("filepath"), {})
                return [*result.row_func(item), decision.get("status", ""), len(row.get("sources", [])),
                        ", ".join(row.get("blockers", [])) or decision.get("reason", ""), decision.get("backup", "")]

            table.headers = [*result.headers, "WAV", "Sources", "Blockers", "Backup"]
            table.row_func = wav_row
    elif tool_id == "check_empty_structures" and "candidates" in plan:
        candidates = {row["guid"]: row for row in plan["candidates"]}

        def candidate_row(item):
            if isinstance(item, dict):
                return ["Action", item["event_name"], "Event", "", item["reason"], item["target_name"],
                        "", "", "", item["status"], "", item["event_id"], "", "", item["action_id"], item["target_id"]]
            row = candidates[item.object_id]
            links = [f"{edge['kind']} {edge.get('event_name') or edge.get('source_name')} {edge['source']}"
                     for edge in row["incoming"]]
            return [*result.row_func(item), item.object_id, row["work_unit"], "\n".join(links), "", ""]

        table.headers = [*result.headers, "GUID", "WWU", "Incoming", "Action GUID", "Target GUID"]
        table.items = [*result.items, *plan["coverage"]]
        table.row_func = candidate_row
    elif tool_id == "smart_reference_copy" and isinstance(plan.get("wizard"), dict):
        from .reference_wizard import report_rows, display_row
        pack = load_tool_i18n(tool_id, get_language())
        table.headers = pack["refwizard_columns"].split("|")
        table.items = list(report_rows(plan, pack))
        table.row_func = display_row
        table.filename_base = "ReferenceWizard"
        if plan["wizard"].get("conflicts"):
            table.message = pack["refwizard_blocked"].format(len(plan["wizard"]["conflicts"]))
    elif tool_id == "smart_reference_copy" and plan.get("mode") in ("scan", "analyze"):
        # Put the sample analysis first so a large object list cannot hide it in the shell preview.
        roles = plan.get("template", {}).get("roles", {})
        table.headers = [*result.headers, "Observation", "Value"]
        table.items = [[role, "", "", "", "", "observed", "", key, json.dumps(value, ensure_ascii=False)]
                       for role, fields in roles.items() for key, value in fields.items()]
        table.items.extend([*result.row_func(row), "", ""] for row in result.items)
        table.items.extend([edge["kind"], edge["source"], edge["source_path"], edge["target_path"],
                            edge["target_work_unit"], edge["disposition"], edge["reason"], edge["role"], edge["target"]]
                           for edge in plan["references"])
        table.items.extend(["Issue", row["guid"], "", "", "", row["status"], row["reason"], "", ""]
                           for row in plan["issues"])
        table.row_func = lambda row: row
    return table
