"""Cancellation of a running run, and the overall time limit of the model stage (Mission 2.9.2). Standard library only.

Cancellation is a flag per run (`threading.Event`). The thread that executes a run installs it as the "current" cancel flag (`scope`), and everything underneath can ask
`cancelled()` without any signature changing: the Manager before it starts an agent, the Developer before it asks the model or writes anything, and the Ollama transport
WHILE a model call is in flight. For the last one this is real cancellation: the transport shuts the TCP connection down, the local model server sees the client go away and
stops generating (checked on the real server, see tests/test_cancellation_real.py when Ollama is running). If a provider cannot be interrupted (a test double, a provider
without a connection), cancellation is cooperative: it takes effect before the next call, and the call already running finishes on its own.

Nothing here applies edits, promotes or deletes anything: it only says "stop". Each layer decides how to stop safely."""

from __future__ import annotations

import contextlib
import contextvars
import os
import threading
import time

CURRENT: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("aether_cancel", default=None)

_lock = threading.Lock()
_events: dict[str, threading.Event] = {}

DEADLINE_ENV = "AETHER_MODEL_DEADLINE"
DEFAULT_DEADLINE_SECONDS = 900.0     # the whole model stage of one run: every proposal, retry and correction together
MIN_DEADLINE_SECONDS, MAX_DEADLINE_SECONDS = 30.0, 7200.0


def event_for(run_id: str) -> threading.Event:
    with _lock:
        return _events.setdefault(run_id, threading.Event())


def request_cancel(run_id: str) -> None:
    event_for(run_id).set()


def is_cancelled(run_id: str) -> bool:
    with _lock:
        event = _events.get(run_id)
    return bool(event and event.is_set())


def forget(run_id: str) -> None:
    """Drop the flag of a run that has finished (called when its job ends, so flags never accumulate and a later run starts clean)."""
    with _lock:
        _events.pop(run_id, None)


@contextlib.contextmanager
def scope(run_id: str):
    """Make this run's flag the current one for the code running inside (and only in this thread)."""
    token = CURRENT.set(event_for(run_id))
    try:
        yield
    finally:
        CURRENT.reset(token)


def cancelled() -> bool:
    """True when the run executing in this thread has been asked to stop."""
    event = CURRENT.get()
    return bool(event and event.is_set())


def deadline_seconds(environ: dict | None = None) -> float:
    """The overall model-stage limit in seconds: AETHER_MODEL_DEADLINE (30 to 7200), else 900. An invalid value is refused loudly, never silently replaced."""
    env = os.environ if environ is None else environ
    raw = (env.get(DEADLINE_ENV) or "").strip()
    if not raw:
        return DEFAULT_DEADLINE_SECONDS
    try:
        value = float(raw)
    except ValueError as error:
        raise ValueError(f"{DEADLINE_ENV} must be a number of seconds, not {raw!r}.") from error
    if not MIN_DEADLINE_SECONDS <= value <= MAX_DEADLINE_SECONDS:
        raise ValueError(f"{DEADLINE_ENV} must be between {MIN_DEADLINE_SECONDS:g} and {MAX_DEADLINE_SECONDS:g} seconds, not {value:g}.")
    return value


def remaining(started_at: float, limit: float, now: float | None = None) -> float:
    """Seconds left of the stage that began at `started_at` (wall-clock seconds, so it survives a restart of the process)."""
    return limit - ((time.time() if now is None else now) - started_at)
