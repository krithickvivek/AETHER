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


def bounded_process(args: list[str], stdin: bytes, timeout: float, cap: int) -> tuple[int | None, bytes, bytes, bool, bool]:
    """Run a process with a wall-time limit and a cap on how much output is kept. Returns (exit code, stdout, stderr,
    timed_out, flooded). Past the time limit or the cap the process is killed. Output beyond the cap is discarded as it
    arrives, so memory stays bounded however much the program prints."""
    process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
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
    deadline, timed_out = time.monotonic() + timeout, False
    while process.poll() is None:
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
    return process.returncode, bytes(out), bytes(err), timed_out, flood.is_set()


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
