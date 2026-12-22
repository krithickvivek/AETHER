"""Measure a REAL local model on the engineering benchmark. Opt-in; nothing here runs in the test suite.

    set AETHER_BENCH_REAL=1
    set AETHER_CODE_MODEL=qwen2.5-coder:3b          (or whatever model is installed; this script never downloads or installs a model)
    python -m benchmarks.engineering.run_real [--tasks T01_bug_fix,T02_multi_file_feature] [--out results.json]

What it does, per task: imports the task's starting project into a throw-away AETHER data folder, asks the task's `request` (and nothing else) through AETHER's normal
pipeline with the real model, approves the plan, and scores the outcome with the hidden acceptance tests and the task's failure conditions. It never promotes anything
and never touches the held-out evaluation. AETHER's memory guard applies unchanged (a model that does not fit in the free memory is refused, not forced).

Honesty rules for reading the results: one run per task is one sample, not a rate. Small tasks on a small model say little about general engineering ability.
Failed runs are reported as failed. Do not tune AETHER's prompts against these tasks and then report the same tasks as evidence: that is what the held-out set is for.
Tasks with seeded defective answers (T06, T07, T08) and the understanding task (T03) are validated by tests/test_benchmark_suite.py; here they are run with the real model
only through their request, and scored by the same criteria."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--tasks", default="", help="comma-separated task ids (default: every task with a promotable outcome)")
    parser.add_argument("--out", default="", help="write the results as JSON to this file")
    parser.add_argument("--label", default="", help="what this run is for, written into the results (for example: diagnostic)")
    args = parser.parse_args(argv)
    if os.environ.get("AETHER_BENCH_REAL") != "1":
        print("Refusing to run: set AETHER_BENCH_REAL=1 to confirm a real model should be used. Nothing was started.")
        return 2

    from benchmarks.engineering import harness
    from tests.benchmark_case import BenchmarkCase
    from aether.llm import OllamaProvider

    ids = [t for t in args.tasks.split(",") if t] or [t for t in harness.task_ids() if harness.load(t)["expected"]["outcome"] == "promotable"]
    unknown = [t for t in ids if t not in harness.task_ids()]
    if unknown:
        print("Unknown task(s):", ", ".join(unknown))
        return 2
    results: list[dict] = []

    def make(task_id: str):
        class Real(BenchmarkCase):
            TASK_ID = task_id

            def test_run(self):
                urllib.request.urlopen.side_effect = lambda req, timeout=None, **kw: urllib.request.build_opener().open(req, timeout=timeout)   # the test base blocks the network; this run is meant to reach Ollama
                os.environ.update({"AETHER_GENERATION": "ollama", "AETHER_ENGINEERING_TESTS": "restricted-process"})
                provider = OllamaProvider()
                ready, why = provider.ready()
                if not ready:
                    results.append({"task": task_id, "passed": False, "classification": "model_not_ready", "reason": why})
                    return
                self.app.state.code_provider = provider
                started = time.time()
                run = self.ask(self.task["task"]["request"])
                if run["status"] != "awaiting_approval":
                    results.append({"task": task_id, "passed": False, "classification": "not_planned", "reason": str(run.get("error"))})
                    return
                observed = self.observe(self.approve(run["run_id"]))
                scored = harness.score(task_id, observed)
                results.append({**scored, "seconds": round(time.time() - started), "model": provider.name, "route": observed.get("route"),
                                "changed_paths": observed.get("changed_paths"), "review": observed.get("review_state"), "tests": observed.get("tests_state"),
                                "acceptance": observed.get("acceptance"), "attempts": observed.get("attempt_outcomes"), "blocking_rules": observed.get("blocking_rules"),
                                "reviewer_raised": observed.get("reviewer_raised"), "metrics": getattr(provider, "metrics", None),
                                "evidence": {"diff": observed.get("diff"), "corrections": observed.get("corrections"), "regressions": observed.get("regressions"),
                                             "attempt_details": observed.get("attempt_details"), "test_failures": observed.get("test_failures"),
                                             "acceptance_output": observed.get("acceptance_output")}})

        Real.__name__ = Real.__qualname__ = f"Real_{task_id}"
        return Real

    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(make(t)) for t in ids)
    unittest.TextTestRunner(verbosity=0).run(suite)
    passed = sum(1 for r in results if r.get("passed"))
    summary = {"label": args.label, "tasks": len(ids), "passed": passed, "results": results,
               "note": "One sample per task. Not a capability rate. Nothing was promoted; the held-out set was not used."}
    print(json.dumps(summary, indent=2, default=str))
    if args.out:
        Path(args.out).write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
