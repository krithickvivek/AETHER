"""A run that FAILED (an agent stopped unexpectedly) must never be shown as a plan or as promotable.

Reproduced defects (found in the overnight audit, before the fix):
  1. The model provider raised an unexpected exception: the run was `failed`, but the engineering view still said "This is a plan ... the model has not been asked yet"
     and gave no reason.
  2. The Tester crashed after the Developer and Reviewer finished: the run was `failed`, yet the view said promotion was allowed, so the page offered an Approve button
     whose request the server (correctly) refused with 409.
The promotion endpoint was never unsafe (it refuses a run that is not `completed`); the view contradicted it. Nothing here weakens a check."""

import unittest
from unittest import mock

from aether import engineering

try:
    from test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, tree_hash
except ImportError:   # run from the repository root
    from tests.test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, tree_hash


class FailedRunViewTests(ModelCase):
    def test_a_provider_that_crashes_is_reported_as_a_failed_run_with_its_reason(self):
        self.install(RuntimeError("boom: unexpected bug in provider"))
        run = self.ask(ROUNDING_REQUEST)
        self.approve(run["run_id"])
        self.assertEqual(self.get(f"/runs/{run['run_id']}").json()["status"], "failed")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "failed")
        self.assertFalse(view["plan_only"], "the plan was approved and the run then failed: it is not a plan any more")
        self.assertIn("boom: unexpected bug in provider", " ".join(view["unresolved"]))
        self.assertNotIn("This is a plan", " ".join(view["statements"]))
        self.assertTrue(view["statements"][0].startswith("Run: failed."))
        self.assertFalse(view["promotion"]["allowed"])
        self.assertFalse(view["promotion"]["needs_acknowledgement"])
        self.assertIn("failed", view["promotion"]["blocked_reason"])
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_a_tester_crash_leaves_nothing_promotable_and_the_view_agrees_with_the_server(self):
        self.install(ROUNDING_FIX)
        run = self.ask(ROUNDING_REQUEST)
        with mock.patch.object(engineering.EngineeringTester, "_test", side_effect=RuntimeError("tester exploded")):
            self.approve(run["run_id"])
        self.assertEqual(self.get(f"/runs/{run['run_id']}").json()["status"], "failed")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "failed")
        self.assertFalse(view["promotion"]["allowed"], "the page must not offer an Approve button the server will refuse")
        self.assertIn("Tester", " ".join(view["unresolved"]))
        self.assertEqual(view["tests"]["executed"], False)
        self.assertEqual([c["path"] for c in view["changes"]], ["shop/pricing.py"], "what the Developer did stays visible, honestly labelled")
        refused = self.decide(run["run_id"], acknowledge_unverified=True)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["error"]["code"], "run_not_finished")
        self.assertFalse(self.workspace.exists())
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_a_refused_change_keeps_its_own_phase_and_is_not_relabelled_as_a_crash(self):
        """A change the pipeline deliberately refused also ends the run as `failed`; its phase must stay "refused" (with its own reason), not become "failed"."""
        self.install("I would rather chat than edit.", "still no edit blocks", "none again")
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["implementation"], "refused")
        self.assertEqual(view["phase"], "refused")
        self.assertFalse(view["promotion"]["allowed"])

    def test_a_run_that_did_not_fail_is_unchanged_by_this(self):
        self.install(ROUNDING_FIX + ADDS_A_TEST)
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertNotEqual(view["phase"], "failed")
        self.assertTrue(view["promotion"]["allowed"])
        self.assertFalse(view["promotion"]["needs_acknowledgement"])


if __name__ == "__main__":
    unittest.main()
