"""Resolve live scopes once. A project query already contains every descendant."""

from .live_properties import PropertyReadError, check_scope, identity


def query_live_targets(tool, target):
    """Read target rows, preserving legacy responses that omit project paths."""
    mode = target.get("mode", "selection")
    if tool._context and tool._context.target_resolver:
        rows = tool._context.target_resolver.resolve(target)
    else:
        uri, field = "ak.wwise.core.object.get", "return"
        request = {"options": {"return": ["id", "name", "type", "path"]}}
        if mode == "selection":
            # BaseTool.get_selected_objects collapses a failed call to an empty selection.
            uri, field = "ak.wwise.ui.getSelectedObjects", "objects"
        elif mode == "project":
            request["from"] = {"path": [target.get("root") or "\\Actor-Mixer Hierarchy"]}
            request["transform"] = [{"select": ["descendants"]}]
        elif mode in ("ids", "paths"):
            request["from"] = {mode[:-1]: target.get(mode) or []}
        elif mode == "waql":
            query = target.get("query") or target.get("waql")
            if not isinstance(query, str) or not query.strip():
                raise PropertyReadError("Missing WAQL query.")
            request["waql"] = query.strip()
        else:
            raise PropertyReadError(f"Invalid target: {mode}")
        response = tool.safe_call_waapi(uri, request)
        rows = response.get(field) if isinstance(response, dict) and "error" not in response else None
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not row.get("id") or not row.get("type") for row in rows
    ):
        raise PropertyReadError(f"Invalid WAAPI target response: {mode}")
    return rows


def resolve_live_targets(tool, target):
    """Verify explicit targets and deduplicate fully described project rows."""
    mode = target.get("mode", "selection")
    rows = query_live_targets(tool, target)
    if mode in ("ids", "paths"):
        return check_scope(target, rows)
    if mode != "project":
        return rows
    unique = {}
    for row in rows:
        key = identity(row.get("id"))
        if not isinstance(row.get("name"), str) or not row.get("path"):
            raise PropertyReadError(f"Incomplete project row: {key}")
        if key in unique and any(row[k] != unique[key][k] for k in ("type", "path", "name")):
            raise PropertyReadError(f"Conflicting project rows: {key}")
        unique.setdefault(key, row)
    return list(unique.values())


def nested_only(rows):
    """Replicate descendants-only on a resolved project without re-querying each row."""
    paths = {row["path"].casefold() for row in rows}
    return [row for row in rows if row["path"].rpartition("\\")[0].casefold() in paths]


def sounds(tool, selected, include_descendants, page=None):
    """Collect unique Sounds. An AudioFileSource below a Sound cannot contain another Sound."""
    found = {}
    for i, obj in enumerate(selected):
        if tool.is_cancelled():
            raise InterruptedError("Operation cancelled.")
        tool.update_progress(i + 1, len(selected), page)
        if obj.get("type") == "Sound":
            found.setdefault(identity(obj.get("id")), obj)
        elif include_descendants:
            response = tool.safe_call_waapi("ak.wwise.core.object.get", {
                "from": {"id": [obj["id"]]}, "transform": [{"select": ["descendants"]}],
                "options": {"return": ["id", "name", "type", "path"]},
            })
            rows = response.get("return") if isinstance(response, dict) and "error" not in response else None
            if not isinstance(rows, list) or any(not isinstance(row, dict) or not row.get("id")
                                                 or not row.get("type") for row in rows):
                raise PropertyReadError(f"Incomplete descendants for {obj['id']}.")
            for row in rows:
                if row["type"] == "Sound":
                    found.setdefault(identity(row["id"]), row)
    if tool.is_cancelled():
        raise InterruptedError("Operation cancelled.")
    return list(found.values())
