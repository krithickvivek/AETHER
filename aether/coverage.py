"""Requirement coverage: does the Architect's design cover what the user actually asked for?

The ORIGINAL request text (never the plan, never a model's paraphrase) is the source of truth. `extract_requirements` reads it
deterministically and finds only what is stated explicitly:

  entity        a list of plural nouns after "with", "manage", "track"...   ("...with students, courses and instructors")
  field         "each/every X should record/store/have A and B"              ("each enrolment should record its date and status")
  relationship  "Xs can <verb> multiple/many Ys", "Xs have many Ys", "each X belongs to a Y"
  capability    "Xs can <verb> ..." that is not a relationship, "I want to <verb> ..."
  interface     "command-line", "website", "REST API"
  constraint    "standard library only", "no external dependencies", "using SQLite", "without Flask"

`check_coverage` compares them with the architecture (and the data model, when there is one) and gives every requirement one
status: covered, partial, missing or unclear, with the element that satisfies it. Nothing is ever added to the design here:
a missing requirement is reported (and, by LLMArchitect, given back to the model once), never filled in.

What it cannot do: understand requirements phrased in other ways, judge whether a design is good, or check behaviour. A
capability is never "missing" (only covered, partial or unclear), because whether a design can do something cannot be read
reliably from names. Ambiguity is reported as "unclear", not guessed.
"""

import json
import re
from dataclasses import asdict, dataclass, field

COVERED, PARTIAL, MISSING, UNCLEAR = "covered", "partial", "missing", "unclear"
STATUSES = (COVERED, PARTIAL, MISSING, UNCLEAR)
KINDS = ("entity", "field", "relationship", "capability", "interface", "constraint")
CRITICAL_KINDS = ("entity", "field", "relationship", "interface", "constraint")   # missing -> the design is incomplete
NOTES_KEY = "requirement_coverage"
MAX_REQUIREMENTS = 40

# Third-party packages an "only the standard library" request rules out (named in a stack or dependency list).
THIRD_PARTY = ("flask", "django", "fastapi", "sqlalchemy", "pydantic", "requests", "numpy", "pandas", "starlette", "uvicorn",
               "celery", "peewee", "tortoise", "marshmallow", "jinja2", "bottle", "tornado", "aiohttp", "psycopg2", "pymongo",
               "flask_sqlalchemy", "flask_babel", "flask_limiter", "flask-sqlalchemy", "flask-limiter", "flask-babel")
TECHNOLOGIES = ("flask", "django", "fastapi", "sqlalchemy", "sqlite", "postgresql", "postgres", "mysql", "mongodb", "tkinter")
_NON_ENTITIES = {"feature", "page", "screen", "button", "test", "option", "setting", "detail", "thing", "stuff", "item", "way",
                 "step", "function", "endpoint", "file", "module", "tab", "view", "form", "field", "column", "table", "row"}
_ARTICLES = {"a", "an", "the", "its", "their", "his", "her", "my", "our", "your", "of"}
_SYNONYMS = {"date": {"date", "day", "on", "at", "time", "timestamp", "datetime", "when"}, "status": {"status", "state"},
             "name": {"name", "title"}, "time": {"time", "at", "timestamp", "datetime"}, "email": {"email", "mail"}}

_SENTENCES = re.compile(r"[.!?;\n]+")
# a new clause starts only where a new subject does ("..., instructors can ...", "... and each enrolment ..."): a comma inside
# a list ("an amount, a category and a date") never splits
_CLAUSE = re.compile(r"(?:,\s*(?:and\s+)?|\s+and\s+)(?=(?:each|every)\b|[a-z\-]+s\s+(?:can|may|should|must|has|have|own)\b|(?:i|we)\s)")
_WORD = r"[a-z][a-z\-]*"
_ITEM = rf"{_WORD}(?: {_WORD}){{0,2}}"
_LIST = rf"({_ITEM}(?:(?:, | and |, and ){_ITEM})+)"
_ENTITY_LIST = re.compile(rf"\b(?:with|manages?|managing|tracks?|tracking|stores?|storing|records?|recording|holds?|for)\s+{_LIST}\s*$")
_KEPT = re.compile(rf"\b(?:saves?|saving|stores?|storing|tracks?|tracking|manages?|managing|keeps?|keeping|records?|recording)\s+"
                   rf"(?:the |their |its |his |her |my |our |your |all )?({_WORD}(?:ies|[^su]s))\b(?!\s+(?:of|and|,))")
_FIELDS = re.compile(rf"\b(?:each|every)\s+({_WORD}(?: {_WORD})??)\s+(?:should |must |will |shall |needs to |need to )?"
                     r"(?:record|records|store|stores|have|has|include|includes|track|tracks|keep|keeps|contain|contains|hold|holds)\s+(.+)$")
_MANY = r"(?:multiple|many|several|any number of|one or more|more than one)"
_CAN_MANY = re.compile(rf"\b({_WORD}s)\s+(?:can|may|should be able to|are able to)\s+({_WORD})(?:\s+(?:in|to|for|on|into|with|from|at))?\s+{_MANY}\s+({_WORD}(?: {_WORD})?)")
_HAVE_MANY = re.compile(rf"\b({_WORD}s)\s+(?:has|have|own|owns|contain|contains)\s+{_MANY}\s+({_WORD}(?: {_WORD})?)")
_BELONGS = re.compile(rf"\b(?:each|every)\s+({_WORD})\s+belongs?\s+to\s+(?:a|an|one|exactly one)\s+({_WORD})")
_CAN = re.compile(rf"\b({_WORD}s|i|we|users?)\s+(?:can|should be able to|want to|need to|must be able to)\s+(.+)$")
_STDLIB = re.compile(r"standard[- ]library only|only (?:the |python'?s )?standard library|(?:no|without(?: any)?) (?:external|third[- ]party) "
                     r"(?:dependencies|libraries|packages|modules)|no dependencies|zero dependencies|without dependencies")
_USE_TECH = re.compile(rf"\b(?:use|uses|using|with|built with|built on|on|in|store[sd]? in|backed by)\s+({'|'.join(TECHNOLOGIES)})\b")
_AVOID_TECH = re.compile(rf"\b(?:without|no|not use|don't use|do not use|avoid|not using)\s+({'|'.join(TECHNOLOGIES)})\b")
_INTERFACES = (("cli_app", re.compile(r"\b(?:command[- ]line|cli|terminal)\b"), "a command-line program"),
               ("web_app", re.compile(r"\b(?:website|web site|web app|web application|web page|web interface|in the browser)\b"), "a web application"),
               ("rest_api", re.compile(r"\b(?:rest api|http api|json api|web api|an api)\b"), "an HTTP API"))


# ------------------------------------------------------------------------------------------------ words

def singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("sses") or word.endswith(("ches", "shes", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def norm(word: str) -> str:
    """One comparable form: lower case, singular, and UK/US doubled consonants merged (enrollment == enrolment)."""
    return singular(word.lower()).replace("ll", "l")


def words(name: str) -> list[str]:
    """'CourseEnrolment', 'course_enrolments' and 'course enrolments' all become ['course', 'enrolment']."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))
    return [norm(w) for w in re.split(r"[^A-Za-z0-9]+", spaced) if w and w.lower() not in _ARTICLES]


def _phrase(text: str) -> str:
    return " ".join(w for w in text.strip().split() if w not in _ARTICLES)


def _split_list(text: str) -> list[str]:
    return [p for p in (_phrase(x) for x in re.split(r",\s*(?:and\s+)?|\s+and\s+", text)) if p]


# ------------------------------------------------------------------------------------------------ requirements

@dataclass
class Requirement:
    id: str
    kind: str
    text: str            # what is required, in plain words
    source: str          # the sentence of the request it comes from
    subject: list[str] = field(default_factory=list)   # normalised words of the entity (or interface/technology key)
    target: list[str] = field(default_factory=list)    # the field, or the related entity
    detail: str = ""     # ambiguity worth showing ("whether a course can have more than one instructor is not stated")


def extract_requirements(request: str, features=()) -> list[Requirement]:
    """The explicit requirements in the user's own words. Deterministic; finds nothing it is not sure of."""
    found: dict[str, Requirement] = {}

    def add(req: Requirement):
        if req.id not in found and len(found) < MAX_REQUIREMENTS:
            found[req.id] = req

    def entity(phrase: str, source: str):
        w = words(phrase)
        if w and w[-1] not in _NON_ENTITIES and not any(r.kind == "entity" and r.subject[-1:] == w[-1:] for r in found.values()):
            add(Requirement(f"entity:{' '.join(w)}", "entity", f"Data about {_phrase(phrase)}", source, w))

    text = request.lower()
    for sentence in (s.strip() for s in _SENTENCES.split(text)):
        if not sentence:
            continue
        source = sentence[:200]
        match = _ENTITY_LIST.search(sentence)
        if match:
            items = _split_list(match.group(1))
            if all(i.split()[-1].endswith("s") for i in items):   # collections of data are named in the plural
                for item in items:
                    entity(item, source)
        elif (kept := _KEPT.search(sentence)) and kept.group(1) not in ("details", "records", "settings", "things", "items", "files"):
            entity(kept.group(1), source)
        for clause in _CLAUSE.split(sentence):
            clause = clause.strip()
            fields = _FIELDS.search(clause)
            if fields:
                owner = words(fields.group(1))
                if owner and owner[-1] not in _NON_ENTITIES:
                    entity(fields.group(1), source)
                    for item in _split_list(fields.group(2)):
                        f = words(item)
                        if f and len(f) <= 3:
                            add(Requirement(f"field:{' '.join(owner)}.{'_'.join(f)}", "field", f"{_phrase(fields.group(1)).capitalize()}: {item}",
                                            source, owner, f))
                continue
            rel = _CAN_MANY.search(clause) or _HAVE_MANY.search(clause)
            if rel:
                a, b = rel.group(1), rel.group(rel.lastindex)
                entity(a, source)
                entity(b, source)
                wa, wb = words(a), words(b)
                add(Requirement(f"relationship:{' '.join(wa)}-{' '.join(wb)}", "relationship", rel.group(0).capitalize(),
                                source, wa, wb, detail=f"Whether one {' '.join(wb)} can relate to more than one {' '.join(wa)} is not stated."))
                continue
            belongs = _BELONGS.search(clause)
            if belongs:
                wa, wb = words(belongs.group(2)), words(belongs.group(1))   # stored as "the one" -> "the many"
                entity(belongs.group(1), source)
                entity(belongs.group(2), source)
                add(Requirement(f"relationship:{' '.join(wa)}-{' '.join(wb)}", "relationship", belongs.group(0).capitalize(),
                                source, wa, wb))
                continue
            can = _CAN.search(clause)
            if can:
                action = can.group(2).strip()
                add(Requirement(f"capability:{action[:60]}", "capability", f"{can.group(1).capitalize()} can {action}", source,
                                [], words(action)[:6]))
        for key, pattern, label in _INTERFACES:
            if pattern.search(sentence):
                add(Requirement(f"interface:{key}", "interface", f"It is {label}", source, [key]))
        if _STDLIB.search(sentence):
            add(Requirement("constraint:stdlib", "constraint", "Python standard library only (no third-party packages)", source, ["stdlib"]))
        for tech in _AVOID_TECH.findall(sentence):
            add(Requirement(f"constraint:avoid:{tech}", "constraint", f"Do not use {tech}", source, ["avoid", tech]))
        avoided = set(_AVOID_TECH.findall(sentence))
        for tech in _USE_TECH.findall(sentence):
            if tech not in avoided:
                add(Requirement(f"constraint:use:{tech}", "constraint", f"Use {tech}", source, ["use", tech]))
    if "database" in features and not any(r.kind == "entity" for r in found.values()):
        add(Requirement("entity:unspecified", "entity", "What data is stored", text[:200], [],
                        detail="The request needs a database but does not name the data it stores."))
    return list(found.values())


# ------------------------------------------------------------------------------------------------ coverage

@dataclass
class CoverageItem:
    id: str
    kind: str
    text: str
    source: str
    status: str
    satisfied_by: str = ""     # the architecture or data-model element that covers it
    detail: str = ""           # why it is partial, missing or unclear (or an ambiguity)

    @property
    def critical(self) -> bool:
        return self.status == MISSING and self.kind in CRITICAL_KINDS


@dataclass
class CoverageReport:
    items: list[CoverageItem]
    checked_against: str = "architecture"   # or "architecture and data model"
    correction: str = ""                     # what the Architect was asked to correct, if anything

    def count(self, status: str) -> int:
        return sum(1 for i in self.items if i.status == status)

    @property
    def missing_critical(self) -> list[CoverageItem]:
        return [i for i in self.items if i.critical]

    @property
    def complete(self) -> bool:
        return not any(i.status in (MISSING, PARTIAL) for i in self.items)

    def to_json(self) -> str:
        return json.dumps({"items": [asdict(i) for i in self.items], "checked_against": self.checked_against,
                           "correction": self.correction}, sort_keys=True)


def report_from_json(raw: str | None) -> CoverageReport | None:
    """A stored report, or None when there is none or it is damaged (never guessed)."""
    try:
        data = json.loads(raw or "null")
        items = [CoverageItem(**{k: str(i[k]) for k in ("id", "kind", "text", "source", "status", "satisfied_by", "detail")})
                 for i in data["items"]]
    except (ValueError, TypeError, KeyError):
        return None
    if any(i.status not in STATUSES or i.kind not in KINDS for i in items):
        return None
    return CoverageReport(items, str(data.get("checked_against", "")), str(data.get("correction", "")))


@dataclass
class _Thing:
    label: str                  # how the element is named to the user: "entity Enrolment", "data-model table enrolments"
    name: list[str]
    fields: list[tuple[list[str], str, list[str] | None, str]]   # (words, type or "", referenced table words or None, name as written)


def _things(spec, model) -> list[_Thing]:
    things = [_Thing(f"entity {e.name}", words(e.name), [(words(f), "", None, f) for f in e.fields]) for e in spec.entities]
    if model is not None:
        for t in model.tables:
            things.append(_Thing(f"data-model table {t.name}", words(t.entity or t.name) if t.entity else words(t.name),
                                 [(words(f.name), f.type, words(f.references.split(".")[0]) if f.references else None, f.name)
                                  for f in t.fields]))
            if words(t.name) != words(t.entity or t.name):
                things.append(_Thing(f"data-model table {t.name}", words(t.name), things[-1].fields))
    return things


def _same(a: list[str], b: list[str]) -> bool:
    return bool(a) and bool(b) and (a == b or a[-1] == b[-1])


def _find(things: list[_Thing], name: list[str]) -> list[_Thing]:
    """The elements named `name`: exact names first ("CourseInstructor" is not the Instructor entity when one exists),
    else those sharing its last word ("Enrolment" for "course enrolments")."""
    exact = [t for t in things if t.name == name]
    return exact or [t for t in things if _same(t.name, name)]


def _refers(f: tuple, target: list[str]) -> bool:
    """Whether a field points at `target`: a data-model reference to it, or a name like target_id."""
    w, ref = f[0], f[2]
    if ref is not None:
        return _same(ref, target)
    return len(w) >= 2 and w[-1] == "id" and _same(w[:-1], target)


def _field_match(f: tuple, wanted: list[str]) -> str:
    w, ftype = f[0], f[1]
    head = wanted[-1]
    names = _SYNONYMS.get(head, {head})
    if wanted == w or (names & set(w) and all(x in w for x in wanted[:-1])):
        return COVERED
    if head in ("date", "time") and ftype in ("date", "datetime"):
        return COVERED
    if names & set(w):
        return PARTIAL
    return ""


def _architecture_text(spec) -> str:
    parts = [spec.summary, " ".join(spec.modules), " ".join(f"{f.path} {f.purpose}" for f in spec.files),
             " ".join(f"{e.method} {e.path} {e.summary}" for e in spec.endpoints), " ".join(e.name for e in spec.entities)]
    return " ".join(words(" ".join(parts)))


def _check(req: Requirement, spec, model, things: list[_Thing]) -> CoverageItem:
    item = CoverageItem(req.id, req.kind, req.text, req.source, UNCLEAR, detail=req.detail)
    if req.kind == "entity":
        if not req.subject:
            item.status = UNCLEAR
            return item
        hit = next(iter(_find(things, req.subject)), None)
        item.status, item.satisfied_by = (COVERED, hit.label) if hit else (MISSING, "")
        if not hit:
            item.detail = "No entity or table for it."
        return item
    if req.kind == "field":
        owners = _find(things, req.subject)
        if not owners:
            item.status, item.detail = MISSING, f"There is no {' '.join(req.subject)} entity to hold it."
            return item
        best = ""
        for t in owners:
            for f in t.fields:
                result = _field_match(f, req.target)
                if result == COVERED or (result == PARTIAL and not best):
                    best, item.satisfied_by = result, f"{t.label}.{f[3]}"
                if result == COVERED:
                    break
            if best == COVERED:
                break
        if best:
            item.status = best
            if best == PARTIAL:
                item.detail = "A field with a similar name exists; check it is the one meant."
        elif all(not t.fields for t in owners):
            item.status, item.detail = UNCLEAR, "The entity lists no fields, so this cannot be checked."
        else:
            item.status, item.detail = MISSING, f"{owners[0].label} has no such field."
        return item
    if req.kind == "relationship":
        a, b = req.subject, req.target
        if model is not None:
            for r in model.relationships:
                ends = (words(r.from_table), words(r.to_table))
                if (_same(ends[0], a) and _same(ends[1], b)) or (_same(ends[0], b) and _same(ends[1], a)):
                    if r.cardinality == "one-to-one":
                        item.status, item.satisfied_by, item.detail = PARTIAL, f"data-model relationship {r.from_table} one-to-one {r.to_table}", "Stated as many, designed as one-to-one."
                    else:
                        item.status, item.satisfied_by = COVERED, f"data-model relationship {r.from_table} {r.cardinality} {r.to_table}" + (f" via {r.via}" if r.via else "")
                    return item
        sides_a, sides_b = _find(things, a), _find(things, b)
        for t in things:   # a linking entity or join table with a key to each side
            if t not in sides_a and t not in sides_b and any(_refers(f, a) for f in t.fields) and any(_refers(f, b) for f in t.fields):
                item.status, item.satisfied_by, item.detail = COVERED, f"{t.label} links both", ""   # many-to-many: settles the question
                return item
        for t in sides_b:   # the "many" side holds a key to the "one" side
            key = next((f for f in t.fields if _refers(f, a)), None)
            if key:
                item.status, item.satisfied_by = COVERED, f"{t.label}.{key[3]}"
                return item
        for t in sides_a:   # the wrong way round: each A can have only one B
            key = next((f for f in t.fields if _refers(f, b)), None)
            if key:
                item.status, item.satisfied_by = PARTIAL, f"{t.label}.{key[3]}"
                item.detail = f"This allows only one {' '.join(b)} for each {' '.join(a)}."
                return item
            plural = next((f for f in t.fields if f[0] and _same(f[0], b)), None)
            if plural:
                item.status, item.satisfied_by = PARTIAL, f"{t.label}.{plural[3]}"
                item.detail = "Listed as a field, but no key links the two."
                return item
        item.status = MISSING
        item.detail = (f"No key or linking table connects {' '.join(a)} and {' '.join(b)}. " + req.detail).strip()
        return item
    if req.kind == "interface":
        wanted = req.subject[0]
        ok = spec.app_type == wanted or (wanted == "web_app" and spec.app_type == "rest_api" and any(f.path.endswith(".html") for f in spec.files))
        item.status, item.satisfied_by = (COVERED, f"app_type {spec.app_type}") if ok else (MISSING, "")
        if not ok:
            item.detail = f"The design is a {spec.app_type.replace('_', ' ')}."
        return item
    if req.kind == "constraint":
        named = [x.lower() for x in spec.dependencies] + [w for s in spec.stack for w in re.split(r"[^a-z0-9_\-]+", s.lower())] \
            + [w for d in spec.decisions for w in re.split(r"[^a-z0-9_\-]+", d.choice.lower())]
        if req.subject == ["stdlib"]:
            bad = sorted({n for n in named if n in THIRD_PARTY} | {d for d in spec.dependencies})
            item.status, item.satisfied_by = (MISSING, "") if bad else (COVERED, "dependencies: none")
            if bad:
                item.detail = f"Not respected: the design depends on {', '.join(bad)}."
            return item
        mode, tech = req.subject
        present = any(tech in n or (tech == "postgres" and "postgresql" in n) for n in named)
        if mode == "avoid":
            item.status, item.detail = (MISSING, f"Not respected: the design uses {tech}.") if present else (COVERED, "")
            item.satisfied_by = "" if present else "not in the stack or dependencies"
        else:
            item.status, item.satisfied_by = (COVERED, "stack, decisions or dependencies") if present else (MISSING, "")
            if not present:
                item.detail = f"The design does not use {tech}."
        return item
    # capability: never "missing", because it cannot be read reliably from names
    text = _architecture_text(spec)
    stems = [w[:5] for w in req.target if len(w) > 2]
    hits = [s for s in stems if s in text]
    item.status = COVERED if stems and len(hits) == len(stems) else PARTIAL if hits else UNCLEAR
    item.satisfied_by = "endpoints, modules or file purposes" if hits else ""
    if item.status != COVERED:
        item.detail = "Not clearly named in the design; check it by reading the design."
    return item


def check_coverage(requirements: list[Requirement], spec, model=None) -> CoverageReport:
    things = _things(spec, model)
    return CoverageReport([_check(r, spec, model, things) for r in requirements],
                          "architecture and data model" if model is not None else "architecture")


def requirement_lines(requirements: list[Requirement], kinds=CRITICAL_KINDS) -> str:
    """The requirements as prompt lines (for the architecture and data-model requests)."""
    return "\n".join(f"- {r.text}" for r in requirements if r.kind in kinds and (r.subject or r.kind != "entity"))


def correction_text(report: CoverageReport) -> str:
    """What the Architect is asked to correct: exactly the missing critical requirements, nothing invented."""
    def why(detail: str) -> str:   # the gap only: notes about what the request leaves open are for the user, not the model
        kept = " ".join(s for s in re.split(r"(?<=\.)\s+", detail) if "is not stated" not in s and s)
        return f" ({kept})" if kept else ""
    lines = [f"- {i.text}{why(i.detail)}" for i in report.missing_critical]
    return ("Your design is valid but does not cover these requirements stated in the request:\n" + "\n".join(lines)
            + "\nAdd exactly these to the design and keep everything else.")
