"""Software engineering on an imported project (Mission 2.9): the end-to-end acceptance test and the safety properties around it.

The task is real: a small imported Python project has a bare `except:` and a mutable default argument. The run is understood from the project's
accepted snapshot, planned, approved, changed on an ISOLATED COPY, tested before and after (the project's own tests, in the restricted local
runner, which the test switches on explicitly), reviewed independently, and only then offered for promotion, which the backend enforces.

What is proved: the original folder and the snapshot are never modified; the diff is the real diff; a test is reported as passing only when it ran
and passed; a regression blocks promotion and a missing test result needs an explicit acknowledgement; promotion keeps a backup and rolls back; a
conflicting change is refused; and failures leave their evidence."""

import hashlib
import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    from api_support import API
    from test_api_import import HEADERS, ImportApiTestCase
    from test_ingestion import write
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API
    from tests.test_api_import import HEADERS, ImportApiTestCase
    from tests.test_ingestion import write

from aether import changes
from aether.engineering import RECORD_NAME, load_record
from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS, RestrictedProcessRunner, SandboxLimits

INVENTORY = '''"""Inventory helpers."""


def add_item(item, items=[]):
    """Append an item and return the list."""
    items.append(item)
    return items


def parse_count(text):
    try:
        return int(text)
    except:
        return 0


def total(counts):
    return sum(parse_count(c) for c in counts)
'''
SETTINGS = '''def load_settings(handle):
    import yaml
    return yaml.load(handle)
'''
TESTS = '''import unittest

from inventory import add_item, parse_count, total


class InventoryTests(unittest.TestCase):
    def test_parse_count_reads_numbers(self):
        self.assertEqual(parse_count("5"), 5)

    def test_parse_count_bad_text_is_zero(self):
        self.assertEqual(parse_count("x"), 0)

    def test_total_skips_bad_values(self):
        self.assertEqual(total(["1", "2", "x"]), 3)

    def test_add_item_to_a_given_list(self):
        self.assertEqual(add_item("a", ["b"]), ["b", "a"])


if __name__ == "__main__":
    unittest.main()
'''
BUG_PINNING_TEST = '''import unittest

from inventory import add_item


class PinsTheBug(unittest.TestCase):
    def test_the_default_list_accumulates_between_calls(self):
        add_item("x")
        self.assertEqual(add_item("y"), ["x", "y"])
'''
ALREADY_FAILING_TEST = '''import unittest


class AlreadyBroken(unittest.TestCase):
    def test_this_never_passed(self):
        self.assertEqual(1, 2)
'''
FIX_REQUEST = "Fix the bare except clauses, the mutable default arguments and the yaml.load calls"


def tree_hash(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class EngineeringCase(ImportApiTestCase):
    """An imported project, a way to ask for work on it, and the runner switch (restricted local process) for tests that run its tests."""

    EXTRA_TESTS: dict = {}

    def setUp(self):
        super().setUp()
        self.project = Path(self.source_temp.name) / "inventory-service"
        self.project.mkdir()
        write(self.project, "pyproject.toml", '[project]\nname = "inventory-service"\nversion = "0.1.0"\n')
        write(self.project, "inventory.py", INVENTORY)
        write(self.project, "settings.py", SETTINGS)
        write(self.project, "tests/test_inventory.py", TESTS)
        for name, text in self.EXTRA_TESTS.items():
            write(self.project, name, text)
        token = self.preview(path=self.project).json()["preview_token"]
        imported = self.accept(token, path=self.project).json()
        self.project_id, self.snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        self.original_hash = tree_hash(self.project)

    def run_tests_locally(self):
        patch = mock.patch.dict(os.environ, {ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS})
        patch.start()
        self.addCleanup(patch.stop)

    def wait_jobs(self):
        for _ in range(1500):
            if not self.app.state.jobs._active:
                return
            time.sleep(0.02)
        self.fail("a job is still running")

    def ask(self, requirement=FIX_REQUEST, project_id=None):
        response = self.client.post(f"{API}/runs", json={"requirement": requirement, "planner": "rule", "project_id": project_id or self.project_id}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        self.wait_jobs()
        return self.get(f"/runs/{response.json()['run_id']}").json()

    def approve(self, run_id):
        response = self.client.post(f"{API}/runs/{run_id}/approve", json={"note": "go"}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        self.wait_jobs()
        return self.get(f"/runs/{run_id}").json()

    def engineering(self, run_id):
        response = self.get(f"/runs/{run_id}/engineering")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def decide(self, run_id, decision="approve", **extra):
        return self.client.post(f"{API}/runs/{run_id}/engineering/promotion", json={"decision": decision, **extra}, headers=HEADERS)

    def finished(self, requirement=FIX_REQUEST):
        run = self.ask(requirement)
        self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
        return self.approve(run["run_id"])


class RecipeTests(unittest.TestCase):
    def test_recipes_are_selected_only_for_requests_they_can_do(self):
        self.assertEqual(changes.select_recipes("Fix the bare except in this project"), ["bare_except"])
        self.assertEqual(changes.select_recipes("replace yaml.load with safe_load"), ["yaml_safe_load"])
        self.assertEqual(changes.select_recipes("Fix the issues found in the review"), list(changes.RECIPES))
        self.assertEqual(changes.select_recipes("Add a power operator to the calculator"), [])
        self.assertEqual(changes.select_recipes("Implement OAuth login"), [])

    def test_edits_are_exact_and_the_result_parses(self):
        new, edits, skipped = changes.apply_recipes("inventory.py", INVENTORY + SETTINGS, list(changes.RECIPES))
        compile(new, "inventory.py", "exec")
        self.assertIn("except Exception:", new)
        self.assertIn("def add_item(item, items=None):", new)
        self.assertIn("    if items is None:\n        items = []\n", new)
        self.assertIn("yaml.safe_load(handle)", new)
        self.assertEqual(sorted(e["rule"] for e in edits), ["bare_except", "mutable_default", "yaml_safe_load"])
        self.assertEqual(skipped, [])
        self.assertEqual(changes.apply_recipes("inventory.py", new, list(changes.RECIPES))[1], [], "running the recipes again changes nothing")

    def test_a_body_on_the_signature_line_is_left_alone_and_said_so(self):
        text = "def one(a=[]): return a\n"
        new, edits, skipped = changes.apply_recipes("x.py", text, ["mutable_default"])
        self.assertEqual((new, edits), (text, []))
        self.assertEqual(skipped[0]["rule"], "mutable_default")

    def test_a_file_that_does_not_parse_is_not_touched(self):
        text = "def broken(:\n    except:\n"
        new, edits, skipped = changes.apply_recipes("x.py", text, list(changes.RECIPES))
        self.assertEqual((new, edits), (text, []))
        self.assertTrue(skipped)

    def test_crlf_and_unicode_are_preserved(self):
        text = 'def f(a=[]):\r\n    """é"""\r\n    try:\r\n        return len(a) + "é".count("é")\r\n    except:\r\n        return 0\r\n'
        new, edits, _ = changes.apply_recipes("x.py", text, list(changes.RECIPES))
        self.assertEqual(len(edits), 2)
        self.assertNotIn("\n", new.replace("\r\n", ""))
        self.assertIn("é", new)
        compile(new, "x.py", "exec")


class RestrictedRunnerTests(unittest.TestCase):
    def test_it_only_runs_the_allow_listed_commands(self):
        from aether.sandbox import SandboxError
        with self.assertRaises(SandboxError):
            RestrictedProcessRunner().run({"a.py": b"print(1)"}, ("python", "-c", "print(1)"), SandboxLimits())

    def test_it_refuses_unsafe_paths_and_runs_nothing_for_them(self):
        from aether.sandbox import SandboxError, ALLOWED_COMMANDS
        calls = []
        runner = RestrictedProcessRunner(execute=lambda *a, **k: calls.append(a) or (0, b"", b"", False, False))
        for path in ("../escape.py", "/abs.py", "C:/abs.py", "a\\b.py"):
            with self.subTest(path=path), self.assertRaises(SandboxError):
                runner.run({path: b""}, ALLOWED_COMMANDS[0], SandboxLimits())
        self.assertEqual(calls, [])

    def test_the_environment_is_scrubbed_and_the_work_is_a_temporary_copy(self):
        from aether.sandbox import ALLOWED_COMMANDS
        seen = {}

        def execute(args, stdin, timeout, cap, cwd=None, env=None):
            seen.update(args=args, cwd=cwd, env=env, files=sorted(p.name for p in Path(cwd).iterdir()))
            return 0, b"", b"", False, False
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "not-a-real-key", "OPENAI_API_KEY": "not-a-real-key"}):
            RestrictedProcessRunner(execute=execute).run({"tests/test_a.py": b"x = 1\n"}, ALLOWED_COMMANDS[0], SandboxLimits())
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", seen["env"])
        self.assertNotIn("OPENAI_API_KEY", seen["env"])
        self.assertEqual(seen["env"]["PATH"], "")
        self.assertEqual(seen["files"], ["tests"])
        self.assertIn("-E", seen["args"])
        self.assertFalse(Path(seen["cwd"]).exists(), "the temporary copy is removed afterwards")

    def test_it_is_never_chosen_without_the_owner_switch(self):
        from aether.sandbox import UnavailableRunner, engineering_test_runner
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "off"}):
            os.environ.pop(ENGINEERING_TESTS_ENV, None)
            self.assertIsInstance(engineering_test_runner(), UnavailableRunner)
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "off", ENGINEERING_TESTS_ENV: "yes"}):
            self.assertIsInstance(engineering_test_runner(), UnavailableRunner)
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "off", ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS}):
            self.assertIsInstance(engineering_test_runner(), RestrictedProcessRunner)


class EndToEndAcceptanceTests(EngineeringCase):
    def test_a_task_goes_from_understanding_to_a_promotable_reviewed_and_tested_change(self):
        self.run_tests_locally()
        run = self.ask()
        analysis = run["analysis"]
        self.assertEqual(analysis["snapshot"]["snapshot_id"], self.snapshot_id)   # 1-2 received and understood from the accepted snapshot
        self.assertTrue(analysis["capability"]["executable"])
        self.assertEqual(analysis["capability"]["route"], "engineer")
        self.assertEqual(run["status"], "awaiting_approval")
        self.assertTrue(run["actions"]["can_approve"], run["actions"])
        plan = self.engineering(run["run_id"])   # 3-5 the plan names the files and exact edits BEFORE anything is copied
        self.assertTrue(plan["plan_only"])
        self.assertEqual(plan["phase"], "planned")
        self.assertEqual(sorted(c["path"] for c in plan["changes"]), ["inventory.py", "settings.py"])
        self.assertFalse((self.runs / "projects" / self.project_id / "engineering").exists(), "planning copies nothing")
        done = self.approve(run["run_id"])   # 6-13 assigned, collaborated, copied, changed, tested, reviewed
        self.assertEqual(done["status"], "completed")
        self.assertEqual(self.project.exists() and tree_hash(self.project), self.original_hash, "the imported folder was not touched")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "tested")
        self.assertEqual(view["implementation"], "complete")
        self.assertEqual(sorted(c["path"] for c in view["changes"]), ["inventory.py", "settings.py"])
        self.assertIn("-    except:", view["diff"])   # 15 the real diff
        self.assertIn("+    except Exception:", view["diff"])
        self.assertIn("+def add_item(item, items=None):", view["diff"])
        self.assertEqual(view["review"]["state"], "passed")   # 12 independent review: nothing blocking, the behaviour change is reported
        self.assertIn("behaviour-change", [f["rule"] for f in view["review"]["findings"]])
        tests = view["tests"]
        self.assertTrue(tests["executed"], tests)
        self.assertEqual(tests["state"], "passed", tests)
        self.assertIn("restricted local process", tests["isolation"])   # honest: not container isolation
        self.assertEqual(tests["regressions"], [])
        self.assertFalse(view["promotion"]["needs_acknowledgement"])
        self.assertTrue(view["promotion"]["allowed"])
        self.assertEqual(view["promotion"]["state"], "not_requested")
        self.assertIn("working copy", view["statements"][0])   # 14 an honest report that keeps the four facts apart
        self.assertTrue(view["statements"][3].startswith("Promotion: not requested"))
        self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists(), "nothing is promoted without a decision")

    def test_every_agent_really_executed_and_the_rooms_show_it(self):
        self.run_tests_locally()
        run = self.finished()
        executed = {e["agent"] for e in run["events"] if e["status"] == "done"}
        self.assertTrue({"Manager", "Planner", "Developer", "Reviewer", "Tester"} <= executed, executed)
        delegated = {m["recipient"] for m in run["messages"] if m["kind"] == "delegation"}
        self.assertTrue({"Developer", "Reviewer", "Tester"} <= delegated)
        feed = self.get(f"/projects/{self.project_id}/conversation").json()
        senders = {(i["sender"], i["kind"]) for i in feed["items"] if i["run_id"] == run["run_id"]}
        self.assertIn(("Developer", "response"), senders)
        self.assertIn(("Reviewer", "response"), senders)
        self.assertIn(("Tester", "response"), senders)
        rooms = {i["room"] for i in feed["items"] if i["run_id"] == run["run_id"]}
        self.assertTrue({"development", "review", "testing"} <= rooms, rooms)
        self.assertEqual(run["project_id"], self.project_id)

    def test_the_snapshot_and_the_original_are_untouched_and_the_copy_is_inside_the_project_folder(self):
        self.run_tests_locally()
        run = self.finished()
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertIsNotNone(record)
        folder = self.runs / "projects" / self.project_id / "engineering" / run["run_id"]
        self.assertTrue((folder / RECORD_NAME).is_file())
        self.assertIn("except Exception:", (folder / "copy" / "inventory.py").read_text(encoding="utf-8"))
        snapshot_file = self.runs / "projects" / self.project_id / "snapshots" / self.snapshot_id / "files" / "inventory.py"
        self.assertIn("except:", snapshot_file.read_text(encoding="utf-8"), "the snapshot still holds the original code")
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_no_path_or_secret_in_the_engineering_responses(self):
        self.run_tests_locally()
        run = self.finished()
        response = self.get(f"/runs/{run['run_id']}/engineering")
        self.assert_clean(response)
        self.assertNotIn(str(self.runs), response.text)


class PromotionTests(EngineeringCase):
    def test_promotion_copies_reviewed_files_into_the_workspace_with_a_backup_and_rolls_back(self):
        self.run_tests_locally()
        run = self.finished()
        workspace = self.runs / "projects" / self.project_id / "workspace"
        self.assertFalse(workspace.exists())
        response = self.decide(run["run_id"])
        self.assertEqual(response.status_code, 200, response.text)
        view = response.json()
        self.assertEqual((view["phase"], view["promotion"]["state"]), ("promoted", "approved"))
        self.assertIn("except Exception:", (workspace / "inventory.py").read_text(encoding="utf-8"))
        self.assertEqual(tree_hash(self.project), self.original_hash, "promotion never touches the imported folder")
        backup = self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "backup" / "inventory.py"
        self.assertEqual(backup.read_text(encoding="utf-8"), INVENTORY, "the replaced file is kept")
        after = self.get(f"/runs/{run['run_id']}").json()
        self.assertTrue(any(a["checkpoint"] == "P" and a["decision"] == "approved" for a in after["approvals"]), "the decision is on the run's own record")
        self.assertTrue(any(m["kind"] == "approval" and "Promotion approved" in m["summary"] for m in after["messages"]))
        again = self.decide(run["run_id"])
        self.assertEqual((again.status_code, again.json()["error"]["code"]), (409, "promotion_not_allowed"), "promoting twice is refused")
        undone = self.client.post(f"{API}/runs/{run['run_id']}/engineering/rollback", json={"note": "changed my mind"}, headers=HEADERS)
        self.assertEqual(undone.status_code, 200, undone.text)
        self.assertEqual(undone.json()["promotion"]["state"], "rolled_back")
        self.assertEqual((workspace / "inventory.py").read_text(encoding="utf-8"), INVENTORY)

    def test_rejecting_changes_nothing(self):
        self.run_tests_locally()
        run = self.finished()
        response = self.decide(run["run_id"], "reject", note="not now")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["phase"], "rejected")
        self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists())
        self.assertEqual(self.decide(run["run_id"]).status_code, 200, "a rejected change can still be promoted later by an explicit decision")

    def test_promotion_before_the_run_is_finished_or_for_another_kind_of_run_is_refused(self):
        run = self.ask()
        early = self.decide(run["run_id"])
        self.assertEqual((early.status_code, early.json()["error"]["code"]), (409, "run_not_finished"))
        other = self.client.post(f"{API}/runs", json={"requirement": "Build a calculator", "planner": "rule"}, headers=HEADERS).json()
        self.wait_jobs()
        self.assertEqual(self.decide(other["run_id"]).status_code, 404)
        self.assertEqual(self.get(f"/runs/{other['run_id']}/engineering").status_code, 404)

    def test_the_write_routes_are_origin_protected_and_validate_their_input(self):
        run = self.ask()
        url = f"{API}/runs/{run['run_id']}/engineering/promotion"
        self.assertEqual(self.client.post(url, json={"decision": "approve"}).status_code, 403)
        self.assertEqual(self.client.post(url, json={"decision": "approve"}, headers={"Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(self.client.post(url, json={"decision": "maybe"}, headers=HEADERS).status_code, 422)
        self.assertEqual(self.client.post(url, json={"decision": "approve", "force": True}, headers=HEADERS).status_code, 422)
        self.assertEqual(self.client.post(f"{API}/runs/{run['run_id']}/engineering/rollback", json={}, headers={"Origin": "http://evil.example"}).status_code, 403)

    def test_the_workspace_file_changed_by_someone_else_is_a_conflict_and_nothing_is_overwritten(self):
        self.run_tests_locally()
        run = self.finished()
        workspace = self.runs / "projects" / self.project_id / "workspace"
        from aether.engineering import _seed_workspace
        _seed_workspace(self.runs, load_record(self.runs, self.project_id, run["run_id"]))
        (workspace / "inventory.py").write_text(INVENTORY + "# edited by hand\n", encoding="utf-8")
        response = self.decide(run["run_id"])
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "promotion_conflict"))
        self.assertIn("edited by hand", (workspace / "inventory.py").read_text(encoding="utf-8"))
        self.assertEqual(self.engineering(run["run_id"])["promotion"]["state"], "not_requested")

    def test_a_working_copy_that_was_edited_after_review_is_refused(self):
        self.run_tests_locally()
        run = self.finished()
        copy = self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy" / "inventory.py"
        copy.write_text(copy.read_text(encoding="utf-8") + "\nimport os\n", encoding="utf-8")
        response = self.decide(run["run_id"])
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "working_copy_changed"))
        self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists())

    def test_rollback_refuses_to_overwrite_a_newer_edit(self):
        self.run_tests_locally()
        run = self.finished()
        self.assertEqual(self.decide(run["run_id"]).status_code, 200)
        workspace = self.runs / "projects" / self.project_id / "workspace" / "inventory.py"
        workspace.write_text(workspace.read_text(encoding="utf-8") + "# newer\n", encoding="utf-8")
        response = self.client.post(f"{API}/runs/{run['run_id']}/engineering/rollback", json={}, headers=HEADERS)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "rollback_conflict"))
        self.assertIn("# newer", workspace.read_text(encoding="utf-8"))

    def test_a_project_that_is_busy_cannot_be_promoted_into(self):
        self.run_tests_locally()
        run = self.finished()
        from aether_api.jobs import ProjectBusy
        with mock.patch("aether_api.routers.engineering._check_project_slot", side_effect=ProjectBusy("abc123")):
            response = self.decide(run["run_id"])
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "project_busy"))
        self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists())


class HonestEvidenceTests(EngineeringCase):
    def test_without_a_test_runner_the_tests_are_reported_as_not_run_and_promotion_needs_an_acknowledgement(self):
        with mock.patch.dict(os.environ, {"AETHER_SANDBOX": "off"}):
            os.environ.pop(ENGINEERING_TESTS_ENV, None)
            run = self.finished()
            view = self.engineering(run["run_id"])
            self.assertFalse(view["tests"]["executed"])
            self.assertEqual(view["tests"]["state"], "not_run")
            self.assertEqual(view["tests"]["status"], "unavailable")
            self.assertTrue(view["promotion"]["allowed"] and view["promotion"]["needs_acknowledgement"])
            self.assertTrue(any("NOT RUN" in s for s in view["statements"]), view["statements"])
            self.assertTrue(any("did not give a result" in u for u in view["unresolved"]))
            refused = self.decide(run["run_id"])
            self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (409, "acknowledgement_required"))
            self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists())
            accepted = self.decide(run["run_id"], acknowledge_unverified=True)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertTrue(accepted.json()["promotion"]["acknowledged_unverified"])

    def test_the_tests_run_on_the_unchanged_snapshot_too(self):
        self.run_tests_locally()
        run = self.finished()
        record = load_record(self.runs, self.project_id, run["run_id"])
        baseline = record["tests"]["baseline"]
        self.assertEqual(baseline["status"], "passed")
        self.assertTrue(baseline["executed"])
        self.assertEqual({t["id"] for t in baseline["tests"]}, {t["id"] for t in record["tests"]["after"]["tests"]})


class RegressionCase(EngineeringCase):
    EXTRA_TESTS = {"tests/test_pins_the_bug.py": BUG_PINNING_TEST}


class RegressionTests(RegressionCase):
    def test_a_test_that_passed_before_and_fails_after_blocks_promotion_and_keeps_the_evidence(self):
        self.run_tests_locally()
        run = self.finished()
        self.assertEqual(run["status"], "completed")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "failed")
        self.assertEqual(view["tests"]["regressions"], ["test_pins_the_bug.PinsTheBug.test_the_default_list_accumulates_between_calls"])
        self.assertIn("AssertionError", view["tests"]["output_tail"])
        self.assertFalse(view["promotion"]["allowed"])
        self.assertIn("passed before", view["promotion"]["blocked_reason"])
        self.assertTrue(any("new failure" in u for u in view["unresolved"]))
        self.assertTrue(view["diff"], "the diff is kept as evidence")
        refused = self.decide(run["run_id"], acknowledge_unverified=True)
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]), (409, "promotion_not_allowed"), "an acknowledgement cannot override a regression")
        self.assertFalse((self.runs / "projects" / self.project_id / "workspace").exists())
        escalations = [m for m in run["messages"] if m["kind"] == "escalation" or (m["kind"] == "issue" and m["sender"] == "Tester")]
        self.assertTrue(escalations, "the Tester raised the regression to the team")
        self.assertTrue(any(m["sender"] == "Tester" and m["kind"] == "issue" and "pass on the snapshot" in m["summary"] for m in run["messages"]))


class PreexistingFailureCase(EngineeringCase):
    EXTRA_TESTS = {"tests/test_broken.py": ALREADY_FAILING_TEST}


class PreexistingFailureTests(PreexistingFailureCase):
    def test_a_test_that_already_failed_is_reported_as_such_and_needs_an_acknowledgement(self):
        self.run_tests_locally()
        run = self.finished()
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "failed")
        self.assertEqual(view["tests"]["regressions"], [])
        self.assertEqual(view["tests"]["preexisting"], ["test_broken.AlreadyBroken.test_this_never_passed"])
        self.assertTrue(view["promotion"]["allowed"] and view["promotion"]["needs_acknowledgement"])


class UnsupportedRequestTests(EngineeringCase):
    def test_a_change_the_recipes_cannot_make_is_still_refused_honestly(self):
        run = self.ask("Add a power operator to the calculator")
        response = self.client.post(f"{API}/runs/{run['run_id']}/approve", json={"note": ""}, headers=HEADERS)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "no_executable_route")
        self.assertFalse((self.runs / "projects" / self.project_id / "engineering").exists())
        self.assertEqual(self.get(f"/runs/{run['run_id']}/engineering").status_code, 404)

    def test_nothing_to_change_is_a_run_with_no_changes_and_no_promotion(self):
        clean = Path(self.source_temp.name) / "clean-service"
        clean.mkdir()
        write(clean, "pyproject.toml", '[project]\nname = "clean"\n')
        write(clean, "a.py", "def f():\n    return 1\n")
        write(clean, "b.py", "def g():\n    return 2\n")
        write(clean, "tests/test_a.py", "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n")
        token = self.preview(path=clean).json()["preview_token"]
        project_id = self.accept(token, path=clean).json()["project_id"]
        run = self.ask(project_id=project_id)
        self.assertEqual(run["status"], "awaiting_approval")
        self.assertEqual(self.engineering(run["run_id"])["changes"], [])
        done = self.approve(run["run_id"])
        view = self.engineering(done["run_id"])
        self.assertEqual((view["implementation"], view["phase"]), ("no_changes", "no_changes"))
        self.assertFalse(view["promotion"]["allowed"])
        self.assertEqual(self.decide(done["run_id"]).status_code, 409)


class CorrectionLoopTests(EngineeringCase):
    """The Reviewer blocks a file that was tampered with after the Developer wrote it, the Manager hands that finding back, the Developer puts the
    file back, and the Reviewer reviews again. The fault is injected by a test-only agent; the detection, the correction and the records are real."""

    def test_a_tampered_copy_is_blocked_reverted_and_reviewed_again(self):
        from aether.agents import Agent, AgentResult
        from aether.context import DONE
        from aether.engineering import EngineeringDeveloper, EngineeringReviewer, EngineeringTester
        from aether.manager import ManagerAgent
        from aether.planner import RuleBasedPlanner
        from aether.context import RunStore
        run = self.ask()
        store = RunStore(self.runs)
        root = self.runs

        class TamperAfterDeveloper(Agent):
            name, action, depends_on = "TestFault", "Test-only fault: edit the copy by hand", ("Developer",)

            def run(self, context):
                target = root / "projects" / self.project_id / "engineering" / context.run_id / "copy" / "inventory.py"
                target.write_text(target.read_text(encoding="utf-8") + "\nimport os\n", encoding="utf-8")
                return AgentResult(DONE, "test-only fault injected")
        fault = TamperAfterDeveloper()
        fault.project_id = self.project_id
        context = store.load(run["run_id"])
        manager = ManagerAgent(planner=RuleBasedPlanner(), log=lambda message: None)
        developer, reviewer, tester = EngineeringDeveloper(store), EngineeringReviewer(store), EngineeringTester(store)
        manager.approve(context, "A", True, "", store)
        manager.resume(context, [developer, fault, reviewer, tester], store)
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertTrue(record["corrections"], record)
        self.assertEqual(record["corrections"][0]["path"], "inventory.py")
        self.assertTrue(next(r for r in record["changes"] if r["path"] == "inventory.py")["reverted"])
        kinds = [m.kind for m in __import__("aether.messages", fromlist=["load_messages"]).load_messages(context)]
        self.assertIn("revision_request", kinds)
        self.assertIn("revision_result", kinds)
        reverted_copy = (self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy" / "inventory.py").read_text(encoding="utf-8")
        self.assertEqual(reverted_copy, INVENTORY, "the file was put back to the snapshot version")
        self.assertEqual(record["review"]["verdict"], "ok")


if __name__ == "__main__":
    unittest.main()
