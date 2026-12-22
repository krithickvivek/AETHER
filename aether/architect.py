"""Architect Agent: decides how a project should be built, as structured data the Developer can follow.

The Architect never writes project files. It produces an `ArchitectureSpec`: application type, stack, modules, data
entities, API endpoints, the exact list of files to generate (with each file's purpose), dependencies and the reasons
for its choices. The spec is validated strictly (paths, sizes, names) before anything else sees it, and it is stored in
the run's notes, so it is part of what the user sees and approves at Checkpoint A. A model-made spec can only ever
name files the Workspace would accept; it cannot widen what the Developer is allowed to write.

Two architects exist: RuleBasedArchitect (deterministic, offline) and LLMArchitect (any LLMProvider, validated, with
one retry that tells the model what was wrong). FallbackArchitect uses the second and falls back to the first.

The data model is NOT part of the architecture request. When the request needs a database, ArchitectAgent makes one more,
focused request through DataModelDesigner: requirement + the chosen architecture -> the data model alone, validated by
aether/data_model.py, with at most one retry that quotes the exact validation error and asks for the data model only. If
both answers fail, the architecture is kept and the data model is recorded as unavailable (never a partial model). The
outcome is stored in the run's notes (GENERATION_KEY) so Checkpoint A can say how the data model came about.

Requirement coverage (aether/coverage.py): the requirements stated in the ORIGINAL request (entities, fields, relationships,
interface, technology constraints) are listed in the architecture prompt. A valid model answer that still misses a critical
one is not silently accepted: when an attempt is left (the limit stays 2), it is spent on a focused correction that names
exactly the missing requirements and quotes the previous design; the design that misses fewer is kept (never neither: a
valid design is not thrown away because its correction failed). Nothing is ever added to a design by AETHER itself. After
the data model, ArchitectAgent checks the final design and stores the report (coverage.NOTES_KEY) for Checkpoint A.
"""

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field

from aether.agents import Agent, AgentResult, Attempt
from aether.context import DONE, FAILED, ProjectContext
from aether.coverage import NOTES_KEY as COVERAGE_KEY, Requirement, check_coverage, correction_text, extract_requirements, requirement_lines
from aether.data_model import BINDING_KEY as DATA_MODEL_BINDING_KEY, RESPONSE_SHAPE as DATA_MODEL_SHAPE, TYPES as DATA_TYPES, DataModel, DataModelError, bind, model_from_dict
from aether.llm import LLMProvider, ProviderError, ProviderTruncated
from aether.model_evidence import (
    ACCEPTED, ARCHITECTURE as ARCHITECTURE_REQUEST, DATA_MODEL as DATA_MODEL_REQUEST, FAILED as CALL_FAILED, REJECTED, ModelCall,
    make_call, mark_retries, provider_stage, utc_now, write_evidence,
)
from aether.models import Plan, TaskBrief
from aether.workspace import WorkspaceError, check_relative_path

NOTES_KEY = "architecture"
GENERATION_KEY = "data_model_generation"   # how the data model came about: see DataModelOutcome
GENERATED, GENERATED_AFTER_RETRY, UNAVAILABLE, NOT_REQUIRED = "generated", "generated_after_retry", "unavailable", "not_required"
GENERATION_STATUSES = (GENERATED, GENERATED_AFTER_RETRY, UNAVAILABLE, NOT_REQUIRED)
EVIDENCE_NOTE = "model_evidence"   # one line: how many model requests were recorded and where (the records are not in the notes)
MAX_TEXT = 300            # longest single text field
MAX_ITEMS = 40            # longest list
MAX_ARCHITECTURE_FILES = 15   # what the prompt asks for; the Workspace's own limit (50) is only the last line of defence
APP_TYPES = ("cli_app", "web_app", "rest_api", "library", "data_app")
DEPENDENCY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,60}$")   # a package NAME only: never a URL, path or option


class ArchitectureDataModelError(ValueError):
    pass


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
    data_model: DataModel | None = None   # tables, keys and relationships; only for a request that needs a database (aether/data_model.py)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["data_model"] = self.data_model.to_dict() if self.data_model is not None else None
        return data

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
    """Build a validated spec from untrusted data (a model's JSON, or a stored note). Raises ArchitectureError; a spec whose only
    problem is its data model raises DataModelRejected (a subclass), so a caller can keep the rest of the design."""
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

    spec = ArchitectureSpec(
        app_type=app_type, summary=_text(data.get("summary"), "summary"), language="Python",
        stack=[_text(x, "A stack entry") for x in _items(data.get("stack", []), "stack")],
        modules=[_text(x, "A module") for x in _items(data.get("modules", []), "modules")],
        entities=entities, endpoints=endpoints, files=files, dependencies=dependencies, decisions=decisions,
        source=source or _text(data.get("source", ""), "source", allow_empty=True))
    raw_model = data.get("data_model")
    if raw_model not in (None, {}):
        try:
            spec.data_model = model_from_dict(raw_model)
        except DataModelError as error:
            raise DataModelRejected(f"data_model: {error}", spec) from error
    return spec


class DataModelRejected(ArchitectureError):
    """Everything in the architecture is valid except its data model. `spec` is the architecture without it."""

    def __init__(self, message: str, spec: ArchitectureSpec):
        super().__init__(message)
        self.spec = spec


def architecture_from_context(context: ProjectContext) -> ArchitectureSpec | None:
    """The architecture stored with a run, re-validated on the way out. None if the run has none or it is invalid."""
    raw = context.notes.get(NOTES_KEY)
    if not raw:
        return None
    try:
        return spec_from_dict(json.loads(raw))
    except DataModelRejected as rejected:   # a damaged data model must not take the rest of the design with it
        return rejected.spec
    except (ValueError, TypeError):
        return None


def stored_architecture(context: ProjectContext) -> dict | None:
    """The architecture note as stored (parsed, not validated), for reporting why a data model was not used."""
    try:
        data = json.loads(context.notes.get(NOTES_KEY) or "null")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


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


def wants_data_model(brief: TaskBrief) -> bool:
    """A data model is designed only when the request needs a database: no other project is given one."""
    return "database" in brief.features


ARCHITECTURE_PREVIOUS_CHARS = 3000   # how much of a valid but incomplete design is quoted back with a coverage correction


def build_prompt(brief: TaskBrief, plan: Plan | None, problem: str = "", requirements: list[Requirement] | None = None,
                 previous: str = "", correction: str = "") -> str:
    steps = "\n".join(f"{i}. [{s.phase}] {s.description}" for i, s in enumerate(plan.steps, 1)) if plan else "(no plan)"
    text = (
        f"Requirement: {brief.requirement}\nDetected features: {', '.join(brief.features) or 'none'}\n"
        + (f"Stated in the requirement (the design must cover every one):\n{listed}\n" if (listed := requirement_lines(requirements or [])) else "")
        + f"Approved development plan:\n{steps}\n\n"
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
    # The database design is asked for separately (DataModelDesigner): in one combined answer a small model mixed the data
    # model's typed fields into "entities" (validation on 21 December 2026), so this request never mentions it.
    if correction:   # a valid design that missed stated requirements: quote it and ask for exactly the missing ones
        text += (f"\nYour previous design:\n{previous[:ARCHITECTURE_PREVIOUS_CHARS]}\n{correction}\n"
                 "Answer with the complete corrected JSON.")
    elif problem:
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
        self.calls: list[ModelCall] = []   # evidence of the last design(): one record per attempt (aether/model_evidence.py)
        self.correction = ""               # the coverage correction asked for in the last design(), if any
        self.correction_missing: list[str] = []

    def design(self, brief: TaskBrief, plan: Plan | None) -> ArchitectureSpec:
        problem, previous = "", ""
        self.calls, self.correction, self.correction_missing = [], "", []
        requirements = extract_requirements(brief.requirement, brief.features)
        valid: list[tuple[int, int, ArchitectureSpec, ModelCall]] = []   # (critical requirements missed, attempt, design, its record)
        for number in range(1, self.attempts + 1):
            correction = self.correction if valid and number == valid[-1][1] + 1 else ""
            prompt, started = build_prompt(brief, plan, problem, requirements, previous, correction), utc_now()
            record = lambda answer, outcome, stage=None, reason="": self.calls.append(make_call(   # noqa: E731
                ARCHITECTURE_REQUEST, self.name, number, self.attempts, started, prompt, answer, outcome, stage, reason))
            try:
                answer = self.provider.complete(SYSTEM_PROMPT, prompt, max_tokens=1500, json_mode=True, timeout=self.timeout)
            except ProviderTruncated as error:
                record(error.partial, CALL_FAILED, "truncated", str(error))
                problem = "The answer was cut off. Use fewer files and shorter descriptions."
                continue
            except ProviderError as error:
                record(None, CALL_FAILED, provider_stage(error), str(error))
                if valid:   # the correction could not be made: the valid design stands
                    break
                mark_retries(self.calls)
                raise ArchitectureError(str(error)) from error   # an unreachable model is not fixed by asking again
            try:
                data = _extract_json(answer)
            except ArchitectureError as error:
                record(answer, REJECTED, "parse", str(error))
                problem = str(error)
                continue
            if isinstance(data, dict):
                # Not asked for here: the data model comes only from DataModelDesigner's own validated request.
                data = {k: v for k, v in data.items() if k != "data_model"}
            try:
                spec = spec_from_dict(data, self.name)
            except ArchitectureError as error:
                record(answer, REJECTED, "validation", str(error))
                problem = str(error)
                continue
            missing = check_coverage(requirements, spec).missing_critical
            gaps = "Valid, but it does not cover: " + "; ".join(i.text for i in missing) if missing else ""
            if missing and number < self.attempts and not valid:
                record(answer, REJECTED, "coverage", gaps)
                valid.append((len(missing), number, spec, self.calls[-1]))
                self.correction = correction_text(check_coverage(requirements, spec))
                self.correction_missing = [i.text for i in missing]
                previous = answer
                continue
            record(answer, ACCEPTED, "coverage" if missing else None, gaps)
            valid.append((len(missing), number, spec, self.calls[-1]))
            break
        mark_retries(self.calls)
        if not valid:
            raise ArchitectureError(f"The model's architecture was not acceptable: {problem}")
        best = min(valid, key=lambda v: (v[0], -v[1]))   # fewest critical gaps; on a tie, the corrected one
        for gaps_count, _, _, call in valid:
            if call is best[3]:
                call.outcome, call.failure_stage = ACCEPTED, ("coverage" if gaps_count else None)
            else:
                call.outcome, call.failure_stage = REJECTED, "coverage"
        return best[2]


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


# ----------------------------------------------------------------------------------------------- the data model

DATA_MODEL_SYSTEM = ("You are the database designer of a software engineering team. You design the relational data model of a "
                     "small Python project. Answer with one JSON object only, no prose.")
DATA_MODEL_ATTEMPTS = 2          # the first answer and at most one corrected answer
PREVIOUS_ANSWER_CHARS = 2000     # how much of a rejected answer is quoted back (the prompt must fit a small context window)


@dataclass
class DataModelOutcome:
    status: str                          # one of GENERATION_STATUSES
    model: DataModel | None = None       # set only for generated / generated_after_retry, and always fully validated
    attempts: int = 0                    # model requests made
    reason: str = ""                     # for unavailable: the last validation error (or why no request could be made)
    problems: list[str] = field(default_factory=list)   # the reason each rejected answer was rejected, in order
    source: str = ""                     # the provider that answered

    def to_json(self) -> str:
        return json.dumps({"status": self.status, "attempts": self.attempts, "reason": self.reason,
                           "problems": self.problems, "source": self.source}, sort_keys=True)


def generation_from_notes(notes: dict) -> dict | None:
    """The stored data-model generation record, or None if there is none or it is damaged (never guessed)."""
    try:
        data = json.loads(notes.get(GENERATION_KEY) or "null")
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("status") not in GENERATION_STATUSES:
        return None
    return data


def data_model_prompt(brief: TaskBrief, spec: ArchitectureSpec, problem: str = "", previous: str = "") -> str:
    entities = "; ".join(f"{e.name} ({', '.join(e.fields)})" if e.fields else e.name for e in spec.entities)
    decisions = "; ".join(f"{d.topic}: {d.choice}" for d in spec.decisions)
    text = (
        f"Requirement: {brief.requirement}\n"
        f"Architecture: {spec.summary} Modules: {', '.join(spec.modules) or 'none'}. Decisions: {decisions or 'none'}.\n"
        f"Entities named so far: {entities or 'none; take them from the requirement'}\n\n"
        "Design the database for this project: one table per entity, plus a join table for each many-to-many relationship.\n"
        "Return ONLY the data model as this JSON object (no other keys, not the architecture):\n"
        f"{DATA_MODEL_SHAPE}\n"
        "Rules:\n"
        "- table and field names are lowercase identifiers such as course_id\n"
        f"- every field is an object with a name and a type from {list(DATA_TYPES)}\n"
        "- every table has a primary key (usually an integer field named id)\n"
        '- a foreign key field says which key it points at, for example "references": "students.id"\n'
        '- one-to-many: "from" is the one side, "to" is the many side, "field" is the foreign key field in "to"\n'
        '- many-to-many: name the join table in "via"; the join table has a foreign key to each side\n'
        "- mark a field \"required\": false only when it may be empty\n"
    )
    if problem:
        text += (f"\nYour previous data model was rejected: {problem}\n"
                 f"Your previous answer was:\n{previous[:PREVIOUS_ANSWER_CHARS]}\n"
                 "Correct only the data model and return the whole corrected data model in the shape above. "
                 "Do not return the architecture.")
    return text


class _NotJSON(DataModelError):
    """The answer could not be parsed at all (as opposed to parsed and refused by the validation)."""


def _data_model_answer(answer: str) -> DataModel:
    """Validate one answer. The only envelope accepted is an object whose single key is "data_model"; nothing is repaired."""
    try:
        data = _extract_json(answer)
    except ArchitectureError as error:
        raise _NotJSON("The answer was not valid JSON.") from error
    if isinstance(data, dict) and set(data) == {"data_model"}:
        data = data["data_model"]
    return model_from_dict(data)


class DataModelDesigner:
    """The Architect's focused data-model request: asked only for a project that needs a database, answered with the data
    model alone, validated by aether/data_model.py, asked again at most once with the exact error."""

    def __init__(self, provider: LLMProvider, attempts: int = DATA_MODEL_ATTEMPTS, timeout: float | None = None):
        self.provider, self.attempts, self.timeout = provider, max(1, min(attempts, DATA_MODEL_ATTEMPTS)), timeout
        self.name = provider.name
        self.calls: list[ModelCall] = []   # evidence of the last design(): one record per attempt (aether/model_evidence.py)

    def design(self, brief: TaskBrief, spec: ArchitectureSpec) -> DataModelOutcome:
        self.calls = []
        if not wants_data_model(brief):
            return DataModelOutcome(NOT_REQUIRED, reason="The request does not need a database.", source=self.name)
        outcome = DataModelOutcome(UNAVAILABLE, source=self.name)
        problem, previous = "", ""
        for number in range(1, self.attempts + 1):
            outcome.attempts = number
            prompt, started = data_model_prompt(brief, spec, problem, previous), utc_now()
            record = lambda answer, result, stage=None, reason="": self.calls.append(make_call(   # noqa: E731
                DATA_MODEL_REQUEST, self.name, number, self.attempts, started, prompt, answer, result, stage, reason))
            try:
                answer = self.provider.complete(DATA_MODEL_SYSTEM, prompt, max_tokens=1500, json_mode=True, timeout=self.timeout)
            except ProviderTruncated as error:
                record(error.partial, CALL_FAILED, "truncated", str(error))
                problem, previous = "The answer was cut off before it ended. Use short names and only the fields the requirement needs.", ""
                outcome.problems.append(problem)
                continue
            except ProviderError as error:   # an unreachable model or the memory guard: asking again would not help
                record(None, CALL_FAILED, provider_stage(error), str(error))
                outcome.reason = f"The data model could not be requested: {error}"
                mark_retries(self.calls)
                return outcome
            try:
                model = _data_model_answer(answer)
            except DataModelError as error:
                record(answer, REJECTED, "parse" if isinstance(error, _NotJSON) else "validation", str(error))
                problem, previous = str(error), answer
                outcome.problems.append(problem)
                continue
            record(answer, ACCEPTED)
            mark_retries(self.calls)
            outcome.status, outcome.model = (GENERATED if number == 1 else GENERATED_AFTER_RETRY), model
            return outcome
        mark_retries(self.calls)
        outcome.reason = f"Rejected {outcome.attempts} times by the data-model validation; last reason: {problem}"
        return outcome


# ----------------------------------------------------------------------------------------------- the agent

class ArchitectAgent(Agent):
    """Runs after the Planner and before the Developer's approval checkpoint, so the architecture is on record when
    the user decides. It sets no project files and no plan: its only output is the validated architecture note."""

    name = "Architect"
    action = "Design architecture"
    depends_on = ("Planner",)

    def __init__(self, architect: Architect, data_modeler: DataModelDesigner | None = None, evidence_store=None):
        self.architect = architect
        self.data_modeler = data_modeler   # None: no language model, so no data model is designed (as before)
        self.evidence_store = evidence_store   # a RunStore: model requests are recorded in the run's folder (None: kept in memory only)
        self.last_evidence: list[ModelCall] = []

    def _model_calls(self) -> list[ModelCall]:
        architect = getattr(self.architect, "primary", self.architect)
        return list(getattr(architect, "calls", [])) + (list(self.data_modeler.calls) if self.data_modeler is not None else [])

    def _keep_evidence(self, context: ProjectContext) -> str:
        """Store this run's model-request records; returns the short note for the run (never raises: evidence must not fail a run)."""
        self.last_evidence = self._model_calls()
        if not self.last_evidence:
            return ""
        if self.evidence_store is None:
            return f"{len(self.last_evidence)} model request(s) made; not recorded (no run storage)."
        try:
            write_evidence(self.evidence_store, context.run_id, self.last_evidence)
        except (OSError, ValueError) as error:
            return f"{len(self.last_evidence)} model request(s) made; the record could not be saved ({type(error).__name__})."
        return f"{len(self.last_evidence)} model request(s) recorded in the run folder (python -m aether.model_evidence {context.run_id})."

    @property
    def handoff_label(self) -> str:
        return f"{self.name} ({self.architect.name})"

    def run(self, context: ProjectContext) -> AgentResult:
        if context.brief is None or context.plan is None:
            return AgentResult(FAILED, "There is no plan to design an architecture for.")
        try:
            spec = self.architect.design(context.brief, context.plan)
        except ArchitectureError as error:
            note = self._keep_evidence(context)
            return AgentResult(FAILED, f"No acceptable architecture: {error}", notes={EVIDENCE_NOTE: note} if note else {})
        notes = {"data_model_note": "", GENERATION_KEY: ""}
        spec.data_model = None   # an architecture never carries its own data model: only the separate request below makes one
        failed: list[Attempt] = []
        if self.data_modeler is not None:
            outcome = self.data_modeler.design(context.brief, spec)
            notes[GENERATION_KEY] = outcome.to_json()
            spec.data_model = outcome.model
            for number, problem in enumerate(outcome.problems, 1):
                failed.append(Attempt(f"Design the data model with the language model (attempt {number} of {self.data_modeler.attempts})",
                                      FAILED, problem))
            if outcome.status == UNAVAILABLE and not outcome.problems:   # no answer to reject: the request itself failed
                failed.append(Attempt("Design the data model with the language model", FAILED, outcome.reason))
            if outcome.status == UNAVAILABLE:
                notes["data_model_note"] = f"No data model is available: {outcome.reason} The rest of the design is kept."
        # the binding says which run, requirement and plan the data model belongs to; an empty binding clears an older one
        notes[DATA_MODEL_BINDING_KEY] = bind(spec.data_model, context) if spec.data_model is not None else ""
        tables = (f", data model: {len(spec.data_model.tables)} tables" if spec.data_model is not None
                  else ", data model unavailable" if notes["data_model_note"] else "")
        # the ORIGINAL request is the source of truth for what the design must cover (never the plan or a model's paraphrase)
        report = check_coverage(extract_requirements(context.requirement or context.brief.requirement, context.brief.features),
                                spec, spec.data_model)
        primary = getattr(self.architect, "primary", self.architect)
        if not getattr(self.architect, "fallback_reason", None) and getattr(primary, "correction", ""):
            report.correction = primary.correction
            failed.insert(0, Attempt("Cover the requirements stated in the request (correction asked for)", FAILED,
                                     "Missing from the first valid design: " + "; ".join(primary.correction_missing)))
        notes[COVERAGE_KEY] = report.to_json()
        covered = (f", requirements: {report.count('covered')} of {len(report.items)} covered"
                   + (f", {len(report.missing_critical)} missing" if report.missing_critical else "")) if report.items else ""
        result = AgentResult(DONE, f"{spec.app_type}, {len(spec.files)} files, {len(spec.modules)} modules{tables}{covered} ({spec.source})",
                             notes={NOTES_KEY: spec.to_json(), "architect_source": spec.source, **notes})
        reason = getattr(self.architect, "fallback_reason", None)
        if reason:
            result.notes["architect_fallback"] = reason
            result.attempts.append(Attempt("Design architecture with the language model", FAILED, reason))
        result.attempts += failed
        result.notes[EVIDENCE_NOTE] = self._keep_evidence(context)
        return result
