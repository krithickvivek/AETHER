"""POST /api/v1/runs (Task 014.5): start planning on a background job and get the run id as early as it exists.

The real Manager, planners' contract, RunStore, ObservedRunStore, JobRegistry and FastAPI app are used. The planner is
replaced by a GatedPlanner (a real RuleBasedPlanner that waits for the test to release it), so every background-job test
is synchronised with events, never with sleeps. Temporary folders, blocked network, generated code never run.
"""

import os
import re
import threading
import time
from unittest import mock

try:
    from api_support import API, BASE_URL, CALCULATOR, ApiTestCase, snapshot_tree
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, BASE_URL, CALCULATOR, ApiTestCase, snapshot_tree

import logging
import unittest

from fastapi.testclient import TestClient

from aether import fileio
from aether.context import SOURCE_ROOT, RunStore
from aether.planner import RuleBasedPlanner
from aether_api import planning
from aether_api.app import create_app
from aether_api.jobs import FAILED, INTERRUPTED, RUNNING, SUCCEEDED, JobRegistry
from aether_api.security import MAX_BODY_BYTES, SecuritySettings
from aether_ui import history

ORIGIN = "http://localhost:8765"
JOB_ID = re.compile(r"^[0-9a-f]{32}$")


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.005) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class GatedPlanner(RuleBasedPlanner):
    """A real planner that tells the test when it was called and waits to be released."""

    def __init__(self, owner, kind):
        self.owner, self.kind = owner, kind
        self.entered, self.release = threading.Event(), threading.Event()

    def create_plan(self, brief):
        self.owner.enter()
        try:
            self.entered.set()
            if not self.release.wait(30):
                raise TimeoutError("the test never released the planner")
            if self.owner.planner_error is not None:
                raise self.owner.planner_error
            return super().create_plan(brief)
        finally:
            self.owner.leave()


class CreateRunTestCase(ApiTestCase):
    max_jobs = 2

    def setUp(self):
        super().setUp()
        for name in ("aether_api.jobs", "aether_api.observed_store"):  # deliberate failure logs stay out of the output
            logger, handler = logging.getLogger(name), logging.NullHandler()
            logger.addHandler(handler)
            self.addCleanup(logger.removeHandler, handler)
        self.registry = JobRegistry(max_jobs=self.max_jobs, shutdown_grace=0.3)
        self.rebuild(self.settings)
        self.hold = False                 # True: planners wait until the test releases them
        self.planner_error = None         # an exception the planner raises once released
        self.build_error = None           # an exception build_planner raises
        self.planners, self._lock, self.running, self.peak = [], threading.Lock(), 0, 0
        self.build_patcher = mock.patch("aether_api.planning.build_planner", self._build)
        self.build_patcher.start()
        self.addCleanup(self.build_patcher.stop)
        self.addCleanup(self.shut_down)

    # -------------------------------------------------------------- the fake planner and the app

    def _build(self, kind=None):
        if self.build_error is not None:
            raise self.build_error
        planner = GatedPlanner(self, kind)
        with self._lock:
            self.planners.append(planner)
        if not self.hold:
            planner.release.set()
        return planner

    def enter(self):
        with self._lock:
            self.running += 1
            self.peak = max(self.peak, self.running)

    def leave(self):
        with self._lock:
            self.running -= 1

    def release_all(self):
        self.hold = False
        with self._lock:
            planners = list(self.planners)
        for planner in planners:
            planner.release.set()

    def shut_down(self):
        """Release every planner, stop the registry, and WAIT for the worker threads (an abandoned worker would otherwise
        keep writing into a later test's temporary folders)."""
        self.release_all()
        self.registry.shutdown(3.0)
        for thread in threading.enumerate():
            if thread.name.startswith("aether-job-"):
                thread.join(10)

    def rebuild(self, settings):
        self.app = create_app(settings, job_registry=self.registry)
        self.client = TestClient(self.app, base_url=BASE_URL)

    # -------------------------------------------------------------- requests

    def post(self, body=None, headers=None, client=None, **kwargs):
        sent = {"Origin": ORIGIN, **(headers or {})}
        if body is not None and "content" not in kwargs:
            kwargs["json"] = body
        return (client or self.client).post(f"{API}/runs", headers=sent, **kwargs)

    def accept(self, body=None, **kwargs):
        response = self.post({"requirement": CALCULATOR} if body is None else body, **kwargs)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def job(self, job_id):
        response = self.get(f"/jobs/{job_id}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def finish(self, job_id, state=SUCCEEDED):
        self.assertTrue(wait_until(lambda: self.job(job_id)["state"] == state), f"job never became {state}")
        return self.job(job_id)

    def planner_entered(self, count=1):
        self.assertTrue(wait_until(lambda: sum(p.entered.is_set() for p in list(self.planners)) >= count),
                        "the planner was never called")

    def no_side_effects(self):
        self.assertFalse(self.runs.exists(), "a run folder appeared")
        self.assertEqual(self.registry.stats()["jobs"], 0)
        self.assertEqual(self.registry.stats()["active"], 0)


class ValidRequestTests(CreateRunTestCase):
    def test_a_valid_request_is_accepted_with_the_job_and_the_run_id(self):
        response = self.post({"requirement": CALCULATOR, "planner": "rule"})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(set(body), {"run_id", "job_id", "kind", "state", "status_url", "run_url", "instance_id",
                                    "project_id", "project_name", "project_created", "task_sequence"})
        self.assertRegex(body["job_id"], JOB_ID)
        self.assertRegex(body["run_id"], r"^[0-9a-f]{12}$")
        self.assertEqual(body["kind"], "plan")
        self.assertIn(body["state"], ("running", "succeeded"))  # a very fast job may already be finished
        self.assertEqual(body["status_url"], f"{API}/jobs/{body['job_id']}")
        self.assertEqual(body["run_url"], f"{API}/runs/{body['run_id']}")
        self.assertEqual(body["instance_id"], self.get("/health").json()["instance_id"])
        self.assertEqual(response.headers["location"], body["status_url"])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assert_no_private_text(response)

    def test_the_planner_is_optional_and_the_requirement_is_trimmed(self):
        body = self.accept({"requirement": f"   {CALCULATOR}   \n"})
        self.assertEqual(self.get(f"/runs/{body['run_id']}").json()["requirement"], CALCULATOR)
        self.assertEqual(self.planners[0].kind, "rule")  # the server default

    def test_the_server_default_planner_is_used_when_none_is_given(self):
        with mock.patch.dict(os.environ, {"AETHER_PLANNER": "ollama"}):
            self.accept()
        self.assertEqual(self.planners[0].kind, "ollama")

    def test_an_invalid_server_setting_falls_back_to_the_rule_based_planner(self):
        with mock.patch.dict(os.environ, {"AETHER_PLANNER": "bogus"}):
            self.accept()
        self.assertEqual(self.planners[0].kind, "rule")

    def test_the_job_ends_with_a_saved_run_at_checkpoint_a_and_a_history_entry(self):
        accepted = self.accept()
        job = self.finish(accepted["job_id"])
        self.assertEqual(job["result"], {"run_status": "awaiting_approval", "ok": True, "ai_generated": False,
                                         "fallback_reason": None, "files_count": None, "warnings": []})
        self.assertIsNone(job["error"])
        run = self.get(f"/runs/{accepted['run_id']}").json()
        self.assertEqual((run["status"], run["source"], run["ok"]), ("awaiting_approval", "run", True))
        self.assertEqual(len(self.get("/history").json()["entries"]), 1)
        self.assertFalse(self.store_workspace(accepted["run_id"]), "no project files before approval")

    def test_the_real_rule_based_planner_end_to_end_without_any_fake(self):
        self.build_patcher.stop()  # the unpatched aether.config.build_planner and the real Manager pipeline
        accepted = self.accept({"requirement": "Build a to-do website where users can log in and save their tasks"})
        job = self.finish(accepted["job_id"])
        self.assertEqual((job["result"]["run_status"], job["result"]["ok"]), ("awaiting_approval", True))
        checkpoint = self.get(f"/runs/{accepted['run_id']}/checkpoint").json()
        self.assertEqual(checkpoint["template"]["key"], "todo_web")  # the plan is real, so the template fit is real
        self.assertEqual(self.planners, [], "the fake planner was used")

    def store_workspace(self, run_id):
        return RunStore(self.runs).workspace_dir(run_id).exists()

    def test_planning_never_approves_or_writes_project_files(self):
        accepted = self.accept()
        self.finish(accepted["job_id"])
        context = RunStore(self.runs).load(accepted["run_id"])
        self.assertEqual((context.status, context.approvals, context.files), ("awaiting_approval", [], []))
        self.assertEqual(sorted(p.name for p in (self.runs / accepted["run_id"]).iterdir()),
                         ["context.json", "events.jsonl"])
        self.assertFalse((self.runs / ".locks").exists(), "planning takes no run lock")

    def test_existing_read_endpoints_still_work_after_a_run_was_started(self):
        accepted = self.accept()
        self.finish(accepted["job_id"])
        for path in ("/health", "/config", "/history", f"/runs/{accepted['run_id']}",
                     f"/runs/{accepted['run_id']}/checkpoint", f"/runs/{accepted['run_id']}/files",
                     f"/runs/{accepted['run_id']}/plan.md", "/planners/ollama/status"):
            self.assertEqual(self.get(path).status_code, 200, path)


class EarlyRunIdTests(CreateRunTestCase):
    def test_the_run_id_is_available_while_the_planner_is_still_executing(self):
        self.hold = True
        accepted = self.accept()
        self.planner_entered()
        self.assertIsNotNone(accepted["run_id"])
        self.assertFalse(self.planners[0].release.is_set(), "the planner has not finished")
        run = self.get(f"/runs/{accepted['run_id']}")
        self.assertEqual(run.status_code, 200)
        self.assertEqual(run.json()["status"], "running")  # readable while planning, from the first save
        job = self.job(accepted["job_id"])
        self.assertEqual((job["state"], job["run_id"]), (RUNNING, accepted["run_id"]))
        self.assertEqual(job["progress"]["stage"], "planning")
        self.assertEqual([s["status"] for s in job["progress"]["steps"]], ["done", "current", "pending", "pending"])
        self.release_all()
        self.finish(accepted["job_id"])

    def test_the_run_id_job_and_final_run_all_agree(self):
        self.hold = True
        accepted = self.accept()
        self.planner_entered()
        self.release_all()
        job = self.finish(accepted["job_id"])
        self.assertEqual(job["run_id"], accepted["run_id"])
        self.assertEqual(RunStore(self.runs).list_runs(), [accepted["run_id"]])
        self.assertEqual(self.get(f"/runs/{accepted['run_id']}").json()["run_id"], accepted["run_id"])
        self.assertEqual(job["progress"]["stage"], "finished")  # the JOB is finished; the run waits at Checkpoint A
        self.assertEqual([s["status"] for s in job["progress"]["steps"]], ["done", "done", "current", "pending"])
        self.assertEqual(job["result"]["run_status"], "awaiting_approval")

    def test_the_run_id_is_null_when_the_first_save_has_not_happened_yet_and_appears_later(self):
        release_write, real = threading.Event(), fileio.write_text_atomic

        def blocked_write(path, text):
            release_write.wait(30)
            return real(path, text)

        with mock.patch("aether.context.write_text_atomic", blocked_write), \
                mock.patch.object(planning, "RUN_ID_WAIT_SECONDS", 0.2):
            accepted = self.accept()
            self.assertIsNone(accepted["run_id"])
            self.assertIsNone(accepted["run_url"])
            self.assertEqual(accepted["state"], "running")
            job = self.job(accepted["job_id"])
            self.assertEqual((job["state"], job["run_id"]), (RUNNING, None))
            release_write.set()  # the first save completes
            self.assertTrue(wait_until(lambda: self.job(accepted["job_id"])["run_id"] is not None))
            final = self.finish(accepted["job_id"])
        self.assertEqual(RunStore(self.runs).list_runs(), [final["run_id"]])

    def test_a_job_that_ends_before_any_save_does_not_make_the_request_wait(self):
        self.build_error = RuntimeError("the planner could not be built: secret detail")
        started = time.monotonic()
        accepted = self.accept()
        self.assertLess(time.monotonic() - started, planning.RUN_ID_WAIT_SECONDS, "it waited for a run that cannot exist")
        self.assertIsNone(accepted["run_id"])
        self.assertEqual(accepted["state"], "failed")


class ValidationTests(CreateRunTestCase):
    def invalid(self, body=None, **kwargs):
        response = self.post(body, **kwargs)
        error = self.assert_error(response, 422, "invalid_request")
        self.assertIsInstance(error["details"], list)
        self.no_side_effects()
        return error

    def test_an_empty_or_blank_requirement_is_refused_and_no_run_is_saved(self):
        for value in ("", "   ", "\n\t "):
            with self.subTest(value=value):
                error = self.invalid({"requirement": value})
                self.assertEqual(error["details"][0]["location"], "body.requirement")

    def test_a_missing_null_or_wrongly_typed_requirement_is_refused(self):
        for body in ({}, {"requirement": None}, {"requirement": 5}, {"requirement": ["a"]}, {"requirement": {"a": 1}}):
            with self.subTest(body=body):
                self.invalid(body)

    def test_the_length_limit_is_2000_characters_after_trimming(self):
        self.invalid({"requirement": "x" * 2001})
        self.assertEqual(self.post({"requirement": "Build a calculator " + "x" * 1981}).status_code, 202)
        self.assertEqual(self.post({"requirement": "  " + "Build a calculator " + "y" * 1981 + "  "}).status_code, 202)  # trimmed first

    def test_the_schema_limit_matches_the_one_the_config_endpoint_reports(self):
        limit = self.get("/config").json()["limits"]["requirement_max_chars"]
        self.assertEqual(limit, 2000)
        self.invalid({"requirement": "x" * (limit + 1)})

    def test_a_nul_character_is_refused(self):
        self.invalid({"requirement": "a calculator\u0000"})

    def test_unknown_fields_and_unknown_planners_are_refused(self):
        self.invalid({"requirement": CALCULATOR, "extra": 1})
        self.invalid({"requirement": CALCULATOR, "planner": "gpt"})
        self.invalid({"requirement": CALCULATOR, "planner": 1})

    def test_a_body_that_is_not_a_json_object_is_refused(self):
        for content in (b"", b"{not json", b"[]", b'"text"', b"null", b"42"):
            with self.subTest(content=content):
                self.invalid(content=content, headers={"Content-Type": "application/json"})

    def test_the_offending_input_is_never_echoed_back(self):
        response = self.post({"requirement": "z" * 2500})
        self.assertNotIn("z" * 50, response.text)
        response = self.post(content=b"{broken-secret-token", headers={"Content-Type": "application/json"})
        self.assertNotIn("broken-secret-token", response.text)

    def test_a_bad_idempotency_key_is_refused(self):
        for key in ("has space", "x" * 65, "semi;colon", "slash/key", "dot.key"):
            with self.subTest(key=key):
                self.invalid({"requirement": CALCULATOR}, headers={"Idempotency-Key": key})

    def test_the_runs_folder_must_be_usable_before_any_job_exists(self):
        with mock.patch.dict(os.environ, {"AETHER_RUNS_DIR": str(SOURCE_ROOT / "__invalid_runs_folder_for_post__")}):
            self.assert_error(self.post({"requirement": CALCULATOR}), 503, "runs_folder_invalid")
        self.assertEqual(self.registry.stats()["jobs"], 0)
        self.assertFalse((SOURCE_ROOT / "__invalid_runs_folder_for_post__").exists())


class SecurityTests(CreateRunTestCase):
    def test_a_missing_origin_is_refused_before_anything_else(self):
        response = self.client.post(f"{API}/runs", json={"requirement": CALCULATOR})  # no Origin header at all
        self.assert_error(response, 403, "origin_required")
        response = self.client.post(f"{API}/runs", content=b"junk")  # no Origin and no content type
        self.assert_error(response, 403, "origin_required")
        self.no_side_effects()

    def test_a_foreign_origin_or_host_is_refused_even_with_a_valid_body(self):
        for origin in ("http://evil.example", "https://localhost:8765", "null", "http://localhost:5173"):
            with self.subTest(origin=origin):
                self.assert_error(self.post({"requirement": CALCULATOR}, headers={"Origin": origin}), 403,
                                  "origin_not_allowed")
        self.assert_error(self.post({"requirement": CALCULATOR}, headers={"Host": "evil.example"}), 403,
                          "host_not_allowed")
        self.no_side_effects()

    def test_both_allowed_origins_are_accepted(self):
        for origin in ("http://localhost:8765", "http://127.0.0.1:8765"):
            with self.subTest(origin=origin):
                self.assertEqual(self.post({"requirement": CALCULATOR}, headers={"Origin": origin}).status_code, 202)

    def test_the_content_type_must_be_application_json(self):
        body = b'{"requirement": "a calculator"}'
        for content_type in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data",
                             "application/jsonx", "application/xml"):
            with self.subTest(content_type=content_type):
                headers = {} if content_type is None else {"Content-Type": content_type}
                response = self.client.post(f"{API}/runs", content=body, headers={"Origin": ORIGIN, **headers})
                self.assert_error(response, 415, "unsupported_media_type")
        self.no_side_effects()

    def test_application_json_with_parameters_or_any_case_is_accepted(self):
        body = b'{"requirement": "a calculator"}'
        for content_type in ("application/json; charset=utf-8", "APPLICATION/JSON", "application/json;charset=UTF-8"):
            with self.subTest(content_type=content_type):
                response = self.client.post(f"{API}/runs", content=body,
                                            headers={"Origin": ORIGIN, "Content-Type": content_type})
                self.assertEqual(response.status_code, 202, response.text)
                # the registry admits only max_jobs at once: let this job finish before the next variant is posted
                self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0, timeout=10.0),
                                "the accepted job did not finish in time")

    def test_a_body_over_16_kib_is_refused_before_it_is_parsed(self):
        padding = "x" * (MAX_BODY_BYTES)
        response = self.post(content=('{"requirement": "a", "pad": "' + padding + '"}').encode(),
                             headers={"Content-Type": "application/json"})
        self.assert_error(response, 413, "request_too_large")
        self.no_side_effects()

    def test_a_streamed_body_without_a_length_is_also_limited(self):
        def chunks():
            for _ in range(3):
                yield b" " * (MAX_BODY_BYTES // 2)

        response = self.client.post(f"{API}/runs", content=chunks(),
                                    headers={"Origin": ORIGIN, "Content-Type": "application/json"})
        self.assert_error(response, 413, "request_too_large")
        self.no_side_effects()

    def test_a_body_exactly_at_the_limit_is_read_and_then_judged_by_its_content(self):
        padding = " " * (MAX_BODY_BYTES - len(b'{"requirement": "Build a calculator"}'))
        response = self.post(content=b'{"requirement": "Build a calculator"}' + padding.encode(),
                             headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 202, response.text)

    def test_the_checks_run_in_the_documented_order(self):
        big = b"x" * (MAX_BODY_BYTES + 10)
        # 415 before 413 and 422
        self.assert_error(self.post(content=big, headers={"Content-Type": "text/plain"}), 415, "unsupported_media_type")
        # 413 before 422 (an oversized body that is also not JSON)
        self.assert_error(self.post(content=big, headers={"Content-Type": "application/json"}), 413, "request_too_large")
        # 422 for a small, wrong body
        self.assert_error(self.post(content=b"{", headers={"Content-Type": "application/json"}), 422, "invalid_request")
        # 403 before all of them
        self.assert_error(self.client.post(f"{API}/runs", content=big), 403, "origin_required")

    def test_other_methods_on_runs_are_405_and_name_the_allowed_ones(self):
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                response = self.client.request(method, f"{API}/runs", headers={"Origin": ORIGIN})
                self.assert_error(response, 405, "method_not_allowed")
                self.assertEqual(response.headers["allow"], "GET, POST")
        self.assert_error(self.client.get(f"{API}/runs"), 405, "method_not_allowed")  # no list endpoint
        for path in ("/runs/abc", "/runs/", "/runs/abc/checkpoint", "/history", "/jobs/" + "0" * 32):
            with self.subTest(path=path):
                response = self.client.post(API + path, headers={"Origin": ORIGIN}, json={})
                self.assertEqual(response.status_code, 405, path)

    def test_no_cors_headers_and_no_internal_text_in_any_response(self):
        responses = [self.post({"requirement": CALCULATOR}), self.post({"requirement": ""}),
                     self.post(content=b"x", headers={"Content-Type": "text/plain"}),
                     self.post({"requirement": CALCULATOR}, headers={"Origin": "http://evil.example"})]
        for response in responses:
            self.assertFalse([h for h in response.headers if h.lower().startswith("access-control-")])
            self.assert_no_private_text(response)

    def test_the_development_origin_is_accepted_only_in_development_mode(self):
        self.assert_error(self.post({"requirement": CALCULATOR}, headers={"Origin": "http://localhost:5173"}), 403,
                          "origin_not_allowed")
        self.rebuild(SecuritySettings(dev=True))
        response = self.post({"requirement": CALCULATOR}, headers={"Origin": "http://localhost:5173",
                                                                    "Host": "localhost:5173"})
        self.assertEqual(response.status_code, 202, response.text)


class ReadOnlyModeTests(CreateRunTestCase):
    def setUp(self):
        super().setUp()
        self.rebuild(SecuritySettings(read_only=True))

    def test_every_write_attempt_is_405_writes_disabled_and_changes_nothing(self):
        before = snapshot_tree(self.base)
        attempts = [
            dict(json={"requirement": CALCULATOR}),                                   # a valid request
            dict(json={"requirement": ""}),                                           # an invalid one: still 405
            dict(content=b"{not json", headers={"Content-Type": "application/json"}),
            dict(content=b"junk", headers={"Content-Type": "text/plain"}),            # wrong type: still 405, not 415
            dict(content=b"x" * (MAX_BODY_BYTES + 1), headers={"Content-Type": "application/json"}),  # not 413
            dict(),                                                                   # no body at all
        ]
        for attempt in attempts:
            with self.subTest(attempt=list(attempt)):
                headers = {"Origin": ORIGIN, **attempt.pop("headers", {})}
                response = self.client.post(f"{API}/runs", headers=headers, **attempt)
                self.assert_error(response, 405, "writes_disabled")
                self.assertEqual(response.headers["allow"], "GET")
        self.assertEqual(snapshot_tree(self.base), before)
        self.assertEqual(self.registry.stats()["jobs"], 0)
        self.assertEqual(self.planners, [], "a planner was built")

    def test_the_host_and_origin_guard_still_answers_first(self):
        self.assert_error(self.client.post(f"{API}/runs", json={"requirement": CALCULATOR}), 403, "origin_required")
        self.assert_error(self.post({"requirement": CALCULATOR}, headers={"Origin": "http://evil.example"}), 403,
                          "origin_not_allowed")
        self.assert_error(self.post({"requirement": CALCULATOR}, headers={"Host": "evil.example"}), 403,
                          "host_not_allowed")

    def test_reads_work_and_health_says_writes_are_off(self):
        health = self.get("/health").json()
        self.assertEqual((health["read_only"], health["writes_enabled"]), (True, False))
        self.assertFalse(self.get("/config").json()["writes_enabled"])
        for path in ("/history", "/planners/ollama/status"):
            self.assertEqual(self.get(path).status_code, 200, path)
        self.assert_error(self.get(f"/jobs/{'0' * 32}"), 404, "job_not_found")

    def test_other_write_methods_are_method_not_allowed_in_read_only_mode(self):
        for method in ("PUT", "DELETE"):
            response = self.client.request(method, f"{API}/runs", headers={"Origin": ORIGIN})
            self.assert_error(response, 405, "method_not_allowed")
            self.assertEqual(response.headers["allow"], "GET")

    def test_the_command_line_flag_and_environment_variable_turn_it_on(self):
        from aether_api.__main__ import main

        for env, expected in (({}, False), ({"AETHER_API_READ_ONLY": "1"}, True), ({"AETHER_API_READ_ONLY": "no"}, False)):
            with self.subTest(env=env), mock.patch.dict(os.environ, env), \
                    mock.patch("aether_api.app.create_app", wraps=create_app) as factory, \
                    mock.patch("sys.stdout"):
                self.assertEqual(main(["--dump-openapi"]), 0)
                self.assertEqual(factory.call_args.args[0].read_only, expected)
        with mock.patch("aether_api.app.create_app", wraps=create_app) as factory, mock.patch("sys.stdout"):
            self.assertEqual(main(["--read-only", "--dump-openapi"]), 0)
            self.assertTrue(factory.call_args.args[0].read_only)


class CapacityAndIdempotencyTests(CreateRunTestCase):
    def test_the_third_simultaneous_request_is_refused_and_a_slot_frees_up_afterwards(self):
        self.hold = True
        first, second = self.accept(), self.accept()
        self.planner_entered(2)
        response = self.post({"requirement": CALCULATOR})
        error = self.assert_error(response, 429, "too_many_jobs")
        self.assertIsNone(error["details"])
        self.assertEqual(response.headers["retry-after"], "2")
        self.assertEqual(self.registry.stats()["active"], 2)
        self.release_all()
        self.finish(first["job_id"])
        self.finish(second["job_id"])
        self.assertEqual(self.registry.stats()["active"], 0, "a refused request leaked a slot")
        self.assertEqual(self.post({"requirement": CALCULATOR}).status_code, 202)  # accepted again
        self.assertEqual(self.peak, 2)

    def test_simultaneous_requests_never_exceed_the_job_limit(self):
        self.hold = True
        barrier, statuses = threading.Barrier(6), []

        def request():
            client = TestClient(self.app, base_url=BASE_URL)
            barrier.wait(10)
            statuses.append(self.post({"requirement": CALCULATOR}, client=client).status_code)

        threads = [threading.Thread(target=request) for _ in range(6)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual(sorted(statuses), [202, 202, 429, 429, 429, 429])
        self.planner_entered(2)
        self.assertEqual(self.registry.stats()["active"], 2)
        self.assertLessEqual(self.peak, 2, "more planners ran at once than the limit")
        self.registry.check_invariants()

    def test_the_ai_planner_has_its_own_single_slot(self):
        self.hold = True
        first = self.accept({"requirement": CALCULATOR, "planner": "ollama"})
        self.assert_error(self.post({"requirement": CALCULATOR, "planner": "ollama"}), 429, "planner_busy")
        self.assertEqual(self.post({"requirement": CALCULATOR, "planner": "rule"}).status_code, 202)  # not blocked
        self.assertEqual(self.registry.stats()["active_ollama"], 1)
        self.release_all()
        self.finish(first["job_id"])
        self.assertTrue(wait_until(lambda: self.registry.stats()["active_ollama"] == 0))

    def test_refused_requests_of_every_kind_leave_the_counters_at_zero(self):
        self.post({"requirement": ""})
        self.post({"requirement": CALCULATOR}, headers={"Origin": "http://evil.example"})
        self.post(content=b"x", headers={"Content-Type": "text/plain"})
        self.no_side_effects()

    def test_the_same_idempotency_key_and_body_return_the_same_job(self):
        self.hold = True
        headers = {"Idempotency-Key": "form-submit-1"}
        first = self.post({"requirement": CALCULATOR}, headers=headers)
        again = self.post({"requirement": CALCULATOR}, headers=headers)
        self.assertEqual((first.status_code, again.status_code), (202, 202))
        self.assertEqual(first.json()["job_id"], again.json()["job_id"])
        self.assertNotIn("idempotent-replay", first.headers)
        self.assertEqual(again.headers["idempotent-replay"], "true")
        self.planner_entered()
        self.assertEqual(len(self.planners), 1, "the duplicate started a second planning job")
        self.assertEqual(again.json()["run_id"], first.json()["run_id"])

    def test_the_same_key_with_a_different_body_is_refused(self):
        self.hold = True
        headers = {"Idempotency-Key": "k1"}
        self.accept({"requirement": CALCULATOR}, headers=headers)
        self.assert_error(self.post({"requirement": "a different requirement"}, headers=headers), 422,
                          "idempotency_key_reused")
        self.assert_error(self.post({"requirement": CALCULATOR, "planner": "ollama"}, headers=headers), 422,
                          "idempotency_key_reused")

    def test_a_different_key_or_no_key_starts_a_new_job(self):
        self.hold = True
        one = self.accept({"requirement": CALCULATOR}, headers={"Idempotency-Key": "a"})
        two = self.accept({"requirement": CALCULATOR}, headers={"Idempotency-Key": "b"})
        self.assertNotEqual(one["job_id"], two["job_id"])
        self.release_all()
        self.finish(one["job_id"])
        self.finish(two["job_id"])
        three, four = self.accept(), self.accept()  # no key: a double click really is two runs
        self.assertNotEqual(three["job_id"], four["job_id"])

    def test_simultaneous_requests_with_the_same_key_make_exactly_one_job(self):
        self.hold = True
        barrier, results = threading.Barrier(6), []

        def request():
            client = TestClient(self.app, base_url=BASE_URL)
            barrier.wait(10)
            results.append(self.post({"requirement": CALCULATOR}, headers={"Idempotency-Key": "once"}, client=client))

        threads = [threading.Thread(target=request) for _ in range(6)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertEqual([r.status_code for r in results], [202] * 6)
        self.assertEqual(len({r.json()["job_id"] for r in results}), 1)
        self.assertEqual(sum(r.headers.get("idempotent-replay") == "true" for r in results), 5)
        self.planner_entered()
        self.assertEqual(len(self.planners), 1)


class FailureAndShutdownTests(CreateRunTestCase):
    def test_a_crashing_planner_is_run_state_and_the_job_still_succeeds(self):
        self.planner_error = ValueError("the planner exploded: secret detail")
        accepted = self.accept()
        job = self.finish(accepted["job_id"])
        self.assertEqual((job["result"]["run_status"], job["result"]["ok"]), ("failed", False))
        self.assertIsNone(job["error"])
        self.assertEqual(self.get(f"/runs/{accepted['run_id']}").json()["status"], "failed")
        self.assertEqual(self.get("/history").json()["entries"], [])  # nothing to remember: there is no plan

    def test_an_unexpected_failure_in_the_job_is_a_fixed_message_with_no_exception_text(self):
        self.build_error = RuntimeError("could not build: secret detail C:\\private\\path")
        accepted = self.accept()
        job = self.finish(accepted["job_id"], FAILED)
        self.assertEqual((job["error"]["code"], job["result"]), ("internal_error", None))
        for text in (str(accepted), str(job)):
            self.assertNotIn("secret detail", text)
            self.assertNotIn("private", text)
        self.assertEqual(self.registry.stats()["active"], 0, "a failed job leaked its slot")

    def test_a_failed_first_save_leaves_the_job_failed_with_no_run_id_and_no_run(self):
        with mock.patch("aether.context.write_text_atomic", side_effect=OSError("disk full: secret detail")):
            accepted = self.accept()
            job = self.finish(accepted["job_id"], FAILED)
        self.assertIsNone(accepted["run_id"])
        self.assertIsNone(job["run_id"])
        self.assertEqual(job["error"]["code"], "internal_error")
        self.assertNotIn("secret detail", str(job) + str(accepted))
        self.assertEqual(RunStore(self.runs).list_runs(), [])

    def test_a_history_problem_is_a_warning_and_does_not_fail_the_job(self):
        error = history.HistoryWriteError("the history file could not be written")
        with mock.patch("aether_api.planning.history.save_run", side_effect=error):
            accepted = self.accept()
            job = self.finish(accepted["job_id"])
        self.assertEqual(job["result"]["warnings"], ["history_not_saved"])
        self.assertEqual(self.get(f"/runs/{accepted['run_id']}").json()["status"], "awaiting_approval")

    def test_after_shutdown_new_requests_get_503_and_running_jobs_are_interrupted(self):
        self.hold = True
        accepted = self.accept()
        self.planner_entered()
        self.registry.shutdown(0.05)
        job = self.job(accepted["job_id"])
        self.assertEqual((job["state"], job["error"]["code"], job["result"]), (INTERRUPTED, "server_shutdown", None))
        response = self.post({"requirement": CALCULATOR})
        self.assert_error(response, 503, "shutting_down")
        self.assertEqual(response.headers["retry-after"], "5")
        self.assertEqual(self.get("/health").status_code, 200)  # reads keep working
        self.release_all()  # a worker finishing late cannot change the interrupted job
        self.assertTrue(wait_until(lambda: self.registry.stats()["active"] == 0))
        self.assertEqual(self.job(accepted["job_id"])["state"], INTERRUPTED)

    def test_the_application_shutdown_interrupts_a_running_planning_job(self):
        self.hold = True
        with TestClient(self.app, base_url=BASE_URL) as client:  # entering runs the lifespan; leaving shuts down
            accepted = self.post({"requirement": CALCULATOR}, client=client).json()
            self.planner_entered()
            self.assertEqual(self.registry.get(accepted["job_id"]).state, RUNNING)
        self.assertEqual(self.registry.get(accepted["job_id"]).state, INTERRUPTED)
        self.assertTrue(self.registry.shutting_down)

    def test_a_run_interrupted_by_shutdown_stays_a_readable_running_run(self):
        self.hold = True
        accepted = self.accept()
        self.planner_entered()
        self.registry.shutdown(0.05)
        self.assertEqual(self.get(f"/runs/{accepted['run_id']}").json()["status"], "running")  # durable truth


if __name__ == "__main__":
    unittest.main()
