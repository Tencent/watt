"""Authorize a WAV-only conversion or recovery against a saved Wwise project."""
from contextlib import contextmanager, ExitStack, nullcontext
from pathlib import Path, PureWindowsPath
import os
import stat

from watt.core.mono_recovery import pending_sources, recover_batch
from ..audio_source_scan import saved_sources
from ..check_streaming import authoring, transaction
from ..check_streaming.wwu_apply import bind_plan
from ..utils import ToolResult
from ..wwu_index import ACTOR, uncached_reads
from ..wwu_references import open_references
from ..wwu_request import canonical_guid, validate_request
from .impact import describe_impact


def validate_offline(params):
    options, behavior = params["tool_params"], params["behavior"]
    recovery = options.get("recover_wav")
    target = params.get("target")
    if "recover" in behavior or "live_plan_id" in behavior:
        return False, "Offline WAV operations use behavior.plan_id and tool_params.recover_wav."
    if recovery:
        if set(options) != {"project_file", "recover_wav"}:
            return False, "WAV recovery accepts only tool_params.project_file and recover_wav."
        if target == {"mode": "project"}:
            path = options["project_file"]
            if (behavior.get("apply_fix", False) is not False or behavior.get("dry_run", True) is not True
                    or "plan_id" in behavior or "selected_ids" in behavior
                    or not isinstance(path, str) or Path(path).suffix.lower() != ".wproj" or not Path(path).is_file()):
                return False, "List pending WAV recovery IDs with a saved project in preview mode only."
            return True, ""
    if behavior.get("apply_fix") and options.get("target_channels", 1) != 1:
        return False, "Only conversion to mono is supported."
    if not isinstance(target, dict) or set(target) != {"mode", "ids"}:
        return False, "WWU conversion requires explicit Sound GUIDs."
    return validate_request(params, can_write=True)


@contextmanager
def saved_session(params, context, cancelled):
    """Hold WATT's project lock during apply, without running unrelated WWU recovery."""
    project = Path(params["tool_params"]["project_file"]).absolute()
    applying = params["behavior"].get("apply_fix")
    with ExitStack() as stack:
        if applying:
            policy = getattr(context, "permission_policy", None)
            if policy is None:
                raise ValueError("Filesystem permission required.")
            policy.require_filesystem("Convert or restore WAV originals for this saved project.")
            if project.resolve() != project:
                raise ValueError("Refusing an aliased project path.")
            stack.enter_context(transaction._project_lock(project))
            authoring.ensure_project_closed(project)
        if transaction.plan_recovery_generation(project) == "pending":
            raise ValueError("Resolve pending WWU recovery before offline WAV operations.")
        # Entering open_references builds a fresh in-memory catalog for apply.
        # Allow the subsequent Sound lookup to use that very same snapshot.
        with uncached_reads() if applying else nullcontext():
            refs = stack.enter_context(open_references(project, cancelled))
        if ACTOR not in refs.units:
            raise ValueError("No Actor-Mixer physical folders declared in the project.")
        yield SavedSession(refs, params)


class SavedSession:
    def __init__(self, refs, params):
        self.refs = refs
        self.project = {"id": canonical_guid(refs.project.get("ID", "")), "filePath": str(refs.path)}
        self.behavior = params["behavior"]
        self.ids = [canonical_guid(i) for i in params["target"].get("ids", [])]

    def sources(self):
        return saved_sources(self.refs.path, self.ids, self.refs.cancelled, index=self.refs)

    def verify_project(self):
        """Recheck the complete inventory, including any newly introduced owner."""
        self.refs.verify()
        authoring.ensure_project_closed(self.refs.path)
        if transaction.plan_recovery_generation(self.refs.path) == "pending":
            raise ValueError("The project has a pending WWU transaction.")

    def _check_originals(self):
        # Reverse lookup groups lexical Originals paths. Reject reparse aliases
        # that could make a different, unselected path point at a selected file.
        setting = self.refs.project.findtext("MiscSettings/MiscSettingEntry[@Name='Originals']", "Originals")
        root = self.refs.path.parent.joinpath(*PureWindowsPath(setting).parts)
        if root != self.refs.originals:
            raise ValueError("Refusing an aliased Originals directory.")
        pending = [root]
        while pending:
            if self.refs.cancelled():
                raise InterruptedError("Operation cancelled.")
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if (entry.is_symlink() or (os.name == "nt" and
                            entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                        raise ValueError(f"Cannot exclude an aliased Originals path: {entry.path}")
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)

    def bind(self, plan):
        """Hash the approved inputs. Measurement cache hits may change across runs."""
        self._check_originals()
        inputs = {str(path): sha for path, sha in self.refs.digests().items()}
        inputs[str(self.refs.path)] = self.refs.project_hash
        # A restored backup can have the exact prior content and mtime. A new
        # file identity still requires a fresh review before another conversion.
        for row in plan["files"]:
            info = Path(row["filepath"]).stat()
            inputs[row["filepath"]] = (info.st_dev, info.st_ino)
        stable = {k: v for k, v in plan.items() if k != "wav_cache"}
        bind_plan("check-mono-originals-v1", [], stable, inputs, self.ids)
        plan["plan_id"] = stable["plan_id"]
        if self.behavior.get("apply_fix") and self.behavior["plan_id"] != plan["plan_id"]:
            raise ValueError(
                "Stale WAV preview. Check the saved project, source references and WAVs, then preview again."
            )

    def prepare_conversion(self, plan):
        pending = bool(pending_sources(self.project))
        impact = {Path(row["filepath"]): row for row in plan["impact"]["files"]}
        for row in plan["files"]:
            if row["status"] != "planned":
                continue
            blockers = list(impact[Path(row["filepath"])]["blockers"])
            if pending:
                blockers.append("pending_wav_recovery")
            for source in row["sources"]:
                canonical_guid(source["source_guid"])
            if blockers:
                row.update(status="blocked", reason=", ".join(blockers))

    def recover(self):
        expected = set(pending_sources(self.project))
        ids = sorted({sound for sound, _ in expected})
        plan = {"backend": "wwu", "project_file": str(self.refs.path)}
        if not self.ids:
            plan.update(read_only=True, recovery={"sound_ids": ids})
            return ToolResult(True, f"{len(ids)} Sound(s) in pending WAV recovery.", plan=plan)
        if not expected or sorted(self.ids) != ids:
            raise ValueError("Supply all and only the pending Sound IDs for WAV recovery.")
        # Rebuild paths and ownership from the saved project, including already
        # converted (now matching) mono files. Never follow a journal pathname.
        rows, seen, coverage = {}, set(), []
        for group in self.sources():
            for src in group:
                pair = (src["obj"]["id"], src["source_guid"])
                if pair not in expected:
                    continue
                if pair in seen or src["reason"] or not src["filepath"]:
                    raise ValueError("Cannot verify a pending WAV source.")
                seen.add(pair)
                path = Path(src["filepath"])
                row = rows.setdefault(path, {"filepath": str(path), "sources": []})
                row["sources"].append({"sound_guid": pair[0], "source_guid": pair[1]})
                coverage.append(dict(guid=pair[0], source_guid=pair[1], filepath=str(path), status="mismatched"))
        if seen != expected:
            raise ValueError("Pending WAV source identities changed.")
        plan["impact"] = describe_impact(self.refs, coverage)
        if any(row["blockers"] for row in plan["impact"]["files"]):
            raise ValueError("Cannot confirm exclusive ownership of pending WAV files.")
        files = list(rows.values())
        preview = recover_batch(files, project=self.project, cancelled=self.refs.cancelled)
        plan.update(files=preview.pop("files"), recovery=preview)
        self.bind(plan)
        if self.behavior.get("apply_fix"):
            result = recover_batch(files, project=self.project, cancelled=self.refs.cancelled,
                                   recovery_id=preview["recovery_id"], verify_project=self.verify_project)
            plan.update(files=result.pop("files"), recovery=result)
        return ToolResult(True, f"WAV recovery {plan['recovery']['status']} ({len(files)} files).",
                          plan=plan, items=plan["files"], can_fix=not self.behavior.get("apply_fix"),
                          headers=["WAV", "Status"],
                          row_func=lambda item: [item["filepath"], item["status"]])
