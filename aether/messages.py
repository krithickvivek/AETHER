"""Structured agent-to-agent messages: the record of who asked whom for what, and what came back.

Every message is written by the Manager at the moment something genuinely happens (a delegation, a response, a human
decision, a revision request), next to the event it belongs to. Nothing is invented for display.

Storage: one JSON list in ProjectContext.notes["agent_messages"], so a message is saved in the same context.json,
and by the same atomic save, as the events. No second store. A message has a sender, a recipient, a kind, a task id
that ties a delegation to its response, a time, a one-line summary and a small structured payload of the real data that
changed hands (counts, paths, findings), never whole files.

`handoff_payload` says what each agent receives from the shared context; `produced_payload` says what it handed back.
"""

import json
from dataclasses import asdict, dataclass, field

from aether.context import ProjectContext, now

NOTES_KEY = "agent_messages"
SCHEMA = 1
MAX_MESSAGES = 400
MAX_PAYLOAD_CHARS = 3000
KINDS = ("delegation", "response", "decision", "approval_request", "approval", "revision_request", "revision_result", "notice",
         "issue", "clarification_request", "escalation",
         # direct agent-to-agent kinds (sent through aether.bus, not relayed by the Manager)
         "info_request", "info_response", "review_request", "correction_request", "correction_result",
         "safety_check", "safety_decision", "safety_finding")
# A request that expects an answer, and the kind of that answer. A request still "sent" with no answer after a crash was interrupted.
REPLY_KIND = {"info_request": "info_response", "correction_request": "correction_result", "safety_check": "safety_decision"}
HUMAN_OR_MANAGER = ("Manager", "User")


def is_direct(message: "Message") -> bool:
    """True for a message between two agents. It is derived from who sent and received it, so it can never disagree with them."""
    return message.sender not in HUMAN_OR_MANAGER and message.recipient not in HUMAN_OR_MANAGER
PLAN_KEY = "agent_plan"


@dataclass
class Message:
    id: int
    run_id: str
    sender: str
    recipient: str
    kind: str
    task_id: str
    time: str
    summary: str
    payload: dict = field(default_factory=dict)   # the input for a request, the result for a response
    status: str = ""                              # sent, waiting, done, failed, declined, approved, rejected, skipped, open, resolved
    event: int | None = None                      # index of the run event this message corresponds to (None until one exists)
    parent: int | None = None                     # id of the message this one answers or follows from (the correlation chain)
    refs: dict = field(default_factory=dict)      # what the recipient may read: {"messages": [ids], "events": [indexes]}, never content


def load_messages(context: ProjectContext) -> list[Message]:
    """The run's messages. A damaged or missing record gives an empty list, never an exception."""
    try:
        raw = json.loads(context.notes.get(NOTES_KEY) or "[]")
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            if isinstance(item, dict) and item.get("kind") in KINDS:
                out.append(Message(int(item["id"]), str(item.get("run_id", "")), str(item["sender"]), str(item["recipient"]),
                                   item["kind"], str(item.get("task_id", "")), str(item.get("time", "")),
                                   str(item.get("summary", "")), item.get("payload") if isinstance(item.get("payload"), dict) else {},
                                   str(item.get("status", "")), item.get("event") if isinstance(item.get("event"), int) else None,
                                   item.get("parent") if isinstance(item.get("parent"), int) else None,
                                   item.get("refs") if isinstance(item.get("refs"), dict) else {}))
        return out
    except (ValueError, KeyError, TypeError):
        return []


def _bounded(payload: dict) -> dict:
    try:
        if len(json.dumps(payload)) <= MAX_PAYLOAD_CHARS:
            return payload
    except (TypeError, ValueError):
        return {"note": "payload could not be recorded"}
    return {"note": "payload too large to keep", "keys": sorted(payload)[:20]}


# Kinds that report an outcome or a standing problem. Recording the same one twice (a resumed run, a retried save) must not
# create a second copy, so these are idempotent: an identical open or answered message is returned instead of duplicated.
IDEMPOTENT_KINDS = ("response", "approval", "issue", "escalation", "clarification_request", "revision_result",
                    "info_response", "correction_result", "safety_decision", "safety_finding")


def send(context: ProjectContext, sender: str, recipient: str, kind: str, summary: str, task_id: str = "",
         payload: dict | None = None, status: str = "", event: int | None = None, parent: int | None = None,
         refs: dict | None = None) -> Message | None:
    """Record one message. Returns None when the per-run limit is reached (the events still record everything).
    A repeat of an outcome message (same sender, recipient, kind, task and summary) returns the existing one."""
    if kind not in KINDS:
        raise ValueError(f"Unknown message kind {kind!r}.")
    messages = load_messages(context)
    if kind in IDEMPOTENT_KINDS:
        same = next((m for m in messages if (m.sender, m.recipient, m.kind, m.task_id, m.summary) == (sender, recipient, kind, task_id, summary[:300])), None)
        if same is not None:
            return same
    if len(messages) >= MAX_MESSAGES:
        return None
    message = Message(len(messages) + 1, context.run_id, sender, recipient, kind, task_id, now(), summary[:300], _bounded(payload or {}), status, event,
                      parent if isinstance(parent, int) else None, _refs(refs))
    messages.append(message)
    context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])
    return message


def settle_issues(context: ProjectContext, sender: str, still_open: set[tuple[str, str]]) -> int:
    """After a revision and a fresh review: mark this agent's open issues "resolved" when the new review no longer reports
    them. `still_open` holds the (rule, path) of what the new review still finds. Returns how many were settled."""
    messages = load_messages(context)
    settled = 0
    for message in messages:
        if message.kind == "issue" and message.sender == sender and message.status == "open":
            if (str(message.payload.get("rule", "")), str(message.payload.get("path", ""))) not in still_open:
                message.status, settled = "resolved", settled + 1
    if settled:
        context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])
    return settled


def _refs(refs: dict | None) -> dict:
    """Only lists of small integers, bounded: a reference says where to read, it never carries content."""
    out = {}
    for key in ("messages", "events"):
        values = (refs or {}).get(key)
        if isinstance(values, list):
            out[key] = [v for v in values if isinstance(v, int)][:20]
    return {k: v for k, v in out.items() if v}


def upstream_refs(context: ProjectContext, needs: list[str]) -> dict:
    """What a task's agent is allowed to build on: the recorded results of the agents it waits for (message ids and event
    indexes). It is how the Manager passes only the relevant part of the shared context along."""
    ids = {}
    for m in load_messages(context):
        if m.kind == "response" and m.sender in needs and m.payload.get("status") == "done":
            ids[m.sender] = m.id
    events = {}
    for i, e in enumerate(context.events):
        if e.agent in needs and e.status == "done":
            events[e.agent] = i
    return {"messages": sorted(ids.values()), "events": sorted(events.values())}


def settle_task(context: ProjectContext, task_id: str, status: str) -> None:
    """The request for a task has been processed: its status moves from "sent" to how it ended (done, failed, declined)."""
    if not task_id:
        return
    messages = load_messages(context)
    changed = False
    for m in messages:
        if m.task_id == task_id and m.kind in ("delegation", "revision_request") and m.status == "sent":
            m.status, changed = status, True
    if changed:
        context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])


def settle_message(context: ProjectContext, message_id: int, status: str) -> None:
    """Set one message's status (e.g. a direct request moves from "sent" to how it was answered)."""
    messages = load_messages(context)
    for m in messages:
        if m.id == message_id and m.status != status:
            m.status = status
            context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])
            return


def settle_orphans(context: ProjectContext) -> int:
    """At the start of a run or a resume nothing else is working on it, so a direct request that expects an answer and is still
    "sent" was interrupted. It is closed as failed. One-way messages (a review request) are left: they are still waiting for their reader."""
    messages = load_messages(context)
    answered = {m.parent for m in messages if m.kind in REPLY_KIND.values() and m.parent is not None}
    count = 0
    for m in messages:
        if m.kind in REPLY_KIND and m.status == "sent" and m.id not in answered:
            m.status, count = "failed", count + 1
    if count:
        context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])
    return count


def settle_interrupted(context: ProjectContext, recipient: str) -> int:
    """Called before a task is assigned to `recipient`: an earlier request to it that never got an answer was interrupted (a crash,
    a shutdown), so its status becomes "failed" instead of staying "sent" for ever. Returns how many were settled."""
    messages = load_messages(context)
    answered = {m.task_id for m in messages if m.kind in ("response", "revision_result")}
    settled = 0
    for m in messages:
        if m.kind in ("delegation", "revision_request") and m.recipient == recipient and m.status == "sent" and m.task_id not in answered:
            m.status, settled = "failed", settled + 1
    if settled:
        context.notes[NOTES_KEY] = json.dumps([asdict(m) for m in messages])
    return settled


def next_task_id(context: ProjectContext) -> str:
    return f"t{len({m.task_id for m in load_messages(context) if m.task_id}) + 1}"


def tasks(context: ProjectContext) -> list[dict]:
    """Delegations paired with their responses: task id, owner, status (pending / done / failed), summary."""
    found: dict[str, dict] = {}
    for message in load_messages(context):
        if not message.task_id:
            continue
        if message.kind in ("delegation", "revision_request"):
            for earlier in found.values():   # an unanswered task to the same agent was interrupted and then asked again
                if earlier["owner"] == message.recipient and earlier["status"] == "pending":
                    earlier["status"] = "failed"
            found[message.task_id] = {"task_id": message.task_id, "owner": message.recipient, "title": message.summary, "status": "pending", "kind": message.kind}
        elif message.kind in ("response", "revision_result") and message.task_id in found:
            found[message.task_id]["status"] = "failed" if message.payload.get("status") == "failed" else "done"
    return list(found.values())


def _paths(context: ProjectContext) -> list[str]:
    return [f.path for f in context.files][:40]


def _json_note(context: ProjectContext, key: str):
    try:
        return json.loads(context.notes.get(key) or "null")
    except ValueError:
        return None


def handoff_payload(agent: str, context: ProjectContext) -> dict:
    """What `agent` is given from the shared context (real values only)."""
    brief = context.brief
    plan = context.plan
    architecture = _json_note(context, "architecture")
    review = _json_note(context, "review_report")
    tests = _json_note(context, "test_report")
    if agent == "Planner":
        return {"requirement": context.requirement, "features": list(brief.features) if brief else []}
    if agent == "Architect":
        return {"requirement": context.requirement, "features": list(brief.features) if brief else [],
                "plan_steps": len(plan.steps) if plan else 0, "phases": [p for p in dict.fromkeys(s.phase for s in plan.steps)] if plan else []}
    if agent == "Developer":
        return {"plan_steps": len(plan.steps) if plan else 0, "architecture_files": [f.get("path") for f in (architecture or {}).get("files", [])][:40] if isinstance(architecture, dict) else [],
                "approved_checkpoints": [a.checkpoint for a in context.approvals if a.decision == "approved"]}
    if agent == "Reviewer":
        return {"files": _paths(context), "plan_steps": len(plan.steps) if plan else 0, "has_architecture": architecture is not None}
    if agent == "Tester":
        return {"files": _paths(context), "review_verdict": (review or {}).get("verdict") if isinstance(review, dict) else None}
    if agent == "Documentation":
        return {"files": _paths(context), "has_architecture": architecture is not None,
                "review_verdict": (review or {}).get("verdict") if isinstance(review, dict) else None,
                "test_status": (tests or {}).get("status") if isinstance(tests, dict) else None}
    return {}


def produced_payload(agent: str, context: ProjectContext, status: str, detail: str) -> dict:
    """What `agent` handed back, read from the context after the Manager applied its result."""
    out: dict = {"status": status, "detail": detail[:300]}
    if status == "failed":
        return out
    if agent == "Planner" and context.plan:
        out.update(steps=len(context.plan.steps), planner=context.plan.planner_name)
    elif agent == "Architect":
        spec = _json_note(context, "architecture")
        if isinstance(spec, dict):
            out.update(app_type=spec.get("app_type"), files=[f.get("path") for f in spec.get("files", [])][:40])
    elif agent == "Developer":
        out.update(files=_paths(context), project_type=context.project_type)
    elif agent == "Reviewer":
        report = _json_note(context, "review_report")
        if isinstance(report, dict):
            findings = report.get("findings", [])
            out.update(verdict=report.get("verdict"), files_reviewed=report.get("files_reviewed"),
                       blockers=sum(1 for f in findings if f.get("severity") == "blocker"),
                       majors=sum(1 for f in findings if f.get("severity") == "major"),
                       minors=sum(1 for f in findings if f.get("severity") == "minor"),
                       top=[{"severity": f.get("severity"), "rule": f.get("rule"), "path": f.get("path")} for f in findings[:5]])
    elif agent == "Tester":
        report = _json_note(context, "test_report")
        if isinstance(report, dict):
            out.update(test_status=report.get("status"), executed=report.get("executed"), reason=str(report.get("reason", ""))[:200])
    elif agent == "Documentation":
        out.update(sections=_json_note(context, "documentation_sections") or [])
    return out


# ----------------------------------------------------------------------------------------------- the run's agent plan


def record_plan(context: ProjectContext, entries: list[dict]) -> None:
    """The agents this run will use and what each depends on (written by the Manager when it starts or resumes the run)."""
    context.notes[PLAN_KEY] = json.dumps(entries)


def plan_entries(context: ProjectContext) -> list[dict]:
    try:
        raw = json.loads(context.notes.get(PLAN_KEY) or "[]")
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    return [{"name": str(e["name"]), "action": str(e.get("action", "")), "depends_on": [str(d) for d in e.get("depends_on", [])]}
            for e in raw if isinstance(e, dict) and isinstance(e.get("name"), str)]


def handoffs(context: ProjectContext) -> list[dict]:
    """One entry per declared dependency (from -> to) between agents in this run, with what really happened:
    handed_off (the result of `from` was recorded, then a task for `to` was delegated: task id and message id given),
    waiting (`from` has not finished) or blocked (`from` failed or was skipped, so `to` could not start)."""
    messages = load_messages(context)
    out = []
    for entry in plan_entries(context):
        for source in entry["depends_on"]:
            answered = [m for m in messages if m.kind == "response" and m.sender == source and m.payload.get("status") == "done"]
            skipped = any(m.kind == "notice" and m.recipient == source for m in messages) or                 any(m.kind == "response" and m.sender == source and m.payload.get("status") == "failed" for m in messages)
            delegation = None
            if answered:
                delegation = next((m for m in messages if m.kind == "delegation" and m.recipient == entry["name"] and m.id > answered[-1].id), None)
            if delegation is not None:
                out.append({"source": source, "target": entry["name"], "status": "handed_off", "task_id": delegation.task_id, "message_id": delegation.id})
            elif skipped and not answered:
                out.append({"source": source, "target": entry["name"], "status": "blocked", "task_id": "", "message_id": None})
            else:
                out.append({"source": source, "target": entry["name"], "status": "waiting", "task_id": "", "message_id": None})
    return out


# --------------------------------------------------------------------------------------------------------- the trace


def trace(context: ProjectContext) -> dict:
    """The run's execution trace, read from the same records as everything else (no second store):
    `steps`, one per task the Manager assigned (including correction requests), in order, each with why it started, what it was
    given (references), how it ended, the event of its answer, what was raised under it and which message caused it;
    `decisions`, the messages that are not tied to a task (approval requests and decisions, escalations, skipped-agent notices)."""
    messages = load_messages(context)
    status_of = {t["task_id"]: t["status"] for t in tasks(context)}
    steps, by_task = [], {}
    for m in messages:
        if m.kind in ("delegation", "revision_request") and m.task_id:
            step = {"task_id": m.task_id, "agent": m.recipient, "kind": m.kind, "title": m.summary, "reason": str(m.payload.get("reason", ""))[:200],
                    "status": status_of.get(m.task_id, "pending"), "requested": m.id, "requested_at": m.time, "caused_by": m.parent,
                    "inputs": m.refs, "answered": None, "answered_at": "", "event": None, "raised": [], "direct": []}
            if m.status not in ("", "sent") and step["status"] == "done":
                step["status"] = m.status   # e.g. a correction the Developer declined
            steps.append(step)
            by_task[m.task_id] = step
    for m in messages:
        step = by_task.get(m.task_id) if m.task_id else None
        if step is None:
            continue
        if m.kind in ("response", "revision_result"):
            step.update(answered=m.id, answered_at=m.time, event=m.event)
        elif m.kind in ("issue", "clarification_request"):
            step["raised"].append(m.id)
        elif is_direct(m):
            step["direct"].append(m.id)   # the agent's own direct exchanges during this task, never relayed by the Manager
    decisions = [m.id for m in messages if m.kind in ("approval_request", "approval", "decision", "escalation", "notice")]
    return {"steps": steps, "decisions": decisions}
