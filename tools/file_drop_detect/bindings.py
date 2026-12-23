"""Bind each submitted media file to its own generated metadata and local path."""
from __future__ import annotations

import hashlib
from pathlib import Path, PureWindowsPath

from ..media_manifest import KNOWN_PLATFORMS as _PLATFORMS, media_path, platform_from_path


def nearest_manifest(path):
    """Walk ancestors only, stopping at the owning platform or generated bank root."""
    for folder in Path(path).absolute().parents[:10]:
        for filename in ("SoundbanksInfo.xml", "SoundBanksInfo.xml"):
            candidate = folder / filename
            if candidate.is_file():
                return candidate
        if (folder.name.casefold() in _PLATFORMS
                or folder.name.casefold() in ("generatedsoundbanks", "wwiseaudio", "soundbanks")):
            break
    return None


def language_from_path(path):
    parts = media_path(path).parts[:-1]
    for index in range(len(parts) - 1, -1, -1):
        name = parts[index]
        if name.casefold() in _PLATFORMS:
            if index == len(parts) - 1:
                return "SFX"
            return parts[index + 1] if index == len(parts) - 2 else ""
        if name.casefold() == "sfx":
            return "SFX"
        if index and parts[index - 1].casefold() == "voices":
            return name
        if "(" in name and name.endswith(")"):
            return name
    return ""


def _fingerprint(path):
    """A move must target the same regular file that was presented for approval."""
    file = Path(path).absolute()
    if not file.is_file() or file.resolve() != file or file.stat().st_nlink != 1:
        return ""
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for block in iter(lambda: stream.read(256 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest_version(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


class WemLookup:
    """Reuse one parsed manifest per path during a scan, never across runs."""

    def __init__(self, cancelled, *, explicit=None, platform="", language=""):
        self.cancelled = cancelled
        self.explicit = Path(explicit).absolute() if explicit else None
        self.platform = platform
        self.language = language
        self._directories = {}
        self._manifests = {}
        self._errors = {}
        self._versions = {}
        if self.explicit:
            self._load(self.explicit)

    def _load(self, path):
        from ..media_manifest import load_manifest

        if path in self._errors:
            raise ValueError(self._errors[path])
        if path not in self._manifests:
            try:
                self._versions[path] = manifest_version(path)
                self._manifests[path] = load_manifest(path, cancelled=self.cancelled)
                if self._versions[path] != manifest_version(path):
                    raise ValueError(f"SoundbanksInfo.xml changed during lookup: {path}")
            except InterruptedError:
                raise
            except (ValueError, OSError) as exc:
                self._errors[path] = str(exc)
                raise
        return self._manifests[path]

    def lookup(self, input_path, *, mapped_path="", allow_cleanup=False):
        if self.cancelled():
            raise InterruptedError("WEM scan cancelled.")
        depot = input_path.startswith("//")
        local = mapped_path if depot else input_path
        platforms = (self.platform, platform_from_path(input_path), platform_from_path(local))
        languages = (self.language, language_from_path(input_path), language_from_path(local))
        platform = next((name for name in platforms if name), "")
        language = next((name for name in languages if name), "")
        local_file = str(Path(local).absolute()) if local and Path(local).is_file() else ""
        row = {
            "wem_id": PureWindowsPath(input_path).stem, "file_path": input_path,
            "local_path": local_file, "platform": platform, "language": language, "soundbanks_info": "",
            "status": "unknown", "reason": "missing_manifest", "banks": [], "cleanup_verified": False,
        }
        nearest = None
        if local:
            directory = Path(local).absolute().parent
            if directory not in self._directories:
                self._directories[directory] = nearest_manifest(local)
            nearest = self._directories[directory]
        xml = self.explicit or nearest
        if not xml:
            return row
        row["soundbanks_info"] = str(xml)
        if nearest and nearest != xml:
            return dict(row, status="conflict", reason="different_manifest")
        if (local and Path(local).parent != Path(".") and not Path(local).absolute().is_relative_to(xml.parent)
                and not (self.explicit and self.platform and platform_from_path(local))):
            return dict(row, status="conflict", reason="outside_manifest_directory")
        try:
            manifest = self._load(xml)
        except InterruptedError:
            raise
        except (ValueError, OSError) as exc:
            return dict(row, reason="invalid_manifest", manifest_error=str(exc))
        row["project_root"] = manifest.project_root
        platforms += (platform_from_path(xml), manifest.platform)
        if len({name.casefold() for name in platforms if name}) > 1:
            return dict(row, status="conflict", reason="platform_mismatch")
        folder_language = ""
        if local and manifest.platform and Path(local).absolute().parent.parent == xml.parent:
            folder_language = Path(local).parent.name
        languages += (folder_language,)
        if len({name.casefold() for name in languages if name}) > 1:
            return dict(row, status="conflict", reason="language_mismatch")
        try:
            result = manifest.lookup_wem(local or input_path, platform=platform, language=language or folder_language)
        except ValueError as exc:
            error = f"Invalid SoundBanksInfo.xml {xml}: {exc}"
            if self.explicit:
                raise ValueError(error) from exc
            self._errors[xml] = error
            return dict(row, reason="invalid_manifest", manifest_error=error)
        row.update(result)
        # A manifest's Path points to a converted source, not necessarily a
        # local WEM. Only the input or an exact p4 where result can be moved.
        expected_dir = xml.parent if row["language"].casefold() == "sfx" else xml.parent / row["language"]
        verified = (allow_cleanup and row.get("cleanup_verified") is True and row["status"] == "unreferenced"
                    and nearest == xml and bool(local_file) and bool(manifest.platform)
                    and bool(row["language"]) and Path(local_file).parent == expected_dir
                    and Path(local_file).name.casefold() == f"{row['wem_id']}.wem"
                    and xml.resolve() == xml)
        fingerprint = _fingerprint(local_file) if verified else ""
        row["cleanup_verified"] = bool(fingerprint)
        if fingerprint:
            row["file_digest"] = fingerprint
            row["manifest_version"] = self._versions[xml]
        return row


def aggregate(rows):
    """Retain input aliases only after every path has been resolved independently."""
    groups = {}
    for row in rows:
        original = row["file_path"]
        key = (row["soundbanks_info"], row["platform"], row["language"], row["wem_id"], row["status"],
               row.get("reason"), tuple(row["banks"]), original if row["status"] != "referenced" else "")
        if key not in groups:
            groups[key] = {
                **row, "source_path": row.get("path", ""), "path": original, "all_paths": [], "local_paths": [],
                "audio_object": row.get("short_name") or row.get("name") or "",
            }
        item = groups[key]
        if original not in item["all_paths"]:
            item["all_paths"].append(original)
        if row["local_path"] and row["local_path"] not in item["local_paths"]:
            item["local_paths"].append(row["local_path"])
    return list(groups.values())
