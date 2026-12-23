"""Inspect per-path WEM references and map Bank media to saved project sources."""
import os
import re
from pathlib import Path
from typing import Optional, List, Dict, Callable, Any

from ..registry import register_tool
from ..base_tool import BaseTool
from ..wwise_selection import locate_and_confirm
from ..panel_actions import PanelPolicy
from ..utils import ToolResult
from .bindings import WemLookup, aggregate, language_from_path, manifest_version, nearest_manifest, platform_from_path
from .depot import MAX_DEPOTS, cleanup_targets, gui_where, mark_for_delete, resolve_paths, validate_where
from .inspection import DEFAULT_LIMIT, MAX_BANKS, MAX_LIMIT, preview_banks, validate_preview


@register_tool(
    tool_id="file_drop_detect",
    display_name='tool.file_drop_detect.name',
    description='tool.file_drop_detect.desc',
    help_key='tool.file_drop_detect.help',
    category='find_test',
    order=304,
    icon="resources/icons/target.svg",
    icon_theme_aware=True,
    translations={}
)
class FileDropDetectTool(BaseTool):
    """File Drop Detection - Detect .wem and .bnk files"""

    # All cleanup actions require a separate interactive confirmation.
    _auto_fix_excluded = True
    # Local .wem/.bnk + SoundbanksInfo.xml / binary unpack can finish offline.
    # GUI may use a connected authoring session for an unverified ShortID hint.
    _requires_wwise = False
    _prefers_wwise = True
    _cli_supported = True
    _cli_contract_version = "1.3"
    _cli_mode = "native"
    _cli_migration_status = "ready"
    _cli_read_only = True
    _gui_uses_run = True
    _gui_renders_result = False

    def __init__(self):
        super().__init__()
        self._param_widget: Optional[Any] = None

    def has_custom_button_row(self) -> bool:
        return True

    def show_auto_fix(self) -> bool:
        return False

    def execute(self, page) -> Optional[ToolResult]:
        return self.run_from_gui(page)

    def get_cli_capabilities(self) -> dict:
        caps = super().get_cli_capabilities()
        # Local detection must also work when no Wwise process is running.
        caps["prefers_wwise"] = False
        return caps

    def get_cli_usage_example(self) -> dict:
        return {"tool_params": {"mode": "single", "file_path": "GeneratedSoundBanks/Windows/123.wem"}}

    def get_cli_write_recipe(self) -> str:
        return (
            "Read-only. Use mode=bank_preview with local .bnk file_paths for HIRC, media and Bank details. "
            "Inspect plan.coverage and plan.fields_truncated. Repeat with preview_offset=plan.next_offset "
            "while next_offset is non-null. For p4_where pass exact depot_paths and --allow-vcs --yes. "
            "P4 mappings do not prove local file existence or grant cleanup permission."
        )

    def get_param_schema(self) -> dict:
        schema = super().get_param_schema()
        schema["properties"].pop("target", None)
        schema["properties"]["tool_params"] = {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["single", "batch", "bank_preview", "p4_where"],
                    "default": "single",
                },
                "depot_paths": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_DEPOTS,
                    "items": {"type": "string", "maxLength": 4096, "pattern": "^//[^/]+/.+"},
                    "description": "p4_where only. Literal //depot/file paths. Requires --allow-vcs --yes.",
                },
                "p4_workspace": {
                    "type": "string",
                    "minLength": 1,
                    "description": "p4_where only. Absolute directory for P4 configuration discovery. "
                    "Omit for the active CLI configuration.",
                },
                "file_path": {"type": "string", "description": "Local .wem or .bnk file for single mode."},
                "file_paths": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                    "description": "WEMs for batch, or exact local .bnk files for bank_preview.",
                },
                "preview_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "bank_preview only. Zero-based row offset across distinct files.",
                },
                "preview_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIMIT,
                    "default": DEFAULT_LIMIT,
                    "description": "Maximum number of detail rows on a bank_preview page.",
                },
                "soundbanks_info": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Optional explicit SoundbanksInfo.xml path.",
                },
                "project_file": {
                    "type": "string",
                    "description": "For .bnk source mapping, supply a saved Wwise .wproj and platform.",
                },
                "platform": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Exact platform name, including any tier. Omit for mixed WEM batches.",
                },
                "language": {"type": "string", "minLength": 1, "description": "Optional WEM language filter."},
            },
            "additionalProperties": False,
            "oneOf": [
                {
                    "required": ["file_path"],
                    "properties": {
                        "mode": {"const": "single"},
                        "file_paths": False,
                        "preview_offset": False,
                        "preview_limit": False,
                    },
                },
                {
                    "required": ["mode", "file_paths"],
                    "properties": {
                        "mode": {"const": "batch"},
                        "file_path": False,
                        "preview_offset": False,
                        "preview_limit": False,
                    },
                },
                {
                    "required": ["mode", "file_paths"],
                    "properties": {
                        "mode": {"const": "bank_preview"},
                        "file_paths": {"maxItems": MAX_BANKS},
                        "file_path": False,
                        "soundbanks_info": False,
                        "project_file": False,
                        "platform": False,
                        "language": False,
                    },
                },
            ],
        }
        options = schema["properties"]["tool_params"]
        for case in options["oneOf"]:
            case["properties"].update(depot_paths=False, p4_workspace=False)
        options["oneOf"].append({
            "required": ["mode", "depot_paths"],
            "properties": {"mode": {"const": "p4_where"}, **{
                key: False for key in options["properties"] if key not in {"mode", "depot_paths", "p4_workspace"}
            }},
        })
        return schema

    def require_cli_action_permissions(self, params, policy):
        if self._extract_tool_params(params).get("mode") == "p4_where":
            policy.require_vcs("P4 where reads the current client workspace mapping.")

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        if not isinstance(params, dict) or not isinstance(params.get("tool_params", {}), dict):
            return False, "tool_params must be a JSON object."
        if params.get("target"):
            return False, "Set file_path, file_paths or depot_paths in tool_params."
        values = self._extract_tool_params(params)
        if values.get("mode") == "p4_where":
            return validate_where(values)
        if values.get("mode") == "bank_preview":
            return validate_preview(values)
        unknown = set(values) - {
            "mode",
            "file_path",
            "file_paths",
            "soundbanks_info",
            "project_file",
            "platform",
            "language",
        }
        if unknown:
            return False, f"Unsupported detection parameter: {', '.join(sorted(unknown))}."
        mode = values.get("mode", "single")
        if mode not in ("single", "batch"):
            return False, "tool_params.mode must be single, batch, bank_preview or p4_where."
        if mode == "batch":
            if "file_path" in values:
                return False, "tool_params.file_path is only used in single mode."
            paths = values.get("file_paths")
            if not isinstance(paths, list) or not paths or not all(
                isinstance(path, str) and path.lower().endswith(".wem") for path in paths
            ):
                return False, "Batch mode requires tool_params.file_paths containing .wem paths."
        else:
            if "file_paths" in values:
                return False, "tool_params.file_paths is only used in batch mode."
            path = values.get("file_path")
            if not isinstance(path, str) or not path.lower().endswith((".wem", ".bnk")):
                return False, "Single mode requires a .wem or .bnk tool_params.file_path."
        if "soundbanks_info" in values:
            xml_path = values["soundbanks_info"]
            if not isinstance(xml_path, str) or not xml_path.strip():
                return False, "tool_params.soundbanks_info must be a non-empty path string."
        for key in ("platform", "language"):
            if key in values and (not isinstance(values[key], str) or not values[key].strip()):
                return False, f"tool_params.{key} must be a non-empty string."
        bank = mode == "single" and values["file_path"].lower().endswith(".bnk")
        if bank and "language" in values:
            return False, "tool_params.language is only used for WEM queries."
        if "project_file" in values:
            project = values["project_file"]
            if not bank or not values.get("platform"):
                return False, "tool_params.project_file requires a single .bnk and tool_params.platform."
            if not isinstance(project, str) or Path(project).suffix.lower() != ".wproj" or not Path(project).is_file():
                return False, "tool_params.project_file must point to an existing .wproj."
        return True, ""

    def build_params_from_gui(self, page=None) -> dict:
        widget = self._param_widget
        if widget and widget.current_mode == "batch":
            lines = re.split(r'[\n;,]', widget.get_batch_raw_text())
            paths = [p for line in lines if (p := line.strip().strip("\"'")).lower().endswith(".wem")]
            values = {"mode": "batch", "file_paths": paths}
        else:
            values = {"mode": "single", "file_path": getattr(widget, "dropped_file", "") or ""}
        bank = values.get("file_path", "").lower().endswith(".bnk")
        for key in ("platform", "soundbanks_info", "project_file", "language"):
            if (key == "project_file" and not bank) or (key == "language" and bank):
                continue
            value = getattr(widget, key, "")
            if isinstance(value, str) and value.strip():
                values[key] = value.strip()
        return {"tool_params": values}

    def run(self, params: dict, context) -> ToolResult:
        interactive = bool(getattr(context, "interactive", False))
        page = context.page if interactive else None
        valid, error = self.validate_params(params)
        if not valid:
            self.log(error, page)
            return ToolResult(False, error)
        values = self._extract_tool_params(params)
        path = values.get("file_path")
        xml = values.get("soundbanks_info")
        platform = values.get("platform", "").strip()
        if xml and not os.path.isfile(xml):
            return ToolResult(False, f"SoundbanksInfo.xml file not found: {xml}")
        if path and not os.path.isfile(path):
            return ToolResult(False, f"{self.t('file_drop_detect_no_file')} ({path})")
        try:
            if values.get("mode") == "p4_where":
                policy = getattr(context, "permission_policy", None)
                if policy is None:
                    return ToolResult(False, "P4 where requires --allow-vcs --yes.")
                self.require_cli_action_permissions(params, policy)
                return resolve_paths(values, self.is_cancelled)
            if values.get("mode") == "bank_preview":
                return preview_banks(values, self.is_cancelled)
            if path:
                self.log(self.t("file_drop_detect_processing", os.path.basename(path)), page)
            if path and path.lower().endswith(".bnk"):
                result = self._execute_bank(path, page, interactive, xml, values.get("project_file"), platform)
            else:
                lookup = WemLookup(self.is_cancelled, explicit=xml, platform=platform,
                                   language=values.get("language", "").strip())
                if values.get("mode") == "batch":
                    return self._execute_batch(values["file_paths"], page, interactive, lookup)
                result = self._process_wem_file(path, page, interactive, lookup)
        except InterruptedError:
            return ToolResult(False, self.t("task_cancelled"))
        except (ValueError, OSError, RuntimeError) as exc:
            self.log(str(exc), page)
            return ToolResult(False, str(exc))
        if interactive and result.success:
            self.show_info_bar("success", self.t("file_drop_detect_file_loaded_title"),
                               self.t("file_drop_detect_file_loaded_detail", os.path.basename(path)))
        return result

    def _execute_bank(self, path, page, interactive, explicit, project, platform):
        nearest = self._find_soundbanks_info_xml(page, path)
        xml = explicit or nearest
        platforms = (platform_from_path(path), platform, platform_from_path(xml) if xml else "")
        if len({name.casefold() for name in platforms if name}) > 1:
            raise ValueError(f"Bank platform mismatch: {path} / {xml} / {platform}")
        if project:
            from ..bank_media import map_bank_media

            plan = map_bank_media(project, path, platform, soundbanks_info=xml, cancelled=self.is_cancelled)
            rows = plan["coverage"]
            counts = plan["summary"]
            message = self.t("file_drop_detect_bank_mapping", plan["bank_name"], platform,
                             *(counts.get(key, 0) for key in ("matched", "conflict", "ambiguous", "unresolved")))
            self.log(message, page)
            limit = len(rows) if self._context and self._context.output_all else 50
            for row in rows[:limit]:
                detail = (
                    row.get("reason") or f"{row.get('owner_name')} / {row.get('source_name')} ({row.get('evidence')})"
                )
                self.log(f"  {row['id']} · {row['storage']} · {row['status']} · {detail}", page)
            if len(rows) > limit:
                self.log(self.t("and_more", len(rows) - limit), page)
            for issue in plan["issues"]:
                self.log(f"  ! {issue}", page)
            if interactive:
                self._inspect_dropped_bank(path, page)
            return ToolResult(True, message, items=rows, plan=plan)

        info, xml_error = None, ""
        if xml:
            try:
                info = self._parse_soundbanks_info(xml, page, path, platform or platform_from_path(path))
            except ValueError as exc:
                if explicit:
                    raise
                xml_error = str(exc)
                self.log(xml_error, page)
        result = self._process_bnk_file(path, page, interactive, xml, info)
        if xml_error:
            result.message += " " + xml_error
        return result

    def _execute_batch(self, paths, page, interactive, lookup) -> ToolResult:
        self.log(self.t("file_drop_detect_batch_title"), page)
        entries = self._parse_wem_paths(paths)
        if not entries:
            return ToolResult(False, self.t("file_drop_detect_batch_no_input"))
        mappings = self._build_p4_local_mapping(entries, page) if interactive else {}
        originals = list(dict.fromkeys(path for entry in entries for path in entry["all_paths"]))
        self.log(self.t("file_drop_detect_batch_matching", len(originals)), page)
        raw = []
        for index, original in enumerate(originals):
            if index % 50 == 0:
                self.update_progress(index, len(originals), page)
            target = mappings.get(original)
            raw.append(lookup.lookup(original, mapped_path=target.local if target else "", allow_cleanup=interactive))
        self.update_progress(len(originals), len(originals), page)
        rows = aggregate(raw)
        referenced = [item for item in rows if item["status"] == "referenced"]
        unreferenced = [item for item in rows if item["status"] == "unreferenced"]
        uncertain = [item for item in rows if item["status"] not in ("referenced", "unreferenced")]
        total = len(rows)
        self._output_batch_results(referenced, unreferenced, uncertain, total, page)
        if not any(row["soundbanks_info"] and not row.get("manifest_error") for row in rows):
            error = next((row["manifest_error"] for row in rows if row.get("manifest_error")), "")
            return ToolResult(False, error or self.t("file_drop_detect_batch_xml_none"), items=rows)
        message = self.t("file_drop_detect_batch_info_detail", total, len(referenced), len(unreferenced))
        if uncertain:
            message += " · " + self.t("file_drop_detect_batch_not_in_xml", len(uncertain))
        if interactive:
            self.show_info_bar("success", self.t("file_drop_detect_batch_info_complete"), message)
            # Keep the approved P4 identity private to this invocation's dialog callbacks.
            candidates = [dict(row, p4=mappings.get(row["path"])) for row in unreferenced]
            self._show_batch_result_dialog(referenced, candidates, uncertain, total, page)
        return ToolResult(True, message, items=rows)

    def _parse_wem_paths(self, paths: str | List[str]) -> List[Dict]:
        """
        Parse user input into deduplicated-by-wem_id list.

        Each entry: {wem_id, path (first occurrence), all_paths: [all original paths]}
        This is only input parsing. Each path is verified independently before
        grouping references by manifest, language, platform and media ID.
        """
        # wem_id -> entry dict
        entries_map: Dict[str, Dict] = {}

        lines = re.split(r'[\n;,]', paths) if isinstance(paths, str) else paths
        for line in lines:
            line = line.strip().strip('"').strip("'")
            if not line:
                continue
            normalized = line.replace("\\", "/")
            basename = normalized.rsplit("/", 1)[-1]
            if basename.lower().endswith('.wem'):
                wem_id = os.path.splitext(basename)[0]
                if wem_id not in entries_map:
                    entries_map[wem_id] = {
                        'wem_id': wem_id,
                        'path': line,
                        'all_paths': [line],
                    }
                else:
                    entries_map[wem_id]['all_paths'].append(line)

        return list(entries_map.values())

    def _build_p4_local_mapping(self, wem_entries, page):
        return gui_where(wem_entries, self.is_cancelled)

    def _parse_soundbanks_info(self, xml_path, page, bank_path, platform):
        """Legacy Bank details, restricted to the submitted Bank and its manifest."""
        from ..media_manifest import BankSelectionError, _id, _name, _text, load_manifest

        manifest = load_manifest(xml_path, cancelled=self.is_cancelled)
        if not manifest.media_layout_known:
            raise ValueError("Unsupported media reference structure in SoundBanksInfo.xml.")
        result = {"streamed_files": {}, "soundbanks": {}}
        try:
            bank = manifest.select_bank(Path(bank_path).absolute(), platform=platform,
                                        language=language_from_path(bank_path))
        except BankSelectionError as exc:
            if exc.status == "unresolved":
                return result
            raise
        key = Path(bank_path).stem.lower()
        refs = [str(_id(node)) for tag in ("ReferencedStreamedFiles", "IncludedStreamedFiles")
                for node in bank.findall(f"{tag}/File")]
        for ref in refs:
            nodes = manifest.streams.get(int(ref), [])
            if len(nodes) == 1:
                result["streamed_files"][ref] = _name(nodes[0]) or _text(nodes[0], "Path")
        result["soundbanks"][key] = {
            "id": bank.get("Id", bank.get("ID", "")), "name": _name(bank) or Path(bank_path).stem,
            "path": _text(bank, "Path"), "platform": manifest.platform,
            "language": bank.get("Language", ""), "project_root": manifest.project_root, "streamed_files": refs,
            "included_memory": [{"id": str(_id(file)), "name": _name(file)}
                                for file in bank.findall("IncludedMemoryFiles/File")],
        }
        return result

    def _output_batch_results(
        self,
        referenced: List[Dict],
        unreferenced: List[Dict],
        not_in_xml: List[Dict],
        total: int,
        page,
    ):
        """Output batch detection results to log area."""
        self.log("", page)
        self.log("━" * 50, page)
        self.log(f"  {self.t('file_drop_detect_batch_summary')}", page)
        self.log("━" * 50, page)
        self.log(f"  ✓ {self.t('file_drop_detect_batch_referenced', len(referenced))}", page)
        self.log(f"  ✗ {self.t('file_drop_detect_batch_unreferenced', len(unreferenced))}", page)
        if not_in_xml:
            self.log(f"  ? {self.t('file_drop_detect_batch_not_in_xml', len(not_in_xml))}", page)

        for group in (unreferenced, not_in_xml, referenced):
            limit = len(group) if self._context and self._context.output_all else 50
            for item in group[:limit]:
                result = ", ".join(item["banks"]) or item.get("manifest_error") or item.get("reason", "")
                self.log(f"  • {item['path']} · {item['platform']} · {item['language']} · "
                         f"{item['audio_object']} · {item['status']} · {result}", page)
            if len(group) > limit:
                self.log(self.t("and_more", len(group) - limit), page)
        self.log(self.t("file_drop_detect_batch_complete"), page)

    def _show_batch_result_dialog(
        self,
        referenced: List[Dict],
        unreferenced: List[Dict],
        not_in_xml: List[Dict],
        total: int,
        page,
    ):
        """Show a result summary dialog with Export / Trash / Close buttons."""
        content = self.t(
            'file_drop_detect_batch_info_detail',
            total, len(referenced), len(unreferenced),
        )
        if not_in_xml:
            content += '\n' + self.t('file_drop_detect_batch_not_in_xml', len(not_in_xml))

        preview_items = []
        candidates = {}
        for item in unreferenced + not_in_xml:
            path = item.get("local_path")
            verified = (item["status"] == "unreferenced" and item.get("cleanup_verified") is True
                        and item.get("file_digest") and path)
            if verified and (item.get("p4") or os.path.normcase(path) not in candidates):
                candidates[os.path.normcase(path)] = item
            label = self.t("file_drop_detect_eligible" if verified else "file_drop_detect_protected")
            location = f"{item['path']} → {path}" if item.get("p4") else item["path"]
            preview_items.append(f"[{label}] {item['platform']} · {item['language']} · "
                                 f"{location} ({item['status']} / {item['reason']})")
        trash_candidates = list(candidates.values())

        def do_export():
            self._offer_batch_csv_export(referenced, unreferenced, not_in_xml, page)

        trash_action = self.confirmed_gui_action(self._context, "trash")

        def do_trash():
            with trash_action:
                self._execute_fix_task(
                    lambda: self._move_batch_wems_to_trash(
                        trash_candidates, page, export_callback=do_export),
                    page,
                )

        buttons = [
            {'key': 'export', 'text': self.t('btn_export_only'), 'primary': False, 'width': 120},
        ]
        if trash_candidates:
            buttons.append(
                {
                    'key': 'trash',
                    'text': self.t('file_drop_detect_batch_btn_trash', len(trash_candidates)),
                    'primary': False,
                    'width': 160,
                },
            )
        buttons.extend([
            {'key': 'spacer'},
            {'key': 'close', 'text': self.t('btn_close'), 'primary': True, 'width': 80},
        ])

        def on_result(key: str):
            if key == 'export':
                do_export()
            elif key == 'trash' and trash_candidates:
                do_trash()

        self.show_confirm_dialog(
            title=self.t('file_drop_detect_batch_title'),
            content=content,
            items=preview_items if preview_items else None,
            item_formatter=lambda x: x,
            max_display=15,
            paged_report=True,
            buttons=buttons,
            on_result=on_result,
            page=page,
        )

    def _move_batch_wems_to_trash(self, items: List[Dict], page,
                                   export_callback=None):
        """Re-read evidence after confirmation. Only verified matching files can move."""
        policy = getattr(self._context, "permission_policy", None)
        if isinstance(policy, PanelPolicy):
            policy.require_intent("trash")
        try:
            from send2trash import send2trash
            use_send2trash = True
        except ImportError:
            use_send2trash = False

        failed_count = 0
        skipped_count = 0
        moved = []
        total = len(items)
        lookup = WemLookup(self.is_cancelled)
        _, targets = cleanup_targets([item for item in items if item.get("p4")], self.is_cancelled)

        self.log("", page)
        self.log(self.t('file_drop_detect_batch_trash_start', total), page)

        for i, item in enumerate(items):
            if self.is_cancelled():
                break

            self.update_progress(i + 1, total, page)
            local_path = item.get('local_path', '')
            if not local_path or not item.get("file_digest") or item.get("cleanup_verified") is not True:
                skipped_count += 1
                continue

            try:
                path = item["path"]
                target = targets.get(Path(local_path))
                if path.startswith("//") and (not target or target != item.get("p4")):
                    skipped_count += 1
                    self.log(self.t("file_drop_detect_recheck_failed", path), page)
                    continue
                fresh = lookup.lookup(path, mapped_path=local_path, allow_cleanup=True)
                fields = ("status", "local_path", "file_digest", "platform", "language", "project_root",
                          "soundbanks_info", "manifest_version", "wem_id", "short_name")
                if (not fresh["cleanup_verified"] or any(fresh.get(k) != item.get(k) for k in fields)
                        or manifest_version(fresh["soundbanks_info"]) != fresh["manifest_version"]):
                    skipped_count += 1
                    self.log(self.t("file_drop_detect_recheck_failed", path), page)
                    continue
                if self.is_cancelled():
                    raise InterruptedError("WEM cleanup cancelled.")
                if use_send2trash:
                    send2trash(local_path)
                else:
                    trash_dir = os.path.join(
                        os.path.dirname(local_path), '_UnreferencedWEM'
                    )
                    os.makedirs(trash_dir, exist_ok=True)
                    import shutil
                    import uuid
                    if Path(trash_dir).resolve() != Path(trash_dir):
                        raise ValueError(f"Unsafe trash destination: {trash_dir}")
                    dest = os.path.join(trash_dir, os.path.basename(local_path))
                    if os.path.lexists(dest):
                        base, ext = os.path.splitext(os.path.basename(local_path))
                        dest = os.path.join(
                            trash_dir, f"{base}_{uuid.uuid4().hex}{ext}"
                        )
                    shutil.move(local_path, dest)
                moved.append(item)
                self.log(f"  ✓ {os.path.basename(local_path)}  ({local_path})", page)
            except InterruptedError:
                raise
            except Exception as e:
                failed_count += 1
                self.log(f"  ✗ {os.path.basename(local_path)}: {e}", page)

        self.update_progress(0, 0, page)
        self.log(
            self.t('file_drop_detect_batch_trash_done', len(moved), failed_count, total),
            page,
        )

        # Only moved local inputs need a P4 binding, immediately before the second preview.
        _, local_targets = cleanup_targets([item for item in moved if not item.get("p4")], self.is_cancelled)
        p4_candidates = []
        for item in moved:
            target = item.get("p4") or local_targets.get(Path(item["local_path"]))
            if target:
                p4_candidates.append(dict(item, p4=target))
        self._show_trash_result_dialog(
            len(moved), failed_count, skipped_count,
            [item["local_path"] for item in moved], p4_candidates, page,
            export_callback=export_callback,
        )
        if failed_count or skipped_count:
            raise RuntimeError(self.t("file_drop_detect_batch_trash_result", len(moved), failed_count, skipped_count))

    def _show_trash_result_dialog(
        self,
        moved_count: int, failed_count: int, skipped_count: int,
        moved_paths: List[str], p4_candidates: List[Dict],
        page,
        export_callback=None,
    ):
        """Show trash result dialog with optional P4 mark-for-delete button."""
        content = self.t(
            'file_drop_detect_batch_trash_result',
            moved_count, failed_count, skipped_count,
        )

        # The log can be abbreviated. Confirmation must include every affected file.
        preview_items = []
        targets = {item["local_path"]: item["p4"] for item in p4_candidates if item.get("p4")}
        for p in moved_paths:
            target = targets.get(p)
            preview_items.append(f"{p} · {target.client}@{target.port} · {target.depot}" if target else p)

        buttons = [
            {'key': 'export', 'text': self.t('btn_export_only'), 'primary': False, 'width': 120},
        ]
        if p4_candidates:
            buttons.append({
                'key': 'p4_delete',
                'text': self.t('file_drop_detect_batch_btn_p4_delete', len(p4_candidates)),
                'primary': False,
                'width': 200,
            })
        buttons.extend([
            {'key': 'spacer'},
            {'key': 'close', 'text': self.t('btn_close'), 'primary': True, 'width': 80},
        ])

        delete_action = self.confirmed_gui_action(self._context, "p4_delete")

        def on_result(key: str):
            if key == 'export' and export_callback:
                export_callback()
            elif key == 'p4_delete' and p4_candidates:
                with delete_action:
                    self._execute_fix_task(
                        lambda: self._p4_mark_for_delete(
                            p4_candidates, page,
                            export_callback=export_callback),
                        page,
                    )

        self.show_confirm_dialog(
            title=self.t('file_drop_detect_batch_title'),
            content=content,
            items=preview_items if preview_items else None,
            item_formatter=lambda x: x,
            max_display=15,
            paged_report=True,
            buttons=buttons,
            on_result=on_result,
            page=page,
        )

    def _p4_mark_for_delete(self, items: List[Dict], page,
                            export_callback=None):
        """Mark only previously moved, still absent exact local paths."""
        policy = getattr(self._context, "permission_policy", None)
        if isinstance(policy, PanelPolicy):
            policy.require_intent("vcs_delete")

        self.log("", page)
        self.log(self.t('file_drop_detect_batch_p4_delete_start', len(items)), page)

        success_count = 0
        fail_count = 0
        total = len(items)
        pinned, targets = cleanup_targets(items, self.is_cancelled)

        for i, item in enumerate(items):
            file_path = item["local_path"]
            if self.is_cancelled():
                break
            if i % 20 == 0:
                self.update_progress(i, total, page)
            try:
                target = targets.get(Path(file_path))
                xml = Path(item["soundbanks_info"])
                if (not item.get("cleanup_verified") or item.get("status") != "unreferenced"
                        or not os.path.isabs(file_path) or os.path.lexists(file_path)
                        or nearest_manifest(file_path) != xml or manifest_version(xml) != item["manifest_version"]
                        or not target or target != item.get("p4")):
                    self.log(self.t("file_drop_detect_recheck_failed", file_path), page)
                    fail_count += 1
                    continue
                mark_for_delete(pinned, target, self.is_cancelled)
                success_count += 1
                self.log(f"  ✓ {os.path.basename(file_path)}", page)
            except InterruptedError:
                raise
            except Exception as e:
                fail_count += 1
                self.log(f"  ✗ {os.path.basename(file_path)}: {e}", page)

        self.update_progress(0, 0, page)
        self.log(
            self.t('file_drop_detect_batch_p4_delete_done', success_count, fail_count, total),
            page,
        )

        buttons = [
            {'key': 'export', 'text': self.t('btn_export_only'), 'primary': False, 'width': 120},
            {'key': 'spacer'},
            {'key': 'close', 'text': self.t('btn_close'), 'primary': True, 'width': 80},
        ]

        def on_result(key: str):
            if key == 'export' and export_callback:
                export_callback()

        summary = self.t("file_drop_detect_batch_p4_delete_result", success_count, fail_count)
        self.show_confirm_dialog(
            title=self.t('file_drop_detect_batch_title'),
            content=summary,
            buttons=buttons,
            on_result=on_result,
            page=page,
        )
        if fail_count:
            raise RuntimeError(summary)

    def _offer_batch_csv_export(self, referenced, unreferenced, not_in_xml, page):
        self.show_csv_export_dialog(
            title=self.t("file_drop_detect_batch_csv_title"),
            default_filename="batch_wem_detection",
            headers=["WEM ID", "Audio Object", "Path", "Status", "Referenced Banks", "Local Paths",
                     "Platform", "Language", "Manifest", "Project", "Reason", "Cleanup verified"],
            items=unreferenced + not_in_xml + referenced,
            row_func=lambda item: [
                item["wem_id"], item["audio_object"], "; ".join(item["all_paths"]), item["status"],
                ", ".join(item["banks"]), "; ".join(item["local_paths"]), item["platform"], item["language"],
                item["soundbanks_info"], item.get("project_root", ""), item["reason"], item["cleanup_verified"],
            ],
            on_saved=lambda fp: self.log(self.t("file_drop_detect_batch_csv_saved", fp), page),
            page=page,
        )

    def _find_soundbanks_info_xml(self, page, dropped_file_path):
        path = nearest_manifest(dropped_file_path)
        return str(path) if path else None

    def _process_wem_file(self, path, page, interactive, lookup):
        """Use the same local evidence as batch mode. A live hit is not proof of bank membership."""
        wem_id = Path(path).stem
        row = lookup.lookup(path)
        auto_error = row.get("manifest_error", "")
        if row["status"] != "unknown":
            if row["status"] in ("referenced", "unreferenced"):
                name = row.get("short_name") or row.get("name") or ""
                self.log(f"  {wem_id}.wem · {row['platform']} · {row['language']} · {name}", page)
                self.log(self.t("file_drop_detect_referenced_by"), page)
                for bank in row["banks"]:
                    self.log(f"  • {bank}", page)
                if not row["banks"]:
                    self.log(self.t("file_drop_detect_no_bank_reference"), page)
                message = self.t("file_drop_detect_wem_found")
            elif row["status"] == "not_in_xml":
                message = self.t("file_drop_detect_wem_not_in_xml", wem_id)
            else:
                message = self.t("file_drop_detect_unverified", wem_id, row["reason"])
            self.log(message, page)
            return ToolResult(True, message, items=[row])

        can_query = self._waapi_helper is not None and self._waapi_helper.is_connected()
        if (can_query and not lookup.explicit and not platform_from_path(path) and not lookup.platform
                and not lookup.language and row.get("reason") != "invalid_media_id"):
            result = self._query_wem_via_waapi(wem_id, page, interactive)
            if result.items or self.is_cancelled():
                if auto_error:
                    result.message += " " + auto_error
                return result
        message = auto_error or self.t("file_drop_detect_wem_metadata_required", Path(path).name)
        self.log(message, page)
        return ToolResult(False, message)

    def _query_wem_via_waapi(self, wem_id: str, page, interactive: bool) -> ToolResult:
        """Find a unique AudioFileSource hint. ShortID alone cannot prove a Bank reference."""
        if not (wem_id.isascii() and wem_id.isdecimal() and len(wem_id) <= 10 and 0 < int(wem_id) <= 0xFFFFFFFF):
            return ToolResult(False, self.t("file_drop_detect_invalid_wem_id", wem_id))
        self.log(self.t("file_drop_detect_searching_audiosource"), page)
        result = self.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"ofType": ["AudioFileSource"]},
            "options": {"return": ["id", "type", "name", "path", "shortId", "parent"]},
        })
        if self.is_cancelled():
            return ToolResult(False, self.t("task_cancelled"))
        sources = (result or {}).get("return") or []
        matches = [s for s in sources if s.get("type", "AudioFileSource") == "AudioFileSource"
                   and str(s.get("shortId")) == str(int(wem_id))]
        if not matches:
            return ToolResult(False, self.t("file_drop_detect_sound_not_found", wem_id))

        row = {"wem_id": wem_id, "evidence": "waapi_short_id", "confidence": "low",
               "status": "unknown", "reason": "short_id_only", "cleanup_verified": False, "banks": []}
        if len(matches) > 1:
            row.update(status="ambiguous", reason="multiple_sources", candidates=matches)
            message = self.t("file_drop_detect_unverified", wem_id, row["reason"])
        else:
            source = matches[0]
            row.update(audio_source=source, sound=None)
            parent = source.get("parent")
            parent_id = parent.get("id") if isinstance(parent, dict) else None
            if source.get("id") and parent_id:
                response = self.safe_call_waapi("ak.wwise.core.object.get", {
                    "from": {"id": [parent_id]},
                    "options": {"return": ["id", "name", "type", "path", "shortId"]},
                })
                parents = (response or {}).get("return") or []
                if self.is_cancelled():
                    return ToolResult(False, self.t("task_cancelled"))
                if len(parents) == 1 and parents[0].get("id") == parent_id and parents[0].get("type") == "Sound":
                    row.update(sound=parents[0])
                    self.log(f"  Sound · {parents[0].get('name')} · {parent_id}", page)
                    if interactive:
                        self._select_object_in_wwise(parent_id, page)
            message = self.t("file_drop_detect_short_id_hint", wem_id, source.get("name", ""))
        self.log(message, page)
        return ToolResult(True, message, items=[row])

    def _select_object_in_wwise(self, object_id: str, page) -> bool:
        """Report UI selection independently of the read-only media lookup."""
        if not object_id or self.is_cancelled():
            return False
        located = locate_and_confirm(self.safe_call_waapi, object_id, self.is_cancelled)
        key = "file_drop_detect_selected_in_wwise" if located else "file_drop_detect_selection_unconfirmed"
        self.log(self.t(key), page)
        return located

    def _process_bnk_file(self, file_path, page, interactive, xml_path, info) -> ToolResult:
        """Process a .bnk file to find referenced streaming files"""
        file_name = os.path.basename(file_path)
        bank_name = os.path.splitext(file_name)[0].lower()

        self.log(self.t('file_drop_detect_bnk_name', file_name), page)
        self.log(self.t('file_drop_detect_file_location', file_path), page)

        bank_info = info['soundbanks'].get(bank_name) if info else None
        binary = self._log_bnk_kernel_summary(file_path, page, xml_bank_info=bank_info, interactive=interactive)
        if not bank_info:
            if info:
                self.log(self.t('file_drop_detect_bnk_not_in_xml', bank_name), page)
            bank = self._query_bnk_via_waapi(bank_name, page) if interactive else None
            return ToolResult(True, self.t('file_drop_detect_file_loaded_detail', file_name), items=[{
                "file_path": file_path, "name": bank_name, "wwise_object": bank, "binary": binary,
            }])

        if bank_info["id"] and str(binary["bank_id"]) != bank_info["id"]:
            return ToolResult(False, f"Bank ID mismatch: {file_path} / {xml_path}")
        self.log("\n" + "=" * 50, page)
        self.log(self.t('file_drop_detect_bnk_found'), page)
        self.log(f"  Name: {bank_info['name']}", page)
        self.log(f"  ID: {bank_info['id']}", page)
        self.log(f"  Path: {bank_info['path']}", page)

        streamed_refs = bank_info.get('streamed_files', [])
        if streamed_refs:
            self.log(f"\n{self.t('file_drop_detect_streamed_files', len(streamed_refs))}", page)
            for ref_id in streamed_refs:
                display_name = info["streamed_files"].get(ref_id) or "?"
                self.log(f"  • {display_name} (ID: {ref_id})", page)

        else:
            self.log(f"\n{self.t('file_drop_detect_no_streamed')}", page)

        included = bank_info.get('included_memory', [])
        if included:
            self.log(f"\n{self.t('file_drop_detect_included_files', len(included))}", page)
            # Respect the global "Output All Objects" switch.
            output_all = bool(self._context and self._context.output_all)
            display_count = len(included) if output_all else min(len(included), 20)
            for item in included[:display_count]:
                self.log(f"  • {item['name']}", page)
            if len(included) > display_count:
                self.log(f"  ... {self.t('and_more', len(included) - display_count)}", page)

        self.log("=" * 50, page)
        return ToolResult(True, self.t('file_drop_detect_bnk_found'), items=[{
            **bank_info, "file_path": file_path, "soundbanks_info": xml_path, "binary": binary,
        }])

    def _log_bnk_kernel_summary(self, file_path: str, page, xml_bank_info=None, *, interactive=True) -> dict:
        """Read the structural summary and optionally open the panel's inspect overlay."""
        from watt.core.bnk_unpack import UnpackError, summarize_bank

        try:
            summary = summarize_bank(file_path)
        except UnpackError as exc:
            raise ValueError(self.t('file_drop_detect_bnk_kernel_failed', str(exc))) from exc

        header = summary.get('header') or {}
        hirc = list(summary.get('hirc') or [])
        media = list(summary.get('media') or [])
        self.log(
            self.t(
                'file_drop_detect_bnk_kernel_header',
                header.get('Version', '?'),
                header.get('BankId', '?'),
                len(hirc),
                len(media),
            ),
            page,
        )
        if interactive:
            self._inspect_dropped_bank(file_path, page)
        binary = {
            "version": header.get("Version"), "bank_id": header.get("BankId"),
            "hirc_count": len(hirc), "media_count": len(media),
            "media_ids": [item["Id"] for item in media if "Id" in item],
        }

        if not xml_bank_info:
            return binary
        included_ids = {
            str(item.get('id'))
            for item in (xml_bank_info.get('included_memory') or [])
            if item.get('id') not in (None, '')
        }
        binary_ids = {str(item.get('Id')) for item in media if item.get('Id') not in (None, '')}
        missing_in_bank = included_ids - binary_ids
        extra_in_bank = binary_ids - included_ids
        if missing_in_bank or extra_in_bank:
            self.log(
                self.t(
                    'file_drop_detect_bnk_xml_mismatch',
                    len(missing_in_bank),
                    len(extra_in_bank),
                ),
                page,
            )
        return binary

    def _inspect_dropped_bank(self, file_path: str, page=None) -> None:
        """Open the shared bank-inspect overlay for a dropped .bnk (single-file mode)."""
        sink = getattr(self, "_inspect_sink", None)
        if not callable(sink):
            return
        from watt.core.bnk_unpack import InvalidBankHeader, ScanCancelled, preview_bank

        try:
            cancel = getattr(self, "is_cancelled", None)
            sink(preview_bank(file_path, is_cancelled=cancel if callable(cancel) else None))
        except InvalidBankHeader:
            raise
        except ScanCancelled as exc:
            raise InterruptedError("Bank preview cancelled.") from exc
        except Exception as exc:
            self.log(self.t('file_drop_detect_bnk_kernel_failed', str(exc)), page)

    def _query_bnk_via_waapi(self, bank_name: str, page) -> Optional[dict]:
        """Query SoundBank info via WAAPI"""
        self.log(self.t('file_drop_detect_trying_waapi'), page)

        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"path": ["\\SoundBanks"]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": ["id", "name", "type", "path", "shortId"]}
            }
        )

        if not result or not result.get('return'):
            self.log(self.t('file_drop_detect_no_banks'), page)
            return None

        for obj in result['return']:
            if obj.get('type') == 'SoundBank':
                if obj.get('name', '').lower() == bank_name:
                    self.log("\n" + "=" * 50, page)
                    self.log(self.t('file_drop_detect_bnk_found_waapi'), page)
                    self.log(f"  Name: {obj.get('name', '')}", page)
                    self.log(f"  Path: {obj.get('path', '')}", page)
                    self.log(f"  ShortId: {obj.get('shortId', '')}", page)

                    inclusions = self._query_bank_inclusions(obj.get('id'), page)

                    self.log("=" * 50, page)
                    return {**obj, "inclusions": inclusions}

        self.log(self.t('file_drop_detect_bnk_not_found_waapi', bank_name), page)
        return None

    def _query_bank_inclusions(self, bank_id: str, page):
        """Query SoundBank inclusions via WAAPI"""
        result = self.safe_call_waapi(
            "ak.wwise.core.object.get",
            {
                "from": {"id": [bank_id]},
                "transform": [{"select": ["descendants"]}],
                "options": {"return": ["id", "name", "type"]}
            }
        )

        if result and result.get('return'):
            inclusions = result['return']
            if inclusions:
                self.log(f"\n{self.t('file_drop_detect_inclusions', len(inclusions))}", page)
                # Respect the global "Output All Objects" switch.
                output_all = bool(self._context and self._context.output_all)
                display_count = len(inclusions) if output_all else min(len(inclusions), 20)
                for item in inclusions[:display_count]:
                    self.log(f"  • [{item.get('type', '')}] {item.get('name', '')}", page)
                if len(inclusions) > display_count:
                    self.log(f"  ... {self.t('and_more', len(inclusions) - display_count)}", page)
            return inclusions
        return []

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        return None
