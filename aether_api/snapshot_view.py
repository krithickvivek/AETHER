"""The snapshot context of a pinned run, as an API view (read-only; never starts anything)."""

from aether import snapshot_context
from aether.capabilities import capability_of, stored_analysis
from aether.context import ProjectContext
from aether.ingestion import IngestionError
from aether.projects import ProjectNotFound, ProjectStore, project_id_of
from aether.snapshot_context import stored_pin
from aether_api import schemas
from aether_api.presenters import scrub


def _scrubbed(value):
    if isinstance(value, str):
        return scrub(value) or ""
    if isinstance(value, list):
        return [_scrubbed(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrubbed(v) for k, v in value.items()}
    return value


def snapshot_context_view(context: ProjectContext, runs_root) -> schemas.SnapshotContext:
    """The grounded context of a run that is pinned to a snapshot (read-only). Every check here is an isolation check: the run's own project must
    own the pinned snapshot, the stored manifest must name that project, and the stored files must still match it. Any failure refuses (nothing is
    answered and nothing falls back to the original folder). Raises IngestionError (404 no snapshot for this run) or SnapshotError (422)."""
    pin = stored_pin(context)
    analysis = stored_analysis(context)
    if pin is None or analysis is None:
        raise IngestionError("no_snapshot_context", "This run is not tied to a project snapshot, so there is no snapshot context to show.", status=404)
    if pin.project_id != project_id_of(context):
        raise IngestionError("snapshot_project_mismatch", "This run's snapshot belongs to a different project, so it is not used.", status=422)
    try:
        project = ProjectStore(runs_root).load(pin.project_id)
    except ProjectNotFound:
        raise IngestionError("snapshot_project_mismatch", "This run's project no longer exists, so its snapshot is not used.", status=422) from None
    if pin.snapshot_id not in project.snapshot_ids:
        raise IngestionError("snapshot_project_mismatch", "This snapshot is not one of this project's snapshots, so it is not used.", status=422)
    capability = capability_of(context, analysis)
    result = snapshot_context.build_context(runs_root, pin, context.requirement, analysis.intent, capability.answerable, capability.analysis_kind)
    result = _scrubbed(result)
    return schemas.SnapshotContext(
        run_id=context.run_id, project_id=pin.project_id, snapshot_id=pin.snapshot_id, manifest_hash=result["manifest_hash"], intent=analysis.intent,
        answerable=capability.answerable, mode=result["mode"], answer=result["answer"], relevant_files=result["relevant_files"], limitations=result["limitations"],
        matched_terms=result["matched_terms"], integrity=result["integrity"])
