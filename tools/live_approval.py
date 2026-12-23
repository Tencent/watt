"""Bind interactive and headless approvals to the same live evidence."""
from dataclasses import asdict, is_dataclass
import hashlib
import json
import os
from pathlib import Path


# Each tool calls verify_live_plan after resolving its complete scope and before
# dispatching a mutation. Read-only operations never consume a live approval.
LIVE_PLAN_TOOLS = frozenset({
    "add_note", "auto_group_sfx", "check_empty_structures", "check_mono",
    "check_positioning", "check_streaming", "check_volume", "clean_redundant",
    "property_copy", "scan_unreferenced", "smart_reference_copy", "smart_review_suite",
})


def supports_live_plan(tool_id, params):
    behavior = params.get("behavior", {})
    options = params.get("tool_params", {})
    return (tool_id in LIVE_PLAN_TOOLS and behavior.get("backend", "waapi") == "waapi"
            and (tool_id != "property_copy" or options.get("mode") in ("apply", "set"))
            and (tool_id != "check_streaming" or options.get("event_actions", "off") == "off")
            and (tool_id != "check_mono" or options.get("target_channels", 1) == 1))


def _encode(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    raise TypeError(f"Cannot verify preview data of type {type(value).__name__}")


def _digest(value):
    raw = json.dumps(value, default=_encode, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class StalePreview(RuntimeError):
    def __init__(self):
        super().__init__("Project, targets or values changed. Review a fresh preview before applying.")


class LiveApproval:
    """Only accept a fingerprint from a request. Always rebuild the actual plan."""

    def __init__(self, tool, params):
        self.tool = tool
        self.params = params
        self.applying = False
        self.verified = False
        self.digest = None
        self.scope = self._scope()
        self.expected_id = None
        self.live_plan_id = None

    @classmethod
    def for_cli(cls, tool, params):
        approval = cls(tool, params)
        approval.expected_id = params.get("behavior", {}).get("live_plan_id")
        return approval

    def record(self, result):
        if self.expected_id is not None and not self.verified and result and result.success:
            raise StalePreview()
        if result is not None and result.success and self.live_plan_id:
            result.plan = {**(getattr(result, "plan", None) or {}), "live_plan_id": self.live_plan_id}

    def _scope(self):
        params = self.params
        response = self.tool.safe_call_waapi("ak.wwise.core.object.get", {
            "from": {"ofType": ["Project"]}, "options": {"return": ["id", "filePath"]},
        })
        rows = response.get("return") if isinstance(response, dict) and not response.get("error") else None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise StalePreview()
        project = rows[0]
        path = project.get("filePath")
        if not project.get("id") or not isinstance(path, str) or not Path(path).is_absolute():
            raise StalePreview()
        target = params.get("target") or {}
        roots = []
        if target.get("mode", "selection") == "selection" and self.tool.tool_id != "scan_unreferenced":
            selected = self.tool.safe_call_waapi("ak.wwise.ui.getSelectedObjects", {"options": {"return": ["id"]}})
            objects = selected.get("objects") if isinstance(selected, dict) and not selected.get("error") else None
            if not isinstance(objects, list) or any(not isinstance(o, dict) or not o.get("id") for o in objects):
                raise StalePreview()
            roots = sorted(o["id"] for o in objects)
        return _digest([self.tool.tool_id, project["id"], os.path.normcase(str(Path(path).resolve())),
                        target, roots, params.get("tool_params")])

    def confirm(self, params, allowed_ids):
        self.params = params
        picked = params["behavior"].get("selected_ids")
        if picked is not None and (not picked or not set(picked).issubset(allowed_ids)):
            raise StalePreview()
        self.picked = _digest(picked)
        if not self.digest or self._scope() != self.scope:
            raise StalePreview()
        self.applying = True

    def check(self, evidence, files):
        hashes = {}
        for filename in files:
            digest = hashlib.sha256()
            with open(filename, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    if self.tool.is_cancelled():
                        raise StalePreview()
                    digest.update(chunk)
            hashes[str(filename)] = digest.hexdigest()
        current = _digest([evidence, hashes])
        if self._scope() != self.scope:
            raise StalePreview()
        picked = self.params.get("behavior", {}).get("selected_ids")
        # An all-rows preview may be narrowed to a checked subset. A preview
        # with an explicit restriction cannot be replayed as an all-rows write.
        def fingerprint(rows):
            return _digest(["live-v1", self.scope, current, rows])

        self.live_plan_id = fingerprint(picked)
        if self.expected_id is not None and self.expected_id not in (self.live_plan_id, fingerprint(None)):
            raise StalePreview()
        if self.applying:
            if current != self.digest or self.picked != _digest(self.params["behavior"].get("selected_ids")):
                raise StalePreview()
            self.verified = True
        else:
            self.digest = current
            if self.params.get("behavior", {}).get("apply_fix"):
                self.verified = True
