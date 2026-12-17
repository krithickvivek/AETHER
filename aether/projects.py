"""Projects: the persistent group a task (a run) belongs to. This is the minimal foundation (Mission 2.6, "P0").

A **project** persists across tasks; a **task** is one execution and its identifier is the existing run id (the execution
id). Nothing about a run changes: a run only gains three notes (`project_id`, `task_title`, `task_sequence`), so every
existing run, URL and test keeps working and an older AETHER still loads a run that has them. A run without them is simply
"ungrouped".

Storage: `<runs folder>/projects/<project id>/project.json`, written atomically under a per-project lock. The folder has no
context.json, so `RunStore.list_runs` ignores it. The project's task list is a convenience index: the runs' own notes are
the truth, and `ProjectStore.rebuild_tasks` repairs the index from them.

Naming: a project gets a 2-4 word name. A name the user gave is preserved ("called X", "named X"). Otherwise a name is
inferred from the requirement with general rules (no prompt-specific cases). Only a request with nothing to name gets a
generic title.

Nothing here runs a model, contacts a network or touches a project's files.
"""

import json
import re
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from aether import fileio
from aether.context import ProjectContext, RunStore, now
from aether.schema import KIND_PROJECT, SCHEMA_VERSION, SchemaError, VERSION_KEY, check_type, upgrade

PROJECTS_DIR = "projects"
NOTE_PROJECT, NOTE_TITLE, NOTE_SEQUENCE = "project_id", "task_title", "task_sequence"
NAME_USER, NAME_INFERRED, NAME_GENERIC = "user", "inferred", "generic"
MAX_NAME_WORDS = 4
MAX_NAME_CHARS = 60
MAX_TITLE_CHARS = 80
ACTIVE, ARCHIVED = "active", "archived"
ORIGIN_NEW, ORIGIN_IMPORTED = "new", "imported"


# ------------------------------------------------------------------ naming

# Whole phrases that only introduce a request ("please build me a ...").
_LEAD_PHRASES = (
    r"i (?:want|need|would like|d like|wish) (?:you )?to", r"i (?:want|need|would like|d like)", r"can you", r"could you",
    r"would you", r"help me(?: to)?", r"let'?s", r"please", r"kindly", r"we (?:want|need) to", r"we need",
)
# Verbs that start a request. They are removed from the name; `_VERB_TITLES` may use them for a generic title.
_VERBS = {
    "build", "create", "make", "develop", "write", "implement", "generate", "design", "draft", "set", "setup", "add", "improve",
    "optimize", "optimise", "refactor", "fix", "debug", "review", "explain", "analyse", "analyze", "audit", "document",
    "migrate", "convert", "update", "extend", "enhance", "test", "check", "inspect", "describe", "summarise", "summarize",
    "give", "show", "tell", "do", "run", "need", "want", "get",
}
_VERB_TITLES = {
    "review": "Code Review", "audit": "Code Review", "inspect": "Code Review", "check": "Code Review",
    "explain": "Project Explanation", "describe": "Project Explanation", "summarise": "Project Explanation",
    "summarize": "Project Explanation", "debug": "Bug Fix", "fix": "Bug Fix", "improve": "Code Improvement",
    "optimize": "Code Improvement", "optimise": "Code Improvement", "refactor": "Code Improvement",
    "enhance": "Code Improvement", "design": "Design Task", "document": "Documentation Task",
    "test": "Testing Task", "migrate": "Migration Task", "convert": "Conversion Task",
}
_FILLER = {
    "a", "an", "the", "some", "any", "my", "our", "your", "me", "us", "new", "simple", "basic", "small", "quick", "little",
    "existing", "current", "whole", "entire", "full", "complete", "good", "nice", "great", "better", "proper", "real",
    "that", "this", "these", "those", "it", "its", "using", "use", "uses", "please", "just", "also", "very", "really",
    "own", "one", "from", "scratch", "up", "out", "all", "so", "i", "we", "you", "can", "could", "would", "should", "will",
    "is", "are", "be", "been", "being", "of", "and", "or", "but", "then", "now", "like", "wanted", "needed",
}
# A word that ends the noun phrase ("expense tracker WITH categories", "an api THAT returns ...").
_STOP_WORDS = {
    "with", "that", "which", "where", "when", "who", "whose", "for", "to", "so", "because", "using", "in", "on", "at", "by",
    "into", "from", "as", "about", "than", "while", "where", "should", "must", "can", "will", "has", "have", "lets", "let",
    "allowing", "allows", "including", "includes", "containing", "contains", "supporting", "supports", "where", "such",
    "if", "unless", "via", "per", "over", "under", "within", "without", "after", "before", "through", "my", "our", "of", "and", "or",
}
# Nouns that name no particular project on their own ("an app", "the code").
_GENERIC_NOUNS = {
    "app", "apps", "application", "applications", "project", "projects", "program", "programs", "code", "codebase", "codebases",
    "software", "system", "systems", "tool", "tools", "thing", "things", "website", "site", "page", "pages", "repo",
    "repository", "script", "scripts", "service", "services", "solution", "platform", "product", "files", "file", "folder",
    "bug", "bugs", "issue", "issues", "error", "errors", "problem", "problems", "feature", "features", "functionality",
    "stuff", "work", "task", "tasks", "something", "anything", "everything", "api", "apis",
}
_ACRONYMS = {"api": "API", "apis": "APIs", "rest": "REST", "sql": "SQL", "cli": "CLI", "ui": "UI", "ux": "UX", "ml": "ML",
             "ai": "AI", "db": "DB", "http": "HTTP", "json": "JSON", "html": "HTML", "css": "CSS", "csv": "CSV", "pdf": "PDF",
             "crud": "CRUD", "iot": "IoT", "gui": "GUI", "etl": "ETL", "nlp": "NLP", "ocr": "OCR", "jwt": "JWT", "sdk": "SDK"}
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'+#.\-]*")

# "called X", "named X", "name it X", "titled X": the name is the quoted text, or up to four words after the cue.
_NAME_CUE = re.compile(
    r"""(?:\b(?:called|named|titled|dubbed)\b|\bname (?:it|the (?:project|app|application|tool|site|website|system))\b|\bproject name (?:is|:)\b)"""
    r"""\s*[:\-]?\s*(?:"([^"\n]{2,60})"|“([^”\n]{2,60})”|'([^'\n]{2,60})'|((?:[A-Za-z0-9][\w\-]*)(?:[ \t]+[A-Za-z0-9][\w\-]*){0,3}))""",
    re.IGNORECASE)
_NAME_END = {"that", "which", "where", "when", "who", "with", "for", "to", "so", "because", "using", "in", "on", "and", "or",
             "should", "must", "can", "will", "is", "it", "then", "but", "by", "from", "as", "has", "have", "lets", "let"}


def _clean_name_words(words: list[str]) -> list[str]:
    return [w.strip(".,;:!?()[]{}\"'") for w in words if w.strip(".,;:!?()[]{}\"'")]


def _user_given_name(text: str) -> str | None:
    """A name the user gave, kept as typed (at most four words). None when there is none."""
    for match in _NAME_CUE.finditer(text):
        quoted = next((g for g in match.groups()[:3] if g), None)
        if quoted:
            words = _clean_name_words(quoted.split())
        else:
            words = []
            for word in _clean_name_words((match.group(4) or "").split()):
                if word.lower() in _NAME_END:
                    break
                words.append(word)
        if words:
            return " ".join(words[:MAX_NAME_WORDS])[:MAX_NAME_CHARS]
    return None


def _style(word: str) -> str:
    lowered = word.lower()
    if lowered in _ACRONYMS:
        return _ACRONYMS[lowered]
    if any(c.isupper() for c in word[1:]) or "." in word:   # "FastAPI", "Node.js": already styled by the user
        return word
    return word[:1].upper() + word[1:].lower()


def _strip_leading(text: str) -> str:
    lowered = text.lower().strip()
    changed = True
    while changed:
        changed = False
        for phrase in _LEAD_PHRASES:
            match = re.match(rf"^{phrase}\b[\s,]*", lowered)
            if match:
                lowered, changed = lowered[match.end():], True
    return lowered


def _inferred_name(text: str) -> tuple[str, str]:
    """(name, source): a descriptive 2-4 word name from the request, or a generic title when there is nothing to name."""
    # The first sentence carries the subject; later sentences are detail.
    first = re.split(r"(?<=[.!?])\s+|\n", text.strip(), maxsplit=1)[0]
    lowered = _strip_leading(first)
    tokens = [t.lower().rstrip(".") if t.lower().endswith(".") else t.lower() for t in _WORD.findall(lowered)]
    lead_verb = next((t for t in tokens if t in _VERBS), None)
    # Drop everything up to and including the leading verb(s) ("build me a ...", "please fix the ...").
    index = 0
    while index < len(tokens) and (tokens[index] in _VERBS or tokens[index] in _FILLER):
        index += 1
    phrase: list[str] = []
    for token in tokens[index:]:
        if token in _STOP_WORDS:
            break
        if token in _FILLER:
            continue
        phrase.append(token)
    specific = [t for t in phrase if t not in _GENERIC_NOUNS]
    if not specific:   # nothing that names this project in particular
        return _VERB_TITLES.get(lead_verb or "", "New Project"), NAME_GENERIC
    if len(phrase) > MAX_NAME_WORDS:   # keep the end: the head noun is last ("... management application")
        phrase = phrase[-MAX_NAME_WORDS:]
        while phrase and phrase[0] in _GENERIC_NOUNS and len(phrase) > 2 and any(t not in _GENERIC_NOUNS for t in phrase[1:]):
            phrase = phrase[1:]
    if len(phrase) == 1:
        phrase.append("project")
    return " ".join(_style(w) for w in phrase)[:MAX_NAME_CHARS], NAME_INFERRED


def name_project(requirement: str) -> tuple[str, str]:
    """(name, source) for a new project: the user's own name if there is one, else an inferred or generic name."""
    text = " ".join(requirement.split())
    given = _user_given_name(text)
    if given:
        return given, NAME_USER
    return _inferred_name(text)


# ------------------------------------------------------------------ records

@dataclass
class Project:
    project_id: str
    name: str
    created_at: str
    updated_at: str
    name_source: str = NAME_INFERRED
    description: str = ""
    origin: str = ORIGIN_NEW
    status: str = ACTIVE
    task_ids: list[str] = field(default_factory=list)   # run ids, oldest first (an index; the runs' notes are the truth)
    # Existing-project ingestion (Checkpoint B). All optional: a project that was never imported has none of them in its file,
    # so an older AETHER reads it unchanged and a newer one reads an older file with these defaults.
    snapshot_ids: list[str] = field(default_factory=list)   # accepted snapshots, oldest first
    current_snapshot: str | None = None                      # the one later analysis reads
    import_info: dict = field(default_factory=dict)          # source label/hash, counts, manifest hash, keywords (never the absolute path)

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("snapshot_ids", "current_snapshot", "import_info"):
            if not data[key]:
                del data[key]
        return {VERSION_KEY: SCHEMA_VERSION, **data}


_TYPES = {"project_id": (str,), "name": (str,), "created_at": (str,), "updated_at": (str,), "name_source": (str,),
          "description": (str,), "origin": (str,), "status": (str,), "task_ids": (list,), "snapshot_ids": (list,),
          "current_snapshot": (str, type(None)), "import_info": (dict,)}


def project_from_dict(data) -> Project:
    """Load a saved project, tolerating missing optional fields and unknown ones. SchemaError if it cannot be used."""
    if not isinstance(data, dict):
        raise SchemaError("Project record must be an object.")
    data = upgrade(data, KIND_PROJECT, "Project record")
    missing = [n for n in ("project_id", "name", "created_at") if n not in data]
    if missing:
        raise SchemaError(f"Project record is missing required field(s): {', '.join(missing)}.")
    known = {f.name for f in fields(Project)}
    values = {k: v for k, v in data.items() if k in known}
    for key, expected in _TYPES.items():
        if key in values:
            check_type(values[key], expected, "Project record", key)
    values.setdefault("updated_at", values["created_at"])
    ids = values.get("task_ids", [])
    for item in ids:
        check_type(item, (str,), "Project record.task_ids", "value")
    if not str(values["project_id"]).isalnum():
        raise SchemaError("Project record: 'project_id' must be letters and digits.")
    return Project(**values)


# ------------------------------------------------------------------ run <-> project association (notes only)

def project_id_of(context: ProjectContext) -> str | None:
    value = context.notes.get(NOTE_PROJECT)
    return value if isinstance(value, str) and value.isalnum() else None


def task_sequence_of(context: ProjectContext) -> int | None:
    try:
        number = int(context.notes.get(NOTE_SEQUENCE, ""))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def task_title_of(context: ProjectContext) -> str | None:
    return context.notes.get(NOTE_TITLE) or None


def short_title(requirement: str) -> str:
    text = " ".join(requirement.split())
    return text if len(text) <= MAX_TITLE_CHARS else text[:MAX_TITLE_CHARS - 1].rstrip() + "…"


class ProjectNotFound(LookupError):
    """There is no saved project with this id."""


class ProjectUnreadable(ValueError):
    """A saved project exists but could not be read."""


@dataclass
class Assignment:
    """Where a new task will go. Nothing is written until `ProjectStore.commit` (so a refused request leaves no project)."""

    project: Project
    is_new: bool
    sequence: int
    title: str


class ProjectStore:
    def __init__(self, root: Path | RunStore):
        self.root = Path(root.root if isinstance(root, RunStore) else root) / PROJECTS_DIR

    # ---- paths
    def project_dir(self, project_id: str) -> Path:
        if not project_id.isalnum():
            raise ValueError(f"Invalid project id {project_id!r}.")
        return self.root / project_id

    def _lock_path(self, project_id: str) -> Path:
        return self.root / ".locks" / f"{self.project_dir(project_id).name}.lock"

    # ---- read
    def load(self, project_id: str) -> Project:
        try:
            text = fileio.read_text_retry(self.project_dir(project_id) / "project.json")
        except (FileNotFoundError, ValueError) as error:   # ValueError: an invalid id
            raise ProjectNotFound(project_id) from error
        except OSError as error:
            raise ProjectUnreadable("The project could not be read.") from error
        try:
            project = project_from_dict(json.loads(text))
        except (json.JSONDecodeError, SchemaError) as error:
            raise ProjectUnreadable(f"Project {project_id!r} is damaged or unsupported.") from error
        if project.project_id != project_id:
            raise ProjectUnreadable(f"Project folder {project_id!r} holds a record for another project.")
        return project

    def list_projects(self) -> list[Project]:
        """Readable projects, most recently updated first. A damaged one is skipped, never fatal."""
        if not self.root.is_dir():
            return []
        found = []
        for folder in self.root.iterdir():
            if folder.name.startswith(".") or not (folder / "project.json").is_file():
                continue
            try:
                found.append(self.load(folder.name))
            except (ProjectNotFound, ProjectUnreadable):
                continue
        return sorted(found, key=lambda p: (p.updated_at, p.project_id), reverse=True)

    # ---- write
    def _save(self, project: Project) -> None:
        folder = self.project_dir(project.project_id)
        folder.mkdir(parents=True, exist_ok=True)
        fileio.write_text_atomic(folder / "project.json", json.dumps(project.to_dict(), indent=2))

    def unique_name(self, name: str) -> str:
        taken = {p.name.lower() for p in self.list_projects()}
        if name.lower() not in taken:
            return name
        number = 2
        while f"{name} {number}".lower() in taken:
            number += 1
        return f"{name} {number}"

    def plan_assignment(self, requirement: str, project_id: str | None = None) -> Assignment:
        """Decide where a new task goes, without writing anything. An explicit project_id joins that project (ProjectNotFound
        if it does not exist, ProjectUnreadable if damaged); otherwise a new project is described, with a unique name."""
        title = short_title(requirement)
        if project_id is not None:
            project = self.load(project_id)
            return Assignment(project, False, len(project.task_ids) + 1, title)
        name, source = name_project(requirement)
        stamp = now()
        project = Project(project_id=uuid.uuid4().hex[:12], name=self.unique_name(name), created_at=stamp, updated_at=stamp,
                          name_source=source, description=short_title(requirement))
        return Assignment(project, True, 1, title)

    def commit(self, assignment: Assignment, run_id: str) -> Project:
        """Record that `run_id` is a task of the project, creating the project first if it is new. Idempotent for a run id."""
        project_id = assignment.project.project_id
        folder = self.project_dir(project_id)
        (self.root / ".locks").mkdir(parents=True, exist_ok=True)
        with fileio.exclusive_lock(self._lock_path(project_id)):
            try:
                project = self.load(project_id)
            except ProjectNotFound:
                if not assignment.is_new:
                    raise
                project = assignment.project
            if run_id not in project.task_ids:
                project.task_ids.append(run_id)
            project.updated_at = now()
            folder.mkdir(parents=True, exist_ok=True)
            self._save(project)
            return project

    def commit_import(self, project: Project, snapshot_id: str, info: dict) -> Project:
        """Record an accepted snapshot: create the project (origin "imported") if it is new, else add the snapshot to it and make it the
        current one. Atomic under the project's lock. Tasks of the project are untouched."""
        (self.root / ".locks").mkdir(parents=True, exist_ok=True)
        with fileio.exclusive_lock(self._lock_path(project.project_id)):
            try:
                saved = self.load(project.project_id)
            except ProjectNotFound:
                saved = project
                saved.origin = ORIGIN_IMPORTED
            if snapshot_id not in saved.snapshot_ids:
                saved.snapshot_ids.append(snapshot_id)
            saved.current_snapshot = snapshot_id
            saved.import_info = info
            saved.updated_at = now()
            self._save(saved)
            return saved

    def stamp(self, context: ProjectContext, assignment: Assignment) -> None:
        """Put the project association on a run's notes (idempotent; it only sets the three project notes)."""
        context.notes[NOTE_PROJECT] = assignment.project.project_id
        context.notes[NOTE_TITLE] = assignment.title
        context.notes[NOTE_SEQUENCE] = str(assignment.sequence)

    def touch(self, project_id: str) -> None:
        """Mark a project as just used (for ordering). Missing or damaged projects are ignored."""
        try:
            with fileio.exclusive_lock(self._lock_path(project_id)):
                project = self.load(project_id)
                project.updated_at = now()
                self._save(project)
        except (ProjectNotFound, ProjectUnreadable, OSError):
            return

    def rebuild_tasks(self, project_id: str, runs: RunStore) -> Project:
        """Repair the task index from the runs' own notes (the runs are the truth). Returns the repaired project."""
        found: list[tuple[int, str, str]] = []
        for run_id in runs.list_runs():
            try:
                context = runs.load(run_id)
            except (OSError, ValueError):
                continue
            if project_id_of(context) == project_id:
                found.append((task_sequence_of(context) or 10**6, context.created_at, run_id))
        (self.root / ".locks").mkdir(parents=True, exist_ok=True)
        with fileio.exclusive_lock(self._lock_path(project_id)):
            project = self.load(project_id)
            project.task_ids = [run_id for _, _, run_id in sorted(found)]
            self._save(project)
            return project


def tasks_of(project: Project, runs: RunStore) -> tuple[list[dict], list[str]]:
    """The project's tasks as plain dicts, oldest first, each read from its run. A run that cannot be read is listed in the
    second value (never silently dropped)."""
    tasks, unreadable = [], []
    for run_id in project.task_ids:
        try:
            context = runs.load(run_id)
        except (OSError, ValueError):
            unreadable.append(run_id)
            continue
        tasks.append({"run_id": run_id, "sequence": task_sequence_of(context), "title": task_title_of(context) or short_title(context.requirement),
                      "status": context.status, "created_at": context.created_at})
    return tasks, unreadable
