"""Resolve generated media against the actual SoundBank inclusion scope in a saved project."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from .bank_evidence import name_id, read_bank_evidence
from .check_streaming.event_wwu import action_rows, indexed_events, _walk
from .check_streaming.wwu import resolve_unit
from .wwu_index import ACTOR, BANKS, EVENTS, MUSIC, open_index
from .wwu_request import canonical_guid


def _path(index, hierarchy, uid, suffix):
    prefix, _ = resolve_unit(uid, index.path.parent, index.units[hierarchy], index.links[hierarchy], set(), set())
    return prefix + suffix


def _uint(value):
    text = str(value or "")
    if text.isascii() and text.isdecimal() and len(text) <= 10 and 0 < int(text) <= 0xFFFFFFFF:
        return int(text)
    return None


def _bank_definition(index, evidence):
    name = evidence["bank_name"]
    candidates = index.matches(BANKS, index.named_ids(BANKS, "SoundBank", name))
    if len(candidates) != 1 or len(next(iter(candidates.values()))) != 1:
        raise ValueError(f"Missing or ambiguous SoundBank in the saved project: {name}")
    uid, suffix, node = next(iter(candidates.values()))[0]
    path = _path(index, BANKS, uid, suffix)
    if node.tag != "SoundBank" or node.get("Name", "").casefold() != name.casefold():
        raise ValueError("SoundBank index does not match the saved definition.")
    if evidence["object_path"] and path.casefold() != evidence["object_path"].casefold():
        raise ValueError("SoundBank ObjectPath differs between the manifest and project.")
    bank_id = _uint(node.get("ShortID")) if "ShortID" in node.attrib else name_id(node.get("Name"))
    if bank_id != evidence["bank_id"]:
        raise ValueError("Generated Bank ID differs from the saved SoundBank.")
    if (node.findall("ObjectExclusionList/*") or node.findall("GameSyncExclusionList/*")
            or len(node.findall("ObjectInclusionList")) != 1):
        raise ValueError("Bank exclusions or ambiguous inclusion lists require review in Wwise.")
    refs = node.findall("ObjectInclusionList/*")
    if any(r.tag != "ObjectRef" or r.get("Filter") != "7" or r.get("Origin", "Manual") != "Manual" for r in refs):
        raise ValueError("Only full manual SoundBank inclusions (Filter=7) are supported.")
    return node, path, refs


def _included_events(index, roots, evidence, cancelled):
    events = {canonical_guid(n.get("ID", "")): n for n in indexed_events(index, roots, cancelled)}
    definitions = index.matches(EVENTS, events)
    manifest = {e["name"].casefold(): e for e in evidence["events"]}
    if evidence["manifest"] and len(manifest) != len(events):
        raise ValueError("Included Event count differs between the manifest and saved SoundBank.")
    seen = set()
    for guid, event in events.items():
        if len(definitions[guid]) != 1:
            raise ValueError(f"Ambiguous Event definition: {guid}")
        uid, suffix, _ = definitions[guid][0]
        name = event.get("Name", "")
        path = _path(index, EVENTS, uid, suffix)
        row = manifest.get(name.casefold())
        if evidence["manifest"]:
            if (not row or (row["path"] and row["path"].casefold() != path.casefold())
                    or name.casefold() in seen
                    or row["id"] != name_id(name)):
                raise ValueError(f"Included Event does not match the saved project: {path}")
            row["guid"] = guid
        seen.add(name.casefold())
    return events


def _scope(index, refs, evidence, cancelled):
    # Follow ownership and explicit Action targets, never a project-wide first hit by media ID.
    roots, requests, problems = set(), [], []
    event_ids = {canonical_guid(r.get("ID", "")) for r in refs}
    event_defs = index.matches(EVENTS, event_ids)
    for ref in refs:
        guid = canonical_guid(ref.get("ID", ""))
        unit = canonical_guid(ref.get("WorkUnitID", ""))
        if unit in index.units[EVENTS]:
            if len(event_defs[guid]) != 1 or event_defs[guid][0][0] != unit:
                raise ValueError(f"Unresolved or ambiguous Bank inclusion: {guid}")
            roots.add(guid)
        else:
            requests.append((guid, unit, "", ""))
    events = _included_events(index, roots, evidence, cancelled)
    actions = 0
    for event_id, event in events.items():
        for row, unit in action_rows(event, "all"):
            actions += 1
            if row["status"] == "no_target":
                continue
            if row["reason"] or not unit:
                problems.append(f"{row['event_name']} {row['action_id']}: {row['reason'] or 'missing_target_unit'}")
            elif row["action_type"] == 1:
                requests.append((row["target_id"], unit, event_id, row["action_id"]))

    hierarchies = [ACTOR]
    if any(unit not in index.units[ACTOR] for _, unit, _, _ in requests):
        if MUSIC in index.declared:
            index.refresh(MUSIC)
            hierarchies.append(MUSIC)
    definitions = {h: index.matches(h, {g for g, u, _, _ in requests if u in index.units[h]})
                   for h in hierarchies}
    owners, provenance, expanded = {}, defaultdict(list), {}
    for guid, unit, event_id, action_id in requests:
        if cancelled():
            raise InterruptedError("Bank scan cancelled.")
        matches = [h for h in hierarchies if unit in index.units[h]]
        if len(matches) != 1:
            label = events[event_id].get("Name", "") if event_id else "Bank inclusion"
            problems.append(f"{label} {event_id} {action_id}: target_work_unit_unavailable {unit}")
            continue
        h = matches[0]
        rows = definitions[h][guid]
        if len(rows) != 1 or rows[0][0] != unit:
            problem = "target_not_found" if not rows else "ambiguous_or_mismatched_target"
            label = events[event_id].get("Name", "") if event_id else "Bank inclusion"
            problems.append(f"{label} {event_id} {action_id}: {problem} {guid}")
            continue
        if (unit, guid) not in expanded:
            _, suffix, target = rows[0]
            _path(index, h, unit, suffix)
            nodes = _walk(target, h, index.path.parent, index.units[h], index.links[h], cancelled, index=index)
            expanded[unit, guid] = {canonical_guid(n.get("ID", ""))
                                    for n in nodes if n.tag in {"Sound", "MusicTrack", "Track"}}
        for owner in sorted(expanded[unit, guid]):
            if owner in owners and owners[owner] != h:
                raise ValueError(f"Ambiguous Sound or MusicTrack ID: {owner}")
            owners[owner] = h
            provenance[owner].append({"event_guid": event_id, "action_guid": action_id, "target_guid": guid,
                                      "event_name": events[event_id].get("Name", "") if event_id else ""})

    resolved = {}
    for h in hierarchies:
        requested = {guid for guid, hierarchy in owners.items() if hierarchy == h}
        matches = index.matches(h, requested)
        for guid in sorted(requested):
            if len(matches[guid]) != 1:
                raise ValueError(f"Missing or ambiguous owner: {guid}")
            uid, suffix, node = matches[guid][0]
            resolved[guid] = (node, _path(index, h, uid, suffix), index.units[h][uid].file)
    return resolved, provenance, problems, len(events), actions


def _active_sources(node, platform):
    sources = node.findall("ChildrenList/AudioFileSource")
    if node.tag in ("MusicTrack", "Track"):
        return sources
    rows = node.findall("ActiveSourceList/ActiveSource")
    selected = [r for r in rows if r.get("Platform", "").casefold() == platform.casefold()]
    if not selected:
        selected = [r for r in rows if r.get("Platform", "Linked").casefold() == "linked"]
    if not selected:
        if rows or len(sources) > 1:
            raise ValueError("unknown_active_source")
        return sources
    active = {canonical_guid(r.get("ID", "")) for r in selected}
    children = node.findall("ChildrenList/*")
    child_ids = Counter(n.get("ID", "").upper() for n in children)
    if len(selected) != len(active) or any(child_ids[guid] != 1 for guid in active):
        raise ValueError("inconsistent_active_source")
    return [n for n in sources if n.get("ID", "").upper() in active]


def _effective_media(source, platform, schema="80"):
    """Resolve one effective ID. Never borrow a conversion from another platform."""
    modern = source.findall("MediaIDList")
    legacy = source.findall("ConvertedFileIDList")
    if len(modern) + len(legacy) > 1:
        raise ValueError("ambiguous_conversion_id")
    if bool(modern) != (int(schema) >= 97):
        raise ValueError("unexpected_media_id_list")
    rows = source.findall("MediaIDList/MediaID" if modern else "ConvertedFileIDList/File")
    if modern and (len(modern[0]) != len(rows) or any(set(n.attrib) - {"ID", "Platform"} for n in rows)):
        raise ValueError("unsupported_media_declaration")
    exact = [n for n in rows if n.get("Platform", "").casefold() == platform.casefold()]
    generic = [n for n in rows if "Platform" not in n.attrib]
    chosen = exact or generic
    if len(chosen) > 1:
        raise ValueError("ambiguous_conversion_id")
    # Schema 97+ stopped using the AudioFileSource ShortID as the fallback.
    if modern and not chosen:
        raise ValueError("missing_media_id")
    media_id = _uint(chosen[0].get("ID") if chosen else source.get("ShortID"))
    if media_id is None:
        raise ValueError("invalid_media_id")
    return media_id, "platform" if exact else "generic" if generic else "short_id"


def _source_map(owners, provenance, platform, issues, cancelled, schema):
    candidates = defaultdict(list)
    for guid, (owner, path, file) in owners.items():
        if cancelled():
            raise InterruptedError("Bank scan cancelled.")
        try:
            sources = _active_sources(owner, platform)
        except ValueError as exc:
            issues.append(f"{guid}: {exc}")
            continue
        for source in sources:
            try:
                sid = canonical_guid(source.get("ID", ""))
                media_id, evidence = _effective_media(source, platform, schema)
                language = source.findtext("Language") or ""
                audio = source.findtext("AudioFile") or ""
                if not language or not audio:
                    raise ValueError("missing_audio_identity")
            except ValueError as exc:
                issues.append(f"{guid} {source.get('ID', '')}: {exc}")
                continue
            candidates[media_id].append({
                "source_guid": sid, "source_name": source.get("Name", ""), "owner_guid": guid,
                "owner_name": owner.get("Name", ""), "owner_type": owner.tag, "owner_path": path,
                "source_short_id": _uint(source.get("ShortID")), "audio_file": audio, "language": language,
                "evidence": evidence, "work_unit": str(file), "references": provenance[guid],
            })
    return candidates


def _match(row, candidates):
    result = {**row, "manifest_name": row["source_name"], "candidates": candidates}
    if row["storage"] == "conflict":
        result.update(status="conflict", reason="; ".join(row["issues"]))
        return result
    if not candidates:
        result.update(status="unresolved", reason="no_active_source_in_bank_scope")
        return result
    compatible = [c for c in candidates if (
        (not row["language"] or c["language"].casefold() == row["language"].casefold())
        and (not row["source_name"] or PureWindowsPath(c["audio_file"]).name.casefold()
             == PureWindowsPath(row["source_name"]).name.casefold()))]
    if not compatible:
        result.update(status="conflict", reason="manifest_source_mismatch")
    elif len(compatible) > 1:
        result.update(status="ambiguous", reason="multiple_active_sources")
    else:
        result.update(compatible[0], status="matched", reason="")
        if len(candidates) == 1:
            result.pop("candidates")
    return result


class BankMediaSession:
    """Use one verified project index for a batch of Banks and platforms."""

    def __init__(self, index, cancelled):
        self.index = index
        self.cancelled = cancelled

    def map_bank_media(self, bank_file, platform, *, soundbanks_info=None):
        evidence = read_bank_evidence(bank_file, platform, manifest=soundbanks_info, cancelled=self.cancelled)
        return _map_evidence(self.index, evidence, self.cancelled)


@contextmanager
def bank_media_session(project_file, cancelled=lambda: False):
    with open_index(project_file, [BANKS, EVENTS, ACTOR], cancelled) as index:
        yield BankMediaSession(index, cancelled)


def map_bank_media(project_file, bank_file, platform, *, soundbanks_info=None, cancelled=lambda: False):
    evidence = read_bank_evidence(bank_file, platform, manifest=soundbanks_info, cancelled=cancelled)
    with open_index(project_file, [BANKS, EVENTS, ACTOR], cancelled) as index:
        return _map_evidence(index, evidence, cancelled)


def _map_evidence(index, evidence, cancelled):
    project, platform = index.path, evidence["platform"]
    if evidence["project_root"] and Path(evidence["project_root"]).resolve() != project.parent:
        raise ValueError("SoundBanksInfo.xml refers to another project root.")
    names = [p.get("Name") for p in index.project.findall("Platforms/Platform")
             if p.get("Name", "").casefold() == platform.casefold()]
    if len(names) != 1:
        raise ValueError(f"Missing or ambiguous platform in the saved project: {platform}")
    bank, path, refs = _bank_definition(index, evidence)
    owners, provenance, issues, event_count, action_count = _scope(index, refs, evidence, cancelled)
    issues.extend(evidence["issues"])
    candidates = _source_map(owners, provenance, names[0], issues, cancelled, index.schema)
    coverage = [_match(row, candidates.get(row["id"], [])) for row in evidence.pop("media")]
    counts = Counter(r["status"] for r in coverage)
    summary = {
        "events": event_count, "actions": action_count, "owners": len(owners), "media": len(coverage),
        "in_didx": sum(r["in_didx"] for r in coverage),
        "didx_bytes": sum(r["size"] for r in coverage),
        "prefetch_bytes": sum(r["size"] for r in coverage if r["storage"] == "prefetch"),
        "storage": dict(Counter(r["storage"] for r in coverage)),
        "evidence": dict(Counter(r["evidence"] for r in coverage if r["status"] == "matched")),
        **{status: counts[status] for status in ("matched", "unresolved", "ambiguous", "conflict")},
    }
    return {**evidence, "backend": "wwu", "read_only": True, "project_file": str(project),
            "bank_guid": bank.get("ID"), "object_path": path, "coverage": coverage,
            "issues": issues, "summary": summary, "index": dict(index.stats)}
