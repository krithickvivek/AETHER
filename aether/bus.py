"""Direct agent-to-agent communication, supervised by the Manager but not relayed by it.

The Manager still decomposes the work, picks and authorises the agents, delegates each task and consolidates the result. While an
agent works on its task it is given a bus. Through it the agent may send a message straight to another agent in the run:

  request()  asks another agent something and waits for its answer (information, a correction, a safety check),
  notify()   sends something one-way (a request to review),
  inbox()    reads what other agents sent it.

There is one message store: every message goes through aether.messages.send, into the same context.json as the Manager's own
messages, with the same ids, correlation (`parent`), references, statuses and duplicate protection. A message between two agents
is recognised by who sent and received it (messages.is_direct). Nothing here is a second messaging system.

Rules the bus enforces, on every message:
  * Authorisation. POLICY says who may send what kind of message to whom. Both agents must be in this run, the sender must be the
    agent that owns the task (or a service answering for it), and the bus closes when the task ends. A refusal is recorded as a
    Manager notice and an event, and raises NotAuthorized: nothing is delivered.
  * Cycles. An agent cannot ask an agent that is already waiting for its answer (A -> B -> A), and chains are at most MAX_DEPTH deep.
  * Budget. At most MAX_MESSAGES_PER_TASK messages per task, so an exchange cannot run away.
  * Timeout. An answer must arrive within the timeout. After that the request is recorded as timed out, the bus of the late
    handler is closed (it can no longer record anything) and its answer is discarded.
  * Duplicates. Asking the same agent the same thing twice within a task returns the first answer instead of doing the work again.
  * Applying results. A handler never changes the shared context. It returns a Reply; the bus applies the reply's updates and
    notes, only for the fields agents may set, in the calling thread, after the answer has arrived in time.

Calls are nested and sequential: the asking agent waits. Nothing here is parallel, because the agents' work is not independent.
"""

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Callable

from aether.context import DONE, FAILED, SKIPPED, ProjectContext
from aether.messages import REPLY_KIND, Message, load_messages, send, settle_message

MAX_DEPTH = 3
MAX_MESSAGES_PER_TASK = 24
DEFAULT_TIMEOUT = 30.0

# Who may send which kind of direct message to whom. Replies go back to whoever asked and need no entry. A pair that is not listed
# cannot talk at all.
POLICY: dict[str, dict[str, set[str]]] = {
    "Developer": {"Context": {"info_request"}, "Safety": {"safety_check"}, "Reviewer": {"review_request"}},
    "Reviewer": {"Developer": {"correction_request"}, "Context": {"info_request"}},
    "Tester": {"Safety": {"safety_check"}},
    "Context": {"Memory": {"info_request"}},
}
# What a service may raise, and to whom, while answering: structured safety findings to the agent that asked, escalations to a person.
RAISABLE = {"safety_finding": "requester", "escalation": "User"}


class BusError(Exception):
    """A message could not be delivered or answered. The calling agent decides what to do; the run is not failed by this alone."""


class NotAuthorized(BusError):
    pass


class CycleError(BusError):
    pass


class BudgetExceeded(BusError):
    pass


class BusClosed(BusError):
    pass


@dataclass
class Reply:
    """What a handler returns. `status` is done, declined or failed. `updates`/`notes` are applied by the bus, not by the handler."""

    status: str = DONE
    summary: str = ""
    payload: dict = field(default_factory=dict)
    refs: dict = field(default_factory=dict)
    updates: dict = field(default_factory=dict)
    notes: dict = field(default_factory=dict)
    raised: list = field(default_factory=list)      # [{"kind": "safety_finding"|"escalation", "summary", "payload"}]
    action: str = ""                                # the event text for the answering agent, e.g. "Prepare context for Developer"
    request_id: int | None = None                   # set by the bus: the message that asked
    response_id: int | None = None                  # set by the bus: the message that answered


@dataclass
class Request:
    """What a handler is given: the recorded request, the shared context (read it, do not change it), its own bus for further
    questions, and in-memory attachments (such as the text of files being checked) that are never stored in a message."""

    message: Message
    context: ProjectContext
    bus: "AgentBus"
    attachments: dict = field(default_factory=dict)


class _Budget:
    def __init__(self, limit: int):
        self.limit, self.used = limit, 0


class AgentBus:
    def __init__(self, context: ProjectContext, owner: str, task_id: str, services: dict, save: Callable[[], None] | None = None,
                 updatable: set[str] | None = None, parent_id: int | None = None, stack: tuple[str, ...] = (), depth: int = 0,
                 budget: _Budget | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.context, self.owner, self.task_id = context, owner, task_id
        self.services, self.save, self.updatable = services, save or (lambda: None), updatable or set()
        self.parent_id, self.stack, self.depth = parent_id, stack, depth
        self.budget = budget or _Budget(MAX_MESSAGES_PER_TASK)
        self.timeout = timeout
        self.closed = False
        self.sent = 0   # messages this agent sent through the bus (the Manager reads it for supervision)

    # ------------------------------------------------------------------------------------------------ introspection

    def close(self) -> None:
        self.closed = True

    def has(self, name: str) -> bool:
        """Whether `name` is in this run and could be asked now (it is not this agent and not already waiting for this agent)."""
        return name in self.services and name != self.owner and name not in self.stack

    def inbox(self, kind: str | None = None, sender: str | None = None) -> list[Message]:
        """Messages other agents sent to this agent in this run that it has not processed yet (status "sent")."""
        return [m for m in load_messages(self.context)
                if m.recipient == self.owner and m.status == "sent" and (kind is None or m.kind == kind) and (sender is None or m.sender == sender)]

    def acknowledge(self, message: Message, status: str = DONE) -> None:
        """Record that this agent processed a message that was sent to it (it moves from "sent" to `status`)."""
        self._open()
        settle_message(self.context, message.id, status)
        self.save()

    # ------------------------------------------------------------------------------------------------ sending

    def _open(self) -> None:
        if self.closed:
            raise BusClosed(f"{self.owner} can no longer send messages: its task has ended.")

    def _refuse(self, to: str, kind: str, why: str, error: type) -> None:
        """Record the refusal as the Manager's notice and an event (so it is visible), then raise. Nothing was delivered."""
        send(self.context, "Manager", self.owner, "notice", f"Not delivered: {self.owner} -> {to} {kind}: {why}"[:300], self.task_id,
             {"to": to, "kind": kind, "reason": why}, status="rejected", parent=self.parent_id)
        self.context.record("Manager", "Refused a direct message", SKIPPED, f"{self.owner} -> {to} ({kind}): {why}"[:300])
        self.save()
        raise error(why)

    def _authorize(self, to: str, kind: str, reply_allowed: bool = False) -> None:
        self._open()
        if to not in self.services:
            self._refuse(to, kind, f"{to} is not part of this run", NotAuthorized)
        if kind not in POLICY.get(self.owner, {}).get(to, set()):
            self._refuse(to, kind, f"{self.owner} is not allowed to send {kind} to {to}", NotAuthorized)
        if to == self.owner or to in self.stack:
            self._refuse(to, kind, f"{to} is already waiting for this exchange (a cycle)", CycleError)
        if self.depth >= MAX_DEPTH:
            self._refuse(to, kind, f"the exchange is already {MAX_DEPTH} levels deep", CycleError)
        if self.budget.used >= self.budget.limit:
            self._refuse(to, kind, f"the task already sent {self.budget.limit} messages", BudgetExceeded)

    def notify(self, to: str, kind: str, summary: str, payload: dict | None = None, refs: dict | None = None) -> Message | None:
        """Send a one-way message straight to another agent (for example the Developer asking the Reviewer to review)."""
        self._authorize(to, kind)
        message = send(self.context, self.owner, to, kind, summary, self.task_id, payload or {}, status="sent", parent=self.parent_id, refs=refs)
        self.budget.used += 1
        self.sent += 1
        self.save()
        return message

    def request(self, to: str, kind: str, summary: str, payload: dict | None = None, refs: dict | None = None,
                attachments: dict | None = None, timeout: float | None = None) -> Reply:
        """Ask another agent and wait for its answer. Raises BusError if the message may not be sent; a timeout or a failing handler
        gives a Reply whose status says so, never a fake success."""
        if kind not in REPLY_KIND:
            raise BusError(f"{kind} is not a request kind.")
        self._authorize(to, kind)
        earlier = self._earlier(to, kind, summary)
        if earlier is not None:
            return earlier
        asked = send(self.context, self.owner, to, kind, summary, self.task_id, payload or {}, status="sent", parent=self.parent_id, refs=refs)
        if asked is None:
            raise BudgetExceeded("The run's message log is full.")
        self.budget.used += 1
        self.sent += 1
        self.save()   # the request is on disk before anyone works on it: a crash leaves a recorded, recoverable request
        service = self.services[to]
        child = AgentBus(self.context, to, self.task_id, self.services, self.save, self.updatable, parent_id=asked.id,
                         stack=self.stack + (self.owner,), depth=self.depth + 1, budget=self.budget, timeout=self.timeout)
        request = Request(asked, self.context, child, attachments or {})
        started = time.perf_counter()
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aether-bus")
        future = pool.submit(self._call, service, request)
        try:
            reply = future.result(timeout=timeout or self.timeout)
        except FutureTimeout:
            child.close()   # the late handler can no longer record anything, and whatever it returns is thrown away
            pool.shutdown(wait=False, cancel_futures=True)
            reply = Reply("failed", f"{to} did not answer within {timeout or self.timeout:g} seconds", {"status": "timeout"})
        else:
            pool.shutdown(wait=False)
        child.close()
        return self._finish(asked, to, kind, summary, reply, started)

    @staticmethod
    def _call(service, request: Request) -> Reply:
        try:
            reply = service.handle(request)
        except Exception as error:   # a crashing handler is a failed answer, not a crashed run
            return Reply("failed", f"{type(error).__name__}: {error}")
        return reply if isinstance(reply, Reply) else Reply("failed", "The agent returned something that is not a Reply.")

    def _earlier(self, to: str, kind: str, summary: str) -> Reply | None:
        """The answer already given to the same question in this task, if there was one."""
        messages = load_messages(self.context)
        asked = next((m for m in messages if (m.sender, m.recipient, m.kind, m.task_id, m.summary) == (self.owner, to, kind, self.task_id, summary[:300])), None)
        if asked is None:
            return None
        answer = next((m for m in messages if m.parent == asked.id and m.kind == REPLY_KIND[kind]), None)
        if answer is None:
            return None
        return Reply(answer.status, answer.summary, answer.payload, request_id=asked.id, response_id=answer.id)

    def _finish(self, asked: Message, to: str, kind: str, summary: str, reply: Reply, started: float) -> Reply:
        if reply.status == DONE and (forbidden := set(reply.updates) - self.updatable):
            reply = Reply("failed", f"{to} tried to change {', '.join(sorted(forbidden))}, which agents may not set.")
        if reply.status == DONE:
            for key, value in reply.updates.items():
                setattr(self.context, key, value)
            self.context.notes.update(reply.notes)
        status = reply.status if reply.status in (DONE, "declined", FAILED) else FAILED
        event_status = {DONE: DONE, "declined": SKIPPED}.get(status, FAILED)
        action = reply.action or f"Answer {self.owner}'s {kind.replace('_', ' ')}"
        event = self.context.record(to, action, event_status, reply.summary, (time.perf_counter() - started) * 1000)
        index = self.context.events.index(event)
        answer = send(self.context, to, self.owner, REPLY_KIND[kind], reply.summary or f"{summary}: {status}", self.task_id,
                      {"status": status, **reply.payload}, status=status, event=index, parent=asked.id, refs=reply.refs)
        settle_message(self.context, asked.id, status)
        for item in reply.raised[:10]:
            self._raise(to, asked, item, index)
        reply.request_id, reply.response_id = asked.id, answer.id if answer else None
        self.save()
        return reply

    def _raise(self, sender: str, asked: Message, item: dict, event: int) -> None:
        kind = item.get("kind")
        if kind not in RAISABLE:
            return
        recipient = asked.sender if RAISABLE[kind] == "requester" else RAISABLE[kind]
        send(self.context, sender, recipient, kind, str(item.get("summary", ""))[:300], self.task_id,
             item.get("payload") if isinstance(item.get("payload"), dict) else {}, status=str(item.get("status") or "open"), event=event, parent=asked.id)


def request_key(*parts) -> str:
    """A short stable key for deduplicating requests with structured content."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]
