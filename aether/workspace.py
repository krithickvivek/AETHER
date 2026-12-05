"""Workspace: the only way agents may write project files.

Every file goes into one run's own folder. Paths that are absolute, climb out with "..",
or resolve outside the folder are refused, as are unexpected file types, oversized files
and too many files. Nothing here runs code.
"""

import hashlib
import unicodedata
from pathlib import Path, PurePosixPath, PureWindowsPath

from aether.context import FileRecord

ALLOWED_SUFFIXES = {".py", ".md", ".txt", ".html", ".css", ".json", ".sql"}
MAX_FILE_BYTES = 100_000
MAX_FILES = 50


class WorkspaceError(ValueError):
    """A file operation was refused because it is unsafe or over a limit."""


def check_relative_path(relative: str) -> PurePosixPath:
    """Validate a project-relative path without touching the disk (so a plan can be checked before anything is written).
    Raises WorkspaceError for absolute, climbing, empty, NUL-containing or disallowed-type paths."""
    if not isinstance(relative, str) or not relative.strip() or "\0" in relative:
        raise WorkspaceError("A file path must be a non-empty relative path.")
    windows, posix = PureWindowsPath(relative), PurePosixPath(relative.replace("\\", "/"))
    if windows.is_absolute() or windows.drive or windows.root or posix.is_absolute():
        raise WorkspaceError(f"Absolute paths are not allowed: {relative!r}.")
    if ".." in posix.parts:
        raise WorkspaceError(f"Paths may not climb out of the project folder: {relative!r}.")
    if posix.suffix.lower() not in ALLOWED_SUFFIXES:
        raise WorkspaceError(f"File type {posix.suffix or '(none)'!r} is not allowed: {relative!r}.")
    _check_names(relative, posix)
    return posix


# Windows treats these names (with any extension) as devices: writing "con.py" or "nul.txt" would not create a file.
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)), *(f"LPT{n}" for n in range(1, 10))}
MAX_COMPONENT_CHARS, MAX_PATH_CHARS, MAX_DEPTH = 100, 200, 10


def _check_names(relative: str, posix: PurePosixPath) -> None:
    """Names that are legal text but unsafe or misleading as file names: invisible or direction-changing characters,
    Windows device names, alternate data streams, trailing dots or spaces, a .git folder, and paths too long to write
    (which would fail halfway through writing a project, after earlier files were already saved)."""
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co") for ch in relative):
        raise WorkspaceError(f"Control or invisible characters are not allowed in a path: {relative!r}.")
    if len(relative) > MAX_PATH_CHARS or len(posix.parts) > MAX_DEPTH or any(len(part) > MAX_COMPONENT_CHARS for part in posix.parts):
        raise WorkspaceError(f"The path is too long or too deep: {relative[:60]!r}.")
    for part in posix.parts:
        if part.split(".")[0].strip().upper() in _RESERVED:
            raise WorkspaceError(f"{part!r} is a reserved device name on Windows: {relative!r}.")
        if ":" in part or part.endswith((".", " ")):
            raise WorkspaceError(f"A path part may not contain ':' or end with a dot or space: {relative!r}.")
        if part.lower() == ".git":
            raise WorkspaceError(f"A .git folder is not allowed: {relative!r}.")


class Workspace:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()

    def resolve(self, relative: str) -> Path:
        """The real path for a project-relative path, or WorkspaceError if it is not safe."""
        posix = check_relative_path(relative)
        target = (self.root / posix).resolve()  # also follows any links
        if not target.is_relative_to(self.root):
            raise WorkspaceError(f"Path resolves outside the project folder: {relative!r}.")
        return target

    def write_text(self, relative: str, content: str, author: str) -> FileRecord:
        target = self.resolve(relative)
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise WorkspaceError(f"{relative!r} is {len(data)} bytes (limit {MAX_FILE_BYTES}).")
        if not target.exists() and len(self.list_files()) >= MAX_FILES:
            raise WorkspaceError(f"The project already has the maximum of {MAX_FILES} files.")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_bytes(data)
        temp.replace(target)  # replace in one step so a crash can't leave half a file
        return FileRecord(path=self._relative(target), author=author,
                          sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    def read_text(self, relative: str) -> str:
        return self.resolve(relative).read_text(encoding="utf-8")

    def list_files(self) -> list[str]:
        """Project files as forward-slash paths, sorted."""
        return sorted(self._relative(p) for p in self.root.rglob("*") if p.is_file() and p.suffix != ".tmp")

    def _relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()
