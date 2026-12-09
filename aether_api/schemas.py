"""The API contract: every request and response shape, as Pydantic models.

These are NOT the saved formats. context.json and history.json are written only by the AETHER core
(RunStore, aether_ui.history); the API never saves these models. They are explicit and flat enough for
TypeScript generation from /api/v1/openapi.json. Timestamps are the core's naive local ISO-8601 strings
(for example "2026-11-25T14:03:09"), passed through unchanged.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HistoryFileState = Literal["ok", "missing", "damaged", "unreadable"]   # missing = no file yet (a healthy, empty history)
ContextState = Literal["ok", "missing", "unreadable"]
Tone = Literal["ok", "warn", "fail", "neutral"]
RunSource = Literal["run", "snapshot"]


# ------------------------------------------------------------------ errors

class ErrorBody(BaseModel):
    code: str
    message: str
    details: list | dict | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


# ------------------------------------------------------------------ health and config

class HealthResponse(BaseModel):
    status: Literal["ok"]
    api_version: str
    schema_version: int
    read_only: bool           # the opposite of writes_enabled (kept for existing clients)
    writes_enabled: bool      # false when the server was started with --read-only
    instance_id: str          # random per server process: a changed value means every earlier job id is gone


class PlannerOption(BaseModel):
    key: str
    label: str


class ExampleRequirement(BaseModel):
    label: str
    text: str


class Limits(BaseModel):
    requirement_max_chars: int
    history_max_entries: int


class Locations(BaseModel):
    runs: str | None                 # a short ~/... form; null when the runs folder is not usable
    history: str
    runs_folder_valid: bool


class ConfigWarning(BaseModel):
    code: str
    message: str


class ModelInfo(BaseModel):
    """A model registered for a role (aether/model_registry.py), and whether it is on this computer."""

    role: Literal["planner", "code"]
    tag: str
    status: Literal["baseline", "candidate", "approved"]
    is_default: bool                 # the model used for the role unless AETHER_<ROLE>_MODEL selects another
    in_use: bool                     # the model the server is configured to use for the role now
    num_ctx: int
    max_output_tokens: int
    min_free_ram_gb: float
    download_gb: float
    license_name: str
    license_note: str
    installed: bool | None           # null: Ollama could not be reached, so it is not known


class ModelsResponse(BaseModel):
    ollama_reachable: bool
    free_ram_gb: float | None        # null when the system's memory could not be read
    models: list[ModelInfo]
    code_ready: bool                 # the code model in use is downloaded and enough memory is free
    code_message: str
    config_error: str | None


class ConfigResponse(BaseModel):
    planners: list[PlannerOption]
    default_planner: str
    model: str
    limits: Limits
    examples: list[ExampleRequirement]
    locations: Locations
    warnings: list[ConfigWarning]
    writes_enabled: bool


class OllamaStatusResponse(BaseModel):
    ready: bool
    message: str
    model: str


# ------------------------------------------------------------------ shared building blocks

class FeatureRef(BaseModel):
    key: str
    label: str


class Brief(BaseModel):
    requirement: str
    features: list[FeatureRef]


class PlanStepView(BaseModel):
    number: int                      # 1-based position in the plan
    phase: str
    description: str
    origin: str | None               # "core", a feature key, or null (see aether_ui.workflow.step_origin)


class PhaseView(BaseModel):
    name: str
    step_numbers: list[int]


class PlanView(BaseModel):
    planner_name: str
    ai_generated: bool
    steps: list[PlanStepView]
    phases: list[PhaseView]


class ProgressStepView(BaseModel):
    title: str
    status: str                      # done | current | failed | pending
    detail: str


class EventView(BaseModel):
    time: str
    agent: str
    action: str
    status: str
    detail: str
    duration_ms: float | None


class ApprovalView(BaseModel):
    checkpoint: str
    decision: str
    time: str
    note: str
    choice: str


class StageView(BaseModel):
    agent: str
    title: str
    status: str
    detail: str


class FileInfo(BaseModel):
    path: str
    size: int
    sha256: str
    author: str
    covers: list[int]
    language: str | None


class WorkspaceInfo(BaseModel):
    display_path: str                # ~/AETHER-projects/<run id>/workspace (never an absolute path)
    exists: bool


class ArchitectureFile(BaseModel):
    path: str
    purpose: str


class ArchitectureEntity(BaseModel):
    name: str
    fields: list[str]


class ArchitectureEndpoint(BaseModel):
    method: str
    path: str
    summary: str


class ArchitectureDecision(BaseModel):
    topic: str
    choice: str
    reason: str


class ArchitectureView(BaseModel):
    """The Architect's validated design, shown before the user approves anything."""

    app_type: str
    summary: str
    language: str
    stack: list[str]
    modules: list[str]
    entities: list[ArchitectureEntity]
    endpoints: list[ArchitectureEndpoint]
    files: list[ArchitectureFile]
    dependencies: list[str]          # package names only; AETHER never installs them
    decisions: list[ArchitectureDecision]
    source: str                      # "rule-based" or the model that designed it
    fallback_reason: str | None      # why the model's design was replaced by the rule-based skeleton


class RejectedAttempt(BaseModel):
    path: str
    reason: str


class ValidationView(BaseModel):
    """What was checked when files were generated. 'passed' means every file passed static checks (syntax, forbidden
    calls, imports that resolve across files); generated code is NOT executed."""

    status: Literal["passed", "failed"]
    model: str
    model_calls: int | None
    files_checked: int | None
    consistency: str | None
    rejected_attempts: list[RejectedAttempt]
    problems: list[str]
    tokens_per_second: float | None


class GenerationView(BaseModel):
    strategy: str | None             # template | generated | "template (fallback after failed generation)"
    requested: str | None            # what the user chose when approving
    fell_back_to_template: bool
    validation: ValidationView | None


class ReviewFinding(BaseModel):
    path: str                        # "" for a finding about the whole project
    line: int | None
    severity: Literal["blocker", "major", "minor"]
    rule: str
    message: str
    recommendation: str


class ReviewView(BaseModel):
    """The Reviewer's static review. It never ran the project and never changed a file."""

    verdict: Literal["ok", "changes_requested"]
    files_reviewed: int
    blockers: int
    majors: int
    minors: int
    findings: list[ReviewFinding]
    not_checked: list[str]
    source: str


class TestCaseView(BaseModel):
    id: str
    outcome: Literal["passed", "failed", "skipped", "error", "unexecuted"]
    message: str


class TestReportView(BaseModel):
    """What the Tester did. `executed` is true only when the tests really ran inside the isolated sandbox."""

    status: Literal["passed", "failed", "error", "timeout", "killed", "unavailable", "blocked", "no_tests"]
    reason: str
    executed: bool
    framework: str
    command: list[str]
    passed: int
    failed: int
    skipped: int
    errors: int
    unexecuted: int
    exit_code: int | None
    duration_s: float | None
    tests: list[TestCaseView]
    stdout_tail: str
    stderr_tail: str
    sandbox: str | None              # engine and image, when anything ran
    not_verified: list[str]


class Actions(BaseModel):
    """What the user could do at Checkpoint A. Eligibility only: the decision endpoint arrives in Phase 3."""

    can_approve: bool
    can_reject: bool
    can_override: bool
    disabled_reason: str | None      # why approval is unavailable, whenever can_approve is false


class MessageView(BaseModel):
    """One message between agents (or between an agent and the human), as the Manager recorded it."""

    id: int
    sender: str
    recipient: str
    kind: Literal["delegation", "response", "decision", "approval_request", "approval", "revision_request", "revision_result", "notice", "issue", "clarification_request", "escalation",
                  "info_request", "info_response", "review_request", "correction_request", "correction_result", "safety_check", "safety_decision", "safety_finding"]
    task_id: str
    time: str
    summary: str
    payload: dict[str, Any]          # the input for a request, the result for a response
    status: str                      # sent, waiting, done, failed, declined, approved, rejected, skipped, open
    event: int | None                # index into the run's events this message corresponds to
    parent: int | None = None        # id of the message this one answers or follows from
    refs: dict[str, list[int]] = {}  # message ids and event indexes the recipient may read (references, never content)
    direct: bool = False             # sent from one agent to another, not through the Manager (derived from sender and recipient)


class TaskView(BaseModel):
    task_id: str
    owner: str
    title: str
    status: Literal["pending", "done", "failed"]
    kind: str


class AgentRunState(BaseModel):
    """What one agent is doing in this run, from its events and the Manager's task records."""

    name: str
    state: Literal["idle", "queued", "working", "waiting", "completed", "failed", "skipped", "unavailable"]
    detail: str
    in_run: bool                     # part of this run (planned by the Manager, or it has events)
    last_action: str
    depends_on: list[str] = []       # agents this one waited for in this run
    task: str = ""                   # the delegated task it is working on now, if any


class HandoffView(BaseModel):
    """One declared dependency between two agents in this run and what really happened to it."""

    source: str
    target: str
    status: Literal["handed_off", "waiting", "blocked"]
    task_id: str
    message_id: int | None


class AgentActivity(BaseModel):
    """The newest thing an agent did in any saved run."""

    run_id: str
    action: str
    status: str
    detail: str
    time: str


class AgentInfo(BaseModel):
    name: str
    domain: str
    maturity: Literal["implemented", "planned"]
    role: str
    responsibilities: list[str]
    inputs: list[str]
    outputs: list[str]
    depends_on: list[str]
    enabled_by: str
    availability: Literal["available", "disabled", "unavailable", "planned"]
    availability_reason: str
    latest_activity: AgentActivity | None = None     # from the newest saved run in which this agent acted
    in_selected_run: AgentRunState | None = None     # its state in the run chosen with ?run= (null without one)


class SandboxInfo(BaseModel):
    engine: str
    image: str | None
    usable: bool
    reason: str


class AgentsResponse(BaseModel):
    """The agent directory, with where the Reviewer's and Tester's latest real results can be found."""

    agents: list[AgentInfo]
    selected_run: str | None = None
    verification: str
    generation: str
    sandbox: SandboxInfo
    latest_review: ReviewView | None
    latest_review_run: str | None
    latest_tests: TestReportView | None
    latest_tests_run: str | None


# ------------------------------------------------------------------ run view

JobKind = Literal["plan", "approve"]
JobState = Literal["queued", "running", "succeeded", "failed", "interrupted"]   # "queued" is reserved, never produced


class JobSummary(BaseModel):
    """A job in one line: enough for a client to poll it."""

    job_id: str
    kind: JobKind
    state: JobState
    status_url: str


class RunView(BaseModel):
    """One run: from its stored context (source "run") or from a history snapshot (source "snapshot")."""

    source: RunSource
    run_id: str | None
    entry_id: str | None             # the history entry, for snapshots
    context_state: ContextState      # whether the stored run could be loaded
    status: str | None               # the run's status; null when no stored run is available
    requirement: str
    started_at: str
    duration_ms: float | None        # only known from a history snapshot
    ok: bool                         # a plan exists
    error: str | None                # planning failed (for example an empty requirement)
    error_details: str | None
    developer_error: str | None      # the Developer's failure detail, if it failed
    brief: Brief | None
    plan: PlanView | None
    ai_generated: bool
    fallback_reason: str | None      # why the local AI planner was replaced by the rule-based one
    project_type: str | None
    template_title: str | None
    progress: list[ProgressStepView]
    events: list[EventView] | None   # null when no stored run is available
    approvals: list[ApprovalView]
    notes: dict[str, str]
    files: list[FileInfo]
    workspace: WorkspaceInfo | None
    actions: Actions
    warnings: list[str]              # things the loader noticed but tolerated, e.g. unknown fields
    stages: list[StageView] | None   # a snapshot's stages, shown when there is no stored run
    manager_log: list[str] | None    # only from a history snapshot
    # Derived while a run is being worked on (Task 014.6); the defaults keep every other use of this model unchanged.
    active_job: JobSummary | None = None      # the job planning this run or generating its files, if one is running
    approval_pending_resume: bool = False     # approved and recorded, but the Developer has not finished (resume = approve again)
    stale: bool = False                       # still "running" with no job and no activity for 15 minutes
    architecture: ArchitectureView | None = None   # the Architect's design, when the run was created with generation
    generation: GenerationView | None = None       # how the files were produced and what was validated
    review: ReviewView | None = None               # the Reviewer's findings, when the run was reviewed
    tests: TestReportView | None = None            # the Tester's report, when tests were planned or run
    messages: list[MessageView] = []               # the agents' recorded communication, in order
    tasks: list[TaskView] = []                     # delegations and whether each was answered
    agent_states: list[AgentRunState] = []         # per-agent state in this run (empty when no stored run)
    handoffs: list[HandoffView] = []               # dependencies between the run's agents and whether each hand-off happened
    documentation: str | None = None               # the Documentation agent's engineering report (Markdown)
    revisions: int = 0                             # review-driven revision cycles used


# ------------------------------------------------------------------ history

class HistoryEntry(BaseModel):
    entry_id: str
    run_id: str | None
    requirement: str
    started_at: str
    planner_name: str
    ai_generated: bool
    fallback_reason: str | None
    step_count: int
    features: list[FeatureRef]
    context_state: ContextState
    run_status: str | None
    file_count: int | None


class HistoryResponse(BaseModel):
    file_state: HistoryFileState
    entries: list[HistoryEntry]
    problems: list[str]              # entries that were skipped (damaged, or saved by a newer AETHER)
    max_entries: int


# ------------------------------------------------------------------ checkpoint preview

class Badge(BaseModel):
    label: str
    tone: Tone


class TemplateInfo(BaseModel):
    key: str
    title: str
    kind: str
    description: str


class FitInfo(BaseModel):
    status: str                      # selected | overridden | ambiguous | poor_fit | no_match
    reason: str
    badge: Badge
    evidence: list[str]
    hints: list[str]
    supported: list[FeatureRef]
    unsupported: list[FeatureRef]


class PlannedFile(BaseModel):
    path: str
    covers: list[int]


class OverridePreview(BaseModel):
    key: str
    title: str
    consequences: list[str]


class GenerationChoice(BaseModel):
    """Offered at Checkpoint A when the run has an architecture: build from a tested template, or generate with the model."""

    template_fits: bool              # a tested template clearly fits (so it can be the reliable fallback)
    recommended: Literal["template", "generated"]
    summary: str                     # what generating would build, in one line
    file_count: int


class CheckpointPreview(BaseModel):
    """A preview only: reading it never approves, rejects, resumes or changes a run."""

    run_id: str
    available: bool                  # false when the run has no brief or plan
    reason: str | None
    status: str
    awaiting_approval: bool
    template: TemplateInfo | None
    fit: FitInfo | None
    planned_files: list[PlannedFile]
    uncovered_steps: list[int]
    candidates: list[TemplateInfo]
    override: OverridePreview | None
    actions: Actions
    generation: GenerationChoice | None = None


# ------------------------------------------------------------------ files

class FileListResponse(BaseModel):
    run_id: str
    workspace: WorkspaceInfo | None
    files: list[FileInfo]


# ------------------------------------------------------------------ jobs (task 014.2: read-only status of a job)

JobStage = Literal["understanding", "planning", "awaiting_approval", "generating", "finished"]


class LastEvent(BaseModel):
    agent: str
    action: str
    status: str


class GenerationProgressView(BaseModel):
    stage: Literal["file", "retry", "checking"]
    path: str | None
    number: int | None
    total: int | None
    detail: str


class JobProgress(BaseModel):
    stage: JobStage
    steps: list[ProgressStepView]    # Requirement, Plan, Approval, Generated files
    event_count: int
    last_event: LastEvent | None
    generation: GenerationProgressView | None = None   # per-file progress while a project is being generated


class JobResult(BaseModel):
    """What a SUCCEEDED job reports. `succeeded` means the operation finished; read `run_status` for the project."""

    run_status: str | None
    ok: bool                         # a plan exists
    ai_generated: bool
    fallback_reason: str | None
    files_count: int | None
    warnings: list[str]              # for example "history_not_saved"


class JobError(BaseModel):
    """Why a job FAILED or was INTERRUPTED: a code and a fixed message, never an exception text, path or traceback."""

    code: str                        # storage_unavailable, internal_error, worker_lost, server_shutdown, ...
    message: str


class JobView(BaseModel):
    """One job. running: result and error are null. succeeded: result set. failed: error set.
    interrupted: error.code is "server_shutdown" and result is null."""

    job_id: str
    kind: JobKind
    state: JobState
    run_id: str | None               # null until a planning job has saved its run
    instance_id: str                 # random per server process: jobs of an earlier instance do not exist here
    created_at: str                  # the core's naive local ISO-8601 timestamps
    started_at: str | None
    finished_at: str | None
    duration_ms: float | None
    progress: JobProgress
    result: JobResult | None
    error: JobError | None


# ------------------------------------------------------------------ writes (task 014.5: POST /runs)

MAX_REQUIREMENT_CHARS = 2000  # the same limit as presenters.REQUIREMENT_MAX_CHARS (a test keeps them equal)


class CreateRunRequest(BaseModel):
    """Start planning a requirement. Unknown fields are refused. The requirement is trimmed before it is checked."""

    model_config = ConfigDict(extra="forbid")

    requirement: str
    planner: Literal["rule", "ollama"] | None = None   # null: the server's default planner
    build_method: Literal["template", "generated"] = "template"
    # "template": today's pipeline, unchanged. "generated": an Architect designs the project first (shown at Checkpoint A)
    # and the Developer may then generate its files with the local code model. Uses the local AI slot.

    @field_validator("requirement")
    @classmethod
    def _requirement_is_usable(cls, value: str) -> str:
        value = value.strip()
        if "\x00" in value:
            raise ValueError("must not contain NUL characters")
        if not value:
            raise ValueError("must not be empty")
        if len(value) > MAX_REQUIREMENT_CHARS:
            raise ValueError(f"must be at most {MAX_REQUIREMENT_CHARS} characters")
        return value


class ApproveRequest(BaseModel):
    """Approve the plan at Checkpoint A. `override` (a template key) builds a template that did not fit automatically and
    needs `acknowledged: true`; `acknowledged` without an `override` is refused."""

    model_config = ConfigDict(extra="forbid")

    checkpoint: Literal["A"] = "A"
    note: str = Field("", max_length=500)
    override: str | None = Field(None, min_length=1, max_length=64)
    acknowledged: bool = False
    strategy: Literal["template", "generated"] | None = None
    # null: a fitting template is built, otherwise the architecture is generated (when the run has one).
    # "generated": generate from the architecture (needs one); a tested template still backs it up if generation fails.

    @model_validator(mode="after")
    def _acknowledged_needs_an_override(self):
        if self.acknowledged and self.override is None:
            raise ValueError("acknowledged is only meaningful together with an override")
        if self.override is not None and self.strategy == "generated":
            raise ValueError("an override builds a template; it cannot be combined with strategy generated")
        return self


class RejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checkpoint: Literal["A"] = "A"
    note: str = Field("", max_length=500)


class ApproveAccepted(BaseModel):
    """202 of approve: the decision is accepted and the Developer runs on `job`. Poll `job.status_url`."""

    run: RunView
    job: JobSummary
    instance_id: str


class RunAccepted(BaseModel):
    """202 of POST /runs. run_id (and run_url) are null only if the run was not saved yet when the answer was sent:
    poll status_url, whose run_id is filled in as soon as the first save happened."""

    run_id: str | None
    job_id: str
    kind: JobKind
    state: JobState                  # normally "running"; a very fast job may already be finished
    status_url: str
    run_url: str | None
    instance_id: str


class FileContentResponse(BaseModel):
    path: str
    language: str | None
    size: int                        # the recorded size
    sha256: str                      # the recorded checksum
    current_sha256: str | None
    changed: bool                    # the file differs from what the Developer wrote
    missing: bool                    # the file is no longer on disk
    content: str | None


class TraceStepView(BaseModel):
    """One task the Manager assigned and how it went."""

    task_id: str
    agent: str
    kind: Literal["delegation", "revision_request"]
    title: str
    reason: str                      # why this agent was started now (empty on runs saved before reasons were recorded)
    status: str                      # pending, done, failed, declined, ...
    requested: int                   # message id of the request
    requested_at: str
    caused_by: int | None            # the message that led to this task (a review finding for a correction)
    inputs: dict[str, list[int]]     # references to what the agent could build on
    answered: int | None             # message id of its answer, if any
    answered_at: str
    event: int | None                # index of the run event for its answer
    raised: list[int]                # ids of issues or questions it raised under this task
    direct: list[int] = []           # ids of the messages the agent exchanged directly with other agents during this task


class TraceView(BaseModel):
    """The run's communication, ordered and linked. Everything in it is a message or event already on the run."""

    run_id: str
    status: str
    steps: list[TraceStepView]
    decisions: list[int]             # message ids not tied to a task: approvals, escalations, notices
