"""A project's conversation and its rooms (Mission 2.7).

One conversation per project. It is not a second message store: it is a *read* over the stores that already exist, plus the one thing
that had no home, what the person says to the project.

  * Agent messages stay where the Manager and the bus record them: in each task's run (aether.messages). The feed reads them there, for every
    task of the project and no other, and never copies them.
  * Orchestration events stay in each run's event list; the feed reads them there too.
  * What the person posts to the project, and the Manager's reply to it, are recorded in `projects/<id>/conversation.jsonl` (append-only,
    one JSON object per line, written under the project's file lock). Each entry names the project, the room it was posted in and, when
    the Manager started a task for it, that task's run id.

Rooms are filters over the feed, never separate stores and never generated text:
  #general      everything in the project's conversation, in order
  #planning     the Planner and the Architect, and messages about the plan
  #development  the Developer
  #review       the Reviewer, review and correction requests, issues raised
  #testing      the Tester
  #system       the Manager's notices, safety decisions and checks, approvals, memory and context, and the run's lifecycle events

A message is in exactly one specific room (decided by who sent or received it and what kind it is) and in #general. Nothing is invented:
a room with no entries is empty, and an agent that did not run has no entry anywhere.
"""

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from aether import fileio
from aether.context import ProjectContext, RunStore, now
from aether.messages import load_messages
from aether.projects import Project, ProjectStore, project_id_of

ROOMS = ("general", "planning", "development", "review", "testing", "system")
CONVERSATION_FILE = "conversation.jsonl"
MAX_TEXT = 2000
MAX_ENTRIES = 2000                       # entries read back from the project's own file
MAX_FEED = 1500                          # items one feed call can return
USER, MANAGER = "User", "Manager"
USER_MESSAGE, MANAGER_REPLY = "user_message", "manager_reply"

_ROOM_OF_AGENT = {"Planner": "planning", "Architect": "planning", "Developer": "development", "Reviewer": "review", "Tester": "testing",
                  "Safety": "system", "Memory": "system", "Context": "system", "Manager": "system", "Documentation": "development"}
_REVIEW_KINDS = {"review_request", "correction_request", "correction_result", "revision_request", "revision_result", "issue"}


class ConversationError(ValueError):
    pass


def room_of_message(sender: str, recipient: str, kind: str, task_owner: str = "") -> str:
    """The one specific room a stored agent message belongs to."""
    if kind in _REVIEW_KINDS:
        return "review"
    if kind in ("safety_check", "safety_decision", "safety_finding", "approval_request", "approval", "decision", "notice"):
        return "system"
    for name in (sender, recipient, task_owner):
        if name in _ROOM_OF_AGENT and name != "Manager":
            return _ROOM_OF_AGENT[name]
    return "system"


def room_of_event(agent: str) -> str:
    return _ROOM_OF_AGENT.get(agent, "system")


@dataclass
class Entry:
    """What the person said to the project, or the Manager's answer to it."""
    id: int
    time: str
    project_id: str
    room: str
    sender: str
    recipient: str
    kind: str
    summary: str
    run_id: str | None = None          # the task the Manager started or answered from
    job_id: str | None = None
    status: str = ""                   # answered, started, refused, failed
    reply_to: int | None = None
    payload: dict = field(default_factory=dict)


def clean_text(text: str) -> str:
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text)).strip()
    if not text:
        raise ConversationError("The message is empty.")
    if len(text) > MAX_TEXT:
        raise ConversationError(f"The message is longer than {MAX_TEXT} characters.")
    return text


class ConversationStore:
    def __init__(self, projects: ProjectStore):
        self.projects = projects

    def _path(self, project_id: str) -> Path:
        return self.projects.project_dir(project_id) / CONVERSATION_FILE

    def _lock(self, project_id: str) -> Path:
        return self.projects.root / ".locks" / f"{project_id}.conversation.lock"

    def read(self, project_id: str) -> list[Entry]:
        """The project's own entries. A damaged line is skipped, never fatal; a missing file is an empty conversation."""
        try:
            text = fileio.read_text_retry(self._path(project_id))
        except (FileNotFoundError, ValueError):
            return []
        entries: list[Entry] = []
        for line in text.splitlines()[-MAX_ENTRIES:]:
            try:
                raw = json.loads(line)
                if raw.get("project_id") != project_id or raw.get("room") not in ROOMS:   # an entry never counts for another project
                    continue
                entries.append(Entry(int(raw["id"]), str(raw["time"]), project_id, raw["room"], str(raw["sender"]), str(raw["recipient"]),
                                     str(raw["kind"]), str(raw["summary"]), raw.get("run_id"), raw.get("job_id"), str(raw.get("status", "")),
                                     raw.get("reply_to"), raw.get("payload") if isinstance(raw.get("payload"), dict) else {}))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return entries

    def append(self, project_id: str, room: str, sender: str, recipient: str, kind: str, summary: str, *, run_id: str | None = None,
               job_id: str | None = None, status: str = "", reply_to: int | None = None, payload: dict | None = None) -> Entry:
        if room not in ROOMS:
            raise ConversationError(f"Unknown room {room!r}.")
        self.projects.load(project_id)    # ProjectNotFound / ProjectUnreadable: nothing is written for a project that does not exist
        path = self._path(project_id)
        self._lock(project_id).parent.mkdir(parents=True, exist_ok=True)
        with fileio.exclusive_lock(self._lock(project_id)):
            existing = self.read(project_id)
            entry = Entry(max((e.id for e in existing), default=0) + 1, now(), project_id, room, sender, recipient, kind, summary[:MAX_TEXT],
                          run_id, job_id, status, reply_to, payload or {})
            try:
                before = fileio.read_text_retry(path)
            except (FileNotFoundError, ValueError):
                before = ""
            fileio.write_text_atomic(path, before + json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        return entry


# ------------------------------------------------------------------ the feed

@dataclass
class FeedItem:
    key: str                    # sortable and unique: time|source|run|id. A client asks for items after the last key it saw.
    time: str
    source: str                 # "agent" (a stored agent message), "event" (a stored orchestration event), "project" (what the person or the Manager said to the project)
    project_id: str
    run_id: str | None
    task_sequence: int | None
    room: str
    sender: str
    recipient: str
    kind: str
    summary: str
    status: str = ""
    message_id: int | None = None
    parent: int | None = None
    task_id: str = ""
    direct: bool = False
    event_index: int | None = None
    detail: str = ""


def _key(time: str, source: str, run: str, number: int) -> str:
    return f"{time}|{source}|{run}|{number:08d}"


def _task_items(project_id: str, run_id: str, sequence: int, context: ProjectContext, events: bool) -> list[FeedItem]:
    from aether.messages import is_direct, tasks as message_tasks
    owners = {t["task_id"]: t["owner"] for t in message_tasks(context)}
    items = []
    for m in load_messages(context):
        room = room_of_message(m.sender, m.recipient, m.kind, owners.get(m.task_id, ""))
        items.append(FeedItem(_key(m.time, "agent", run_id, m.id), m.time, "agent", project_id, run_id, sequence, room, m.sender, m.recipient, m.kind,
                              m.summary, m.status, m.id, m.parent, m.task_id, is_direct(m)))
    if events:
        for index, e in enumerate(context.events):
            items.append(FeedItem(_key(e.time, "event", run_id, index), e.time, "event", project_id, run_id, sequence, room_of_event(e.agent), e.agent, "",
                                  "event", f"{e.action}", e.status, None, None, "", False, index, (e.detail or "")[:300]))
    return items


def feed(projects: ProjectStore, runs: RunStore, project_id: str, *, room: str = "general", after: str | None = None, limit: int = 300,
         events: bool = True, run_id: str | None = None) -> tuple[list[FeedItem], list[str], int]:
    """(items, unreadable run ids, total before paging). Only this project's own tasks are read, and each task is double-checked against the
    project id stamped on the run itself, so a run id listed by mistake in another project's index is never shown here."""
    if room not in ROOMS:
        raise ConversationError(f"Unknown room {room!r}.")
    project = projects.load(project_id)
    items: list[FeedItem] = []
    unreadable: list[str] = []
    for index, task_run in enumerate(project.task_ids, 1):
        if run_id is not None and task_run != run_id:
            continue
        try:
            context = runs.load(task_run)
        except (OSError, ValueError):
            unreadable.append(task_run)
            continue
        if project_id_of(context) not in (None, project_id):
            continue
        items.extend(_task_items(project_id, task_run, index, context, events))
    sequence_of = {r: i for i, r in enumerate(project.task_ids, 1)}
    for e in ConversationStore(projects).read(project_id):
        if run_id is not None and e.run_id != run_id:
            continue
        items.append(FeedItem(_key(e.time, "project", e.run_id or "", e.id), e.time, "project", project_id, e.run_id, sequence_of.get(e.run_id or ""), e.room,
                              e.sender, e.recipient, e.kind, e.summary, e.status, e.id, e.reply_to, "", False, None, ""))
    if room != "general":
        items = [i for i in items if i.room == room]
    items.sort(key=lambda i: i.key)
    total = len(items)
    if after:
        items = [i for i in items if i.key > after]
    return items[-min(max(limit, 1), MAX_FEED):], unreadable, total


def room_counts(projects: ProjectStore, runs: RunStore, project_id: str) -> dict[str, int]:
    everything, _, _ = feed(projects, runs, project_id, room="general", limit=MAX_FEED)
    counts = {r: 0 for r in ROOMS}
    counts["general"] = len(everything)
    for item in everything:
        counts[item.room] += 1
    return counts
