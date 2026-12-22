"""Evidence of the Architect's model requests (aether/model_evidence.py): what is kept, where, how it is protected, and that
generation itself behaves exactly as before."""

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from aether.architect import (
    DATA_MODEL_SYSTEM, EVIDENCE_NOTE, GENERATION_KEY, ArchitectAgent, DataModelDesigner, FallbackArchitect, LLMArchitect,
    RuleBasedArchitect, generation_from_notes,
)
from aether.context import DONE, FAILED, ProjectContext, RunStore
from aether.llm import OllamaProvider, ProviderMemoryRefused, ProviderTruncated, ProviderUnavailable, ScriptedProvider
from aether.model_evidence import (
    EVIDENCE_FILE, MAX_CALLS, MAX_REASON_CHARS, MAX_RESPONSE_CHARS, evidence_path, main, make_call, read_evidence,
    summary_lines, write_evidence,
)
from aether.models import Plan, PlanStep, TaskBrief
from aether2_support import architecture_json
from test_aether2_api import EXPENSE, GenerationApiCase

MODEL = {"tables": [
    {"name": "users", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "email", "type": "text", "unique": True}]},
    {"name": "posts", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "user_id", "type": "integer", "references": "users.id"}]}],
    "relationships": [{"from": "users", "to": "posts", "cardinality": "one-to-many", "field": "user_id"}]}
BAD_MODEL = copy.deepcopy(MODEL)
BAD_MODEL["tables"][1]["fields"][1]["references"] = "authors.id"
FIXTURE = Path(__file__).parent / "data" / "architect_llama3.2-1b_2026-12-21.json"


# The request matches the scripted architecture (an Expense entity), so these tests see the architecture accepted as before;
# a design that misses what the request names is answered with a coverage correction (tests/test_requirement_coverage.py).
def _context(features=("database",), requirement="Build an expense tracker that saves expenses in a database"):
    context = ProjectContext.new(requirement)
    context.brief = TaskBrief(requirement, list(features))
    context.plan = Plan(requirement, "test", [PlanStep("Build", "Write the schema")])
    return context


class EvidenceCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RunStore(Path(temp.name))

    def run_architect(self, *answers, provider=None, features=("database",), fallback=True, store=True):
        provider = provider or ScriptedProvider(list(answers))
        architect = FallbackArchitect(LLMArchitect(provider), RuleBasedArchitect()) if fallback else LLMArchitect(provider)
        agent = ArchitectAgent(architect, data_modeler=DataModelDesigner(provider), evidence_store=self.store if store else None)
        context = _context(features)
        result = agent.run(context)
        context.notes.update(result.notes)
        return context, result, agent

    def calls(self, context):
        return read_evidence(self.store, context.run_id)["calls"]

    def shape(self, calls):
        return [(c["request"], c["attempt"], c["outcome"], c["failure_stage"], c["retried"]) for c in calls]


class EvidenceTests(EvidenceCase):
    def test_a_successful_first_attempt_records_both_requests(self):
        architecture = architecture_json()
        context, result, _ = self.run_architect(architecture, json.dumps(MODEL))
        self.assertEqual(result.status, DONE)
        calls = self.calls(context)
        self.assertEqual(self.shape(calls), [("architecture", 1, "accepted", None, False), ("data_model", 1, "accepted", None, False)])
        first = calls[0]
        self.assertEqual((first["model"], first["max_attempts"], first["reason"]), ("scripted", 2, ""))
        self.assertEqual(first["response"], architecture, "the raw answer, exactly as received")
        self.assertEqual((first["response_chars"], first["response_truncated"]), (len(architecture), False))
        self.assertEqual(len(first["response_sha256"]), 64)
        start, finish = datetime.fromisoformat(first["started_at"]), datetime.fromisoformat(first["finished_at"])
        self.assertIsNotNone(start.tzinfo)
        self.assertLessEqual(start, finish)
        self.assertIn("2 model request(s) recorded in the run folder", context.notes[EVIDENCE_NOTE])
        self.assertEqual(summary_lines(read_evidence(self.store, context.run_id))[-2:],
                         ["architecture: accepted on the first attempt", "data_model: accepted on the first attempt"])

    def test_the_prompt_is_not_stored(self):
        context, _, _ = self.run_architect(architecture_json(), json.dumps(MODEL))
        text = evidence_path(self.store, context.run_id).read_text(encoding="utf-8")
        self.assertNotIn("Build an expense tracker that saves expenses in a database", text, "the requirement is in the run already")
        self.assertNotIn("Design the database for this project", text)
        self.assertTrue(all(c["prompt_chars"] > 0 and len(c["prompt_sha256"]) == 64 for c in self.calls(context)))

    def test_a_rejected_first_attempt_and_a_retry_that_corrects_it(self):
        context, _, _ = self.run_architect(architecture_json(), "Here is your model: tables users, posts", json.dumps(MODEL))
        calls = self.calls(context)
        self.assertEqual(self.shape(calls)[1:], [("data_model", 1, "rejected", "parse", True), ("data_model", 2, "accepted", None, False)])
        self.assertEqual(calls[1]["reason"], "The answer was not valid JSON.")
        self.assertEqual(calls[1]["response"], "Here is your model: tables users, posts")
        self.assertIn("data_model: accepted after 1 rejected attempt(s); the retry corrected it",
                      summary_lines(read_evidence(self.store, context.run_id)))

    def test_both_attempts_failing_validation(self):
        context, _, _ = self.run_architect(architecture_json(), json.dumps(BAD_MODEL))
        calls = self.calls(context)
        self.assertEqual(self.shape(calls)[1:], [("data_model", 1, "rejected", "validation", True), ("data_model", 2, "rejected", "validation", False)])
        self.assertEqual([c["reason"] for c in calls[1:]], generation_from_notes(context.notes)["problems"], "the exact rejection reasons")
        self.assertIn("authors", calls[2]["reason"])
        self.assertIn("data_model: not accepted after 2 attempt(s)", summary_lines(read_evidence(self.store, context.run_id)))

    def test_a_rejected_architecture_keeps_the_recorded_answers(self):
        recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
        answers = [recorded["attempt_1"]["answer"], recorded["attempt_2"]["answer"]]
        context, result, _ = self.run_architect(*answers, json.dumps(MODEL))
        self.assertEqual(result.status, DONE, "the rule-based design is used, as before")
        calls = self.calls(context)
        self.assertEqual(self.shape(calls), [("architecture", 1, "rejected", "validation", True), ("architecture", 2, "rejected", "validation", False),
                                             ("data_model", 1, "accepted", None, False)])
        self.assertEqual([c["response"] for c in calls[:2]], answers)
        self.assertTrue(all(c["reason"] == "An entity field must be text." for c in calls[:2]))

    def test_an_architecture_failure_without_a_fallback_is_still_recorded(self):
        context, result, _ = self.run_architect("not json", fallback=False, features=())
        self.assertEqual(result.status, FAILED)
        self.assertEqual(self.shape(self.calls(context)), [("architecture", 1, "rejected", "parse", True), ("architecture", 2, "rejected", "parse", False)])

    def test_a_cut_off_answer_keeps_what_was_received(self):
        context, _, _ = self.run_architect(ProviderTruncated("The answer was cut off at 1500 tokens.", partial='{"app_type": "cli'),
                                           architecture_json(), json.dumps(MODEL))
        first = self.calls(context)[0]
        self.assertEqual((first["outcome"], first["failure_stage"], first["response"], first["retried"]), ("failed", "truncated", '{"app_type": "cli', True))

    def test_a_project_without_a_database_records_only_the_architecture_request(self):
        context, _, _ = self.run_architect(architecture_json(), features=())
        self.assertEqual(self.shape(self.calls(context)), [("architecture", 1, "accepted", None, False)])

    def test_the_rule_based_architect_records_nothing(self):
        agent = ArchitectAgent(RuleBasedArchitect(), evidence_store=self.store)
        context = _context()
        result = agent.run(context)
        self.assertNotIn(EVIDENCE_NOTE, {k for k, v in result.notes.items() if v})
        self.assertFalse(evidence_path(self.store, context.run_id).exists())


class ProviderFailureTests(EvidenceCase):
    """The real OllamaProvider's own checks, with nothing sent to a model."""

    def provider(self, installed=None, free=8.0, error=None):
        def list_models():
            if error:
                raise error
            return installed
        sent = []
        provider = OllamaProvider("llama3.2:1b", list_models=list_models, free_ram=lambda: free, loaded_models=lambda: set(),
                                  post=lambda *a: sent.append(a) or {})
        return provider, sent

    def test_an_unreachable_model_is_recorded_as_such_and_not_asked_again(self):
        provider, sent = self.provider(error=OSError("connection refused"))
        context, result, _ = self.run_architect(provider=provider)
        self.assertEqual(result.status, DONE)
        self.assertEqual(self.shape(self.calls(context)), [("architecture", 1, "failed", "model_unreachable", False),
                                                           ("data_model", 1, "failed", "model_unreachable", False)])
        self.assertEqual(self.calls(context)[0]["response"], "")
        self.assertEqual(sent, [])

    def test_a_missing_model_is_unreachable_too(self):
        provider, _ = self.provider(installed={"something-else"})
        context, _, _ = self.run_architect(provider=provider)
        self.assertEqual(self.calls(context)[0]["failure_stage"], "model_unreachable")
        self.assertIn("not downloaded", self.calls(context)[0]["reason"])

    def test_a_memory_guard_refusal_is_recorded_and_the_guard_still_refuses(self):
        provider, sent = self.provider(installed={"llama3.2:1b"}, free=0.4)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AETHER_SKIP_RAM_CHECK", None)
            with self.assertRaises(ProviderMemoryRefused):
                provider.preflight()
            context, _, _ = self.run_architect(provider=provider)
        calls = self.calls(context)
        self.assertEqual([(c["request"], c["failure_stage"]) for c in calls], [("architecture", "memory_guard"), ("data_model", "memory_guard")])
        self.assertIn("Only 0.4 GB of memory is free", calls[0]["reason"])
        self.assertEqual(sent, [], "the model was never asked")

    def test_the_new_exception_types_are_still_provider_errors(self):
        from aether.llm import ProviderError
        self.assertTrue(issubclass(ProviderUnavailable, ProviderError) and issubclass(ProviderMemoryRefused, ProviderError))


class IsolationTests(EvidenceCase):
    def test_each_run_has_its_own_evidence(self):
        first, _, _ = self.run_architect(architecture_json(summary="First run only."), json.dumps(MODEL))
        second, _, _ = self.run_architect(architecture_json(summary="Second run only."), features=())
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertEqual(len(self.calls(first)), 2)
        self.assertEqual(len(self.calls(second)), 1)
        self.assertNotIn("First run only.", evidence_path(self.store, second.run_id).read_text(encoding="utf-8"))
        self.assertEqual(evidence_path(self.store, first.run_id).parent, self.store.run_dir(first.run_id))
        self.assertFalse(evidence_path(self.store, first.run_id).is_relative_to(self.store.workspace_dir(first.run_id)), "never in the project")

    def test_a_file_copied_to_another_run_is_refused(self):
        first, _, _ = self.run_architect(architecture_json(), features=())
        other = self.store.run_dir("abc123")
        other.mkdir(parents=True)
        (other / EVIDENCE_FILE).write_text(evidence_path(self.store, first.run_id).read_text(encoding="utf-8"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not a valid evidence file"):
            read_evidence(self.store, "abc123")

    def test_a_run_id_cannot_leave_the_runs_folder(self):
        with self.assertRaises(ValueError):
            write_evidence(self.store, "../elsewhere", [])

    def test_a_write_problem_never_fails_the_run(self):
        context = _context(features=())
        self.store.root.mkdir(parents=True, exist_ok=True)
        self.store.run_dir(context.run_id).write_text("a file where the run folder should be", encoding="utf-8")
        provider = ScriptedProvider([architecture_json()])
        result = ArchitectAgent(FallbackArchitect(LLMArchitect(provider), RuleBasedArchitect()), data_modeler=DataModelDesigner(provider),
                                evidence_store=self.store).run(context)
        self.assertEqual(result.status, DONE)
        self.assertIn("could not be saved", result.notes[EVIDENCE_NOTE])

    def test_without_run_storage_the_records_stay_in_memory(self):
        context, _, agent = self.run_architect(architecture_json(), features=(), store=False)
        self.assertEqual(len(agent.last_evidence), 1)
        self.assertIn("not recorded (no run storage)", context.notes[EVIDENCE_NOTE])
        self.assertFalse(evidence_path(self.store, context.run_id).exists())


class LimitTests(EvidenceCase):
    def call(self, response="", reason=""):
        return make_call("data_model", "scripted", 1, 2, "2026-12-21T10:00:00.000+00:00", "prompt", response, "rejected", "validation", reason)

    def test_a_long_answer_is_cut_and_its_full_size_kept(self):
        answer = "x" * (MAX_RESPONSE_CHARS * 3)
        call = self.call(answer, "r" * 5000)
        self.assertEqual((len(call.response), call.response_chars, call.response_truncated), (MAX_RESPONSE_CHARS, len(answer), True))
        self.assertEqual(len(call.reason), MAX_REASON_CHARS)

    def test_the_file_keeps_the_newest_records(self):
        write_evidence(self.store, "run1", [self.call(f"answer {i}") for i in range(MAX_CALLS + 5)])
        data = read_evidence(self.store, "run1")
        self.assertEqual((len(data["calls"]), data["dropped"]), (MAX_CALLS, 5))
        self.assertEqual(data["calls"][-1]["response"], f"answer {MAX_CALLS + 4}")
        self.assertIn("(5 older record(s) were dropped", summary_lines(data)[-1])

    def test_an_unknown_outcome_or_stage_is_refused(self):
        with self.assertRaises(ValueError):
            make_call("data_model", "m", 1, 2, "t", "p", "", "maybe")
        with self.assertRaises(ValueError):
            make_call("data_model", "m", 1, 2, "t", "p", "", "rejected", "somewhere")


class RedactionTests(EvidenceCase):
    def test_secrets_environment_values_and_the_home_folder_are_redacted(self):
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        key = "sk-" + "abcdefghijklmnopqrstuvwxyz123456"
        home = str(Path.home())
        answer = f'{{"note": "use {token} and {key}", "db_password": "hunter2hunter2", "env": "s3cretValue99", "path": "{home}"}}'
        with mock.patch.dict(os.environ, {"AETHER_TEST_API_TOKEN": "s3cretValue99"}):
            call = make_call("architecture", "scripted", 1, 2, "t", "p", answer, "rejected", "validation", f"failed near {key}")
        for secret in (token, key, "hunter2hunter2", "s3cretValue99"):
            self.assertNotIn(secret, call.response + call.reason)
        self.assertNotIn(home, call.response)
        self.assertIn("[redacted]", call.response)

    def test_stored_evidence_contains_no_secret_from_the_answer(self):
        key = "sk-" + "zyxwvutsrqponmlkjihgfedcba654321"
        context, _, _ = self.run_architect(architecture_json(summary=f"Uses the key {key} at start."), features=())
        self.assertNotIn(key, evidence_path(self.store, context.run_id).read_text(encoding="utf-8"))


class UnchangedBehaviourTests(EvidenceCase):
    def test_recording_does_not_change_what_the_architect_decides(self):
        cases = [(architecture_json(), json.dumps(MODEL)), (architecture_json(), json.dumps(BAD_MODEL)),
                 ("not json", "not json", json.dumps(MODEL)), (architecture_json(), "nope", json.dumps(MODEL))]
        for answers in cases:
            with self.subTest(answers=[a[:20] for a in answers]):
                recorded, _, _ = self.run_architect(*answers)
                plain, _, _ = self.run_architect(*answers, store=False)
                for key in ("architecture", GENERATION_KEY, "data_model_note", "architect_source", "architect_fallback"):
                    self.assertEqual(recorded.notes.get(key), plain.notes.get(key), key)

    def test_the_retry_limits_are_unchanged(self):
        context, _, _ = self.run_architect("bad", "bad", "bad", "bad", "bad")
        calls = self.calls(context)
        self.assertEqual([c["request"] for c in calls], ["architecture", "architecture", "data_model", "data_model"])


class ReaderTests(EvidenceCase):
    def test_the_local_reader_prints_the_summary_and_on_request_the_raw_answers(self):
        context, _, _ = self.run_architect(architecture_json(), "first try", json.dumps(MODEL))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main([context.run_id, "--runs-dir", str(self.store.root)]), 0)
        self.assertIn("data_model attempt 1/2 (scripted", out.getvalue())
        self.assertIn("rejected at parse: The answer was not valid JSON. -> retried", out.getvalue())
        self.assertNotIn("first try", out.getvalue(), "raw answers only with --raw")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main([context.run_id, "--runs-dir", str(self.store.root), "--raw"])
        self.assertIn("----- data_model attempt 1 raw answer -----\nfirst try", out.getvalue())

    def test_a_damaged_file_is_reported_not_guessed(self):
        self.store.run_dir("run2").mkdir(parents=True)
        (self.store.run_dir("run2") / EVIDENCE_FILE).write_text("{not json", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["run2", "--runs-dir", str(self.store.root)]), 1)
        self.assertIn("could not be read", err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["run3", "--runs-dir", str(self.store.root)]), 0)
        self.assertIn("has no recorded model requests", out.getvalue())


MARKER = "zq-marker-7f3e"


class ApiExposureTests(GenerationApiCase):
    """Through the real API: the evidence is written in the run's folder, and no API response carries a raw answer."""

    def test_raw_answers_are_kept_on_disk_and_never_served(self):
        # The marker is only in the rejected data-model answers, which nothing user-facing quotes.
        self.app.state.code_provider = ScriptedProvider([architecture_json(), json.dumps({"tables": [], "comment": MARKER})])
        run_id, _ = self.plan(EXPENSE)
        from aether.context import RunStore as Store
        evidence = read_evidence(Store(self.runs), run_id)
        self.assertTrue(any(MARKER in c["response"] for c in evidence["calls"]))
        paths = [f"/runs/{run_id}", f"/runs/{run_id}/trace", f"/runs/{run_id}/checkpoint", f"/runs/{run_id}/files",
                 f"/runs/{run_id}/plan.md", f"/runs/{run_id}/engineering", "/history", "/projects", "/agents"]
        project = self.get(f"/runs/{run_id}").json().get("project_id")
        if project:
            paths += [f"/projects/{project}", f"/projects/{project}/conversation"]
        for path in paths:
            response = self.get(path)
            self.assertLess(response.status_code, 500, path)
            self.assertNotIn(MARKER, response.text, path)
            self.assertNotIn("response_sha256", response.text, path)
        for asked in ("model_evidence.json", "../model_evidence.json", "..\\model_evidence.json"):
            response = self.get(f"/runs/{run_id}/files/content", params={"path": asked})
            self.assertNotEqual(response.status_code, 200, asked)
            self.assertNotIn(MARKER, response.text, asked)


if __name__ == "__main__":
    unittest.main()
