"""Streamlit decision locking (Task 014.8): decide_plan runs under the run's lock, reloads the run, re-checks it and
decides on the fresh state; the web app turns every conflict into a warning.

Real concurrency: real threads, and real child processes that hold the lock, decide, race and are killed. Everything
uses temporary folders; generated code is never run; the network is blocked in the web tests.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from streamlit.testing.v1 import AppTest
except ImportError:  # Streamlit is optional for the command-line app
    AppTest = None

from aether import fileio, runlock
from aether.context import APPROVED, AWAITING_APPROVAL, CANCELLED, COMPLETED, REJECTED, RunStore
from aether.manager import ManagerAgent
from aether.planner import RuleBasedPlanner
from aether.runlock import RunLockBusy, acquire_run_lock
from aether_ui.workflow import RunStateChanged, RunUnreadable, decide_plan, start_project

ROOT = Path(__file__).resolve().parent.parent
APP_FILE = str(ROOT / "app.py")
CALCULATOR = "A command-line calculator for basic arithmetic"
NO_TEMPLATE = "Build a multiplayer chess game with a leaderboard"

# Child process: read the run NOW (so its copy is stale by the time it decides), say READY, wait for the go signal,
# then try to decide and report what happened.
DECIDER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import RunLockBusy
from aether_ui.workflow import RunStateChanged, decide_plan
store, run_id, mode, go = RunStore(Path(sys.argv[2])), sys.argv[3], sys.argv[4], Path(sys.argv[5])
context = store.load(run_id)
print("READY", flush=True)
while not go.exists():
    time.sleep(0.005)
try:
    decide_plan(context, approved=(mode == "approve"), store=store, lock_timeout=30)
    print("DECIDED", flush=True)
except RunStateChanged:
    print("CHANGED", flush=True)
except RunLockBusy:
    print("BUSY", flush=True)
"""

# Child process: hold the run lock, say so, then hold it for N seconds.
HOLDER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import acquire_run_lock
lease = acquire_run_lock(RunStore(Path(sys.argv[2])), sys.argv[3])
print("READY", flush=True)
time.sleep(float(sys.argv[4]))
"""


class DecisionTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.runs = Path(self.temp_dir.name) / "runs"
        self.store = RunStore(self.runs)

    def new_run(self, requirement: str = CALCULATOR):
        _, context = start_project(requirement, store=self.store)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        return context

    def disk(self, run_id: str):
        return self.store.load(run_id)

    def snapshot(self, run_id: str) -> dict:
        """The exact bytes of everything in the run's folder (to prove that nothing was written)."""
        folder = self.store.run_dir(run_id)
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def decisions(self, run_id: str) -> list:
        return [a for a in self.disk(run_id).approvals if a.checkpoint == "A"]

    def assertLockFree(self, run_id: str):
        acquire_run_lock(self.store, run_id, 1.0).release()

    def race(self, calls):
        """Run the callables at the same moment (barrier) in threads; return each one's result or exception."""
        barrier, outcomes = threading.Barrier(len(calls)), [None] * len(calls)

        def run(index, call):
            barrier.wait(10)
            try:
                outcomes[index] = call()
            except BaseException as error:  # noqa: BLE001 - reported to the test
                outcomes[index] = error

        threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "a deadlock: a thread is still waiting")
        return outcomes

    def child(self, script: str, *args: str) -> subprocess.Popen:
        process = subprocess.Popen([sys.executable, "-B", "-I", "-c", script, str(ROOT), str(self.runs), *args],
                                   stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.wait)  # last in, first out: kill, close the pipe, reap
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.kill)
        return process


class DecideUnderLockTests(DecisionTestCase):
    def test_approval_still_generates_the_files_and_updates_the_callers_object(self):
        context = self.new_run()
        returned = decide_plan(context, approved=True, store=self.store)
        self.assertIs(returned, context)  # as before: the caller's object shows the decision
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(len(context.files), 4)
        self.assertEqual([a.decision for a in self.decisions(context.run_id)], [APPROVED])
        self.assertEqual(self.disk(context.run_id).status, COMPLETED)
        self.assertLockFree(context.run_id)

    def test_rejection_still_cancels_and_writes_no_project_files(self):
        context = self.new_run()
        decide_plan(context, approved=False, store=self.store, note="no thanks")
        self.assertEqual(context.status, CANCELLED)
        self.assertEqual([a.decision for a in self.decisions(context.run_id)], [REJECTED])
        self.assertFalse(self.store.workspace_dir(context.run_id).exists())
        self.assertLockFree(context.run_id)

    def test_a_run_with_no_fitting_template_still_records_the_developer_failure(self):
        context = self.new_run(NO_TEMPLATE)
        decide_plan(context, approved=True, store=self.store)
        developer = [e for e in context.events if e.agent == "Developer"]
        self.assertTrue(developer and developer[-1].status == "failed")
        self.assertLockFree(context.run_id)

    def test_the_run_lock_is_the_only_lock_taken(self):
        context, taken, real = self.new_run(), [], fileio.acquire_lock

        def spy(path, timeout=None):
            taken.append(Path(path).name)
            return real(path, timeout)

        with mock.patch.object(fileio, "acquire_lock", spy):
            decide_plan(context, approved=True, store=self.store)
        self.assertEqual(taken, [f"{context.run_id}.lock"])


class StaleStateTests(DecisionTestCase):
    def test_a_second_approval_from_a_stale_copy_is_refused_and_changes_nothing(self):
        stale = self.new_run()
        decide_plan(self.disk(stale.run_id), approved=True, store=self.store)  # decided "in another window"
        before = self.snapshot(stale.run_id)
        with self.assertRaises(RunStateChanged) as caught:
            decide_plan(stale, approved=True, store=self.store)
        self.assertEqual(self.snapshot(stale.run_id), before, "a refused decision must not write anything")
        self.assertEqual(caught.exception.context.status, COMPLETED)  # the fresh state comes with the error
        self.assertIn("already approved", str(caught.exception))
        self.assertEqual(stale.status, AWAITING_APPROVAL, "the caller's stale object is left for the caller to replace")
        self.assertEqual(len(self.decisions(stale.run_id)), 1)
        self.assertLockFree(stale.run_id)

    def test_a_stale_rejection_cannot_cancel_a_run_that_was_approved(self):
        stale = self.new_run()
        decide_plan(self.disk(stale.run_id), approved=True, store=self.store)
        with self.assertRaises(RunStateChanged):
            decide_plan(stale, approved=False, store=self.store, note="too late")
        self.assertEqual(self.disk(stale.run_id).status, COMPLETED)
        self.assertEqual([a.decision for a in self.decisions(stale.run_id)], [APPROVED])

    def test_a_stale_approval_cannot_override_a_rejection(self):
        stale = self.new_run()
        decide_plan(self.disk(stale.run_id), approved=False, store=self.store)
        with self.assertRaises(RunStateChanged) as caught:
            decide_plan(stale, approved=True, store=self.store)
        self.assertIn("already rejected", str(caught.exception))
        self.assertEqual(self.disk(stale.run_id).status, CANCELLED)
        self.assertFalse(self.store.workspace_dir(stale.run_id).exists(), "no files may be written after a rejection")

    def test_a_run_whose_approval_was_recorded_but_not_yet_carried_out_is_not_approved_twice(self):
        context = self.new_run()
        ManagerAgent(planner=RuleBasedPlanner(), log=lambda message: None).approve(
            self.disk(context.run_id), "A", True, "", self.store)
        self.assertEqual(self.disk(context.run_id).status, AWAITING_APPROVAL)  # approved, Developer still pending
        with self.assertRaises(RunStateChanged) as caught:
            decide_plan(context, approved=True, store=self.store)
        self.assertIn("already approved", str(caught.exception))
        self.assertEqual(len(self.decisions(context.run_id)), 1)

    def test_a_run_that_is_no_longer_waiting_is_refused_even_without_a_recorded_decision(self):
        context = self.new_run()
        fresh = self.disk(context.run_id)
        fresh.status = "running"
        self.store.save(fresh)
        with self.assertRaises(RunStateChanged) as caught:
            decide_plan(context, approved=True, store=self.store)
        self.assertIn("no longer waiting", str(caught.exception))

    def test_the_decision_is_applied_to_the_fresh_state_not_the_stale_copy(self):
        stale = self.new_run()
        fresh = self.disk(stale.run_id)
        fresh.notes["written_elsewhere"] = "kept"
        self.store.save(fresh)  # another program changed the run (still undecided) after this copy was loaded
        decide_plan(stale, approved=True, store=self.store)
        self.assertEqual(self.disk(stale.run_id).notes.get("written_elsewhere"), "kept", "a stale copy overwrote it")


class ConcurrentDecisionTests(DecisionTestCase):
    def test_simultaneous_approvals_decide_exactly_once(self):
        context = self.new_run()
        copies = [self.disk(context.run_id) for _ in range(6)]  # six windows, all showing the undecided run
        outcomes = self.race([lambda c=c: decide_plan(c, approved=True, store=self.store) for c in copies])
        decided = [o for o in outcomes if not isinstance(o, BaseException)]
        refused = [o for o in outcomes if isinstance(o, RunStateChanged)]
        self.assertEqual((len(decided), len(refused)), (1, 5), outcomes)
        final = self.disk(context.run_id)
        self.assertEqual(final.status, COMPLETED)
        self.assertEqual([a.decision for a in final.approvals if a.checkpoint == "A"], [APPROVED])
        self.assertEqual(len(final.files), 4)
        self.assertEqual(len([e for e in final.events if e.agent == "User"]), 1, "the approval was recorded twice")
        self.assertLockFree(context.run_id)

    def test_simultaneous_approval_and_rejection_never_both_win(self):
        for round_number in range(4):
            with self.subTest(round=round_number):
                context = self.new_run()
                approve, reject = self.disk(context.run_id), self.disk(context.run_id)
                outcomes = self.race([lambda: decide_plan(approve, approved=True, store=self.store),
                                      lambda: decide_plan(reject, approved=False, store=self.store)])
                self.assertEqual(sum(isinstance(o, RunStateChanged) for o in outcomes), 1, outcomes)
                self.assertEqual(sum(not isinstance(o, BaseException) for o in outcomes), 1, outcomes)
                final = self.disk(context.run_id)
                self.assertEqual(len([a for a in final.approvals if a.checkpoint == "A"]), 1)
                if final.status == CANCELLED:
                    self.assertFalse(self.store.workspace_dir(context.run_id).exists(), "approve AND reject both ran")
                else:
                    self.assertEqual(final.status, COMPLETED)
                    self.assertEqual([a.decision for a in final.approvals], [APPROVED])

    def test_different_runs_are_decided_independently_at_the_same_time(self):
        contexts = [self.new_run() for _ in range(3)]
        outcomes = self.race([lambda c=c: decide_plan(c, approved=True, store=self.store) for c in contexts])
        self.assertTrue(all(not isinstance(o, BaseException) for o in outcomes), outcomes)
        self.assertTrue(all(self.disk(c.run_id).status == COMPLETED for c in contexts))


class LockTimeoutAndCleanupTests(DecisionTestCase):
    def test_a_busy_run_times_out_and_nothing_is_written(self):
        context = self.new_run()
        before = self.snapshot(context.run_id)
        lease = acquire_run_lock(self.store, context.run_id, 1.0)
        self.addCleanup(lease.release)
        started = time.monotonic()
        with self.assertRaises(RunLockBusy):
            decide_plan(context, approved=True, store=self.store, lock_timeout=0.3)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(self.snapshot(context.run_id), before)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        lease.release()
        decide_plan(context, approved=True, store=self.store)  # works once the other operation is done
        self.assertEqual(context.status, COMPLETED)

    def test_without_a_timeout_the_run_lock_default_is_used(self):
        context = self.new_run()
        lease = acquire_run_lock(self.store, context.run_id, 1.0)
        self.addCleanup(lease.release)
        with mock.patch.object(runlock, "RUN_LOCK_TIMEOUT", 0.2):
            with self.assertRaises(RunLockBusy):
                decide_plan(context, approved=False, store=self.store)

    def test_a_decision_waits_for_a_short_operation_and_then_proceeds(self):
        context = self.new_run()
        lease = acquire_run_lock(self.store, context.run_id, 1.0)
        threading.Timer(0.3, lease.release).start()
        decide_plan(context, approved=True, store=self.store, lock_timeout=10)
        self.assertEqual(context.status, COMPLETED)

    def test_the_lock_is_released_when_the_run_was_decided_elsewhere(self):
        stale = self.new_run()
        decide_plan(self.disk(stale.run_id), approved=False, store=self.store)
        with self.assertRaises(RunStateChanged):
            decide_plan(stale, approved=True, store=self.store)
        self.assertLockFree(stale.run_id)

    def test_a_damaged_run_is_reported_and_left_untouched_and_unlocked(self):
        context = self.new_run()
        path = self.store.run_dir(context.run_id) / "context.json"
        path.write_text("{ this is not json", encoding="utf-8")
        before = self.snapshot(context.run_id)
        with self.assertRaises(RunUnreadable):
            decide_plan(context, approved=True, store=self.store)
        self.assertEqual(self.snapshot(context.run_id), before)
        self.assertLockFree(context.run_id)

    def test_a_missing_run_is_reported_and_unlocked(self):
        context = self.new_run()
        (self.store.run_dir(context.run_id) / "context.json").unlink()
        with self.assertRaises(RunUnreadable):
            decide_plan(context, approved=True, store=self.store)
        self.assertLockFree(context.run_id)

    def test_an_unexpected_error_during_the_decision_releases_the_lock_and_spares_the_callers_object(self):
        context = self.new_run()
        with mock.patch.object(ManagerAgent, "resume", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                decide_plan(context, approved=True, store=self.store)
        self.assertLockFree(context.run_id)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        self.assertEqual(len(context.approvals), 0, "the caller's object must not be half-updated")

    def test_a_failed_attempt_leaves_nothing_that_blocks_the_next_one(self):
        context = self.new_run()
        lease = acquire_run_lock(self.store, context.run_id, 1.0)
        for _ in range(3):
            with self.assertRaises(RunLockBusy):
                decide_plan(context, approved=True, store=self.store, lock_timeout=0.05)
        lease.release()
        decide_plan(context, approved=True, store=self.store, lock_timeout=2)
        self.assertEqual(context.status, COMPLETED)


class CrossProcessDecisionTests(DecisionTestCase):
    def test_a_decision_made_in_another_process_is_not_overwritten(self):
        context = self.new_run()  # this process keeps showing the undecided run
        done = self.child(DECIDER, context.run_id, "reject", str(Path(self.temp_dir.name) / "go"))
        self.assertEqual(done.stdout.readline().strip(), "READY")
        (Path(self.temp_dir.name) / "go").write_text("go")
        self.assertEqual(done.stdout.readline().strip(), "DECIDED")
        done.wait(timeout=30)
        with self.assertRaises(RunStateChanged) as caught:
            decide_plan(context, approved=True, store=self.store)
        self.assertIn("already rejected", str(caught.exception))
        self.assertEqual(self.disk(context.run_id).status, CANCELLED)
        self.assertEqual(len(self.decisions(context.run_id)), 1)

    def test_a_lock_held_by_another_process_makes_the_decision_wait_then_time_out(self):
        context = self.new_run()
        holder = self.child(HOLDER, context.run_id, "2")
        self.assertEqual(holder.stdout.readline().strip(), "READY")
        before = self.snapshot(context.run_id)
        with self.assertRaises(RunLockBusy):
            decide_plan(context, approved=True, store=self.store, lock_timeout=0.3)
        self.assertEqual(self.snapshot(context.run_id), before)
        holder.wait(timeout=30)
        decide_plan(context, approved=True, store=self.store, lock_timeout=5)
        self.assertEqual(context.status, COMPLETED)

    def test_a_process_killed_while_holding_the_lock_does_not_block_decisions(self):
        context = self.new_run()
        holder = self.child(HOLDER, context.run_id, "60")
        self.assertEqual(holder.stdout.readline().strip(), "READY")
        holder.kill()
        holder.wait(timeout=30)
        decide_plan(context, approved=True, store=self.store, lock_timeout=5)
        self.assertEqual(context.status, COMPLETED)

    def test_two_processes_and_this_one_racing_to_decide_produce_exactly_one_decision(self):
        context = self.new_run()
        go = Path(self.temp_dir.name) / "go"
        children = [self.child(DECIDER, context.run_id, mode, str(go)) for mode in ("approve", "reject")]
        for child in children:
            self.assertEqual(child.stdout.readline().strip(), "READY")
        local = self.disk(context.run_id)
        go.write_text("go")
        try:
            decide_plan(local, approved=True, store=self.store, lock_timeout=30)
            local_result = "DECIDED"
        except RunStateChanged:
            local_result = "CHANGED"
        results = [local_result] + [child.stdout.readline().strip() for child in children]
        self.assertEqual(sorted(results), ["CHANGED", "CHANGED", "DECIDED"], results)
        final = self.disk(context.run_id)
        self.assertEqual(len([a for a in final.approvals if a.checkpoint == "A"]), 1)
        self.assertIn(final.status, (COMPLETED, CANCELLED))
        if final.status == CANCELLED:
            self.assertFalse(self.store.workspace_dir(context.run_id).exists())
        else:
            self.assertEqual(len(final.files), 4)
        self.assertLockFree(context.run_id)


def no_network(*args, **kwargs):
    raise OSError("Network access is blocked in tests")


@unittest.skipIf(AppTest is None, "Streamlit is not installed")
class StreamlitDecisionTests(DecisionTestCase):
    """The web page: a conflict is a warning, never a crash, never a silent overwrite."""

    def setUp(self):
        super().setUp()
        patch_env = mock.patch.dict(os.environ, {"AETHER_HISTORY_FILE": str(Path(self.temp_dir.name) / "h.json"),
                                                 "AETHER_RUNS_DIR": str(self.runs)})
        patch_env.start()
        os.environ.pop("AETHER_PLANNER", None)
        patch_net = mock.patch("urllib.request.urlopen", side_effect=no_network)
        patch_net.start()
        self.addCleanup(patch_env.stop)
        self.addCleanup(patch_net.stop)

    def submit(self):
        app = AppTest.from_file(APP_FILE, default_timeout=60).run()
        app.text_area(key="requirement").input(CALCULATOR)
        app.button(key="generate").click().run()
        self.assertFalse(app.exception)
        return app, app.session_state["context"].run_id

    def text(self, elements) -> str:
        return " ".join(e.value for e in elements)

    def test_approving_a_run_that_was_approved_in_another_window_warns_and_shows_the_fresh_run(self):
        app, run_id = self.submit()
        decide_plan(self.disk(run_id), approved=True, store=self.store)  # the other window
        before = self.snapshot(run_id)
        app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("already approved", self.text(app.warning))
        self.assertEqual(app.session_state["context"].status, COMPLETED)  # the stale checkpoint was replaced
        self.assertNotIn("approve_plan", [b.key for b in app.button])
        self.assertEqual(self.snapshot(run_id), before, "the stale click wrote something")
        self.assertEqual(len(self.decisions(run_id)), 1)

    def test_rejecting_a_run_that_was_approved_elsewhere_does_not_cancel_it(self):
        app, run_id = self.submit()
        decide_plan(self.disk(run_id), approved=True, store=self.store)
        app.button(key="reject_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("already approved", self.text(app.warning))
        self.assertEqual(self.disk(run_id).status, COMPLETED)

    def test_approving_a_run_that_was_rejected_elsewhere_writes_no_files(self):
        app, run_id = self.submit()
        decide_plan(self.disk(run_id), approved=False, store=self.store)
        app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("already rejected", self.text(app.warning))
        self.assertEqual(app.session_state["context"].status, CANCELLED)
        self.assertFalse(self.store.workspace_dir(run_id).exists())

    def test_a_busy_run_shows_a_warning_changes_nothing_and_can_be_retried(self):
        app, run_id = self.submit()
        before = self.snapshot(run_id)
        lease = acquire_run_lock(self.store, run_id, 1.0)
        self.addCleanup(lease.release)
        with mock.patch.object(runlock, "RUN_LOCK_TIMEOUT", 0.3):
            app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("busy", self.text(app.warning))
        self.assertEqual(self.snapshot(run_id), before)
        self.assertEqual(app.session_state["context"].status, AWAITING_APPROVAL)
        lease.release()
        app.button(key="approve_plan").click().run()  # the same page works once the other operation is done
        self.assertFalse(app.exception)
        self.assertIn("The Developer generated 4 files", app.success[-1].value)

    def test_a_damaged_saved_run_shows_an_error_instead_of_crashing(self):
        app, run_id = self.submit()
        (self.store.run_dir(run_id) / "context.json").write_text("{ not json", encoding="utf-8")
        app.button(key="reject_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("could not be read", self.text(app.error))

    def test_a_normal_approval_and_rejection_still_work_and_release_the_lock(self):
        app, run_id = self.submit()
        app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("The Developer generated 4 files", app.success[-1].value)
        self.assertEqual([w for w in app.warning if "already" in w.value], [])
        self.assertLockFree(run_id)
        app2, run2 = self.submit()
        app2.button(key="reject_plan").click().run()
        self.assertFalse(app2.exception)
        self.assertEqual(self.disk(run2).status, CANCELLED)
        self.assertLockFree(run2)


if __name__ == "__main__":
    unittest.main()
