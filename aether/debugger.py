"""The Debugger agent: finds where and why a test failed, before anyone tries to fix it.

Responsibility. After an engineering run's tests fail, turn each recorded failure into a diagnosis:
  * the exception and its message, read from the failure's traceback,
  * the frames that are inside the project (the runner's temporary paths are mapped back to project paths), and the fault
    location: the deepest frame in project source code, outside the tests,
  * for a failed assertion: the values compared (unittest's "a != b") and the expressions they came from, and the project
    functions behind the asserted value, found by following the calls on the failing line through the project's own code
    (by name, at most CALL_DEPTH calls deep),
  * how each location relates to the change: on a line the change edited, in a file it edited, or in code it did not touch.

Inputs. The failures the Tester handed to the Manager (test id, failure text, kind), the Tester's recorded test report, the
run's working copy and the snapshot it started from. Output. A diagnosis per failure, stored in the run record (bound to the
exact test report it describes, so it is never shown for a later run of the tests) and in the run's notes, for the Manager to
pass to the Developer and for the person to read.

What it does not do. It never runs anything (the Tester ran the tests; their recorded output is the evidence), never changes a
project file, and never fixes anything: the Developer fixes, through every check that applies to any change. A diagnosis is
evidence, not proof. When a call is followed by name, the function it reached is a suspect, not a finding; a failure whose
output carries no usable traceback is reported as not located instead of being guessed at.
"""

import ast
import builtins
import difflib
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from aether.agents import Agent, AgentResult
from aether.context import DONE, FAILED, ProjectContext
from aether.ingestion import SnapshotError
from aether.tester import _is_test_file

NOTES_KEY = "diagnosis"     # the run's notes: the latest diagnosis (JSON)
RECORD_KEY = "diagnosis"    # the engineering record's field
SCHEMA = 1
MAX_FAILURES = 6            # the Manager hands over at most six failures; the rest are not diagnosed
MAX_FILE_BYTES = 512_000    # larger source files are not read
MAX_SOURCE_FILES = 400
MAX_SUSPECTS = 4
CALL_DEPTH = 2              # calls followed from the failing line: the function it calls, and the functions that one calls
EXCERPT_RADIUS = 3
CATEGORIES = ("assertion", "error", "test_error", "import", "syntax", "unlocated")
CONFIDENCE = ("located", "traced", "unlocated")   # raised in project code / reached by following calls / no usable evidence

_FRAME = re.compile(r'^\s*File "(?P<file>[^"]+)", line (?P<line>\d+)(?:, in (?P<function>.+))?$')
_EXCEPTION = re.compile(r"^(?P<type>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|Iteration|Failure))(?::[ ]?(?P<message>.*))?$")
_CARETS = re.compile(r"^\s*[~^]+[~^\s]*$")
_NOT_EQUAL = re.compile(r"^(?P<left>.+?) != (?P<right>.+?)(?: : .*)?$")
_MODULE = re.compile(r"(?:from|module named) '(?P<module>[\w.]+)'")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_IGNORED_CALLS = set(dir(builtins)) | {"self", "super", "cls"}


class DiagnosisError(ValueError):
    """The input cannot be diagnosed (not a list of failures, or no working copy or test report on record)."""


@dataclass
class Suspect:
    path: str
    function: str
    start: int
    end: int
    depth: int                  # 0: named on the failing line or the raising frame's function; 1, 2: reached by following calls
    via: str = ""               # the call chain that reached it
    change: str = "unchanged"   # changed_lines | changed_file | unchanged


@dataclass
class Diagnosis:
    test: str
    kind: str                   # the Tester's kind: regression | still_failing | new_failing
    category: str               # see CATEGORIES
    confidence: str             # see CONFIDENCE
    exception: str = ""
    message: str = ""
    location: dict | None = None    # {path, line, function, code, change}: where the failure surfaced in project code
    frames: list[dict] = field(default_factory=list)   # project frames only, outermost first
    comparison: dict | None = None  # {left, right, left_expression, right_expression, expected_side}
    suspects: list[Suspect] = field(default_factory=list)
    excerpt: str = ""
    summary: str = ""


# ------------------------------------------------------------------------------------------------ reading a traceback

def parse_traceback(text: str) -> tuple[list[dict], str, str]:
    """(frames, exception type, exception message) from a Python traceback. Chained tracebacks print the cause first, so the
    last block is the one that failed the test. A traceback cut at the front (the Tester keeps the end of a long failure) still
    yields the frames that remain."""
    text = (text or "").replace("\r\n", "\n")
    start = text.rfind("Traceback (most recent call last):")
    lines = (text[start:] if start >= 0 else text).split("\n")
    frames: list[dict] = []
    last = -1
    for index, line in enumerate(lines):
        match = _FRAME.match(line)
        if not match:
            continue
        code = ""
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if following.startswith("    ") and not _FRAME.match(following) and not _CARETS.match(following):
            code = following.strip()
        frames.append({"file": match["file"], "line": int(match["line"]), "function": (match["function"] or "").strip(), "code": code})
        last = index
    exc_type, message = "", ""
    for index in range(last + 1, len(lines)):
        line = lines[index]
        if not line.strip() or line.startswith((" ", "\t")):
            continue
        match = _EXCEPTION.match(line.strip())
        if match:
            exc_type = match["type"]
            rest = [match["message"] or ""] + [l for l in lines[index + 1:] if l.strip() and not l.startswith("----")]
            message = "\n".join(rest).strip()[:400]
            break
    return frames, exc_type, message


def map_frames(frames: list[dict], paths: list[str]) -> list[dict]:
    """The frames inside the project, with project-relative paths. The tests ran in a temporary copy, so a frame's file is matched
    by its ending; to keep a library file that happens to share a project file's name (unittest/case.py and a project case.py)
    from being taken for project code, only frames under the same folder as the project's own frames count."""
    ordered = sorted(((p.casefold(), p) for p in paths), key=lambda item: -len(item[0]))
    candidates = []
    for frame in frames:
        norm = frame["file"].replace("\\", "/")
        low = norm.casefold()
        found = next((p for lowered, p in ordered if low == lowered or low.endswith("/" + lowered)), None)
        if found:
            candidates.append((frame, found, low[: len(low) - len(found)]))
    if not candidates:
        return []
    prefixes = [prefix for _, path, prefix in candidates if _is_test_file(path)] or [prefix for _, _, prefix in candidates]
    root = max(set(prefixes), key=prefixes.count)
    return [{**frame, "path": path} for frame, path, prefix in candidates if prefix == root]


def comparison_of(exc_type: str, message: str, code: str) -> dict | None:
    """The values of a failed assertEqual ("a != b") and the expressions on the failing line they came from. The side written as a
    literal in the test is taken as the expected value; when neither side is a literal, neither is called expected."""
    if exc_type != "AssertionError":
        return None
    match = _NOT_EQUAL.match(message.split("\n", 1)[0].strip())
    if not match:
        return None
    out = {"left": match["left"][:200], "right": match["right"][:200], "left_expression": "", "right_expression": "", "expected_side": ""}
    call = _assert_call(code)
    if call is not None and len(call.args) >= 2:
        left, right = call.args[0], call.args[1]
        out["left_expression"], out["right_expression"] = ast.unparse(left)[:200], ast.unparse(right)[:200]
        if _literal(right) and not _literal(left):
            out["expected_side"] = "right"
        elif _literal(left) and not _literal(right):
            out["expected_side"] = "left"
    return out


def _assert_call(code: str) -> ast.Call | None:
    try:
        node = ast.parse(code.strip()).body[0]
    except (SyntaxError, IndexError, ValueError):
        return None
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
        func = node.value.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name.startswith("assert"):
            return node.value
    return None


def _literal(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
        return True
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False


def called_names(code: str) -> list[str]:
    """The functions called on a line of code, in order, without builtins and assert helpers. A line that is not a complete
    statement on its own (`with self.assertRaises(...):`) is read by pattern instead."""
    names: list[str] = []
    try:
        tree = ast.parse(code.strip())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                names.append(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    except (SyntaxError, ValueError):
        names = _CALL.findall(code)
    seen, out = set(), []
    for name in names:
        if name and name not in seen and name not in _IGNORED_CALLS and not name.startswith("assert"):
            seen.add(name)
            out.append(name)
    return out


# ------------------------------------------------------------------------------------------------ the project's code

class SourceIndex:
    """Every function and method in the project's source files (not its tests), by name, with its line range and the calls it makes."""

    def __init__(self, texts: dict[str, str]):
        self.texts = texts
        self.by_name: dict[str, list[dict]] = {}
        self.functions: list[dict] = []
        self.unparsed: list[str] = []
        for path, text in sorted(texts.items()):
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError):
                self.unparsed.append(path)
                continue
            self._walk(path, tree, "")

    def _walk(self, path: str, node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                calls = []
                for inner in ast.walk(child):
                    if isinstance(inner, ast.Call):
                        func = inner.func
                        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                        if name and name not in calls and name not in _IGNORED_CALLS:
                            calls.append(name)
                entry = {"path": path, "name": child.name, "qualname": prefix + child.name, "start": child.lineno,
                         "end": getattr(child, "end_lineno", child.lineno) or child.lineno, "calls": calls}
                self.functions.append(entry)
                if not _is_test_file(path):
                    self.by_name.setdefault(child.name, []).append(entry)
                self._walk(path, child, prefix + child.name + ".")
            elif isinstance(child, ast.ClassDef):
                if not _is_test_file(path):   # calling a class runs its __init__
                    init = next((f for f in child.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == "__init__"), None)
                    if init is not None:
                        self.by_name.setdefault(child.name, []).append({"path": path, "name": child.name, "qualname": f"{prefix}{child.name}.__init__",
                                                                         "start": init.lineno, "end": getattr(init, "end_lineno", init.lineno) or init.lineno,
                                                                         "calls": []})
                self._walk(path, child, prefix + child.name + ".")

    def enclosing(self, path: str, line: int) -> dict | None:
        inside = [f for f in self.functions if f["path"] == path and f["start"] <= line <= f["end"]]
        return min(inside, key=lambda f: f["end"] - f["start"]) if inside else None

    def follow(self, names: list[str], depth: int = CALL_DEPTH) -> list[Suspect]:
        """The project functions behind `names`, and those they call, breadth first, at most `depth` calls deep."""
        out: list[Suspect] = []
        seen: set[tuple[str, int]] = set()
        frontier = [(name, 0, name) for name in names]
        while frontier and len(seen) < 40:
            name, level, chain = frontier.pop(0)
            for entry in self.by_name.get(name, []):
                key = (entry["path"], entry["start"])
                if key in seen:
                    continue
                seen.add(key)
                out.append(Suspect(entry["path"], entry["qualname"], entry["start"], entry["end"], level, chain))
                if level < depth:
                    frontier.extend((called, level + 1, f"{chain} -> {called}") for called in entry["calls"])
        return out


def changed_lines(before: str, after: str) -> set[int]:
    """Lines of `after` (1-based) that the change wrote. Where lines were only removed, the lines on both sides of the gap count."""
    lines: set[int] = set()
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    for tag, _, _, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "insert"):
            lines.update(range(j1 + 1, j2 + 1))
        elif tag == "delete":
            lines.update(n for n in (j1, j1 + 1) if n >= 1)
    return lines


def excerpt(text: str, line: int, radius: int = EXCERPT_RADIUS) -> str:
    rows = text.splitlines()
    if not 1 <= line <= len(rows):
        return ""
    first, last = max(1, line - radius), min(len(rows), line + radius)
    return "\n".join(f"{'>' if n == line else ' '} {n:4d} | {rows[n - 1]}" for n in range(first, last + 1))


# ------------------------------------------------------------------------------------------------ one diagnosis

def diagnose_failure(test: str, kind: str, failure: str, texts: dict[str, str], changes: dict[str, set[int]], index: SourceIndex | None = None) -> Diagnosis:
    """Diagnose one failure from its recorded output and the working copy's text. `changes` maps each path the change wrote to the
    lines it wrote (a created file: every line). Pure: reads nothing and runs nothing."""
    index = index or SourceIndex({p: t for p, t in texts.items() if p.endswith(".py")})
    raw_frames, exc_type, message = parse_traceback(failure)
    frames = map_frames(raw_frames, sorted(texts))
    project_frames = [{"path": f["path"], "line": f["line"], "function": f["function"], "code": f["code"]} for f in frames]
    diagnosis = Diagnosis(test=test, kind=kind or "regression", category="unlocated", confidence="unlocated", exception=exc_type, message=message, frames=project_frames[-8:])

    def relation(path: str, line: int) -> str:
        if path in changes and line in changes[path]:
            return "changed_line"
        enclosing = index.enclosing(path, line)
        if path in changes and enclosing and any(enclosing["start"] <= n <= enclosing["end"] for n in changes[path]):
            return "changed_function"
        return "changed_file" if path in changes else "unchanged_file"

    def locate(frame: dict) -> dict:
        enclosing = index.enclosing(frame["path"], frame["line"])
        return {"path": frame["path"], "line": frame["line"], "function": enclosing["qualname"] if enclosing else frame["function"],
                "code": frame["code"][:200], "change": relation(frame["path"], frame["line"])}

    source_frames = [f for f in frames if not _is_test_file(f["path"])]
    test_frames = [f for f in frames if _is_test_file(f["path"])]
    if exc_type in ("SyntaxError", "IndentationError", "TabError") and frames:
        diagnosis.category, diagnosis.confidence = "syntax", "located"
        diagnosis.location = locate(frames[-1])
    elif exc_type in ("ImportError", "ModuleNotFoundError"):
        diagnosis.category = "import"
        if frames:
            diagnosis.location, diagnosis.confidence = locate(frames[-1]), "located"
        module = _MODULE.search(message)
        if module:
            target = module["module"].replace(".", "/")
            for path in (target + ".py", target + "/__init__.py"):
                if path in texts:
                    diagnosis.suspects.append(Suspect(path, module["module"], 1, len(texts[path].splitlines()) or 1, 0, "imported by the test"))
                    diagnosis.confidence = diagnosis.confidence if diagnosis.location else "traced"
    elif source_frames and exc_type:
        diagnosis.category, diagnosis.confidence = "error", "located"
        diagnosis.location = locate(source_frames[-1])
        enclosing = index.enclosing(source_frames[-1]["path"], source_frames[-1]["line"])
        if enclosing:
            diagnosis.suspects.append(Suspect(enclosing["path"], enclosing["qualname"], enclosing["start"], enclosing["end"], 0, "raised here"))
    elif test_frames and exc_type:
        failing = test_frames[-1]
        diagnosis.location = locate(failing)
        diagnosis.category = "assertion" if exc_type == "AssertionError" else "test_error"
        diagnosis.comparison = comparison_of(exc_type, message, failing["code"])
        code = failing["code"]
        if diagnosis.comparison and diagnosis.comparison["expected_side"]:
            code = diagnosis.comparison["left_expression" if diagnosis.comparison["expected_side"] == "right" else "right_expression"]
        diagnosis.suspects = index.follow(called_names(code))
        diagnosis.confidence = "traced" if diagnosis.suspects else "unlocated"
    for suspect in diagnosis.suspects:
        written = changes.get(suspect.path)
        if written is not None:
            suspect.change = "changed_lines" if any(suspect.start <= n <= suspect.end for n in written) else "changed_file"
    diagnosis.suspects = sorted(diagnosis.suspects, key=lambda s: (s.change != "changed_lines", s.depth, s.path, s.start))[:MAX_SUSPECTS]
    if diagnosis.location and diagnosis.location["path"] in texts:
        diagnosis.excerpt = excerpt(texts[diagnosis.location["path"]], diagnosis.location["line"])
    diagnosis.summary = summarize(diagnosis)
    return diagnosis


_CHANGE_WORDS = {"changed_line": "a line this change edited", "changed_function": "a function this change edited",
                 "changed_file": "a file this change edited (not on an edited line)", "unchanged_file": "code this change did not touch"}


def summarize(d: Diagnosis) -> str:
    """One or two plain sentences, built only from what the diagnosis found."""
    name = d.test.rsplit(".", 1)[-1]
    where = f"{d.location['path']}:{d.location['line']}" if d.location else ""
    if d.category == "unlocated":
        return (f"{name}: {d.exception or 'the failure'} could not be located"
                + (f" ({d.message.splitlines()[0][:120]})" if d.message else "")
                + ": the recorded output has no traceback into the project's code, so no location is claimed.")
    if d.category == "syntax":
        return f"{name}: {d.exception} at {where}, {_CHANGE_WORDS[d.location['change']]}: {d.message.splitlines()[0][:120] if d.message else ''}".rstrip(": ")
    if d.category == "import":
        target = f" The module it names is {d.suspects[0].path}." if d.suspects else ""
        return f"{name}: {d.exception}: {d.message.splitlines()[0][:160] if d.message else ''}" + (f" (at {where})." if where else ".") + target
    if d.category == "error":
        loc = d.location
        return (f"{name}: {d.exception}" + (f": {d.message.splitlines()[0][:120]}" if d.message else "")
                + f", raised in {loc['function']} at {where}, {_CHANGE_WORDS[loc['change']]}.")
    text = f"{name} fails at {where}"
    c = d.comparison
    if c and c["expected_side"]:
        actual_side = "left" if c["expected_side"] == "right" else "right"
        text += f": `{c[actual_side + '_expression']}` gave {c[actual_side]} where the test expects {c[c['expected_side']]}"
    elif c:
        text += f": {c['left']} != {c['right']}"
    else:
        text += f" with {d.exception}" + (f": {d.message.splitlines()[0][:120]}" if d.message else "")
    text += "."
    if d.suspects:
        lead = d.suspects[0]
        place = f"{lead.function} ({lead.path} lines {lead.start}-{lead.end})"
        text += (f" The value comes from {place}" if d.category == "assertion" else f" The failing line calls {place}")
        text += {"changed_lines": ", which this change edited.", "changed_file": ", in a file this change edited, but not in the lines it edited.",
                 "unchanged": ", which this change did not touch."}[lead.change]
        if lead.depth:
            text += f" (reached through {lead.via}; followed by name, so a suspect, not a proof)"
    else:
        text += " No project function was found behind the failing line."
    return text


# ------------------------------------------------------------------------------------------------ the agent

def _report_sha(after: dict) -> str:
    return hashlib.sha256(json.dumps(after, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def current_diagnosis(record: dict) -> dict | None:
    """The record's diagnosis, only if it describes the test report on record now (a later test run makes it stale)."""
    diagnosis = record.get(RECORD_KEY)
    after = (record.get("tests") or {}).get("after")
    if not isinstance(diagnosis, dict) or not isinstance(after, dict) or diagnosis.get("report_sha256") != _report_sha(after):
        return None
    return diagnosis


def _validate(failures) -> list[dict]:
    if not isinstance(failures, list):
        raise DiagnosisError("The failures to diagnose must be a list.")
    rows = []
    for item in failures:
        if not isinstance(item, dict) or not isinstance(item.get("test"), str) or not item["test"].strip():
            raise DiagnosisError("Each failure must name its test.")
        rows.append({"test": item["test"].strip()[:300], "failure": str(item.get("failure") or ""), "kind": str(item.get("kind") or "regression")})
    return rows


class DebuggerAgent(Agent):
    """Diagnoses the failing tests of an engineering run (see the module's docstring). Called by the Manager between the Tester's
    failures and the Developer's correction; it is not a step of the pipeline, so a run whose tests pass never involves it."""

    name = "Debugger"
    action = "Diagnose the test failures"
    service = True              # the Manager calls it when tests fail; it does not schedule it
    depends_on = ("Tester",)

    def __init__(self, store=None):
        self.store = store

    def run(self, context: ProjectContext) -> AgentResult:
        """Diagnose every failed test in the recorded test report."""
        record = self._record(context)
        if record is None:
            return AgentResult(FAILED, "There is no engineering working copy to diagnose.")
        after = (record.get("tests") or {}).get("after") or {}
        failing = [{"test": t["id"], "failure": t.get("message", "")} for t in after.get("tests", []) if t.get("outcome") in ("failed", "error")]
        return self.diagnose(context, failing)

    def diagnose(self, context: ProjectContext, failures) -> AgentResult:
        try:
            rows = _validate(failures)
        except DiagnosisError as error:
            return AgentResult(FAILED, f"Nothing was diagnosed: {error}")
        if not rows:
            return AgentResult(FAILED, "Nothing was diagnosed: there are no failing tests.")
        record = self._record(context)
        if record is None:
            return AgentResult(FAILED, "Nothing was diagnosed: there is no engineering working copy for this run.")
        after = (record.get("tests") or {}).get("after")
        if not isinstance(after, dict) or not after.get("tests"):
            return AgentResult(FAILED, "Nothing was diagnosed: no test run is on record for this change.")
        from aether.engineering import baseline, engineering_dir, save_record
        from aether.snapshot_context import stored_pin
        pin = stored_pin(context)
        copy = engineering_dir(self.store.root, pin.project_id, context.run_id) / "copy"
        texts = _read_sources(copy)
        if not texts:
            return AgentResult(FAILED, "Nothing was diagnosed: the working copy has no readable Python files.")
        reader = baseline(self.store.root, pin, record)
        changes: dict[str, set[int]] = {}
        for row in record.get("changes", []):
            path = row.get("path", "")
            if row.get("reverted") or path not in texts:
                continue
            before = ""   # a file the change created: every line is new
            if row.get("kind") != "created":
                try:
                    before = reader.read_bytes(path).decode("utf-8")
                except (OSError, KeyError, ValueError, SnapshotError):   # unreadable in the snapshot: treated as new rather than guessed
                    before = ""
            changes[path] = changed_lines(before, texts[path])
        by_id = {t.get("id"): t for t in after.get("tests", [])}
        index = SourceIndex({p: t for p, t in texts.items()})
        items = []
        for row in rows[:MAX_FAILURES]:
            recorded = str((by_id.get(row["test"]) or {}).get("message") or "")
            failure = recorded if len(recorded) > len(row["failure"]) else row["failure"]
            items.append(diagnose_failure(row["test"], row["kind"], failure, texts, changes, index))
        payload = {"schema": SCHEMA, "at": datetime.now().isoformat(timespec="seconds"), "report_sha256": _report_sha(after),
                   "diagnosed": len(items), "not_diagnosed": max(0, len(rows) - MAX_FAILURES), "unparsed_sources": index.unparsed[:20],
                   "items": [_as_dict(d) for d in items]}
        record[RECORD_KEY] = payload
        save_record(self.store.root, record)
        located = sum(1 for d in items if d.confidence != "unlocated")
        in_change = sum(1 for d in items if (d.location and d.location["change"] in ("changed_line", "changed_function"))
                        or (d.suspects and d.suspects[0].change == "changed_lines"))
        detail = (f"Diagnosed {len(items)} failing test(s): {located} located or traced, {len(items) - located} not located; "
                  f"{in_change} point(s) at code this change edited.")
        return AgentResult(DONE, detail, notes={NOTES_KEY: json.dumps(payload)})

    def _record(self, context: ProjectContext) -> dict | None:
        if self.store is None:
            return None
        from aether.engineering import load_record
        from aether.snapshot_context import stored_pin
        pin = stored_pin(context)
        return None if pin is None else load_record(self.store.root, pin.project_id, context.run_id)


def _as_dict(d: Diagnosis) -> dict:
    out = asdict(d)
    out["suspects"] = [asdict(s) for s in d.suspects]
    return out


def _read_sources(copy: Path) -> dict[str, str]:
    """The working copy's Python files, read only, never following a link out of it."""
    if not copy.is_dir():
        return {}
    root = copy.resolve()
    texts: dict[str, str] = {}
    for path in sorted(copy.rglob("*.py")):
        if len(texts) >= MAX_SOURCE_FILES:
            break
        try:
            if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root) or path.stat().st_size > MAX_FILE_BYTES:
                continue
            texts[path.relative_to(copy).as_posix()] = path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
    return texts


def hints_for_developer(diagnosis_json: str | None, failures: list[dict]) -> tuple[list[str], list[str]]:
    """What the Developer is told: one line per diagnosed failure, and the source files the diagnosis points at (not tests),
    which the Developer may then edit. Only for the failures it is about to correct."""
    try:
        payload = json.loads(diagnosis_json or "")
    except (TypeError, ValueError):
        return [], []
    wanted = {f.get("test") for f in failures}
    lines, files = [], []
    for item in (payload.get("items") or []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict) or item.get("test") not in wanted or not item.get("summary"):
            continue
        lines.append(f"Debugger's diagnosis: {item['summary']}"[:600])
        location = item.get("location") or {}
        candidates = ([location.get("path")] if item.get("category") in ("error", "syntax", "import") else []) + [s.get("path") for s in item.get("suspects", [])[:2]]
        for path in candidates:
            if isinstance(path, str) and path.endswith(".py") and not _is_test_file(path) and path not in files:
                files.append(path)
    return lines[:MAX_FAILURES], files[:2]
