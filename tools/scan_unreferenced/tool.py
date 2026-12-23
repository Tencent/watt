"""
Scan Unreferenced WAV Files
"""
import os
import stat
import tempfile
from pathlib import Path
from typing import Optional, List, Callable, Dict, Any

from watt.core.waapi_compat.response import normalize_response_object

from ..registry import register_tool
from ..base_tool import BaseTool
from ..threading import ToolExecutionError
from ..utils import ToolResult
from ..wwu_source_inventory import collect_source_inventory


@register_tool(
    tool_id="scan_unreferenced",
    display_name='tool.scan_unreferenced.name',
    description='tool.scan_unreferenced.desc',
    help_key='tool.scan_unreferenced.help',
    category='find_test',
    order=302,
    icon="resources/icons/scanwav.svg",
    icon_theme_aware=True,
    translations={}
)
class ScanUnreferencedTool(BaseTool):
    """Scan unreferenced WAV files"""

    _auto_fix_excluded = False
    _auto_fix_text_key = 'scan_unreferenced_auto_clean'
    _cli_supported = True
    _cli_supported_backends = ("waapi", "wwu")
    _cli_contract_version = "1.0"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = False
    _cli_mutates_project = False
    _cli_supports_targets = ["selection", "project", "ids", "paths", "waql"]
    _cli_can_export = True
    _cli_can_fix = True
    _cli_requires_filesystem = True

    # Directories under Originals/ that must never be treated as unreferenced.
    # `plugins` holds plugin preset audio files that are kept for on-demand use
    # rather than being referenced by Sound objects in the authoring hierarchy.
    EXCLUDED_DIR_NAMES = {'plugins', '_unreferenced'}

    def __init__(self):
        super().__init__()

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def run(self, params: Dict[str, Any], context) -> ToolResult:
        """Run the unreferenced WAV scan in CLI/headless mode. Trash/move requires filesystem permission."""
        valid, error = self.validate_params(params)
        if not valid:
            return ToolResult(False, error)
        behavior = params.get("behavior", {})
        apply_fix = bool(behavior.get("apply_fix", False))
        offline = behavior.get("backend") == "wwu"
        page = context.page if context is not None and getattr(context, "interactive", False) else None

        self.log("=" * 50, page)
        self.log(self.t('tool_title_format', self.t('scan_unreferenced_title')), page)
        self.log("=" * 50, page)

        try:
            project = (Path(params["tool_params"]["project_file"]) if offline else self._connected_project()).resolve()
            inventory = collect_source_inventory(project, cancelled=self.is_cancelled)
            references = inventory.paths
            issues = list(inventory.issues)
            if not offline and not issues:
                live_paths, live_issues = self._live_source_paths(inventory.originals)
                references.update(live_paths)
                issues.extend(live_issues)
            originals_path = str(inventory.originals)
            plan = {
                "backend": "wwu" if offline else "waapi",
                "project_file": str(project),
                "read_only": offline,
                "originals": originals_path,
                "work_units": inventory.work_unit_count,
                "saved_sources": inventory.source_count,
                "multi_source_sounds": inventory.multi_source_sounds,
                "music_paths": len(inventory.music_paths),
                "referenced_paths": len(references),
                "issues": issues,
                "complete": not issues,
            }
            if issues:
                message = self.t("scan_unreferenced_incomplete", len(issues), issues[0])
                self.log(message, page)
                return ToolResult(False, message, plan=plan)
            signatures = {} if apply_fix or self._live_approval is not None else None
            unreferenced_files, referenced_count = self._scan_unreferenced(
                page, originals_path, references, signatures
            )
            plan.update(referenced_wavs=referenced_count, unreferenced_wavs=len(unreferenced_files))
        except InterruptedError:
            return ToolResult(False, self.t("task_cancelled"))
        except OSError as exc:
            return ToolResult(False, str(exc))

        if self.is_cancelled():
            return ToolResult(False, self.t("task_cancelled"))
        items = self._to_item_dicts(unreferenced_files, originals_path)
        total_size_mb = sum(size for _, size in unreferenced_files)

        self.verify_live_plan([plan, signatures], files=signatures or ())
        if apply_fix and unreferenced_files:
            policy = getattr(context, "permission_policy", None) if context else None
            if policy is None:
                return ToolResult(False, "Moving Originals requires filesystem permission.")
            policy.require_filesystem(
                "This tool moves unreferenced WAV files to the Recycle Bin or a backup folder."
            )
            try:
                # An import, save or project switch during a long scan can invalidate the whole list.
                current = collect_source_inventory(project, cancelled=self.is_cancelled)
                if not current.complete or current.originals != inventory.originals:
                    return ToolResult(False, "Saved source coverage changed. Run the scan again.")
                live, errors = self._live_source_paths(current.originals)
                if errors or self._connected_project().resolve() != project or current.paths | live != references:
                    return ToolResult(False, "Project or audio references changed. Run the scan again.")
                for path, expected in signatures.items():
                    if self.is_cancelled():
                        raise InterruptedError
                    if self._signature(path, inventory.originals) != expected:
                        return ToolResult(False, f"Originals changed during the scan: {path}")
            except InterruptedError:
                return ToolResult(False, self.t("task_cancelled"))
            except OSError as exc:
                return ToolResult(False, str(exc))
            moved, failed = self._move_files_to_trash(
                unreferenced_files, originals_path, total_size_mb, page, signatures=signatures, show_dialog=False
            )
            message = f"Moved {moved} unreferenced WAV file(s); {failed} failed."
            result = self._result(message, items, can_fix=False, success=moved == len(items) and failed == 0)
        elif items:
            message = f"Found {len(items)} unreferenced WAV file(s) ({total_size_mb:.2f} MB)."
            result = self._result(message, items, can_fix=not offline)
        else:
            message = self.t('scan_unreferenced_all_referenced')
            result = self._result(message, [], can_fix=False)

        result.plan = plan
        artifacts = getattr(context, "artifacts", None) if context else None
        if artifacts and result.items:
            artifacts.write_csv(
                filename_base=result.filename_base,
                headers=result.headers,
                items=result.items,
                row_func=result.row_func,
            )
        return result

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"]["target"]["description"] = (
            "Accepted for protocol compatibility. Does not narrow the scan: "
            "always checks project-wide audio source references and the entire Originals folder."
        )
        schema["properties"]["tool_params"] = {
            "type": "object",
            "description": (
                "Scan Unreferenced WAV options. "
                "Checks all audio sources, including multiple sources per Sound and MusicTrack media. "
                "target.ids / selection / waql do not limit the scan."
            ),
            "properties": {"project_file": {"type": "string", "description": "Saved .wproj for read-only WWU scans."}},
            "required": [],
            "additionalProperties": False,
        }
        return schema

    def get_cli_usage_example(self) -> dict:
        return {
            "target": {"mode": "project"},
            "behavior": {"apply_fix": False},
        }

    def get_cli_write_recipe(self) -> str:
        return (
            "Always a full Originals scan; target does not narrow it. "
            "WWU is read-only and requires tool_params.project_file. WAAPI combines saved and live references. "
            "Default is dry-run. --apply requires complete coverage and filesystem permission. "
            "Omit target or specify only target.mode=project when applying."
        )

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict):
            return False, "Params must be a JSON object."
        tool_params = params.get("tool_params")
        if tool_params is None:
            tool_params = {}
        behavior = params.get("behavior", {})
        if not isinstance(tool_params, dict) or not isinstance(behavior, dict):
            return False, "tool_params and behavior must be JSON objects."
        backend = behavior.get("backend", "waapi")
        if backend not in self._cli_supported_backends:
            return False, "behavior.backend must be waapi or wwu."
        if "apply_fix" in behavior and not isinstance(behavior["apply_fix"], bool):
            return False, "behavior.apply_fix must be a boolean."
        if behavior.get("apply_fix") and "target" in params and params["target"] != {"mode": "project"}:
            return False, "Moving unreferenced files is project-wide. Use only target.mode=project."
        if behavior.get("apply_fix") and behavior.get("dry_run"):
            return False, "Cannot move unreferenced files during dry-run."
        if backend == "wwu":
            if (
                behavior.get("apply_fix")
                or behavior.get("dry_run") is False
                or "recover" in behavior
                or "plan_id" in behavior
            ):
                return False, "WWU scanning is read-only."
            project = tool_params.get("project_file")
            if not isinstance(project, str) or Path(project).suffix.lower() != ".wproj" or not Path(project).is_file():
                return False, "WWU scanning requires tool_params.project_file pointing to an existing .wproj."
        elif "project_file" in tool_params:
            return False, "project_file requires behavior.backend=wwu."
        return True, ""

    def _connected_project(self) -> Path:
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"ofType": ["Project"]},
                "options": {"return": ["filePath"]}
            }
        )

        rows = result.get("return") if isinstance(result, dict) else None
        path = (rows[0].get("filePath") if isinstance(rows, list) and len(rows) == 1
                and isinstance(rows[0], dict) else None)
        if (not isinstance(path, str) or not Path(path).is_absolute()
                or Path(path).suffix.lower() != ".wproj" or not Path(path).is_file()):
            raise ToolExecutionError(self.t("scan_unreferenced_project_path_error"), recoverable=True)
        return Path(path)

    def _live_source_paths(self, originals):
        # One Sound can own several sources. Query the sources themselves so that
        # unsaved imports and music tracks also protect their Originals.
        field = self._get_property_name("originalFilePath")
        result = self.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"ofType": ["AudioFileSource"]},
            "options": {"return": ["id", field]},
        })
        rows = result.get("return") if isinstance(result, dict) else None
        if not isinstance(rows, list):
            raise ToolExecutionError(self.t('scan_unreferenced_sound_query_failed'), recoverable=True)
        paths, issues = set(), []
        for row in rows:
            if self.is_cancelled():
                raise InterruptedError
            source = normalize_response_object(row, recursive=False) if isinstance(row, dict) else {}
            path = source.get("originalFilePath")
            if not isinstance(path, str) or not Path(path).is_absolute():
                issues.append(f"WAAPI AudioFileSource {source.get('id', '?')}: originalFilePath unavailable")
                continue
            normalized = Path(os.path.normpath(path))
            if (not normalized.is_relative_to(originals) or "~" in path
                    or any(part.endswith((" ", ".")) for part in normalized.parts)):
                normalized = normalized.resolve()
                if not normalized.is_relative_to(originals) or any(
                    part.endswith((" ", ".")) for part in normalized.parts
                ):
                    issues.append(f"WAAPI AudioFileSource {source.get('id', '?')}: ambiguous path {path}")
                    continue
            paths.add(str(normalized).lower())
        return paths, issues

    @staticmethod
    def _signature(path, root):
        file = Path(path)
        info = file.lstat()
        if (not stat.S_ISREG(info.st_mode) or file.resolve(strict=True) != file
                or not file.is_relative_to(root)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError(f"Unsafe Originals path: {file}")
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def _scan_unreferenced(self, page, originals_path, referenced_files, signatures=None):
        if not os.path.isdir(originals_path):
            raise FileNotFoundError(self.t('scan_unreferenced_originals_not_exist', originals_path))
        self.log(self.t('scan_unreferenced_scanning_originals'), page)

        all_wav_files = []
        pending = [originals_path]
        while pending:
            if self.is_cancelled():
                raise InterruptedError
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if self.is_cancelled():
                        raise InterruptedError
                    is_dir = entry.is_dir(follow_symlinks=False)
                    if not is_dir and not entry.name.lower().endswith(".wav") and not entry.is_symlink():
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if entry.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        raise OSError(self.t("scan_unreferenced_aliased_path", entry.path))
                    if is_dir:
                        if entry.name.lower() not in self.EXCLUDED_DIR_NAMES:
                            pending.append(entry.path)
                    elif stat.S_ISREG(info.st_mode):
                        if signatures is not None and os.path.normpath(entry.path).lower() not in referenced_files:
                            signatures[entry.path] = self._signature(entry.path, originals_path)
                        all_wav_files.append((entry.path, info.st_size))

        self.log(self.t('scan_unreferenced_found_wav', len(all_wav_files)), page)

        if not all_wav_files:
            self.log(self.t('scan_unreferenced_no_wav'), page)
            return [], 0

        # Find unreferenced files
        self.log(self.t('scan_unreferenced_analyzing'), page)

        unreferenced_files = []
        referenced_count = 0

        for i, (wav_path, size) in enumerate(all_wav_files):
            if self.is_cancelled():
                raise InterruptedError

            self.update_progress(i + 1, len(all_wav_files), page)

            normalized_wav_path = os.path.normpath(wav_path).lower()

            if normalized_wav_path in referenced_files:
                referenced_count += 1
            else:
                file_size_mb = size / (1024 * 1024)
                unreferenced_files.append((wav_path, file_size_mb))

        self.update_progress(0, 0, page)

        # Output results
        self.log(f"\n{'=' * 50}", page)
        self.log(f"Referenced: {referenced_count}", page)
        self.log(f"Unreferenced: {len(unreferenced_files)}", page)

        if not unreferenced_files:
            self.log(self.t('scan_unreferenced_all_referenced'), page)
            return [], referenced_count

        total_size_mb = sum(size for _, size in unreferenced_files)
        self.log(f"Total size: {total_size_mb:.2f} MB", page)

        # Output list
        self.log(self.t('scan_unreferenced_unreferenced_list'), page)
        output_all = bool(self._context and self._context.output_all)
        display_count = len(unreferenced_files) if output_all else min(len(unreferenced_files), 50)
        for i, (file_path, file_size) in enumerate(unreferenced_files[:display_count]):
            rel_path = os.path.relpath(file_path, originals_path)
            self.log(f"  X {rel_path} ({file_size:.2f} MB)", page)

        if len(unreferenced_files) > display_count:
            self.log(self.t('scan_unreferenced_and_more', len(unreferenced_files) - display_count), page)

        return unreferenced_files, referenced_count

    def _to_item_dicts(self, files: List[tuple], originals_path: str) -> List[Dict[str, Any]]:
        items = []
        for file_path, file_size in files:
            try:
                rel_path = os.path.relpath(file_path, originals_path)
            except Exception:
                rel_path = file_path
            items.append({
                "filename": os.path.basename(file_path),
                "relpath": rel_path,
                "path": file_path,
                "size_mb": file_size,
            })
        return items

    def _result(self, message: str, items: List[Dict[str, Any]], *, can_fix: bool, success: bool = True) -> ToolResult:
        return ToolResult(
            success=success,
            message=message,
            items=items,
            headers=[
                self.t('scan_unreferenced_header_filename'),
                self.t('scan_unreferenced_header_relpath'),
                self.t('scan_unreferenced_header_size'),
            ],
            row_func=self._issue_row,
            filename_base="UnreferencedWAV",
            can_fix=can_fix,
        )

    def _issue_row(self, item: Dict[str, Any]) -> List[str]:
        return [
            str(item.get("filename", "")),
            str(item.get("relpath", "")),
            f"{float(item.get('size_mb', 0)):.2f}",
        ]

    def _move_files_to_trash(self, files: List[tuple], originals_path: str, total_size_mb: float, page, *,
                             signatures, show_dialog: bool = True):
        """Move files to trash"""
        moved_count = 0
        failed_count = 0
        total = len(files)
        backup_root = None

        try:
            from send2trash import send2trash
            use_send2trash = True
        except ImportError:
            use_send2trash = False

        for i, (file_path, _) in enumerate(files):
            if self.is_cancelled():
                break

            self.update_progress(i + 1, total, page)
            rel_path = os.path.relpath(file_path, originals_path)

            try:
                if self._signature(file_path, originals_path) != signatures[file_path]:
                    raise OSError("File changed after the scan")
                if use_send2trash:
                    send2trash(file_path)
                else:
                    # A new batch directory preserves both language and nested SFX paths.
                    backup = Path(originals_path) / "_Unreferenced"
                    backup.mkdir(exist_ok=True)
                    if backup.resolve(strict=True) != backup:
                        raise OSError(f"Unsafe backup folder: {backup}")
                    if backup_root is None:
                        backup_root = Path(tempfile.mkdtemp(prefix="scan-", dir=backup))
                    destination = backup_root / rel_path
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if destination.parent.resolve(strict=True) != destination.parent or os.path.lexists(destination):
                        raise OSError(f"Unsafe backup path: {destination}")
                    Path(file_path).rename(destination)

                self.log(f"Moved: {rel_path}", page)
                moved_count += 1
            except Exception as e:
                self.log(f"Failed to move {rel_path}: {e}", page)
                failed_count += 1

        self.update_progress(0, 0, page)
        self.log(f"Move complete: {moved_count}/{total}", page)

        if show_dialog:
            self.show_confirm_dialog(
                title=self.t('dialog_result_title', self.t('tool.scan_unreferenced.name')),
                content=self.t('fix_result_msg', moved_count, failed_count, total),
                buttons=[{'key': 'ok', 'text': self.t('btn_confirm'), 'primary': True}],
                page=page
            )
        return moved_count, failed_count

    def _export_report(self, files: List[tuple], originals_path: str, total_size_mb: float, page):
        """Export unreferenced files report using BaseTool's generic CSV export"""
        headers = [
            self.t('scan_unreferenced_header_filename'),
            self.t('scan_unreferenced_header_relpath'),
            self.t('scan_unreferenced_header_size')
        ]

        def row_func(item):
            file_path, file_size = item
            rel_path = os.path.relpath(file_path, originals_path)
            return [os.path.basename(file_path), rel_path, f"{file_size:.2f}"]

        self.show_csv_export_dialog(
            title=self.t('scan_unreferenced_save_report'),
            default_filename="UnreferencedWAV",
            headers=headers,
            items=files,
            row_func=row_func,
            on_saved=lambda path: self.log(self.t('scan_unreferenced_report_saved', path), page),
            on_cancelled=lambda: self.log(self.t('save_cancelled_msg'), page),
            page=page
        )

    def _get_property_name(self, base_name: str) -> str:
        """Get property name based on Wwise version"""
        if self._context:
            return self._context.get_property_name(base_name)
        return base_name

    # ---- Scheduled task support ----

    def supports_scheduled(self) -> bool:
        """Scheduled execution is currently disabled globally."""
        # SCHEDULER_DISABLED: keep this tool out of execution queue flows.
        return False

    def get_params_snapshot(self) -> dict:
        """No custom parameter state is currently required."""
        return {}

    def apply_params_snapshot(self, params: dict) -> None:
        """Accept old snapshots for backward compatibility."""
        return None

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
