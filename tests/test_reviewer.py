"""Tests for the Reviewer Agent: deterministic findings, severities, read-only behaviour, persistence, malformed input."""

import hashlib
import json
import unittest

from aether.agents import AgentResult
from aether.architect import NOTES_KEY as ARCHITECTURE_KEY
from aether.context import DONE, FAILED, ProjectContext, FileRecord
from aether.reviewer import MAX_FINDINGS, NOTES_KEY, ReviewerAgent, report_from_json, review_files
from tests.verification_support import CLEAN, ProjectCase


def rules(report, severity=None):
    return {f.rule for f in report.findings if severity is None or f.severity == severity}


class ReviewRulesTests(ProjectCase):
    def review(self, files, **kwargs):
        return review_files(self.make_run(files, **kwargs), files)

    def test_a_clean_project_is_ok(self):
        report = self.review(CLEAN)
        self.assertEqual(report.verdict, "ok")
        self.assertEqual(report.counts(), {"blocker": 0, "major": 0, "minor": 0})
        self.assertTrue(report.not_checked)

    def test_syntax_error_is_a_blocker_with_its_line(self):
        report = self.review({**CLEAN, "bad.py": "def f(:\n    pass\n"})
        finding = next(f for f in report.findings if f.rule == "syntax-error")
        self.assertEqual((finding.severity, finding.path, finding.line), ("blocker", "bad.py", 1))
        self.assertEqual(report.verdict, "changes_requested")

    def test_forbidden_calls_are_found_even_through_an_alias(self):
        text = "import os as o\nfrom os import system as s\n\n\ndef run(x):\n    o.system(x)\n    s(x)\n    eval(x)\n"
        report = self.review({**CLEAN, "x.py": text})
        calls = [f for f in report.findings if f.rule == "forbidden-call"]
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(f.severity == "blocker" for f in calls))

    def test_unsafe_patterns_are_classified(self):
        text = (
            "import sqlite3\nimport yaml\nimport requests\nfrom flask import Flask\napp = Flask(__name__)\n"
            "PASSWORD = 'hunter2hunter2'\n\n\ndef go(conn, user, path):\n"
            "    conn.execute(f\"SELECT * FROM t WHERE u = '{user}'\")\n    conn.execute('SELECT ' + user)\n"
            "    yaml.load(path)\n    requests.get(path, verify=False)\n    open('C:\\\\Users\\\\me\\\\x.txt')\n"
            "    app.run(debug=True)\n")
        report = self.review({**CLEAN, "unsafe.py": text})
        self.assertLessEqual({"sql-injection-risk", "unsafe-deserialisation", "tls-verification-off", "hardcoded-secret",
                              "hardcoded-path", "debug-server"}, rules(report))
        self.assertEqual(len([f for f in report.findings if f.rule == "sql-injection-risk"]), 2)
        self.assertEqual(report.verdict, "changes_requested")

    def test_safe_database_use_is_not_flagged(self):
        text = ('QUERY = "SELECT * FROM t"\n\n\ndef get(conn, i):\n    """Get one."""\n'
                '    return conn.execute(QUERY + " WHERE id = ?", (i,)).fetchone()\n')
        self.assertNotIn("sql-injection-risk", rules(self.review({**CLEAN, "db.py": text})))

    def test_placeholders_and_environment_are_not_secrets(self):
        text = 'import os\nPASSWORD = os.environ["PW"]\nTOKEN = "changeme"\nAPI_KEY = ""\n'
        self.assertNotIn("hardcoded-secret", rules(self.review({**CLEAN, "cfg.py": text})))

    def test_unimplemented_todo_and_swallowed_errors(self):
        text = ('def todo():\n    pass\n\n\ndef later():\n    raise NotImplementedError\n\n\ndef quiet():\n    # TODO finish\n'
                '    try:\n        x = 1\n    except Exception:\n        pass\n    try:\n        x = 2\n    except:\n        raise\n')
        report = self.review({**CLEAN, "stub.py": text})
        self.assertEqual(len([f for f in report.findings if f.rule == "unimplemented"]), 2)
        self.assertLessEqual({"todo-marker", "swallowed-exception", "bare-except"}, rules(report, "minor"))

    def test_json_and_html_references(self):
        files = {**CLEAN, "data.json": "{not json", "templates/index.html": '<link href="style.css"><img src="https://x.org/a.png"><script src="/static/app.js"></script>'}
        report = self.review(files)
        self.assertIn("invalid-json", rules(report, "blocker"))
        missing = [f.message for f in report.findings if f.rule == "missing-asset"]
        self.assertEqual(len(missing), 2)   # style.css and /static/app.js, not the https image

    def test_render_template_must_find_its_template(self):
        files = {**CLEAN, "web.py": 'from flask import render_template\n\n\ndef home():\n    """Home."""\n    return render_template("home.html")\n'}
        self.assertIn("missing-template", rules(self.review(files)))
        files["templates/home.html"] = "<p>hi</p>"
        self.assertNotIn("missing-template", rules(self.review(files)))

    def test_imports_across_files(self):
        files = {**CLEAN, "main.py": '"""Main."""\nfrom app import add, nope\nimport helper\nimport numpy\n'}
        report = self.review(files)
        messages = " ".join(f.message for f in report.findings if f.rule == "import-consistency")
        self.assertIn("'nope'", messages)
        self.assertIn("'helper'", messages)
        self.assertIn("'numpy'", messages)
        self.assertEqual(next(f for f in report.findings if "numpy" in f.message).severity, "major")
        files["requirements.txt"] = "numpy==1.0\n"
        self.assertNotIn("numpy", " ".join(f.message for f in self.review(files).findings))

    def test_missing_tests_and_readme_are_minor(self):
        report = self.review({"app.py": CLEAN["app.py"]})
        self.assertEqual(rules(report), {"no-tests", "no-readme"})
        self.assertEqual(report.verdict, "ok")

    def test_plan_and_architecture_adherence(self):
        context = self.make_run(CLEAN, steps=3)
        context.files[0].covers = [1, 2]
        spec = {"app_type": "cli_app", "summary": "x", "language": "python", "stack": [], "modules": [], "entities": [], "endpoints": [],
                "files": [{"path": "app.py", "purpose": "main"}, {"path": "extra.py", "purpose": "helpers"}, {"path": "README.md", "purpose": "docs"}], "dependencies": [], "decisions": [], "source": "rule-based"}
        context.notes[ARCHITECTURE_KEY] = json.dumps(spec)
        report = review_files(context, CLEAN)
        self.assertIn("architecture-file-missing", rules(report, "major"))
        self.assertIn("plan-step-uncovered", rules(report, "minor"))

    def test_a_requested_feature_with_no_trace_is_noted(self):
        report = review_files(self.make_run(CLEAN, features=["authentication"]), CLEAN)
        self.assertIn("feature-not-evident", rules(report))
        with_auth = {**CLEAN, "auth.py": '"""Auth."""\n\n\ndef login(user, password):\n    """Log in."""\n    return True\n'}
        self.assertNotIn("feature-not-evident", rules(review_files(self.make_run(with_auth, features=["authentication"]), with_auth)))

    def test_findings_are_ordered_by_severity_and_capped(self):
        many = "\n".join(f"def f{n}():\n    pass\n" for n in range(MAX_FINDINGS + 50))
        report = self.review({**CLEAN, "many.py": many})
        self.assertLessEqual(len(report.findings), MAX_FINDINGS + 1)
        self.assertIn("too-many-findings", rules(report))
        order = ["blocker", "major", "minor"]
        severities = [order.index(f.severity) for f in report.findings]
        self.assertEqual(severities, sorted(severities))

    def test_one_odd_file_does_not_hide_the_others(self):
        report = self.review({**CLEAN, "bad.py": "def f(:\n", "worse.py": "\x00\x00"})
        self.assertIn("syntax-error", rules(report))


class ReviewerAgentTests(ProjectCase):
    def test_returns_an_agent_result_and_stores_the_report_in_notes(self):
        context = self.make_run({**CLEAN, "bad.py": "def f(:\n"})
        result = ReviewerAgent(self.store).run(context)
        self.assertIsInstance(result, AgentResult)
        self.assertEqual(result.status, DONE)
        self.assertIn("changes requested", result.detail)
        report = report_from_json(result.notes[NOTES_KEY])
        self.assertEqual(report.verdict, "changes_requested")
        self.assertEqual(report.files_reviewed, 4)
        self.assertEqual(result.updates, {})   # the Reviewer changes no run field itself: the Manager applies the notes

    def test_it_never_changes_a_file(self):
        context = self.make_run({**CLEAN, "bad.py": "def f(:\n"})
        before = self.snapshot(context)
        ReviewerAgent(self.store).run(context)
        self.assertEqual(self.snapshot(context), before)

    def test_an_empty_project_fails_with_a_clear_reason(self):
        result = ReviewerAgent(self.store).run(self.make_run({}))
        self.assertEqual(result.status, FAILED)
        self.assertIn("no generated files", result.detail)

    def test_a_missing_workspace_folder_fails(self):
        context = self.make_run(CLEAN)
        import shutil
        shutil.rmtree(self.store.workspace_dir(context.run_id))
        result = ReviewerAgent(self.store).run(context)
        self.assertEqual(result.status, FAILED)

    def test_a_recorded_file_that_is_gone_is_a_blocker(self):
        context = self.make_run(CLEAN)
        (self.store.workspace_dir(context.run_id) / "app.py").unlink()
        report = report_from_json(ReviewerAgent(self.store).run(context).notes[NOTES_KEY])
        self.assertIn("file-missing", rules(report, "blocker"))

    def test_a_file_changed_after_it_was_written_is_reported(self):
        context = self.make_run(CLEAN)
        (self.store.workspace_dir(context.run_id) / "app.py").write_text('"""Changed."""\n', encoding="utf-8")
        report = report_from_json(ReviewerAgent(self.store).run(context).notes[NOTES_KEY])
        self.assertIn("file-modified", rules(report, "major"))

    def test_an_unsafe_recorded_path_is_refused_and_never_read(self):
        context = self.make_run(CLEAN)
        outside = self.store.root / "secret.py"
        outside.write_text("API_KEY = 'should-never-be-read'\n", encoding="utf-8")
        for bad in ("../../secret.py", "/etc/passwd", "C:\\Windows\\win.ini"):
            context.files.append(FileRecord(bad, "Developer", hashlib.sha256(b"").hexdigest(), 0))
        report = report_from_json(ReviewerAgent(self.store).run(context).notes[NOTES_KEY])
        unsafe = [f for f in report.findings if f.rule == "unsafe-path"]
        self.assertEqual(len(unsafe), 3)
        self.assertTrue(all(f.severity == "blocker" for f in unsafe))
        self.assertNotIn("hardcoded-secret", rules(report))

    def test_non_text_files_are_reported_not_crashed_on(self):
        context = self.make_run(CLEAN)
        path = self.store.workspace_dir(context.run_id) / "README.md"
        path.write_bytes(b"\xff\xfe\x00bad")
        context.files = [FileRecord(r.path, r.author, hashlib.sha256(path.read_bytes()).hexdigest() if r.path == "README.md" else r.sha256, r.size) for r in context.files]
        report = report_from_json(ReviewerAgent(self.store).run(context).notes[NOTES_KEY])
        self.assertIn("not-text", rules(report))

    def test_malformed_stored_reports_are_ignored_not_raised(self):
        for raw in (None, "", "not json", "[]", '{"schema": 99}', '{"schema": 1, "verdict": "maybe"}', '{"schema": 1, "verdict": "ok"}'):
            self.assertIsNone(report_from_json(raw))

    def test_the_report_round_trips_through_json(self):
        context = self.make_run({**CLEAN, "bad.py": "def f(:\n"})
        original = report_from_json(ReviewerAgent(self.store).run(context).notes[NOTES_KEY])
        again = report_from_json(original.to_json())
        self.assertEqual([vars(f) for f in again.findings], [vars(f) for f in original.findings])

    def test_the_review_source_contains_no_way_to_run_or_write_project_code(self):
        from pathlib import Path
        text = (Path(__file__).resolve().parent.parent / "aether" / "reviewer.py").read_text(encoding="utf-8")
        for forbidden in ("subprocess", "exec(", "eval(", "importlib", "write_text(", "write_bytes(", "os.system"):
            self.assertNotIn(forbidden, text.replace("`eval`", ""), forbidden)


if __name__ == "__main__":
    unittest.main()
