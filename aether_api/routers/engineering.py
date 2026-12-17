"""Engineering on an imported project (Mission 2.9): read what an engineering run did, and decide whether its reviewed changes are promoted.

GET  /runs/{id}/engineering            the plan, diff, test results, review and promotion state, from the run's record
POST /runs/{id}/engineering/promotion  the user's explicit decision: approve (copies the reviewed files into the project workspace, with a backup) or reject
POST /runs/{id}/engineering/rollback   restore what a promotion replaced

The decision is enforced here, not in the page: promotion is refused unless the run finished, the review has no blocking findings, no test regressed, the
working copy still matches what was reviewed, and (without a passing test result) the caller acknowledged that the change is unverified."""

from fastapi import APIRouter, Depends, Path

from aether.context import COMPLETED, RunStore
from aether.engineering import ROUTES, EngineeringError, promote, reject, rollback
from aether.messages import send
from aether.runlock import RunLockBusy, RunLockUnavailable, acquire_run_lock
from aether.snapshot_context import stored_pin
from aether_api import repository as repo
from aether_api import schemas
from aether_api.decisions import _check_project_slot
from aether_api.deps import get_jobs, get_repository
from aether_api.engineering_view import build_view
from aether_api.jobs import JobRegistry, RunBusy
from aether_api.repository import RunRepository
from aether_api.routers import ERRORS, WRITE_ERRORS

router = APIRouter(tags=["engineering"])
RunId = Path(min_length=1, max_length=64, description="The run id (letters and digits).")


def _root(repository: RunRepository):
    folder = repository.runs_folder()
    if not folder.valid:
        raise repo.RunsFolderInvalid()
    return folder.root


def _engineering_run(repository: RunRepository, run_id: str):
    context = repository.load_run(run_id)
    if stored_pin(context) is None or context.brief is None or context.brief.capability.get("route") not in ROUTES:
        raise EngineeringError("no_engineering", "This run is not an engineering run.", 404)
    return context


@router.get("/runs/{run_id}/engineering", response_model=schemas.EngineeringView, responses=ERRORS, operation_id="getEngineering")
def get_engineering(run_id: str = RunId, repository: RunRepository = Depends(get_repository)) -> schemas.EngineeringView:
    """The engineering run's plan (before approval), then its diff, test results, review and promotion state, all from its saved record."""
    context = _engineering_run(repository, run_id)
    return build_view(_root(repository), context)


def _guard(repository: RunRepository, jobs: JobRegistry, run_id: str):
    root = _root(repository)
    context = _engineering_run(repository, run_id)
    active = jobs.active_job_for_run(run_id)
    if active is not None:
        raise RunBusy(active.job_id)
    _check_project_slot(jobs, RunStore(root), context)   # one task modifies a project at a time: promotion changes the project too
    if context.status != COMPLETED:
        raise EngineeringError("run_not_finished", "The run has not finished, so its changes cannot be promoted yet.", 409)
    return root, context


def _record_decision(root, context, checkpoint: str, decision: str, summary: str, note: str, files: list[str]) -> None:
    """Put the user's decision on the run's own record (the same events and messages the Orchestrator, rooms and Studio read)."""
    store = RunStore(root)
    try:
        lease = acquire_run_lock(store, context.run_id, 5, owner="engineering")
    except RunLockBusy as error:
        raise RunBusy(None) from error
    except RunLockUnavailable as error:
        raise repo.StorageUnavailable() from error
    try:
        fresh = store.load(context.run_id)
        if checkpoint == "P" and decision in ("approved", "rejected"):
            from aether.context import Approval, now
            fresh.approvals.append(Approval("P", decision, now(), note, ""))
        fresh.record("User", summary, "done" if decision != "rejected" else "failed", note or decision)
        send(fresh, "User", "Manager", "approval", summary, payload={"checkpoint": checkpoint, "decision": decision, "note": note, "files": files[:20]}, status=decision,
             event=len(fresh.events) - 1)
        store.save(fresh)
    except OSError as error:
        raise repo.StorageUnavailable() from error
    finally:
        lease.release()


@router.post("/runs/{run_id}/engineering/promotion", response_model=schemas.EngineeringView, responses=WRITE_ERRORS, operation_id="decideEngineeringPromotion")
def decide_promotion(body: schemas.PromotionRequest, run_id: str = RunId, repository: RunRepository = Depends(get_repository),
                     jobs: JobRegistry = Depends(get_jobs)) -> schemas.EngineeringView:
    """Approve or reject promoting the run's reviewed changes into the project workspace. Approval is refused unless the evidence allows it."""
    root, context = _guard(repository, jobs, run_id)
    project_id = stored_pin(context).project_id
    if body.decision == "approve":
        record = promote(root, project_id, run_id, acknowledge_unverified=body.acknowledge_unverified, note=body.note)
        _record_decision(root, context, "P", "approved", "Promotion approved", body.note, record["promotion"]["files"])
    else:
        reject(root, project_id, run_id, body.note)
        _record_decision(root, context, "P", "rejected", "Promotion rejected", body.note, [])
    return build_view(root, repository.load_run(run_id))


@router.post("/runs/{run_id}/engineering/rollback", response_model=schemas.EngineeringView, responses=WRITE_ERRORS, operation_id="rollbackEngineeringPromotion")
def rollback_promotion(body: schemas.RollbackRequest, run_id: str = RunId, repository: RunRepository = Depends(get_repository),
                       jobs: JobRegistry = Depends(get_jobs)) -> schemas.EngineeringView:
    """Restore the project workspace files the promotion replaced. Refused if any of them changed again since."""
    root, context = _guard(repository, jobs, run_id)
    record = rollback(root, stored_pin(context).project_id, run_id, body.note)
    _record_decision(root, context, "P", "rolled_back", "Promotion rolled back", body.note, record["promotion"].get("files", []))
    return build_view(root, repository.load_run(run_id))
