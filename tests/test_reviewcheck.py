"""Read-only review of a snapshot (Mission 2.6, final Checkpoint B validation): potential problems found by static pattern inspection, every one with
file and line evidence, none ever called a confirmed bug, nothing run, nothing written, and honest about what was not analysed."""

import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from test_codeinspect import FakeReader
    from test_ingestion import IngestionTestCase, forbid_execution_and_network, sample_project, write
except ImportError:
    from tests.test_codeinspect import FakeReader
    from tests.test_ingestion import IngestionTestCase, forbid_execution_and_network, sample_project, write

from aether import codeinspect as ci
from aether import ingestion as ing
from aether import review_scope, reviewcheck
from aether.understanding import EXPLAIN, EXTEND, FIX, REVIEW, analyse

LITERAL = "not-a-real-key-zzz"
LOGIN = (
    '"""Login and token handling."""\nimport hashlib\nimport random\nimport jwt\n\n\n'      # lines 1-6
    'def hash_password(p):\n    return hashlib.md5(p.encode()).hexdigest()\n\n\n'              # 7-10
    'def make_token():\n    return str(random.randint(0, 999999))\n\n\n'                       # 11-14
    'def find_user(db, user):\n    return db.cursor().execute(f"SELECT * FROM users WHERE name = \'{user}\'")\n\n\n'   # 15-18
    'def decode(t):\n    return jwt.decode(t, options={"verify_signature": False})\n'      # 19-20
)
KEYS = f'SECRET_KEY = "{LITERAL}"\n'
UTIL = (
    'import os\nimport pickle\nimport requests\nimport yaml\n\n\n'                              # 1-6
    'def a(x, items=[]):\n    try:\n        return int(x)\n    except:\n        pass\n\n\n'    # 7-13
    'def b(cmd, text):\n    os.system(cmd)\n    return eval(text)\n\n\n'                        # 14-18
    'def c(url, blob, cfg):\n    requests.get(url, verify=False)\n    yaml.load(cfg)\n    return pickle.loads(blob)\n\n\n'   # 19-24
    '# TODO: remove this\napp = make_app(debug=True)\n'                                         # 25-26
)
FILES = {
    "app/auth/login.py": LOGIN, "app/auth/keys.py": KEYS, "app/util.py": UTIL, "app/clean.py": '"""Pure helper."""\n\n\ndef add(a, b):\n    return a + b\n',
    "web/view.js": "const a = 1\nel.innerHTML = userText\n", "svc/main.go": 'package main\nfunc main() {\n cfg := tls.Config{InsecureSkipVerify: true}\n}\n',
    "tool.rb": "puts 1\n", "src/Thing.java": "package a;\npublic class Thing {}\n", "broken.py": "def (:\n",
}


def run_review(files: dict, focus=None) -> dict:
    reader = FakeReader(files)
    analysis = ci.analyse_code(reader)
    return reviewcheck.review(reader, analysis.files, not_inspected=analysis.public["not_inspected"], unreadable=analysis.public["unreadable"], focus=focus)


class FindingTests(unittest.TestCase):
    def setUp(self):
        self.result = run_review(FILES)
        self.by_rule = {}
        for f in self.result["findings"]:
            self.by_rule.setdefault(f["rule"], []).append(f)

    def lines(self, rule, path):
        return sorted(f["evidence"][0]["line"] for f in self.by_rule.get(rule, []) if f["evidence"][0]["path"] == path)

    def test_each_rule_finds_its_construct_at_the_right_line(self):
        self.assertEqual(self.lines("weak_hash", "app/auth/login.py"), [8])
        self.assertEqual(self.lines("weak_random", "app/auth/login.py"), [12])
        self.assertEqual(self.lines("sql_built_from_text", "app/auth/login.py"), [16])
        self.assertEqual(self.lines("jwt_unverified", "app/auth/login.py"), [20])
        self.assertEqual(self.lines("mutable_default", "app/util.py"), [7])
        self.assertEqual(self.lines("bare_except", "app/util.py"), [10])
        self.assertEqual(self.lines("shell_command", "app/util.py"), [15])
        self.assertEqual(self.lines("dynamic_code", "app/util.py"), [16])
        self.assertEqual(self.lines("tls_verification_off", "app/util.py"), [20])
        self.assertEqual(self.lines("unsafe_deserialisation", "app/util.py"), [21, 22])
        self.assertEqual(self.lines("debug_mode_on", "app/util.py"), [26])
        self.assertEqual(self.lines("insecure_html", "web/view.js"), [2])
        self.assertEqual(self.lines("tls_verification_off", "svc/main.go"), [3])

    def test_nothing_is_called_a_confirmed_bug(self):
        self.assertGreater(len(self.result["findings"]), 12)
        for f in self.result["findings"]:
            self.assertIs(f["confirmed"], False)
            self.assertIn(f["confidence"], ("low", "medium"), "a static pattern never reaches high confidence")
            self.assertTrue(f["observation"] and f["potential_issue"] and f["to_confirm"])
            self.assertEqual(len(f["evidence"]), 1)
        text = json.dumps(self.result).lower()
        self.assertNotIn("confirmed bug", text.replace("not a confirmed bug", "").replace("none is a confirmed bug", ""))
        self.assertTrue(any("none is a confirmed bug" in line for line in self.result["limitations"]))

    def test_evidence_points_at_scanned_files_and_real_lines(self):
        for f in self.result["findings"]:
            ref = f["evidence"][0]
            self.assertIn(ref["path"], FILES)
            self.assertTrue(1 <= ref["line"] <= FILES[ref["path"]].count("\n") + 1, ref)

    def test_a_credential_value_is_never_copied_but_the_fact_is_reported(self):
        self.assertNotIn(LITERAL, json.dumps(self.result))
        # a literal assigned to a credential-named variable is reported by name only, or (when the file also looks like a secret) the file is not scanned at all
        reported = [f for f in self.result["findings"] if f["rule"] == "literal_credential"]
        skipped = any("app/auth/keys.py" in line for line in self.result["not_analysed"])
        self.assertTrue(reported or skipped)
        for f in reported:
            self.assertIn("string literal", f["observation"])

    def test_confirmed_observations_are_separate_from_potential_issues(self):
        self.assertTrue(any("TODO" in o["statement"] and o["evidence"][0] == {"path": "app/util.py", "line": 25} for o in self.result["observations"]))
        self.assertTrue(any("test file" in o["statement"] for o in self.result["observations"]))

    def test_what_was_not_analysed_is_said(self):
        text = " ".join(self.result["not_analysed"])
        self.assertIn("Ruby", text)
        self.assertIn("Java: 1 file(s) were read for structure only", text)
        self.assertIn("broken.py", text)

    def test_a_clean_project_is_reported_as_no_rule_matched_not_as_bug_free(self):
        result = run_review({"a.py": "def add(a, b):\n    return a + b\n"})
        self.assertEqual((result["findings"], result["total_matches"]), ([], 0))
        self.assertTrue(any("not that the code is correct" in line for line in result["limitations"]))

    def test_a_focus_limits_the_review_to_those_files(self):
        result = run_review(FILES, focus={"app/auth/login.py"})
        self.assertEqual({f["evidence"][0]["path"] for f in result["findings"]}, {"app/auth/login.py"})
        self.assertEqual(result["files_scanned"], 1)

    def test_a_file_that_holds_a_secret_is_not_scanned(self):
        result = run_review({"a.py": 'KEY = "sk-abcdefghijklmnopqrstuvwxyz123456"\nexcept_me = 1\ntry:\n    pass\nexcept:\n    pass\n', "ok.py": "x = 1\n"})
        self.assertEqual(result["findings"], [])
        self.assertIn("a.py", " ".join(result["not_analysed"]))
        self.assertNotIn("sk-abcdef", json.dumps(result))


class ReviewIsReadOnlyTests(IngestionTestCase):
    def test_reviewing_a_stored_snapshot_runs_nothing_and_writes_nothing(self):
        sample_project(self.project)
        write(self.project, "shipment/danger.py", "open('EXECUTED_DANGER.txt', 'w').write('x')\ntry:\n    pass\nexcept:\n    pass\n")
        manifest = self.accept()[1]
        base = Path(self.runs) / "projects" / manifest["project_id"] / "snapshots" / manifest["snapshot_id"]

        def tree():
            return sorted((p.relative_to(base).as_posix(), p.stat().st_size, p.stat().st_mtime_ns) for p in base.rglob("*") if p.is_file())

        before = tree()
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as scratch:
            os.chdir(scratch)
            try:
                with forbid_execution_and_network():
                    reader = ing.SnapshotStore(Path(self.runs) / "projects").reader(manifest["project_id"], manifest["snapshot_id"])
                    analysis = ci.analyse_code(reader)
                    result = reviewcheck.review(reader, analysis.files, not_inspected=[], unreadable=[])
                self.assertEqual(os.listdir(scratch), [])
            finally:
                os.chdir(cwd)
        self.assertEqual(tree(), before, "the snapshot is untouched")
        self.assertFalse((self.project / "EXECUTED_DANGER.txt").exists())
        self.assertIn("shipment/danger.py", {f["evidence"][0]["path"] for f in result["findings"]})


class RequestScopeTests(unittest.TestCase):
    def test_which_requests_can_be_answered_by_reading_alone(self):
        for text, expected in (
                ("Review this project", "review"), ("Identify potential issues in this codebase", "review"), ("Find suspicious patterns in this application", "review"),
                ("Find a bug in this project", "review"), ("Explain possible problems in the authentication module", "review"), ("Explain this project", "explain"),
                ("Explain how the scheduler works", "explain"), ("Review the existing API for bugs", "review"),
                ("Fix the crash in the parcel lookup", None), ("Debug my app", None), ("Find and fix the bugs in this project", None), ("Review this and fix what you find", None),
                ("Extend the tracking feature to record parcel weight", None), ("Refactor the services layer", None), ("Add a weight field to the parcel model", None)):
            intent = analyse(text, has_project_context=True).intent
            self.assertEqual(review_scope.mode(intent, text), expected, f"{text} ({intent})")

    def test_the_requests_are_recognised_as_what_they_are(self):
        for text, intent in (("Identify potential issues in this codebase", REVIEW), ("Find suspicious patterns in this application", REVIEW), ("Find a bug in this project", FIX),
                             ("Explain possible problems in the authentication module", EXPLAIN), ("Implement rate limiting for the API", EXTEND),
                             ("Extend the tracking feature to record parcel weight", EXTEND), ("Add a weight field to the parcel model", EXTEND)):
            self.assertEqual(analyse(text, has_project_context=True).intent, intent, text)

    def test_a_named_component_is_found(self):
        self.assertEqual(review_scope.named_component("Explain possible problems in the authentication module"), "authentication")
        self.assertEqual(review_scope.named_component("Review the billing service"), None)
        self.assertEqual(review_scope.named_component("Review this project"), None)


if __name__ == "__main__":
    unittest.main()
