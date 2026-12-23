"""Permission-aware WAAPI client proxy.

Tools can reach a live client via ``ToolContext.connection_client`` or
``ToolExecutionContext.waapi_client`` and call ``call`` / ``subscribe``
directly, bypassing ``BaseTool.call_waapi``. When a permission policy is
present this proxy enforces its permissions even for direct calls.
"""
from __future__ import annotations

from typing import Any

from watt.core.waapi_compat.procedures import READ_ONLY_PROCEDURES


def _procedure_name(*args: Any, **kwargs: Any) -> str:
    if args:
        return str(args[0] or "")
    for key in ("uri", "procedure"):
        value = kwargs.get(key)
        if value:
            return str(value)
    return ""


# Undo scopes have their own ownership check. They are not ordinary reads.
_WWISE_READ_ONLY_PROCEDURES = READ_ONLY_PROCEDURES | frozenset({
    "ak.wwise.core.undo.beginGroup",
    "ak.wwise.core.undo.cancelGroup",
    "ak.wwise.core.undo.endGroup",
})


def enforce_waapi_permission(policy: Any, procedure: str, args=None, *, is_subscribe: bool = False) -> None:
    """Require write or playback permission for privileged WAAPI procedures."""
    if policy is None or not procedure:
        return
    from watt.tools.base_tool import BaseTool
    from watt.tools.panel_actions import PanelPolicy

    if isinstance(policy, PanelPolicy):
        if procedure == "ak.wwise.ui.commands.execute":
            policy.require_intent("locate")
            if not isinstance(args, dict) or args.get("command") != "FindInProjectExplorerSyncGroup1":
                raise PermissionError("Only the Wwise locate command is allowed.")
            return
        if procedure.startswith("ak.wwise.core.undo."):
            policy.require_write("This panel action cannot manage undo groups.")
            return
    if any(procedure.startswith(prefix) for prefix in BaseTool._WWISE_PLAYBACK_PREFIXES):
        policy.require_playback(f"WAAPI procedure {procedure} controls playback or transport.")
    elif procedure == "ak.wwise.ui.commands.execute":
        policy.require_write(f"WAAPI procedure {procedure} executes a Wwise UI command.")
    elif procedure in BaseTool._WWISE_WRITE_PROCEDURES:
        policy.require_write(f"WAAPI procedure {procedure} mutates the Wwise project.")
    elif not is_subscribe and procedure.startswith("ak.wwise.") and procedure not in _WWISE_READ_ONLY_PROCEDURES:
        policy.require_write(f"WAAPI procedure {procedure} is not in the read-only allowlist.")


def wrap_waapi_client(client: Any, policy: Any) -> Any:
    """Wrap ``client`` when a policy is present; otherwise return it unchanged."""
    if client is None or policy is None:
        return client
    if isinstance(client, PermissionAwareClientProxy):
        if client._policy is policy:
            return client
        client = client._client
    return PermissionAwareClientProxy(client, policy)


class PermissionAwareClientProxy:
    """Forwarding proxy that enforces permission policy on ``call`` / ``subscribe``."""

    def __init__(self, client: Any, policy: Any):
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_policy", policy)

    def call(self, *args: Any, **kwargs: Any):
        enforce_waapi_permission(self._policy, _procedure_name(*args, **kwargs),
                                 args[1] if len(args) > 1 else kwargs.get("args"))
        return self._client.call(*args, **kwargs)

    def subscribe(self, *args: Any, **kwargs: Any):
        enforce_waapi_permission(self._policy, _procedure_name(*args, **kwargs), is_subscribe=True)
        return self._client.subscribe(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in {"_client", "_policy"}:
            object.__setattr__(self, name, value)
            return
        setattr(self._client, name, value)

    def __enter__(self):
        enter = getattr(self._client, "__enter__", None)
        if enter is None:
            return self
        result = enter()
        if result is self._client:
            return self
        return wrap_waapi_client(result, self._policy)

    def __exit__(self, exc_type, exc, tb):
        exit_fn = getattr(self._client, "__exit__", None)
        if exit_fn is None:
            return False
        return exit_fn(exc_type, exc, tb)

    def __repr__(self) -> str:
        return f"PermissionAwareClientProxy({self._client!r})"
