"""Projects: the persistent groups a task belongs to (Mission 2.6), and existing-project ingestion (Checkpoint B).

A project is created automatically when a run is created (POST /runs), or from a local folder: POST /projects/import/preview reads the
folder (read only, nothing written) and describes what a snapshot would hold; POST /projects/import makes the snapshot the user accepted.
The two import routes are write-protected (Origin check, read-only mode) because they read the local disk on a web request's behalf."""

from fastapi import APIRouter, Depends, Path, Query, Request

from aether import conversation, ingestion
from aether.context import RunStore
from aether.projects import Project, ProjectStore, project_id_of, tasks_of
from aether_api import conversation_routing, ingest_view, schemas
from aether_api.deps import get_jobs, get_repository
from aether_api.jobs import JobRegistry
from aether_api.presenters import scrub
from aether_api.repository import RunRepository, RunsFolderInvalid
from aether_api.routers import ERRORS, WRITE_ERRORS

router = APIRouter(tags=["projects"])
ProjectId = Path(min_length=1, max_length=64, description="The project id (letters and digits).")


def _stores(repository: RunRepository) -> tuple[ProjectStore, RunStore]:
    folder = repository.runs_folder()
    if not folder.valid:
        raise RunsFolderInvalid()
    runs = RunStore(folder.root)
    return ProjectStore(runs), runs


def _summary(project: Project) -> schemas.ProjectSummary:
    return schemas.ProjectSummary(
        project_id=project.project_id, name=scrub(project.name) or "", name_source=project.name_source, status=project.status,
        origin=project.origin, description=scrub(project.description) or "", created_at=project.created_at,
        updated_at=project.updated_at, task_count=len(project.task_ids),
        latest_run_id=project.task_ids[-1] if project.task_ids else None,
        current_snapshot_id=project.current_snapshot, snapshot_count=len(project.snapshot_ids))


@router.get("/projects", response_model=schemas.ProjectsResponse, responses=ERRORS, operation_id="listProjects")
def list_projects(repository: RunRepository = Depends(get_repository)) -> schemas.ProjectsResponse:
    """Projects, most recently used first, and how many saved runs belong to none (runs made before projects existed)."""
    projects, runs = _stores(repository)
    listed = projects.list_projects()
    grouped = {run_id for project in listed for run_id in project.task_ids}
    ungrouped = 0
    for run_id in runs.list_runs():
        if run_id in grouped:
            continue
        try:
            owner = project_id_of(runs.load(run_id))
        except (OSError, ValueError):
            ungrouped += 1   # an unreadable run is not in any project either
            continue
        ungrouped += owner is None
    return schemas.ProjectsResponse(projects=[_summary(p) for p in listed], ungrouped_runs=ungrouped)


@router.get("/projects/{project_id}", response_model=schemas.ProjectView, responses=ERRORS, operation_id="getProject")
def get_project(project_id: str = ProjectId, repository: RunRepository = Depends(get_repository),
                jobs: JobRegistry = Depends(get_jobs)) -> schemas.ProjectView:
    """One project and its tasks (executions), oldest first, each read from its own run."""
    projects, runs = _stores(repository)
    project = projects.load(project_id)   # ProjectNotFound -> 404, ProjectUnreadable -> 422
    tasks, unreadable = tasks_of(project, runs)
    active = next((t["run_id"] for t in tasks
                   if (job := jobs.active_job_for_run(t["run_id"])) is not None and job.kind == "approve"), None)
    return schemas.ProjectView(
        **_summary(project).model_dump(),
        tasks=[schemas.ProjectTaskView(**{**t, "title": scrub(t["title"]) or ""}) for t in tasks],
        unreadable_tasks=unreadable, active_run_id=active)


# ------------------------------------------------------------------ existing-project ingestion

def _limits(body_limits) -> ingestion.Limits:
    return ingestion.resolve_limits(**(body_limits.model_dump() if body_limits is not None else {}))


@router.post("/projects/import/preview", response_model=schemas.ImportPreview, responses=WRITE_ERRORS, operation_id="previewImport")
def preview_import(body: schemas.ImportPreviewRequest, repository: RunRepository = Depends(get_repository)) -> schemas.ImportPreview:
    """Read a local folder (read only: nothing in it is changed, executed, imported or installed, and nothing is written anywhere) and
    describe what a snapshot of it would hold: counts, what was excluded and why, limit violations and a summary of the project.
    Returns a single-use token; accepting needs it."""
    state = repository.runs_folder()
    limits = _limits(body.limits)
    with ingestion.IngestionSlot():
        root = ingestion.validate_root(body.path, state.root if state.valid else None)
        result = ingestion.scan(root, limits)
        summary = ingestion.summarise_scan(ingestion.MemoryReader(result), result, limits) if result.files and not result.violations else None
        token = ingestion.TOKENS.issue(result, limits) if summary and result.project_root_ok else None
        existing = None
        if state.valid:
            existing = next((p.project_id for p in ProjectStore(state.root).list_projects() if p.import_info.get("source_hash") == result.source_hash), None)
        return ingest_view.preview_view(result, limits, summary, token, existing)


@router.post("/projects/import", response_model=schemas.ImportResult, status_code=201, responses=WRITE_ERRORS, operation_id="importProject")
def import_project(body: schemas.ImportRequest, repository: RunRepository = Depends(get_repository)) -> schemas.ImportResult:
    """Accept a previewed folder: copy its included files (byte for byte, read only, hashed) into a snapshot, summarise the snapshot, and
    record it on a new project (or the named imported project). Refused if the folder changed since the preview, violates a limit, or is not
    a project. The original folder is never modified."""
    state = repository.runs_folder()
    if not state.valid:
        raise RunsFolderInvalid()
    limits = _limits(body.limits)
    with ingestion.IngestionSlot():
        root = ingestion.validate_root(body.path, state.root)
        project, manifest, summary, created = ingestion.accept_import(state.root, root, limits, body.preview_token, name=body.name, project_id=body.project_id)
    return schemas.ImportResult(project_id=project.project_id, project_name=scrub(project.name) or "", created=created,
                                snapshot=ingest_view.brief_view(manifest, True), counts=ingest_view.manifest_counts(manifest),
                                summary=ingest_view.summary_view(summary))


def _snapshot_store(repository: RunRepository) -> tuple[ProjectStore, ingestion.SnapshotStore]:
    projects, _ = _stores(repository)
    return projects, ingestion.SnapshotStore(projects.root)


@router.get("/projects/{project_id}/snapshots", response_model=schemas.SnapshotsResponse, responses=ERRORS, operation_id="listSnapshots")
def list_snapshots(project_id: str = ProjectId, repository: RunRepository = Depends(get_repository)) -> schemas.SnapshotsResponse:
    """The project's accepted snapshots, newest first. A snapshot whose manifest is damaged is skipped here and reports 422 on its own page."""
    projects, store = _snapshot_store(repository)
    project = projects.load(project_id)
    briefs = []
    for snapshot_id in reversed(project.snapshot_ids):
        try:
            briefs.append(ingest_view.brief_view(store.load_manifest(project_id, snapshot_id), snapshot_id == project.current_snapshot))
        except ingestion.SnapshotError:
            continue
    return schemas.SnapshotsResponse(project_id=project_id, current_snapshot_id=project.current_snapshot, snapshots=briefs)


@router.get("/projects/{project_id}/snapshots/{snapshot_id}", response_model=schemas.SnapshotDetail, responses=ERRORS, operation_id="getSnapshot")
def get_snapshot(project_id: str = ProjectId, snapshot_id: str = Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9]+$"),
                 repository: RunRepository = Depends(get_repository)) -> schemas.SnapshotDetail:
    """One accepted snapshot: its summary, counts, exclusions, included-file manifest (path, size, SHA-256) and an integrity check that
    re-hashes every stored file against the manifest."""
    projects, store = _snapshot_store(repository)
    project = projects.load(project_id)
    if snapshot_id not in project.snapshot_ids:
        raise ingestion.SnapshotNotFound("There is no such snapshot.")
    manifest = store.load_manifest(project_id, snapshot_id)
    return ingest_view.detail_view(project_id, manifest, store.load_summary(project_id, snapshot_id), store.verify(project_id, snapshot_id),
                                   snapshot_id == project.current_snapshot)


# ------------------------------------------------------------------ the project's conversation and rooms (Mission 2.7)

def _item(i: conversation.FeedItem) -> schemas.ConversationItem:
    return schemas.ConversationItem(**{**i.__dict__, "summary": scrub(i.summary) or "", "detail": scrub(i.detail) or ""})


def _entry_item(e: conversation.Entry, sequence: int | None) -> schemas.ConversationItem:
    return schemas.ConversationItem(
        key=f"{e.time}|project|{e.run_id or ''}|{e.id:08d}", time=e.time, source="project", project_id=e.project_id, run_id=e.run_id, task_sequence=sequence,
        room=e.room, sender=e.sender, recipient=e.recipient, kind=e.kind, summary=scrub(e.summary) or "", status=e.status, message_id=e.id, parent=e.reply_to,
        task_id="", direct=False, event_index=None, detail="")


@router.get("/projects/{project_id}/conversation", response_model=schemas.ConversationResponse, responses=ERRORS, operation_id="getProjectConversation")
def get_conversation(project_id: str = ProjectId, room: schemas.RoomName = Query("general", description="The room to read; #general holds everything."),
                     after: str | None = Query(None, max_length=120, description="The `key` of the last item seen; only newer items are returned."),
                     limit: int = Query(300, ge=1, le=1500), events: bool = Query(True, description="Include the runs' orchestration events."),
                     run_id: str | None = Query(None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9]+$", description="Only this task's (execution's) entries."),
                     repository: RunRepository = Depends(get_repository)) -> schemas.ConversationResponse:
    """The project's conversation, read from what was really recorded: each of its tasks' agent messages and orchestration events, and what the person and the
    Manager said to the project. Rooms are filters, not stores. Only this project's own tasks are read. Nothing is generated."""
    projects, runs = _stores(repository)
    items, unreadable, total = conversation.feed(projects, runs, project_id, room=room, after=after, limit=limit, events=events, run_id=run_id)
    counts = conversation.room_counts(projects, runs, project_id)
    return schemas.ConversationResponse(project_id=project_id, room=room, items=[_item(i) for i in items], next_after=items[-1].key if items else after,
                                        total=total, rooms=counts, unreadable_tasks=unreadable)


@router.post("/projects/{project_id}/messages", status_code=201, response_model=schemas.PostMessageResponse, responses=WRITE_ERRORS, operation_id="postProjectMessage")
def post_project_message(body: schemas.PostMessageRequest, request: Request, project_id: str = ProjectId, repository: RunRepository = Depends(get_repository),
                         jobs: JobRegistry = Depends(get_jobs)) -> schemas.PostMessageResponse:
    """Say something to the project. It is recorded, then handed to the Manager: a status question is answered from the project's stored tasks; anything else is
    planned as a new task of this project through the same flow as POST /runs (stopping at Checkpoint A). The Manager's reply, started or refused, is recorded
    with it. No agent reply is ever written here: agents speak only when their task runs."""
    folder = repository.runs_folder()
    if not folder.valid:
        raise RunsFolderInvalid()
    try:
        posted, reply = conversation_routing.post_message(jobs, folder.root, project_id, body.text, body.room, getattr(request.app.state, "code_provider", None),
                                                          getattr(request.app.state, "understanding_provider", None))
    except conversation.ConversationError:
        raise
    projects, _runs = _stores(repository)
    sequence = {r: i for i, r in enumerate(projects.load(project_id).task_ids, 1)}
    return schemas.PostMessageResponse(message=_entry_item(posted, None), reply=_entry_item(reply, sequence.get(reply.run_id or "")), run_id=reply.run_id)
