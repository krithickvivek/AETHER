"""The engineering record as an API view (Mission 2.9). Everything shown is read from the record or computed read-only from the snapshot."""

from pathlib import Path

from aether import changes
from aether.context import CANCELLED, FAILED
from aether.debugger import current_diagnosis
from aether.engineering import (
    ROUTES, EngineeringError, _test_state, build_report, load_record, plan_changes, plan_model, promotion_gate, starting_point,
)
from aether.snapshot_context import stored_pin
from aether_api import schemas
from aether_api.presenters import scrub


def _skipped(items: list) -> list[schemas.EngineeringSkipped]:
    return [schemas.EngineeringSkipped(path=str(i.get("path", "")), rule=str(i.get("rule", "")), line=int(i.get("line") or 0), reason=scrub(str(i.get("reason", ""))) or "")
            for i in items]


def _context_files(items: list) -> list[schemas.EngineeringContextFile]:
    return [schemas.EngineeringContextFile(path=str(i["path"]), role=str(i.get("role", "source")), reasons=[scrub(str(r)) or "" for r in i.get("reasons", [])]) for i in items]


def _attempts(items: list) -> list[schemas.EngineeringAttempt]:
    return [schemas.EngineeringAttempt(stage=str(a.get("stage", "propose")), round=int(a.get("round", 1)), outcome=a.get("outcome", "rejected"),
                                       problems=[scrub(str(p)) or "" for p in a.get("problems", [])], note=scrub(str(a.get("note", ""))) or "",
                                       excerpt=scrub(str(a.get("excerpt", ""))) or "") for a in items]


def _diagnosis(record: dict) -> list[schemas.EngineeringDiagnosis]:
    current = current_diagnosis(record) or {}
    out = []
    for item in current.get("items", []):
        location = item.get("location")
        out.append(schemas.EngineeringDiagnosis(
            test=str(item.get("test", "")), category=item.get("category", "unlocated"), confidence=item.get("confidence", "unlocated"),
            exception=str(item.get("exception", "")), summary=scrub(str(item.get("summary", ""))) or "",
            location=schemas.EngineeringDiagnosisLocation(path=str(location["path"]), line=int(location["line"]), function=str(location.get("function", "")),
                                                          change=location["change"]) if isinstance(location, dict) else None,
            suspects=[schemas.EngineeringSuspect(**{k: s[k] for k in ("path", "function", "start", "end", "depth", "change")}) for s in item.get("suspects", [])],
            excerpt=scrub(str(item.get("excerpt", ""))) or ""))
    return out


def _failure_reason(context) -> str:
    """Why a failed run stopped, from its own events: the failed agent and what it recorded (or that it recorded nothing)."""
    event = next((e for e in reversed(context.events) if e.status == FAILED and e.agent != "User"), None)
    if event is None:
        return "The run stopped before it finished."
    return f"The {event.agent} failed" + (f": {scrub(event.detail)}" if event.detail else " without recording a reason.")


def build_view(root: Path, context) -> schemas.EngineeringView:
    """The engineering record as a view. A run that FAILED (an agent stopped unexpectedly) is never presented as a plan or as promotable: the record can
    be half-written, so the view says the run failed, why, and that nothing from it can be promoted. (The promotion endpoint refuses it as well.)"""
    view = _view_from_record(root, context)
    if context.status == CANCELLED and view.promotion.allowed:   # stopped by the person after a change existed: never offer to promote it
        view.promotion.allowed, view.promotion.needs_acknowledgement = False, False
        view.promotion.blocked_reason = "The run was cancelled, so nothing from it can be promoted."
        return view
    if context.status != FAILED or view.phase in ("refused", "cancelled"):   # a refused or cancelled change already says so, with its own reason
        return view
    reason = _failure_reason(context)
    was_plan = view.plan_only
    view.phase, view.plan_only = "failed", False
    view.promotion.allowed, view.promotion.needs_acknowledgement = False, False
    view.promotion.blocked_reason = f"The run failed before it finished, so nothing from it can be promoted. {reason}"
    view.unresolved = [f"The run failed. {reason}", *view.unresolved]
    view.statements = ["Run: failed. " + reason + (" The model's edits, if any were made, were not completed, tested or reviewed as a whole." if not was_plan else
                                                    " No change was made."), *([] if was_plan else view.statements)]
    return view


def _view_from_record(root: Path, context) -> schemas.EngineeringView:
    pin = stored_pin(context)
    recipes = changes.select_recipes(context.requirement)
    if pin is None or context.brief is None or context.brief.capability.get("route") not in ROUTES:
        raise EngineeringError("no_engineering", "This run is not an engineering run.", 404)
    record = load_record(root, pin.project_id, context.run_id)
    if record is None and not recipes:   # a change the code model will propose: before approval only the files it would be shown are known
        plan = plan_model(root, pin, context.requirement)
        return schemas.EngineeringView(
            run_id=context.run_id, project_id=pin.project_id, snapshot_id=pin.snapshot_id, requirement=context.requirement, phase="planned", plan_only=True,
            recipes=[], changes=[], skipped=_skipped([{**u, "rule": "", "line": 0} for u in plan["unreadable"]]), diff="", implementation="not_started",
            review=schemas.EngineeringReviewState(state="not_run", findings=[], blocking=0),
            tests=schemas.EngineeringTestState(state="not_run", status="not_run", reason="Nothing has been changed yet.", executed=False, isolation=None,
                                               regressions=[], fixed=[], preexisting=[], output_tail=""),
            promotion=schemas.EngineeringPromotion(state="not_requested", allowed=False, needs_acknowledgement=False, blocked_reason="Nothing has been changed yet."),
            unresolved=[], source="model", context_files=_context_files(plan["files"]),
            statements=["Implementation: not started. This is a plan: the local code model has not been asked yet, so the exact edits are not known. "
                        + ("These are the files it would be shown." if plan["files"] else "No file in the project resembles the request, so nothing can be attempted.")],
            corrections=[])
    if record is None:   # nothing has been copied or changed yet: show what WOULD change, from the snapshot (read only)
        reader = starting_point(root, pin)[0]
        plan = plan_changes(reader, recipes)
        rows = [schemas.EngineeringChange(path=path, edits=[schemas.EngineeringEdit(**e) for e in edits]) for path, (_, edits) in plan.files.items()]
        diff = "".join(changes.unified_diff(path, reader.read_bytes(path).decode("utf-8"), new) for path, (new, _) in plan.files.items())
        return schemas.EngineeringView(
            run_id=context.run_id, project_id=pin.project_id, snapshot_id=pin.snapshot_id, requirement=context.requirement, phase="planned", plan_only=True,
            recipes=recipes, changes=rows, skipped=_skipped(plan.skipped + plan.unreadable), diff=scrub(diff[:200_000]) or "", implementation="not_started",
            review=schemas.EngineeringReviewState(state="not_run", findings=[], blocking=0),
            tests=schemas.EngineeringTestState(state="not_run", status="not_run", reason="Nothing has been changed yet.", executed=False, isolation=None,
                                               regressions=[], fixed=[], preexisting=[], output_tail=""),
            promotion=schemas.EngineeringPromotion(state="not_requested", allowed=False, needs_acknowledgement=False, blocked_reason="Nothing has been changed yet."),
            unresolved=[], statements=["Implementation: not started. This is a plan: nothing has been copied, changed or tested."], corrections=[])
    report = build_report(record)
    review = record.get("review") or {}
    findings = [schemas.EngineeringFinding(path=str(f["path"]), line=f.get("line"), severity=f["severity"], rule=f["rule"], message=scrub(f["message"]) or "",
                                           recommendation=scrub(f["recommendation"]) or "") for f in review.get("findings", [])]
    state = _test_state(record)
    comparison = state.get("comparison") or {}
    after = (record.get("tests") or {}).get("after") or {}
    tests = schemas.EngineeringTestState(
        state=state["state"], status=state["status"], reason=scrub(state["reason"]) or "", executed=state["executed"], isolation=state["isolation"],
        regressions=list(comparison.get("regressions", [])), fixed=list(comparison.get("fixed", [])), preexisting=list(comparison.get("preexisting", [])),
        output_tail=scrub((after.get("stderr_tail") or "") + (after.get("stdout_tail") or "")) or "")
    gate = promotion_gate(record)
    promotion = record["promotion"]
    phase = {"approved": "promoted", "rejected": "rejected", "rolled_back": "rolled_back"}.get(promotion["state"])
    if phase is None:
        phase = (report["implementation"]["state"] if report["implementation"]["state"] in ("refused", "cancelled") else "no_changes" if report["implementation"]["state"] == "no_changes"
                 else "tested" if record.get("tests") else "reviewed" if record.get("review") else "changed")
    return schemas.EngineeringView(
        run_id=context.run_id, project_id=record["project_id"], snapshot_id=record["snapshot_id"], requirement=record["requirement"], phase=phase, plan_only=False,
        recipes=list(record["recipes"]), source=record.get("source", "recipes"), model=record.get("model"), context_files=_context_files(record.get("context_files", [])),
        attempts=_attempts(record.get("attempts", [])), model_note=scrub(record.get("note", "")) or "",
        changes=[schemas.EngineeringChange(path=r["path"], kind=r.get("kind", "modify"), edits=[schemas.EngineeringEdit(**{k: e[k] for k in ("rule", "line", "before", "after")}) for e in r["edits"]],
                                           reverted=r["reverted"], before_sha256=r["before_sha256"], after_sha256=r["after_sha256"]) for r in record["changes"]],
        skipped=_skipped(record.get("skipped", [])), diff=scrub(record.get("diff", "")) or "", implementation=report["implementation"]["state"],
        review=schemas.EngineeringReviewState(state=report["review"]["state"], findings=findings, blocking=report["review"]["blocking"]), tests=tests,
        promotion=schemas.EngineeringPromotion(state=promotion["state"], allowed=gate["allowed"], needs_acknowledgement=gate["needs_acknowledgement"],
                                               blocked_reason=gate["reason"] or None, at=promotion.get("at"), note=promotion.get("note"), files=list(promotion.get("files", [])),
                                               acknowledged_unverified=bool(promotion.get("acknowledged_unverified")), recoverable=bool(promotion.get("recoverable"))),
        unresolved=[scrub(u) or "" for u in report["unresolved"]], statements=[scrub(s) or "" for s in report["statements"]],
        corrections=[f"{c['path']}: {c['action']} ({', '.join(c['because'])})" for c in record.get("corrections", [])], diagnosis=_diagnosis(record))
