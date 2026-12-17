"""AETHER 2.0 Mission 2: the general-purpose pipeline through the real HTTP API.

Real FastAPI app, real JobRegistry threads, real Manager/RunStore/Workspace on temporary folders. Only the language model
is replaced (a FakeModel passed to create_app as `code_provider`); the network is blocked as in every API test."""

import json
import threading
import time
import unittest

from api_support import API, CALCULATOR, ApiTestCase
from aether2_support import EXPENSE_FILES, FakeModel
from aether_api.app import create_app
from aether_api.jobs import JobRegistry
from fastapi.testclient import TestClient

ORIGIN = {"Origin": "http://localhost:8765"}
EXPENSE = "Build an expense tracker to record my daily spending and show the total for each category."


def wait_for(predicate, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("timed out")


class GenerationApiCase(ApiTestCase):
    model_factory = FakeModel

    def setUp(self):
        super().setUp()
        self.model = self.model_factory()
        self.registry = JobRegistry(shutdown_grace=0.5)
        self.app = create_app(self.settings, job_registry=self.registry, code_provider=self.model)
        self.client = TestClient(self.app, base_url="http://localhost:8765")
        self.addCleanup(self.registry.shutdown)

    def post(self, path, body):
        return self.client.post(API + path, json=body, headers=ORIGIN)

    def job(self, job_id):
        return self.get(f"/jobs/{job_id}").json()

    def finished(self, job_id):
        return wait_for(lambda: (j := self.job(job_id))["state"] != "running" and j)

    def plan(self, requirement, build_method="generated", planner="rule", **extra):
        response = self.post("/runs", {"requirement": requirement, "planner": planner, "build_method": build_method, **extra})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        job = self.finished(body["job_id"])
        self.assertEqual(job["state"], "succeeded", job)
        return job["run_id"], job

    def approve(self, run_id, **body):
        response = self.post(f"/runs/{run_id}/approve", body)
        return response

    def files_on_disk(self, run_id):
        root = self.runs / run_id / "workspace"
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if root.exists() else []


class SubmitAndReview(GenerationApiCase):
    def test_a_requirement_with_build_method_generated_shows_the_architecture_before_anything_is_written(self):
        run_id, job = self.plan(EXPENSE)
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "awaiting_approval")
        arch = view["architecture"]
        self.assertEqual([f["path"] for f in arch["files"]], list(EXPENSE_FILES))
        self.assertEqual(arch["language"].lower(), "python")
        self.assertIsNone(view["generation"])
        self.assertEqual(self.files_on_disk(run_id), [])                       # nothing written before approval
        self.assertEqual(view["actions"]["can_approve"], True)                 # even though no template fits
        self.assertEqual([c for c in self.model.calls if "Write the file" in c], [])

    def test_the_checkpoint_offers_the_choice_and_recommends_generation_when_no_template_fits(self):
        run_id, _ = self.plan(EXPENSE)
        generation = self.get(f"/runs/{run_id}/checkpoint").json()["generation"]
        self.assertEqual((generation["template_fits"], generation["recommended"], generation["file_count"]),
                         (False, "generated", len(EXPENSE_FILES)))
        run_id, _ = self.plan(CALCULATOR)
        generation = self.get(f"/runs/{run_id}/checkpoint").json()["generation"]
        self.assertEqual((generation["template_fits"], generation["recommended"]), (True, "template"))

    def test_the_default_build_method_is_todays_pipeline_with_no_architecture_and_no_model(self):
        run_id, _ = self.plan(CALCULATOR, build_method="template")
        view = self.get(f"/runs/{run_id}").json()
        self.assertIsNone(view["architecture"])
        self.assertIsNone(self.get(f"/runs/{run_id}/checkpoint").json()["generation"])
        self.assertEqual(self.model.calls, [])
        response = self.post("/runs", {"requirement": CALCULATOR})              # build_method omitted
        self.assertEqual(response.status_code, 202)
        self.finished(response.json()["job_id"])
        self.assertEqual(self.model.calls, [])

    def test_unknown_build_method_and_strategy_are_refused(self):
        self.assert_error(self.post("/runs", {"requirement": CALCULATOR, "build_method": "magic"}), 422, "invalid_request")
        run_id, _ = self.plan(EXPENSE)
        self.assert_error(self.approve(run_id, strategy="magic"), 422, "invalid_request")
        self.assert_error(self.approve(run_id, strategy="generated", override="calculator", acknowledged=True), 422, "invalid_request")


class ApproveAndGenerate(GenerationApiCase):
    def test_approving_generates_validates_and_records_the_files(self):
        run_id, _ = self.plan(EXPENSE)
        response = self.approve(run_id, strategy="generated")
        self.assertEqual(response.status_code, 202, response.text)
        job = self.finished(response.json()["job"]["job_id"])
        self.assertEqual((job["state"], job["result"]["run_status"], job["result"]["files_count"]), ("succeeded", "completed", len(EXPENSE_FILES)))
        self.assertEqual(self.files_on_disk(run_id), sorted(EXPENSE_FILES))
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["project_type"], "generated")
        generation = view["generation"]
        self.assertEqual((generation["strategy"], generation["requested"], generation["fell_back_to_template"]), ("generated", "generated", False))
        validation = generation["validation"]
        self.assertEqual((validation["status"], validation["consistency"], validation["files_checked"]), ("passed", "passed", len(EXPENSE_FILES)))
        self.assertEqual(validation["rejected_attempts"], [])
        self.assertEqual(sorted(f["path"] for f in view["files"]), sorted(EXPENSE_FILES))
        content = self.get(f"/runs/{run_id}/files/content", params={"path": "README.md"}).json()
        self.assertIn("Expense", content["content"])

    def test_without_a_strategy_a_run_with_no_fitting_template_is_generated(self):
        run_id, _ = self.plan(EXPENSE)
        job = self.finished(self.approve(run_id).json()["job"]["job_id"])
        self.assertEqual(job["result"]["run_status"], "completed")
        self.assertEqual(self.get(f"/runs/{run_id}").json()["project_type"], "generated")

    def test_without_a_strategy_a_fitting_template_still_wins_and_the_model_writes_nothing(self):
        run_id, _ = self.plan(CALCULATOR)
        job = self.finished(self.approve(run_id).json()["job"]["job_id"])
        self.assertEqual(job["result"]["run_status"], "completed")
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["project_type"], view["generation"]["strategy"]), ("calculator", "template"))
        self.assertEqual([c for c in self.model.calls if "Write the file" in c], [])

    def test_the_user_can_choose_generation_even_when_a_template_fits(self):
        run_id, _ = self.plan(CALCULATOR)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        self.assertEqual(self.get(f"/runs/{run_id}").json()["project_type"], "generated")

    def test_a_run_without_an_architecture_cannot_be_generated(self):
        run_id, _ = self.plan(CALCULATOR, build_method="template")
        error = self.assert_error(self.approve(run_id, strategy="generated"), 422, "invalid_strategy")
        self.assertIn("no architecture", error["message"])
        self.assertEqual(self.get(f"/runs/{run_id}").json()["status"], "awaiting_approval")   # nothing was recorded
        self.assertEqual(self.get(f"/runs/{run_id}").json()["approvals"], [])

    def test_rejecting_a_generated_plan_writes_nothing_and_never_calls_the_model_for_code(self):
        run_id, _ = self.plan(EXPENSE)
        response = self.post(f"/runs/{run_id}/reject", {"note": "not what I meant"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "cancelled")
        self.assertEqual(self.files_on_disk(run_id), [])
        self.assertEqual([c for c in self.model.calls if "Write the file" in c], [])

    def test_generation_progress_is_visible_per_file_while_the_job_runs(self):
        release = threading.Event()
        seen = []

        class Slow(FakeModel):
            def complete(self, system, prompt, **kw):
                if "Write the file" in prompt:
                    seen.append(prompt)
                    if len(seen) == 2:
                        release.wait(10)
                return super().complete(system, prompt, **kw)
        self.app.state.code_provider = Slow()
        run_id, _ = self.plan(EXPENSE)
        job_id = self.approve(run_id, strategy="generated").json()["job"]["job_id"]
        progress = wait_for(lambda: (j := self.job(job_id))["progress"]["generation"] and j["progress"])
        self.assertEqual(progress["generation"]["stage"], "file")
        self.assertEqual(progress["generation"]["total"], len(EXPENSE_FILES))
        self.assertIn("Writing", progress["generation"]["detail"])
        wait_for(lambda: self.job(job_id)["progress"]["generation"]["number"] == 2)
        step = self.job(job_id)["progress"]["steps"][3]
        self.assertEqual((step["title"], step["status"]), ("Generated files", "current"))
        self.assertIn("2 of", step["detail"])
        self.assertEqual(self.files_on_disk(run_id), [])                        # validate-before-write: still nothing on disk
        release.set()
        self.assertEqual(self.finished(job_id)["state"], "succeeded")


class FailureAndFallback(GenerationApiCase):
    @staticmethod
    def model_factory():
        return FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "app/core.py" else content)

    def test_failed_generation_with_no_fitting_template_fails_the_run_and_writes_nothing(self):
        run_id, _ = self.plan(EXPENSE)
        job = self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        self.assertEqual(job["state"], "succeeded")                              # the job finished; the run is what failed
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "failed")
        self.assertIn("app/core.py", view["developer_error"])
        self.assertEqual(self.files_on_disk(run_id), [])
        validation = view["generation"]["validation"]
        self.assertEqual(validation["status"], "failed")
        self.assertTrue(any("app/core.py" in p for p in validation["problems"]))
        self.assertTrue(validation["rejected_attempts"])

    def test_failed_generation_with_a_fitting_template_falls_back_and_says_so(self):
        run_id, _ = self.plan(CALCULATOR)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual((view["status"], view["project_type"]), ("completed", "calculator"))
        self.assertTrue(view["generation"]["fell_back_to_template"])
        self.assertEqual(view["generation"]["validation"]["status"], "failed")
        self.assertEqual(self.files_on_disk(run_id), ["README.md", "calculator.py", "tests/__init__.py", "tests/test_calculator.py"])
        self.assertTrue(any(e["agent"] == "Developer" and "template was built instead" in e["detail"] for e in view["events"]))


class ModelUnavailable(GenerationApiCase):
    @staticmethod
    def model_factory():
        from aether.llm import ProviderError, ScriptedProvider
        return ScriptedProvider([ProviderError("The model qwen is not downloaded. Download it with: ollama pull qwen")])

    def test_when_the_model_cannot_be_used_the_architect_falls_back_and_the_run_still_exists(self):
        run_id, _ = self.plan(EXPENSE)
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["architecture"]["source"], "rule-based")
        self.assertIn("ollama pull", view["architecture"]["fallback_reason"])

    def test_generation_then_fails_cleanly_with_the_reason(self):
        run_id, _ = self.plan(EXPENSE)
        self.finished(self.approve(run_id, strategy="generated").json()["job"]["job_id"])
        view = self.get(f"/runs/{run_id}").json()
        self.assertEqual(view["status"], "failed")
        self.assertIn("ollama pull", view["generation"]["validation"]["problems"][0])
        self.assertEqual(self.files_on_disk(run_id), [])


class AiSlotAndModelsEndpoint(GenerationApiCase):
    def test_a_generating_approval_uses_the_single_local_ai_slot_and_a_template_one_does_not(self):
        release = threading.Event()

        class Slow(FakeModel):
            def complete(self, system, prompt, **kw):
                if "Write the file" in prompt:
                    release.wait(10)
                return super().complete(system, prompt, **kw)
        self.app.state.code_provider = Slow()
        first, _ = self.plan(EXPENSE)
        second, _ = self.plan(EXPENSE, new_project=True)   # a separate project: the AI slot, not the project's slot, is under test
        job_id = self.approve(first, strategy="generated").json()["job"]["job_id"]
        busy = self.approve(second, strategy="generated")
        self.assert_error(busy, 429, "planner_busy")
        self.assertEqual(self.get(f"/runs/{second}").json()["approvals"], [])    # nothing recorded for the refused one
        also = self.post("/runs", {"requirement": EXPENSE, "build_method": "generated"})
        self.assert_error(also, 429, "planner_busy")
        release.set()
        self.finished(job_id)
        template_run, _ = self.plan(CALCULATOR, build_method="template")
        self.assertEqual(self.approve(template_run).status_code, 202)           # a template build never needs the slot

    def test_the_models_endpoint_lists_roles_status_license_and_readiness_without_downloading(self):
        body = self.get("/models").json()
        by_key = {(m["role"], m["tag"]): m for m in body["models"]}
        self.assertEqual(set(by_key), {("planner", "llama3.2:1b"), ("code", "llama3.2:1b"), ("code", "qwen2.5-coder:3b")})
        qwen = by_key[("code", "qwen2.5-coder:3b")]
        self.assertEqual((qwen["status"], qwen["is_default"], qwen["in_use"]), ("candidate", False, False))
        self.assertEqual(qwen["license_name"], "Qwen Research License")
        self.assertIsNone(qwen["installed"])                                      # Ollama unreachable (network blocked)
        self.assertFalse(body["ollama_reachable"])
        self.assertTrue(by_key[("code", "llama3.2:1b")]["in_use"])
        self.assertTrue(body["code_ready"])                                       # the injected fake model says it is ready
        self.assertNotIn("qwen2.5-coder:7b", json.dumps(body))


if __name__ == "__main__":
    unittest.main()
