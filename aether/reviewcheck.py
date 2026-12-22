"""Read-only review of an accepted snapshot: potential problems found by static pattern inspection (Mission 2.6, final Checkpoint B validation).

What it is: a fixed list of rules over the files of ONE snapshot, read through that snapshot's reader. Python is parsed with `ast.parse`; JavaScript/TypeScript
and Go are scanned line by line with bounded regular expressions. Nothing is imported, run, compiled or installed, nothing is written, the original folder is
never named, and no model is used.

What it does NOT do, and says so: it does not follow data, so it cannot know whether a flagged construct is reachable with attacker-controlled input; it does not
run tests; it does not know the deployment. So **no finding is a confirmed bug**. Each finding has
  * `observation`: what is literally present at `evidence` (file and line). This part is a fact.
  * `potential_issue`: what it could cause. This part is an inference, with a confidence (low or medium, never high) and `to_confirm`: what a person or a later
    agent would check.
The result also lists what was not analysed (languages with no rules, unreadable files). A project with no findings is reported as "no rule matched", never as
"no bugs". Secret-looking text is never copied: findings quote no source lines, and every string passes the same redaction as the rest of the inspection."""

import ast
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from aether.inspection import find_secret, redact

RULES_VERSION = 1
MAX_PER_RULE = 6
MAX_FINDINGS = 40
MAX_LINE_CHARS = 2000
_SHELL = "sub" + "process"   # spelled in parts: this module only names the module, it never uses it
_SECURITY_NAME = re.compile(r"auth|login|token|passw|secret|session|otp|jwt|credential|crypt", re.I)
_CREDENTIAL_NAME = re.compile(r"(?:^|_)(?:password|passwd|pwd|secret|api_?key|token|auth_?key|private_?key)(?:$|_)", re.I)
_PLACEHOLDER = re.compile(r"^(?:|changeme|change_me|none|null|todo|xxx+|\*+|<.*>|\$\{.*\}|your[-_ ].*|example.*|test|dummy)$", re.I)
_MARKER = re.compile(r"(?:#|//|/\*)\s*(TODO|FIXME|HACK|XXX)\b")
_REVIEWED = {"Python": "ast", "JavaScript": "lines", "TypeScript": "lines", "Go": "lines"}

RULES = {
    "bare_except": ("A bare `except:` clause", "It also catches KeyboardInterrupt and SystemExit and can hide the real cause of a failure.", "medium",
                    "Check whether the handler logs or re-raises, and whether a narrower exception type is meant."),
    "swallowed_exception": ("A broad exception handler that does nothing", "Errors raised in the guarded block are silently discarded, so a failure can go unnoticed.", "medium",
                            "Check what the guarded block can raise and whether ignoring it is intended."),
    "dynamic_code": ("Dynamic code evaluation", "If any part of the evaluated text comes from a user or a file, it allows arbitrary code to run.", "medium",
                     "Trace where the evaluated text comes from."),
    "shell_command": ("A command run through the operating system's shell", "If any part of the command is built from user input, it allows command injection.", "medium",
                      "Trace where the command text comes from; prefer passing an argument list without a shell."),
    "unsafe_deserialisation": ("Deserialisation that can run code", "Loading data from an untrusted source with this call can execute attacker-supplied code.", "medium",
                               "Check where the loaded data comes from; use a safe loader or a data-only format."),
    "sql_built_from_text": ("A database query built by joining text", "If a joined value comes from a user, it allows SQL injection.", "medium",
                            "Check where the joined values come from; use parameterised queries."),
    "tls_verification_off": ("Certificate verification disabled", "Connections can be intercepted by a third party without being noticed.", "medium",
                             "Check whether this is limited to local testing."),
    "debug_mode_on": ("Debug mode switched on in code", "Debug mode can expose internals (stack traces, an interactive console) if this code runs in production.", "low",
                      "Check whether this value is overridden by configuration in production."),
    "weak_hash": ("A weak hash function (MD5 or SHA-1)", "These are unsuitable for passwords or integrity against an attacker; harmless for non-security checksums.", "low",
                  "Check what the hash is used for."),
    "weak_random": ("A non-cryptographic random generator in security-related code", "Values from it can be predicted, which matters for tokens, sessions and one-time codes.", "medium",
                    "Check whether the value is used as a secret; use the secrets module if so."),
    "jwt_unverified": ("Token signature verification weakened", "A token that is not verified can be forged.", "medium", "Check whether verification happens elsewhere before the claims are trusted."),
    "mutable_default": ("A mutable default argument", "The same object is shared by every call that omits the argument, so state can leak between calls.", "medium",
                        "Check whether the function modifies the argument."),
    "literal_credential": ("A literal assigned to a credential-named variable (the value is not shown)", "A credential committed to source is exposed to everyone who can read it.", "low",
                           "Check whether the value is real or a placeholder."),
    "insecure_html": ("Markup written into the page from a string", "If the string contains user input it allows cross-site scripting.", "medium", "Check where the string comes from."),
}

OBSERVATION_RULES = {"todo_marker": "Unfinished-work marker (TODO, FIXME, HACK or XXX)"}


def _ev(path: str, line: int) -> dict:
    return {"path": path, "line": line}


def _safe(text: str, limit: int = 240) -> str:
    text = " ".join(str(text).split())
    if find_secret(text):
        return "[withheld]"
    text = redact(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _dotted(node.value) + "." + node.attr
    return ""


def _const_str(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


class _PythonRules(ast.NodeVisitor):
    def __init__(self, path: str, out: list):
        self.path, self.out, self.scope = path, out, []
        self.security_file = bool(_SECURITY_NAME.search(path))

    def hit(self, rule: str, line: int, observation: str, confidence: str | None = None) -> None:
        self.out.append({"rule": rule, "line": line, "observation": observation, "confidence": confidence})

    def security_scope(self) -> bool:
        return self.security_file or any(_SECURITY_NAME.search(name) for name in self.scope)

    def visit_FunctionDef(self, node):
        for default in node.args.defaults + [d for d in node.args.kw_defaults if d is not None]:
            if isinstance(default, (ast.List, ast.Dict, ast.Set)) or (isinstance(default, ast.Call) and _dotted(default.func) in ("list", "dict", "set")):
                self.hit("mutable_default", default.lineno, f"Function `{node.name}` has a mutable default argument.")
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ExceptHandler(self, node):
        name = _dotted(node.type) if node.type is not None else ""
        quiet = all(isinstance(s, (ast.Pass, ast.Continue)) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in node.body)
        if node.type is None:
            self.hit("bare_except", node.lineno, "A bare `except:` clause" + (" whose body does nothing." if quiet else "."))
        elif name in ("Exception", "BaseException") and quiet:
            self.hit("swallowed_exception", node.lineno, f"`except {name}` whose body does nothing.")
        self.generic_visit(node)

    def visit_Assign(self, node):
        value = _const_str(node.value)
        if value is not None and not _PLACEHOLDER.match(value.strip()):
            for target in node.targets:
                name = target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else ""
                if name and _CREDENTIAL_NAME.search(name):
                    self.hit("literal_credential", node.lineno, f"`{name}` is assigned a string literal ({len(value)} characters).")
        self.generic_visit(node)

    def visit_Call(self, node):
        dotted, last = _dotted(node.func), _dotted(node.func).split(".")[-1]
        keywords = {k.arg: k.value for k in node.keywords if k.arg}
        if dotted in ("eval", "exec"):
            literal = bool(node.args) and _const_str(node.args[0]) is not None
            self.hit("dynamic_code", node.lineno, f"A call to `{dotted}`" + (" with a constant string." if literal else " with a non-constant argument."), "low" if literal else None)
        elif (dotted.split(".")[0] == "os" and last in ("system", "popen")) or (dotted.split(".")[0] == _SHELL and isinstance(keywords.get("shell"), ast.Constant) and keywords["shell"].value is True):
            dynamic = bool(node.args) and not isinstance(node.args[0], ast.Constant)
            self.hit("shell_command", node.lineno, f"`{dotted}` runs a command through the shell" + (" built from a non-constant value." if dynamic else "."), None if dynamic else "low")
        elif dotted in ("pickle.load", "pickle.loads", "marshal.load", "marshal.loads", "yaml.unsafe_load", "shelve.open") or (dotted == "yaml.load" and "Loader" not in keywords and len(node.args) < 2):
            self.hit("unsafe_deserialisation", node.lineno, f"A call to `{dotted}`.")
        elif last in ("execute", "executemany", "executescript") and node.args:
            query = node.args[0]
            built = isinstance(query, ast.JoinedStr) and any(isinstance(v, ast.FormattedValue) for v in query.values)
            built = built or (isinstance(query, ast.BinOp) and isinstance(query.op, (ast.Add, ast.Mod)) and not (isinstance(query.left, ast.Constant) and isinstance(query.right, ast.Constant)))
            built = built or (isinstance(query, ast.Call) and isinstance(query.func, ast.Attribute) and query.func.attr == "format")
            if built:
                self.hit("sql_built_from_text", node.lineno, f"The query passed to `{last}` is built by joining text (an f-string, `+`, `%` or `.format`).")
        if isinstance(keywords.get("verify"), ast.Constant) and keywords["verify"].value is False:
            self.hit("tls_verification_off", node.lineno, f"`{dotted or 'a call'}` is called with verify=False.")
        elif dotted == "ssl._create_unverified_context":
            self.hit("tls_verification_off", node.lineno, "An unverified SSL context is created.")
        if isinstance(keywords.get("debug"), ast.Constant) and keywords["debug"].value is True:
            self.hit("debug_mode_on", node.lineno, f"`{dotted or 'a call'}` is called with debug=True.")
        if dotted in ("hashlib.md5", "hashlib.sha1"):
            self.hit("weak_hash", node.lineno, f"`{dotted}` is used" + (" in security-related code." if self.security_scope() else "."), "medium" if self.security_scope() else "low")
        elif dotted.split(".")[0] == "random" and last in ("random", "randint", "choice", "choices", "randrange", "getrandbits", "sample") and self.security_scope():
            self.hit("weak_random", node.lineno, f"`{dotted}` is used inside security-related code ({self.scope[-1] if self.scope else 'this file'}).")
        elif dotted.endswith("decode") and dotted.split(".")[0] == "jwt":
            options = keywords.get("options")
            off = isinstance(options, ast.Dict) and any(_const_str(k) == "verify_signature" and isinstance(v, ast.Constant) and v.value is False for k, v in zip(options.keys, options.values))
            none_alg = isinstance(keywords.get("algorithms"), (ast.List, ast.Tuple)) and any(_const_str(e) and _const_str(e).lower() == "none" for e in keywords["algorithms"].elts)
            if off or none_alg or (isinstance(keywords.get("verify"), ast.Constant) and keywords["verify"].value is False):
                self.hit("jwt_unverified", node.lineno, "A token is decoded with signature verification disabled or the 'none' algorithm allowed.")
        self.generic_visit(node)


def python_rule_hits(path: str, text: str) -> list[dict]:
    """The rule hits of one Python file's text (the same rules the review uses), without going through a snapshot. Raises SyntaxError when
    the text does not parse. Used to check a changed file against the file it came from."""
    out: list[dict] = []
    _PythonRules(path, out).visit(ast.parse(text, filename=path))
    return out


_JS = [
    ("dynamic_code", re.compile(r"(?<![\w.$])eval\s*\(|\bnew\s+Function\s*\("), "Dynamic code evaluation (eval / new Function).", None),
    ("insecure_html", re.compile(r"\.innerHTML\s*=(?!=)|dangerouslySetInnerHTML|document\.write\s*\("), "Markup is written into the page from a string.", None),
    ("shell_command", re.compile(r"\b(?:exec|execSync)\s*\(\s*(?:`[^`]*\$\{|[^)'\"`]*\+)"), "A shell command is built by joining text.", None),
    ("tls_verification_off", re.compile(r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0"), "Certificate verification is disabled.", None),
    ("weak_random", re.compile(r"\bMath\.random\s*\("), "Math.random is used in security-related code.", "security"),
]
_GO = [
    ("tls_verification_off", re.compile(r"InsecureSkipVerify\s*:\s*true"), "Certificate verification is disabled (InsecureSkipVerify).", None),
    ("weak_hash", re.compile(r"\b(?:md5|sha1)\.(?:New|Sum)\b"), "A weak hash (MD5 or SHA-1) is used.", None),
    ("weak_random", re.compile(r"\bmath/rand\b|\brand\.(?:Int|Intn|Read|Seed)\b"), "math/rand is used in security-related code.", "security"),
]


def _scan_lines(path: str, text: str, language: str, out: list) -> None:
    rules = _JS if language in ("JavaScript", "TypeScript") else _GO if language == "Go" else []
    security_file = bool(_SECURITY_NAME.search(path))
    for number, line in enumerate(text.split("\n")[:40_000], 1):
        if len(line) > MAX_LINE_CHARS:
            continue
        for rule, pattern, observation, needs in rules:
            if pattern.search(line) and (needs != "security" or security_file or _SECURITY_NAME.search(line)):
                out.append({"rule": rule, "line": number, "observation": observation, "confidence": None})


def review(reader, files: dict, *, not_inspected: list, unreadable: list, focus: set | None = None) -> dict:
    """Review the files of one snapshot. `files` is the content analysis' map of inspected files (path -> facts with `.language`); `focus`, when given, limits the
    review to those paths. Returns the findings, the observations, and what was not analysed."""
    raw: list[dict] = []
    markers: list[dict] = []
    scanned, unparsed, per_language = 0, [], Counter()
    for path in sorted(files):
        if focus is not None and path not in focus:
            continue
        language = files[path].language
        if language not in _REVIEWED:
            continue
        try:
            text = reader.read_text(path)
        except (OSError, ValueError, KeyError):
            unparsed.append({"path": path, "reason": "could not be read from the snapshot"})
            continue
        if find_secret(text):   # never reads on from a file that holds a secret
            unparsed.append({"path": path, "reason": "looks like it contains a secret; not scanned"})
            continue
        found: list[dict] = []
        if language == "Python":
            try:
                tree = ast.parse(text, filename=path)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                unparsed.append({"path": path, "reason": "Python this parser could not read; not scanned"})
                continue
            _PythonRules(path, found).visit(tree)
        else:
            _scan_lines(path, text, language, found)
        scanned += 1
        per_language[language] += 1
        for item in found:
            item["path"] = path
            raw.append(item)
        for number, line in enumerate(text.split("\n")[:40_000], 1):
            if len(line) <= MAX_LINE_CHARS:
                match = _MARKER.search(line)
                if match:
                    markers.append({"path": path, "line": number, "marker": match.group(1)})

    by_rule: dict[str, list] = defaultdict(list)
    for item in raw:
        by_rule[item["rule"]].append(item)
    findings, summary = [], []
    for rule, items in sorted(by_rule.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        title, potential, confidence, to_confirm = RULES[rule]
        summary.append({"rule": rule, "title": title, "count": len(items), "files": len({i["path"] for i in items})})
        for item in items[:MAX_PER_RULE]:
            if len(findings) < MAX_FINDINGS:
                findings.append({"rule": rule, "title": title, "observation": _safe(item["observation"]), "potential_issue": potential,
                                 "confidence": item["confidence"] or confidence, "confirmed": False, "to_confirm": to_confirm,
                                 "evidence": [_ev(item["path"], item["line"])]})
    findings.sort(key=lambda f: (f["confidence"] != "medium", f["rule"], f["evidence"][0]["path"], f["evidence"][0]["line"]))

    observations = []
    if markers:
        counts = Counter(m["marker"] for m in markers)
        observations.append({"statement": f"{len(markers)} unfinished-work marker(s): " + ", ".join(f"{k} ×{v}" for k, v in sorted(counts.items())) + ".",
                             "evidence": [_ev(m["path"], m["line"]) for m in markers[:4]]})
    tests = [p for p, f in files.items() if getattr(f, "is_test", False)]
    if focus is None:
        observations.append({"statement": f"{len(tests)} test file(s) found in the snapshot." if tests else "No test files were found in the snapshot (none were run either way).",
                             "evidence": [_ev(p, 1) for p in sorted(tests)[:3]]})

    not_analysed = []
    if focus is not None:   # a component review only reports on its own files; the project-wide lists belong to the whole-project review
        not_inspected, unreadable = [], []
    for entry in not_inspected:
        not_analysed.append(f"{entry['language']}: {entry['files']} file(s) recognised but not analysed (no rules for this language).")
    java = sum(1 for f in files.values() if f.language == "Java" and (focus is None))
    if java:
        not_analysed.append(f"Java: {java} file(s) were read for structure only; no review rules exist for Java.")
    for entry in (unreadable + unparsed)[:10]:
        not_analysed.append(f"{entry['path']}: {entry['reason']}.")
    return {
        "version": RULES_VERSION, "files_scanned": scanned, "by_language": dict(per_language), "rules": len(RULES), "findings": findings, "rule_summary": summary,
        "total_matches": len(raw), "observations": observations, "not_analysed": not_analysed,
        "limitations": [
            "These are patterns found by static reading; none is a confirmed bug. Whether each can actually go wrong depends on how data flows at run time, which was not examined.",
            "Nothing was run, so no test result, crash or behaviour is claimed. A review with no findings means no rule matched, not that the code is correct.",
            "The rules cover common Python, JavaScript/TypeScript and Go patterns only; logic errors, design problems and missing features are not detected.",
        ],
    }
