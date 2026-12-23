from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ScanOptions:
    """Options for empty structure and empty event scanning."""

    check_empty_structures: bool = True
    check_empty_events: bool = True
    structure_scope: str = "selection"
    event_scope: str = "selection"
    exclude_voice: bool = True
    require_source: bool = True
    require_existing_file: bool = False
    include_work_units: bool = False
    require_valid_action_target: bool = True

    @property
    def needs_selection(self) -> bool:
        return ((self.check_empty_structures and self.structure_scope == "selection")
                or (self.check_empty_events and self.event_scope == "selection"))


@dataclass
class EmptyIssue:
    """Unified issue model for empty structure and event reports."""

    issue_type: str
    object_id: str
    object_name: str
    object_type: str
    object_path: str
    reason: str
    detail: str
    valid_sfx_count: int = 0
    invalid_sound_count: int = 0
    action_count: int = 0
    action_targets: tuple[tuple[str, str, str], ...] = ()
    parent_id: str = ""
    verification: str = "planned"
    verification_detail: str = ""
    work_unit_id: str = ""
    inventory: str = ""
