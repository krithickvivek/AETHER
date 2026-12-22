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
from aether.projects import Assignment, ProjectStore, project_id_of
from aether.intent_model import configured_provider, understand_with_opinion
from aether.changes import select_recipes
from aether.engineering import EngineeringDeveloper
from aether.snapshot_context import pin_for_project
from aether.understanding import EXISTING_CODE_INTENTS, OUT_OF_SCOPE, UNCLEAR, ProjectDigest, TaskAnalysis
from aether_api.jobs import (RUNNING, Admission, JobContext, JobOutcome, JobRegistry, JobSnapshot, LastEvent, ProgressStep,
                             ProjectChoiceRequired, ClarificationNeeded, OutOfScope)
from aether_api.observed_store import ObservedRunStore
from aether_ui import history
from aether_ui.workflow import start_project

RUN_ID_WAIT_SECONDS = 2.0   # how long the request waits for the first save before answering with run_id null
_POLL_SECONDS = 0.05


class GenerationUnavailable(Exception):
    """Generation was requested but the code model is not configured correctly (an unregistered or out-of-range
    AETHER_CODE_* setting). Nothing was started. The message is a fixed, safe text."""

    details = None


def request_hash(requirement: str, planner: str, build_method: str = "template", project_id: Optional[str] = None,
                 new_project: bool = False) -> str:
    """What makes two POST /runs bodies 'the same' for an Idempotency-Key."""
    body = {"requirement": requirement, "planner": planner}
    if build_method != "template":
        body["build_method"] = build_method   # absent for "template", so existing hashes are unchanged
    if project_id is not None:
        body["project_id"] = project_id       # likewise absent when no project was named
    if new_project:
        body["new_project"] = True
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


DIGEST_TASKS = 5   # how many of a project's most recent requests describe it when a new request is matched against it


def build_digests(root: Path) -> list[ProjectDigest]:
    """What each readable project is about, from its own name and its recent requests (read-only; a damaged run is skipped)."""
    from aether.context import RunStore   # local: keeps the module's import graph unchanged
    store = ProjectStore(root)
    runs = RunStore(root)
    digests = []
    for project in store.list_projects():
        texts = [project.description] if project.description else []
        if project.import_info.get("keywords"):   # an imported folder is described by what its snapshot summary found (languages, frameworks, folders)
            texts.append(" ".join(str(k) for k in project.import_info["keywords"][:40]))
        features: list[str] = []
        for run_id in project.task_ids[-DIGEST_TASKS:]:
            try:
                context = runs.load(run_id)
            except (OSError, ValueError):
                continue
            texts.append(context.requirement)
            if context.brief is not None:
                features.extend(context.brief.features)
        digests.append(ProjectDigest(project.project_id, project.name, texts, sorted(set(features)), project.updated_at))
    return digests


class PlanningJob:
    """One POST /runs: the store that observes the run, the job's work function, and what it needs to know."""

    def __init__(self, root: Path, requirement: str, planner: str, provider=None, assignment: Optional[Assignment] = None,
                 analysis: Optional[TaskAnalysis] = None, snapshot=None, code_provider=None):
        self.requirement, self.planner, self.provider = requirement, planner, provider
        self.code_provider = code_provider   # the code model for changes to an imported project (tests substitute it); None: the configured local model
        self.snapshot = snapshot   # the SnapshotPin of the project's own current snapshot (existing-code requests only), or None
        self.assignment = assignment
        self.analysis = analysis
        self._projects = ProjectStore(root)
        self._context: Optional[JobContext] = None  # set by the worker before the first save can happen
        self.store = ObservedRunStore(root, on_new_run=self._run_started, observer=self._run_saved,
                                      before_first_save=self._join_project)

    def _join_project(self, context: ProjectContext) -> None:
        """Just before the new run's first save: record it as a task of its project (creating the project if it is new), then
        put the association on the run. If the project cannot be written the run is still created, ungrouped."""
        if self.assignment is None:
            return
        self._projects.commit(self.assignment, context.run_id)   # raises on a storage problem: the run then stays ungrouped
        self._projects.stamp(context, self.assignment)

    def _run_started(self, run_id: str) -> None:
        self._context.set_run_id(run_id)

    def _run_saved(self, context: ProjectContext) -> None:
        stage, steps, count, last = progress_of(context)
        self._context.set_progress(stage, steps, count, last)

    def _model_route(self) -> bool:
        """True when the code model may propose this change to the imported project: the same capability check the Manager makes, from the stored analysis."""
        if self.snapshot is None or self.analysis is None:
            return False
        from aether.capabilities import assess, environment_from_config
        capability = assess(self.analysis, self.requirement, environment_from_config(has_ingested_project=True, snapshot_id=self.snapshot.snapshot_id))
        return capability.executable and capability.route == "modify"

    def work(self, ctx: JobContext) -> JobOutcome:
        self._context = ctx
        extra = [] if self.provider is None else [architect_agent(self.provider, self.store)]   # designs the project before Checkpoint A
        developer = None
        if self.snapshot is not None and (select_recipes(self.requirement) or self._model_route()):   # a change to an imported project's snapshot: the Developer edits a copy of it
            developer, extra = EngineeringDeveloper(self.store, provider=self.code_provider), []
        result, context = start_project(self.requirement, planner=build_planner(self.planner), store=self.store, developer=developer,
                                        extra_agents=extra, analysis=self.analysis, snapshot=self.snapshot)   # the Manager receives the project-aware analysis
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
                   provider=None, project_id: Optional[str] = None,
                   new_project: bool = False, understanding_provider=None) -> tuple[JobSnapshot, bool, Optional[Assignment]]:
    """Admit and start a planning job, then wait briefly for its run id. Returns (the job's snapshot, replayed, the project
    assignment or None). The task joins `project_id` if given (ProjectNotFound / ProjectUnreadable otherwise), else a new
    project is created automatically; nothing is written for either until the run's first save, so a refused request leaves no project.
    Raises the registry's AdmissionError subclasses unchanged (the HTTP layer maps them). With build_method "generated"
    an Architect designs the project too, using the local code model (`provider` is for tests; by default the configured
    one). Whether that model is reachable is not checked here: the Architect falls back to the rule-based design and
    says why, so a run is created either way."""
    if build_method == "generated" and provider is None:
        try:
            provider = OllamaProvider(role=CODE)   # only reads configuration; nothing is contacted
        except ValueError as error:   # UnknownModel is a ValueError: an unregistered or out-of-range AETHER_CODE_* setting
            raise GenerationUnavailable("The code model is not configured correctly. Check the AETHER_CODE_* settings.") from error
    store = ProjectStore(root)
    key = None if idempotency_key is None else f"POST /runs:{idempotency_key}"
    digest = request_hash(requirement, planner, build_method, project_id, new_project)
    if key is not None:   # a replay must not plan a second project
        replay = jobs.find_replay("plan", None, key, digest)
        if replay is not None:
            return replay, True, None
    # Understand the request first: what it asks for, and which project it belongs to. A named project is honoured as given;
    # otherwise the request is matched against the existing projects (automatic follow-up detection), and when it clearly refers
    # to existing work but several projects fit, nothing is started and the caller is asked which one.
    digests = build_digests(root) if not new_project else []
    if project_id is not None:   # a named project is in context: the request is read as work inside it ("add X" changes it), not as a new thing to build
        digests = [d for d in digests if d.project_id == project_id]
    understanding = understand_with_opinion(requirement, digests, context_project_id=project_id, force_new=new_project,
                                            provider=understanding_provider or configured_provider())
    analysis = understanding.analysis
    if project_id is None and not new_project:
        match = understanding.match
        if match.decision == "ask":
            raise ProjectChoiceRequired(match.candidates, "Which project does this belong to?")
        if match.decision == "continue":
            project_id = match.project_id
    elif project_id is not None:
        analysis.follow_up.decision, analysis.follow_up.project_id = "continue", project_id
        analysis.follow_up.evidence = ["the request named this project"]
    if analysis.intent == OUT_OF_SCOPE:   # not software engineering: say so, and start nothing
        raise OutOfScope(analysis.evidence)
    if analysis.intent == UNCLEAR or analysis.source == "model":   # not understood (or only a model's guess): ask, start nothing
        raise ClarificationNeeded([q.question for q in analysis.open_questions] or ["What would you like AETHER to do?"], analysis.evidence)
    assignment = store.plan_assignment(requirement, project_id)
    pin = None
    if analysis.intent in EXISTING_CODE_INTENTS and not assignment.is_new:   # work on existing code is grounded in the project's own accepted snapshot
        pin = pin_for_project(root, assignment.project)   # None when the project was not imported: the run then behaves exactly as before
    job = PlanningJob(root, requirement, planner, provider if build_method == "generated" else None, assignment, analysis, pin, code_provider=provider)
    admission: Admission = jobs.submit(
        "plan", job.work, uses_ollama=planner == "ollama" or build_method == "generated",
        idempotency_key=key, request_hash=digest)
    if admission.replayed:
        return admission.job, True, None  # the original job: its own run id, if it has one yet
    return await_run_id(jobs, admission.job.job_id, job.store), False, assignment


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
