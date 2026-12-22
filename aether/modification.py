"""General code modification on an imported project (Mission 2.9, expansion): a language model PROPOSES edits, and everything else is deterministic.

The recipes in aether/changes.py fix three named issues without a model. This module is the controlled general path for a feature or a bug fix:

  select    which snapshot files matter for the request: ranked from the request's words and identifiers against file names, defined names,
            content and the import graph (no model, reads only the snapshot)
  propose   the local code model is shown those files and asked for edit blocks (SEARCH/REPLACE per file, or a new file). It never sees or touches
            anything else, and its answer is data: it is parsed, never executed
  apply     every block must match exactly one place in the file it names, or it is refused; paths must be safe, inside the project and on the allow-list;
            dependency, build and CI files, secret-shaped content, oversize or too-large changes are refused
  validate  each changed Python file must compile, JSON/TOML must parse, and the project's import structure must not get worse than the snapshot's

The model's quality is NOT assumed. A proposal that fails any rule above is sent back with the exact problems (a bounded number of times) and, if it still
fails, the run says so and changes nothing. Whether the change does what was asked is only evidenced by the project's own tests and the independent review.

This module runs no process and writes nothing: the Developer (aether/engineering.py) owns the working copy and the record.
"""

import ast
import difflib
import json
import re
import tomllib
from dataclasses import dataclass, field

from aether import codegen, inspection
from aether.llm import estimate_tokens

ROUTE = "modify"
MAX_FILES = 8                  # files one proposal may touch
MAX_CHANGED_LINES = 500        # added + removed lines in the whole change
MAX_NEW_FILE_BYTES = 60_000
MAX_FILE_BYTES = 400_000       # an existing file bigger than this is not edited
CONTEXT_SOURCES = 4            # relevant source files shown to the model
CONTEXT_TESTS = 2
MAX_FILE_CHARS = 12_000        # per file shown to the model
MAX_EXCERPT = 1_600           # of a model answer kept in the record as diagnostic evidence (head and tail), never the whole answer
MAX_PREVIOUS = 1_200          # of a previous answer that may be shown to the model again (only when its structure was valid)
MIN_FILE_CHARS = 1_500        # a file is never shortened below this to make a prompt fit

EDITABLE_SUFFIXES = (".py", ".md", ".txt", ".rst", ".json", ".toml", ".cfg", ".ini", ".yaml", ".yml")
DENIED_DIRS = {".git", ".github", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".idea", ".vscode", ".tox", ".mypy_cache", ".pytest_cache",
               "site-packages", "dist", "build"}
# Files whose change would add a dependency, change how the project is built or deployed, or run in CI: never changed without the owner doing it by hand.
DEPENDENCY_FILES = {"requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "constraints.txt", "pyproject.toml", "setup.py", "setup.cfg", "pipfile",
                    "pipfile.lock", "poetry.lock", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "dockerfile", "docker-compose.yml",
                    "docker-compose.yaml", "makefile", "tox.ini", "manifest.in", ".gitignore", ".gitattributes", ".env"}

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_STOP = {"the", "and", "for", "that", "this", "with", "from", "into", "when", "should", "must", "can", "please", "add", "make", "fix", "bug", "feature", "implement",
         "support", "change", "update", "function", "method", "class", "file", "code", "project", "new", "use", "using", "not", "does", "doesn", "now", "also", "all",
         "any", "have", "has", "but", "are", "was", "will", "than", "then", "its", "returns", "return", "value", "values", "instead", "wrong", "incorrect", "currently"}


class ProposalError(Exception):
    """The proposal could not be used. The message is safe to show."""


@dataclass
class Edit:
    path: str
    search: str          # "" for a new file
    replace: str


@dataclass
class Proposal:
    edits: list[Edit] = field(default_factory=list)
    note: str = ""
    problems: list[str] = field(default_factory=list)   # the answer was malformed (a block that never closes, text with no file name, ...)


@dataclass
class Applied:
    texts: dict[str, str]                # path -> new text (LF line endings restored to the file's own)
    created: set[str]
    problems: list[str]
    changed_lines: int = 0
    noop_blocks: list[str] = field(default_factory=list)   # paths of blocks whose SEARCH and REPLACE were identical: skipped, kept as evidence


# ------------------------------------------------------------------------------------------------------ selecting the relevant files

def _split_identifier(word: str) -> list[str]:
    parts = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", word).lower().split("_")
    return [p for p in parts if len(p) >= 3]


def _stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def keywords(requirement: str) -> tuple[set[str], set[str]]:
    """(stems of the request's words, the exact identifiers it names). Identifiers are words that look like code: snake_case, camelCase, or `quoted`."""
    stems, identifiers = set(), set()
    for word in _WORD.findall(requirement):
        if "_" in word or re.search(r"[a-z][A-Z]", word):
            identifiers.add(word)
        for part in _split_identifier(word):
            if part not in _STOP:
                stems.add(_stem(part))
    for quoted in re.findall(r"`([A-Za-z_][A-Za-z0-9_.]*)`", requirement):
        identifiers.add(quoted.split(".")[-1])
    return stems, identifiers


def _defined(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
    return names


def _imports(tree: ast.AST) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{a.name}" for a in node.names)
    return found


def _module_of(path: str) -> str:
    parts = path[:-3].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


_REFACTOR = re.compile(r"\b(?:refactor\w*|restructur\w*|reorgani[sz]\w*|rename\w*|reformat\w*|tidy\w*|clean\s?up|simplif\w+|extract\w*|dedupl\w+|de-duplicat\w+|reword\w*|docstrings?|comments?|type hints?|annotations?)\b", re.I)
_BEHAVIOUR = re.compile(r"\b(?:add\w*|implement\w*|support\w*|introduc\w+|creat\w+|new feature|feature|fix\w*|bugs?|broken|wrong|incorrect|crash\w*|fails?|error|should|allow\w*|enable\w*|handle\w*)\b", re.I)
_NO_BEHAVIOUR_CHANGE = re.compile(r"\b(?:behaviou?r|output|results?|semantics|api)\s+(?:must|should|shall|will)\s+(?:not|never)\s+change\b|\b(?:without|no)\s+(?:changing|change (?:in|to|of))\s+(?:the\s+)?(?:behaviou?r|output|results?)\b|\bbehaviou?r[- ]preserving\b", re.I)
_FEATURE_OR_BUG = re.compile(r"\b(?:add\w*|implement\w*|support\w*|introduc\w+|creat\w+|feature|fix\w*|bugs?|broken|wrong|incorrect|crash\w*|fails?|error|should|must|allow\w*|enable\w*|handle\w*|make|returns?|raises?)\b", re.I)
_TEST_DIAGNOSIS = re.compile(r"\b(?:failing|failed|broken|red)\s+(?:unit\s+)?tests?\b|\btests?\b[^.]{0,60}\b(?:fail\w*|broken|red)\b|\bwhy (?:does|do|is|are)\b[^.]{0,40}\btests?\b", re.I)


def test_expectation(requirement: str, failing_tests: list[str] | tuple[str, ...] = ()) -> str:
    """Whether a change for this request ought to come with a test: "required", "exempt:refactor", "exempt:test-diagnosis", or "advisory" (neither a feature nor a bug fix).
    Pure refactoring (a refactoring word and no request for new or changed behaviour) and diagnosing a test that already fails (the request names such a test, or a test
    of the project already fails and demonstrates the bug) need no new test: the existing one is the evidence."""
    text = requirement or ""
    lowered = text.lower()
    if any(t.split(".")[-1].lower() in lowered for t in failing_tests if t) or _TEST_DIAGNOSIS.search(text):
        return "exempt:test-diagnosis"
    wants_behaviour = bool(_BEHAVIOUR.search(re.sub(_REFACTOR, " ", _NO_BEHAVIOUR_CHANGE.sub(" ", text))))
    if _REFACTOR.search(text) and not wants_behaviour:
        return "exempt:refactor"
    if failing_tests:
        return "exempt:test-diagnosis"
    return "required" if _FEATURE_OR_BUG.search(text) else "advisory"


def is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith(("tests/", "test/")) or "/tests/" in path or name.startswith("test_") or name.endswith("_test.py")


def python_texts(reader) -> tuple[dict[str, str], list[dict]]:
    """The snapshot's Python files as text, and the ones that could not be read (reported, never silently dropped)."""
    texts, unreadable = {}, []
    for path in sorted(p for p in reader.paths() if p.endswith(".py")):
        try:
            texts[path] = reader.read_bytes(path).decode("utf-8")
        except (UnicodeDecodeError, OSError):
            unreadable.append({"path": path, "reason": "not plain UTF-8 text"})
    return texts, unreadable


def select_files(texts: dict[str, str], requirement: str) -> list[dict]:
    """Rank the project's Python files for this request. Returns [{path, score, reasons, role}] best first: up to CONTEXT_SOURCES source files and
    CONTEXT_TESTS tests (those covering the best source files first). An empty list means nothing in the project resembles the request."""
    stems, identifiers = keywords(requirement)
    scored, trees = [], {}
    for path, text in texts.items():
        try:
            trees[path] = ast.parse(text)
        except SyntaxError:
            continue
    modules = {_module_of(p): p for p in trees}
    for path, tree in trees.items():
        reasons, score = [], 0.0
        path_tokens = {_stem(t) for t in re.split(r"[^A-Za-z0-9]+", path.lower().removesuffix(".py")) if len(t) >= 3}
        hit = sorted(stems & path_tokens)
        if hit:
            score += 3 * len(hit)
            reasons.append("file name matches " + ", ".join(hit))
        defined = _defined(tree)
        exact = sorted(identifiers & defined)
        if exact:
            score += 10 * len(exact)
            reasons.append("defines " + ", ".join(exact))
        defined_stems = {_stem(p) for name in defined for p in _split_identifier(name)}
        words = sorted(stems & defined_stems)
        if words:
            score += 4 * len(words)
            reasons.append("defines names about " + ", ".join(words[:5]))
        lowered = texts[path].lower()
        body = sum(lowered.count(s) for s in stems)
        if body:
            score += min(5.0, body * 0.25)
        used = sorted(i for i in identifiers if re.search(rf"\b{re.escape(i)}\b", texts[path]))
        if used and not exact:
            score += 2 * len(used)
            reasons.append("mentions " + ", ".join(used[:4]))
        scored.append({"path": path, "score": score, "reasons": reasons, "role": "test" if is_test_path(path) else "source"})
    sources = sorted((s for s in scored if s["role"] == "source" and s["score"] > 0 and not s["path"].endswith("__init__.py")), key=lambda s: (-s["score"], s["path"]))
    # a file chosen only because its body repeats the request's words is weak evidence: it is shown only when too few files have a real reason (a name, a definition, an identifier)
    strong = [s for s in sources if s["reasons"]]
    chosen = (strong + [s for s in sources if not s["reasons"]][:max(0, 2 - len(strong))])[:CONTEXT_SOURCES]
    # a source file that the best files import is context the model needs to write correct code
    if chosen:
        for neighbour in sorted(_imports(trees.get(chosen[0]["path"], ast.Module(body=[], type_ignores=[])))):
            target = modules.get(neighbour) or modules.get(neighbour.rsplit(".", 1)[0])
            if target and target not in {c["path"] for c in chosen} and not is_test_path(target) and len(chosen) < CONTEXT_SOURCES + 1:
                chosen.append({"path": target, "score": 0.5, "reasons": [f"imported by {chosen[0]['path']}"], "role": "source"})
    chosen_modules = {_module_of(c["path"]) for c in chosen}
    tests = []
    for s in scored:
        if s["role"] != "test":
            continue
        covers = sorted(m for m in chosen_modules if m and (m in _imports(trees.get(s["path"], ast.Module(body=[], type_ignores=[]))) or m.split(".")[-1] in s["path"]))
        bonus = 3 * len(covers)
        if s["score"] + bonus > 0:
            tests.append({**s, "score": s["score"] + bonus, "reasons": s["reasons"] + ([f"tests {', '.join(covers)}"] if covers else [])})
    tests.sort(key=lambda s: (-s["score"], s["path"]))
    return chosen + tests[:CONTEXT_TESTS]


# ------------------------------------------------------------------------------------------------------ the request to the model

SYSTEM_PROMPT = """You are a careful software engineer changing an existing Python project. You are shown some of its files. Make the smallest correct change that does what is asked.

Reply with edit blocks and NOTHING else (one optional line `NOTE: ...` is allowed). The format is exact:

FILE: path/to/file.py
<<<<<<< SEARCH
lines copied EXACTLY from the file as shown, enough to appear only once
=======
the new lines that replace them
>>>>>>> REPLACE

To create a NEW file, leave the SEARCH part empty:

FILE: tests/test_new_thing.py
<<<<<<< SEARCH
=======
the whole new file
>>>>>>> REPLACE

EXAMPLE. Request "make greet shout"; hello.py was shown containing:   return "hi " + name   A correct reply is exactly:

FILE: hello.py
<<<<<<< SEARCH
    return "hi " + name
=======
    return ("hi " + name).upper()
>>>>>>> REPLACE

Rules:
- Every block starts with its own `FILE: path` line and has all four marker lines: <<<<<<< SEARCH, =======, >>>>>>> REPLACE. A block missing any of them is rejected and nothing is applied.
- Edit only the files shown under "Files", or create a new file. Never invent a file path.
- Copy the SEARCH text exactly, including indentation. A block that does not match exactly one place is rejected.
- Change only what the request needs. Do not rewrite or reformat other code. Do not delete existing tests or change what they assert.
- Add or extend a test for the new behaviour (a new file under tests/, using unittest), unless the project has no tests.
- Do not add dependencies, change requirements, build or CI files, or touch secrets.
- Write real, complete code: no placeholders, no `pass` or `NotImplementedError` bodies, no TODO stubs.
- Use only the standard library and modules this project already imports."""


def _shown(path: str, text: str, cap: int = MAX_FILE_CHARS) -> str:
    body = text if len(text) <= cap else text[:cap] + "\n... (file truncated) ..."
    return f"----- {path} -----\n{body}\n"


REJECTED = "YOUR PREVIOUS ANSWER WAS REJECTED FOR THESE REASONS. Fix every one and reply with ALL the edit blocks again:"


MAX_FAILING_SHOWN = 3          # failing tests of the unchanged project shown to the model with the request
MAX_FAILURE_CHARS = 600        # of each failure message


def failing_tests_section(failing: list[dict]) -> str:
    """The tests that fail in the project as it is now, before any change, as real evidence for the model. Empty when there are none."""
    rows = [f"- {f['test']}: {' '.join(str(f.get('message', '')).split())[-MAX_FAILURE_CHARS:]}".rstrip(": ") for f in failing[:MAX_FAILING_SHOWN]]
    if not rows:
        return ""
    return ("These tests of the project FAIL right now, before any change (this is the real output of running them; the cause may be in a different file than the one the test imports):\n"
            + "\n".join(rows))


def build_prompt(requirement: str, files: dict[str, str], tree: list[str], problems: list[str] | None = None, previous: str = "", heading: str = "Files",
                 lead: str = REJECTED, cap: int = MAX_FILE_CHARS, tree_limit: int = 60, evidence: str = "") -> str:
    parts = [f"REQUEST:\n{requirement.strip()}\n", f"{heading} (the current text; edit these):\n" + "".join(_shown(p, t, cap) for p, t in files.items())]
    others = [p for p in tree if p not in files][:tree_limit]
    if others:
        parts.append("Other files in the project (not shown): " + ", ".join(others))
    if evidence:
        parts.append(evidence)
    if problems:
        parts.append(lead + "\n- " + "\n- ".join(problems[:12]))
        if previous:
            parts.append("Previous answer (for reference):\n" + previous[:MAX_PREVIOUS])
    parts.append("Reply with edit blocks only.")
    return "\n\n".join(parts)


def fit_prompt(requirement: str, files: dict[str, str], tree: list[str], problems: list[str] | None, previous: str, heading: str, lead: str,
               budget_tokens: int | None, system_tokens: int, evidence: str = "") -> tuple[str, list[str]] | None:
    """As _fit_prompt. The test evidence is kept whenever the prompt can hold it; if only the files fit, the files win and the evidence is dropped."""
    fitted = _fit_prompt(requirement, files, tree, problems, previous, heading, lead, budget_tokens, system_tokens, evidence)
    if fitted is None and evidence:
        fitted = _fit_prompt(requirement, files, tree, problems, previous, heading, lead, budget_tokens, system_tokens, "")
    return fitted


def _fit_prompt(requirement: str, files: dict[str, str], tree: list[str], problems: list[str] | None, previous: str, heading: str, lead: str,
                budget_tokens: int | None, system_tokens: int, evidence: str) -> tuple[str, list[str]] | None:
    """(prompt, the files it really shows) sized to the model's context budget, or None when even the smallest useful prompt cannot fit.
    Order of sacrifice: the previous answer, the file list, then the length of each file, then the last (least relevant) file. Nothing is sent that would be cut off by the model server."""
    if budget_tokens is None:
        return build_prompt(requirement, files, tree, problems, previous, heading, lead, evidence=evidence), list(files)
    room = budget_tokens - system_tokens
    kept = dict(files)
    while kept:
        steps = [(previous, 60, MAX_FILE_CHARS), ("", 60, MAX_FILE_CHARS), ("", 10, MAX_FILE_CHARS), ("", 0, MAX_FILE_CHARS)]
        cap = MAX_FILE_CHARS // 2
        while cap >= MIN_FILE_CHARS:
            steps.append(("", 0, cap))
            cap = cap // 2 if cap // 2 >= MIN_FILE_CHARS or cap == MIN_FILE_CHARS else MIN_FILE_CHARS
            if steps[-1][2] == MIN_FILE_CHARS:
                break
        for use_previous, tree_limit, cap in steps:
            prompt = build_prompt(requirement, kept, tree, problems, use_previous, heading, lead, cap=cap, tree_limit=tree_limit, evidence=evidence)
            if estimate_tokens(prompt) <= room:
                return prompt, list(kept)
        if len(kept) == 1:
            return None
        kept.popitem()
    return None


def diagnostic_excerpt(text: str) -> str:
    """A bounded piece of a model answer kept as evidence of what went wrong: the head and the tail, never the whole answer. If the answer contains something
    that looks like a secret nothing of it is kept, so evidence can never be the way a secret reaches a record or the screen."""
    if not text:
        return ""
    if inspection.find_secret(text):
        return "[withheld: the answer contains something that looks like a secret]"
    if len(text) <= MAX_EXCERPT:
        return text
    return text[:1_100] + f"\n... [{len(text) - 1_500} characters omitted] ...\n" + text[-400:]


# ------------------------------------------------------------------------------------------------------ parsing the answer

_FILE_LINE = re.compile(r"^\s*(?:FILE|File|file|===)\s*:?\s*(.+?)\s*(?:===)?\s*$")
_SEARCH = re.compile(r"^\s*<{5,9}\s*SEARCH\s*$")
_DIVIDER = re.compile(r"^\s*={5,9}\s*$")
_REPLACE = re.compile(r"^\s*>{5,9}\s*REPLACE\s*$")
_NOTE = re.compile(r"^\s*NOTE\s*:\s*(.+)$", re.I)


def _clean_path(raw: str) -> str:
    return raw.strip().strip("`'\"*# ").replace("\\", "/")


def parse_proposal(answer: str) -> Proposal:
    proposal, path, state, search, replace = Proposal(), None, "outside", [], []
    for line in answer.splitlines():
        if state == "outside":
            if _SEARCH.match(line):
                if path is None:
                    proposal.problems.append("An edit block has no FILE: line before it.")
                state, search, replace = "search", [], []
            elif line.strip().startswith("```"):
                continue
            elif (note := _NOTE.match(line)):
                proposal.note = note.group(1).strip()[:300]
            elif (match := _FILE_LINE.match(line)) and not _DIVIDER.match(line):
                path = _clean_path(match.group(1))
        elif state == "search":
            if _DIVIDER.match(line):
                state = "replace"
            else:
                search.append(line)
        else:
            if _REPLACE.match(line):
                if path is not None:
                    proposal.edits.append(Edit(path, "\n".join(search), "\n".join(replace)))
                state = "outside"
            else:
                replace.append(line)
    if state != "outside":
        proposal.problems.append("The last edit block was never closed (it needs ======= and >>>>>>> REPLACE).")
    if not proposal.edits and not proposal.problems:
        proposal.problems.append("The answer contained no edit blocks in the required format.")
    return proposal


# ------------------------------------------------------------------------------------------------------ rules for paths and content

def path_problem(path: str, creating: bool) -> str | None:
    if not path or path.startswith("/") or "\\" in path or ":" in path or "\0" in path or any(p in ("..", ".", "") for p in path.split("/")):
        return f"{path!r} is not a safe relative path inside the project."
    parts = path.lower().split("/")
    if any(p in DENIED_DIRS for p in parts[:-1]):
        return f"{path} is in a folder AETHER never changes ({', '.join(sorted(set(parts[:-1]) & DENIED_DIRS))})."
    name = parts[-1]
    if name in DEPENDENCY_FILES or name.startswith("requirements"):
        return f"{path} is a dependency, build or CI file. Changing it needs the owner to do it by hand; AETHER does not install or add dependencies."
    if inspection_sensitive(name):
        return f"{path} looks like a credential file and is never changed."
    if not name.endswith(EDITABLE_SUFFIXES):
        return f"{path}: only {', '.join(EDITABLE_SUFFIXES)} files can be changed."
    if creating and name.endswith(".py") is False and name.rsplit(".", 1)[-1] in ("json", "toml", "cfg", "ini", "yaml", "yml"):
        return f"{path}: AETHER creates new Python, text or Markdown files only, not new configuration files."
    return None


def inspection_sensitive(name: str) -> bool:
    stem, _, suffix = name.rpartition(".")
    from aether import ingestion
    return f".{suffix}" in ingestion.SENSITIVE_SUFFIXES or (stem or name) in ingestion.SENSITIVE_STEMS and suffix in ("json", "yml", "yaml", "txt", "env", "ini", "cfg")


def syntax_problem(path: str, text: str) -> str | None:
    """Why this text is not valid for its file type, or None. Only the types AETHER can actually check; anything else returns None and is reported as unchecked."""
    suffix = path.rsplit(".", 1)[-1].lower()
    try:
        if suffix == "py":
            compile(text, path, "exec")
        elif suffix == "json":
            json.loads(text)
        elif suffix == "toml":
            tomllib.loads(text)
    except SyntaxError as error:
        return f"{path}: Python syntax error on line {error.lineno}: {error.msg}"
    except (ValueError, tomllib.TOMLDecodeError) as error:
        return f"{path}: {error}"
    return None


def checkable(path: str) -> bool:
    return path.rsplit(".", 1)[-1].lower() in ("py", "json", "toml")


def _eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _mixed(text: str) -> bool:
    return "\r\n" in text and bool(re.search(r"(?<!\r)\n", text))


def _lines_match(a: list[str], b: list[str]) -> bool:
    return [x.rstrip() for x in a] == [x.rstrip() for x in b]


def _replace_once(text: str, search: str, replace: str) -> tuple[str | None, str]:
    """(new text, "") or (None, why). Exact match first; failing that, a match that ignores trailing whitespace on each line. Never guesses between places."""
    count = text.count(search)
    if count == 1:
        return text.replace(search, replace, 1), ""
    if count > 1:
        return None, f"the SEARCH text appears {count} times; include more surrounding lines so it appears once"
    lines, wanted = text.split("\n"), search.split("\n")
    spots = [i for i in range(len(lines) - len(wanted) + 1) if _lines_match(lines[i:i + len(wanted)], wanted)]
    if len(spots) == 1:
        i = spots[0]
        return "\n".join(lines[:i] + replace.split("\n") + lines[i + len(wanted):]), ""
    if len(spots) > 1:
        return None, f"the SEARCH text (ignoring trailing spaces) appears {len(spots)} times; include more surrounding lines"
    first = next((w for w in wanted if w.strip()), "")
    near = difflib.get_close_matches(first.strip(), [l.strip() for l in lines if l.strip()], n=1, cutoff=0.6)
    return None, "the SEARCH text does not match the file" + (f" (closest line in the file: {near[0][:100]!r})" if near else "")


# The placeholder lines of the answer format in SYSTEM_PROMPT. A block that contains one of them, as a whole line, copied the instructions instead of the file.
PLACEHOLDER_LINES = {
    "lines copied EXACTLY from the file as shown, enough to appear only once": "SEARCH",
    "the new lines that replace them": "REPLACE",
    "the whole new file": "REPLACE",
}


def _placeholder(edit: Edit) -> tuple[str, str] | None:
    """(part, line) when a whole line of the block's SEARCH or REPLACE is exactly one of the format's placeholder lines (surrounding spaces ignored), else None."""
    for part, text in (("SEARCH", edit.search), ("REPLACE", edit.replace)):
        for line in text.splitlines():
            if line.strip() in PLACEHOLDER_LINES:
                return part, line.strip()
    return None


def _noop(edit: Edit) -> bool:
    """A block that would change nothing: a non-empty SEARCH identical to its REPLACE (only line endings are normalised)."""
    return bool(edit.search.strip()) and edit.search.replace("\r\n", "\n") == edit.replace.replace("\r\n", "\n")


def changed_lines(before: str, after: str) -> int:
    old, new = before.splitlines(), after.splitlines()
    total = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            total += (i2 - i1) + (j2 - j1)
    return total


def apply_edits(base: dict[str, str | None], edits: list[Edit], existing_paths: set[str]) -> Applied:
    """Apply the proposal's edits to `base` (path -> current text, None for a file that does not exist yet). Nothing is written; the result lists every problem found."""
    texts, created, problems, noops = {}, set(), [], []
    originals = {}
    for edit in edits:
        creating = edit.search.strip() == ""
        exists = edit.path in existing_paths
        echoed = _placeholder(edit)
        if echoed:   # refused even if it would match: a placeholder is never real code or text
            part, line = echoed
            problems.append(f"{edit.path}: the {part} part contains the line {line!r}, which is the placeholder from the answer format in the instructions, not text "
                            + (f"from the file. Copy the lines you want to change from {edit.path}, exactly as shown, into SEARCH." if part == "SEARCH" else
                               "you wrote. Put the actual new code in REPLACE."))
            continue
        if creating and exists:
            problems.append(f"{edit.path} already exists; changing it needs SEARCH text that matches part of it (a whole-file rewrite is not accepted). An empty SEARCH "
                            f"only creates a NEW file. Copy into SEARCH just the lines you change, exactly as shown in {edit.path}, and put their new version in REPLACE; "
                            "use one block for each place you change.")
            continue
        if not creating and not exists:
            problems.append(f"{edit.path} does not exist in the project, so there is nothing to search in (to create a file leave the SEARCH part empty).")
            continue
        why = path_problem(edit.path, creating)
        if why:
            problems.append(why)
            continue
        if _noop(edit):   # changes nothing: not matched (a misleading "appears N times" would ask the model to sharpen a block that does nothing), but kept as evidence
            noops.append(edit.path)
            continue
        if creating:
            if edit.path in texts:
                problems.append(f"{edit.path} is created twice in one answer.")
                continue
            if len(edit.replace.encode("utf-8")) > MAX_NEW_FILE_BYTES:
                problems.append(f"{edit.path}: a new file may be at most {MAX_NEW_FILE_BYTES} bytes.")
                continue
            texts[edit.path] = edit.replace if edit.replace.endswith("\n") else edit.replace + "\n"
            created.add(edit.path)
            originals[edit.path] = ""
            continue
        current = texts.get(edit.path, base.get(edit.path))
        if current is None:
            problems.append(f"{edit.path} could not be read as text.")
            continue
        if edit.path not in originals:
            if len(current.encode("utf-8")) > MAX_FILE_BYTES:
                problems.append(f"{edit.path} is larger than {MAX_FILE_BYTES} bytes and is not edited.")
                continue
            if _mixed(current):
                problems.append(f"{edit.path} mixes line endings, so a partial edit would change lines it should not; fix the file by hand first.")
                continue
            originals[edit.path] = current
        eol = _eol(originals[edit.path])
        work = current.replace("\r\n", "\n")
        new, why = _replace_once(work, edit.search.replace("\r\n", "\n"), edit.replace.replace("\r\n", "\n"))
        if new is None:
            problems.append(f"{edit.path}: {why}.")
            continue
        texts[edit.path] = new.replace("\n", eol) if eol == "\r\n" else new
    if noops and not texts and not problems:
        problems.append(f"Every block's SEARCH and REPLACE are identical ({len(noops)} block(s), in {', '.join(sorted(set(noops)))}), so nothing would change. "
                        "Keep the lines you copy in SEARCH as they are and put the CHANGED lines in REPLACE.")
    if len(texts) > MAX_FILES:
        problems.append(f"The proposal touches {len(texts)} files; at most {MAX_FILES} are accepted in one change.")
    lines = 0
    for path, text in list(texts.items()):
        if text == originals.get(path, ""):
            del texts[path]
            created.discard(path)
            continue
        lines += changed_lines(originals.get(path, ""), text)
    if lines > MAX_CHANGED_LINES:
        problems.append(f"The change is {lines} lines; at most {MAX_CHANGED_LINES} are accepted in one change. Ask for it in smaller steps.")
    return Applied(texts, created, problems, lines, noops)


def validate_texts(texts: dict[str, str], before: dict[str, str], project_texts: dict[str, str]) -> list[str]:
    """Problems with the changed files themselves and with how the project's imports line up afterwards, compared with the snapshot (so a project that
    already imports third-party packages is not blamed for them)."""
    problems = []
    for path, text in sorted(texts.items()):
        why = syntax_problem(path, text)
        if why:
            problems.append(why)
        secret = inspection.find_secret(text)
        if secret and not inspection.find_secret(before.get(path, "")):
            problems.append(f"{path} now contains something that looks like a secret ({secret}); a change must not add one.")
    if problems:
        return problems
    problems += new_import_problems(project_texts, {**project_texts, **{p: t for p, t in texts.items() if p.endswith(".py")}})
    return problems


def new_import_problems(before_files: dict[str, str], after_files: dict[str, str]) -> list[str]:
    """Import problems that exist after the change and did not exist before it (a name imported from a module that does not define it, a module that does not exist)."""
    was = {(p, m) for p, ms in codegen.check_consistency(before_files).items() for m in ms}
    return [f"{p}: {m}" for p, ms in sorted(codegen.check_consistency(after_files).items()) for m in ms if (p, m) not in was]


# ------------------------------------------------------------------------------------------------------ what the Reviewer asks of the diff

def stub_functions(before: str, after: str) -> list[str]:
    """Functions or methods that are NEW in `after` and whose body does nothing (pass, ..., a bare docstring, raise NotImplementedError): a placeholder, not an implementation."""
    def functions(text):
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return {}
        found = {}
        def walk(node, prefix):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[prefix + child.name] = child
                    walk(child, prefix + child.name + ".")
                elif isinstance(child, ast.ClassDef):
                    walk(child, prefix + child.name + ".")
        walk(tree, "")
        return found
    old, new = functions(before), functions(after)
    empty = []
    for name, node in new.items():
        if name in old:
            continue
        body = [n for n in node.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, (str, type(Ellipsis))))]
        only_stub = not body or all(isinstance(n, ast.Pass) or (isinstance(n, ast.Raise) and "NotImplementedError" in ast.dump(n)) for n in body)
        if only_stub:
            empty.append(name)
    return empty


def removed_test_lines(before: str, after: str) -> list[str]:
    """Lines of an existing test file that the change removed or altered (the change must not weaken a test to make it pass)."""
    old, new = before.splitlines(), after.splitlines()
    gone = []
    for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            gone += [l.strip() for l in old[i1:i2] if l.strip() and not l.strip().startswith("#")]
    return gone


def summarize_edits(before: str, after: str, limit: int = 12) -> list[dict]:
    """One record per changed region: the first removed and first added line, with the line number in the original file."""
    old, new = before.splitlines(), after.splitlines()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        out.append({"rule": "edit", "line": i1 + 1, "before": (old[i1].strip()[:160] if i1 < i2 else ""), "after": (new[j1].strip()[:160] if j1 < j2 else ""),
                    "removed": i2 - i1, "added": j2 - j1})
        if len(out) >= limit:
            break
    return out
