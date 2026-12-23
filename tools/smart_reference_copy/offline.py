"""Read-only saved reference preview. Never mint, write or approve new object IDs."""
from collections import Counter, defaultdict
from pathlib import Path

from ..utils import ToolResult
from ..wwu_index import ACTOR, BANKS, EVENTS
from ..wwu_profiles import actor_type
from ..wwu_request import canonical_guid, validate_request


PARENTS = {ACTOR: "actor_parent_path", EVENTS: "event_parent_path", BANKS: "bank_parent_path"}
SCOPE_KEYS = {EVENTS: "event_scope_ids", BANKS: "bank_scope_ids"}
OPTIONS = {*PARENTS.values(), "search", "replace", "mode", "bank_scope", "project_file"}
SCOPES = ("direct", "folders")


def validate_saved(params):
    ok, error = validate_request(params, can_write=False)
    if not ok:
        return False, error
    behavior = params["behavior"]
    options = params["tool_params"]
    for prefix, mapping, names in (
        ("", params, {"target", "tool_params", "behavior", "output", "timeout_sec", "output_all"}),
        ("target.", params["target"], {"mode", "ids"}),
        ("behavior.", behavior, {"backend", "dry_run", "apply_fix", "auto_export"}),
        ("tool_params.", options, OPTIONS.union(SCOPE_KEYS.values())),
    ):
        for key in mapping.keys() - names:
            return False, f"Unsupported read-only WWU parameter: {prefix}{key}"
    ids = params["target"]["ids"]
    if len(set(map(canonical_guid, ids))) != len(ids):
        return False, "Duplicate target GUIDs."
    if any(not isinstance(options[k], str) for k in options.keys() & OPTIONS):
        return False, "WWU reference scan options must be strings."
    for key in SCOPE_KEYS.values():
        if key not in options:
            continue
        values = options[key]
        try:
            if (isinstance(values, list) and values and all(isinstance(v, str) for v in values)
                    and len(set(map(canonical_guid, values))) == len(values)):
                continue
        except (ValueError, AttributeError, TypeError):
            pass
        return False, f"{key} must contain unique object GUIDs."
    if "bank_scope_ids" in options and "bank_scope" in options:
        return False, "Specify either bank_scope_ids or bank_scope."
    if options.get("mode", "scan") not in ("scan", "analyze"):
        return False, "WWU mode must be scan or analyze."
    if options.get("bank_scope", "direct") not in SCOPES:
        return False, "WWU bank_scope must be direct or folders."
    for hierarchy, key in PARENTS.items():
        path = options.get(key)
        if path and (not path.startswith("\\" + hierarchy + "\\") or "/" in path
                     or any(not s.strip() or s in (".", "..") for s in path[1:].split("\\"))):
            return False, f"Invalid {key} destination in {hierarchy}."
    if options.get("replace") and not options.get("search"):
        return False, "Specify search for replacement."
    if any(c in options.get("replace", "") for c in "\\/"):
        return False, "Replacement text cannot contain path separators."
    return True, ""


def _by_id(rows):
    return {row["id"]: row for row in rows}


def _walk(objects, guid):
    """Return the known portion of an ancestry chain, including the object."""
    visited = set()
    while guid in objects:
        if guid in visited:
            raise ValueError(f"Cyclic parent chain at {guid}")
        visited.add(guid)
        yield guid
        guid = objects[guid]["parent"]


def _manual(edge):
    return (edge["status"] == "ok" and edge["filter"] == 7
            and edge["origin"] == "Manual")


def _index_by_source(edges):
    grouped = defaultdict(list)
    for edge in edges:
        grouped[edge["source"]].append(edge)
    return grouped


class _Scope:
    """Follow only the chosen direction. Reverse lookup cannot pull in peer subtrees."""

    def __init__(self, refs):
        self.refs = refs
        self.objects = {}
        self.issues = []
        self.matches = []
        self.partial = set()

    def problem(self, guid, reason, status="unverified", **details):
        self.issues.append(dict(guid=guid, reason=reason, status=status, **details))

    def expand(self, roots):
        if roots:
            self.objects.update(_by_id(roots))
            self.objects.update(_by_id(self.refs.descendants([r["id"] for r in roots])))

    def of_type(self, kind):
        return [key for key, obj in self.objects.items() if obj["type"] == kind]

    def select_directory(self, hierarchy, values, coverage):
        ids = list(map(canonical_guid, values))
        rows = self.refs.objects(ids)
        by_id = _by_id(rows)
        counts = Counter(row["id"] for row in rows)
        leaf = "Event" if hierarchy == EVENTS else "SoundBank"
        for guid in ids:
            coverage.append(dict(guid=guid, status="resolved", scope=SCOPE_KEYS[hierarchy]))
            obj = by_id.get(guid)
            if counts[guid] != 1:
                self.problem(guid, "missing_or_ambiguous_root")
            elif obj["hierarchy"] != hierarchy or obj["type"] not in ("Folder", "WorkUnit", leaf):
                self.problem(guid, "wrong_scope_category", "conflict")
        if not self.issues:
            self.expand(rows)

    def from_banks(self):
        # Expand only explicit manual full inclusions. Exclusions apply to one
        # Bank, not to the union of all the requested Banks.
        banks = self.of_type("SoundBank")
        outgoing = self.refs.outgoing(banks)
        excluded = _index_by_source(e for e in outgoing if e["kind"] == "exclusion")
        included = [e for e in outgoing if e["kind"] == "inclusion" and _manual(e)]
        owners = defaultdict(set)
        for edge in included:
            owners[edge["target"]].add(edge["source"])
        if not owners:
            return
        roots = [row for row in self.refs.objects(list(owners)) if row["hierarchy"] in (ACTOR, EVENTS)]
        ids = [row["id"] for row in roots]
        tree = _by_id([*roots, *self.refs.descendants(ids)])
        ancestors = {**_by_id(self.refs.ancestors(ids)), **tree}
        blocked = {bank: {e["target"] for e in rows} for bank, rows in excluded.items()}
        for guid, obj in tree.items():
            branch = set(_walk(ancestors, guid))
            if any(branch.isdisjoint(blocked.get(bank, ()))
                   for owner in branch & owners.keys() for bank in owners[owner]):
                self.objects[guid] = obj

    def from_events(self):
        actions = self.of_type("Action")
        edges = self.refs.outgoing(actions, kind="action")
        # Other action types may address non-actor objects. These stay shared.
        ids = {edge["target"] for edge in edges if edge["status"] == "ok"}
        self.expand([row for row in self.refs.objects(sorted(ids)) if row["hierarchy"] == ACTOR])

    def from_actors(self):
        ids = [key for key, obj in self.objects.items() if obj["hierarchy"] == ACTOR]
        hits = self.refs.incoming(ids, kind="action")
        actions = self.refs.objects(sorted({edge["source"] for edge in hits}))
        events = self.refs.objects(sorted({action["parent"] for action in actions if action["parent"]}))
        self.expand([obj for obj in events if obj["type"] == "Event"])

    def find_banks(self, bank_scope):
        # Report implicit Folder matches even in direct mode. The default must
        # not grow a copy to include work units that happen to share a path.
        ids = set(self.objects)
        tree = {**_by_id(self.refs.ancestors(sorted(ids))), **self.objects}
        links = self.refs.incoming(sorted(tree), kind="inclusion")
        if not links:
            return
        banks = _by_id(self.refs.objects(sorted({e["source"] for e in links})))
        exclusions = _index_by_source(self.refs.outgoing(sorted(banks), kind="exclusion"))
        branches = defaultdict(set)
        for guid in ids:
            for owner in _walk(tree, guid):
                branches[owner].add(guid)

        for edge in links:
            key, target = edge["source"], edge["target"]
            direct = target in ids
            blocked = {row["target"] for row in exclusions[key]}
            matches = branches[target]
            excluded = set().union(*(branches[b] for b in blocked))
            usable = matches - excluded
            selected = bool(usable) and (direct or bank_scope == "folders")
            self.matches.append(dict(edge, via="direct" if direct else "folder", selected=selected,
                                     matched=len(matches), excluded=len(matches) - len(usable)))
            if not selected:
                continue
            if key not in banks:
                self.problem(key, "unknown_bank")
                continue
            self.objects[key] = banks[key]
            if not direct and _manual(edge):
                self._include_folder(tree[target], ids, key)

    def _include_folder(self, parent, ids, bank):
        # Only an entire Event folder can be redirected as a folder. Partial
        # matches remain evidence, never implicit permission to copy siblings.
        guid = parent["id"]
        if parent["hierarchy"] == EVENTS and parent["type"] == "Folder":
            branch = self.refs.descendants([guid])
            if all(row["id"] in ids or row["type"] == "Folder" for row in branch):
                self.objects[guid] = parent
                self.objects.update(_by_id(branch))
                return
        self.partial.add((bank, guid))

    def references(self):
        for guid, obj in self.objects.items():
            if obj.get("path_issue"):
                self.problem(guid, "unverified_owner", detail=obj["path_issue"])
        for problem in self.refs.issues(sorted(self.objects)):
            if "kind" not in problem:
                status = "conflict" if problem["status"] == "ambiguous" else "unverified"
                self.problem(problem["source"], problem["reason"], status)
        edges = self.refs.outgoing(sorted(self.objects))
        targets = _by_id(self.refs.objects(sorted({e["target"] for e in edges if e["target"]})))
        resolved = []
        for edge in edges:
            source, target = edge["source"], edge["target"]
            dest = targets.get(target, {})
            disposition = "remap" if target in self.objects else "shared"
            reason = ""
            if edge["status"] == "no_target":
                disposition = "no_target"
            elif edge["status"] != "ok" or not dest:
                reason = edge.get("reason") or (edge["status"] if edge["status"] != "ok" else "missing")
            elif dest.get("path_issue"):
                reason = "unverified_owner"
            elif (source, target) in self.partial:
                reason = "partial_folder"
            elif edge["kind"] == "inclusion" and not _manual(edge):
                reason = "unsupported_inclusion"
            elif edge["kind"] == "exclusion" and (edge["filter"] not in (None, 7)
                                                   or edge["origin"] not in ("", "Manual", None)):
                reason = "unsupported_exclusion"
            if reason:
                disposition = "conflict" if edge["status"] in ("ambiguous", "wrong_work_unit") else "unverified"
                self.problem(source, reason, disposition, target=target, kind=edge["kind"])
            resolved.append(dict(edge, disposition=disposition, reason=reason,
                                 target_path=dest.get("path", ""), target_work_unit=dest.get("work_unit", ""),
                                 source_path=self.objects[source]["path"]))
        return resolved

    def changes(self, options):
        parents = {h: options.get(key, "") for h, key in PARENTS.items()}
        provided = {p for p in parents.values() if p}
        by_path = defaultdict(list)
        for parent in self.refs.by_paths(sorted(provided)) if provided else []:
            by_path[parent["path"].casefold()].append(parent)
        for path in provided:
            hits = by_path[path.casefold()]
            if len(hits) != 1 or hits[0]["type"] not in ("Folder", "WorkUnit", actor_type(self.refs.schema)):
                self.problem("", "invalid_destination", "conflict", path=path)
            elif hits[0]["id"] in self.objects:
                self.problem(hits[0]["id"], "destination_in_scope", "conflict", path=path)

        search = options.get("search", "")
        names = {key: row["name"].replace(search, options.get("replace", "")) if search else row["name"]
                 for key, row in self.objects.items()}
        rows, paths = [], defaultdict(list)
        named = defaultdict(list)
        for guid, obj in sorted(self.objects.items(), key=lambda p: (p[1]["path"], p[0])):
            hierarchy = obj["hierarchy"]
            parent = parents[hierarchy]
            parts = [names[key] for key in _walk(self.objects, guid)]
            target = "\\".join([parent, *reversed(parts)]) if parent else ""
            row = dict(guid=guid, category=hierarchy, type=obj["type"], name=obj["name"],
                       path=obj["path"], work_unit=obj["work_unit"], work_unit_id=obj["work_unit_id"],
                       target_name=names[guid], target_path=target, status="preview")
            rows.append(row)
            # Anonymous Actions and language variants have local identity.
            if obj["type"] in ("Action", "AudioFileSource"):
                continue
            if not names[guid].strip():
                self.problem(guid, "empty_name", "conflict")
            if target:
                paths[target.casefold()].append(row)
                if obj["type"] in ("Event", "SoundBank"):
                    named[obj["type"]].append(row)
        occupied = self.refs.by_paths([v[0]["target_path"] for v in paths.values()]) if paths else []
        existing = {o["path"].casefold() for o in occupied}
        for path, proposed in paths.items():
            if path in existing or len(proposed) > 1:
                for row in proposed:
                    self.problem(row["guid"], "name_collision", "conflict", path=row["target_path"])
        for tag, proposed in named.items():
            reserved = {obj["name"].casefold() for obj in self.refs.by_type(tag)}
            desired = Counter(row["target_name"].casefold() for row in proposed)
            for row in proposed:
                name = row["target_name"].casefold()
                path = row["target_path"].casefold()
                if (name in reserved or desired[name] > 1) and path not in existing and len(paths[path]) == 1:
                    self.problem(row["guid"], "global_name_collision", "conflict", path=row["target_path"])
        return rows


def build_plan(refs, params):
    options = params["tool_params"]
    mode, bank_scope = options.get("mode", "scan"), options.get("bank_scope", "direct")
    ids = [canonical_guid(guid) for guid in params["target"]["ids"]]
    scope = _Scope(refs)
    roots = refs.objects(ids)
    counts = Counter(row["id"] for row in roots)
    coverage = [{"guid": guid, "status": "resolved" if counts[guid] == 1 else "unverified"} for guid in ids]
    for row in coverage:
        if row["status"] != "resolved":
            scope.problem(row["guid"], "missing_or_ambiguous_root")
    categories = {r["hierarchy"] for r in roots}
    for root in roots:
        if (root["hierarchy"] not in PARENTS or root["type"] in ("Action", "AudioFileSource")
                or len(categories) > 1):
            scope.problem(root["id"], "unsupported_or_mixed_roots", "conflict")

    if any(key in options for key in SCOPE_KEYS.values()) and categories != {ACTOR}:
        scope.problem("", "explicit_directories_require_actor_roots", "conflict")
    plan = dict(tool="smart_reference_copy", backend="wwu", mode=mode, read_only=True,
                bank_scope=bank_scope, project_file=str(Path(options["project_file"]).resolve()),
                coverage=coverage, changes=[], references=[], issues=scope.issues, bank_matches=scope.matches)
    for hierarchy, key in SCOPE_KEYS.items():
        if key in options:
            plan[key] = list(map(canonical_guid, options[key]))
            scope.select_directory(hierarchy, options[key], coverage)
    if "bank_scope_ids" in options:
        plan["bank_scope"] = "explicit"
    if not scope.issues:
        category = roots[0]["hierarchy"]
        scope.expand(roots)
        if category == BANKS:
            scope.from_banks()
        if category in (EVENTS, BANKS):
            scope.from_events()
        elif "event_scope_ids" not in options:
            scope.from_actors()
        if category != BANKS and "bank_scope_ids" not in options:
            scope.find_banks(bank_scope)
        plan["references"] = scope.references()
        plan["changes"] = scope.changes(options)
        paths = {row["guid"]: row["target_path"] for row in plan["changes"]}
        for edge in plan["references"]:
            if edge["disposition"] == "remap":
                edge["proposed_target_path"] = paths[edge["target"]]
        if mode == "analyze":
            from .template import analyze
            plan["template"] = analyze(refs, roots, scope.objects, plan["references"], scope.problem)

    by_guid = defaultdict(list)
    for issue in scope.issues:
        by_guid[issue["guid"]].append(issue)
    for row in [*coverage, *plan["changes"]]:
        problems = by_guid[row["guid"]]
        if problems:
            row["status"] = "conflict" if any(e["status"] == "conflict" for e in problems) else "unverified"
            row["reasons"] = sorted({e["reason"] for e in problems})
    kinds = Counter(obj["type"] for obj in scope.objects.values())
    plan["summary"] = {
        "targets": len(ids), "objects": len(plan["changes"]), "types": dict(kinds),
        "events": kinds["Event"], "banks": kinds["SoundBank"], "sounds": kinds["Sound"],
        "references": dict(Counter(edge["disposition"] for edge in plan["references"])),
        "issues": len(scope.issues), "conflicts": sum(e["status"] == "conflict" for e in scope.issues),
        "unverified": sum(e["status"] == "unverified" for e in scope.issues),
    }
    plan["index"] = dict(refs.stats)
    return plan


def review_saved(tool, params):
    from ..wwu_references import open_references
    try:
        with open_references(params["tool_params"]["project_file"], cancelled=tool.is_cancelled) as refs:
            plan = build_plan(refs, params)
            tool._check_cancelled()
    except (OSError, ValueError, RuntimeError) as exc:
        return ToolResult(False, str(exc), plan={"backend": "wwu", "read_only": True})
    info = plan["summary"]
    message = (f"WWU {plan['mode']}: {info['objects']} objects, {info['events']} Events, "
               f"{info['banks']} SoundBanks, {info['issues']} issues. Read only.")
    return ToolResult(not plan["issues"], message, plan["changes"],
                      headers=["Type", "GUID", "Source", "Target", "Work Unit", "Status", "Reason"],
                      row_func=lambda r: [r["type"], r["guid"], r["path"], r["target_path"],
                                          r["work_unit"], r["status"], ", ".join(r.get("reasons", []))],
                      filename_base="SmartReferenceWWU", can_fix=False, plan=plan)
