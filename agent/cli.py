"""Command-line interface for WATT headless Agent mode."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from watt.agent.errors import AgentError, ExitCode
from watt.agent.guidance import EVIDENCE, explain_failure
from watt.agent.permissions import APPLY_HINT, PermissionPolicy
from watt.agent.runtime import DEFAULT_CONNECT_TIMEOUT
from watt.agent.schemas import make_error, make_success
from watt.agent.waapi_lock import exclusive_cli_waapi_lock


_log = logging.getLogger(__name__)

GUI_FLAG = "--gui"
WEB_FLAG = "--web"
NO_OPEN_FLAG = "--no-open"
CLI_COMMANDS = {"doctor", "tools", "wwu-history", "guide", "integrate", "update"}
DRY_RUN_NOTE = "Dry-run only; nothing was changed. Re-run with --apply to apply changes."

_STD_OUTPUT_HANDLE = -11
_FILE_TYPE_DISK = 0x0001
_FILE_TYPE_CHAR = 0x0002
_FILE_TYPE_PIPE = 0x0003
_ATTACH_PARENT_PROCESS = 0xFFFFFFFF


def cli_prog() -> str:
    """Return the command prefix humans should type."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).name
    return "python -m watt"


def is_desktop_launch() -> bool:
    """True when a frozen Windows EXE was started without a console, pipe, or file.

    Explorer double-click has no usable stdout handle. A terminal, Agent, or
    redirect already has a console/pipe/file, so empty argv should print help.
    """
    if not getattr(sys, "frozen", False) or os.name != "nt":
        return False
    return _std_output_file_type() is None


def is_gui_flag_only(argv: list[str] | None = None) -> bool:
    """True when argv is exactly ``--gui`` (open the desktop UI, nothing else)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    return argv == [GUI_FLAG]


def is_web_invocation(argv: list[str] | None = None) -> bool:
    """True when argv is ``--web`` or ``--web --no-open`` (open browser UI)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == [WEB_FLAG]:
        return True
    return len(argv) == 2 and set(argv) == {WEB_FLAG, NO_OPEN_FLAG}


def resolve_startup_mode(argv: list[str] | None = None) -> str:
    """Return 'gui', 'web', or 'cli' for the given argv (without the executable)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if is_web_invocation(argv):
        return "web"
    if is_gui_flag_only(argv):
        return "gui"
    if not argv and is_desktop_launch():
        return "gui"
    return "cli"


def is_cli_invocation(argv: list[str] | None = None) -> bool:
    """Return True when argv asks for a CLI command instead of GUI startup."""
    return resolve_startup_mode(argv) == "cli"


def _kernel32() -> Any:
    """Return ``ctypes.windll.kernel32`` (tests mock this to avoid a real console)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    kernel32.GetFileType.restype = wintypes.DWORD
    return kernel32


def _invalid_handle(handle: object) -> bool:
    if handle is None or handle is False:
        return True
    try:
        value = int(getattr(handle, "value", handle))
    except (TypeError, ValueError):
        return True
    return value in (0, -1, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)


def _std_output_file_type() -> int | None:
    """Return GetFileType(STD_OUTPUT_HANDLE), or None if the handle is unusable."""
    try:
        kernel32 = _kernel32()
        handle = kernel32.GetStdHandle(_STD_OUTPUT_HANDLE)
        if _invalid_handle(handle):
            return None
        file_type = int(kernel32.GetFileType(handle))
        if file_type in (_FILE_TYPE_DISK, _FILE_TYPE_CHAR, _FILE_TYPE_PIPE):
            return file_type
        return None
    except Exception:
        return None


def _open_console_streams() -> tuple[Any, Any]:
    conout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    conin = open("CONIN$", "r", encoding="utf-8", errors="replace")
    return conout, conin


def attach_console_for_cli(*, allocate_if_missing: bool = True) -> None:
    """Bind stdout/stderr to the parent console for a windowed frozen EXE.

    PyInstaller ``console=False`` starts without a console, so double-click stays
    silent. CLI invocations attach to the calling terminal (or allocate one).

    When stdout is already a pipe, file, or console, streams are left untouched
    so agents and shell redirects keep capturing JSON. CONOUT$ is only bound
    when the Win32 stdout handle is invalid.
    """
    if getattr(sys, "frozen", False) and os.name == "nt":
        if _std_output_file_type() not in (_FILE_TYPE_DISK, _FILE_TYPE_CHAR, _FILE_TYPE_PIPE):
            try:
                kernel32 = _kernel32()
                attached = bool(kernel32.AttachConsole(_ATTACH_PARENT_PROCESS))
                if not attached and allocate_if_missing:
                    attached = bool(kernel32.AllocConsole())
                if attached:
                    conout, conin = _open_console_streams()
                    sys.stdout = sys.__stdout__ = conout
                    sys.stderr = sys.__stderr__ = conout
                    sys.stdin = sys.__stdin__ = conin
            except (AttributeError, OSError, ValueError, TypeError):
                _log.debug("Frozen CLI could not attach to the console", exc_info=True)
    configure_cli_stdio()


def configure_cli_stdio() -> None:
    """Use UTF-8 replace on stdio so CJK / checkmarks cannot crash a GBK console."""
    for name in ("stdout", "stderr", "__stdout__", "__stderr__"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            continue


def _epilog(prog: str) -> str:
    return f"""
Examples:
  {prog} guide
  {prog} doctor --timeout 2
  {prog} tools list --compact
  {prog} tools describe check_loudness --compact
  {prog} tools run check_loudness --params-json "{{\\"target\\":{{\\"mode\\":\\"selection\\"}}}}"

Writes:
  Default is dry-run (report only). Add --apply to make real changes.
  Inspect the action's approval fields before a confirmed write. WWU changes need a fresh plan_id.

Discovery:
  guide           universal CLI/Agent quick reference (WAAPI, WWU, compose, BNK/VCS)
  integrate       register/check/remove universal SKILL.md across detected local AI Agents
  tools list      match the task and available backends. Use --compact for a short catalog.
  tools describe  guidance, examples, schema, write_recipe and action_contract
                  add --params request.json [--for-apply] to inspect without executing
  {prog}          this overview (same as --help)
  {prog} --gui    desktop UI (WebView2)
  {prog} --web    browser UI over localhost (sandbox-safe; add --no-open to skip launching browser)
"""


class _JsonParser(argparse.ArgumentParser):
    """Emit a PARAM_ERROR JSON envelope instead of argparse's text-only error."""

    def error(self, message: str) -> None:
        prog = cli_prog()
        payload = make_error(
            code="PARAM_ERROR",
            message=message,
            recoverable=True,
            hint=(
                f"Run `{prog} --help`. "
                f"Discover tools with `{prog} tools list`, then `{prog} tools describe <tool_id>`."
            ),
            usage=self.format_usage().strip(),
        )
        emit_json(payload, exit_code=int(ExitCode.PARAM_ERROR))
        self.exit(int(ExitCode.PARAM_ERROR))


def build_parser() -> argparse.ArgumentParser:
    prog = cli_prog()
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument("--json", action="store_true", default=True, help="Output JSON (always on).")
    parser = _JsonParser(
        prog=prog,
        description=(
            f"WATT CLI. No arguments print an overview. `{prog} --gui` opens the desktop UI (`{prog} --web` opens in"
            " your browser). Explorer double-click also opens the UI."
        ),
        epilog=_epilog(prog),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[json_parent],
    )

    subparsers = parser.add_subparsers(dest="command", required=True, parser_class=_JsonParser)

    doctor = subparsers.add_parser(
        "doctor",
        help="Check CLI runtime and WAAPI connectivity",
        parents=[json_parent],
    )
    doctor.add_argument(
        "--timeout", type=int, default=DEFAULT_CONNECT_TIMEOUT, help="WAAPI connection timeout in seconds"
    )

    guide = subparsers.add_parser(
        "guide",
        help="Print the compact universal CLI/Agent quick reference",
        description="Print WATT_SKILL_COMPACT.md as plain Markdown (or JSON with --json).",
    )
    guide.add_argument("--json", action="store_true", default=False, help="Wrap guide content in a JSON envelope.")

    integrate = subparsers.add_parser(
        "integrate",
        help="Check, install, or remove universal SKILL.md across detected local AI Agents",
        description=(
            "Register WATT's open-standard SKILL.md into ~/.agents/skills/watt/ and detected "
            "local AI Agent user skill directories (never edits project files or unmanaged skills)."
        ),
        parents=[json_parent],
    )
    integrate_mode = integrate.add_mutually_exclusive_group()
    integrate_mode.add_argument("--status", action="store_true", help="Inspect skill registration status (default).")
    integrate_mode.add_argument(
        "--install", action="store_true", help="Install/update managed SKILL.md for detected local agents."
    )
    integrate_mode.add_argument("--remove", action="store_true", help="Remove WATT-managed SKILL.md files.")
    integrate.add_argument("--force", action="store_true", help="Also overwrite or remove an unmanaged watt/SKILL.md.")

    update = subparsers.add_parser(
        "update", help="Check for a WATT update, request a confirmed installation or read its status",
        description="Check the exact build with --check. Install only after the user confirms that build.",
        parents=[json_parent], allow_abbrev=False,
    )
    update_mode = update.add_mutually_exclusive_group(required=True)
    update_mode.add_argument("--check", action="store_true", help="Check for an available build now.")
    update_mode.add_argument("--status", action="store_true", help="Read the local installation status.")
    update_mode.add_argument("--install", action="store_true", help="Install a confirmed build. Check the returned status.")
    update_mode.add_argument("--refresh-cache", action="store_true", help=argparse.SUPPRESS)
    update.add_argument("--yes", action="store_true", help="Confirm the specific build requested by --install.")
    update.add_argument("--build-id", action="append", metavar="ID",
                        help="Exact build_id confirmed by the user. Required once with --install --yes.")
    update.add_argument("--target-dir", action="append", metavar="DIR",
                        help="For a first upgrade, use --check and --install on the same older WATT directory.")

    history = subparsers.add_parser(
        "wwu-history", help="Trace one object field through a saved Work Unit's SVN history",
        description="Read-only SVN history up to the working copy BASE. Requires --allow-vcs --yes.",
        parents=[json_parent],
    )
    history.add_argument("--file", required=True, help="Local versioned .wwu file")
    history.add_argument("--guid", required=True, help="Object definition GUID")
    history.add_argument("--field", default="Name", help="Name (default) or a direct property such as Inclusion")
    history.add_argument("--from-rev", type=int, default=1, help="First revision, inclusive (default 1)")
    history.add_argument("--to-rev", type=int, help="Last revision, inclusive (default BASE)")
    history.add_argument("--no-cache", action="store_true", help="Bypass the local revision cache")
    history.add_argument("--allow-vcs", action="store_true", help="Allow SVN reads")
    history.add_argument("--yes", action="store_true", help="Confirm the SVN query")

    tools = subparsers.add_parser("tools", help="Discover, describe, or run tools", parents=[json_parent])
    tool_subparsers = tools.add_subparsers(dest="tools_command", required=True, parser_class=_JsonParser)

    list_parser = tool_subparsers.add_parser("list", help="List registered tools", parents=[json_parent])
    list_parser.add_argument(
        "--compact",
        action="store_true",
        help="Emit compact tool summaries (fewer tokens for LLM agents)",
    )

    describe = tool_subparsers.add_parser("describe", help="Describe one registered tool", parents=[json_parent])
    describe.add_argument("tool_id")
    describe.add_argument("--params", help="Resolve the action for this JSON file without executing it")
    describe.add_argument("--params-json", help="Resolve the action for this inline JSON without executing it")
    describe.add_argument("--for-apply", dest="apply", action="store_true",
                          help="Inspect requirements for --apply without executing or granting permission")
    describe.add_argument(
        "--compact",
        action="store_true",
        help="Emit compact parameter and action summary (fewer tokens for LLM agents)",
    )

    compose = tool_subparsers.add_parser(
        "compose",
        help="Compose multiple WWU Sound edits into one atomic transaction",
        epilog=(
            "Composable WWU tools: check_volume, check_positioning, check_streaming, "
            "property_copy (mode=set|apply), add_note.\n"
            "Default is dry-run preview returning a unified plan_id. "
            "Copy plan.plan_id to behavior.plan_id and re-run with --apply to commit in one atomic WWU transaction."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[json_parent],
    )
    compose_common = compose.add_argument_group("common")
    compose_common.add_argument("--params", help="Path to a JSON compose params file")
    compose_common.add_argument("--params-json", help="Inline JSON compose params object")
    compose_common.add_argument(
        "--apply",
        action="store_true",
        help="Commit the approved composed plan_id in one atomic WWU transaction.",
    )
    compose_common.add_argument(
        "--dry-run",
        dest="explicit_dry_run",
        action="store_true",
        help="Preview only; do not mutate (default).",
    )
    compose_adv = compose.add_argument_group("advanced permissions (skip these; use --apply)")
    compose_adv.add_argument("--allow-write", action="store_true", help="Allow Wwise project mutations")
    compose_adv.add_argument("--allow-filesystem", action="store_true", help="Allow WWU filesystem writes")
    compose_adv.add_argument("--yes", action="store_true", help="Confirm privileged actions")
    compose_adv.add_argument(
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help="Disable dry-run when using advanced flags instead of --apply",
    )

    run = tool_subparsers.add_parser(
        "run",
        help="Run one registered tool",
        epilog=(
            "Default is dry-run. Add --apply to make real changes.\n"
            f"Example: {prog} tools run check_volume --params-json "
            '"{\\"target\\":{\\"mode\\":\\"selection\\"}}" --apply'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[json_parent],
    )
    run.add_argument("tool_id")
    common = run.add_argument_group("common")
    common.add_argument("--params", help="Path to a JSON params file")
    common.add_argument("--params-json", help="Inline JSON params object")
    common.add_argument(
        "--timeout", type=int, default=DEFAULT_CONNECT_TIMEOUT, help="WAAPI connection timeout in seconds"
    )
    common.add_argument("--artifact-dir", help="Report directory. Defaults to the reply folder with --result-file.")
    common.add_argument(
        "--apply",
        action="store_true",
        help="Make real changes. Implies write+filesystem permission, confirmation, apply_fix, and disables dry-run.",
    )
    common.add_argument(
        "--dry-run",
        dest="explicit_dry_run",
        action="store_true",
        help="Report only; do not mutate (default).",
    )
    advanced = run.add_argument_group("advanced permissions (skip these; use --apply)")
    advanced.add_argument("--allow-write", action="store_true", help="Allow Wwise project mutations")
    advanced.add_argument("--allow-filesystem", action="store_true", help="Allow non-artifact filesystem writes")
    advanced.add_argument("--allow-vcs", action="store_true", help="Allow version-control commands")
    advanced.add_argument("--allow-playback", action="store_true", help="Allow playback or sound-engine control")
    advanced.add_argument("--yes", action="store_true", help="Confirm privileged actions")
    advanced.add_argument(
        "--no-dry-run",
        dest="dry_run",
        action="store_false",
        help="Disable dry-run when using advanced flags instead of --apply",
    )

    for command in (list_parser, describe, run, update):
        command.add_argument(
            "--result-file", type=Path, metavar="NEW.json",
            help="Also save the full UTF-8 JSON reply in a new file. Refuse existing paths before execution.",
        )
    return parser


def _ensure_params_object(data: Any, source: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AgentError(
            "PARAM_ERROR",
            f"{source} must be a JSON object.",
            ExitCode.PARAM_ERROR,
            recoverable=True,
            hint=f"Pass a JSON object to --params-json, or run `{cli_prog()} tools describe <tool_id>`.",
        )
    return data


def load_params(args: argparse.Namespace) -> dict[str, Any]:
    from watt.agent.request_validation import unique_object
    if getattr(args, "params", None) is not None and getattr(args, "params_json", None) is not None:
        raise AgentError(
            "PARAM_ERROR",
            "Use either --params or --params-json, not both.",
            ExitCode.PARAM_ERROR,
            recoverable=True,
            hint="Keep one params source. Use --params request.json to avoid shell quoting.",
        )
    if getattr(args, "params", None) is not None:
        try:
            data = json.loads(Path(args.params).read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
        except Exception as exc:
            raise AgentError(
                "PARAM_ERROR",
                f"Failed to read params file: {exc}",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint="Check that --params points to a UTF-8 JSON file containing one object.",
            ) from exc
        return _ensure_params_object(data, "--params")
    if getattr(args, "params_json", None) is not None:
        try:
            data = json.loads(args.params_json, object_pairs_hook=unique_object)
        except ValueError as exc:
            raise AgentError(
                "PARAM_ERROR",
                f"Invalid --params-json: {exc}",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint="Avoid shell quoting. Save one UTF-8 JSON object and pass --params request.json.",
            ) from exc
        return _ensure_params_object(data, "--params-json")
    return {}


def apply_run_options(
    args: argparse.Namespace, params: dict[str, Any]
) -> tuple[PermissionPolicy, dict[str, Any], bool]:
    """Merge CLI flags into params. ``--apply`` is the one-switch write path."""
    from watt.agent.request_validation import validate_envelope
    validate_envelope(params)
    params = dict(params)
    behavior = dict(params.get("behavior", {}))
    apply_flag = bool(getattr(args, "apply", False))
    if getattr(args, "explicit_dry_run", False) and (
        apply_flag or not getattr(args, "dry_run", True) or behavior.get("dry_run") is False
        or behavior.get("apply_fix")
    ):
        raise AgentError("PARAM_ERROR", "--dry-run cannot be combined with write or --no-dry-run options.",
                         ExitCode.PARAM_ERROR, recoverable=True)

    if apply_flag:
        allow_write = True
        allow_filesystem = True
        yes = True
        dry_run = False
        apply_fix = True
        behavior["apply_fix"] = True
        behavior["dry_run"] = False
    else:
        allow_write = bool(getattr(args, "allow_write", False))
        allow_filesystem = bool(getattr(args, "allow_filesystem", False))
        yes = bool(getattr(args, "yes", False))
        dry_run = bool(behavior.get("dry_run", getattr(args, "dry_run", True)))
        apply_fix = bool(behavior.get("apply_fix", False))

    explicit_yes = bool(getattr(args, "yes", False))
    params["behavior"] = behavior
    policy = PermissionPolicy(
        allow_write=allow_write,
        allow_filesystem=allow_filesystem,
        allow_vcs=bool(getattr(args, "allow_vcs", False)),
        allow_playback=bool(getattr(args, "allow_playback", False)),
        yes=yes,
        dry_run=dry_run,
        explicit_yes=explicit_yes,
    )
    return policy, params, apply_fix


def _sanitize_json_numbers(obj: Any) -> Any:
    import math

    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_numbers(v) for v in obj]
    return obj


def emit_json(payload: dict[str, Any], *, exit_code: int | None = None, compact: bool = False,
              result_file=None) -> None:
    """Write the JSON envelope to the stream agents actually capture.

    Prefer ``sys.__stdout__`` (the original standard handle). Frozen windowed
    builds must not retarget that handle at CONOUT$ when a pipe or redirect
    already exists — see ``attach_console_for_cli``.
    """
    if exit_code is not None:
        payload["exit_code"] = int(exit_code)
    stream = sys.__stdout__ if sys.__stdout__ is not None else sys.stdout
    encoding = str(getattr(stream, "encoding", None) or "utf-8").lower()
    ascii_only = encoding not in {"utf-8", "utf8"} and getattr(stream, "buffer", None) is None
    formatting = {"separators": (",", ":")} if compact else {"indent": 2}
    try:
        serialized = json.dumps(payload, ensure_ascii=ascii_only, allow_nan=False, **formatting)
    except ValueError:
        serialized = json.dumps(_sanitize_json_numbers(payload), ensure_ascii=ascii_only, allow_nan=False, **formatting)
    if result_file is not None:
        try:
            # Readers may clip very long physical lines. Keep the discovery file
            # readable even when --compact requests one line on stdout.
            reply = (json.dumps(_sanitize_json_numbers(payload), ensure_ascii=False, indent=2, allow_nan=False)
                     if compact else serialized)
            result_file.write(reply + "\n")
            result_file.flush()
        except OSError as exc:
            _write_stdout(serialized + "\n")
            raise _OutputError(f"Result file write failed after execution. Check stdout before retrying: {exc}") from exc
    _write_stdout(serialized + "\n")


def emit_text(text: str) -> None:
    """Write human-readable text (overview / --version) to the captured stdout."""
    if not text.endswith("\n"):
        text += "\n"
    _write_stdout(text)


class _OutputError(OSError):
    """The command may already have changed a project before its result was lost."""


def _write_stdout(text: str) -> None:
    stream = sys.__stdout__ if sys.__stdout__ is not None else sys.stdout
    if not _write_stream(stream, text):
        raise _OutputError("Cannot write the CLI result. Verify the operation before retrying.")


def _write_stream(stream: Any, text: str) -> bool:
    """Report a short or failed write. Retry only an encoding rejection before output."""
    if stream is None:
        return False
    try:
        data = text
        try:
            written = stream.write(data)
        except UnicodeEncodeError:
            buffer = getattr(stream, "buffer", None)
            if buffer is not None:
                stream, data = buffer, text.encode("utf-8", errors="replace")
            else:
                encoding = getattr(stream, "encoding", None) or "utf-8"
                data = text.encode(encoding, errors="replace").decode(encoding)
            written = stream.write(data)
        stream.flush()
        return written is None or written == len(data)
    except (AttributeError, LookupError, OSError, TypeError, ValueError):
        return False


def _cancelled_payload(*, command: str | None = None, logs: list[str] | None = None) -> dict[str, Any]:
    return make_error(
        code="CANCELLED",
        message="Cancelled by user.",
        command=command,
        recoverable=True,
        hint="The command was interrupted. Re-run it to try again.",
        logs=logs,
    )


def _command_label(args: argparse.Namespace) -> str | None:
    command = getattr(args, "command", None)
    if command == "tools":
        return f"tools {getattr(args, 'tools_command', '')}".strip()
    return command


def format_run_command(
    tool_id: str, params: dict[str, Any] | None = None, *, apply: bool = False, requires_vcs: bool = False,
) -> str:
    """Build a copy-paste command for humans and agents."""
    prog = cli_prog()
    command = f"{prog} tools run {tool_id}"
    if requires_vcs:
        command += " --allow-vcs --yes"
    if params:
        dumped = json.dumps(params, ensure_ascii=False, separators=(",", ":"))
        escaped = dumped.replace('"', '\\"')
        command += f' --params-json "{escaped}"'
    if apply:
        command += " --apply"
    return command


def annotate_dry_run_result(data: dict[str, Any], *, dry_run: bool, can_mutate: bool) -> dict[str, Any]:
    """Append a dry-run reminder when a writable tool did not mutate."""
    if not (dry_run and can_mutate):
        return data
    data["dry_run"] = True
    if data.get("success") is False:
        return data
    message = str(data.get("message") or "").rstrip()
    if DRY_RUN_NOTE not in message:
        data["message"] = f"{message} {DRY_RUN_NOTE}".strip() if message else DRY_RUN_NOTE
    return data


def _attach_logs_truncated(payload: dict[str, Any], runtime) -> dict[str, Any]:
    """Copy the runtime ring-buffer flag onto envelopes that already include logs."""
    if runtime is not None and getattr(runtime, "logs_truncated", False):
        payload["logs_truncated"] = True
    return payload


def _error_payload(
    exc: AgentError, *, command: str | None, tool_id: str | None, logs: list[str] | None
) -> dict[str, Any]:
    hint = exc.hint
    if not hint:
        if exc.code == "PERMISSION_DENIED":
            hint = APPLY_HINT
        elif exc.code == "PARAM_ERROR":
            hint = f"Run `{cli_prog()} tools describe {tool_id}`." if tool_id else f"Run `{cli_prog()} --help`."
        elif exc.code == "TOOL_UNSUPPORTED":
            hint = (
                f"Use `{cli_prog()} tools list` and pick a tool with cli_supported=true, "
                f"or open the desktop UI with `{cli_prog()} --gui`."
            )
    envelope = make_error(
        code=exc.code,
        message=exc.message,
        tool_id=tool_id,
        command=command,
        recoverable=exc.recoverable,
        logs=logs,
        hint=hint,
    )
    # A cooperative timeout can arrive after a tool has committed or recovered files.
    return {**(exc.result_data or {}), **envelope}


def _run_history(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    from watt.core.vcs_revision.wwu_history import VcsUnavailableError, trace_history

    PermissionPolicy(allow_vcs=args.allow_vcs, yes=args.yes).require_vcs("Work Unit history reads SVN revisions.")
    try:
        data = trace_history(args.file, args.guid, args.field, from_rev=args.from_rev, to_rev=args.to_rev,
                             use_cache=not args.no_cache)
    except ValueError as exc:
        raise AgentError("PARAM_ERROR", str(exc), ExitCode.PARAM_ERROR, recoverable=True) from exc
    except (VcsUnavailableError, OSError) as exc:
        raise AgentError("SVN_READ_ERROR", str(exc), ExitCode.TOOL_FAILED, recoverable=True) from exc
    if not data["complete"]:
        raise AgentError("INCOMPLETE_HISTORY", "Some revisions could not be evaluated.", ExitCode.TOOL_FAILED,
                         recoverable=True, result_data=data)
    return int(ExitCode.SUCCESS), make_success(command=args.command, message="SVN history read.", data=data)


def _find_compact_guide() -> Path | None:
    """Locate the bundled or source WATT_SKILL_COMPACT.md quick reference."""
    from watt.core.app_paths import get_app_dir, get_executable_dir

    candidates = (
        get_executable_dir() / "WATT_SKILL_COMPACT.md",
        get_app_dir() / "WATT_SKILL_COMPACT.md",
        get_app_dir() / "docs" / "WATT_SKILL_COMPACT.md",
    )
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def load_compact_guide() -> tuple[str, str]:
    """Return (markdown_text, source_path) for the universal CLI/Agent quick guide."""
    path = _find_compact_guide()
    if path is not None:
        try:
            return path.read_text(encoding="utf-8"), str(path)
        except OSError:
            pass
    prog = cli_prog()
    fallback = (
        f"# WATT CLI Quick Reference\n\n"
        f"- Discover tools: `{prog} tools list --compact`\n"
        f"- Inspect tool contract: `{prog} tools describe <tool_id> --compact`\n"
        f"- Online WAAPI (Wwise open): `{prog} doctor --timeout 2`, then `behavior.backend=\"waapi\"`\n"
        f"- Offline WWU (Wwise closed): skip `doctor`, use `behavior.backend=\"wwu\"` or `{prog} tools compose`\n"
        f"- Writes: default dry-run preview -> copy `plan.plan_id` -> re-run with `--apply`\n"
    )
    return fallback, ""


def _attach_update_notice(payload: dict[str, Any]) -> None:
    """Best effort only. The updater reads cached data and handles its own background refresh."""
    if not payload.get("ok"):
        return
    try:
        from watt.core.updates import automatic_notice

        notice = automatic_notice()
        if isinstance(notice, dict) and notice.get("ok") is True and notice.get("status") == "available":
            # A broken cache must never prevent delivery of a tool result.
            json.dumps(notice, ensure_ascii=False, allow_nan=False).encode("utf-8")
            payload["update"] = notice
    except Exception:
        _log.debug("Update notice unavailable", exc_info=True)


def _run_update(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    target = None
    if args.target_dir is not None:
        if not (args.check or args.install) or len(args.target_dir) != 1 or not args.target_dir[0].strip():
            raise AgentError("PARAM_ERROR", "Specify one --target-dir only with --check or --install.",
                             ExitCode.PARAM_ERROR, recoverable=True)
        target = args.target_dir[0]
    if not args.install and (args.yes or args.build_id):
        raise AgentError("PARAM_ERROR", "--yes and --build-id are only valid with --install.",
                         ExitCode.PARAM_ERROR, recoverable=True)
    if args.install:
        if not args.yes or not args.build_id:
            raise AgentError(
                "PERMISSION_DENIED", "Installation requires explicit user confirmation of one build.",
                ExitCode.PERMISSION_DENIED, recoverable=True,
                hint="Show the version and build_id from update --check. Only after confirmation "
                     "use update --install --yes --build-id ID for that exact build.",
            )
        build = args.build_id[0]
        if len(args.build_id) != 1 or not build or build.strip() != build or not build.isprintable():
            raise AgentError("PARAM_ERROR", "Specify one exact nonempty --build-id from update --check.",
                             ExitCode.PARAM_ERROR, recoverable=True)

    from watt.core import updates

    if args.install:
        options = {"target_dir": target} if target is not None else {}
        result = updates.request_install(build, confirmed=True, **options)
    elif args.status:
        result = updates.update_status()
    elif target is not None:
        result = updates.check_target(target)
    else:
        result = updates.check_update(force=args.check)
    if result["ok"]:
        return int(ExitCode.SUCCESS), make_success(command="update", data=result)
    payload = make_error(
        command="update", code="UPDATE_FAILED", message=result.get("message") or "Update failed.",
        recoverable=not args.install,
        hint="Check update --status before any further install request." if args.install else None,
    )
    return int(ExitCode.TOOL_FAILED), {**result, **payload}


def _run(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    from watt.agent.runtime import AgentRuntime
    from watt.agent.runner import HeadlessToolRunner

    runtime: AgentRuntime | None = None
    with contextlib.ExitStack() as stack:
        try:
            if args.command == "update":
                return _run_update(args)
            if args.command == "guide":
                content, source_path = load_compact_guide()
                return int(ExitCode.SUCCESS), make_success(
                    command="guide",
                    message="Compact CLI guide loaded.",
                    data={"path": source_path, "content": content},
                )
            if args.command == "integrate":
                from watt.agent.integrate import integrate_install, integrate_remove, integrate_status

                if getattr(args, "install", False):
                    content, _ = load_compact_guide()
                    data = integrate_install(content, force=bool(getattr(args, "force", False)))
                    return int(ExitCode.SUCCESS), make_success(
                        command="integrate",
                        message=f"Registered WATT skill for {data['active_count']} target(s).",
                        data=data,
                    )
                if getattr(args, "remove", False):
                    data = integrate_remove(force=bool(getattr(args, "force", False)))
                    return int(ExitCode.SUCCESS), make_success(
                        command="integrate",
                        message=f"Removed {len(data['removed'])} WATT-managed skill file(s).",
                        data=data,
                    )
                data = integrate_status()
                return int(ExitCode.SUCCESS), make_success(
                    command="integrate",
                    message=f"WATT skill found in {data['installed_count']} target(s).",
                    data=data,
                )
            if args.command == "wwu-history":
                return _run_history(args)
            if args.command == "doctor":
                stack.enter_context(exclusive_cli_waapi_lock())
                runtime = AgentRuntime(connect_waapi=False, connect_timeout=args.timeout)
                data = runtime.doctor()
                return int(ExitCode.SUCCESS), _attach_logs_truncated(
                    make_success(command="doctor", message="Doctor completed.", data=data, logs=runtime.logs),
                    runtime,
                )

            if args.command == "tools":
                if args.tools_command == "run":
                    params = load_params(args)
                    policy, params, apply_fix = apply_run_options(args, params)
                    output = params.get("output", {}) if isinstance(params.get("output", {}), dict) else {}
                    auto_export = bool(
                        (params.get("behavior") or {}).get("auto_export", output.get("export_csv", True))
                    )
                    artifact_dir = output.get("artifact_dir") or args.artifact_dir
                    if not artifact_dir and args.result_file is not None:
                        artifact_dir = args.result_file.absolute().parent
                    runtime = AgentRuntime(
                        connect_waapi=False,
                        connect_timeout=args.timeout,
                        artifact_dir=artifact_dir,
                        permission_policy=policy,
                        auto_export=auto_export,
                        apply_fix=apply_fix,
                    )
                    runner = HeadlessToolRunner(runtime)
                    data = runner.run_tool(
                        args.tool_id, params,
                        acquire_waapi_lock=lambda: stack.enter_context(exclusive_cli_waapi_lock()),
                    )
                    ok = bool(data.pop("ok", True))
                    payload = make_success(
                        tool_id=args.tool_id,
                        command="tools run",
                        run_id=data.pop("run_id", None),
                        message=data.get("message", "Tool completed."),
                        duration_ms=data.pop("duration_ms", None),
                        data=data,
                        logs=runtime.logs,
                    )
                    if ok and not apply_fix and args.tool_id in EVIDENCE:
                        payload["review_hint"] = EVIDENCE[args.tool_id]
                    if not ok:
                        payload["ok"] = False
                        payload.setdefault(
                            "error",
                            {
                                "code": "TOOL_FAILED",
                                "message": str(payload.get("message") or "Tool failed."),
                                "recoverable": True,
                            },
                        )
                    return int(ExitCode.SUCCESS if ok else ExitCode.TOOL_FAILED), _attach_logs_truncated(
                        payload, runtime
                    )

                if args.tools_command == "compose":
                    from watt.agent.compose import run_compose

                    params = load_params(args)
                    policy, params, apply_fix = apply_run_options(args, params)
                    data = run_compose(params, policy=policy, apply_fix=apply_fix)
                    ok = bool(data.pop("ok", True))
                    payload = make_success(
                        command="tools compose",
                        message=data.get("message", "Compose completed."),
                        data=data,
                        logs=[],
                    )
                    if not ok:
                        payload["ok"] = False
                        payload.setdefault(
                            "error",
                            {
                                "code": "TOOL_FAILED",
                                "message": str(payload.get("message") or "Compose failed."),
                                "recoverable": True,
                            },
                        )
                    return int(ExitCode.SUCCESS if ok else ExitCode.TOOL_FAILED), payload

                runtime = AgentRuntime(connect_waapi=False)
                runner = HeadlessToolRunner(runtime)
                if args.tools_command == "list":
                    payload = make_success(
                        command="tools list",
                        message="Tools listed.",
                        data={"tools": runner.list_tools(compact=bool(getattr(args, "compact", False)))},
                        logs=runtime.logs,
                    )
                    return int(ExitCode.SUCCESS), _attach_logs_truncated(payload, runtime)
                if args.tools_command == "describe":
                    request = None
                    if args.params is not None or args.params_json is not None or args.apply:
                        _, request, _ = apply_run_options(args, load_params(args))
                    data = runner.describe_tool(
                        args.tool_id,
                        request,
                        compact=bool(getattr(args, "compact", False)),
                    )
                    payload = make_success(
                        tool_id=args.tool_id,
                        command="tools describe",
                        message="Tool described.",
                        data=data,
                        logs=runtime.logs,
                    )
                    return int(ExitCode.SUCCESS), _attach_logs_truncated(payload, runtime)

            raise AgentError(
                "PARAM_ERROR",
                "Unknown command.",
                ExitCode.PARAM_ERROR,
                recoverable=True,
                hint=f"Run `{cli_prog()} --help`.",
            )

        except AgentError as exc:
            command = _command_label(args)
            tool_id = getattr(args, "tool_id", None) if args.command == "tools" else None
            return int(exc.exit_code), _attach_logs_truncated(
                _error_payload(exc, command=command, tool_id=tool_id, logs=runtime.logs if runtime else []),
                runtime,
            )
        except TimeoutError as exc:
            command = _command_label(args)
            return int(ExitCode.WAAPI_CONNECT_FAILED), _attach_logs_truncated(
                make_error(
                    code="WAAPI_CONNECT_FAILED",
                    message=str(exc) or "Timed out waiting for another WATT CLI process to finish using WAAPI.",
                    command=command,
                    recoverable=True,
                    hint=(
                        "Run one WATT CLI command at a time against the same Wwise instance. Batch object ids in one"
                        " target.ids, or ShortIDs in one find_bank call."
                    ),
                    logs=runtime.logs if runtime else [],
                ),
                runtime,
            )
        except KeyboardInterrupt:
            command = _command_label(args)
            return int(ExitCode.CANCELLED), _attach_logs_truncated(
                _cancelled_payload(
                    command=command,
                    logs=runtime.logs if runtime else [],
                ),
                runtime,
            )
        except Exception as exc:
            command = _command_label(args)
            tool_id = getattr(args, "tool_id", None) if args.command == "tools" else None
            return int(ExitCode.INTERNAL_ERROR), _attach_logs_truncated(
                make_error(
                    code="INTERNAL_ERROR",
                    message=str(exc),
                    tool_id=tool_id,
                    command=command,
                    recoverable=False,
                    logs=runtime.logs if runtime else [],
                ),
                runtime,
            )
        finally:
            if runtime is not None:
                runtime.close()


def _tool_cli_status(row: dict[str, Any]) -> str:
    if not row.get("cli_supported"):
        return "GUI-only"
    backends = "/".join(row.get("backends") or [])
    return f"CLI {backends}" if backends else "CLI"


def _load_overview_catalog() -> tuple[list[dict[str, Any]], str]:
    """Return compact tool rows for the no-args overview. Never raises."""
    runtime = None
    try:
        from watt.agent.runtime import AgentRuntime
        from watt.agent.runner import HeadlessToolRunner

        runtime = AgentRuntime(connect_waapi=False)
        runner = HeadlessToolRunner(runtime)
        rows: list[dict[str, Any]] = []
        for item in runner.list_tools():
            caps = item.get("cli_capabilities") or {}
            name = str(item.get("display_name") or item.get("tool_id") or "")
            rows.append(
                {
                    "tool_id": item.get("tool_id") or "",
                    "task": item.get("task", ""),
                    "backends": item.get("backends", []),
                    "display_name": name,
                    "category": item.get("category") or "general",
                    "cli_supported": bool(item.get("cli_supported")),
                    "read_only": bool(caps.get("read_only")),
                    "mutates_project": bool(caps.get("mutates_project")),
                    "can_fix": bool(caps.get("can_fix")),
                }
            )
        return rows, ""
    except Exception as exc:
        return [], str(exc)
    finally:
        if runtime is not None:
            try:
                runtime.close()
            except Exception:
                _log.warning("Failed to dispose the overview runtime", exc_info=True)


def format_overview_text(tools: list[dict[str, Any]], *, error: str = "") -> str:
    """Human-readable CLI overview printed for no-args / --help."""
    from watt.version import BUILD_TIME, VERSION

    prog = cli_prog()
    lines = [
        f"WATT {VERSION}    build {BUILD_TIME}",
        "Wwise Automation & Testing Tools - inspect and batch-edit Wwise projects via WAAPI and saved WWU.",
        "",
        f"Desktop UI:  {prog} --gui     (Explorer double-click also opens the UI)",
        f"Browser UI:  {prog} --web     (opens in system browser; works inside Agent sandboxes)",
        "",
        "Commands:",
        f"  {prog} guide [--json]                 Print compact universal CLI/Agent quick reference",
        f"  {prog} integrate [--status|--install|--remove] Manage universal AI Agent SKILL.md discovery",
        f"  {prog} update --check | --status      Check for a new build or read installation status",
        f"  {prog} doctor [--timeout 2]           WAAPI preflight (skip when Wwise is closed)",
        f"  {prog} wwu-history --help             Trace a GUID and field in SVN",
        f"  {prog} tools list [--compact]         All tools + cli_supported",
        f"  {prog} tools describe <id> [--compact] That tool's schema and example command",
        f"  {prog} tools run <tool_id> ...        Run it (stdout JSON; default dry-run)",
        f"  {prog} tools compose ...              Compose multiple WWU edits in one atomic tx",
        f"  {prog} --help | --version | --json",
        "",
        "Tool help:",
        f"  {prog} tools describe check_loudness --compact",
        "  (tools run <id> --help only explains --params-json / --apply, not that tool)",
        "",
        "Agent loop (check WATT before hand-writing WAAPI/XML scripts):",
        f"  0. {prog} guide        read compact routing rules (WAAPI vs WWU vs BNK/VCS)",
        "  1. tools list --compact   match task and backends, check cli_supported",
        "  2. tools describe ID --compact   guidance, examples, selectors and permissions",
        "  3. tools run ID --params request.json   check ok, coverage and truncation",
        "     Standalone: omit behavior.backend. WWU: project_file and tool-specific scope.",
        "     Bank IDs or WEM files: file_drop_detect. Known ShortIDs: find_bank.",
        "     Multiple objects: one target.ids/paths array, not N processes",
        "  4. --apply only for real Wwise/file writes",
        "     VCS needs --allow-vcs --yes. Check each action's approval and effects.",
        "",
        "Examples:",
        f"  {prog} doctor",
        f"  {prog} tools describe check_loudness",
        f"  {prog} tools run check_loudness --params request.json",
        "",
    ]
    if error:
        lines.append(f"Loaded tools: unavailable ({error})")
        return "\n".join(lines).rstrip() + "\n"

    ready = sum(1 for row in tools if row.get("cli_supported"))
    lines.append(f"Loaded tools ({len(tools)} registered, {ready} CLI-ready):")
    if not tools:
        lines.append("  (none)")
        return "\n".join(lines).rstrip() + "\n"

    id_width = max(len(str(row.get("tool_id") or "")) for row in tools)
    name_width = max(len(str(row.get("display_name") or "")) for row in tools)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in tools:
        grouped.setdefault(str(row.get("category") or "general"), []).append(row)
    for category, rows in grouped.items():
        lines.append(f"  {category}")
        for row in rows:
            tool_id = str(row.get("tool_id") or "")
            name = str(row.get("display_name") or "")
            status = _tool_cli_status(row)
            task = row.get("task")
            lines.append(f"    {tool_id.ljust(id_width)}  {name.ljust(name_width)}  {status}"
                         + (f"  {task}" if task else ""))
    lines.append("")
    lines.append(f"  {prog} tools describe <tool_id>   parameters for one tool")
    return "\n".join(lines).rstrip() + "\n"


def build_overview_payload(tools: list[dict[str, Any]], *, error: str = "") -> dict[str, Any]:
    """JSON twin of the no-args overview (``--json`` with no command)."""
    from watt.version import BUILD_TIME, VERSION

    compact = [
        {
            "tool_id": row.get("tool_id"),
            "task": row.get("task", ""),
            "backends": row.get("backends", []),
            "display_name": row.get("display_name"),
            "category": row.get("category"),
            "cli_supported": bool(row.get("cli_supported")),
            "read_only": bool(row.get("read_only")),
            "mutates_project": bool(row.get("mutates_project")),
        }
        for row in tools
    ]
    guide_path = _find_compact_guide()
    payload = make_success(
        command="help",
        message="CLI overview.",
        data={
            "cli_version": VERSION,
            "build_time": BUILD_TIME,
            "prog": cli_prog(),
            "gui_flag": GUI_FLAG,
            "web_flag": WEB_FLAG,
            "guide_command": f"{cli_prog()} guide",
            "guide_path": str(guide_path) if guide_path is not None else "",
            "commands": [
                "guide",
                "integrate",
                "update",
                "doctor",
                "tools list",
                "tools describe",
                "tools run",
                "tools compose",
                "wwu-history",
                GUI_FLAG,
                WEB_FLAG,
            ],
            "tools": compact,
        },
    )
    if error:
        payload["tools_error"] = error
    return payload


def _overview_kind(argv: list[str]) -> str | None:
    """Return 'text', 'json', or 'version' when argv is an overview invocation."""
    if not argv:
        return "text"
    if argv == ["--version"]:
        return "version"
    if argv == ["--json"]:
        return "json"
    if argv in (["--help"], ["-h"], ["help"]):
        return "text"
    return None


def _emit_gui_flag_error() -> int:
    prog = cli_prog()
    emit_json(
        make_error(
            code="PARAM_ERROR",
            message="--gui must appear alone.",
            recoverable=True,
            hint=f"Open the desktop UI with `{prog} --gui`. Run `{prog} --help` for CLI commands.",
            usage=f"usage: {prog} --gui",
        ),
        exit_code=int(ExitCode.PARAM_ERROR),
    )
    return int(ExitCode.PARAM_ERROR)


def _emit_web_flag_error() -> int:
    prog = cli_prog()
    emit_json(
        make_error(
            code="PARAM_ERROR",
            message="--web only accepts optional --no-open.",
            recoverable=True,
            hint=f"Open the browser UI with `{prog} --web` (or `{prog} --web --no-open`).",
            usage=f"usage: {prog} --web [--no-open]",
        ),
        exit_code=int(ExitCode.PARAM_ERROR),
    )
    return int(ExitCode.PARAM_ERROR)


def _emit_overview(kind: str) -> int:
    from watt.version import VERSION

    if kind == "version":
        emit_text(VERSION)
        return int(ExitCode.SUCCESS)
    captured_stdout = io.StringIO()
    with contextlib.redirect_stdout(captured_stdout):
        tools, error = _load_overview_catalog()
        if kind == "json":
            payload = build_overview_payload(tools, error=error)
            _attach_update_notice(payload)
    noise = captured_stdout.getvalue()
    if noise:
        _write_stream(sys.stderr if sys.stderr is not None else sys.__stderr__, noise)
    if kind == "json":
        emit_json(payload, exit_code=int(ExitCode.SUCCESS))
        return int(ExitCode.SUCCESS)
    emit_text(format_overview_text(tools, error=error))
    return int(ExitCode.SUCCESS)


def _normalize_help_argv(raw_argv: list[str]) -> list[str]:
    """Turn `help` / `help tools` into argparse `--help`."""
    if raw_argv and raw_argv[0] == "help":
        rest = raw_argv[1:]
        return [*rest, "--help"] if rest else ["--help"]
    return raw_argv


def main(argv: list[str] | None = None) -> int:
    configure_cli_stdio()
    prev_cli_mode = os.environ.get("WATT_CLI_MODE")
    os.environ["WATT_CLI_MODE"] = "1"
    try:
        raw_argv = list(sys.argv[1:] if argv is None else argv)
        if raw_argv and raw_argv[0] == GUI_FLAG:
            return _emit_gui_flag_error()
        if raw_argv and raw_argv[0] == WEB_FLAG:
            return _emit_web_flag_error()
        raw_argv = _normalize_help_argv(raw_argv)
        overview = _overview_kind(raw_argv)
        if overview is not None:
            return _emit_overview(overview)
        parser = build_parser()
        args: argparse.Namespace | None = None
        try:
            args = parser.parse_args(raw_argv)
            if args.command == "guide" and not getattr(args, "json", False):
                content, _ = load_compact_guide()
                emit_text(content)
                return int(ExitCode.SUCCESS)
            result_path = getattr(args, "result_file", None)
            with contextlib.ExitStack() as stack:
                result = None
                if result_path is not None:
                    try:
                        if result_path.suffix.lower() != ".json" or ":" in result_path.name:
                            raise ValueError("Expected a new .json file")
                        # Reserve before dispatch so a collision cannot repeat a write.
                        result = stack.enter_context(result_path.open("x", encoding="utf-8", newline="\n"))
                    except (ValueError, OSError) as exc:
                        code = int(ExitCode.PARAM_ERROR)
                        emit_json(make_error(code="PARAM_ERROR", message=f"Cannot create --result-file: {exc}",
                                             recoverable=True, hint="Use a fresh .json path. No tool ran."),
                                  exit_code=code, compact=getattr(args, "compact", False))
                        return code
                captured_stdout = io.StringIO()
                with contextlib.redirect_stdout(captured_stdout):
                    exit_code, payload = _run(args)
                    if args.command != "update" and exit_code == ExitCode.SUCCESS:
                        _attach_update_notice(payload)
                noise = captured_stdout.getvalue()
                if noise:
                    _write_stream(sys.stderr if sys.stderr is not None else sys.__stderr__, noise)
                if args.command == "tools" and not payload.get("ok") and not getattr(args, "apply", False):
                    explain_failure(payload, getattr(args, "tool_id", None))
                emit_json(payload, exit_code=exit_code, compact=getattr(args, "compact", False), result_file=result)
                return exit_code
        except KeyboardInterrupt:
            emit_json(
                _cancelled_payload(command=_command_label(args) if args is not None else None),
                exit_code=int(ExitCode.CANCELLED),
            )
            return int(ExitCode.CANCELLED)
    except _OutputError as exc:
        _write_stream(sys.stderr if sys.stderr is not None else sys.__stderr__, f"{exc}\n")
        return int(ExitCode.INTERNAL_ERROR)
    finally:
        if prev_cli_mode is None:
            os.environ.pop("WATT_CLI_MODE", None)
        else:
            os.environ["WATT_CLI_MODE"] = prev_cli_mode


if __name__ == "__main__":
    raise SystemExit(main())
