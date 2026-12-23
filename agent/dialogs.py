"""Headless dialog behavior for CLI/Agent execution."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from .errors import AgentError, ExitCode

_log = logging.getLogger(__name__)

# BaseTool / WebDialogManager signature.
_CURRENT_CSV_POSITIONAL = (
    "title",
    "default_filename",
    "headers",
    "items",
    "row_func",
    "on_saved",
    "on_cancelled",
    "page",
)
# Older headless zip order (msg, items, headers, ...).
_LEGACY_CSV_POSITIONAL = (
    "msg",
    "items",
    "headers",
    "row_func",
    "filename_base",
    "tool_name",
)


class HeadlessDialogManager:
    """Non-interactive replacement for GUI dialog flows.

    The first version deliberately refuses decisions that would normally need
    user interaction. Export and fix flows can later be connected to artifacts
    and permission policies here without changing tool code.
    """

    def __init__(self, *, auto_export: bool = True, apply_fix: bool = False):
        self.auto_export = auto_export
        self.apply_fix = apply_fix
        self.artifact_manager = None
        # Each record: {dialog, choice, reason} (strings).
        self.decisions: list[dict] = []

    def set_artifact_manager(self, artifact_manager: Any) -> None:
        """Attach artifact storage after runtime construction."""
        self.artifact_manager = artifact_manager

    def _record_decision(self, dialog: str, choice: str, reason: str) -> None:
        self.decisions.append({
            "dialog": str(dialog),
            "choice": str(choice),
            "reason": str(reason),
        })

    def show_confirm_dialog(self, *args: Any, **kwargs: Any) -> bool:
        """Return False for confirmation prompts in non-interactive mode."""
        self._record_decision(
            "confirm",
            "cancel",
            "CLI is non-interactive; confirmation declined",
        )
        return False

    def show_fix_or_export_dialog(self, *args: Any, **kwargs: Any) -> str:
        """Choose export when possible; otherwise require explicit params."""
        if self.apply_fix:
            self._record_decision(
                "fix_or_export",
                "fix",
                "apply_fix is enabled",
            )
            return "fix"
        if self.auto_export:
            self._record_decision(
                "fix_or_export",
                "export",
                "auto_export is enabled",
            )
            return "export"
        self._record_decision(
            "fix_or_export",
            "interaction_required",
            "CLI is non-interactive and neither apply_fix nor auto_export is enabled",
        )
        raise AgentError(
            "INTERACTION_REQUIRED",
            "The tool requested a fix/export decision, but CLI mode is non-interactive.",
            ExitCode.INTERACTION_REQUIRED,
            recoverable=True,
            hint="Pass --apply to fix, or leave default dry-run to export a report.",
        )

    def show_csv_export_dialog(self, *args: Any, **kwargs: Any) -> None:
        """CSV export dialogs are converted to artifact writes in CLI mode."""
        if not self.auto_export:
            self._record_decision(
                "csv_export",
                "interaction_required",
                "CLI auto_export is disabled",
            )
            raise AgentError(
                "INTERACTION_REQUIRED",
                "The tool requested CSV export, but CLI auto_export is disabled.",
                ExitCode.INTERACTION_REQUIRED,
                recoverable=True,
                hint="Omit output.export_csv=false / behavior.auto_export=false so reports write to artifacts.",
            )
        if not self.artifact_manager:
            self._record_decision(
                "csv_export",
                "error",
                "CSV export requested but no artifact manager is configured",
            )
            raise AgentError(
                "INTERNAL_ERROR",
                "CSV export requested but no artifact manager is configured.",
                ExitCode.INTERNAL_ERROR,
                recoverable=False,
            )

        export = self._normalize_csv_export_args(*args, **kwargs)
        on_saved = export.pop("on_saved", None)
        self.artifact_manager.write_csv(**export)
        self._record_decision(
            "csv_export",
            "artifact",
            "auto_export wrote CSV to artifacts",
        )
        if on_saved:
            latest = self.artifact_manager.to_list()[-1]
            on_saved(latest["path"])

    def show_xlsx_export_dialog(self, *args: Any, **kwargs: Any) -> None:
        """XLSX export dialogs are converted to artifact writes in CLI mode."""
        if not self.auto_export:
            self._record_decision(
                "xlsx_export",
                "interaction_required",
                "CLI auto_export is disabled",
            )
            raise AgentError(
                "INTERACTION_REQUIRED",
                "The tool requested XLSX export, but CLI auto_export is disabled.",
                ExitCode.INTERACTION_REQUIRED,
                recoverable=True,
                hint="Omit output.export_csv=false / behavior.auto_export=false so reports write to artifacts.",
            )
        if not self.artifact_manager:
            self._record_decision(
                "xlsx_export",
                "error",
                "XLSX export requested but no artifact manager is configured",
            )
            raise AgentError(
                "INTERNAL_ERROR",
                "XLSX export requested but no artifact manager is configured.",
                ExitCode.INTERNAL_ERROR,
                recoverable=False,
            )

        export = self._normalize_csv_export_args(*args, **kwargs)
        on_saved = export.pop("on_saved", None)
        self.artifact_manager.write_xlsx(**export)
        self._record_decision(
            "xlsx_export",
            "artifact",
            "auto_export wrote XLSX to artifacts",
        )
        if on_saved:
            latest = self.artifact_manager.to_list()[-1]
            on_saved(latest["path"])

    def show_save_file_dialog(
        self,
        title: str = "",
        filename: str = "file",
        file_types: str = "All files (*.*)",
    ) -> str:
        """Return an artifact path instead of cancelling when no GUI picker exists."""
        if not self.auto_export:
            self._record_decision(
                "save_file",
                "interaction_required",
                "CLI auto_export is disabled",
            )
            raise AgentError(
                "INTERACTION_REQUIRED",
                "The tool requested a save path, but CLI auto_export is disabled.",
                ExitCode.INTERACTION_REQUIRED,
                recoverable=True,
                hint="Leave auto_export enabled (default) so files go to --artifact-dir.",
            )
        if not self.artifact_manager:
            self._record_decision(
                "save_file",
                "error",
                "Save file requested but no artifact manager is configured",
            )
            raise AgentError(
                "INTERNAL_ERROR",
                "Save file requested but no artifact manager is configured.",
                ExitCode.INTERNAL_ERROR,
                recoverable=False,
            )
        raw = Path(str(filename or "file"))
        suffix = raw.suffix
        if not suffix:
            match = re.search(r"\*\.(\w+)", file_types or "")
            suffix = f".{match.group(1)}" if match else ""
        base = raw.stem or "file"
        path = str(self.artifact_manager.make_path(base, suffix))
        self._record_decision(
            "save_file",
            "artifact",
            f"CLI auto-selected artifact path: {path}",
        )
        return path

    def _warn_export_args(self, reason: str) -> None:
        _log.warning("%s", reason)
        self._record_decision("export_args", "warning", reason)

    @staticmethod
    def _classify_csv_positional(args: tuple[Any, ...]) -> str:
        """Return ``current``, ``legacy``, or ``ambiguous`` for positional CSV args."""
        if len(args) < 2:
            return "current"
        second = args[1]
        if isinstance(second, str):
            return "current"
        if (
            isinstance(second, (list, tuple))
            and len(args) >= 3
            and isinstance(args[2], (list, tuple))
        ):
            return "legacy"
        return "ambiguous"

    def _apply_positional(
        self,
        names: tuple[str, ...],
        args: tuple[Any, ...],
        mapped: dict[str, Any],
    ) -> None:
        conflicts = [
            name
            for name, value in zip(names, args)
            if name in mapped and mapped[name] is not value
        ]
        if conflicts:
            self._warn_export_args(
                "Positional CSV export args overlap kwargs "
                f"{conflicts}; keeping keyword values"
            )
        for name, value in zip(names, args):
            mapped.setdefault(name, value)

    def _normalize_csv_export_args(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Normalize BaseTool and DialogManager CSV export call signatures.

        Keyword arguments win. Positional values are a fallback, mapped to the
        current BaseTool signature. A legacy positional order is accepted with
        a warning. Ambiguous mixes are not assigned silently.
        """
        mapped = dict(kwargs)
        if args:
            layout = self._classify_csv_positional(args)
            if layout == "current":
                self._apply_positional(_CURRENT_CSV_POSITIONAL, args, mapped)
            elif layout == "legacy":
                self._warn_export_args(
                    "Positional CSV export args do not match the current "
                    "(title, default_filename, headers, ...) signature; "
                    "using legacy (msg, items, headers, ...) mapping"
                )
                self._apply_positional(_LEGACY_CSV_POSITIONAL, args, mapped)
            else:
                self._warn_export_args(
                    "Positional CSV export args are ambiguous versus kwargs; "
                    "ignoring positional values"
                )

        filename_base = mapped.get("default_filename") or mapped.get("filename_base") or "Report"
        return {
            "filename_base": filename_base,
            "headers": list(mapped.get("headers") or []),
            "items": list(mapped.get("items") or []),
            "row_func": mapped.get("row_func") or (lambda item: item),
            "title": mapped.get("title") or mapped.get("msg"),
            "tool_name": mapped.get("tool_name"),
            "on_saved": mapped.get("on_saved"),
        }
