from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response

from aether.config import planner_setting
from aether_api import API_PREFIX, schemas
from aether_api.decisions import approve_run, cancel_run, load_run_view, reject_run
from aether_api.deps import get_jobs, get_repository
from aether_api.jobs import JobRegistry
from aether_api.planning import start_planning
from aether_api.presenters import checkpoint_preview, trace_view
from aether_api.repository import RunRepository, RunsFolderInvalid
from aether_api.snapshot_view import snapshot_context_view
from aether_api.routers import ERRORS, WRITE_ERRORS

router = APIRouter(tags=["runs"])
RunId = Path(min_length=1, max_length=64, description="The run id (letters and digits).")


@router.post("/runs", status_code=202, response_model=schemas.RunAccepted, responses=WRITE_ERRORS, operation_id="createRun")
def create_run(body: schemas.CreateRunRequest, request: Request, response: Response,
               idempotency_key: str | None = Header(
                   None, alias="Idempotency-Key", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
                   description="Optional. The same key with the same body returns the same job instead of starting another."),
               repository: RunRepository = Depends(get_repository),
               jobs: JobRegistry = Depends(get_jobs)) -> schemas.RunAccepted:
    """Start planning a requirement in the background and return at once (202) with the job to poll. The run id is
    included as soon as the Manager has saved the run (before the planner finishes); if that takes longer than a couple of
    seconds it is null here and appears on `GET /jobs/{job_id}`. Nothing is approved or written to a project: the run
    stops at Checkpoint A."""
    folder = repository.runs_folder()
    if not folder.valid:
        raise RunsFolderInvalid()
    try:
        planner = body.planner or planner_setting()
    except ValueError:  # an invalid AETHER_PLANNER: the rule-based planner, as GET /config reports
        planner = "rule"
    job, replayed, assignment = start_planning(jobs, folder.root, body.requirement, planner, idempotency_key, body.build_method,
                                               getattr(request.app.state, "code_provider", None), body.project_id, body.new_project,
                                               getattr(request.app.state, "understanding_provider", None))
    status_url = f"{API_PREFIX}/jobs/{job.job_id}"
    response.headers["Location"] = status_url
    response.headers["Cache-Control"] = "no-store"
    if replayed:
        response.headers["Idempotent-Replay"] = "true"
    return schemas.RunAccepted(
        run_id=job.run_id, job_id=job.job_id, kind=job.kind, state=job.state, status_url=status_url,
        run_url=None if job.run_id is None else f"{API_PREFIX}/runs/{job.run_id}", instance_id=jobs.instance_id,
        project_id=None if assignment is None else assignment.project.project_id,
        project_name=None if assignment is None else assignment.project.name,
        project_created=None if assignment is None else assignment.is_new,
        task_sequence=None if assignment is None else assignment.sequence)


@router.get("/runs/{run_id}", response_model=schemas.RunView, responses=ERRORS, operation_id="getRun")
def get_run(run_id: str = RunId, repository: RunRepository = Depends(get_repository),
            jobs: JobRegistry = Depends(get_jobs)) -> schemas.RunView:
    """A stored run: status, plan, progress, activity, approvals, files and what Checkpoint A would allow.
    A failed or cancelled run is returned as run state (status), not as an error."""
    return load_run_view(repository, jobs, run_id)  # 404/422/503 happen first; adds active_job, stale, approval_pending_resume


@router.get("/runs/{run_id}/trace", response_model=schemas.TraceView, responses=ERRORS, operation_id="getRunTrace")
def get_run_trace(run_id: str = RunId, repository: RunRepository = Depends(get_repository)) -> schemas.TraceView:
    """The run's communication trace: each task the Manager assigned (why, with what, how it ended, what was raised, what caused
    it) and the decisions that are not tied to a task. Read from the run's own messages and events; reading it changes nothing.
    A run saved before messages were recorded gives an empty trace."""
    context = repository.load_run(run_id)  # 404 / 422 / 503 as for GET /runs/{id}
    return trace_view(context, context.status)


@router.get("/runs/{run_id}/snapshot-context", response_model=schemas.SnapshotContext, responses=ERRORS, operation_id="getRunSnapshotContext")
def get_run_snapshot_context(run_id: str = RunId, repository: RunRepository = Depends(get_repository)) -> schemas.SnapshotContext:
    """What AETHER used for an existing-project request: the accepted snapshot this run is pinned to (run, project and snapshot ids), the files of it
    most relevant to the request and, for a request to explain the project, the answer, every statement labelled observed or inferred with the file
    that supports it. Read-only: the snapshot is verified against its manifest and nothing is read from the original folder. 404 when the run is not
    tied to a snapshot."""
    context = repository.load_run(run_id)  # 404 / 422 / 503 as for GET /runs/{id}
    return snapshot_context_view(context, repository.runs_folder().root)


@router.post("/runs/{run_id}/approve", status_code=202, response_model=schemas.ApproveAccepted, responses=WRITE_ERRORS,
             operation_id="approveRun")
def approve_run_endpoint(body: schemas.ApproveRequest, request: Request, response: Response, run_id: str = RunId,
                         idempotency_key: str | None = Header(
                             None, alias="Idempotency-Key", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
                             description="Optional. The same key with the same body returns the same job."),
                         repository: RunRepository = Depends(get_repository),
                         jobs: JobRegistry = Depends(get_jobs)) -> schemas.ApproveAccepted:
    """Approve the plan at Checkpoint A and start the Developer in the background. The approval is recorded and the run's
    lock is handed to the job, so a second window cannot decide the same run. Poll `job.status_url`; when it has
    succeeded, `GET /runs/{run_id}` has the files. A run whose approval was recorded but whose Developer did not finish
    (`approval_pending_resume`) is resumed by approving again; the approval is never recorded twice."""
    view, job, replayed = approve_run(jobs, repository, run_id, body, idempotency_key,
                                      getattr(request.app.state, "code_provider", None))
    status_url = f"{API_PREFIX}/jobs/{job.job_id}"
    response.headers["Location"] = status_url
    response.headers["Cache-Control"] = "no-store"
    if replayed:
        response.headers["Idempotent-Replay"] = "true"
    return schemas.ApproveAccepted(
        run=view, job=schemas.JobSummary(job_id=job.job_id, kind=job.kind, state=job.state, status_url=status_url),
        instance_id=jobs.instance_id)


@router.post("/runs/{run_id}/reject", response_model=schemas.RunView, responses=WRITE_ERRORS, operation_id="rejectRun")
def reject_run_endpoint(body: schemas.RejectRequest, response: Response, run_id: str = RunId,
                        repository: RunRepository = Depends(get_repository),
                        jobs: JobRegistry = Depends(get_jobs)) -> schemas.RunView:
    """Reject the plan at Checkpoint A: the decision and note are recorded and the run is cancelled. Nothing is generated.
    It answers at once with the cancelled run (no job: nothing long runs)."""
    response.headers["Cache-Control"] = "no-store"
    return reject_run(jobs, repository, run_id, body.note)


@router.post("/runs/{run_id}/cancel", status_code=202, response_model=schemas.CancelAccepted, responses=WRITE_ERRORS, operation_id="cancelRun")
def cancel_run_endpoint(response: Response, run_id: str = RunId, repository: RunRepository = Depends(get_repository),
                        jobs: JobRegistry = Depends(get_jobs)) -> schemas.CancelAccepted:
    """Stop the operation that is running on this run (planning, or the agents after approval). A model call in flight is cut off at the connection, no retry or correction
    starts after it, and no edit is applied, tested or promoted. 409 `not_running` when nothing is running; a run waiting for approval is rejected with /reject instead."""
    response.headers["Cache-Control"] = "no-store"
    return cancel_run(jobs, repository, run_id)


@router.get("/runs/{run_id}/checkpoint", response_model=schemas.CheckpointPreview, responses=ERRORS,
            operation_id="getCheckpointPreview")
def get_checkpoint(run_id: str = RunId,
                   override: str | None = Query(None, max_length=64,
                                                description="Preview the consequences of building this template anyway."),
                   repository: RunRepository = Depends(get_repository)) -> schemas.CheckpointPreview:
    """Checkpoint A as it would be shown. A preview only: it never approves, rejects, resumes or changes a run."""
    context = repository.load_run(run_id)
    return checkpoint_preview(context, repository.runs_folder().valid, override)
