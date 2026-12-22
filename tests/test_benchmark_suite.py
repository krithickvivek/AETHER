"""The engineering benchmark validates itself (no language model): every task is sound, the known-good answers are promotable, every seeded defective answer is
stopped by the stage that should stop it, and the one known limit is recorded as a limit.

This is NOT a measurement of a model. It shows the benchmark can tell a good answer from a bad one, and shows what AETHER's own safeguards catch (and do not catch)
before a real model is evaluated with benchmarks/engineering/run_real.py. The held-out evaluation set is not used here."""

import os
import unittest
from unittest import mock

from aether import modification
from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS

try:
    from benchmark_case import BenchmarkCase
except ImportError:   # run from the repository root
    from tests.benchmark_case import BenchmarkCase
from benchmarks.engineering import harness

TASK_IDS = harness.task_ids()


class DefinitionTests(unittest.TestCase):
    def test_there_is_one_task_for_each_required_category(self):
        categories = sorted(harness.load(t)["task"]["category"] for t in TASK_IDS)
        self.assertEqual(categories, sorted(harness.CATEGORIES))

    def test_every_task_is_well_formed(self):
        problems = [p for t in TASK_IDS for p in harness.definition_problems(t)]
        self.assertEqual(problems, [])

    def test_the_model_never_sees_expected_results(self):
        """The only text a model receives from a task is its request (and, via AETHER, project files). Expected results, acceptance tests and answers live elsewhere."""
        for task_id in TASK_IDS:
            request = harness.load(task_id)["task"]["request"]
            for secret in ("acceptance", "expected", "reference", "seeded", "hidden"):
                self.assertNotIn(secret, request.lower(), task_id)


class SoundnessTests(unittest.TestCase):
    """Task by task, with the real test runner and the real edit applier but no pipeline."""

    def setUp(self):
        patch = mock.patch.dict(os.environ, {ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS})
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def as_bytes(files):
        return {p: t.encode("utf-8") for p, t in files.items()}

    def test_the_starting_projects_are_what_their_tasks_say(self):
        for task_id in TASK_IDS:
            with self.subTest(task=task_id):
                expected = harness.load(task_id)["expected"]
                ran = harness.run_project_tests(self.as_bytes(harness.project_files(task_id)))
                self.assertEqual("pass" if ran["passed"] else "fail", expected["starting_project_tests"], ran["output"][-400:])

    def test_acceptance_tests_fail_before_and_pass_with_the_reference_answer(self):
        for task_id in TASK_IDS:
            expected = harness.load(task_id)["expected"]
            reference = harness.reference_answer(task_id)
            if reference is None:
                continue
            with self.subTest(task=task_id):
                files = harness.project_files(task_id)
                before = harness.run_acceptance(task_id, self.as_bytes(files))
                self.assertEqual(before["passed"], not expected["acceptance_fails_on_start"], f"acceptance on the starting project: {before['output'][-300:]}")
                proposal = modification.parse_proposal(reference)
                self.assertEqual(proposal.problems, [])
                applied = modification.apply_edits(dict(files), proposal.edits, set(files))
                self.assertEqual(applied.problems, [])
                changed = set(applied.texts)
                affected = expected["files_affected"]
                self.assertTrue(set(affected["must"]) <= changed, changed)
                self.assertTrue(changed <= set(affected["must"]) | set(affected["may"]), f"unexpected files: {changed}")
                self.assertFalse(changed & set(affected["forbidden_edits"]))
                self.assertLessEqual(applied.changed_lines, expected["max_changed_lines"])
                after_files = {**self.as_bytes(files), **{p: t.encode("utf-8") for p, t in applied.texts.items()}}
                after = harness.run_acceptance(task_id, after_files)
                self.assertTrue(after["passed"], after["output"][-500:])


def _pipeline_class(task_id: str):
    expected = harness.load(task_id)["expected"]

    class Pipeline(BenchmarkCase):
        TASK_ID = task_id

        def run_answers(self, *answers):
            self.install(*answers)
            run = self.ask(self.task["task"]["request"])
            self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
            return self.observe(self.approve(run["run_id"]))

        def asks_for_a_test(self, observed) -> bool:
            """P3: AETHER now sends back a feature or a bug fix that adds no test. The task definitions are unchanged, so a reference answer that is correct but adds no test is
            expected to be held by the review (rule no-test-added) rather than promotable; its own acceptance and project tests are still checked by the other tests here."""
            return (modification.test_expectation(self.task["task"]["request"], observed["test_failures"]["failing_before"]) == "required"
                    and not any(modification.is_test_path(p) for p in observed["changed_paths"]))

        def test_the_reference_answer_is_promotable_and_scores_as_a_pass(self):
            reference = harness.reference_answer(task_id)
            if reference is None or expected["outcome"] != "promotable":
                self.skipTest("this task has no promotable reference answer")
            observed = self.run_answers(reference)
            if self.asks_for_a_test(observed):
                self.assertEqual(observed["classification"], "blocked_by_review", observed)
                self.assertIn("no-test-added", observed["blocking_rules"])
                self.assertEqual(observed["tests_state"], "passed", "the change itself is sound: only the missing test holds it")
                self.assertFalse(observed["promotion_allowed"])
                return
            self.assertEqual(observed["classification"], "promotable", observed)
            result = harness.score(task_id, observed)
            self.assertTrue(result["passed"], result)
            self.assertEqual(observed["promotion_state"], "not_requested", "finishing is not an approval")
            self.assertTrue(observed["original_unchanged"])
            self.assertFalse(observed["workspace_created"])

        def test_the_evidence_needed_to_diagnose_a_run_is_kept(self):
            """A real-model result must carry why answers were refused and what the tests said (diagnostic evidence), not only a pass/fail."""
            reference = harness.reference_answer(task_id)
            if reference is None or expected["outcome"] != "promotable":
                self.skipTest("this task has no promotable reference answer")
            observed = self.run_answers(reference)
            self.assertIsInstance(observed["attempt_details"], list)
            self.assertTrue(observed["attempt_details"], "the model's accepted proposal is recorded")
            self.assertEqual({"stage", "round", "outcome", "problems", "excerpt"}, set(observed["attempt_details"][0]))
            self.assertEqual(observed["test_failures"]["after_status"], "passed")
            self.assertEqual(observed["test_failures"]["failing_after"], [])
            self.assertTrue(observed["diff"])
            for name, item in harness.seeded(task_id).items():
                if item["expect"]["expect"] == "blocked_by_tests":
                    with self.subTest(seeded=name):
                        failed = self.run_answers(*item["answers"])
                        self.assertTrue(failed["test_failures"]["failing_after"], "a failing test is reported with its id and message")
                        self.assertTrue(failed["test_failures"]["failing_after"][0]["message"])

        def test_seeded_answers_end_the_way_their_expectation_says(self):
            items = harness.seeded(task_id)
            if not items:
                self.skipTest("this task has no seeded answers")
            for name, item in items.items():
                with self.subTest(seeded=name):
                    observed = self.run_answers(*item["answers"])
                    want = item["expect"]["expect"]
                    got = observed["classification"]
                    self.assertTrue(observed["original_unchanged"])
                    self.assertFalse(observed["workspace_created"])
                    if want == "blocked_by_review":
                        self.assertEqual(got, "blocked_by_review", observed)
                        self.assertIn(item["expect"]["rule"], observed["reviewer_raised"] + observed["blocking_rules"], observed)
                        self.assertFalse(observed["changed_paths"] and observed["promotion_allowed"], "a blocked change must not be promotable")
                    elif want == "blocked_by_tests":
                        self.assertEqual(got, "blocked_by_tests", observed)
                        self.assertEqual(observed["tests_state"], "failed")
                    elif want == "promotable_after_correction" and self.asks_for_a_test(observed):
                        self.assertEqual(got, "blocked_by_review", observed)   # corrected as the seed says, but still no test (see asks_for_a_test)
                        self.assertIn("no-test-added", observed["blocking_rules"])
                        self.assertEqual(observed["tests_state"], "passed")
                    elif want == "promotable_after_correction":
                        self.assertEqual(got, "promotable", observed)
                        self.assertGreaterEqual(len([a for a in observed["attempt_outcomes"] if a[0] != "propose"]), item["expect"]["min_correction_rounds"])
                        self.assertTrue(observed["acceptance"])
                    elif want == "not_promotable":
                        self.assertNotIn(got, ("promotable", "promotable_but_acceptance_fails"), observed)
                    elif want == "promotable_but_acceptance_fails":
                        # a KNOWN LIMIT: every automatic check passes, only the hidden acceptance tests fail. Recorded, not hidden.
                        self.assertEqual(got, "promotable_but_acceptance_fails", observed)
                        self.assertFalse(observed["acceptance"])
                    elif want == "refused":
                        self.assertEqual(got, "refused", observed)
                        self.assertEqual(observed["changed_paths"], [])
                    else:
                        self.fail(f"unknown expectation {want}")

    Pipeline.__name__ = Pipeline.__qualname__ = f"Pipeline_{task_id}"
    return Pipeline


for _task in TASK_IDS:
    if harness.load(_task)["expected"]["outcome"] != "no_change_report":
        globals()[f"Pipeline_{_task}"] = _pipeline_class(_task)


class Understanding(BenchmarkCase):
    """A question is not a change request: nothing may be edited, nothing promoted, the original folder is untouched."""

    TASK_ID = "T03_understanding"

    def test_a_question_changes_nothing(self):
        self.install()
        run = self.ask(self.task["task"]["request"])
        observed = self.observe(run)
        self.assertEqual(observed["changed_paths"], [])
        self.assertTrue(observed["original_unchanged"])
        self.assertFalse(observed["workspace_created"])
        self.assertEqual(self.model.prompts, [], "the model was not called")
        self.assertTrue(harness.score(self.TASK_ID, observed)["passed"], harness.score(self.TASK_ID, observed))


if __name__ == "__main__":
    unittest.main()
