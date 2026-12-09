"""POST /api/v1/runs/{id}/approve and /reject (Task 014.6).

The real app, Manager, RunStore, run lock, job registry and Developer are used. The Developer is a GatedDeveloper (the real
DeveloperAgent, told when to start and when to finish by the test), so every background-job and race test is synchronised
with events and barriers, never with sleeps. Temporary folders, blocked network, generated code never run.
"""

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from api_support import API, BASE_URL, CALCULATOR, CALCULATOR_FILES, TODO, ApiTestCase, snapshot_tree
    from test_api_create_run import CreateRunTestCase, wait_until
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, CALCULATOR, CALCULATOR_FILES, TODO, ApiTestCase, snapshot_tree
    from tests.test_api_create_run import CreateRunTestCase, wait_until

from fastapi.testclient import TestClient

from aether import fileio, runlock
from aether.agents import PlannerAgent
from aether.context import AWAITING_APPROVAL, CANCELLED, COMPLETED, RunStore
from aether.developer import DeveloperAgent
from aether.manager import ManagerAgent
from aether.planner import RuleBasedPlanner
from aether.runlock import acquire_run_lock
from aether_api import decisions
from aether_api.app import create_app
from aether_api.jobs import FAILED, INTERRUPTED, RUNNING, SUCCEEDED, JobRegistry, JobStartFailed
from aether_api.security import SecuritySettings
from aether_ui.workflow import RunLockBusy, RunStateChanged, decide_plan

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://localhost:8765"
POOR_FIT = "A calculator web page with user accounts"      # needs an acknowledged override
NO_TEMPLATE = "Build a multiplayer chess game with a leaderboard"

# Child process: hold a run's lock for a while (a second API server, a Streamlit window, ...).
HOLDER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import acquire_run_lock
lease = acquire_run_lock(RunStore(Path(sys.argv[2])), sys.argv[3])
print("READY", flush=True)
time.sleep(float(sys.argv[4]))
"""


class GatedDeveloper(DeveloperAgent):
    """The real Developer, but it says when it starts and waits to be released. It also records what it was given."""

    def __init__(self, store, owner):
        super().__init__(store)
        self.owner = owner

    def run(self, context):
        disk = RunStore(self.owner.runs).load(context.run_id)
        self.owner.developer_log.append({
            "run_id": context.run_id, "status": context.status,
            "approvals": [(a.checkpoint, a.decision, a.note, a.choice) for a in context.approvals],
            "disk_approvals": [(a.checkpoint, a.decision) for a in disk.approvals], "disk_status": disk.status,
            "lock_held": not self.owner.lock_is_free(context.run_id)})
        self.owner.developer_release.wait(30)
        return super().run(context)


class DecisionTestCase(CreateRunTestCase):
    def setUp(self):
        super().setUp()
        self.developer_log, self.developer_release = [], threading.Event()
        self.developer_release.set()  # by default the Developer runs straight through
        patcher = mock.patch("aether_api.decisions.agents_for_run",
                             lambda store, context, provider=None, progress=None:
                             [PlannerAgent(RuleBasedPlanner()), GatedDeveloper(store, self)])
        patcher.start()
        self.addCleanup(patcher.stop)

    # -------------------------------------------------------------- helpers

    def release_all(self):
        super().release_all()
        self.developer_release.set()

    def hold_developer(self):
        self.developer_release.clear()

    def developer_entered(self, count=1):
        self.assertTrue(wait_until(lambda: len(self.developer_log) >= count), "the Developer never started")

    def lock_is_free(self, run_id):
        try:
            acquire_run_lock(RunStore(self.runs), run_id, 0.5).release()
            return True
        except RunLockBusy:
            return False

    def run_on_disk(self, run_id):
        """Read the saved run the way the API does: a brief PermissionError while a job replaces the file is retried."""
        for attempt in range(40):
            try:
                return RunStore(self.runs).load(run_id)
            except PermissionError:
                if attempt == 39:
                    raise
                time.sleep(0.01)

    def new_run(self, requirement=CALCULATOR):
        context, _ = self.make_run(requirement)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        return context.run_id

    def approve(self, run_id, body=None, headers=None, client=None, **kwargs):
        sent = {"Origin": ORIGIN, **(headers or {})}
        if "content" not in kwargs:
            kwargs["json"] = {} if body is None else body
        return (client or self.client).post(f"{API}/runs/{run_id}/approve", headers=sent, **kwargs)

    def reject(self, run_id, body=None, headers=None, client=None, **kwargs):
        sent = {"Origin": ORIGIN, **(headers or {})}
        if "content" not in kwargs:
            kwargs["json"] = {} if body is None else body
        return (client or self.client).post(f"{API}/runs/{run_id}/reject", headers=sent, **kwargs)

    def accept_approval(self, run_id, body=None, **kwargs):
        response = self.approve(run_id, body, **kwargs)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def get_run(self, run_id):
        response = self.get(f"/runs/{run_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def decisions(self, run_id):
        return [(a.decision, a.note) for a in self.run_on_disk(run_id).approvals]

    def record_approval_only(self, run_id, note="from a server that crashed", choice=""):
        """What a crash between recording the approval and finishing the Developer leaves behind."""
        store = RunStore(self.runs)
        ManagerAgent(planner=RuleBasedPlanner(), log=lambda message: None).approve(
            store.load(run_id), "A", True, note, store, choice=choice)

    def nothing_recorded(self, run_id):
        context = self.run_on_disk(run_id)
        self.assertEqual((context.status, context.approvals), (AWAITING_APPROVAL, []))
        self.assertEqual(self.registry.stats()["active"], 0)
        self.assertTrue(self.lock_is_free(run_id), "a refused request left the run locked")


class ApproveTests(DecisionTestCase):
    def test_approving_records_the_decision_and_runs_the_developer_in_the_background(self):
        run_id = self.new_run()
        self.hold_developer()
        response = self.approve(run_id, {"note": "Looks good"})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(set(body), {"run", "job", "instance_id"})
        self.assertEqual(body["instance_id"], self.get("/health").json()["instance_id"])
        job = body["job"]
        self.assertEqual((job["kind"], job["state"]), ("approve", "running"))
        self.assertEqual(job["status_url"], f"{API}/jobs/{job['job_id']}")
        self.assertEqual(response.headers["location"], job["status_url"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        run = body["run"]
        self.assertEqual((run["run_id"], run["status"]), (run_id, "awaiting_approval"))
        self.assertTrue(run["approval_pending_resume"])
        self.assertEqual(run["active_job"], job)
        self.assertEqual([(a["decision"], a["note"]) for a in run["approvals"]], [("approved", "Looks good")])
        self.assertEqual(run["actions"], {"can_approve": False, "can_reject": False, "can_override": False,
                                          "disabled_reason": "The Developer is generating the project files."})
        self.assertEqual([s["status"] for s in run["progress"]], ["done", "done", "done", "current"])
        self.assert_no_private_text(response)
        self.developer_entered()
        self.assertEqual(self.job(job["job_id"])["progress"]["stage"], "generating")
        self.release_all()
        done = self.finish(job["job_id"])
        self.assertEqual((done["run_id"], done["result"]["run_status"], done["result"]["files_count"]),
                         (run_id, "completed", 4))
        final = self.get_run(run_id)
        self.assertEqual((final["status"], final["approval_pending_resume"], final["active_job"]),
                         ("completed", False, None))
        self.assertEqual(sorted(f["path"] for f in final["files"]), CALCULATOR_FILES)
        self.assertTrue(self.lock_is_free(run_id))

    def test_the_approval_is_durable_and_the_lock_is_held_while_the_developer_runs(self):
        run_id = self.new_run()
        self.hold_developer()
        self.accept_approval(run_id)
        self.developer_entered()
        seen = self.developer_log[0]
        self.assertEqual(seen["disk_approvals"], [("A", "approved")], "the Developer ran before the approval was saved")
        self.assertEqual([a[:2] for a in seen["approvals"]], [("A", "approved")])
        self.assertEqual(seen["status"], "running")
        self.assertEqual(seen["disk_status"], "awaiting_approval")  # the core keeps this until the Developer finishes
        self.assertTrue(seen["lock_held"], "the run lock was not held across the Developer")
        self.assertFalse(self.lock_is_free(run_id))

    def test_the_lock_is_released_when_the_job_ends_even_if_the_developer_crashes(self):
        run_id = self.new_run()
        self.hold_developer()
        accepted = self.accept_approval(run_id)
        self.developer_entered()
        with mock.patch.object(DeveloperAgent, "run", side_effect=RuntimeError("boom secret")):
            self.release_all()
            job = self.finish(accepted["job"]["job_id"])
        self.assertEqual(job["result"]["run_status"], "failed")  # a Developer failure is run state, not a job error
        self.assertIsNone(job["error"])
        self.assertTrue(self.lock_is_free(run_id))
        self.assertNotIn("boom secret", str(job) + str(accepted), "the job view must never carry an exception text")
        failure = [e for e in self.get_run(run_id)["events"] if e["agent"] == "Developer"][-1]
        self.assertEqual(failure["status"], "failed")  # recorded by the core as run state, as for Streamlit and GET /runs

    def test_a_run_with_no_fitting_template_is_refused_and_nothing_is_recorded(self):
        run_id = self.new_run(NO_TEMPLATE)
        error = self.assert_error(self.approve(run_id), 422, "no_template_fits")
        self.assertIn("reason", error["details"])
        self.nothing_recorded(run_id)

    def test_an_override_needs_acknowledgement_and_a_real_candidate(self):
        run_id = self.new_run(POOR_FIT)
        candidates = self.get(f"/runs/{run_id}/checkpoint").json()["candidates"]
        key = candidates[0]["key"]
        self.assert_error(self.approve(run_id), 422, "no_template_fits")                       # no override: poor fit
        self.assert_error(self.approve(run_id, {"override": key}), 422, "override_not_acknowledged")
        self.assert_error(self.approve(run_id, {"override": "nonsense", "acknowledged": True}), 422, "invalid_override")
        self.assert_error(self.approve(run_id, {"acknowledged": True}), 422, "invalid_request")  # nothing to acknowledge
        self.nothing_recorded(run_id)
        accepted = self.accept_approval(run_id, {"override": key, "acknowledged": True, "note": "I know"})
        self.finish(accepted["job"]["job_id"])
        context = self.run_on_disk(run_id)
        self.assertEqual([(a.decision, a.choice) for a in context.approvals], [("approved", key)])
        self.assertEqual(context.status, COMPLETED)
        self.assertTrue(context.files)

    def test_an_override_for_a_run_whose_template_already_fits_is_refused(self):
        run_id = self.new_run(CALCULATOR)
        self.assert_error(self.approve(run_id, {"override": "calculator", "acknowledged": True}), 422, "invalid_override")
        self.nothing_recorded(run_id)

    def test_a_job_that_cannot_record_the_approval_fails_with_nothing_recorded(self):
        run_id = self.new_run()
        with mock.patch("aether.context.write_text_atomic", side_effect=OSError("disk full secret")):
            response = self.approve(run_id)
        self.assert_error(response, 503, "storage_unavailable")
        self.assertNotIn("secret", response.text)
        self.nothing_recorded(run_id)

    def test_a_note_is_optional_and_trimmed_by_the_core_not_invented(self):
        run_id = self.new_run()
        self.finish(self.accept_approval(run_id)["job"]["job_id"])
        self.assertEqual(self.decisions(run_id), [("approved", "")])


class RejectTests(DecisionTestCase):
    def test_rejecting_cancels_the_run_and_never_starts_the_developer(self):
        run_id = self.new_run()
        response = self.reject(run_id, {"note": "Not what I meant"})
        self.assertEqual(response.status_code, 200, response.text)
        run = response.json()
        self.assertEqual((run["status"], run["files"], run["active_job"], run["approval_pending_resume"]),
                         ("cancelled", [], None, False))
        self.assertEqual([(a["decision"], a["note"]) for a in run["approvals"]], [("rejected", "Not what I meant")])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.developer_log, [], "the Developer ran after a rejection")
        self.assertEqual(self.registry.stats()["jobs"], 0, "a rejection must not use a job")
        self.assertFalse(RunStore(self.runs).workspace_dir(run_id).exists())
        self.assertEqual(self.run_on_disk(run_id).status, CANCELLED)
        self.assertTrue(self.lock_is_free(run_id))
        self.assert_no_private_text(response)

    def test_a_repeated_rejection_does_not_overwrite_the_original_decision_or_note(self):
        run_id = self.new_run()
        self.assertEqual(self.reject(run_id, {"note": "first note"}).status_code, 200)
        before = self.snapshot_run(run_id)
        error = self.assert_error(self.reject(run_id, {"note": "second note"}), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"], {"status": "cancelled", "decision": "rejected"})
        self.assertEqual(self.decisions(run_id), [("rejected", "first note")])
        self.assertEqual(self.snapshot_run(run_id), before)

    def snapshot_run(self, run_id):
        return snapshot_tree(self.runs / run_id)

    def test_the_rejection_is_recorded_in_the_activity_log(self):
        run_id = self.new_run()
        self.reject(run_id, {"note": "no thanks"})
        events = self.get_run(run_id)["events"]
        self.assertTrue(any(e["agent"] == "User" and "Rejected" in e["detail"] for e in events))
        self.assertTrue(any(e["status"] == "skipped" for e in events), "the skipped Developer was not recorded")

    def test_a_run_that_cannot_be_rejected_is_refused_without_changing_it(self):
        done = self.make_run(CALCULATOR, approve=True)[0].run_id
        before = self.snapshot_run(done)
        error = self.assert_error(self.reject(done), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"], {"status": "completed", "decision": "approved"})
        self.assertEqual(self.snapshot_run(done), before)


class RefusalTests(DecisionTestCase):
    def test_unknown_and_malformed_run_ids(self):
        for run_id in ("abcdef123456", "bad.id", "x" * 64):
            with self.subTest(run_id=run_id):
                self.assert_error(self.approve(run_id), 404, "run_not_found")
                self.assert_error(self.reject(run_id), 404, "run_not_found")
        too_long = "a" * 65
        self.assert_error(self.approve(too_long), 422, "invalid_request")
        self.assert_error(self.reject(too_long), 422, "invalid_request")
        self.assertFalse((self.runs / ".locks").exists(), "a refused request created a lock file")

    def test_a_damaged_run_is_reported_and_left_untouched(self):
        run_id = self.new_run()
        (self.runs / run_id / "context.json").write_text("{ not json", encoding="utf-8")
        before = snapshot_tree(self.runs)
        self.assert_error(self.approve(run_id), 422, "run_unreadable")
        self.assert_error(self.reject(run_id), 422, "run_unreadable")
        self.assertEqual(snapshot_tree(self.runs), before)

    def test_a_run_that_is_not_at_the_checkpoint_cannot_be_decided(self):
        completed = self.make_run(CALCULATOR, approve=True)[0].run_id
        rejected = self.new_run()
        self.reject(rejected)
        failed = self.make_run("   ", save_history=False)[0].run_id  # a refused requirement: a failed run
        cases = {completed: ("completed", "approved"), rejected: ("cancelled", "rejected"), failed: ("failed", None)}
        for run_id, (status, decision) in cases.items():
            with self.subTest(status=status):
                before = snapshot_tree(self.runs / run_id)
                for call in (self.approve, self.reject):
                    error = self.assert_error(call(run_id), 409, "not_waiting_for_approval")
                    self.assertEqual(error["details"], {"status": status, "decision": decision})
                self.assertEqual(snapshot_tree(self.runs / run_id), before)

    def test_a_run_that_is_still_being_planned_is_busy_not_decidable(self):
        self.hold = True
        accepted = self.accept()
        self.planner_entered()
        run_id = accepted["run_id"]
        view = self.get_run(run_id)
        self.assertEqual((view["status"], view["active_job"]["kind"], view["active_job"]["job_id"]),
                         ("running", "plan", accepted["job_id"]))
        self.assertFalse(view["stale"])
        for call in (self.approve, self.reject):
            response = call(run_id)
            error = self.assert_error(response, 409, "run_busy")
            self.assertEqual(error["details"], {"job_id": accepted["job_id"]})
            self.assertEqual(response.headers["retry-after"], "1")
        self.assertEqual(self.run_on_disk(run_id).approvals, [])
        self.release_all()
        self.finish(accepted["job_id"])
        self.accept_approval(run_id)  # after planning it can be approved

    def test_a_run_left_running_with_no_job_is_stale_after_fifteen_minutes_and_not_decidable(self):
        run_id = self.new_run()
        context = self.run_on_disk(run_id)
        context.status = "running"
        context.events[-1].time = "2000-01-01T00:00:00"
        RunStore(self.runs).save(context)
        view = self.get_run(run_id)
        self.assertEqual((view["status"], view["stale"], view["active_job"]), ("running", True, None))
        self.assert_error(self.approve(run_id), 409, "not_waiting_for_approval")

    def test_a_fresh_running_run_with_no_job_is_not_stale(self):
        run_id = self.new_run()
        context = self.run_on_disk(run_id)
        context.status = "running"
        RunStore(self.runs).save(context)
        self.assertFalse(self.get_run(run_id)["stale"])


class DuplicateAndStaleTests(DecisionTestCase):
    def test_approving_again_while_the_developer_runs_is_busy_and_names_the_job(self):
        run_id = self.new_run()
        self.hold_developer()
        first = self.accept_approval(run_id)
        self.developer_entered()
        response = self.approve(run_id)
        error = self.assert_error(response, 409, "run_busy")
        self.assertEqual(error["details"], {"job_id": first["job"]["job_id"]})
        self.assertEqual(self.decisions(run_id), [("approved", "")], "a duplicate was recorded")
        self.assertEqual(len(self.developer_log), 1)
        self.release_all()
        self.finish(first["job"]["job_id"])

    def test_approving_again_after_completion_is_refused_and_changes_nothing(self):
        run_id = self.new_run()
        self.finish(self.accept_approval(run_id)["job"]["job_id"])
        before = snapshot_tree(self.runs / run_id)
        error = self.assert_error(self.approve(run_id), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"], {"status": "completed", "decision": "approved"})
        self.assertEqual(snapshot_tree(self.runs / run_id), before)
        self.assertEqual(len(self.developer_log), 1, "the Developer ran twice")

    def test_a_stale_window_cannot_reject_what_another_window_approved(self):
        run_id = self.new_run()
        self.hold_developer()
        job_id = self.accept_approval(run_id)["job"]["job_id"]
        self.developer_entered()
        self.assert_error(self.reject(run_id, {"note": "too late"}), 409, "run_busy")
        self.release_all()
        self.assertTrue(wait_until(lambda: self.run_on_disk(run_id).status == COMPLETED))
        # The run is saved as completed a moment BEFORE the job lets go of its lock; a decision in that gap is correctly
        # refused as run_busy. The refusal asserted below is for a finished job, so wait for the job, not just the file.
        self.finish(job_id)
        error = self.assert_error(self.reject(run_id), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"]["decision"], "approved")
        self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)

    def test_a_stale_window_cannot_approve_what_another_window_rejected(self):
        run_id = self.new_run()
        self.reject(run_id)
        error = self.assert_error(self.approve(run_id), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"], {"status": "cancelled", "decision": "rejected"})
        self.assertEqual(self.developer_log, [])
        self.assertFalse(RunStore(self.runs).workspace_dir(run_id).exists())

    def test_the_same_idempotency_key_returns_the_same_job_even_after_it_finished(self):
        run_id = self.new_run()
        headers = {"Idempotency-Key": "approve-1"}
        first = self.approve(run_id, {"note": "n"}, headers=headers)
        self.finish(first.json()["job"]["job_id"])
        again = self.approve(run_id, {"note": "n"}, headers=headers)  # not a 409: it is the same request
        self.assertEqual(again.status_code, 202, again.text)
        self.assertEqual(again.json()["job"]["job_id"], first.json()["job"]["job_id"])
        self.assertEqual(again.headers["idempotent-replay"], "true")
        self.assertNotIn("idempotent-replay", first.headers)
        self.assertEqual(self.decisions(run_id), [("approved", "n")])
        self.assertEqual(len(self.developer_log), 1)

    def test_the_same_key_with_a_different_body_is_refused(self):
        run_id = self.new_run()
        headers = {"Idempotency-Key": "k"}
        self.finish(self.accept_approval(run_id, {"note": "a"}, headers=headers)["job"]["job_id"])
        self.assert_error(self.approve(run_id, {"note": "b"}, headers=headers), 422, "idempotency_key_reused")

    def test_a_bad_idempotency_key_is_invalid(self):
        run_id = self.new_run()
        self.assert_error(self.approve(run_id, headers={"Idempotency-Key": "has space"}), 422, "invalid_request")
        self.nothing_recorded(run_id)


class ResumeTests(DecisionTestCase):
    def test_an_approval_that_was_recorded_but_not_carried_out_is_visible_and_resumable(self):
        run_id = self.new_run()
        self.record_approval_only(run_id)  # a crash after recording the approval
        view = self.get_run(run_id)
        self.assertEqual((view["status"], view["approval_pending_resume"], view["active_job"]),
                         ("awaiting_approval", True, None))
        self.assertEqual(view["actions"], {"can_approve": True, "can_reject": False, "can_override": False,
                                           "disabled_reason": None})
        self.assertEqual([s["status"] for s in view["progress"]], ["done", "done", "done", "pending"])
        error = self.assert_error(self.reject(run_id), 409, "not_waiting_for_approval")
        self.assertEqual(error["details"]["decision"], "approved")

    def test_approving_again_resumes_without_recording_a_second_approval(self):
        run_id = self.new_run()
        self.record_approval_only(run_id, note="the first approval")
        accepted = self.accept_approval(run_id, {"note": "this note must not be recorded"})
        job = self.finish(accepted["job"]["job_id"])
        self.assertEqual(job["result"]["run_status"], "completed")
        self.assertEqual(self.decisions(run_id), [("approved", "the first approval")])
        self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)
        self.assertEqual(len(self.developer_log), 1)

    def test_a_pending_override_approval_resumes_with_the_recorded_choice(self):
        run_id = self.new_run(POOR_FIT)
        key = self.get(f"/runs/{run_id}/checkpoint").json()["candidates"][0]["key"]
        self.record_approval_only(run_id, choice=key)
        self.finish(self.accept_approval(run_id)["job"]["job_id"])
        context = self.run_on_disk(run_id)
        self.assertEqual([(a.decision, a.choice) for a in context.approvals], [("approved", key)])
        self.assertEqual((context.status, bool(context.files)), (COMPLETED, True))

    def test_a_job_interrupted_by_shutdown_leaves_a_resumable_run_and_a_restarted_server_can_resume_it(self):
        run_id = self.new_run()
        self.hold_developer()
        accepted = self.accept_approval(run_id)
        self.developer_entered()
        self.registry.shutdown(0.05)
        job = self.job(accepted["job"]["job_id"])
        self.assertEqual((job["state"], job["error"]["code"], job["result"]), (INTERRUPTED, "server_shutdown", None))
        view = self.get_run(run_id)
        self.assertEqual((view["approval_pending_resume"], view["status"]), (True, "awaiting_approval"))
        self.release_all()  # the abandoned worker finishes late: it cannot change the interrupted job
        self.assertTrue(wait_until(lambda: self.lock_is_free(run_id)), "the abandoned worker never released the lock")
        self.assertEqual(self.job(accepted["job"]["job_id"])["state"], INTERRUPTED)
        # "restart": a new registry and app on the same folders
        self.registry = JobRegistry(max_jobs=2, shutdown_grace=0.3)
        self.rebuild(self.settings)
        view = self.get_run(run_id)
        if view["status"] == "awaiting_approval":  # the late worker may already have finished the run
            self.finish(self.accept_approval(run_id)["job"]["job_id"])
        self.assertEqual(self.decisions(run_id), [("approved", "")], "the approval was recorded twice")
        self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)


class ConcurrencyTests(DecisionTestCase):
    def race(self, calls):
        barrier, outcomes = threading.Barrier(len(calls)), [None] * len(calls)

        def run(index, call):
            barrier.wait(10)
            outcomes[index] = call()

        threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "a deadlock: a request is still waiting")
        return outcomes

    def client_call(self, method, run_id, body=None):
        client = TestClient(self.app, base_url=BASE_URL)
        return lambda: method(run_id, body, client=client)

    def test_simultaneous_approvals_make_exactly_one_decision_and_one_developer_run(self):
        run_id = self.new_run()
        responses = self.race([self.client_call(self.approve, run_id) for _ in range(6)])
        statuses = sorted(r.status_code for r in responses)
        self.assertEqual(statuses, [202] + [409] * 5, [r.text for r in responses])
        for refused in (r for r in responses if r.status_code == 409):
            self.assertIn(refused.json()["error"]["code"], ("run_busy", "not_waiting_for_approval"))
        winner = next(r for r in responses if r.status_code == 202).json()
        self.finish(winner["job"]["job_id"])
        self.assertEqual(self.decisions(run_id), [("approved", "")])
        self.assertEqual(len(self.developer_log), 1, "the Developer ran more than once")
        self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)
        self.assertTrue(self.lock_is_free(run_id))
        self.assertEqual(self.registry.stats()["active"], 0)

    def test_simultaneous_approve_and_reject_never_both_win(self):
        for round_number in range(4):
            with self.subTest(round=round_number):
                run_id = self.new_run()
                approve, reject = self.race([self.client_call(self.approve, run_id),
                                             self.client_call(self.reject, run_id)])
                self.assertEqual(sorted([approve.status_code in (202,), reject.status_code == 200]), [False, True],
                                 (approve.text, reject.text))  # exactly one succeeded
                if approve.status_code == 202:
                    self.assertEqual(reject.status_code, 409)
                    self.finish(approve.json()["job"]["job_id"])
                    self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)
                else:
                    self.assertEqual(approve.status_code, 409)
                    self.assertEqual(self.run_on_disk(run_id).status, CANCELLED)
                    self.assertFalse(RunStore(self.runs).workspace_dir(run_id).exists(), "approve AND reject both ran")
                self.assertEqual(len(self.run_on_disk(run_id).approvals), 1)
                self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))

    def test_different_runs_are_approved_independently_up_to_the_job_limit(self):
        runs = [self.new_run() for _ in range(3)]
        self.hold_developer()
        first, second = self.accept_approval(runs[0]), self.accept_approval(runs[1])
        self.developer_entered(2)
        refused = self.approve(runs[2])
        self.assert_error(refused, 429, "too_many_jobs")
        self.assertEqual(refused.headers["retry-after"], "2")
        self.nothing_recorded_for_busy_registry(runs[2])
        self.release_all()
        self.finish(first["job"]["job_id"])
        self.finish(second["job"]["job_id"])
        third = self.accept_approval(runs[2])  # the refusal leaked no slot and no lock
        self.finish(third["job"]["job_id"])
        self.assertEqual([self.run_on_disk(r).status for r in runs], [COMPLETED] * 3)

    def nothing_recorded_for_busy_registry(self, run_id):
        context = self.run_on_disk(run_id)
        self.assertEqual((context.status, context.approvals), (AWAITING_APPROVAL, []), "a refused request recorded an approval")
        self.assertTrue(self.lock_is_free(run_id), "a refused request kept the run locked")

    def test_approving_never_exceeds_the_job_limit_when_many_runs_are_approved_at_once(self):
        runs = [self.new_run() for _ in range(5)]
        self.hold_developer()
        responses = self.race([self.client_call(self.approve, r) for r in runs])
        self.assertEqual(sorted(r.status_code for r in responses), [202, 202, 429, 429, 429])
        self.developer_entered(2)
        self.assertEqual(self.registry.stats()["active"], 2)
        refused = [r for r, response in zip(runs, responses) if response.status_code == 429]
        for run_id in refused:
            self.nothing_recorded_for_busy_registry(run_id)
        self.registry.check_invariants()


class LockAndShutdownTests(DecisionTestCase):
    def test_a_run_locked_by_another_operation_is_busy_and_nothing_is_recorded(self):
        run_id = self.new_run()
        lease = acquire_run_lock(RunStore(self.runs), run_id, 1.0)
        self.addCleanup(lease.release)
        with mock.patch.object(runlock, "RUN_LOCK_TIMEOUT", 0.2):
            for call in (self.approve, self.reject):
                started = time.monotonic()
                response = call(run_id)
                self.assert_error(response, 409, "run_busy")
                self.assertEqual(response.headers["retry-after"], "1")
                self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(self.registry.stats()["active"], 0, "a lock timeout used a job slot")
        lease.release()
        self.assertEqual(self.run_on_disk(run_id).approvals, [])
        self.finish(self.accept_approval(run_id)["job"]["job_id"])  # works once the other operation is done

    def test_a_lock_held_by_another_process_makes_the_request_busy(self):
        run_id = self.new_run()
        holder = subprocess.Popen([sys.executable, "-B", "-I", "-c", HOLDER, str(ROOT), str(self.runs), run_id, "3"],
                                  stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.stdout.close)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "READY")
        with mock.patch.object(runlock, "RUN_LOCK_TIMEOUT", 0.3):
            self.assert_error(self.approve(run_id), 409, "run_busy")
            self.assert_error(self.reject(run_id), 409, "run_busy")
        self.assertEqual(self.run_on_disk(run_id).approvals, [])

    def test_the_streamlit_decision_and_the_api_share_the_same_lock(self):
        run_id = self.new_run()
        self.hold_developer()
        self.accept_approval(run_id)
        self.developer_entered()
        stale_window = RunStore(self.runs).load(run_id)
        with self.assertRaises(RunLockBusy):  # the API job holds the run lock: Streamlit must wait, then time out
            decide_plan(stale_window, approved=False, store=RunStore(self.runs), lock_timeout=0.2)
        self.release_all()
        self.assertTrue(wait_until(lambda: self.run_on_disk(run_id).status == COMPLETED))
        with self.assertRaises(RunStateChanged):  # and afterwards it sees the decision instead of overwriting it
            decide_plan(stale_window, approved=False, store=RunStore(self.runs))
        self.assertEqual(self.run_on_disk(run_id).status, COMPLETED)

    def test_a_decision_made_in_streamlit_is_seen_by_the_api(self):
        approved, rejected = self.new_run(), self.new_run()
        decide_plan(RunStore(self.runs).load(approved), approved=True, store=RunStore(self.runs))
        decide_plan(RunStore(self.runs).load(rejected), approved=False, store=RunStore(self.runs))
        self.assertEqual(self.assert_error(self.approve(approved), 409, "not_waiting_for_approval")["details"],
                         {"status": "completed", "decision": "approved"})
        self.assertEqual(self.assert_error(self.approve(rejected), 409, "not_waiting_for_approval")["details"],
                         {"status": "cancelled", "decision": "rejected"})

    def test_after_shutdown_nothing_can_be_approved_and_nothing_is_recorded(self):
        run_id = self.new_run()
        self.registry.shutdown(0.05)
        response = self.approve(run_id)
        self.assert_error(response, 503, "shutting_down")
        self.assertEqual(response.headers["retry-after"], "5")
        self.nothing_recorded(run_id)
        self.assertEqual(self.get(f"/runs/{run_id}").status_code, 200)  # reads keep working

    def test_a_job_that_cannot_start_records_nothing_and_releases_the_lock(self):
        run_id = self.new_run()
        with mock.patch.object(JobRegistry, "submit", side_effect=JobStartFailed("no thread")):
            self.assert_error(self.approve(run_id), 503, "job_start_failed")
        self.nothing_recorded(run_id)

    def test_an_unexpected_failure_while_deciding_is_generic_and_releases_the_lock(self):
        run_id = self.new_run()
        quiet = TestClient(self.app, base_url=BASE_URL, raise_server_exceptions=False)
        with mock.patch("aether_api.decisions._check_approvable", side_effect=KeyError("C:\\private secret")):
            response = self.approve(run_id, client=quiet)
        self.assert_error(response, 500, "internal_error")
        self.assertNotIn("secret", response.text)
        self.nothing_recorded(run_id)


class RecordingTimeoutTests(DecisionTestCase):
    """The request waits only RECORD_WAIT_SECONDS for the job to save the approval. If the save is slower (a very slow disk),
    the request still answers 202, with the run as it is on disk BEFORE the approval. The wait is patched to zero and the
    approval's save is held by an event, so the slow disk is simulated without any real delay or sleep."""

    def slow_save(self, then):
        """A replacement for the core's file writer: say it was reached, wait for the test, then `then(path, text)`."""
        reached, release = threading.Event(), threading.Event()

        def write(path, text):
            reached.set()
            release.wait(30)
            return then(path, text)

        return write, reached, release

    def test_a_slow_recording_answers_202_with_the_run_as_it_was_and_the_job_records_it_later(self):
        run_id = self.new_run()
        write, reached, release = self.slow_save(fileio.write_text_atomic)
        with mock.patch.object(decisions, "RECORD_WAIT_SECONDS", 0.0), mock.patch("aether.context.write_text_atomic", write):
            response = self.approve(run_id, {"note": "slow disk"})
            self.assertEqual(response.status_code, 202, response.text)
            body = response.json()
            run = body["run"]
            self.assertEqual((run["status"], run["approvals"], run["approval_pending_resume"]),
                             ("awaiting_approval", [], False), "the snapshot must be the run BEFORE the approval")
            self.assertEqual(run["active_job"], body["job"])
            self.assertEqual(body["job"]["state"], "running")
            self.assertEqual(run["actions"], {"can_approve": False, "can_reject": False, "can_override": False,
                                              "disabled_reason": "The Developer is generating the project files."})
            self.assertTrue(reached.wait(10), "the job never reached the approval's save")
            self.assertEqual(self.run_on_disk(run_id).approvals, [], "the approval was durable before its save finished")
            self.assertFalse(self.lock_is_free(run_id), "the job must hold the run lock while it records")
            release.set()  # the disk catches up
            job = self.finish(body["job"]["job_id"])
        self.assertEqual((job["result"]["run_status"], job["error"]), ("completed", None))
        self.assertEqual(self.decisions(run_id), [("approved", "slow disk")], "recorded exactly once")
        self.assertEqual(len(self.developer_log), 1)
        self.assertEqual(self.developer_log[0]["disk_approvals"], [("A", "approved")])
        self.assertTrue(wait_until(lambda: self.lock_is_free(run_id)))
        final = self.get_run(run_id)
        self.assertEqual((final["status"], final["active_job"], final["approval_pending_resume"]), ("completed", None, False))

    def test_a_storage_failure_after_the_wait_fails_the_job_and_records_nothing(self):
        run_id = self.new_run()

        def disk_full(path, text):
            raise OSError("disk full: secret detail")

        write, reached, release = self.slow_save(disk_full)
        with mock.patch.object(decisions, "RECORD_WAIT_SECONDS", 0.0), mock.patch("aether.context.write_text_atomic", write):
            response = self.approve(run_id)
            self.assertEqual(response.status_code, 202, response.text)  # the request had already answered
            body = response.json()
            self.assertEqual((body["run"]["approvals"], body["run"]["approval_pending_resume"]), ([], False))
            self.assertTrue(reached.wait(10))
            release.set()  # now the save fails
            job = self.finish(body["job"]["job_id"], FAILED)
        self.assertEqual((job["error"]["code"], job["error"]["message"], job["result"]),
                         ("storage_unavailable", decisions.STORAGE_MESSAGE, None))
        self.assertNotIn("secret", str(job) + response.text)
        self.assertEqual(self.developer_log, [], "the Developer ran without a recorded approval")
        self.nothing_recorded(run_id)  # still awaiting approval, undecided, no job slot used, lock released
        view = self.get_run(run_id)
        self.assertEqual((view["active_job"], view["approval_pending_resume"]), (None, False))
        self.finish(self.accept_approval(run_id)["job"]["job_id"])  # a retry works and records exactly once
        self.assertEqual(self.decisions(run_id), [("approved", "")])

    def test_the_request_still_waits_for_a_fast_recording_and_answers_with_the_approval(self):
        run_id = self.new_run()
        self.hold_developer()  # the Developer is slow, the recording is not: the default wait applies
        body = self.accept_approval(run_id)
        self.assertEqual(([a["decision"] for a in body["run"]["approvals"]], body["run"]["approval_pending_resume"]),
                         (["approved"], True))
        self.release_all()
        self.finish(body["job"]["job_id"])


class ConsistencyTests(DecisionTestCase):
    def test_the_run_the_job_and_the_progress_agree_throughout(self):
        run_id = self.new_run()
        self.hold_developer()
        accepted = self.accept_approval(run_id)
        job_id = accepted["job"]["job_id"]
        self.developer_entered()
        running_run, running_job = self.get_run(run_id), self.job(job_id)
        self.assertEqual((running_job["run_id"], running_job["kind"], running_job["state"]), (run_id, "approve", RUNNING))
        self.assertEqual(running_run["active_job"]["job_id"], job_id)
        self.assertEqual(running_run["active_job"]["state"], "running")
        self.release_all()
        done_job = self.finish(job_id)
        done_run = self.get_run(run_id)
        self.assertEqual((done_run["status"], done_run["active_job"], done_job["state"]), ("completed", None, SUCCEEDED))
        self.assertEqual(done_job["result"]["files_count"], len(done_run["files"]))
        self.assertEqual([s["status"] for s in done_run["progress"]], ["done", "done", "done", "done"])
        self.assertEqual(done_job["progress"]["stage"], "finished")

    def test_reading_a_run_never_takes_the_lock_or_changes_it(self):
        run_id = self.new_run()
        self.hold_developer()
        self.accept_approval(run_id)
        self.developer_entered()
        started = time.monotonic()
        for _ in range(5):
            self.get_run(run_id)  # the Developer holds the lock; reads must not wait for it
        self.assertLess(time.monotonic() - started, 3.0)

    def test_a_run_nobody_works_on_has_the_new_fields_at_their_defaults(self):
        run_id = self.new_run()
        view = self.get_run(run_id)
        self.assertEqual((view["active_job"], view["approval_pending_resume"], view["stale"]), (None, False, False))
        self.assertTrue(view["actions"]["can_approve"])
        for entry in self.get("/history").json()["entries"]:
            self.assertNotIn("active_job", entry)

    def test_an_approved_run_created_over_the_api_end_to_end(self):
        accepted = self.accept()  # POST /runs with the real flow (fake planner released at once)
        self.finish(accepted["job_id"])
        approved = self.accept_approval(accepted["run_id"])
        self.finish(approved["job"]["job_id"])
        self.assertEqual(self.get_run(accepted["run_id"])["status"], "completed")


class SecurityTests(DecisionTestCase):
    def test_the_guard_answers_first_on_both_endpoints(self):
        run_id = self.new_run()
        for call in (self.approve, self.reject):
            with self.subTest(call=call.__name__):
                no_origin = self.client.post(f"{API}/runs/{run_id}/{call.__name__}", json={})
                self.assert_error(no_origin, 403, "origin_required")
                self.assert_error(call(run_id, headers={"Origin": "http://evil.example"}), 403, "origin_not_allowed")
                self.assert_error(call(run_id, headers={"Host": "evil.example"}), 403, "host_not_allowed")
        self.nothing_recorded(run_id)

    def test_content_type_size_and_json_rules_apply(self):
        run_id = self.new_run()
        for call in (self.approve, self.reject):
            with self.subTest(call=call.__name__):
                self.assert_error(call(run_id, content=b"{}", headers={"Content-Type": "text/plain"}), 415,
                                  "unsupported_media_type")
                self.assert_error(call(run_id, content=b" " * (16 * 1024 + 1),
                                       headers={"Content-Type": "application/json"}), 413, "request_too_large")
                self.assert_error(call(run_id, content=b"{broken", headers={"Content-Type": "application/json"}), 422,
                                  "invalid_request")
        self.nothing_recorded(run_id)

    def test_the_body_fields_are_validated(self):
        run_id = self.new_run()
        for body in ({"checkpoint": "B"}, {"note": "x" * 501}, {"unknown": 1}, {"override": ""}, {"override": "x" * 65},
                     {"acknowledged": "yes please"}, {"note": 5}):
            with self.subTest(body=list(body)):
                self.assert_error(self.approve(run_id, body), 422, "invalid_request")
        for body in ({"checkpoint": "B"}, {"note": "x" * 501}, {"unknown": 1}, {"override": "x"}, {"acknowledged": True}):
            with self.subTest(reject=list(body)):
                self.assert_error(self.reject(run_id, body), 422, "invalid_request")
        self.nothing_recorded(run_id)

    def test_other_methods_on_the_decision_paths_are_405(self):
        for method in ("PUT", "PATCH", "DELETE"):
            for action in ("approve", "reject"):
                response = self.client.request(method, f"{API}/runs/abc/{action}", headers={"Origin": ORIGIN})
                self.assert_error(response, 405, "method_not_allowed")
                self.assertEqual(response.headers["allow"], "GET, POST")
        self.assertEqual(self.client.get(f"{API}/runs/abc/approve").status_code, 405)

    def test_no_cors_and_no_private_text_in_any_response(self):
        run_id = self.new_run()
        responses = [self.approve(run_id), self.reject(run_id), self.approve(run_id), self.reject("nope"),
                     self.approve(run_id, content=b"x", headers={"Content-Type": "text/plain"})]
        for response in responses:
            self.assertFalse([h for h in response.headers if h.lower().startswith("access-control-")])
            self.assert_no_private_text(response)

    def test_read_only_mode_refuses_both_before_reading_the_body_and_changes_nothing(self):
        run_id = self.new_run()
        self.rebuild(SecuritySettings(read_only=True))
        before = snapshot_tree(self.base)
        attempts = [dict(json={}), dict(json={"note": "x" * 501}), dict(content=b"{broken", headers={"Content-Type": "application/json"}),
                    dict(content=b"x", headers={"Content-Type": "text/plain"}), dict()]
        for call in (self.approve, self.reject):
            for attempt in attempts:
                with self.subTest(call=call.__name__, attempt=list(attempt)):
                    attempt = dict(attempt)
                    headers = attempt.pop("headers", None)
                    response = call("abcdef123456", None, headers=headers, **attempt) if attempt else call("abcdef123456")
                    self.assert_error(response, 405, "writes_disabled")
                    self.assertEqual(response.headers["allow"], "GET")
        self.assertEqual(snapshot_tree(self.base), before)
        self.assertEqual(self.registry.stats()["jobs"], 0)
        self.assertEqual(self.get_run(run_id)["status"], "awaiting_approval")  # reads still work


class ExistingBehaviourTests(DecisionTestCase):
    def test_post_runs_and_the_read_endpoints_are_unchanged(self):
        accepted = self.accept()
        self.finish(accepted["job_id"])
        for path in ("/health", "/config", "/history", f"/runs/{accepted['run_id']}",
                     f"/runs/{accepted['run_id']}/checkpoint", f"/runs/{accepted['run_id']}/files",
                     f"/runs/{accepted['run_id']}/plan.md", f"/jobs/{accepted['job_id']}"):
            self.assertEqual(self.get(path).status_code, 200, path)

    def test_the_checkpoint_preview_is_still_a_pure_read(self):
        run_id = self.new_run()
        before = snapshot_tree(self.runs)
        for _ in range(3):
            self.get(f"/runs/{run_id}/checkpoint")
        self.assertEqual(snapshot_tree(self.runs), before)
        self.assertFalse((self.runs / ".locks").exists())


if __name__ == "__main__":
    unittest.main()
