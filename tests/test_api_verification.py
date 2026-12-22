"""GET /api/v1/runs/{id}: the Reviewer's findings and the Tester's report as typed, scrubbed views.

Runs are built with the real core (the same code path as the Streamlit decision), with AETHER_VERIFICATION switched on for
the test. No sandbox is configured, so the Tester reports "unavailable" and nothing runs.
"""

import json
import os
import unittest
from unittest import mock

try:
    from api_support import CALCULATOR, ApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import CALCULATOR, ApiTestCase

from aether.reviewer import NOTES_KEY as REVIEW_KEY
from aether.tester import NOTES_KEY as TEST_KEY


class VerificationViewTests(ApiTestCase):
    def build(self, verification: str):
        env = {"AETHER_VERIFICATION": verification}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("AETHER_SANDBOX", None)
            context, _ = self.make_run(CALCULATOR, approve=True)
        return context

    def test_off_by_default_the_views_are_absent(self):
        context = self.build("off")
        body = self.get(f"/runs/{context.run_id}").json()
        self.assertIsNone(body["review"])
        self.assertIsNone(body["tests"])

    def test_the_review_and_the_unexecuted_test_plan_are_shown(self):
        context = self.build("review+test")
        response = self.get(f"/runs/{context.run_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_no_private_text(response)
        body = response.json()
        review, tests = body["review"], body["tests"]
        self.assertEqual(review["verdict"], "ok")
        self.assertEqual(review["files_reviewed"], 4)
        self.assertEqual((review["blockers"], review["majors"]), (0, 0))
        self.assertTrue(review["not_checked"])
        self.assertEqual(tests["status"], "unavailable")
        self.assertFalse(tests["executed"])
        self.assertEqual(tests["passed"] + tests["failed"] + tests["errors"], 0)
        self.assertGreater(tests["unexecuted"], 0)
        self.assertIsNone(tests["sandbox"])
        events = [e["agent"] for e in body["events"]]
        self.assertIn("Reviewer", events)
        self.assertIn("Tester", events)

    def test_a_damaged_stored_report_is_hidden_not_a_server_error(self):
        context = self.build("review+test")
        path = self.run_dir(context.run_id) / "context.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["notes"][REVIEW_KEY] = "{not json"
        data["notes"][TEST_KEY] = json.dumps({"schema": 1, "status": "great"})
        path.write_text(json.dumps(data), encoding="utf-8")
        response = self.get(f"/runs/{context.run_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(response.json()["review"])
        self.assertIsNone(response.json()["tests"])

    def test_paths_in_findings_are_scrubbed(self):
        context = self.build("review")
        path = self.run_dir(context.run_id) / "context.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        report = json.loads(data["notes"][REVIEW_KEY])
        report["findings"].append({"path": "x.py", "line": 1, "severity": "minor", "rule": "r",
                                   "message": f"see {self.base}", "recommendation": "none"})
        data["notes"][REVIEW_KEY] = json.dumps(report)
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assert_no_private_text(self.get(f"/runs/{context.run_id}"))


class CollaborationViewTests(VerificationViewTests):
    def test_the_run_carries_its_messages_tasks_states_and_report(self):
        context = self.build("review+test")
        response = self.get(f"/runs/{context.run_id}")
        self.assert_no_private_text(response)
        body = response.json()
        flow = [(m["sender"], m["recipient"], m["kind"]) for m in body["messages"]]
        self.assertEqual(flow[0], ("Manager", "Planner", "delegation"))
        self.assertIn(("Manager", "Documentation", "delegation"), flow)
        self.assertTrue(all(t["status"] == "done" for t in body["tasks"]), body["tasks"])
        states = {s["name"]: s for s in body["agent_states"]}
        self.assertEqual(states["Reviewer"]["state"], "completed")
        self.assertEqual(states["Tester"]["state"], "unavailable")     # no sandbox: shown as such, not as a pass
        self.assertEqual(states["Architect"]["in_run"], False)
        self.assertTrue(body["documentation"].startswith("# Engineering report"))
        self.assertEqual(body["revisions"], 0)
        self.assertNotIn("agent_messages", body["notes"])
        self.assertNotIn("documentation", body["notes"])

    def test_without_verification_there_is_still_a_real_record(self):
        context = self.build("off")
        body = self.get(f"/runs/{context.run_id}").json()
        self.assertEqual({m["recipient"] for m in body["messages"] if m["kind"] == "delegation"}, {"Planner", "Developer"})
        self.assertIsNone(body["documentation"])
        self.assertEqual({s["name"]: s["in_run"] for s in body["agent_states"]}["Reviewer"], False)

    def test_a_damaged_message_record_is_ignored(self):
        context = self.build("review")
        path = self.run_dir(context.run_id) / "context.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["notes"]["agent_messages"] = "{nope"
        path.write_text(json.dumps(data), encoding="utf-8")
        response = self.get(f"/runs/{context.run_id}")
        self.assertEqual((response.status_code, response.json()["messages"]), (200, []))


class DependencyViewTests(ApiTestCase):
    def finished(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test", "AETHER_SANDBOX": "off"}):
            context, _ = self.make_run(CALCULATOR, approve=True)
        return context

    def test_handoffs_and_dependencies_come_from_the_recorded_plan_and_messages(self):
        context = self.finished()
        body = self.get(f"/runs/{context.run_id}").json()
        edges = {(h["source"], h["target"]): h for h in body["handoffs"]}
        self.assertEqual(edges[("Planner", "Developer")]["status"], "handed_off")
        self.assertEqual(edges[("Developer", "Reviewer")]["status"], "handed_off")
        self.assertEqual(edges[("Reviewer", "Tester")]["status"], "handed_off")
        self.assertEqual(edges[("Tester", "Documentation")]["status"], "handed_off")
        self.assertNotIn(("Planner", "Architect"), edges)      # no Architect in this run: no invented edge
        states = {s["name"]: s for s in body["agent_states"]}
        self.assertEqual(states["Tester"]["depends_on"], ["Developer", "Reviewer"])
        self.assertFalse(states["Architect"]["in_run"])
        self.assertTrue(states["Documentation"]["in_run"])

    def test_messages_carry_status_event_and_raised_issues(self):
        context = self.finished()
        body = self.get(f"/runs/{context.run_id}").json()
        for message in body["messages"]:
            if message["kind"] == "response":
                self.assertEqual(message["status"], "done")
                self.assertEqual(body["events"][message["event"]]["agent"], message["sender"])   # the message points at its own event
        kinds = [m["kind"] for m in body["messages"]]
        self.assertIn("issue", kinds)   # the Tester raised that the tests could not run
        issue = next(m for m in body["messages"] if m["kind"] == "issue")
        self.assertEqual((issue["sender"], issue["status"]), ("Tester", "open"))

    def test_old_runs_without_a_plan_still_present(self):
        context = self.finished()
        path = self.run_dir(context.run_id) / "context.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["notes"].pop("agent_plan", None)
        path.write_text(json.dumps(data), encoding="utf-8")
        body = self.get(f"/runs/{context.run_id}").json()
        self.assertEqual(body["handoffs"], [])
        self.assertTrue({s["name"]: s for s in body["agent_states"]}["Reviewer"]["in_run"])   # still known from its events

    def test_the_directory_reports_latest_activity_and_participation_in_a_chosen_run(self):
        context = self.finished()
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test", "AETHER_SANDBOX": "off"}):
            body = self.get(f"/agents?run={context.run_id}").json()
        agents = {a["name"]: a for a in body["agents"]}
        self.assertEqual(body["selected_run"], context.run_id)
        self.assertEqual(agents["Reviewer"]["latest_activity"]["run_id"], context.run_id)
        self.assertEqual(agents["Reviewer"]["in_selected_run"]["state"], "completed")
        self.assertFalse(agents["Architect"]["in_selected_run"]["in_run"])
        self.assertIsNone(agents["Architect"]["latest_activity"])
        self.assertIsNone(agents["Dataset Intelligence"]["latest_activity"])

    def test_an_unknown_or_hostile_run_id_is_ignored_not_an_error(self):
        for run_id in ("nope", "../../etc", "x" * 64):
            response = self.get(f"/agents?run={run_id}")
            self.assertEqual(response.status_code, 200, run_id)
            self.assertIsNone(response.json()["selected_run"])
            self.assert_no_private_text(response)
        self.assertEqual(self.get("/agents?run=").status_code, 422)


class TraceEndpointTests(ApiTestCase):
    def finished(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test", "AETHER_SANDBOX": "off"}):
            context, _ = self.make_run(CALCULATOR, approve=True)
        return context

    def test_the_trace_is_ordered_linked_and_read_from_the_runs_own_records(self):
        context = self.finished()
        run = self.get(f"/runs/{context.run_id}").json()
        trace = self.get(f"/runs/{context.run_id}/trace")
        self.assertEqual(trace.status_code, 200, trace.text)
        body = trace.json()
        self.assertEqual((body["run_id"], body["status"]), (context.run_id, run["status"]))
        self.assertEqual([s["agent"] for s in body["steps"]], [m["recipient"] for m in run["messages"] if m["kind"] in ("delegation", "revision_request")])
        messages = {m["id"]: m for m in run["messages"]}
        for step in body["steps"]:
            self.assertIn(step["requested"], messages)
            if step["answered"] is not None:
                answer = messages[step["answered"]]
                self.assertEqual((answer["sender"], answer["parent"], answer["task_id"]), (step["agent"], step["requested"], step["task_id"]))
                self.assertEqual(run["events"][step["event"]]["agent"], step["agent"])
            for ref in step["raised"]:
                self.assertEqual(messages[ref]["task_id"], step["task_id"])
        tester = next(s for s in body["steps"] if s["agent"] == "Tester")
        self.assertEqual(tester["reason"], "Developer, Reviewer finished")
        self.assertTrue(set(tester["inputs"]["messages"]) <= set(messages))
        self.assertEqual(len(tester["raised"]), 1)   # "tests were not run: no sandbox"
        self.assert_no_private_text(trace)

    def test_direct_messages_are_flagged_and_listed_in_the_trace_step_of_the_task_they_happened_in(self):
        context = self.finished()
        run = self.get(f"/runs/{context.run_id}").json()
        trace = self.get(f"/runs/{context.run_id}/trace").json()
        by_id = {m["id"]: m for m in run["messages"]}
        direct = [m for m in run["messages"] if m["direct"]]
        self.assertTrue(direct)
        for m in run["messages"]:   # the flag is exactly "neither end is the Manager or the person"
            self.assertEqual(m["direct"], m["sender"] not in ("Manager", "User") and m["recipient"] not in ("Manager", "User"), m)
        developer = next(s for s in trace["steps"] if s["agent"] == "Developer")
        self.assertTrue(developer["direct"])
        for ref in developer["direct"]:
            self.assertTrue(by_id[ref]["direct"] and by_id[ref]["task_id"] == developer["task_id"])
        pairs = {(m["sender"], m["recipient"]) for m in direct}
        self.assertTrue({("Developer", "Context"), ("Context", "Memory"), ("Developer", "Safety"), ("Tester", "Safety")} <= pairs)
        agents = {a["name"]: a for a in self.get(f"/agents?run={context.run_id}").json()["agents"]}
        for name in ("Context", "Memory", "Safety"):
            self.assertTrue(agents[name]["in_selected_run"]["in_run"], name)

    def test_messages_carry_parent_and_references(self):
        context = self.finished()
        run = self.get(f"/runs/{context.run_id}").json()
        ids = {m["id"] for m in run["messages"]}
        for m in run["messages"]:
            self.assertTrue(m["parent"] is None or m["parent"] in ids)
            for key, values in m["refs"].items():
                self.assertIn(key, ("messages", "events"))
        response = next(m for m in run["messages"] if m["kind"] == "response")
        self.assertIsNotNone(response["parent"])

    def test_old_runs_and_bad_ids_are_handled(self):
        context = self.finished()
        path = self.run_dir(context.run_id) / "context.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["notes"].pop("agent_messages", None)
        data["notes"].pop("agent_plan", None)
        path.write_text(json.dumps(data), encoding="utf-8")
        old = self.get(f"/runs/{context.run_id}/trace").json()
        self.assertEqual((old["steps"], old["decisions"]), ([], []))
        self.assertEqual(self.get("/runs/nope/trace").status_code, 404)
        self.assertEqual(self.get("/runs/..%2F..%2Fetc/trace").status_code, 404)
        self.assertEqual(self.get(f"/runs/{'x' * 70}/trace").status_code, 422)


class AgentDirectoryTests(ApiTestCase):
    def test_lists_every_agent_with_maturity_and_availability(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "off", "AETHER_SANDBOX": "off", "AETHER_GENERATION": "off"}):
            response = self.get("/agents")
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_no_private_text(response)
        body = response.json()
        agents = {a["name"]: a for a in body["agents"]}
        self.assertEqual(len(agents), 17)
        self.assertEqual((agents["Debugger"]["maturity"], agents["Debugger"]["availability"]), ("implemented", "disabled"), "built; off while AI generation is off")
        self.assertIn("AETHER_GENERATION", agents["Debugger"]["availability_reason"])
        self.assertEqual(agents["Reviewer"]["availability"], "disabled")
        for name in ("Context", "Memory", "Safety"):   # the service agents are built, and switched off with the other verification agents
            self.assertEqual((agents[name]["maturity"], agents[name]["availability"]), ("implemented", "disabled"))
        self.assertEqual(agents["Manager"]["availability"], "available")
        self.assertEqual(agents["Dataset Intelligence"]["maturity"], "planned")
        self.assertEqual(agents["Dataset Intelligence"]["availability"], "planned")
        self.assertEqual(body["sandbox"]["usable"], False)
        self.assertIsNone(body["latest_review"])

    def test_the_tester_fails_closed_without_a_sandbox_and_shows_why(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test", "AETHER_SANDBOX": "off"}):
            body = self.get("/agents").json()
        tester = next(a for a in body["agents"] if a["name"] == "Tester")
        self.assertEqual(tester["availability"], "unavailable")
        self.assertIn("AETHER_SANDBOX", tester["availability_reason"])
        self.assertEqual(body["verification"], "review+test")

    def test_the_latest_real_review_and_test_report_are_found(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test", "AETHER_SANDBOX": "off"}):
            context, _ = self.make_run(CALCULATOR, approve=True)
            body = self.get("/agents").json()
        self.assertEqual(body["latest_review_run"], context.run_id)
        self.assertEqual(body["latest_review"]["verdict"], "ok")
        self.assertEqual(body["latest_tests"]["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
