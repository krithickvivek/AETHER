"""Start a planning job (POST /runs): the existing Manager and Planner, run on a background job, with the run id observed.

No agent logic lives here. The job's work is `start_project(requirement, planner, store)` from the core (the same function
the Streamlit app calls), run against an ObservedRunStore so that the run id is known the moment the Manager first saves
the run, which is before the planner is called. After a plan exists it is also saved to the run history, exactly as the
Streamlit app does; a history problem is reported as a warning on the job and never fails it.
"""

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Optional

from aether.config import build_planner
from aether.context import ProjectContext
from aether_api.jobs import RUNNING, Admission, JobContext, JobOutcome, JobRegistry, JobSnapshot, LastEvent, ProgressStep
from aether_api.observed_store import ObservedRunStore
from aether_ui import history
from aether_ui.workflow import start_project

RUN_ID_WAIT_SECONDS = 2.0   # how long the request waits for the first save before answering with run_id null
_POLL_SECONDS = 0.05


def request_hash(requirement: str, planner: str) -> str:
    """What makes two POST /runs bodies 'the same' for an Idempotency-Key."""
    return hashlib.sha256(json.dumps({"requirement": requirement, "planner": planner}, sort_keys=True)
                          .encode("utf-8")).hexdigest()


def progress_of(context: ProjectContext) -> tuple[str, list[ProgressStep], int, Optional[LastEvent]]:
    """(stage, the four-step strip, event count, last event) for a run that may still be in flight. The existing
    progress_steps() marks 'Plan failed' for any brief without a plan, so it is only right for a finished run."""
    status, brief, plan = context.status, context.brief, context.plan
    finished = status in ("completed", "failed", "cancelled")
    decisions = [a.decision for a in context.approvals if a.checkpoint == "A"]
    approved, rejected = "approved" in decisions, "rejected" in decisions
    if brief is None:
        stage = "finished" if finished else "understanding"
    elif plan is None:
        stage = "finished" if finished else "planning"
    elif finished:
        stage = "finished"
    else:
        stage = "generating" if approved else "awaiting_approval" if status == "awaiting_approval" else "generating"

    requirement = ProgressStep("Requirement", "done" if brief else "failed" if finished else "current",
                               f"{len(brief.features)} feature{'s' if len(brief.features) != 1 else ''}" if brief else "")
    if plan is not None:
        plan_step = ProgressStep("Plan", "done", f"{len(plan.steps)} steps")
    elif brief is None:
        plan_step = ProgressStep("Plan", "pending")
    else:
        plan_step = ProgressStep("Plan", "failed" if finished else "current")
    if approved:
        approval = ProgressStep("Approval", "done", "Approved")
    elif rejected:
        approval = ProgressStep("Approval", "failed", "Rejected")
    else:
        approval = ProgressStep("Approval", "current" if stage == "awaiting_approval" else "pending",
                                "Waiting for you" if stage == "awaiting_approval" else "")
    if approved and finished:
        files = ProgressStep("Generated files", "done" if status == "completed" and context.files else "failed",
                             f"{len(context.files)} files" if context.files else "")
    elif approved:
        files = ProgressStep("Generated files", "current")
    else:
        files = ProgressStep("Generated files", "pending")
    steps = [requirement, plan_step, approval, files]
    last = context.events[-1] if context.events else None
    return stage, steps, len(context.events), None if last is None else LastEvent(last.agent, last.action, last.status)


class PlanningJob:
    """One POST /runs: the store that observes the run, the job's work function, and what it needs to know."""

    def __init__(self, root: Path, requirement: str, planner: str):
        self.requirement, self.planner = requirement, planner
        self._context: Optional[JobContext] = None  # set by the worker before the first save can happen
        self.store = ObservedRunStore(root, on_new_run=self._run_started, observer=self._run_saved)

    def _run_started(self, run_id: str) -> None:
        self._context.set_run_id(run_id)

    def _run_saved(self, context: ProjectContext) -> None:
        stage, steps, count, last = progress_of(context)
        self._context.set_progress(stage, steps, count, last)

    def work(self, ctx: JobContext) -> JobOutcome:
        self._context = ctx
        result, context = start_project(self.requirement, planner=build_planner(self.planner), store=self.store)
        warnings = []
        if result.ok:
            try:
                history.save_run(result)  # its own lock; the run lock is not involved (planning holds none)
            except OSError:  # HistoryError and every other file problem: the plan itself is safely saved
                warnings.append("history_not_saved")
        return JobOutcome(run_status=context.status, ok=result.ok, ai_generated=result.ai_generated,
                          fallback_reason=result.fallback_reason, warnings=tuple(warnings))


def start_planning(jobs: JobRegistry, root: Path, requirement: str, planner: str,
                   idempotency_key: Optional[str] = None) -> tuple[JobSnapshot, bool]:
    """Admit and start a planning job, then wait briefly for its run id. Returns (the job's snapshot, replayed).
    Raises the registry's AdmissionError subclasses unchanged (the HTTP layer maps them)."""
    job = PlanningJob(root, requirement, planner)
    admission: Admission = jobs.submit(
        "plan", job.work, uses_ollama=planner == "ollama",
        idempotency_key=None if idempotency_key is None else f"POST /runs:{idempotency_key}",
        request_hash=request_hash(requirement, planner))
    if admission.replayed:
        return admission.job, True  # the original job: its own run id, if it has one yet
    return await_run_id(jobs, admission.job.job_id, job.store), False


def await_run_id(jobs: JobRegistry, job_id: str, store: ObservedRunStore,
                 timeout: Optional[float] = None) -> JobSnapshot:
    """Wait until the job's run has been saved (its run id is then on the job), the job has ended, or the time is up."""
    deadline = time.monotonic() + (RUN_ID_WAIT_SECONDS if timeout is None else timeout)
    while True:
        remaining = deadline - time.monotonic()
        run_id = store.wait_for_run_id(max(0.0, min(_POLL_SECONDS, remaining)))
        snapshot = jobs.get(job_id)
        if run_id is not None or snapshot is None or snapshot.state != RUNNING or remaining <= 0:
            return snapshot
