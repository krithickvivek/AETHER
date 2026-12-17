"""Task understanding through the API (Mission 2.6 Checkpoint A): the stored analysis, automatic follow-up detection, the project
choice, the typed plan and the refusal to approve what AETHER cannot do. Real app, Manager and stores; nothing leaves temp folders."""

import unittest

try:
    from api_support import API, CALCULATOR, TODO
    from test_api_projects import ORIGIN, ProjectApiTestCase
except ImportError:
    from tests.api_support import API, CALCULATOR, TODO
    from tests.test_api_projects import ORIGIN, ProjectApiTestCase

from aether.context import RunStore
from aether.projects import ProjectStore


def _wait_for_job(self, job_id):
    import time
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and self.get(f"/jobs/{job_id}").json()["state"] == "running":
        time.sleep(0.01)


ProjectApiTestCase.wait_for_job = _wait_for_job


class AnalysisInTheRunTests(ProjectApiTestCase):
    def test_a_run_carries_what_was_understood(self):
        body = self.planned(CALCULATOR)
        analysis = self.get(f"/runs/{body['run_id']}").json()["analysis"]
        self.assertEqual(analysis["intent"], "build_new")
        self.assertTrue(analysis["evidence"])
        self.assertTrue(analysis["capability"]["executable"])
        self.assertEqual(analysis["capability"]["route"], "template")
        self.assertEqual({r["key"] for r in analysis["capability"]["routes"]}, {"template", "generate", "inspect", "engineer", "modify", "snapshot_report", "design"})
        self.assertEqual(analysis["follow_up"]["decision"], "new")

    def test_a_build_with_no_template_is_understood_and_says_it_is_not_executable_here(self):
        body = self.planned("Build an expense tracker with monthly budgets")
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual(run["analysis"]["intent"], "build_new")
        self.assertFalse(run["analysis"]["capability"]["executable"])
        self.assertTrue(run["analysis"]["capability"]["next_steps"])
        self.assertFalse(run["actions"]["can_approve"])   # unchanged behaviour: no template fits

    def test_a_run_made_before_this_feature_has_no_analysis_and_is_unaffected(self):
        body = self.planned(CALCULATOR)
        store = RunStore()
        context = store.load(body["run_id"])
        context.notes.pop("analysis", None)
        store.save(context)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertIsNone(run["analysis"])
        self.assertTrue(run["actions"]["can_approve"])


class FollowUpApiTests(ProjectApiTestCase):
    def test_a_follow_up_naming_the_project_continues_it_without_a_project_id(self):
        first = self.planned(CALCULATOR)
        name = first["project_name"]
        second = self.planned(f"Also add a power operator to the {name.lower()}")
        self.assertEqual(second["project_id"], first["project_id"], second)
        self.assertFalse(second["project_created"])
        self.assertEqual(second["task_sequence"], 2)
        analysis = self.get(f"/runs/{second['run_id']}").json()["analysis"]
        self.assertEqual(analysis["follow_up"]["decision"], "continue")
        self.assertTrue(analysis["follow_up"]["evidence"])
        self.assertEqual(len(self.get("/projects").json()["projects"]), 1)

    def test_an_unrelated_prompt_starts_a_new_project(self):
        a = self.planned(CALCULATOR)
        b = self.planned(TODO)
        self.assertNotEqual(a["project_id"], b["project_id"])

    def test_new_project_forces_a_separate_project(self):
        a = self.planned(CALCULATOR)
        b = self.planned(CALCULATOR + " Make it a separate project.", new_project=True)
        self.assertNotEqual(a["project_id"], b["project_id"])
        self.assertTrue(b["project_created"])

    def test_a_request_about_existing_work_with_several_projects_asks_and_starts_nothing(self):
        self.planned(CALCULATOR)
        self.planned(TODO)
        runs_before = len(RunStore().list_runs())
        response = self.post_run("Debug my app")
        self.assertEqual(response.status_code, 409, response.text)
        error = response.json()["error"]
        self.assertEqual(error["code"], "project_choice_required")
        candidates = error["details"]["candidates"]
        self.assertGreaterEqual(len(candidates), 2)
        self.assertEqual(len(RunStore().list_runs()), runs_before)   # nothing was created
        self.assertEqual(len(ProjectStore(RunStore()).list_projects()), 2)
        # the caller answers the question by naming a project
        chosen = self.planned("Debug my app", project_id=candidates[0]["project_id"])
        self.assertEqual(chosen["project_id"], candidates[0]["project_id"])

    def test_the_choice_can_also_be_a_new_project(self):
        self.planned(CALCULATOR)
        self.planned(TODO)
        body = self.planned("Debug my app", new_project=True)
        self.assertTrue(body["project_created"])

    def test_a_replay_of_the_same_idempotency_key_is_not_asked_again(self):
        self.planned(CALCULATOR)
        headers = {"Origin": ORIGIN, "Idempotency-Key": "understand-1"}
        first = self.client.post(f"{API}/runs", json={"requirement": "Add dark mode to the pages", "planner": "rule"}, headers=headers)
        second = self.client.post(f"{API}/runs", json={"requirement": "Add dark mode to the pages", "planner": "rule"}, headers=headers)
        self.assertEqual(first.status_code, second.status_code)
        if first.status_code == 202:   # let the planning job finish before the temporary folder is removed
            self.wait_for_job(first.json()["job_id"])


class ClarificationTests(ProjectApiTestCase):
    def test_a_request_that_cannot_be_understood_asks_and_starts_nothing(self):
        for text in ("hello", "asdf", "Do something useful"):
            response = self.post_run(text)
            self.assertEqual(response.status_code, 422, text)
            error = response.json()["error"]
            self.assertEqual(error["code"], "clarification_needed", text)
            self.assertTrue(error["details"]["questions"])
        self.assertEqual(RunStore().list_runs(), [])
        self.assertEqual(ProjectStore(RunStore()).list_projects(), [])

    def test_a_clear_request_is_not_asked(self):
        self.planned("Build a calculator")

    def test_the_manager_stored_its_understanding_in_the_brief(self):
        body = self.planned(CALCULATOR)
        context = RunStore().load(body["run_id"])
        self.assertEqual(context.brief.intent, "build_new")
        self.assertTrue(context.brief.capability["executable"])


class UnsupportedApprovalTests(ProjectApiTestCase):
    def test_an_unclear_run_that_reached_the_store_cannot_be_approved_either(self):
        """A run made through the core path (not the API's front door) with an unclear request is still refused at approval,
        never silently built from a template."""
        body = self.planned(CALCULATOR)
        store = RunStore()
        context = store.load(body["run_id"])
        from aether.understanding import analyse
        import json
        analysis = analyse("hello")
        context.notes["analysis"] = json.dumps(analysis.to_dict())
        store.save(context)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertFalse(run["actions"]["can_approve"])
        response = self.client.post(f"{API}/runs/{body['run_id']}/approve", json={"note": ""}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "clarification_needed")
        self.assertEqual(self.get(f"/runs/{body['run_id']}").json()["status"], "awaiting_approval")

    def test_a_model_sourced_reading_cannot_be_approved_even_for_a_template_buildable_request(self):
        """A stored run whose analysis came from the local model (however confident, however buildable the request) is refused at
        approval: model confidence alone never authorises execution. Checks both the view (can_approve) and the approve endpoint."""
        body = self.planned(CALCULATOR)
        store = RunStore()
        context = store.load(body["run_id"])
        import json
        from aether.understanding import analyse
        analysis = analyse(CALCULATOR)
        self.assertEqual((analysis.intent, analysis.source), ("build_new", "rules"))
        analysis.source, analysis.confidence = "model", 0.99
        context.notes["analysis"] = json.dumps(analysis.to_dict())
        store.save(context)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual(run["analysis"]["source"], "model")
        self.assertFalse(run["actions"]["can_approve"])
        response = self.client.post(f"{API}/runs/{body['run_id']}/approve", json={"note": ""}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "clarification_needed")
        self.assertEqual(self.get(f"/runs/{body['run_id']}").json()["status"], "awaiting_approval")

    def test_an_override_cannot_get_an_unsupported_request_through(self):
        body = self.planned("Fix the crash in my calculator when dividing by zero", new_project=True)
        response = self.client.post(f"{API}/runs/{body['run_id']}/approve",
                                    json={"note": "", "override": "calculator", "acknowledged": True}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "no_executable_route")


class NonBuildRequestTests(ProjectApiTestCase):
    def debug_run(self):
        project = self.planned(CALCULATOR)
        return project, self.planned("Fix the crash in my calculator when dividing by zero", project_id=project["project_id"])

    def test_a_debug_request_gets_a_debug_plan_not_a_build_plan(self):
        _, body = self.debug_run()
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual(run["analysis"]["intent"], "fix_defect")
        descriptions = " ".join(step["description"] for step in run["plan"]["steps"]).lower()
        self.assertIn("reproduce", descriptions)
        self.assertNotIn("technology stack", descriptions)

    def test_a_debug_request_cannot_be_approved_and_says_why(self):
        _, body = self.debug_run()
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertFalse(run["actions"]["can_approve"])
        self.assertIn("ingestion", run["actions"]["disabled_reason"].lower())
        self.assertFalse(run["analysis"]["capability"]["executable"])
        response = self.client.post(f"{API}/runs/{body['run_id']}/approve", json={"note": ""}, headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "no_executable_route")
        after = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual(after["status"], "awaiting_approval")   # still waiting: nothing was built, nothing was lost
        self.assertEqual(after["files"], [] if "files" in after else [])

    def test_the_build_flow_is_unchanged(self):
        body = self.planned(CALCULATOR)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertTrue(run["actions"]["can_approve"])
        descriptions = " ".join(step["description"] for step in run["plan"]["steps"]).lower()
        self.assertIn("technology stack", descriptions)


if __name__ == "__main__":
    unittest.main()
