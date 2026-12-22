"""Tests for the Tester Agent: discovery, planning, result parsing, and refusing to run anything it should not.

A fake SandboxRunner supplies canned results, so no test here runs project code. The unittest output samples below are
real output captured from `python -m unittest discover -s tests -v` so the parser is checked against the genuine format.
"""

import json
import unittest

from aether.architect import NOTES_KEY as ARCHITECTURE_KEY
from aether.context import DONE, FAILED
from aether.reviewer import NOTES_KEY as REVIEW_KEY
from aether.sandbox import ALLOWED_COMMANDS, SandboxError, SandboxResult, SandboxRunner, SandboxUnavailable
from aether.tester import NOTES_KEY, STATUSES, TesterAgent, discover_tests, load_test_report, parse_unittest
from tests.verification_support import CLEAN, ProjectCase

REAL_OUTPUT = """test_bad (test_s.A.test_bad) ... FAIL
test_doc (test_s.A.test_doc)
Has a docstring. ... ok
test_err (test_s.A.test_err) ... ERROR
test_ok (test_s.A.test_ok) ... ok
test_skip (test_s.A.test_skip) ... skipped 'not now'

======================================================================
ERROR: test_err (test_s.A.test_err)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/tests/test_s.py", line 5, in test_err
    def test_err(self): raise ValueError("boom")
ValueError: boom

======================================================================
FAIL: test_bad (test_s.A.test_bad)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/work/tests/test_s.py", line 4, in test_bad
    def test_bad(self): self.assertEqual(1,2)
AssertionError: 1 != 2

----------------------------------------------------------------------
Ran 5 tests in 0.001s

FAILED (failures=1, errors=1, skipped=1)
"""
PASSING = "test_add (test_app.AddTests.test_add) ... ok\n\n----------------------------------------------------------------------\nRan 1 test in 0.000s\n\nOK\n"


class FakeRunner(SandboxRunner):
    name = "fake"

    def __init__(self, result=None, usable=True, raises=None):
        self.result, self.usable, self.raises, self.calls = result, usable, raises, []

    def available(self):
        return self.usable, ("" if self.usable else "the fake sandbox is off")

    def run(self, files, command, limits):
        self.calls.append((dict(files), tuple(command), limits))
        if self.raises:
            raise self.raises
        return self.result


def result(stderr="", code=0, status="completed", stdout=""):
    return SandboxResult(status, code, stdout, stderr, 0.25, "fake", "img", {"wall_seconds": 60, "memory_mb": 512})


class ParsingTests(unittest.TestCase):
    def test_real_unittest_output_is_parsed_per_test(self):
        parsed = {t.id: t for t in parse_unittest(REAL_OUTPUT)}
        self.assertEqual({k: v.outcome for k, v in parsed.items()},
                         {"test_s.A.test_bad": "failed", "test_s.A.test_doc": "passed", "test_s.A.test_err": "error",
                          "test_s.A.test_ok": "passed", "test_s.A.test_skip": "skipped"})
        self.assertIn("AssertionError: 1 != 2", parsed["test_s.A.test_bad"].message)
        self.assertIn("ValueError: boom", parsed["test_s.A.test_err"].message)
        self.assertEqual(parsed["test_s.A.test_skip"].message, "skipped 'not now'")

    def test_windows_line_endings_keep_every_failure_message(self):
        # the restricted-process runner decodes the child's raw bytes, so on Windows its output has "\r\n"; before the fix every failure message was ""
        crlf = REAL_OUTPUT.replace("\n", "\r\n")
        self.assertIn("\r\n", crlf)
        lf = {t.id: t for t in parse_unittest(REAL_OUTPUT)}
        parsed = {t.id: t for t in parse_unittest(crlf)}
        self.assertEqual({k: v.outcome for k, v in parsed.items()}, {k: v.outcome for k, v in lf.items()})
        self.assertIn("AssertionError: 1 != 2", parsed["test_s.A.test_bad"].message)
        self.assertIn("ValueError: boom", parsed["test_s.A.test_err"].message)
        self.assertEqual(parsed["test_s.A.test_bad"].message, lf["test_s.A.test_bad"].message)
        self.assertNotIn("\r", parsed["test_s.A.test_err"].message)

    def test_the_real_restricted_runner_output_yields_the_failure_message(self):
        # end to end through the real runner the engineering route uses (not a fake): whatever line endings this platform produces, the message survives
        from unittest import mock
        import os
        from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS, SandboxLimits, engineering_test_runner
        files = {"tests/__init__.py": b"", "tests/test_value.py": b"import unittest\n\n\nclass ValueTests(unittest.TestCase):\n"
                 b"    def test_value(self):\n        self.assertEqual(16.9915, 16.99)\n\n    def test_fine(self):\n        self.assertTrue(True)\n"}
        with mock.patch.dict(os.environ, {ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS}):
            runner = engineering_test_runner()
            usable, why = runner.available()
            self.assertTrue(usable, why)
            outcome = runner.run(files, ALLOWED_COMMANDS[0], SandboxLimits())
        parsed = {t.id: t for t in parse_unittest(outcome.stderr)}
        self.assertEqual(parsed["test_value.ValueTests.test_value"].outcome, "failed")
        self.assertIn("AssertionError: 16.9915 != 16.99", parsed["test_value.ValueTests.test_value"].message)
        self.assertEqual(parsed["test_value.ValueTests.test_fine"].outcome, "passed")

    def test_garbage_and_empty_output_give_no_results(self):
        for text in ("", "Traceback (most recent call last):\nImportError: x\n", "\x00\xff"):
            self.assertEqual(parse_unittest(text), [])


class DiscoveryTests(unittest.TestCase):
    def test_finds_unittest_cases_and_frameworks_without_importing(self):
        ids, frameworks, problems = discover_tests(CLEAN)
        self.assertEqual((ids, frameworks, problems), (["test_app.AddTests.test_add"], {"unittest"}, []))

    def test_pytest_functions_and_a_broken_test_file(self):
        ids, frameworks, problems = discover_tests({"test_x.py": "import pytest\n\ndef test_a():\n    pass\n", "tests/test_y.py": "def f(:\n"})
        self.assertEqual(ids, ["test_x.test_a"])
        self.assertIn("pytest", frameworks)
        self.assertEqual(len(problems), 1)
        self.assertIn("tests/test_y.py", problems[0])

    def test_the_project_code_is_never_imported_during_discovery(self):
        marker = "import os\nos.environ['AETHER_DISCOVERY_RAN'] = '1'\n"
        discover_tests({"tests/test_a.py": marker + "import unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n"})
        import os
        self.assertNotIn("AETHER_DISCOVERY_RAN", os.environ)


class PlanningTests(ProjectCase):
    def run_tester(self, files=None, runner=None, notes=None, **kwargs):
        context = self.make_run(CLEAN if files is None else files, **kwargs)
        context.notes.update(notes or {})
        runner = runner or FakeRunner(result(PASSING))
        agent_result = TesterAgent(self.store, runner=runner).run(context)
        return context, agent_result, runner

    def report(self, agent_result):
        return load_test_report(agent_result.notes[NOTES_KEY])

    def test_passing_tests_in_the_sandbox(self):
        _, outcome, runner = self.run_tester()
        report = self.report(outcome)
        self.assertEqual(outcome.status, DONE)
        self.assertEqual((report.status, report.counts()["passed"], report.executed), ("passed", 1, True))
        files, command, limits = runner.calls[0]
        self.assertEqual(command, ALLOWED_COMMANDS[0])
        self.assertEqual(set(files), set(CLEAN))   # exactly the project's files, as bytes
        self.assertEqual(report.sandbox["image"], "img")
        self.assertTrue(report.not_verified)

    def test_failing_tests_are_a_result_not_an_agent_failure(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(result(REAL_OUTPUT, code=1)))
        report = self.report(outcome)
        self.assertEqual(outcome.status, DONE)
        self.assertEqual(report.status, "failed")
        counts = report.counts()
        self.assertEqual((counts["passed"], counts["failed"], counts["error"], counts["skipped"]), (2, 1, 1, 1))
        self.assertIn("2 test(s) failed", report.reason)

    def test_tests_that_were_found_but_not_reported_are_unexecuted(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(result(REAL_OUTPUT, code=1)))
        self.assertEqual(self.report(outcome).counts()["unexecuted"], 1)   # test_app.AddTests.test_add is not in the output

    def test_timeout_killed_and_engine_error_statuses(self):
        for sandbox_status, expected in (("timeout", "timeout"), ("killed", "killed"), ("error", "error")):
            with self.subTest(status=sandbox_status):
                _, outcome, _ = self.run_tester(runner=FakeRunner(result("", code=None if sandbox_status != "error" else 125, status=sandbox_status)))
                self.assertEqual(self.report(outcome).status, expected)

    def test_a_command_that_reports_nothing_is_an_error_not_a_pass(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(result("ImportError: no module named app\n", code=1)))
        self.assertEqual(self.report(outcome).status, "error")
        _, outcome, _ = self.run_tester(runner=FakeRunner(result("", code=0)))
        self.assertEqual(self.report(outcome).status, "error")   # exit 0 with no tests listed is not "passed"

    def test_unavailable_sandbox_runs_nothing_and_lists_tests_as_unexecuted(self):
        runner = FakeRunner(usable=False)
        _, outcome, _ = self.run_tester(runner=runner)
        report = self.report(outcome)
        self.assertEqual((outcome.status, report.status, report.executed), (DONE, "unavailable", False))
        self.assertEqual([t.outcome for t in report.tests], ["unexecuted"])
        self.assertIn("the fake sandbox is off", report.reason)
        self.assertEqual(runner.calls, [])

    def test_the_default_runner_is_unavailable_so_nothing_runs(self):
        context = self.make_run(CLEAN)
        outcome = TesterAgent(self.store).run(context)
        self.assertEqual(load_test_report(outcome.notes[NOTES_KEY]).status, "unavailable")

    def test_a_runner_that_raises_unavailable_or_refuses(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(raises=SandboxUnavailable("gone")))
        self.assertEqual(self.report(outcome).status, "unavailable")
        _, outcome, _ = self.run_tester(runner=FakeRunner(raises=SandboxError("too big")))
        self.assertEqual(self.report(outcome).status, "error")

    def test_no_tests_means_nothing_to_run(self):
        runner = FakeRunner(result(PASSING))
        _, outcome, _ = self.run_tester({"app.py": CLEAN["app.py"]}, runner=runner)
        self.assertEqual(self.report(outcome).status, "no_tests")
        self.assertEqual(runner.calls, [])

    def test_pytest_and_listed_dependencies_are_blocked_not_installed(self):
        runner = FakeRunner(result(PASSING))
        files = {"app.py": CLEAN["app.py"], "test_app.py": "import pytest\n\ndef test_a():\n    assert True\n"}
        _, outcome, _ = self.run_tester(files, runner=runner)
        self.assertEqual(self.report(outcome).status, "blocked")
        self.assertIn("approval", self.report(outcome).reason)
        spec = {"app_type": "cli_app", "summary": "x", "language": "python", "stack": [], "modules": [], "entities": [], "endpoints": [],
                "files": [{"path": "app.py", "purpose": "m"}, {"path": "README.md", "purpose": "d"}], "dependencies": ["flask"], "decisions": [], "source": "rule-based"}
        _, outcome, _ = self.run_tester(notes={ARCHITECTURE_KEY: json.dumps(spec)}, runner=runner)
        self.assertEqual(self.report(outcome).status, "blocked")
        self.assertIn("flask", self.report(outcome).reason)
        self.assertEqual(runner.calls, [])

    def test_review_blockers_stop_execution(self):
        blocked = json.dumps({"schema": 1, "verdict": "changes_requested", "files_reviewed": 1, "not_checked": [], "source": "x",
                              "findings": [{"path": "a.py", "line": 1, "severity": "blocker", "rule": "syntax-error", "message": "m", "recommendation": "r"}]})
        runner = FakeRunner(result(PASSING))
        _, outcome, _ = self.run_tester(notes={REVIEW_KEY: blocked}, runner=runner)
        self.assertEqual(self.report(outcome).status, "blocked")
        self.assertIn("review", self.report(outcome).reason)
        self.assertEqual(runner.calls, [])

    def test_major_findings_alone_do_not_block(self):
        major = json.dumps({"schema": 1, "verdict": "changes_requested", "files_reviewed": 1, "not_checked": [], "source": "x",
                            "findings": [{"path": "a.py", "line": 1, "severity": "major", "rule": "r", "message": "m", "recommendation": "r"}]})
        _, outcome, runner = self.run_tester(notes={REVIEW_KEY: major})
        self.assertEqual(len(runner.calls), 1)

    def test_a_test_file_with_a_syntax_error_is_blocked(self):
        runner = FakeRunner(result(PASSING))
        _, outcome, _ = self.run_tester({"app.py": CLEAN["app.py"], "tests/test_app.py": "def f(:\n"}, runner=runner)
        self.assertEqual(self.report(outcome).status, "blocked")
        self.assertEqual(runner.calls, [])

    def test_root_level_tests_use_the_matching_command(self):
        files = {"app.py": CLEAN["app.py"], "test_app.py": CLEAN["tests/test_app.py"]}
        _, _, runner = self.run_tester(files)
        self.assertEqual(runner.calls[0][1], ALLOWED_COMMANDS[1])

    def test_the_command_is_always_on_the_allow_list(self):
        for files in (CLEAN, {"app.py": CLEAN["app.py"], "test_app.py": CLEAN["tests/test_app.py"]}):
            _, _, runner = self.run_tester(files)
            self.assertIn(runner.calls[0][1], ALLOWED_COMMANDS)

    def test_empty_project_and_missing_workspace_fail(self):
        self.assertEqual(TesterAgent(self.store, runner=FakeRunner()).run(self.make_run({})).status, FAILED)
        context = self.make_run(CLEAN)
        import shutil
        shutil.rmtree(self.store.workspace_dir(context.run_id))
        self.assertEqual(TesterAgent(self.store, runner=FakeRunner()).run(context).status, FAILED)

    def test_an_unsafe_recorded_path_fails_the_agent_and_runs_nothing(self):
        from aether.context import FileRecord
        context = self.make_run(CLEAN)
        context.files.append(FileRecord("../../outside.py", "Developer", "0" * 64, 1))
        runner = FakeRunner(result(PASSING))
        self.assertEqual(TesterAgent(self.store, runner=runner).run(context).status, FAILED)
        self.assertEqual(runner.calls, [])

    def test_it_never_changes_a_project_file(self):
        context = self.make_run(CLEAN)
        before = self.snapshot(context)
        TesterAgent(self.store, runner=FakeRunner(result(PASSING))).run(context)
        self.assertEqual(self.snapshot(context), before)

    def test_output_tails_are_bounded(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(result(PASSING + "x" * 100_000, stdout="y" * 100_000)))
        report = self.report(outcome)
        self.assertLessEqual(len(report.stdout_tail), 4000)
        self.assertLessEqual(len(report.stderr_tail), 4000)

    def test_malformed_stored_reports_are_ignored(self):
        for raw in (None, "", "no", "[]", '{"schema": 2}', '{"schema": 1, "status": "great"}'):
            self.assertIsNone(load_test_report(raw))
        self.assertIn("unavailable", STATUSES)

    def test_the_report_round_trips(self):
        _, outcome, _ = self.run_tester(runner=FakeRunner(result(REAL_OUTPUT, code=1)))
        original = self.report(outcome)
        again = load_test_report(original.to_json())
        self.assertEqual((again.status, again.counts(), again.sandbox), (original.status, original.counts(), original.sandbox))


if __name__ == "__main__":
    unittest.main()
