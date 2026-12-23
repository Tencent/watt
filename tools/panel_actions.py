"""Scope interactive panel permissions to the button or confirmation being handled."""
from contextlib import contextmanager

from watt.agent.permissions import PermissionPolicy


# Keys are actual panel modes. A report or a settings update does not authorize
# mutation of either the connected project or source files.
_ACTIONS = {
    "property_copy": {"absorb": "settings", "compare": "read", "apply": "write",
                      "save_snapshot": "settings", "delete_snapshot": "settings"},
    "smart_review_suite": {"scan": "read"},
    "p4_asset_diff": {"scan": "vcs_read", "run": "vcs_read", "history": "vcs_read", "refresh": "vcs_read",
                      "export": "report", "unpack": "read", "locate": "locate"},
    "file_drop_detect": {"single": "locate", "batch": "vcs_read"},
    "platform_unrandomize": {"scan": "read", "refresh": "read"},
}

# These transitions are available to synchronous dialog callbacks only. None of
# the confirmation names can be requested as an initial panel mode.
_CONFIRMATIONS = {
    ("smart_review_suite", "scan", "fix"): "write",
    ("file_drop_detect", "batch", "trash"): "trash",
    ("file_drop_detect", "trash", "p4_delete"): "vcs_delete",
}


class PanelPolicy:
    """A single revocable policy shared by the tool, execution context and client."""

    def __init__(self, tool_id, request, params):
        self.tool_id = tool_id
        options = params.get("tool_params") or {}
        mode = options.get("mode", "scan")
        modes = _ACTIONS.get(tool_id)
        if modes is not None and (not isinstance(mode, str) or mode not in modes):
            raise ValueError(f"Unsupported panel action for {tool_id}: {mode!r}")
        intent = modes[mode] if modes else "read"
        if tool_id == "property_copy" and request.get("mode", "absorb") != mode:
            raise ValueError("The requested snapshot action has changed.")
        if intent == "write":
            fields = request.get("checked_fields")
            if (request.get("mode") != "apply" or (params.get("behavior") or {}).get("apply_fix") is not True
                    or not isinstance(fields, list) or not fields or fields != options.get("fields")
                    or not all(isinstance(key, str) and key.strip() for key in fields)
                    or options.get("field_filter") != "explicit" or not options.get("snapshot")):
                raise ValueError("Apply requires a snapshot and explicitly checked fields.")
        self.actions = [mode]
        self._set(mode, intent)

    def _set(self, mode, intent):
        self.mode = mode
        self.intent = intent
        self._policy = PermissionPolicy(
            allow_write=intent == "write", dry_run=intent not in ("write", "trash"),
            allow_vcs=intent in ("vcs_read", "trash", "vcs_delete"),
            allow_filesystem=intent == "trash", yes=intent != "closed",
        )

    def __getattr__(self, name):
        return getattr(self._policy, name)

    @contextmanager
    def confirm(self, tool_id, action):
        previous = self.mode, self.intent
        intent = _CONFIRMATIONS.get((tool_id, self.mode, action))
        if tool_id != self.tool_id or not intent or action in self.actions:
            raise PermissionError("Invalid or expired panel confirmation.")
        self.actions.append(action)
        self._set(action, intent)
        try:
            yield
        finally:
            if self.intent != "closed":
                self._set(*previous)

    def require_intent(self, intent):
        if self.intent != intent:
            raise PermissionError(f"Panel action {self.mode!r} cannot perform {intent!r}.")

    def close(self):
        self._set(None, "closed")
