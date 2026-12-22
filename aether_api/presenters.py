"""Turn core objects (ProjectContext, RunResult, DevelopmentPreview) into the API's response models.

No agent logic and no decisions about the run are made here. A few small presentation rules that currently exist
only inside app.py (which cannot be imported without starting Streamlit) are repeated and marked DUPLICATED, so
that a later shared module can replace them: display_path, fit_badge, the failure wording, the override
consequences, the example requirements and the planner labels.
"""

import json
import re
from pathlib import Path

from aether.projects import project_id_of, task_sequence_of, task_title_of
from aether.architect import architecture_from_context
from aether.context import AWAITING_APPROVAL, FAILED, SOURCE_ROOT, ProjectContext
from aether.developer import STRATEGY_REQUESTED_KEY, VALIDATION_KEY, DevelopmentPreview, approved_override, preview
from aether.engineering import is_engineering_run
from aether.ollama_planner import DEFAULT_MODEL
from aether.planner import RuleBasedPlanner
from aether.directory import run_states
from aether.documentation import NOTES_KEY as DOC_KEY
from aether.messages import NOTES_KEY as MESSAGES_KEY, PLAN_KEY, is_direct, handoffs as message_handoffs, load_messages, tasks as message_tasks, trace as message_trace
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json as load_review_report
from aether.tester import NOTES_KEY as TEST_KEY, load_test_report
from aether.templates import AMBIGUOUS, POOR_FIT, ProjectTemplate
from aether_api import schemas
from aether_api.understanding_view import analysis_view, refusal_for
from aether_ui.workflow import (
    FEATURE_LABELS, RunResult, group_by_phase, progress_steps, step_origin,
)

LANGUAGES = {"py": "python", "sql": "sql", "md": "markdown", "css": "css", "html": "html", "json": "json"}  # DUPLICATED (app.py)
PLANNER_LABELS = {"rule": "Rule-based (default)", "ollama": f"Local AI: {DEFAULT_MODEL} (experimental)"}  # DUPLICATED (app.py)
EXAMPLES = [  # DUPLICATED (app.py)
    ("To-do web app", "Build a to-do website where users can log in and save their tasks"),
    ("Library REST API", "Create a REST API for a library that stores books and members in a database"),
    ("CLI calculator", "A command-line calculator for basic arithmetic"),
]
REQUIREMENT_MAX_CHARS = 2000  # DUPLICATED (app.py: text_area max_chars)
NO_RUN_STORED = "This saved plan has no stored run, so it cannot be approved."
RUN_NOT_LOADABLE = "The stored run for this plan could not be loaded, so it cannot be approved."
RUNS_FOLDER_MESSAGE = ("Generated projects cannot be saved: runs cannot be stored inside AETHER's own folder. "
                       "Choose a folder outside it (AETHER_RUNS_DIR).")
NOT_WAITING = "This run is not waiting for approval."


# ------------------------------------------------------------------ privacy

def _patterns() -> list[tuple[re.Pattern, str]]:
    pairs = []
    for base, replacement in ((SOURCE_ROOT, "<AETHER>"), (Path.home(), "~")):
        for variant in {str(base), str(base).replace("\\", "/")}:
            pairs.append((re.compile(re.escape(variant), re.IGNORECASE), replacement))
    return pairs


def scrub(text: str | None) -> str | None:
    """Hide this computer's home folder and AETHER's own folder in any text that came from saved data or an
    exception message, so a response never carries an absolute path or the user name."""
    if not text:
        return text
    for pattern, replacement in _patterns():
        text = pattern.sub(replacement, text)
    return text


def display_path(path: Path) -> str:  # DUPLICATED (app.py)
    path = Path(path)
    try:
        relative = path.resolve().relative_to(Path.home().resolve())
        if len(relative.parts) <= 4:
            return "~/" + relative.as_posix()
    except ValueError:
        pass
    return "…/" + "/".join(path.parts[-3:])


# ------------------------------------------------------------------ small pieces

def feature_refs(features: list[str]) -> list[schemas.FeatureRef]:
    return [schemas.FeatureRef(key=f, label=FEATURE_LABELS.get(f, f)) for f in features]


def language_of(path: str) -> str | None:
    return LANGUAGES.get(path.rsplit(".", 1)[-1])


def file_infos(context: ProjectContext) -> list[schemas.FileInfo]:
    return [schemas.FileInfo(path=f.path, size=f.size, sha256=f.sha256, author=f.author, covers=list(f.covers),
                             language=language_of(f.path)) for f in context.files]


def template_info(template: ProjectTemplate) -> schemas.TemplateInfo:
    return schemas.TemplateInfo(key=template.key, title=template.title, kind=template.kind,
                                description=template.description)


def fit_badge(plan_preview: DevelopmentPreview) -> schemas.Badge:  # DUPLICATED (app.py fit_badge)
    choice = plan_preview.choice
    if plan_preview.template is not None:
        return schemas.Badge(label="Partial fit", tone="warn") if choice.unsupported \
            else schemas.Badge(label="Fits the requirement", tone="ok")
    if choice.status == POOR_FIT:
        return schemas.Badge(label="Poor fit", tone="fail")
    if choice.status == AMBIGUOUS:
        return schemas.Badge(label="Ambiguous: more than one project type", tone="warn")
    return schemas.Badge(label="No matching template", tone="fail")


# ------------------------------------------------------------------ actions (eligibility only in this phase)

def compute_actions(context: ProjectContext | None, plan_preview: DevelopmentPreview | None, folder_valid: bool,
                    has_run_id: bool = True) -> schemas.Actions:
    """What Checkpoint A would allow, mirroring the buttons app.py disables. A reason is always given when
    approval is unavailable, and it stays the same on every request (so an invalid runs folder is not a one-off
    message)."""
    if context is None:
        reason = RUNS_FOLDER_MESSAGE if not folder_valid else NO_RUN_STORED if not has_run_id else RUN_NOT_LOADABLE
        return schemas.Actions(can_approve=False, can_reject=False, can_override=False, disabled_reason=reason)
    if context.status != AWAITING_APPROVAL or plan_preview is None:
        return schemas.Actions(can_approve=False, can_reject=False, can_override=False, disabled_reason=NOT_WAITING)
    if not folder_valid:
        return schemas.Actions(can_approve=False, can_reject=False, can_override=False,
                               disabled_reason=RUNS_FOLDER_MESSAGE)
    unroutable = refusal_for(context)   # understood as something AETHER has no route to do (debug, review, ...)
    engineering = is_engineering_run(context)   # a change to an imported project's snapshot: there is no template, and none is needed
    can_approve = unroutable is None and (plan_preview.template is not None or architecture_from_context(context) is not None or engineering)
    return schemas.Actions(
        can_approve=can_approve, can_reject=True, can_override=plan_preview.choice.can_override and unroutable is None and not engineering,
        disabled_reason=None if can_approve else unroutable or plan_preview.choice.reason)


# ------------------------------------------------------------------ architecture and generation

def architecture_view(context: ProjectContext | None) -> schemas.ArchitectureView | None:
    spec = None if context is None else architecture_from_context(context)
    if spec is None:
        return None
    return schemas.ArchitectureView(
        app_type=spec.app_type, summary=scrub(spec.summary) or "", language=spec.language, stack=list(spec.stack),
        modules=list(spec.modules),
        entities=[schemas.ArchitectureEntity(name=e.name, fields=list(e.fields)) for e in spec.entities],
        endpoints=[schemas.ArchitectureEndpoint(method=e.method, path=e.path, summary=scrub(e.summary) or "")
                   for e in spec.endpoints],
        files=[schemas.ArchitectureFile(path=f.path, purpose=scrub(f.purpose) or "") for f in spec.files],
        dependencies=list(spec.dependencies),
        decisions=[schemas.ArchitectureDecision(topic=d.topic, choice=d.choice, reason=scrub(d.reason) or "")
                   for d in spec.decisions],
        source=spec.source, fallback_reason=scrub(context.notes.get("architect_fallback")),
        data_model=data_model_view(context, spec), data_model_note=scrub(context.notes.get("data_model_note")) or "",
        data_model_generation=data_model_generation_view(context), requirement_coverage=requirement_coverage_view(context))


def requirement_coverage_view(context: ProjectContext) -> schemas.RequirementCoverageView | None:
    """The stored coverage report; None when there is none or it is damaged (a damaged report is never shown as complete)."""
    from aether.coverage import NOTES_KEY, report_from_json
    report = report_from_json(context.notes.get(NOTES_KEY))
    if report is None:
        return None
    return schemas.RequirementCoverageView(
        complete=report.complete, covered=report.count("covered"), partial=report.count("partial"), missing=report.count("missing"),
        unclear=report.count("unclear"), checked_against=report.checked_against, correction=scrub(report.correction) or "",
        items=[schemas.RequirementCoverageItem(kind=i.kind, text=scrub(i.text) or "", status=i.status,
                                               satisfied_by=scrub(i.satisfied_by) or "", detail=scrub(i.detail) or "", critical=i.critical)
               for i in report.items])


def data_model_generation_view(context: ProjectContext) -> schemas.DataModelGenerationView | None:
    from aether.architect import generation_from_notes
    data = generation_from_notes(context.notes)
    if data is None:
        return None
    attempts = data.get("attempts")
    problems = data.get("problems") if isinstance(data.get("problems"), list) else []
    return schemas.DataModelGenerationView(
        status=data["status"], attempts=attempts if isinstance(attempts, int) and 0 <= attempts <= 2 else 0,
        reason=scrub(str(data.get("reason") or "")) or "", problems=[scrub(str(p)) or "" for p in problems[:2]],
        source=scrub(str(data.get("source") or "")) or "")


def data_model_view(context: ProjectContext, spec) -> schemas.DataModelView | None:
    """The Architect's data model with whether it is current for this run (a stale or damaged one is shown as such, not hidden)."""
    from aether.architect import stored_architecture
    from aether.data_model import data_model_status
    status = data_model_status(context, stored_architecture(context), spec.data_model)
    if status.status in ("absent", "not_required"):
        return None
    model = spec.data_model
    return schemas.DataModelView(
        status=status.status, reason=scrub(status.reason) or "",
        tables=[] if model is None else [schemas.DataModelTableView(
            name=t.name, entity=t.entity, primary_key=list(t.primary_key), unique=[list(u) for u in t.unique], indexes=[list(i) for i in t.indexes],
            fields=[schemas.DataModelFieldView(name=f.name, type=f.type, primary_key=f.name in t.primary_key, required=f.required, unique=f.unique,
                                               references=f.references) for f in t.fields]) for t in model.tables],
        relationships=[] if model is None else [schemas.DataModelRelationshipView(from_table=r.from_table, to_table=r.to_table, cardinality=r.cardinality,
                                                                                    field=r.field, via=r.via) for r in model.relationships])


def validation_view(context: ProjectContext) -> schemas.ValidationView | None:
    raw = context.notes.get(VALIDATION_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return schemas.ValidationView(
            status="passed" if data.get("status") == "passed" else "failed", model=str(data.get("model", "")),
            model_calls=data.get("model_calls"), files_checked=data.get("files_checked"),
            consistency=data.get("consistency"),
            rejected_attempts=[schemas.RejectedAttempt(path=str(a.get("path", "")), reason=scrub(str(a.get("reason", ""))) or "")
                               for a in data.get("rejected_attempts", []) if isinstance(a, dict)],
            problems=[scrub(str(p)) or "" for p in data.get("problems", [])],
            tokens_per_second=data.get("tokens_per_second"))
    except (ValueError, TypeError, AttributeError):
        return None


def review_view(context: ProjectContext | None) -> schemas.ReviewView | None:
    report = None if context is None else load_review_report(context.notes.get(REVIEW_KEY))
    if report is None:
        return None
    counts = report.counts()
    return schemas.ReviewView(
        verdict=report.verdict, files_reviewed=report.files_reviewed, blockers=counts["blocker"], majors=counts["major"],
        minors=counts["minor"], source=report.source, not_checked=[scrub(x) or "" for x in report.not_checked],
        findings=[schemas.ReviewFinding(path=f.path, line=f.line, severity=f.severity, rule=f.rule, message=scrub(f.message) or "",
                                        recommendation=scrub(f.recommendation) or "", certainty=f.certainty) for f in report.findings],
        database=database_view(report.database))


def _data_model_check(data) -> schemas.DataModelCheckView | None:
    if not isinstance(data, dict):
        return None
    counts = data.get("counts") or {}
    return schemas.DataModelCheckView(status=data.get("status"), reason=scrub(data.get("reason", "")) or "", tables=int(data.get("tables", 0)),
                                      confirmed=int(counts.get("confirmed", 0)), warnings=int(counts.get("warning", 0)), suggestions=int(counts.get("suggestion", 0)))


def database_view(summary: dict | None) -> schemas.DatabaseReviewView | None:
    """The database specialist's stored summary as the API shows it; None when there is none or it does not validate (never raises)."""
    if not isinstance(summary, dict) or summary.get("state") not in ("none", "analysed"):
        return None
    try:
        files = summary.get("files") or {}
        counts = summary.get("counts") or {}
        return schemas.DatabaseReviewView(
            state=summary["state"], message=scrub(summary.get("message", "")) or "", dialect=str(summary.get("dialect", "unknown")),
            schema_files=list(files.get("schema", [])), migrations=list(files.get("migrations", [])), down_migrations=list(files.get("down_migrations", [])),
            tables=list(summary.get("tables", [])), indexes=list(summary.get("indexes", [])), models=list(summary.get("models", [])),
            confirmed=int(counts.get("confirmed", 0)), warnings=int(counts.get("warning", 0)), suggestions=int(counts.get("suggestion", 0)),
            not_checked=[scrub(x) or "" for x in summary.get("not_checked", [])], data_model=_data_model_check(summary.get("data_model")))
    except (ValueError, TypeError, AttributeError):   # pydantic's ValidationError is a ValueError
        return None


def _scrub_json(value):
    if isinstance(value, str):
        return scrub(value) or ""
    if isinstance(value, list):
        return [_scrub_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _scrub_json(v) for k, v in value.items()}
    return value


def message_views(context: ProjectContext | None) -> list[schemas.MessageView]:
    if context is None:
        return []
    return [schemas.MessageView(id=m.id, sender=m.sender, recipient=m.recipient, kind=m.kind, task_id=m.task_id, time=m.time,
                                summary=scrub(m.summary) or "", payload=_scrub_json(m.payload), status=m.status, event=m.event,
                                parent=m.parent, refs=m.refs, direct=is_direct(m)) for m in load_messages(context)]


def trace_view(context: ProjectContext, status: str) -> schemas.TraceView:
    data = message_trace(context)
    steps = [schemas.TraceStepView(**{**s, "title": scrub(s["title"]) or "", "reason": scrub(s["reason"]) or ""}) for s in data["steps"]]
    return schemas.TraceView(run_id=context.run_id, status=status, steps=steps, decisions=data["decisions"])


def task_views(context: ProjectContext | None) -> list[schemas.TaskView]:
    return [] if context is None else [schemas.TaskView(**{**t, "title": scrub(t["title"]) or ""}) for t in message_tasks(context)]


def handoff_views(context: ProjectContext | None) -> list[schemas.HandoffView]:
    return [] if context is None else [schemas.HandoffView(**h) for h in message_handoffs(context)]


def agent_state_views(context: ProjectContext | None, live: bool | None = None) -> list[schemas.AgentRunState]:
    if context is None:
        return []
    return [schemas.AgentRunState(**{**s, "detail": scrub(s["detail"]) or ""}) for s in run_states(context, live)]


def test_report_view(context: ProjectContext | None) -> schemas.TestReportView | None:
    report = None if context is None else load_test_report(context.notes.get(TEST_KEY))
    if report is None:
        return None
    counts = report.counts()
    sandbox = None if report.sandbox is None else f"{report.sandbox.get('engine', '')}: {report.sandbox.get('image', '')}"
    return schemas.TestReportView(
        status=report.status, reason=scrub(report.reason) or "", executed=report.executed, framework=report.framework,
        command=list(report.command), passed=counts["passed"], failed=counts["failed"], skipped=counts["skipped"],
        errors=counts["error"], unexecuted=counts["unexecuted"], exit_code=report.exit_code, duration_s=report.duration_s,
        tests=[schemas.TestCaseView(id=t.id, outcome=t.outcome, message=scrub(t.message) or "") for t in report.tests],
        stdout_tail=scrub(report.stdout_tail) or "", stderr_tail=scrub(report.stderr_tail) or "", sandbox=sandbox,
        not_verified=[scrub(x) or "" for x in report.not_verified])


def generation_view(context: ProjectContext | None) -> schemas.GenerationView | None:
    if context is None:
        return None
    strategy = context.notes.get("developer_strategy")
    validation = validation_view(context)
    if strategy is None and validation is None and context.notes.get(STRATEGY_REQUESTED_KEY) is None:
        return None
    return schemas.GenerationView(
        strategy=strategy, requested=context.notes.get(STRATEGY_REQUESTED_KEY),
        fell_back_to_template=bool(strategy and strategy.startswith("template (fallback")), validation=validation)


def generation_choice(context: ProjectContext, plan_preview: DevelopmentPreview) -> schemas.GenerationChoice | None:
    spec = architecture_from_context(context)
    if spec is None:
        return None
    fits = plan_preview.template is not None
    return schemas.GenerationChoice(
        template_fits=fits, recommended="template" if fits else "generated", file_count=len(spec.files),
        summary=scrub(f"{spec.app_type.replace('_', ' ')}: {spec.summary}") or "")


# ------------------------------------------------------------------ run view

def synthesize_result(context: ProjectContext, snapshot: RunResult | None) -> RunResult:
    """A minimal RunResult for progress_steps (it only reads the brief and the plan). Run time and the Manager log
    are NOT invented: they come from a history snapshot when there is one."""
    return RunResult(requirement=context.requirement, started_at=context.created_at,
                     duration_ms=snapshot.duration_ms if snapshot else 0.0,
                     stages=[], log=[], brief=context.brief, plan=context.plan, run_id=context.run_id)


def describe_failure(context: ProjectContext) -> tuple[str | None, str | None]:  # DUPLICATED (workflow.start_project)
    failed = next((e for e in context.events if e.status == FAILED and e.agent in ("Manager", "Planner")
                   and e.action != "Build plan with local AI model"), None)
    if failed is None:
        return None, None
    if failed.agent == "Manager":
        return scrub(failed.detail), None
    return "Something went wrong while generating the plan.", scrub(failed.detail)


def developer_error(context: ProjectContext) -> str | None:
    event = next((e for e in reversed(context.events) if e.agent == "Developer"), None)
    return scrub(event.detail) if event is not None and event.status == FAILED else None


def plan_view(plan) -> schemas.PlanView | None:
    if plan is None:
        return None
    numbered = list(enumerate(plan.steps, start=1))
    phases = [schemas.PhaseView(name=name, step_numbers=[n for n, step in numbered if step.phase == name])
              for name in group_by_phase(plan.steps)]
    steps = [schemas.PlanStepView(number=n, phase=s.phase, description=s.description,
                                  origin=step_origin(s, plan.planner_name)) for n, s in numbered]
    return schemas.PlanView(planner_name=plan.planner_name, ai_generated=plan.planner_name != RuleBasedPlanner.name,
                            steps=steps, phases=phases)


def run_view(*, source: str, result: RunResult, context: ProjectContext | None, context_state: str,
             folder_valid: bool, entry_id: str | None = None, snapshot: RunResult | None = None,
             workspace_exists: bool = False, workspace_display: str | None = None) -> schemas.RunView:
    """The one response model for a stored run (source "run") and a history snapshot (source "snapshot").

    `snapshot` supplies the run time and Manager log for a stored run; for source "snapshot" it is `result`."""
    has_snapshot = snapshot is not None
    plan_preview = preview(context) if context is not None and context.brief is not None \
        and context.plan is not None else None
    if source == "run":
        error, error_details = describe_failure(context)
    else:
        error, error_details = scrub(result.error), scrub(result.error_details)

    # The review and test reports are shown through their own typed, scrubbed views (review, tests), not as raw JSON text.
    notes = {key: scrub(value) for key, value in (context.notes if context else {}).items() if key not in (REVIEW_KEY, TEST_KEY, MESSAGES_KEY, PLAN_KEY, DOC_KEY, "documentation_sections")}
    fallback = notes.get("planner_fallback") or scrub(snapshot.fallback_reason if snapshot else None)
    workspace = None
    if context is not None and folder_valid and workspace_display is not None:
        workspace = schemas.WorkspaceInfo(display_path=workspace_display, exists=workspace_exists)
    plan = plan_view(result.plan)
    return schemas.RunView(
        source=source, run_id=context.run_id if context else result.run_id, entry_id=entry_id,
        context_state=context_state, status=context.status if context else None,
        requirement=result.requirement, started_at=result.started_at,
        duration_ms=snapshot.duration_ms if has_snapshot else None,
        ok=result.plan is not None, error=error, error_details=error_details,
        developer_error=developer_error(context) if context else None,
        brief=None if result.brief is None else schemas.Brief(
            requirement=result.brief.requirement, features=feature_refs(result.brief.features)),
        plan=plan, ai_generated=bool(plan and plan.ai_generated), fallback_reason=fallback,
        project_type=context.project_type if context else None, template_title=notes.get("developer_template"),
        project_id=project_id_of(context) if context else None, task_sequence=task_sequence_of(context) if context else None,
        task_title=scrub(task_title_of(context)) if context else None,
        analysis=analysis_view(context),
        progress=[schemas.ProgressStepView(title=s.title, status=s.status, detail=s.detail)
                  for s in progress_steps(result, context)],
        events=None if context is None else [
            schemas.EventView(time=e.time, agent=e.agent, action=e.action, status=e.status, detail=scrub(e.detail) or "",
                              duration_ms=e.duration_ms) for e in context.events],
        approvals=[] if context is None else [
            schemas.ApprovalView(checkpoint=a.checkpoint, decision=a.decision, time=a.time, note=scrub(a.note) or "",
                                 choice=a.choice) for a in context.approvals],
        notes=notes, files=[] if context is None else file_infos(context),
        workspace=workspace,
        actions=compute_actions(context, plan_preview, folder_valid, has_run_id=bool(result.run_id)),
        warnings=[] if context is None else [scrub(w) or "" for w in context.load_warnings],
        architecture=architecture_view(context), generation=generation_view(context),
        review=review_view(context), tests=test_report_view(context),
        messages=message_views(context), tasks=task_views(context), agent_states=agent_state_views(context), handoffs=handoff_views(context),
        documentation=scrub(context.notes.get(DOC_KEY)) if context else None, revisions=int((context.notes.get("revision_count") or 0) if context else 0),
        stages=None if context is not None or source == "run" else
        [schemas.StageView(agent=s.agent, title=s.title, status=s.status, detail=scrub(s.detail) or "")
         for s in result.stages],
        manager_log=[scrub(line) or "" for line in snapshot.log] if has_snapshot else None,
    )


# ------------------------------------------------------------------ checkpoint preview

def _override_consequences(forced: DevelopmentPreview, title: str) -> list[str]:  # DUPLICATED (app.py render_override)
    lines = [f"The project will be a {title}, whatever the requirement asks for."]
    if forced.choice.unsupported:
        names = ", ".join(FEATURE_LABELS.get(f, f) for f in forced.choice.unsupported)
        lines.append(f"These requested features will not be built: {names}.")
    if forced.uncovered_steps:
        lines.append(f"Plan steps {', '.join(map(str, forced.uncovered_steps))} will have no file.")
    lines.append("The run is recorded as an explicit override in the activity log.")
    return lines


class InvalidOverride(ValueError):
    pass


def checkpoint_preview(context: ProjectContext, folder_valid: bool, override: str | None) -> schemas.CheckpointPreview:
    """Checkpoint A as it would be shown: a pure function of the loaded run (nothing is written or changed)."""
    if context.brief is None or context.plan is None:
        return schemas.CheckpointPreview(
            run_id=context.run_id, available=False, reason="This run has no plan to preview.", status=context.status,
            awaiting_approval=False, template=None, fit=None, planned_files=[], uncovered_steps=[], candidates=[],
            override=None, actions=compute_actions(context, None, folder_valid))
    awaiting = context.status == AWAITING_APPROVAL
    plan_preview = preview(context, None if awaiting else approved_override(context))
    choice = plan_preview.choice
    override_preview = None
    if override:
        keys = {t.key: t for t in choice.candidates}
        if choice.template is not None or override not in keys:
            raise InvalidOverride("That template cannot be chosen for this requirement.")
        override_preview = schemas.OverridePreview(
            key=override, title=keys[override].title,
            consequences=_override_consequences(preview(context, override), keys[override].title))
    return schemas.CheckpointPreview(
        run_id=context.run_id, available=True, reason=None, status=context.status, awaiting_approval=awaiting,
        template=None if plan_preview.template is None else template_info(plan_preview.template),
        fit=schemas.FitInfo(status=choice.status, reason=scrub(choice.reason) or "", badge=fit_badge(plan_preview),
                            evidence=list(choice.evidence), hints=list(choice.hints),
                            supported=feature_refs(choice.supported), unsupported=feature_refs(choice.unsupported)),
        planned_files=[schemas.PlannedFile(path=p, covers=list(plan_preview.covers.get(p, [])))
                       for p in plan_preview.files],
        uncovered_steps=list(plan_preview.uncovered_steps),
        candidates=[template_info(t) for t in choice.candidates],
        override=override_preview, actions=compute_actions(context, plan_preview, folder_valid),
        generation=generation_choice(context, plan_preview))
