"""Architect Agent: decides how a project should be built, as structured data the Developer can follow.

The Architect never writes project files. It produces an `ArchitectureSpec`: application type, stack, modules, data
entities, API endpoints, the exact list of files to generate (with each file's purpose), dependencies and the reasons
for its choices. The spec is validated strictly (paths, sizes, names) before anything else sees it, and it is stored in
the run's notes, so it is part of what the user sees and approves at Checkpoint A. A model-made spec can only ever
name files the Workspace would accept; it cannot widen what the Developer is allowed to write.

Two architects exist: RuleBasedArchitect (deterministic, offline) and LLMArchitect (any LLMProvider, validated, with
one retry that tells the model what was wrong). FallbackArchitect uses the second and falls back to the first.
"""

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field

from aether.agents import Agent, AgentResult, Attempt
from aether.context import DONE, FAILED, ProjectContext
from aether.llm import LLMProvider, ProviderError, ProviderTruncated
from aether.models import Plan, TaskBrief
from aether.workspace import WorkspaceError, check_relative_path

NOTES_KEY = "architecture"
MAX_TEXT = 300            # longest single text field
MAX_ITEMS = 40            # longest list
MAX_ARCHITECTURE_FILES = 15   # what the prompt asks for; the Workspace's own limit (50) is only the last line of defence
APP_TYPES = ("cli_app", "web_app", "rest_api", "library", "data_app")
DEPENDENCY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,60}$")   # a package NAME only: never a URL, path or option


class ArchitectureError(ValueError):
    """An architecture was missing, malformed or unsafe. The message says exactly what was wrong."""


@dataclass
class FileSpec:
    path: str
    purpose: str


@dataclass
class Entity:
    name: str
    fields: list[str] = field(default_factory=list)


@dataclass
class Endpoint:
    method: str
    path: str
    summary: str


@dataclass
class Decision:
    topic: str
    choice: str
    reason: str


@dataclass
class ArchitectureSpec:
    app_type: str
    summary: str
    language: str
    stack: list[str]
    modules: list[str]
    entities: list[Entity]
    endpoints: list[Endpoint]
    files: list[FileSpec]
    dependencies: list[str]         # package names the project needs. AETHER never installs them.
    decisions: list[Decision]
    source: str = ""                # which architect produced it, e.g. "rule-based" or "ollama:llama3.2:1b"

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    def file_paths(self) -> list[str]:
        return [f.path for f in self.files]


# ----------------------------------------------------------------------------------------------- validation

def _text(value, where: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ArchitectureError(f"{where} must be text.")
    value = " ".join(value.split())
    if not value and not allow_empty:
        raise ArchitectureError(f"{where} must not be empty.")
    if len(value) > MAX_TEXT:
        raise ArchitectureError(f"{where} is longer than {MAX_TEXT} characters.")
    return value


def _items(value, where: str, minimum: int = 0) -> list:
    if not isinstance(value, list):
        raise ArchitectureError(f"{where} must be a list.")
    if len(value) > MAX_ITEMS:
        raise ArchitectureError(f"{where} has more than {MAX_ITEMS} entries.")
    if len(value) < minimum:
        raise ArchitectureError(f"{where} needs at least {minimum} entr{'y' if minimum == 1 else 'ies'}.")
    return value


def _objects(value, where: str, minimum: int = 0) -> list[dict]:
    items = _items(value, where, minimum)
    for item in items:
        if not isinstance(item, dict):
            raise ArchitectureError(f"Every entry of {where} must be an object.")
    return items


def spec_from_dict(data, source: str = "") -> ArchitectureSpec:
    """Build a validated spec from untrusted data (a model's JSON, or a stored note). Raises ArchitectureError."""
    if not isinstance(data, dict):
        raise ArchitectureError("The architecture must be a JSON object.")
    app_type = _text(data.get("app_type"), "app_type")
    if app_type not in APP_TYPES:
        raise ArchitectureError(f"app_type must be one of {', '.join(APP_TYPES)}, not {app_type!r}.")
    language = _text(data.get("language"), "language")
    if language.lower() != "python":
        raise ArchitectureError(f"Only Python projects can be generated at present, not {language!r}.")

    files = []
    for entry in _objects(data.get("files"), "files", minimum=1):
        path, purpose = _text(entry.get("path"), "A file path"), _text(entry.get("purpose"), "A file purpose")
        try:
            check_relative_path(path)
        except WorkspaceError as error:
            raise ArchitectureError(f"Unsafe file in the architecture: {error}") from error
        files.append(FileSpec(path, purpose))
    paths = [f.path.replace("\\", "/") for f in files]
    if len(set(p.lower() for p in paths)) != len(paths):
        raise ArchitectureError("The file list names the same file more than once.")
    if not any(p.lower().rsplit("/", 1)[-1] == "readme.md" for p in paths):
        raise ArchitectureError("The file list must include README.md (the project's documentation).")
    if len(files) > MAX_ARCHITECTURE_FILES:
        raise ArchitectureError(f"The architecture lists {len(files)} files; use at most {MAX_ARCHITECTURE_FILES}.")
    for f in files:
        f.path = f.path.replace("\\", "/")

    dependencies = []
    for name in _items(data.get("dependencies", []), "dependencies"):
        if not isinstance(name, str) or not DEPENDENCY_PATTERN.match(name):
            raise ArchitectureError(f"{name!r} is not a plain package name.")
        dependencies.append(name)

    entities = [Entity(_text(e.get("name"), "An entity name"),
                       [_text(x, "An entity field") for x in _items(e.get("fields", []), "An entity's fields")])
                for e in _objects(data.get("entities", []), "entities")]
    endpoints = []
    for e in _objects(data.get("endpoints", []), "endpoints"):
        method = _text(e.get("method"), "An endpoint method").upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise ArchitectureError(f"Unknown HTTP method {method!r}.")
        route = _text(e.get("path"), "An endpoint path")
        if not route.startswith("/"):
            raise ArchitectureError(f"An endpoint path must start with '/': {route!r}.")
        endpoints.append(Endpoint(method, route, _text(e.get("summary", ""), "An endpoint summary", allow_empty=True)))
    decisions = [Decision(_text(d.get("topic"), "A decision topic"), _text(d.get("choice"), "A decision choice"),
                          _text(d.get("reason", ""), "A decision reason", allow_empty=True))
                 for d in _objects(data.get("decisions", []), "decisions")]

    return ArchitectureSpec(
        app_type=app_type, summary=_text(data.get("summary"), "summary"), language="Python",
        stack=[_text(x, "A stack entry") for x in _items(data.get("stack", []), "stack")],
        modules=[_text(x, "A module") for x in _items(data.get("modules", []), "modules")],
        entities=entities, endpoints=endpoints, files=files, dependencies=dependencies, decisions=decisions,
        source=source or _text(data.get("source", ""), "source", allow_empty=True))


def architecture_from_context(context: ProjectContext) -> ArchitectureSpec | None:
    """The architecture stored with a run, re-validated on the way out. None if the run has none or it is invalid."""
    raw = context.notes.get(NOTES_KEY)
    if not raw:
        return None
    try:
        return spec_from_dict(json.loads(raw))
    except (ValueError, TypeError):
        return None


# ----------------------------------------------------------------------------------------------- architects

class Architect(ABC):
    name = "Architect"

    @abstractmethod
    def design(self, brief: TaskBrief, plan: Plan | None) -> ArchitectureSpec:
        """Return a validated architecture, or raise ArchitectureError."""


class RuleBasedArchitect(Architect):
    """A deterministic skeleton chosen from the detected features. It names no business entities: only a model (or
    the user) can know what the application's data is, so the entity list is left empty rather than invented."""

    name = "rule-based"

    def design(self, brief: TaskBrief, plan: Plan | None) -> ArchitectureSpec:
        features = set(brief.features)
        app_type = "rest_api" if "api" in features else "web_app" if "web_ui" in features else "cli_app"
        files = [FileSpec("README.md", "Setup, usage and how to run the tests"),
                 FileSpec("app/__init__.py", "Marks the application package"),
                 FileSpec("app/core.py", "The application's core logic, independent of any interface")]
        modules = ["app.core"]
        decisions = [Decision("Language", "Python (standard library only)", "Runs anywhere without installing anything")]
        if "database" in features:
            files.append(FileSpec("app/storage.py", "Saves and loads data with sqlite3"))
            modules.append("app.storage")
            decisions.append(Decision("Storage", "SQLite through sqlite3", "File-based, no server, in the standard library"))
        if "authentication" in features:
            files.append(FileSpec("app/auth.py", "Registration and login with salted, hashed passwords"))
            modules.append("app.auth")
        if "api" in features:
            files.append(FileSpec("app/api.py", "HTTP endpoints built on http.server"))
            modules.append("app.api")
        if "web_ui" in features:
            files.append(FileSpec("static/index.html", "The web page the user sees"))
        files += [FileSpec("main.py", "Entry point that starts the application"),
                  FileSpec("tests/__init__.py", "Marks the test package"),
                  FileSpec("tests/test_core.py", "Unit tests for the core logic")]
        spec = ArchitectureSpec(
            app_type=app_type, summary=f"A layered Python {app_type.replace('_', ' ')}: core logic kept apart from its interface.",
            language="Python", stack=["Python 3", "unittest"] + (["sqlite3"] if "database" in features else []),
            modules=modules, entities=[], endpoints=[], files=files, dependencies=[], decisions=decisions,
            source=self.name)
        return spec_from_dict(spec.to_dict(), self.name)  # the same checks as every other source


SYSTEM_PROMPT = (
    "You are the Architect of a software engineering team. You design the structure of a small Python project. "
    "Answer with one JSON object only, no prose."
)


def build_prompt(brief: TaskBrief, plan: Plan | None, problem: str = "") -> str:
    steps = "\n".join(f"{i}. [{s.phase}] {s.description}" for i, s in enumerate(plan.steps, 1)) if plan else "(no plan)"
    text = (
        f"Requirement: {brief.requirement}\nDetected features: {', '.join(brief.features) or 'none'}\n"
        f"Approved development plan:\n{steps}\n\n"
        "Return JSON with exactly these keys:\n"
        f'  "app_type": one of {list(APP_TYPES)}\n'
        '  "summary": one sentence\n  "language": "Python"\n'
        '  "stack": list of short strings\n  "modules": list of module names\n'
        '  "entities": list of {"name": str, "fields": [str]}\n'
        '  "endpoints": list of {"method": "GET|POST|PUT|PATCH|DELETE", "path": "/...", "summary": str}\n'
        '  "files": list of {"path": relative path, "purpose": str}  (3 to 15 files; types .py .md .txt .html .css .json .sql; '
        "include tests and a README; the standard library only)\n"
        '  "dependencies": list of package names (use [] unless essential)\n'
        '  "decisions": list of {"topic": str, "choice": str, "reason": str}\n'
    )
    if problem:
        text += f"\nYour previous answer was rejected: {problem}\nFix exactly that and answer again."
    return text


def _extract_json(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ArchitectureError("The model did not return valid JSON.") from error


class LLMArchitect(Architect):
    def __init__(self, provider: LLMProvider, attempts: int = 2, timeout: float | None = None):
        self.provider, self.attempts, self.timeout = provider, max(1, attempts), timeout
        self.name = provider.name

    def design(self, brief: TaskBrief, plan: Plan | None) -> ArchitectureSpec:
        problem = ""
        for _ in range(self.attempts):
            try:
                answer = self.provider.complete(SYSTEM_PROMPT, build_prompt(brief, plan, problem), max_tokens=1500,
                                                json_mode=True, timeout=self.timeout)
            except ProviderTruncated:
                problem = "The answer was cut off. Use fewer files and shorter descriptions."
                continue
            except ProviderError as error:
                raise ArchitectureError(str(error)) from error   # an unreachable model is not fixed by asking again
            try:
                return spec_from_dict(_extract_json(answer), self.name)
            except ArchitectureError as error:
                problem = str(error)
        raise ArchitectureError(f"The model's architecture was not acceptable: {problem}")


class FallbackArchitect(Architect):
    """Use `primary`; if it fails for any reason, use `fallback` and remember why."""

    def __init__(self, primary: Architect, fallback: Architect):
        self.primary, self.fallback = primary, fallback
        self.name = primary.name
        self.fallback_reason: str | None = None

    def design(self, brief: TaskBrief, plan: Plan | None) -> ArchitectureSpec:
        self.fallback_reason = None
        try:
            return self.primary.design(brief, plan)
        except Exception as error:
            self.fallback_reason = str(error) or type(error).__name__
            return self.fallback.design(brief, plan)


# ----------------------------------------------------------------------------------------------- the agent

class ArchitectAgent(Agent):
    """Runs after the Planner and before the Developer's approval checkpoint, so the architecture is on record when
    the user decides. It sets no project files and no plan: its only output is the validated architecture note."""

    name = "Architect"
    action = "Design architecture"
    depends_on = ("Planner",)

    def __init__(self, architect: Architect):
        self.architect = architect

    @property
    def handoff_label(self) -> str:
        return f"{self.name} ({self.architect.name})"

    def run(self, context: ProjectContext) -> AgentResult:
        if context.brief is None or context.plan is None:
            return AgentResult(FAILED, "There is no plan to design an architecture for.")
        try:
            spec = self.architect.design(context.brief, context.plan)
        except ArchitectureError as error:
            return AgentResult(FAILED, f"No acceptable architecture: {error}")
        result = AgentResult(DONE, f"{spec.app_type}, {len(spec.files)} files, {len(spec.modules)} modules ({spec.source})",
                             notes={NOTES_KEY: spec.to_json(), "architect_source": spec.source})
        reason = getattr(self.architect, "fallback_reason", None)
        if reason:
            result.notes["architect_fallback"] = reason
            result.attempts.append(Attempt("Design architecture with the language model", FAILED, reason))
        return result
