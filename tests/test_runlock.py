"""Per-run locking (Task 014.3): aether/runlock.py, FileLock/acquire_lock in aether/fileio.py and RunStore.lock_path.

These tests use REAL concurrency: real threads, and real child processes that take, hold and are killed while holding
the OS lock. Nothing mocks the lock itself (the few patches only observe calls or force an OS error). Every folder is
temporary. The Windows branch (msvcrt byte-range locks) is what runs here; the POSIX branch (fcntl.flock) uses the same
code path and is not exercised on this machine, see docs/phase-3-api-write-architecture.md and the development log.
"""

import gc
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

from aether import fileio, runlock
from aether.context import ProjectContext, RunStore
from aether.runlock import LeaseNotOwned, RunLockBusy, RunLockUnavailable, acquire_run_lock
from aether_ui import history
from aether_ui.workflow import run_workflow

ROOT = Path(__file__).resolve().parent.parent
RUN = "runone"
OTHER = "runtwo"

# Child process: take the run lock, say so, then hold it for N seconds, or die abruptly while holding it.
HOLDER = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import acquire_run_lock
lease = acquire_run_lock(RunStore(Path(sys.argv[2])), sys.argv[3])
print("READY", flush=True)
if sys.argv[4] == "die":
    os._exit(0)
time.sleep(float(sys.argv[4]))
"""

# Child process: increment a counter file under the run lock, with the read-to-write window widened.
RACER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import acquire_run_lock
store, counter = RunStore(Path(sys.argv[2])), Path(sys.argv[3])
for _ in range(int(sys.argv[4])):
    with acquire_run_lock(store, "runone", timeout=30):
        value = int(counter.read_text())
        time.sleep(0.02)
        counter.write_text(str(value + 1))
"""


def spawn(script: str, *args: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-B", "-I", "-c", script, str(ROOT), *args],
                            stdout=subprocess.PIPE, text=True)


class RunLockTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name) / "runs"
        self.store = RunStore(self.root)
        self.locks = self.root / ".locks"

    def acquire(self, run_id=RUN, timeout=2.0, owner="test"):
        lease = acquire_run_lock(self.store, run_id, timeout, owner)
        self.addCleanup(lease.release)
        return lease

    def assertFree(self, run_id=RUN):
        """The lock for `run_id` can be taken at once (and is given back)."""
        acquire_run_lock(self.store, run_id, 1.0).release()

    def assertBusy(self, run_id=RUN, timeout=0.15):
        with self.assertRaises(RunLockBusy):
            acquire_run_lock(self.store, run_id, timeout)

    def in_thread(self, target, *args):
        failures = []

        def run():
            try:
                target(*args)
            except BaseException as error:  # noqa: BLE001 - reported to the test thread
                failures.append(error)

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive(), "the helper thread hung")
        if failures:
            raise failures[0]


class LockFilePlacementTests(RunLockTestCase):
    def test_the_lock_file_lives_under_the_runs_lock_folder(self):
        lease = self.acquire()
        self.assertEqual(lease.path, self.root / ".locks" / f"{RUN}.lock")
        self.assertEqual(self.store.lock_path(RUN), lease.path)
        self.assertTrue(lease.path.is_file())

    def test_no_lock_file_goes_inside_a_run_folder_and_no_run_folder_is_created(self):
        self.acquire().release()
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".locks"])
        self.assertEqual([p.name for p in self.locks.iterdir()], [f"{RUN}.lock"])

    def test_a_saved_run_folder_keeps_exactly_its_own_files(self):
        context = ProjectContext.new("a to-do app")
        with acquire_run_lock(self.store, context.run_id, 2.0):
            self.store.save(context)
        run_folder = self.store.run_dir(context.run_id)
        self.assertEqual(sorted(p.name for p in run_folder.iterdir()), ["context.json", "events.jsonl"])
        self.assertEqual(sorted(p.name for p in self.locks.iterdir()), [f"{context.run_id}.lock"])

    def test_list_runs_ignores_the_lock_folder(self):
        context = ProjectContext.new("a to-do app")
        with acquire_run_lock(self.store, context.run_id, 2.0):
            self.store.save(context)
        self.assertEqual(self.store.list_runs(), [context.run_id])

    def test_an_invalid_run_id_is_refused_before_anything_is_created(self):
        for bad in ("", "../x", "a/b", "a.b", ".locks", "a b"):
            with self.subTest(run_id=bad):
                with self.assertRaises(ValueError):
                    acquire_run_lock(self.store, bad, 0.1)
        self.assertFalse(self.root.exists())

    def test_reads_never_take_the_lock_or_create_a_lock_file(self):
        context = ProjectContext.new("a to-do app")
        self.store.save(context)
        self.store.load(context.run_id)
        self.store.load_events(context.run_id)
        self.store.list_runs()
        self.assertFalse(self.locks.exists())

    def test_reads_and_saves_work_while_the_lock_is_held(self):
        context = ProjectContext.new("a to-do app")
        self.store.save(context)
        self.acquire(context.run_id)
        self.assertEqual(self.store.load(context.run_id).run_id, context.run_id)  # lock-free read
        self.store.save(context)  # the holder (or its job) saves under its own lease


class AcquisitionTests(RunLockTestCase):
    def test_two_threads_cannot_hold_the_same_run_lock_together(self):
        inside, peak, counter = [0], [0], [0]
        guard = threading.Lock()  # only for the instrumentation, never for the protected section

        def worker():
            for _ in range(6):
                with acquire_run_lock(self.store, RUN, 30):
                    with guard:
                        inside[0] += 1
                        peak[0] = max(peak[0], inside[0])
                    value = counter[0]
                    time.sleep(0.002)  # a widened read-to-write window: without the lock updates are lost
                    counter[0] = value + 1
                    with guard:
                        inside[0] -= 1

        threads = [threading.Thread(target=worker) for _ in range(6)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(peak[0], 1, "two threads were inside the protected section at once")
        self.assertEqual(counter[0], 36, "updates were lost")

    def test_a_second_thread_waits_and_then_gets_the_lock(self):
        lease = self.acquire()
        got, started = threading.Event(), threading.Event()

        def waiter():
            started.set()
            acquire_run_lock(self.store, RUN, 10).release()
            got.set()

        thread = threading.Thread(target=waiter)
        thread.start()
        self.assertTrue(started.wait(5))
        self.assertFalse(got.wait(0.3), "the waiter got the lock while it was held")
        lease.release()
        self.assertTrue(got.wait(5), "the waiter never got the lock after the release")
        thread.join(5)

    def test_different_runs_are_independent(self):
        first = self.acquire(RUN)
        second = acquire_run_lock(self.store, OTHER, 0.2)  # immediate, although RUN is held
        self.addCleanup(second.release)
        self.assertTrue(first.held and second.held)
        self.assertBusy(RUN)
        self.assertBusy(OTHER)
        self.assertEqual(sorted(p.name for p in self.locks.iterdir()), sorted([f"{OTHER}.lock", f"{RUN}.lock"]))

    def test_the_default_wait_is_five_seconds_and_is_independent_of_how_long_a_holder_keeps_the_lock(self):
        self.assertEqual(runlock.RUN_LOCK_TIMEOUT, 5.0)
        seen = []
        real = fileio.acquire_lock

        def spy(path, timeout=None):
            seen.append(timeout)
            return real(path, timeout)

        with mock.patch.object(fileio, "acquire_lock", spy):
            acquire_run_lock(self.store, RUN).release()
            acquire_run_lock(self.store, RUN, 1.5).release()
            acquire_run_lock(self.store, RUN, -3).release()  # a negative wait is one attempt
        self.assertEqual(seen, [5.0, 1.5, 0.0])

    def test_a_busy_lock_times_out_after_about_the_requested_wait_and_changes_nothing(self):
        self.acquire()
        started = time.monotonic()
        with self.assertRaises(RunLockBusy) as caught:
            acquire_run_lock(self.store, RUN, 0.3)
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(caught.exception.run_id, RUN)
        self.assertIsInstance(caught.exception, OSError)
        self.assertIsInstance(caught.exception, fileio.LockTimeout)

    def test_a_timeout_of_zero_is_a_single_immediate_attempt(self):
        self.acquire()
        started = time.monotonic()
        self.assertBusy(timeout=0)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_a_timed_out_attempt_leaves_nothing_held_and_can_be_repeated(self):
        lease = self.acquire()
        for _ in range(5):
            self.assertBusy(timeout=0.02)
        lease.release()
        self.assertFree()  # no leaked thread lock or file handle from the failed attempts

    def test_a_lock_file_that_cannot_be_used_is_reported_and_nothing_stays_held(self):
        self.locks.mkdir(parents=True)
        self.store.lock_path(RUN).mkdir()  # a directory where the lock file should be
        with self.assertRaises(RunLockUnavailable) as caught:
            acquire_run_lock(self.store, RUN, 0.5)
        self.assertEqual(caught.exception.run_id, RUN)
        self.assertIsInstance(caught.exception, OSError)
        self.store.lock_path(RUN).rmdir()
        self.assertFree()  # the failed attempt did not leak the in-process lock

    def test_a_lock_folder_that_cannot_be_created_is_reported(self):
        self.root.mkdir()
        (self.root / ".locks").write_text("not a folder")
        with self.assertRaises(RunLockUnavailable):
            acquire_run_lock(self.store, RUN, 0.5)


class OwnershipTests(RunLockTestCase):
    def test_release_is_idempotent(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        self.assertTrue(lease.held)
        self.assertTrue(lease.release())
        self.assertFalse(lease.release())
        self.assertFalse(lease.release())
        self.assertFalse(lease.held)
        self.assertFree()

    def test_a_second_release_does_not_free_a_lock_someone_else_now_holds(self):
        first = acquire_run_lock(self.store, RUN, 1.0)
        first.release()
        second = self.acquire()
        self.assertFalse(first.release())  # a stale handle must not release the new holder's lock
        self.assertTrue(second.held)
        self.assertBusy()

    def test_concurrent_releases_free_the_lock_exactly_once(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        barrier, results = threading.Barrier(8), []

        def releaser():
            barrier.wait(5)
            results.append(lease.release())

        threads = [threading.Thread(target=releaser) for _ in range(8)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        self.assertEqual(sorted(results), [False] * 7 + [True])
        self.assertFree()

    def test_the_lock_can_be_released_from_a_different_thread(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)  # taken by this thread
        self.assertBusy()
        self.in_thread(lease.release)  # given back by another
        self.assertFalse(lease.held)
        self.assertFree()

    def test_the_lock_taken_in_one_thread_can_be_reacquired_by_another_after_a_cross_thread_release(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        taken = []
        released = threading.Event()

        def other():
            released.wait(5)
            taken.append(acquire_run_lock(self.store, RUN, 5.0, "other"))

        thread = threading.Thread(target=other)
        thread.start()
        threading.Thread(target=lease.release).start()  # released by yet another thread
        released.set()
        thread.join(10)
        self.assertEqual(len(taken), 1)
        taken[0].release()

    def test_a_hand_off_keeps_the_lock_held_without_a_gap(self):
        request = acquire_run_lock(self.store, RUN, 1.0, "request")
        job = request.hand_off("job")
        self.addCleanup(job.release)
        self.assertEqual((request.owner, job.owner), ("request", "job"))
        self.assertFalse(request.held)
        self.assertTrue(job.held)
        self.assertBusy()  # still locked: nobody could slip in between the request and the job
        self.assertFalse(request.release(), "the old handle must be a no-op after the hand-off")
        self.assertBusy()  # the request's own `finally` did not free the job's lock
        self.assertTrue(job.release())
        self.assertFree()

    def test_a_lease_is_handed_to_a_worker_thread_and_released_there(self):
        entered, finish, outcome = threading.Event(), threading.Event(), []
        request = acquire_run_lock(self.store, RUN, 1.0, "request")

        def worker(lease):
            try:
                entered.set()
                finish.wait(10)
                outcome.append(lease.held)
            finally:
                lease.release()

        try:
            thread = threading.Thread(target=worker, args=(request.hand_off("job"),))
            thread.start()
        finally:
            request.release()  # the request's finally runs while the worker is still working
        self.assertTrue(entered.wait(5))
        self.assertBusy()  # the worker still holds the lock
        finish.set()
        thread.join(10)
        self.assertEqual(outcome, [True])
        self.assertFree()

    def test_only_the_current_owner_can_hand_off(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        successor = lease.hand_off()
        self.addCleanup(successor.release)
        with self.assertRaises(LeaseNotOwned):
            lease.hand_off()  # already handed off
        successor.release()
        with self.assertRaises(LeaseNotOwned):
            successor.hand_off()  # already released

    def test_hand_offs_can_be_chained(self):
        first = acquire_run_lock(self.store, RUN, 1.0, "a")
        second = first.hand_off("b")
        third = second.hand_off("c")
        self.assertEqual([first.held, second.held, third.held], [False, False, True])
        self.assertFalse(second.release())
        self.assertBusy()
        self.assertTrue(third.release())
        self.assertFree()

    def test_a_lease_that_was_never_released_is_cleaned_up_and_reported(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            del lease
            gc.collect()
        self.assertTrue(any(issubclass(w.category, ResourceWarning) for w in caught), "the leak was not reported")
        self.assertFree()  # and the lock does not stay locked forever


class ExceptionHandlingTests(RunLockTestCase):
    def test_the_with_block_releases_on_an_exception(self):
        with self.assertRaises(RuntimeError):
            with acquire_run_lock(self.store, RUN, 1.0):
                raise RuntimeError("boom")
        self.assertFree()

    def test_a_with_block_that_handed_the_lock_on_does_not_release_it(self):
        with acquire_run_lock(self.store, RUN, 1.0) as lease:
            job = lease.hand_off("job")
        self.addCleanup(job.release)
        self.assertBusy()
        job.release()
        self.assertFree()

    def test_try_finally_releases_when_the_work_between_acquire_and_hand_off_fails(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        with self.assertRaises(RuntimeError):
            try:
                raise RuntimeError("could not start the worker")
            finally:
                lease.release()
        self.assertFree()

    def test_a_failing_worker_still_frees_the_lock(self):
        failures = []

        def worker(lease):
            try:
                try:
                    raise RuntimeError("the Developer failed")
                finally:
                    lease.release()  # the worker's `finally`
            except RuntimeError as error:  # what a job registry does with a failing worker
                failures.append(error)

        lease = acquire_run_lock(self.store, RUN, 1.0)
        thread = threading.Thread(target=worker, args=(lease.hand_off("job"),))
        lease.release()
        thread.start()
        thread.join(10)
        self.assertEqual(len(failures), 1)
        self.assertFree()

    def test_the_lock_is_given_back_even_if_the_operating_system_refuses_to_unlock(self):
        lease = acquire_run_lock(self.store, RUN, 1.0)
        with mock.patch.object(fileio, "_unlock", side_effect=OSError("unlock failed")):
            self.assertTrue(lease.release())  # closing the handle still releases the OS lock
        self.assertFree()

    def test_a_lease_held_for_a_long_time_is_logged_when_it_is_released(self):
        lease = acquire_run_lock(self.store, RUN, 1.0, "job")
        time.sleep(0.05)  # longer than the Windows clock tick, so the hold time is certainly above the threshold
        with mock.patch.object(runlock, "HOLD_WARNING_SECONDS", 0.0):
            with self.assertLogs("aether.runlock", level="WARNING") as logs:
                lease.release()
        self.assertIn(RUN, logs.output[0])
        self.assertIn("job", logs.output[0])


class FileLockTests(RunLockTestCase):
    """The explicit acquire/release pair in aether.fileio that runlock is built on."""

    def setUp(self):
        super().setUp()
        self.path = Path(self.temp_dir.name) / "x.lock"

    def test_acquire_lock_returns_a_held_lock_that_releases_once(self):
        lock = fileio.acquire_lock(self.path, 1.0)
        self.assertIsInstance(lock, fileio.FileLock)
        self.assertFalse(lock.released)
        with self.assertRaises(fileio.LockTimeout):
            fileio.acquire_lock(self.path, 0.1)
        self.assertTrue(lock.release())
        self.assertFalse(lock.release())
        self.assertTrue(lock.released)
        fileio.acquire_lock(self.path, 0.5).release()

    def test_exclusive_lock_and_acquire_lock_exclude_each_other(self):
        lock = fileio.acquire_lock(self.path, 1.0)
        with self.assertRaises(fileio.LockTimeout):
            with fileio.exclusive_lock(self.path, timeout=0.1):
                self.fail("the lock was held")
        lock.release()
        with fileio.exclusive_lock(self.path, timeout=1.0):
            with self.assertRaises(fileio.LockTimeout):
                fileio.acquire_lock(self.path, 0.1)


class CrossProcessTests(RunLockTestCase):
    def child(self, script: str, *args: str) -> subprocess.Popen:
        process = spawn(script, *args)
        self.addCleanup(process.wait)  # cleanups run last-in first-out: kill, close the pipe, then reap the process
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.kill)
        return process

    def holder(self, mode: str, run_id: str = RUN) -> subprocess.Popen:
        process = self.child(HOLDER, str(self.root), run_id, mode)
        self.assertEqual(process.stdout.readline().strip(), "READY")
        return process

    def test_another_process_is_kept_out_and_gets_in_when_the_holder_finishes(self):
        process = self.holder("1.5")
        started = time.monotonic()
        self.assertBusy(timeout=0.3)
        self.assertLess(time.monotonic() - started, 1.2)
        process.wait(timeout=20)
        acquire_run_lock(self.store, RUN, 5.0).release()  # released when that process ended

    def test_a_process_waiting_for_this_one_gets_the_lock_when_it_is_released(self):
        lease = self.acquire()
        process = self.child(HOLDER, str(self.root), RUN, "0")  # waits for the lock before it prints READY
        time.sleep(0.5)
        self.assertIsNone(process.poll(), "the child should still be waiting for the lock")
        lease.release()
        self.assertEqual(process.stdout.readline().strip(), "READY")
        process.wait(timeout=20)

    def test_a_process_that_dies_holding_the_lock_does_not_leave_it_locked(self):
        process = self.holder("die")
        process.wait(timeout=20)
        self.assertTrue(self.store.lock_path(RUN).is_file(), "the lock FILE stays; only the OS lock is released")
        acquire_run_lock(self.store, RUN, 5.0).release()

    def test_a_process_that_is_killed_holding_the_lock_does_not_leave_it_locked(self):
        process = self.holder("60")
        self.assertBusy()
        started = time.monotonic()
        process.kill()
        process.wait(timeout=20)
        acquire_run_lock(self.store, RUN, 5.0).release()
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(self.store.lock_path(RUN).is_file())

    def test_a_lock_held_by_another_process_does_not_block_other_runs(self):
        self.holder("1.5")
        acquire_run_lock(self.store, OTHER, 0.5).release()

    def test_processes_and_threads_together_never_lose_an_update(self):
        counter = Path(self.temp_dir.name) / "counter.txt"
        counter.write_text("0")
        processes = [self.child(RACER, str(self.root), str(counter), "4") for _ in range(3)]

        def local():
            for _ in range(4):
                with acquire_run_lock(self.store, RUN, 60):
                    value = int(counter.read_text())
                    time.sleep(0.02)
                    counter.write_text(str(value + 1))

        threads = [threading.Thread(target=local) for _ in range(2)]
        [t.start() for t in threads]
        [t.join(120) for t in threads]
        for process in processes:
            process.wait(timeout=120)
            self.assertEqual(process.returncode, 0)
        self.assertEqual(int(counter.read_text()), 3 * 4 + 2 * 4, "an update was lost: the lock did not exclude")


class LockOrderTests(RunLockTestCase):
    def setUp(self):
        super().setUp()
        self.history_file = Path(self.temp_dir.name) / "history.json"

    def save_history(self, label: str):
        return history.save_run(run_workflow(label), self.history_file)

    def test_the_run_lock_is_taken_before_the_history_lock(self):
        order, real = [], fileio.acquire_lock

        def spy(path, timeout=None):
            order.append(Path(path).name)
            return real(path, timeout)

        with mock.patch.object(fileio, "acquire_lock", spy):
            with acquire_run_lock(self.store, RUN, 2.0):
                self.save_history("order check")  # history.save_run takes the history lock inside
        self.assertEqual(order, [f"{RUN}.lock", "history.json.lock"])

    def test_saving_history_under_a_run_lease_does_not_deadlock(self):
        with acquire_run_lock(self.store, RUN, 2.0):
            self.save_history("nested")
        self.assertEqual(len(history.load_history(self.history_file)), 1)

    def test_a_held_history_lock_does_not_block_a_run_lock_and_the_reverse(self):
        with fileio.exclusive_lock(history.lock_path(self.history_file)):
            acquire_run_lock(self.store, RUN, 0.5).release()  # separate locks: neither waits for the other
        lease = self.acquire()
        with fileio.exclusive_lock(history.lock_path(self.history_file), timeout=0.5):
            pass
        lease.release()

    def test_concurrent_operations_on_different_runs_and_the_shared_history_all_finish(self):
        errors = []

        def operation(run_id, label):
            try:
                with acquire_run_lock(self.store, run_id, 30):
                    self.save_history(label)
            except BaseException as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=operation, args=(f"run{n % 3}", f"item {n}")) for n in range(9)]
        [t.start() for t in threads]
        [t.join(120) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "a deadlock: threads are still waiting")
        self.assertEqual(errors, [])
        self.assertEqual(len(history.load_history(self.history_file)), 9)  # no lost history entry


class RunStoreRegressionTests(RunLockTestCase):
    """RunStore behaves exactly as before; the lock is an addition next to it, not inside it."""

    def test_save_and_load_round_trip_is_unchanged(self):
        context = ProjectContext.new("a calculator")
        context.record("Manager", "Understand requirement", "completed", "ok")
        folder = self.store.save(context)
        self.assertEqual(folder, self.root / context.run_id)
        loaded = self.store.load(context.run_id)
        self.assertEqual((loaded.run_id, loaded.requirement), (context.run_id, "a calculator"))
        self.assertEqual(len(self.store.load_events(context.run_id)), len(context.events))

    def test_saving_does_not_take_or_require_the_run_lock(self):
        lease = self.acquire()
        other = threading.Event()
        context = ProjectContext.new("a calculator")
        self.in_thread(lambda: (self.store.save(context), other.set()))  # another thread saves while the lock is held
        self.assertTrue(other.is_set())
        self.assertTrue(lease.held)

    def test_the_lock_folder_is_never_listed_as_a_run(self):
        self.acquire().release()
        self.assertEqual(self.store.list_runs(), [])
        self.assertTrue(self.locks.is_dir())

    def test_the_store_still_refuses_a_runs_folder_inside_the_project(self):
        with self.assertRaises(ValueError):
            RunStore(ROOT / "inside-the-project")


if __name__ == "__main__":
    unittest.main()
