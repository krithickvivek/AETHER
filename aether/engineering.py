"""Software engineering on an imported project: change an isolated copy, test it, review it, and only then ask to promote it (Mission 2.9).

The lifecycle, and where each step really happens:

  understand   the Manager pins the run to the project's accepted snapshot (aether/snapshot_context.py); nothing else is ever read
  plan         the Planner decomposes the request; the Developer's preview (below) names the files and exact edits BEFORE approval
  assign       the Manager hands work to the Developer, the Reviewer and the Tester through the normal delegation messages
  copy         the Developer copies the snapshot into `projects/<id>/engineering/<run>/copy/`. The imported folder is never opened
  change       the Developer applies deterministic recipes (aether/changes.py) to the copy only
  test         the Tester runs the project's own tests on the unchanged snapshot (baseline) and on the copy, in a restricted runner
  review       the Reviewer re-derives everything from the files (parse, rule hits before/after, diff scope) and reports findings
  correct      a blocking review finding goes back to the Developer, who reverts that file (the Manager's one revision cycle)
  report       an evidence-backed completion report that keeps four facts apart: implemented, tested, reviewed, promoted
  promote      only the user's explicit decision, enforced here, copies the reviewed files into `projects/<id>/workspace/` with a backup

This module owns the evidence: `record.json` beside the copy is the one source for the diff, the test results, the review and the
promotion. It runs no process itself (test execution is aether/sandbox.py), calls no model and writes nothing outside the project's own
folder under the runs folder.
"""

import difflib
import hashlib
import json
import os
import re
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from aether import changes, fileio, modification, namecheck, reviewcheck, runcontrol
from aether.agents import Agent, AgentResult
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether import database_review
from aether.debugger import DebuggerAgent, hints_for_developer
from aether.inspection import find_secret as inspection_find_secret
from aether.ingestion import SnapshotError, SnapshotStore
from aether.llm import OllamaProvider, ProviderCancelled, ProviderError, ProviderTruncated, estimate_tokens
from aether.projects import project_id_of
from aether.reviewer import NOTES_KEY as REVIEW_KEY, Finding, ReviewReport, report_from_json
from aether.safety import guard
from aether.sandbox import SandboxError, SandboxLimits, SandboxRunner, SandboxUnavailable, engineering_test_runner
from aether.snapshot_context import stored_pin
from aether.tester import (
    NOTES_KEY as TEST_KEY, NOT_VERIFIED, TestCaseResult, TestReport, TesterAgent, choose_command, discover_tests,
)

SCHEMA = 1
ENGINEERING_DIR = "engineering"
WORKSPACE_DIR = "workspace"
RECORD_NAME = "record.json"
MAX_DIFF_CHARS = 200_000
ROUTE = "engineer"            # the three recipes (aether/changes.py), no model
MODEL_ROUTE = modification.ROUTE   # "modify": a language model proposes the edits (aether/modification.py); everything after that is deterministic
ROUTES = (ROUTE, MODEL_ROUTE)
STILL_FAILING = "still_failing"   # a failure kind: the test failed before the change and still fails after it (see EngineeringTester.failures)
NEW_FAILING = "new_failing"       # a failure kind: a test that did not exist before the change (the change added it) fails. Still a regression for blocking; only the feedback differs
MODEL_ROUNDS = 2              # the model's answer, and one repair of it
MAX_TEST_REVISIONS = 1
TEST_CORRECTION_ACTION = "revised by the code model after the test failure"   # how a test-driven correction is recorded in record["corrections"]
SCOPE_KEY = "scope_check"     # the change-scope check (P4): record field and Tester note
UNNEEDED_RULE = "unneeded-change"

# review rule that each recipe is meant to remove
TARGET_RULE = {"bare_except": "bare_except", "mutable_default": "mutable_default", "yaml_safe_load": "unsafe_deserialisation"}


class EngineeringError(Exception):
    """A refused operation with a fixed code and message, for the API (never a path or a traceback)."""

    def __init__(self, code: str, message: str, status: int = 409, details=None):
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ storage

def _check_id(value: str) -> str:
    if not isinstance(value, str) or not value.isalnum():
        raise EngineeringError("invalid_id", "That is not a valid id.", 422)
    return value


def project_folder(root: Path, project_id: str) -> Path:
    return Path(root) / "projects" / _check_id(project_id)


def engineering_dir(root: Path, project_id: str, run_id: str) -> Path:
    return project_folder(root, project_id) / ENGINEERING_DIR / _check_id(run_id)


def workspace_dir(root: Path, project_id: str) -> Path:
    return project_folder(root, project_id) / WORKSPACE_DIR


def _lock_path(root: Path, project_id: str) -> Path:
    locks = Path(root) / "projects" / ".locks"
    locks.mkdir(parents=True, exist_ok=True)
    return locks / f"{_check_id(project_id)}.engineering.lock"


def load_record(root: Path, project_id: str, run_id: str) -> dict | None:
    """The run's engineering record, or None when it has none or it is damaged (never raises)."""
    try:
        data = json.loads((engineering_dir(root, project_id, run_id) / RECORD_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, EngineeringError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA and data.get("run_id") == run_id else None


def save_record(root: Path, record: dict) -> None:
    folder = engineering_dir(root, record["project_id"], record["run_id"])
    folder.mkdir(parents=True, exist_ok=True)
    fileio.write_text_atomic(folder / RECORD_NAME, json.dumps(record, indent=1))


def is_engineering_run(context: ProjectContext) -> bool:
    """True for a run the Manager understood as work AETHER does on an imported project's snapshot (route "engineer")."""
    return context.brief is not None and context.brief.capability.get("route") in ROUTES and stored_pin(context) is not None


def is_model_run(context: ProjectContext) -> bool:
    """A run whose edits come from the code model (no recipe fits the request)."""
    return is_engineering_run(context) and not changes.select_recipes(context.requirement)


# ------------------------------------------------------------------ planning (read-only)

@dataclass
class Plan:
    recipes: list[str]
    files: dict          # path -> (new text, edits)
    skipped: list
    scanned: int
    unreadable: list

    @property
    def edit_count(self) -> int:
        return sum(len(edits) for _, edits in self.files.values())


def _reader(root: Path, pin):
    try:
        store = SnapshotStore(Path(root) / "projects")
        manifest = store.load_manifest(pin.project_id, pin.snapshot_id)
        if pin.manifest_hash and manifest.get("manifest_hash") != pin.manifest_hash:
            raise EngineeringError("snapshot_changed", "The snapshot no longer matches the one this run was pinned to.", 409)
        return store.reader(pin.project_id, pin.snapshot_id)
    except SnapshotError as error:
        raise EngineeringError("snapshot_unavailable", "The project's snapshot cannot be read, so nothing was changed.", 422) from error


class FolderReader:
    """The files of a folder, read the way a snapshot is read (relative POSIX paths, bytes). Used for the project's workspace and for the frozen starting point of a task."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def paths(self) -> list[str]:
        return sorted(p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*") if p.is_file() and not p.name.endswith(".tmp"))

    def read_bytes(self, path: str) -> bytes:
        target = (self.folder / path).resolve()
        if not target.is_relative_to(self.folder.resolve()):
            raise EngineeringError("unsafe_path", "A path would leave the folder.", 422)
        return target.read_bytes()


def starting_point(root: Path, pin):
    """(reader, "workspace" | "snapshot"): where a new task starts. After an earlier task was promoted the project has a workspace, and the next task must build on
    it, not on the original snapshot, or it would undo the earlier work and its promotion would conflict. Before any promotion it is the accepted snapshot."""
    workspace = workspace_dir(root, pin.project_id)
    if workspace.is_dir():
        return FolderReader(workspace), "workspace"
    return _reader(root, pin), "snapshot"


def baseline(root: Path, pin, record: dict):
    """The files a task's changes are measured against: the frozen copy of the workspace it started from, or the snapshot."""
    if record.get("base") == "workspace":
        return FolderReader(engineering_dir(root, pin.project_id, record["run_id"]) / "base")
    return _reader(root, pin)


def plan_changes(reader, recipes: list[str]) -> Plan:
    """Which files the recipes would change, and how. Reads only the snapshot; writes nothing."""
    files, skipped, unreadable, scanned = {}, [], [], 0
    for path in sorted(p for p in reader.paths() if p.endswith(".py")):
        try:
            data = reader.read_bytes(path)
            if data.startswith(b"\xef\xbb\xbf"):
                raise UnicodeDecodeError("utf-8", b"", 0, 1, "byte-order mark")
            text = data.decode("utf-8")
        except (UnicodeDecodeError, SnapshotError):
            unreadable.append({"path": path, "reason": "not plain UTF-8 text, so it was not changed"})
            continue
        scanned += 1
        new, edits, skip = changes.apply_recipes(path, text, recipes)
        skipped += skip
        if edits and new != text:
            files[path] = (new, edits)
    return Plan(recipes, files, skipped, scanned, unreadable)


def _describe(plan: Plan) -> str:
    if not plan.files:
        return f"The recipes found nothing to change in {plan.scanned} Python file(s)."
    names = ", ".join(f"{path} ({len(edits)})" for path, (_, edits) in list(plan.files.items())[:6])
    more = f" and {len(plan.files) - 6} more" if len(plan.files) > 6 else ""
    return f"Change {plan.edit_count} place(s) in {len(plan.files)} file(s) of a COPY: {names}{more}."


# ------------------------------------------------------------------ the Developer

class EngineeringDeveloper(Agent):
    name = "Developer"
    action = "Edit an isolated working copy"
    checkpoint = "A"
    checkpoint_title = "Approve the plan before a working copy of the project is changed"
    depends_on = ("Planner",)

    def __init__(self, store: RunStore | None = None, provider=None, runner: SandboxRunner | None = None):
        self.store = store or RunStore()
        self.provider = provider   # the code model for requests no recipe fits; None means the configured local model
        self.runner = runner       # runs the project's tests on the unchanged snapshot to show the model real failures; None means the configured engineering runner

    def _baseline_failures(self, context: ProjectContext, reader, texts: dict[str, str]) -> list[dict]:
        """The tests that fail in the unchanged snapshot, with their real output, to show the model with the request. [] when nothing can be shown: no tests, a test
        framework that needs a dependency, Safety not allowing the run, no usable runner, or a run that does not finish. It runs the same allow-listed command, with the same
        Safety check and the same runner, as the Tester, on the snapshot only (never on a changed copy), and it can only add text to the prompt: it changes no file and no verdict."""
        try:
            ids, frameworks, problems = discover_tests(texts)
            if not ids or problems or "pytest" in frameworks:
                return []
            command = choose_command(texts)
            allowed, _why = guard(self.bus, "probe_tests", f"Run {' '.join(command)[:100]} on the unchanged project to show the model its failing tests", texts, command=list(command), paths=sorted(texts))
            if not allowed:
                return []
            runner = self.runner or engineering_test_runner()
            usable, _reason = runner.available()
            if not usable or runcontrol.cancelled():
                return []
            # The probe is bounded on its own, to a tenth of the model stage's limit (60 s at most, 1 s at least): it is not a model attempt, so it is not charged to the
            # stage's clock (see _run_model), and a slow or hung test run therefore cannot hold the run for longer than that. An invalid AETHER_MODEL_DEADLINE raises
            # ValueError here and means no probe; the model stage then refuses it loudly as before.
            wall = max(1, min(SandboxLimits().wall_seconds, int(runcontrol.deadline_seconds() / 10)))
            result = runner.run({p: reader.read_bytes(p) for p in reader.paths()}, command, SandboxLimits(wall_seconds=wall))
            report = TesterAgent._interpret(result, command, ids)
        except (SandboxError, SandboxUnavailable, OSError, ValueError):
            return []
        return [{"test": t.id, "message": t.message} for t in report.tests if t.outcome in ("failed", "error")]

    def _model(self):
        """(provider, None), or (None, why not)."""
        if self.provider is not None:
            return self.provider, None
        try:
            return OllamaProvider(), None
        except ValueError as error:
            return None, str(error)

    @staticmethod
    def _ready(provider) -> tuple[bool, str]:
        try:
            return provider.ready()
        except Exception as error:   # a provider must not raise from ready(); if it does, the model is not usable
            return False, f"{type(error).__name__}"

    # what the user sees at Checkpoint A: the real plan, computed from the snapshot
    def preview(self, context: ProjectContext) -> str:
        pin = stored_pin(context)
        recipes = changes.select_recipes(context.requirement)
        if pin is None:
            return "No change can be planned: this run is not tied to a project snapshot."
        if not recipes:
            return self._preview_model(context, pin)
        try:
            plan = plan_changes(starting_point(self.store.root, pin)[0], recipes)
        except EngineeringError as error:
            return error.message
        return (_describe(plan) + " Nothing in the imported folder is touched or run; the copy is separate. "
                "The project's tests will be run only if a restricted test runner is configured; otherwise they are reported as not run.")

    def _preview_model(self, context: ProjectContext, pin) -> str:
        try:
            plan = plan_model(self.store.root, pin, context.requirement)
        except EngineeringError as error:
            return error.message
        provider, why = self._model()
        ready, reason = (False, why) if provider is None else self._ready(provider)
        if not plan["files"]:
            return "Nothing in the project resembles this request, so no file can be selected. Name the file or function, and nothing will be changed."
        names = ", ".join(f"{f['path']}" for f in plan["files"])
        model = "the local code model" if provider is None else f"the local code model ({getattr(provider, 'name', 'model')})"
        state = "The model is ready." if ready else f"The model is NOT ready ({reason}): approving would stop with nothing changed."
        return (f"After you approve, {model} is shown these {len(plan['files'])} file(s) from the snapshot and asked for edits: {names}. Its edits are checked "
                f"(path, syntax, imports, scope), applied to a COPY, reviewed independently and tested; nothing reaches the project until you approve a promotion. "
                f"{state} The exact edits are not known until then.")

    def run(self, context: ProjectContext) -> AgentResult:
        pin = stored_pin(context)
        if pin is None:
            return AgentResult(FAILED, "This run is not tied to a project snapshot.")
        recipes = changes.select_recipes(context.requirement)
        try:
            if not recipes:
                return self._run_model(context, pin)
            reader, base_kind = starting_point(self.store.root, pin)
            plan = plan_changes(reader, recipes)
            record = self._copy_and_change(context, pin, reader, plan, recipes, base_kind)
        except EngineeringError as error:
            return AgentResult(FAILED, error.message)
        except OSError as error:
            return AgentResult(FAILED, f"The working copy could not be written ({type(error).__name__}).")
        save_record(self.store.root, record)
        if not record["changes"]:
            detail = "No change was needed: " + _describe(plan)
        else:
            detail = (f"Changed {sum(len(c['edits']) for c in record['changes'])} place(s) in {len(record['changes'])} file(s) of the working copy; "
                      f"the original folder and the snapshot were not touched.")
        if plan.skipped:
            detail += f" {len(plan.skipped)} candidate(s) were left alone (see the record)."
        return AgentResult(DONE, detail, notes={"engineering": json.dumps({"recipes": recipes, "files": len(record["changes"])})})

    def _prepare_copy(self, context: ProjectContext, pin, reader, base_kind: str = "snapshot") -> Path:
        folder = engineering_dir(self.store.root, pin.project_id, context.run_id)
        copy = folder / "copy"
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=False)
        copy.mkdir(parents=True)
        targets = [copy] + ([folder / "base"] if base_kind == "workspace" else [])   # a workspace start is frozen beside the copy: it is what the review and tests compare with
        for target_root in targets:
            target_root.mkdir(parents=True, exist_ok=True)
            resolved = target_root.resolve()
            for path in reader.paths():
                target = (target_root / path).resolve()
                if not target.is_relative_to(resolved):
                    raise EngineeringError("unsafe_path", "A project path would leave the working copy; nothing was changed.", 422)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(reader.read_bytes(path))
        return copy

    def _copy_and_change(self, context: ProjectContext, pin, reader, plan: Plan, recipes: list[str], base_kind: str = "snapshot") -> dict:
        copy = self._prepare_copy(context, pin, reader, base_kind)
        rows, diff = [], []
        for path, (new_text, edits) in plan.files.items():
            before = reader.read_bytes(path)
            after = new_text.encode("utf-8")
            (copy / path).write_bytes(after)
            rows.append({"path": path, "kind": "modify", "edits": edits, "before_sha256": _sha(before), "after_sha256": _sha(after), "reverted": False})
            diff.append(changes.unified_diff(path, before.decode("utf-8"), new_text))
        return {"schema": SCHEMA, "run_id": context.run_id, "project_id": pin.project_id, "snapshot_id": pin.snapshot_id, "source": "recipes",
                "manifest_hash": pin.manifest_hash, "requirement": context.requirement, "recipes": recipes, "created_at": _now(), "base": base_kind,
                "files_in_copy": len(reader.paths()), "changes": rows, "skipped": plan.skipped + plan.unreadable, "diff": "".join(diff)[:MAX_DIFF_CHARS],
                "review": None, "tests": None, "promotion": {"state": "not_requested"}, "corrections": []}

    # ---- the code-model path: the model proposes, everything else is deterministic and recorded
    def _base_record(self, context: ProjectContext, pin, file_count: int, base_kind: str = "snapshot") -> dict:
        return {"schema": SCHEMA, "base": base_kind, "run_id": context.run_id, "project_id": pin.project_id, "snapshot_id": pin.snapshot_id, "source": "model",
                "manifest_hash": pin.manifest_hash, "requirement": context.requirement, "recipes": [], "created_at": _now(), "files_in_copy": file_count,
                "stage_started": time.time(),   # wall-clock start of the model stage: the overall deadline counts from here across every attempt, retry and correction
                "changes": [], "skipped": [], "diff": "", "review": None, "tests": None, "promotion": {"state": "not_requested"}, "corrections": [],
                "model": None, "attempts": [], "context_files": [], "outcome": None}

    def _refuse(self, context: ProjectContext, pin, record: dict, reason: str, state: str = "refused") -> AgentResult:
        """Nothing is left changed. The reason and every attempt are kept as evidence, the working copy is deleted, and the run stops here, honestly.
        `state` is "refused" (the change could not be made safely) or "cancelled" (the person stopped it). Either way no edit survives, so nothing can be reviewed,
        tested or promoted from this record."""
        folder = engineering_dir(self.store.root, pin.project_id, context.run_id)
        if folder.exists():
            shutil.rmtree(folder)
        record["changes"], record["diff"], record["review"], record["tests"] = [], "", None, None
        record["outcome"] = {"state": state, "reason": reason[:600], "at": _now()}
        save_record(self.store.root, record)
        return AgentResult(FAILED, reason[:300], notes={"engineering": json.dumps({"source": "model", state: True})})

    @staticmethod
    def _stage_left(record: dict) -> float:
        """Seconds left of the model stage's overall time limit (all attempts, retries and corrections of this run share it)."""
        started = record.get("stage_started")
        return float("inf") if started is None else runcontrol.remaining(float(started), runcontrol.deadline_seconds())

    @staticmethod
    def _editable_texts(files: dict[str, bytes]) -> dict[str, str]:
        out = {}
        for path, data in files.items():
            if path.endswith(modification.EDITABLE_SUFFIXES) and len(data) <= modification.MAX_FILE_BYTES:
                try:
                    out[path] = data.decode("utf-8")
                except UnicodeDecodeError:
                    continue
        return out

    def _ask(self, provider, requirement: str, shown: dict, tree: list[str], base: dict, existing: set[str], project_texts: dict, record: dict,
             lead: str = modification.REJECTED, heading: str = "Files", rounds: int = MODEL_ROUNDS, problems: list[str] | None = None, label: str = "propose",
             evidence: str = ""):
        """Ask the model for edits, apply and validate them, and give the problems back to it once. Returns (Applied or None, last problems)."""
        previous = ""
        system_tokens = estimate_tokens(modification.SYSTEM_PROMPT)
        budget = provider.prompt_budget_tokens()   # None for a provider without a fixed context window
        last: list[str] = []
        try:
            per_call = getattr(getattr(provider, "profile", None), "total_timeout", None)
            self._stage_left(record)
        except ValueError as error:   # an invalid AETHER_MODEL_DEADLINE is refused loudly, not replaced
            record["attempts"].append({"stage": label, "round": 1, "outcome": "model_error", "problems": [str(error)[:300]], "excerpt": "", "note": ""})
            return None, [str(error)]
        for round_ in range(1, rounds + 1):
            def note(outcome: str, found: list[str], text: str = "", proposal_note: str = "", noops: list[str] | tuple = ()) -> None:
                entry = {"stage": label, "round": round_, "outcome": outcome, "problems": found[:12],
                         "excerpt": modification.diagnostic_excerpt(text) if outcome != "accepted" else "", "note": proposal_note}
                if noops:   # blocks that changed nothing were skipped: on record, so an accepted answer's skipped blocks are not invisible
                    entry["noop_blocks"] = list(noops)[:12]
                record["attempts"].append(entry)
            if runcontrol.cancelled():
                found = ["Cancelled by the user before the model was asked again. Nothing was applied."]
                note("cancelled", found)
                return None, found
            left = self._stage_left(record)
            if left <= 0:   # no new attempt is started after the overall limit
                found = [f"The model stage's overall time limit ({runcontrol.deadline_seconds():g} s for all attempts together) was reached, so no further attempt was started."]
                note("deadline", found)
                return None, found
            fitted = modification.fit_prompt(requirement, shown, tree, problems, previous, heading, lead, budget, system_tokens, evidence)
            if fitted is None:
                found = [f"The files to change do not fit the code model's context window (about {budget} tokens for the prompt), so nothing was sent to it. "
                         "Ask for a change in a smaller part of the project."]
                note("model_error", found)
                return None, found
            prompt, shown_paths = fitted
            try:
                answer = provider.complete(modification.SYSTEM_PROMPT, prompt, timeout=min(left, per_call) if per_call else left)
            except ProviderCancelled:
                found = ["Cancelled by the user while the model was answering. The unfinished answer was discarded and nothing was applied."]
                note("cancelled", found)
                return None, found
            except ProviderTruncated as error:
                # An answer that ran out of room is NOT parsed or applied: it is incomplete by definition. Its text is kept (bounded) only as evidence.
                found = [f"{error} The incomplete answer was not applied."]
                note("truncated", found, getattr(error, "partial", ""))
                last = found
                previous, problems = "", ["Your previous answer was cut off before it was finished. Reply with ONLY the single smallest edit block that does what is asked, with no explanation."]
                continue
            except ProviderError as error:
                if self._stage_left(record) <= 1:   # the call was cut at the overall limit (its time was capped to what remained): whatever it had produced is discarded
                    found = [f"The model stage's overall time limit ({runcontrol.deadline_seconds():g} s for all attempts together) was reached during this call. "
                             "Its unfinished output was discarded and nothing was applied."]
                    note("deadline", found)
                    return None, found
                note("model_error", [str(error)[:300]])
                return None, [f"The code model could not answer: {error}"]
            if self._stage_left(record) <= 0:   # a provider that cannot be interrupted may answer after the limit: a late answer is dropped, not parsed
                found = [f"The model stage's overall time limit ({runcontrol.deadline_seconds():g} s for all attempts together) passed while the model was answering. "
                         "The late answer was discarded and nothing was applied."]
                note("deadline", found)
                return None, found
            if runcontrol.cancelled():   # a provider that cannot be interrupted still finished its call: its answer is dropped, not parsed
                found = ["Cancelled by the user. The answer that arrived was discarded and nothing was applied."]
                note("cancelled", found)
                return None, found
            proposal = modification.parse_proposal(answer)
            found = list(proposal.problems)
            outcome = "malformed" if found else "rejected"
            if not found:
                existing_here = existing
                invented = sorted({e.path for e in proposal.edits if e.search.strip() and e.path not in existing_here and not modification.path_problem(e.path, False)})
                unseen = sorted({e.path for e in proposal.edits if e.search.strip() and e.path in existing_here and e.path not in shown_paths and not modification.path_problem(e.path, False)})
                found += [f"{path} does not exist in the project (the files shown are: {', '.join(shown_paths)}); a file path may not be invented." for path in invented]
                found += [f"{path} was not shown to you, so its text was guessed. Edit only the files shown ({', '.join(shown_paths)}), or create a new file." for path in unseen]
            applied = None
            if not found:
                applied = modification.apply_edits(base, proposal.edits, existing)
                found = list(applied.problems)
            if not found:
                found = modification.validate_texts(applied.texts, base, project_texts)
            note("rejected" if found and outcome != "malformed" else outcome if found else "accepted", found, answer, proposal.note, applied.noop_blocks if applied else ())
            if not found:
                return applied, []
            last = found
            if outcome == "malformed":   # a malformed answer is not fed back (it would only teach the model its own mistake); the exact format problems are
                previous, problems = "", found + ["Start every block with its own FILE: line and include all three markers: <<<<<<< SEARCH, =======, >>>>>>> REPLACE."]
            else:
                previous, problems = answer, found
        return None, last

    def _run_model(self, context: ProjectContext, pin) -> AgentResult:
        reader, base_kind = starting_point(self.store.root, pin)
        paths = reader.paths()
        record = self._base_record(context, pin, len(paths), base_kind)
        texts, unreadable = modification.python_texts(reader)
        record["skipped"] = unreadable
        picked = modification.select_files(texts, context.requirement)
        record["context_files"] = picked
        if not picked:
            return self._refuse(context, pin, record, "Nothing in the project resembles the request, so no file could be selected to change. Name the file or function and ask again.")
        provider, why = self._model()
        if provider is None:
            return self._refuse(context, pin, record, f"The code model cannot be used: {why}")
        ready, reason = self._ready(provider)
        record["model"] = getattr(provider, "name", "model")
        if not ready:
            return self._refuse(context, pin, record, f"The code model is not available: {reason}")
        files = {p: reader.read_bytes(p) for p in paths}
        base = self._editable_texts(files)
        shown = {f["path"]: texts[f["path"]] for f in picked}
        probe_began = time.time()
        failing = self._baseline_failures(context, reader, texts)
        spent = max(0.0, time.time() - probe_began)
        record["stage_started"] = float(record["stage_started"]) + spent   # the probe is not a model attempt: the model stage's limit counts the model's time, and the probe has its own bound
        record["baseline_seconds"] = round(spent, 2)
        record["baseline_failing"] = [f["test"] for f in failing]   # what the model was shown (ids only; the output is in the Tester's report)
        if runcontrol.cancelled():
            return self._refuse(context, pin, record, "Cancelled by the user while the code model was working. Nothing was changed.", state="cancelled")
        applied, problems = self._ask(provider, context.requirement, shown, sorted(paths), base, set(paths), texts, record, evidence=modification.failing_tests_section(failing))
        if runcontrol.cancelled():
            return self._refuse(context, pin, record, "Cancelled by the user while the code model was working. Nothing was changed.", state="cancelled")
        if applied is None or not applied.texts:
            reason = ("The code model's proposal could not be used after " + str(len(record["attempts"])) + " attempt(s): " + (problems[0] if problems else "it changed nothing") +
                      " Nothing was changed.")
            return self._refuse(context, pin, record, reason)
        copy = self._prepare_copy(context, pin, reader, base_kind)
        rows, diff = [], []
        for path in sorted(applied.texts):
            new_text, created = applied.texts[path], path in applied.created
            before_bytes = b"" if created else files[path]
            before_text = "" if created else before_bytes.decode("utf-8")
            target = copy / path
            target.parent.mkdir(parents=True, exist_ok=True)
            after_bytes = new_text.encode("utf-8")
            target.write_bytes(after_bytes)
            rows.append({"path": path, "kind": "created" if created else "modify", "edits": modification.summarize_edits(before_text, new_text), "reverted": False,
                         "before_sha256": _sha(before_bytes), "after_sha256": _sha(after_bytes), "added": sum(1 for _ in new_text.splitlines()) if created else 0})
            diff.append(changes.unified_diff(path, before_text, new_text, created=created))
        record["changes"] = rows
        record["diff"] = "".join(diff)[:MAX_DIFF_CHARS]
        record["note"] = next((a["note"] for a in reversed(record["attempts"]) if a.get("note")), "")
        record["checks"] = {"syntax": [{"path": p, "checked": modification.checkable(p)} for p in sorted(applied.texts)], "imports": "no new import problem versus the snapshot"}
        save_record(self.store.root, record)
        detail = (f"The code model ({record['model']}) proposed {len(rows)} file(s) ({applied.changed_lines} changed line(s)); they passed the path, syntax and import checks "
                  f"on attempt {len(record['attempts'])} and were applied to the working copy only. The original folder and the snapshot were not touched.")
        return AgentResult(DONE, detail, notes={"engineering": json.dumps({"source": "model", "files": len(rows), "model": record["model"]})})

    # the Manager's one revision cycle after a review
    def revise(self, context: ProjectContext, findings: list[dict]) -> AgentResult:
        pin = stored_pin(context)
        record = None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)
        if pin is None or record is None:
            return AgentResult(FAILED, "There is no working copy to correct.")
        if record.get("source") == "model":
            return self._revise_model(context, pin, record, findings, stage="review")
        blocked = {f.get("path") for f in findings if f.get("rule") in ("syntax-error", "unexpected-change", "new-finding", "fix-ineffective")}
        reader = baseline(self.store.root, pin, record)
        copy = engineering_dir(self.store.root, pin.project_id, context.run_id) / "copy"
        reverted = []
        for row in record["changes"]:
            if row["path"] in blocked and not row["reverted"]:
                (copy / row["path"]).write_bytes(reader.read_bytes(row["path"]))
                row["reverted"] = True
                record["corrections"].append({"path": row["path"], "action": "reverted to the snapshot version", "at": _now(),
                                              "because": sorted(f["rule"] for f in findings if f.get("path") == row["path"])})
                reverted.append(row["path"])
        if not reverted:
            return AgentResult(FAILED, "None of the findings can be corrected by reverting a file.")
        record["diff"] = _diff_of(record, reader, copy)
        save_record(self.store.root, record)
        return AgentResult(DONE, f"Reverted {len(reverted)} file(s) to the snapshot version: {', '.join(reverted)}", notes={"revised_files": ",".join(reverted)})

    # the Manager's correction after the tests failed
    def revise_after_tests(self, context: ProjectContext, failures: list[dict]) -> AgentResult:
        pin = stored_pin(context)
        record = None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)
        if pin is None or record is None or record.get("source") != "model":
            return AgentResult(FAILED, "Only a change written by the code model is corrected after a test failure; there is nothing to correct here.")
        rule = {STILL_FAILING: "test-still-failing", NEW_FAILING: "new-test-failing"}
        rows = [{"rule": rule.get(f.get("kind"), "test-failure"), "path": "", "line": None, "message": f"{f['test']}: {f['failure']}"[:700]}
                for f in failures[:6]]
        # The Debugger's diagnosis (aether/debugger.py), when the Manager obtained one: where each failure is and whether the change wrote that code. The source files
        # it points at are shown to the model as well, so a cause outside the files it changed can be corrected there; every check on the answer still applies.
        hints, hint_files = hints_for_developer(json.dumps({"items": [f["diagnosis"] for f in failures if isinstance(f.get("diagnosis"), dict)]}), failures[:6])
        return self._revise_model(context, pin, record, rows, stage="tests", hints=hints, hint_files=hint_files)

    def _revise_model(self, context: ProjectContext, pin, record: dict, findings: list[dict], stage: str, hints: list[str] | tuple = (),
                      hint_files: list[str] | tuple = ()) -> AgentResult:
        if runcontrol.cancelled():
            return self._refuse(context, pin, record, "Cancelled by the user before the correction started. The change was removed and nothing can be promoted.", state="cancelled")
        reader = baseline(self.store.root, pin, record)
        copy = engineering_dir(self.store.root, pin.project_id, context.run_id) / "copy"
        live = [r for r in record["changes"] if not r["reverted"]]
        blocked = {f.get("path") for f in findings if f.get("path")}
        problems = [(f"{f['rule']} in {f['path']}" + (f" line {f['line']}" if f.get("line") else "") + f": {f['message']}") if f.get("path") else f["message"] for f in findings[:10]]
        problems += list(hints)[:6]
        provider, why = self._model()
        outcome, applied, failure = None, None, ""
        if provider is None:
            failure = f"The code model cannot be used: {why}"
        else:
            ready, reason = self._ready(provider)
            if not ready:
                failure = f"The code model is not available: {reason}"
        if not failure:
            current = self._editable_texts({p.relative_to(copy).as_posix(): p.read_bytes() for p in copy.rglob("*") if p.is_file()})
            project = {p: t for p, t in current.items() if p.endswith(".py")}
            shown = {r["path"]: current[r["path"]] for r in live if r["path"] in current}
            for f in record.get("context_files", []):
                if len(shown) < modification.CONTEXT_SOURCES + modification.CONTEXT_TESTS and f["path"] in current and f["path"] not in shown:
                    shown[f["path"]] = current[f["path"]]
            for path in list(hint_files)[:2]:   # the Debugger's suspects (project source files, never tests), in addition to the usual context
                if path in current and path not in shown:
                    shown[path] = current[path]
            still_failing = any(f.get("rule") == "test-still-failing" for f in findings)
            new_failing = any(f.get("rule") == "new-test-failing" for f in findings)
            old_failing = any(f.get("rule") == "test-failure" for f in findings)
            lead = ("THE INDEPENDENT REVIEW OF YOUR CHANGE FOUND THESE PROBLEMS. The files below already contain your earlier edits. Reply with the edit blocks that fix them:"
                    if stage == "review" else
                    "THE TEST(S) THIS REQUEST IS ABOUT STILL FAIL AFTER YOUR CHANGE (they failed before it too, so your change did not fix them). The files below already contain your earlier edits. "
                    "Find the real cause, which may be in a different file than the one you changed. Fix the code, not the tests, and reply with the edit blocks:"
                    if still_failing else
                    ("SOME OF THE PROJECT'S EXISTING TESTS FAILED AFTER YOUR CHANGE (they passed before it), AND " if old_failing else "") +
                    "THE TEST(S) YOUR CHANGE ADDED FAIL (they did not exist before your change, so they never passed). The files below already contain your earlier edits. "
                    "The request says what is correct: fix the code if it does not do what the request asks, or the new test if it checks something the request did not ask for. "
                    "Do not change what the existing tests assert, and reply with the edit blocks:"
                    if new_failing else
                    "THE PROJECT'S TESTS FAILED AFTER YOUR CHANGE (the same tests passed before it). The files below already contain your earlier edits. Fix the code, not the tests, and reply with the edit blocks:")
            applied, problems_after = self._ask(provider, context.requirement, shown, sorted(current), current, set(current), project, record, lead=lead,
                                                heading="Files as they are NOW in the working copy", problems=problems, label=f"revise after {stage}")
            if runcontrol.cancelled():
                return self._refuse(context, pin, record, "Cancelled by the user while the code model was correcting the change. The change was removed and nothing can be promoted.",
                                    state="cancelled")
            if applied is None or not applied.texts:
                failure = "The code model's correction could not be used: " + (problems_after[0] if problems_after else "it changed nothing") + "."
        if failure:
            if stage == "tests":   # reverting everything would only hide the failure: leave the findings open and say so
                save_record(self.store.root, record)
                return AgentResult(FAILED, failure + " The failing tests stay on record and promotion stays blocked.")
            reverted = []
            for row in live:
                if row["path"] in blocked:   # review findings only: put the blocked files back (a created file is removed)
                    if row["kind"] == "created":
                        (copy / row["path"]).unlink(missing_ok=True)
                    else:
                        (copy / row["path"]).write_bytes(reader.read_bytes(row["path"]))
                    row["reverted"] = True
                    record["corrections"].append({"path": row["path"], "action": "reverted to the snapshot version (the model could not correct it)", "at": _now(),
                                                  "because": sorted(f["rule"] for f in findings if f.get("path") == row["path"])})
                    reverted.append(row["path"])
            if not reverted:
                save_record(self.store.root, record)
                return AgentResult(FAILED, failure)
            record["diff"] = _diff_of(record, reader, copy)
            record.pop(SCOPE_KEY, None)
            save_record(self.store.root, record)
            return AgentResult(DONE, f"{failure} Reverted {len(reverted)} file(s) instead: {', '.join(reverted)}", notes={"revised_files": ",".join(reverted)})
        by_path = {r["path"]: r for r in record["changes"]}
        files = {p: reader.read_bytes(p) for p in reader.paths()}
        for path in sorted(applied.texts):
            new_text = applied.texts[path]
            existed = path in files
            before_text = files[path].decode("utf-8") if existed else ""
            target = copy / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(new_text.encode("utf-8"))
            row = by_path.get(path)
            if row is None:
                row = {"path": path, "kind": "modify" if existed else "created", "reverted": False, "before_sha256": _sha(files.get(path, b""))}
                record["changes"].append(row)
                by_path[path] = row
            row.update(edits=modification.summarize_edits(before_text, new_text), after_sha256=_sha(new_text.encode("utf-8")), reverted=False)
            if existed and new_text == before_text:   # the correction undid the change entirely
                row["reverted"] = True
            record["corrections"].append({"path": path, "action": "revised by the code model after the review" if stage == "review" else TEST_CORRECTION_ACTION, "at": _now(),
                                          "because": sorted({f["rule"] for f in findings} or {"test-failure"})})
        record["diff"] = _diff_of(record, reader, copy)
        record.pop(SCOPE_KEY, None)   # evidence about the files before this revision no longer describes them
        record["review"] = None if stage == "review" else record.get("review")   # a revised change is reviewed again from scratch
        if stage == "tests":
            record["review"], record["tests"] = None, None
        save_record(self.store.root, record)
        return AgentResult(DONE, f"The code model revised {len(applied.texts)} file(s) after the {stage} findings: {', '.join(sorted(applied.texts))}", notes={"revised_files": ",".join(sorted(applied.texts))})


def plan_model(root: Path, pin, requirement: str) -> dict:
    """Which of the project's files the code model would be shown for this request. Reads only the project (its workspace if an earlier change was promoted, otherwise the snapshot); writes nothing and calls no model."""
    reader = starting_point(root, pin)[0]
    texts, unreadable = modification.python_texts(reader)
    return {"files": modification.select_files(texts, requirement), "unreadable": unreadable, "file_count": len(reader.paths())}


def _diff_of(record: dict, reader, copy: Path) -> str:
    out = []
    names = set(reader.paths())
    for row in record["changes"]:
        if row["reverted"]:
            continue
        created = row["path"] not in names
        before = "" if created else reader.read_bytes(row["path"]).decode("utf-8")
        out.append(changes.unified_diff(row["path"], before, (copy / row["path"]).read_text(encoding="utf-8"), created=created))
    return "".join(out)[:MAX_DIFF_CHARS]



# ------------------------------------------------------------------ the Reviewer

def _hits(path: str, text: str) -> Counter:
    return Counter(h["rule"] for h in reviewcheck.python_rule_hits(path, text))


class EngineeringReviewer(Agent):
    name = "Reviewer"
    action = "Independently review the change"
    depends_on = ("Developer",)

    def __init__(self, store: RunStore | None = None):
        self.store = store or RunStore()

    def preview(self, context: ProjectContext) -> str:
        return "Re-check every changed file against the snapshot it came from."

    def run(self, context: ProjectContext) -> AgentResult:
        pin = stored_pin(context)
        record = None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)
        if pin is None or record is None:
            return AgentResult(FAILED, "There is no working copy to review.")
        reader = baseline(self.store.root, pin, record)
        copy = engineering_dir(self.store.root, pin.project_id, context.run_id) / "copy"
        model = record.get("source") == "model"
        findings = self._examine_model(pin, record, reader, copy) if model else self._examine(pin, record, reader, copy)
        db_findings, db_summary = self._database(record, reader, copy)
        findings += db_findings
        blocking = [f for f in findings if f.severity in ("blocker", "major")]
        report = ReviewReport(verdict="changes_requested" if blocking else "ok", files_reviewed=len([r for r in record["changes"] if not r["reverted"]]),
                              findings=findings, source="engineering review of the working copy against its snapshot", database=db_summary,
                              not_checked=(["Behaviour: only the project's own tests, if they ran, check that the code does what was asked.",
                                            "Whether the model understood the request: the review checks structure, safety rules and scope, not intent."] if model else
                                           ["Behaviour: only the project's own tests, if they ran, check that the code still behaves as before.",
                                            "Whether each change is the right fix for the project: the recipes are mechanical and the review checks them, not intent."]))
        record["review"] = {"verdict": report.verdict, "files_reviewed": report.files_reviewed, "at": _now(),
                            "findings": [{"path": f.path, "line": f.line, "severity": f.severity, "rule": f.rule, "message": f.message,
                                          "recommendation": f.recommendation, **({"certainty": f.certainty} if f.certainty else {})} for f in findings]}
        if db_summary is not None:
            record["review"]["database"] = {k: db_summary[k] for k in ("state", "dialect", "counts", "introduced", "already_present") if k in db_summary}
        save_record(self.store.root, record)
        raised = [{"kind": "issue", "summary": f"{f.rule}: {f.message}"[:280], "payload": {"rule": f.rule, "path": f.path, "severity": f.severity}} for f in blocking[:5]]
        detail = (f"{'No blocking findings' if not blocking else str(len(blocking)) + ' blocking finding(s)'}; {len(findings)} finding(s) in total "
                  f"over {report.files_reviewed} changed file(s).")
        return AgentResult(DONE, detail, notes={REVIEW_KEY: report.to_json()}, raised=raised)

    def _database(self, record: dict, reader, copy: Path) -> tuple[list[Finding], dict | None]:
        """The database specialist on this change: only when a changed file is SQL or Python that defines models or holds SQL. The project's
        database files are read from the snapshot (before) and the working copy (after); only findings the change introduced are reported, so
        a problem already in the project is not blamed on it. Nothing is executed and no database is opened."""
        rows = [row for row in record["changes"] if not row["reverted"]]
        changed: dict[str, str] = {}
        for row in rows:
            try:
                changed[row["path"]] = (copy / row["path"]).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        if not any(database_review.is_database_path(p, t) for p, t in changed.items()):
            return [], None
        before: dict[str, str] = {}
        budget = database_review.MAX_SQL_FILES + database_review.MAX_PY_FILES
        for path in sorted(reader.paths()):
            if budget <= 0:
                break
            if not (path.lower().endswith(".sql") or path.endswith(".py")):
                continue
            budget -= 1
            try:
                data = reader.read_bytes(path)
                text = data.decode("utf-8") if len(data) <= database_review.MAX_TEXT_BYTES else None
            except (SnapshotError, OSError, KeyError, UnicodeDecodeError):
                continue
            if text is not None and database_review.is_database_path(path, text):
                before[path] = text
        after = dict(before)
        for path, text in changed.items():
            if database_review.is_database_path(path, text):
                after[path] = text
            else:
                after.pop(path, None)
        old, new = database_review.review_database(before), database_review.review_database(after)
        introduced, already = database_review.compare(old, new)
        findings = [Finding(f.path, f.line, database_review.SEVERITY[f.certainty], f.rule,
                            f"{database_review.LABEL[f.certainty]}: {f.message} (introduced by this change)", f.recommendation, f.certainty)
                    for f in introduced]
        return findings, {**new.summary, "introduced": len(introduced), "already_present": already}

    def _examine_model(self, pin, record: dict, reader, copy: Path) -> list[Finding]:
        """Review a change the code model wrote. Everything is re-derived from the files on disk: the record is only told what to expect, never trusted."""
        findings: list[Finding] = []

        def add(path, line, severity, rule, message, recommendation):
            findings.append(Finding(path=path, line=line, severity=severity, rule=rule, message=message, recommendation=recommendation))

        try:
            check = SnapshotStore(self.store.root / "projects").verify(pin.project_id, pin.snapshot_id)
        except SnapshotError:
            check = {"ok": False}
        if not check["ok"]:
            add("", None, "blocker", "snapshot-modified", "The snapshot no longer matches its manifest, so the comparison cannot be trusted.", "Re-import the project.")
        rows = {row["path"]: row for row in record["changes"] if not row["reverted"]}
        created = {p for p, row in rows.items() if row.get("kind") == "created"}
        snapshot_paths = set(reader.paths())
        on_disk = {p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()} if copy.is_dir() else set()
        # 1. the copy differs from the snapshot in exactly the recorded files
        for path in sorted(on_disk - snapshot_paths - created):
            add(path, None, "blocker", "unexpected-change", "The working copy contains a file that is neither in the snapshot nor a recorded new file.", "Remove the file.")
        for path in sorted(snapshot_paths - on_disk):
            add(path, None, "blocker", "unexpected-change", "A snapshot file is missing from the working copy (deleting files is not something AETHER does).", "Restore the file.")
        for path in sorted(created - on_disk):
            add(path, None, "blocker", "unexpected-change", "A recorded new file is missing from the working copy.", "Recreate or drop the file.")
        for path in sorted((snapshot_paths & on_disk) - set(rows)):
            if (copy / path).read_bytes() != reader.read_bytes(path):
                add(path, None, "blocker", "unexpected-change", "This file differs from the snapshot but is not a recorded change.", "Revert the file.")
        before_texts, after_texts, changed_total = {}, {}, 0
        for path, row in sorted(rows.items()):
            if path not in on_disk:
                continue
            try:
                after = (copy / path).read_text(encoding="utf-8")
                before = "" if path in created else reader.read_bytes(path).decode("utf-8")
            except (OSError, UnicodeDecodeError):
                add(path, None, "blocker", "syntax-error", "The changed file cannot be read back as UTF-8 text.", "Revert the file.")
                continue
            if _sha(after.encode("utf-8")) != row["after_sha256"]:
                add(path, None, "blocker", "unexpected-change", "The file differs from what the Developer recorded.", "Revert the file.")
                continue
            before_texts[path], after_texts[path] = before, after
            changed_total += modification.changed_lines(before, after)
            # 2. the change is allowed at all: a safe path, not a dependency/build/CI/credential file
            why = modification.path_problem(path, path in created)
            if why:
                add(path, None, "major", "forbidden-path", why, "Revert the file; a change to dependencies or build files is made by the owner by hand.")
            # 3. the file is valid for its type
            problem = modification.syntax_problem(path, after)
            if problem:
                add(path, None, "blocker", "syntax-error", problem, "Fix or revert the file.")
                continue
            if not modification.checkable(path):
                add(path, None, "minor", "unchecked-type", f"{path} is not a type AETHER can validate (only Python, JSON and TOML are parsed).", "Read the diff of this file yourself.")
            # 4. nothing unsafe was introduced
            if inspection_find_secret(after) and not inspection_find_secret(before):
                add(path, None, "blocker", "secret-added", "The change adds something that looks like a secret.", "Remove it; read secrets from the environment.")
            if path.endswith(".py"):
                hits_before = _hits(path, before) if before else Counter()
                hits_after = _hits(path, after)
                for rule in sorted(hits_after):
                    if hits_after[rule] > hits_before[rule]:
                        title = reviewcheck.RULES.get(rule, (rule,))[0]
                        add(path, None, "major", "new-finding", f"The review rule “{rule}” ({title}) now finds {hits_after[rule]} (was {hits_before[rule]}).", "Rewrite the new code without it.")
                for name in modification.stub_functions(before, after):
                    add(path, None, "major", "stub-implementation", f"{name} is new but its body does nothing (pass, ..., or NotImplementedError): a placeholder, not an implementation.",
                        "Implement it or remove it.")
                names = namecheck.find_undefined(after, path)
                if names.undecidable:
                    add(path, None, "minor", "names-not-checked", f"Undefined names could not be checked in this file: {names.undecidable}.", "Read the diff of this file yourself.")
                else:   # only names the change made undefined count: a name already undefined in the snapshot is not this change's fault
                    already = {(u.name, u.scope) for u in namecheck.find_undefined(before, path).undefined} if before else set()
                    for u in [u for u in names.undefined if (u.name, u.scope) not in already][:8]:
                        where = "the module" if u.scope == "<module>" else f"{u.scope}"
                        add(path, u.line, "major", "undefined-name", f"`{u.name}` is read in {where} but nothing defines it (it is not a parameter, a local, an import, a module name or a built-in), "
                                                                      "so this line raises NameError when it runs.", "Define it, pass it in as a parameter, or import it.")
                if not modification.is_test_path(path):
                    added = [l for l in set(after.splitlines()) - set(before.splitlines()) if re.search(r"\b(?:print|breakpoint|pdb\.set_trace)\s*\(", l)]
                    if added:
                        add(path, None, "minor", "debug-leftover", "The change adds a print or debugger call to non-test code.", "Remove it unless the output is intended.")
            # 5. a test must not be weakened to get a green result
            if modification.is_test_path(path) and path not in created:
                gone = modification.removed_test_lines(before, after)
                if gone:
                    add(path, None, "major", "test-weakened", f"The change removes or alters {len(gone)} existing line(s) of a test (for example: {gone[0][:80]!r}).",
                        "Restore the test and fix the code instead, unless the request is to change that behaviour.")
            if path not in {f["path"] for f in record.get("context_files", [])} and path not in created:
                add(path, None, "minor", "outside-plan", "This file was not among the files the plan showed the model.", "Check that the change belongs here.")
        # 6. the project's imports must not be worse than the snapshot's
        py_before = {p: t for p, t in modification.python_texts(reader)[0].items()}
        py_after = {**py_before, **{p: t for p, t in after_texts.items() if p.endswith(".py")}}
        for message in modification.new_import_problems(py_before, py_after)[:8]:
            add(message.split(":", 1)[0], None, "major", "broken-reference", message.split(":", 1)[1].strip(), "Fix the import or the name it refers to.")
        if changed_total > modification.MAX_CHANGED_LINES:
            add("", None, "major", "change-too-large", f"The change is {changed_total} lines; AETHER accepts at most {modification.MAX_CHANGED_LINES} at once.", "Split the work.")
        if rows and not any(modification.is_test_path(p) for p in rows) and any(modification.is_test_path(p) for p in snapshot_paths):
            expectation = modification.test_expectation(str(record.get("requirement") or ""), record.get("baseline_failing") or [])
            if expectation == "required":   # a new feature or a bug fix with no test: sent back to the Developer once (the review-guided correction acts on major findings)
                add("", None, "major", "no-test-added", "The project has tests, this request adds or fixes behaviour, and the change adds or updates no test, so nothing but the existing tests can show it works.",
                    "Add a test that fails without the change and passes with it, in the project's existing test style.")
            else:   # a refactor or a test diagnosis (the existing tests are the evidence) or a request that is neither: advisory only
                add("", None, "minor", "no-test-added", "The project has tests but the change adds or updates none, so nothing but the existing tests can show it works.", "Add a test for the new behaviour.")
        for path in sorted(row["path"] for row in record["changes"] if row["reverted"]):
            add(path, None, "minor", "reverted", "This change was reverted after review and is not part of the result.", "Fix it by hand if the change is still wanted.")
        # 7. edits left over from an earlier attempt that the tests do not need (the Tester's change-scope check, P4). Evidence, not proof: never reverted here
        scope = scope_evidence(record)
        if scope and scope["state"] == "unneeded":
            for path in scope["candidates"]:
                add(path, None, "major", UNNEEDED_RULE,
                    f"An earlier attempt changed this file and the test-driven correction left that edit in place. With {len(scope['candidates'])} such file(s) put back to the version "
                    f"before the run, in a separate comparison copy, all {scope['compared']} test(s) had the same outcome as with the edit, so the tests do not show that it is needed. "
                    "This is evidence, not proof: the tests may not cover what the edit changes.",
                    "Read this file's diff. If the edit is not wanted, reject the change and ask again; if it is wanted, add a test that shows what it does. AETHER has not reverted or removed it.")
        elif scope and scope["state"] == "inconclusive":
            add("", None, "minor", "scope-check-inconclusive", f"The check for edits left over from an earlier attempt could not be completed: {scope['reason']}",
                "Read the diff of " + ", ".join(scope["candidates"]) + " yourself: no test evidence shows whether these edits are needed.")
        return findings

    def _examine(self, pin, record: dict, reader, copy: Path) -> list[Finding]:
        findings: list[Finding] = []

        def add(path, line, severity, rule, message, recommendation):
            findings.append(Finding(path=path, line=line, severity=severity, rule=rule, message=message, recommendation=recommendation))

        try:
            check = SnapshotStore(self.store.root / "projects").verify(pin.project_id, pin.snapshot_id)
        except SnapshotError:
            check = {"ok": False, "problems": [{"path": "", "problem": "unreadable"}]}
        if not check["ok"]:
            add("", None, "blocker", "snapshot-modified", "The snapshot no longer matches its manifest, so the comparison cannot be trusted.", "Re-import the project.")
        changed = {row["path"]: row for row in record["changes"] if not row["reverted"]}
        reverted = {row["path"] for row in record["changes"] if row["reverted"]}
        # 1. nothing outside the recorded changes differs between the copy and the snapshot
        on_disk = {p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file()} if copy.is_dir() else set()
        snapshot_paths = set(reader.paths())
        for path in sorted(on_disk - snapshot_paths):
            add(path, None, "blocker", "unexpected-change", "The working copy contains a file that is not in the snapshot.", "Remove the file.")
        for path in sorted(snapshot_paths - on_disk):
            add(path, None, "blocker", "unexpected-change", "A snapshot file is missing from the working copy.", "Restore the file.")
        for path in sorted(snapshot_paths & on_disk):
            if path in changed:
                continue
            if (copy / path).read_bytes() != reader.read_bytes(path):
                add(path, None, "blocker", "unexpected-change", "This file differs from the snapshot but is not a recorded change.", "Revert the file.")
        # 2. each changed file: parses, edits are exactly the recorded ones, the targeted findings are gone, nothing new appeared
        for path, row in changed.items():
            before = reader.read_bytes(path).decode("utf-8")
            try:
                after = (copy / path).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                add(path, None, "blocker", "syntax-error", "The changed file cannot be read back as UTF-8 text.", "Revert the file.")
                continue
            if _sha(after.encode("utf-8")) != row["after_sha256"]:
                add(path, None, "blocker", "unexpected-change", "The file differs from what the Developer recorded.", "Revert the file.")
                continue
            try:
                hits_after = _hits(path, after)
            except SyntaxError as error:
                add(path, error.lineno, "blocker", "syntax-error", "The changed file does not parse.", "Revert the file.")
                continue
            hits_before = _hits(path, before)
            made = Counter(TARGET_RULE[e["rule"]] for e in row["edits"])
            for rule in sorted(set(hits_before) | set(hits_after)):
                if rule in made:
                    if hits_after[rule] != hits_before[rule] - made[rule]:
                        add(path, None, "major", "fix-ineffective", f"{made[rule]} “{rule}” fix(es) were recorded, but the review finds {hits_after[rule]} (was {hits_before[rule]}).",
                            "Revert the file.")
                elif hits_after[rule] > hits_before[rule]:
                    add(path, None, "major", "new-finding", f"The review rule “{rule}” now finds {hits_after[rule]} (was {hits_before[rule]}).", "Revert the file.")
            self._scope(path, row, before, after, add)
            if any(e["rule"] == "bare_except" for e in row["edits"]):
                add(path, None, "minor", "behaviour-change", "`except Exception:` no longer catches KeyboardInterrupt, SystemExit or GeneratorExit, which a bare `except:` did.",
                    "Confirm the handler was not relied on to catch those.")
        for path in sorted(reverted):
            add(path, None, "minor", "reverted", "This change was reverted after review and is not part of the result.", "Fix it by hand if the change is still wanted.")
        return findings

    @staticmethod
    def _scope(path, row, before: str, after: str, add) -> None:
        old, new = before.splitlines(), after.splitlines()
        allowed = {e["line"] for e in row["edits"]}
        expected_growth = 2 * sum(1 for e in row["edits"] if e["rule"] == "mutable_default")
        touched = set()
        for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if tag in ("replace", "delete"):
                touched.update(range(i1 + 1, i2 + 1))
        if not touched <= allowed or len(new) - len(old) != expected_growth:
            add(path, min(touched - allowed) if touched - allowed else None, "blocker", "unexpected-change",
                "Lines changed that no recorded edit explains (or the number of added lines is wrong).", "Revert the file.")
        stripped = {line.strip() for line in new}
        for edit in row["edits"]:
            if edit["after"] not in stripped:
                add(path, edit["line"], "major", "unexpected-change", "A recorded edit is not present in the file.", "Revert the file.")


# ------------------------------------------------------------------ the Tester

class EngineeringTester(Agent):
    name = "Tester"
    action = "Run the project's tests before and after the change"
    depends_on = ("Developer", "Reviewer")

    def __init__(self, store: RunStore | None = None, runner: SandboxRunner | None = None, limits: SandboxLimits | None = None):
        self.store = store or RunStore()
        self.runner = runner or engineering_test_runner()
        self.limits = limits or SandboxLimits()

    def preview(self, context: ProjectContext) -> str:
        usable, reason = self.runner.available()
        return "Run the project's own tests on the unchanged snapshot and on the copy." if usable else f"Tests will not be run: {reason}"

    def run(self, context: ProjectContext) -> AgentResult:
        pin = stored_pin(context)
        record = None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)
        if pin is None or record is None:
            return AgentResult(FAILED, "There is no working copy to test.")
        reader = baseline(self.store.root, pin, record)
        copy = engineering_dir(self.store.root, pin.project_id, context.run_id) / "copy"
        after_report, baseline_report, comparison = self._test(context, record, reader, copy)
        scope = self._scope_check(record, reader, copy, after_report, comparison) if comparison and not runcontrol.cancelled() else None
        if runcontrol.cancelled():   # Stop was pressed while the tests ran: the result is incomplete, so nothing of this run is kept as evidence or as a change
            folder = engineering_dir(self.store.root, pin.project_id, context.run_id)
            if folder.exists():
                shutil.rmtree(folder)
            record["changes"], record["diff"], record["review"], record["tests"] = [], "", None, None
            record.pop(SCOPE_KEY, None)
            record["outcome"] = {"state": "cancelled", "reason": "Cancelled by the user while the tests were running; the copy was discarded.", "at": _now()}
            save_record(self.store.root, record)
            return AgentResult(FAILED, "Cancelled by the user while the tests were running.", notes={"engineering": json.dumps({"source": "model", "cancelled": True})})
        record["tests"] = {"after": json.loads(after_report.to_json()), "baseline": None if baseline_report is None else json.loads(baseline_report.to_json()),
                           "comparison": comparison, "at": _now()}
        if scope is None:
            record.pop(SCOPE_KEY, None)
        else:
            record[SCOPE_KEY] = scope
        save_record(self.store.root, record)
        counts = after_report.counts()
        detail = f"{after_report.status}: {after_report.reason}"
        if after_report.tests:
            detail += f" ({counts['passed']} passed, {counts['failed'] + counts['error']} failed, {counts['skipped']} skipped, {counts['unexecuted']} not run)"
        raised = []
        if comparison and comparison.get("regressions"):
            raised.append({"kind": "issue", "summary": f"{len(comparison['regressions'])} test(s) pass on the snapshot and fail on the changed copy"[:280],
                           "payload": {"regressions": comparison["regressions"][:10]}})
        elif after_report.status not in ("passed", "no_tests"):
            raised.append({"kind": "issue", "summary": f"Tests {after_report.status}: {after_report.reason}"[:280], "payload": {"status": after_report.status}})
        notes = {TEST_KEY: after_report.to_json()}
        if scope is not None:
            notes[SCOPE_KEY] = scope["state"]
            detail += f" Change-scope check: {scope['state']} ({scope['reason']})"
        return AgentResult(DONE, detail, notes=notes, raised=raised)

    def _scope_check(self, record: dict, reader, copy: Path, after: TestReport, comparison: dict) -> dict | None:
        """P4: after a test-driven correction left the tests without a regression, are the source edits an earlier attempt made, and the correction did not touch, needed?
        All of them are put back to their pre-run version together in a separate comparison copy (a file map the runner writes into its own new temporary folder;
        the working copy is only read), the same allow-listed command runs once more, and the per-test outcomes are compared (never the output text).
        Identical outcomes are evidence for a blocking review finding, not proof that the edits are useless. Nothing is reverted, here or anywhere."""
        candidates = leftover_candidates(record)
        if not candidates or not after.executed or not comparison.get("baseline_executed") or comparison.get("regressions"):
            return None   # nothing left over, or the gate already blocks on the tests themselves
        live = [r for r in record["changes"] if not r["reverted"]]
        evidence = {"candidates": candidates, "files": {r["path"]: r["after_sha256"] for r in live}, "command": list(after.command or []), "compared": 0, "differences": [],
                    "at": _now(), "workspace": "a separate file map written by the test runner into its own temporary folder; the working copy was only read"}
        if modification.test_expectation(str(record.get("requirement") or ""), record.get("baseline_failing") or []) == "exempt:refactor":
            return {**evidence, "state": "skipped", "reason": "the request is a refactor, which is meant to leave every test outcome unchanged, so equal outcomes would show nothing"}
        files = {p.relative_to(copy).as_posix(): p.read_bytes() for p in sorted(copy.rglob("*")) if p.is_file()}
        before = _files_digest(files)
        variant = {**files, **{path: reader.read_bytes(path) for path in candidates}}   # a new dict: the bytes read from the copy are not written back anywhere
        command = tuple(after.command or ())
        texts = self._texts(variant)
        allowed, why = guard(self.bus, "run_tests", f"Run {' '.join(command)[:80]} on a comparison copy with {len(candidates)} earlier edit(s) restored", texts,
                             command=list(command), paths=sorted(texts))
        if not allowed:
            return {**evidence, "state": "inconclusive", "reason": f"Safety did not allow the comparison run: {why}"}
        try:
            result = self.runner.run(variant, command, self.limits)
        except (SandboxUnavailable, SandboxError) as error:
            return {**evidence, "state": "inconclusive", "reason": f"the comparison run could not be made: {error}"}
        if _files_digest({p.relative_to(copy).as_posix(): p.read_bytes() for p in sorted(copy.rglob("*")) if p.is_file()}) != before:
            return {**evidence, "state": "inconclusive", "reason": "the working copy changed while the comparison ran, so the comparison is not evidence"}
        restored = TesterAgent._interpret(result, command, [t.id for t in after.tests])
        final, other = normalized_outcomes(after), normalized_outcomes(restored)
        differences = sorted(i for i in set(final) | set(other) if final.get(i) != other.get(i))
        evidence.update(compared=len(final), restored_status=restored.status,
                        differences=[{"test": i, "with_edits": final.get(i, "not run"), "restored": other.get(i, "not run")} for i in differences[:10]])
        if restored.status not in ("passed", "failed", "timeout", "killed"):   # the runner returned, but no test result came back: no evidence either way
            return {**evidence, "state": "inconclusive", "reason": f"the comparison run gave no test result ({restored.status}: {restored.reason})"}
        if restored.status == after.status and not differences:
            return {**evidence, "state": "unneeded", "reason": f"with {', '.join(candidates)} restored, all {len(final)} test(s) had the same outcome"}
        return {**evidence, "state": "needed", "reason": (f"restoring them changed {len(differences)} test outcome(s)" if differences else
                                                           f"restoring them changed the run's result ({after.status} with the edits, {restored.status} without)")}

    def failures(self, context: ProjectContext) -> list[dict]:
        """The tests the change broke (or that failed with nothing to compare against), for the Manager to hand back to the Developer.
        Only a change the code model wrote is corrected this way; the recipes are exact and a failure there is a finding for the owner."""
        pin = stored_pin(context)
        record = None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)
        if record is None or record.get("source") != "model" or not record.get("tests"):
            return []
        comparison = record["tests"].get("comparison") or {}
        after = record["tests"].get("after") or {}
        if comparison and comparison.get("regressions"):
            added = set(comparison.get("new_failing") or [])   # tests the change added: they never passed, so "passed before" would be false feedback
            rows = [{"test": a["test"], "failure": a["failure"]} for a in comparison.get("analysis", [])] or [{"test": t, "failure": ""} for t in comparison["regressions"][:6]]
            return [{**r, "kind": NEW_FAILING} if r["test"] in added else r for r in rows]
        if after.get("status") == "failed" and not comparison.get("baseline_executed"):
            return [{"test": t["id"], "failure": str(t.get("message", ""))[-600:]} for t in after.get("tests", []) if t.get("outcome") in ("failed", "error")][:6]
        # A test that failed BEFORE the change and still fails, with nothing fixed: the change did not do what a request to fix it asked. It is handed back only when the
        # request is about that test (its name is in the request, or its file was one of the files shown to the model), so an old failure elsewhere is never "corrected".
        if comparison and comparison.get("baseline_executed") and comparison.get("preexisting") and not comparison.get("fixed"):
            shown = {f["path"] for f in record.get("context_files", [])}
            requirement = str(record.get("requirement", "")).lower()
            by_id = {t["id"]: t for t in after.get("tests", [])}
            rows = []
            for test_id in comparison["preexisting"]:
                parts = test_id.split(".")
                module_file = "/".join(parts[:-2]) + ".py" if len(parts) > 2 else ""
                if (parts[-1].lower() in requirement) or (module_file and module_file in shown):
                    rows.append({"test": test_id, "failure": str((by_id.get(test_id) or {}).get("message", ""))[-600:], "kind": STILL_FAILING})
            return rows[:6]
        return []

    def _texts(self, files: dict[str, bytes]) -> dict[str, str]:
        return {path: data.decode("utf-8", errors="replace") for path, data in files.items() if path.endswith(".py")}

    def _test(self, context, record, reader, copy: Path):
        base = dict(not_verified=list(NOT_VERIFIED) + ["Tests were compared before and after the change; a test that was not run is not evidence either way."])
        live = [r for r in record["changes"] if not r["reverted"]]
        if not live:
            return TestReport("blocked", "No file was changed, so there was nothing to test.", **base), None, None
        after_files = {p.relative_to(copy).as_posix(): p.read_bytes() for p in sorted(copy.rglob("*")) if p.is_file()}
        texts = self._texts(after_files)
        ids, frameworks, problems = discover_tests(texts)
        if not ids and not any(p.startswith("tests/") or p.rsplit("/", 1)[-1].startswith("test_") for p in texts):
            return TestReport("no_tests", "The project has no test files, so the change is not covered by any test.", **base), None, None
        planned = [TestCaseResult(i, "unexecuted") for i in ids]
        if problems:
            return TestReport("blocked", "; ".join(problems), tests=planned, **base), None, None
        if "pytest" in frameworks:
            return TestReport("blocked", "The tests need pytest, a dependency; installing dependencies needs the owner's approval.", framework="pytest", tests=planned, **base), None, None
        review = report_from_json(context.notes.get(REVIEW_KEY))
        if review is not None and any(f.severity == "blocker" for f in review.findings):
            return TestReport("blocked", "The review found blocking problems, so the tests were not run.", framework="unittest", tests=planned, **base), None, None
        command = choose_command(texts)
        allowed, why = guard(self.bus, "run_tests", f"Run {' '.join(command)[:100]} on a copy of the changed project", texts, command=list(command), paths=sorted(texts))
        if not allowed:
            return TestReport("blocked", f"Safety did not allow the tests to run: {why}", framework="unittest", command=list(command), tests=planned, **base), None, None
        usable, reason = self.runner.available()
        if not usable:
            return TestReport("unavailable", f"The tests were found but not run: {reason}", framework="unittest", command=list(command), tests=planned, **base), None, None
        try:
            baseline_result = self.runner.run({p: reader.read_bytes(p) for p in reader.paths()}, command, self.limits)
            after_result = self.runner.run(after_files, command, self.limits)
        except SandboxUnavailable as error:
            return TestReport("unavailable", f"The tests were found but not run: {error}", framework="unittest", command=list(command), tests=planned, **base), None, None
        except SandboxError as error:
            return TestReport("error", f"The sandbox refused the request: {error}", framework="unittest", command=list(command), tests=planned, **base), None, None
        baseline = TesterAgent._interpret(baseline_result, command, ids)
        after = TesterAgent._interpret(after_result, command, ids)
        snapshot_ids, _frameworks, _problems = discover_tests(self._texts({p: reader.read_bytes(p) for p in reader.paths()}))   # the tests the unchanged project has
        comparison = compare_runs(baseline, after, [r["path"] for r in live], existing_ids=snapshot_ids)
        if after.status == "failed":
            after.reason = (f"{after.reason} Compared with the unchanged project: {len(comparison['regressions'])} new failure(s), "
                            f"{len(comparison['preexisting'])} that already failed before the change.")
        elif after.status == "passed" and baseline.status == "failed":
            after.reason += f" Before the change {len(comparison['fixed'])} test(s) failed."
        return after, baseline, comparison


def compare_runs(baseline: TestReport, after: TestReport, changed_paths: list[str], existing_ids: list[str] | None = None) -> dict:
    """Which tests the change broke, fixed, or left failing, from two real runs. A comparison needs both runs to have executed tests."""
    old = {t.id: t.outcome for t in baseline.tests if t.outcome != "unexecuted"}
    new = {t.id: t for t in after.tests if t.outcome != "unexecuted"}
    bad = ("failed", "error")
    regressions = sorted(i for i, t in new.items() if t.outcome in bad and old.get(i) in (None, "passed", "skipped"))   # blocks promotion, unchanged
    # The tests the unchanged project has (discovered in the snapshot), run or not: a test that existed but did not execute is not "new". The baseline report itself
    # cannot say this, because it lists the CHANGED project's test ids (unexecuted where the snapshot lacks them). Without the list, only executed tests count as existing.
    existed = set(existing_ids) if existing_ids is not None else set(old)
    new_failing = sorted(i for i in regressions if i not in existed)   # the subset that did not exist before the change (added by it); for accurate feedback only
    preexisting = sorted(i for i, t in new.items() if t.outcome in bad and old.get(i) in bad)
    fixed = sorted(i for i, t in new.items() if t.outcome == "passed" and old.get(i) in bad)
    analysis = []
    for test_id in regressions[:20]:
        message = new[test_id].message
        suspects = [p for p in changed_paths if p[:-3].replace("/", ".").split(".")[-1] in message or p in message]
        analysis.append({"test": test_id, "failure": message[-600:], "changed_files_named_in_failure": suspects or []})
    return {"baseline_status": baseline.status, "after_status": after.status, "regressions": regressions, "new_failing": new_failing, "fixed": fixed, "preexisting": preexisting,
            "analysis": analysis, "baseline_executed": baseline.executed, "after_executed": after.executed}


def leftover_candidates(record: dict) -> list[str]:
    """The Python source files an earlier attempt of the code model changed and a test-driven correction then left alone. Empty unless such a correction happened.
    Files the change created and test files are never candidates (a new file has no pre-run version; a test is evidence, not the change under question)."""
    if record.get("source") != "model":
        return []
    corrected = {c["path"] for c in record.get("corrections", []) if c.get("action") == TEST_CORRECTION_ACTION}
    if not corrected:
        return []
    return sorted(r["path"] for r in record["changes"] if not r["reverted"] and r.get("kind") != "created" and r["path"].endswith(".py")
                  and not modification.is_test_path(r["path"]) and r["path"] not in corrected)


def normalized_outcomes(report: TestReport) -> dict[str, str]:
    """Per-test outcome of a run, without messages, timings or output: what two runs are compared on."""
    return {t.id: t.outcome for t in report.tests if t.outcome != "unexecuted"}


def _files_digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode("utf-8") + b"\0" + files[path] + b"\0")
    return digest.hexdigest()


def scope_evidence(record: dict) -> dict | None:
    """The recorded change-scope check, if it still describes the change: every live file must be exactly as it was when the check ran."""
    scope = record.get(SCOPE_KEY)
    if not scope:
        return None
    live = {r["path"]: r["after_sha256"] for r in record["changes"] if not r["reverted"]}
    return scope if scope.get("files") == live else None


# ------------------------------------------------------------------ the report and the promotion gate

def _test_state(record: dict) -> dict:
    tests = record.get("tests")
    if not tests:
        return {"state": "not_run", "status": "not_run", "reason": "The Tester has not run.", "executed": False, "isolation": None}
    after = tests["after"]
    executed = bool(after.get("executed"))
    sandbox = after.get("sandbox") or {}
    isolation = None
    if executed:
        isolation = "container" if (sandbox.get("engine") or "") in ("docker", "podman") else "restricted local process (not container isolation)"
    state = {"passed": "passed", "failed": "failed"}.get(after["status"]) if executed else None
    if state is None:
        state = "inconclusive" if executed else "not_run"
    return {"state": state, "status": after["status"], "reason": after["reason"], "executed": executed, "isolation": isolation,
            "comparison": tests.get("comparison"), "counts": after.get("counts")}


def build_report(record: dict) -> dict:
    """The completion report, from the record alone. Four separate facts: implementation, tests, review, promotion. Nothing here is a claim the
    record does not back; anything not run says it was not run."""
    live = [r for r in record["changes"] if not r["reverted"]]
    edits = sum(len(r["edits"]) for r in live)
    outcome = record.get("outcome") or {}
    stopped = outcome.get("state") if outcome.get("state") in ("refused", "cancelled") else ""
    refused = bool(stopped)
    implementation = {"state": "complete" if live else ("reverted" if record["changes"] else (stopped or "no_changes")), "files_changed": len(live), "edits": edits,
                      "reverted_files": [r["path"] for r in record["changes"] if r["reverted"]], "skipped": len(record.get("skipped", []))}
    review = record.get("review")
    blocking = [f for f in (review or {}).get("findings", []) if f["severity"] in ("blocker", "major")]
    review_state = {"state": "not_run", "verdict": None, "findings": 0, "blocking": 0} if review is None else {
        "state": "passed" if not blocking else "changes_requested", "verdict": review["verdict"], "findings": len(review["findings"]), "blocking": len(blocking)}
    tests = _test_state(record)
    gate = promotion_gate(record)
    unresolved = []
    if implementation["state"] != "complete":
        unresolved.append("No change is ready: " + {"no_changes": "the recipes found nothing to change.", "reverted": "every change was reverted after review.",
                                                     "refused": outcome.get("reason", "the change could not be made safely."),
                                                     "cancelled": outcome.get("reason", "the run was cancelled.")}.get(implementation["state"], ""))
    if blocking:
        unresolved.append(f"{len(blocking)} blocking review finding(s) remain.")
    if tests["state"] == "failed":
        cmp = tests.get("comparison") or {}
        unresolved.append(f"Tests failed: {len(cmp.get('regressions', []))} new failure(s), {len(cmp.get('preexisting', []))} already failing before the change.")
    elif tests["state"] in ("not_run", "inconclusive"):
        unresolved.append(f"The tests did not give a result ({tests['status']}): {tests['reason']}")
    for item in record.get("skipped", [])[:5]:
        unresolved.append(f"Left alone: {item.get('path', '')}:{item.get('line', '')} {item.get('reason', '')}".strip())
    statements = []
    who = f", proposed by the code model {record['model']}" if record.get("source") == "model" and record.get("model") else ""
    statements.append(f"Implementation: {implementation['state'].replace('_', ' ')}"
                      + (f" ({edits} edit(s) in {len(live)} file(s){who}, on a working copy)." if live else
                         (f": {outcome.get('reason', '')}" if refused else ".")))
    if record.get("source") == "model" and live:
        statements.append("Authorship: the edits were written by a language model. AETHER checked paths, syntax, imports and scope, and the review and tests are the evidence; "
                          "neither proves the change does what you asked.")
    statements.append("Tests: " + (f"{tests['state']} ({tests['reason']})" if tests["executed"] else f"NOT RUN ({tests['reason']})"))
    statements.append("Review: " + ("not run." if review is None else f"{review_state['state'].replace('_', ' ')} ({review_state['findings']} finding(s), {review_state['blocking']} blocking)."))
    promotion = record.get("promotion", {"state": "not_requested"})
    statements.append("Promotion: " + {"not_requested": "not requested; the project workspace is unchanged.", "approved": "approved and applied to the project workspace.",
                                        "rejected": "rejected; the project workspace is unchanged.", "rolled_back": "was applied and then rolled back."}.get(promotion["state"], promotion["state"]))
    return {"implementation": implementation, "tests": tests, "review": review_state, "promotion": {**promotion, "allowed": gate["allowed"],
            "needs_acknowledgement": gate["needs_acknowledgement"], "blocked_reason": gate["reason"]}, "unresolved": unresolved, "statements": statements}


def promotion_gate(record: dict) -> dict:
    """Whether the changes may be promoted, decided from the evidence in the record and nowhere else."""
    live = [r for r in record["changes"] if not r["reverted"]]
    state = record.get("promotion", {}).get("state", "not_requested")
    def result(allowed, reason="", ack=False):
        return {"allowed": allowed, "reason": reason, "needs_acknowledgement": ack}
    if state == "approved":
        return result(False, "These changes were already promoted.")
    if not live:
        return result(False, "There is no change to promote.")
    review = record.get("review")
    if review is None:
        return result(False, "The change has not been reviewed.")
    if any(f["severity"] in ("blocker", "major") for f in review["findings"]):
        return result(False, "The review has blocking findings.")
    scope = scope_evidence(record)
    if scope and scope["state"] == "unneeded":   # also from the evidence itself, so a review that did not run again cannot let it through
        return result(False, "Edits left over from an earlier attempt are not shown to be needed by the tests: " + ", ".join(scope["candidates"]) + ".")
    tests = _test_state(record)
    if tests["state"] == "failed":
        comparison = tests.get("comparison") or {}
        if comparison.get("regressions") or not comparison.get("baseline_executed"):
            return result(False, "The tests fail on the changed copy" + (" where they passed before." if comparison.get("regressions") else " and the unchanged project could not be compared."))
        return result(True, "", True)   # tests already failed before the change and no new failure appeared: allowed only with an explicit acknowledgement
    if tests["state"] != "passed":
        return result(True, "", True)   # no test evidence: allowed only with an explicit acknowledgement
    return result(True)


# ------------------------------------------------------------------ promotion, rejection and rollback

def _verify_copy(root: Path, record: dict) -> None:
    copy = engineering_dir(root, record["project_id"], record["run_id"]) / "copy"
    for row in record["changes"]:
        if row["reverted"]:
            continue
        try:
            actual = _sha((copy / row["path"]).read_bytes())
        except OSError:
            actual = ""
        if actual != row["after_sha256"]:
            raise EngineeringError("working_copy_changed", "The working copy no longer matches what was reviewed, so it will not be promoted.", 409)


def _seed_workspace(root: Path, record: dict) -> Path:
    workspace = workspace_dir(root, record["project_id"])
    if workspace.is_dir():
        return workspace
    store = SnapshotStore(Path(root) / "projects")
    reader = store.reader(record["project_id"], record["snapshot_id"])
    temporary = workspace.with_name(WORKSPACE_DIR + ".tmp")
    if temporary.exists():
        shutil.rmtree(temporary)
    temporary.mkdir(parents=True)
    base = temporary.resolve()
    for path in reader.paths():
        target = (temporary / path).resolve()
        if not target.is_relative_to(base):
            raise EngineeringError("unsafe_path", "A snapshot path would leave the workspace.", 422)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(reader.read_bytes(path))
    os.replace(temporary, workspace)
    return workspace


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def promote(root: Path, project_id: str, run_id: str, *, acknowledge_unverified: bool = False, note: str = "") -> dict:
    """Apply the reviewed changes to the project's workspace, keeping a backup of every file it replaces. Refuses unless the evidence allows it
    and, when there is no passing test evidence, the user explicitly acknowledged that. Never touches the snapshot or the imported folder."""
    with fileio.exclusive_lock(_lock_path(root, project_id)):
        record = load_record(root, project_id, run_id)
        if record is None:
            raise EngineeringError("no_engineering", "This run has no engineering record.", 404)
        gate = promotion_gate(record)
        if not gate["allowed"]:
            raise EngineeringError("promotion_not_allowed", gate["reason"], 409)
        if gate["needs_acknowledgement"] and not acknowledge_unverified:
            raise EngineeringError("acknowledgement_required", "There is no passing test result for this change. Promote only if you accept that it is unverified.", 409)
        _verify_copy(root, record)
        try:
            check = SnapshotStore(Path(root) / "projects").verify(project_id, record["snapshot_id"])
        except SnapshotError as error:
            raise EngineeringError("snapshot_unavailable", "The snapshot cannot be verified.", 422) from error
        if not check["ok"]:
            raise EngineeringError("snapshot_damaged", "The snapshot no longer matches its manifest.", 422)
        workspace = _seed_workspace(root, record)
        folder = engineering_dir(root, project_id, run_id)
        copy, backup = folder / "copy", folder / "backup"
        live = [r for r in record["changes"] if not r["reverted"]]
        base = workspace.resolve()
        for row in live:
            target = (workspace / row["path"]).resolve()
            if not target.is_relative_to(base):
                raise EngineeringError("unsafe_path", "A changed path would leave the workspace.", 422)
            current = target.read_bytes() if target.is_file() else b""
            if _sha(current) != row["before_sha256"]:
                raise EngineeringError("promotion_conflict", f"{row['path']} in the project workspace is no longer the version this change was made from, so it was not promoted.", 409,
                                       {"path": row["path"]})
        if backup.exists():
            shutil.rmtree(backup)
        written = []
        try:
            for row in live:
                target = workspace / row["path"]
                existed = target.is_file()
                if existed:
                    _write_atomic(backup / row["path"], target.read_bytes())
                written.append((row, existed))
                _write_atomic(target, (copy / row["path"]).read_bytes())
        except OSError as error:
            for row, existed in written:   # put back what was already replaced: a failed promotion leaves the workspace as it was
                try:
                    if existed:
                        _write_atomic(workspace / row["path"], (backup / row["path"]).read_bytes())
                    else:
                        (workspace / row["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
            raise EngineeringError("promotion_failed", "The workspace could not be updated; it was restored.", 503) from error
        record["promotion"] = {"state": "approved", "at": _now(), "note": " ".join(note.split())[:300], "acknowledged_unverified": bool(acknowledge_unverified),
                               "files": [r["path"] for r in live], "recoverable": True}
        save_record(root, record)
        return record


def reject(root: Path, project_id: str, run_id: str, note: str = "") -> dict:
    with fileio.exclusive_lock(_lock_path(root, project_id)):
        record = load_record(root, project_id, run_id)
        if record is None:
            raise EngineeringError("no_engineering", "This run has no engineering record.", 404)
        if record["promotion"]["state"] == "approved":
            raise EngineeringError("already_promoted", "These changes were already promoted; roll them back instead.", 409)
        record["promotion"] = {"state": "rejected", "at": _now(), "note": " ".join(note.split())[:300], "files": [], "recoverable": False}
        save_record(root, record)
        return record


def rollback(root: Path, project_id: str, run_id: str, note: str = "") -> dict:
    """Restore the files a promotion replaced. Refuses if any of them was changed again since (nothing newer is overwritten)."""
    with fileio.exclusive_lock(_lock_path(root, project_id)):
        record = load_record(root, project_id, run_id)
        if record is None:
            raise EngineeringError("no_engineering", "This run has no engineering record.", 404)
        if record["promotion"]["state"] != "approved":
            raise EngineeringError("not_promoted", "These changes are not promoted, so there is nothing to roll back.", 409)
        workspace = workspace_dir(root, project_id)
        backup = engineering_dir(root, project_id, run_id) / "backup"
        live = [r for r in record["changes"] if not r["reverted"]]
        for row in live:
            try:
                current = _sha((workspace / row["path"]).read_bytes())
            except OSError:
                current = ""
            if current != row["after_sha256"]:
                raise EngineeringError("rollback_conflict", f"{row['path']} was changed again after the promotion, so it was not rolled back.", 409, {"path": row["path"]})
            if row.get("kind") != "created" and not (backup / row["path"]).is_file():
                raise EngineeringError("backup_missing", "The backup needed to roll back is missing.", 409)
        for row in live:
            if row.get("kind") == "created":   # the promotion created this file: rolling back removes it (it was checked above to be unchanged)
                (workspace / row["path"]).unlink(missing_ok=True)
            else:
                _write_atomic(workspace / row["path"], (backup / row["path"]).read_bytes())
        record["promotion"] = {**record["promotion"], "state": "rolled_back", "rolled_back_at": _now(), "rollback_note": " ".join(note.split())[:300], "recoverable": False}
        save_record(root, record)
        return record


# ------------------------------------------------------------------ the agents of an engineering run

def engineering_agents(store: RunStore, runner: SandboxRunner | None = None, provider=None) -> list[Agent]:
    from aether.agents import PlannerAgent
    from aether.planner import RuleBasedPlanner
    from aether.safety import SafetyAgent
    return [PlannerAgent(RuleBasedPlanner()), EngineeringDeveloper(store, provider=provider, runner=runner), EngineeringReviewer(store), EngineeringTester(store, runner=runner), SafetyAgent(store),
            DebuggerAgent(store)]   # a service: the Manager calls it only when the tests of a change the code model wrote fail
