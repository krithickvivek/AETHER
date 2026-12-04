"""DELETE /api/v1/history (Task 014.7): empty the list of saved plans, exactly as the History page's "Delete all" does.

Only history.json is touched (under the history lock). Runs and generated projects are never deleted. Temporary folders only.
"""

import json
import threading
import unittest
from unittest import mock

try:
    from api_support import API, BASE_URL, CALCULATOR, TODO, ApiTestCase, snapshot_tree
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, CALCULATOR, TODO, ApiTestCase, snapshot_tree

from fastapi.testclient import TestClient

from aether import fileio
from aether_api.app import create_app
from aether_api.security import SecuritySettings
from aether_ui import history
from aether_ui.workflow import run_workflow

ORIGIN = {"Origin": "http://localhost:8765"}


class ClearHistoryTests(ApiTestCase):
    def clear(self, **kwargs):
        headers = {**ORIGIN, **kwargs.pop("headers", {})}
        return self.client.request("DELETE", f"{API}/history", headers=headers, **kwargs)

    def test_it_empties_the_history_and_answers_204_with_no_body(self):
        self.make_run(CALCULATOR)
        self.make_run(TODO)
        self.assertEqual(len(self.get("/history").json()["entries"]), 2)
        response = self.clear()
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(response.content, b"")
        self.assertEqual(response.headers["cache-control"], "no-store")
        body = self.get("/history").json()
        self.assertEqual((body["file_state"], body["entries"], body["problems"]), ("ok", [], []))
        self.assertEqual(json.loads(self.history_file.read_text(encoding="utf-8")), [])
        self.assertEqual(history.load_history(self.history_file), [])  # what the Streamlit page reads

    def test_runs_and_generated_projects_are_never_touched(self):
        context, _ = self.make_run(CALCULATOR, approve=True)
        before = snapshot_tree(self.runs)
        self.assertEqual(self.clear().status_code, 204)
        self.assertEqual(snapshot_tree(self.runs), before)
        run = self.get(f"/runs/{context.run_id}")
        self.assertEqual((run.status_code, run.json()["status"], len(run.json()["files"])), (200, "completed", 4))
        self.assertEqual(self.get(f"/runs/{context.run_id}/files/content?path=calculator.py").status_code, 200)

    def test_clearing_an_empty_or_missing_history_is_fine_and_repeatable(self):
        self.assertFalse(self.history_file.exists())
        self.assertEqual(self.clear().status_code, 204)
        self.assertEqual(self.clear().status_code, 204)
        self.assertEqual(self.get("/history").json()["file_state"], "ok")

    def test_it_needs_no_body_and_ignores_one(self):
        self.make_run(CALCULATOR)
        response = self.clear(content=b"anything", headers={"Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 204)  # no 415, no 413, no 422: a delete has no body to check
        self.assertEqual(self.get("/history").json()["entries"], [])

    def test_a_damaged_history_file_is_replaced_by_an_empty_one_like_delete_all(self):
        self.history_file.write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.get("/history").json()["file_state"], "damaged")
        self.assertEqual(self.clear().status_code, 204)
        self.assertEqual(self.get("/history").json()["file_state"], "ok")

    def test_the_guard_answers_first(self):
        self.make_run(CALCULATOR)
        before = snapshot_tree(self.base)
        self.assert_error(self.client.delete(f"{API}/history"), 403, "origin_required")
        self.assert_error(self.clear(headers={"Origin": "http://evil.example"}), 403, "origin_not_allowed")
        self.assert_error(self.clear(headers={"Host": "evil.example"}), 403, "host_not_allowed")
        self.assertEqual(snapshot_tree(self.base), before)
        self.assertEqual(len(self.get("/history").json()["entries"]), 1)

    def test_other_write_methods_on_history_are_405_and_name_the_allowed_ones(self):
        for method in ("POST", "PUT", "PATCH"):
            with self.subTest(method=method):
                response = self.client.request(method, f"{API}/history", headers=ORIGIN, json={})
                self.assert_error(response, 405, "method_not_allowed")
                self.assertEqual(response.headers["allow"], "GET, DELETE")
        self.assert_error(self.client.delete(f"{API}/history/abc", headers=ORIGIN), 405, "method_not_allowed")

    def test_read_only_mode_refuses_it_and_changes_nothing(self):
        self.make_run(CALCULATOR)
        client = TestClient(create_app(SecuritySettings(read_only=True)), base_url=BASE_URL)
        before = snapshot_tree(self.base)
        response = client.delete(f"{API}/history", headers=ORIGIN)
        self.assert_error(response, 405, "writes_disabled")
        self.assertEqual(response.headers["allow"], "GET")
        self.assertEqual(snapshot_tree(self.base), before)
        self.assertEqual(len(client.get(f"{API}/history").json()["entries"]), 1)

    def test_a_busy_history_is_503_history_busy_and_nothing_changes(self):
        self.make_run(CALCULATOR)
        before = self.history_file.read_bytes()
        held, release = threading.Event(), threading.Event()

        def holder():
            with fileio.exclusive_lock(history.lock_path(self.history_file)):
                held.set()
                release.wait(30)

        thread = threading.Thread(target=holder)
        thread.start()
        try:
            self.assertTrue(held.wait(5))
            with mock.patch.object(fileio, "LOCK_TIMEOUT", 0.2):
                response = self.clear()
            error = self.assert_error(response, 503, "history_busy")
            self.assertIsNone(error["details"])
            self.assertEqual(response.headers["retry-after"], "1")
            self.assertEqual(self.history_file.read_bytes(), before)
        finally:
            release.set()
            thread.join(10)
        self.assertEqual(self.clear().status_code, 204)  # free again

    def test_a_write_failure_is_503_storage_unavailable_and_the_old_history_is_kept(self):
        self.make_run(CALCULATOR)
        before = self.history_file.read_bytes()
        with mock.patch("aether_ui.history.write_text_atomic", side_effect=OSError("disk full: secret detail")):
            response = self.clear()
        self.assert_error(response, 503, "storage_unavailable")
        self.assertNotIn("secret", response.text)
        self.assertEqual(self.history_file.read_bytes(), before)
        self.assertEqual(len(self.get("/history").json()["entries"]), 1)

    def test_clearing_while_plans_are_being_saved_never_corrupts_the_history(self):
        self.history_file.parent.mkdir(parents=True, exist_ok=True)
        barrier, statuses = threading.Barrier(5), []

        def save(label):
            barrier.wait(10)
            history.save_run(run_workflow(label), self.history_file)

        def clear():
            barrier.wait(10)
            statuses.append(self.clear().status_code)

        threads = [threading.Thread(target=save, args=(f"plan {n}",)) for n in range(4)] + [threading.Thread(target=clear)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(statuses, [204])
        body = self.get("/history").json()
        self.assertEqual((body["file_state"], body["problems"]), ("ok", []))  # a valid list, 0 to 4 entries
        self.assertLessEqual(len(body["entries"]), 4)


if __name__ == "__main__":
    unittest.main()
