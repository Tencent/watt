"""Parameter proxies and page adapter so existing execute(page) can run without Qt widgets."""
from __future__ import annotations

from typing import Any, Callable, Optional


class ParamProxy:
    """Mimic the Qt widget methods tools already call."""

    def __init__(self, value: Any = None, items: Optional[list[str]] = None):
        self._value = value
        self._items = list(items or [])

    def isChecked(self) -> bool:
        return bool(self._value)

    def setChecked(self, value: bool) -> None:
        self._value = bool(value)

    def currentIndex(self) -> int:
        if isinstance(self._value, bool):
            return 1 if self._value else 0
        if isinstance(self._value, int):
            return self._value
        if isinstance(self._value, str):
            text = self._value.strip()
            if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
                return int(text)
            if self._items:
                try:
                    return self._items.index(text)
                except ValueError:
                    lowered = [item.lower() for item in self._items]
                    if text.lower() in lowered:
                        return lowered.index(text.lower())
            aliases = {
                "selected": 0,
                "selection": 1,
                "project": 0,
                "descendants": 1,
                "prefix": 0,
                "suffix": 1,
                "events": 0,
                "soundbanks": 1,
                "csv": 0,
                "xlsx": 1,
                "mono": 0,
                "stereo": 1,
                "downmix": 0,
                "left": 1,
                "right": 2,
            }
            if text.lower() in aliases:
                return aliases[text.lower()]
        try:
            return int(self._value or 0)
        except (TypeError, ValueError):
            return 0

    def setCurrentIndex(self, index: int) -> None:
        self._value = int(index)

    def currentText(self) -> str:
        if self._items:
            index = self.currentIndex()
            if 0 <= index < len(self._items):
                return self._items[index]
        if self._value is None:
            return ""
        return str(self._value)

    def addItems(self, items: list[str]) -> None:
        self._items.extend(items)

    def text(self) -> str:
        if self._value is None:
            return ""
        return str(self._value)

    def setText(self, value: Any) -> None:
        self._value = "" if value is None else str(value)

    def value(self) -> Any:
        if isinstance(self._value, (int, float)):
            return self._value
        text = str(self._value or "").strip()
        if text == "":
            return 0
        try:
            return float(text) if "." in text else int(text)
        except ValueError:
            return 0

    def setValue(self, value: Any) -> None:
        self._value = value


class DummySignal:
    """Minimal stand-in for Qt Signal.emit used by custom tool widgets."""

    def __init__(self, callback: Optional[Callable[..., None]] = None):
        self._callback = callback

    def connect(self, callback: Callable[..., None]) -> None:
        self._callback = callback

    def emit(self, *args: Any) -> None:
        if self._callback:
            self._callback(*args)


class WebPage:
    """Page object passed to BaseTool.execute() in the WebView runtime."""

    def __init__(self, runtime: Any):
        self._runtime = runtime
        self.auto_fix_cb = ParamProxy(runtime.auto_fix)
        self.output_all_cb = ParamProxy(runtime.output_all)
        self.auto_clear_switch = ParamProxy(True)

    def log(self, message: str) -> None:
        self._runtime.push_log(message)

    def update_progress(self, current: int, total: int) -> None:
        self._runtime.push_progress(current, total)


def _coerce_paths(value: Any) -> list[str]:
    """Normalize file-dialog / JS payloads into a list of filesystem paths."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip().strip('"')
        if not text:
            return []
        if text[:1] in "[{":
            try:
                import json

                parsed = json.loads(text)
                return _coerce_paths(parsed)
            except (ValueError, RecursionError):
                return [text]  # Literal path starting with a bracket.
        if text.lower().startswith("file:"):
            text = text[5:]
            while text.startswith("/"):
                text = text[1:]
            if len(text) >= 2 and text[1] != ":":
                text = "/" + text
        return [text]
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(_coerce_paths(item))
        return [path for path in out if path]
    return [str(value)]


class WebFileDropWidget:
    def __init__(self, params: dict[str, Any]):
        self.project_file = str(params.get("project_file") or "").strip()
        self.platform = str(params.get("platform") or "").strip()
        self.language = str(params.get("language") or "").strip()
        self.soundbanks_info = str(params.get("soundbanks_info") or "").strip()
        paths = _coerce_paths(params.get("file_paths"))
        if not paths:
            paths = _coerce_paths(params.get("file_path"))
        self.current_mode = str(params.get("mode") or "single")
        self.dropped_file = paths[0] if paths else None
        self._batch_text = str(params.get("batch_text") or "")
        if "batch_text" not in params and paths:
            self._batch_text = "\n".join(str(p) for p in paths)
        self.execute_clicked = DummySignal()
        self.batch_execute_clicked = DummySignal()

    def get_batch_raw_text(self) -> str:
        return self._batch_text


class WebPropertyCopyWidget:
    def __init__(self, params: dict[str, Any], on_snapshot: Optional[Callable] = None):
        from watt.tools.property_copy.tool import PropertySnapshot

        self._snapshot = None
        raw = params.get("snapshot")
        if isinstance(raw, dict) and raw:
            self._snapshot = PropertySnapshot.from_dict(raw)
        self._checked = [str(k) for k in (params.get("checked_fields") or [])]
        self._snapshot_name = str(params.get("snapshot_name") or "").strip()
        self._snapshot_selected = str(params.get("snapshot_selected") or "").strip()
        self.absorbed_snapshot_ready = DummySignal(on_snapshot)
        self.current_values_ready = DummySignal()

    def get_current_snapshot(self):
        return self._snapshot

    def get_checked_field_keys(self) -> list[str]:
        return list(self._checked)

    def get_snapshot_name(self) -> str:
        return self._snapshot_name

    def get_selected_snapshot_name(self) -> str:
        return self._snapshot_selected or self._snapshot_name


class WebPlatformWidget:
    def __init__(self, params: dict[str, Any], on_event: Optional[Callable] = None, runtime: Any = None):
        self.mode = str(params.get("mode") or "scan")
        self._platforms = list(params.get("platforms") or [])
        self._plans: list[Any] = list(getattr(runtime, "_platform_plans", None) or [])
        self._project_file = str(params.get("project_file") or "")
        self._on_event = on_event
        self._runtime = runtime
        self.platforms_loaded = DummySignal(self._on_platforms)
        self.project_file_detected = DummySignal(self._on_project)
        self.plans_ready = DummySignal(self._on_plans)

    def _on_platforms(self, platforms: list[Any]) -> None:
        self._platforms = list(platforms or [])
        if self._on_event:
            self._on_event("platforms", self._platforms)

    def _on_project(self, path: str) -> None:
        self._project_file = str(path or "")
        if self._on_event:
            self._on_event("project_file", self._project_file)

    def _on_plans(self, plans: list[Any]) -> None:
        self._plans = list(plans or [])
        if self._runtime is not None:
            self._runtime._platform_plans = self._plans
        if self._on_event:
            payload = []
            for plan in self._plans:
                payload.append({
                    "container_name": getattr(plan, "container_name", ""),
                    "container_path": getattr(plan, "container_path", ""),
                    "kept": (getattr(plan, "kept_child", {}) or {}).get("name", ""),
                    "disable_count": len(getattr(plan, "to_disable", []) or []),
                })
            self._on_event("plans", payload)

    def get_selected_platforms(self) -> list[dict[str, Any]]:
        return list(self._platforms)

    def get_project_file_path(self) -> str:
        return self._project_file

    def get_plans(self) -> list[Any]:
        return list(self._plans)


class WebReferenceCopyWidget:
    def __init__(
        self,
        params: dict[str, Any],
        on_event: Optional[Callable] = None,
        runtime: Any = None,
    ):
        self.actor_parent_edit = ParamProxy(params.get("actor_parent_path", ""))
        self.event_parent_edit = ParamProxy(params.get("event_parent_path", ""))
        self.bank_parent_edit = ParamProxy(params.get("bank_parent_path", ""))
        self.search_edit = ParamProxy(params.get("search", ""))
        self.replace_edit = ParamProxy(params.get("replace", ""))
        self._on_event = on_event
        self._runtime = runtime
        self.path_requested = DummySignal(self._on_path_requested)
        self.scan_results_ready = DummySignal(self._on_scan_results)

    def _on_scan_results(self, payload: Any = None) -> None:
        self._forward("scan", payload)

    def _on_path_requested(self, payload: Any = None) -> None:
        self._forward("path", payload)

    def _forward(self, kind: str, payload: Any) -> None:
        if self._on_event:
            self._on_event(kind, payload)
            return
        if self._runtime is not None:
            self._runtime.push_event(f"reference_{kind}", payload)

    def _update_copy_button_state(self) -> None:
        return


class WebAssetDiffWidget:
    def __init__(self, params: dict[str, Any], runtime: Any = None):
        self._params: dict[str, Any] = {}
        self._runtime = runtime
        self.wwise_project_edit = ParamProxy("")
        self.apply_params(params)
        self.results_ready = DummySignal(self._on_results)
        self.status_ready = DummySignal(self._on_status)
        self.fields_ready = DummySignal(self._on_fields)
        self.inspect_ready = DummySignal(self._on_inspect)
        self.execute_enabled_ready = DummySignal()
        self.locate_wwise_clicked = DummySignal()

    def params(self) -> dict[str, Any]:
        shared = {
            "compare_mode": self._params.get("compare_mode", "workspace"),
            "p4_workspace": str(self._params.get("p4_workspace") or "").strip(),
            "p4_port": str(self._params.get("p4_port") or "").strip(),
            "p4_client": str(self._params.get("p4_client") or "").strip(),
            "technical": _as_bool(self._params.get("technical"), False),
            "mode": str(self._params.get("mode") or "scan"),
        }
        if shared["compare_mode"] == "revisions":
            if shared["mode"] == "history":
                return {
                    **shared,
                    "vcs": "p4",
                    "depot_file": str(self._params.get("depot_file") or "").strip(),
                    "history_limit": self._params.get("history_limit", 50),
                }
            request = {
                **shared,
                "vcs": "p4",
                "depot_file": str(self._params.get("depot_file") or "").strip(),
                "base_rev": self._params.get("base_rev"),
                "target_rev": self._params.get("target_rev"),
            }
            manifest = str(self._params.get("manifest_depot_file") or "").strip()
            if manifest and shared["mode"] in ("scan", "export"):
                request["manifest_depot_file"] = manifest
            return request
        wwise_project = str(
            self.wwise_project_edit.text() or self._params.get("wwise_project") or ""
        ).strip()
        return {
            **shared,
            "baseline": str(self._params.get("baseline") or "head"),
            "vcs": str(self._params.get("vcs") or "auto").strip() or "auto",
            "wwise_project": wwise_project,
            "soundbanks_root": str(self._params.get("soundbanks_root") or "").strip(),
            "wwise_project_auto": str(self._params.get("wwise_project_auto") or ""),
            "wwise_guid": str(self._params.get("wwise_guid") or "").strip(),
            "bnk_path": str(self._params.get("bnk_path") or "").strip(),
        }

    def apply_params(self, params: dict[str, Any]) -> None:
        incoming = dict(params or {})
        shared = ("p4_workspace", "p4_port", "p4_client", "technical")
        previous = self._params.get("compare_mode", "workspace")
        comparison = incoming.get("compare_mode", previous)
        if comparison != previous:
            self._params = {k: v for k, v in self._params.items() if k in shared}
            self.wwise_project_edit.setText("")
        if comparison == "revisions":
            fields = ("depot_file", "base_rev", "target_rev", "history_limit")
            # The shell omits an empty optional path on a fresh comparison.
            if "depot_file" in incoming and "manifest_depot_file" not in incoming:
                self._params.pop("manifest_depot_file", None)
            if incoming.get("mode", self._params.get("mode", "scan")) in ("scan", "export"):
                fields += ("manifest_depot_file",)
            else:
                self._params.pop("manifest_depot_file", None)
            # Tool snapshots stringify values. Preserve an invalid value for rejection.
            for key in ("base_rev", "target_rev", "history_limit"):
                value = incoming.get(key)
                if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
                    incoming[key] = int(value)
        else:
            fields = ("baseline", "vcs", "wwise_project", "soundbanks_root",
                      "wwise_project_auto", "wwise_guid", "bnk_path")
        for key in shared + ("compare_mode", "mode") + fields:
            if key in incoming:
                self._params[key] = incoming[key]
        if comparison == "workspace" and "wwise_project" in incoming:
            self.wwise_project_edit.setText(str(incoming.get("wwise_project") or ""))

    def _on_results(self, rows: Any, message: str = "") -> None:
        if self._runtime is None:
            return
        self._runtime.push_event(
            "asset_diff_results",
            {"rows": list(rows or []), "message": message or ""},
        )

    def _on_status(self, message: str = "") -> None:
        if self._runtime is None:
            return
        self._runtime.push_event("asset_diff_status", message or "")

    def _on_fields(self, fields: Any) -> None:
        if self._runtime is None:
            return
        self._runtime.push_event("asset_diff_fields", dict(fields or {}))

    def _on_inspect(self, payload: Any) -> None:
        if self._runtime is None:
            return
        self._runtime.push_event("bank_inspect", payload or {})

    def set_execute_enabled(self, enabled: bool) -> None:
        return

    def refresh_p4v_connection(self, connection: Any = None) -> None:
        return

    def refresh_auto_wwise_project(self, project_path: str = "") -> None:
        if self._params.get("compare_mode") == "revisions":
            return
        project = str(project_path or "").strip()
        current = str(self.wwise_project_edit.text() or "").strip()
        if current:
            return
        if project:
            self.wwise_project_edit.setText(project)
            self._params["wwise_project"] = project
            self._params["wwise_project_auto"] = "1"


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "checked"}:
        return True
    if text in {"0", "false", "no", "off", ""}:
        return False
    return default


def _combo(value: Any, items: Optional[list[str]] = None, default: int = 0) -> ParamProxy:
    if value is None:
        return ParamProxy(default, items)
    return ParamProxy(value, items)


def apply_params_to_tool(tool: Any, params: dict[str, Any], runtime: Any = None, page: Any = None) -> None:
    """Attach ParamProxy widgets (or custom stubs) so execute() reads Web values.

    CLI-shaped params for ``_gui_renders_result`` tools are built in
    ``WebRuntime._build_cli_params`` (via ``_merged_cli_params``) before ``run()``.
    This helper still feeds widget stubs for tools that keep ``execute(page)``.
    """
    params = dict(params or {})
    tool_id = getattr(tool, "tool_id", "") or ""

    if tool_id == "check_volume":
        tool._param_check_selected = ParamProxy(_as_bool(params.get("check_selected"), True))
        tool._param_check_children = ParamProxy(_as_bool(params.get("check_children"), True))
        return

    if tool_id == "add_note":
        scope = params.get("scope", params.get("include_descendants", 0))
        if scope in (True, "descendants", "children"):
            scope = 1
        elif scope in (False, "selected", "selection"):
            scope = 0
        position = params.get("position", params.get("is_prefix", True))
        if position is True or position == "prefix":
            position = 0
        elif position is False or position == "suffix":
            position = 1
        tool._param_content = ParamProxy(params.get("content", "type=WPN; "))
        tool._param_scope = _combo(scope)
        tool._param_position = _combo(position)
        return

    if tool_id == "check_streaming":
        tool._param_threshold = ParamProxy(params.get("threshold", 5))
        tool._param_check_zerolatency = ParamProxy(_as_bool(params.get("check_zerolatency"), True))
        return

    if tool_id == "check_loudness":
        tool._param_threshold = ParamProxy(params.get("threshold", -6))
        return

    if tool_id == "check_bus":
        scope = params.get("scope", "selection")
        tool._param_scope_combo = _combo(0 if scope in (0, "project") else 1)
        tool._param_bus_direct_only = ParamProxy(_as_bool(params.get("bus_direct_only"), False))
        return

    if tool_id == "check_concurrency":
        scope = params.get("scope", "selection")
        tool._param_scope_combo = _combo(0 if scope in (0, "project") else 1)
        return

    if tool_id == "check_mono":
        channels = params.get("target_channels", params.get("channels", "mono"))
        mode = params.get("convert_mode", params.get("mode", "downmix"))
        tool._param_target_channels = _combo(0 if channels in (0, 1, "mono") else 1)
        tool._param_convert_mode = _combo(mode)
        return

    if tool_id == "check_empty_structures":
        scope = params.get("scan_scope", params.get("scope", "selection"))
        tool._param_scan_scope = _combo(0 if scope in (0, "project") else 1)
        tool._param_ignore_missing_source_file = ParamProxy(_as_bool(params.get("ignore_missing_source_file"), True))
        tool._param_exclude_voice = ParamProxy(_as_bool(params.get("exclude_voice"), True))
        tool._param_exclude_work_units = ParamProxy(_as_bool(params.get("exclude_work_units"), True))
        tool._param_ignore_invalid_action_target = ParamProxy(
            _as_bool(params.get("ignore_invalid_action_target"), False)
        )
        return

    if tool_id == "check_positioning":
        match = params.get("match", params.get("match_type", 1))
        aliases = {"prefix": 0, "suffix": 1, "contains": 2}
        if isinstance(match, str) and match.lower() in aliases:
            match = aliases[match.lower()]
        pos_key = str(params.get("pos", params.get("position", "2d")))
        pos_items = _positioning_items(tool, pos_key)
        tool._param_match_combo = _combo(match)
        tool._param_content_edit = ParamProxy(params.get("content", params.get("match_content", "_Local")))
        tool._param_pos_combo = ParamProxy(pos_items[0] if pos_items else pos_key, pos_items)
        if pos_items:
            tool._param_pos_combo.setCurrentIndex(0)
        tool._param_override_check = ParamProxy(_as_bool(params.get("check_override", True), True))
        return

    if tool_id == "clean_redundant":
        tool._param_rename_audio = ParamProxy(_as_bool(params.get("rename_audio"), False))
        tool._param_apply_properties = ParamProxy(_as_bool(params.get("apply_properties"), False))
        return

    if tool_id == "auto_group_sfx":
        scope = params.get("target_scope", params.get("scope", 2))
        aliases = {
            "selected": 0,
            "selected_and_direct_children": 1,
            "selected_and_descendants": 2,
            "descendants": 2,
        }
        if isinstance(scope, str) and scope in aliases:
            scope = aliases[scope]
        tool._param_target_scope = _combo(scope)
        tool._param_auto_move = ParamProxy(_as_bool(params.get("auto_move"), False))
        return

    if tool_id == "export_list":
        export_type = params.get("export_type", "events")
        export_format = params.get("export_format", "csv")
        tool._param_export_type = _combo(0 if export_type in (0, "events") else 1)
        tool._param_export_format = _combo(0 if export_format in (0, "csv") else 1)
        return

    if tool_id == "find_bank":
        scopes = [
            "all", "soundbank", "event", "actor_mixer", "music", "bus", "game_sync", "auxiliary",
        ]
        scope = params.get("scope", "all")
        tool._param_input = ParamProxy(params.get("shortid", params.get("input", "")))
        tool._param_scope_combo = _combo(scope if scope in scopes else 0, scopes)
        return

    if tool_id == "smart_review_suite":
        tool._param_check_volume = ParamProxy(_as_bool(params.get("check_volume"), True))
        tool._param_check_bus = ParamProxy(_as_bool(params.get("check_bus"), True))
        tool._param_bus_direct_only = ParamProxy(_as_bool(params.get("bus_direct_only"), False))
        tool._param_check_streaming = ParamProxy(_as_bool(params.get("check_streaming"), True))
        tool._param_check_concurrency = ParamProxy(_as_bool(params.get("check_concurrency"), True))
        tool._param_include_selected = ParamProxy(_as_bool(params.get("include_selected"), True))
        tool._param_include_children = ParamProxy(_as_bool(params.get("include_children"), True))
        tool._param_streaming_threshold = ParamProxy(params.get("streaming_threshold", 5))
        tool._param_check_zerolatency = ParamProxy(_as_bool(params.get("check_zerolatency"), True))
        return

    if tool_id == "file_drop_detect":
        def inspect_file(payload: Any) -> None:
            if runtime is not None:
                runtime.push_event("bank_inspect", payload or {})

        tool._param_widget = WebFileDropWidget(params)
        tool._inspect_sink = inspect_file
        return

    if tool_id == "property_copy":
        mode = str(params.get("mode") or "absorb")
        tool._mode = mode

        def on_snapshot(snapshot: Any) -> None:
            if runtime is None or snapshot is None:
                return
            payload = snapshot.to_dict() if hasattr(snapshot, "to_dict") else dict(snapshot)
            store = getattr(tool, "_snapshot_store", None)
            if store is not None and hasattr(store, "all"):
                payload["saved_snapshots"] = [item.to_dict() for item in store.all()]
            runtime.push_event("property_snapshot", payload)

        def on_current(values: Any, name: Any = "") -> None:
            if runtime is not None:
                runtime.push_event("property_compare", {"name": name or "", "values": values or {}})

        tool._param_widget = WebPropertyCopyWidget(params, on_snapshot)
        tool._param_widget.current_values_ready = DummySignal(on_current)
        return

    if tool_id == "platform_unrandomize":
        def on_platform_event(kind: str, payload: Any) -> None:
            if runtime is not None:
                runtime.push_event(f"platform_{kind}", payload)

        tool._param_widget = WebPlatformWidget(params, on_platform_event, runtime)
        return

    if tool_id == "smart_reference_copy":
        def on_reference_event(kind: str, payload: Any) -> None:
            if runtime is not None:
                runtime.push_event(f"reference_{kind}", payload)

        tool._param_widget = WebReferenceCopyWidget(params, on_reference_event, runtime)
        tool._execute_pending = params.get("mode") == "apply" and params.get("execute_copy") is True
        tool._apply_pending = tool._execute_pending
        if hasattr(tool, "apply_params_snapshot"):
            tool.apply_params_snapshot(params)
        return

    if tool_id == "p4_asset_diff":
        widget = WebAssetDiffWidget(params, runtime)

        def results_sink(rows: Any, message: str = "") -> None:
            if runtime is not None:
                runtime.push_event(
                    "asset_diff_results",
                    {"rows": list(rows or []), "message": message or ""},
                )

        def status_sink(message: str = "") -> None:
            if runtime is not None:
                runtime.push_event("asset_diff_status", message or "")

        def fields_sink(fields: Any) -> None:
            if runtime is not None:
                runtime.push_event("asset_diff_fields", dict(fields or {}))

        def history_sink(payload: Any) -> None:
            if runtime is not None:
                # The request ID belongs to the panel, never to the P4 tool parameters.
                response = dict(payload or {})
                response["request_id"] = params.get("history_request_id")
                runtime.push_event("asset_diff_history", response)

        def inspect_asset(payload: Any) -> None:
            if runtime is not None:
                runtime.push_event("bank_inspect", payload or {})

        tool._results_sink = results_sink
        tool._status_sink = status_sink
        tool._fields_sink = fields_sink
        tool._history_sink = history_sink
        tool._inspect_sink = inspect_asset
        tool._param_widget = widget
        tool._execution_params = widget.params()
        if hasattr(tool, "apply_params_snapshot"):
            tool.apply_params_snapshot(tool._execution_params)
            tool._execution_params = widget.params()
        return

    if hasattr(tool, "apply_params_snapshot") and params:
        tool.apply_params_snapshot(params)


def _positioning_items(tool: Any, pos_key: str) -> list[str]:
    key_map = {
        "2d": "check_positioning_pos_2d",
        "3d": "check_positioning_pos_3d",
        "3d_position": "check_positioning_pos_3d_position",
        "3d_orientation": "check_positioning_pos_3d_orientation",
        "3d_any": "check_positioning_pos_3d_any",
    }
    wanted = key_map.get(str(pos_key).lower(), "check_positioning_pos_2d")
    try:
        return [tool.t(wanted)]
    except Exception:
        return [str(pos_key)]
