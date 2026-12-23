"""Normalize explicitly supplied recordings. Never search for media by UE name."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO
from pathlib import Path, PureWindowsPath
import re

import soundfile as sf

from ..check_streaming.transaction import TransactionError, _directories, _regular
from ..event_audio_query.core import parse_query_input
from .package import name, require


class _LimitExceeded(ValueError):
    def __init__(self, field, message):
        self.code = field + "_limit_exceeded"
        super().__init__(message)


@dataclass
class _Budget:
    count: int = 0
    csv_bytes: int = 0
    wav_bytes: int = 0

    def add_file(self, path, *, csv_file=False):
        _directories(path.parent)
        size = _regular(path).st_size
        if csv_file:
            self.csv_bytes += size
            if size > 1024 * 1024 or self.csv_bytes > 8 * 1024 * 1024:
                raise _LimitExceeded("csv_size", "CSV limit is 1 MiB per file and 8 MiB per request.")
        else:
            self.wav_bytes += size
            if size > 128 * 1024 * 1024 or self.wav_bytes > 512 * 1024 * 1024:
                raise _LimitExceeded("wav_size", "WAV limit is 128 MiB per file and 512 MiB per request.")
        return size

    def recording(self):
        self.count += 1
        if self.count > 500:
            raise _LimitExceeded("recording", "Use at most 500 recordings, including all CSV rows.")


def _csv(batch, path, budget):
    require(path.is_absolute(), "CSV path must be absolute.")
    size = budget.add_file(path, csv_file=True)
    data = batch.file_input(path)
    require(len(data) == size, f"CSV changed while reading {path}.")
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    columns = reader.fieldnames or []
    require(len(columns) == len(set(columns)) and "wav" in columns
            and set(columns) <= {"wav", "name", "group", "event"},
            "Use a UTF-8 CSV with wav and optional name, group, event columns.")
    count = 0
    for row in reader:
        batch.refs._check()
        require(None not in row and row.get("wav") and row["wav"].strip(),
                f"Missing WAV or extra column at CSV line {reader.line_num}.")
        item = {k: (v or "").strip() for k, v in row.items()}
        wav = Path(item["wav"])
        if not wav.is_absolute():
            leaf = PureWindowsPath(item["wav"])
            require(not leaf.anchor and ".." not in leaf.parts, f"Invalid relative WAV: {wav}")
            wav = path.parent / wav
        item["wav"] = str(wav)
        yield item
        count += 1
    require(count, f"No recordings in {path.name}.")


def _input(batch, raw, budget):
    raw = raw.strip()
    if raw.casefold().endswith(".csv"):
        yield from _csv(batch, Path(raw), budget)
        return
    # A UE object path conveys an asset name, not ownership of an audio file.
    wrapper = re.fullmatch(r"(?:/Script/\w+\.)?\w+'(/Game/[^']+)'", raw, re.I)
    parsed = parse_query_input(wrapper[1] if wrapper else raw)
    if parsed.kind == "wav":
        yield {"wav": parsed.value}
        return
    require(parsed.kind == "event" and (
        wrapper or raw.casefold().startswith("/game/") or raw.casefold().endswith(".uasset")),
        f"Expected a WAV, CSV or UE object path: {raw}")
    yield {"wav": "", "name": parsed.value, "ue": raw}


def _check_wav(value, budget):
    path = Path(value)
    require(path.is_absolute() and path.suffix.lower() == ".wav" and ".." not in path.parts,
            f"Invalid absolute WAV path: {value}")
    budget.add_file(path)
    # Header only. Package.new_audio later binds and validates the full bytes.
    try:
        info = sf.info(str(path))
    except RuntimeError as exc:
        raise ValueError(f"Invalid WAV: {path}") from exc
    require(info.format in ("WAV", "WAVEX") and info.frames > 0, f"Invalid WAV: {path}")


def recordings(batch, cfg, report):
    """Return manifest sound rows and a reviewable group preview on conflicts."""
    from ..auto_group_sfx.tool import _NUMBERED

    search = cfg.get("search", "")
    replace = cfg.get("replace", "")
    template = report["template"]
    policy = template.get("event_policy", cfg.get("event_policy", "per_sound"))
    grouped = bool(template.get("template_container") or cfg.get("template_container") or policy == "per_group")

    def conflict(code, message):
        report["conflicts"].append(dict(field="inputs", code=code, message=message, candidates=[]))

    def renamed(text):
        return name(text.replace(search, replace) if search else text)

    if ("search" in cfg or "replace" in cfg) and (not search or "replace" not in cfg or replace == search):
        conflict("invalid_rename", "Provide a nonempty search and a distinct replacement together.")

    groups, items, names, events = {}, [], set(), {}
    budget = _Budget()
    for raw in cfg.get("inputs", []):
        batch.refs._check()
        try:
            for row in _input(batch, raw, budget):
                budget.recording()
                wav = row["wav"]
                label = renamed(row.get("name") or Path(wav).stem)
                match = _NUMBERED.fullmatch(label)
                group = renamed(row["group"]) if row.get("group") else (match[1] if grouped and match else label)
                name(group)
                if not grouped and row.get("group"):
                    conflict("group_requires_container", f"Choose a random container for group {group}.")
                target = group if policy == "per_group" else label
                event = renamed(row["event"]) if row.get("event") else name("Play_" + target)
                if label.casefold() in names:
                    conflict("duplicate_name", f"Duplicate Sound name: {label}")
                names.add(label.casefold())
                if (("Event", event.casefold()) in batch.global_names
                        or events.setdefault(event.casefold(), target) != target):
                    conflict("duplicate_event", f"Duplicate Event name: {event}")
                item = dict(name=label, wav=wav, event=event)
                if grouped:
                    item["group"] = group
                items.append(item)
                block = groups.setdefault(group.casefold(), dict(group=group, events=[], sounds=[]))
                if group != block["group"] or (policy == "per_group" and block["events"]
                                               and event != block["events"][0]):
                    conflict("group_conflict", f"Inconsistent group spelling or Event for {group}.")
                if event not in block["events"]:
                    block["events"].append(event)
                block["sounds"].append(dict(name=label, event=event, wav=wav))
                if not wav:
                    conflict("ue_name_only", f"UE name only. Supply the source WAV for {row['ue']}.")
                else:
                    _check_wav(wav, budget)
        except InterruptedError:
            raise
        except _LimitExceeded as exc:
            conflict(exc.code, str(exc))
            break
        except (ValueError, OSError, TransactionError, csv.Error) as exc:
            conflict("invalid_input", str(exc))
    if not items and not report["conflicts"]:
        conflict("missing_recordings", "Supply one or more WAV recordings.")
    report["groups"] = list(groups.values())
    report["decisions"].append(dict(field="grouping", value=policy,
                                    source="explicit groups or _<digits>" if grouped else "individual sounds"))
    return items
