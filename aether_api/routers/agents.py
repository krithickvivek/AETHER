from fastapi import APIRouter, Depends, Query

from aether.directory import directory, run_states, sandbox_status
from aether.orchestration import generation_setting, verification_setting
from aether_api import schemas
from aether_api.deps import get_repository
from aether_api.presenters import review_view, scrub, test_report_view
from aether_api.repository import RepositoryError, RunRepository
from aether_api.routers import ERRORS
from aether_ui import history

router = APIRouter(tags=["agents"])
RECENT_RUNS = 25   # how many of the newest runs are searched for the Reviewer's and Tester's latest results


def _setting(getter) -> str:
    try:
        return getter()
    except ValueError:
        return "invalid"


@router.get("/agents", response_model=schemas.AgentsResponse, responses=ERRORS, operation_id="listAgents")
def list_agents(run: str | None = Query(None, min_length=1, max_length=64, description="Optional run id: adds each agent's state in that run."),
                repository: RunRepository = Depends(get_repository)) -> schemas.AgentsResponse:
    """The agent directory: each agent's role, inputs, outputs, dependencies, maturity (implemented or planned) and whether
    it can run now. `latest_review` and `latest_tests` are the newest real results found in saved runs (null if none).
    Reading this never starts an agent, a run or a sandbox container beyond the self-test a configured engine needs."""
    sandbox = sandbox_status()
    review = tests = None
    review_run = tests_run = None
    contexts = []
    try:
        entries = repository.read_history().entries
    except RepositoryError:
        entries = []
    seen = set()
    for entry in entries:
        try:
            run_id = history.entry_to_result(entry).run_id
        except Exception:   # a damaged history entry is skipped here; GET /history is where it is reported
            continue
        if not run_id or run_id in seen or len(seen) >= RECENT_RUNS:
            continue
        seen.add(run_id)
        try:
            state, context = repository.context_state(run_id)
        except RepositoryError:
            continue
        if context is None:
            continue
        contexts.append((run_id, context))
        if review is None and (view := review_view(context)) is not None:
            review, review_run = view, run_id
        if tests is None and (view := test_report_view(context)) is not None:
            tests, tests_run = view, run_id
    selected = None
    if run:
        try:
            selected = repository.load_run(run)
        except RepositoryError:
            selected = None
    selected_states = {s["name"]: s for s in run_states(selected)} if selected else {}
    agents = []
    for a in directory():
        activity = None
        for run_id, context in contexts:
            event = next((e for e in reversed(context.events) if e.agent == a["name"]), None)
            if event is not None:
                activity = schemas.AgentActivity(run_id=run_id, action=event.action, status=event.status, detail=scrub(event.detail) or "", time=event.time)
                break
        state = selected_states.get(a["name"])
        agents.append(schemas.AgentInfo(
            name=a["name"], domain=a["domain"], maturity=a["state"], role=a["role"], responsibilities=a["responsibilities"], inputs=a["inputs"],
            outputs=a["outputs"], depends_on=a["depends_on"], enabled_by=a["enabled_by"], availability=a["availability"],
            availability_reason=scrub(a["availability_reason"]) or "", latest_activity=activity,
            in_selected_run=schemas.AgentRunState(**{**state, "detail": scrub(state["detail"]) or ""}) if state else None))
    return schemas.AgentsResponse(
        agents=agents, selected_run=run if selected else None, verification=_setting(verification_setting), generation=_setting(generation_setting),
        sandbox=schemas.SandboxInfo(engine=sandbox["engine"], image=sandbox["image"], usable=sandbox["usable"], reason=scrub(sandbox["reason"]) or ""),
        latest_review=review, latest_review_run=review_run, latest_tests=tests, latest_tests_run=tests_run)
