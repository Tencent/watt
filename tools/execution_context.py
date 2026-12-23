from __future__ import annotations

from typing import Any, Callable


def validate_execution_backend(behavior: dict, capabilities: dict) -> None:
    """Accept explicit backend selection only for a tool that implements it."""
    if "backend" in behavior and behavior["backend"] not in capabilities.get("supported_backends", ()):
        raise ValueError(f"Unsupported behavior.backend for this tool: {behavior['backend']!r}.")
    if behavior.get("backend") == "wwu" and not capabilities.get("wwu_can_fix"):
        if (behavior.get("apply_fix") or behavior.get("dry_run") is False
                or "recover" in behavior or "plan_id" in behavior):
            raise ValueError("This tool's WWU backend is read-only. Run the scan without --apply or recovery options.")


class ToolExecutionContext:
    """
    Headless execution context for the modern run(params, context) protocol.

    It intentionally avoids concrete desktop UI dependencies. The page field is a
    compatibility bridge for legacy tools that still delegate to execute(page).

    ``interactive`` is independent of ``headless``: CLI stays non-interactive
    (False) even though it is headless; Web/GUI may pass True so dialogs can
    still prompt. Existing callers that omit it remain non-interactive.
    """

    def __init__(
        self,
        tool_context: Any = None,
        page: Any = None,
        log: Callable[[str], None] = None,
        progress: Callable[[int, int], None] = None,
        is_cancelled: Callable[[], bool] = None,
        params: dict | None = None,
        target: Any = None,
        artifacts: Any = None,
        permission_policy: Any = None,
        run_id: str | None = None,
        headless: bool = False,
        interactive: bool = False,
    ):
        self.tool_context = tool_context
        self.page = page
        self.log = log
        self.progress = progress
        self.is_cancelled = is_cancelled or (lambda: False)
        self.params = params or {}
        self.target = target
        self.artifacts = artifacts
        self.permission_policy = permission_policy
        self.run_id = run_id
        self.headless = headless
        # True = GUI/Web may show dialogs. False (default) = CLI auto-decision.
        # Default keeps existing CLI callers non-interactive without changes.
        self.interactive = interactive

    @classmethod
    def for_gui(cls, tool_context, page, params, *, log, is_cancelled):
        """Bind the current GUI selection, policy and callbacks to one invocation."""
        return cls(
            tool_context=tool_context,
            page=page,
            params=params,
            target=params.get("target"),
            log=log,
            is_cancelled=is_cancelled,
            permission_policy=getattr(tool_context, "permission_policy", None),
            headless=True,
            interactive=True,
        )

    @property
    def waapi_client(self):
        """Return the current WAAPI client from ToolContext if available.

        Goes through ``ToolContext.connection_client``, which wraps the raw
        client in ``PermissionAwareClientProxy`` when a permission policy is
        present. There is no direct raw-client accessor on this context.
        """
        return self.tool_context.connection_client if self.tool_context else None
