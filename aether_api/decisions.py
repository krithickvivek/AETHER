"""Approve or reject the plan at Checkpoint A over the API (Task 014.6).

No decision logic is written here. The core records decisions (ManagerAgent.approve / resume) and the Streamlit path
already wraps them in the run lock, a reload and a re-check (aether_ui.workflow.decide_plan). This module adds what an API
needs on top: the HTTP-shaped refusals, the background job for the Developer, and the hand-off of the run lock to it.

  reject   synchronous. decide_plan(approved=False): lock, reload, re-check, record the rejection, cancel the run.
  approve  1. lock-free pre-checks (a job already holds the run? state? does a template fit?), 2. the run lock (5 s),
           3. RELOAD and re-check under the lock, 4. submit the job with the lock HANDED to it (no gap in which another
           window could decide), 5. the job records the approval, runs the Developer (ManagerAgent.resume) and releases the
           lock in a `finally`. If the registry refuses the job (too many jobs, shutting down, the run is busy), nothing was
           recorded and the lock is released. If the job fails, the lock is released and the run is still resumable.
A run whose approval was recorded but whose Developer never finished (a crash, a shutdown) is `approval_pending_resume`:
approving it again only RESUMES; a second approval is never recorded.
"""

import threading
from datetime import datetime, timedelta
from typing import Optional

from aether import runcontrol
from aether.architect import architecture_from_context
from aether.context import AWAITING_APPROVAL, RunStore
from aether.developer import STRATEGY_REQUESTED_KEY, preview
from aether.engineering import is_engineering_run
from aether.manager import ManagerAgent
from aether.planner import RuleBasedPlanner
from aether.projects import ProjectNotFound, ProjectStore, ProjectUnreadable, project_id_of
from aether.runlock import RunLockBusy, RunLockUnavailable, RunLease, acquire_run_lock
from aether.schema import SchemaError
from aether_api import API_PREFIX, repository as repo, schemas
from aether_api.jobs import (
    GenerationProgress, JobFailure, JobOutcome, JobRegistry, JobSnapshot, NotRunning, ProgressStep, ProjectBusy, RunBusy,
)
from aether_api.observed_store import ObservedRunStore
from aether_api.planning import progress_of, request_hash
from aether.capabilities import CLARIFICATION, OUT_OF_SCOPE_KIND, block_for
from aether_api.presenters import (
    InvalidOverride, agent_state_views, display_path, run_view, scrub, synthesize_result,
)
from aether_ui import workflow
from aether.demonstration import DEMO_KEY
from aether.orchestration import agents_for_run, verification_setting

STALE_AFTER = timedelta(minutes=15)
RECORD_WAIT_SECONDS = 5.0   # how long the request waits for the job to record the approval before it answers
STORAGE_MESSAGE = "The data could not be read from disk."


class NotWaitingForApproval(Exception):
    """The run cannot be decided: it is not at Checkpoint A, or it was already decided. Nothing was written."""

    def __init__(self, status: str, decision: Optional[str]):
        super().__init__("This run is not waiting for approval.")
        self.details = {"status": status, "decision": decision}


class NoTemplateFits(Exception):
    def __init__(self, reason: str):
        super().__init__("No template clearly fits this requirement, so it cannot be approved as it is.")
        self.details = {"reason": reason}


class NoExecutableRoute(Exception):
    """The request was understood as something other than building a new project (debug, review, explain, change existing code, ...)
    and AETHER has no route to do it, so approving it as a build task would produce something that was not asked for."""

    def __init__(self, limitation: str, next_steps: Optional[list] = None, out_of_scope: bool = False):
        super().__init__("This is not a software-engineering request, so it cannot be approved." if out_of_scope
                         else "AETHER cannot carry out this kind of task yet, so it cannot be approved.")
        self.details = {"reason": limitation, "next_steps": list(next_steps or [])}


class NeedsClarification(Exception):
    """AETHER could not tell what this request asks for, so approving it would be a guess. The user is asked instead."""

    def __init__(self, reason: str, next_steps: Optional[list] = None, out_of_scope: bool = False):
        super().__init__("AETHER could not tell what you want done, so this cannot be approved. Say more and start a new plan.")
        self.details = {"reason": reason, "next_steps": list(next_steps or [])}


class InvalidStrategy(Exception):
    """strategy "generated" was requested for a run that has no architecture to generate from."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.details = None


class DemonstrationUnavailable(Exception):
    """A demonstration was requested where it cannot show the loop. Nothing was recorded."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.details = None


class OverrideNotAcknowledged(Exception):
    def __init__(self):
        super().__init__("A template override must be acknowledged (acknowledged: true).")
        self.details = None


# ------------------------------------------------------------------ reading a run with its job state

def decision_of(context) -> Optional[str]:
    """'approved' or 'rejected' if Checkpoint A has a decision, else None."""
    decisions = [a.decision for a in context.approvals if a.checkpoint == "A"]
    return decisions[-1] if decisions else None


def is_stale(context, job: Optional[JobSnapshot], now: Optional[datetime] = None) -> bool:
    """Still `running`, no job working on it, and nothing recorded for 15 minutes (a planning job that died with the server)."""
    if context.status != "running" or job is not None:
        return False
    last = context.events[-1].time if context.events else context.created_at
    try:
        return (now or datetime.now()) - datetime.fromisoformat(last) > STALE_AFTER
    except ValueError:
        return False


def with_job_state(view: schemas.RunView, context, job: Optional[JobSnapshot]) -> schemas.RunView:
    """Add what the API knows beyond the saved run: the job working on it, an approval waiting to be resumed, staleness."""
    pending = context.status == AWAITING_APPROVAL and decision_of(context) == "approved"
    view.active_job = None if job is None else schemas.JobSummary(
        job_id=job.job_id, kind=job.kind, state=job.state, status_url=f"{API_PREFIX}/jobs/{job.job_id}")
    view.approval_pending_resume = pending
    view.stale = is_stale(context, job)
    view.agent_states = agent_state_views(context, live=job is not None)   # a delegation is "working" only while a job really is
    if job is not None:
        reason = "The Developer is generating the project files." if job.kind == "approve" \
            else "The plan is still being created."
        view.actions = schemas.Actions(can_approve=False, can_reject=False, can_override=False, disabled_reason=reason)
    elif pending:  # approving again only resumes; rejecting an approved plan is refused
        view.actions = schemas.Actions(can_approve=True, can_reject=False, can_override=False, disabled_reason=None)
    if pending and len(view.progress) == 4:
        view.progress[2] = schemas.ProgressStepView(title="Approval", status="done", detail="Approved")
        view.progress[3] = schemas.ProgressStepView(title="Generated files", status="current" if job else "pending", detail="")
    return view


def load_run_view(repository: repo.RunRepository, jobs: JobRegistry, run_id: str, context=None) -> schemas.RunView:
    """One stored run as the API shows it (the same view GET /runs/{id} returns), with its job state."""
    context = context or repository.load_run(run_id)  # 404 / 422 / 503 happen here
    snapshot = repository.snapshot_for_run(run_id)
    folder = repository.runs_folder()
    workspace_display = display_path(folder.root / context.run_id / "workspace") if folder.valid else None
    view = run_view(source="run", result=synthesize_result(context, snapshot), context=context, context_state="ok",
                    folder_valid=folder.valid, snapshot=snapshot,
                    workspace_exists=repository.workspace_exists(context.run_id), workspace_display=workspace_display)
    return with_job_state(view, context, jobs.active_job_for_run(context.run_id))


# ------------------------------------------------------------------ checks shared by approve and reject

def _check_waiting(context) -> None:
    decision = decision_of(context)
    if decision == "rejected" or context.status != AWAITING_APPROVAL or context.brief is None or context.plan is None:
        raise NotWaitingForApproval(context.status, decision)


def will_generate(context, strategy: Optional[str]) -> bool:
    """Will approving this run use the language model? Yes if the user asked for generation, or asked for nothing in
    particular and no tested template fits but the run has an architecture. (An explicit "template" never does.)"""
    if architecture_from_context(context) is None or strategy == "template":
        return False
    if strategy == "generated":
        return True
    return preview(context).template is None


def _check_demonstration(context, demonstration: Optional[str], strategy: Optional[str]) -> None:
    """The correction-loop demonstration needs the Reviewer (verification on) and a template project (the Developer can only
    restore template files). Refused up front, with the reason, rather than producing a run that cannot show the loop."""
    if demonstration is None:
        return
    if verification_setting_safe() == "off":
        raise DemonstrationUnavailable("The demonstration needs the Reviewer. Turn verification on in Settings first.")
    if architecture_from_context(context) is not None or strategy == "generated":
        raise DemonstrationUnavailable("The demonstration works on template projects only; the Developer does not correct model-written files.")


def verification_setting_safe() -> str:
    try:
        return verification_setting()
    except ValueError:
        return "off"


def _check_approvable(context, override: Optional[str], acknowledged: bool, strategy: Optional[str] = None) -> None:
    """The template guard the Streamlit page applies by disabling its buttons: only a template that clearly fits, or an
    explicit, acknowledged choice of one of the candidates, may be built. A run with an architecture may instead be
    generated, which needs no template."""
    if strategy == "generated" and architecture_from_context(context) is None:
        raise InvalidStrategy("This run has no architecture, so its files cannot be generated. "
                              "Create the run with build method 'generated', or build a template.")
    block = block_for(context)   # every new run was assessed by the Manager: unclear or unsupported requests are never executed
    if block is not None:
        raise (NeedsClarification if block.kind == CLARIFICATION else NoExecutableRoute)(block.message, block.next_steps, block.kind == OUT_OF_SCOPE_KIND)
    if is_engineering_run(context):   # the Developer edits a copy of the project's snapshot: no template, no generation, nothing to override
        if override is not None:
            raise InvalidOverride("A template cannot be chosen for a change to an existing project.")
        return
    if override is None and will_generate(context, strategy):
        return
    if override is not None and not acknowledged:
        raise OverrideNotAcknowledged()
    plan_preview = preview(context)
    choice = plan_preview.choice
    if override is not None:
        if choice.template is not None or override not in {t.key for t in choice.candidates}:
            raise InvalidOverride("That template cannot be chosen for this run.")
    elif plan_preview.template is None:
        raise NoTemplateFits(scrub(choice.reason) or "No template clearly fits this requirement.")


def _active_job_check(jobs: JobRegistry, run_id: str) -> None:
    active = jobs.active_job_for_run(run_id)
    if active is not None:
        raise RunBusy(active.job_id)


_PROJECT_SLOT = threading.Lock()   # a leaf mutex: held only while checking the project's slot and submitting the job


def _check_project_slot(jobs: JobRegistry, store: RunStore, context) -> None:
    """One executing (modifying) task per project: refuse while another task of the same project has an approve job running.
    Planning and conversation never take the slot. A run with no project, or whose project cannot be read, is not limited."""
    project_id = project_id_of(context)
    if project_id is None:
        return
    try:
        project = ProjectStore(store).load(project_id)
    except (ProjectNotFound, ProjectUnreadable):
        return
    for other in project.task_ids:
        if other == context.run_id:
            continue
        active = jobs.active_job_for_run(other)
        if active is not None and active.kind == "approve":
            raise ProjectBusy(other)


def _load_fresh(store: RunStore, run_id: str):
    try:
        return store.load(run_id)
    except FileNotFoundError as error:
        raise repo.RunNotFound() from error
    except SchemaError as error:
        raise repo.RunUnreadable() from error
    except OSError as error:
        raise repo.StorageUnavailable() from error


def _store(repository: repo.RunRepository) -> RunStore:
    folder = repository.runs_folder()
    if not folder.valid:
        raise repo.RunsFolderInvalid()
    return RunStore(folder.root)


# ------------------------------------------------------------------ reject

def reject_run(jobs: JobRegistry, repository: repo.RunRepository, run_id: str, note: str) -> schemas.RunView:
    """Record the rejection and cancel the run, synchronously: nothing long runs, so there is no job."""
    store = _store(repository)
    context = repository.load_run(run_id)
    _active_job_check(jobs, run_id)
    _check_waiting(context)
    try:
        decided = workflow.decide_plan(context, approved=False, store=store, note=note)  # lock, reload, re-check, decide
    except workflow.RunLockBusy as error:
        raise RunBusy(None) from error
    except workflow.RunStateChanged as changed:
        raise NotWaitingForApproval(changed.context.status, decision_of(changed.context)) from changed
    except workflow.RunUnreadable as error:
        raise repo.RunUnreadable() from error
    except RunLockUnavailable as error:
        raise repo.StorageUnavailable() from error
    return load_run_view(repository, jobs, run_id, decided)


def cancel_run(jobs: JobRegistry, repository: repo.RunRepository, run_id: str) -> schemas.CancelAccepted:
    """Ask the operation running on this run to stop. Nothing is applied, tested or promoted after the stop, and a model call in flight is cut off at the connection.
    It answers at once: the run itself turns `cancelled` when the worker reaches the stop. Refused (409 not_running) when nothing is running."""
    repository.load_run(run_id)   # 404 for an unknown run
    if jobs.active_job_for_run(run_id) is None:
        raise NotRunning("This run has no operation in progress.")
    runcontrol.request_cancel(run_id)
    return schemas.CancelAccepted(run_id=run_id, effect=(
        "The stop was requested. A model call in progress is cut off (the connection to the local model is closed, so it stops generating) and its unfinished answer is discarded; a test run in progress is ended and its result discarded. "
        "No further agent starts, nothing more is applied, tested or promoted, and the working copy of an unfinished change is removed. "
        "Work that already finished is kept. If the run was already finishing it may still complete."))


# ------------------------------------------------------------------ approve

class ApproveJob:
    """The background half of an approval: record it (unless it is already recorded), run the Developer, release the lock."""

    def __init__(self, root, context, lease: RunLease, note: str, override: Optional[str], resume_only: bool,
                 strategy: Optional[str] = None, provider=None, demonstration: Optional[str] = None):
        self.provider = provider
        self.demonstration = demonstration
        self.root, self.context, self.lease = root, context, lease
        self.note, self.override, self.resume_only, self.strategy = note, override, resume_only, strategy
        self._last_progress = None
        self.recorded = threading.Event()   # set once the approval is durable (or has failed): the request may answer
        self.record_failed = False
        self._job_context = None

    def _saved(self, context) -> None:
        stage, steps, count, last = progress_of(context)
        self._last_progress = (stage, steps, count, last)
        self._job_context.set_progress(stage, steps, count, last)

    def _generating(self, event: dict) -> None:
        """Per-file progress from the generating Developer: the job's structured progress and the strip's last step."""
        self._job_context.set_generation(GenerationProgress(
            stage=str(event.get("stage", "file")), path=event.get("path"), number=event.get("number"),
            total=event.get("total"), detail=str(event.get("detail", ""))[:200]))
        if self._last_progress is not None:
            stage, steps, count, last = self._last_progress
            steps = list(steps)
            steps[3] = ProgressStep("Generated files", "current", str(event.get("detail", ""))[:200])
            self._job_context.set_progress(stage, steps, count, last)

    def work(self, ctx) -> JobOutcome:
        self._job_context = ctx
        try:
            store = ObservedRunStore(self.root, observer=self._saved)
            manager = ManagerAgent(planner=RuleBasedPlanner(), log=lambda message: None)
            if not self.resume_only:
                if self.strategy:
                    self.context.notes[STRATEGY_REQUESTED_KEY] = self.strategy   # saved by approve(), with the decision
                if self.demonstration:
                    self.context.notes[DEMO_KEY] = self.demonstration   # the run is labelled as a demonstration from its approval on
                try:
                    manager.approve(self.context, "A", True, self.note, store, choice=self.override or "")
                except OSError as error:
                    self.record_failed = True  # nothing durable: the run is exactly as it was
                    raise JobFailure("storage_unavailable", STORAGE_MESSAGE) from error
            self.recorded.set()
            manager.resume(self.context, agents_for_run(store, self.context, provider=self.provider, progress=self._generating), store)
            return JobOutcome(run_status=self.context.status, ok=True, files_count=len(self.context.files))
        finally:
            self.recorded.set()
            self.lease.release()  # the request's own handle was handed off, so this is the only release that matters


def approve_run(jobs: JobRegistry, repository: repo.RunRepository, run_id: str, body: schemas.ApproveRequest,
                idempotency_key: Optional[str] = None, provider=None) -> tuple[schemas.RunView, JobSnapshot, bool]:
    """Returns (the run as it now is, the job, replayed). Raises the API's refusals; nothing is recorded on any of them."""
    store = _store(repository)
    key = None if idempotency_key is None else f"POST approve:{idempotency_key}"
    digest = request_hash(run_id, f"{body.note}|{body.override}|{body.acknowledged}|{body.strategy}|{body.demonstration}")

    def replay() -> Optional[JobSnapshot]:
        return None if key is None else jobs.find_replay("approve", run_id, key, digest)

    original = replay()
    if original is not None:
        return load_run_view(repository, jobs, run_id), original, True

    context = repository.load_run(run_id)  # lock-free pre-checks: cheap early refusals
    _active_job_check(jobs, run_id)
    _check_waiting(context)
    if decision_of(context) is None:
        _check_approvable(context, body.override, body.acknowledged, body.strategy)
        _check_demonstration(context, body.demonstration, body.strategy)

    try:
        lease = acquire_run_lock(store, run_id, owner="request")
    except RunLockBusy as error:
        raise RunBusy(None) from error
    except RunLockUnavailable as error:
        raise repo.StorageUnavailable() from error
    job: Optional[ApproveJob] = None
    slot_held = False
    try:
        original = replay()  # a simultaneous request with the same key may have won the lock first
        if original is not None:
            return load_run_view(repository, jobs, run_id), original, True
        context = _load_fresh(store, run_id)  # RELOAD under the lock and decide on the fresh state
        _check_waiting(context)
        slot_held = _PROJECT_SLOT.acquire(timeout=5)
        if not slot_held:
            raise RunBusy(None)
        _check_project_slot(jobs, store, context)
        resume_only = decision_of(context) == "approved"
        if not resume_only:
            _check_approvable(context, body.override, body.acknowledged, body.strategy)
            _check_demonstration(context, body.demonstration, body.strategy)
        strategy = context.notes.get(STRATEGY_REQUESTED_KEY) if resume_only else body.strategy
        job = ApproveJob(store.root, context, lease.hand_off("job"), body.note, body.override, resume_only, strategy, provider,
                      None if resume_only else body.demonstration)
        admission = jobs.submit("approve", job.work, run_id=run_id, idempotency_key=key, request_hash=digest,
                                uses_ollama=will_generate(context, strategy))
    except BaseException:
        if job is not None:
            job.lease.release()  # the job never started: give the lock back
        raise
    finally:
        if slot_held:
            _PROJECT_SLOT.release()
        lease.release()  # a no-op once handed off; the job releases its own handle

    job.recorded.wait(RECORD_WAIT_SECONDS)
    if job.record_failed:
        raise repo.StorageUnavailable()
    snapshot = jobs.get(admission.job.job_id) or admission.job
    return load_run_view(repository, jobs, run_id), snapshot, False
