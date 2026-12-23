"""JSON schemas and serialization helpers for WATT CLI/Agent output."""

from __future__ import annotations

from typing import Any, Callable, Iterable, TYPE_CHECKING

if TYPE_CHECKING:
    from watt.tools.utils import ToolResult

# Default cap for serialized `items`. Pass item_limit=None to disable (output.all / output_all).
DEFAULT_ITEM_LIMIT = 5000


def make_success(
    *,
    tool_id: str | None = None,
    command: str | None = None,
    run_id: str | None = None,
    message: str = "OK",
    duration_ms: int | None = None,
    data: dict | None = None,
    logs: list[str] | None = None,
) -> dict:
    """Create a standard success envelope."""
    payload: dict[str, Any] = {
        "ok": True,
        "message": message,
    }
    if command:
        payload["command"] = command
    if tool_id:
        payload["tool_id"] = tool_id
    if run_id:
        payload["run_id"] = run_id
    if duration_ms is not None:
        payload["duration_ms"] = duration_ms
    if data:
        payload.update(data)
    if logs is not None:
        payload["logs"] = logs
    return payload


def make_error(
    *,
    code: str,
    message: str,
    tool_id: str | None = None,
    command: str | None = None,
    recoverable: bool = False,
    logs: list[str] | None = None,
    hint: str | None = None,
    usage: str | None = None,
) -> dict:
    """Create a standard error envelope."""
    error: dict[str, Any] = {
        "code": code,
        "message": message,
        "recoverable": recoverable,
    }
    if hint:
        error["hint"] = hint
    payload: dict[str, Any] = {
        "ok": False,
        "error": error,
    }
    if command:
        payload["command"] = command
    if tool_id:
        payload["tool_id"] = tool_id
    if usage:
        payload["usage"] = usage
    if logs is not None:
        payload["logs"] = logs
    return payload


def serialize_value(value: Any) -> Any:
    """Best-effort conversion of arbitrary tool data into JSON-safe values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): serialize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [serialize_value(v) for v in value]
    return str(value)


def serialize_table_row(result: ToolResult, item: Any) -> Any:
    """Render a report row against its declared columns, preserving formatting errors."""
    if not result.headers:
        return serialize_value(item)
    cells = result.row_func(item)
    return {
        str(header): serialize_value(cells[i]) if i < len(cells) else ""
        for i, header in enumerate(result.headers)
    }


def _serialize_rows(result: ToolResult, limit: int | None = None,
                    prefer_item: Callable[[Any], bool] | None = None) -> list[Any]:
    rows: list[Any] = []
    items: Iterable[Any] = result.items or []
    if prefer_item is not None and limit is not None and 0 < limit < len(result.items):
        # Fill the remaining slots with the earliest other rows, then restore
        # report order. Only the serialized view changes, never the source plan.
        preferred, others = [], []
        for index, item in enumerate(items):
            if prefer_item(item):
                preferred.append(index)
                if len(preferred) == limit:
                    break
            elif index < limit:
                others.append(index)
        keep = sorted(preferred + others[:limit - len(preferred)])
        items = (result.items[index] for index in keep)
    for index, item in enumerate(items):
        if limit is not None and index >= limit:
            break
        try:
            rows.append(serialize_table_row(result, item))
        except Exception:
            # CLI JSON can retain raw evidence even when it cannot be shown as a table.
            rows.append(serialize_value(item))
    return rows


def serialize_tool_result(
    result: ToolResult | None,
    *,
    include_items: bool = True,
    item_limit: int | None = DEFAULT_ITEM_LIMIT,
    prefer_item: Callable[[Any], bool] | None = None,
) -> dict:
    """Serialize a ToolResult into the CLI data section.

    ``item_limit`` defaults to ``DEFAULT_ITEM_LIMIT``. Pass ``None`` to serialize
    every item (CLI ``output.all`` / ``output_all``). When the cap is hit, the
    payload includes ``items_truncated: true`` and ``total_items``. When truncating,
    reserve slots for rows matching ``prefer_item`` in their original order.
    """
    if result is None:
        return {
            "success": True,
            "message": "Tool completed without a result payload.",
            "summary": {
                "items": 0,
                "fix_available": False,
            },
            "items": [],
            "artifacts": [],
        }

    total_items = len(result.items or [])
    data: dict[str, Any] = {
        "success": bool(result.success),
        "message": result.message,
        "summary": {
            "items": total_items,
            "fix_available": bool(result.can_fix),
        },
        "headers": serialize_value(result.headers or []),
        "artifacts": [],
    }
    if getattr(result, "plan", None) is not None:
        plan = dict(result.plan)
        for key in ("changes", "coverage", "issues", "files"):
            rows = plan.get(key)
            if item_limit is not None and isinstance(rows, list) and len(rows) > item_limit:
                plan["truncated"] = True
                plan[f"total_{key}"] = len(rows)
                plan[key] = rows[:item_limit]
        verification = plan.get("verification")
        if item_limit is not None and isinstance(verification, dict):
            details = verification.get("details")
            if isinstance(details, list) and len(details) > item_limit:
                plan["truncated"] = True
                plan["verification"] = {
                    **verification, "total_details": len(details), "details": details[:item_limit],
                }
        scope = plan.get("event_scope")
        if item_limit is not None and isinstance(scope, dict) and isinstance(scope.get("references"), list):
            refs = scope["references"]
            retained = []
            if len(refs) > item_limit:
                plan["truncated"] = True
            for ref in refs[:item_limit]:
                sound_ids = ref.get("sound_ids", [])
                if len(sound_ids) > item_limit:
                    plan["truncated"] = True
                    ref = {**ref, "sound_ids": sound_ids[:item_limit], "total_sound_ids": len(sound_ids)}
                retained.append(ref)
            plan["event_scope"] = {**scope, "references": retained}
        data["plan"] = serialize_value(plan)
    if include_items:
        data["items"] = _serialize_rows(result, item_limit, prefer_item)
        if item_limit is not None and total_items > item_limit:
            data["items_truncated"] = True
            data["total_items"] = total_items
    return data
