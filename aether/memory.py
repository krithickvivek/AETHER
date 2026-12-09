"""The Memory agent: persistent, approved, referenced project knowledge, kept apart from execution history.

Two different things, never mixed:
  execution history  what happened in each run (events, messages, files). It lives in the run's own folder and is the record of a run.
  persistent memory  short reusable lessons about *kinds of projects*, kept in one file (memory.json) beside the runs. Only knowledge
                     that was approved is stored, and each entry says exactly where it came from (run id, the review and test
                     status it was approved on, the message and event it rests on).

What may become memory (`consider`): only the outcome of a run that completed, whose review found no blocker or major finding and
whose tests did not fail. A failed, cancelled or unreviewed run, or one with open findings, is refused and the refusal is recorded;
nothing unverified is ever stored. The same run never stores twice, and equal knowledge is stored once.

What it answers (`handle`, an info_request with op "retrieve"): the stored entries that match the question, each with its provenance,
never entries from the run asking, and never anything that was not approved. It cannot be asked to store: only the Manager decides that.
"""

import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from aether.bus import Reply, Request
from aether.context import COMPLETED, DONE, ProjectContext, now
from aether.fileio import write_text_atomic
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json
from aether.tester import NOTES_KEY as TEST_KEY, load_test_report

MEMORY_FILE = "memory.json"
MAX_ENTRIES = 200
MAX_TEXT = 600
SCHEMA = 1
_WORDS = re.compile(r"[a-z][a-z0-9]{2,}")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "into", "app", "application", "project", "make", "build", "create", "simple"}


def keywords(*texts: str) -> list[str]:
    found = []
    for text in texts:
        for word in _WORDS.findall(str(text).lower()):
            if word not in _STOP and word not in found:
                found.append(word)
    return found[:40]


@dataclass
class MemoryEntry:
    id: str
    kind: str                 # "project-outcome"
    title: str
    text: str
    keywords: list[str]
    provenance: dict          # run_id, approved_on (review verdict, test status), messages, event
    created_at: str
    schema: int = SCHEMA


@dataclass
class Verdict:
    stored: bool
    reason: str
    entry: MemoryEntry | None = None


class MemoryStore:
    """memory.json: a list of approved entries. Reads tolerate a missing or damaged file (it then holds nothing); writes are atomic."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> list[MemoryEntry]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = []
        for item in raw.get("entries", []) if isinstance(raw, dict) else []:
            try:
                entries.append(MemoryEntry(id=str(item["id"]), kind=str(item["kind"]), title=str(item["title"]), text=str(item["text"])[:MAX_TEXT],
                                           keywords=[str(k) for k in item.get("keywords", [])][:40], provenance=dict(item.get("provenance", {})),
                                           created_at=str(item.get("created_at", ""))))
            except (KeyError, TypeError, ValueError):
                continue   # one damaged entry does not take the others with it
        return entries

    def add(self, entry: MemoryEntry) -> bool:
        with self._lock:
            entries = self.load()
            if any(e.id == entry.id for e in entries):
                return False
            entries.append(entry)
            write_text_atomic(self.path, json.dumps({"schema": SCHEMA, "entries": [asdict(e) for e in entries[-MAX_ENTRIES:]]}, indent=1))
            return True


def _entry_id(run_id: str) -> str:
    return f"mem-{run_id}"


def consider(store: MemoryStore, context: ProjectContext) -> Verdict:
    """Decide whether this finished run's outcome is approved reusable knowledge, and store it only if so."""
    if context.status != COMPLETED:
        return Verdict(False, f"The run is {context.status}, not completed, so its outcome is not approved knowledge.")
    if not context.files:
        return Verdict(False, "The run produced no files.")
    review = report_from_json(context.notes.get(REVIEW_KEY))
    if review is None:
        return Verdict(False, "The run was not reviewed, so nothing in it is verified.")
    blocking = [f for f in review.findings if f.severity in ("blocker", "major")]
    if blocking:
        return Verdict(False, f"The review still has {len(blocking)} blocker/major finding(s): unverified outcomes are not remembered.")
    tests = load_test_report(context.notes.get(TEST_KEY))
    if tests is not None and tests.status in ("failed", "error", "timeout", "killed"):
        return Verdict(False, f"The tests {tests.status}: unverified outcomes are not remembered.")
    if any(e.agent == "Safety" and e.status != DONE for e in context.events):
        return Verdict(False, "Safety intervened in this run, so its outcome is not remembered.")
    features = list(context.brief.features) if context.brief else []
    layout = sorted({f.path.split("/")[0] if "/" in f.path else f.path for f in context.files})[:12]
    text = (f"A '{context.project_type or 'project'}' project for \"{context.requirement[:160]}\" completed with {len(context.files)} files "
            f"({', '.join(layout)}); review: {review.verdict}"
            + (f"; tests: {tests.status}" if tests else "; tests were not run") + ".")
    approved_on = {"review": review.verdict, "tests": tests.status if tests else "not run", "files": len(context.files)}
    entry = MemoryEntry(_entry_id(context.run_id), "project-outcome", f"{context.project_type or 'project'}: {context.requirement[:60]}", text[:MAX_TEXT],
                        keywords(context.requirement, context.project_type or "", " ".join(features)),
                        {"run_id": context.run_id, "approved_on": approved_on, "completed_at": now()}, now())
    same = next((e for e in store.load() if e.text == entry.text and e.id != entry.id), None)
    if same is not None:
        return Verdict(False, f"Equivalent knowledge is already stored (from run {same.provenance.get('run_id')}).")
    if not store.add(entry):
        return Verdict(False, "This run's outcome is already stored.")
    return Verdict(True, "Stored: completed, reviewed without blocking findings.", entry)


class MemoryAgent:
    service = True   # answers requests from other agents; the Manager does not schedule it
    name = "Memory"

    def __init__(self, store: MemoryStore):
        self.store = store

    def handle(self, request: Request) -> Reply:
        payload = request.message.payload
        if payload.get("op") != "retrieve":
            return Reply("declined", "Memory only answers retrieve requests; storing is decided by the Manager.", action="Decline a request")
        query = keywords(payload.get("query", ""), " ".join(payload.get("features", []) or []))
        own = request.context.run_id
        scored = []
        for entry in self.store.load():
            if entry.provenance.get("run_id") == own:
                continue   # a run's own outcome is history, not memory
            overlap = len(set(query) & set(entry.keywords))
            if overlap:
                scored.append((overlap, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1].created_at), reverse=False)
        top = [e for _, e in scored[:3]]
        memories = [{"id": e.id, "title": e.title, "text": e.text, "provenance": e.provenance} for e in top]
        summary = f"{len(memories)} relevant memor{'y' if len(memories) == 1 else 'ies'} found" if memories else "No stored memory matches"
        return Reply(DONE, summary, {"memories": memories, "query": query}, action="Retrieve stored knowledge")
