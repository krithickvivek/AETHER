"""The agent directory: who the agents are, whether each can run now, and what each is doing in a given run.

Two different things, kept apart on purpose:
  maturity   `state` in AGENT_CATALOG: "implemented" (the code exists) or "planned" (roadmap only, nothing runs).
  runtime    `availability` (can it run on this computer right now) and, per run, `run_state` (what it is doing).

availability: available | disabled (implemented but switched off by configuration) | unavailable (switched on but its
dependency is missing, e.g. no sandbox engine) | planned.
run_state (from the run's own events and messages, never guessed): idle | working | waiting | completed | failed | skipped |
unavailable (the agent ran but reported it could not do its job, e.g. the Tester without a sandbox).
"""

import os
import time

from aether.context import AWAITING_APPROVAL, CANCELLED, COMPLETED, DONE, FAILED, RUNNING, SKIPPED, WAITING, ProjectContext
from aether.messages import plan_entries, tasks
from aether.orchestration import AGENT_CATALOG, generation_setting, verification_setting
from aether.reviewer import report_from_json
from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS, runner_from_environment, sandbox_setting
from aether.tester import load_test_report

SOFTWARE_ORDER = ("Manager", "Planner", "Architect", "Developer", "Reviewer", "Tester", "Documentation", "Context", "Memory", "Safety", "Debugger")
_CACHE: dict = {}
CACHE_SECONDS = 30


def sandbox_status() -> dict:
    """Whether the Tester's sandbox is usable now. Cached briefly, because proving a real engine runs a container."""
    key = (os.environ.get("AETHER_SANDBOX", ""), os.environ.get("AETHER_SANDBOX_IMAGE", ""))
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        engine = sandbox_setting()
    except ValueError:
        engine = "invalid"
    usable, reason = runner_from_environment().available()
    value = {"engine": engine, "image": key[1] or None, "usable": usable, "reason": reason}
    _CACHE[key] = (time.monotonic(), value)
    return value


def _mode(getter, default):
    try:
        return getter()
    except ValueError:
        return default


def availability(name: str) -> tuple[str, str]:
    entry = next((e for e in AGENT_CATALOG if e["name"] == name), None)
    if entry is None or entry["state"] != "implemented":
        return "planned", "Roadmap only: nothing is built yet."
    verification = _mode(verification_setting, "off")
    if name == "Architect":
        return ("available", "Runs when AI generation is on.") if _mode(generation_setting, "off") != "off" else ("disabled", "AI generation is off (AETHER_GENERATION), so templates are used without an architecture step.")
    if name in ("Reviewer", "Documentation", "Context", "Memory", "Safety"):
        return ("available", "Enabled.") if verification != "off" else ("disabled", "Verification is off (turn it on in Settings, or set AETHER_VERIFICATION).")
    if name == "Debugger":
        if _mode(generation_setting, "off") == "off":
            return "disabled", "AI generation is off (AETHER_GENERATION), so no change is written by the code model and there is nothing to diagnose."
        restricted = os.environ.get(ENGINEERING_TESTS_ENV, "").strip().lower() == RESTRICTED_PROCESS
        if not restricted and not sandbox_status()["usable"]:
            return "disabled", "No engineering test runner is set up (AETHER_ENGINEERING_TESTS or a sandbox), so no test failures are recorded to diagnose."
        return "available", "Runs in engineering runs when the tests of a change the code model wrote fail."
    if name == "Tester":
        if verification != "review+test":
            return "disabled", "Test running is off (verification is not review+test; see Settings)."
        status = sandbox_status()
        return ("available", f"Sandbox ready: {status['engine']}.") if status["usable"] else ("unavailable", status["reason"])
    return "available", "Always on."


def directory() -> list[dict]:
    out = []
    for entry in AGENT_CATALOG:
        status, reason = availability(entry["name"])
        out.append({**entry, "availability": status, "availability_reason": reason})
    return out


def run_states(context: ProjectContext, live: bool | None = None) -> list[dict]:
    """Each software agent's state in this run, derived from its events and the Manager's task records.

    `live` says whether something is really working on the run now (the API knows: an active job). A delegation with no
    response is "working" only then; otherwise it is an interrupted task and is reported as such, never as progress.
    Left as None (in-process use), the run's own RUNNING status is taken as live."""
    live = context.status == RUNNING if live is None else live
    all_tasks = tasks(context)
    pending = {t["owner"] for t in all_tasks if t["status"] == "pending"}
    current = {t["owner"]: f"{t['task_id']}: {t['title']}" for t in all_tasks if t["status"] == "pending"}
    plan = {e["name"]: e for e in plan_entries(context)}
    finished = context.status in ("completed", "failed", "cancelled")
    states = []
    for name in SOFTWARE_ORDER:
        own = [e for e in context.events if e.agent == name]
        last = own[-1] if own else None
        state, detail = "idle", ""
        if name in pending and live:
            state, detail = "working", "Working on a delegated task"
        elif name in pending:
            state, detail = "failed", "Interrupted: a task was delegated but no result was recorded"
        elif last is not None:
            state = {DONE: "completed", FAILED: "failed", SKIPPED: "skipped", WAITING: "waiting"}.get(last.status, "idle")
            detail = last.detail
        if name == "Manager":   # coordinates for the whole run: its own last event is only a snapshot of one step
            if live:
                state, detail = "working", "Coordinating the agents"
            elif context.status == COMPLETED:
                state, detail = "completed", "The run finished"
            elif context.status == FAILED:
                state, detail = "failed", "The run stopped after a failure"
            elif context.status == CANCELLED:
                state, detail = "completed", "The plan was rejected, so no agent was started"
            elif context.status == AWAITING_APPROVAL and not any(a.decision == "approved" for a in context.approvals):
                state, detail = "waiting", "Waiting for your approval at Checkpoint A"
        if state == "completed" and name == "Tester":
            report = load_test_report(context.notes.get("test_report"))
            if report and report.status in ("unavailable", "blocked", "no_tests"):
                state = "unavailable" if report.status == "unavailable" else "completed"
                detail = report.reason
        if state == "completed" and name == "Reviewer":
            report = report_from_json(context.notes.get("review_report"))
            if report:
                detail = f"{report.verdict}: {len(report.findings)} finding(s)"
        if state == "idle" and name in plan and not own and not finished and name != "Manager":
            state, detail = "queued", "Waiting for " + (", ".join(plan[name]["depends_on"]) or "its turn")
        in_run = bool(own) or name in pending or name in plan or name == "Manager"
        states.append({"name": name, "state": state, "detail": detail[:300], "in_run": in_run, "last_action": last.action if last else "",
                       "depends_on": plan[name]["depends_on"] if name in plan else [], "task": current.get(name, "")})
    return states
