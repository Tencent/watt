"""Bind a recording wizard to the same additive transaction as a reviewed manifest."""
from .package import canonical_guid, keys, require

WIZARD_OPTIONS = {
    "inputs", "name", "target_dir", "bank", "template_sound", "template_container", "template_event",
    "event_folder", "reuse_bank", "event_policy", "actor_parent", "event_parent", "bank_parent",
}
OPTIONS = WIZARD_OPTIONS | {
    "mode", "project_file", "search", "replace", "actor_unit", "event_unit", "bank_unit",
}


class PendingDecisions(ValueError):
    def __init__(self, report, project):
        self.plan = {"backend": "wwu", "mode": "wizard", "project_file": str(project),
                     "wizard": report, "changes": [], "files": [], "media": []}
        super().__init__("Recording plan needs review. " + str(report["conflicts"][0].get("message", "")))


def validate(cfg, ids):
    keys(cfg, OPTIONS, {"mode", "project_file", "inputs", "name"})
    require(len(ids) == 1, "Choose one template root. Resolve competing templates before writing.")
    for key, value in cfg.items():
        if key != "inputs":
            require(isinstance(value, str) and len(value) <= 32767 and "\x00" not in value,
                    f"Expected text for {key}.")
    inputs = cfg["inputs"]
    require(isinstance(inputs, list) and 1 <= len(inputs) <= 500
            and all(isinstance(x, str) and x.strip() and len(x) <= 32767
                    and not any(c in x for c in "\x00\r\n") for x in inputs), "Provide 1–500 input paths.")
    for key in ("bank", "template_sound", "template_container", "template_event", "event_folder", "reuse_bank"):
        if key in cfg:
            canonical_guid(cfg[key])
    if "event_policy" in cfg:
        require(cfg["event_policy"] in ("per_group", "per_sound"), "Unknown Event policy.")
    if cfg.get("reuse_bank"):
        require(not any(cfg.get(k) for k in ("bank_unit", "bank_parent", "target_dir")),
                "Existing Banks retain their parent, Work Unit and targetdir.")


def _observations(batch, spec):
    from .template import analyze

    refs = batch.refs
    selected = {spec[key] for key in ("actor", "template_container", "template_sound", "event_folder", "bank")
                if spec.get(key)}
    if spec.get("template_container"):
        selected.update(r["id"] for r in refs.children([spec["template_container"]]) if r["type"] == "Sound")
    children = refs.children([spec["event_folder"]])
    event_ids = [r["id"] for r in children if r["type"] == "Event"]
    actions = {r["id"]: r["parent"] for r in refs.children(event_ids) if r["type"] == "Action"}
    for edge in refs.outgoing(sorted(actions)):
        if edge["role"] == "Target" and edge["target"] in selected:
            selected.update((edge["source"], actions[edge["source"]]))
    objects = {obj["id"]: obj for obj in refs.objects(sorted(selected))}
    links = [dict(e, disposition="remap" if e["target"] in objects else "share")
             for e in refs.outgoing(sorted(selected)) if e["kind"] not in ("active_source", "media")]
    issues = []
    features = analyze(refs, [spec["actor"]], objects, links,
                       lambda key, reason: issues.append({"guid": key, "reason": reason}))
    require(not issues, f"Template cannot be inspected: {issues[:2]}")
    return features


def prepare_recordings(batch, ids, cfg):
    from .wizard import prepare
    from .voice_template import instantiate

    report = {"conflicts": []}
    try:
        manifest, report = prepare(batch, ids, cfg)
        if not report["conflicts"]:
            spec, = manifest["packages"]
            report["observations"] = _observations(batch, spec)
            instantiate(batch, [canonical_guid(spec["actor"])], manifest)
            return manifest, report
    except ValueError as exc:
        report["conflicts"].append({"code": "template_invalid", "field": "template", "message": str(exc)})
    raise PendingDecisions(report, batch.refs.path)
