"""Per-run locking: one writer at a time for a run's state transitions (approve, reject, Streamlit's decision).

Standard library only, so the API (aether_api) and the Streamlit app (aether_ui) can both use it and neither has to
import the other. It is a thin layer over aether.fileio.acquire_lock, so the same OS-backed lock protects against other
threads, other processes (API workers, Streamlit, a second API) and crashes: the operating system releases the lock
when its holder dies, and the empty lock file that stays behind is harmless and is never deleted.

    lease = acquire_run_lock(store, run_id)          # waits up to RUN_LOCK_TIMEOUT, else raises RunLockBusy
    try:
        ... validate, record, save ...
        worker_lease = lease.hand_off("job")         # optional: pass the lock on to another thread
    finally:
        lease.release()                              # a no-op once handed off; the new holder releases

Where the lock lives: <runs folder>/.locks/<run id>.lock (RunStore.lock_path). Never inside a run's own folder, so a
run folder keeps exactly context.json, events.jsonl and workspace/, and RunStore.list_runs ignores .locks.

Ownership model
  * One acquisition is one HOLD. At any moment exactly one RunLease handle owns the hold (or nobody, after release).
  * release() frees the hold only if the calling handle still owns it. It is idempotent: a second call, or a call on a
    handle that was handed off, does nothing and returns False. It may be called from any thread.
  * hand_off() makes a new handle the owner and turns the old handle into a harmless no-op. The lock stays held
    throughout (there is no gap in which another process could slip in), so a request can record an approval and then
    give the lock to the background job that runs the Developer. Each side then simply releases in its own `finally`.

Lock order (see docs/phase-3-api-write-architecture.md, section 7.6): the run lock is taken FIRST; the history lock is
taken only inside history.save_run / clear_history (a leaf); registry mutexes are last and never held while waiting for
a lock or doing file I/O. Planning does not take the run lock. Never call an AI model while holding a lease: record the
intent, release, run the AI step, then acquire again and re-check the state.

Acquisition timeout (how long a caller WAITS for someone else) is separate from how long a holder KEEPS the lock.
"""

import logging
import threading
import time
from pathlib import Path

from aether import fileio

logger = logging.getLogger("aether.runlock")

RUN_LOCK_TIMEOUT = 5.0        # seconds a request waits for another operation on the same run
HOLD_WARNING_SECONDS = 30.0   # a lease held longer than this is logged (when it is released)


class RunLockError(OSError):
    """Base class for run-lock failures. Nothing is held when one is raised."""


class RunLockBusy(RunLockError, fileio.LockTimeout):
    """Another operation (this process or another) still holds the lock for this run after the timeout."""

    def __init__(self, run_id: str, message: str | None = None):
        super().__init__(message or f"Another operation is still working on run {run_id}.")
        self.run_id = run_id


class RunLockUnavailable(RunLockError):
    """The lock folder or file could not be created or opened (permissions, a full disk, ...)."""

    def __init__(self, run_id: str, message: str):
        super().__init__(message)
        self.run_id = run_id


class LeaseNotOwned(RuntimeError):
    """hand_off() was called on a handle that no longer owns the lock (already released or handed off)."""


class _Hold:
    """One acquisition of one run's lock, shared by the handles that own it in turn."""

    def __init__(self, run_id: str, file_lock: fileio.FileLock):
        self.run_id = run_id
        self.file_lock = file_lock
        self.acquired_at = time.monotonic()
        self.acquired_by = threading.get_ident()
        self.guard = threading.Lock()   # protects `owner` only; never held while waiting for anything else
        self.owner: "RunLease | None" = None


class RunLease:
    """A handle on a held run lock. Use it as a context manager, or call release() in a `finally`."""

    def __init__(self, hold: _Hold, owner: str):
        self._hold = hold
        self.owner = owner  # a label for diagnostics ("request", "job", ...)

    @property
    def run_id(self) -> str:
        return self._hold.run_id

    @property
    def path(self) -> Path:
        return self._hold.file_lock.path

    @property
    def held(self) -> bool:
        """True while this handle owns the lock (False after release or hand-off)."""
        return self._hold.owner is self and not self._hold.file_lock.released

    @property
    def held_for(self) -> float:
        """Seconds since the lock was taken."""
        return time.monotonic() - self._hold.acquired_at

    def hand_off(self, new_owner: str = "job") -> "RunLease":
        """Pass the lock, still held, to a new handle (for example the one given to a background worker). This handle
        becomes a no-op; the new handle must be released by its new owner. Raises LeaseNotOwned if this handle does not
        own the lock."""
        hold = self._hold
        with hold.guard:
            if hold.owner is not self or hold.file_lock.released:
                raise LeaseNotOwned(f"The lock for run {hold.run_id} is not owned by this handle.")
            successor = RunLease(hold, new_owner)
            hold.owner = successor
        return successor

    def release(self) -> bool:
        """Release the lock if this handle owns it. Idempotent, and safe to call from any thread. Returns True if this
        call released it, False if there was nothing to do (already released, or handed off)."""
        hold = self._hold
        with hold.guard:
            if hold.owner is not self:
                return False
            hold.owner = None
            held_for = self.held_for
        released = hold.file_lock.release()  # outside the guard: this may close a file
        if released and held_for > HOLD_WARNING_SECONDS:
            logger.warning("The lock for run %s was held for %.1f s by %s.", hold.run_id, held_for, self.owner)
        return released

    def __enter__(self) -> "RunLease":
        return self

    def __exit__(self, *exc_info) -> None:
        self.release()

    def __repr__(self) -> str:
        return f"<RunLease run={self.run_id} owner={self.owner} held={self.held}>"


def acquire_run_lock(store, run_id: str, timeout: float | None = None, owner: str = "request") -> RunLease:
    """Take the exclusive lock for `run_id` (the run need not exist yet) and return it held.

    Waits up to `timeout` seconds (default RUN_LOCK_TIMEOUT; 0 means one attempt). Raises RunLockBusy when it is still
    held by another thread or process, RunLockUnavailable when the lock file cannot be used, and ValueError for an
    invalid run id (as RunStore does). Nothing is held, and no run folder is created, when it raises."""
    path = store.lock_path(run_id)  # validates the id
    wait = RUN_LOCK_TIMEOUT if timeout is None else max(0.0, timeout)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RunLockUnavailable(run_id, f"The lock folder for run {run_id} could not be created.") from error
    try:
        file_lock = fileio.acquire_lock(path, wait)
    except fileio.LockTimeout as error:
        raise RunLockBusy(run_id) from error
    except OSError as error:
        raise RunLockUnavailable(run_id, f"The lock for run {run_id} could not be taken.") from error
    hold = _Hold(run_id, file_lock)
    lease = RunLease(hold, owner)
    hold.owner = lease
    return lease
