"""Tester Agent: finds a project's tests, plans how to run them, and runs them ONLY inside an isolated sandbox.

What it does, in order:
  1. Reads the generated files (through the run's Workspace) and discovers the tests by parsing them. Nothing is run.
  2. Builds a test plan: the framework, the allow-listed command, the limits, and the tests it found.
  3. If the plan is sound, asks the SandboxRunner to run it. The runner (aether/sandbox.py) is the only code that may run
     generated code, and only in a container. With no proven sandbox the result is "unavailable": the tests are listed as
     "unexecuted" and nothing runs anywhere. It never falls back to running on this computer.
  4. Parses the output into per-test outcomes (passed, failed, skipped, error, unexecuted) and a status, and stores a
     structured report in the run's notes under NOTES_KEY as JSON (schema 1).

The agent finishes with status DONE whenever it produced a report, including when tests fail or could not run: the report
says what happened. It fails (FAILED) when there are no files to test or the sandbox itself breaks unexpectedly.
"""

import ast
import json
import re
from dataclasses import asdict, dataclass, field

from aether.agents import Agent, AgentResult
from aether.architect import architecture_from_context
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether.codegen import _STDLIB
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json as load_review_report
from aether.safety import guard
from aether.sandbox import (
    ALLOWED_COMMANDS, SandboxError, SandboxLimits, SandboxResult, SandboxRunner, SandboxUnavailable, project_snapshot,
    runner_from_environment,
)
from aether.workspace import MAX_FILE_BYTES, Workspace, WorkspaceError

NOTES_KEY = "test_report"
SCHEMA = 1
OUTCOMES = ("passed", "failed", "skipped", "error", "unexecuted")
STATUSES = ("passed", "failed", "error", "timeout", "killed", "unavailable", "blocked", "no_tests")
TAIL = 4000            # characters of stdout/stderr kept in the report (the end of the output, where failures are)
MESSAGE = 600          # characters kept of one test's failure message


@dataclass
class TestCaseResult:
    __test__ = False   # not a pytest test class, whatever its name suggests
    id: str
    outcome: str            # passed | failed | skipped | error | unexecuted
    message: str = ""
    duration_s: float | None = None


@dataclass
class TestReport:
    __test__ = False
    status: str                                   # see STATUSES
    reason: str                                   # one plain sentence: why this status
    framework: str = ""
    command: list[str] = field(default_factory=list)
    tests: list[TestCaseResult] = field(default_factory=list)
    exit_code: int | None = None
    duration_s: float | None = None
    stdout_tail: str = ""
    stderr_tail: str = ""
    sandbox: dict | None = None                   # engine, image and limits when anything was executed
    not_verified: list[str] = field(default_factory=list)
    schema: int = SCHEMA

    def counts(self) -> dict[str, int]:
        return {outcome: sum(1 for t in self.tests if t.outcome == outcome) for outcome in OUTCOMES}

    @property
    def executed(self) -> bool:
        return self.sandbox is not None

    def to_json(self) -> str:
        return json.dumps({**asdict(self), "counts": self.counts(), "executed": self.executed})


def load_test_report(raw: str | None) -> TestReport | None:
    """A stored report, validated. None when there is none or it is malformed (never raises)."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("status") not in STATUSES:
            return None
        tests = [TestCaseResult(id=str(t["id"]), outcome=t["outcome"], message=str(t.get("message", "")),
                                duration_s=t.get("duration_s") if isinstance(t.get("duration_s"), (int, float)) else None)
                 for t in data.get("tests", []) if t.get("outcome") in OUTCOMES]
        sandbox = data.get("sandbox")
        return TestReport(status=data["status"], reason=str(data.get("reason", "")), framework=str(data.get("framework", "")),
                          command=[str(c) for c in data.get("command", [])], tests=tests,
                          exit_code=data.get("exit_code") if isinstance(data.get("exit_code"), int) else None,
                          duration_s=data.get("duration_s") if isinstance(data.get("duration_s"), (int, float)) else None,
                          stdout_tail=str(data.get("stdout_tail", "")), stderr_tail=str(data.get("stderr_tail", "")),
                          sandbox=sandbox if isinstance(sandbox, dict) else None,
                          not_verified=[str(x) for x in data.get("not_verified", [])])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


# ------------------------------------------------------------------------------------------------ discovery

def _is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py") or path.startswith("tests/"))


def _module_name(path: str) -> str:
    """The name unittest gives the module: with `discover -s tests` the tests/ folder is the start directory."""
    return (path[len("tests/"):] if path.startswith("tests/") else path)[:-3].replace("/", ".")


def discover_tests(texts: dict[str, str]) -> tuple[list[str], set[str], list[str]]:
    """(test ids, frameworks used, problems) found by parsing the project's test files. Nothing is imported or run."""
    ids, frameworks, problems = [], set(), []
    for path in sorted(p for p in texts if _is_test_file(p)):
        try:
            tree = ast.parse(texts[path], filename=path)
        except SyntaxError as error:
            problems.append(f"{path}: syntax error on line {error.lineno}, so its tests cannot be run.")
            continue
        module = _module_name(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                frameworks.update(a.name.split(".")[0] for a in node.names if a.name.split(".")[0] in ("unittest", "pytest"))
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in ("unittest", "pytest"):
                frameworks.add(node.module.split(".")[0])
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any(_base_name(b).endswith("TestCase") for b in node.bases):
                ids += [f"{module}.{node.name}.{f.name}" for f in node.body
                        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name.startswith("test")]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                ids.append(f"{module}.{node.name}")   # a bare test function: pytest style, unittest does not collect it
    return ids, frameworks, problems


def _base_name(node: ast.AST) -> str:
    return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""


def choose_command(texts: dict[str, str]) -> tuple[str, ...]:
    """The allow-listed command that fits the layout: tests/ folder if there is one, otherwise test*.py at the top."""
    return ALLOWED_COMMANDS[0] if any(p.startswith("tests/") for p in texts) else ALLOWED_COMMANDS[1]


# ------------------------------------------------------------------------------------------------ parsing

_VERBOSE = re.compile(r"^(?P<name>\w+) \((?P<id>[\w.]+)\)(?:\n[^\n]*?)? \.\.\. (?P<result>.+)$", re.M)
_FAILURE = re.compile(r"^(?:FAIL|ERROR): (?P<name>\w+) \((?P<id>[\w.]+)\)\n-+\n(?P<body>.*?)(?=\n={10,}|\n-{10,}\nRan |\Z)", re.M | re.S)


def parse_unittest(stderr: str) -> list[TestCaseResult]:
    """Per-test outcomes from `unittest -v` output (which goes to standard error)."""
    # A runner that decodes the child's raw bytes (the restricted-process runner) keeps Windows line endings; _FAILURE expects "\n", so without this every
    # failure message on Windows was lost (the outcomes still parsed). Only line endings are normalised; nothing else in the output is changed.
    stderr = stderr.replace("\r\n", "\n")
    failures = {m.group("id"): m.group("body").strip()[-MESSAGE:] for m in _FAILURE.finditer(stderr)}
    results = []
    for match in _VERBOSE.finditer(stderr):
        raw, test_id = match.group("result").strip(), match.group("id")
        lowered = raw.lower()
        if lowered == "ok" or lowered.startswith("expected failure"):
            outcome = "passed"
        elif lowered.startswith("skipped"):
            outcome = "skipped"
        elif lowered == "fail" or lowered.startswith("unexpected success"):
            outcome = "failed"
        else:
            outcome = "error"
        message = failures.get(test_id, "") if outcome in ("failed", "error") else (raw if outcome == "skipped" else "")
        results.append(TestCaseResult(test_id, outcome, message))
    return results


def _tail(text: str) -> str:
    return text[-TAIL:]


NOT_VERIFIED = [
    "Only the project's own tests were run; they show what those tests check, not that the software is complete.",
    "The sandbox has no network and uses the Python standard library only, so tests needing either were not exercised.",
]


# ------------------------------------------------------------------------------------------------ the agent

class TesterAgent(Agent):
    name = "Tester"
    action = "Run project tests in the sandbox"
    depends_on = ("Developer", "Reviewer")

    def __init__(self, store: RunStore | None = None, runner: SandboxRunner | None = None, limits: SandboxLimits | None = None):
        self.store = store or RunStore()
        self.runner = runner or runner_from_environment()
        self.limits = limits or SandboxLimits()

    def preview(self, context: ProjectContext) -> str:
        usable, reason = self.runner.available()
        return ("Run the project's own tests in an isolated container with no network." if usable
                else f"Find and plan the project's tests. They will not be run: {reason}")

    def run(self, context: ProjectContext) -> AgentResult:
        if not context.files:
            return AgentResult(FAILED, "There are no generated files to test.")
        root = self.store.workspace_dir(context.run_id)
        if not root.is_dir():
            return AgentResult(FAILED, "The project's workspace folder does not exist, so there is nothing to test.")
        workspace = Workspace(root)
        texts: dict[str, str] = {}
        for record in context.files:
            try:
                target = workspace.resolve(record.path)
                if target.is_file() and target.stat().st_size <= MAX_FILE_BYTES:
                    texts[record.path] = target.read_text(encoding="utf-8", errors="replace")
            except (WorkspaceError, OSError) as error:
                return AgentResult(FAILED, f"A recorded file cannot be read safely: {error}")
        report = self._report(context, root, texts)
        counts = report.counts()
        detail = f"{report.status}: {report.reason}"
        if report.tests:
            detail += f" ({counts['passed']} passed, {counts['failed'] + counts['error']} failed, {counts['skipped']} skipped, {counts['unexecuted']} not run)"
        raised = [] if report.status in ("passed", "no_tests") else [
            {"kind": "issue", "summary": f"Tests {report.status}: {report.reason}"[:280],
             "payload": {"status": report.status, "executed": report.executed, "reason": report.reason}}]
        return AgentResult(DONE, detail, notes={NOTES_KEY: report.to_json()}, raised=raised)

    # -- planning and running
    def _report(self, context: ProjectContext, root, texts: dict[str, str]) -> TestReport:
        ids, frameworks, problems = discover_tests(texts)
        base = dict(not_verified=list(NOT_VERIFIED))
        if not ids and not any(_is_test_file(p) for p in texts):
            return TestReport("no_tests", "The project has no test files.", **base)
        if problems:
            return TestReport("blocked", "; ".join(problems), tests=[TestCaseResult(i, "unexecuted") for i in ids], **base)
        if "pytest" in frameworks:
            return TestReport("blocked", "The tests need pytest, which is a dependency: adding dependencies needs the owner's approval.",
                              framework="pytest", tests=[TestCaseResult(i, "unexecuted") for i in ids], **base)
        spec = architecture_from_context(context)
        outside = sorted(d for d in (spec.dependencies if spec else []) if d.lower().replace("-", "_") not in _STDLIB)
        if outside:
            return TestReport("blocked", f"The project lists dependencies ({', '.join(outside)}); the sandbox has the standard library only, "
                                         "so installing them needs the owner's approval.",
                              framework="unittest", tests=[TestCaseResult(i, "unexecuted") for i in ids], **base)
        review = load_review_report(context.notes.get(REVIEW_KEY))
        command = choose_command(texts)
        planned = [TestCaseResult(i, "unexecuted") for i in ids]
        if review is not None and any(f.severity == "blocker" for f in review.findings):
            return TestReport("blocked", "The review found blocking problems, so the tests were not run.", framework="unittest",
                              command=list(command), tests=planned, **base)
        allowed, why = guard(self.bus, "run_tests", f"Run {' '.join(command)[:100]} in the sandbox", texts, command=list(command), paths=sorted(texts))
        if not allowed:
            return TestReport("blocked", f"Safety did not allow the tests to run: {why}", framework="unittest", command=list(command), tests=planned, **base)
        usable, reason = self.runner.available()
        if not usable:
            return TestReport("unavailable", f"The tests were found but not run: {reason}", framework="unittest",
                              command=list(command), tests=planned, **base)
        try:
            snapshot = project_snapshot(root, sorted(texts))
            result = self.runner.run(snapshot, command, self.limits)
        except SandboxUnavailable as error:
            return TestReport("unavailable", f"The tests were found but not run: {error}", framework="unittest",
                              command=list(command), tests=planned, **base)
        except SandboxError as error:
            return TestReport("error", f"The sandbox refused the request: {error}", framework="unittest",
                              command=list(command), tests=planned, **base)
        return self._interpret(result, command, ids)

    @staticmethod
    def _interpret(result: SandboxResult, command: tuple[str, ...], ids: list[str]) -> TestReport:
        parsed = parse_unittest(result.stderr)
        seen = {t.id for t in parsed}
        tests = parsed + [TestCaseResult(i, "unexecuted") for i in ids if i not in seen]
        sandbox = {"engine": result.engine, "image": result.image, "limits": result.limits, "output_truncated": result.output_truncated}
        common = dict(framework="unittest", command=list(command), tests=tests, exit_code=result.exit_code,
                      duration_s=result.duration_s, stdout_tail=_tail(result.stdout), stderr_tail=_tail(result.stderr),
                      sandbox=sandbox, not_verified=list(NOT_VERIFIED))
        if result.status == "timeout":
            return TestReport("timeout", f"The tests did not finish within {result.limits.get('wall_seconds')} seconds and were stopped.", **common)
        if result.status == "killed":
            return TestReport("killed", "The sandbox stopped the tests (too much output or memory).", **common)
        if result.status == "error":
            return TestReport("error", "The sandbox could not start the tests.", **common)
        counts = {o: sum(1 for t in parsed if t.outcome == o) for o in OUTCOMES}
        if result.exit_code == 0 and parsed and not counts["failed"] and not counts["error"]:
            return TestReport("passed", f"All {counts['passed']} executed tests passed.", **common)
        if counts["failed"] or counts["error"]:
            return TestReport("failed", f"{counts['failed'] + counts['error']} test(s) failed.", **common)
        return TestReport("error", "The test command ended without reporting any test result.", **common)
