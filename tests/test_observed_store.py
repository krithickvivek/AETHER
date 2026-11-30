"""ObservedRunStore (Task 014.4): the run id is published exactly when the run first exists on disk.

Covers aether_api/observed_store.py with real files in temporary folders, real threads, the real Manager pipeline (the
protective "core order" tests of docs/phase-3-api-write-architecture.md, section 4) and the real job registry. Nothing
touches real user data, the network is not used, and generated code is never run.
"""

import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aether import fileio
from aether.context import ProjectContext, RunStore
from aether.planner import RuleBasedPlanner
from aether.runlock import acquire_run_lock
from aether_api.jobs import RUNNING, SUCCEEDED, FAILED, JobOutcome, JobRegistry
from aether_api.observed_store import ObservedRunStore
from aether_ui.workflow import start_project

CALCULATOR = "A command-line calculator for basic arithmetic"


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class ObservedStoreTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name) / "runs"
        self.new_runs: list[str] = []
        self.seen: list[ProjectContext] = []
        self.store = ObservedRunStore(self.root, on_new_run=self.new_runs.append, observer=self.seen.append)

    def context(self, requirement: str = "a calculator") -> ProjectContext:
        return ProjectContext.new(requirement)


class FirstSaveTests(ObservedStoreTestCase):
    def test_the_first_successful_save_publishes_the_run_id(self):
        context = self.context()
        self.assertIsNone(self.store.run_id)
        self.store.save(context)
        self.assertEqual(self.new_runs, [context.run_id])
        self.assertEqual(self.store.run_id, context.run_id)
        self.assertEqual(self.store.new_run_ids, (context.run_id,))
        self.assertEqual(self.store.wait_for_run_id(0), context.run_id)

    def test_the_run_is_already_on_disk_when_the_id_is_published(self):
        on_disk = []

        def check(run_id):
            folder = self.root / run_id
            on_disk.append((folder.joinpath("context.json").is_file(), folder.joinpath("events.jsonl").is_file(),
                            RunStore(self.root).load(run_id).run_id))

        store = ObservedRunStore(self.root, on_new_run=check)
        context = self.context()
        store.save(context)
        self.assertEqual(on_disk, [(True, True, context.run_id)], "the id was published before the run was persisted")

    def test_the_save_still_returns_the_run_folder(self):
        context = self.context()
        self.assertEqual(self.store.save(context), self.root / context.run_id)

    def test_every_successful_save_reaches_the_observer(self):
        context = self.context()
        for _ in range(3):
            self.store.save(context)
        self.assertEqual(len(self.seen), 3)
        self.assertTrue(all(c is context for c in self.seen))


class FailedSaveTests(ObservedStoreTestCase):
    def test_a_failed_first_save_publishes_nothing_and_a_later_save_does(self):
        context = self.context()
        with mock.patch("aether.context.write_text_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save(context)
        self.assertEqual((self.new_runs, self.seen), ([], []))
        self.assertIsNone(self.store.run_id)
        self.assertIsNone(self.store.wait_for_run_id(0.05))
        self.store.save(context)  # the disk recovered
        self.assertEqual(self.new_runs, [context.run_id])

    def test_a_first_save_that_failed_half_way_is_still_a_new_run_when_it_succeeds(self):
        context, real, calls = self.context(), fileio.write_text_atomic, []

        def second_file_fails(path, text):
            calls.append(Path(path).name)
            if Path(path).name == "events.jsonl":
                raise OSError("disk full")
            return real(path, text)

        with mock.patch("aether.context.write_text_atomic", second_file_fails):
            with self.assertRaises(OSError):
                self.store.save(context)
        self.assertEqual(calls, ["context.json", "events.jsonl"])
        self.assertTrue((self.root / context.run_id / "context.json").exists(), "the first file was written")
        self.assertEqual(self.new_runs, [], "nothing may be published for an unfinished save")
        self.store.save(context)
        self.assertEqual(self.new_runs, [context.run_id], "a half-written failed attempt made the run look old")

    def test_a_failed_save_of_an_already_announced_run_does_not_notify_the_observer(self):
        context = self.context()
        self.store.save(context)
        with mock.patch("aether.context.write_text_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save(context)
        self.assertEqual((len(self.new_runs), len(self.seen)), (1, 1))

    def test_an_invalid_run_id_fails_exactly_as_the_plain_store_does(self):
        context = self.context()
        context.run_id = "not valid!"
        with self.assertRaises(ValueError):
            RunStore(self.root).save(context)
        with self.assertRaises(ValueError):
            self.store.save(context)
        self.assertEqual(self.new_runs, [])


class RepeatedAndMultipleRunTests(ObservedStoreTestCase):
    def test_later_saves_do_not_publish_the_id_again(self):
        context = self.context()
        for _ in range(5):
            self.store.save(context)
        self.assertEqual(self.new_runs, [context.run_id])
        self.assertEqual(len(self.seen), 5)

    def test_runs_are_observed_independently_and_in_order(self):
        first, second, third = self.context("one"), self.context("two"), self.context("three")
        self.store.save(first)
        self.store.save(second)
        self.store.save(first)  # an old run again
        self.store.save(third)
        self.store.save(second)
        self.assertEqual(self.new_runs, [first.run_id, second.run_id, third.run_id])
        self.assertEqual(self.store.new_run_ids, tuple(self.new_runs))
        self.assertEqual(self.store.run_id, first.run_id)

    def test_a_run_that_was_already_on_disk_is_not_announced_as_new(self):
        context = self.context()
        RunStore(self.root).save(context)  # saved earlier by something else (as approve and reject find it)
        self.store.save(context)
        self.assertEqual(self.new_runs, [])
        self.assertIsNone(self.store.run_id)
        self.assertEqual(len(self.seen), 1, "the observer still sees saves of existing runs")

    def test_two_stores_do_not_share_state(self):
        other_new = []
        other = ObservedRunStore(self.root, on_new_run=other_new.append)
        context = self.context()
        self.store.save(context)
        other.save(context)  # already on disk now, so it is not new for the second store
        self.assertEqual((self.new_runs, other_new), ([context.run_id], []))


class ConcurrencyTests(ObservedStoreTestCase):
    def race(self, calls):
        barrier, errors = threading.Barrier(len(calls)), []

        def run(call):
            barrier.wait(10)
            try:
                call()
            except BaseException as error:  # noqa: BLE001 - reported to the test
                errors.append(error)

        threads = [threading.Thread(target=run, args=(c,)) for c in calls]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "a deadlock: a thread is still waiting")
        self.assertEqual(errors, [])

    def test_many_simultaneous_saves_of_one_new_run_announce_it_once(self):
        context = self.context()
        self.race([lambda: self.store.save(context) for _ in range(12)])
        self.assertEqual(self.new_runs, [context.run_id])
        self.assertEqual(len(self.seen), 12)
        self.assertEqual(RunStore(self.root).load(context.run_id).run_id, context.run_id)

    def test_simultaneous_saves_of_different_runs_announce_each_run_once(self):
        contexts = [self.context(f"run {n}") for n in range(10)]
        self.race([lambda c=c: [self.store.save(c) for _ in range(3)] for c in contexts])
        self.assertEqual(sorted(self.new_runs), sorted(c.run_id for c in contexts))
        self.assertEqual(len(self.new_runs), 10)
        self.assertEqual(len(self.seen), 30)
        self.assertEqual(sorted(self.store.new_run_ids), sorted(self.new_runs))

    def test_a_waiting_thread_learns_the_id_when_another_thread_saves(self):
        context, found, waiting = self.context(), [], threading.Event()

        def waiter():
            waiting.set()
            found.append(self.store.wait_for_run_id(10))

        thread = threading.Thread(target=waiter)
        thread.start()
        self.assertTrue(waiting.wait(5))
        time.sleep(0.1)
        self.assertEqual(found, [], "the waiter returned before anything was saved")
        self.store.save(context)
        thread.join(10)
        self.assertEqual(found, [context.run_id])

    def test_waiting_gives_up_with_none_when_nothing_is_saved(self):
        started = time.monotonic()
        self.assertIsNone(self.store.wait_for_run_id(0.2))
        self.assertGreaterEqual(time.monotonic() - started, 0.15)
        self.assertIsNone(self.store.wait_for_run_id(0))


class IsolationAndLockTests(ObservedStoreTestCase):
    def test_callbacks_that_raise_never_break_a_save(self):
        def boom(*args):
            raise RuntimeError("observer bug")

        store = ObservedRunStore(self.root, on_new_run=boom, observer=boom)
        context = self.context()
        with self.assertLogs("aether_api.observed_store", level="WARNING") as logs:
            folder = store.save(context)
            store.save(context)
        self.assertEqual(len(logs.records), 3)  # first save: two callbacks, second save: the observer
        self.assertEqual(RunStore(self.root).load(context.run_id).run_id, context.run_id)
        self.assertEqual(folder, self.root / context.run_id)
        self.assertEqual(store.run_id, context.run_id, "the id is still published when the callback fails")
        self.assertEqual(store.wait_for_run_id(0), context.run_id)

    def test_a_callback_may_use_the_store_again_without_deadlock(self):
        inner = self.context("inner")
        results = []

        def on_new(run_id):
            results.append((self.store.new_run_ids, self.store.run_id, self.store.wait_for_run_id(0)))
            if run_id != inner.run_id:
                self.store.save(inner)  # re-entrant save from inside a callback

        store = ObservedRunStore(self.root, on_new_run=on_new)
        self.store = store
        outer = self.context("outer")
        done = threading.Event()
        threading.Thread(target=lambda: (store.save(outer), done.set())).start()
        self.assertTrue(done.wait(10), "a callback that calls back into the store deadlocked")
        self.assertEqual(store.new_run_ids, (outer.run_id, inner.run_id))

    def test_saving_takes_no_run_lock_and_no_history_lock(self):
        taken, real = [], fileio.acquire_lock

        def spy(path, timeout=None):
            taken.append(Path(path).name)
            return real(path, timeout)

        with mock.patch.object(fileio, "acquire_lock", spy):
            self.store.save(self.context())
        self.assertEqual(taken, [])

    def test_saving_works_while_the_run_lock_is_held(self):
        context = self.context()
        lease = acquire_run_lock(self.store, context.run_id, 1.0)  # e.g. an approve job holding its lease
        self.addCleanup(lease.release)
        done = threading.Event()
        threading.Thread(target=lambda: (self.store.save(context), done.set())).start()
        self.assertTrue(done.wait(5), "the observed store waited for the run lock")
        self.assertEqual(self.new_runs, [context.run_id])


class CompatibilityTests(ObservedStoreTestCase):
    def test_it_is_a_run_store_and_leaves_exactly_the_same_files(self):
        context = self.context()
        context.record("Manager", "Understand requirement", "done", "ok")
        plain_root = Path(self.temp_dir.name) / "plain"
        RunStore(plain_root).save(context)
        self.store.save(context)
        self.assertIsInstance(self.store, RunStore)
        for name in ("context.json", "events.jsonl"):
            self.assertEqual((self.root / context.run_id / name).read_bytes(),
                             (plain_root / context.run_id / name).read_bytes(), name)
        self.assertEqual(sorted(p.name for p in (self.root / context.run_id).iterdir()), ["context.json", "events.jsonl"])

    def test_load_events_and_list_runs_behave_like_the_plain_store(self):
        first, second = self.context("one"), self.context("two")
        first.record("Manager", "Understand requirement", "done", "ok")
        self.store.save(first)
        time.sleep(0.02)
        self.store.save(second)
        plain = RunStore(self.root)
        self.assertEqual(self.store.list_runs(), plain.list_runs())
        self.assertEqual(self.store.list_runs()[0], second.run_id)  # newest first
        self.assertEqual(self.store.load(first.run_id).requirement, "one")
        self.assertEqual(len(self.store.load_events(first.run_id)), 1)
        self.assertEqual(self.store.workspace_dir(first.run_id), plain.workspace_dir(first.run_id))
        self.assertEqual(self.store.lock_path(first.run_id), plain.lock_path(first.run_id))

    def test_the_runs_folder_rule_is_unchanged(self):
        with self.assertRaises(ValueError):
            ObservedRunStore(Path(__file__).resolve().parent.parent / "inside-the-project")

    def test_the_lock_folder_is_ignored_by_list_runs(self):
        context = self.context()
        self.store.save(context)
        acquire_run_lock(self.store, context.run_id, 1.0).release()
        self.assertEqual(self.store.list_runs(), [context.run_id])


class GatedPlanner(RuleBasedPlanner):
    """A real planner that records what the world looked like when it was called, then waits to be released."""

    def __init__(self, on_call=None):
        self.entered, self.release, self.on_call, self.seen_at_call = threading.Event(), threading.Event(), on_call, {}

    def create_plan(self, brief):
        if self.on_call:
            self.seen_at_call = self.on_call()
        self.entered.set()
        self.release.wait(20)
        return super().create_plan(brief)


class CoreOrderTests(ObservedStoreTestCase):
    """Protective tests: the early run id rests on the Manager saving the run BEFORE it calls the planner."""

    def test_the_run_id_is_published_and_on_disk_before_the_planner_runs(self):
        def look():
            run_id = self.store.run_id
            events = RunStore(self.root).load_events(run_id) if run_id else []
            return {"published": self.new_runs[:], "events": [(e.agent, e.action) for e in events],
                    "on_disk": bool(run_id) and (self.root / run_id / "context.json").is_file()}

        planner = GatedPlanner(look)
        planner.release.set()
        result, context = start_project(CALCULATOR, planner=planner, store=self.store)
        self.assertEqual(planner.seen_at_call["published"], [context.run_id])
        self.assertTrue(planner.seen_at_call["on_disk"])
        self.assertIn(("Manager", "Understand requirement"), planner.seen_at_call["events"])
        self.assertEqual(result.run_id, context.run_id, "the published id is the final run's id")
        self.assertEqual(self.new_runs, [context.run_id], "published once for the whole pipeline")
        self.assertGreater(len(self.seen), 2, "every step of the pipeline was reported to the observer")

    def test_a_refused_requirement_still_saves_and_publishes_its_run(self):
        result, context = start_project("   ", store=self.store)
        self.assertIsNone(result.plan)
        self.assertEqual(self.new_runs, [context.run_id])
        self.assertEqual(RunStore(self.root).load(context.run_id).status, "failed")

    def test_the_id_is_published_while_the_planner_is_still_blocked(self):
        planner, outcome = GatedPlanner(), []
        thread = threading.Thread(target=lambda: outcome.append(start_project(CALCULATOR, planner=planner, store=self.store)))
        thread.start()
        try:
            self.assertTrue(planner.entered.wait(10))
            run_id = self.store.wait_for_run_id(1.0)
            self.assertIsNotNone(run_id)
            self.assertEqual(RunStore(self.root).load(run_id).status, "running")  # visible to readers while planning
            self.assertEqual(outcome, [], "the pipeline had not finished")
        finally:
            planner.release.set()
            thread.join(30)
        self.assertEqual(outcome[0][1].run_id, run_id)


class JobIntegrationTests(ObservedStoreTestCase):
    def setUp(self):
        super().setUp()
        logger = logging.getLogger("aether_api.jobs")  # keep the registry's deliberate failure logs out of the output
        handler = logging.NullHandler()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.registry = JobRegistry(shutdown_grace=0.5)
        self.addCleanup(self.registry.shutdown, 3.0)

    def planning_job(self, planner):
        def work(ctx):
            store = ObservedRunStore(self.root, on_new_run=ctx.set_run_id)
            result, context = start_project(CALCULATOR, planner=planner, store=store)
            return JobOutcome(run_status=context.status, ok=result.ok)

        return self.registry.submit("plan", work).job.job_id

    def test_the_job_learns_its_run_id_while_the_planner_is_still_running(self):
        planner = GatedPlanner()
        job_id = self.planning_job(planner)
        self.assertTrue(planner.entered.wait(10))
        self.assertTrue(wait_until(lambda: self.registry.get(job_id).run_id is not None))
        job = self.registry.get(job_id)
        self.assertEqual(job.state, RUNNING)
        self.assertEqual(RunStore(self.root).load(job.run_id).status, "running")  # and the run is readable
        planner.release.set()
        self.assertTrue(wait_until(lambda: self.registry.get(job_id).state == SUCCEEDED))
        final = self.registry.get(job_id)
        self.assertEqual(final.run_id, job.run_id, "the id never changes")
        self.assertEqual(RunStore(self.root).load(final.run_id).status, "awaiting_approval")
        self.assertEqual(final.result.run_status, "awaiting_approval")

    def test_a_job_whose_first_save_fails_has_no_run_id(self):
        planner = GatedPlanner()
        planner.release.set()
        with mock.patch("aether.context.write_text_atomic", side_effect=OSError("disk full")):
            job_id = self.planning_job(planner)
            self.assertTrue(wait_until(lambda: self.registry.get(job_id).state == FAILED))
        job = self.registry.get(job_id)
        self.assertIsNone(job.run_id)
        self.assertEqual(job.error.code, "internal_error")
        self.assertFalse(self.root.exists() and any(self.root.glob("*/context.json")), "an unpersisted run appeared")

    def test_two_simultaneous_planning_jobs_each_learn_their_own_run_id(self):
        planners = [GatedPlanner(), GatedPlanner()]
        job_ids = [self.planning_job(p) for p in planners]
        self.assertTrue(all(p.entered.wait(10) for p in planners))
        self.assertTrue(wait_until(lambda: all(self.registry.get(j).run_id for j in job_ids)))
        run_ids = [self.registry.get(j).run_id for j in job_ids]
        self.assertEqual(len(set(run_ids)), 2, "two jobs were given the same run id")
        [p.release.set() for p in planners]
        self.assertTrue(wait_until(lambda: all(self.registry.get(j).state == SUCCEEDED for j in job_ids)))
        self.assertEqual(sorted(RunStore(self.root).list_runs()), sorted(run_ids))


if __name__ == "__main__":
    unittest.main()
