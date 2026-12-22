"""Read a run's stored understanding and assess it against the current environment (read-only; never starts anything)."""

from typing import Optional

from aether.capabilities import block_for, capability_of, stored_analysis
from aether.context import ProjectContext
from aether.snapshot_context import stored_pin
from aether_api import schemas


def refusal_for(context: ProjectContext) -> Optional[str]:
    """Why this run must not be approved as a task, or None (the core guard, aether.capabilities.block_for)."""
    block = block_for(context)
    return None if block is None else block.message


def analysis_view(context: Optional[ProjectContext]) -> Optional[schemas.AnalysisView]:
    analysis = stored_analysis(context)
    if analysis is None:
        return None
    capability = capability_of(context, analysis)
    pin = stored_pin(context)
    return schemas.AnalysisView(
        intent=analysis.intent, confidence=analysis.confidence, evidence=analysis.evidence, target=analysis.target,
        artifacts=analysis.artifacts, features=analysis.features, requirements=analysis.requirements,
        languages=analysis.languages, assumptions=analysis.assumptions,
        open_questions=[schemas.OpenQuestionView(question=q.question, why=q.why, default=q.default) for q in analysis.open_questions],
        follow_up=schemas.FollowUpView(decision=analysis.follow_up.decision, project_id=analysis.follow_up.project_id,
                                       score=analysis.follow_up.score, evidence=analysis.follow_up.evidence),
        snapshot=None if pin is None else schemas.RunSnapshotRef(project_id=pin.project_id, snapshot_id=pin.snapshot_id, manifest_hash=pin.manifest_hash),
        capability=schemas.CapabilityView(
            executable=capability.executable, answerable=capability.answerable, analysis_kind=capability.analysis_kind, route=capability.route, limitation=capability.limitation,
            next_steps=capability.next_steps, caveats=capability.caveats,
            routes=[schemas.RouteView(key=r.key, label=r.label, available=r.available, reason=r.reason) for r in capability.routes]),
        refusal=refusal_for(context), source=analysis.source, model_opinion=analysis.model_opinion)
