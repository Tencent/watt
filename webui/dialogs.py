"""Interactive dialogs for WebView tool execution (blocks the worker thread)."""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Optional

from watt.core.table_export import write_csv_file


class WebDialogManager:
    """Same method names as DialogManager / HeadlessDialogManager, but waits for JS."""

    interactive = True
    # An SSE queue may lose a prompt even while the browser stays connected.
    BROWSER_TIMEOUT = 300

    def __init__(self, runtime: Any):
        self._runtime = runtime
        self._event = threading.Event()
        self._response: Any = None
        self._pending_id: Optional[str] = None
        self._lock = threading.Lock()

    def cancel_all(self) -> None:
        """Unblock any pending worker dialog immediately (e.g. on stop or window close)."""
        with self._lock:
            self._response = None
            self._event.set()

    def respond(self, dialog_id: str, value: Any) -> bool:
        with self._lock:
            if not self._pending_id or dialog_id != self._pending_id or self._event.is_set():
                return False
            self._response = value
            self._event.set()
            return True

    def _ask(self, payload: dict[str, Any], default: Any = "cancel") -> Any:
        dialog_id = str(uuid.uuid4())
        payload = dict(payload)
        payload["id"] = dialog_id
        with self._lock:
            self._pending_id = dialog_id
            self._response = None
            self._event.clear()
        try:
            recipients = self._runtime.show_dialog(payload)
            deadline = time.monotonic() + self.BROWSER_TIMEOUT
            while True:
                answered = self._event.wait(0.2)
                if self._runtime.is_cancelled():
                    return default
                if recipients is not None and (
                    not self._runtime.can_prompt(recipients) or time.monotonic() >= deadline
                ):
                    return default
                if answered:
                    with self._lock:
                        return default if self._response is None else self._response
        finally:
            with self._lock:
                self._pending_id = None

    def _format_items(
        self,
        items: Optional[list[Any]],
        item_formatter: Optional[Callable[[Any], str]],
        max_display: int,
    ) -> list[str]:
        if not items:
            return []
        formatter = item_formatter or (lambda item: str(item))
        visible = list(items[:max_display])
        lines = [str(formatter(item)) for item in visible]
        if len(items) > max_display:
            lines.append(f"... +{len(items) - max_display}")
        return lines

    def show_fix_or_export_dialog(
        self,
        title: str = "",
        content: str = "",
        items: Optional[list[Any]] = None,
        item_formatter: Optional[Callable[[Any], str]] = None,
        max_display: int = 10,
        fix_button_text: Optional[str] = None,
        selectable: bool = False,
        item_id: Optional[Callable[[Any], str]] = None,
        item_disabled: Optional[Callable[[Any], bool]] = None,
        page: Any = None,
        **kwargs: Any,
    ) -> Any:
        """Ask the user to fix, export, or cancel.

        With ``selectable=True`` every item is available in a paged list and
        the JS side answers ``{"choice": key, "selected_ids": [...]}`` instead
        of a bare button key, so callers can apply only the checked rows.
        ``item_disabled`` greys out rows that cannot be fixed.
        """
        tr = getattr(self._runtime, "translate", None)
        buttons = [
            {
                "key": "export",
                "text": kwargs.get("export_text") or (tr("btn_export_only") if tr else "Export"),
                "primary": False,
            },
            {"key": "fix", "text": fix_button_text or (tr("btn_fix") if tr else "Fix"), "primary": True},
            {
                "key": "cancel",
                "text": kwargs.get("cancel_text") or (tr("btn_cancel") if tr else "Cancel"),
                "primary": False,
            },
        ]
        payload: dict[str, Any] = {
            "type": "fix_or_export",
            "title": title,
            "content": content,
            "buttons": buttons,
        }
        if selectable:
            payload["selectable"] = True
            payload["items"] = self._format_selectable_items(items, item_formatter, item_id, item_disabled)
            # Capture the full preview before waiting for the WebView. A checked
            # ID must identify one enabled row, even across pages and filters.
            enabled = {row["id"] for row in payload["items"] if not row["disabled"]}
        else:
            payload["items"] = self._format_items(items, item_formatter, max_display)
        reply = self._ask(payload, "cancel")
        choice = reply.get("choice") if isinstance(reply, dict) else reply
        if selectable and choice in ("fix", "export"):
            picked = reply.get("selected_ids") if isinstance(reply, dict) else None
            if picked == []:
                return "cancel"
            if (not isinstance(picked, list) or not all(isinstance(key, str) and key.strip() for key in picked)
                    or len(set(picked)) != len(picked) or not enabled.issuperset(picked)):
                raise ValueError("Fix and export require valid checked rows from the visible preview.")
        return reply

    @staticmethod
    def _work_unit(item: Any) -> str:
        """Use available WWU metadata only. An object path is not a file path."""
        obj = item.get("obj") if isinstance(item, dict) else getattr(item, "obj", None)
        for source in (item, obj):
            if isinstance(source, dict):
                value = source.get("work_unit") or source.get("workUnit")
                path = source.get("filePath")
                if isinstance(path, str) and path.lower().endswith(".wwu"):
                    return path
            else:
                value = getattr(source, "work_unit", None)
            if isinstance(value, dict):
                value = value.get("filePath") or value.get("path")
            if value:
                return str(value)
        return ""

    def _fill_work_units(self, items, rows):
        """Look up missing display metadata without changing any approval evidence."""
        from watt.tools.live_properties import BATCH_SIZE, PropertyReadError, check_scope, identity

        missing = {}
        for item, row in zip(items, rows):
            if "work_unit" in row:
                continue
            obj = item.get("obj") if isinstance(item, dict) else getattr(item, "obj", None)
            if not isinstance(obj, dict):
                continue
            try:
                key = identity(obj.get("id"))
            except PropertyReadError:
                continue
            missing.setdefault(key, (obj["id"], []))[1].append(row)
        if not missing or not hasattr(self._runtime, "get_client"):
            return
        ids = [guid for guid, _ in missing.values()]
        try:
            client = self._runtime.get_client()
            for start in range(0, len(ids), BATCH_SIZE):
                if not client or self._runtime.is_cancelled():
                    return
                batch = ids[start:start + BATCH_SIZE]
                result = client.call("ak.wwise.core.object.get", {"from": {"id": batch}},
                                     options={"return": ["id", "filePath"]})
                if not isinstance(result, dict) or "error" in result:
                    return
                objects = check_scope({"mode": "ids", "ids": batch}, result.get("return"))
                for obj in objects:
                    path = obj.get("filePath")
                    if isinstance(path, str) and path.lower().endswith(".wwu"):
                        for row in missing[identity(obj["id"])][1]:
                            row["work_unit"] = path
        except Exception:
            # Missing metadata leaves an ungrouped row, never a guessed filename.
            return

    def _format_selectable_items(
        self,
        items: Optional[list[Any]],
        item_formatter: Optional[Callable[[Any], str]],
        item_id: Optional[Callable[[Any], str]],
        item_disabled: Optional[Callable[[Any], bool]] = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        formatter = item_formatter or (lambda item: str(item))
        seen = set()
        for index, item in enumerate(items or []):
            raw_id = item_id(item) if callable(item_id) else f"row-{index}"
            if (not isinstance(raw_id, (str, int)) or isinstance(raw_id, bool)
                    or not str(raw_id).strip() or str(raw_id) in seen):
                raise ValueError(f"Missing or duplicate row ID in preview at row {index + 1}.")
            row_id = str(raw_id)
            seen.add(row_id)
            try:
                label = str(formatter(item))
            except Exception:
                label = str(item)
            disabled = False
            if callable(item_disabled):
                try:
                    disabled = bool(item_disabled(item))
                except Exception:
                    disabled = True
            row = {"id": row_id, "label": label, "disabled": disabled}
            work_unit = self._work_unit(item)
            if work_unit:
                row["work_unit"] = work_unit
            rows.append(row)
        self._fill_work_units(items or [], rows)
        return rows

    def show_confirm_dialog(
        self,
        title: str = "",
        content: str = "",
        items: Optional[list[Any]] = None,
        item_formatter: Optional[Callable[[Any], str]] = None,
        max_display: int = 10,
        buttons: Optional[list[dict[str, Any]]] = None,
        page: Any = None,
        **kwargs: Any,
    ) -> str:
        clean_buttons = []
        for button in buttons or [
            {"key": "confirm", "text": "OK", "primary": True},
            {"key": "cancel", "text": "Cancel", "primary": False},
        ]:
            if button.get("key") == "spacer":
                continue
            clean_buttons.append({
                "key": button.get("key") or "cancel",
                "text": button.get("text") or button.get("key") or "OK",
                "primary": bool(button.get("primary")),
            })
        paged = bool(kwargs.get("paged_report") and items and len(items) > max_display)
        payload = {
            "type": "confirm",
            "title": title,
            "content": content or kwargs.get("msg") or "",
            "buttons": clean_buttons,
        }
        if paged:
            payload["paged_report"] = True
            payload["items"] = self._format_selectable_items(items, item_formatter, None)
        else:
            payload["items"] = self._format_items(items, item_formatter, max_display)
        return str(self._ask(payload, "cancel"))

    def show_simple_result_dialog(
        self,
        title: str = "",
        content: str = "",
        page: Any = None,
        **kwargs: Any,
    ) -> str:
        return str(self._ask({
            "type": "result",
            "title": title,
            "content": content,
            "items": [],
            "buttons": [{"key": "ok", "text": "OK", "primary": True}],
        }, "ok"))

    def show_yes_no_dialog(
        self,
        title: str = "",
        content: str = "",
        page: Any = None,
        **kwargs: Any,
    ) -> bool:
        result = self._ask({
            "type": "yes_no",
            "title": title,
            "content": content,
            "items": [],
            "buttons": [
                {"key": "yes", "text": "Yes", "primary": True},
                {"key": "no", "text": "No", "primary": False},
            ],
        }, "no")
        return str(result).lower() in {"yes", "true", "1", "ok", "confirm"}

    def show_save_file_dialog(
        self,
        title: str = "",
        filename: str = "file",
        file_types: str = "All files (*.*)",
    ) -> Any:
        """Ask the shell for a save path via the existing save_file dialog type."""
        return self._ask({
            "type": "save_file",
            "title": title or "",
            "filename": filename,
            "file_types": file_types,
        }, "")

    def show_csv_export_dialog(
        self,
        title: str = "",
        default_filename: str = "Report",
        headers: Optional[list[str]] = None,
        items: Optional[list[Any]] = None,
        row_func: Optional[Callable[[Any], list[str]]] = None,
        on_saved: Optional[Callable[[str], None]] = None,
        on_cancelled: Optional[Callable] = None,
        page: Any = None,
        **kwargs: Any,
    ) -> None:
        filename = default_filename or kwargs.get("filename_base") or "Report"
        if not str(filename).lower().endswith(".csv"):
            filename = f"{filename}.csv"
        path = self.show_save_file_dialog(
            title or kwargs.get("msg") or "",
            filename,
            "CSV Files (*.csv)",
        )
        if not path:
            if on_cancelled:
                on_cancelled()
            return
        row_func = row_func or (lambda item: item if isinstance(item, list) else [str(item)])
        write_csv_file(path, headers or [], items or [], row_func)
        if on_saved:
            on_saved(str(path))
