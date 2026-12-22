"""General-purpose code generation for the Developer: any architecture, written by a language model, checked by AETHER.

Pipeline (see GenerativeDeveloper.generate):
  1. For each file in the approved architecture, ask the provider for that file's content, giving it the requirement,
     the architecture, the full file list and the files already written (so names stay consistent).
  2. Check each answer BEFORE accepting it (`check_file`): size, syntax (Python is parsed, JSON is loaded) and a list of
     calls a generated project must not make. A failed check is sent back to the model once per attempt.
  3. Check the whole set (`check_consistency`): every local import must resolve to a generated file and every name
     imported from a local module must be defined there. Problems trigger one repair round for the files concerned.
  4. Only when everything passes are the files written, through the run's Workspace (the same path, type, size and
     count rules as the templates). If anything fails, NOTHING is written: a half-generated project is never left behind.

Nothing here runs generated code. It is parsed with `ast` and never imported, executed or compiled to bytecode.
"""

import ast
import json
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Callable

from aether.architect import ArchitectureSpec
from aether.context import FileRecord
from aether.data_model import prompt_text
from aether.llm import LLMProvider, ProviderError, ProviderTruncated, estimate_tokens
from aether.models import TaskBrief
from aether.workspace import MAX_FILE_BYTES, Workspace

# Calls a generated project must not contain. AETHER never runs the project, but the owner may, so the generator is
# held to a safe subset: no dynamic code, no shelling out, no recursive deletion. (An allow-list would be stricter, but
# would reject legitimate projects; this list can only grow.)
FORBIDDEN_CALLS = {
    "eval", "exec", "__import__", "os.system", "os.popen", "os.remove", "os.unlink", "os.rmdir", "os.removedirs",
    "shutil.rmtree", "ctypes.CDLL", "ctypes.WinDLL", "compile", "importlib.import_module", "importlib.__import__",
}
# importlib, builtins, pickle and marshal are only ever needed to reach what the lists above forbid by another route.
# This is defence in depth, not a security boundary: generated code is never run on this computer (see docs).
FORBIDDEN_MODULES = {"subprocess", "ctypes", "pty", "importlib", "builtins", "pickle", "marshal"}
# Projects are standard-library only unless the architecture lists dependencies; anything else is a hallucinated package.
_STDLIB = set(sys.stdlib_module_names)

SYSTEM_PROMPT = (
    "You are the Developer of a software engineering team. You write ONE file of a Python project at a time. "
    "Reply with the complete content of that file inside a single fenced code block and nothing else. "
    "Use only the Python standard library unless told otherwise. Do not run commands, delete files, or use eval/exec."
)


class GenerationError(Exception):
    """Generation failed. `problems` lists every reason; nothing was written."""

    def __init__(self, message: str, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or [message]
        self.attempts: list[tuple[str, str]] = []   # the rejected attempts made before it failed (set by generate())
        self.report = None                           # the GenerationReport at the moment of failure (set by generate())


@dataclass
class GenerationReport:
    files: dict[str, str]                                      # path -> content, all validated
    attempts: list[tuple[str, str]] = field(default_factory=list)   # (path, why an attempt was rejected)
    model_calls: int = 0
    outputs: int = 0            # answers the model gave for files (accepted or not)
    valid_outputs: int = 0      # of those, the ones that passed the per-file checks
    consistency: str = "not_reached"   # passed | failed | not_reached (cross-file check)


# ----------------------------------------------------------------------------------------------- per-file checks

def extract_code(answer: str) -> str:
    """The code in a model answer: the first fenced block if there is one, otherwise the whole answer."""
    match = re.search(r"```[a-zA-Z0-9_+\-]*[ \t]*\r?\n(.*?)```", answer, re.DOTALL)
    return (match.group(1) if match else answer).strip("\r\n") + "\n"


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    """local name -> real dotted name, so `import os as o` and `from os import system as s` cannot hide a forbidden call."""
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for alias in node.names:
                aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return aliases


def _resolve(name: str, aliases: dict[str, str]) -> str:
    head, _, rest = name.partition(".")
    if head not in aliases:
        return name
    return f"{aliases[head]}.{rest}" if rest else aliases[head]


def check_file(path: str, content: str) -> list[str]:
    """Problems with one generated file; an empty list means it is acceptable."""
    problems = []
    if not content.strip():
        return [] if path.endswith("__init__.py") else ["The file is empty."]
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        return [f"The file is larger than {MAX_FILE_BYTES} bytes."]
    suffix = path.rsplit(".", 1)[-1].lower()
    if suffix == "json":
        try:
            json.loads(content)
        except ValueError as error:
            problems.append(f"Invalid JSON: {error}")
    elif suffix == "py":
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError as error:
            return [f"Python syntax error on line {error.lineno}: {error.msg}"]
        aliases = _import_aliases(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = _resolve(_call_name(node.func), aliases)
                if name in FORBIDDEN_CALLS:
                    problems.append(f"Forbidden call {name}() on line {node.lineno}.")
            elif isinstance(node, ast.Import):
                problems += [f"Forbidden import {a.name!r} on line {node.lineno}." for a in node.names
                             if a.name.split(".")[0] in FORBIDDEN_MODULES]
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in FORBIDDEN_MODULES:
                problems.append(f"Forbidden import {node.module!r} on line {node.lineno}.")
    return problems


# ----------------------------------------------------------------------------------------------- consistency

def _module_files(files: dict[str, str]) -> dict[str, str]:
    """dotted module name -> file path, for the generated Python files."""
    modules = {}
    for path in files:
        if path.endswith(".py"):
            parts = path[:-3].split("/")
            if parts[-1] == "__init__":
                parts = parts[:-1]
            if parts:
                modules[".".join(parts)] = path
    return modules


def _defined_names(tree: ast.Module) -> set[str]:
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(t.id for t in targets if isinstance(t, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
    return names


def check_consistency(files: dict[str, str], dependencies: list[str] = ()) -> dict[str, list[str]]:
    """{path: problems} for imports that do not line up across the generated files."""
    modules = _module_files(files)
    local_roots = {name.split(".")[0] for name in modules}
    allowed_external = {d.lower().replace("-", "_") for d in dependencies}
    trees = {}
    for path, content in files.items():
        if path.endswith(".py"):
            try:
                trees[path] = ast.parse(content)
            except SyntaxError:
                continue   # reported by check_file
    problems: dict[str, list[str]] = {}

    def add(path: str, message: str):
        problems.setdefault(path, []).append(message)

    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in local_roots:
                        if alias.name not in modules:
                            add(path, f"Imports {alias.name!r}, but no generated file provides it.")
                    elif root not in _STDLIB and root.lower() not in allowed_external:
                        add(path, f"Imports {root!r}, which is neither standard library nor a listed dependency.")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root = node.module.split(".")[0]
                if root in local_roots:
                    target = modules.get(node.module)
                    if target is None:
                        add(path, f"Imports from {node.module!r}, but no generated file provides it.")
                        continue
                    if target in trees:
                        defined = _defined_names(trees[target])
                        for alias in node.names:
                            submodule = f"{node.module}.{alias.name}"
                            if alias.name != "*" and alias.name not in defined and submodule not in modules:
                                add(path, f"Imports {alias.name!r} from {node.module!r}, but {target} does not define it.")
                elif root not in _STDLIB and root.lower() not in allowed_external:
                    add(path, f"Imports {root!r}, which is neither standard library nor a listed dependency.")
    return problems


# ----------------------------------------------------------------------------------------------- generation

def _order(paths: list[str]) -> list[str]:
    """Source before tests before docs, so tests are written against code that already exists."""
    def rank(path: str) -> int:
        return 2 if path.lower().endswith(".md") else 1 if path.startswith("tests/") or "/test_" in path or path.startswith("test_") else 0
    return sorted(paths, key=lambda p: (rank(p), paths.index(p)))


DEFAULT_PROMPT_BUDGET = 5000    # tokens, when the provider has no fixed context window
FULL_FILE_CHARS = 2500          # a related file is shown in full only up to this size


def signatures(content: str) -> str:
    """The public outline of a Python file: classes with their method signatures, functions, and top-level constants.
    Enough for another file to import from it correctly, at a fraction of the size. Unparseable code gives ''. """
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return ""

    def args(node) -> str:
        try:
            return ast.unparse(node.args)
        except Exception:
            return "..."

    lines = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines.append(f"def {node.name}({args(node)})")
        elif isinstance(node, ast.ClassDef):
            lines.append(f"class {node.name}:")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines.append(f"    def {item.name}({args(item)})")
        elif isinstance(node, ast.Assign):
            lines += [f"{t.id} = ..." for t in node.targets if isinstance(t, ast.Name)]
    return "\n".join(lines)


def related_paths(path: str, written: dict[str, str]) -> list[str]:
    """Written files this one most likely depends on: for tests/test_x.py, the module x; otherwise none (outlines cover the rest)."""
    stem = path.rsplit("/", 1)[-1][:-3] if path.endswith(".py") else ""
    if stem.startswith("test_"):
        target = stem[5:]
        return [p for p in written if p.endswith(f"/{target}.py") or p == f"{target}.py"]
    return []


def _file_prompt(brief: TaskBrief, spec: ArchitectureSpec, path: str, written: dict[str, str], problem: str,
                 budget_tokens: int = DEFAULT_PROMPT_BUDGET) -> str:
    """The prompt for one file, kept inside `budget_tokens`. Always: requirement, architecture, the file list, the task
    and any rejection reason. Then, as far as the budget allows: the full text of the file this one depends on, then
    outlines (signatures only) of the other Python files already written. Raises GenerationError if even the always-part
    does not fit, because truncating the task itself would silently produce a wrong file."""
    purpose = next(f.purpose for f in spec.files if f.path == path)
    listing = "\n".join(f"- {f.path}: {f.purpose}" for f in spec.files)
    head = (
        f"Requirement: {brief.requirement}\nArchitecture: {spec.summary}\nStack: {', '.join(spec.stack)}\n"
        f"Modules: {', '.join(spec.modules)}\n"
        + (f"Entities: {json.dumps([e.__dict__ for e in spec.entities])}\n" if spec.entities else "")
        + (f"Data model (the approved database design: create exactly these tables, columns, keys and indexes):\n{prompt_text(spec.data_model)}\n"
           if spec.data_model is not None else "")
        + (f"Endpoints: {json.dumps([e.__dict__ for e in spec.endpoints])}\n" if spec.endpoints else "")
        + f"\nAll files of the project:\n{listing}\n")
    tail = (f"\nWrite the file {path!r}: {purpose}.\n"
            "Imports between project files must use the exact module paths from the file list. Tests use unittest.\n")
    if problem:
        tail += f"\nYour previous version was rejected: {problem}\nWrite the corrected complete file."
    if estimate_tokens(SYSTEM_PROMPT + head + tail) > budget_tokens:
        raise GenerationError(f"The architecture is too large to describe to the model for {path} "
                              f"(more than {budget_tokens} tokens before any existing code).")

    related = related_paths(path, written)
    full = "".join(f"\n--- {p} (full) ---\n{written[p][:FULL_FILE_CHARS]}\n" for p in related)
    outlines = "".join(f"\n--- {p} (outline) ---\n{signatures(c)}\n" for p, c in written.items()
                       if p.endswith(".py") and p not in related and signatures(c))
    for context in (full + outlines, full, outlines, ""):
        text = head + (f"\nFiles already written (import from them exactly as defined):{context}\n" if context else "") + tail
        if estimate_tokens(SYSTEM_PROMPT + text) <= budget_tokens:
            return text
    return head + tail


Progress = Callable[[dict], None]


class GenerativeDeveloper:
    def __init__(self, provider: LLMProvider, attempts_per_file: int = 2, repair_rounds: int = 1,
                 time_budget: float = 900, file_timeout: float | None = None, on_progress: Progress | None = None):
        self.provider = provider
        self.on_progress = on_progress
        self.attempts_per_file = max(1, attempts_per_file)
        self.repair_rounds = max(0, repair_rounds)
        self.time_budget = time_budget
        self.file_timeout = file_timeout

    def _emit(self, **event) -> None:
        if self.on_progress is not None:
            try:
                self.on_progress(event)
            except Exception:   # progress reporting must never break generation
                pass

    def _one_file(self, brief, spec, path, written, report, deadline, problem="") -> str:
        for _ in range(self.attempts_per_file):
            if time.monotonic() > deadline:
                raise GenerationError(f"The time budget ran out while writing {path}.")
            budget = self.provider.prompt_budget_tokens() or DEFAULT_PROMPT_BUDGET
            try:
                report.model_calls += 1
                answer = self.provider.complete(SYSTEM_PROMPT, _file_prompt(brief, spec, path, written, problem, budget),
                                                timeout=self.file_timeout)
            except ProviderTruncated:
                report.outputs += 1
                problem = "Your answer was cut off before the file was complete. Write a shorter, simpler version of the file."
                report.attempts.append((path, problem))
                self._emit(stage="retry", path=path, detail=problem)
                continue
            except ProviderError as error:
                raise GenerationError(f"The model failed while writing {path}: {error}") from error
            content = extract_code(answer)
            issues = check_file(path, content)
            report.outputs += 1
            if not issues:
                report.valid_outputs += 1
                return content
            problem = " ".join(issues[:3])
            report.attempts.append((path, problem))
            self._emit(stage="retry", path=path, detail=problem)
        raise GenerationError(f"{path} could not be generated acceptably: {problem}", [f"{path}: {problem}"])

    def generate(self, brief: TaskBrief, spec: ArchitectureSpec) -> GenerationReport:
        """All validated files, or GenerationError. Writes nothing."""
        report = GenerationReport(files={})
        try:
            return self._generate(brief, spec, report)
        except GenerationError as error:
            error.attempts = list(report.attempts)
            error.report = report
            raise

    def _generate(self, brief: TaskBrief, spec: ArchitectureSpec, report: GenerationReport) -> GenerationReport:
        deadline = time.monotonic() + self.time_budget
        order = _order(spec.file_paths())
        for number, path in enumerate(order, 1):
            self._emit(stage="file", path=path, number=number, total=len(order), detail=f"Writing {path} ({number} of {len(order)})")
            report.files[path] = self._one_file(brief, spec, path, report.files, report, deadline)
        self._emit(stage="checking", detail="Checking that the files fit together")
        for round_number in range(self.repair_rounds + 1):
            broken = check_consistency(report.files, spec.dependencies)
            if not broken:
                report.consistency = "passed"
                return report
            if round_number == self.repair_rounds:
                break
            for path, issues in broken.items():
                problem = " ".join(issues[:3])
                report.attempts.append((path, problem))
                others = {p: c for p, c in report.files.items() if p != path}
                report.files[path] = self._one_file(brief, spec, path, others, report, deadline, problem)
        report.consistency = "failed"
        problems = [f"{p}: {m}" for p, issues in broken.items() for m in issues]
        raise GenerationError("The generated files do not fit together: " + "; ".join(problems[:5]), problems)

    @staticmethod
    def write(workspace: Workspace, files: dict[str, str], author: str) -> list[FileRecord]:
        """Write validated files. Raises WorkspaceError/OSError on the first refusal (earlier files stay recorded by the caller)."""
        records = []
        for path, content in files.items():
            records.append(workspace.write_text(path, content, author=author))
        return records

