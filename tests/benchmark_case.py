"""Support for the engineering benchmark (benchmarks/engineering): imports one task's starting project, runs a request through the real pipeline with a scripted or
a real model, and reports what happened in the benchmark's own vocabulary. Test-side code: it uses the API test client, nothing here is part of AETHER itself."""

import os
import sys
import time
from pathlib import Path
from unittest import mock

try:
    from api_support import API
    from test_api_import import HEADERS, ImportApiTestCase
    from test_engineering_model import ScriptedModel, tree_hash
except ImportError:   # run from the repository root
    from tests.api_support import API
    from tests.test_api_import import HEADERS, ImportApiTestCase
    from tests.test_engineering_model import ScriptedModel, tree_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmarks.engineering import harness   # noqa: E402
from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS   # noqa: E402


class BenchmarkCase(ImportApiTestCase):
    """One task's starting project, imported, with the code model switched on and the restricted test runner switched on."""

    TASK_ID = ""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"AETHER_GENERATION": "ollama", ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS})
        patch.start()
        self.addCleanup(patch.stop)
        self.task = harness.load(self.TASK_ID)
        self.project = Path(self.source_temp.name) / "bench-project"
        self.project.mkdir()
        for path, text in harness.project_files(self.TASK_ID).items():
            target = self.project / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        token = self.preview(path=self.project).json()["preview_token"]
        imported = self.accept(token, path=self.project).json()
        self.project_id = imported["project_id"]
        self.original_hash = tree_hash(self.project)

    def wait_jobs(self, limit_seconds: float = 1800):
        end = time.time() + limit_seconds
        while time.time() < end:
            if not self.app.state.jobs._active:
                return
            time.sleep(0.02)
        self.fail("a job is still running")

    def install(self, *answers) -> ScriptedModel:
        self.model = ScriptedModel(answers)
        self.app.state.code_provider = self.model
        return self.model

    def ask(self, request):
        response = self.client.post(f"{API}/runs", json={"requirement": request, "planner": "rule", "project_id": self.project_id}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        self.wait_jobs()
        return self.get(f"/runs/{response.json()['run_id']}").json()

    def approve(self, run_id):
        response = self.client.post(f"{API}/runs/{run_id}/approve", json={"note": "benchmark"}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        self.wait_jobs()
        return self.get(f"/runs/{run_id}").json()

    def _test_failures(self, run_id: str) -> dict:
        """The failing tests of the final run, with their messages, and the ones that already failed before the change (read from the engineering record)."""
        from aether.engineering import load_record
        record = load_record(self.runs, self.project_id, run_id) or {}
        tests = record.get("tests") or {}
        after, baseline = tests.get("after") or {}, tests.get("baseline") or {}
        bad = ("failed", "error")
        return {"after_status": after.get("status"), "baseline_status": baseline.get("status"),
                "failing_after": [{"test": t.get("id"), "message": str(t.get("message", ""))[-600:]} for t in after.get("tests", []) if t.get("outcome") in bad][:10],
                "failing_before": [t.get("id") for t in baseline.get("tests", []) if t.get("outcome") in bad][:10],
                "comparison": {k: (tests.get("comparison") or {}).get(k) for k in ("regressions", "fixed", "preexisting")}}

    def observe(self, run) -> dict:
        """What happened, from the run and its engineering record, plus the hidden acceptance tests run on the working copy (the same copy a promotion would use)."""
        run_id = run["run_id"]
        capability = (run.get("analysis") or {}).get("capability") or {}
        view = self.get(f"/runs/{run_id}/engineering")
        observed = {"run_status": run["status"], "route": capability.get("route"), "executable": capability.get("executable"),
                    "original_unchanged": tree_hash(self.project) == self.original_hash, "workspace_created": (self.runs / "projects" / self.project_id / "workspace").exists()}
        if view.status_code != 200:
            return {**observed, "engineering": False, "changed_paths": [], "classification": "no_engineering_record"}
        e = view.json()
        copy = self.runs / "projects" / self.project_id / "engineering" / run_id / "copy"
        acceptance = None
        if e["changes"] and copy.is_dir():
            files = {p.relative_to(copy).as_posix(): p.read_bytes() for p in sorted(copy.rglob("*")) if p.is_file()}
            acceptance = harness.run_acceptance(self.TASK_ID, files)
        rules = sorted({f["rule"] for f in e["review"]["findings"] if f["severity"] in ("blocker", "major")})
        # what the Reviewer raised while the change existed (kept even when the Developer later reverted the change)
        raised = sorted({m["payload"]["rule"] for m in run.get("messages", []) if m["sender"] == "Reviewer" and m["kind"] == "issue"
                         and (m.get("payload") or {}).get("severity") in ("blocker", "major") and (m.get("payload") or {}).get("rule")})
        observed.update({
            "engineering": True, "phase": e["phase"], "implementation": e["implementation"], "changed_paths": sorted(c["path"] for c in e["changes"] if not c["reverted"]),
            "review_state": e["review"]["state"], "blocking_rules": rules, "reviewer_raised": raised, "tests_state": e["tests"]["state"], "regressions": e["tests"]["regressions"],
            "promotion_allowed": e["promotion"]["allowed"], "needs_acknowledgement": e["promotion"]["needs_acknowledgement"], "promotion_state": e["promotion"]["state"],
            "attempt_outcomes": [(a["stage"], a["outcome"]) for a in e["attempts"]], "corrections": e["corrections"], "diff": e["diff"],
            "acceptance": None if acceptance is None else acceptance["passed"], "acceptance_output": "" if acceptance is None else acceptance["output"][-600:]})
        # evidence for diagnosis (additive): why each model answer was accepted or refused, and what the project's tests said
        observed["attempt_details"] = [{"stage": a["stage"], "round": a["round"], "outcome": a["outcome"], "problems": a["problems"], "excerpt": a.get("excerpt", "")} for a in e["attempts"]]
        observed["test_failures"] = self._test_failures(run_id)
        observed["classification"] = harness.classify(observed)
        return observed
