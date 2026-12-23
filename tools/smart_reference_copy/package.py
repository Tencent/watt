"""Deterministic, additive package planning. No editor or filesystem writes."""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import re
from uuid import UUID, uuid5
import xml.etree.ElementTree as ET

import soundfile as sf

from ..check_streaming import authoring, wwu_apply
from ..check_streaming.transaction import _directories, _regular, project_transaction, TransactionError
from ..check_streaming.wwu_apply import bind_plan
from ..check_streaming.wwu_writer import indentation, insertion, locate_definitions
from ..wwu_index import ACTOR, EVENTS, BANKS, _read, _xml, section_tag, uncached_reads
from ..wwu_profiles import actor_type
from ..wwu_references import open_references
from ..wwu_request import canonical_guid, validate_request
from ..utils import ToolResult


SHARED_TYPES = {"Conversion": {"Conversion"}, "OutputBus": {"Bus", "AuxBus"},
                "Attenuation": {"Attenuation"}, "ControlInput": {"GameParameter"}}
PLAYABLE = {"Sound", "ActorMixer", "PropertyContainer", "RandomSequenceContainer", "BlendContainer"}
# Project header checks remain mandatory. A new readable schema must also
# pass the independent clone and generate round trips before enabling each.
PACKAGE_SCHEMAS = {
    "clone": {"80", "89", "94", "97", "103", "110", "119", "123", "133", "139"},
    "wizard": {"80", "89", "94", "97", "103", "110", "119", "123", "133", "139"},
    "generate": {"80", "89", "94", "97", "103", "110", "119", "123", "133", "139"},
}
# Keep a separate gate for grouped recordings and repeated Bank inclusions.
# Certify both with scripts/verify_recording_variants.py before extending it.
VARIANT_SCHEMAS = frozenset({"80", "89", "94", "97", "103", "110", "119", "123", "133", "139"})


def require(condition, message):
    if not condition:
        raise ValueError(message)


def one(rows, label):
    if len(rows) != 1:
        raise ValueError(f"Expected exactly one {label}, found {len(rows)}.")
    return rows[0]


def name(value):
    require(isinstance(value, str) and re.fullmatch(r"[\w][\w .()-]{0,150}", value)
            and not value.endswith((" ", ".")) and not PureWindowsPath(value).is_reserved(),
            f"Invalid object or file name: {value!r}")
    return value


def checked_ids(values):
    require(isinstance(values, list) and values and all(isinstance(v, str) for v in values),
            "A nonempty GUID list is required.")
    ids = [canonical_guid(key) for key in values]
    require(len(set(ids)) == len(ids), "Duplicate package target.")
    return ids


def keys(data, allowed, required):
    require(isinstance(data, dict) and set(required) <= set(data) <= set(allowed),
            f"Required fields: {sorted(required)}. Allowed fields: {sorted(allowed)}.")


def _unique_fields(pairs):
    require(len(dict(pairs)) == len(pairs), "Duplicate field in package manifest.")
    return dict(pairs)


def _indent_node(elem, indent: str, step: str, nl: str) -> None:
    """Indent container tag boundaries without altering leaf text (e.g. multi-line Comment)."""
    if len(elem) > 0:
        child_indent = indent + step
        if not elem.text or not elem.text.strip():
            elem.text = nl + child_indent
        for idx, child in enumerate(elem):
            _indent_node(child, child_indent, step, nl)
            child.tail = nl + (child_indent if idx + 1 < len(elem) else indent)


def add_children(data, additions):
    """Append only to the direct ChildrenList, retaining unrelated XML byte-for-byte."""
    tags = locate_definitions(data, {guid: kind for guid, (kind, _) in additions.items()})
    edits = []
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    nl_str = newline.decode("ascii")
    for guid, (_, nodes) in additions.items():
        parent = tags[guid]
        children = [child for child in parent.children if child.name == "ChildrenList"]
        point = one(children, "ChildrenList") if children else parent
        before = (
            None
            if children
            else next(
                (child for child in parent.children if child.name not in ("Comment", "PropertyList", "ReferenceList")),
                None,
            )
        )
        where = before.start if before else point.close_start
        anchor_indent = indentation(data, where)
        if point.self_closing:
            parent_indent = indentation(data, point.start)
            base_indent_bytes = (parent_indent or b"") + b"\t" if parent_indent is not None else None
        elif anchor_indent is None:
            base_indent_bytes = None
        else:
            base_indent_bytes = anchor_indent if before else anchor_indent + b"\t"
        node_depth = int(not children)
        node_indent = (
            (base_indent_bytes + b"\t" * node_depth).decode("utf-8", errors="replace")
            if base_indent_bytes is not None
            else None
        )
        lines = []
        if not children:
            lines.append((0, b"<ChildrenList>"))
        for node in nodes:
            node.tail = None
            if node_indent is not None:
                _indent_node(node, node_indent, "\t", nl_str)
            lines.append((node_depth, ET.tostring(node, encoding="utf-8")))
        if not children:
            lines.append((0, b"</ChildrenList>"))
        edits.append(insertion(data, point, before, lines, b"\t", newline))
    for start, end, change in sorted(edits, reverse=True):
        data = data[:start] + change + data[end:]
    return data


class Package:
    def __init__(self, refs):
        self.refs = refs
        self.root = refs.path.parent
        self.folders = {folder for section in refs.units for folder in refs._folders(section)}
        self.used, self.shorts = refs.reserved_ids()
        self.physical_roots = {n.get("ID", "").upper()
                               for n in refs.project.findall("PhysicalFolderList/PhysicalFolder/WorkUnit")}
        self.namespace = UUID(refs.project.get("ID") or refs.project_hash[:32])
        self.inputs = {str(p): h for p, h in refs.digests().items()}
        self.inputs[str(refs.path)] = refs.project_hash
        self.candidates = {}
        self.additions = defaultdict(dict)
        self.nested = {}
        self.audio_size = 0
        self.global_names = {(kind, obj["name"].casefold()) for kind in ("Event", "SoundBank")
                             for obj in refs.by_type(kind)}
        self.changes = []
        self.sources = []
        self.shared = set()
        self.shared_media = set()
        self.media_ids = {}
        self.mapping = {}
        self.expected = {}
        self.created = {}
        self.destinations = {}
        self.inclusions = defaultdict(list)

    def allocate(self, key):
        guid = "{" + str(uuid5(self.namespace, "WATT/1/" + key)).upper() + "}"
        require(guid not in self.used, f"Already exists or generated GUID conflict: {guid}")
        self.used.add(guid)
        return guid

    def short(self, guid):
        value = int(sha256(guid.encode()).hexdigest()[:8], 16) & 0x3fffffff
        while not value or value in self.shorts:
            value = (value + 1) & 0x3fffffff
        self.shorts.add(value)
        return str(value)

    def lookup(self, guid, section, tags):
        require(isinstance(guid, str), "Expected an object GUID.")
        key = canonical_guid(guid)
        row = one(self.refs.objects([key]), f"definition of {key}")
        # Authoring silently assigns a different GUID to a standalone WWU
        # when it duplicates the physical root's project identity.
        require(row["work_unit_id"] not in self.physical_roots,
                f"Work Unit GUID collides with a physical project root: {row['work_unit_id']}")
        require(row["type"] in tags and row["hierarchy"] == section and row["path"],
                f"Unsupported or unresolved {section} object: {key}")
        return row

    def element(self, guid):
        node = self.refs.elements([guid]).get(guid)
        require(node is not None, f"Unresolved template object: {guid}")
        return deepcopy(node)

    def target(self, section, parent, unit_name=None):
        tags = {"WorkUnit", "Folder"} | ({actor_type(self.refs.schema)} if section == ACTOR else set())
        row = self.lookup(parent, section, tags)
        if unit_name is None:
            return row
        unit_name = name(unit_name)
        key = self.allocate("unit/" + section + "/" + unit_name)
        path = Path(row["work_unit"]).with_name(unit_name + ".wwu")
        self.check_new(path)
        self.append(row, ET.Element("WorkUnit", Name=unit_name, ID=key, PersistMode="Reference"))
        owner = self.refs.units[section][row["work_unit_id"]]
        root_id = owner.root_id if owner.mode == "Nested" else row["work_unit_id"]
        doc = ET.Element(
            "WwiseDocument", Type="WorkUnit", ID=key, SchemaVersion=self.refs.schema, RootDocumentID=root_id
        )
        unit = ET.SubElement(ET.SubElement(doc, section_tag(section, self.refs.schema)), "WorkUnit", Name=unit_name,
                             ID=key, OwnerID=row["id"], PersistMode="Nested")
        self.nested[path] = (doc, ET.SubElement(unit, "ChildrenList"))
        self.created[key] = ("WorkUnit", unit_name, key)
        self.expected[key] = (row["id"], key)
        return dict(id=key, work_unit=str(path), work_unit_id=key, type="WorkUnit",
                    hierarchy=section, path=row["path"] + "\\" + unit_name)

    def check_new(self, path):
        _directories(path.parent)
        require(path.is_relative_to(self.root) and path.resolve() == path,
                f"Invalid destination: {path}")
        require(not path.exists() and not path.is_symlink() and path not in self.candidates
                and path not in self.nested, f"Destination already exists: {path}")

    def append(self, parent, node):
        key = parent["id"]
        path = Path(parent["work_unit"])
        if key not in self.destinations:
            self.destinations[key] = {r["name"].casefold() for r in self.refs.children([key])}
        label = name(node.get("Name"))
        require(label.casefold() not in self.destinations[key], f"Sibling already exists: {label}")
        self.destinations[key].add(label.casefold())
        if path in self.nested:
            self.nested[path][1].append(node)
        else:
            self.additions[path].setdefault(key, (parent["type"], []))[1].append(node)
        for obj in node.iter():
            if obj.tag in ("Event", "SoundBank"):
                pair = obj.tag, name(obj.get("Name")).casefold()
                require(pair not in self.global_names, f"Global name already exists: {pair}")
                self.global_names.add(pair)
            if obj.tag in ("File", "MediaID", "ObjectRef", "ActiveSource", "ItemRef") or "ID" not in obj.attrib:
                continue
            guid = obj.get("ID")
            require(guid not in self.created, f"Duplicate candidate definition: {guid}")
            self.created[guid] = (obj.tag, obj.get("Name", ""), parent["work_unit_id"])
            if obj.tag in ("Curve", "RTPC", "Modifier", "Attenuation"):
                continue
            self.changes.append({"guid": guid, "property": "Create " + obj.tag, "scope": parent["path"],
                                 "old_value": None, "target_value": obj.get("Name") or obj.tag,
                                 "work_unit": str(path)})
        if node.tag != "WorkUnit":
            self.expected[node.get("ID")] = (parent["id"], parent["work_unit_id"])

    def include_folder(self, guid, folder, destination):
        """Reuse a Bank only by explicit GUID. Keep its own comment, filters and old inclusions."""
        require(self.refs.schema in VARIANT_SCHEMAS, f"Unverified Bank reuse schema {self.refs.schema}.")
        bank = self.lookup(guid, BANKS, {"SoundBank"})
        node = self.element(bank["id"])
        existing = one(node.findall("ObjectInclusionList"), "Bank inclusion list")
        require(not node.findall("ObjectExclusionList/*") and not node.findall("GameSyncExclusionList/*")
                and all(x.tag == "ObjectRef" and x.get("Origin") == "Manual" and x.get("Filter") == "7"
                        and len(x) == 0 for x in existing), "Unsupported Bank filters or exclusions.")
        require(not self.refs.issues([bank["id"]]), "Bank has unresolved references.")
        entry = {"Name": name(folder.get("Name")), "ID": canonical_guid(folder.get("ID")),
                 "WorkUnitID": destination["work_unit_id"], "Origin": "Manual", "Filter": "7"}
        require(folder.tag == "Folder" and destination["hierarchy"] == EVENTS, "Invalid Bank inclusion.")
        current = self.inclusions[bank["id"]]
        require(not any(r["ID"] == entry["ID"] for r in current), "Duplicate folder inclusion.")
        current.append(entry)
        self.changes.append({"guid": bank["id"], "property": "Include Event folder",
                             "scope": bank["path"], "old_value": None, "target_value": entry["Name"],
                             "target_guid": entry["ID"], "work_unit": bank["work_unit"]})

    def file_input(self, path):
        require(path.is_absolute(), f"Use an absolute input file path: {path}")
        _directories(path.parent)
        _regular(path)
        data, digest = _read(path)
        if str(path) in self.inputs:
            require(self.inputs[str(path)] == digest, f"Input changed: {path}")
        self.inputs[str(path)] = digest
        return data

    def new_audio(self, wav, label):
        require(isinstance(wav, str) and wav.lower().endswith(".wav"), "Expected a WAV path.")
        path = Path(wav)
        data = self.file_input(path)
        self.audio_size += len(data)
        require(self.audio_size <= 512 * 1024 * 1024, "Split packages above 512 MiB into smaller batches.")
        info = sf.info(BytesIO(data))
        require(info.format in ("WAV", "WAVEX") and info.frames > 0, f"Invalid WAV: {path}")
        dest = self.root / "Originals" / "SFX" / (name(label) + ".wav")
        require(self.refs.originals == dest.parent.parent, "Custom Originals roots are unsupported.")
        self.check_new(dest)
        require(not self.refs.sources_for_paths([str(dest)]), f"An existing source references {dest}.")
        self.candidates[dest] = (None, data)
        self.sources.append({"input": str(path), "path": str(dest), "sha256": self.inputs[str(path)],
                             "channels": info.channels, "frames": info.frames})

    def finish(self):
        for path, entries in self.additions.items():
            raw = self.file_input(path)
            self.candidates[path] = (raw, add_children(raw, entries))
        for guid, entries in self.inclusions.items():
            row = self.lookup(guid, BANKS, {"SoundBank"})
            path = Path(row["work_unit"])
            raw = self.file_input(path)
            data = self.candidates.get(path, (None, raw))[1]
            bank = locate_definitions(data, {guid: "SoundBank"})[guid]
            target = one([tag for tag in bank.children if tag.name == "ObjectInclusionList"], "inclusion list")
            lines = []
            for entry in entries:
                require(self.created.get(entry["ID"]) == ("Folder", entry["Name"], entry["WorkUnitID"]),
                        "Bank inclusion does not match the generated Event folder.")
                lines.append((0, ET.tostring(ET.Element("ObjectRef", entry), encoding="utf8", xml_declaration=False)))
            first, last, change = insertion(data, target, None, lines, b"\t", b"\r\n" if b"\r\n" in data else b"\n")
            self.candidates[path] = (raw, data[:first] + change + data[last:])
        for path, (doc, _) in self.nested.items():
            ET.indent(doc, space="\t")
            self.candidates[path] = (None, ET.tostring(doc, encoding="utf-8", xml_declaration=True))
        for path, (_, data) in self.candidates.items():
            if path.suffix.lower() == ".wwu":
                _xml(data, path)
        require(self.changes, "Nothing selected for package creation.")

    def verify_refs(self, roots):
        external = defaultdict(set)
        for root in roots:
            roles = {link: ref.get("Name") for ref in root.iter("Reference") for link in ref.findall("ObjectRef")}
            roles.update({link: "Inclusion" for link in root.iterfind(".//ObjectInclusionList/ObjectRef")})
            for ref in root.iter("ObjectRef"):
                key = ref.get("ID", "").upper()
                role = roles.get(ref)
                if key in self.created:
                    tag, label, unit = self.created[key]
                    allowed = {"Target": PLAYABLE, "Inclusion": {"Event", "Folder"}}
                    require(tag in allowed.get(role, ()) and (label, unit) == (ref.get("Name"), ref.get("WorkUnitID")),
                            f"Unresolved internal link: {key}")
                else:
                    require(role in SHARED_TYPES, f"Unsupported or external package link: {role}.")
                    external[key].add((role, ref.get("Name"), ref.get("WorkUnitID")))
        rows = defaultdict(list)
        for row in self.refs.objects(list(external)):
            rows[row["id"]].append(row)
        for key, expected in external.items():
            row = one(rows[key], f"external reference {key}")
            require(row["path"] and all(row["type"] in SHARED_TYPES[role] and
                    (label, unit) == (row["name"], row["work_unit_id"]) for role, label, unit in expected),
                    f"Invalid external reference: {key}")
            self.shared.add(key)


def snapshot(params, cancelled):
    cfg = params["tool_params"]
    ids = checked_ids(params["target"]["ids"])
    with open_references(cfg["project_file"], cancelled) as refs:
        require(refs.schema in PACKAGE_SCHEMAS.get(cfg["mode"], ()),
                f"Package {cfg['mode']} has not been verified for schema {refs.schema}. Use read-only analysis.")
        batch = Package(refs)
        wizard = None
        if cfg["mode"] == "wizard":
            from .recordings import prepare_recordings
            manifest, wizard = prepare_recordings(batch, ids, cfg)
        elif cfg["mode"] == "generate":
            from .voice_template import instantiate
            contents = batch.file_input(Path(cfg["manifest_file"]))
            manifest = json.loads(contents.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
            instantiate(batch, ids, manifest)
        elif cfg["mode"] == "clone":
            from .clone import clone
            clone(batch, ids, cfg)
        else:
            raise ValueError("Unsupported package mode.")
        try:
            batch.finish()
            roots = [node for by_id in batch.additions.values() for _, nodes in by_id.values() for node in nodes]
            roots.extend(doc for doc, _ in batch.nested.values())
            batch.verify_refs(roots)
        except ValueError as exc:
            if wizard is None:
                raise
            from .recordings import PendingDecisions
            wizard["conflicts"].append({"code": "verification_failed", "field": "references", "message": str(exc)})
            raise PendingDecisions(wizard, refs.path) from exc
        files = [{"path": str(path), "action": "create" if orig is None else "append",
                  "sha256": sha256(data).hexdigest()} for path, (orig, data) in batch.candidates.items()]
        plan = {"tool": "smart_reference_copy", "backend": "wwu", "project_file": str(refs.path),
                "mode": cfg["mode"], "options": cfg, "files": files, "changes": batch.changes,
                "coverage": [{"guid": c["guid"], "name": c["target_value"], "status": "needs_fix",
                              "work_unit": c["work_unit"]} for c in batch.changes],
                "media": batch.sources, "shared": sorted(batch.shared), "mapping": batch.mapping,
                "shared_media": sorted(batch.shared_media), "media_ids": batch.media_ids,
                "summary": {"files": len(files), "created_files": sum(f["action"] == "create" for f in files),
                            "objects": len(batch.changes), "new_wavs": len(batch.sources)}}
        if batch.inclusions:
            plan["reused_banks"] = dict(batch.inclusions)
            plan["summary"].update(objects=sum(c["guid"] in batch.created for c in batch.changes),
                                   bank_inclusions=sum(len(x) for x in batch.inclusions.values()))
        if wizard is not None:
            plan.update(wizard=wizard, manifest=manifest)
            # Bind exact names (including unnamed Actions), ownership and retargeted Play links.
            nodes = {n.get("ID"): n for root in roots for n in root.iter()
                     if n.get("ID") in batch.created and n.tag == batch.created[n.get("ID")][0]}
            plan["generated_objects"] = [
                {"id": guid, "type": kind, "name": label, "work_unit_id": unit,
                 "parent": batch.expected.get(guid, (None,))[0],
                 **({"target": nodes[guid].find("ReferenceList/Reference[@Name='Target']/ObjectRef").get("ID")}
                    if kind == "Action" else {})}
                for guid, (kind, label, unit) in batch.created.items()
            ]
            plan["operations"] = {
                "create": [row["guid"] for row in batch.changes if row["guid"] in batch.created],
                "reuse": sorted(set(batch.inclusions) | batch.shared), "move": [],
            }
        return bind_plan("reference-package-1", batch, plan, batch.inputs, ids)


def validate_package(params):
    result = validate_request(params, can_write=True)
    if not result[0] or params["behavior"].get("recover"):
        return result
    cfg = params["tool_params"]
    try:
        keys(params, {"target", "tool_params", "behavior", "output", "timeout_sec", "output_all"}, set())
        keys(params["behavior"], {"backend", "dry_run", "apply_fix", "auto_export", "plan_id"}, set())
        keys(params["target"], {"mode", "ids"}, {"mode", "ids"})
        ids = checked_ids(params["target"]["ids"])
        if cfg["mode"] == "wizard":
            from .recordings import validate
            validate(cfg, ids)
        elif cfg["mode"] == "generate":
            fields = {"mode", "project_file", "manifest_file"}
            keys(cfg, fields, fields)
            require(isinstance(cfg["manifest_file"], str) and Path(cfg["manifest_file"]).is_absolute(),
                    "Provide an absolute manifest_file path.")
        else:
            scopes = {"event_scope_ids", "bank_scope_ids"}
            fields = {"mode", "project_file", "search", "replace"} | scopes
            optional = {role + ending for role in ("actor", "event", "bank") for ending in ("_parent_path", "_unit")}
            keys(cfg, fields | optional, fields)
            for key in scopes:
                checked_ids(cfg[key])
            require(all(isinstance(cfg[k], str) and cfg[k].strip() for k in set(cfg) - scopes)
                    and cfg["replace"] != cfg["search"], "Provide distinct, non-empty search and replace strings.")
    except ValueError as exc:
        return False, str(exc)
    return True, ""


def _verify_files(batch, expected, cancelled):
    work_units = {p for folder in batch.folders for p in folder.iterdir() if p.suffix.lower() == ".wwu"}
    expected_units = {Path(path) for path in expected if Path(path).parent in batch.folders
                      and Path(path).suffix.lower() == ".wwu"}
    require(work_units == expected_units, "Work Unit inventory changed.")
    for filename, digest in expected.items():
        if cancelled():
            raise InterruptedError("Package cancelled.")
        path = Path(filename)
        require(_read(path)[1] == digest, f"Input changed: {filename}")


def _verify_created(project, batch, cancelled):
    ids = [row["guid"] for row in batch.changes if row["guid"] in batch.created]
    with open_references(project, cancelled) as refs:
        issues = refs.issues(ids + list(batch.inclusions))
        for guid, entries in batch.inclusions.items():
            bank = refs.elements([guid]).get(guid)
            require(bank is not None and bank.tag == "SoundBank", "Reused Bank missing after write.")
            saved = [item.attrib for item in bank.findall("ObjectInclusionList/ObjectRef")]
            require(all(saved.count(item) == 1 for item in entries), "Bank inclusion read-back failed.")
        require(not issues, f"Invalid references after creation: {issues[:2]}")
        rows = refs.objects(ids)
        require(len(rows) == len(ids), "Not all approved objects were created.")
        for row in rows:
            key = row["id"]
            require(row["path"] and batch.created[key] == (row["type"], row["name"], row["work_unit_id"]),
                    f"Read-back differs for {key}.")
            if key in batch.expected:
                require(batch.expected[key] == (row["parent"], row["work_unit_id"]),
                        f"Incorrect parent for {key}.")


def _apply(project, params, cancelled):
    def guard():
        authoring.ensure_project_closed(project)

    with uncached_reads(), project_transaction(project, verify_guard=guard) as tx:
        if tx.recovery["status"] != "none":
            raise TransactionError("Recovered a previous transaction. Preview the package again.",
                                   details={"reason": "preview_required"})
        result = snapshot(params, cancelled)
        batch, plan = result.facts, result.plan
        require(plan["plan_id"] == params["behavior"]["plan_id"], "Stale package. Create a new preview.")
        expected = {**batch.inputs, **{f["path"]: f["sha256"] for f in plan["files"]}}

        def preflight():
            _verify_files(batch, batch.inputs, cancelled)
            guard()

        def verify():
            _verify_created(project, batch, cancelled)
            _verify_files(batch, expected, cancelled)
            guard()

        plan["transaction"] = tx.commit(batch.candidates, package=True, is_cancelled=cancelled,
                                        verify_inputs=preflight, verify_result=verify)
        plan["verification"] = {"changes_verified": len(batch.changes), "remaining_changes": 0,
                                "work_units_written": len(batch.candidates) - len(batch.sources),
                                "media_verified": len(batch.sources) + len(batch.shared_media)}
        return result


def run_package(tool, params, context):
    from .recordings import PendingDecisions
    project = Path(params["tool_params"]["project_file"]).absolute()
    writing = bool(params["behavior"].get("apply_fix"))
    if writing:
        policy = getattr(context, "permission_policy", None)
        if policy is None:
            return ToolResult(False, "Package writes require confirmed write and filesystem permissions.")
        policy.require_write("Create the approved Wwise package.")
        policy.require_filesystem("Write Work Units, new Originals and a recovery journal.")
    try:
        if params["behavior"].get("recover"):
            recovery = wwu_apply.recover(project)
            return ToolResult(True, f"WWU recovery: {recovery['status']}.",
                              plan={"backend": "wwu", "project_file": str(project), "recovery": recovery})
        result = _apply(project, params, tool.is_cancelled) if writing else snapshot(params, tool.is_cancelled)
        plan = result.plan
        counts = plan["summary"]
        action = "verified" if writing else "preview"
        message = (f"WWU {plan['mode']} {action}: {counts['objects']} objects, "
                   f"{counts['files']} files, {counts['new_wavs']} new WAVs.")
        if counts.get("bank_inclusions"):
            message += f" {counts['bank_inclusions']} folder inclusion(s) in existing Banks."
        return ToolResult(True, message, plan["changes"], plan=plan, can_fix=not writing,
                          headers=["GUID", "Operation", "Name", "Work Unit"],
                          row_func=lambda c: [c["guid"], c["property"], c["target_value"], c["work_unit"]],
                          filename_base="ReferencePackage")
    except PendingDecisions as exc:
        return ToolResult(False, str(exc), plan=exc.plan, can_fix=False)
    except TransactionError as exc:
        return ToolResult(False, str(exc), plan=exc.as_plan(project))
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        return ToolResult(False, str(exc), plan={"backend": "wwu", "changes": []})
