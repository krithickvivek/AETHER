"""ObservedRunStore: a RunStore that tells the API when a run first exists on disk (Task 014.4, no core change).

`ManagerAgent.run_pipeline` creates the run's context itself, so a caller cannot know the new run id until the whole
pipeline returns, and the planner may take minutes. The Manager saves the run right after "Understand requirement",
BEFORE the planner is called, so the first successful `save()` is the earliest moment the run id is real and the run is
on disk. This store reports that moment, and every later save, without changing what a save does:

    store = ObservedRunStore(root, on_new_run=job_context.set_run_id, observer=report_progress)
    start_project(requirement, store=store)        # on_new_run(run_id) fires while the planner is still running

  * on_new_run(run_id)  once per NEWLY CREATED run, only after its first save has succeeded. It does not fire for a run
                        that was already on disk before this store first saved it (approve and reject work on saved
                        runs), and it never fires twice for one run. A failed first save publishes nothing; the next
                        successful save of that run is the one that publishes (a half-written failed attempt does not
                        make the run look "old").
  * observer(context)   after every successful save (the same context object the Manager is working on; read it
                        immediately, do not keep it), for live progress.
  * run_id / new_run_ids / wait_for_run_id(timeout)   thread-safe ways for another thread (the API request that started
                        the job) to learn the id; wait_for_run_id returns None if nothing was saved in time.

Safety rules (docs/phase-3-api-write-architecture.md, sections 4 and 7):
  * Standard library and aether only. save/load/list_runs behave exactly like RunStore and return the same values.
  * A callback that raises is logged and ignored: it can never break a save or the pipeline.
  * The internal mutex is a LEAF: it guards two small dictionaries and is never held across file I/O, a callback or a
    wait, so a callback may call back into the store. This store takes NO run lock and NO history lock, so it cannot
    deadlock with a job that holds a run lease while its own saves run (approve), and it adds nothing to the lock order.
"""

import logging
import threading
from pathlib import Path
from typing import Callable, Optional

from aether.context import ProjectContext, RunStore

logger = logging.getLogger("aether_api.observed_store")


class ObservedRunStore(RunStore):
    def __init__(self, root: Path | None = None, *,
                 on_new_run: Optional[Callable[[str], None]] = None,
                 observer: Optional[Callable[[ProjectContext], None]] = None,
                 before_first_save: Optional[Callable[[ProjectContext], None]] = None):
        super().__init__(root)
        self._on_new_run = on_new_run
        self._observer = observer
        self._before_first_save = before_first_save   # may add notes to a NEW run just before its first save (project association)
        self._lock = threading.Lock()
        self._created: dict[str, bool] = {}    # run id -> was the run new when this store first tried to save it
        self._announced: dict[str, None] = {}  # run ids already published, in order (a dict keeps the order)
        self._first = threading.Event()

    # ------------------------------------------------------------------ what other threads can ask

    @property
    def new_run_ids(self) -> tuple[str, ...]:
        """The ids of the runs created through this store so far, in the order they were first saved."""
        with self._lock:
            return tuple(self._announced)

    @property
    def run_id(self) -> Optional[str]:
        """The first run created through this store (a job's store normally creates exactly one), or None yet."""
        with self._lock:
            return next(iter(self._announced), None)

    def wait_for_run_id(self, timeout: float) -> Optional[str]:
        """Wait up to `timeout` seconds for the first new run to be saved; return its id, or None if it was not."""
        self._first.wait(max(0.0, timeout))
        return self.run_id

    # ------------------------------------------------------------------ the one overridden operation

    def save(self, context: ProjectContext) -> Path:
        run_id = context.run_id
        with self._lock:
            known = run_id in self._created
        if not known:
            # Was the run already on disk? Asked once, at the first attempt, outside the lock (it is a file system
            # call). Remembered, so a first attempt that fails half way does not make the retry look like an old run.
            is_new = not (self.run_dir(run_id) / "context.json").exists()  # an invalid id raises ValueError, as before
            with self._lock:
                self._created.setdefault(run_id, is_new)
            if is_new:
                self._call(self._before_first_save, context)   # a failure is logged and ignored, like every callback

        folder = super().save(context)  # may raise: then nothing below runs and nothing is published

        with self._lock:
            announce = self._created.get(run_id, False) and run_id not in self._announced
            if announce:
                self._announced[run_id] = None
        if announce:
            try:
                self._call(self._on_new_run, run_id)
            finally:
                self._first.set()  # after the callback, so a waiter that wakes up also sees what the callback did
        self._call(self._observer, context)
        return folder

    @staticmethod
    def _call(callback: Optional[Callable], *args) -> None:
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:  # noqa: BLE001 - an observer must never break a save or the pipeline
            logger.warning("A run-store observer raised an exception; it was ignored.", exc_info=True)
