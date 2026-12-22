"""Content-level static inspection of an accepted snapshot (Mission 2.6, Checkpoint B remediation).

`inspection.summarise` reads names and manifests. This module reads the *contents* of the source and configuration files that the snapshot holds,
and reports what they show: modules and what each is responsible for, how the major components depend on each other, the HTTP routes,
the entry points, the configuration the code reads, the frameworks it really imports, and architectural patterns.

Rules this module keeps (each one is tested):
  * It reads only through a *reader* (`paths()`, `read_text()`, `size()`, `lines()`): the snapshot's reader, or the preview's in-memory one.
    It is never given a folder path, so it cannot read the original folder.
  * It never executes, imports, compiles or evaluates project code. Python is parsed with `ast.parse` (a parser: nothing runs); everything else
    is read with bounded regular expressions. Nothing is installed, no process is started, no network is used.
  * Every finding carries `basis` ("observed": read directly in a file; "inferred": a conclusion drawn from observations) and `evidence`
    (file and line). A pattern or feature with no evidence is not emitted at all.
  * Secrets do not leave this module. A file whose content looks like it holds a secret is not inspected; every string in the result passes
    through `redact`, and the finished result is swept again so that nothing secret-shaped can survive. Environment variables are reported by
    NAME only, never by value. Configuration files are reported by key name only.
  * It is bounded: files over the size limit, and anything beyond the time budget, are skipped and said so (`bounded`).
  * It says what it could not do: unsupported languages (recognised by extension, content not analysed), unreadable files, unresolved imports.
"""

import ast
import json
import re
import sys
import time
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from aether.inspection import FRAMEWORKS, find_secret, is_code, language_of, redact

ANALYSIS_VERSION = 1
DEFAULT_MAX_FILE_BYTES = 256 * 1024
TIME_BUDGET_SECONDS = 20.0
MAX_MODULES = 40
MAX_ROUTES = 200
MAX_EDGES = 40
MAX_FINDINGS = 40
MAX_ENV = 40
MAX_LINE_CHARS = 2000        # longer lines (minified bundles) are not scanned by the line-based readers
MAX_LINES = 40_000
STDLIB = getattr(sys, "stdlib_module_names", frozenset())
HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "websocket"}
ROUTE_DECORATORS = HTTP_METHODS | {"route", "api_route"}
APP_CLASSES = {"FastAPI": "FastAPI", "Flask": "Flask", "Quart": "Quart", "Sanic": "Sanic", "Starlette": "Starlette", "Celery": "Celery", "Typer": "Typer",
               "Bottle": "Bottle", "Dash": "Dash"}
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
LAYER_DIRS = {
    "Web/API layer": {"api", "routes", "routers", "views", "controllers", "endpoints", "handlers", "web", "rest"},
    "Business logic": {"services", "service", "core", "domain", "usecases", "logic", "managers"},
    "Data access": {"models", "schemas", "entities", "repositories", "repository", "db", "database", "dao", "crud", "orm", "store", "storage"},
    "Configuration": {"config", "settings", "conf"},
    "Utilities": {"utils", "util", "helpers", "common", "lib", "shared"},
    "Tests": {"tests", "test", "__tests__", "spec", "specs"},
    "User interface": {"ui", "components", "pages", "templates", "static", "frontend", "client"},
}
ROLE_BY_DIR = {name: label for label, names in LAYER_DIRS.items() for name in names}
IMPORT_FRAMEWORKS = {   # imported top-level module -> label (what the code itself imports, as opposed to what a manifest lists)
    "flask": "Flask", "django": "Django", "fastapi": "FastAPI", "starlette": "Starlette", "streamlit": "Streamlit", "tornado": "Tornado",
    "aiohttp": "aiohttp", "bottle": "Bottle", "sanic": "Sanic", "celery": "Celery", "sqlalchemy": "SQLAlchemy", "pydantic": "Pydantic",
    "pytest": "pytest", "numpy": "NumPy", "pandas": "pandas", "torch": "PyTorch", "tensorflow": "TensorFlow", "gradio": "Gradio",
    "click": "Click", "typer": "Typer", "requests": "Requests", "httpx": "HTTPX", "alembic": "Alembic", "pygame": "Pygame",
    "tkinter": "Tkinter (GUI)", "argparse": "argparse (command line)", "sqlite3": "SQLite (sqlite3)", "unittest": "unittest",
    "psycopg2": "PostgreSQL (psycopg2)", "pymongo": "MongoDB (pymongo)", "redis": "Redis",
}
_JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
_JS_RESOLVE = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", "/index.ts", "/index.tsx", "/index.js", "/index.jsx")
_NEXT_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH")


def _safe(text, limit: int = 200) -> str:
    """Text taken from a project file, made safe for a summary: a secret-shaped string is withheld, anything else is redacted and cut."""
    text = " ".join(str(text).split())
    if not text:
        return ""
    if find_secret(text):
        return "[withheld]"
    text = redact(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _ev(path: str, line: int | None = None) -> dict:
    return {"path": path, "line": line}


@dataclass
class FileFacts:
    path: str
    language: str
    lines: int = 0
    doc: str = ""
    doc_line: int | None = None
    classes: list = field(default_factory=list)       # {name, line, bases, kind}
    functions: list = field(default_factory=list)     # {name, line}
    imports: list = field(default_factory=list)       # {module, names, level, line}
    routes: list = field(default_factory=list)
    env: list = field(default_factory=list)           # {name, line, has_default}
    main_line: int | None = None
    apps: list = field(default_factory=list)          # {kind, var, line}
    cli: list = field(default_factory=list)           # {kind, line}
    annotations: list = field(default_factory=list)   # Java/Spring roles {name, line}
    is_test: bool = False
    external: dict = field(default_factory=dict)      # top-level module -> first line
    resolved: list = field(default_factory=list)      # {to, line}  (internal imports, filled in once every file is known)
    role: str = ""
    role_basis: str = ""
    role_line: int | None = None
    notes: list = field(default_factory=list)


@dataclass
class CodeAnalysis:
    public: dict                         # the serialisable result stored in the summary
    files: dict = field(default_factory=dict)   # path -> FileFacts (for answering questions about one component)


class _Budget:
    def __init__(self, seconds: float, clock=time.monotonic):
        self.clock, self.end = clock, clock() + seconds

    def exhausted(self) -> bool:
        return self.clock() > self.end


# ------------------------------------------------------------------ Python (ast: a parser, nothing is run)

def _first_text(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _name_of(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _name_of(node.value) + "." + node.attr
    return ""


def _unparse(node, limit: int = 60) -> str:
    try:
        return _safe(ast.unparse(node), limit)
    except Exception:   # an unparseable construct: no text rather than a failure
        return ""


def _first_sentence(text: str, limit: int = 200) -> str:
    text = " ".join(text.strip().split("\n\n")[0].split())
    cut = re.search(r"(?<=[.!?])\s", text)
    return _safe(text[:cut.start()] if cut else text, limit)


def _class_kind(bases: list[str], decorators: list[str]) -> str:
    joined = " ".join(bases)
    if any(d.endswith("dataclass") or "dataclass" in d for d in decorators):
        return "dataclass"
    if "BaseModel" in joined:
        return "Pydantic model"
    if re.search(r"\b(?:db\.Model|models\.Model|DeclarativeBase|declarative_base|Base)\b", joined) or joined.strip() == "Base":
        return "database model"
    if "TestCase" in joined:
        return "test case"
    if re.search(r"(?:Exception|Error)\b", joined):
        return "exception"
    if "Enum" in joined:
        return "enumeration"
    if re.search(r"\b(?:Protocol|ABC)\b", joined):
        return "interface"
    return "class"


def _analyse_python(path: str, text: str, facts: FileFacts) -> bool:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            tree = ast.parse(text, filename=path)   # a parser: the project's code is read, never compiled or run
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return False
    docstring = ast.get_docstring(tree)
    if docstring:
        facts.doc, facts.doc_line = _first_sentence(docstring), 1
    router_prefix: dict[str, str] = {}
    imported_modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                facts.imports.append({"module": alias.name, "names": [], "level": 0, "line": node.lineno})
                imported_modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            facts.imports.append({"module": node.module or "", "names": [a.name for a in node.names][:30], "level": node.level, "line": node.lineno})
            if node.level == 0 and node.module:
                imported_modules.add(node.module.split(".")[0])
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = [_unparse(b, 40) for b in node.bases][:4]
            decorators = [_name_of(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list]
            facts.classes.append({"name": node.name, "line": node.lineno, "bases": bases, "kind": _class_kind(bases, decorators),
                                  "methods": sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in node.body)})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            facts.functions.append({"name": node.name, "line": node.lineno})
        elif isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__" \
                and node.test.comparators and _first_text(node.test.comparators[0]) == "__main__":
            facts.main_line = node.lineno
    name = PurePosixPath(path).name
    facts.is_test = bool(re.match(r"(?:test_.+|.+_test)\.py$", name)) or any(c["kind"] == "test case" for c in facts.classes)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            callee = _name_of(node.value.func).split(".")[-1]
            target = node.targets[0].id if node.targets and isinstance(node.targets[0], ast.Name) else ""
            if callee in ("APIRouter", "Blueprint", "Router"):
                for keyword in node.value.keywords:
                    if keyword.arg in ("prefix", "url_prefix") and _first_text(keyword.value) is not None and target:
                        router_prefix[target] = _safe(_first_text(keyword.value), 80)
            elif callee in APP_CLASSES and target:
                facts.apps.append({"kind": APP_CLASSES[callee], "var": target, "line": node.lineno})
        if isinstance(node, ast.Call):
            dotted = _name_of(node.func)
            if dotted in ("os.getenv", "os.environ.get", "environ.get", "getenv") and node.args:
                variable = _first_text(node.args[0])
                if variable and ENV_NAME.match(variable):
                    facts.env.append({"name": variable, "line": node.lineno, "has_default": len(node.args) > 1 or bool(node.keywords)})
            elif dotted.endswith("ArgumentParser"):
                facts.cli.append({"kind": "argparse", "line": node.lineno})
            elif dotted in ("include_router", "register_blueprint") or dotted.endswith((".include_router", ".register_blueprint")):
                facts.notes.append({"kind": "mounts routers", "line": node.lineno})
        elif isinstance(node, ast.Subscript) and _name_of(node.value) in ("os.environ", "environ"):
            variable = _first_text(node.slice)
            if variable and ENV_NAME.match(variable):
                facts.env.append({"name": variable, "line": node.lineno, "has_default": False})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                dotted = _name_of(decorator.func if isinstance(decorator, ast.Call) else decorator)
                if dotted in ("click.command", "click.group", "typer.command") or (dotted.endswith((".command", ".group")) and {"click", "typer"} & imported_modules):
                    facts.cli.append({"kind": "click/typer", "line": decorator.lineno})
                if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr in ROUTE_DECORATORS:
                    route = _route_of(decorator, node, router_prefix, imported_modules, path)
                    if route:
                        facts.routes.append(route)
    if name == "urls.py" and "django" in imported_modules:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _name_of(node.func) in ("path", "re_path", "url") and node.args and _first_text(node.args[0]) is not None:
                view = _unparse(node.args[1], 50) if len(node.args) > 1 else ""
                facts.routes.append({"method": "ANY", "path": "/" + _safe(_first_text(node.args[0]), 120).lstrip("/"), "handler": view, "framework": "Django",
                                     "line": node.lineno, "path_file": path})
    return True


def _route_of(decorator: ast.Call, function, prefixes: dict, imported: set, path: str) -> dict | None:
    attr = decorator.func.attr
    route_path = _first_text(decorator.args[0]) if decorator.args else None
    if route_path is None:
        for keyword in decorator.keywords:
            if keyword.arg in ("path", "rule"):
                route_path = _first_text(keyword.value)
    if route_path is None:
        return None
    if attr in HTTP_METHODS:
        methods = [attr.upper()]
    else:
        methods = []
        for keyword in decorator.keywords:
            if keyword.arg == "methods" and isinstance(keyword.value, (ast.List, ast.Tuple, ast.Set)):
                methods = [m.upper() for m in (_first_text(e) for e in keyword.value.elts) if m]
        methods = methods or ["GET"]
    owner = _name_of(decorator.func.value)
    framework = "FastAPI" if "fastapi" in imported else "Flask" if "flask" in imported else "Starlette" if "starlette" in imported else \
        "Quart" if "quart" in imported else "Sanic" if "sanic" in imported else None
    prefix = prefixes.get(owner, "")
    full = (prefix.rstrip("/") + "/" + route_path.lstrip("/")) if prefix else route_path
    return {"method": ",".join(methods), "path": _safe(full, 160), "handler": function.name, "framework": framework, "line": decorator.lineno, "path_file": path,
            "prefix_known": bool(prefix)}


# ------------------------------------------------------------------ JavaScript / TypeScript (bounded line-based regexes)

_JS_IMPORT = re.compile(r"""^\s*(?:import|export)\b[^'"]{0,300}?\bfrom\s+['"]([^'"\n]{1,200})['"]|^\s*import\s+['"]([^'"\n]{1,200})['"]""")
_JS_REQUIRE = re.compile(r"""\brequire\(\s*['"]([^'"\n]{1,200})['"]\s*\)""")
_JS_ROUTE = re.compile(r"""\b(app|router|server|api|fastify|routes?)\s*\.\s*(get|post|put|delete|patch|all)\s*\(\s*['"`]([^'"`\n]{1,160})['"`]""")
_JS_ENV = re.compile(r"""\b(?:process\.env|import\.meta\.env)\.([A-Za-z_][A-Za-z0-9_]{0,63})""")
_JS_EXPORT = re.compile(r"""^\s*export\s+(?:default\s+)?(?:async\s+)?(function|class|const|let)\s+([A-Za-z_$][\w$]{0,63})""")
_JS_MAIN = re.compile(r"""\b(?:\.listen\s*\(|createRoot\s*\(|ReactDOM\.render\s*\(|app\.mount\s*\()""")


def _analyse_js(path: str, text: str, facts: FileFacts, next_app: bool) -> bool:
    lines = text.split("\n")
    if len(lines) > MAX_LINES:
        return False
    imported = set()
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_CHARS:
            continue
        match = _JS_IMPORT.match(line)
        specs = [match.group(1) or match.group(2)] if match else []
        specs += _JS_REQUIRE.findall(line)
        for spec in specs:
            facts.imports.append({"module": spec, "names": [], "level": 1 if spec.startswith(".") else 0, "line": number})
            imported.add(spec.split("/")[0] if not spec.startswith("@") else "/".join(spec.split("/")[:2]))
        for found in _JS_ENV.finditer(line):
            facts.env.append({"name": found.group(1), "line": number, "has_default": bool(re.search(r"\|\||\?\?", line))})
        export = _JS_EXPORT.match(line)
        if export:
            (facts.classes if export.group(1) == "class" else facts.functions).append(
                {"name": export.group(2), "line": number, "bases": [], "kind": "class", "methods": 0} if export.group(1) == "class" else {"name": export.group(2), "line": number})
        route = _JS_ROUTE.search(line)
        if route:
            framework = "Express" if "express" in imported else "Fastify" if "fastify" in imported else "Koa" if "koa" in imported else None
            method = "ANY" if route.group(2) in ("all",) else route.group(2).upper()
            facts.routes.append({"method": method, "path": _safe(route.group(3), 160), "handler": "", "framework": framework, "line": number, "path_file": path})
        if facts.main_line is None and _JS_MAIN.search(line):
            facts.main_line = number
    if next_app:
        parts = PurePosixPath(path).parts
        stem = PurePosixPath(path).stem
        if "pages" in parts and stem not in ("_app", "_document", "_error"):
            base = "/".join(parts[parts.index("pages") + 1:-1] + ((stem,) if stem != "index" else ()))
            facts.routes.append({"method": "GET" if "api" not in parts else "ANY", "path": "/" + _safe(base, 140).replace("[", ":").replace("]", ""),
                                 "handler": stem, "framework": "Next.js", "line": 1, "path_file": path})
        if "app" in parts and stem in ("page", "route"):
            base = "/".join(p for p in parts[parts.index("app") + 1:-1] if not p.startswith("("))
            methods = [m for m in _NEXT_METHODS if re.search(rf"export\s+(?:async\s+)?function\s+{m}\b", text)] if stem == "route" else ["GET"]
            facts.routes.append({"method": ",".join(methods) or "ANY", "path": "/" + _safe(base, 140).replace("[", ":").replace("]", ""), "handler": stem,
                                 "framework": "Next.js", "line": 1, "path_file": path})
    facts.is_test = bool(re.search(r"\.(?:test|spec)\.[jt]sx?$", path)) or "__tests__" in path
    facts.notes += [{"kind": "react", "line": next((i["line"] for i in facts.imports if i["module"] == "react"), None)}] if "react" in imported else []
    return True


# ------------------------------------------------------------------ Go and Java (bounded line-based regexes)

_GO_IMPORT_LINE = re.compile(r"""^\s*(?:[\w.]+\s+)?"([^"\n]{1,200})"\s*$""")
_GO_ROUTE = re.compile(r"""\.\s*(GET|POST|PUT|DELETE|PATCH|Get|Post|Put|Delete|Patch|HandleFunc|Handle)\s*\(\s*"([^"\n]{1,160})\"""")
_GO_FUNC = re.compile(r"^func\s+(?:\([^)]{0,80}\)\s*)?([A-Za-z_]\w{0,63})\s*\(")
_GO_TYPE = re.compile(r"^type\s+([A-Za-z_]\w{0,63})\s+(struct|interface)\b")
_GO_ENV = re.compile(r"""\bos\.(?:Getenv|LookupEnv)\(\s*"([A-Za-z_][A-Za-z0-9_]{0,63})"\s*\)""")


def _analyse_go(path: str, text: str, facts: FileFacts) -> bool:
    lines = text.split("\n")
    if len(lines) > MAX_LINES:
        return False
    in_block = False
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_CHARS:
            continue
        stripped = line.strip()
        if stripped.startswith("import ("):
            in_block = True
            continue
        if in_block:
            if stripped == ")":
                in_block = False
                continue
            match = _GO_IMPORT_LINE.match(line)
            if match:
                facts.imports.append({"module": match.group(1), "names": [], "level": 0, "line": number})
            continue
        single = re.match(r"""^import\s+(?:[\w.]+\s+)?"([^"\n]{1,200})\"""", line)
        if single:
            facts.imports.append({"module": single.group(1), "names": [], "level": 0, "line": number})
        function = _GO_FUNC.match(line)
        if function:
            facts.functions.append({"name": function.group(1), "line": number})
            if function.group(1) == "main" and facts.main_line is None:
                facts.main_line = number
        declared = _GO_TYPE.match(line)
        if declared:
            facts.classes.append({"name": declared.group(1), "line": number, "bases": [], "kind": declared.group(2), "methods": 0})
        for env in _GO_ENV.finditer(line):
            facts.env.append({"name": env.group(1), "line": number, "has_default": False})
        route = _GO_ROUTE.search(line)
        if route:
            method = route.group(1).upper()
            facts.routes.append({"method": "ANY" if method.startswith("HANDLE") else method, "path": _safe(route.group(2), 160), "handler": "", "framework": None,
                                 "line": number, "path_file": path})
    modules = {i["module"] for i in facts.imports}
    framework = next((label for key, label in FRAMEWORKS.items() if "/" in key and any(m.startswith(key) for m in modules)), "net/http" if "net/http" in modules else None)
    for route in facts.routes:
        route["framework"] = framework
    facts.is_test = path.endswith("_test.go")
    if facts.main_line is not None and not re.search(r"^package\s+main\b", text, re.MULTILINE):
        facts.main_line = None
    return True


_JAVA_ANN = re.compile(r"^\s*@(RestController|Controller|Service|Repository|Entity|Component|Configuration|SpringBootApplication)\b")
_JAVA_MAP = re.compile(r"""^\s*@(Get|Post|Put|Delete|Patch|Request)Mapping\b(?:\s*\(\s*(?:(?:value|path)\s*=\s*)?\{?\s*"([^"\n]{0,160})")?""")
_JAVA_CLASS = re.compile(r"^\s*(?:public\s+|abstract\s+|final\s+)*(class|interface|enum|record)\s+([A-Za-z_]\w{0,63})")
_JAVA_PACKAGE = re.compile(r"^\s*package\s+([\w.]{1,200})\s*;")
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]{1,200})\s*;")


def _analyse_java(path: str, text: str, facts: FileFacts) -> bool:
    lines = text.split("\n")
    if len(lines) > MAX_LINES:
        return False
    base_path = ""
    seen_class = False
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_CHARS:
            continue
        package = _JAVA_PACKAGE.match(line)
        if package:
            facts.notes.append({"kind": "package", "name": package.group(1), "line": number})
        imported = _JAVA_IMPORT.match(line)
        if imported:
            facts.imports.append({"module": imported.group(1), "names": [], "level": 0, "line": number})
        annotation = _JAVA_ANN.match(line)
        if annotation:
            facts.annotations.append({"name": annotation.group(1), "line": number})
        mapping = _JAVA_MAP.match(line)
        if mapping:
            if not seen_class and mapping.group(1) == "Request":
                base_path = mapping.group(2) or ""
            elif mapping.group(2) is not None and (seen_class or mapping.group(1) != "Request"):
                verb = "ANY" if mapping.group(1) == "Request" else mapping.group(1).upper()
                facts.routes.append({"method": verb, "path": _safe((base_path.rstrip("/") + "/" + mapping.group(2).lstrip("/")) if base_path else mapping.group(2), 160),
                                     "handler": "", "framework": "Spring", "line": number, "path_file": path})
        declared = _JAVA_CLASS.match(line)
        if declared:
            seen_class = True
            facts.classes.append({"name": declared.group(2), "line": number, "bases": [], "kind": declared.group(1), "methods": 0})
        if "public static void main" in line and facts.main_line is None:
            facts.main_line = number
        for env in re.finditer(r"""System\.getenv\(\s*"([A-Za-z_][A-Za-z0-9_]{0,63})"\s*\)""", line):
            facts.env.append({"name": env.group(1), "line": number, "has_default": False})
    facts.is_test = bool(re.search(r"Tests?\.java$", path)) or "/test/" in path
    return True


# ------------------------------------------------------------------ configuration (key NAMES only: no value is ever kept)

def _config_facts(path: str, text: str) -> list[dict]:
    name = PurePosixPath(path).name.lower()
    found = []
    if re.fullmatch(r"\.env\.(?:example|sample|template|dist)", name):
        for number, line in enumerate(text.split("\n")[:500], 1):
            match = re.match(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]{0,63})\s*=", line)
            if match:
                found.append({"kind": "environment variable (documented)", "name": match.group(1), "line": number})
    elif name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        inside = False
        for number, line in enumerate(text.split("\n")[:1000], 1):
            if re.match(r"^services\s*:", line):
                inside = True
            elif inside and re.match(r"^\S", line):
                inside = False
            elif inside:
                match = re.match(r"^  ([A-Za-z0-9_.-]{1,64})\s*:\s*$", line)
                if match:
                    found.append({"kind": "container service", "name": match.group(1), "line": number})
    elif name == "dockerfile" or name.startswith("dockerfile."):
        for number, line in enumerate(text.split("\n")[:500], 1):
            match = re.match(r"^\s*(FROM|EXPOSE|CMD|ENTRYPOINT)\s+(.{1,120})$", line, re.IGNORECASE)
            if match:
                found.append({"kind": f"Dockerfile {match.group(1).upper()}", "name": _safe(match.group(2), 100), "line": number})
    return found


# ------------------------------------------------------------------ assembly

def _py_module_names(paths: list[str]) -> dict[str, str]:
    """dotted module name -> file, for every Python file in the snapshot: from the repository root, and from the file's import root (the nearest
    ancestor folder that is not a package), so both `pkg.mod` and `src/pkg/mod.py` layouts resolve."""
    py = sorted(p for p in paths if p.endswith(".py"))
    package_dirs = {PurePosixPath(p).parent.as_posix() for p in py if PurePosixPath(p).name == "__init__.py"}
    mapping: dict[str, str] = {}
    for path in py:
        pure = PurePosixPath(path)
        parts = list(pure.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        mapping.setdefault(".".join(parts), path)
        directories = list(pure.parent.parts)
        index = len(directories)
        while index > 0 and "/".join(directories[:index]) in package_dirs:
            index -= 1
        if parts[index:]:
            mapping.setdefault(".".join(parts[index:]), path)
    return mapping


def _resolve_python(path: str, imp: dict, mapping: dict[str, str]) -> str | None:
    module, names, level = imp["module"], imp["names"], imp["level"]
    if level:
        here = list(PurePosixPath(path).parent.parts)
        if level - 1 > len(here):
            return None
        base = "/".join(here[:len(here) - (level - 1)] + (module.split(".") if module else []))
        candidates = []
        for name in names:
            candidates += [f"{base}/{name}.py", f"{base}/{name}/__init__.py"]
        candidates += [f"{base}.py", f"{base}/__init__.py"]
        known = set(mapping.values())
        for candidate in candidates:
            candidate = candidate.lstrip("/")
            if candidate in known and candidate != path:
                return candidate
        return None
    for name in names:
        hit = mapping.get(f"{module}.{name}")
        if hit and hit != path:
            return hit
    parts = module.split(".")
    for end in range(len(parts), 0, -1):
        hit = mapping.get(".".join(parts[:end]))
        if hit:
            return hit if hit != path else None
    return None


def _resolve_js(path: str, spec: str, paths: set[str]) -> str | None:
    if not spec.startswith("."):
        return None
    joined = PurePosixPath(path).parent
    for part in spec.split("/"):
        if part == "..":
            joined = joined.parent
        elif part not in (".", ""):
            joined = joined / part
    base = joined.as_posix()
    for suffix in _JS_RESOLVE:
        if base + suffix in paths and base + suffix != path:
            return base + suffix
    return None


def _group_of(path: str) -> str:
    """The component a file belongs to: its folder, one level deeper when it sits in a sub-folder (app/api, app/services), so layers inside one
    package are visible."""
    parts = PurePosixPath(path).parts
    if len(parts) == 1:
        return "(top level)"
    return "/".join(parts[:2]) if len(parts) > 2 else parts[0]


def _role_of(facts: FileFacts) -> tuple[str, str, int | None]:
    """(role, basis, evidence line). Observed when the file's own constructs show it; inferred when only its name or folder does."""
    if facts.is_test:
        return "Tests", "observed", 1
    if facts.routes:
        return f"Defines HTTP routes ({len(facts.routes)})", "observed", facts.routes[0]["line"]
    if facts.apps:
        app = facts.apps[0]
        return f"Creates the {app['kind']} application object", "observed", app["line"]
    if facts.annotations:
        spring = {"RestController": "REST controller", "Controller": "web controller", "Service": "service", "Repository": "repository", "Entity": "data entity",
                  "Configuration": "configuration", "SpringBootApplication": "Spring Boot application entry", "Component": "component"}
        first = facts.annotations[0]
        return f"Spring {spring.get(first['name'], first['name'])}", "observed", first["line"]
    if facts.main_line is not None:
        return "Runnable program / script", "observed", facts.main_line
    kinds = Counter(c["kind"] for c in facts.classes)
    model_kinds = kinds["Pydantic model"] + kinds["database model"] + kinds["dataclass"] + kinds["struct"] + kinds["entity"]
    if model_kinds and model_kinds * 2 >= len(facts.classes):
        first = next(c for c in facts.classes if c["kind"] in ("Pydantic model", "database model", "dataclass", "struct"))
        return "Defines data models", "observed", first["line"]
    if facts.cli:
        return "Command-line interface", "observed", facts.cli[0]["line"]
    parts = [p.lower() for p in PurePosixPath(facts.path).parts]
    for part in reversed(parts[:-1]):
        if part in ROLE_BY_DIR:
            return f"{ROLE_BY_DIR[part]} (by folder name)", "inferred", None
    stem = PurePosixPath(facts.path).stem.lower()
    if stem in ROLE_BY_DIR:
        return f"{ROLE_BY_DIR[stem]} (by file name)", "inferred", None
    if facts.classes or facts.functions:
        return "Library code (definitions only)", "inferred", (facts.classes + facts.functions)[0]["line"]
    return "", "", None


def analyse_code(reader, *, max_file_bytes: int = DEFAULT_MAX_FILE_BYTES, time_budget: float = TIME_BUDGET_SECONDS, clock=time.monotonic) -> CodeAnalysis:
    """Inspect the contents of the files `reader` holds. `reader` is the snapshot's (or the preview's in-memory) reader and the only way files
    are read: this function has no way to name, open or list the original folder."""
    budget = _Budget(time_budget, clock)
    paths = sorted(reader.paths())
    path_set = set(paths)
    facts_by_path: dict[str, FileFacts] = {}
    unreadable: list[dict] = []
    skipped_budget = 0
    skipped_size = 0
    unsupported_lang: Counter = Counter()
    unsupported_examples: dict[str, list] = defaultdict(list)
    config: list[dict] = []
    next_app = False
    go_module = ""
    for path in paths:
        name = PurePosixPath(path).name.lower()
        if name == "package.json":
            try:
                package = json.loads(reader.read_text(path))
                deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})} if isinstance(package, dict) else {}
                next_app = next_app or "next" in deps
            except (ValueError, OSError, AttributeError, TypeError):
                pass
        if name == "go.mod":
            try:
                match = re.search(r"^module\s+(\S+)", reader.read_text(path), re.MULTILINE)
                go_module = match.group(1) if match else go_module
            except OSError:
                pass

    for path in paths:
        language = language_of(path)
        analysable = language in ("Python", "JavaScript", "TypeScript", "Go", "Java")
        config_candidate = bool(re.fullmatch(r"\.env\.(?:example|sample|template|dist)|docker-compose\.ya?ml|compose\.ya?ml|dockerfile(?:\..+)?", PurePosixPath(path).name.lower()))
        if not analysable and not config_candidate:
            if language and is_code(path):
                unsupported_lang[language] += 1
                if len(unsupported_examples[language]) < 3:
                    unsupported_examples[language].append(path)
            continue
        if budget.exhausted():
            skipped_budget += 1
            continue
        try:
            if reader.size(path) > max_file_bytes:
                skipped_size += 1
                unreadable.append({"path": path, "reason": "over the analysis size limit; not inspected"})
                continue
            text = reader.read_text(path)
        except (OSError, ValueError, KeyError) as error:
            unreadable.append({"path": path, "reason": "could not be read from the snapshot" if not error.__class__.__name__.endswith("Tampered") else
                               "no longer matches its recorded hash; not inspected"})
            continue
        if find_secret(text):   # ingestion excludes these; a snapshot that holds one anyway is not inspected and nothing from it is repeated
            unreadable.append({"path": path, "reason": "looks like it contains a secret; not inspected"})
            continue
        if config_candidate:
            for fact in _config_facts(path, text):
                config.append({**fact, "path": path})
            continue
        facts = FileFacts(path=path, language=language, lines=reader.lines(path))
        ok = True
        if language == "Python":
            ok = _analyse_python(path, text, facts)
        elif language in ("JavaScript", "TypeScript"):
            ok = _analyse_js(path, text, facts, next_app)
        elif language == "Go":
            ok = _analyse_go(path, text, facts)
        elif language == "Java":
            ok = _analyse_java(path, text, facts)
        if not ok:
            unreadable.append({"path": path, "reason": {"Python": "Python this parser could not read (a syntax error, Python 2 code or a newer syntax)"}.get(
                language, "too large or too long-lined to scan safely")})
            continue
        facts_by_path[path] = facts

    # ---- resolve imports inside the snapshot
    mapping = _py_module_names(paths)
    java_map = {}
    for path, facts in facts_by_path.items():
        if facts.language == "Java":
            package = next((n["name"] for n in facts.notes if n.get("kind") == "package"), "")
            if package:
                java_map[f"{package}.{PurePosixPath(path).stem}"] = path
    go_dirs: dict[str, str] = {}
    for path, facts in facts_by_path.items():
        if facts.language == "Go":
            go_dirs.setdefault(str(PurePosixPath(path).parent), path)
    unresolved_aliases = 0
    for path, facts in facts_by_path.items():
        for imp in facts.imports:
            target = None
            if facts.language == "Python":
                target = _resolve_python(path, imp, mapping)
                top = imp["module"].split(".")[0]
                if target is None and imp["level"] == 0 and top and top not in STDLIB and top not in facts.external:
                    facts.external[top] = imp["line"]
            elif facts.language in ("JavaScript", "TypeScript"):
                target = _resolve_js(path, imp["module"], path_set)
                if target is None and not imp["module"].startswith("."):
                    top = imp["module"].split("/")[0] if not imp["module"].startswith("@") else "/".join(imp["module"].split("/")[:2])
                    facts.external.setdefault(top, imp["line"])
                    if imp["module"].startswith(("@/", "~/")):
                        unresolved_aliases += 1
            elif facts.language == "Go":
                if go_module and imp["module"].startswith(go_module + "/"):
                    target = go_dirs.get(imp["module"][len(go_module) + 1:])
                elif "." in imp["module"].split("/")[0]:
                    facts.external.setdefault(imp["module"], imp["line"])
            elif facts.language == "Java":
                target = java_map.get(imp["module"])
                if target is None and not imp["module"].startswith(("java.", "javax.")):
                    facts.external.setdefault(".".join(imp["module"].split(".")[:3]), imp["line"])
            if target and target != path:
                facts.resolved.append({"to": target, "line": imp["line"]})
    for facts in facts_by_path.values():
        facts.role, facts.role_basis, facts.role_line = _role_of(facts)

    # ---- who imports whom
    imported_by: dict[str, list[dict]] = defaultdict(list)
    for path, facts in facts_by_path.items():
        seen_targets = set()
        for edge in facts.resolved:
            if edge["to"] not in seen_targets:
                seen_targets.add(edge["to"])
                imported_by[edge["to"]].append({"from": path, "line": edge["line"]})

    public = _assemble(facts_by_path, imported_by, unreadable, unsupported_lang, unsupported_examples, config, skipped_budget, skipped_size, unresolved_aliases,
                       len([p for p in paths if language_of(p) in ("Python", "JavaScript", "TypeScript", "Go", "Java")]), go_module)
    return CodeAnalysis(public=_sweep(public), files=facts_by_path)


def _evidence(items: list, limit: int = 3) -> list[dict]:
    seen, out = set(), []
    for item in items:
        key = (item["path"], item["line"])
        if key not in seen and item.get("path"):
            seen.add(key)
            out.append({"path": item["path"], "line": item["line"]})
        if len(out) >= limit:
            break
    return out


def _assemble(files, imported_by, unreadable, unsupported_lang, unsupported_examples, config, skipped_budget, skipped_size, unresolved_aliases, candidate_count, go_module) -> dict:
    findings: list[dict] = []

    def add(statement: str, basis: str, evidence: list, category: str, confidence: str | None = None) -> None:
        evidence = [e for e in evidence if e.get("path")]
        if not evidence or len(findings) >= MAX_FINDINGS:   # no evidence, no claim
            return
        findings.append({"statement": _safe(statement, 300), "basis": basis, "category": category, "confidence": confidence if basis == "inferred" else None,
                         "evidence": _evidence(evidence)})

    languages_inspected = Counter(f.language for f in files.values())

    # ---- frameworks and libraries the code itself imports (observed), compared with what the manifests claim
    imported_frameworks: dict[str, list] = defaultdict(list)
    for path, facts in sorted(files.items()):
        seen_here = set()
        for imp in facts.imports:
            top = imp["module"].split(".")[0] if facts.language == "Python" else (imp["module"].split("/")[0] if not imp["module"].startswith("@") else "/".join(imp["module"].split("/")[:2]))
            label = IMPORT_FRAMEWORKS.get(top) if facts.language == "Python" else FRAMEWORKS.get(top.lower())
            if facts.language == "Java" and imp["module"].startswith("org.springframework"):
                label = "Spring"
            if label and label not in seen_here and not (facts.language == "Python" and imp["level"]):
                seen_here.add(label)
                imported_frameworks[label].append({"path": path, "line": imp["line"]})
    frameworks = [{"name": name, "basis": "observed", "files": len({e["path"] for e in ev}), "evidence": _evidence(ev)} for name, ev in sorted(imported_frameworks.items(), key=lambda kv: (-len(kv[1]), kv[0]))][:15]
    for item in frameworks[:8]:
        add(f"The code imports {item['name']} ({item['files']} file{'s' if item['files'] != 1 else ''}).", "observed", item["evidence"], "framework")

    # ---- routes
    routes = []
    mounts = []
    for path, facts in sorted(files.items()):
        for route in facts.routes:
            if len(routes) < MAX_ROUTES:
                routes.append({"method": route["method"], "path": route["path"], "handler": route["handler"], "framework": route["framework"],
                               "evidence": _evidence([{"path": path, "line": route["line"]}], 1), "basis": "observed"})
        mounts += [{"path": path, "line": n["line"]} for n in facts.notes if n.get("kind") == "mounts routers"]
    route_total = sum(len(f.routes) for f in files.values())
    if routes:
        route_frameworks = sorted({r["framework"] for r in routes if r["framework"]})
        sample = ", ".join(f"{r['method']} {r['path']}" for r in routes[:3])
        add(f"Defines {route_total} HTTP route{'s' if route_total != 1 else ''}" + (f" ({', '.join(route_frameworks)})" if route_frameworks else "") + f", for example {sample}.",
            "observed", [r["evidence"][0] for r in routes[:3]], "api")

    # ---- entry points (observed constructs)
    entry_points = []
    for path, facts in sorted(files.items()):
        if facts.is_test:
            continue
        if facts.main_line is not None:
            entry_points.append({"path": path, "kind": "runnable program" if facts.language != "Python" else "Python main guard", "evidence": _evidence([{"path": path, "line": facts.main_line}], 1), "basis": "observed"})
        for app in facts.apps:
            entry_points.append({"path": path, "kind": f"{app['kind']} application object `{app['var']}`", "evidence": _evidence([{"path": path, "line": app["line"]}], 1), "basis": "observed"})
    for item in entry_points[:6]:
        add(f"{item['path']}: {item['kind']}.", "observed", item["evidence"], "entry_point")

    # ---- configuration read by the code (names only)
    env_map: dict[str, dict] = {}
    for path, facts in sorted(files.items()):
        for env in facts.env:
            entry = env_map.setdefault(env["name"], {"name": env["name"], "has_default": True, "evidence": []})
            entry["has_default"] = entry["has_default"] and env["has_default"]
            entry["evidence"].append({"path": path, "line": env["line"]})
    env_vars = [{"name": e["name"], "has_default": e["has_default"], "evidence": _evidence(e["evidence"], 3), "basis": "observed"}
                for e in sorted(env_map.values(), key=lambda e: (-len(e["evidence"]), e["name"]))][:MAX_ENV]
    if env_vars:
        add("Reads configuration from environment variables: " + ", ".join(e["name"] for e in env_vars[:8]) + (" …" if len(env_vars) > 8 else "") + " (names only; values are never read or shown).",
            "observed", [e["evidence"][0] for e in env_vars[:3]], "configuration")
    config_files = [{"path": c["path"], "kind": c["kind"], "name": c["name"], "line": c["line"]} for c in config][:60]
    documented = [c for c in config if c["kind"].startswith("environment variable")]
    if documented:
        add(f"{len(documented)} environment variable names are documented in {documented[0]['path']}.", "observed", [{"path": documented[0]["path"], "line": documented[0]["line"]}], "configuration")
    services = [c for c in config if c["kind"] == "container service"]
    if services:
        add("Container services defined: " + ", ".join(c["name"] for c in services[:6]) + ".", "observed", [{"path": services[0]["path"], "line": services[0]["line"]}], "configuration")

    # ---- components (folder level) and relationships
    groups: dict[str, list[str]] = defaultdict(list)
    for path in files:
        groups[_group_of(path)].append(path)
    edge_counts: Counter = Counter()
    edge_example: dict = {}
    for path, facts in sorted(files.items()):
        for edge in facts.resolved:
            a, b = _group_of(path), _group_of(edge["to"])
            if a != b:
                edge_counts[(a, b)] += 1
                edge_example.setdefault((a, b), {"path": path, "line": edge["line"], "to": edge["to"]})
    relationships = [{"from": a, "to": b, "imports": n, "basis": "observed", "evidence": _evidence([edge_example[(a, b)]], 1), "example_target": edge_example[(a, b)]["to"]}
                     for (a, b), n in edge_counts.most_common(MAX_EDGES)]
    components = []
    for group, members in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:20]:
        roles = Counter(files[p].role for p in members if files[p].role)
        init_doc = next((files[p] for p in members if PurePosixPath(p).name == "__init__.py" and files[p].doc), None)
        top_role = roles.most_common(1)[0][0] if roles else ""
        top_basis = files[next(p for p in members if files[p].role == top_role)].role_basis if top_role else ""
        depends = sorted({b for (a, b) in edge_counts if a == group})[:6]
        used_by = sorted({a for (a, b) in edge_counts if b == group})[:6]
        components.append({"name": group, "files": len(members), "lines": sum(files[p].lines for p in members),
                           "responsibility": init_doc.doc if init_doc else top_role,
                           "responsibility_basis": "observed" if init_doc else top_basis,
                           "depends_on": depends, "used_by": used_by,
                           "evidence": _evidence([{"path": init_doc.path, "line": init_doc.doc_line}] if init_doc else [{"path": p, "line": files[p].role_line} for p in members if files[p].role], 2)})
    for relation in relationships[:4]:
        add(f"{relation['from']} imports from {relation['to']} ({relation['imports']} import{'s' if relation['imports'] != 1 else ''}).", "observed", relation["evidence"], "relationship")

    # ---- modules (the most important files)
    def importance(path: str) -> tuple:
        f = files[path]
        return (-(2 * len(imported_by.get(path, [])) + len(f.routes) * 2 + (4 if f.main_line is not None or f.apps else 0) + min(f.lines // 100, 5)), path)
    modules = []
    for path in sorted((p for p in files if not files[p].is_test), key=importance)[:MAX_MODULES]:
        f = files[path]
        modules.append({
            "path": path, "language": f.language, "lines": f.lines, "role": f.role or "No clear role from the code (not guessed)", "role_basis": f.role_basis or "inferred",
            "summary": f.doc, "summary_basis": "observed" if f.doc else "", "classes": [{"name": c["name"], "line": c["line"], "kind": c["kind"]} for c in f.classes[:8]],
            "functions": [{"name": fn["name"], "line": fn["line"]} for fn in f.functions[:8]],
            "imports": sorted({e["to"] for e in f.resolved})[:8], "imported_by": sorted({e["from"] for e in imported_by.get(path, [])})[:8],
            "evidence": _evidence(([{"path": path, "line": f.doc_line}] if f.doc else []) + ([{"path": path, "line": f.role_line}] if f.role_line else []) or [{"path": path, "line": None}], 2),
        })
    hubs = [m for m in modules if len(m["imported_by"]) >= 2][:3]
    for hub in hubs:
        add(f"{hub['path']} is imported by {len(hub['imported_by'])} other files (a shared module).", "observed",
            [{"path": src, "line": next((e["line"] for e in files[src].resolved if e["to"] == hub["path"]), None)} for src in hub["imported_by"][:3]], "relationship")

    # ---- data models, tests, CLI
    models = [(p, c) for p, f in sorted(files.items()) for c in f.classes if c["kind"] in ("Pydantic model", "database model", "dataclass", "struct", "entity")]
    if models:
        add(f"Defines {len(models)} data model class{'es' if len(models) != 1 else ''}, for example " + ", ".join(c["name"] for _, c in models[:4]) + ".", "observed",
            [{"path": p, "line": c["line"]} for p, c in models[:3]], "data")
    tests = [(p, f) for p, f in sorted(files.items()) if f.is_test]
    cli = [(p, c) for p, f in sorted(files.items()) for c in f.cli]
    if cli:
        add(f"Provides a command-line interface ({', '.join(sorted({c['kind'] for _, c in cli}))}).", "observed", [{"path": p, "line": c["line"]} for p, c in cli[:3]], "entry_point")

    # ---- architectural patterns: observed constructs where possible, otherwise inferred with the evidence that supports them
    patterns: list[dict] = []

    def pattern(name: str, basis: str, confidence: str, reasoning: str, evidence: list) -> None:
        evidence = _evidence(evidence, 4)
        if evidence:   # a pattern with no supporting file is never claimed
            patterns.append({"name": name, "basis": basis, "confidence": confidence if basis == "inferred" else None, "reasoning": _safe(reasoning, 300), "evidence": evidence})

    if routes:
        names = sorted({r["framework"] for r in routes if r["framework"]})
        pattern("HTTP API service", "observed", "high", f"{route_total} route declaration(s) were read" + (f" using {', '.join(names)}." if names else "."), [r["evidence"][0] for r in routes[:4]])
    if cli:
        pattern("Command-line application", "observed", "high", "argument-parser or command declarations were read.", [{"path": p, "line": c["line"]} for p, c in cli[:3]])
    if tests:
        pattern("Automated test suite", "observed", "high", f"{len(tests)} test file(s) with test constructs.", [{"path": p, "line": 1} for p, _ in tests[:3]])
    react = [(p, n["line"]) for p, f in sorted(files.items()) for n in f.notes if n.get("kind") == "react"]
    if len(react) >= 2:
        pattern("Component-based UI (React)", "inferred", "medium", f"{len(react)} files import React.", [{"path": p, "line": ln} for p, ln in react[:4]])
    if any(r["framework"] == "Next.js" for r in routes):
        pattern("File-system routing (Next.js)", "observed", "high", "pages/app folders define routes.", [r["evidence"][0] for r in routes if r["framework"] == "Next.js"][:3])
    db_imports = [e for label in ("SQLAlchemy", "SQLite (sqlite3)", "PostgreSQL (psycopg2)", "MongoDB (pymongo)", "Redis") for e in imported_frameworks.get(label, [])]
    if db_imports:
        pattern("Database access", "observed", "high", "database libraries are imported.", db_imports[:3])
    if imported_frameworks.get("Celery"):
        pattern("Background task queue (Celery)", "observed", "high", "Celery is imported.", imported_frameworks["Celery"][:3])
    web_modules = {p for p, f in files.items() if f.routes or (f.annotations and any(a["name"] in ("RestController", "Controller") for a in f.annotations))}
    layer_edges = []
    layer_targets = set()
    for path in sorted(web_modules):
        for edge in files[path].resolved:
            target_dirs = {p.lower() for p in PurePosixPath(edge["to"]).parts[:-1]} | {PurePosixPath(edge["to"]).stem.lower()}
            hit = target_dirs & (LAYER_DIRS["Business logic"] | LAYER_DIRS["Data access"])
            if hit:
                layer_edges.append({"path": path, "line": edge["line"]})
                layer_targets |= {ROLE_BY_DIR[h] for h in hit}
    if layer_edges:
        pattern("Layered separation (web layer calls business/data layers)", "inferred", "medium" if len(layer_targets) >= 2 else "low",
                "route-defining modules import modules in folders named like " + " / ".join(sorted(layer_targets)).lower() + ".", layer_edges[:4])
    spring = [(p, a) for p, f in sorted(files.items()) for a in f.annotations]
    spring_kinds = {a["name"] for _, a in spring}
    if {"RestController", "Controller"} & spring_kinds and {"Service", "Repository"} & spring_kinds:
        pattern("Controller / service / repository layering (Spring)", "observed", "high", "Spring stereotype annotations for web, service and data classes were read.",
                [{"path": p, "line": a["line"]} for p, a in spring if a["name"] in ("RestController", "Controller", "Service", "Repository")][:4])
    django_files = {PurePosixPath(p).name for p in files if imported_frameworks.get("Django")}
    if imported_frameworks.get("Django") and {"models.py", "views.py"} <= django_files:
        pattern("Django app structure (models, views, urls)", "inferred", "medium", "Django is imported and apps contain models.py and views.py.",
                [{"path": p, "line": 1} for p in sorted(files) if PurePosixPath(p).name in ("models.py", "views.py", "urls.py")][:4])
    for item in patterns:
        add(f"Pattern: {item['name']}. {item['reasoning']}", item["basis"], item["evidence"], "pattern", item["confidence"])

    # ---- what the code says the project does
    functionality = []
    if routes:
        segments = []
        for r in routes:
            for seg in r["path"].strip("/").split("/"):
                if seg and not seg.startswith((":", "{", "<")) and seg.lower() not in ("api", "v1", "v2", "v3", "health", "healthz", "static") and re.fullmatch(r"[A-Za-z][\w-]{1,30}", seg):
                    segments.append(seg.lower())
        resources = [name for name, _ in Counter(segments).most_common(6)]
        functionality.append({"statement": f"Serves {route_total} HTTP route{'s' if route_total != 1 else ''}" + (f" about: {', '.join(resources)}." if resources else "."),
                              "basis": "observed", "evidence": _evidence([r["evidence"][0] for r in routes], 3)})
    if cli:
        functionality.append({"statement": "Runs as a command-line program.", "basis": "observed", "evidence": _evidence([{"path": p, "line": c["line"]} for p, c in cli], 2)})
    if imported_frameworks.get("Streamlit"):
        functionality.append({"statement": "Presents a Streamlit interface.", "basis": "observed", "evidence": _evidence(imported_frameworks["Streamlit"], 2)})
    docs = [(p, f) for p, f in sorted(files.items()) if f.doc and not f.is_test and PurePosixPath(p).name != "__init__.py"][:3]
    for p, f in docs:
        functionality.append({"statement": f"{p}: {f.doc}", "basis": "observed", "evidence": [{"path": p, "line": f.doc_line}]})
    inferred_purpose = None
    if routes:
        kind = (", ".join(sorted({r["framework"] for r in routes if r["framework"]})) or "an HTTP framework")
        inferred_purpose = {"text": f"Appears to be a web service built with {kind} that exposes {route_total} route{'s' if route_total != 1 else ''}"
                            + (f" (resources: {', '.join(resources)})" if resources else "") + ".", "source": "code analysis", "confidence": "low", "basis": "inferred",
                            "evidence": _evidence([r["evidence"][0] for r in routes], 3)}
    elif cli:
        inferred_purpose = {"text": "Appears to be a command-line program.", "source": "code analysis", "confidence": "low", "basis": "inferred",
                            "evidence": _evidence([{"path": p, "line": c["line"]} for p, c in cli], 2)}
    elif docs:
        p, f = docs[0]
        inferred_purpose = {"text": f.doc, "source": p, "confidence": "low", "basis": "observed", "evidence": [{"path": p, "line": f.doc_line}]}

    # ---- honesty
    uncertainty: list[str] = []
    inspected = len(files)
    uncertainty.append(f"Content was read from {inspected} of {candidate_count} source files in the snapshot (Python, JavaScript/TypeScript, Go and Java are analysed; "
                       "findings come from static reading only, nothing was run).")
    if unreadable:
        uncertainty.append(f"{len(unreadable)} file(s) could not be inspected: " + "; ".join(f"{u['path']} ({u['reason']})" for u in unreadable[:4]) + ("; …" if len(unreadable) > 4 else "") + ".")
    if skipped_budget:
        uncertainty.append(f"The analysis time budget ran out: {skipped_budget} file(s) were not inspected, so the picture is incomplete.")
    if unsupported_lang:
        uncertainty.append("Source files in other languages were recognised by extension but their content was not analysed: " + ", ".join(f"{name} ×{n}" for name, n in unsupported_lang.most_common(6)) + ".")
    if mounts:
        uncertainty.append(f"Routers are mounted or registered with include_router/register_blueprint ({mounts[0]['path']}:{mounts[0]['line']}); routes may be served under extra prefixes that are not shown.")
    if unresolved_aliases:
        uncertainty.append(f"{unresolved_aliases} import(s) use path aliases (such as '@/') that are not resolved, so some relationships between files are missing.")
    if any(r["framework"] is None for r in routes):
        uncertainty.append("Some routes use a decorator or call that looks like routing, but the web framework could not be identified from the file's imports.")
    if files:
        uncertainty.append("Dynamic behaviour (reflection, plug-ins, routes registered by loops or strings built at run time) cannot be seen by static reading.")
        uncertainty.append("Module roles marked 'inferred' come from file or folder names and should be confirmed by reading the code.")
    return {
        "version": ANALYSIS_VERSION, "files_inspected": inspected, "source_files": candidate_count, "languages_inspected": dict(languages_inspected),
        "not_inspected": [{"language": name, "files": n, "examples": unsupported_examples[name]} for name, n in unsupported_lang.most_common(8)],
        "unreadable": unreadable[:40], "bounded": bool(skipped_budget or skipped_size), "skipped_by_time_budget": skipped_budget,
        "findings": findings, "functionality": functionality[:8], "inferred_purpose": inferred_purpose, "frameworks": frameworks, "entry_points": entry_points[:20],
        "modules": modules, "components": components, "relationships": relationships, "routes": routes, "env_vars": env_vars, "config_files": config_files,
        "patterns": patterns, "uncertainty": uncertainty,
    }


def _sweep(value):
    """Last line of defence: no string in the finished analysis may look like a secret (or hold one), whatever path it took to get here."""
    if isinstance(value, str):
        return "[withheld]" if find_secret(value) else redact(value)
    if isinstance(value, list):
        return [_sweep(v) for v in value]
    if isinstance(value, dict):
        return {k: _sweep(v) for k, v in value.items()}
    return value
