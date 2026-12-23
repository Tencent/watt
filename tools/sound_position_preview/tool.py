"""
Sound Position Preview
"""
import warnings
from typing import Optional, Any, Dict, List

from ..registry import register_tool
from ..base_tool import BaseTool
from ..utils import ToolResult


@register_tool(
    tool_id="sound_position_preview",
    display_name="tool.sound_position_preview.name",
    description="tool.sound_position_preview.desc",
    help_key="tool.sound_position_preview.help",
    icon="resources/icons/pospreview.svg",
    icon_theme_aware=True,
    category="find_test",
    order=305,
)
class SoundPositionPreviewTool(BaseTool):
    """
    Sound Position Preview Tool

    This is an interactive preview tool that doesn't require traditional "execute" operation.
    The UI itself is the functionality - all operations are done through UI interaction.
    """

    def __init__(self):
        """Initialize tool"""
        super().__init__()
        self._panel: Optional[Any] = None
        self._sound_engine = None

    def set_context(self, context):
        """
        Set tool context and connect connection manager signals.

        Args:
            context: ToolContext instance
        """
        super().set_context(context)
        self._connect_connection_manager_signals()

    def _connect_connection_manager_signals(self) -> None:
        """Connect to global connection manager signals if available"""
        # Get connection_manager from dialog_parent (the window)
        parent = self._context.dialog_parent if self._context else None
        if parent and hasattr(parent, 'connection_manager'):
            connection_manager = parent.connection_manager

            # Connect success signal (use try/except to avoid duplicate connections)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    connection_manager.connect_success.disconnect(self._on_global_connected)
            except (RuntimeError, TypeError):
                pass
            connection_manager.connect_success.connect(self._on_global_connected)

            # Connect status changed signal
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", RuntimeWarning)
                    connection_manager.connection_status_changed.disconnect(self._on_global_connection_changed)
            except (RuntimeError, TypeError):
                pass
            connection_manager.connection_status_changed.connect(self._on_global_connection_changed)

            # If already connected, sync state immediately
            if hasattr(connection_manager, 'is_connected') and connection_manager.is_connected:
                self._on_global_connected()
            elif hasattr(connection_manager, '_client') and connection_manager._client:
                self._on_global_connected()

    def _on_global_connected(self) -> None:
        """Global connection success callback"""
        if not self._panel:
            return
        client = self._context.connection_client if self._context else None
        if client:
            # Ensure sound engine has connection manager reference
            self._inject_connection_manager()
            self._panel.set_external_client(client)

    def _on_global_connection_changed(self, is_connected: bool) -> None:
        """Global connection status changed callback"""
        if not self._panel:
            return
        if is_connected:
            client = self._context.connection_client if self._context else None
            if client:
                self._panel.set_external_client(client)
        else:
            self._panel.set_external_client(None)

    def _inject_connection_manager(self) -> None:
        """Inject global connection manager into SoundEngineManager.

        This allows the sound engine to request connection from the global
        manager when no client is available, instead of creating its own.
        """
        if not self._sound_engine:
            return
        parent = self._context.dialog_parent if self._context else None
        if parent and hasattr(parent, 'connection_manager'):
            self._sound_engine.set_connection_manager(parent.connection_manager)

    def has_custom_button_row(self) -> bool:
        """
        Use custom button row

        This tool doesn't need execute button - UI is the functionality.
        Returns True to hide default execute button row.
        """
        return True

    def has_custom_output(self) -> bool:
        """
        Use custom output area

        This tool has a completely independent UI (SoundPositionPanel),
        and doesn't need shared log area. Returns True to hide shared log.
        """
        return True

    def supports_cli(self) -> bool:
        """Interactive real-time preview is not suitable for CLI execution."""
        return False

    def get_cli_capabilities(self) -> dict:
        """Return explicit CLI unsupported metadata for Agent discovery."""
        capabilities = super().get_cli_capabilities()
        capabilities.update({
            "unsupported_reason": "This is a real-time interactive preview tool and requires the GUI preview panel.",
            "write_recipe": "This is a real-time interactive preview tool and requires the GUI preview panel.",
        })
        return capabilities

    def execute(self, page: Any) -> Optional[ToolResult]:
        """
        This tool doesn't need execute operation, returns None directly

        All functionality is done through UI interaction, no traditional execute flow needed.
        """
        return None

    def show_auto_fix(self) -> bool:
        """Don't show auto-fix option"""
        return False

    def cleanup(self) -> None:
        """Cleanup resources"""
        # Disconnect global connection manager signals
        parent = self._context.dialog_parent if self._context else None
        if parent and hasattr(parent, 'connection_manager'):
            connection_manager = parent.connection_manager
            for sig, slot in [
                (connection_manager.connect_success, self._on_global_connected),
                (connection_manager.connection_status_changed, self._on_global_connection_changed),
            ]:
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", RuntimeWarning)
                        sig.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

        if self._panel:
            self._panel.cleanup()

    def get_sound_engine(self) -> Optional[Any]:
        """Get sound engine instance"""
        return self._sound_engine

    # ============ Panel Callback Interface ============

    def import_selected_objects(self) -> List[Dict]:
        """
        Import selected objects from Wwise

        Returns:
            List of imported objects
        """
        selected = self.get_selected_objects()
        imported = []

        if self._panel and self._sound_engine:
            actor_types = {
                'Sound',
                'ActorMixer',
                'PropertyContainer',
                'RandomSequenceContainer',
                'SequenceContainer',
                'BlendContainer',
                'SwitchContainer',
            }
            importable_types = actor_types | {'Event'}

            for obj in selected:
                name = obj.get('name', '')
                obj_type = obj.get('type', '')

                if obj_type in importable_types:
                    event = name if obj_type == 'Event' else ""

                    if self._sound_engine.register_game_object(
                        name,
                        position=(0, 0, 0),
                        event=event,
                        wwise_object_id=obj.get('id', ''),
                        wwise_object_type=obj_type,
                        wwise_object_path=obj.get('path', '')
                    ):

                        imported.append({
                            'name': name,
                            'type': obj_type,
                            'event': event,
                            'wwise_object_id': obj.get('id', ''),
                            'wwise_object_path': obj.get('path', '')
                        })

        return imported
