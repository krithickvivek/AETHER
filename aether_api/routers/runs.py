from fastapi import APIRouter, Depends, Header, Path, Query, Response

from aether.config import planner_setting
from aether_api import API_PREFIX, schemas
from aether_api.deps import get_jobs, get_repository
from aether_api.jobs import JobRegistry
from aether_api.planning import start_planning
from aether_api.presenters import checkpoint_preview, display_path, run_view, synthesize_result
from aether_api.repository import RunRepository, RunsFolderInvalid
from aether_api.routers import ERRORS, WRITE_ERRORS

router = APIRouter(tags=["runs"])
RunId = Path(min_length=1, max_length=64, description="The run id (letters and digits).")


@router.post("/runs", status_code=202, response_model=schemas.RunAccepted, responses=WRITE_ERRORS, operation_id="createRun")
def create_run(body: schemas.CreateRunRequest, response: Response,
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
    job, replayed = start_planning(jobs, folder.root, body.requirement, planner, idempotency_key)
    status_url = f"{API_PREFIX}/jobs/{job.job_id}"
    response.headers["Location"] = status_url
    response.headers["Cache-Control"] = "no-store"
    if replayed:
        response.headers["Idempotent-Replay"] = "true"
    return schemas.RunAccepted(
        run_id=job.run_id, job_id=job.job_id, kind=job.kind, state=job.state, status_url=status_url,
        run_url=None if job.run_id is None else f"{API_PREFIX}/runs/{job.run_id}", instance_id=jobs.instance_id)


@router.get("/runs/{run_id}", response_model=schemas.RunView, responses=ERRORS, operation_id="getRun")
def get_run(run_id: str = RunId, repository: RunRepository = Depends(get_repository)) -> schemas.RunView:
    """A stored run: status, plan, progress, activity, approvals, files and what Checkpoint A would allow.
    A failed or cancelled run is returned as run state (status), not as an error."""
    context = repository.load_run(run_id)  # 404/422/503 happen here, before anything else is touched
    snapshot = repository.snapshot_for_run(run_id)  # run time and Manager log live only in history
    folder = repository.runs_folder()
    workspace_display = display_path(folder.root / context.run_id / "workspace") if folder.valid else None
    return run_view(source="run", result=synthesize_result(context, snapshot), context=context, context_state="ok",
                    folder_valid=folder.valid, snapshot=snapshot,
                    workspace_exists=repository.workspace_exists(context.run_id), workspace_display=workspace_display)


@router.get("/runs/{run_id}/checkpoint", response_model=schemas.CheckpointPreview, responses=ERRORS,
            operation_id="getCheckpointPreview")
def get_checkpoint(run_id: str = RunId,
                   override: str | None = Query(None, max_length=64,
                                                description="Preview the consequences of building this template anyway."),
                   repository: RunRepository = Depends(get_repository)) -> schemas.CheckpointPreview:
    """Checkpoint A as it would be shown. A preview only: it never approves, rejects, resumes or changes a run."""
    context = repository.load_run(run_id)
    return checkpoint_preview(context, repository.runs_folder().valid, override)
