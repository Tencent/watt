"""
Base class for WATT tools
"""
from abc import ABC, abstractmethod
from contextlib import nullcontext
from typing import Any, Dict, Optional, Callable, List, ClassVar, Set
import logging
import threading
import uuid
from watt.core.signals import Signal
from watt.core.table_export import write_xlsx_file
from .utils import ToolWaapiHelper, ToolUndoHelper, ToolResult
from .execution_context import ToolExecutionContext
from .panel_actions import PanelPolicy


class ToolContext:
    """
    Context object containing all external dependencies required by tools.

    This class encapsulates the dependencies that tools need from the main window,
    following the Dependency Injection pattern to decouple tools from the main window.

    Attributes:
        translator: Function to get translated text, signature: (key: str, *args) -> str
        dialog_parent: Parent widget for dialogs (main window)
        project_name_getter: Function to get current project name
        task_coordinator: TaskCoordinator for async operations
        info_bar_emitter: Signal emitter for showing info bars: (bar_type, title, content)
        get_property_name: Function to resolve Wwise version-specific property names
        debug_mode_getter: Function to get current debug mode flag (dynamic)
        output_all_getter: Function to get current output_all flag (dynamic)
        dialog_manager: DialogManager instance for export/fix dialogs
        connection_client_getter: Function to get current WAAPI client (dynamic)
        connection_lost_handler: Function to notify that WAAPI connection is stale
        project_file_path_getter: Function to get current project .wproj file path (dynamic)
        execution_mode: Surface the tool is running on: "cli" | "web" | "gui"
    """

    def __init__(
        self,
        translator: Callable[[str, ...], str] = None,
        dialog_parent: Any = None,
        project_name_getter: Callable[[], str] = None,
        task_coordinator: Any = None,
        info_bar_emitter: Any = None,
        # New fields for P1#5: decouple tools from _window
        get_property_name: Callable[[str], str] = None,
        debug_mode_getter: Callable[[], bool] = None,
        output_all_getter: Callable[[], bool] = None,
        auto_fix_getter: Callable[[], bool] = None,
        dialog_manager: Any = None,
        connection_client_getter: Callable[[], Any] = None,
        waapi_delay_getter: Callable[[], float] = None,
        wwise_version_getter: Callable[[], str] = None,
        headless: bool = False,
        artifact_manager: Any = None,
        permission_policy: Any = None,
        target_resolver: Any = None,
        connection_lost_handler: Callable[[str], None] = None,
        project_file_path_getter: Callable[[], str] = None,
        execution_mode: str = "gui",
        # 全版本适配层：返回当前连接版本的能力视图（含运行时探测）。
        # 必须保持在参数列表末尾，避免破坏既有的位置参数调用。
        capabilities_getter: Callable[[], Any] = None,
    ):
        self._translator = translator
        self._dialog_parent = dialog_parent
        self._project_name_getter = project_name_getter
        self._task_coordinator = task_coordinator
        self._info_bar_emitter = info_bar_emitter
        # New fields
        self._get_property_name = get_property_name
        self._debug_mode_getter = debug_mode_getter
        self._output_all_getter = output_all_getter
        self._auto_fix_getter = auto_fix_getter
        self._dialog_manager = dialog_manager
        self._connection_client_getter = connection_client_getter
        self._waapi_delay_getter = waapi_delay_getter
        self._wwise_version_getter = wwise_version_getter
        self._headless = headless
        self._artifact_manager = artifact_manager
        self._permission_policy = permission_policy
        self._target_resolver = target_resolver
        self._connection_lost_handler = connection_lost_handler
        self._project_file_path_getter = project_file_path_getter
        self._execution_mode = execution_mode
        self._capabilities_getter = capabilities_getter

    @property
    def translator(self) -> Callable[[str, ...], str]:
        """Get translator function"""
        return self._translator

    @property
    def dialog_parent(self) -> Any:
        """Get dialog parent widget (legacy Widgets shell; None in WebView)"""
        return self._dialog_parent

    @property
    def project_name(self) -> str:
        """Get current project name"""
        if self._project_name_getter:
            return self._project_name_getter() or "Wwise"
        return "Wwise"

    @property
    def project_file_path(self) -> str:
        """Get current project .wproj file path (always up-to-date via getter)"""
        if self._project_file_path_getter:
            return self._project_file_path_getter() or ""
        return ""

    @property
    def task_coordinator(self) -> Any:
        """Get task coordinator (legacy Widgets shell; None in WebView)"""
        return self._task_coordinator

    @property
    def info_bar_emitter(self) -> Any:
        """Get info bar signal emitter"""
        return self._info_bar_emitter

    @property
    def debug_mode(self) -> bool:
        """Get current debug mode flag (always up-to-date via getter)"""
        if self._debug_mode_getter:
            return self._debug_mode_getter()
        return False

    @property
    def output_all(self) -> bool:
        """Get current output_all flag (always up-to-date via getter)"""
        if self._output_all_getter:
            return self._output_all_getter()
        return False

    @property
    def auto_fix(self) -> bool:
        """Get current auto_fix flag (always up-to-date via getter).

        Replaces direct ``page.auto_fix_cb.isChecked()`` access so tools
        stay decoupled from the UI widget."""
        if self._auto_fix_getter:
            return self._auto_fix_getter()
        return False

    @property
    def dialog_manager(self):
        """Get DialogManager instance for export/fix dialogs"""
        return self._dialog_manager

    @property
    def connection_client(self):
        """Get current WAAPI client (always up-to-date via getter).

        When a permission policy is present the raw client is wrapped so
        ``call`` / ``subscribe`` cannot bypass CLI permission checks.
        WebUI installs the current action's policy for the duration of the worker.
        """
        if not self._connection_client_getter:
            return None
        client = self._connection_client_getter()
        if client is None or self._permission_policy is None:
            return client
        from .client_guard import wrap_waapi_client
        return wrap_waapi_client(client, self._permission_policy)

    @property
    def connection_lost_handler(self):
        """Get callback used to report stale WAAPI connections."""
        return self._connection_lost_handler

    @property
    def waapi_delay(self) -> float:
        """Get current WAAPI delay in seconds (always up-to-date via getter)"""
        if self._waapi_delay_getter:
            return self._waapi_delay_getter()
        return 0.0

    @property
    def wwise_version(self) -> str:
        """Get current Wwise version string (e.g., '2017', '2022')"""
        if self._wwise_version_getter:
            return self._wwise_version_getter()
        # No connection metadata is different from a confirmed legacy editor.
        return ""

    @property
    def headless(self) -> bool:
        """Whether the tool is running without GUI widgets."""
        return self._headless

    @property
    def execution_mode(self) -> str:
        """Surface the tool is running on: "cli" | "web" | "gui".

        Independent of ``headless`` (no desktop UI) semantics.
        """
        return self._execution_mode

    @property
    def artifact_manager(self):
        """Get artifact manager for CLI/headless exports."""
        return self._artifact_manager

    @property
    def permission_policy(self):
        """Get permission policy for privileged CLI operations."""
        return self._permission_policy

    @property
    def target_resolver(self):
        """Get target resolver for CLI/headless object selection."""
        return self._target_resolver

    def get_property_name(self, prop_key: str) -> str:
        """Resolve Wwise version-specific property name

        Args:
            prop_key: Generic property key (e.g., 'originalFilePath', 'Volume')

        Returns:
            Version-specific property name, or prop_key as fallback
        """
        if self._get_property_name:
            return self._get_property_name(prop_key)
        if self._wwise_version_getter:
            from watt.core.waapi_compat import resolve_property

            return resolve_property(self.wwise_version, prop_key) or prop_key
        return prop_key

    @property
    def capabilities(self) -> Any:
        """当前连接版本的能力视图（:class:`VersionCapabilities`）。

        优先使用注入的 ``capabilities_getter``（融合运行时探测快照）；未注入
        或获取失败时，退回按 ``wwise_version`` 计算的静态能力矩阵。
        任何异常都返回 None，保证工具侧查询永不抛错。
        """
        if self._capabilities_getter:
            try:
                caps = self._capabilities_getter()
            except Exception:
                caps = None
            if caps is not None:
                return caps
        try:
            from watt.core.waapi_compat import get_default_registry

            return get_default_registry().for_version(self.wwise_version)
        except Exception:
            return None

    def supports(self, capability: Any) -> bool:
        """当前连接版本是否具备某项能力（如 ``Capability.WAQL``）。"""
        caps = self.capabilities
        if caps is None:
            return False
        try:
            return bool(caps.supports(capability))
        except Exception:
            return False

    def is_valid(self) -> bool:
        """Check if context has minimum required dependencies"""
        if self._headless:
            return self._translator is not None
        return self._translator is not None and self._dialog_parent is not None


class ToolSignals:
    """
    Signals container for tool dialogs.
    Each tool instance has its own ToolSignals to manage dialog communications.

    Thread-safe implementation with lock protection for data storage.
    """
    # Generic dialog signal: (dialog_type, data_key)
    # dialog_type: 'confirm', 'fix_or_export', 'fix_result', 'csv_export'
    show_dialog_signal = Signal(str, str)

    def __init__(self):
        self._data_store: Dict[str, Any] = {}
        self._data_lock = threading.Lock()  # Thread-safe lock for data storage
        self._dialog_handler: Optional[Callable] = None

    def store_data(self, key: str, data: Any):
        """Store data for retrieval by dialog handler (thread-safe)"""
        with self._data_lock:
            self._data_store[key] = data

    def get_data(self, key: str) -> Optional[Any]:
        """Get stored data and remove it (thread-safe)"""
        with self._data_lock:
            return self._data_store.pop(key, None)

    def set_dialog_handler(self, handler: Callable):
        """Set the dialog handler function"""
        self._dialog_handler = handler
        self.show_dialog_signal.connect(self._on_show_dialog)

    def _on_show_dialog(self, dialog_type: str, data_key: str):
        """Handle show dialog signal"""
        if self._dialog_handler:
            data = self.get_data(data_key)
            if data:
                self._dialog_handler(dialog_type, data)


class BaseTool(ABC):
    """
    Abstract base class for all WATT tools.

    Each tool should inherit from this class and implement the required methods.

    For modern tool registration, use the @register_tool decorator which handles
    all metadata (tool_id, display_name, description, icon, translations) automatically.

    Key Concepts:
    - tool_id: Unique internal identifier (string, e.g., "add_note", "check_volume")
    - display_name: i18n key for UI display name
    - description: i18n key for tool description
    - icon: IconDefinition supporting multiple icon sources

    Dependency Injection:
    - Tools receive dependencies through ToolContext, not direct window reference
    - Use set_context() to inject dependencies
    - Access translator via self.t(), dialog parent via self._context.dialog_parent

    Example:
        @register_tool(
            tool_id="add_note",
            display_name='tool.add_note.name',
            description='tool.add_note.desc',
            help_key='tool.add_note.help',
            icon="resources/icons/note.svg",
            translations={...}
        )
        class AddNoteTool(BaseTool):
            def __init__(self):
                super().__init__()  # No parameters needed when using decorator

            def execute(self, page):
                ...
    """

    # Tool-specific translations (can be overridden in subclasses)
    _TRANSLATIONS = {}

    # Icon for the tool (can be overridden in subclasses or set by decorator)
    _ICON = None

    # Subclasses can override this to exclude their tool from auto-fix suggestions
    _auto_fix_excluded: ClassVar[bool] = False

    # Most tools need a live WAAPI session before execute(). Opt out when the
    # tool can run from local files and only uses Wwise as a fallback.
    _requires_wwise: ClassVar[bool] = True
    # When True (and _requires_wwise is False), Execute still tries to connect
    # so WAAPI fallbacks work; a failed handshake does not abort the run.
    _prefers_wwise: ClassVar[bool] = False

    # Translation key used by the shared auto-fix checkbox.
    _auto_fix_text_key: ClassVar[str] = "auto_fix"

    # Cached tool_id set by @register_tool decorator (avoids O(N) registry lookup)
    _registered_tool_id: ClassVar[str] = ""

    # Conservative CLI metadata defaults. Tools must explicitly opt in to CLI support.
    _cli_supported: ClassVar[bool] = False
    _cli_contract_version: ClassVar[str] = ""
    _cli_mode: ClassVar[str] = "unsupported"
    _cli_migration_status: ClassVar[str] = "not_started"
    _cli_unsupported_reason: ClassVar[str] = "This tool has not opted in to CLI execution."
    _cli_native_run_required_reason: ClassVar[str] = (
        "CLI support requires a native run() override; the default BaseTool.run "
        "adapter is not Agent-ready."
    )
    _cli_read_only: ClassVar[bool] = True
    _cli_mutates_project: ClassVar[bool] = False
    _cli_can_export: ClassVar[bool] = False
    _cli_can_fix: ClassVar[bool] = False
    _cli_supports_targets: ClassVar[List[str]] = []
    _cli_supported_backends: ClassVar[tuple[str, ...]] = ()
    _cli_wwu_can_fix: ClassVar[bool] = False
    _cli_requires_filesystem: ClassVar[bool] = False

    # When True, the Web/GUI shell will eventually render ToolResult items.
    # Complex tools may set False to keep a custom result panel (Phase 3).
    _gui_renders_result: ClassVar[bool] = True
    # Custom panels can use native run() while presenting results themselves.
    _gui_uses_run: ClassVar[bool] = False
    _GUI_PARAM_GETTERS: ClassVar[tuple[str, ...]] = (
        "value",
        "currentIndex",
        "isChecked",
        "text",
        "currentText",
    )

    # WAAPI operations that modify Wwise project data and must be preceded by a project save.
    # Keep this separate from _WWISE_WRITE_PROCEDURES: project.save and UI selection are privileged
    # operations, but they must not recursively trigger the pre-mutation save guard.
    _WWISE_PROJECT_MUTATION_PROCEDURES: ClassVar[Set[str]] = {
        "ak.wwise.core.object.create",
        "ak.wwise.core.object.delete",
        "ak.wwise.core.object.copy",
        "ak.wwise.core.object.move",
        "ak.wwise.core.object.set",
        "ak.wwise.core.object.setName",
        "ak.wwise.core.object.setNotes",
        "ak.wwise.core.object.setProperty",
        "ak.wwise.core.object.setReference",
        "ak.wwise.core.object.pasteProperties",
        "ak.wwise.core.soundbank.setInclusions",
        "ak.wwise.core.audio.import",
    }
    _WWISE_PRE_MUTATION_SAVE_TRIGGERS: ClassVar[Set[str]] = set(_WWISE_PROJECT_MUTATION_PROCEDURES) | {
        "ak.wwise.core.undo.beginGroup",
    }
    _WWISE_PROJECT_SAVE_PROCEDURE: ClassVar[str] = "ak.wwise.core.project.save"

    # WAAPI operations that require explicit CLI permission when a policy is present.
    # Must be maintained with Wwise versions: add, rename, or remove mutating procedures here.
    _WWISE_WRITE_PROCEDURES: ClassVar[Set[str]] = set(_WWISE_PROJECT_MUTATION_PROCEDURES) | {
        _WWISE_PROJECT_SAVE_PROCEDURE,
        "ak.wwise.ui.desktop.selectObjects",
    }
    _WWISE_PLAYBACK_PREFIXES: ClassVar[tuple[str, ...]] = (
        "ak.soundengine.",
        "ak.wwise.core.transport.",
    )

    def __init__(self, tool_id: str = None, display_name: str = None, description: str = None):
        """
        Initialize the tool.

        Idempotent: if __init__ has already been called on this instance
        (detected via the ``_base_init_done`` sentinel), subsequent calls
        will only update tool_id / display_name / description when new
        non-None values are provided.  This prevents double-initialization
        when the ``@register_tool`` decorator and the subclass both call
        ``BaseTool.__init__``.

        Args:
            tool_id: Unique tool identifier (string, optional when using @register_tool)
            display_name: i18n key for display name (optional when using @register_tool)
            description: i18n key for description (optional when using @register_tool)
        """
        # --- Idempotency guard ---
        if getattr(self, '_base_init_done', False):
            # Already initialized; only merge in non-None identity fields
            if tool_id is not None:
                self.tool_id = tool_id
                self.name_key = tool_id  # keep alias in sync
            if display_name is not None:
                self.display_name = display_name
                self.name_key = display_name
            if description is not None:
                self.description = description
                self.desc_key = description
            return

        # Support both decorator-based and manual initialization
        if tool_id is None:
            # Fast O(1) path: @register_tool caches tool_id as a class attribute.
            registered_id = getattr(type(self), '_registered_tool_id', None)
            if registered_id:
                tool_id = registered_id
            else:
                # Fallback: reverse-scan registry (legacy tools not using decorator)
                from .registry import get_registry
                registry = get_registry()
                for tid, metadata in registry.get_all_metadata().items():
                    if metadata.tool_class == type(self):
                        tool_id = tid
                        display_name = display_name or metadata.display_name
                        description = description or metadata.description
                        break

        self.tool_id = tool_id
        self.display_name = display_name
        self.description = description

        # Backward compatibility aliases
        self.name_key = display_name
        self.desc_key = description
        self._cancelled = False
        self._headless_cancel_checker: Optional[Callable[[], bool]] = None
        self._waapi_helper: Optional[ToolWaapiHelper] = None
        self._logger: Optional[Callable[[str], None]] = None
        self._progress_callback: Optional[Callable[[int, int], None]] = None
        self._pre_mutation_save_done = False
        self._pre_mutation_save_in_progress = False

        # NEW: ToolContext for dependency injection
        self._context: Optional[ToolContext] = None

        # Tool-specific signals for dialog management
        # Initialized in set_context() to ensure main thread affinity
        self._signals: Optional[ToolSignals] = None

        # Pending dialog data (for callback after dialog closes)
        self._pending_callbacks: Dict[str, Dict] = {}

        # Mark base initialization as done (idempotency sentinel)
        self._base_init_done = True

        # Register tool-specific translations
        self._register_tool_translations()

    def _register_tool_translations(self):
        """
        Register tool-specific translations to global i18n system.
        Subclasses can override _TRANSLATIONS to provide their translations.
        """
        if self._TRANSLATIONS:
            try:
                from watt.i18n import register_texts
                register_texts(self._TRANSLATIONS)
            except ImportError:
                pass  # i18n module not available, skip registration

    def set_context(self, context: ToolContext):
        """
        Set the tool context with all required dependencies.

        This is the preferred way to inject dependencies into tools.
        Must be called from the main thread.

        Args:
            context: ToolContext instance containing all dependencies
        """
        self._context = context
        if self._signals is None:
            self._signals = ToolSignals()
            self._signals.set_dialog_handler(self._handle_dialog)

        # _window is intentionally NOT updated here; use self._context.dialog_parent.

    @property
    def context(self) -> ToolContext:
        """Get ToolContext instance"""
        if self._context is None:
            raise RuntimeError(
                "ToolContext accessed before set_context() was called. "
                "Ensure set_context() is called before using the tool."
            )
        return self._context

    def supports(self, capability: Any) -> bool:
        """当前连接版本是否支持某能力（委托 ToolContext）。

        未注入上下文时保守返回 False；工具可用它替代散落的
        ``wwise_version in {...}`` 硬编码版本判断。
        """
        if self._context is None:
            return False
        return bool(self._context.supports(capability))

    @property
    def auto_fix(self) -> bool:
        """Whether the current run should apply fixes without confirmation."""
        return bool(self._context and self._context.auto_fix)

    @property
    def debug_mode(self) -> bool:
        """Whether verbose tool diagnostics are enabled."""
        return bool(self._context and self._context.debug_mode)

    @property
    def signals(self):
        """Get ToolSignals instance

        NOTE: signals must be accessed only after set_context() is called.
        Raises RuntimeError if accessed before initialization.
        """
        if self._signals is None:
            raise RuntimeError(
                "ToolSignals accessed before set_context() was called. "
                "Ensure set_context() is called in the main thread before "
                "using the tool."
            )
        return self._signals

    def _handle_dialog(self, dialog_type: str, data: Dict):
        """
        Handle dialog display requests (headless fallback path).

        Entry methods (show_*_dialog) resolve headless interactions via the
        dialog_manager/artifact_manager before emitting; this handler covers
        the remaining fallback cases. The Qt Widgets dialog implementations
        were retired together with the Widgets shell.

        Args:
            dialog_type: Type of dialog ('confirm', 'csv_export', ...)
            data: Dialog data
        """
        if self._context and self._context.headless:
            if dialog_type == 'confirm':
                on_result = data.get('on_result')
                if on_result:
                    choice = 'cancel'
                    dialog_manager = self._context.dialog_manager
                    if dialog_manager and getattr(dialog_manager, 'apply_fix', False):
                        buttons = data.get('buttons') or []
                        for button in buttons:
                            key = button.get('key')
                            if key and key not in {'cancel', 'spacer'} and button.get('primary'):
                                choice = key
                                break
                        if choice == 'cancel':
                            for button in buttons:
                                key = button.get('key')
                                if key and key not in {'cancel', 'spacer'}:
                                    choice = key
                                    break
                    on_result(choice)
                return
            if dialog_type == 'csv_export':
                self._show_csv_export_dialog_impl(data)
                return
            # All other dialog types are fully handled by their entry
            # methods in headless mode and never reach here.
            return

    def show_confirm_dialog(
        self,
        title: str,
        content: str,
        items: List[Any] = None,
        item_formatter: Callable[[Any], str] = None,
        max_display: int = 10,
        buttons: List[Dict] = None,
        on_result: Callable[[str], None] = None,
        page: Any = None,
        *,
        paged_report: bool = False,
    ):
        """
        Show a confirmation dialog with custom buttons.

        Args:
            title: Dialog title
            content: Dialog content message
            items: Optional list of items to display
            item_formatter: Function to format each item for display
            max_display: Maximum number of items to display (default 10)
            buttons: List of button configs [{'key': 'fix', 'text': 'Fix', 'primary': True}, ...]
                     Default: [{'key': 'confirm', 'text': 'Confirm', 'primary': True},
                               {'key': 'cancel', 'text': 'Cancel', 'primary': False}]
            on_result: Callback with button key when dialog closes
            page: Page reference for context
            paged_report: Show the complete read-only list in the WebView. Export still includes all rows.
        """
        data_key = str(uuid.uuid4())

        # Build item list string
        item_list_str = ""
        if items and item_formatter:
            display_items = items[:max_display]
            item_list_str = "\n".join(f"  • {item_formatter(item)}" for item in display_items)
            if len(items) > max_display:
                item_list_str += f"\n  ... {self.t('and_more', len(items) - max_display)}"

        # Default buttons
        if buttons is None:
            buttons = [
                {'key': 'confirm', 'text': self.t('btn_confirm'), 'primary': True},
                {'key': 'cancel', 'text': self.t('btn_cancel'), 'primary': False}
            ]

        data = {
            'title': title,
            'content': content,
            'item_list_str': item_list_str,
            'buttons': buttons,
            'on_result': on_result,
            'page': page,
            'tool': self
        }

        if self._context and self._context.headless and self._context.dialog_manager:
            manager = self._context.dialog_manager
            if getattr(manager, "interactive", False) and hasattr(manager, "show_confirm_dialog"):
                choice = manager.show_confirm_dialog(
                    title=title,
                    content=content,
                    items=items,
                    item_formatter=item_formatter,
                    max_display=max_display,
                    buttons=buttons,
                    page=page,
                    **({"paged_report": True} if paged_report else {}),
                )
                if on_result:
                    on_result(choice)
                return

        self.signals.store_data(data_key, data)
        self.signals.show_dialog_signal.emit('confirm', data_key)

    def show_fix_or_export_dialog(
        self,
        title: str,
        content: str,
        items: List[Any] = None,
        item_formatter: Callable[[Any], str] = None,
        max_display: int = 10,
        on_fix: Callable = None,
        on_export: Callable = None,
        page: Any = None,
        fix_button_text: str = None,
        selectable: bool = False,
        item_id: Callable[[Any], str] = None,
        item_disabled: Callable[[Any], bool] = None,
    ):
        """
        Show a dialog with Fix, Export, and Cancel buttons.

        Args:
            title: Dialog title
            content: Dialog content message
            items: Optional list of items to display
            item_formatter: Function to format each item for display
            max_display: Maximum number of items to display
            on_fix: Callback when Fix is clicked. With ``selectable=True`` it
                receives the checked row ids: ``on_fix(selected_ids)``.
            on_export: Callback when Export is clicked
            page: Page reference for context
            fix_button_text: Custom text for fix button (default: 'btn_fix' translation)
            selectable: Render a checkbox per row (headless WebView dialogs only)
            item_id: Maps an item to its stable row id when selectable
            item_disabled: Marks rows that cannot be checked (e.g. not fixable)
        """
        # Use custom fix button text or default
        fix_text = fix_button_text if fix_button_text else self.t('btn_fix')

        buttons = [
            {'key': 'export', 'text': self.t('btn_export_only'), 'primary': False, 'width': 120},
            {'key': 'spacer'},
            {'key': 'fix', 'text': fix_text, 'primary': True, 'width': 80},
            {'key': 'cancel', 'text': self.t('btn_cancel'), 'primary': False, 'width': 80}
        ]

        def on_result(key: str, selected_ids=None):
            if key == 'fix' and on_fix:
                if selected_ids is not None:
                    self._execute_fix_task(lambda: on_fix(selected_ids), page)
                else:
                    self._execute_fix_task(on_fix, page)
            elif key == 'export' and on_export:
                if selected_ids is not None:
                    on_export(selected_ids)
                else:
                    on_export()

        if self._context and self._context.headless and self._context.dialog_manager:
            dialog_kwargs = dict(
                title=title,
                content=content,
                items=items,
                item_formatter=item_formatter,
                max_display=max_display,
                fix_button_text=fix_button_text,
                page=page,
            )
            if selectable:
                dialog_kwargs["selectable"] = True
                dialog_kwargs["item_id"] = item_id
                dialog_kwargs["item_disabled"] = item_disabled
            choice = self._context.dialog_manager.show_fix_or_export_dialog(**dialog_kwargs)
            if isinstance(choice, dict):
                on_result(str(choice.get("choice") or "cancel"), choice.get("selected_ids"))
            else:
                on_result(str(choice))
            return

        self.show_confirm_dialog(
            title=title,
            content=content,
            items=items,
            item_formatter=item_formatter,
            max_display=max_display,
            buttons=buttons,
            on_result=on_result,
            page=page
        )

    def confirmed_gui_action(self, context, action: str):
        """Capture this invocation's policy before a panel callback can outlive it."""
        policy = getattr(context, "permission_policy", None)
        if isinstance(policy, PanelPolicy):
            return policy.confirm(self.tool_id, action)
        return nullcontext()

    def _execute_fix_task(self, fix_callback: Callable, page):
        """Execute fix operation.

        Headless mode runs the fix inline (the caller already executes on a
        worker thread). The legacy TaskCoordinator path was retired with the
        Widgets shell.

        Args:
            fix_callback: The fix function to execute
            page: Page context

        Raises:
            RuntimeError: If invoked outside a headless context
        """
        if self._context and self._context.headless:
            policy = self._context.permission_policy
            # A panel callback checks its own intent after validating the user's choice.
            if policy and not isinstance(policy, PanelPolicy):
                policy.require_write("This fix operation mutates the Wwise project.")
            fix_callback()
            return

        raise RuntimeError(
            "Fix operations require a headless execution context "
            "(the Widgets TaskCoordinator was retired)."
        )

    def show_result_dialog(
        self,
        title: str,
        content: str,
        on_close: Callable = None,
        page: Any = None
    ):
        """
        Show a simple result dialog with a single OK button.

        Headless mode: invokes on_close immediately (no UI).

        Args:
            title: Dialog title
            content: Dialog content message
            on_close: Callback invoked when dialog is closed
            page: Page reference for context
        """
        if self._context and self._context.headless:
            manager = self._context.dialog_manager
            if manager is not None and getattr(manager, "interactive", False):
                if hasattr(manager, "show_simple_result_dialog"):
                    manager.show_simple_result_dialog(title=title, content=content, page=page)
            if on_close:
                on_close()
            return

        data_key = str(uuid.uuid4())
        data = {
            'title': title,
            'content': content,
            'on_close': on_close,
            'page': page,
            'tool': self
        }
        self.signals.store_data(data_key, data)
        self.signals.show_dialog_signal.emit('result', data_key)

    def show_yes_no_dialog(
        self,
        title: str,
        content: str,
        on_result: Callable[[bool], None] = None,
        page: Any = None
    ):
        """
        Show a Yes/No confirmation dialog.

        Headless mode: returns False by default (non-interactive), or True
        when permission policy auto-approves.

        Args:
            title: Dialog title
            content: Dialog content message
            on_result: Callback with bool (True=Yes, False=No)
            page: Page reference for context
        """
        if self._context and self._context.headless:
            manager = self._context.dialog_manager
            accepted = False
            if (
                manager is not None
                and getattr(manager, "interactive", False)
                and hasattr(manager, "show_yes_no_dialog")
            ):
                accepted = bool(manager.show_yes_no_dialog(title=title, content=content, page=page))
            if on_result:
                on_result(accepted)
            return

        data_key = str(uuid.uuid4())
        data = {
            'title': title,
            'content': content,
            'on_result': on_result,
            'page': page,
            'tool': self
        }
        self.signals.store_data(data_key, data)
        self.signals.show_dialog_signal.emit('yes_no', data_key)

    def show_detail_dialog(
        self,
        title: str,
        headers: List[str],
        rows: List[List[str]],
        on_close: Callable = None,
        page: Any = None
    ):
        """
        Show a detail dialog with a table and a Close button.

        Uses the shared dialog abstraction so interactive surfaces can render
        a theme-aware table without tool-specific dialog code.

        Headless mode: writes the table as a CSV artifact, then invokes
        on_close.

        Args:
            title: Dialog title
            headers: Table column headers
            rows: List of row lists (each row is a list of cell strings)
            on_close: Callback invoked when dialog is closed
            page: Page reference for context
        """
        if self._context and self._context.headless:
            artifact_manager = self._context.artifact_manager
            if artifact_manager is not None:
                artifact_manager.write_csv(
                    filename_base=title or "Detail",
                    headers=headers,
                    items=rows,
                    row_func=lambda r: r,
                    title=title,
                    tool_id=self.tool_id,
                )
            if on_close:
                on_close()
            return

        data_key = str(uuid.uuid4())
        data = {
            'title': title,
            'headers': headers,
            'rows': rows,
            'on_close': on_close,
            'page': page,
            'tool': self
        }
        self.signals.store_data(data_key, data)
        self.signals.show_dialog_signal.emit('detail', data_key)

    def show_csv_export_dialog(
        self,
        title: str,
        default_filename: str,
        headers: List[str],
        items: List[Any],
        row_func: Callable[[Any], List[str]],
        on_saved: Callable[[str], None] = None,
        on_cancelled: Callable = None,
        page: Any = None
    ):
        """
        Show a file save dialog for CSV export.

        Args:
            title: Dialog title
            default_filename: Default filename (without extension)
            headers: CSV column headers
            items: Items to export
            row_func: Function to convert item to row list
            on_saved: Callback with filepath when saved
            on_cancelled: Callback when cancelled
            page: Page reference for context
        """
        if self._context and self._context.headless:
            manager = self._context.dialog_manager
            if (
                manager is not None
                and getattr(manager, "interactive", False)
                and hasattr(manager, "show_csv_export_dialog")
            ):
                manager.show_csv_export_dialog(
                    title=title,
                    default_filename=default_filename,
                    headers=headers,
                    items=items,
                    row_func=row_func,
                    on_saved=on_saved,
                    on_cancelled=on_cancelled,
                    page=page,
                )
                return
            artifact_manager = self._context.artifact_manager
            if artifact_manager is None:
                if on_cancelled:
                    on_cancelled()
                return
            artifact = artifact_manager.write_csv(
                filename_base=default_filename,
                headers=headers,
                items=items,
                row_func=row_func,
                title=title,
                tool_id=self.tool_id,
            )
            if on_saved:
                on_saved(artifact['path'])
            return

        data_key = str(uuid.uuid4())
        data = {
            'title': title,
            'default_filename': default_filename,
            'headers': headers,
            'items': items,
            'row_func': row_func,
            'on_saved': on_saved,
            'on_cancelled': on_cancelled,
            'page': page,
            'tool': self
        }

        self.signals.store_data(data_key, data)
        self.signals.show_dialog_signal.emit('csv_export', data_key)

    def _show_csv_export_dialog_impl(self, data: Dict):
        """Headless CSV export: write via artifact_manager instead of a file dialog."""
        title = data['title']
        default_filename = data['default_filename']
        headers = data['headers']
        items = data['items']
        row_func = data['row_func']
        on_saved = data.get('on_saved')
        on_cancelled = data.get('on_cancelled')

        artifact_manager = self._context.artifact_manager if self._context else None
        if artifact_manager is None:
            if on_cancelled:
                on_cancelled()
            return
        artifact = artifact_manager.write_csv(
            filename_base=default_filename,
            headers=headers,
            items=items,
            row_func=row_func,
            title=title,
            tool_id=self.tool_id,
        )
        if on_saved:
            on_saved(artifact['path'])

    def show_xlsx_export_dialog(
        self,
        title: str,
        default_filename: str,
        headers: List[str],
        items: List[Any],
        row_func: Callable[[Any], List[str]],
        on_saved: Callable[[str], None] = None,
        on_cancelled: Callable = None,
        page: Any = None
    ):
        """
        Show a file save dialog for XLSX export.

        Web: dialog_manager.show_save_file_dialog + write_xlsx_file.
        Headless CLI: ArtifactManager.write_xlsx.
        """
        filename = default_filename or "Report"
        if not str(filename).lower().endswith(".xlsx"):
            filename = f"{filename}.xlsx"

        if self._context and self._context.headless:
            manager = self._context.dialog_manager
            if manager is not None and getattr(manager, "interactive", False):
                picker = getattr(manager, "show_save_file_dialog", None)
                if callable(picker):
                    path = picker(title, filename, "Excel Files (*.xlsx)")
                    if not path:
                        if on_cancelled:
                            on_cancelled()
                        return
                    try:
                        write_xlsx_file(path, headers, items, row_func)
                    except Exception:
                        if on_cancelled:
                            on_cancelled()
                        return
                    if on_saved:
                        on_saved(str(path))
                    return
                if hasattr(manager, "show_xlsx_export_dialog"):
                    manager.show_xlsx_export_dialog(
                        title=title,
                        default_filename=default_filename,
                        headers=headers,
                        items=items,
                        row_func=row_func,
                        on_saved=on_saved,
                        on_cancelled=on_cancelled,
                        page=page,
                    )
                    return
            artifact_manager = self._context.artifact_manager
            if artifact_manager is None:
                if on_cancelled:
                    on_cancelled()
                return
            artifact = artifact_manager.write_xlsx(
                filename_base=default_filename,
                headers=headers,
                items=items,
                row_func=row_func,
                title=title,
                tool_id=self.tool_id,
            )
            if on_saved:
                on_saved(artifact['path'])
            return

        manager = self._context.dialog_manager if self._context else None
        picker = getattr(manager, "show_save_file_dialog", None) if manager is not None else None
        if callable(picker):
            path = picker(title, filename, "Excel Files (*.xlsx)")
            if not path:
                if on_cancelled:
                    on_cancelled()
                return
            try:
                write_xlsx_file(path, headers, items, row_func)
            except Exception:
                if on_cancelled:
                    on_cancelled()
                return
            if on_saved:
                on_saved(str(path))
            return
        if on_cancelled:
            on_cancelled()

    def show_table_export_dialog(
        self,
        title: str,
        default_filename: str,
        headers: List[str],
        items: List[Any],
        row_func: Callable[[Any], List[str]],
        on_saved: Callable[[str], None] = None,
        on_cancelled: Callable = None,
        page: Any = None,
        format: str = "csv",
    ):
        """Dispatch table export to CSV or XLSX public entry points."""
        if str(format or "csv").lower() == "xlsx":
            self.show_xlsx_export_dialog(
                title=title,
                default_filename=default_filename,
                headers=headers,
                items=items,
                row_func=row_func,
                on_saved=on_saved,
                on_cancelled=on_cancelled,
                page=page,
            )
            return
        self.show_csv_export_dialog(
            title=title,
            default_filename=default_filename,
            headers=headers,
            items=items,
            row_func=row_func,
            on_saved=on_saved,
            on_cancelled=on_cancelled,
            page=page,
        )

    def show_save_file_dialog(
        self,
        title: str = "",
        filename: str = "file",
        file_types: str = "All files (*.*)",
    ) -> str:
        """Ask for a save path; headless CLI writes via the artifact directory."""
        import re
        from pathlib import Path

        manager = self._context.dialog_manager if self._context else None
        picker = getattr(manager, "show_save_file_dialog", None) if manager is not None else None
        if callable(picker):
            return picker(title, filename, file_types) or ""

        artifact_manager = self._context.artifact_manager if self._context else None
        if artifact_manager is None:
            return ""
        raw = Path(str(filename or "file"))
        suffix = raw.suffix
        if not suffix:
            match = re.search(r"\*\.(\w+)", file_types or "")
            suffix = f".{match.group(1)}" if match else ""
        base = raw.stem or "file"
        return str(artifact_manager.make_path(base, suffix))

    def set_waapi_helper(self, waapi_helper: ToolWaapiHelper):
        """Set the WAAPI helper for API calls"""
        self._waapi_helper = waapi_helper

    def set_logger(self, logger: Callable[[str], None]):
        """Set the logging callback"""
        self._logger = logger

    def set_progress_callback(self, callback: Callable[[int, int, object], None]):
        """Set the progress callback (current, total, page)"""
        self._progress_callback = callback

    def log(self, message: str, page=None):
        """Log a message"""
        if self._logger:
            self._logger(message, page)

    def _debug_log(self, message: str, page=None):
        """Log a message only when debug mode is enabled.

        Centralised so every tool uses the same gate (self.debug_mode)
        instead of ad-hoc ``if self._context and self._context.debug_mode``
        checks scattered across tool implementations.
        """
        if self.debug_mode:
            self.log(message, page)

    def update_progress(self, current: int, total: int, page=None):
        """Update progress"""
        if self._progress_callback:
            self._progress_callback(current, total, page)

    def t(self, key: str, *args) -> str:
        """
        Get translated text using injected translator function.

        Falls back to key if translator is not available.

        Uses self._context.translator; falls back to key if context not set.
        """
        if self._context and self._context.translator:
            return self._context.translator(key, *args)
        return key

    def cancel(self):
        """Cancel the current operation"""
        self._cancelled = True

    def is_cancelled(self) -> bool:
        """Check if operation was cancelled."""
        if self._cancelled:
            return True
        if self._headless_cancel_checker:
            try:
                return bool(self._headless_cancel_checker())
            except Exception:
                return False
        return False

    @property
    def icon(self):
        """
        Get the icon definition for this tool.

        Returns icon from:
        1. Instance _icon attribute (if set)
        2. Class _ICON attribute
        3. Registry metadata IconDefinition (for decorator-registered tools)

        Returns:
            IconDefinition / str / None. The WebView UI resolves icon files
            itself; no QIcon objects are produced here anymore.
        """
        # Check instance attribute
        if hasattr(self, '_icon') and self._icon is not None:
            return self._icon

        # Check class attribute
        if self._ICON is not None:
            return self._ICON

        # Try to get from registry (new IconDefinition system)
        try:
            from .registry import get_registry
            registry = get_registry()
            metadata = registry.get_metadata(self.tool_id)
            if metadata and metadata.icon:
                return metadata.icon
        except (ImportError, AttributeError, KeyError, RuntimeError):
            logging.getLogger(__name__).debug("Plugin icon unavailable", exc_info=True)

        return None

    def reset(self):
        """Reset tool state for a new execution.

        Clears all per-run state to prevent cross-execution leakage
        when the same tool instance is reused (singleton cache pattern).
        Subclasses that add custom run-time state MUST call ``super().reset()``
        and clear their own fields.
        """
        self._cancelled = False
        self._headless_cancel_checker = None
        self._pending_callbacks.clear()
        self._pre_mutation_save_done = False
        self._pre_mutation_save_in_progress = False

    def show_info_bar(self, bar_type: str, title: str, content: str, duration: int = 5000):
        """
        Show InfoBar notification through signal.

        Uses the injected info_bar_emitter from context.

        Uses self._context.info_bar_emitter; silently no-ops if context not set.
        """
        if self._context and self._context.info_bar_emitter:
            self._context.info_bar_emitter.emit(bar_type, title, content)

    def call_waapi(
        self, procedure: str, args: dict = None, options: dict = None, delay: float = 0.0, timeout: float = None
    ):
        """
        Helper method to call WAAPI with error handling

        Args:
            procedure: WAAPI procedure name
            args: Procedure arguments
            options: Procedure options
            delay: Optional delay before call
            timeout: Optional per-call timeout in seconds (HTTP WAAPI only)

        Returns:
            WAAPI response
        """
        if not self._waapi_helper:
            raise RuntimeError("WAAPI helper not set")
        self._require_cli_permission_for_waapi(procedure, args)
        self._ensure_project_saved_before_mutation(procedure)
        result = self._waapi_helper.call(procedure, args, options, delay, timeout=timeout)
        # WAMP returns {} for a successful void RPC, and None for a rejected call.
        if result is None and procedure in self._WWISE_WRITE_PROCEDURES:
            raise RuntimeError(f"{procedure} returned no WAAPI response")
        return result

    def safe_call_waapi(
        self, procedure: str, args: dict = None, options: dict = None, delay: float = 0.0, timeout: float = None
    ):
        """
        Helper method to call WAAPI without raising exceptions

        Args:
            procedure: WAAPI procedure name
            args: Procedure arguments
            options: Procedure options
            delay: Optional delay before call
            timeout: Optional per-call timeout in seconds (HTTP WAAPI only)

        Returns:
            WAAPI response or None on error
        """
        if not self._waapi_helper:
            return None
        self._require_cli_permission_for_waapi(procedure, args)
        self._ensure_project_saved_before_mutation(procedure)
        return self._waapi_helper.safe_call(procedure, args, options, delay, timeout=timeout)

    _live_approval = None

    def verify_live_plan(self, evidence, *, files=()):
        """Check recomputed candidates before any interactive write."""
        if self._live_approval is not None:
            self._live_approval.check(evidence, files)

    def _ensure_project_saved_before_mutation(self, procedure: str) -> None:
        """Save the Wwise project once before the first operation that mutates project data."""
        if (self._live_approval is not None and not self._live_approval.verified
                and procedure in self._WWISE_PRE_MUTATION_SAVE_TRIGGERS):
            from .live_approval import StalePreview
            raise StalePreview()
        if self._pre_mutation_save_done or self._pre_mutation_save_in_progress:
            return
        if procedure not in self._WWISE_PRE_MUTATION_SAVE_TRIGGERS:
            return
        if not self._waapi_helper:
            raise RuntimeError("WAAPI helper not set")

        self._pre_mutation_save_in_progress = True
        try:
            if self._logger:
                self._logger(self.t('pre_mutation_save_start'))
            result = self._waapi_helper.call(self._WWISE_PROJECT_SAVE_PROCEDURE, {}, {}, raise_on_locked=True)
            if result is None:
                raise RuntimeError(f"{self._WWISE_PROJECT_SAVE_PROCEDURE} returned no WAAPI response")
            self._pre_mutation_save_done = True
            if self._logger:
                self._logger(self.t('pre_mutation_save_done'))
        except Exception as e:
            if self._logger:
                self._logger(f"{self.t('pre_mutation_save_failed')}: {e}")
            raise RuntimeError(self.t('pre_mutation_save_failed')) from e
        finally:
            self._pre_mutation_save_in_progress = False

    def _require_cli_permission_for_waapi(self, procedure: str, args=None) -> None:
        """Protect CLI calls and scoped panel actions independently of headless mode."""
        policy = getattr(self._context, "permission_policy", None)
        if not policy or (self._context.execution_mode != "cli" and not isinstance(policy, PanelPolicy)):
            return
        from .client_guard import enforce_waapi_permission
        enforce_waapi_permission(policy, procedure, args)

    def begin_undo_group(self, display_name: str = "WATT Tool Operation"):
        """Begin an undo group"""
        if self._waapi_helper:
            self._require_cli_permission_for_waapi("ak.wwise.core.undo.beginGroup")
            self._ensure_project_saved_before_mutation("ak.wwise.core.undo.beginGroup")
            undo_helper = ToolUndoHelper(self._waapi_helper)
            undo_helper.begin_group(display_name)
            return undo_helper
        return None

    def get_selected_objects(self) -> List[Dict]:
        """
        Get currently selected objects in Wwise

        Returns:
            List of selected objects with id, name, type, path
        """
        if self._context and self._context.headless and self._context.target_resolver:
            target = getattr(self, "_current_cli_target", None)
            return self._context.target_resolver.resolve(target)

        result = self.safe_call_waapi(
            "ak.wwise.ui.getSelectedObjects",
            {"options": {"return": ["id", "name", "type", "path"]}}
        )
        return result.get('objects', []) if result else []

    @abstractmethod
    def execute(self, page: Any) -> Optional[ToolResult]:
        """
        Execute the tool operation.

        Args:
            page: Current page widget

        Returns:
            ToolResult object or None
        """
        pass

    def run_from_gui(self, page: Any) -> Optional[ToolResult]:
        """Compatibility entry for execute(page) on tools with a native run()."""
        params = self.build_params_from_gui(page)
        context = ToolExecutionContext.for_gui(
            self._context, page, params, log=lambda message: self.log(message, page),
            is_cancelled=self.is_cancelled,
        )
        return self.run(params, context)

    def run(self, params: Dict[str, Any], context: ToolExecutionContext) -> Optional[ToolResult]:
        """
        Execute the tool using the modern headless-compatible protocol.

        Subclasses can override this method to avoid interactive UI dependencies.
        The default adapter preserves backward compatibility by applying a
        parameter snapshot, then delegating to the legacy execute(page) method.
        """
        tool_params = self._extract_tool_params(params)
        self._current_cli_tool_params = tool_params
        if tool_params:
            self.apply_params_snapshot(tool_params)
        self._current_cli_target = params.get("target") if isinstance(params, dict) else None
        tool_ctx = getattr(context, "tool_context", None) if context is not None else None
        if tool_ctx is None:
            tool_ctx = self._context
        if (
            tool_ctx is not None
            and getattr(tool_ctx, "execution_mode", None) == "cli"
            and context is not None
            and getattr(context, "permission_policy", None)
        ):
            behavior = params.get("behavior", {}) if isinstance(params, dict) else {}
            if isinstance(behavior, dict) and behavior.get("apply_fix"):
                context.permission_policy.require_write(
                    "This CLI run requested apply_fix and may mutate the Wwise project."
                )
        page = context.page if context else None
        return self.execute(page)

    def _extract_tool_params(self, params: Dict[str, Any] | None) -> Dict[str, Any]:
        """Return tool-specific params excluding runtime-reserved CLI fields."""
        if not isinstance(params, dict):
            return {}
        if isinstance(params.get("tool_params"), dict):
            return dict(params["tool_params"])
        reserved = {"target", "output", "behavior", "timeout_sec"}
        return {key: value for key, value in params.items() if key not in reserved}

    def create_param_widget(self, parent: Any = None) -> Any:
        """
        Legacy plugin compatibility hook; new WebView tools use ui/index.html.
        The current runtime does not create desktop parameter widgets.

        Returns:
            None
        """
        return None

    def has_custom_button_row(self) -> bool:
        """
        Check if the tool has its own custom button row (Help, Execute, etc.).

        If True, the main window will hide the default button row and let the tool
        manage these buttons in its param widget.

        Override this method in subclass to return True if the tool provides
        its own buttons in a custom tool panel.

        Returns:
            True if tool has custom button row, False otherwise (default)
        """
        return False

    def has_custom_output(self) -> bool:
        """
        Check if the tool has its own output/log area in its param widget.

        If True, the main window will hide the shared log container.
        If False (default), the tool uses the shared log area for output.

        Note: This is different from has_custom_button_row():
        - has_custom_button_row() controls button visibility
        - has_custom_output() controls log area visibility

        A tool can have custom buttons but still use the shared log area
        (like file_drop_detect).

        Override this method in subclass to return True if the tool provides
        its own output area in a custom tool panel.

        Returns:
            True if tool has custom output area, False otherwise (default)
        """
        return False

    def show_auto_fix(self) -> bool:
        """
        Check if the tool should show the auto-fix checkbox.

        Override ``_auto_fix_excluded = True`` in a subclass to opt out, or
        override this method entirely for custom behaviour.

        Returns:
            True if auto-fix should be shown (default), False otherwise
        """
        return not type(self)._auto_fix_excluded

    def requires_wwise(self) -> bool:
        """Whether execute() must have a WAAPI connection (abort if connect fails)."""
        return bool(type(self)._requires_wwise)

    def prefers_wwise(self) -> bool:
        """Whether execute() should try WAAPI even when a live session is optional."""
        return bool(type(self)._prefers_wwise)

    def get_auto_fix_text(self) -> str:
        """
        Get the shared auto-fix checkbox text.

        Override ``_auto_fix_text_key`` in subclasses that need tool-specific
        wording while keeping the shared checkbox behavior.
        """
        return self.t(type(self)._auto_fix_text_key)

    def requires_stop_button(self) -> bool:
        """
        Check if the tool requires a stop button during execution.

        Some tools are synchronous operations that complete quickly and
        cannot be cancelled. Override this method to return False for
        such tools.

        Returns:
            True if stop button should be shown, False otherwise (default: True)
        """
        return True

    def get_execute_button_text(self) -> str:
        """
        Get the text for the execute button.
        Override this method to customize button text per tool.

        Returns:
            Button text (default: 'execute' translation)
        """
        return self.t('execute')

    def hide_default_execute_button(self) -> bool:
        """
        Check if the shared execute button should be hidden for this tool.

        This is useful for tools that expose their own explicit action buttons
        but still want to keep the shared help/log/stop controls visible.

        Returns:
            True if the shared execute button should be hidden, False otherwise.
        """
        return False

    def supports_cli(self) -> bool:
        """
        Whether this tool can run through the CLI/Agent protocol.

        This is intentionally independent from ``supports_scheduled()``.
        Scheduler support is not a reliable indicator for Agent execution,
        because CLI calls are explicit, parameter-driven, and can use their own
        headless context and permission policy.

        CLI support is explicit opt-in. Legacy GUI tools must not be exposed as
        Agent-ready merely because the base adapter can delegate to execute().
        Declaring ``_cli_supported = True`` without overriding ``run()`` is
        treated as unsupported (native ``run()`` is required).
        """
        if not type(self)._cli_supported:
            return False
        if type(self).run is BaseTool.run:
            return False
        return True

    def _resolved_cli_unsupported_reason(self) -> str:
        """Reason shown when ``supports_cli()`` is False."""
        if type(self)._cli_supported and type(self).run is BaseTool.run:
            return type(self)._cli_native_run_required_reason
        return type(self)._cli_unsupported_reason

    def get_cli_capabilities(self) -> dict:
        """Return CLI/Agent capability metadata for this tool."""
        cli_supported = self.supports_cli()
        cli_mode = type(self)._cli_mode if cli_supported else "unsupported"
        unsupported_reason = "" if cli_supported else self._resolved_cli_unsupported_reason()
        capabilities = {
            "cli_supported": cli_supported,
            "cli_mode": cli_mode,
            "contract_version": type(self)._cli_contract_version,
            "migration_status": type(self)._cli_migration_status,
            "requires_wwise": self.requires_wwise(),
            "prefers_wwise": self.prefers_wwise(),
            "read_only": bool(type(self)._cli_read_only),
            "mutates_project": bool(type(self)._cli_mutates_project),
            "supports_targets": list(type(self)._cli_supports_targets),
            "can_export": bool(type(self)._cli_can_export),
            "can_fix": bool(type(self)._cli_can_fix),
            "unsupported_reason": unsupported_reason,
        }
        if type(self)._cli_supported_backends:
            capabilities["supported_backends"] = list(type(self)._cli_supported_backends)
            capabilities["wwu_can_fix"] = type(self)._cli_wwu_can_fix
        if cli_supported:
            capabilities["usage_example"] = self.get_cli_usage_example()
            capabilities["write_recipe"] = self.get_cli_write_recipe()
        else:
            capabilities["usage_example"] = {}
            capabilities["write_recipe"] = unsupported_reason
        return capabilities

    def get_cli_write_recipe(self) -> str:
        """One-line instruction for humans/agents about mutation."""
        if not self.supports_cli():
            return self._resolved_cli_unsupported_reason()
        if "wwu" in type(self)._cli_supported_backends:
            if not type(self)._cli_wwu_can_fix:
                online = "WAAPI: add --apply for the connected tool's fixes. " if type(self)._cli_can_fix else ""
                return (online + "WWU: scan the saved project using tool_params.project_file and explicit target.ids. "
                        "This backend is read-only.")
            return (
                "WAAPI: add --apply to write to the connected editor. WWU: preview a saved project with "
                "tool_params.project_file and explicit target.ids. Review plan.changes and plan.coverage, "
                "then close Wwise and repeat the same request with behavior.plan_id and --apply. "
                "To recover an interrupted WWU transaction, use behavior.recover=true, project_file and --apply."
            )
        if type(self)._cli_can_fix or type(self)._cli_mutates_project:
            return (
                "Default is dry-run. Add --apply to make real changes "
                "(Wwise and/or files). VCS still needs --allow-vcs; playback needs --allow-playback."
            )
        return "This tool is read-only. --apply is not required."

    def get_cli_usage_example(self) -> dict:
        """Return a minimal params object that matches this tool's schema."""
        example: dict = {}
        targets = list(type(self)._cli_supports_targets)
        if targets:
            mode = str(targets[0])
            target: dict = {"mode": mode}
            if mode == "ids":
                target["ids"] = ["{00000000-0000-0000-0000-000000000001}"]
            elif mode == "paths":
                target["paths"] = ["\\Actor-Mixer Hierarchy"]
            elif mode == "waql":
                target["query"] = "$ from type Sound"
            example["target"] = target
        schema = self.get_param_schema() or {}
        tool_spec = (schema.get("properties") or {}).get("tool_params") or {}
        if isinstance(tool_spec, dict):
            properties = tool_spec.get("properties") or {}
            required = [str(item) for item in (tool_spec.get("required") or [])]
            tool_params = self._example_from_schema_properties(properties, required)
            if tool_params:
                example["tool_params"] = tool_params
        if type(self)._cli_can_fix:
            example.setdefault("behavior", {})
            example["behavior"]["apply_fix"] = False
        return example

    @staticmethod
    def _example_from_schema_properties(properties: dict, required: list[str]) -> dict:
        example: dict = {}
        if not isinstance(properties, dict):
            return example
        required_set = set(required)
        for name, spec in properties.items():
            if not isinstance(spec, dict):
                continue
            if "default" in spec:
                example[name] = spec["default"]
            elif name in required_set:
                example[name] = BaseTool._schema_placeholder(spec)
        return example

    @staticmethod
    def _schema_placeholder(spec: dict):
        enum = spec.get("enum")
        if isinstance(enum, list) and enum:
            return enum[0]
        kind = spec.get("type")
        if kind == "boolean":
            return False
        if kind in {"number", "integer"}:
            return spec.get("minimum", 0)
        if kind == "array":
            return []
        if kind == "object":
            return {}
        return ""

    def get_param_schema(self) -> dict:
        """Return a JSON-schema-like description of CLI parameters."""
        schema = {
            "type": "object",
            "properties": {
                "target": {
                    "type": "object",
                    "description": (
                        "Object selection scope for CLI/headless execution. "
                        "For several objects, pass target.ids or target.paths in one tools run. "
                        "Do not start one WATT process per object."
                    ),
                    "properties": {
                        "mode": {"type": "string", "enum": ["selection", "project", "ids", "paths", "waql"]},
                        "ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Object GUIDs. Batch in one run, not N processes.",
                        },
                        "paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Wwise object paths. Batch in one run, not N processes.",
                        },
                        "query": {"type": "string"},
                        "root": {"type": "string"},
                    },
                },
                "output": {
                    "type": "object",
                    "description": "Output and artifact options.",
                    "properties": {
                        "details": {
                            "type": "string",
                            "enum": ["auto", "artifact", "inline"],
                            "description": "Use artifact for complete JSONL details with a compact summary.",
                        },
                    },
                },
                "review": {
                    "type": "object",
                    "description": (
                        "Optional integrity check for a reviewed preview. Still requires the plan ID and --apply."
                    ),
                    "properties": {"path": {"type": "string"}, "sha256": {"type": "string"}},
                    "additionalProperties": False,
                    "required": ["path", "sha256"],
                },
                "behavior": {
                    "type": "object",
                    "description": (
                        "Execution behavior. Default is dry-run. "
                        "CLI --apply sets apply_fix=true and authorizes writes."
                    ),
                    "properties": {
                        "apply_fix": {
                            "type": "boolean",
                            "default": False,
                            "description": (
                                "When true (or when --apply is passed), perform mutations instead of reporting."
                            ),
                        },
                        "dry_run": {
                            "type": "boolean",
                            "default": True,
                            "description": "When true, do not mutate. --apply sets this to false.",
                        },
                    },
                },
                "timeout_sec": {
                    "type": "number",
                    "description": "Optional tool-level timeout in seconds.",
                },
            },
            "additionalProperties": True,
        }
        from .live_approval import LIVE_PLAN_TOOLS
        if getattr(self, "tool_id", None) in LIVE_PLAN_TOOLS:
            schema["properties"]["behavior"]["properties"]["live_plan_id"] = {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
                "description": (
                    "WAAPI apply only. Pass plan.live_plan_id from preview to require unchanged live targets,"
                    " options and values."
                ),
            }
        if type(self)._cli_supported_backends:
            schema["properties"]["behavior"]["properties"]["backend"] = {
                "type": "string",
                "enum": list(type(self)._cli_supported_backends),
                "default": "waapi",
                "description": "Use the connected Wwise editor (waapi) or saved Work Units (wwu).",
            }
        if type(self)._cli_wwu_can_fix:
            schema["properties"]["behavior"]["properties"].update(
                {
                    "plan_id": {
                        "type": "string",
                        "pattern": "^[0-9a-f]{64}$",
                        "description": (
                            "For WWU --apply, copy plan.plan_id from the preview of the same project, targets and"
                            " options."
                        ),
                    },
                    "recover": {
                        "type": "boolean",
                        "default": False,
                        "description": (
                            "Recover an interrupted WWU transaction with --apply and tool_params.project_file. Omit"
                            " target and plan_id."
                        ),
                    },
                }
            )
        return schema

    def supports_scheduled(self) -> bool:
        """
        Whether this tool can run in scheduled (headless) mode.

        Override to return True **only** when ALL of the following are met:
        1. ``execute()`` can complete without blocking user interaction
           (no modal dialogs that require manual confirmation).
        2. ``get_params_snapshot()`` / ``apply_params_snapshot()`` are
           properly implemented so parameters survive serialization.
        3. The tool handles the headless/auto-fix path when running
           in a scheduled context.

        Default: ``False`` (opt-in).  The schedule page tool picker will
        only list tools where this returns ``True``.
        """
        return False

    def get_params_snapshot(self) -> dict:
        """
        Return the current parameter values as a serializable dict.

        Override this method in tool subclasses to support the Scheduled Task Runner.
        The returned dict will be stored in StepConfig.params and later passed back
        via apply_params_snapshot() before scheduled execution.

        Returns:
            dict: Serializable parameter snapshot (default: empty dict)
        """
        return {}

    def apply_web_params(self, params: dict) -> None:
        """Apply parameters collected from a tool's Web UI (`data-param` fields)."""
        from watt.webui.page_adapter import apply_params_to_tool

        apply_params_to_tool(self, params or {})

    @staticmethod
    def _read_gui_param_value(widget: Any) -> Any:
        """Read a Qt-like widget value, or return the object as-is."""
        if widget is None:
            return None
        for getter_name in BaseTool._GUI_PARAM_GETTERS:
            getter = getattr(widget, getter_name, None)
            if not callable(getter):
                continue
            try:
                return getter()
            except TypeError:
                continue
        return widget

    def build_params_from_gui(self, page: Any = None) -> Dict[str, Any]:
        """Build CLI-shaped params from GUI ``_param_*`` widgets.

        Default implementation collects attributes on ``self`` whose names
        start with ``_param_``. For each value, if it exposes ``value()`` /
        ``currentIndex()`` / ``isChecked()`` / ``text()`` / ``currentText()``,
        that method is called; otherwise the object is used as-is.
        ``_param_foo`` maps to ``tool_params["foo"]``.

        Subclasses may override this to emit a custom
        ``{target, tool_params, behavior}`` dict (for example when parameters
        live on a composite ``_param_widget`` rather than individual fields).

        Args:
            page: Current page widget (unused by the default implementation).

        Returns:
            CLI-shaped params: ``{target, tool_params, behavior}``.
        """
        tool_params: Dict[str, Any] = {}
        for name in dir(self):
            if not name.startswith("_param_"):
                continue
            key = name[len("_param_"):]
            if not key:
                continue
            tool_params[key] = self._read_gui_param_value(getattr(self, name))
        apply_fix = bool(self.auto_fix) if hasattr(self, "auto_fix") else False
        return {
            "target": {"mode": "selection"},
            "tool_params": tool_params,
            "behavior": {"apply_fix": apply_fix},
        }

    def apply_params_snapshot(self, params: dict) -> None:
        """
        Restore parameters from a snapshot dict produced by get_params_snapshot().

        Override this method in tool subclasses to support the Scheduled Task Runner.
        Called by PlanRunner before executing a scheduled step.

        Args:
            params: Parameter dict previously returned by get_params_snapshot()
        """
        pass

    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        """
        Validate parameters before execution.

        Args:
            params: Parameters to validate

        Returns:
            (is_valid, error_message)
        """
        return True, ""

    def requires_cli_write_permission(self, params: Dict[str, Any]) -> str:
        """
        Return a reason when this specific CLI run requires write permission.

        Tools that are normally read-only can override this for parameter-driven
        privileged actions, such as changing Wwise UI selection or applying an
        optional fix. Return an empty string when no write permission is needed.
        """
        return ""

    def get_result_callback(self) -> Optional[Callable[[ToolResult], None]]:
        """
        Get callback to handle tool result (show dialog, etc.)

        Returns:
            Callback function or None
        """
        return None
