"""Structured errors for WATT CLI/Agent execution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class ExitCode(IntEnum):
    """Process exit codes used by the CLI."""

    SUCCESS = 0
    TOOL_FAILED = 1
    PARAM_ERROR = 2
    WAAPI_CONNECT_FAILED = 3
    TOOL_UNSUPPORTED = 4
    TIMEOUT = 5
    CANCELLED = 6
    PERMISSION_DENIED = 7
    INTERACTION_REQUIRED = 8
    INTERNAL_ERROR = 10


@dataclass
class AgentError(Exception):
    """Exception carrying a machine-readable error code."""

    code: str
    message: str
    exit_code: ExitCode = ExitCode.INTERNAL_ERROR
    recoverable: bool = False
    hint: str = ""
    result_data: dict | None = None

    def to_dict(self) -> dict:
        payload = {
            "code": self.code,
            "message": self.message,
            "recoverable": self.recoverable,
        }
        if self.hint:
            payload["hint"] = self.hint
        return payload
