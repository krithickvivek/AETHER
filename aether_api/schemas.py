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


class DataModelFieldView(BaseModel):
    name: str
    type: str
    primary_key: bool
    required: bool
    unique: bool
    references: str | None = None


class DataModelTableView(BaseModel):
    name: str
    entity: str
    fields: list[DataModelFieldView]
    primary_key: list[str]
    unique: list[list[str]]
    indexes: list[list[str]]


class DataModelRelationshipView(BaseModel):
    from_table: str
    to_table: str
    cardinality: Literal["one-to-one", "one-to-many", "many-to-many"]
    field: str | None = None
    via: str | None = None


DataModelStatus = Literal["current", "absent", "not_required", "stale", "invalid"]


class DataModelView(BaseModel):
    """The Architect's database design, shown at Checkpoint A with the rest of the architecture."""

    status: DataModelStatus
    reason: str
    tables: list[DataModelTableView]
    relationships: list[DataModelRelationshipView]


class DataModelGenerationView(BaseModel):
    """How the Architect's separate data-model request went (absent when no language model designed the project)."""

    status: Literal["generated", "generated_after_retry", "unavailable", "not_required"]
    attempts: int                    # model requests made (at most 2)
    reason: str                      # for unavailable: why
    problems: list[str]              # why each rejected answer was rejected, in order
    source: str                      # the model that was asked


class RequirementCoverageItem(BaseModel):
    kind: Literal["entity", "field", "relationship", "capability", "interface", "constraint"]
    text: str                        # the requirement, from the user's own request
    status: Literal["covered", "partial", "missing", "unclear"]
    satisfied_by: str                # the architecture or data-model element that covers it ("" when none)
    detail: str                      # why it is partial, missing or unclear, or what the request leaves open
    critical: bool                   # missing, and of a kind the design must cover (not a capability)


class RequirementCoverageView(BaseModel):
    """Whether the design covers what the user's original request states (aether/coverage.py). Absent for older runs."""

    complete: bool                   # nothing missing or partial: only then may the design be called fully covered
    covered: int
    partial: int
    missing: int
    unclear: int
    checked_against: str             # "architecture" or "architecture and data model"
    correction: str                  # the correction the Architect was asked for ("" when none was needed)
    items: list[RequirementCoverageItem]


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
    data_model: DataModelView | None = None   # only when the request needs a database
    data_model_note: str = ""                 # why a data model was left out, when it was
    data_model_generation: DataModelGenerationView | None = None
    requirement_coverage: RequirementCoverageView | None = None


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
    certainty: Literal["", "confirmed", "warning", "suggestion"] = ""   # database findings: how sure the specialist is


class DatabaseColumnView(BaseModel):
    name: str
    type: str
    primary: bool
    not_null: bool
    unique: bool
    references: str | None = None


class DatabaseForeignKeyView(BaseModel):
    columns: list[str]
    table: str
    ref_columns: list[str | None] | None = None


class DatabaseTableView(BaseModel):
    name: str
    path: str
    line: int
    origin: Literal["schema", "migration", "python"]
    columns_known: bool
    columns: list[DatabaseColumnView]
    primary_key: list[str]
    foreign_keys: list[DatabaseForeignKeyView]


class DatabaseIndexView(BaseModel):
    name: str
    table: str
    columns: list[str]
    unique: bool
    path: str
    line: int


class DatabaseMigrationView(BaseModel):
    path: str
    folder: str
    version: str | None = None
    order: int


class DatabaseModelView(BaseModel):
    name: str
    table: str
    path: str
    line: int
    kind: Literal["sqlalchemy", "django"]
    columns: list[str]


class DatabaseReviewView(BaseModel):
    """The Reviewer's database specialist: what it found in the schema, migrations and models. Read only: no SQL was run."""

    state: Literal["none", "analysed"]
    message: str = ""
    dialect: str = "unknown"
    schema_files: list[str] = []
    migrations: list[DatabaseMigrationView] = []
    down_migrations: list[str] = []
    tables: list[DatabaseTableView] = []
    indexes: list[DatabaseIndexView] = []
    models: list[DatabaseModelView] = []
    confirmed: int = 0
    warnings: int = 0
    suggestions: int = 0
    not_checked: list[str] = []
    data_model: "DataModelCheckView | None" = None


class DataModelCheckView(BaseModel):
    """Whether the Architect's data model was compared with the schema, and what that found (the findings are in the review's list)."""

    status: DataModelStatus
    reason: str
    tables: int
    confirmed: int
    warnings: int
    suggestions: int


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
    database: DatabaseReviewView | None = None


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
    project_id: str | None = None                  # the project this task belongs to; null for a run made before projects existed
    task_sequence: int | None = None               # 1 for the first task of its project
    task_title: str | None = None
    analysis: "AnalysisView | None" = None         # what AETHER understood the request to be, and whether it can do it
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


class OpenQuestionView(BaseModel):
    question: str
    why: str
    default: str = ""


class RouteView(BaseModel):
    key: str
    label: str
    available: bool
    reason: str


class CapabilityView(BaseModel):
    executable: bool                      # false: approving this run as a task would be refused, and why is in `limitation`
    answerable: bool = False              # true: AETHER answers this from the run's snapshot (a report, nothing to approve)
    analysis_kind: Literal["explain", "review"] | None = None
    route: str | None = None              # template | generate | inspect: the route that would be used
    limitation: str = ""
    next_steps: list[str] = []
    caveats: list[str] = []
    routes: list[RouteView] = []


class FollowUpView(BaseModel):
    decision: str                         # continue | new | ask
    project_id: str | None = None
    score: float = 0.0
    evidence: list[str] = []


class RunSnapshotRef(BaseModel):
    project_id: str
    snapshot_id: str
    manifest_hash: str


class AnalysisView(BaseModel):
    """The task understanding stored with a run (null for a run made before Mission 2.6)."""

    intent: str                           # build_new | extend_existing | fix_defect | review | explain | design_only | status_question | unclear
    confidence: float
    evidence: list[str] = []              # why this reading, in words
    target: str = "unspecified"           # new | existing | unspecified
    artifacts: list[str] = []
    features: list[str] = []
    requirements: list[str] = []
    languages: list[str] = []             # other languages or stacks named, which AETHER's builders do not produce
    assumptions: list[str] = []
    open_questions: list[OpenQuestionView] = []
    follow_up: FollowUpView
    capability: CapabilityView
    refusal: str | None = None            # set when approving would be refused
    snapshot: RunSnapshotRef | None = None   # the snapshot this run is pinned to (existing-project requests on an imported project)
    source: str = "rules"                 # rules | model: where the intent came from (a model's reading is never executed without confirmation)
    model_opinion: dict | None = None     # the local model's second opinion, when it was asked


class CreateRunRequest(BaseModel):
    """Start planning a requirement. Unknown fields are refused. The requirement is trimmed before it is checked."""

    model_config = ConfigDict(extra="forbid")

    requirement: str
    planner: Literal["rule", "ollama"] | None = None   # null: the server's default planner
    project_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9]+$")
    # null: AETHER reads the request and either continues a matching project, starts a new one, or (409 project_choice_required)
    # asks which. A project id: the task joins that project (a follow-up).
    new_project: bool = False   # true: always start a new project, even if the request resembles an existing one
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
    demonstration: Literal["correction_loop"] | None = None
    # A labelled demonstration: one fault is introduced on purpose so the Reviewer -> Developer correction loop can be seen
    # for real. Needs verification on and a template project. The run is marked as a demonstration.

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


class CancelAccepted(BaseModel):
    """202 of POST /runs/{run_id}/cancel: the stop was requested. It takes effect at the next safe point; the run's status shows `cancelled` when it has."""

    run_id: str
    requested: bool = True
    effect: str                      # what the stop does and does not do, in words (never claims more than is true)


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
    # The project this task belongs to. Null only for a replayed request (read the run for its project).
    project_id: str | None = None
    project_name: str | None = None
    project_created: bool | None = None   # true when this request created the project
    task_sequence: int | None = None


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


class VerificationChoice(BaseModel):
    key: Literal["off", "review", "review+test"]
    label: str
    description: str
    available: bool          # false when this choice cannot do its whole job on this computer (it can still be saved)
    caveat: str | None = None


class VerificationSettings(BaseModel):
    """How much verification a build gets, where that value comes from, and whether the interface may change it."""

    value: Literal["off", "review", "review+test"]
    source: Literal["environment", "saved", "default"]
    pinned: bool             # true when AETHER_VERIFICATION decides: the interface cannot change it
    environment_value: str | None = None
    saved_value: str | None = None
    problem: str | None = None   # an ignored or invalid stored value
    writable: bool           # false when pinned or the server is read-only
    choices: list[VerificationChoice]
    sandbox: SandboxInfo


class VerificationUpdate(BaseModel):
    value: Literal["off", "review", "review+test"]


class ProjectTaskView(BaseModel):
    """One task (execution) of a project. `run_id` is the execution id."""

    run_id: str
    sequence: int | None
    title: str
    status: str
    created_at: str


class ProjectSummary(BaseModel):
    current_snapshot_id: str | None = None     # the accepted snapshot of an imported folder that later analysis reads, if any
    snapshot_count: int = 0
    project_id: str
    name: str                                  # 2-4 words (a name the user gave is kept as given)
    name_source: Literal["user", "inferred", "generic"]
    status: Literal["active", "archived"]
    origin: str
    description: str
    created_at: str
    updated_at: str
    task_count: int
    latest_run_id: str | None


class ProjectView(ProjectSummary):
    tasks: list[ProjectTaskView]               # oldest first
    unreadable_tasks: list[str] = []           # task run ids whose record could not be read (never silently dropped)
    active_run_id: str | None = None           # the task that is executing now (the project's one mutating slot), if any


class ProjectsResponse(BaseModel):
    projects: list[ProjectSummary]             # most recently used first
    ungrouped_runs: int                        # saved runs that belong to no project (made before projects existed)



# ------------------------------------------------------------------ existing-project ingestion (Mission 2.6, Checkpoint B)

class ImportLimits(BaseModel):
    """Optional per-request limits, inside the hard ceilings (10,000 files, 2,048 KB per file, 200 MB in total). Null: the configured default."""

    model_config = ConfigDict(extra="forbid")

    max_files: int | None = Field(default=None, ge=1, le=10000)
    max_file_kb: int | None = Field(default=None, ge=1, le=2048)
    max_total_mb: int | None = Field(default=None, ge=1, le=200)


class ImportPreviewRequest(BaseModel):
    """Read a folder (read only, nothing is written) and describe what a snapshot of it would hold."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024, description="The full path of a folder on this computer, typed or chosen by the user.")
    limits: ImportLimits | None = None


class ImportRequest(BaseModel):
    """Accept the previewed folder: make the snapshot. `preview_token` proves the user saw this exact content in a preview."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    preview_token: str = Field(min_length=8, max_length=128)
    name: str | None = Field(default=None, max_length=60, description="The project's name; null names it after the folder.")
    project_id: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9]+$",
                                   description="Add the snapshot to this existing project instead of creating one.")
    limits: ImportLimits | None = None


class LimitsView(BaseModel):
    max_files: int
    max_file_bytes: int
    max_total_bytes: int
    extra_excluded_dirs: list[str] = []


class ReasonCount(BaseModel):
    reason: str
    label: str
    count: int


class ExcludedItem(BaseModel):
    path: str                                  # relative to the selected folder
    reason: str
    label: str
    size: int | None = None
    is_dir: bool = False


class ImportViolation(BaseModel):
    code: str
    message: str
    found: int
    limit: int


class ImportCounts(BaseModel):
    included_files: int
    included_bytes: int
    excluded_files: int                        # files and links not included, by the reasons below
    excluded_directories: int                  # folders not entered (dependency/build/cache, links, too deep, ...)
    by_reason: list[ReasonCount]               # files, then folders
    skipped_directories: dict[str, int]        # the dependency/build/cache folders skipped by name


Basis = Literal["observed", "inferred"]   # observed: read directly in a file; inferred: a conclusion drawn from what was read


class Purpose(BaseModel):
    text: str
    source: str | None = None                  # the file the text came from
    confidence: Literal["none", "low", "medium", "high"] = "none"
    basis: Basis | None = None                 # observed: the project's own text (README, manifest, docstring); inferred: drawn from the code


class TypeFinding(BaseModel):
    name: str
    confidence: Literal["low", "medium", "high"]
    evidence: list[str]


class LanguageShare(BaseModel):
    name: str
    files: int
    lines: int
    share: float


class FrameworkFinding(BaseModel):
    name: str
    evidence: str
    basis: Literal["declared", "observed"] | None = None   # declared: listed in a manifest; observed: also imported by the code


class EntryPointFinding(BaseModel):
    path: str
    kind: str
    evidence: str


class ConfigFileFinding(BaseModel):
    path: str
    kind: str


class ManifestFinding(BaseModel):
    path: str
    ecosystem: str | None = None
    count: int
    names: list[str]
    parsed: bool = True


class StructureRow(BaseModel):
    path: str
    files: int
    main_language: str | None = None
    is_package: bool = False


class TestsFinding(BaseModel):
    files: int
    locations: list[str]
    framework: str | None = None


class SnapshotArchitectureLayer(BaseModel):
    name: str
    paths: list[str]
    evidence: str


class SnapshotArchitecture(BaseModel):
    summary: list[str]
    layers: list[SnapshotArchitectureLayer]
    confidence: Literal["low", "medium", "high"]
    basis: str


class UnsupportedView(BaseModel):
    count: int
    by_extension: dict[str, int]


class SummaryTotals(BaseModel):
    files: int
    lines: int
    bytes: int


class EvidenceRef(BaseModel):
    """A file in the accepted snapshot (and, where known, the line) that supports a statement."""

    path: str
    line: int | None = None


class CodeFinding(BaseModel):
    statement: str
    basis: Basis
    category: str
    confidence: Literal["low", "medium", "high"] | None = None   # only for inferred findings
    evidence: list[EvidenceRef]


class CodeFramework(BaseModel):
    name: str
    basis: str                                 # observed: imported by the code
    files: int
    evidence: list[EvidenceRef]


class CodeEntryPoint(BaseModel):
    path: str
    kind: str
    basis: Basis
    evidence: list[EvidenceRef]


class CodeSymbol(BaseModel):
    name: str
    line: int
    kind: str | None = None


class CodeModule(BaseModel):
    path: str
    language: str
    lines: int
    role: str
    role_basis: Basis
    summary: str = ""                          # the file's own docstring (first sentence), when it has one
    summary_basis: str = ""
    classes: list[CodeSymbol]
    functions: list[CodeSymbol]
    imports: list[str]                         # other files in the snapshot this one imports
    imported_by: list[str]
    evidence: list[EvidenceRef]


class CodeComponent(BaseModel):
    name: str
    files: int
    lines: int
    responsibility: str = ""
    responsibility_basis: str = ""
    depends_on: list[str]
    used_by: list[str]
    evidence: list[EvidenceRef]


class CodeRelationship(BaseModel):
    source: str = Field(alias="from")
    target: str = Field(alias="to")
    imports: int
    basis: Basis
    evidence: list[EvidenceRef]
    example_target: str

    model_config = ConfigDict(populate_by_name=True)


class CodeRoute(BaseModel):
    method: str
    path: str
    handler: str = ""
    framework: str | None = None
    basis: Basis
    evidence: list[EvidenceRef]


class CodeEnvVar(BaseModel):
    name: str                                  # the NAME only; a value is never read or shown
    has_default: bool
    basis: Basis
    evidence: list[EvidenceRef]


class CodeConfigItem(BaseModel):
    path: str
    kind: str
    name: str
    line: int


class CodePattern(BaseModel):
    name: str
    basis: Basis
    confidence: Literal["low", "medium", "high"] | None = None
    reasoning: str
    evidence: list[EvidenceRef]                # never empty: a pattern with no supporting file is not claimed


class CodeNotInspected(BaseModel):
    language: str
    files: int
    examples: list[str]


class CodeUnreadable(BaseModel):
    path: str
    reason: str


class CodeFunctionality(BaseModel):
    statement: str
    basis: Basis
    evidence: list[EvidenceRef]


class CodeAnalysisView(BaseModel):
    """What the contents of the snapshot's source and configuration files show (static reading only: nothing was run, installed or imported)."""

    version: int
    files_inspected: int
    source_files: int
    languages_inspected: dict[str, int]
    not_inspected: list[CodeNotInspected]
    unreadable: list[CodeUnreadable]
    bounded: bool                              # true: a limit or the time budget stopped the analysis early
    skipped_by_time_budget: int
    findings: list[CodeFinding]
    functionality: list[CodeFunctionality]
    frameworks: list[CodeFramework]
    entry_points: list[CodeEntryPoint]
    modules: list[CodeModule]
    components: list[CodeComponent]
    relationships: list[CodeRelationship]
    routes: list[CodeRoute]
    env_vars: list[CodeEnvVar]
    config_files: list[CodeConfigItem]
    patterns: list[CodePattern]
    uncertainty: list[str]


class SnapshotSummaryView(BaseModel):
    """What the project appears to be, from the files actually read. Every finding names its evidence; `uncertainty` lists what is not known."""

    purpose: Purpose
    project_types: list[TypeFinding]
    languages: list[LanguageShare]
    frameworks: list[FrameworkFinding]
    entry_points: list[EntryPointFinding]
    config_files: list[ConfigFileFinding]
    dependency_manifests: list[ManifestFinding]
    dependency_total: int
    structure: list[StructureRow]
    tests: TestsFinding
    architecture: SnapshotArchitecture
    code: CodeAnalysisView | None = None       # null for a snapshot accepted before content inspection existed
    uncertainty: list[str]
    unsupported: UnsupportedView
    complete: bool                             # false when files were left out that could change the picture
    totals: SummaryTotals


class ImportPreview(BaseModel):
    folder_label: str                          # the folder's name only; the absolute path is never returned
    git_repository: bool
    project_root_ok: bool
    markers: list[str]
    can_accept: bool                           # false when a limit is violated or the folder is not a project
    counts: ImportCounts
    excluded: list[ExcludedItem]               # at most 500 are listed; the counts are always complete
    excluded_truncated: bool
    violations: list[ImportViolation]
    warnings: list[str]
    limits: LimitsView
    summary: SnapshotSummaryView | None = None
    preview_token: str | None = None           # needed to accept; single use, expires after 30 minutes
    existing_project_id: str | None = None     # this folder was imported before: accepting can add a snapshot to that project


class SnapshotBrief(BaseModel):
    snapshot_id: str
    created_at: str
    source_label: str
    file_count: int
    bytes: int
    excluded_files: int
    manifest_hash: str
    current: bool = False


class ImportResult(BaseModel):
    project_id: str
    project_name: str
    created: bool                              # false: the snapshot was added to an existing project
    snapshot: SnapshotBrief
    counts: ImportCounts
    summary: SnapshotSummaryView


class ManifestFileView(BaseModel):
    path: str
    size: int
    sha256: str
    lines: int
    language: str | None = None


class IntegrityProblem(BaseModel):
    path: str
    problem: str


class IntegrityView(BaseModel):
    checked: int
    ok: bool
    problems: list[IntegrityProblem]


class SnapshotDetail(BaseModel):
    project_id: str
    snapshot: SnapshotBrief
    counts: ImportCounts
    excluded: list[ExcludedItem]
    limits: LimitsView
    summary: SnapshotSummaryView
    files: list[ManifestFileView]              # the included-file manifest
    integrity: IntegrityView                   # every file re-hashed against the manifest
    markers: list[str]
    git_repository: bool


class SnapshotsResponse(BaseModel):
    project_id: str
    current_snapshot_id: str | None = None
    snapshots: list[SnapshotBrief]             # newest first


class ContextItem(BaseModel):
    text: str
    basis: Basis
    label: Literal["confirmed observation", "potential issue", "not analysed"] | None = None   # set in a review: a fact vs a possible problem
    evidence: list[EvidenceRef]


class ContextSection(BaseModel):
    heading: str
    items: list[ContextItem]


class ContextAnswer(BaseModel):
    kind: Literal["project", "component", "review"]
    title: str
    sections: list[ContextSection]


class RelevantFile(BaseModel):
    path: str
    why: str
    score: int
    evidence: list[EvidenceRef]


class SnapshotIntegrity(BaseModel):
    checked: int
    ok: bool
    problems: list[dict]


class SnapshotContext(BaseModel):
    """What AETHER used to answer an existing-project request: the run's snapshot, and nothing else. The ids tie the run, the project and the snapshot together."""

    run_id: str
    project_id: str
    snapshot_id: str
    manifest_hash: str
    intent: str
    answerable: bool                           # true: `answer` is the answer (explain or read-only review); false: the request cannot be carried out yet
    mode: Literal["explain", "review"] | None = None
    answer: ContextAnswer | None = None
    relevant_files: list[RelevantFile]
    limitations: list[str]
    matched_terms: list[str]
    integrity: SnapshotIntegrity
    source: str = "accepted snapshot; assembled by static inspection; no AI model was used and nothing was run; the original folder was not read"


# ------------------------------------------------------------------ project conversation and rooms (Mission 2.7)

RoomName = Literal["general", "planning", "development", "review", "testing", "system"]


class ConversationItem(BaseModel):
    """One entry of a project's conversation: a stored agent message, a stored orchestration event, or what the person or the Manager said to the project."""

    key: str                                   # sortable and unique; ask for items after the last key seen
    time: str
    source: Literal["agent", "event", "project"]
    project_id: str
    run_id: str | None                         # the execution it belongs to (null for a message not tied to a task)
    task_sequence: int | None
    room: RoomName
    sender: str
    recipient: str
    kind: str
    summary: str
    status: str
    message_id: int | None
    parent: int | None
    task_id: str
    direct: bool
    event_index: int | None
    detail: str


class ConversationResponse(BaseModel):
    project_id: str
    room: RoomName
    items: list[ConversationItem]
    next_after: str | None                     # pass as `after` to receive only newer items
    total: int
    rooms: dict[str, int]                      # how many entries each room holds (general holds all)
    unreadable_tasks: list[str] = []


class PostMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000, description="What to say to the project. It goes to the Manager.")
    room: RoomName = "general"


class PostMessageResponse(BaseModel):
    message: ConversationItem
    reply: ConversationItem
    run_id: str | None = None                  # the task the Manager started for it, if it started one


# ------------------------------------------------------------------ engineering on an imported project (Mission 2.9)

class EngineeringEdit(BaseModel):
    rule: str
    line: int                     # line number in the ORIGINAL file
    before: str
    after: str


class EngineeringContextFile(BaseModel):
    path: str
    role: str                     # source | test
    reasons: list[str]            # why the plan selected it (from the request's words and the project's own names)


class EngineeringAttempt(BaseModel):
    stage: str                    # propose | revise after review | revise after tests
    round: int
    outcome: Literal["accepted", "rejected", "malformed", "truncated", "model_error", "deadline", "cancelled"]   # malformed: not the edit format; truncated: cut off (never applied); rejected: valid format, refused by a check
    problems: list[str]           # exactly why a proposal was refused (nothing is hidden)
    note: str = ""
    excerpt: str = ""             # a bounded piece (head and tail) of the model's answer, withheld entirely if it looked like a secret; evidence only


class EngineeringChange(BaseModel):
    path: str
    edits: list[EngineeringEdit]
    kind: Literal["modify", "created"] = "modify"
    reverted: bool = False        # put back to the snapshot version after review
    before_sha256: str | None = None
    after_sha256: str | None = None


class EngineeringSkipped(BaseModel):
    path: str
    rule: str
    line: int
    reason: str


class EngineeringFinding(BaseModel):
    path: str
    line: int | None
    severity: str
    rule: str
    message: str
    recommendation: str


class EngineeringReviewState(BaseModel):
    state: Literal["not_run", "passed", "changes_requested"]
    findings: list[EngineeringFinding]
    blocking: int


class EngineeringTestState(BaseModel):
    state: Literal["not_run", "passed", "failed", "inconclusive"]
    status: str                   # the Tester's own status (passed, failed, unavailable, blocked, no_tests, error, timeout, killed) or not_run
    reason: str
    executed: bool
    isolation: str | None
    regressions: list[str]        # tests that passed on the unchanged snapshot and fail on the changed copy
    fixed: list[str]
    preexisting: list[str]        # tests that already failed before the change
    output_tail: str


class EngineeringDiagnosisLocation(BaseModel):
    path: str
    line: int
    function: str
    change: Literal["changed_line", "changed_function", "changed_file", "unchanged_file"]


class EngineeringSuspect(BaseModel):
    path: str
    function: str
    start: int
    end: int
    depth: int                    # 0: on the failing line or where it was raised; 1-2: reached by following calls (by name: a suspect, not a proof)
    change: Literal["changed_lines", "changed_file", "unchanged"]


class EngineeringDiagnosis(BaseModel):
    """The Debugger's diagnosis of one failing test, read from its recorded output and the working copy. Evidence, not proof."""

    test: str
    category: Literal["assertion", "error", "test_error", "import", "syntax", "unlocated"]
    confidence: Literal["located", "traced", "unlocated"]
    exception: str
    summary: str
    location: EngineeringDiagnosisLocation | None = None
    suspects: list[EngineeringSuspect] = []
    excerpt: str = ""


class EngineeringPromotion(BaseModel):
    state: Literal["not_requested", "approved", "rejected", "rolled_back"]
    allowed: bool                 # the backend would accept an approval now
    needs_acknowledgement: bool   # ... but only with acknowledge_unverified (there is no passing test result)
    blocked_reason: str | None
    at: str | None = None
    note: str | None = None
    files: list[str] = []
    acknowledged_unverified: bool = False
    recoverable: bool = False     # the promotion can be rolled back


class EngineeringView(BaseModel):
    """What an engineering run did, from its record: the plan before approval, then the diff, tests, review and promotion. Nothing is estimated."""

    run_id: str
    project_id: str
    snapshot_id: str
    requirement: str
    phase: Literal["planned", "changed", "reviewed", "tested", "promoted", "rejected", "rolled_back", "no_changes", "refused", "cancelled", "failed"]
    plan_only: bool               # no working copy exists yet: this is what WOULD change, read from the snapshot
    recipes: list[str]
    changes: list[EngineeringChange]
    skipped: list[EngineeringSkipped]
    diff: str
    implementation: Literal["not_started", "complete", "no_changes", "reverted", "refused", "cancelled"]
    review: EngineeringReviewState
    tests: EngineeringTestState
    promotion: EngineeringPromotion
    unresolved: list[str]
    statements: list[str]         # the honest one-line summaries: implemented, tested, reviewed, promoted
    corrections: list[str]
    source: Literal["recipes", "model"] = "recipes"   # who wrote the edits: AETHER's exact recipes, or the local code model
    model: str | None = None
    context_files: list[EngineeringContextFile] = []  # the files the plan selected (shown to the model)
    attempts: list[EngineeringAttempt] = []           # every proposal the model made and why each was accepted or refused
    model_note: str = ""
    diagnosis: list[EngineeringDiagnosis] = []        # the Debugger's diagnosis of the failing tests in the test report on record (none once the tests are run again)


class PromotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]
    note: str = Field("", max_length=300)
    acknowledge_unverified: bool = False


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field("", max_length=300)

