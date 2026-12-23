"""Live Wwise services shared by the CLI and WebView tool hosts."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from .base_tool import ToolContext

if TYPE_CHECKING:
    from watt.core.wapi.connection_manager import WapiConnectionManager


class WwiseToolRuntime:
    """Common ToolContext factory and accessors for the live Wwise connection."""

    connection_manager: WapiConnectionManager | None
    context: ToolContext

    def build_tool_context(
        self,
        *,
        execution_mode: str,
        translator: Callable[..., str],
        dialog_manager: Any,
        connection_lost_handler: Callable[[str], None],
        **surface_options: Any,
    ) -> ToolContext:
        """Bind services to the active connection, including after a reconnect."""
        return ToolContext(
            translator=translator,
            dialog_manager=dialog_manager,
            connection_client_getter=self.get_client,
            wwise_version_getter=self.get_wwise_version,
            project_name_getter=self.get_project_name,
            project_file_path_getter=self.get_project_file_path,
            capabilities_getter=self._get_wwise_capabilities,
            connection_lost_handler=connection_lost_handler,
            execution_mode=execution_mode,
            headless=True,
            **surface_options,
        )

    def get_client(self):
        return self.connection_manager.client if self.connection_manager is not None else None

    def get_wwise_version(self) -> str:
        manager = self.connection_manager
        if manager is None:
            return ""
        return manager.wwise_version_year or manager.wwise_version or ""

    def get_project_name(self) -> str:
        manager = self.connection_manager
        return getattr(manager, "current_project_name", "") or "Wwise"

    def get_project_file_path(self) -> str:
        return getattr(self.connection_manager, "current_project_file_path", "") or ""

    def get_property_name(self, prop_key: str) -> str:
        return self.context.get_property_name(prop_key)

    def _get_wwise_capabilities(self):
        manager = self.connection_manager
        return manager.get_capabilities() if manager is not None else None
