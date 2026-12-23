"""Universal open-standard Agent Skill (SKILL.md) integration for WATT.

Registers WATT's compact SKILL.md into the cross-agent open standard location
(``~/.agents/skills/watt/SKILL.md``) plus the user-level skill directory of any
installed AI Agent detected on this machine, without touching project files
(``AGENTS.md`` / ``MEMORY.md``) or clobbering user-authored skills.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SKILL_NAME = "watt"
SKILL_FILENAME = "SKILL.md"
MANAGED_MARKER = "<!-- watt-community-managed-skill: v1 -->"


@dataclass(frozen=True)
class SkillTarget:
    """One candidate user-level Agent Skills directory."""

    agent_id: str
    detect_dir: Path
    skills_root: Path
    always_create: bool = False

    @property
    def skill_dir(self) -> Path:
        return self.skills_root / SKILL_NAME

    @property
    def skill_file(self) -> Path:
        return self.skill_dir / SKILL_FILENAME

    def is_host_present(self) -> bool:
        return self.always_create or self.detect_dir.is_dir() or self.skills_root.is_dir()


def discover_skill_targets(home: Path | None = None) -> list[SkillTarget]:
    """Return universal + all mainstream AI Agent user-level skill targets."""
    base = Path(home) if home is not None else Path.home()
    targets = [
        # Cross-agent open standard (Antigravity, OpenCode, Codex, skills CLI, etc.)
        SkillTarget("agents", base / ".agents", base / ".agents" / "skills", always_create=True),
        # Installed agent ecosystems (only populated when the host config dir exists)
        SkillTarget("workbuddy", base / ".workbuddy", base / ".workbuddy" / "skills"),
        SkillTarget("codebuddy", base / ".codebuddy", base / ".codebuddy" / "skills"),
        SkillTarget("claude", base / ".claude", base / ".claude" / "skills"),
        SkillTarget("codex", base / ".codex", base / ".codex" / "skills"),
        SkillTarget("cursor", base / ".cursor", base / ".cursor" / "skills"),
        SkillTarget("antigravity", base / ".gemini" / "antigravity", base / ".gemini" / "antigravity" / "skills"),
        SkillTarget("gemini", base / ".gemini", base / ".gemini" / "skills"),
        SkillTarget("windsurf", base / ".codeium" / "windsurf", base / ".codeium" / "windsurf" / "skills"),
        SkillTarget("opencode", base / ".config" / "opencode", base / ".config" / "opencode" / "skills"),
    ]
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if codex_home and home is None:
        codex_path = Path(codex_home).expanduser()
        if codex_path.resolve() != (base / ".codex").resolve():
            targets.append(SkillTarget("codex-env", codex_path, codex_path / "skills"))
    return targets


def _default_invocation_hint(executable_path: Path | None = None) -> tuple[str, str]:
    """Return (executable_str, invoke_note) for the current WATT installation."""
    if executable_path is not None:
        exe = str(Path(executable_path))
        return exe, f"> Installed executable: `{exe}` (also callable as `WATT` when on user PATH)."
    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        return exe, f"> Installed executable: `{exe}` (also callable as `WATT` when on user PATH)."
    return "python -m watt", "> Source checkout invocation: `python -m watt` (or installed `WATT.exe`)."


def render_managed_skill(base_markdown: str, *, executable_path: Path | None = None,
                         version: str | None = None) -> str:
    """Attach the managed marker and installed executable hint right after YAML frontmatter."""
    from watt.version import VERSION

    text = base_markdown.replace("\r\n", "\n").lstrip("\ufeff")
    executable, invoke_note = _default_invocation_hint(executable_path)
    # Keep the single-command examples usable in restricted PowerShell hosts.
    # Single quotes make spaces and dollar signs literal. Escape embedded quotes.
    if executable_path is not None or getattr(sys, "frozen", False):
        literal = executable.replace("'", "''")
        text = text.replace("& 'WATT.exe' ", f"& '{literal}' ")
    header_block = f"{MANAGED_MARKER}\n<!-- watt-version: {version or VERSION} -->\n{invoke_note}\n"

    if text.startswith("---\n"):
        end_idx = text.find("\n---\n", 4)
        if end_idx != -1:
            split_pos = end_idx + len("\n---\n")
            frontmatter = text[:split_pos]
            body = text[split_pos:].lstrip("\n")
            return f"{frontmatter}\n{header_block}\n{body}"

    return f"{header_block}\n{text}"


def is_managed_skill_file(path: Path) -> bool:
    """Return True only when *path* exists and carries WATT's managed marker."""
    if not path.is_file():
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return False
    return MANAGED_MARKER in head


def integrate_status(*, home: Path | None = None) -> dict[str, Any]:
    """Inspect universal & detected local AI Agent skill targets without writing."""
    targets = discover_skill_targets(home)
    rows: list[dict[str, Any]] = []
    installed_count = 0
    for target in targets:
        host_present = target.is_host_present()
        exists = target.skill_file.is_file()
        managed = is_managed_skill_file(target.skill_file) if exists else False
        if exists:
            installed_count += 1
        rows.append(
            {
                "agent": target.agent_id,
                "host_present": host_present,
                "always_create": target.always_create,
                "path": str(target.skill_file),
                "installed": exists,
                "managed": managed,
            }
        )
    return {
        "skill_name": SKILL_NAME,
        "installed_count": installed_count,
        "targets": rows,
    }


def integrate_install(
    base_markdown: str,
    *,
    home: Path | None = None,
    executable_path: Path | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Install/update WATT's standard SKILL.md across universal + detected local agents."""
    rendered = render_managed_skill(base_markdown, executable_path=executable_path)
    targets = discover_skill_targets(home)
    installed: list[dict[str, str]] = []
    updated: list[dict[str, str]] = []
    unchanged: list[dict[str, str]] = []
    skipped_unmanaged: list[dict[str, str]] = []
    skipped_absent: list[str] = []
    errors: list[dict[str, str]] = []

    for target in targets:
        if not target.is_host_present():
            skipped_absent.append(target.agent_id)
            continue
        skill_file = target.skill_file
        try:
            if skill_file.is_file():
                if not force and not is_managed_skill_file(skill_file):
                    skipped_unmanaged.append({"agent": target.agent_id, "path": str(skill_file)})
                    continue
                existing = skill_file.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
                if existing == rendered:
                    unchanged.append({"agent": target.agent_id, "path": str(skill_file)})
                    continue
                skill_file.write_text(rendered, encoding="utf-8", newline="\n")
                updated.append({"agent": target.agent_id, "path": str(skill_file)})
            else:
                target.skill_dir.mkdir(parents=True, exist_ok=True)
                skill_file.write_text(rendered, encoding="utf-8", newline="\n")
                installed.append({"agent": target.agent_id, "path": str(skill_file)})
        except OSError as exc:
            errors.append({"agent": target.agent_id, "path": str(skill_file), "error": str(exc)})

    return {
        "skill_name": SKILL_NAME,
        "installed": installed,
        "updated": updated,
        "unchanged": unchanged,
        "skipped_unmanaged": skipped_unmanaged,
        "skipped_absent_hosts": skipped_absent,
        "errors": errors,
        "active_count": len(installed) + len(updated) + len(unchanged),
    }


def integrate_remove(*, home: Path | None = None, force: bool = False) -> dict[str, Any]:
    """Remove WATT-managed SKILL.md files (never deletes unmanaged user skills unless --force)."""
    targets = discover_skill_targets(home)
    removed: list[dict[str, str]] = []
    skipped_unmanaged: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []

    for target in targets:
        skill_file = target.skill_file
        if not skill_file.is_file():
            continue
        if not force and not is_managed_skill_file(skill_file):
            skipped_unmanaged.append({"agent": target.agent_id, "path": str(skill_file)})
            continue
        try:
            skill_file.unlink()
            try:
                if target.skill_dir.is_dir() and not any(target.skill_dir.iterdir()):
                    target.skill_dir.rmdir()
            except OSError:
                pass
            removed.append({"agent": target.agent_id, "path": str(skill_file)})
        except OSError as exc:
            errors.append({"agent": target.agent_id, "path": str(skill_file), "error": str(exc)})

    return {
        "skill_name": SKILL_NAME,
        "removed": removed,
        "skipped_unmanaged": skipped_unmanaged,
        "errors": errors,
    }
