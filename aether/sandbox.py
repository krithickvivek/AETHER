"""Isolated execution for the Tester: the ONLY place in AETHER that may run generated code, and only inside a container.

Design rules (docs/MISSION_3_DESIGN.md section 4), all enforced here rather than trusted to the project's code:

  * Generated code never runs on the host. If no container engine is configured and proven, the runner is "unavailable"
    and nothing is executed. There is no fallback to running on the host.
  * The project is COPIED in as a tar stream on standard input and extracted inside a tmpfs. There are no bind mounts, no
    volumes, no host environment variables, and no sockets or credentials are passed in.
  * No network (`--network none`: the interface does not exist), no capabilities, no privilege escalation, a read-only root
    filesystem, a non-root user, hard limits on memory (swap = memory), CPUs, processes and disk, and a wall-time limit
    enforced twice (inside the container and by the host, which then kills the container).
  * Output is read with a size cap, so a program printing endlessly cannot fill this machine's memory.
  * Only fixed, allow-listed commands can be run; they are never built from project text or model output.
  * The image must already exist locally (`--pull never`) and is named by the owner in AETHER_SANDBOX_IMAGE: nothing is
    downloaded or installed at run time.
  * Before first use the boundary is proven on this machine by a self-test (no network, read-only root, not root, no
    capabilities). If it fails the runner is unavailable.

Enable with AETHER_SANDBOX=docker (or podman) and AETHER_SANDBOX_IMAGE=<local image with Python 3>. The default is off.
Status of this module: the logic is unit-tested with a fake engine; it has NOT been run against a real container engine
on this computer (none is installed), so the self-test has never passed here. See docs/AETHER_3_AGENTS.md.
"""

import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from aether import runcontrol

SANDBOX_CHOICES = ("off", "docker", "podman")
# The only commands the sandbox will run for a project. Never assembled from project text.
ALLOWED_COMMANDS = (
    ("python", "-m", "unittest", "discover", "-s", "tests", "-v"),
    ("python", "-m", "unittest", "discover", "-s", ".", "-p", "test*.py", "-v"),
)
MAX_SNAPSHOT_BYTES = 5_000_000
MAX_SNAPSHOT_FILES = 200


class SandboxError(Exception):
    """The sandbox could not run (bad request, engine failure). Nothing from the project was executed on the host."""


class SandboxUnavailable(SandboxError):
    """No proven isolation is available. The caller must not run the code anywhere else."""


@dataclass(frozen=True)
class SandboxLimits:
    wall_seconds: int = 60
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 64
    disk_mb: int = 64
    output_bytes: int = 200_000


@dataclass
class SandboxResult:
    status: str                  # completed | timeout | killed | error
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    engine: str
    image: str
    limits: dict
    output_truncated: bool = False


class SandboxRunner(ABC):
    name = "sandbox"

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """(usable, reason). Usable only when isolation is configured AND proven; the reason always says why not."""

    @abstractmethod
    def run(self, files: dict[str, bytes], command: tuple[str, ...], limits: SandboxLimits) -> SandboxResult:
        """Run an allow-listed command on a copy of `files` in isolation. Raises SandboxUnavailable if it cannot."""


class UnavailableRunner(SandboxRunner):
    """The default. Executes nothing, ever."""

    name = "none"

    def __init__(self, reason: str = "No sandbox is configured (AETHER_SANDBOX is off)."):
        self.reason = reason

    def available(self) -> tuple[bool, str]:
        return False, self.reason

    def run(self, files, command, limits):
        raise SandboxUnavailable(self.reason)


# --------------------------------------------------------------------------------------- the container runner

# Runs INSIDE the container: reads the tar from stdin, refuses anything but plain relative files, extracts it, then runs the
# command with a time limit and exits with its code (124 = timed out). It is a fixed program, not project text.
_BOOTSTRAP = r"""
import io, json, subprocess, sys, tarfile
command, limit = json.loads(sys.argv[1]), int(sys.argv[2])
data = sys.stdin.buffer.read()
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
    for member in archive.getmembers():
        if not member.isreg() or member.name.startswith("/") or ".." in member.name.split("/"):
            sys.exit(97)
    archive.extractall("/work", filter="data")
try:
    sys.exit(subprocess.run(command, cwd="/work", timeout=limit).returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
"""

# The self-test's own program: it must FAIL to do each forbidden thing, and prints one line per check.
_CANARY = r"""
import os, socket
def refused(action):
    try:
        action(); return False
    except Exception:
        return True
def net():
    socket.create_connection(("1.1.1.1", 53), timeout=3)
def write_root():
    open("/aether_canary", "w").write("x")
def caps():
    return [l for l in open("/proc/self/status") if l.startswith("CapEff:")][0].split()[1]
print("network_blocked", refused(net))
print("root_filesystem_read_only", refused(write_root))
print("not_root", os.getuid() != 0)
print("no_capabilities", caps() == "0000000000000000")
"""

Executor = Callable[[list[str], bytes, float, int], tuple[int | None, bytes, bytes, bool, bool]]


def bounded_process(args: list[str], stdin: bytes, timeout: float, cap: int, cwd: str | None = None,
                    env: dict | None = None, memory_mb: int | None = None) -> tuple[int | None, bytes, bytes, bool, bool]:
    """Run a process with a wall-time limit and a cap on how much output is kept. Returns (exit code, stdout, stderr,
    timed_out, flooded). Past the time limit or the cap the process is killed. Output beyond the cap is discarded as it
    arrives, so memory stays bounded however much the program prints."""
    process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
                               preexec_fn=_posix_limits(memory_mb) if memory_mb and os.name != "nt" else None)
    job = _windows_job(process, memory_mb) if memory_mb and os.name == "nt" else None
    out, err, flood = bytearray(), bytearray(), threading.Event()

    def pump(stream, sink):
        while True:
            chunk = stream.read(8192)
            if not chunk:
                return
            if len(sink) < cap:
                sink.extend(chunk[: cap - len(sink)])
            if len(sink) >= cap:
                flood.set()

    def feed():
        try:
            process.stdin.write(stdin)
        except OSError:
            pass
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    threads = [threading.Thread(target=pump, args=(process.stdout, out), daemon=True),
               threading.Thread(target=pump, args=(process.stderr, err), daemon=True),
               threading.Thread(target=feed, daemon=True)]
    for thread in threads:
        thread.start()
    deadline, timed_out, stopped = time.monotonic() + timeout, False, False
    while process.poll() is None:
        if runcontrol.cancelled():   # the person pressed Stop: end the process now; the caller sees a killed process with no exit code and discards the result
            stopped = True
            process.kill()
            break
        if flood.is_set():
            process.kill()
            break
        if time.monotonic() > deadline:
            timed_out = True
            process.kill()
            break
        time.sleep(0.02)
    process.wait()
    for thread in threads:
        thread.join(timeout=2)
    for stream in (process.stdout, process.stderr):
        stream.close()
    if job is not None:
        job()   # closing the job object also ends anything the process left behind
    return (None if stopped else process.returncode), bytes(out), bytes(err), timed_out, flood.is_set()


def _posix_limits(memory_mb: int):
    """A function for Popen's preexec_fn: address-space, process-count and file-size limits for the child (POSIX only; not exercised on this Windows computer)."""
    def apply():
        import resource
        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
    return apply


def _windows_job(process, memory_mb: int):
    """Put the process in a Windows job object that caps its memory and the number of processes and kills everything when closed.
    Returns a function that closes the job, or None if the job could not be set up (the caller still has the in-process guard)."""
    try:
        import ctypes
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in ("a", "b", "c", "d", "e", "f")]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = Extended()
        info.Basic.LimitFlags = 0x100 | 0x8 | 0x2000   # process memory limit, active-process limit, kill everything when the job closes
        info.Basic.ActiveProcessLimit = 16
        info.ProcessMemoryLimit = memory_mb * 1024 * 1024
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)) or \
                not kernel.AssignProcessToJobObject(handle, int(process._handle)):
            kernel.CloseHandle(handle)
            return None
        return lambda: kernel.CloseHandle(handle)
    except (OSError, AttributeError, ValueError):
        return None


def snapshot_tar(files: dict[str, bytes]) -> bytes:
    """The project as a tar of plain files (no links, no devices, fixed owner and mode), size-capped."""
    if len(files) > MAX_SNAPSHOT_FILES or sum(len(v) for v in files.values()) > MAX_SNAPSHOT_BYTES:
        raise SandboxError("The project is too large to copy into the sandbox.")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for path, data in sorted(files.items()):
            if path.startswith("/") or ".." in path.split("/") or "\\" in path or "\0" in path:
                raise SandboxError(f"Refusing to copy an unsafe path into the sandbox: {path!r}.")
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.uid, info.gid, info.uname, info.gname, info.mtime = len(data), 0o644, 65534, 65534, "", "", 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class ContainerRunner(SandboxRunner):
    """Runs the allow-listed command in a throw-away Docker or Podman container with every restriction listed above."""

    def __init__(self, engine: str, image: str, execute: Executor = bounded_process, which: Callable[[str], str | None] = shutil.which):
        if engine not in ("docker", "podman"):
            raise ValueError("engine must be 'docker' or 'podman'.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@\-]{0,200}", image or ""):
            raise ValueError("The sandbox image name is not valid.")
        self.engine, self.image, self._execute, self._which = engine, image, execute, which
        self.name = f"{engine}:{image}"
        self._proven: tuple[bool, str] | None = None
        self.self_test_output = ""

    # the exact command line, built in one place so tests can inspect every flag
    def build_args(self, name: str, command: tuple[str, ...] | list[str], limits: SandboxLimits, entry: str = _BOOTSTRAP) -> list[str]:
        memory = f"{limits.memory_mb}m"
        return [
            self.engine, "run", "--rm", "-i", "--name", name, "--pull", "never",
            "--network", "none",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", "65534:65534",
            "--memory", memory, "--memory-swap", memory, "--cpus", str(limits.cpus), "--pids-limit", str(limits.pids),
            "--tmpfs", f"/work:rw,exec,nosuid,size={limits.disk_mb}m,uid=65534,gid=65534",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp",
            "--workdir", "/work", "--entrypoint", "python",
            self.image, "-I", "-c", entry, json.dumps(list(command)), str(limits.wall_seconds),
        ]

    def _binary(self) -> str | None:
        return self._which(self.engine)

    def available(self) -> tuple[bool, str]:
        if self._proven is not None:
            return self._proven
        if self._binary() is None:
            return False, f"{self.engine} is not installed on this computer."
        try:
            code, _, err, timed_out, _ = self._execute([self.engine, "image", "inspect", self.image], b"", 20, 20_000)
        except OSError as error:
            return False, f"{self.engine} could not be started: {error}"
        if timed_out or code != 0:
            return False, f"The sandbox image {self.image!r} is not available locally (it is never downloaded automatically)."
        ok, report = self.self_test()
        self._proven = (ok, "The sandbox self-test passed." if ok else f"The sandbox self-test failed: {report}")
        return self._proven

    def self_test(self) -> tuple[bool, str]:
        """Proves on THIS machine that the boundary holds before any project code runs. Uses a fixed program only."""
        limits = SandboxLimits(wall_seconds=30, memory_mb=128, pids=32, disk_mb=8, output_bytes=10_000)
        name = f"aether-selftest-{uuid.uuid4().hex[:10]}"
        args = self.build_args(name, ("python", "-I", "-c", _CANARY), limits)
        try:
            code, out, err, timed_out, _ = self._execute(args, snapshot_tar({}), 60, limits.output_bytes)
        except OSError as error:
            return False, str(error)
        self.self_test_output = out.decode("utf-8", "replace")
        expected = {"network_blocked", "root_filesystem_read_only", "not_root", "no_capabilities"}
        passed = {line.split()[0] for line in self.self_test_output.splitlines() if line.strip().endswith("True")}
        if timed_out or code != 0 or passed != expected:
            return False, f"expected checks {sorted(expected)}, got {sorted(passed)} (exit {code})"
        return True, "ok"

    def run(self, files: dict[str, bytes], command: tuple[str, ...], limits: SandboxLimits = SandboxLimits()) -> SandboxResult:
        if tuple(command) not in ALLOWED_COMMANDS:
            raise SandboxError("That command is not on the sandbox's allow-list.")
        usable, reason = self.available()
        if not usable:
            raise SandboxUnavailable(reason)
        name = f"aether-run-{uuid.uuid4().hex[:12]}"
        args = self.build_args(name, command, limits)
        started = time.monotonic()
        try:
            code, out, err, timed_out, flooded = self._execute(args, snapshot_tar(files), limits.wall_seconds + 15, limits.output_bytes)
        finally:
            self._cleanup(name)
        duration = round(time.monotonic() - started, 3)
        if timed_out or code == 124:
            status = "timeout"
        elif flooded or code is None or code < 0 or code == 137:
            status = "killed"
        elif code in (125, 126, 127):
            status = "error"
        else:
            status = "completed"
        return SandboxResult(status, code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), duration,
                             self.engine, self.image, asdict(limits), output_truncated=flooded)

    def _cleanup(self, name: str) -> None:
        """Make sure the container is gone, whatever happened. Best effort: --rm already removes a normal exit."""
        try:
            self._execute([self.engine, "rm", "-f", name], b"", 20, 10_000)
        except OSError:
            pass


# --------------------------------------------------------------------------------------- the restricted-process runner

ENGINEERING_TESTS_ENV = "AETHER_ENGINEERING_TESTS"
RESTRICTED_PROCESS = "restricted-process"

_GUARD = r"""
# Runs INSIDE the test process before any project code. A guard against ACCIDENTS and naive misuse, not a security boundary:
# native code (a compiled extension) is outside what an audit hook can see. It refuses network use, new processes, and file
# access outside the temporary copy of the project and the Python installation.
import os, sys, threading
_cfg = {k: os.environ.pop(k, "") for k in ("AETHER_GUARD_READ", "AETHER_GUARD_WRITE")}
_n = lambda p: os.path.normcase(os.path.realpath(os.path.abspath(p)))
_read = tuple(_n(p) for p in _cfg["AETHER_GUARD_READ"].split("|") if p)
_write = tuple(_n(p) for p in _cfg["AETHER_GUARD_WRITE"].split("|") if p)
_busy = threading.local()
_NET = {"socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr",
        "socket.getnameinfo", "socket.gethostbyname_ex", "socket.listen"}
_PROC = {"subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty", "os.startfile", "webbrowser.open",
         "os.kill", "os.killpg", "signal.pthread_kill", "os.symlink", "os.link", "os.chown", "os.chroot"}
_MUTATE = {"os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.truncate", "os.utime", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
           "shutil.copytree", "shutil.rmtree", "shutil.move", "shutil.unpack_archive", "os.setxattr", "os.removexattr", "tempfile.mkstemp", "tempfile.mkdtemp"}
_LIST = {"os.listdir", "os.scandir", "glob.glob", "os.walk"}
_NATIVE = {"ctypes", "_ctypes", "cffi", "_cffi_backend"}
def _inside(p, roots):
    return any(p == r or p.startswith(r + os.sep) for r in roots)
def _paths(args):
    return [os.fspath(a) for a in args if isinstance(a, (str, bytes, os.PathLike)) and not isinstance(a, bool)]
def _hook(event, args):
    if getattr(_busy, "on", False):
        return
    _busy.on = True
    try:
        if event == "open":
            path, mode, flags = args
            if path is None or isinstance(path, int):
                return
            p = _n(os.fsdecode(path))
            writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC)) if isinstance(flags, int) else any(c in str(mode) for c in "wax+")
            if not _inside(p, _write if writing else _read + _write):
                raise PermissionError("AETHER test guard: " + ("writing" if writing else "reading") + " outside the project copy is not allowed")
        elif event in _LIST:
            if args and isinstance(args[0], (str, bytes, os.PathLike)) and not _inside(_n(os.fsdecode(os.fspath(args[0]))), _read + _write):
                raise PermissionError("AETHER test guard: listing a folder outside the project copy is not allowed")
        elif event in _MUTATE:
            for p in _paths(args):
                if not _inside(_n(os.fsdecode(p)), _write):
                    raise PermissionError("AETHER test guard: changing files outside the project copy is not allowed")
        elif event == "os.chdir":
            if args and not _inside(_n(os.fsdecode(os.fspath(args[0]))), _read + _write):
                raise PermissionError("AETHER test guard: leaving the project copy is not allowed")
        elif event in _NET or event.startswith(("urllib.", "http.client.", "ftplib.", "smtplib.")):
            raise PermissionError("AETHER test guard: network access is not allowed")
        elif event in _PROC:
            raise PermissionError("AETHER test guard: starting or signalling processes is not allowed")
        elif event.startswith("ctypes."):
            raise PermissionError("AETHER test guard: native code is not allowed")
        elif event == "import" and args and args[0] in _NATIVE:
            raise ImportError("AETHER test guard: native-code modules are not allowed")
    finally:
        _busy.on = False
sys.addaudithook(_hook)
import runpy
sys.path.insert(0, os.getcwd())
module, rest = sys.argv[1], sys.argv[2:]
sys.argv = [module] + rest
runpy.run_module(module, run_name="__main__", alter_sys=True)
"""




class RestrictedProcessRunner(SandboxRunner):
    """Runs the allow-listed test command in a throw-away copy of the project, in a separate process on THIS computer.

    This is NOT container isolation, and it is never chosen by AETHER_SANDBOX or by default: the owner opts in with
    AETHER_ENGINEERING_TESTS=restricted-process, and every report that used it says so. What it does restrict: only the two
    allow-listed `unittest` commands; a fresh temporary folder that holds only the copied files (never the original folder or the
    runs folder); a scrubbed environment (no secrets, no user profile, a temporary HOME); Python started without PYTHON* variables or user site-packages and with no bytecode
    files; a wall-time limit and an output cap, after which the process is killed. What it does NOT restrict: network access,
    the rest of the file system the process could reach by absolute path, and memory. Code that is hostile can therefore do
    harm here; a container engine is the proper boundary and is preferred whenever one is configured.

    On top of that the test process starts under a guard (`_GUARD`): an audit hook that refuses network use, new processes, native-code
    modules, and any file access outside the temporary copy of the project and the Python installation, plus (on Windows) a job object that
    caps memory and the number of processes. The guard stops accidents and naive misuse; it is NOT a security boundary (compiled code
    can bypass an audit hook), which is why this is still not called container isolation."""

    name = "restricted-process"
    isolation = "process"

    def __init__(self, execute: Callable[..., tuple[int | None, bytes, bytes, bool, bool]] = bounded_process):
        self._execute = execute
        self._limits_memory = execute is bounded_process   # a stand-in (tests) is called with the plain arguments only

    def available(self) -> tuple[bool, str]:
        return True, ("The owner enabled restricted local test runs (AETHER_ENGINEERING_TESTS=restricted-process). "
                      "They run in a separate process without container isolation.")

    @staticmethod
    def _environment(home: str) -> dict:
        keep = {name: os.environ[name] for name in ("SystemRoot", "SYSTEMROOT", "PATHEXT", "COMSPEC") if name in os.environ}
        return {**keep, "PATH": "", "HOME": home, "USERPROFILE": home, "TEMP": home, "TMP": home, "TMPDIR": home,
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

    def run(self, files: dict[str, bytes], command: tuple[str, ...], limits: SandboxLimits = SandboxLimits()) -> SandboxResult:
        import sys
        import tempfile
        if tuple(command) not in ALLOWED_COMMANDS:
            raise SandboxError("That command is not on the sandbox's allow-list.")
        if len(files) > MAX_SNAPSHOT_FILES or sum(len(v) for v in files.values()) > MAX_SNAPSHOT_BYTES:
            raise SandboxError("The project is too large to copy into the sandbox.")
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="aether-test-") as folder:
            base = Path(folder).resolve()
            work, home = base / "work", base / "home"
            work.mkdir()
            home.mkdir()
            for path, data in files.items():
                if path.startswith("/") or ".." in path.split("/") or "\\" in path or "\0" in path or ":" in path:
                    raise SandboxError(f"Refusing to copy an unsafe path into the sandbox: {path!r}.")
                target = (work / path).resolve()
                if not target.is_relative_to(work):
                    raise SandboxError(f"Refusing to copy an unsafe path into the sandbox: {path!r}.")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            guard = base / "guard"
            guard.mkdir()
            (guard / "aether_guard.py").write_text(_GUARD, encoding="utf-8")
            # no PYTHON* variables, no user site; the guard installs its audit hook, then runs the allow-listed module with the copy first on sys.path
            args = [sys.executable, "-E", "-s", "-B", "-X", "utf8", str(guard / "aether_guard.py"), *command[2:]]
            environment = {**self._environment(str(home)), "AETHER_GUARD_WRITE": "|".join((str(work), str(home))),
                           "AETHER_GUARD_READ": "|".join(sorted({sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}))}
            extra = {"memory_mb": limits.memory_mb} if self._limits_memory else {}
            code, out, err, timed_out, flooded = self._execute(args, b"", limits.wall_seconds, limits.output_bytes, cwd=str(work), env=environment, **extra)
        duration = round(time.monotonic() - started, 3)
        if timed_out:
            status = "timeout"
        elif flooded or code is None or code < 0:
            status = "killed"
        else:
            status = "completed"
        return SandboxResult(status, code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), duration, self.name, "this computer (not a container)",
                             {**asdict(limits), "isolation": "process", "guard": "audit hook: network, new processes, native code and file access outside the copy are refused",
                              "memory": f"capped at {limits.memory_mb} MB by a job object" if os.name == "nt" else f"capped at {limits.memory_mb} MB by an address-space limit",
                              "boundary": "not a security boundary: compiled code can bypass an audit hook"}, output_truncated=flooded)


def engineering_test_runner() -> SandboxRunner:
    """The runner for an engineering run's tests: a configured and proven container engine if there is one, otherwise the restricted
    local process when the owner switched it on, otherwise nothing (the tests are then reported as not run)."""
    chosen = runner_from_environment()
    if chosen.available()[0]:
        return chosen
    if os.environ.get(ENGINEERING_TESTS_ENV, "").strip().lower() == RESTRICTED_PROCESS:
        return RestrictedProcessRunner()
    return chosen


# --------------------------------------------------------------------------------------- configuration

def sandbox_setting() -> str:
    value = os.environ.get("AETHER_SANDBOX", "off").strip().lower()
    if value not in SANDBOX_CHOICES:
        raise ValueError(f"AETHER_SANDBOX must be one of {', '.join(SANDBOX_CHOICES)}, not {value!r}.")
    return value


def runner_from_environment() -> SandboxRunner:
    """The runner chosen by the owner's settings. Anything missing or wrong gives the UnavailableRunner, never host execution."""
    try:
        engine = sandbox_setting()
    except ValueError as error:
        return UnavailableRunner(str(error))
    if engine == "off":
        return UnavailableRunner()
    image = os.environ.get("AETHER_SANDBOX_IMAGE", "").strip()
    if not image:
        return UnavailableRunner("AETHER_SANDBOX_IMAGE is not set: name a local image that has Python 3.")
    try:
        return ContainerRunner(engine, image)
    except ValueError as error:
        return UnavailableRunner(str(error))


def project_snapshot(root: Path, paths: list[str]) -> dict[str, bytes]:
    """The bytes of the named project files, read from the run's workspace (relative paths only)."""
    files = {}
    for path in paths:
        target = (root / path).resolve()
        if not target.is_relative_to(root.resolve()) or not target.is_file():
            raise SandboxError(f"Not a project file: {path!r}.")
        files[path] = target.read_bytes()
    return files
