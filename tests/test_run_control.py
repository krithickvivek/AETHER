"""Mission 2.9.2: the Reviewer's undefined-name rule inside the pipeline, the overall deadline of the model stage, and cancellation.

Nothing here weakens a check. The model is a scripted double; the transport tests (tests/test_cancellation_transport.py) use real sockets."""

import os
import threading
import time
import unittest
from unittest import mock

from aether import engineering, runcontrol
from aether.engineering import load_record
from aether.llm import ProviderCancelled, ProviderError
try:
    from api_support import API
    from test_api_import import HEADERS
    from test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, ScriptedModel, block, tree_hash
except ImportError:   # run from the repository root
    from tests.api_support import API
    from tests.test_api_import import HEADERS
    from tests.test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ROUNDING_REQUEST, ModelCase, ScriptedModel, block, tree_hash

# the defect a real model wrote: `quantity` is not a parameter, a local or a module name inside apply_discount
def live(view):
    return [c for c in view["changes"] if not c["reverted"]]


UNDEFINED_QUANTITY = block("shop/pricing.py", "    return total - total * percent / 100",
                           "    if quantity >= 10:\n        return round(total - total * percent / 100, 2)\n    return total")


CORRECTED = block("shop/pricing.py", "    if quantity >= 10:\n        return round(total - total * percent / 100, 2)\n    return total",
                  "    return round(total - total * percent / 100, 2)")   # matches the file as the first (wrong) answer left it


class DeadlineConfigTests(unittest.TestCase):
    def test_the_default_and_the_environment_setting(self):
        self.assertEqual(runcontrol.deadline_seconds({}), runcontrol.DEFAULT_DEADLINE_SECONDS)
        self.assertEqual(runcontrol.deadline_seconds({"AETHER_MODEL_DEADLINE": "120"}), 120.0)

    def test_an_invalid_value_is_refused_not_replaced(self):
        for bad in ("soon", "5", "99999", "-1"):
            with self.subTest(bad), self.assertRaises(ValueError):
                runcontrol.deadline_seconds({"AETHER_MODEL_DEADLINE": bad})

    def test_remaining_time_counts_from_the_start_of_the_stage(self):
        self.assertEqual(runcontrol.remaining(100.0, 900.0, now=160.0), 840.0)
        self.assertLess(runcontrol.remaining(100.0, 30.0, now=200.0), 0)

    def test_a_flag_is_per_run_and_forgotten(self):
        runcontrol.request_cancel("run-a")
        self.assertTrue(runcontrol.is_cancelled("run-a"))
        self.assertFalse(runcontrol.is_cancelled("run-b"))
        runcontrol.forget("run-a")
        self.assertFalse(runcontrol.is_cancelled("run-a"))
        with runcontrol.scope("run-c"):
            self.assertFalse(runcontrol.cancelled())
            runcontrol.request_cancel("run-c")
            self.assertTrue(runcontrol.cancelled())
        self.assertFalse(runcontrol.cancelled(), "outside the scope nothing is current")
        runcontrol.forget("run-c")


class UndefinedNameReviewTests(ModelCase):
    def test_the_reviewer_blocks_an_undefined_name_with_file_and_line_and_the_model_corrects_it(self):
        self.install(UNDEFINED_QUANTITY, CORRECTED)
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        findings = [f for f in view["review"].get("findings", [])] if view.get("review") else []
        prompts = "\n".join(self.model.prompts)
        self.assertIn("undefined-name", prompts, "the model was told the rule that failed, in the correction prompt")
        self.assertIn("shop/pricing.py", prompts)
        self.assertIn("`quantity`", prompts)
        self.assertEqual(len(self.model.prompts), 2)
        self.assertEqual([f for f in findings if f["rule"] == "undefined-name"], [], "the corrected change is reviewed again from scratch and is clean")
        corrections = view["corrections"]
        self.assertTrue(any("revised by the code model after the review" in c for c in corrections), corrections)
        self.assertNotIn("quantity >= 10", (self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy" / "shop" / "pricing.py").read_text(encoding="utf-8"))

    def test_an_uncorrected_undefined_name_leaves_the_file_reverted_and_nothing_promotable(self):
        self.install(UNDEFINED_QUANTITY, UNDEFINED_QUANTITY, UNDEFINED_QUANTITY)
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertFalse(view["promotion"]["allowed"], view["promotion"])
        self.assertEqual(tree_hash(self.project), self.original_hash, "the original project folder is never touched")


class ScriptedLatency(ScriptedModel):
    """Answers after a delay, like a slow model, and records the time each call was allowed."""

    name = "slow-test-model"

    def __init__(self, steps):
        super().__init__([])
        self.steps, self.allowed = list(steps), []

    def complete(self, system, prompt, **kwargs):
        self.prompts.append(prompt)
        self.allowed.append(kwargs.get("timeout"))
        delay, answer = self.steps.pop(0)
        time.sleep(delay)
        if isinstance(answer, Exception):
            raise answer
        return answer


class OverallDeadlineTests(ModelCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(runcontrol, "deadline_seconds", return_value=3.0)
        patch.start()
        self.addCleanup(patch.stop)

    def run_with(self, *steps):
        self.model = ScriptedLatency(steps)
        self.app.state.code_provider = self.model
        run = self.finished(ROUNDING_REQUEST)
        return run, self.engineering(run["run_id"])

    def test_the_limit_covers_all_attempts_and_no_new_attempt_starts_after_it(self):
        malformed = "I think the bug is in apply_discount."
        run, view = self.run_with((1.7, malformed), (1.7, malformed), (0.0, ROUNDING_FIX))
        self.assertEqual(len(self.model.prompts), 2, "the third answer was never asked for: the stage limit had passed")
        self.assertEqual(view["phase"], "refused")
        outcomes = [a["outcome"] for a in view["attempts"]]
        self.assertEqual(outcomes[0], "malformed")
        self.assertIn("deadline", outcomes, outcomes)
        self.assertEqual(len(live(view)), 0)
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_each_call_is_allowed_only_the_time_that_is_left(self):
        malformed = "no edit blocks here"
        self.run_with((1.2, malformed), (0.1, malformed))
        first, second = self.model.allowed
        self.assertLessEqual(first, 3.0)
        self.assertLess(second, first - 1.0, (first, second))

    def test_a_call_cut_off_at_the_limit_is_a_deadline_and_its_output_is_not_applied(self):
        run, view = self.run_with((3.4, ProviderError("The model did not answer within 3 s.")))
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["deadline"])
        self.assertIn("overall time limit", view["attempts"][0]["problems"][0])
        self.assertEqual(len(live(view)), 0)
        self.assertFalse(view["promotion"]["allowed"])

    def test_a_good_answer_that_arrives_after_the_limit_is_discarded(self):
        run, view = self.run_with((3.4, ROUNDING_FIX))
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["deadline"])
        self.assertEqual(len(live(view)), 0, "a late answer from a provider that could not be interrupted is not applied")

    def test_a_call_inside_the_limit_is_unaffected(self):
        run, view = self.run_with((0.1, ROUNDING_FIX))
        self.assertEqual(len(live(view)), 1)

    # P2 follow-up: the baseline test probe is not a model attempt, so it is not charged to the model stage's limit, and it is bounded on its own.
    def test_a_slow_baseline_probe_does_not_use_up_the_models_time(self):
        original = engineering.EngineeringDeveloper._baseline_failures

        def slow(developer, *args, **kwargs):
            time.sleep(3.3)   # longer than the whole 3 s limit: if it were charged to the stage, no attempt could start
            return original(developer, *args, **kwargs)
        with mock.patch.object(engineering.EngineeringDeveloper, "_baseline_failures", slow):
            run, view = self.run_with((0.1, ROUNDING_FIX + ADDS_A_TEST))
        self.assertEqual(len(self.model.prompts), 1, "the model was asked: the probe did not consume its time")
        self.assertNotIn("deadline", [a["outcome"] for a in view["attempts"]])
        self.assertEqual(len(live(view)), 2, "the fix and its test were both applied")
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertGreaterEqual(record["baseline_seconds"], 3.3, "the time the probe took is recorded, not hidden")

    def test_the_limit_still_counts_the_models_own_time_after_a_slow_probe(self):
        original = engineering.EngineeringDeveloper._baseline_failures

        def slow(developer, *args, **kwargs):
            time.sleep(1.5)
            return original(developer, *args, **kwargs)
        malformed = "I think the bug is in apply_discount."
        with mock.patch.object(engineering.EngineeringDeveloper, "_baseline_failures", slow):
            run, view = self.run_with((1.7, malformed), (1.7, malformed), (0.0, ROUNDING_FIX))
        self.assertEqual(len(self.model.prompts), 2, "the limit is as strict as before for the model's own time")
        self.assertIn("deadline", [a["outcome"] for a in view["attempts"]])
        self.assertEqual(len(live(view)), 0)

    def test_the_baseline_probe_is_bounded_to_a_tenth_of_the_limit_and_never_over_a_minute(self):
        seen = []
        real = engineering.engineering_test_runner()

        class Recording:
            def available(self):
                return real.available()

            def run(self, files, command, limits):
                seen.append(limits.wall_seconds)
                return real.run(files, command, limits)
        for limit, expected in ((3.0, 1), (300.0, 30), (900.0, 60), (7200.0, 60)):
            with self.subTest(limit=limit), mock.patch.object(runcontrol, "deadline_seconds", return_value=limit), \
                    mock.patch("aether.engineering.engineering_test_runner", return_value=Recording()):
                seen.clear()
                developer = engineering.EngineeringDeveloper(runner=Recording())
                texts = {p.relative_to(self.project).as_posix(): p.read_text(encoding="utf-8") for p in self.project.rglob("*.py")}
                reader = mock.Mock()
                reader.paths.return_value = list(texts)
                reader.read_bytes.side_effect = lambda p: texts[p].encode("utf-8")
                developer._baseline_failures(mock.Mock(), reader, texts)
                self.assertEqual(seen, [expected])


class CancellingModel(ScriptedModel):
    """Cancels the run the way the user would, at call number `at` (1 = generation, 2 = correction): sets the run's flag, then behaves like a provider
    that cannot be interrupted (it still returns its answer, which AETHER must drop)."""

    name = "cancelling-test-model"

    def __init__(self, answers, at):
        super().__init__(answers)
        self.at, self.calls = at, 0

    def complete(self, system, prompt, **kwargs):
        self.calls += 1
        if self.calls == self.at:
            runcontrol.CURRENT.get().set()
        return super().complete(system, prompt, **kwargs)


class CancellationTests(ModelCase):
    def cancelled_run(self, answers, at, request=ROUNDING_REQUEST):
        self.model = CancellingModel(answers, at)
        self.app.state.code_provider = self.model
        run = self.finished(request)
        return run, self.engineering(run["run_id"])

    def copy_of(self, run):
        return self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy"

    def assert_nothing_left(self, run, view):
        self.assertEqual(run["status"], "cancelled", run.get("error"))
        self.assertEqual(view["phase"], "cancelled")
        self.assertEqual(view["implementation"], "cancelled")
        self.assertEqual(len(live(view)), 0)
        self.assertFalse(view["promotion"]["allowed"])
        self.assertFalse(self.copy_of(run).exists(), "the working copy of a cancelled change is removed")
        self.assertEqual(tree_hash(self.project), self.original_hash, "the original folder is untouched")
        self.assertFalse(runcontrol.is_cancelled(run["run_id"]), "the flag is forgotten when the work ends")
        self.assertEqual(self.app.state.jobs._active, 0, "the job slot is free")

    def test_cancelling_during_generation_applies_nothing_and_does_not_retry(self):
        run, view = self.cancelled_run([ROUNDING_FIX, ROUNDING_FIX], at=1)
        self.assert_nothing_left(run, view)
        self.assertEqual(self.model.calls, 1, "no retry after the stop")
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["cancelled"])
        self.assertEqual(view["tests"]["state"], "not_run", "nothing was tested")
        self.assertEqual(view["review"]["state"], "not_run", "nothing was reviewed")

    def test_cancelling_during_the_correction_removes_the_change_and_stops_there(self):
        run, view = self.cancelled_run([UNDEFINED_QUANTITY, CORRECTED], at=2)
        self.assert_nothing_left(run, view)
        self.assertEqual(self.model.calls, 2)
        self.assertEqual(view["changes"], [])

    def test_a_cancelled_run_cannot_be_promoted(self):
        run, view = self.cancelled_run([ROUNDING_FIX], at=1)
        response = self.decide(run["run_id"])
        self.assertGreaterEqual(response.status_code, 400, response.text)
        pricing = self.workspace / "shop" / "pricing.py"
        self.assertNotIn("round(", pricing.read_text(encoding="utf-8") if pricing.exists() else "", "nothing reached the project workspace")

    def test_the_other_agents_are_recorded_as_not_run_not_as_done(self):
        run, view = self.cancelled_run([ROUNDING_FIX], at=1)
        events = self.get(f"/runs/{run['run_id']}").json()["events"]
        by_agent = {e["agent"]: e["status"] for e in events if e["agent"] in ("Reviewer", "Tester")}
        self.assertEqual(by_agent, {"Reviewer": "skipped", "Tester": "skipped"}, events)
        self.assertTrue(any("cancelled by the user" in e["detail"] for e in events), events)


class BlockingModel(ScriptedModel):
    """Blocks inside complete() until the run is cancelled, then behaves as the real transport does: raises ProviderCancelled. For the API test."""

    name = "blocking-test-model"

    def __init__(self):
        super().__init__([])
        self.entered = threading.Event()

    def complete(self, system, prompt, **kwargs):
        self.prompts.append(prompt)
        flag = runcontrol.CURRENT.get()
        self.entered.set()
        for _ in range(500):
            if flag is not None and flag.is_set():
                raise ProviderCancelled("cancelled while answering")
            time.sleep(0.02)
        raise ProviderError("the test never cancelled")


class CancelEndpointTests(ModelCase):
    def test_the_stop_button_path_cancels_a_run_in_flight_and_frees_everything(self):
        self.model = BlockingModel()
        self.app.state.code_provider = self.model
        run = self.ask(ROUNDING_REQUEST)
        accepted = self.client.post(f"{API}/runs/{run['run_id']}/approve", json={"note": "go"}, headers=HEADERS)
        self.assertEqual(accepted.status_code, 202)
        self.assertTrue(self.model.entered.wait(15), "the model call started")
        response = self.client.post(f"{API}/runs/{run['run_id']}/cancel", headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertTrue(response.json()["requested"])
        self.assertIn("connection", response.json()["effect"])
        self.wait_jobs()
        after = self.get(f"/runs/{run['run_id']}").json()
        self.assertEqual(after["status"], "cancelled")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "cancelled")
        self.assertEqual(len(live(view)), 0)
        self.assertFalse(runcontrol.is_cancelled(run["run_id"]))
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_cancelling_a_run_with_nothing_running_is_refused_and_an_unknown_run_is_404(self):
        self.install(ROUNDING_FIX)
        run = self.finished(ROUNDING_REQUEST)
        response = self.client.post(f"{API}/runs/{run['run_id']}/cancel", headers=HEADERS)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["error"]["code"], "not_running")
        self.assertFalse(runcontrol.is_cancelled(run["run_id"]), "a refused cancel leaves no flag behind to poison a later run")
        missing = self.client.post(f"{API}/runs/{'0' * 8}-0000/cancel", headers=HEADERS)
        self.assertIn(missing.status_code, (404, 422))

    def test_a_cancel_from_another_origin_is_refused_like_every_write(self):
        self.install(ROUNDING_FIX)
        run = self.finished(ROUNDING_REQUEST)
        response = self.client.post(f"{API}/runs/{run['run_id']}/cancel", headers={"Origin": "http://evil.example"})
        self.assertIn(response.status_code, (403, 400), response.text)


if __name__ == "__main__":
    unittest.main()
