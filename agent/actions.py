"""Describe business operations without connecting to services or executing a tool.

The catalog describes effects. Permissions come from the runner's real preflight
hooks, including tool-specific requirements. Neither result authorizes a write.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from watt.tools.live_approval import supports_live_plan


class PermissionProbe:
    """Collect the gates a request would encounter, without granting them."""

    dry_run = False

    def __init__(self):
        self.gates = set()

    def require_vcs(self, reason=""):
        self.gates.add("vcs")

    def require_notification(self):
        self.gates.add("notification")

    def require_playback(self, reason=""):
        self.gates.add("playback")

    def require_write(self, reason=""):
        self.gates.add("write")

    def require_filesystem(self, reason=""):
        self.gates.add("filesystem")

    def flags(self, applying):
        flags = ["--apply"] if applying else []
        if "vcs" in self.gates:
            flags.append("--allow-vcs")
        if self.gates.intersection({"vcs", "notification"}):
            flags.append("--yes")
        if "playback" in self.gates:
            flags.append("--allow-playback")
        return flags


@dataclass(frozen=True)
class Action:
    name: str
    scope: str = "target"
    reads: tuple = ()
    on_apply: tuple = ()
    effects: tuple = ()
    options: dict = field(default_factory=dict)
    apply_only: bool = False


# Values are resources potentially affected by the requested action, never a
# prediction of the number of changes. Reports and caches are described once.
_WRITES = {
    "add_note": ("notes",),
    "check_positioning": ("positioning",),
    "check_streaming": ("streaming", "zero_latency"),
    "check_volume": ("volume",),
    "clean_redundant": ("container", "sound", "event_references"),
    "smart_review_suite": ("volume", "streaming", "zero_latency"),
}
_DEFAULTS = {
    "file_drop_detect": {"mode": "single"},
    "bank_consistency_scan": {"mode": "directory", "alert_on_anomaly": False},
    "p4_asset_diff": {"mode": "scan"},
    "check_loudness": {"mode": "rms"},
    "check_streaming": {"event_actions": "off"},
    "check_mono": {"target_channels": 1, "recover_wav": False},
    "find_bank": {"select_in_wwise": False},
    "auto_group_sfx": {"auto_move": False},
    "property_copy": {"snapshot_action": "inspect"},
    "smart_reference_copy": {"mode": "scan"},
}


def operations(key, backend):
    saved = backend == "wwu"
    if key == "bank_consistency_scan":
        for mode in ("directory", "p4"):
            for alert in (False, True):
                yield Action(mode, "directory" if mode == "directory" else "depot",
                             ("bank_files" if mode == "directory" else "p4_metadata",),
                             effects=("external_notification",) if alert else (),
                             options={"mode": mode, "alert_on_anomaly": alert})
    elif key == "p4_asset_diff":
        for mode in ("scan", "history"):
            yield Action(mode, "revision_history" if mode == "history" else "workspace_or_revisions",
                         ("p4_metadata",) if mode == "history" else ("p4_files", "banks", "manifests", "saved_project"),
                         options={"mode": mode})
    elif key == "file_drop_detect":
        yield Action("p4_where", "depot_paths", ("p4_metadata", "client_view"), options={"mode": "p4_where"})
        yield Action("bank_preview", "local_bank_files", ("bank", "hirc", "media"), options={"mode": "bank_preview"})
        for mode in ("single", "batch"):
            yield Action(mode, "input_files", ("media", "manifests", "saved_project"), options={"mode": mode})
    elif key == "event_audio_query":
        yield Action("query", "inputs", ("play_paths", "audio_sources"))
    elif key == "export_list":
        yield Action("export", "project", effects=("report_file",))
    elif key == "check_loudness":
        for mode in ("rms", "loudness", "static"):
            yield Action(mode, reads=("originals",), options={"mode": mode})
        if not saved:
            yield Action("render", "one_event", ("wwise_process_audio",),
                         effects=("playback", "capture_wav"), options={"mode": "render", "confirm_playback": True})
    elif key == "find_bank":
        if saved:
            yield Action("map", "bank_file", ("bank", "manifests"))
        else:
            yield Action("lookup", "shortids", options={"select_in_wwise": False})
            yield Action("select", "shortids", on_apply=("ui_selection",),
                         options={"select_in_wwise": True}, apply_only=True)
    elif key == "scan_unreferenced":
        yield Action("scan", "all_originals", ("originals", "saved_references"), () if saved else ("move_originals",))
    elif key == "check_mono":
        yield Action("mono", reads=("originals",), on_apply=("wav", "backup"), options={"target_channels": 1})
        yield Action("stereo_check", reads=("originals",), options={"target_channels": 2})
        yield Action("recover_wav", "pending_wav_batch", ("wav_journal",), ("wav",),
                     options={"recover_wav": True})
    elif key == "property_copy":
        if not saved:
            yield Action("snapshot_info", "named_snapshot", ("local_snapshot",), options={"mode": "snapshot_info"})
            for action in ("inspect", "create", "overwrite"):
                yield Action(action, "one_source", ("local_snapshot",),
                             () if action == "inspect" else ("local_snapshot_" + action,),
                             options={"mode": "absorb", "snapshot_action": action})
        yield Action("inspect_objects", reads=(), options={"mode": "inspect"})
        yield Action("set", reads=(), on_apply=("properties",) if saved else ("properties", "references"),
                     options={"mode": "set"})
        for mode in ("compare", "apply"):
            yield Action(
                mode,
                reads=("source_sound" if saved else "local_snapshot",),
                on_apply=(("properties",) if saved else ("properties", "references")) if mode == "apply" else (),
                options={"mode": mode},
            )
    elif key == "smart_reference_copy":
        if saved:
            for mode in ("scan", "analyze", "wizard", "generate", "clone"):
                creating = mode in ("wizard", "generate", "clone")
                yield Action(mode, "template_package" if creating else "target", ("references", "media"),
                             ("objects", "events", "banks", "originals") if creating else (), options={"mode": mode})
        else:
            yield Action("copy", reads=("references",), on_apply=("objects", "events", "banks"))
    elif key == "auto_group_sfx":
        for move in (False, True):
            yield Action(
                "group",
                "target_subtrees",
                on_apply=("containers", "move_sounds") if move else ("containers",),
                options={"auto_move": move},
            )
    elif key == "platform_unrandomize":
        yield Action("platforms", "containers", on_apply=("platform_inclusion",) if saved else ())
    elif key == "check_empty_structures":
        yield Action("scan", "target_subtrees", ("references",), () if saved else ("delete_empty_leaves",))
    elif key == "check_streaming":
        for option in ("off", "play", "all"):
            yield Action("sound" if option == "off" else "event_scope", "target" if option == "off" else "events",
                         ("originals",), _WRITES[key] if option == "off" else (), options={"event_actions": option})
    elif key in _WRITES or key in ("check_bus", "check_concurrency"):
        yield Action("review", on_apply=_WRITES.get(key, ()))


def _actions(key, backend, capabilities):
    yield from operations(key, backend)
    if backend == "wwu" and capabilities.get("wwu_can_fix") and key != "check_mono":
        yield Action("recover", "project_transaction", ("journal",), ("restore_files",), apply_only=True)


def _describe(key, backend, action, params, probe):
    behavior = params.get("behavior", {})
    applying = bool(behavior.get("apply_fix"))
    effects = list(action.effects + (action.on_apply if applying else ()))
    saved = backend == "wwu"
    recovery = "none"
    approval = {}
    if action.on_apply:
        if key == "check_mono":
            recovery = "tool_params.recover_wav"
        elif saved:
            recovery = "behavior.recover"
        if action.name == "overwrite":
            approval = {"required": ["tool_params.expected_snapshot_version"]}
        elif saved and action.name != "recover":
            approval = {"required": ["behavior.plan_id"]}
            if key == "smart_review_suite":
                approval["required"].append("behavior.selected_ids")
        elif supports_live_plan(key, params):
            approval = {"required" if action.name == "recover_wav" else "optional": ["behavior.live_plan_id"]}
    base = {"waapi": ["connected_project"], "wwu": ["saved_project"]}.get(backend, [])
    if action.name == "snapshot_info":
        base = []
    return {
        "requires_wwise": backend == "waapi" and action.name != "snapshot_info",
        "name": action.name, "backend": backend, "scope": action.scope,
        "selector": action.options, "operation": "apply" if applying else "run",
        "reads": base + list(action.reads), "effects": effects,
        "permissions": sorted(probe.gates), "flags": probe.flags(applying),
        "approval": approval, "recovery": recovery,
    }


def execution_backends(capabilities):
    """Execution labels for discovery. Standalone requests omit behavior.backend."""
    if not capabilities.get("cli_supported"):
        return []
    return list(capabilities.get("supported_backends") or ("standalone",))


def catalog(key, capabilities, require):
    actions = []
    if capabilities.get("cli_supported"):
        for backend in execution_backends(capabilities):
            for action in _actions(key, backend, capabilities):
                for applying in (False, True):
                    if (applying and not action.on_apply) or (not applying and action.apply_only):
                        continue
                    behavior = {"apply_fix": applying}
                    if backend != "standalone":
                        behavior["backend"] = backend
                    if action.name == "recover":
                        behavior["recover"] = True
                    params = {"behavior": behavior, "tool_params": action.options}
                    probe = PermissionProbe()
                    require(params, probe)
                    actions.append(_describe(key, backend, action, params, probe))
    return {"version": 1, "incidental_writes": ["reports", "cache", "logs"], "actions": actions}


def resolve(key, capabilities, params, probe):
    """Resolve validated parameters only. Unknown plug-ins never imply safe access."""
    behavior = params.get("behavior", {})
    backend = behavior.get("backend", "waapi" if capabilities.get("supported_backends") else "standalone")
    options = {**_DEFAULTS.get(key, {}), **params.get("tool_params", {})}
    if key == "bank_consistency_scan":
        options["mode"] = str(options.get("mode") or "directory").strip().lower()
    elif key == "property_copy":
        options["mode"] = str(options.get("mode") or "").strip().lower()
    for action in _actions(key, backend, capabilities):
        if bool(behavior.get("recover")) != (action.name == "recover"):
            continue
        if key == "check_mono" and bool(options["recover_wav"]) != (action.name == "recover_wav"):
            continue
        if all(options.get(k) == v for k, v in action.options.items()):
            return _describe(key, backend, action, params, probe)
    return {"name": "unknown", "backend": backend, "effects": None,
            "permissions": sorted(probe.gates), "flags": probe.flags(behavior.get("apply_fix"))}
