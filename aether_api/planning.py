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
from aether.llm import OllamaProvider
from aether.model_registry import CODE
from aether.orchestration import architect_agent
from aether_api.jobs import RUNNING, Admission, JobContext, JobOutcome, JobRegistry, JobSnapshot, LastEvent, ProgressStep
from aether_api.observed_store import ObservedRunStore
from aether_ui import history
from aether_ui.workflow import start_project

RUN_ID_WAIT_SECONDS = 2.0   # how long the request waits for the first save before answering with run_id null
_POLL_SECONDS = 0.05


class GenerationUnavailable(Exception):
    """Generation was requested but the code model is not configured correctly (an unregistered or out-of-range
    AETHER_CODE_* setting). Nothing was started. The message is a fixed, safe text."""

    details = None


def request_hash(requirement: str, planner: str, build_method: str = "template") -> str:
    """What makes two POST /runs bodies 'the same' for an Idempotency-Key."""
    body = {"requirement": requirement, "planner": planner}
    if build_method != "template":
        body["build_method"] = build_method   # absent for "template", so existing hashes are unchanged
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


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

    def __init__(self, root: Path, requirement: str, planner: str, provider=None):
        self.requirement, self.planner, self.provider = requirement, planner, provider
        self._context: Optional[JobContext] = None  # set by the worker before the first save can happen
        self.store = ObservedRunStore(root, on_new_run=self._run_started, observer=self._run_saved)

    def _run_started(self, run_id: str) -> None:
        self._context.set_run_id(run_id)

    def _run_saved(self, context: ProjectContext) -> None:
        stage, steps, count, last = progress_of(context)
        self._context.set_progress(stage, steps, count, last)

    def work(self, ctx: JobContext) -> JobOutcome:
        self._context = ctx
        extra = [] if self.provider is None else [architect_agent(self.provider)]   # designs the project before Checkpoint A
        result, context = start_project(self.requirement, planner=build_planner(self.planner), store=self.store,
                                        extra_agents=extra)
        warnings = []
        if result.ok:
            try:
                history.save_run(result)  # its own lock; the run lock is not involved (planning holds none)
            except OSError:  # HistoryError and every other file problem: the plan itself is safely saved
                warnings.append("history_not_saved")
        return JobOutcome(run_status=context.status, ok=result.ok, ai_generated=result.ai_generated,
                          fallback_reason=result.fallback_reason, warnings=tuple(warnings))


def start_planning(jobs: JobRegistry, root: Path, requirement: str, planner: str,
                   idempotency_key: Optional[str] = None, build_method: str = "template",
                   provider=None) -> tuple[JobSnapshot, bool]:
    """Admit and start a planning job, then wait briefly for its run id. Returns (the job's snapshot, replayed).
    Raises the registry's AdmissionError subclasses unchanged (the HTTP layer maps them). With build_method "generated"
    an Architect designs the project too, using the local code model (`provider` is for tests; by default the configured
    one). Whether that model is reachable is not checked here: the Architect falls back to the rule-based design and
    says why, so a run is created either way."""
    if build_method == "generated" and provider is None:
        try:
            provider = OllamaProvider(role=CODE)   # only reads configuration; nothing is contacted
        except ValueError as error:   # UnknownModel is a ValueError: an unregistered or out-of-range AETHER_CODE_* setting
            raise GenerationUnavailable("The code model is not configured correctly. Check the AETHER_CODE_* settings.") from error
    job = PlanningJob(root, requirement, planner, provider if build_method == "generated" else None)
    admission: Admission = jobs.submit(
        "plan", job.work, uses_ollama=planner == "ollama" or build_method == "generated",
        idempotency_key=None if idempotency_key is None else f"POST /runs:{idempotency_key}",
        request_hash=request_hash(requirement, planner, build_method))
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
