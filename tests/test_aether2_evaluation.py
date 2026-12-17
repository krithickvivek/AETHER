"""AETHER 2.0 Mission 2: the model evaluation harness (fixed requirements, measured results, criteria, honest not-run records)."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aether.evaluation import CRITERIA, REQUIREMENTS, RunMetrics, evaluate, judge, run_one, to_markdown, write_report
from aether.llm import LLMProvider, OllamaProvider
from aether.model_registry import CODE
from aether2_support import FakeModel

ROOT = Path(__file__).resolve().parent.parent


def runs(**overrides):
    base = dict(complete=True, architect_by_model=True, first_attempt_accept=0.9, seconds=300.0)
    base.update(overrides)
    return [RunMetrics(f"r{i}", **base) for i in range(4)]


class FixedRequirements(unittest.TestCase):
    def test_the_requirement_set_is_fixed(self):
        """Editing a requirement silently changes what every past result measured. Add a new id instead of editing."""
        digest = hashlib.sha256(json.dumps(REQUIREMENTS).encode()).hexdigest()
        self.assertEqual([i for i, _ in REQUIREMENTS], ["expense_tracker", "student_attendance", "inventory_cli", "notes_api"])
        self.assertEqual(digest, "40b8f9718a0d292cc8ff9e5b6b35ac62c8330afcd5a92c0b4f178d9be14140fc")
        self.assertEqual(len(REQUIREMENTS), 4)
        self.assertEqual(len({t for _, t in REQUIREMENTS}), 4)


class Judging(unittest.TestCase):
    def test_a_good_model_passes_and_every_measured_value_is_reported(self):
        verdict = judge(runs())
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["measured"]["complete_rate"], 1.0)
        self.assertEqual(verdict["failed"], [])

    def test_each_criterion_can_fail_on_its_own_and_is_named(self):
        cases = {
            "complete_rate": runs(complete=False),
            "model_architect_rate": runs(architect_by_model=False),
            "median_first_attempt_accept": runs(first_attempt_accept=0.2),
            "median_seconds": runs(seconds=5000.0),
        }
        for name, result in cases.items():
            with self.subTest(name):
                verdict = judge(result)
                self.assertFalse(verdict["passed"])
                self.assertEqual(len(verdict["failed"]), 1)
                self.assertTrue(verdict["failed"][0].startswith(name))

    def test_three_of_four_complete_is_enough_two_is_not(self):
        three = runs()
        three[0].complete = False
        self.assertTrue(judge(three)["passed"])
        two = runs()
        two[0].complete = two[1].complete = False
        self.assertFalse(judge(two)["passed"])

    def test_no_runs_never_passes(self):
        self.assertFalse(judge([])["passed"])
        self.assertEqual(CRITERIA["min_complete_rate"], 0.75)


class Running(unittest.TestCase):
    def test_a_capable_model_completes_and_metrics_are_measured_not_invented(self):
        result = run_one(FakeModel(), "expense_tracker", REQUIREMENTS[0][1])
        self.assertTrue(result.complete and result.architect_by_model)
        self.assertEqual((result.files_generated, result.files_planned), (6, 6))
        self.assertEqual(result.first_attempt_accept, 1.0)
        self.assertIsNone(result.tokens_per_second)       # the fake reports no timing, so none is claimed
        self.assertIsNone(result.output_tokens)

    def test_new_measurements_valid_rate_consistency_fallback_category_and_ram(self):
        model = FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "main.py" and n == 1 else content)
        ok = run_one(model, "expense_tracker", REQUIREMENTS[0][1])
        self.assertEqual((ok.model_outputs, ok.valid_outputs, ok.consistency), (7, 6, "passed"))
        self.assertAlmostEqual(ok.valid_file_rate, 6 / 7, places=3)
        self.assertIsNotNone(ok.ram_min_free_gb)
        self.assertFalse(ok.template_fallback_would_trigger)
        bad = run_one(FakeModel(mutate=lambda path, n, content: "import subprocess\n" if path == "main.py" else content),
                      "calc", "Build a command-line calculator that adds and subtracts two numbers.")
        self.assertFalse(bad.complete)
        self.assertEqual((bad.failure_category, bad.consistency, bad.valid_outputs < bad.model_outputs), ("validation", "not_reached", True))
        self.assertTrue(bad.template_fits)
        self.assertTrue(bad.template_fallback_would_trigger)
        self.assertTrue(bad.rejected_reasons)

    def test_categories_and_summary(self):
        from aether.evaluation import categorize, summarize
        for text, expected in [("The local model did not answer within 300 seconds.", "timeout"),
                               ("The prompt (about 5000 tokens) does not fit the 4096-token context window", "context_window"),
                               ("The time budget ran out while writing x.py.", "time_budget"),
                               ("The generated files do not fit together: a", "consistency"),
                               ("Only 1.4 GB of memory is free", "resource"), ("x.py could not be generated acceptably", "validation")]:
            self.assertEqual(categorize(text), expected)
        a = RunMetrics("a", complete=True, model_outputs=4, valid_outputs=4, consistency="passed", output_tokens=100,
                       tokens_per_second=10.0, generation_seconds=10)
        b = RunMetrics("b", model_outputs=4, valid_outputs=1, consistency="not_reached", failure_category="validation")
        summary = summarize([a, b])
        self.assertEqual((summary["valid_file_rate"], summary["consistency_pass_rate_of_reached"], summary["failure_categories"]),
                         (0.625, 1.0, {"validation": 1}))
        self.assertEqual(summary["generation_tokens_per_second"], 10.0)

    def test_retries_lower_the_first_attempt_rate(self):
        model = FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "app/core.py" and n == 1 else content)
        result = run_one(model, "expense_tracker", REQUIREMENTS[0][1])
        self.assertTrue(result.complete)
        self.assertEqual(result.rejected_attempts, 1)
        self.assertAlmostEqual(result.first_attempt_accept, 5 / 6, places=3)

    def test_failures_are_recorded_with_the_reason(self):
        model = FakeModel(mutate=lambda path, n, content: "import subprocess\n" if path == "main.py" else content)
        result = run_one(model, "expense_tracker", REQUIREMENTS[0][1])
        self.assertFalse(result.complete)
        self.assertIn("main.py", result.failure)
        self.assertEqual(result.first_attempt_accept, 0.0)

    def test_a_bad_architecture_is_recorded_and_generation_still_measured_on_a_valid_skeleton(self):
        class BadArchitect(FakeModel):
            def complete(self, system, prompt, **kw):
                if kw.get("json_mode"):
                    return "not json"
                from aether.architect import RuleBasedArchitect  # the skeleton's files, answered with valid code
                return "```python\nVALUE = 1\n```"
        result = run_one(BadArchitect(), "expense_tracker", REQUIREMENTS[0][1])
        self.assertFalse(result.architect_by_model)
        self.assertIn("not acceptable", result.architect_failure)
        self.assertGreater(result.files_planned, 0)

    def test_full_evaluation_with_a_capable_model_passes_the_criteria(self):
        seen = []
        evaluation = evaluate(FakeModel(), on_result=seen.append)
        self.assertEqual((evaluation.status, len(evaluation.runs), len(seen)), ("completed", 4, 4))
        self.assertTrue(evaluation.verdict["passed"])
        self.assertEqual([r.requirement_id for r in evaluation.runs], [i for i, _ in REQUIREMENTS])
        self.assertEqual(len(evaluate(FakeModel(), only=["notes_api"]).runs), 1)

    def test_the_run_records_what_is_needed_to_repeat_it(self):
        repro = evaluate(FakeModel(), only=["notes_api"]).reproducibility
        self.assertEqual(len(repro["git_revision"]), 40)
        self.assertEqual(repro["generator"]["attempts_per_file"], 2)
        self.assertEqual(set(repro["prompt_sha256"]), {"codegen_system", "architect_system"})
        self.assertEqual(repro["criteria"]["min_complete_rate"], 0.75)
        self.assertIn("requirements_sha256", repro)

    def test_a_model_that_is_not_downloaded_is_not_run_and_never_called_a_failure(self):
        provider = OllamaProvider("qwen2.5-coder:3b", role=CODE, list_models=lambda: {"llama3.2:1b"}, free_ram=lambda: 8.0,
                                  post=lambda u, p, t: self.fail("must not be called"))
        evaluation = evaluate(provider)
        self.assertEqual(evaluation.status, "not_run")
        self.assertIn("ollama pull qwen2.5-coder:3b", evaluation.reason)
        self.assertEqual(evaluation.runs, [])
        self.assertFalse(evaluation.verdict["passed"])
        self.assertEqual(evaluation.profile["status"], "candidate")

    def test_a_run_blocked_by_memory_is_inconclusive_not_a_model_failure(self):
        state = {"free": 8.0}
        provider = OllamaProvider("qwen2.5-coder:3b", role=CODE, list_models=lambda: {"qwen2.5-coder:3b"},
                                  loaded_models=lambda: set(), free_ram=lambda: state["free"], post=lambda u, p, t: {"message": {"content": "x"}})
        original = provider.complete

        def squeezed(*args, **kwargs):          # the machine runs out of memory after the evaluation has started
            state["free"] = 0.8
            provider._checked_at = 0
            return original(*args, **kwargs)
        provider.complete = squeezed
        evaluation = evaluate(provider, only=["expense_tracker"])
        self.assertEqual(evaluation.status, "inconclusive")
        self.assertTrue(evaluation.verdict["inconclusive"])
        self.assertFalse(evaluation.verdict["passed"])
        self.assertIn("blocked by the machine", evaluation.verdict["failed"][0])
        self.assertIn("INCONCLUSIVE", to_markdown(evaluation))

    def test_low_memory_is_also_not_run(self):
        provider = OllamaProvider("qwen2.5-coder:3b", role=CODE, list_models=lambda: {"qwen2.5-coder:3b"}, free_ram=lambda: 1.0, loaded_models=set,
                                  post=lambda u, p, t: self.fail("must not be called"))
        self.assertEqual(evaluate(provider).status, "not_run")


class Reports(unittest.TestCase):
    def test_json_and_markdown_are_written_and_say_what_was_and_was_not_proven(self):
        evaluation = evaluate(FakeModel(), only=["expense_tracker"])
        with tempfile.TemporaryDirectory() as folder:
            json_path, md_path = write_report(evaluation, Path(folder))
            data = json.loads(json_path.read_text(encoding="utf-8"))
            text = md_path.read_text(encoding="utf-8")
        self.assertEqual(data["runs"][0]["requirement_id"], "expense_tracker")
        self.assertIn("generated code was not executed", data["note"])
        self.assertIn("| expense_tracker | yes |", text)
        self.assertIn("owner must also record the approval", text)

    def test_the_command_line_records_a_missing_model_without_downloading_anything(self):
        with tempfile.TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_models.py"), "--model", "qwen2.5-coder:7b",
                                   "--out", folder], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 2)              # an unregistered model is refused outright
            self.assertIn("not registered", done.stderr)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
