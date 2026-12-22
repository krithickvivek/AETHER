"""Release gate G1 (Task 014.7): "safe for concurrent Streamlit and API use", and the whole workflow end to end.

Requirement -> Manager -> Planner -> Checkpoint A -> approve or reject -> Developer -> generated files, through the API, with
the Streamlit decision path (aether_ui.workflow.decide_plan, which the web page calls) racing it on the same runs folder:
  * in one process with real threads,
  * from real child processes,
  * and against a REAL API server process (python -m aether_api on a free local port) driven over HTTP.
Everything uses temporary folders (never real user data); generated code is never run; the network is only localhost.
"""

import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from api_support import API, BASE_URL, CALCULATOR, CALCULATOR_FILES, TODO, ApiTestCase, snapshot_tree
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, CALCULATOR, CALCULATOR_FILES, TODO, ApiTestCase, snapshot_tree

try:
    from streamlit.testing.v1 import AppTest
except ImportError:  # Streamlit is optional for the command-line app
    AppTest = None

from fastapi.testclient import TestClient

from aether.agents import PlannerAgent
from aether.context import AWAITING_APPROVAL, CANCELLED, COMPLETED, RunStore
from aether.developer import DeveloperAgent
from aether.planner import RuleBasedPlanner
from aether.runlock import acquire_run_lock
from aether_api.app import create_app
from aether_api.jobs import JobRegistry
from aether_api.security import SecuritySettings
from aether_ui import history
from aether_ui.workflow import RunLockBusy, RunStateChanged, decide_plan

ROOT = Path(__file__).resolve().parent.parent
APP_FILE = str(ROOT / "app.py")
ORIGIN = "http://localhost:8765"
LIBRARY = "Create a REST API for a library that stores books and members in a database"

# Child process = the Streamlit decision path: read the run NOW (a stale window), wait for the go signal, then decide.
STREAMLIT_DECIDER = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from aether.context import RunStore
from aether.runlock import RunLockBusy
from aether_ui.workflow import RunStateChanged, decide_plan
store, run_id, mode, go = RunStore(Path(sys.argv[2])), sys.argv[3], sys.argv[4], Path(sys.argv[5])
context = store.load(run_id)
print("READY", flush=True)
while not go.exists():
    time.sleep(0.005)
try:
    decide_plan(context, approved=(mode == "approve"), store=store, lock_timeout=30)
    print("DECIDED", flush=True)
except RunStateChanged:
    print("CHANGED", flush=True)
except RunLockBusy:
    print("BUSY", flush=True)
"""


def wait_until(predicate, timeout: float = 30.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def load_run(runs: Path, run_id: str):
    """Read a saved run, retrying the brief PermissionError Windows gives while a writer replaces the file."""
    for attempt in range(60):
        try:
            return RunStore(runs).load(run_id)
        except PermissionError:
            if attempt == 59:
                raise
            time.sleep(0.01)


class Gate:
    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()


class GatedDeveloper(DeveloperAgent):
    def __init__(self, store, gate):
        super().__init__(store)
        self.gate = gate

    def run(self, context):
        self.gate.entered.set()
        self.gate.release.wait(30)
        return super().run(context)


def gated_agents(gate):
    return lambda store: [PlannerAgent(RuleBasedPlanner()), GatedDeveloper(store, gate)]


def api_gated_agents(gate):
    """The API resumes a run with agents_for_run(store, context, provider=, progress=): same slow Developer."""
    return lambda store, context, provider=None, progress=None: gated_agents(gate)(store)


# ====================================================================== in-process: workflow and races

class G1TestCase(ApiTestCase):
    def setUp(self):
        super().setUp()
        for name in ("aether_api.jobs", "aether_api.observed_store"):
            logger, handler = logging.getLogger(name), logging.NullHandler()
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
        self.registry = JobRegistry(max_jobs=2, shutdown_grace=0.5)
        self.app = create_app(SecuritySettings(), job_registry=self.registry)
        self.client = TestClient(self.app, base_url=BASE_URL)
        self.addCleanup(self.shut_down)

    def shut_down(self):
        self.registry.shutdown(3.0)
        for thread in threading.enumerate():
            if thread.name.startswith("aether-job-"):
                thread.join(10)

    # -------------------------------------------------------------- the API as a client uses it

    def post_run(self, requirement, client=None):
        response = (client or self.client).post(f"{API}/runs", json={"requirement": requirement},
                                                headers={"Origin": ORIGIN})
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def decide(self, run_id, action, body=None, client=None):
        return (client or self.client).post(f"{API}/runs/{run_id}/{action}", json=body or {}, headers={"Origin": ORIGIN})

    def job(self, job_id):
        response = self.get(f"/jobs/{job_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait_job(self, job_id, state="succeeded"):
        self.assertTrue(wait_until(lambda: self.job(job_id)["state"] != "running"), "the job never finished")
        job = self.job(job_id)
        self.assertEqual(job["state"], state, job)
        return job

    def planned_run(self, requirement=CALCULATOR):
        """POST /runs and wait for planning: a run at Checkpoint A, as a client sees it."""
        accepted = self.post_run(requirement)
        self.wait_job(accepted["job_id"])
        run = self.get(f"/runs/{accepted['run_id']}").json()
        self.assertEqual((run["status"], run["active_job"]), ("awaiting_approval", None), run)
        return accepted["run_id"]

    def saved(self, run_id):
        return load_run(self.runs, run_id)

    def api_status(self, response):
        return response.status_code


class WorkflowTests(G1TestCase):
    def test_requirement_to_generated_files_through_the_api(self):
        accepted = self.post_run(CALCULATOR)  # the REAL Manager and rule-based Planner on a background job
        run_id, job_id = accepted["run_id"], accepted["job_id"]
        planning = self.wait_job(job_id)
        self.assertEqual((planning["kind"], planning["run_id"], planning["result"]["run_status"]),
                         ("plan", run_id, "awaiting_approval"))
        run = self.get(f"/runs/{run_id}").json()
        self.assertEqual((run["status"], run["ok"], run["files"], run["approvals"]), ("awaiting_approval", True, [], []))
        checkpoint = self.get(f"/runs/{run_id}/checkpoint").json()
        self.assertEqual((checkpoint["awaiting_approval"], checkpoint["template"]["key"]), (True, "calculator"))
        self.assertEqual(len(self.get("/history").json()["entries"]), 1)

        approved = self.decide(run_id, "approve", {"note": "ship it"})
        self.assertEqual(approved.status_code, 202, approved.text)
        approve_job = approved.json()["job"]
        self.assertEqual((approve_job["kind"], approved.json()["run"]["run_id"]), ("approve", run_id))
        done = self.wait_job(approve_job["job_id"])
        self.assertEqual((done["run_id"], done["result"]["run_status"], done["result"]["files_count"]),
                         (run_id, "completed", 4))

        final = self.get(f"/runs/{run_id}").json()
        self.assertEqual((final["status"], final["active_job"], final["approval_pending_resume"], final["stale"]),
                         ("completed", None, False, False))
        self.assertEqual([(a["decision"], a["note"]) for a in final["approvals"]], [("approved", "ship it")])
        self.assertEqual(sorted(f["path"] for f in final["files"]), CALCULATOR_FILES)
        self.assertEqual([s["status"] for s in final["progress"]], ["done"] * 4)
        listed = self.get(f"/runs/{run_id}/files").json()
        self.assertEqual(sorted(f["path"] for f in listed["files"]), CALCULATOR_FILES)
        self.assertTrue(listed["workspace"]["exists"])
        content = self.get(f"/runs/{run_id}/files/content", params={"path": "calculator.py"}).json()
        self.assertIn("def ", content["content"])
        self.assertEqual((content["changed"], content["missing"]), (False, False))
        self.assertEqual(self.get(f"/runs/{run_id}/plan.md").status_code, 200)
        self.assertTrue((self.runs / run_id / "workspace" / "calculator.py").is_file())  # persisted on disk

    def test_a_rejected_plan_never_builds_anything(self):
        run_id = self.planned_run()
        response = self.decide(run_id, "reject", {"note": "not what I meant"})
        self.assertEqual(response.status_code, 200, response.text)
        run = response.json()
        self.assertEqual((run["status"], run["files"]), ("cancelled", []))
        self.assertFalse((self.runs / run_id / "workspace").exists())
        self.assertEqual(self.registry.stats()["jobs"], 1, "only the planning job exists: a rejection uses no job")
        self.assertEqual(self.decide(run_id, "approve").status_code, 409)  # and it cannot be approved afterwards
        self.assertFalse((self.runs / run_id / "workspace").exists())

    def test_several_runs_do_not_interfere_with_each_other(self):
        calc, todo, library = self.planned_run(CALCULATOR), self.planned_run(TODO), self.planned_run(LIBRARY)
        self.assertEqual(len({calc, todo, library}), 3)
        first, second = self.decide(calc, "approve"), self.decide(todo, "approve")  # two jobs at once (the limit)
        self.assertEqual((first.status_code, second.status_code), (202, 202))
        self.assertEqual(self.decide(library, "reject").status_code, 200)
        self.wait_job(first.json()["job"]["job_id"])
        self.wait_job(second.json()["job"]["job_id"])
        views = {r: self.get(f"/runs/{r}").json() for r in (calc, todo, library)}
        self.assertEqual([views[r]["status"] for r in (calc, todo, library)], ["completed", "completed", "cancelled"])
        calc_files = {f["path"] for f in views[calc]["files"]}
        todo_files = {f["path"] for f in views[todo]["files"]}
        self.assertEqual(calc_files, set(CALCULATOR_FILES))
        self.assertIn("server.py", todo_files)
        self.assertTrue(calc_files != todo_files and "calculator.py" not in todo_files)
        self.assertEqual(views[library]["files"], [])
        for run_id, files in ((calc, calc_files), (todo, todo_files)):  # every file lives in its own run's workspace only
            on_disk = {p.relative_to(self.runs / run_id / "workspace").as_posix()
                       for p in (self.runs / run_id / "workspace").rglob("*") if p.is_file()}
            self.assertEqual(on_disk, files)
        self.assertFalse((self.runs / library / "workspace").exists())
        self.assertEqual(len(self.get("/history").json()["entries"]), 3)
        self.assertEqual(self.registry.stats()["active"], 0)

    def test_the_job_and_run_agree_at_every_step_even_for_a_failed_developer(self):
        run_id = self.planned_run(CALCULATOR)
        with mock.patch.object(DeveloperAgent, "run", side_effect=RuntimeError("template broke")):
            job = self.wait_job(self.decide(run_id, "approve").json()["job"]["job_id"])
        self.assertEqual((job["state"], job["result"]["run_status"], job["error"]), ("succeeded", "failed", None))
        run = self.get(f"/runs/{run_id}").json()
        self.assertEqual((run["status"], run["active_job"], run["files"]), ("failed", None, []))
        self.assertEqual(self.decide(run_id, "approve").status_code, 409)

    def test_reads_history_clear_and_read_only_mode_after_a_full_workflow(self):
        run_id = self.planned_run()
        self.wait_job(self.decide(run_id, "approve").json()["job"]["job_id"])
        cleared = self.client.delete(f"{API}/history", headers={"Origin": ORIGIN})
        self.assertEqual(cleared.status_code, 204)
        self.assertEqual(self.get("/history").json()["entries"], [])
        read_only = TestClient(create_app(SecuritySettings(read_only=True)), base_url=BASE_URL)
        before = snapshot_tree(self.base)
        self.assertEqual(read_only.get(f"{API}/runs/{run_id}").json()["status"], "completed")  # runs survive the clear
        self.assertEqual(read_only.get(f"{API}/runs/{run_id}/files").status_code, 200)
        for method, path in (("POST", "/runs"), ("POST", f"/runs/{run_id}/approve"), ("POST", f"/runs/{run_id}/reject"),
                             ("DELETE", "/history")):
            response = read_only.request(method, API + path, json={"requirement": CALCULATOR}, headers={"Origin": ORIGIN})
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (405, "writes_disabled"), path)
        self.assertEqual(snapshot_tree(self.base), before)

    def test_the_guard_and_validation_still_protect_every_write_route(self):
        run_id = self.planned_run()
        routes = [("POST", "/runs", {"requirement": CALCULATOR}), ("POST", f"/runs/{run_id}/approve", {}),
                  ("POST", f"/runs/{run_id}/reject", {}), ("DELETE", "/history", None)]
        before = snapshot_tree(self.base)
        for method, path, body in routes:
            with self.subTest(path=path):
                kwargs = {} if body is None else {"json": body}
                self.assertEqual(self.client.request(method, API + path, **kwargs).status_code, 403)  # no Origin
                self.assertEqual(self.client.request(method, API + path, headers={"Origin": "http://evil.example"},
                                                     **kwargs).status_code, 403)
                self.assertEqual(self.client.request(method, API + path, headers={"Origin": ORIGIN, "Host": "evil.example"},
                                                     **kwargs).status_code, 403)
        self.assertEqual(snapshot_tree(self.base), before, "a refused write changed something")
        self.assertEqual(self.get(f"/runs/{run_id}").json()["status"], "awaiting_approval")


class StreamlitVersusApiThreadTests(G1TestCase):
    """The Streamlit decision (decide_plan) and the API decide the same run at the same moment, from real threads."""

    def streamlit(self, run_id, approve):
        stale_window = self.saved(run_id)
        barrier = self.barrier

        def call():
            barrier.wait(15)
            try:
                decide_plan(stale_window, approved=approve, store=RunStore(self.runs), lock_timeout=30)
                return "DECIDED"
            except RunStateChanged:
                return "CHANGED"
            except RunLockBusy:
                return "BUSY"
        return call

    def api(self, run_id, action):
        client = TestClient(self.app, base_url=BASE_URL)
        barrier = self.barrier

        def call():
            barrier.wait(15)
            response = self.decide(run_id, action, client=client)
            return ("DECIDED" if response.status_code in (200, 202) else f"REFUSED-{response.status_code}")
        return call

    def race(self, run_id, contenders):
        """contenders: [("streamlit"|"api", "approve"|"reject")]. Returns the outcome of each."""
        self.barrier = threading.Barrier(len(contenders))
        calls = [self.streamlit(run_id, action == "approve") if who == "streamlit" else self.api(run_id, action)
                 for who, action in contenders]
        outcomes = [None] * len(calls)

        def run(index):
            outcomes[index] = calls[index]()

        threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
        [t.start() for t in threads]
        [t.join(120) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "a deadlock: a contender is still waiting")
        self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0), "an approve job never finished")
        return outcomes

    def assert_one_decision(self, run_id, outcomes):
        winners = [o for o in outcomes if o == "DECIDED"]
        self.assertEqual(len(winners), 1, outcomes)
        for outcome in outcomes:
            self.assertIn(outcome, ("DECIDED", "CHANGED", "BUSY", "REFUSED-409"), outcomes)
        context = self.saved(run_id)
        self.assertEqual(len([a for a in context.approvals if a.checkpoint == "A"]), 1, "two decisions were recorded")
        developer_done = [e for e in context.events if e.agent == "Developer" and e.status == "done"]
        if context.status == CANCELLED:
            self.assertEqual((developer_done, context.files), ([], []))
            self.assertFalse((self.runs / run_id / "workspace").exists(), "a rejected run was built")
        else:
            self.assertEqual(context.status, COMPLETED)
            self.assertEqual(len(developer_done), 1, "the Developer ran more than once")
            self.assertEqual(sorted(f.path for f in context.files), CALCULATOR_FILES)
        self.assertTrue(acquire_run_lock(RunStore(self.runs), run_id, 2.0).release() is True, "the run stayed locked")
        return context

    def test_streamlit_approve_against_api_approve(self):
        for round_number in range(3):
            with self.subTest(round=round_number):
                run_id = self.planned_run()
                context = self.assert_one_decision(run_id, self.race(run_id, [("streamlit", "approve"), ("api", "approve")]))
                self.assertEqual(context.status, COMPLETED)

    def test_streamlit_reject_against_api_approve_never_both_win(self):
        for round_number in range(4):
            with self.subTest(round=round_number):
                run_id = self.planned_run()
                self.assert_one_decision(run_id, self.race(run_id, [("streamlit", "reject"), ("api", "approve")]))

    def test_api_reject_against_streamlit_approve_never_both_win(self):
        for round_number in range(4):
            with self.subTest(round=round_number):
                run_id = self.planned_run()
                self.assert_one_decision(run_id, self.race(run_id, [("api", "reject"), ("streamlit", "approve")]))

    def test_all_four_contenders_at_once(self):
        for round_number in range(3):
            with self.subTest(round=round_number):
                run_id = self.planned_run()
                self.assert_one_decision(run_id, self.race(run_id, [
                    ("streamlit", "approve"), ("streamlit", "reject"), ("api", "approve"), ("api", "reject")]))

    def test_eight_contenders_on_one_run(self):
        run_id = self.planned_run()
        self.assert_one_decision(run_id, self.race(run_id, [("streamlit", "approve"), ("api", "approve")] * 4))

    def test_different_runs_decided_by_different_interfaces_do_not_interfere(self):
        first, second = self.planned_run(CALCULATOR), self.planned_run(TODO)
        barrier = threading.Barrier(2)
        results = {}

        def streamlit_side():
            window = self.saved(first)
            barrier.wait(15)
            decide_plan(window, approved=True, store=RunStore(self.runs))
            results["streamlit"] = "DECIDED"

        def api_side():
            client = TestClient(self.app, base_url=BASE_URL)
            barrier.wait(15)
            results["api"] = self.decide(second, "approve", client=client).status_code

        threads = [threading.Thread(target=streamlit_side), threading.Thread(target=api_side)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(results, {"streamlit": "DECIDED", "api": 202})
        self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))
        self.assertEqual((self.saved(first).status, self.saved(second).status), (COMPLETED, COMPLETED))

    def test_the_streamlit_window_sees_the_api_decision_and_the_api_sees_the_streamlit_one(self):
        by_api, by_streamlit = self.planned_run(), self.planned_run()
        stale = self.saved(by_api)
        self.wait_job(self.decide(by_api, "approve").json()["job"]["job_id"])
        with self.assertRaises(RunStateChanged):
            decide_plan(stale, approved=False, store=RunStore(self.runs))
        self.assertEqual(self.saved(by_api).status, COMPLETED)
        decide_plan(self.saved(by_streamlit), approved=False, store=RunStore(self.runs), note="rejected in the web app")
        response = self.decide(by_streamlit, "approve")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["details"], {"status": "cancelled", "decision": "rejected"})
        self.assertFalse((self.runs / by_streamlit / "workspace").exists())

    def test_the_two_interfaces_exclude_each_other_while_a_developer_is_running(self):
        gate = Gate()
        run_id = self.planned_run()
        with mock.patch("aether_api.decisions.agents_for_run", api_gated_agents(gate)):  # the API job's Developer is slow
            self.assertEqual(self.decide(run_id, "approve").status_code, 202)
            self.assertTrue(gate.entered.wait(15))
            with self.assertRaises(RunLockBusy):  # Streamlit must wait for the API job's lock, then give up
                decide_plan(self.saved(run_id), approved=False, store=RunStore(self.runs), lock_timeout=0.2)
            gate.release.set()
            self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))
        self.assertEqual(self.saved(run_id).status, COMPLETED)

        gate2, other = Gate(), self.planned_run()
        outcome = []
        with mock.patch("aether_ui.workflow.project_agents", gated_agents(gate2)):  # now Streamlit's Developer is slow
            streamlit = threading.Thread(
                target=lambda: outcome.append(decide_plan(self.saved(other), approved=True, store=RunStore(self.runs))))
            streamlit.start()
            self.assertTrue(gate2.entered.wait(15))
            for action in ("approve", "reject"):  # the API refuses while Streamlit holds the lock
                with mock.patch("aether.runlock.RUN_LOCK_TIMEOUT", 0.2):
                    response = self.decide(other, action)
                self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "run_busy"))
            gate2.release.set()
            streamlit.join(60)
        self.assertEqual(self.saved(other).status, COMPLETED)
        self.assertEqual(len(self.saved(other).approvals), 1)


@unittest.skipIf(AppTest is None, "Streamlit is not installed")
class StreamlitPageVersusApiTests(G1TestCase):
    """The real Streamlit page (AppTest, no browser) and the API on the same data."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch("urllib.request.urlopen", side_effect=OSError("network blocked in tests"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def open_page(self):
        app = AppTest.from_file(APP_FILE, default_timeout=60).run()
        app.text_area(key="requirement").input(CALCULATOR)
        app.button(key="generate").click().run()
        self.assertFalse(app.exception)
        return app, app.session_state["context"].run_id

    def warnings(self, app):
        return " ".join(w.value for w in app.warning)

    def test_the_api_approves_while_a_streamlit_window_still_shows_the_plan(self):
        app, run_id = self.open_page()
        self.wait_job(self.decide(run_id, "approve", {"note": "from the API"}).json()["job"]["job_id"])
        app.button(key="reject_plan").click().run()  # the stale window tries to reject what the API approved
        self.assertFalse(app.exception)
        self.assertIn("already approved", self.warnings(app))
        self.assertEqual(self.saved(run_id).status, COMPLETED)
        self.assertEqual([a.decision for a in self.saved(run_id).approvals], ["approved"])
        self.assertEqual(app.session_state["context"].status, COMPLETED)

    def test_the_api_rejects_while_a_streamlit_window_still_shows_the_plan(self):
        app, run_id = self.open_page()
        self.assertEqual(self.decide(run_id, "reject", {"note": "from the API"}).status_code, 200)
        app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("already rejected", self.warnings(app))
        self.assertFalse((self.runs / run_id / "workspace").exists())
        self.assertEqual(self.saved(run_id).status, CANCELLED)

    def test_the_page_decision_is_seen_by_the_api_and_a_running_api_job_makes_the_page_wait(self):
        app, run_id = self.open_page()
        app.button(key="approve_plan").click().run()
        self.assertFalse(app.exception)
        self.assertIn("The Developer generated 4 files", app.success[-1].value)
        error = self.decide(run_id, "approve")
        self.assertEqual((error.status_code, error.json()["error"]["details"]["decision"]), (409, "approved"))
        second, other = self.open_page()
        gate = Gate()
        with mock.patch("aether_api.decisions.agents_for_run", api_gated_agents(gate)):
            self.assertEqual(self.decide(other, "approve").status_code, 202)
            self.assertTrue(gate.entered.wait(15))
            with mock.patch("aether.runlock.RUN_LOCK_TIMEOUT", 0.3):
                second.button(key="reject_plan").click().run()
            self.assertFalse(second.exception)
            self.assertIn("busy", self.warnings(second))
            gate.release.set()
            self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))
        self.assertEqual(self.saved(other).status, COMPLETED)


class StreamlitProcessVersusApiTests(G1TestCase):
    """A real child process takes the Streamlit decision path while the API decides: the lock is a file lock, so it must hold."""

    def child(self, run_id, mode, go):
        process = subprocess.Popen([sys.executable, "-B", "-I", "-c", STREAMLIT_DECIDER, str(ROOT), str(self.runs),
                                    run_id, mode, str(go)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "READY")
        return process

    def test_a_streamlit_process_and_the_api_never_both_decide(self):
        for round_number, (child_mode, api_action) in enumerate(
                [("approve", "approve"), ("reject", "approve"), ("approve", "reject"), ("reject", "reject")]):
            with self.subTest(round=round_number, child=child_mode, api=api_action):
                run_id = self.planned_run()
                go = Path(self.temp_dir.name) / f"go{round_number}"
                child = self.child(run_id, child_mode, go)
                go.write_text("go")
                response = self.decide(run_id, api_action)
                child_result = child.stdout.readline().strip()
                api_result = "DECIDED" if response.status_code in (200, 202) else f"REFUSED-{response.status_code}"
                self.assertEqual(sorted([child_result, api_result]).count("DECIDED"), 1, (child_result, api_result))
                self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))
                context = self.saved(run_id)
                self.assertEqual(len(context.approvals), 1)
                decision = context.approvals[0].decision
                if decision == "approved":
                    self.assertEqual(context.status, COMPLETED)
                    self.assertEqual(len([e for e in context.events if e.agent == "Developer" and e.status == "done"]), 1)
                else:
                    self.assertEqual(context.status, CANCELLED)
                    self.assertFalse((self.runs / run_id / "workspace").exists())

    def test_a_decision_made_by_a_streamlit_process_is_not_overwritten_by_a_stale_api_request(self):
        run_id = self.planned_run()
        go = Path(self.temp_dir.name) / "go"
        child = self.child(run_id, "reject", go)
        go.write_text("go")
        self.assertEqual(child.stdout.readline().strip(), "DECIDED")
        child.wait(timeout=60)
        response = self.decide(run_id, "approve")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "not_waiting_for_approval"))
        self.assertEqual(self.saved(run_id).status, CANCELLED)


# ====================================================================== a real API server process

def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def call(port, method, path, body=None, headers=None, host=None, raw=None, origin=True):
    """One HTTP request to the live server. Returns (status, response headers, parsed JSON or None)."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        sent = dict(headers or {})
        if origin:
            sent.setdefault("Origin", f"http://127.0.0.1:{port}")
        data = raw
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            sent.setdefault("Content-Type", "application/json")
        connection.putrequest(method, path, skip_host=host is not None)
        if host is not None:
            connection.putheader("Host", host)
        for key, value in sent.items():
            connection.putheader(key, value)
        if data is not None:
            connection.putheader("Content-Length", str(len(data)))
        connection.endheaders(data)
        response = connection.getresponse()
        payload = response.read()
        return (response.status, {k.lower(): v for k, v in response.getheaders()},
                json.loads(payload) if payload else None)
    finally:
        connection.close()


class LiveServer:
    """python -m aether_api on a free port with temporary data folders. Stopped by close()."""

    def __init__(self, folder: Path, *extra_args: str):
        self.folder = folder
        self.runs, self.history = folder / "runs", folder / "history.json"
        self.port = free_port()
        self.log = open(folder / f"server-{self.port}.log", "wb")
        env = {**os.environ, "AETHER_RUNS_DIR": str(self.runs), "AETHER_HISTORY_FILE": str(self.history),
               "PYTHONUNBUFFERED": "1"}
        env.pop("AETHER_PLANNER", None)
        env.pop("AETHER_API_READ_ONLY", None)
        self.process = subprocess.Popen([sys.executable, "-B", "-m", "aether_api", "--port", str(self.port), *extra_args],
                                        cwd=str(ROOT), env=env, stdout=self.log, stderr=subprocess.STDOUT)

    def wait_ready(self, timeout=45.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                return False
            try:
                if call(self.port, "GET", "/api/v1/health", origin=False)[0] == 200:
                    return True
            except OSError:
                time.sleep(0.1)
        return False

    def log_text(self) -> str:
        self.log.flush()
        return (self.folder / f"server-{self.port}.log").read_text(encoding="utf-8", errors="replace")

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(15)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(15)
        self.log.close()


class LiveServerTests(unittest.TestCase):
    """The whole workflow against a REAL server process over HTTP, with a Streamlit-path process racing it."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.writable = LiveServer(Path(cls.temp.name))
        cls.addClassCleanup(cls.writable.close)
        (Path(cls.temp.name) / "ro").mkdir()
        cls.read_only = LiveServer(Path(cls.temp.name) / "ro", "--read-only")
        cls.addClassCleanup(cls.read_only.close)
        if not cls.writable.wait_ready() or not cls.read_only.wait_ready():
            raise AssertionError("an API server did not start:\n" + cls.writable.log_text() + cls.read_only.log_text())
        cls.port, cls.ro_port = cls.writable.port, cls.read_only.port

    # -------------------------------------------------------------- helpers

    def api(self, method, path, body=None, **kwargs):
        return call(self.port, method, "/api/v1" + path, body, **kwargs)

    def wait_job(self, job_id, state="succeeded"):
        self.assertTrue(wait_until(lambda: self.api("GET", f"/jobs/{job_id}")[2]["state"] != "running"), "job never ended")
        job = self.api("GET", f"/jobs/{job_id}")[2]
        self.assertEqual(job["state"], state, job)
        return job

    def planned_run(self, requirement=CALCULATOR):
        status, _, body = self.api("POST", "/runs", {"requirement": requirement})
        self.assertEqual(status, 202, body)
        self.wait_job(body["job_id"])
        run = self.api("GET", f"/runs/{body['run_id']}")[2]
        self.assertEqual(run["status"], "awaiting_approval")
        return body["run_id"]

    # -------------------------------------------------------------- tests

    def test_both_servers_started_and_report_their_mode(self):
        health = self.api("GET", "/health", origin=False)[2]
        self.assertEqual((health["status"], health["writes_enabled"], health["read_only"]), ("ok", True, False))
        ro_health = call(self.ro_port, "GET", "/api/v1/health", origin=False)[2]
        self.assertEqual((ro_health["writes_enabled"], ro_health["read_only"]), (False, True))
        self.assertNotEqual(health["instance_id"], ro_health["instance_id"])
        self.assertEqual(self.api("GET", "/config", origin=False)[0], 200)
        self.assertEqual(self.api("GET", "/history", origin=False)[2]["file_state"] in ("ok", "missing"), True)

    def test_requirement_to_generated_files_over_real_http(self):
        status, headers, body = self.api("POST", "/runs", {"requirement": CALCULATOR})
        self.assertEqual(status, 202, body)
        self.assertEqual(headers["location"], body["status_url"])
        run_id = body["run_id"]
        self.assertRegex(run_id, r"^[0-9a-f]{12}$")
        self.assertEqual(self.wait_job(body["job_id"])["result"]["run_status"], "awaiting_approval")
        status, _, accepted = self.api("POST", f"/runs/{run_id}/approve", {"note": "live"})
        self.assertEqual(status, 202, accepted)
        self.wait_job(accepted["job"]["job_id"])
        run = self.api("GET", f"/runs/{run_id}")[2]
        self.assertEqual((run["status"], sorted(f["path"] for f in run["files"])), ("completed", CALCULATOR_FILES))
        content = self.api("GET", f"/runs/{run_id}/files/content?path=calculator.py")[2]
        self.assertFalse(content["changed"] or content["missing"])
        self.assertTrue((self.writable.runs / run_id / "workspace" / "calculator.py").is_file())

    def test_a_rejection_over_real_http_builds_nothing(self):
        run_id = self.planned_run()
        status, _, run = self.api("POST", f"/runs/{run_id}/reject", {"note": "no"})
        self.assertEqual((status, run["status"], run["files"]), (200, "cancelled", []))
        self.assertFalse((self.writable.runs / run_id / "workspace").exists())
        self.assertEqual(self.api("POST", f"/runs/{run_id}/approve", {})[0], 409)

    def test_six_simultaneous_approvals_make_one_decision_and_one_build(self):
        run_id = self.planned_run()
        barrier, statuses = threading.Barrier(6), []

        def approve():
            barrier.wait(15)
            statuses.append(self.api("POST", f"/runs/{run_id}/approve", {})[0])

        threads = [threading.Thread(target=approve) for _ in range(6)]
        [t.start() for t in threads]
        [t.join(120) for t in threads]
        self.assertEqual(sorted(statuses), [202] + [409] * 5)
        self.assertTrue(wait_until(lambda: self.api("GET", f"/runs/{run_id}")[2]["status"] == "completed"))
        run = self.api("GET", f"/runs/{run_id}")[2]
        self.assertEqual(([a["decision"] for a in run["approvals"]], run["active_job"]), (["approved"], None))
        self.assertEqual(len([e for e in run["events"] if e["agent"] == "Developer" and e["status"] == "done"]), 1)

    def test_a_streamlit_decision_process_races_the_live_server(self):
        for round_number, (mode, action) in enumerate([("approve", "approve"), ("reject", "approve"), ("approve", "reject")]):
            with self.subTest(round=round_number, streamlit=mode, api=action):
                run_id = self.planned_run()
                go = Path(self.temp.name) / f"go-{self.id()}-{round_number}"
                process = subprocess.Popen([sys.executable, "-B", "-I", "-c", STREAMLIT_DECIDER, str(ROOT),
                                            str(self.writable.runs), run_id, mode, str(go)],
                                           stdout=subprocess.PIPE, text=True)
                self.addCleanup(process.wait)
                self.addCleanup(process.stdout.close)
                self.addCleanup(process.kill)
                self.assertEqual(process.stdout.readline().strip(), "READY")
                go.write_text("go")
                status, _, body = self.api("POST", f"/runs/{run_id}/{action}", {})
                child = process.stdout.readline().strip()
                api = "DECIDED" if status in (200, 202) else f"REFUSED-{status}"
                self.assertEqual([child, api].count("DECIDED"), 1, (child, api, body))
                self.assertTrue(wait_until(
                    lambda: self.api("GET", f"/runs/{run_id}")[2]["status"] in ("completed", "cancelled")))
                run = self.api("GET", f"/runs/{run_id}")[2]
                self.assertEqual(len(run["approvals"]), 1)
                self.assertEqual(run["active_job"], None)
                self.assertEqual(bool(run["files"]), run["status"] == "completed")

    def test_a_stale_streamlit_window_cannot_overwrite_a_live_server_decision(self):
        run_id = self.planned_run()
        stale = load_run(self.writable.runs, run_id)
        status, _, accepted = self.api("POST", f"/runs/{run_id}/approve", {})
        self.assertEqual(status, 202)
        self.wait_job(accepted["job"]["job_id"])
        with self.assertRaises(RunStateChanged):
            decide_plan(stale, approved=False, store=RunStore(self.writable.runs))
        self.assertEqual(load_run(self.writable.runs, run_id).status, COMPLETED)

    def test_the_guard_and_validation_over_real_http(self):
        run_id = self.planned_run()
        host_ok = f"127.0.0.1:{self.port}"
        self.assertEqual(self.api("POST", "/runs", {"requirement": CALCULATOR}, origin=False)[0], 403)
        self.assertEqual(self.api("POST", "/runs", {"requirement": CALCULATOR}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.api("POST", "/runs", {"requirement": CALCULATOR}, host="evil.example")[0], 403)
        self.assertEqual(self.api("GET", "/health", host="evil.example", origin=False)[0], 403)
        self.assertEqual(self.api("POST", "/runs", raw=b'{"requirement": "x"}', headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.api("POST", "/runs", raw=b" " * (16 * 1024 + 1), headers={"Content-Type": "application/json"})[0], 413)
        self.assertEqual(self.api("POST", "/runs", {"requirement": "   "})[0], 422)
        self.assertEqual(self.api("POST", "/runs", {"requirement": CALCULATOR, "extra": 1})[0], 422)
        self.assertEqual(self.api("POST", f"/runs/{run_id}/approve", {"note": "x" * 501})[0], 422)
        self.assertEqual(self.api("PUT", "/runs", {})[0], 405)
        self.assertEqual(self.api("GET", "/health", headers={"Origin": f"http://{host_ok}"})[0], 200)
        self.assertEqual(self.api("GET", f"/runs/{run_id}")[2]["status"], "awaiting_approval")  # nothing changed it

    def test_the_read_only_server_refuses_every_write_and_creates_nothing(self):
        before = sorted(p.name for p in (Path(self.temp.name) / "ro").iterdir())
        for method, path, body in (("POST", "/runs", {"requirement": CALCULATOR}), ("POST", "/runs/abcdef123456/approve", {}),
                                   ("POST", "/runs/abcdef123456/reject", {}), ("DELETE", "/history", None)):
            status, headers, error = call(self.ro_port, method, "/api/v1" + path, body)
            self.assertEqual((status, error["error"]["code"], headers["allow"]), (405, "writes_disabled", "GET"), path)
        self.assertEqual(sorted(p.name for p in (Path(self.temp.name) / "ro").iterdir()), before)
        self.assertEqual(call(self.ro_port, "GET", "/api/v1/history", origin=False)[0], 200)

    def test_history_can_be_cleared_without_touching_runs(self):
        run_id = self.planned_run()
        self.assertGreaterEqual(len(self.api("GET", "/history")[2]["entries"]), 1)
        status, _, body = self.api("DELETE", "/history")
        self.assertEqual((status, body), (204, None))
        self.assertEqual(self.api("GET", "/history")[2]["entries"], [])
        self.assertEqual(self.api("GET", f"/runs/{run_id}")[2]["status"], "awaiting_approval")

    def test_zz_the_servers_ran_without_errors(self):
        for server in (self.writable, self.read_only):
            self.assertIsNone(server.process.poll(), "a server stopped by itself:\n" + server.log_text())
            text = server.log_text()
            self.assertNotIn("Traceback", text)
            self.assertNotIn("Error", text)
            self.assertIn("Uvicorn running", text)


if __name__ == "__main__":
    unittest.main()
