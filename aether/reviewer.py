"""Reviewer Agent: a read-only, deterministic code review of the files the Developer wrote.

It reads the run's workspace and reports structured findings (path, line, severity, rule, message, recommendation). It
never writes or repairs a file and it never runs project code: every check is static (syntax tree, text and file
comparisons), so each finding can be explained by pointing at a line. No language model is involved.

Severities: blocker (the project cannot work or is unsafe as written), major (likely wrong or risky), minor (quality).
The verdict is "changes_requested" when there is any blocker or major finding, otherwise "ok". The Reviewer always
completes with its findings (status DONE): finding problems is its job, not a failure of the agent. It fails (status
FAILED) only when there is nothing to review.

The report is stored in the run's notes under NOTES_KEY as JSON (schema 1), like the Developer's validation, so it is
saved with the run, survives a restart and is shown in the interface.
"""

import ast
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

from aether.agents import Agent, AgentResult
from aether.architect import architecture_from_context, stored_architecture
from aether.bus import BusError
from aether.codegen import FORBIDDEN_CALLS, FORBIDDEN_MODULES, _STDLIB, _call_name, _import_aliases, _resolve, check_consistency
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether.data_model import data_model_status
from aether.database_review import CERTAINTIES, check_against_model, review_database, to_review_findings
from aether.feature_detection import EXTRA_KEYWORDS, FEATURE_KEYWORDS
from aether.workspace import MAX_FILE_BYTES, Workspace, WorkspaceError

NOTES_KEY = "review_report"
REVISABLE_RULES = ("file-missing", "file-modified")   # what the Developer can correct without guessing (see DeveloperAgent.revise)
SCHEMA = 1
SEVERITIES = ("blocker", "major", "minor")
MAX_FINDINGS = 200          # a flood of findings is itself reported, once, instead of being stored without limit

_SECRET_NAME = re.compile(r"(password|passwd|secret|api_?key|token|private_?key)", re.I)
_PLACEHOLDER = re.compile(r"^(|changeme|change_me|xxx+|todo|none|null|your[-_ ].*|<.*>|\*+|example.*|test.*|dummy.*)$", re.I)
_TODO = re.compile(r"#\s*(TODO|FIXME|XXX|HACK)\b", re.I)
_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|/(?:home|Users|tmp|var|etc|usr)/)")
_LOCAL_REF = re.compile(r"""(?:href|src)\s*=\s*["']([^"'#?{}:]+)["']""", re.I)


@dataclass
class Finding:
    path: str                 # project-relative path, or "" for a finding about the project as a whole
    line: int | None
    severity: str             # blocker | major | minor
    rule: str                 # a short stable name, e.g. "syntax-error"
    message: str              # what is wrong
    recommendation: str       # what to do about it
    certainty: str = ""       # database findings only: confirmed | warning | suggestion (see aether.database_review)


@dataclass
class ReviewReport:
    verdict: str                          # "ok" | "changes_requested"
    files_reviewed: int
    findings: list[Finding] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)   # what this review did NOT verify, stated plainly
    schema: int = SCHEMA
    source: str = "deterministic static analysis"
    database: dict | None = None                           # the database specialist's summary (tables, keys, indexes, migrations), or state "none"

    def counts(self) -> dict[str, int]:
        return {level: sum(1 for f in self.findings if f.severity == level) for level in SEVERITIES}

    def to_json(self) -> str:
        return json.dumps({**asdict(self), "counts": self.counts()})


def report_from_json(raw: str | None) -> ReviewReport | None:
    """A stored report, validated. None when there is none or it is malformed (never raises)."""
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("verdict") not in ("ok", "changes_requested"):
            return None
        findings = [Finding(path=str(f["path"]), line=f["line"] if isinstance(f.get("line"), int) else None,
                            severity=f["severity"], rule=str(f["rule"]), message=str(f["message"]),
                            recommendation=str(f["recommendation"]),
                            certainty=f.get("certainty") if f.get("certainty") in ("confirmed", "warning", "suggestion") else "")
                    for f in data["findings"] if f.get("severity") in SEVERITIES]
        database = data.get("database")
        return ReviewReport(verdict=data["verdict"], files_reviewed=int(data["files_reviewed"]), findings=findings,
                            not_checked=[str(x) for x in data.get("not_checked", [])], source=str(data.get("source", "")),
                            database=database if isinstance(database, dict) else None)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


class _Collector:
    def __init__(self):
        self.findings: list[Finding] = []
        self.truncated = False

    def add(self, path: str, line: int | None, severity: str, rule: str, message: str, recommendation: str) -> None:
        if len(self.findings) >= MAX_FINDINGS:
            self.truncated = True
            return
        self.findings.append(Finding(path, line, severity, rule, message, recommendation))


# ------------------------------------------------------------------------------------------------ python rules

def _is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or path.startswith("tests/")


def _trivial_body(body: list[ast.stmt]) -> bool:
    """True for a body that does nothing: only pass, ..., a docstring or `raise NotImplementedError`."""
    for node in body:
        if isinstance(node, ast.Pass):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue   # a docstring or `...`
        if isinstance(node, ast.Raise) and "NotImplementedError" in ast.dump(node.exc or ast.Pass()):
            continue
        return False
    return True


def _is_constant_text(node: ast.AST) -> bool:
    """Text that is fixed in the source: a string literal, an UPPER_CASE constant, or those joined with +."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.Name):
        return node.id.isupper()
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and _is_constant_text(node.left) and _is_constant_text(node.right)


def _is_stringy(node: ast.AST) -> bool:
    """An expression that builds text from run-time values: an f-string with a value in it, "..." % x, "...".format(x),
    or text joined with something that is not a fixed constant. Joining only fixed pieces is fine."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(part, ast.FormattedValue) for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        return isinstance(node.left, ast.Constant)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return not _is_constant_text(node) and (_is_constant_text(node.left) or _is_constant_text(node.right) or _is_stringy(node.left) or _is_stringy(node.right))
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"         and isinstance(node.func.value, ast.Constant) and bool(node.args or node.keywords)


def _review_python(path: str, text: str, out: _Collector) -> ast.Module | None:
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as error:
        out.add(path, error.lineno, "blocker", "syntax-error", f"Python syntax error: {error.msg}.",
                "Fix the syntax so the file can be imported at all.")
        return None
    aliases = _import_aliases(tree)
    undocumented = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", None)
        if isinstance(node, ast.Call):
            name = _resolve(_call_name(node.func), aliases)
            if name in FORBIDDEN_CALLS:
                out.add(path, line, "blocker", "forbidden-call", f"Calls {name}(), which can run or delete things you did not intend.",
                        "Replace it with a safe, explicit alternative.")
            if name.endswith(("yaml.load", "yaml.unsafe_load")) and not any(k.arg == "Loader" for k in node.keywords):
                out.add(path, line, "major", "unsafe-deserialisation", "yaml.load without a safe Loader can construct arbitrary objects.",
                        "Use yaml.safe_load.")
            if any(k.arg == "verify" and isinstance(k.value, ast.Constant) and k.value.value is False for k in node.keywords):
                out.add(path, line, "major", "tls-verification-off", "TLS certificate verification is switched off (verify=False).",
                        "Leave certificate verification on.")
            if any(k.arg == "debug" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords) \
                    and name.endswith(".run"):
                out.add(path, line, "major", "debug-server", "The server is started with debug=True, which exposes an interactive debugger.",
                        "Turn debug off outside development.")
            if any(k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords):
                out.add(path, line, "blocker", "shell-true", "A command is run through the shell (shell=True).", "Pass an argument list without a shell.")
            if isinstance(node.func, ast.Attribute) and node.func.attr in ("execute", "executemany", "executescript") \
                    and node.args and _is_stringy(node.args[0]):
                out.add(path, line, "major", "sql-injection-risk", "A database query is built by joining text, which allows SQL injection.",
                        "Use placeholders (?) and pass the values separately.")
            if name == "open" and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str) \
                    and _ABSOLUTE_PATH.match(node.args[0].value):
                out.add(path, line, "minor", "hardcoded-path", f"A machine-specific path is hard-coded: {node.args[0].value!r}.",
                        "Use a relative path or a setting.")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_MODULES:
                    out.add(path, line, "blocker", "forbidden-import", f"Imports {alias.name!r}, a module reserved for running or loading code.",
                            "Remove the import or use a safer approach.")
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in FORBIDDEN_MODULES:
            out.add(path, line, "blocker", "forbidden-import", f"Imports from {node.module!r}, a module reserved for running or loading code.",
                    "Remove the import or use a safer approach.")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and len(value.value) >= 6 \
                    and not _PLACEHOLDER.match(value.value.strip()):
                for target in targets:
                    name = target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else ""
                    if name and _SECRET_NAME.search(name):
                        out.add(path, line, "major", "hardcoded-secret", f"{name} is set to a literal value in the source.",
                                "Read secrets from the environment or a configuration file that is not committed.")
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                out.add(path, line, "minor", "bare-except", "A bare 'except:' also catches exit signals and hides real errors.", "Catch specific exceptions.")
            elif _trivial_body(node.body) and not any(isinstance(n, ast.Raise) for n in node.body):
                out.add(path, line, "minor", "swallowed-exception", "An exception is caught and ignored.", "Handle it or at least log it.")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if _trivial_body(node.body) and not _is_test_path(path) and not _is_abstract_or_protocol(node):
                out.add(path, line, "major", "unimplemented", f"{node.name}() has no implementation.", "Implement it or remove it.")
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith("_") \
                and ast.get_docstring(node) is None:
            undocumented.append(node)
    if undocumented and not _is_test_path(path):
        out.add(path, undocumented[0].lineno, "minor", "missing-docstring",
                f"{len(undocumented)} public definition(s) have no docstring, starting with {undocumented[0].name}.",
                "Add a one-line docstring saying what each is for.")
    return tree


def _is_abstract_or_protocol(node: ast.AST) -> bool:
    decorators = {_call_name(d) for d in getattr(node, "decorator_list", [])}
    return bool(decorators & {"abstractmethod", "abc.abstractmethod", "overload", "typing.overload"})


def _review_text(path: str, text: str, out: _Collector) -> None:
    for number, line in enumerate(text.splitlines(), start=1):
        if _TODO.search(line):
            out.add(path, number, "minor", "todo-marker", "A TODO or FIXME marker was left in the code.", "Finish it or remove the marker.")


def _review_other(path: str, text: str, files: set[str], out: _Collector) -> None:
    suffix = path.rsplit(".", 1)[-1].lower()
    if suffix == "json":
        try:
            json.loads(text)
        except ValueError as error:
            out.add(path, getattr(error, "lineno", None), "blocker", "invalid-json", f"Invalid JSON: {error}.", "Fix the JSON syntax.")
    elif suffix == "html":
        folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
        for match in _LOCAL_REF.finditer(text):
            ref = match.group(1).strip()
            if ref.startswith(("http", "//", "data", "mailto")) or not ref:
                continue
            candidates = {ref.lstrip("/"), (folder + ref).lstrip("/"), "static/" + ref.lstrip("/")}
            if not candidates & files:
                out.add(path, text[:match.start()].count("\n") + 1, "major", "missing-asset", f"Refers to {ref!r}, which is not in the project.",
                        "Add the file or correct the reference.")


def _review_templates(py_files: dict[str, ast.Module], files: set[str], out: _Collector) -> None:
    """render_template("x.html") with a literal name must find that template in the project."""
    for path, tree in py_files.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node.func).endswith("render_template") and node.args \
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                name = node.args[0].value
                if not ({name, f"templates/{name}"} & files):
                    out.add(path, node.lineno, "major", "missing-template", f"Renders template {name!r}, which is not in the project.",
                            "Add the template or correct the name.")


# ------------------------------------------------------------------------------------------------ project rules

def _declared_requirements(texts: dict[str, str]) -> set[str]:
    names = set()
    for path in ("requirements.txt",):
        for line in texts.get(path, "").splitlines():
            match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)", line)
            if match and not line.lstrip().startswith("#"):
                names.add(match.group(1))
    return names


def _feature_evidence(context: ProjectContext, texts: dict[str, str], out: _Collector) -> None:
    """A feature the requirement asked for should leave some trace in the code (a deliberately loose check)."""
    if context.brief is None:
        return
    body = "\n".join(t.lower() for p, t in texts.items() if not _is_test_path(p) and not p.endswith(".md")).lower()
    for feature in context.brief.features:
        words = FEATURE_KEYWORDS.get(feature, []) + EXTRA_KEYWORDS.get(feature, [])
        if words and not any(re.search(rf"\b{re.escape(w)}\b", body) for w in words):
            out.add("", None, "minor", "feature-not-evident", f"The requirement asks for {feature.replace('_', ' ')}, but no file mentions it.",
                    "Check that the project really provides this feature.")


def _plan_adherence(context: ProjectContext, texts: dict[str, str], out: _Collector) -> None:
    spec = architecture_from_context(context)
    if spec is not None:
        for planned in spec.files:
            if planned.path not in texts:
                out.add(planned.path, None, "major", "architecture-file-missing",
                        f"The approved architecture names {planned.path} ({planned.purpose}), but it was not generated.",
                        "Generate the file or update the architecture.")
    if context.plan is not None and any(r.covers for r in context.files):
        covered = {n for r in context.files for n in r.covers}
        missing = [n for n in range(1, len(context.plan.steps) + 1) if n not in covered]
        if missing:
            out.add("", None, "minor", "plan-step-uncovered", f"Plan step(s) {', '.join(map(str, missing))} are not carried out by any file.",
                    "Check whether these steps still need work.")


NOT_CHECKED = [
    "The project was not run: nothing here shows that it works.",
    "No language model reviewed the code: only the rules above were applied.",
    "Logic errors that are not visible in the syntax tree are not detected.",
]


def review_files(context: ProjectContext, texts: dict[str, str], extra: list[Finding] = ()) -> ReviewReport:
    """The deterministic review of a project's files (path -> text). Pure: reads nothing, writes nothing, runs nothing."""
    out = _Collector()
    out.findings.extend(extra)
    names = set(texts)
    trees: dict[str, ast.Module] = {}
    for path in sorted(texts):
        text = texts[path]
        try:
            if path.endswith(".py"):
                tree = _review_python(path, text, out)
                if tree is not None:
                    trees[path] = tree
            else:
                _review_other(path, text, names, out)
            if path.endswith((".py", ".html", ".css", ".sql")):
                _review_text(path, text, out)
        except Exception as error:   # one odd file must not hide the findings about the others
            out.add(path, None, "minor", "analysis-failed", f"The review could not analyse this file ({type(error).__name__}).",
                    "Look at the file by hand.")
    _review_templates(trees, names, out)
    spec = architecture_from_context(context)
    dependencies = list(spec.dependencies) if spec else []
    dependencies += sorted(_declared_requirements(texts))
    for path, problems in sorted(check_consistency({p: t for p, t in texts.items() if p.endswith(".py")}, dependencies).items()):
        for problem in problems:
            severity = "major" if "neither standard library" in problem else "blocker"
            out.add(path, None, severity, "import-consistency", problem,
                    "Add the missing file or dependency, or correct the import.")
    if not any(_is_test_path(p) for p in texts):
        out.add("", None, "minor", "no-tests", "The project has no tests.", "Add tests for the main behaviour.")
    if not any(p.lower().startswith("readme") for p in texts):
        out.add("", None, "minor", "no-readme", "The project has no README.", "Add a README saying what it is and how to run it.")
    _plan_adherence(context, texts, out)
    _feature_evidence(context, texts, out)
    database = review_database(texts)   # the database specialist: read-only, never runs SQL or connects to a database
    # the Architect's data model, only if it is the current one for this run; an absent model is not a defect and adds nothing
    status = data_model_status(context, stored_architecture(context), spec.data_model if spec is not None else None)
    against_model = check_against_model(database, status.model) if status.status == "current" else []
    for finding in to_review_findings(database, Finding) + to_review_findings(against_model, Finding):
        if len(out.findings) >= MAX_FINDINGS:
            out.truncated = True
            break
        out.findings.append(finding)
    database.summary["data_model"] = {"status": status.status, "reason": status.reason,
                                      "tables": len(status.model.tables) if status.model is not None else 0,
                                      "counts": {c: sum(1 for f in against_model if f.certainty == c) for c in CERTAINTIES}}
    if out.truncated:
        out.findings.append(Finding("", None, "minor", "too-many-findings", f"Only the first {MAX_FINDINGS} findings are listed.",
                                    "Fix the listed problems and review again."))
    order = {level: i for i, level in enumerate(SEVERITIES)}
    findings = sorted(out.findings, key=lambda f: (order[f.severity], f.path, f.line or 0, f.rule))
    verdict = "changes_requested" if any(f.severity in ("blocker", "major") for f in findings) else "ok"
    not_checked = list(NOT_CHECKED) + (database.summary.get("not_checked", []) if database.state == "analysed" else [])
    if status.status in ("stale", "invalid"):
        not_checked.append(status.reason)
    elif status.status == "current":
        not_checked.append("The Architect's data model was compared with the schema the files define, never with a running database.")
    return ReviewReport(verdict=verdict, files_reviewed=len(texts), findings=findings, not_checked=not_checked, database=database.summary)


# ------------------------------------------------------------------------------------------------ the agent

class ReviewerAgent(Agent):
    name = "Reviewer"
    action = "Review generated files"
    receives_direct = True   # other agents may send it a review_request, which it reads from its inbox
    depends_on = ("Developer",)

    def __init__(self, store: RunStore | None = None):
        self.store = store or RunStore()

    def preview(self, context: ProjectContext) -> str:
        return "Read the generated files and report findings. Nothing is changed or run."

    def run(self, context: ProjectContext) -> AgentResult:
        if not context.files:
            return AgentResult(FAILED, "There are no generated files to review.")
        requests = self.bus.inbox("review_request") if self.bus is not None else []
        for message in requests:   # the Developer asked for this review directly: it is now being processed
            self.bus.acknowledge(message)
        first = self._review(context)
        if isinstance(first, AgentResult):
            return first
        report, extra, note = first, {}, ""
        fixable = [f for f in report.findings if f.severity in ("blocker", "major") and f.rule in REVISABLE_RULES]
        if fixable and self.bus is not None and self.bus.has("Developer") and int(context.notes.get("revision_count") or 0) < 1:
            rows = [{"severity": f.severity, "rule": f.rule, "path": f.path, "line": f.line, "message": f.message, "recommendation": f.recommendation} for f in fixable[:20]]
            try:   # feedback straight to the Developer; the Manager is not in this exchange
                reply = self.bus.request("Developer", "correction_request", f"{len(rows)} finding(s) the Developer can correct", {"findings": rows})
            except BusError as error:
                note = f"; direct feedback not delivered ({error})"
            else:
                if reply.status == "done":
                    again = self._review(context)   # re-evaluate what the Developer returned
                    if not isinstance(again, AgentResult):
                        report = again
                        extra = {"revision_count": "1"}
                        note = f"; {len(rows)} finding(s) sent to the Developer directly, corrected and re-reviewed"
                else:
                    note = f"; the Developer declined the direct feedback ({reply.summary[:100]})"
        return self._result(report, extra, note)

    def _review(self, context: ProjectContext):
        """The deterministic review of the run's files now: a ReviewReport, or an AgentResult when it cannot even start."""
        root = self.store.workspace_dir(context.run_id)
        if not root.is_dir():
            return AgentResult(FAILED, "The project's workspace folder does not exist, so there is nothing to review.")
        workspace = Workspace(root)
        texts: dict[str, str] = {}
        problems: list[Finding] = []
        for record in context.files:
            try:
                target = workspace.resolve(record.path)   # refuses absolute, climbing and unsafe paths
            except WorkspaceError as error:
                problems.append(Finding(str(record.path)[:120], None, "blocker", "unsafe-path", f"The run records an unsafe path: {error}",
                                        "Do not use this project; regenerate it."))
                continue
            if not target.is_file():
                problems.append(Finding(record.path, None, "blocker", "file-missing", "The file was recorded when it was written but is no longer there.",
                                        "Regenerate the project or restore the file."))
                continue
            data = target.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                problems.append(Finding(record.path, None, "major", "file-too-large", f"The file is larger than {MAX_FILE_BYTES} bytes.", "Split it."))
                continue
            if hashlib.sha256(data).hexdigest() != record.sha256:
                problems.append(Finding(record.path, None, "major", "file-modified", "The file changed after AETHER wrote it (its checksum differs).",
                                        "Check who changed it; review the current content."))
            try:
                texts[record.path] = data.decode("utf-8")
            except UnicodeDecodeError:
                problems.append(Finding(record.path, None, "major", "not-text", "The file is not valid UTF-8 text.", "Check the file."))
        return review_files(context, texts, problems)

    @staticmethod
    def _result(report, extra: dict, note: str) -> AgentResult:
        counts = report.counts()
        detail = (f"{report.verdict.replace('_', ' ')}: {counts['blocker']} blocker, {counts['major']} major, {counts['minor']} minor "
                  f"in {report.files_reviewed} files{note}")
        raised = [{"kind": "issue", "summary": f"{f.severity} {f.rule}{' in ' + f.path if f.path else ''}: {f.message}"[:280],
                   "payload": {"severity": f.severity, "rule": f.rule, "path": f.path, "line": f.line, "recommendation": f.recommendation}}
                  for f in report.findings if f.severity in ("blocker", "major")][:5]
        return AgentResult(DONE, detail, notes={NOTES_KEY: report.to_json(), **extra}, raised=raised)
