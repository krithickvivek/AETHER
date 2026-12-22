"""Static inspection of an ingested project: what it is, from the files that were actually read (Mission 2.6, Checkpoint B).

Everything here works on a *reader* (`paths()`, `read_text(path)`, `size(path)`): in practice the reader of an accepted snapshot,
never the user's original folder. Nothing is executed, imported, installed or evaluated. The only parsers used are `json`,
`tomllib`, `configparser`, `ast.parse` (parses text, never runs it) and regular expressions. A manifest that cannot be parsed is
reported as such, never guessed at.

Every finding carries its evidence (the file it came from) and the summary lists what it could not know. Secrets are kept out
of the summary in two ways: files that look like they contain secrets never enter a snapshot (see ingestion.py), and every
sentence that quotes project text (a README line, a script command) goes through `redact`.
"""

import ast
import configparser
import json
import re
import tomllib
from collections import Counter, defaultdict
from pathlib import PurePosixPath

SUMMARY_VERSION = 1
MAX_PURPOSE_CHARS = 280
MAX_NAMES = 25          # dependency names listed per manifest
RUNTIME_LIBRARIES = {"Flask", "Django", "FastAPI", "Starlette", "Streamlit", "SQLAlchemy", "Pydantic", "React", "Vue", "Express", "Fastify", "Celery", "Tornado", "aiohttp", "NestJS", "Next.js"}
MAX_LISTED = 20         # entry points, config files, structure rows

# ------------------------------------------------------------------ secrets in text (used by the scanner and the summary)

_PLACEHOLDER = re.compile(r"(?i)^(?:<.*>|\$\{?\w+\}?|%\w+%|\{\{.*\}\}|x{3,}|\*{3,}|\.{3,}|your[-_ ].*|my[-_ ].*|change[-_]?me.*|example.*|"
                          r"placeholder.*|dummy.*|sample.*|todo.*|none|null|true|false|password|passwd|pass|secret|token|apikey|api_key|"
                          r"test|testing|redacted.*|\[redacted\])$")
_SECRET_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("payment key", re.compile(r"\b[sr]k_(?:live|test)_[0-9a-zA-Z]{16,}\b")),
    ("API key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
)
_URL_CREDENTIALS = re.compile(r"\b[a-z][a-z0-9+.\-]{1,20}://([^\s/:@'\"<>]{1,64}):([^\s/@'\"<>]{3,64})@[^\s'\"<>]{1,200}", re.IGNORECASE)
_ASSIGNMENT = re.compile(
    r"""(?ix)(?<![\w.\-])[\w.\-]{0,40}(?:password|passwd|pwd|secret|api[_\-]?key|access[_\-]?key|auth[_\-]?token|access[_\-]?token|token|private[_\-]?key|client[_\-]?secret)[\w.\-]{0,40}["']?
        [ \t]{0,8}(?::|=|=>|:=)[ \t]{0,8}["']([^"'\s]{8,200})["']""")   # every quantifier is bounded: a 256 KB single-token file cannot make this backtrack


def _real_value(value: str) -> bool:
    return not _PLACEHOLDER.match(value) and not value.lower().startswith(("os.environ", "getenv", "process.env", "env("))


def find_secret(text: str) -> str | None:
    """The KIND of secret the text appears to contain ("AWS access key"), or None. The value is never returned or logged.
    Heuristic: it catches well-known token shapes, private keys, credentials inside URLs and long literals assigned to
    names like password/secret/token. It cannot find every secret; the report says so."""
    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return label
    for match in _URL_CREDENTIALS.finditer(text):
        if _real_value(match.group(2)):   # user:password@host and user:<password>@host are documentation; a real-looking value is not
            return "credentials in a URL"
    for match in _ASSIGNMENT.finditer(text):
        if _real_value(match.group(1)):
            return "a password, key or token assigned in text"
    return None


def redact(text: str) -> str:
    """Text with anything that looks like a secret replaced, for every sentence that quotes project text."""
    for _, pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _URL_CREDENTIALS.sub(lambda m: m.group(0).replace(m.group(2), "[redacted]", 1), text)
    return _ASSIGNMENT.sub(lambda m: m.group(0).replace(m.group(1), "[redacted]", 1) if _real_value(m.group(1)) else m.group(0), text)


# ------------------------------------------------------------------ languages

CODE_LANGUAGES = {
    ".py": "Python", ".pyw": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin", ".go": "Go", ".rs": "Rust",
    ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++",
    ".swift": "Swift", ".scala": "Scala", ".dart": "Dart", ".lua": "Lua", ".r": "R", ".pl": "Perl", ".sh": "Shell", ".bash": "Shell",
    ".ps1": "PowerShell", ".bat": "Batch", ".cmd": "Batch", ".sql": "SQL", ".vue": "Vue", ".svelte": "Svelte",
}
OTHER_TEXT = {
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "CSS", ".sass": "CSS", ".less": "CSS", ".md": "Markdown",
    ".rst": "reStructuredText", ".txt": "Text", ".json": "JSON", ".yml": "YAML", ".yaml": "YAML", ".toml": "TOML", ".xml": "XML",
    ".ini": "Config", ".cfg": "Config", ".conf": "Config", ".csv": "CSV", ".lock": "Lock file", ".gradle": "Gradle",
    ".properties": "Config", ".env": "Config", ".gitignore": "Config", ".svg": "SVG",
}
NAMED_FILES = {"dockerfile": "Docker", "makefile": "Make", "rakefile": "Ruby", "gemfile": "Ruby", "procfile": "Config",
               "license": "Text", "licence": "Text", "readme": "Text", "changelog": "Text", "codeowners": "Config"}


def language_of(path: str) -> str | None:
    """A language or text kind from the file name alone, or None when AETHER does not recognise it (reported as unsupported)."""
    name = PurePosixPath(path).name.lower()
    if name in NAMED_FILES:
        return NAMED_FILES[name]
    suffix = PurePosixPath(name).suffix
    if suffix in CODE_LANGUAGES:
        return CODE_LANGUAGES[suffix]
    if suffix in OTHER_TEXT:
        return OTHER_TEXT[suffix]
    if name.startswith(".") and name.count(".") == 1:   # .gitignore, .editorconfig, .prettierrc
        return "Config"
    return None


def is_code(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in CODE_LANGUAGES


# ------------------------------------------------------------------ dependency manifests (static parsing only)

FRAMEWORKS = {
    # python
    "flask": "Flask", "django": "Django", "fastapi": "FastAPI", "starlette": "Starlette", "streamlit": "Streamlit", "tornado": "Tornado",
    "aiohttp": "aiohttp", "bottle": "Bottle", "pyramid": "Pyramid", "sanic": "Sanic", "celery": "Celery", "sqlalchemy": "SQLAlchemy",
    "pydantic": "Pydantic", "pytest": "pytest", "numpy": "NumPy", "pandas": "pandas", "scikit-learn": "scikit-learn",
    "tensorflow": "TensorFlow", "torch": "PyTorch", "gradio": "Gradio", "dash": "Dash", "pygame": "Pygame", "click": "Click", "typer": "Typer",
    "uvicorn": "Uvicorn", "gunicorn": "Gunicorn", "requests": "Requests", "httpx": "HTTPX", "alembic": "Alembic",
    # javascript / typescript
    "react": "React", "next": "Next.js", "vue": "Vue", "nuxt": "Nuxt", "svelte": "Svelte", "@angular/core": "Angular", "express": "Express",
    "koa": "Koa", "fastify": "Fastify", "@nestjs/core": "NestJS", "vite": "Vite", "webpack": "webpack", "jest": "Jest", "vitest": "Vitest",
    "mocha": "Mocha", "tailwindcss": "Tailwind CSS", "electron": "Electron", "typescript": "TypeScript", "redux": "Redux",
    "@playwright/test": "Playwright", "cypress": "Cypress", "eslint": "ESLint", "react-router-dom": "React Router", "@tanstack/react-query": "TanStack Query",
    # java / go / rust / php / ruby / .net
    "spring-boot-starter-web": "Spring Boot", "spring-boot-starter": "Spring Boot", "junit": "JUnit", "hibernate-core": "Hibernate",
    "github.com/gin-gonic/gin": "Gin", "github.com/labstack/echo": "Echo", "github.com/gofiber/fiber": "Fiber", "github.com/gorilla/mux": "gorilla/mux",
    "actix-web": "Actix Web", "rocket": "Rocket", "tokio": "Tokio", "axum": "Axum", "serde": "Serde",
    "laravel/framework": "Laravel", "symfony/symfony": "Symfony", "rails": "Rails", "sinatra": "Sinatra",
    "microsoft.aspnetcore": "ASP.NET Core", "xunit": "xUnit", "nunit": "NUnit",
}

ECOSYSTEMS = {"requirements": "pip", "pyproject.toml": "Python (pyproject)", "pipfile": "Pipenv", "setup.py": "Python (setup.py)",
              "setup.cfg": "Python (setup.cfg)", "package.json": "npm", "go.mod": "Go modules", "cargo.toml": "Cargo", "pom.xml": "Maven",
              "build.gradle": "Gradle", "build.gradle.kts": "Gradle", "composer.json": "Composer", "gemfile": "Bundler"}


def _pep508_name(spec: str) -> str | None:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._\-]*)", spec)
    return match.group(1).lower().replace("_", "-") if match else None


def _parse_requirements(text: str) -> list[str]:
    names = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:", ".", "/")) or "://" in line:
            continue   # options, includes, URLs and local paths are not package names (and may carry credentials)
        name = _pep508_name(line)
        if name:
            names.append(name)
    return names


def _toml(text: str) -> dict | None:
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _json(text: str) -> dict | None:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _strings(values) -> list[str]:
    return [v for v in values if isinstance(v, str)] if isinstance(values, (list, tuple)) else []


def parse_manifest(path: str, text: str) -> dict | None:
    """{"ecosystem", "names", "description", "project_name", "scripts", "bin", "main"} for a dependency manifest, or None when the
    file is not a manifest AETHER reads. `parsed` False means it is one but could not be understood. Nothing is executed."""
    name = PurePosixPath(path).name.lower()
    info = {"path": path, "ecosystem": None, "names": [], "description": "", "project_name": "", "scripts": {}, "bin": [], "main": "", "parsed": True}
    if re.fullmatch(r"requirements[\w.\-]*\.txt", name) or name in ("constraints.txt",):
        info.update(ecosystem="pip", names=_parse_requirements(text))
    elif name == "pyproject.toml":
        data = _toml(text)
        if data is None:
            return {**info, "ecosystem": "Python (pyproject)", "parsed": False}
        project = data.get("project") if isinstance(data.get("project"), dict) else {}
        poetry = ((data.get("tool") or {}).get("poetry")) if isinstance(data.get("tool"), dict) else None
        poetry = poetry if isinstance(poetry, dict) else {}
        deps = [_pep508_name(s) for s in _strings(project.get("dependencies"))]
        for group in (project.get("optional-dependencies") or {}).values() if isinstance(project.get("optional-dependencies"), dict) else []:
            deps += [_pep508_name(s) for s in _strings(group)]
        if isinstance(poetry.get("dependencies"), dict):
            deps += [str(k).lower() for k in poetry["dependencies"] if str(k).lower() != "python"]
        scripts = project.get("scripts") if isinstance(project.get("scripts"), dict) else {}
        info.update(ecosystem="Python (pyproject)", names=[d for d in deps if d], description=str(project.get("description") or poetry.get("description") or ""),
                    project_name=str(project.get("name") or poetry.get("name") or ""), scripts={str(k): str(v) for k, v in scripts.items()})
    elif name == "pipfile":
        data = _toml(text)
        if data is None:
            return {**info, "ecosystem": "Pipenv", "parsed": False}
        names = [str(k).lower() for section in ("packages", "dev-packages") if isinstance(data.get(section), dict) for k in data[section]]
        info.update(ecosystem="Pipenv", names=names)
    elif name == "setup.py":   # parsed as text with ast; NEVER executed
        info.update(ecosystem="Python (setup.py)")
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return {**info, "parsed": False}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "setup":
                for keyword in node.keywords:
                    try:
                        value = ast.literal_eval(keyword.value)
                    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                        continue
                    if keyword.arg == "install_requires":
                        info["names"] = [n for n in (_pep508_name(s) for s in _strings(value)) if n]
                    elif keyword.arg == "name" and isinstance(value, str):
                        info["project_name"] = value
                    elif keyword.arg == "description" and isinstance(value, str):
                        info["description"] = value
                break
    elif name == "setup.cfg":
        parser = configparser.RawConfigParser(strict=False)
        try:
            parser.read_string(text)
        except (configparser.Error, ValueError):
            return {**info, "ecosystem": "Python (setup.cfg)", "parsed": False}
        raw = parser.get("options", "install_requires", fallback="")
        info.update(ecosystem="Python (setup.cfg)", names=[n for n in (_pep508_name(s) for s in raw.splitlines()) if n],
                    project_name=parser.get("metadata", "name", fallback=""), description=parser.get("metadata", "description", fallback=""))
    elif name == "package.json":
        data = _json(text)
        if data is None:
            return {**info, "ecosystem": "npm", "parsed": False}
        names = [str(k) for section in ("dependencies", "devDependencies", "peerDependencies") if isinstance(data.get(section), dict) for k in data[section]]
        bin_field = data.get("bin")
        bins = list(bin_field.values()) if isinstance(bin_field, dict) else [bin_field] if isinstance(bin_field, str) else []
        scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
        info.update(ecosystem="npm", names=names, description=str(data.get("description") or ""), project_name=str(data.get("name") or ""),
                    scripts={str(k): str(v) for k, v in scripts.items() if isinstance(v, str)}, bin=[str(b) for b in bins if isinstance(b, str)],
                    main=str(data.get("main") or ""))
    elif name == "go.mod":
        names = re.findall(r"^\s*(?:require\s+)?([\w.\-]+\.[\w.\-]+/[\w./\-]+)\s+v[\w.\-+]+", text, re.MULTILINE)
        module = re.search(r"^\s*module\s+(\S+)", text, re.MULTILINE)
        info.update(ecosystem="Go modules", names=[n.lower() for n in names], project_name=module.group(1) if module else "")
    elif name == "cargo.toml":
        data = _toml(text)
        if data is None:
            return {**info, "ecosystem": "Cargo", "parsed": False}
        package = data.get("package") if isinstance(data.get("package"), dict) else {}
        names = [str(k).lower() for section in ("dependencies", "dev-dependencies") if isinstance(data.get(section), dict) for k in data[section]]
        info.update(ecosystem="Cargo", names=names, description=str(package.get("description") or ""), project_name=str(package.get("name") or ""))
    elif name == "pom.xml":   # regular expressions, not an XML parser: no entity expansion, nothing to exploit
        names = list(dict.fromkeys(re.findall(r"<artifactId>\s*([\w.\-]+)\s*</artifactId>", text)))
        info.update(ecosystem="Maven", names=[n.lower() for n in names[1:]] if names else [], project_name=names[0] if names else "")
    elif name in ("build.gradle", "build.gradle.kts"):
        names = re.findall(r"""(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*\(?\s*["']([\w.\-]+:[\w.\-]+)""", text)
        info.update(ecosystem="Gradle", names=[n.split(":")[1].lower() for n in names])
    elif name == "composer.json":
        data = _json(text)
        if data is None:
            return {**info, "ecosystem": "Composer", "parsed": False}
        names = [str(k).lower() for section in ("require", "require-dev") if isinstance(data.get(section), dict) for k in data[section]]
        info.update(ecosystem="Composer", names=[n for n in names if n != "php"], description=str(data.get("description") or ""), project_name=str(data.get("name") or ""))
    elif name == "gemfile":
        info.update(ecosystem="Bundler", names=[n.lower() for n in re.findall(r"""^\s*gem\s+["']([\w.\-]+)["']""", text, re.MULTILINE)])
    elif name.endswith(".csproj"):
        info.update(ecosystem=".NET (NuGet)", names=[n.lower() for n in re.findall(r"""<PackageReference\s+Include="([\w.\-]+)""", text)])
    else:
        return None
    info["names"] = list(dict.fromkeys(info["names"]))
    return info


# ------------------------------------------------------------------ the summary

README_NAMES = ("readme.md", "readme.rst", "readme.txt", "readme.markdown", "readme")
CONFIG_KINDS = {
    "pyproject.toml": "Python project settings", "setup.cfg": "Python project settings", "tox.ini": "test runner settings", "pytest.ini": "pytest settings",
    "package.json": "npm package", "tsconfig.json": "TypeScript settings", "vite.config.ts": "Vite settings", "vite.config.js": "Vite settings",
    "webpack.config.js": "webpack settings", "dockerfile": "container image", "docker-compose.yml": "container services", "docker-compose.yaml": "container services",
    "makefile": "build tasks", ".gitignore": "ignored files", ".editorconfig": "editor settings", "eslint.config.js": "lint settings",
    ".eslintrc.json": "lint settings", ".eslintrc.js": "lint settings", "jest.config.js": "test settings", "playwright.config.ts": "browser test settings",
    "vitest.config.ts": "test settings", "tailwind.config.js": "style settings", "procfile": "process types", ".env.example": "example environment settings",
    ".env.sample": "example environment settings", "mkdocs.yml": "documentation site", "go.mod": "Go module", "cargo.toml": "Cargo package",
    "pom.xml": "Maven project", "build.gradle": "Gradle build", "nginx.conf": "web server settings", "manage.py": "Django management script",
}
MAIN_NAMES = {"main.py": "Python main script", "app.py": "Python application script", "manage.py": "Django management script", "wsgi.py": "WSGI entry",
              "asgi.py": "ASGI entry", "__main__.py": "package entry (python -m)", "cli.py": "command-line script", "run.py": "run script", "server.py": "server script",
              "index.js": "JavaScript entry", "server.js": "Node server", "app.js": "Node application", "main.js": "JavaScript entry", "index.ts": "TypeScript entry",
              "main.ts": "TypeScript entry", "main.tsx": "React entry", "index.tsx": "React entry", "index.html": "web page entry", "main.go": "Go main",
              "main.rs": "Rust main", "program.cs": ".NET entry", "main.java": "Java main", "application.java": "Java application"}
_MAIN_GUARD = re.compile(r"""^if\s+__name__\s*==\s*["']__main__["']\s*:""", re.MULTILINE)
_LAYERS = (
    ("Web/API layer", {"api", "routes", "routers", "controllers", "views", "handlers", "endpoints", "server"}),
    ("User interface", {"frontend", "client", "web", "ui", "components", "pages", "templates", "static", "public", "assets", "gui"}),
    ("Core / domain logic", {"core", "lib", "domain", "services", "service", "models", "model", "entities", "engine", "src", "app"}),
    ("Data storage", {"db", "database", "migrations", "schema", "schemas", "repositories", "dao", "store", "storage"}),
    ("Configuration and deployment", {"config", "configs", "deploy", "docker", "infra", "k8s", ".github", "ci", "terraform"}),
    ("Tests", {"tests", "test", "__tests__", "spec", "specs", "e2e"}),
    ("Documentation", {"docs", "doc", "documentation"}),
    ("Scripts and tools", {"scripts", "tools", "bin", "cli", "utils"}),
)
_TEST_FILE = re.compile(r"(?:^test_.*\.py$|.*_test\.py$|.*\.(?:test|spec)\.[jt]sx?$|.*_test\.go$|.*Tests?\.java$|.*Tests?\.cs$)", re.IGNORECASE)


def _clean_line(line: str) -> str:
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)             # images and badges
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)        # links keep their text
    line = re.sub(r"<[^>]+>", "", line)
    return re.sub(r"[`*_#>]+", "", line).strip()


def _readme_purpose(text: str) -> str:
    title, body = "", ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or set(line) <= set("=-_*"):
            if body:
                break
            continue
        cleaned = _clean_line(line)
        if not cleaned or cleaned.lower().startswith(("table of contents", "badge")):
            continue
        if not title and (line.startswith("#") or not body):
            title = cleaned
            continue
        if line.startswith(("#", "|", "```", "- ", "* ")) and not body:
            if line.startswith("#"):
                break
            continue
        body = (body + " " + cleaned).strip()
        if len(body) >= MAX_PURPOSE_CHARS:
            break
    text_out = (title + (": " if title and body else "") + body).strip()
    return redact(text_out)[:MAX_PURPOSE_CHARS].strip()


def _docstring(text: str) -> str:
    try:
        doc = ast.get_docstring(ast.parse(text))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ""
    return redact(" ".join((doc or "").split()))[:MAX_PURPOSE_CHARS]


def summarise(reader, *, excluded_counts: dict | None = None, skipped_dirs: dict | None = None, limits_note: str = "",
              excluded_notable: list | None = None, max_file_bytes: int = 256 * 1024) -> dict:
    """The structured summary of the project held by `reader` (an accepted snapshot). Deterministic: the same files give the
    same summary. `excluded_counts` / `skipped_dirs` come from the scan so the uncertainty section can say what was left out."""
    paths = sorted(reader.paths())
    excluded_counts = excluded_counts or {}
    skipped_dirs = skipped_dirs or {}
    lowered = {p.lower(): p for p in paths}
    uncertainty: list[str] = []

    # ---- languages
    lines_by_lang: Counter = Counter()
    files_by_lang: Counter = Counter()
    unsupported: Counter = Counter()
    total_bytes = total_lines = 0
    for path in paths:
        language = language_of(path)
        size, lines = reader.size(path), reader.lines(path)
        total_bytes += size
        total_lines += lines
        if language is None:
            unsupported[PurePosixPath(path).suffix.lower() or PurePosixPath(path).name.lower()] += 1
            continue
        files_by_lang[language] += 1
        if is_code(path) or language in ("HTML", "CSS"):
            lines_by_lang[language] += lines
    code_total = sum(lines_by_lang.values()) or 1
    languages = [{"name": name, "files": files_by_lang[name], "lines": count, "share": round(count / code_total, 3)}
                 for name, count in lines_by_lang.most_common(8)]

    # ---- manifests
    manifests, unparsed = [], []
    for path in paths:
        if path.count("/") > 3:
            continue
        try:
            text = reader.read_text(path) if PurePosixPath(path).name.lower() in _MANIFEST_NAMES or path.lower().endswith(".csproj") or \
                re.fullmatch(r"requirements[\w.\-]*\.txt", PurePosixPath(path).name.lower()) else None
        except (OSError, ValueError):
            text = None
        if text is None:
            continue
        info = parse_manifest(path, text)
        if info is None:
            continue
        if not info["parsed"]:
            unparsed.append(path)
        manifests.append(info)
    manifests.sort(key=lambda m: (m["path"].count("/"), m["path"]))
    dependency_manifests = [{"path": m["path"], "ecosystem": m["ecosystem"], "count": len(m["names"]), "names": [redact(n) for n in m["names"][:MAX_NAMES]],
                             "parsed": m["parsed"]} for m in manifests]
    all_deps = {n for m in manifests for n in m["names"]}
    frameworks, seen = [], set()
    for manifest in manifests:
        for dep in manifest["names"]:
            label = FRAMEWORKS.get(dep.lower())
            if label and label not in seen:
                seen.add(label)
                frameworks.append({"name": label, "evidence": f"{dep} in {manifest['path']}"})
    if not manifests:
        uncertainty.append("No dependency manifest (requirements.txt, package.json, pyproject.toml, ...) was found, so frameworks and dependencies are unknown.")
    if unparsed:
        uncertainty.append("These manifests could not be parsed and were not used: " + ", ".join(unparsed[:5]) + ".")

    # ---- what the source files themselves show (read through the same reader: the snapshot's copy, never the original folder)
    from aether import codeinspect   # local import: codeinspect itself uses this module's secret and language helpers
    code = codeinspect.analyse_code(reader, max_file_bytes=max_file_bytes).public
    imported = {f["name"]: f for f in code["frameworks"]}
    for item in frameworks:
        seen = imported.get(item["name"])
        item["basis"] = "observed" if seen else "declared"
        if seen:
            item["evidence"] += f"; imported at {seen['evidence'][0]['path']}:{seen['evidence'][0]['line']}"
    for name, seen in imported.items():
        if name not in {f["name"] for f in frameworks} and len(frameworks) < 20:
            frameworks.append({"name": name, "basis": "observed", "evidence": f"imported at {seen['evidence'][0]['path']}:{seen['evidence'][0]['line']}"})
    unused = [f["name"] for f in frameworks if f["basis"] == "declared" and f["name"] in RUNTIME_LIBRARIES]
    if unused and code["files_inspected"]:
        uncertainty.append("Declared in a manifest but not imported in any inspected file: " + ", ".join(unused[:6])
                           + " (they may be unused, used indirectly, or used in files that were not inspected).")

    # ---- project types (name, evidence)
    types: list[dict] = []

    def add_type(name: str, evidence: list[str], confidence: str = "high") -> None:
        if evidence and all(t["name"] != name for t in types):
            types.append({"name": name, "confidence": confidence, "evidence": evidence[:4]})

    py_manifests = [m["path"] for m in manifests if (m["ecosystem"] or "").startswith(("pip", "Python", "Pipenv"))]
    if py_manifests or files_by_lang["Python"]:
        add_type("Python project", py_manifests or [p for p in paths if p.endswith(".py")][:2], "high" if py_manifests else "medium")
    js_manifests = [m["path"] for m in manifests if m["ecosystem"] == "npm"]
    if js_manifests:
        label = "TypeScript/JavaScript project" if (files_by_lang["TypeScript"] or "typescript" in all_deps) else "JavaScript project"
        add_type(label, js_manifests)
    elif files_by_lang["JavaScript"] or files_by_lang["TypeScript"]:
        add_type("JavaScript/TypeScript code without a package.json", [p for p in paths if is_code(p) and language_of(p) in ("JavaScript", "TypeScript")][:2], "medium")
    for ecosystem, label in (("Go modules", "Go module"), ("Cargo", "Rust crate"), ("Maven", "Java (Maven) project"), ("Gradle", "Java/Kotlin (Gradle) project"),
                             ("Composer", "PHP (Composer) project"), ("Bundler", "Ruby project"), (".NET (NuGet)", ".NET project")):
        found = [m["path"] for m in manifests if m["ecosystem"] == ecosystem]
        if found:
            add_type(label, found)
    html_pages = [p for p in paths if p.lower().endswith((".html", ".htm"))]
    if html_pages and not js_manifests and not types:
        add_type("Static web site", html_pages[:3], "medium")
    if any(n in lowered for n in ("dockerfile",)) or any(PurePosixPath(p).name.lower() == "dockerfile" for p in paths):
        add_type("Container image (Dockerfile)", [p for p in paths if PurePosixPath(p).name.lower() == "dockerfile"][:2])
    if not types:
        add_type("Unclassified source folder", paths[:2], "low")
        uncertainty.append("The project type could not be determined from manifests or file types.")

    # ---- entry points
    entry_points: list[dict] = []

    def add_entry(path: str, kind: str, evidence: str) -> None:
        if len(entry_points) < MAX_LISTED and all(e["path"] != path or e["kind"] != kind for e in entry_points):
            entry_points.append({"path": path, "kind": kind, "evidence": evidence})

    for manifest in manifests:
        if manifest["main"]:
            add_entry(manifest["main"], "package main file", f"\"main\" in {manifest['path']}")
        for script_name in ("start", "dev", "build", "test", "serve"):
            if script_name in manifest["scripts"]:
                add_entry(f"{manifest['path']} → scripts.{script_name}", "npm script", redact(manifest["scripts"][script_name])[:100])
        for bin_path in manifest["bin"][:3]:
            add_entry(bin_path, "command-line program", f"\"bin\" in {manifest['path']}")
        if manifest["ecosystem"] == "Python (pyproject)":
            for script, target in list(manifest["scripts"].items())[:3]:
                add_entry(f"{manifest['path']} → {script}", "console script", redact(target)[:100])
    python_with_guard = 0
    for path in paths:
        name = PurePosixPath(path).name.lower()
        if path.count("/") > 3:
            continue
        if name.endswith(".py") and python_with_guard < 400:
            try:
                has_guard = bool(_MAIN_GUARD.search(reader.read_text(path)))
            except (OSError, ValueError):
                has_guard = False
            python_with_guard += 1
            if has_guard:
                add_entry(path, MAIN_NAMES.get(name, "runnable Python script"), "has an `if __name__ == \"__main__\"` block")
                continue
        if name in MAIN_NAMES and (path.count("/") <= 1 or name in ("manage.py", "__main__.py", "wsgi.py", "asgi.py")):
            if name.endswith(".go"):
                try:
                    if "package main" not in reader.read_text(path):
                        continue
                except (OSError, ValueError):
                    continue
            add_entry(path, MAIN_NAMES[name], "conventional entry-point file name")
    for item in code["entry_points"]:
        add_entry(item["path"], item["kind"], f"observed at {item['evidence'][0]['path']}:{item['evidence'][0]['line']}")
    if python_with_guard >= 400:
        uncertainty.append("Only the first 400 Python files were checked for runnable scripts.")
    if not entry_points:
        uncertainty.append("No entry point was identified (no main block, start script or conventional file name).")

    # ---- configuration files
    config_files = []
    for path in paths:
        name = PurePosixPath(path).name.lower()
        kind = CONFIG_KINDS.get(name)
        if kind is None and path.lower().startswith(".github/workflows/"):
            kind = "continuous-integration workflow"
        if kind and len(config_files) < MAX_LISTED + 10:
            config_files.append({"path": path, "kind": kind})
    config_files.sort(key=lambda c: (c["path"].count("/"), c["path"]))

    # ---- structure
    by_top: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        parts = PurePosixPath(path).parts
        by_top[parts[0] if len(parts) > 1 else "(top level)"].append(path)
    structure = []
    for top, files in sorted(by_top.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:MAX_LISTED]:
        langs = Counter(language_of(f) for f in files if language_of(f))
        structure.append({"path": top, "files": len(files), "main_language": langs.most_common(1)[0][0] if langs else None,
                          "is_package": top != "(top level)" and f"{top}/__init__.py" in set(files)})

    # ---- tests
    test_files = [p for p in paths if _TEST_FILE.match(PurePosixPath(p).name) or any(part.lower() in ("tests", "test", "__tests__", "spec") for part in PurePosixPath(p).parts[:-1])]
    test_files = [p for p in test_files if is_code(p)]
    test_dirs = sorted({str(PurePosixPath(p).parent) for p in test_files})[:5]
    test_framework = None
    if "pytest" in all_deps:
        test_framework = "pytest"
    elif {"jest", "vitest", "mocha"} & {d.lower() for d in all_deps}:
        test_framework = next(label for dep, label in (("vitest", "Vitest"), ("jest", "Jest"), ("mocha", "Mocha")) if dep in all_deps)
    elif any(p.endswith(".py") for p in test_files):
        for path in [p for p in test_files if p.endswith(".py")][:20]:
            try:
                text = reader.read_text(path)
            except (OSError, ValueError):
                continue
            if re.search(r"^\s*(?:import|from)\s+unittest\b", text, re.MULTILINE):
                test_framework = "unittest"
                break
            if re.search(r"^\s*(?:import|from)\s+pytest\b", text, re.MULTILINE):
                test_framework = "pytest"
                break
    tests = {"files": len(test_files), "locations": test_dirs, "framework": test_framework}

    # ---- purpose
    purpose = {"text": "", "source": None, "confidence": "none", "basis": None}
    readme = next((lowered[n] for n in README_NAMES if n in lowered), None) or \
        next((p for p in paths if PurePosixPath(p).name.lower() in README_NAMES and p.count("/") <= 1), None)
    if readme:
        try:
            text = _readme_purpose(reader.read_text(readme))
        except (OSError, ValueError):
            text = ""
        if text:
            purpose = {"text": text, "source": readme, "confidence": "medium", "basis": "observed"}
    if not purpose["text"]:
        for manifest in manifests:
            if manifest["description"]:
                purpose = {"text": redact(manifest["description"])[:MAX_PURPOSE_CHARS], "source": manifest["path"], "confidence": "medium", "basis": "observed"}
                break
    if not purpose["text"]:
        for entry in entry_points:
            if entry["path"].endswith(".py") and "→" not in entry["path"]:
                try:
                    doc = _docstring(reader.read_text(entry["path"]))
                except (OSError, ValueError):
                    doc = ""
                if doc:
                    purpose = {"text": doc, "source": entry["path"], "confidence": "low", "basis": "observed"}
                    break
    if not purpose["text"] and code["inferred_purpose"]:   # no stated purpose: say what the code appears to do, labelled as an inference with its evidence
        found = code["inferred_purpose"]
        purpose = {"text": found["text"], "source": found["source"], "confidence": found["confidence"], "basis": found["basis"]}
        uncertainty.append("No README or description was found; the purpose shown is inferred from the code (" + found["source"] + ") and may be incomplete.")
    if not purpose["text"]:
        uncertainty.append("No README or description was found, so the project's purpose is not known; it is not guessed.")

    # ---- architecture (inferred from names and manifests)
    layers = []
    top_names = {top.lower(): top for top in by_top if top != "(top level)"}
    nested_names: dict[str, str] = {}
    for path in paths:
        parts = PurePosixPath(path).parts[:-1]
        for depth, part in enumerate(parts[:3]):
            nested_names.setdefault(part.lower(), "/".join(parts[:depth + 1]))
    for label, names in _LAYERS:
        found = sorted({nested_names[n] for n in names if n in nested_names})[:4]
        if found:
            layers.append({"name": label, "paths": found, "evidence": "directory names"})
    framework_names = [f["name"] for f in frameworks]
    sentences = []
    main_language = languages[0]["name"] if languages else None
    kind = types[0]["name"] if types else "Source folder"
    sentences.append(f"{kind}: {len(paths)} text files, about {total_lines:,} lines" + (f", mostly {main_language} ({round(languages[0]['share'] * 100)}% of code lines)." if main_language else "."))
    if framework_names:
        sentences.append("Built on " + ", ".join(framework_names[:6]) + " (from dependency manifests).")
    if layers:
        sentences.append("Apparent layers (from directory names): " + "; ".join(f"{l['name']} ({', '.join(l['paths'][:2])})" for l in layers[:6]) + ".")
    if entry_points:
        first = [e for e in entry_points if "→" not in e["path"]][:3]
        if first:
            sentences.append("Starts from " + ", ".join(e["path"] for e in first) + ".")
    if tests["files"]:
        sentences.append(f"{tests['files']} test file{'s' if tests['files'] != 1 else ''}" + (f" ({tests['framework']})" if tests["framework"] else "") + f" in {', '.join(test_dirs[:3])}.")
    else:
        sentences.append("No test files were found.")
    for item in code["patterns"][:5]:
        sentences.append(f"{'Observed' if item['basis'] == 'observed' else 'Inferred'} in the code: {item['name']} ({item['reasoning'].rstrip('.')}).")
    for component in [c for c in code["components"] if c["depends_on"]][:3]:
        sentences.append(f"{component['name']} imports from {', '.join(component['depends_on'][:3])} (observed imports).")
    architecture = {"summary": sentences, "layers": layers, "confidence": "medium" if (frameworks and layers) or code["patterns"] else "low",
                    "basis": f"file names, directory names, dependency manifests and the contents of {code['files_inspected']} source files; no code was run"}

    # ---- completeness and uncertainty
    reasons = {k: v for k, v in excluded_counts.items() if v}
    incomplete = [k for k in reasons if k in ("too_large", "secret_content", "unreadable", "cloud_placeholder", "changed", "path_too_long", "unsafe_name", "too_deep", "link", "special")]
    if incomplete:
        uncertainty.append("Some files were not read, so this summary is partial: " + ", ".join(f"{reasons[k]} {REASON_WORDS.get(k, k)}" for k in incomplete) + ".")
    if excluded_notable:
        uncertainty.append("Important files were excluded and are NOT reflected here: " + ", ".join(f"{path} ({REASON_WORDS_SHORT.get(why, why)})" for path, why in excluded_notable[:8]) + ".")
    if skipped_dirs:
        uncertainty.append("Directories skipped without reading their contents: " + ", ".join(f"{name}" + (f" ×{n}" if n > 1 else "") for name, n in sorted(skipped_dirs.items())[:8]) + ".")
    if unsupported:
        uncertainty.append(f"{sum(unsupported.values())} included files have types AETHER does not recognise ("
                           + ", ".join(f"{ext}×{n}" for ext, n in unsupported.most_common(5)) + "); they are listed but not analysed.")
    if reasons.get("binary"):
        uncertainty.append(f"{reasons['binary']} files are not UTF-8 text (images, archives, compiled files and the like); they are listed as excluded and not analysed.")
    uncertainty.append("Languages are detected from file extensions; frameworks from dependency manifests and from imports in the inspected files; a dependency listed in a manifest may be unused.")
    uncertainty.extend(code["uncertainty"])
    uncertainty.append("The secret check is heuristic: it finds common token shapes and obvious assignments, not every secret.")
    if limits_note:
        uncertainty.append(limits_note)
    return {
        "kind": "snapshot_summary", "version": SUMMARY_VERSION, "purpose": purpose, "project_types": types, "languages": languages,
        "frameworks": frameworks, "entry_points": entry_points, "config_files": config_files[:MAX_LISTED + 10],
        "dependency_manifests": dependency_manifests, "dependency_total": len(all_deps), "structure": structure, "tests": tests,
        "architecture": architecture, "code": code, "uncertainty": uncertainty,
        "unsupported": {"count": sum(unsupported.values()), "by_extension": dict(unsupported.most_common(10))},
        "complete": not incomplete and not skipped_dirs_matter(skipped_dirs) and not code["bounded"],
        "totals": {"files": len(paths), "lines": total_lines, "bytes": total_bytes},
        "keywords": _keywords(types, languages, frameworks, structure, purpose),
    }


_MANIFEST_NAMES = {"pyproject.toml", "pipfile", "setup.py", "setup.cfg", "package.json", "go.mod", "cargo.toml", "pom.xml", "build.gradle",
                   "build.gradle.kts", "composer.json", "gemfile", "constraints.txt"}
NOTABLE_NAMES = set(MAIN_NAMES) | set(CONFIG_KINDS) | set(README_NAMES) | {"requirements.txt", "setup.py", "pipfile", "gemfile", "composer.json", "build.gradle.kts"}
REASON_WORDS_SHORT = {"secret_content": "looks like it contains a secret", "sensitive": "credential-like name", "too_large": "over the size limit", "binary": "not UTF-8 text",
                      "unreadable": "unreadable", "cloud_placeholder": "cloud-only placeholder", "unsafe_name": "unsafe name", "path_too_long": "path too long", "changed": "changed while reading"}
REASON_WORDS = {"too_large": "files over the size limit", "secret_content": "files that look like they contain secrets", "unreadable": "unreadable files",
                "cloud_placeholder": "cloud-only placeholder files", "changed": "files that changed while being read", "path_too_long": "files with paths too long",
                "unsafe_name": "files with unsafe names", "too_deep": "directories too deep", "link": "links (not followed)", "special": "special files"}


def skipped_dirs_matter(skipped: dict) -> bool:
    """Skipping node_modules or .git is expected and does not make a summary incomplete; skipping anything else might."""
    return any(name.lower() not in EXPECTED_SKIPS for name in skipped)


EXPECTED_SKIPS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "virtualenv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
                  ".tox", ".nox", "dist", "build", "target", "out", ".next", ".nuxt", ".svelte-kit", ".cache", ".idea", ".vscode", "coverage", "htmlcov",
                  ".gradle", ".parcel-cache", "bower_components", "site-packages", ".eggs"}


def _keywords(types, languages, frameworks, structure, purpose) -> list[str]:
    words = [t["name"] for t in types] + [l["name"] for l in languages[:3]] + [f["name"] for f in frameworks[:6]] + \
            [s["path"] for s in structure[:6] if s["path"] != "(top level)"]
    words += re.findall(r"[A-Za-z]{4,}", purpose.get("text", ""))[:20]
    return list(dict.fromkeys(w for w in words if w))[:40]
