"""The verification setting: environment wins, the saved value is used otherwise, a run reads it once, and bad input is refused."""

import json
import os
import unittest
from unittest import mock

try:
    from api_support import API, BASE_URL, ApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, ApiTestCase

from aether import runtime_settings
from aether.orchestration import build_project_agents, verification_setting

ORIGIN = {"Origin": BASE_URL}


class VerificationSettingTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("AETHER_VERIFICATION", None)   # these tests decide whether the environment is set
        self.url = f"{API}/settings/verification"

    def put(self, value, **kwargs):
        return self.client.put(self.url, json={"value": value}, headers=ORIGIN, **kwargs)

    def test_the_default_is_off_and_writable(self):
        body = self.get("/settings/verification").json()
        self.assertEqual((body["value"], body["source"], body["pinned"], body["writable"]), ("off", "default", False, True))
        self.assertEqual([c["key"] for c in body["choices"]], ["off", "review", "review+test"])

    def test_saving_a_value_changes_what_runs_use(self):
        body = self.put("review").json()
        self.assertEqual((body["value"], body["source"], body["saved_value"]), ("review", "saved", "review"))
        self.assertEqual(verification_setting(), "review")
        names = [type(a).__name__ for a in build_project_agents(self.run_store())]
        self.assertIn("ReviewerAgent", names)
        self.assertNotIn("TesterAgent", names)
        self.put("review+test")
        self.assertIn("TesterAgent", [type(a).__name__ for a in build_project_agents(self.run_store())])
        self.put("off")
        self.assertEqual([type(a).__name__ for a in build_project_agents(self.run_store())], ["PlannerAgent", "DeveloperAgent"])

    def run_store(self):
        from aether.context import RunStore
        return RunStore()

    def test_the_environment_variable_wins_and_the_interface_cannot_contradict_it(self):
        self.put("review")
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "off"}):
            body = self.get("/settings/verification").json()
            self.assertEqual((body["value"], body["source"], body["pinned"], body["writable"], body["saved_value"]),
                             ("off", "environment", True, False, "review"))
            self.assert_error(self.put("review+test"), 409, "setting_pinned")
            self.assertEqual(verification_setting(), "off")
        self.assertEqual(verification_setting(), "review")   # the saved value was untouched and applies again

    def test_an_invalid_value_is_refused_and_nothing_is_saved(self):
        for value in ("everything", "", "REVIEW", None):
            response = self.client.put(self.url, json={"value": value}, headers=ORIGIN)
            self.assertEqual(response.status_code, 422, value)
        self.assertFalse(runtime_settings.settings_path().exists())

    def test_a_damaged_or_unknown_saved_value_is_ignored_and_reported(self):
        path = runtime_settings.settings_path()
        path.write_text("{not json", encoding="utf-8")
        body = self.get("/settings/verification").json()
        self.assertEqual((body["value"], body["source"]), ("off", "default"))
        self.assertIn("damaged", body["problem"])
        path.write_text(json.dumps({"verification": "full"}), encoding="utf-8")
        self.assertIn("ignored", self.get("/settings/verification").json()["problem"])
        self.assertEqual(verification_setting(), "off")

    def test_an_invalid_environment_value_is_reported_and_runs_still_refuse_to_guess(self):
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "everything"}):
            body = self.get("/settings/verification").json()
            self.assertTrue(body["pinned"])
            self.assertIn("AETHER_VERIFICATION", body["problem"])
            with self.assertRaises(ValueError):
                verification_setting()

    def test_a_write_needs_an_origin_and_read_only_mode_refuses_it(self):
        self.assert_error(self.client.put(self.url, json={"value": "review"}), 403, "origin_required")
        from aether_api.app import create_app
        from aether_api.security import SecuritySettings
        from fastapi.testclient import TestClient
        client = TestClient(create_app(SecuritySettings(read_only=True)), base_url=BASE_URL)
        response = client.put(self.url, json={"value": "review"}, headers=ORIGIN)
        self.assertEqual(response.status_code, 405)
        self.assertFalse(client.get(self.url).json()["writable"])

    def test_a_missing_sandbox_is_stated_as_a_caveat_on_the_test_choice(self):
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "off"}):
            choices = {c["key"]: c for c in self.get("/settings/verification").json()["choices"]}
        self.assertTrue(choices["review"]["available"])
        self.assertFalse(choices["review+test"]["available"])
        self.assertIn("not run", choices["review+test"]["caveat"])

    def test_the_agent_directory_follows_the_saved_value(self):
        self.put("review")
        self.assertEqual(self.get("/agents").json()["verification"], "review")


if __name__ == "__main__":
    unittest.main()
