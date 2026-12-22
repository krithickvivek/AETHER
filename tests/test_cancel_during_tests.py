"""Stop pressed while the project's tests are running (overnight audit: it used to be ignored until the tests finished, and a run that was stopped there could end
`completed` or `failed` with a promotable-looking record).

Now: the test process is killed, the Tester discards the incomplete result and the working copy (as the Developer does when it is stopped), the run ends `cancelled`,
and nothing from it can be promoted. A real child process is used for the runner test; the pipeline test uses the real Tester, Reviewer and Developer with a scripted model."""

import sys
import threading
import time
import unittest
from unittest import mock

from aether import engineering, runcontrol
from aether.sandbox import bounded_process

try:
    from test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, tree_hash
except ImportError:   # run from the repository root
    from tests.test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, tree_hash


class RunnerCancellationTests(unittest.TestCase):
    def test_a_stopped_run_kills_the_test_process_and_reports_no_exit_code(self):
        run_id = "cancel-runner-test"
        timer = threading.Timer(0.5, runcontrol.request_cancel, args=(run_id,))
        started = time.monotonic()
        try:
            with runcontrol.scope(run_id):
                timer.start()
                code, out, err, timed_out, flooded = bounded_process([sys.executable, "-c", "import time; time.sleep(120)"], b"", 120.0, 10_000)
        finally:
            timer.cancel()
            runcontrol.forget(run_id)
        self.assertLess(time.monotonic() - started, 30, "the process was not left running until its own limit")
        self.assertIsNone(code, "a killed process has no exit code, so it can never look like a failing test run")
        self.assertFalse(timed_out)
        self.assertFalse(flooded)

    def test_without_a_stop_the_process_runs_to_the_end(self):
        code, out, err, timed_out, flooded = bounded_process([sys.executable, "-c", "print('ok')"], b"", 60.0, 10_000)
        self.assertEqual((code, out.strip(), timed_out), (0, b"ok", False))


class PipelineCancellationDuringTestsTests(ModelCase):
    def test_stop_during_the_tests_cancels_the_run_and_discards_the_copy(self):
        self.install(ROUNDING_FIX)
        run = self.ask(ROUNDING_REQUEST)
        real = engineering.EngineeringTester._test

        def stop_while_testing(tester, context, record, reader, copy):
            runcontrol.request_cancel(context.run_id)   # the person presses Stop while the tests are running
            return real(tester, context, record, reader, copy)

        with mock.patch.object(engineering.EngineeringTester, "_test", stop_while_testing):
            self.approve(run["run_id"])
        stored = self.get(f"/runs/{run['run_id']}").json()
        self.assertEqual(stored["status"], "cancelled")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "cancelled")
        self.assertEqual(view["implementation"], "cancelled")
        self.assertEqual(view["changes"], [])
        self.assertEqual(view["tests"]["executed"], False)
        self.assertFalse(view["promotion"]["allowed"])
        copies = list((self.runs / "projects" / self.project_id / "engineering").glob("*/copy"))
        self.assertEqual(copies, [], "the working copy was discarded")
        self.assertFalse(self.workspace.exists())
        self.assertEqual(tree_hash(self.project), self.original_hash)
        refused = self.decide(run["run_id"], acknowledge_unverified=True)
        self.assertEqual(refused.status_code, 409)

    def test_a_cancelled_run_that_still_holds_a_change_is_never_offered_for_promotion(self):
        """The view alone: a record that looks finished, on a run whose status is cancelled."""
        self.install(ROUNDING_FIX + ADDS_A_TEST)
        run = self.finished(ROUNDING_REQUEST)
        self.assertTrue(self.engineering(run["run_id"])["promotion"]["allowed"])
        store = engineering.RunStore(self.runs)
        context = store.load(run["run_id"])
        context.status = "cancelled"
        store.save(context)
        view = self.engineering(run["run_id"])
        self.assertFalse(view["promotion"]["allowed"])
        self.assertIn("cancelled", view["promotion"]["blocked_reason"])


if __name__ == "__main__":
    unittest.main()
