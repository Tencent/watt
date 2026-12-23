"""Permission policy for WATT CLI/Agent execution."""

from __future__ import annotations

from dataclasses import dataclass

from .errors import AgentError, ExitCode

APPLY_HINT = (
    "Default is dry-run; nothing is changed until you opt in. "
    "Re-run with --apply to make real changes."
)
VCS_HINT = "Re-run with --allow-vcs --yes. --apply does not grant version-control access."
PLAYBACK_HINT = "Re-run with --allow-playback. --apply does not grant playback control."


@dataclass(frozen=True)
class PermissionPolicy:
    """Conservative permission flags for CLI execution."""

    allow_write: bool = False
    allow_filesystem: bool = False
    allow_vcs: bool = False
    allow_playback: bool = False
    yes: bool = False
    dry_run: bool = True
    explicit_yes: bool | None = None

    def can_mutate(self) -> bool:
        """Return True when Wwise/project writes are fully authorized."""
        return bool(self.allow_write and self.yes and not self.dry_run)

    def can_write_files(self) -> bool:
        """Return True when non-artifact filesystem writes are authorized."""
        return bool(self.allow_filesystem and self.yes and not self.dry_run)

    def require_write(self, reason: str = "This operation mutates the Wwise project.") -> None:
        if not self.can_mutate():
            raise AgentError(
                "PERMISSION_DENIED",
                f"{reason} {APPLY_HINT}",
                ExitCode.PERMISSION_DENIED,
                recoverable=True,
                hint=APPLY_HINT,
            )

    def require_filesystem(self, reason: str = "This operation writes to the filesystem.") -> None:
        if not self.can_write_files():
            raise AgentError(
                "PERMISSION_DENIED",
                f"{reason} {APPLY_HINT}",
                ExitCode.PERMISSION_DENIED,
                recoverable=True,
                hint=APPLY_HINT,
            )

    def require_vcs(self, reason: str = "This operation runs a version-control command.") -> None:
        if not (self.allow_vcs and self.yes):
            raise AgentError(
                "PERMISSION_DENIED",
                f"{reason} {VCS_HINT}",
                ExitCode.PERMISSION_DENIED,
                recoverable=True,
                hint=VCS_HINT,
            )

    def require_notification(self) -> None:
        confirmed = self.yes if self.explicit_yes is None else self.explicit_yes
        if not confirmed:
            hint = "Confirm external notifications with --yes or disable alert_on_anomaly."
            raise AgentError("PERMISSION_DENIED", hint, ExitCode.PERMISSION_DENIED, recoverable=True, hint=hint)

    def require_playback(self, reason: str = "This operation controls playback.") -> None:
        if not self.allow_playback:
            raise AgentError(
                "PERMISSION_DENIED",
                f"{reason} {PLAYBACK_HINT}",
                ExitCode.PERMISSION_DENIED,
                recoverable=True,
                hint=PLAYBACK_HINT,
            )
