"""Projects through the API (Mission 2.6 P0): automatic creation by POST /runs, follow-ups, read endpoints, legacy runs and the
one-executing-task-per-project rule. The real app, Manager, stores and job registry are used; nothing leaves temp folders."""

import threading
import time
import unittest

try:
    from api_support import API, BASE_URL, CALCULATOR, TODO, ApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, CALCULATOR, TODO, ApiTestCase

from aether.context import RunStore
from aether.projects import ProjectStore

ORIGIN = "http://localhost:8765"


class ProjectApiTestCase(ApiTestCase):
    def post_run(self, requirement=CALCULATOR, **extra):
        response = self.client.post(f"{API}/runs", json={"requirement": requirement, "planner": "rule", **extra},
                                    headers={"Origin": ORIGIN})
        return response

    def planned(self, requirement=CALCULATOR, **extra):
        response = self.post_run(requirement, **extra)
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        job_id = body["job_id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.get(f"/jobs/{job_id}").json()["state"] == "running":
            time.sleep(0.01)
        self.assertEqual(self.get(f"/jobs/{job_id}").json()["state"], "succeeded")
        return body


class AutomaticCreationTests(ProjectApiTestCase):
    def test_a_new_prompt_creates_a_named_project_and_joins_it(self):
        body = self.planned(TODO)
        self.assertTrue(body["project_created"])
        self.assertEqual(body["task_sequence"], 1)
        self.assertTrue(2 <= len(body["project_name"].split()) <= 4, body["project_name"])
        project = self.get(f"/projects/{body['project_id']}").json()
        self.assertEqual(project["name"], body["project_name"])
        self.assertEqual([t["run_id"] for t in project["tasks"]], [body["run_id"]])
        self.assertEqual(project["tasks"][0]["sequence"], 1)
        self.assertEqual(project["task_count"], 1)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual((run["project_id"], run["task_sequence"]), (body["project_id"], 1))

    def test_a_follow_up_with_the_project_id_continues_that_project(self):
        first = self.planned(TODO)
        second = self.planned("Add a dark theme to the pages", project_id=first["project_id"])
        self.assertFalse(second["project_created"])
        self.assertEqual((second["project_id"], second["task_sequence"]), (first["project_id"], 2))
        project = self.get(f"/projects/{first['project_id']}").json()
        self.assertEqual([t["run_id"] for t in project["tasks"]], [first["run_id"], second["run_id"]])
        self.assertEqual(len(self.get("/projects").json()["projects"]), 1)   # no duplicate project

    def test_each_project_keeps_its_own_tasks(self):
        a = self.planned(TODO)
        b = self.planned(CALCULATOR)
        self.assertNotEqual(a["project_id"], b["project_id"])
        for body in (a, b):
            tasks = self.get(f"/projects/{body['project_id']}").json()["tasks"]
            self.assertEqual([t["run_id"] for t in tasks], [body["run_id"]])

    def test_an_unknown_project_id_is_refused_without_creating_anything(self):
        response = self.post_run(CALCULATOR, project_id="doesnotexist")
        self.assert_error(response, 404, "project_not_found")
        self.assertFalse((self.runs / "projects").exists())
        self.assertEqual(RunStore().list_runs(), [])

    def test_an_invalid_project_id_is_a_validation_error(self):
        self.assert_error(self.post_run(CALCULATOR, project_id="../x"), 422, "invalid_request")

    def test_an_idempotent_replay_does_not_create_a_second_project(self):
        headers = {"Origin": ORIGIN, "Idempotency-Key": "k-1"}
        body = {"requirement": CALCULATOR, "planner": "rule"}
        first = self.client.post(f"{API}/runs", json=body, headers=headers)
        again = self.client.post(f"{API}/runs", json=body, headers=headers)
        self.assertEqual(first.status_code, 202)
        self.assertEqual(again.headers.get("Idempotent-Replay"), "true")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.get(f"/jobs/{first.json()['job_id']}").json()["state"] == "running":
            time.sleep(0.01)
        self.assertEqual(len(self.get("/projects").json()["projects"]), 1)

    def test_the_run_still_stops_at_checkpoint_a_like_before(self):
        body = self.planned(CALCULATOR)
        run = self.get(f"/runs/{body['run_id']}").json()
        self.assertEqual(run["status"], "awaiting_approval")
        self.assertEqual(run["files"], [])


class ReadEndpointTests(ProjectApiTestCase):
    def test_the_list_is_empty_on_a_fresh_store(self):
        self.assertEqual(self.get("/projects").json(), {"projects": [], "ungrouped_runs": 0})

    def test_legacy_runs_stay_ungrouped_and_keep_working(self):
        context, _ = self.make_run(CALCULATOR)   # created by the core, before/without projects
        listing = self.get("/projects").json()
        self.assertEqual((listing["projects"], listing["ungrouped_runs"]), ([], 1))
        run = self.get(f"/runs/{context.run_id}").json()
        self.assertIsNone(run["project_id"])
        self.assertEqual(run["status"], "awaiting_approval")

    def test_ungrouped_count_ignores_grouped_runs(self):
        self.planned(CALCULATOR)
        self.make_run(TODO)
        self.assertEqual(self.get("/projects").json()["ungrouped_runs"], 1)

    def test_an_unknown_project_is_a_404(self):
        self.assert_error(self.get("/projects/nope"), 404, "project_not_found")

    def test_a_damaged_project_is_a_422_and_does_not_break_the_list(self):
        good = self.planned(CALCULATOR)
        bad = self.planned(TODO)
        (self.runs / "projects" / bad["project_id"] / "project.json").write_text("{broken", encoding="utf-8")
        self.assert_error(self.get(f"/projects/{bad['project_id']}"), 422, "project_unreadable")
        self.assertEqual([p["project_id"] for p in self.get("/projects").json()["projects"]], [good["project_id"]])

    def test_a_missing_task_run_is_reported_not_dropped(self):
        body = self.planned(CALCULATOR)
        ProjectStore(RunStore()).commit(ProjectStore(RunStore()).plan_assignment("x", body["project_id"]), "ghostrun1234")
        project = self.get(f"/projects/{body['project_id']}").json()
        self.assertEqual(project["unreadable_tasks"], ["ghostrun1234"])
        self.assertEqual(len(project["tasks"]), 1)

    def test_no_response_leaks_a_local_path(self):
        body = self.planned(TODO)
        self.assert_no_private_text(self.get("/projects"))
        self.assert_no_private_text(self.get(f"/projects/{body['project_id']}"))

    def test_projects_cannot_be_written_through_their_own_routes(self):
        for method in ("post", "put", "delete", "patch"):
            response = getattr(self.client, method)(f"{API}/projects", headers={"Origin": ORIGIN})
            self.assertEqual(response.status_code, 405, method)


class OneExecutingTaskTests(ProjectApiTestCase):
    def hold_job(self, run_id):
        """Make the job registry believe an approve job is executing for `run_id` (a real job that waits for the test)."""
        release, started = threading.Event(), threading.Event()

        def work(ctx):
            started.set()
            release.wait(10)

        self.app.state.jobs.submit("approve", work, run_id=run_id)
        self.assertTrue(started.wait(5))
        self.addCleanup(release.set)
        return release

    def approve(self, run_id):
        return self.client.post(f"{API}/runs/{run_id}/approve", json={}, headers={"Origin": ORIGIN})

    def finish(self, response):
        """An accepted approval really runs the Developer on a job: wait for it so the temp folder can be removed."""
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["job"]["job_id"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.get(f"/jobs/{job_id}").json()["state"] == "running":
            time.sleep(0.02)
        self.assertNotEqual(self.get(f"/jobs/{job_id}").json()["state"], "running")

    def test_a_second_task_cannot_start_executing_while_another_is(self):
        first = self.planned(CALCULATOR)
        second = self.planned("Another calculator with a power operator", project_id=first["project_id"])
        self.hold_job(first["run_id"])
        error = self.assert_error(self.approve(second["run_id"]), 409, "project_busy")
        self.assertEqual(error["details"], {"active_run_id": first["run_id"]})
        self.assertEqual(self.get(f"/runs/{second['run_id']}").json()["status"], "awaiting_approval")   # nothing recorded
        self.assertEqual(self.get(f"/projects/{first['project_id']}").json()["active_run_id"], first["run_id"])

    def test_tasks_of_other_projects_are_not_blocked(self):
        a = self.planned(CALCULATOR)
        b = self.planned(TODO)
        self.hold_job(a["run_id"])
        self.finish(self.approve(b["run_id"]))

    def test_planning_and_reading_stay_available_while_a_task_executes(self):
        a = self.planned(CALCULATOR)
        self.hold_job(a["run_id"])
        self.assertEqual(self.post_run("Another calculator with a power operator", project_id=a["project_id"]).status_code, 202)
        self.assertEqual(self.get(f"/runs/{a['run_id']}").status_code, 200)
        self.assertEqual(self.get(f"/projects/{a['project_id']}").status_code, 200)

    def test_an_ungrouped_run_is_never_limited_by_a_project(self):
        a = self.planned(CALCULATOR)
        legacy, _ = self.make_run(TODO)
        self.hold_job(a["run_id"])
        self.finish(self.approve(legacy.run_id))


if __name__ == "__main__":
    unittest.main()
