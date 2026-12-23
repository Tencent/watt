"""Target resolution helpers for WATT CLI/Agent execution."""

from __future__ import annotations

from typing import Any

from watt.core.waapi_compat import Capability, get_default_registry

from .errors import AgentError, ExitCode


class TargetResolver:
    """Resolve CLI target specs into Wwise object dictionaries."""

    DEFAULT_RETURN_FIELDS = ["id", "name", "type", "path"]

    def __init__(self, client_getter: Any, *, logger: Any = None, wwise_version_getter: Any = None):
        self._client_getter = client_getter
        self._logger = logger
        self._wwise_version_getter = wwise_version_getter

    def resolve(self, target: dict[str, Any] | None = None, *, return_fields: list[str] | None = None,
                allow_missing_ids: bool = False) -> list[dict[str, Any]]:
        """Resolve a target object into a list of Wwise objects."""
        if target is None:
            target = {"mode": "selection"}
        if not isinstance(target, dict):
            raise AgentError("PARAM_ERROR", "target must be a JSON object.", ExitCode.PARAM_ERROR, recoverable=True)

        mode = str(target.get("mode", "selection"))
        fields = return_fields or self.DEFAULT_RETURN_FIELDS
        client = self._require_client()

        if mode == "selection":
            result = client.call("ak.wwise.ui.getSelectedObjects", {}, options={"return": fields})
            return self._query_rows(result, mode, "objects")

        if mode == "project":
            root = target.get("root") or "\\Actor-Mixer Hierarchy"
            result = client.call(
                "ak.wwise.core.object.get",
                {
                    "from": {"path": [root]},
                    "transform": [{"select": ["descendants"]}],
                },
                options={"return": fields},
            )
            return self._query_rows(result, mode)

        if mode in ("ids", "paths"):
            from watt.tools.live_properties import PropertyReadError, check_scope
            values = self._non_empty_list(target.get(mode), f"target.{mode}")
            key = "id" if mode == "ids" else "path"
            requested_fields = list(dict.fromkeys([*fields, "id", key]))
            result = client.call("ak.wwise.core.object.get", {"from": {key: values}},
                                 options={"return": requested_fields})
            rows = self._query_rows(result, mode)
            try:
                return check_scope(target, rows, allow_missing_ids=allow_missing_ids)
            except PropertyReadError as exc:
                raise AgentError("TOOL_FAILED", f"Unverified target.{mode}: {exc}",
                                 ExitCode.TOOL_FAILED, recoverable=True) from exc

        if mode == "waql":
            query = str(target.get("query") or target.get("waql") or "").strip()
            if not query:
                raise AgentError(
                    "PARAM_ERROR",
                    "target.query is required for waql target mode.",
                    ExitCode.PARAM_ERROR,
                    recoverable=True,
                )
            # WAQL（object.get 的 waql 参数）自 Wwise 2021.1 起才提供，
            # 不能再用「仅禁 2019」的封闭判断。用能力矩阵按版本判定。
            caps = get_default_registry().for_version(self._wwise_version())
            if not caps.supports(Capability.WAQL):
                raise AgentError(
                    "TOOL_UNSUPPORTED",
                    "WAQL target mode requires Wwise 2021.1 or newer "
                    f"(WAQL was introduced in 2021.1). {caps.reason(Capability.WAQL)}",
                    ExitCode.TOOL_UNSUPPORTED,
                    recoverable=True,
                )
            result = client.call("ak.wwise.core.object.get", {"waql": query}, options={"return": fields})
            return self._query_rows(result, mode)

        raise AgentError("PARAM_ERROR", f"Unsupported target mode: {mode}", ExitCode.PARAM_ERROR, recoverable=True)

    @staticmethod
    def _query_rows(result: Any, mode: str, field: str = "return") -> list[dict[str, Any]]:
        rows = result.get(field) if isinstance(result, dict) and "error" not in result else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise AgentError(
                "TOOL_FAILED",
                f"WAAPI target query for '{mode}' did not return a valid '{field}' object list.",
                ExitCode.TOOL_FAILED,
                recoverable=True,
            )
        return list(rows)

    def _wwise_version(self) -> str:
        if callable(self._wwise_version_getter):
            return str(self._wwise_version_getter() or "")
        return ""

    def _require_client(self):
        client = self._client_getter() if callable(self._client_getter) else None
        if not client:
            raise AgentError(
                "WAAPI_CONNECT_FAILED",
                "Cannot resolve target because Wwise WAAPI is not connected.",
                ExitCode.WAAPI_CONNECT_FAILED,
                recoverable=True,
            )
        return client

    @staticmethod
    def _non_empty_list(value: Any, field_name: str) -> list[str]:
        if (not isinstance(value, list) or not value
                or any(not isinstance(item, str) or not item.strip() for item in value)):
            raise AgentError(
                "PARAM_ERROR", f"{field_name} must be a non-empty array.", ExitCode.PARAM_ERROR, recoverable=True
            )
        return value
