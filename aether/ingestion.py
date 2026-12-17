"""Existing-project ingestion: a read-only, bounded, secret-free snapshot of a local folder (Mission 2.6, Checkpoint B).

The flow has two steps and the user decides between them:
  1. PREVIEW  `validate_root` + `scan`: read the folder, write nothing, run nothing, and describe what a snapshot would hold
              (included files, what was excluded and why, limit violations, a summary). A preview token is issued.
  2. ACCEPT   the same folder is scanned again; the snapshot is made only if that scan is identical to the previewed one
              (same token, same manifest) and nothing violates a limit. The files are copied byte-for-byte into
              `<runs>/projects/<project>/snapshots/<snapshot id>/files/`, verified, marked read-only, listed in a manifest with
              their SHA-256, and the summary is computed FROM THE SNAPSHOT (not from the original folder). All later analysis reads
              through `SnapshotReader`, which only serves files named in the manifest and checks their hash on every read.

Guarantees (each has a test in tests/test_ingestion.py):
  * The selected folder is never written to, renamed, locked or executed. Files are opened read-only and read once.
  * Nothing in it is imported, evaluated, built, installed or started. Parsers are `json`, `tomllib`, `configparser`, `ast.parse`
    (which reads text) and regular expressions. No process is started and no network is used.
  * Symbolic links and Windows junctions/reparse points are never followed (not as the selected folder, not inside it); cloud-only
    placeholder files are never opened (that would download them); device files and sockets are skipped.
  * Credential-looking files (.env, private keys, tokens, ...) are listed as excluded and never read. A readable file whose text
    contains a secret-shaped value is excluded too and never stored. The report says what was excluded, never what it contained.
  * Limits (default 2,000 files, 256 KB per file, 25 MB total, depth 12) are enforced as stated: a file over the per-file limit is
    excluded and listed; too many files or too many bytes stop the scan and nothing is made (no silent truncation).
  * The absolute path of the folder is never stored or returned; only its name and a hash.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from aether import fileio, inspection
from aether.context import SOURCE_ROOT, now

SNAPSHOTS_DIR = "snapshots"
MANIFEST_NAME, SUMMARY_NAME, FILES_DIR = "manifest.json", "summary.json", "files"
SNAPSHOT_VERSION = 1

DEFAULT_MAX_FILES, DEFAULT_MAX_FILE_BYTES, DEFAULT_MAX_TOTAL_BYTES = 2000, 256 * 1024, 25 * 1024 * 1024
CEILING_FILES, CEILING_FILE_BYTES, CEILING_TOTAL_BYTES = 10_000, 2 * 1024 * 1024, 200 * 1024 * 1024
MAX_DEPTH = 12
MAX_ENTRIES = 60_000          # files and folders looked at in one scan
SCAN_SECONDS = 90             # wall-clock budget for one scan
MAX_PATH_CHARS = 240          # an absolute path longer than this cannot be opened reliably on Windows
MAX_COMPONENT_CHARS = 100
MAX_LISTED_EXCLUDED = 500     # excluded files named in a response (the counts are always complete)
TOKEN_SECONDS = 30 * 60
MAX_TOKENS = 20
BINARY_PROBE = 8192

# Windows file attributes and reparse tags (https://learn.microsoft.com/windows/win32/fileio/file-attribute-constants)
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
PLACEHOLDER_ATTRIBUTES = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
REPARSE_NAME_SURROGATE = 0x20000000   # set for symbolic links and junctions (mount points): they redirect to another path

# ------------------------------------------------------------------ errors

REASONS = {   # exclusion reason -> what the user reads
    "directory": "dependency, build or cache folder (skipped, contents not read)",
    "sensitive": "credential-like name (never read)",
    "secret_content": "contains something that looks like a secret (never stored)",
    "link": "symbolic link or junction (not followed)",
    "special": "not a regular file (device, socket or pipe)",
    "cloud_placeholder": "cloud-only placeholder (not downloaded)",
    "too_large": "larger than the per-file limit",
    "binary": "not UTF-8 text (binary, image, archive, other encoding)",
    "unsafe_name": "name that is unsafe on Windows or contains control characters",
    "path_too_long": "path too long to open reliably",
    "too_deep": "nested deeper than the depth limit",
    "unreadable": "could not be read (permission or I/O error)",
    "changed": "changed while it was being read",
}


class IngestionError(Exception):
    """A refusal with a fixed, safe message (never a raw exception text or a path). `code` is the API error code."""

    def __init__(self, code: str, message: str, details=None, status: int = 422):
        super().__init__(message)
        self.code, self.message, self.details, self.status = code, message, details, status


class SnapshotError(Exception):
    """A snapshot could not be read or failed verification."""


class SnapshotNotFound(SnapshotError):
    """There is no such snapshot."""


class SnapshotTampered(SnapshotError):
    """A snapshot file no longer matches its manifest hash."""


# ------------------------------------------------------------------ limits

@dataclass(frozen=True)
class Limits:
    max_files: int = DEFAULT_MAX_FILES
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES
    extra_excluded_dirs: tuple = ()

    def to_dict(self) -> dict:
        return {"max_files": self.max_files, "max_file_bytes": self.max_file_bytes, "max_total_bytes": self.max_total_bytes,
                "extra_excluded_dirs": list(self.extra_excluded_dirs)}


def _bounded(value, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise IngestionError("import_limits_invalid", f"{name} must be a whole number from {low:,} to {high:,}.")
    return value


def _env_int(name: str, default: int, unit: int, low: int, high: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return _bounded(int(raw) * unit, name, low, high)   # an invalid environment value falls back to the default, never to "unlimited"
    except (ValueError, IngestionError):
        return default


def _dir_names(raw: str) -> tuple:
    names = [n.strip() for n in raw.split(",") if n.strip()]
    return tuple(dict.fromkeys(n for n in names if re.fullmatch(r"[A-Za-z0-9._\-]{1,40}", n)))[:20]


def default_limits() -> Limits:
    """The configured defaults: the documented ones unless AETHER_INGEST_MAX_FILES / _MAX_FILE_KB / _MAX_TOTAL_MB / _EXCLUDE are set
    (always inside the hard ceilings)."""
    return Limits(_env_int("AETHER_INGEST_MAX_FILES", DEFAULT_MAX_FILES, 1, 1, CEILING_FILES),
                  _env_int("AETHER_INGEST_MAX_FILE_KB", DEFAULT_MAX_FILE_BYTES, 1024, 1024, CEILING_FILE_BYTES),
                  _env_int("AETHER_INGEST_MAX_TOTAL_MB", DEFAULT_MAX_TOTAL_BYTES, 1024 * 1024, 1024 * 1024, CEILING_TOTAL_BYTES),
                  _dir_names(os.environ.get("AETHER_INGEST_EXCLUDE", "")))


def resolve_limits(max_files: int | None = None, max_file_kb: int | None = None, max_total_mb: int | None = None) -> Limits:
    """The configured defaults with any per-request override, validated against the hard ceilings."""
    base = default_limits()
    return Limits(
        base.max_files if max_files is None else _bounded(max_files, "max_files", 1, CEILING_FILES),
        base.max_file_bytes if max_file_kb is None else _bounded(max_file_kb, "max_file_kb", 1, CEILING_FILE_BYTES // 1024) * 1024,
        base.max_total_bytes if max_total_mb is None else _bounded(max_total_mb, "max_total_mb", 1, CEILING_TOTAL_BYTES // (1024 * 1024)) * 1024 * 1024,
        base.extra_excluded_dirs)


# ------------------------------------------------------------------ what is excluded

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", ".env", "virtualenv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".tox", ".nox", "dist", "build", "target", "out", ".next", ".nuxt", ".svelte-kit", ".cache", ".parcel-cache", ".gradle",
    ".idea", ".vscode", "coverage", "htmlcov", "bower_components", "site-packages", ".eggs", ".terraform", ".serverless", ".angular",
}
SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".kube", ".docker", ".azure"}
SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk", ".pkcs12", ".tfstate", ".tfvars", ".secret", ".secrets"}
SENSITIVE_STEMS = {"secret", "secrets", "password", "passwords", "passwd", "credential", "credentials", "apikey", "api_key", "apikeys", "token", "tokens",
                   "private_key", "privatekey", "service-account", "serviceaccount", "kubeconfig", "htpasswd", "vault-pass"}
SENSITIVE_NAMES = {".netrc", ".npmrc", ".pypirc", ".htpasswd", ".git-credentials", ".dockercfg", ".pgpass", ".my.cnf", "authorized_keys", "known_hosts"}
ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template", ".env.dist", ".env.defaults"}   # documentation of settings; still content-scanned
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}
ROOT_MARKERS = {".git", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "pipfile", "package.json", "go.mod", "cargo.toml", "pom.xml",
                "build.gradle", "build.gradle.kts", "composer.json", "gemfile", "makefile", "cmakelists.txt", "dockerfile", "index.html"}
MIN_SOURCE_FILES = 3


def sensitive_name(name: str) -> bool:
    lowered = name.lower()
    if lowered in ENV_EXAMPLES:
        return False
    if lowered == ".env" or lowered.startswith(".env.") or lowered in SENSITIVE_NAMES:
        return True
    if lowered.startswith("id_") and not lowered.endswith(".pub") and "." not in lowered[3:]:   # id_rsa, id_ed25519, ...
        return True
    if lowered.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")) and not lowered.endswith(".pub"):
        return True
    path = PurePosixPath(lowered)
    if path.suffix in SENSITIVE_SUFFIXES or lowered.startswith("terraform.tfstate"):
        return True
    # secrets.json, credentials.yml, token (a data file) are credential stores; secrets.py or tokens.py are source code, whose
    # actual contents are checked by the secret scan instead of being hidden by name
    return path.stem in SENSITIVE_STEMS and path.suffix not in inspection.CODE_LANGUAGES


def unsafe_name(name: str) -> bool:
    """A name that cannot be stored safely on Windows (or at all): control or invisible characters, device names, ':' (alternate data
    streams), a trailing dot or space, a very long component."""
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co") for ch in name):
        return True
    if len(name) > MAX_COMPONENT_CHARS or name.split(".")[0].strip().upper() in _RESERVED_NAMES:
        return True
    return ":" in name or name.endswith((".", " ")) or any(ch in name for ch in '<>"|?*\\')


# ------------------------------------------------------------------ the folder to read

def forbidden_locations(runs_root: Path | None) -> list[Path]:
    """Folders that can never be ingested, and any folder that contains one of them."""
    places = [SOURCE_ROOT.resolve(), Path.home().resolve()]
    if runs_root is not None:
        places.append(Path(runs_root).resolve())
    return places


_SYSTEM_PREFIXES = ("/etc", "/usr", "/bin", "/sbin", "/sys", "/proc", "/dev", "/boot", "/lib", "/lib64", "/root", "/system", "/library", "/applications")


def _system_dirs() -> list[Path]:
    found = []
    for variable in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        value = os.environ.get(variable)
        if value:
            found.append(Path(value))
    return found


def _within(inner: Path, outer: Path) -> bool:
    inner_text, outer_text = os.path.normcase(str(inner)), os.path.normcase(str(outer))
    return inner_text == outer_text or inner_text.startswith(outer_text.rstrip("\\/") + os.sep)


def is_link_entry(st: os.stat_result, is_symlink: bool = False) -> bool:
    """A symbolic link or a Windows junction/mount point (which `is_symlink` does not report)."""
    attributes = getattr(st, "st_file_attributes", 0)
    tag = getattr(st, "st_reparse_tag", 0)
    return is_symlink or stat.S_ISLNK(st.st_mode) or bool(attributes & FILE_ATTRIBUTE_REPARSE_POINT and tag & REPARSE_NAME_SURROGATE)


def validate_root(raw: str, runs_root: Path | None = None) -> Path:
    """The resolved real folder to ingest, or IngestionError. Only an absolute local path the user typed or chose is accepted. Refuses
    drive roots, the user's home folder (and anything that contains it), AETHER's own source, the runs folder (and anything inside or
    around it), system folders, network paths, files, missing folders and links. Reads no file content."""
    def refuse(reason: str, message: str) -> IngestionError:
        return IngestionError("import_path_invalid", message, {"reason": reason})

    if not isinstance(raw, str) or not raw.strip() or len(raw) > 1024 or "\x00" in raw or any(ord(c) < 32 for c in raw):
        raise refuse("invalid", "Enter the full path of a folder on this computer.")
    text = raw.strip().strip('"')
    if text.startswith(("\\\\", "//")):
        raise refuse("network", "Network and device paths are not supported. Choose a folder on this computer.")
    candidate = Path(text)
    if not candidate.is_absolute():
        raise refuse("relative", "Enter the full path of the folder, starting from the drive or root (a relative path is ambiguous).")
    try:
        meta = candidate.lstat()
    except FileNotFoundError:
        raise refuse("not_found", "That folder does not exist.") from None
    except OSError:
        raise refuse("unreadable", "That folder could not be opened.") from None
    if is_link_entry(meta):
        raise refuse("is_link", "That path is a link or junction. Choose the real folder instead; links are never followed.")
    if not stat.S_ISDIR(meta.st_mode):
        raise refuse("not_a_directory", "That path is a file. Choose the folder that contains the project.")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        raise refuse("unreadable", "That folder could not be opened.") from None
    if resolved.parent == resolved:
        raise refuse("filesystem_root", "A whole drive cannot be imported. Choose the project's own folder.")
    for place in forbidden_locations(runs_root):
        if _within(place, resolved):   # the folder is, or contains, home / AETHER / the runs folder
            raise refuse("forbidden_location", "That folder is your home folder, AETHER's own folder, or AETHER's runs folder (or contains one), so it cannot be imported.")
        if place != Path.home().resolve() and _within(resolved, place):
            raise refuse("forbidden_location", "That folder is inside AETHER's own folder or its runs folder, so it cannot be imported.")
    lowered = str(resolved).replace("\\", "/").lower()
    if any(_within(resolved, system) or _within(system, resolved) for system in _system_dirs()) or \
            any(lowered == p or lowered.startswith(p + "/") for p in _SYSTEM_PREFIXES):
        raise refuse("system_folder", "System folders cannot be imported.")
    return resolved


# ------------------------------------------------------------------ scanning

@dataclass
class FileEntry:
    path: str
    size: int
    sha256: str
    lines: int

    def to_dict(self) -> dict:
        return {"path": self.path, "size": self.size, "sha256": self.sha256, "lines": self.lines}


@dataclass
class Excluded:
    path: str
    reason: str
    size: int | None = None
    is_dir: bool = False


@dataclass
class ScanResult:
    label: str
    source_hash: str
    files: list[FileEntry] = field(default_factory=list)
    contents: dict = field(default_factory=dict)          # path -> bytes (in memory only; never serialised)
    excluded: list[Excluded] = field(default_factory=list)   # at most MAX_LISTED_EXCLUDED are kept
    excluded_counts: Counter = field(default_factory=Counter)      # files (and links) not included, by reason
    excluded_dir_counts: Counter = field(default_factory=Counter)  # folders not entered, by reason
    skipped_dirs: Counter = field(default_factory=Counter)
    unsupported: Counter = field(default_factory=Counter)
    violations: list[dict] = field(default_factory=list)
    total_bytes: int = 0
    entries_seen: int = 0
    markers: list[str] = field(default_factory=list)
    is_git: bool = False

    @property
    def stopped(self) -> bool:
        return bool(self.violations)

    @property
    def source_file_count(self) -> int:
        return sum(1 for f in self.files if inspection.is_code(f.path))

    @property
    def project_root_ok(self) -> bool:
        return bool(self.markers) or self.source_file_count >= MIN_SOURCE_FILES

    def exclude(self, path: str, reason: str, size: int | None = None, is_dir: bool = False) -> None:
        (self.excluded_dir_counts if is_dir else self.excluded_counts)[reason] += 1
        if len(self.excluded) < MAX_LISTED_EXCLUDED:
            self.excluded.append(Excluded(path, reason, size, is_dir))

    def manifest_hash(self) -> str:
        digest = hashlib.sha256()
        for entry in sorted(self.files, key=lambda f: f.path):
            digest.update(f"{entry.path}\0{entry.size}\0{entry.sha256}\n".encode("utf-8"))
        return digest.hexdigest()


class MemoryReader:
    """The reader interface (see inspection.summarise) over files held in memory: used for the preview, before anything is stored."""

    def __init__(self, scan: ScanResult):
        self._scan = scan
        self._index = {f.path: f for f in scan.files}

    def paths(self) -> list[str]:
        return [f.path for f in self._scan.files]

    def size(self, path: str) -> int:
        return self._index[path].size

    def lines(self, path: str) -> int:
        return self._index[path].lines

    def read_text(self, path: str) -> str:
        return self._scan.contents[path].decode("utf-8-sig", errors="replace")


def _source_hash(root: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(root)).encode("utf-8", "replace")).hexdigest()[:16]


def _read_regular_file(path: str, limit: int) -> bytes | None:
    """Read at most limit+1 bytes from a regular file, never following a link and never blocking on a pipe. None if it is not a
    regular file. The caller compares the length with the limit."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        return handle.read(limit + 1)


def scan(root: Path, limits: Limits | None = None, *, clock=time.monotonic) -> ScanResult:
    """Read the folder (already validated by `validate_root`) and decide, file by file, what a snapshot would hold. Writes nothing
    and executes nothing; the folder is never modified."""
    limits = limits or default_limits()
    result = ScanResult(label=(root.name or "folder")[:60], source_hash=_source_hash(root))
    root_norm = os.path.normcase(os.path.realpath(root))
    excluded_dirs = {n.lower() for n in EXCLUDED_DIRS | set(limits.extra_excluded_dirs)}
    deadline = clock() + SCAN_SECONDS
    stack: list[tuple[str, str, int]] = [(str(root), "", 0)]   # (absolute directory, relative directory, depth)

    def violate(code: str, message: str, found: int, limit: int) -> None:
        result.violations.append({"code": code, "message": message, "found": found, "limit": limit})

    while stack and not result.stopped:
        directory, relative_dir, depth = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda e: e.name.lower())
        except OSError:
            result.exclude(relative_dir or ".", "unreadable", is_dir=True)
            continue
        subdirectories = []
        for entry in entries:
            name = entry.name
            relative = f"{relative_dir}/{name}" if relative_dir else name
            result.entries_seen += 1
            if result.entries_seen > MAX_ENTRIES:
                violate("too_many_entries", f"The folder holds more than {MAX_ENTRIES:,} files and folders (outside the skipped ones).", result.entries_seen, MAX_ENTRIES)
                break
            if clock() > deadline:
                violate("scan_too_slow", f"Reading the folder took longer than {SCAN_SECONDS} seconds.", result.entries_seen, MAX_ENTRIES)
                break
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                result.exclude(relative, "unreadable", is_dir=entry.is_dir(follow_symlinks=False))
                continue
            if is_link_entry(st, entry.is_symlink()):
                result.exclude(relative, "link", is_dir=entry.is_dir(follow_symlinks=False))
                continue
            lowered = name.lower()
            if stat.S_ISDIR(st.st_mode):
                if depth == 0 and lowered == ".git":
                    result.is_git = True
                    result.markers.append(".git")
                if lowered in SENSITIVE_DIRS:
                    result.exclude(relative, "sensitive", is_dir=True)
                elif lowered in excluded_dirs or lowered.endswith(".egg-info"):
                    result.skipped_dirs[name] += 1
                    result.exclude(relative, "directory", is_dir=True)
                elif unsafe_name(name):
                    result.exclude(relative, "unsafe_name", is_dir=True)
                elif depth + 1 > MAX_DEPTH:
                    result.exclude(relative, "too_deep", is_dir=True)
                else:
                    subdirectories.append((os.path.join(directory, name), relative, depth + 1))
                continue
            if not stat.S_ISREG(st.st_mode):
                result.exclude(relative, "special")
                continue
            if depth == 0 and (lowered in ROOT_MARKERS or lowered.endswith((".sln", ".csproj", ".gemspec"))):
                result.markers.append(name)
            if sensitive_name(name):
                result.exclude(relative, "sensitive", st.st_size)
                continue
            absolute = os.path.join(directory, name)
            if unsafe_name(name):
                result.exclude(relative, "unsafe_name", st.st_size)
                continue
            if len(absolute) > MAX_PATH_CHARS:
                result.exclude(relative, "path_too_long", st.st_size)
                continue
            if getattr(st, "st_file_attributes", 0) & PLACEHOLDER_ATTRIBUTES:
                result.exclude(relative, "cloud_placeholder", st.st_size)   # opening it would make the cloud service download it
                continue
            if st.st_size > limits.max_file_bytes:
                result.exclude(relative, "too_large", st.st_size)
                continue
            if len(result.files) >= limits.max_files:
                violate("too_many_files", f"The folder holds more than {limits.max_files:,} files that would be included.", limits.max_files + 1, limits.max_files)
                break
            if result.total_bytes + st.st_size > limits.max_total_bytes:
                violate("total_too_large", f"The included files add up to more than {limits.max_total_bytes // (1024 * 1024)} MB.",
                        result.total_bytes + st.st_size, limits.max_total_bytes)
                break
            real = os.path.normcase(os.path.realpath(absolute))
            if not real.startswith(root_norm.rstrip("\\/") + os.sep):   # a link somewhere in the path led outside the folder
                result.exclude(relative, "link", st.st_size)
                continue
            try:
                data = _read_regular_file(absolute, limits.max_file_bytes)
            except OSError:
                result.exclude(relative, "unreadable", st.st_size)
                continue
            if data is None:
                result.exclude(relative, "special", st.st_size)
                continue
            if len(data) > limits.max_file_bytes or len(data) != st.st_size:
                result.exclude(relative, "changed" if len(data) <= limits.max_file_bytes else "too_large", len(data))
                continue
            if b"\x00" in data[:BINARY_PROBE]:
                result.exclude(relative, "binary", len(data))
                continue
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                result.exclude(relative, "binary", len(data))
                continue
            if inspection.find_secret(text) is not None:
                result.exclude(relative, "secret_content", len(data))   # the kind of secret is deliberately not recorded
                continue
            if inspection.language_of(relative) is None:
                result.unsupported[PurePosixPath(name).suffix.lower() or lowered] += 1
            line_count = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
            result.files.append(FileEntry(relative, len(data), hashlib.sha256(data).hexdigest(), line_count))
            result.contents[relative] = data
            result.total_bytes += len(data)
        stack.extend(reversed(subdirectories))   # sorted, depth-first
    result.files.sort(key=lambda f: f.path)
    return result


def describe_limits_note(limits: Limits) -> str:
    return (f"Limits applied: {limits.max_files:,} files, {limits.max_file_bytes // 1024} KB per file, {limits.max_total_bytes // (1024 * 1024)} MB in total.")


# ------------------------------------------------------------------ preview tokens (the user's acceptance is bound to what was previewed)

class PreviewTokens:
    """Single-use, short-lived, in-memory tokens. A token exists only if this server previewed that exact folder with those limits;
    accepting needs it, and the fresh scan must produce the same manifest, so a folder that changed after the preview is refused."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._issued: dict[str, tuple[str, str, tuple, float]] = {}

    def issue(self, scan_result: ScanResult, limits: Limits) -> str:
        token = secrets.token_urlsafe(24)
        with self._lock:
            cutoff = time.monotonic() - TOKEN_SECONDS
            for key in [k for k, v in self._issued.items() if v[3] < cutoff]:
                del self._issued[key]
            while len(self._issued) >= MAX_TOKENS:
                del self._issued[min(self._issued, key=lambda k: self._issued[k][3])]
            self._issued[token] = (scan_result.source_hash, scan_result.manifest_hash(), tuple(sorted(limits.to_dict().items(), key=str)), time.monotonic())
        return token

    def redeem(self, token: str, scan_result: ScanResult, limits: Limits) -> None:
        """Consume the token, or raise IngestionError: unknown/expired (preview first) or the folder changed since the preview."""
        with self._lock:
            entry = self._issued.pop(token, None) if isinstance(token, str) else None
        if entry is None or time.monotonic() - entry[3] > TOKEN_SECONDS:
            raise IngestionError("preview_required", "Look at the folder's preview first, then accept it. (A preview expires after 30 minutes or when AETHER restarts.)")
        if entry[0] != scan_result.source_hash or entry[2] != tuple(sorted(limits.to_dict().items(), key=str)):
            raise IngestionError("preview_required", "That preview was for a different folder or different limits. Preview the folder again.")
        if entry[1] != scan_result.manifest_hash():
            raise IngestionError("import_changed", "The folder changed after it was previewed. Preview it again to see what a snapshot would hold now.", status=409)


TOKENS = PreviewTokens()
_INGEST_LOCK = threading.Lock()


class IngestionSlot:
    """One ingestion (preview or accept) at a time: scanning reads up to 200 MB and holds it in memory. A second request is refused."""

    def __enter__(self):
        if not _INGEST_LOCK.acquire(blocking=False):
            raise IngestionError("ingestion_busy", "Another folder is being read right now. Try again in a moment.", status=409)
        return self

    def __exit__(self, *exc):
        _INGEST_LOCK.release()


# ------------------------------------------------------------------ the snapshot store

def _readonly(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IREAD)
    except OSError:
        pass


def _force_remove(function, path, _info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError:
        pass


def _remove_tree(path: Path) -> None:
    """Delete a folder tree that may hold read-only files (a snapshot's files are read-only). Our own folders only."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:
        shutil.rmtree(path, onerror=_force_remove)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SnapshotReader:
    """The only way later analysis reads a project: files named in the manifest, hash-checked on every read. A path that is not in the
    manifest cannot be read (no path is ever built from caller input), so traversal and symlink tricks have nothing to act on."""

    def __init__(self, base: Path, manifest: dict, verify: bool = True):
        self._base = Path(base)
        self._files = {f["path"]: f for f in manifest.get("files", [])}
        self.snapshot_id = manifest.get("snapshot_id", "")
        self._verify = verify

    def paths(self) -> list[str]:
        return list(self._files)

    def size(self, path: str) -> int:
        return self._entry(path)["size"]

    def lines(self, path: str) -> int:
        return self._entry(path).get("lines", 0)

    def _entry(self, path: str) -> dict:
        try:
            return self._files[path]
        except (KeyError, TypeError):
            raise SnapshotError("That file is not part of the snapshot.") from None

    def read_bytes(self, path: str) -> bytes:
        entry = self._entry(path)
        try:
            data = (self._base / FILES_DIR / PurePosixPath(entry["path"])).read_bytes()
        except OSError as error:
            raise SnapshotTampered("A snapshot file is missing or unreadable.") from error
        if self._verify and (len(data) != entry["size"] or sha256_hex(data) != entry["sha256"]):
            raise SnapshotTampered("A snapshot file no longer matches its recorded hash.")
        return data

    def read_text(self, path: str) -> str:
        return self.read_bytes(path).decode("utf-8-sig", errors="replace")


def summarise_scan(reader, scan_result: ScanResult, limits: Limits) -> dict:
    """The summary of what the reader holds, told what the scan left out (so it can say its picture is partial). Used for the preview (reader over
    memory) and for the stored snapshot (reader over the stored copy): the same function, so the two cannot drift apart."""
    not_read = Counter(scan_result.excluded_counts)
    not_read.update({k: v for k, v in scan_result.excluded_dir_counts.items() if k != "directory"})   # links, deep or unsafe folders count too
    return inspection.summarise(
        reader, excluded_counts=dict(not_read), skipped_dirs=dict(scan_result.skipped_dirs), limits_note=describe_limits_note(limits), max_file_bytes=limits.max_file_bytes,
        excluded_notable=[(e.path, e.reason) for e in scan_result.excluded if not e.is_dir and PurePosixPath(e.path).name.lower() in inspection.NOTABLE_NAMES])


class SnapshotStore:
    """`<runs>/projects/<project id>/snapshots/<snapshot id>/{manifest.json, summary.json, files/...}`."""

    def __init__(self, projects_root: Path):
        self.projects_root = Path(projects_root)

    def _dir(self, project_id: str, snapshot_id: str | None = None) -> Path:
        if not str(project_id).isalnum() or (snapshot_id is not None and not str(snapshot_id).isalnum()):
            raise SnapshotError("Invalid project or snapshot id.")
        base = self.projects_root / project_id / SNAPSHOTS_DIR
        return base if snapshot_id is None else base / snapshot_id

    def create(self, project_id: str, scan_result: ScanResult, limits: Limits) -> dict:
        """Write the snapshot (atomically: a temporary folder renamed into place) and return its manifest. The summary is computed from
        the stored copy, after every file was re-read and checked against its hash."""
        snapshot_id = "s" + uuid.uuid4().hex[:11]
        base = self._dir(project_id)
        final, temporary = base / snapshot_id, base / f".tmp-{snapshot_id}"
        try:
            (temporary / FILES_DIR).mkdir(parents=True)
            for entry in scan_result.files:
                target = temporary / FILES_DIR / PurePosixPath(entry.path)
                target.parent.mkdir(parents=True, exist_ok=True)
                data = scan_result.contents[entry.path]
                with open(target, "xb") as handle:
                    handle.write(data)
                if target.read_bytes() != data:
                    raise SnapshotError("A snapshot file could not be written correctly.")
                _readonly(target)
            manifest = {
                "kind": "snapshot", "snapshot_version": SNAPSHOT_VERSION, "snapshot_id": snapshot_id, "project_id": project_id, "created_at": now(),
                "source_label": scan_result.label, "source_hash": scan_result.source_hash, "limits": limits.to_dict(), "manifest_hash": scan_result.manifest_hash(),
                "files": [f.to_dict() for f in scan_result.files],
                "excluded": {"counts": dict(scan_result.excluded_counts), "directory_counts": dict(scan_result.excluded_dir_counts),
                             "skipped_directories": dict(scan_result.skipped_dirs),
                             "listed": [{"path": e.path, "reason": e.reason, "size": e.size, "is_dir": e.is_dir} for e in scan_result.excluded]},
                "totals": {"files": len(scan_result.files), "bytes": scan_result.total_bytes, "excluded_files": sum(scan_result.excluded_counts.values()),
                           "excluded_directories": sum(scan_result.excluded_dir_counts.values())},
                "markers": scan_result.markers, "git_repository": scan_result.is_git,
            }
            reader = SnapshotReader(temporary, manifest)
            summary = summarise_scan(reader, scan_result, limits)
            manifest["summary_id"] = sha256_hex(json.dumps(summary, sort_keys=True).encode("utf-8"))[:16]
            fileio.write_text_atomic(temporary / SUMMARY_NAME, json.dumps(summary, indent=2))
            fileio.write_text_atomic(temporary / MANIFEST_NAME, json.dumps(manifest, indent=2))
            _readonly(temporary / SUMMARY_NAME)
            _readonly(temporary / MANIFEST_NAME)
            os.replace(temporary, final)
        except BaseException:
            _remove_tree(temporary)
            raise
        return manifest

    def remove(self, project_id: str, snapshot_id: str) -> None:
        _remove_tree(self._dir(project_id, snapshot_id))

    def load_manifest(self, project_id: str, snapshot_id: str) -> dict:
        try:
            manifest = json.loads((self._dir(project_id, snapshot_id) / MANIFEST_NAME).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SnapshotNotFound("There is no such snapshot.") from None
        except (OSError, ValueError) as error:
            raise SnapshotError("The snapshot's manifest is damaged.") from error
        if not isinstance(manifest, dict) or manifest.get("snapshot_id") != snapshot_id or not isinstance(manifest.get("files"), list):
            raise SnapshotError("The snapshot's manifest is damaged.")
        if manifest.get("project_id") != project_id:   # project isolation: a snapshot folder copied under another project is refused, never read
            raise SnapshotError("This snapshot does not belong to the requested project.")
        return manifest

    def load_summary(self, project_id: str, snapshot_id: str) -> dict:
        try:
            summary = json.loads((self._dir(project_id, snapshot_id) / SUMMARY_NAME).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SnapshotNotFound("There is no such snapshot.") from None
        except (OSError, ValueError) as error:
            raise SnapshotError("The snapshot's summary is damaged.") from error
        if not isinstance(summary, dict):
            raise SnapshotError("The snapshot's summary is damaged.")
        return summary

    def reader(self, project_id: str, snapshot_id: str, verify: bool = True) -> SnapshotReader:
        return SnapshotReader(self._dir(project_id, snapshot_id), self.load_manifest(project_id, snapshot_id), verify)

    def verify(self, project_id: str, snapshot_id: str) -> dict:
        """Re-hash every file against the manifest. {"checked", "ok", "problems": [...]}; a missing, changed or unlisted file is a problem."""
        manifest = self.load_manifest(project_id, snapshot_id)
        base = self._dir(project_id, snapshot_id) / FILES_DIR
        problems = []
        listed = set()
        for entry in manifest["files"]:
            listed.add(entry["path"])
            try:
                data = (base / PurePosixPath(entry["path"])).read_bytes()
            except OSError:
                problems.append({"path": entry["path"], "problem": "missing"})
                continue
            if len(data) != entry["size"] or sha256_hex(data) != entry["sha256"]:
                problems.append({"path": entry["path"], "problem": "changed"})
        if base.is_dir():
            for found in base.rglob("*"):
                if found.is_file() and found.relative_to(base).as_posix() not in listed:
                    problems.append({"path": found.relative_to(base).as_posix(), "problem": "not in the manifest"})
        return {"checked": len(manifest["files"]), "ok": not problems, "problems": problems[:50]}

    def list_ids(self, project_id: str) -> list[str]:
        base = self._dir(project_id)
        return sorted(p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")) if base.is_dir() else []


# ------------------------------------------------------------------ accepting a previewed folder

def folder_name(label: str) -> str:
    """A display name from a folder name ("shipment-tracking_api" -> "Shipment Tracking Api"), at most 4 words."""
    words = [w for w in re.split(r"[\s._\-]+", label) if w][:4]
    return " ".join(w[:1].upper() + w[1:] for w in words)[:60] or "Imported Project"


def clean_name(raw: str) -> str:
    text = "".join(ch for ch in raw if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co"))
    return " ".join(text.split())[:60]


def accept_import(runs_root: Path, root: Path, limits: Limits, token: str, *, name: str | None = None, project_id: str | None = None):
    """Make the snapshot the user accepted. Re-scans the folder, redeems the preview token (which proves the user previewed exactly this
    content), refuses limit violations and non-project folders, writes the snapshot, then records it on a new (or the named) project.
    Returns (project, manifest, summary, created). Nothing in `root` is modified; on any failure nothing is left behind."""
    from aether.projects import NAME_INFERRED, NAME_USER, Project, ProjectStore, short_title

    result = scan(root, limits)
    if result.violations:
        raise IngestionError("import_limits_exceeded", "This folder is over the import limits, so no snapshot was made. Narrow the folder or raise a limit.",
                             {"violations": result.violations, "limits": limits.to_dict()})
    if not result.project_root_ok:
        raise IngestionError("not_a_project_root", "This does not look like a project folder (no project file such as package.json or pyproject.toml, "
                             "and fewer than 3 source files). Choose the folder that contains the project.", {"top_level_files": len(result.files)})
    TOKENS.redeem(token, result, limits)
    projects = ProjectStore(runs_root)
    store = SnapshotStore(projects.root)
    existing = projects.load(project_id) if project_id else None   # ProjectNotFound / ProjectUnreadable propagate (404 / 422)
    if existing is not None and existing.origin != "imported":
        raise IngestionError("project_not_importable", "That project was started by AETHER, not from a folder, so a folder snapshot cannot be added to it. "
                             "Import the folder as its own project.")
    if existing is not None:
        project = existing
    else:
        given = clean_name(name) if name else ""
        stamp = now()
        project = Project(project_id=uuid.uuid4().hex[:12], name=projects.unique_name(given or folder_name(result.label)), created_at=stamp,
                          updated_at=stamp, name_source=NAME_USER if given else NAME_INFERRED, origin="imported")
    manifest = store.create(project.project_id, result, limits)
    try:
        summary = store.load_summary(project.project_id, manifest["snapshot_id"])
        purpose = summary.get("purpose", {}).get("text") or "Imported " + (summary["project_types"][0]["name"] if summary.get("project_types") else "project")
        if existing is None:
            project.description = short_title(purpose)
        info = {"source_label": result.label, "source_hash": result.source_hash, "snapshot_id": manifest["snapshot_id"], "imported_at": manifest["created_at"],
                "file_count": len(result.files), "bytes": result.total_bytes, "excluded_files": manifest["totals"]["excluded_files"],
                "manifest_hash": manifest["manifest_hash"], "keywords": summary.get("keywords", [])}
        saved = projects.commit_import(project, manifest["snapshot_id"], info)
    except BaseException:
        store.remove(project.project_id, manifest["snapshot_id"])
        if existing is None:
            try:
                (projects.project_dir(project.project_id) / SNAPSHOTS_DIR).rmdir()
            except OSError:
                pass
        raise
    return saved, manifest, summary, existing is None
