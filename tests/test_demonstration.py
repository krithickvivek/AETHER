"""The labelled correction-loop demonstration, driven through the real API approval: real Manager, Developer, Reviewer and bus."""

import os
import time
import unittest
from unittest import mock

try:
    from api_support import API, CALCULATOR, ApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, CALCULATOR, ApiTestCase

ORIGIN = {"Origin": "http://localhost:8765"}


class DemonstrationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("AETHER_VERIFICATION", None)
        os.environ["AETHER_SANDBOX"] = "off"

    def approve(self, run_id, body):
        return self.client.post(f"{API}/runs/{run_id}/approve", json=body, headers=ORIGIN)

    def finished(self, run_id, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            body = self.get(f"/runs/{run_id}").json()
            if body["status"] in ("completed", "failed") and body["active_job"] is None:
                return body
            time.sleep(0.05)
        self.fail("the run did not finish")

    def test_the_demonstration_runs_the_real_correction_loop_and_is_labelled(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review"}):
            context, _ = self.make_run(CALCULATOR)
            response = self.approve(context.run_id, {"demonstration": "correction_loop"})
            self.assertEqual(response.status_code, 202, response.text)
            body = self.finished(context.run_id)
        self.assertEqual(body["status"], "completed")
        self.assertEqual(body["notes"]["demonstration"], "correction_loop")
        agents = [e["agent"] for e in body["events"]]
        self.assertIn("Demonstration", agents)
        self.assertLess(agents.index("Developer"), agents.index("Demonstration"))
        self.assertLess(agents.index("Demonstration"), agents.index("Reviewer"))
        flow = [(m["sender"], m["recipient"], m["kind"]) for m in body["messages"]]
        self.assertIn(("Reviewer", "Developer", "correction_request"), flow)
        self.assertIn(("Developer", "Reviewer", "correction_result"), flow)
        request = next(m for m in body["messages"] if m["kind"] == "correction_request")
        answer = next(m for m in body["messages"] if m["kind"] == "correction_result")
        self.assertEqual((answer["parent"], request["status"], answer["status"], request["direct"]), (request["id"], "done", "done", True))
        self.assertEqual(request["payload"]["findings"][0]["rule"], "file-modified")
        self.assertEqual(body["review"]["verdict"], "ok")   # re-reviewed after the correction
        readme = self.run_dir(context.run_id) / "workspace" / "README.md"
        self.assertNotIn("demonstration", readme.read_text(encoding="utf-8"))   # the Developer restored the file

    def test_without_the_flag_nothing_is_introduced(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review"}):
            context, _ = self.make_run(CALCULATOR)
            self.assertEqual(self.approve(context.run_id, {}).status_code, 202)
            body = self.finished(context.run_id)
        self.assertNotIn("demonstration", body["notes"])
        self.assertNotIn("Demonstration", [e["agent"] for e in body["events"]])
        self.assertNotIn("correction_request", [m["kind"] for m in body["messages"]])

    def test_it_is_refused_with_a_reason_when_verification_is_off_and_nothing_is_recorded(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "off"}):
            context, _ = self.make_run(CALCULATOR)
            error = self.assert_error(self.approve(context.run_id, {"demonstration": "correction_loop"}), 422, "demonstration_unavailable")
        self.assertIn("Settings", error["message"])
        body = self.get(f"/runs/{context.run_id}").json()
        self.assertEqual((body["status"], body["approvals"]), ("awaiting_approval", []))

    def test_an_unknown_demonstration_name_is_refused(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review"}):
            context, _ = self.make_run(CALCULATOR)
            self.assertEqual(self.approve(context.run_id, {"demonstration": "everything"}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
