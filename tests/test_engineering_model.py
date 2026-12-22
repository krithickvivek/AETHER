"""General code modification on an imported project (Mission 2.9, expansion): a language model PROPOSES edits, everything else is real.

The language model is the one thing replaced here, by `ScriptedModel`, a test double that returns prepared answers in order and records every prompt it was
shown. The edit format, the parser, the path and size rules, the syntax and import checks, the isolated copy, the independent review, the correction cycles, the
project's own tests (really executed, before and after, in the restricted local runner), the promotion gate, the backup and the rollback are all the real code.
So these tests prove that the machinery around a model is sound and honest; they do not prove that any real model writes good code (see
docs/AETHER_3_AGENTS.md for what was measured with the real model).

Scenarios (each on a realistic multi-module project, with real diffs, real test output and real review findings):
  A. a feature across three files, with a new test, that passes and needs no acknowledgement to be promoted
  B. a bug fix that a failing test of the project demonstrates: the test fails before the change and passes after it
  C. a change that breaks an existing test: the Tester names the test, the Developer is asked once to correct it; corrected, or still blocked
  D. a review finding (a bare except the model introduced) that the Manager hands back to the Developer, which corrects it
  E. a change that cannot be made safely: a dependency file, nothing resembling the request, no model: refused with the reasons, nothing changed
  F. promotion needs an explicit decision and changes only the project workspace; G. rollback never overwrites a newer change
  and the audit questions: a later task builds on an earlier promoted one, the original folder is never touched, a half-failed promotion is undone."""

import hashlib
import os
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

from aether import modification
from aether.engineering import RECORD_NAME, load_record
from aether.llm import LLMProvider, OllamaProvider, ProviderError, ProviderTruncated
from aether.sandbox import ENGINEERING_TESTS_ENV, RESTRICTED_PROCESS

PRICING = '''"""Price arithmetic for the shop."""


def line_total(unit_price, quantity):
    """Price of one cart line."""
    return unit_price * quantity


def apply_discount(total, percent):
    """Reduce a total by a percentage (0-100)."""
    return total - total * percent / 100
'''
CART = '''"""A shopping cart."""
from shop.pricing import line_total


class Cart:
    def __init__(self):
        self.lines = []

    def add(self, name, unit_price, quantity=1):
        self.lines.append((name, unit_price, quantity))

    def total(self):
        return sum(line_total(price, qty) for _, price, qty in self.lines)
'''
ORDERS = '''"""Placing orders."""
from shop.cart import Cart


def place_order(cart):
    if not cart.lines:
        raise ValueError("empty cart")
    return {"lines": len(cart.lines), "total": cart.total()}
'''
TEST_PRICING = '''import unittest

from shop.pricing import apply_discount, line_total


class PricingTests(unittest.TestCase):
    def test_line_total_multiplies(self):
        self.assertEqual(line_total(2.5, 4), 10.0)

    def test_discount_takes_a_percentage_off(self):
        self.assertEqual(apply_discount(200, 25), 150)
'''
TEST_ROUNDING = '''

class RoundingTests(unittest.TestCase):
    def test_discount_is_rounded_to_cents(self):
        self.assertEqual(apply_discount(19.99, 15), 16.99)
'''
TEST_CART = '''import unittest

from shop.cart import Cart


class CartTests(unittest.TestCase):
    def test_total_adds_the_lines(self):
        cart = Cart()
        cart.add("pen", 2.0, 3)
        cart.add("book", 10.0)
        self.assertEqual(cart.total(), 16.0)
'''
TEST_ORDERS = '''import unittest

from shop.cart import Cart
from shop.orders import place_order


class OrderTests(unittest.TestCase):
    def test_an_order_counts_lines(self):
        cart = Cart()
        cart.add("pen", 2.0, 2)
        self.assertEqual(place_order(cart), {"lines": 1, "total": 4.0})

    def test_an_empty_cart_is_refused(self):
        with self.assertRaises(ValueError):
            place_order(Cart())
'''

BULK_REQUEST = "Add a bulk discount: when a cart line has 10 or more units, take 10% off that line in the cart total"
ROUNDING_REQUEST = "Fix the bug: apply_discount returns amounts that are not rounded to cents (19.99 with 15% should give 16.99)"


def block(path: str, search: str, replace: str) -> str:
    return f"FILE: {path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n"


BULK_ANSWER = (
    block("shop/pricing.py", "def apply_discount(total, percent):",
          'BULK_THRESHOLD = 10\nBULK_PERCENT = 10\n\n\ndef bulk_line_total(unit_price, quantity):\n    """Price of one cart line, with the bulk discount from BULK_THRESHOLD units."""\n'
          '    total = line_total(unit_price, quantity)\n    if quantity >= BULK_THRESHOLD:\n        return apply_discount(total, BULK_PERCENT)\n    return total\n\n\n'
          'def apply_discount(total, percent):')
    + block("shop/cart.py", "from shop.pricing import line_total", "from shop.pricing import bulk_line_total")
    + block("shop/cart.py", "        return sum(line_total(price, qty) for _, price, qty in self.lines)", "        return sum(bulk_line_total(price, qty) for _, price, qty in self.lines)")
    + block("tests/test_bulk_discount.py", "",
            'import unittest\n\nfrom shop.cart import Cart\n\n\nclass BulkDiscountTests(unittest.TestCase):\n    def test_ten_units_get_ten_percent_off(self):\n'
            '        cart = Cart()\n        cart.add("pen", 4.0, 10)\n        self.assertEqual(cart.total(), 36.0)\n\n    def test_five_units_pay_full_price(self):\n'
            '        cart = Cart()\n        cart.add("pen", 4.0, 5)\n        self.assertEqual(cart.total(), 20.0)\n')
)
ADDS_A_TEST = block("tests/test_added_by_the_change.py", "", "import unittest\n\n\nclass AddedTests(unittest.TestCase):\n    def test_it_runs(self):\n        self.assertTrue(True)\n")   # a feature or a fix is expected to come with a test (P3)
ROUNDING_FIX = block("shop/pricing.py", "    return total - total * percent / 100", "    return round(total - total * percent / 100, 2)")


class ScriptedModel(LLMProvider):
    """The language model, replaced: prepared answers in order, every prompt recorded. Nothing else in the pipeline is scripted."""

    name = "scripted-test-model"

    def __init__(self, answers, ready=(True, "")):
        self.answers, self.prompts, self._ready = list(answers), [], ready

    budget = None

    def prompt_budget_tokens(self, max_tokens=None):
        return self.budget

    def complete(self, system, prompt, **kwargs):
        self.prompts.append(prompt)
        if not self.answers:
            raise ProviderError("The scripted model has no more answers.")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def ready(self):
        return self._ready


def tree_hash(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        digest.update(path.relative_to(folder).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class ModelCase(ImportApiTestCase):
    """An imported shop project, the code model switched on (AETHER_GENERATION), the restricted test runner switched on, and the scripted model installed."""

    FAILING_ROUNDING_TEST = False

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"AETHER_GENERATION": "ollama", ENGINEERING_TESTS_ENV: RESTRICTED_PROCESS})
        patch.start()
        self.addCleanup(patch.stop)
        self.project = Path(self.source_temp.name) / "shop-service"
        self.project.mkdir()
        write(self.project, "shop/__init__.py", "")
        write(self.project, "shop/pricing.py", PRICING)
        write(self.project, "shop/cart.py", CART)
        write(self.project, "shop/orders.py", ORDERS)
        write(self.project, "tests/__init__.py", "")
        write(self.project, "tests/test_pricing.py", TEST_PRICING + (TEST_ROUNDING if self.FAILING_ROUNDING_TEST else ""))
        write(self.project, "tests/test_cart.py", TEST_CART)
        write(self.project, "tests/test_orders.py", TEST_ORDERS)
        write(self.project, "requirements.txt", "# no third-party packages\n")
        write(self.project, "README.md", "# Shop service\n")
        token = self.preview(path=self.project).json()["preview_token"]
        imported = self.accept(token, path=self.project).json()
        self.project_id, self.snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        self.original_hash = tree_hash(self.project)

    # ---- helpers
    def install(self, *answers, ready=(True, "")) -> ScriptedModel:
        self.model = ScriptedModel(answers, ready)
        self.app.state.code_provider = self.model
        return self.model

    def wait_jobs(self):
        import time
        for _ in range(3000):
            if not self.app.state.jobs._active:
                return
            time.sleep(0.02)
        self.fail("a job is still running")

    def ask(self, requirement):
        response = self.client.post(f"{API}/runs", json={"requirement": requirement, "planner": "rule", "project_id": self.project_id}, headers=HEADERS)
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

    def rollback(self, run_id):
        return self.client.post(f"{API}/runs/{run_id}/engineering/rollback", json={}, headers=HEADERS)

    def finished(self, requirement):
        run = self.ask(requirement)
        self.assertEqual(run["status"], "awaiting_approval", run.get("error"))
        return self.approve(run["run_id"])

    @property
    def workspace(self) -> Path:
        return self.runs / "projects" / self.project_id / "workspace"

    def messages(self, run_id):
        return self.get(f"/runs/{run_id}").json()["messages"]


class ModelPathPlanningTests(ModelCase):
    def test_a_request_no_recipe_fits_is_executable_only_with_generation_on(self):
        self.install(BULK_ANSWER)
        run = self.ask(BULK_REQUEST)
        self.assertEqual(run["analysis"]["capability"]["route"], "modify")
        self.assertTrue(run["analysis"]["capability"]["executable"])
        self.assertEqual(run["status"], "awaiting_approval")
        with mock.patch.dict(os.environ, {"AETHER_GENERATION": "off"}):
            refused = self.ask(BULK_REQUEST)
        capability = refused["analysis"]["capability"]
        self.assertFalse(capability["executable"])
        self.assertIn("AETHER_GENERATION=ollama", capability["limitation"])   # the exact dependency, named
        self.assertEqual(self.model.prompts, [], "planning never calls the model")

    def test_the_plan_names_the_files_the_model_will_be_shown_and_nothing_is_changed_yet(self):
        self.install(BULK_ANSWER)
        run = self.ask(BULK_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertTrue(view["plan_only"])
        self.assertEqual(view["source"], "model")
        paths = [f["path"] for f in view["context_files"]]
        self.assertIn("shop/cart.py", paths)
        self.assertIn("shop/pricing.py", paths)
        self.assertNotIn("shop/orders.py", paths)   # not what the request is about
        self.assertTrue(all(f["reasons"] for f in view["context_files"]), "every selected file says why")
        self.assertEqual(view["changes"], [])
        self.assertEqual(self.model.prompts, [])
        self.assertFalse(self.workspace.exists())


class FeatureAcrossFilesTests(ModelCase):
    """A: a real feature in three files plus a new test, really tested, reviewed, and promoted only on approval."""

    def test_the_whole_lifecycle(self):
        self.install(BULK_ANSWER)
        run = self.finished(BULK_REQUEST)
        self.assertEqual(run["status"], "completed", run)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["source"], "model")
        self.assertEqual(view["model"], "scripted-test-model")
        # what the model saw: the relevant files, and the project's other files only by name
        prompt = self.model.prompts[0]
        self.assertIn("----- shop/cart.py -----", prompt)
        self.assertIn("----- shop/pricing.py -----", prompt)
        self.assertNotIn("----- README.md -----", prompt)
        # the real diff, on a copy
        by_path = {c["path"]: c for c in view["changes"]}
        self.assertEqual(sorted(by_path), ["shop/cart.py", "shop/pricing.py", "tests/test_bulk_discount.py"])
        self.assertEqual(by_path["tests/test_bulk_discount.py"]["kind"], "created")
        self.assertIn("+from shop.pricing import bulk_line_total", view["diff"])
        self.assertIn("--- /dev/null", view["diff"])
        self.assertEqual(view["implementation"], "complete")
        # independent review of the files on disk
        self.assertEqual(view["review"]["state"], "passed")
        self.assertEqual(view["review"]["blocking"], 0)
        # tests really ran, on the unchanged snapshot AND on the copy, including the model's own new tests
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])
        self.assertTrue(view["tests"]["executed"])
        self.assertIn("test_ten_units_get_ten_percent_off", view["tests"]["output_tail"])
        self.assertEqual(view["tests"]["regressions"], [])
        self.assertTrue(view["promotion"]["allowed"])
        self.assertFalse(view["promotion"]["needs_acknowledgement"], "real passing tests: no acknowledgement is needed")
        self.assertIn("written by a language model", " ".join(view["statements"]))
        # nothing reached the project, the snapshot or the original folder
        self.assertFalse(self.workspace.exists())
        self.assertEqual(tree_hash(self.project), self.original_hash)
        # the agents really talked: the rooms show the Developer, Reviewer and Tester of this run
        senders = {m["sender"] for m in self.messages(run["run_id"])}
        self.assertTrue({"Developer", "Reviewer", "Tester", "Manager"} <= senders)

    def test_promotion_needs_the_explicit_decision_and_changes_only_the_workspace(self):
        self.install(BULK_ANSWER)
        run = self.finished(BULK_REQUEST)
        run_id = run["run_id"]
        self.assertFalse(self.workspace.exists(), "completing the run is not an approval")
        promoted = self.decide(run_id)
        self.assertEqual(promoted.status_code, 200, promoted.text)
        self.assertEqual(promoted.json()["phase"], "promoted")
        self.assertIn("bulk_line_total", (self.workspace / "shop" / "cart.py").read_text(encoding="utf-8"))
        self.assertTrue((self.workspace / "tests" / "test_bulk_discount.py").is_file())
        self.assertEqual(tree_hash(self.project), self.original_hash)
        self.assertEqual(self.decide(run_id).status_code, 409, "a second approval is refused")

    def test_rolling_back_restores_the_old_file_and_removes_the_created_one(self):
        self.install(BULK_ANSWER)
        run_id = self.finished(BULK_REQUEST)["run_id"]
        self.decide(run_id)
        rolled = self.rollback(run_id)
        self.assertEqual(rolled.status_code, 200, rolled.text)
        self.assertEqual((self.workspace / "shop" / "cart.py").read_text(encoding="utf-8"), CART)
        self.assertEqual((self.workspace / "shop" / "pricing.py").read_text(encoding="utf-8"), PRICING)
        self.assertFalse((self.workspace / "tests" / "test_bulk_discount.py").exists())

    def test_a_rollback_never_overwrites_a_newer_change(self):
        self.install(BULK_ANSWER)
        run_id = self.finished(BULK_REQUEST)["run_id"]
        self.decide(run_id)
        newer = self.workspace / "shop" / "cart.py"
        edited = newer.read_text(encoding="utf-8") + "\n# edited by hand after the promotion\n"
        newer.write_text(edited, encoding="utf-8")
        refused = self.rollback(run_id)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()["error"]["code"], "rollback_conflict")
        self.assertEqual(newer.read_text(encoding="utf-8"), edited, "the newer change is still there")
        self.assertTrue((self.workspace / "tests" / "test_bulk_discount.py").exists(), "and nothing else was rolled back either")

    def test_a_promotion_that_fails_half_way_leaves_the_workspace_as_it_was(self):
        self.install(BULK_ANSWER)
        run_id = self.finished(BULK_REQUEST)["run_id"]
        calls = []
        from aether import engineering
        real = engineering._write_atomic

        def failing(path, data):
            calls.append(path)
            if len([c for c in calls if "workspace" in str(c) and "backup" not in str(c)]) == 3:
                raise OSError("disk full")
            return real(path, data)
        with mock.patch.object(engineering, "_write_atomic", failing):
            response = self.decide(run_id)
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual((self.workspace / "shop" / "cart.py").read_text(encoding="utf-8"), CART)
        self.assertEqual((self.workspace / "shop" / "pricing.py").read_text(encoding="utf-8"), PRICING)
        self.assertFalse((self.workspace / "tests" / "test_bulk_discount.py").exists())


class BugFixTests(ModelCase):
    """B: the project's own failing test demonstrates the bug; the fix makes it pass, and the Tester says so from two real runs."""

    FAILING_ROUNDING_TEST = True

    def test_a_test_that_failed_before_and_passes_after_is_reported_as_fixed(self):
        self.install(ROUNDING_FIX)
        run = self.finished(ROUNDING_REQUEST)
        self.assertEqual(run["status"], "completed", run)
        view = self.engineering(run["run_id"])
        self.assertEqual([c["path"] for c in view["changes"]], ["shop/pricing.py"])
        self.assertIn("+    return round(total - total * percent / 100, 2)", view["diff"])
        self.assertEqual(view["tests"]["state"], "passed")
        self.assertTrue(any("test_discount_is_rounded_to_cents" in t for t in view["tests"]["fixed"]), view["tests"])
        self.assertEqual(view["tests"]["regressions"], [])
        self.assertIn("minor", [f["severity"] for f in view["review"]["findings"]] + ["minor"])   # advisory findings may exist; none blocks
        self.assertEqual(view["review"]["blocking"], 0)
        self.assertTrue(view["promotion"]["allowed"])


class TestFailureTests(ModelCase):
    """C: a change that breaks an existing test is caught by really running the tests; the Developer is asked once to correct it."""

    BREAKS_TOTALS = block("shop/pricing.py", "    return unit_price * quantity", "    return unit_price")   # ignores the quantity

    def test_a_regression_is_named_blocks_promotion_and_the_correction_is_bounded(self):
        unusable = "I cannot do that."
        self.install(self.BREAKS_TOTALS + ADDS_A_TEST, unusable, unusable)
        run = self.finished("Fix the cart total so a cart line is priced from the unit price")
        self.assertEqual(run["status"], "completed", run)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "failed")
        self.assertTrue(view["tests"]["regressions"], "the tests that passed before and fail now are named")
        self.assertTrue(any("test_cart" in t or "test_orders" in t or "test_pricing" in t for t in view["tests"]["regressions"]))
        self.assertIn("AssertionError", view["tests"]["output_tail"], "the real failure output is kept")
        self.assertFalse(view["promotion"]["allowed"])
        self.assertIn("passed before", view["promotion"]["blocked_reason"])
        self.assertEqual(self.decide(run["run_id"], acknowledge_unverified=True).status_code, 409, "no acknowledgement overrides a regression")
        self.assertFalse(self.workspace.exists())
        kinds = [m["kind"] for m in self.messages(run["run_id"])]
        self.assertIn("revision_request", kinds, "the Manager asked the Developer to correct it")
        self.assertEqual(len(self.model.prompts), 3, "the proposal, then the correction and its one repair: bounded")
        self.assertIn("THE PROJECT'S TESTS FAILED", self.model.prompts[1])
        self.assertTrue(any(a["outcome"] in ("rejected", "malformed") for a in view["attempts"]))

    def test_a_correction_that_fixes_the_failure_is_tested_again_and_then_promotable(self):
        fix = block("shop/pricing.py", "    return unit_price", "    return round(unit_price * quantity, 2)")
        self.install(self.BREAKS_TOTALS + ADDS_A_TEST, fix)
        run = self.finished("Fix the cart total so a cart line is priced from the unit price")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])
        self.assertEqual(view["tests"]["regressions"], [])
        self.assertTrue(any("after the test failure" in c for c in view["corrections"]), view["corrections"])
        self.assertEqual(view["implementation"], "complete")
        self.assertTrue(view["promotion"]["allowed"])
        actions = [e["action"] for e in self.get(f"/runs/{run['run_id']}").json()["events"]]
        self.assertTrue(any("Revise files after test failure" in a for a in actions))
        self.assertTrue(any("Re-run the tests after the revision" in a for a in actions))


class FailingTestEvidenceTests(ModelCase):
    """P2: the model's first prompt carries the real output of the project's failing tests, only when there are some, and it changes no verdict."""

    FAILING_ROUNDING_TEST = True
    MARK = "FAIL right now"

    def test_the_first_prompt_shows_the_real_failure_of_the_unchanged_project(self):
        self.install(ROUNDING_FIX)
        run = self.finished(ROUNDING_REQUEST)
        first = self.model.prompts[0]
        self.assertIn(self.MARK, first)
        self.assertIn("test_discount_is_rounded_to_cents", first)
        self.assertIn("16.9915", first, "the real assertion output is in the prompt (the value the code returns appears nowhere but in the test output)")
        self.assertIn("AssertionError", first)
        self.assertLess(first.index("Other files in the project"), first.index(self.MARK))
        self.assertEqual(len(self.model.prompts), 1)
        self.assertEqual(self.engineering(run["run_id"])["tests"]["state"], "passed", "the evidence only informs the model: the verdict still comes from the Tester")
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertEqual(len(record["baseline_failing"]), 1)
        events = [e["action"] for e in self.get(f"/runs/{run['run_id']}").json()["events"]]
        self.assertTrue(any("probe_tests" in e for e in events), events)   # Safety was asked, as for the Tester's run

    def test_no_usable_runner_means_no_evidence_and_no_error(self):
        class Unavailable:
            def available(self):
                return False, "no runner for this test"
        self.install(ROUNDING_FIX)
        with mock.patch("aether.engineering.engineering_test_runner", return_value=Unavailable()):
            run = self.finished(ROUNDING_REQUEST)
        self.assertNotIn(self.MARK, self.model.prompts[0])
        self.assertEqual(self.engineering(run["run_id"])["implementation"], "complete")


class PassingProjectPromptTests(ModelCase):
    """P2: a project whose tests pass gets no failing-test section, and the prompt is exactly what build_prompt gives without evidence."""

    def test_a_project_whose_tests_pass_gets_the_same_prompt_as_before(self):
        self.install(block("shop/pricing.py", '    """Price of one cart line."""', '    """Price of a single cart line."""'))
        self.finished("Fix the docstring of line_total in shop/pricing.py so it says a single cart line")
        prompt = self.model.prompts[0]
        self.assertNotIn("FAIL right now", prompt)
        self.assertNotIn("before any change", prompt)

    def test_evidence_is_optional_in_the_prompt_and_dropped_before_the_files_when_space_is_short(self):
        files = {"a.py": "x = 1\n" * 40}
        plain = modification.build_prompt("do it", files, ["a.py"])
        self.assertEqual(plain, modification.build_prompt("do it", files, ["a.py"], evidence=""))
        evidence = modification.failing_tests_section([{"test": "tests.t.T.test_a", "message": "AssertionError: 1 != 2"}])
        self.assertIn("AssertionError: 1 != 2", evidence)
        self.assertEqual(modification.failing_tests_section([]), "")
        roomy = modification.fit_prompt("do it", files, ["a.py"], None, "", "Files", modification.REJECTED, 4000, 100, evidence)
        self.assertIn(evidence, roomy[0])
        tight_budget = modification.estimate_tokens(plain) + 105   # the files fit, the evidence does not
        tight = modification.fit_prompt("do it", files, ["a.py"], None, "", "Files", modification.REJECTED, tight_budget, 100, evidence)
        self.assertIsNotNone(tight, "the files win over the evidence")
        self.assertNotIn(evidence, tight[0])
        self.assertEqual(modification.fit_prompt("do it", files, ["a.py"], None, "", "Files", modification.REJECTED, 20, 10, evidence), None)


class NewFailingTestFeedbackTests(ModelCase):
    """Item 3: a failing test that the change itself added is not described to the model as one that "passed before"; it still blocks exactly like a regression."""

    WRONG_TEST = block("tests/test_rounding_added.py", "", "import unittest\n\nfrom shop.pricing import apply_discount\n\n\nclass AddedRoundingTests(unittest.TestCase):\n"
                       "    def test_discount_is_rounded(self):\n        self.assertEqual(apply_discount(19.99, 15), 16.99)\n")   # fails until the code rounds
    DOC_ONLY = block("shop/pricing.py", '    """Price of one cart line."""', '    """Price of a single cart line."""')   # does not fix the rounding

    def test_compare_runs_separates_tests_the_change_added_and_keeps_them_as_regressions(self):
        from aether.engineering import compare_runs
        from aether.tester import TestCaseResult, TestReport
        before = TestReport("passed", "", tests=[TestCaseResult("t.A.test_old", "passed"), TestCaseResult("t.A.test_not_run", "unexecuted")])
        after = TestReport("failed", "", tests=[TestCaseResult("t.A.test_old", "failed", "AssertionError: 1 != 2"), TestCaseResult("t.A.test_not_run", "failed"),
                                                TestCaseResult("t.B.test_added", "failed", "AssertionError: 3 != 4")])
        comparison = compare_runs(before, after, ["x.py"], existing_ids=["t.A.test_old", "t.A.test_not_run"])
        self.assertEqual(comparison["regressions"], ["t.A.test_not_run", "t.A.test_old", "t.B.test_added"], "every failure that was not failing before still counts, as before")
        self.assertEqual(comparison["new_failing"], ["t.B.test_added"], "a test that existed in the snapshot but did not run is not new")
        self.assertEqual(compare_runs(before, after, ["x.py"])["regressions"], comparison["regressions"], "the blocking list does not depend on the new argument")

    def test_the_model_is_told_its_added_test_fails_and_a_fix_is_accepted(self):
        self.install(self.DOC_ONLY + self.WRONG_TEST, ROUNDING_FIX)
        run = self.finished(ROUNDING_REQUEST)
        self.assertEqual(len(self.model.prompts), 2, "the proposal and one test-driven correction")
        correction = self.model.prompts[1]
        self.assertIn("THE TEST(S) YOUR CHANGE ADDED FAIL", correction)
        self.assertIn("test_discount_is_rounded", correction)
        self.assertNotIn("the same tests passed before it", correction, "that would be false: the test did not exist before")
        self.assertIn("16.9915", correction, "the real failure output reaches the model")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])

    def test_an_added_test_that_still_fails_blocks_promotion_exactly_like_a_regression(self):
        still_no_rounding = block("shop/pricing.py", '    """Price of a single cart line."""', '    """Price of a single line of the cart."""')   # a valid correction that fixes nothing
        self.install(self.DOC_ONLY + self.WRONG_TEST, still_no_rounding)
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "still bounded: one correction")
        self.assertEqual(view["tests"]["state"], "failed", view["tests"])
        self.assertIn("test_rounding_added.AddedRoundingTests.test_discount_is_rounded", view["tests"]["regressions"])
        self.assertFalse(view["promotion"]["allowed"], view["promotion"])
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertIn("test_rounding_added.AddedRoundingTests.test_discount_is_rounded", record["tests"]["comparison"]["new_failing"])
        self.assertEqual(tree_hash(self.project), self.original_hash)


class TestRequirementTests(ModelCase):
    """P3: a feature or a bug fix that adds no test is sent back once; a pure refactor and the diagnosis of a failing test are exempt."""

    NEW_TEST = block("tests/test_pricing_docs.py", "", "import unittest\n\nfrom shop.pricing import line_total\n\n\nclass LineTotalTests(unittest.TestCase):\n    def test_a_line_is_priced(self):\n        self.assertEqual(line_total(2.0, 3), 6.0)\n")
    FEATURE = "Add a flat_fee helper to shop/pricing.py that returns the fee for an order"
    ADD_HELPER = block("shop/pricing.py", "def apply_discount(total, percent):", "def flat_fee(order_total):\n    return 2.5\n\n\ndef apply_discount(total, percent):")

    def rules(self, view):
        return [(f["rule"], f["severity"]) for f in view["review"]["findings"]]

    def test_a_feature_without_a_test_is_sent_back_once_and_the_test_is_added(self):
        self.install(self.ADD_HELPER, self.NEW_TEST)
        run = self.finished(self.FEATURE)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "the proposal and exactly one correction")
        self.assertIn("adds or updates no test", self.model.prompts[1])
        self.assertIn("tests/test_pricing_docs.py", [c["path"] for c in view["changes"]])
        self.assertNotIn(("no-test-added", "major"), self.rules(view), "the correction cleared it")

    def test_a_feature_that_stays_without_a_test_keeps_the_open_major_finding_and_is_not_hidden(self):
        again = block("shop/pricing.py", "def flat_fee(order_total):\n    return 2.5", "def flat_fee(order_total):\n    return 2.50")
        self.install(self.ADD_HELPER, again)
        run = self.finished(self.FEATURE)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "one correction only")
        self.assertIn(("no-test-added", "major"), self.rules(view))
        self.assertGreaterEqual(view["review"]["blocking"], 1)

    def test_a_pure_refactor_needs_no_test(self):
        self.install(block("shop/pricing.py", "    return total - total * percent / 100", "    discount = total * percent / 100\n    return total - discount"))
        run = self.finished("Refactor apply_discount in shop/pricing.py to use a named local variable")
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 1, "no correction")
        self.assertIn(("no-test-added", "minor"), self.rules(view))
        self.assertEqual(view["review"]["blocking"], 0)

    def test_diagnosing_a_failing_test_needs_no_new_test(self):
        # the request is about an existing failing test (see StillFailingTargetTests): the existing test is the evidence
        self.assertEqual(modification.test_expectation("The test test_discount_is_rounded_to_cents is failing: fix apply_discount", []), "exempt:test-diagnosis")
        self.assertEqual(modification.test_expectation("Fix apply_discount rounding", ["tests.test_pricing.RoundingTests.test_discount_is_rounded_to_cents"]), "exempt:test-diagnosis")

    def test_the_classification_of_requests(self):
        expect = modification.test_expectation
        self.assertEqual(expect("Add a bulk discount to the cart"), "required")
        self.assertEqual(expect("Fix the bug: totals are wrong for empty carts"), "required")
        self.assertEqual(expect("Refactor the cart module"), "exempt:refactor")
        self.assertEqual(expect("Rename line_total to price_of_line and tidy the module"), "exempt:refactor")
        self.assertEqual(expect("Refactor the cart and add a discount feature"), "required", "a refactor that also asks for behaviour is not exempt")
        self.assertEqual(expect("Why do the tests fail in test_cart?"), "exempt:test-diagnosis")
        self.assertEqual(expect("Look at pricing"), "advisory")


class StillFailingTargetTests(ModelCase):
    """C2: the request is about a test that already failed. A change that leaves it failing is handed back once; an unrelated old failure is not."""

    FAILING_ROUNDING_TEST = True
    HARMLESS = block("shop/pricing.py", '    """Price of one cart line."""', '    """Price of a single cart line."""')   # valid edit that does not fix the rounding
    REQUEST = "The test test_discount_is_rounded_to_cents is failing: apply_discount must round to cents. Fix the code."

    def test_a_change_that_leaves_the_requested_test_failing_is_corrected_once_with_the_failure_in_the_prompt(self):
        self.install(self.HARMLESS, ROUNDING_FIX)
        run = self.finished(self.REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "the proposal and exactly one correction")
        self.assertIn("STILL FAIL", self.model.prompts[1])
        self.assertIn("did not fix them", self.model.prompts[1])
        self.assertIn("test_discount_is_rounded_to_cents", self.model.prompts[1])
        self.assertIn("16.9915", self.model.prompts[1], "the real assertion output reaches the model (the value the code returns appears nowhere but in the test output)")
        self.assertIn("AssertionError", self.model.prompts[1])
        self.assertNotIn("passed before it", self.model.prompts[1], "the old wording would be false here")
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])
        self.assertTrue(any("test_discount_is_rounded_to_cents" in t for t in view["tests"]["fixed"]), view["tests"])
        reasons = [m["payload"].get("reason", "") for m in self.messages(run["run_id"]) if m["kind"] == "revision_request"]
        self.assertTrue(any("still fail" in r for r in reasons), reasons)

    def test_the_correction_is_bounded_and_a_failure_that_stays_is_not_hidden(self):
        again = block("shop/pricing.py", '    """Price of a single cart line."""', '    """Price of one line of a cart."""')   # a second valid edit that still does not fix the rounding
        self.install(self.HARMLESS, again)
        run = self.finished(self.REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "one correction only")
        self.assertEqual(view["tests"]["state"], "failed")
        self.assertEqual(view["tests"]["fixed"], [])
        self.assertTrue(view["tests"]["preexisting"] or view["tests"]["state"] == "failed")
        self.assertFalse(view["promotion"]["allowed"] and not view["promotion"]["needs_acknowledgement"], "an unfixed target test never promotes silently")

    def test_an_old_failure_the_request_is_not_about_does_not_trigger_a_correction(self):
        self.install(block("shop/orders.py", '"""Placing orders."""', '"""Placing orders (an order is a cart that is not empty)."""'))   # valid edit, breaks nothing
        run = self.finished("Add an ok flag to the result of place_order in shop/orders.py")
        view = self.engineering(run["run_id"])
        self.assertNotIn("----- tests/test_pricing.py -----", self.model.prompts[0], "precondition: the failing test's file was not shown to the model")
        self.assertEqual(len(self.model.prompts), 1, "no correction for an unrelated old failure")
        self.assertEqual(view["tests"]["regressions"], [])
        self.assertEqual([c["path"] for c in view["changes"]], ["shop/orders.py"])
        kinds = [m["kind"] for m in self.messages(run["run_id"])]
        self.assertNotIn("revision_request", kinds)


class ReviewCorrectionTests(ModelCase):
    """D: an independent review finding goes back to the Developer, which corrects it; the correction is reviewed again."""

    BARE = block("shop/orders.py", '    return {"lines": len(cart.lines), "total": cart.total()}',
                 '    return {"lines": len(cart.lines), "total": cart.total()}\n\n\ndef quantity_from_text(text):\n    """Read a quantity typed by a customer; 1 when it is not a number."""\n'
                 '    try:\n        return max(1, int(text))\n    except:\n        return 1')
    FIXED = block("shop/orders.py", "    except:\n        return 1", "    except ValueError:\n        return 1")

    def test_the_reviewer_finds_the_new_bare_except_and_the_developer_corrects_it(self):
        self.install(self.BARE + ADDS_A_TEST, self.FIXED)
        run = self.finished("Add a helper to read the quantity a customer typed for an order")
        self.assertEqual(run["status"], "completed", run)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["review"]["state"], "passed", view["review"])
        self.assertTrue(any("revised by the code model after the review" in c for c in view["corrections"]), view["corrections"])
        self.assertIn("+    except ValueError:", view["diff"])
        self.assertNotIn("+    except:", view["diff"])
        kinds = [m["kind"] for m in self.messages(run["run_id"])]
        self.assertIn("revision_request", kinds)
        self.assertIn("revision_result", kinds)
        self.assertIn("quantity_from_text", self.model.prompts[1], "the correction was asked from the current copy")
        self.assertIn("bare_except", self.model.prompts[1], "with the Reviewer's actual finding")

    def test_an_uncorrectable_finding_reverts_the_file_and_nothing_bad_is_left(self):
        self.install(self.BARE, "no edit blocks", "still none")
        run = self.finished("Add a helper to read the quantity a customer typed for an order")
        view = self.engineering(run["run_id"])
        self.assertIn(view["implementation"], ("reverted", "no_changes"))
        self.assertNotIn("except:", view["diff"])
        self.assertFalse(view["promotion"]["allowed"])


class StubAndWeakeningTests(ModelCase):
    """The Reviewer's checks that no test can pass for: placeholders, weakened tests, dependency files, added secrets, broken imports."""

    def review_of(self, answer, requirement="Add a total method that includes tax to the cart"):
        self.install(answer, "no edit blocks", "none again")
        run = self.finished(requirement)
        return run, self.engineering(run["run_id"])

    def test_a_placeholder_body_is_a_blocking_finding(self):
        run, view = self.review_of(block("shop/cart.py", "    def total(self):", "    def total_with_tax(self, rate):\n        pass\n\n    def total(self):"))
        self.assertTrue(any("stub-implementation" in c for c in view["corrections"]), view["corrections"])   # found, sent back, and (the model unable to fix it) reverted
        self.assertNotIn("total_with_tax", view["diff"])
        self.assertFalse(view["promotion"]["allowed"])

    def test_weakening_an_existing_test_is_a_blocking_finding(self):
        self.install(block("tests/test_cart.py", "        self.assertEqual(cart.total(), 16.0)", "        self.assertTrue(cart.total())"), "no", "no")
        run = self.finished("Fix the cart total test so it passes")
        view = self.engineering(run["run_id"])
        self.assertTrue(any("test-weakened" in c for c in view["corrections"]), view["corrections"])
        self.assertNotIn("assertTrue(cart.total())", view["diff"], "the weakened test did not survive")

    def test_an_import_of_a_name_that_does_not_exist_is_a_blocking_finding(self):
        self.install(block("shop/cart.py", "from shop.pricing import line_total", "from shop.pricing import line_total, tax_for"), "no", "no")
        run = self.finished("Add tax to the cart total")
        view = self.engineering(run["run_id"])
        self.assertTrue(view["attempts"] and view["attempts"][0]["outcome"] == "rejected", "the import check refused it before it was even copied")
        self.assertIn("tax_for", " ".join(view["attempts"][0]["problems"]))
        self.assertEqual(view["implementation"], "refused")


class RefusalTests(ModelCase):
    """E: what cannot be done safely is refused honestly, with the reasons on record and nothing changed."""

    def refused_view(self, requirement, *answers, ready=(True, "")):
        self.install(*answers, ready=ready)
        run = self.finished(requirement)
        self.assertEqual(run["status"], "failed")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["phase"], "refused")
        self.assertEqual(view["implementation"], "refused")
        self.assertEqual(view["changes"], [])
        self.assertFalse(view["promotion"]["allowed"])
        self.assertFalse(self.workspace.exists())
        self.assertEqual(tree_hash(self.project), self.original_hash)
        return run, view

    def test_a_dependency_file_is_never_changed(self):
        edit = block("requirements.txt", "# no third-party packages", "pandas==2.2.0")
        run, view = self.refused_view("Add a function that reads prices from a CSV file for the cart", edit, edit)
        problems = " ".join(p for a in view["attempts"] for p in a["problems"])
        self.assertIn("dependency, build or CI file", problems)
        self.assertEqual(len(view["attempts"]), 2, "one answer and one repair, then it stops")
        self.assertIn("could not be used", " ".join(view["unresolved"]))

    def test_a_request_that_resembles_nothing_in_the_project_is_refused_without_asking_the_model(self):
        run, view = self.refused_view("Add Kubernetes autoscaling and a blue green rollout pipeline", "never asked")
        self.assertEqual(self.model.prompts, [])
        self.assertIn("Nothing in the project resembles the request", " ".join(view["unresolved"] + view["statements"]))

    def test_no_model_means_nothing_is_attempted(self):
        run, view = self.refused_view("Add a bulk discount to the cart lines", ready=(False, "the model qwen2.5-coder:3b is not installed"))
        self.assertEqual(self.model.prompts, [])
        self.assertIn("not installed", " ".join(view["unresolved"] + view["statements"]))

    def test_a_path_outside_the_project_and_an_unsafe_edit_are_refused(self):
        evil = block("../outside.py", "", "print('x')") + block("shop/pricing.py", "return unit_price * quantity", "return 0")
        run, view = self.refused_view("Add a bulk discount to the cart line pricing", evil, evil)
        self.assertIn("not a safe relative path", " ".join(p for a in view["attempts"] for p in a["problems"]))

    def test_an_added_secret_is_refused(self):
        leak = block("shop/pricing.py", "def apply_discount(total, percent):", 'API_KEY = "AKIAIOSFODNN7EXAMPLE"\n\n\ndef apply_discount(total, percent):')
        run, view = self.refused_view("Add a discount service key to the pricing helpers", leak, leak)
        self.assertIn("secret", " ".join(p for a in view["attempts"] for p in a["problems"]))

    def test_a_syntax_error_is_sent_back_once_and_then_refused(self):
        broken = block("shop/pricing.py", "    return unit_price * quantity", "    return (unit_price * ")
        run, view = self.refused_view("Fix the line total in the pricing helpers", broken, broken)
        self.assertIn("syntax error", " ".join(p for a in view["attempts"] for p in a["problems"]))

    def test_a_search_text_that_matches_nothing_is_sent_back_with_the_closest_line(self):
        wrong = block("shop/pricing.py", "    return unit_price * qty", "    return unit_price * quantity * 1")
        right = ROUNDING_FIX
        self.install(wrong, right)
        run = self.finished(ROUNDING_REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["attempts"][0]["outcome"], "rejected")
        self.assertIn("closest line", view["attempts"][0]["problems"][0])
        self.assertEqual(view["attempts"][1]["outcome"], "accepted", "the second answer, given the exact reason, was used")
        self.assertIn("does not match the file", self.model.prompts[1])


class LaterTasksBuildOnEarlierOnes(ModelCase):
    """Audit: a second task must start from the project as it is NOW (the promoted workspace), not from the first snapshot, or its promotion conflicts."""

    def test_a_second_task_sees_and_extends_what_the_first_promoted(self):
        self.install(BULK_ANSWER)
        first = self.finished(BULK_REQUEST)["run_id"]
        self.assertEqual(self.decide(first).status_code, 200)
        tier = (block("shop/pricing.py", "BULK_PERCENT = 10", "BULK_PERCENT = 10\nLARGE_THRESHOLD = 50\nLARGE_PERCENT = 20")
                + block("shop/pricing.py", "    if quantity >= BULK_THRESHOLD:\n        return apply_discount(total, BULK_PERCENT)",
                        "    if quantity >= LARGE_THRESHOLD:\n        return apply_discount(total, LARGE_PERCENT)\n    if quantity >= BULK_THRESHOLD:\n        return apply_discount(total, BULK_PERCENT)")
                + block("tests/test_large_discount.py", "", 'import unittest\n\nfrom shop.cart import Cart\n\n\nclass LargeDiscountTests(unittest.TestCase):\n    def test_fifty_units_get_twenty_percent_off(self):\n'
                        '        cart = Cart()\n        cart.add("pen", 2.0, 50)\n        self.assertEqual(cart.total(), 80.0)\n'))
        self.install(tier)
        second = self.finished("Add a second bulk discount tier: lines with 50 or more units get 20% off")
        view = self.engineering(second["run_id"])
        self.assertEqual(view["implementation"], "complete", view)
        self.assertIn("bulk_line_total", self.model.prompts[0], "the model was shown the promoted file, not the old snapshot")
        self.assertIn("+LARGE_THRESHOLD = 50", view["diff"])
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])
        self.assertIn("test_ten_units_get_ten_percent_off", view["tests"]["output_tail"], "the first task's promoted tests ran too")
        self.assertTrue(view["promotion"]["allowed"])
        self.assertEqual(self.decide(second["run_id"]).status_code, 200)
        text = (self.workspace / "shop" / "pricing.py").read_text(encoding="utf-8")
        self.assertIn("LARGE_THRESHOLD = 50", text)
        self.assertIn("BULK_THRESHOLD = 10", text, "the first task's work is still there")
        self.assertEqual(self.rollback(first).status_code, 409, "the first task cannot be rolled back over the second one's changes")
        self.assertEqual(tree_hash(self.project), self.original_hash)


class GenerationReliabilityTests(ModelCase):
    """Mission 2.9.1: what the pipeline does with the ways a weak model really fails (seen with llama3.2:1b), with strict validation kept as it was."""

    def attempts(self, *answers, request=ROUNDING_REQUEST, budget=None):
        self.install(*answers)
        self.model.budget = budget
        run = self.finished(request)
        return run, self.engineering(run["run_id"])

    def test_a_truncated_answer_is_kept_as_evidence_never_applied_and_asked_again_shortly(self):
        partial = block("shop/pricing.py", "    return total - total * percent / 100", "    return round(total - total * percent / 100, 2)")[:-20]   # cut off before the closing marker
        run, view = self.attempts(ProviderTruncated("The answer was cut off at 1500 tokens.", partial=partial), ROUNDING_FIX)
        first, second = view["attempts"][0], view["attempts"][1]
        self.assertEqual((first["outcome"], second["outcome"]), ("truncated", "accepted"))
        self.assertIn("not applied", first["problems"][0])
        self.assertIn("return round(", first["excerpt"], "the incomplete text is kept, bounded, as evidence")
        self.assertIn("cut off", self.model.prompts[1])
        self.assertNotIn("return round(", self.model.prompts[1], "the truncated text is not fed back")
        self.assertEqual(view["implementation"], "complete")

    def test_a_truncated_answer_twice_is_a_refusal_with_both_attempts_on_record(self):
        cut = ProviderTruncated("The answer was cut off at 1500 tokens.", partial="FILE: shop/pricing.py\n<<<<<<< SEARCH\n")
        run, view = self.attempts(cut, cut)
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["truncated", "truncated"])
        self.assertEqual((view["phase"], view["changes"]), ("refused", []))
        self.assertEqual(tree_hash(self.project), self.original_hash)

    def test_a_malformed_answer_is_not_fed_back_and_the_format_is_restated(self):
        junk = "I will help.\n" + "rambling " * 600 + "\n<<<<<<< SEARCH\nx\n"
        run, view = self.attempts(junk, ROUNDING_FIX + ADDS_A_TEST)
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["malformed", "accepted"])
        self.assertNotIn("rambling", self.model.prompts[1], "a long malformed answer is never sent back")
        self.assertIn("Start every block with its own FILE: line", self.model.prompts[1])
        self.assertLessEqual(len(view["attempts"][0]["excerpt"]), modification.MAX_EXCERPT + 80)
        self.assertIn("omitted", view["attempts"][0]["excerpt"])

    def test_a_rejected_answer_is_fed_back_only_up_to_a_bound(self):
        long_valid = block("shop/pricing.py", "    return unit_price * qty", "    return 0\n" + "# padding\n" * 600)
        run, view = self.attempts(long_valid, ROUNDING_FIX)
        self.assertEqual(view["attempts"][0]["outcome"], "rejected")
        self.assertLess(self.model.prompts[1].count("# padding"), 140, "at most MAX_PREVIOUS characters of the old answer are repeated")

    def test_an_invented_path_and_a_file_that_was_not_shown_are_named(self):
        invented = block("shop/discounts.py", "    return total", "    return 0")
        unseen = block("shop/orders.py", '        raise ValueError("empty cart")', '        raise ValueError("no items")')
        run, view = self.attempts(invented + unseen, invented + unseen)
        problems = " ".join(p for a in view["attempts"] for p in a["problems"])
        self.assertIn("shop/discounts.py does not exist in the project", problems)
        self.assertIn("may not be invented", problems)
        self.assertIn("shop/orders.py was not shown to you", problems)
        self.assertEqual(view["phase"], "refused")

    def test_an_incomplete_or_partly_wrong_answer_changes_nothing_at_all(self):
        good = block("shop/pricing.py", "    return total - total * percent / 100", "    return round(total - total * percent / 100, 2)")
        run, view = self.attempts(good + "FILE: shop/cart.py\n<<<<<<< SEARCH\n    def total(self):\n", good + "FILE: shop/cart.py\n<<<<<<< SEARCH\n    def total(self):\n")
        self.assertEqual(view["phase"], "refused")
        self.assertIn("never closed", view["attempts"][0]["problems"][0])
        self.assertEqual(view["changes"], [])
        mismatch = good + block("shop/cart.py", "    def nothing_like_this(self):", "    def x(self):")
        run, view = self.attempts(mismatch, mismatch)
        self.assertEqual((view["phase"], view["changes"]), ("refused", []), "one block that does not match means the block that did match is not applied either")
        self.assertFalse(self.workspace.exists())

    def test_secrets_in_an_answer_are_never_kept_as_evidence(self):
        leaked = "Here is the key AKIAIOSFODNN7EXAMPLE and no edit blocks."
        run, view = self.attempts(leaked, leaked)
        self.assertEqual(view["attempts"][0]["outcome"], "malformed")
        self.assertNotIn("AKIA", view["attempts"][0]["excerpt"])
        self.assertIn("withheld", view["attempts"][0]["excerpt"])

    def test_the_prompt_is_sized_to_the_models_budget_and_says_what_it_could_not_send(self):
        run, view = self.attempts(ROUNDING_FIX, budget=900)
        prompt = self.model.prompts[0]
        self.assertLessEqual(len(prompt) / 3.2, 900 - 400, "fits the budget left after the instructions")
        self.assertEqual(view["attempts"][0]["outcome"], "accepted")
        run, view = self.attempts("never sent", budget=420)
        self.assertEqual(view["attempts"][0]["outcome"], "model_error")
        self.assertIn("do not fit", view["attempts"][0]["problems"][0])
        self.assertEqual(self.model.prompts, [], "nothing was sent")

    def test_the_provider_keeps_what_a_truncated_answer_contained(self):
        provider = OllamaProvider(post=lambda url, payload, total: {"message": {"content": "FILE: a.py\n<<<<<<< SEARCH"}, "done_reason": "length"},
                                  list_models=lambda: {"llama3.2:1b"}, free_ram=lambda: 8.0, loaded_models=lambda: set())
        with self.assertRaises(ProviderTruncated) as caught:
            provider.complete("s", "p")
        self.assertEqual(caught.exception.partial, "FILE: a.py\n<<<<<<< SEARCH")
        self.assertIn("cut off", str(caught.exception))


class MessageToExecutionTests(ModelCase):
    """Audit: a message posted in the project's room really starts the intended orchestration, and the rooms, the run and the Studio's data show ONE execution."""

    def test_a_posted_request_becomes_a_real_engineering_run_seen_everywhere(self):
        self.install(BULK_ANSWER)
        posted = self.client.post(f"{API}/projects/{self.project_id}/messages", json={"text": BULK_REQUEST, "room": "general"}, headers=HEADERS)
        self.assertEqual(posted.status_code, 201, posted.text)
        self.wait_jobs()
        body = posted.json()
        self.assertEqual(body["reply"]["status"], "started", body["reply"])
        run_id = body["run_id"]
        run = self.get(f"/runs/{run_id}").json()
        self.assertEqual((run["status"], run["analysis"]["capability"]["route"]), ("awaiting_approval", "modify"))
        self.assertEqual(self.model.prompts, [], "nothing is built before the person approves at Checkpoint A")
        done = self.approve(run_id)
        self.assertEqual(done["status"], "completed")
        # the Studio draws agent_states, handoffs and events of this run: they agree with the project's rooms
        states = {s["name"]: s["state"] for s in done["agent_states"] if s["in_run"]}
        self.assertEqual({k: states[k] for k in ("Developer", "Reviewer", "Tester")}, {"Developer": "completed", "Reviewer": "completed", "Tester": "completed"})
        feed = self.get(f"/projects/{self.project_id}/conversation?room=general").json()["items"]
        in_feed = {(i["sender"], i["kind"]) for i in feed if i["run_id"] == run_id and i["source"] == "agent"}
        stored = {(m["sender"], m["kind"]) for m in done["messages"]}
        self.assertEqual(in_feed, stored, "the rooms show exactly the messages the run stored")
        development = self.get(f"/projects/{self.project_id}/conversation?room=development").json()["items"]
        self.assertTrue(any(i["sender"] == "Developer" and i["run_id"] == run_id for i in development))
        testing = self.get(f"/projects/{self.project_id}/conversation?room=testing").json()["items"]
        self.assertTrue(any(i["sender"] == "Tester" and i["run_id"] == run_id for i in testing))

    def test_two_executions_in_one_project_stay_separate_in_the_rooms(self):
        self.install(BULK_ANSWER)
        first = self.finished(BULK_REQUEST)["run_id"]
        self.install(ROUNDING_FIX)
        second = self.finished(ROUNDING_REQUEST)["run_id"]
        feed = self.get(f"/projects/{self.project_id}/conversation?room=development").json()["items"]
        by_run = {r: {i["sender"] for i in feed if i["run_id"] == r and i["source"] == "agent"} for r in (first, second)}
        self.assertTrue(all("Developer" in senders for senders in by_run.values()), by_run)
        sequences = {i["run_id"]: i["task_sequence"] for i in feed if i["run_id"]}
        self.assertEqual(sorted(sequences.values()), [1, 2])

    def test_a_failed_execution_is_shown_as_failed_with_the_rest_not_reached(self):
        self.install(block("requirements.txt", "# no third-party packages", "pandas==2.2.0"), block("requirements.txt", "# no third-party packages", "pandas==2.2.0"))
        run = self.finished("Add a function that reads prices from a CSV file for the cart")
        self.assertEqual(run["status"], "failed")
        states = {s["name"]: s["state"] for s in run["agent_states"] if s["in_run"]}
        self.assertEqual(states["Developer"], "failed")
        self.assertEqual(states["Reviewer"], "skipped", states)
        self.assertEqual(states["Tester"], "skipped", states)
        self.assertTrue(any(e["status"] == "failed" for e in run["events"] if e["agent"] == "Developer"))


class ModificationUnitTests(unittest.TestCase):
    def test_the_answer_format_is_parsed_exactly(self):
        answer = "NOTE: small change\n```\n" + block("a.py", "x = 1", "x = 2") + block("tests/t.py", "", "import unittest\n") + "```\n"
        proposal = modification.parse_proposal(answer)
        self.assertEqual(proposal.problems, [])
        self.assertEqual([(e.path, e.search, e.replace) for e in proposal.edits], [("a.py", "x = 1", "x = 2"), ("tests/t.py", "", "import unittest\n")])
        self.assertEqual(proposal.note, "small change")

    def test_a_malformed_answer_is_reported_not_guessed(self):
        self.assertTrue(modification.parse_proposal("just prose").problems)
        self.assertTrue(modification.parse_proposal("FILE: a.py\n<<<<<<< SEARCH\nx\n=======\ny\n").problems)
        self.assertTrue(modification.parse_proposal("<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n").problems)

    def test_a_search_must_match_exactly_one_place(self):
        base = {"a.py": "x = 1\nx = 1\ny = 2\n"}
        twice = modification.apply_edits(base, [modification.Edit("a.py", "x = 1", "x = 3")], {"a.py"})
        self.assertIn("appears 2 times", twice.problems[0])
        once = modification.apply_edits(base, [modification.Edit("a.py", "y = 2", "y = 3")], {"a.py"})
        self.assertEqual((once.problems, once.texts["a.py"]), ([], "x = 1\nx = 1\ny = 3\n"))
        trailing = modification.apply_edits({"a.py": "y = 2   \nz = 1\n"}, [modification.Edit("a.py", "y = 2", "y = 3")], {"a.py"})
        self.assertEqual(trailing.problems, [])

    def test_crlf_files_keep_their_line_endings(self):
        applied = modification.apply_edits({"a.py": "def f():\r\n    return 1\r\n"}, [modification.Edit("a.py", "    return 1", "    return 2")], {"a.py"})
        self.assertEqual(applied.texts["a.py"], "def f():\r\n    return 2\r\n")
        mixed = modification.apply_edits({"a.py": "a = 1\r\nb = 2\n"}, [modification.Edit("a.py", "a = 1", "a = 2")], {"a.py"})
        self.assertIn("mixes line endings", mixed.problems[0])

    def test_unsafe_and_forbidden_paths(self):
        for path in ("../x.py", "/etc/x.py", "a/../b.py", "C:/x.py", "a\\b.py", ".git/config", ".github/workflows/ci.yml", "node_modules/x.js", "requirements.txt",
                     "pyproject.toml", "Dockerfile", "key.pem", "credentials.json", "image.png", "run.sh"):
            with self.subTest(path=path):
                self.assertIsNotNone(modification.path_problem(path, False))
        for path in ("shop/cart.py", "README.md", "docs/guide.rst", "tests/test_x.py", "secrets.py"):
            with self.subTest(path=path):
                self.assertIsNone(modification.path_problem(path, False))

    def test_an_existing_file_cannot_be_rewritten_whole_and_a_missing_one_cannot_be_edited(self):
        whole = modification.apply_edits({"a.py": "x = 1\n"}, [modification.Edit("a.py", "", "x = 2\n")], {"a.py"})
        self.assertIn("already exists", whole.problems[0])
        missing = modification.apply_edits({}, [modification.Edit("b.py", "x", "y")], set())
        self.assertIn("does not exist", missing.problems[0])

    def test_size_limits(self):
        many = [modification.Edit(f"f{i}.py", "", "x = 1\n") for i in range(modification.MAX_FILES + 1)]
        self.assertTrue(any("at most" in p for p in modification.apply_edits({}, many, set()).problems))
        big = modification.Edit("big.py", "", "x = 1\n" * 600)
        self.assertTrue(any("lines" in p for p in modification.apply_edits({}, [big], set()).problems))

    def test_relevant_files_are_ranked_from_the_request_and_the_code(self):
        texts = {"shop/cart.py": CART, "shop/pricing.py": PRICING, "shop/orders.py": ORDERS, "tests/test_cart.py": TEST_CART, "tests/test_orders.py": TEST_ORDERS}
        picked = modification.select_files(texts, "Fix apply_discount so the cart total is rounded")
        self.assertEqual(picked[0]["path"], "shop/pricing.py", "an exact identifier outranks everything")
        self.assertIn("shop/cart.py", [p["path"] for p in picked])
        self.assertEqual(modification.select_files(texts, "Add Kubernetes autoscaling"), [])

    def test_prompts_are_fitted_by_giving_up_the_least_important_things_first(self):
        files = {"a.py": "x = 1\n" * 4000, "b.py": "y = 2\n" * 4000}
        tree = [f"f{i}.py" for i in range(80)]
        full = modification.fit_prompt("do it", files, tree, None, "", "Files", modification.REJECTED, None, 400)
        self.assertEqual(full[1], ["a.py", "b.py"])
        roomy = modification.fit_prompt("do it", files, tree, ["bad"], "Q" * 5000, "Files", modification.REJECTED, 12000, 400)
        self.assertIn("Previous answer", roomy[0])
        self.assertLessEqual(roomy[0].count("Q"), modification.MAX_PREVIOUS + 40, "the old answer is bounded")
        small = modification.fit_prompt("do it", files, tree, ["bad"], "Q" * 5000, "Files", modification.REJECTED, 2500, 400)
        self.assertNotIn("Previous answer", small[0], "the old answer is given up before any file text")
        self.assertIn("(file truncated)", small[0])
        self.assertLessEqual(len(small[0]) / 3.2, 2100)
        self.assertIsNone(modification.fit_prompt("do it", files, tree, None, "", "Files", modification.REJECTED, 450, 400))

    def test_diagnostic_excerpts_are_bounded_and_withhold_secrets(self):
        self.assertEqual(modification.diagnostic_excerpt("short"), "short")
        self.assertLessEqual(len(modification.diagnostic_excerpt("x" * 50000)), modification.MAX_EXCERPT + 60)
        self.assertIn("withheld", modification.diagnostic_excerpt("token AKIAIOSFODNN7EXAMPLE"))

    def test_stubs_and_weakened_tests_are_detected(self):
        self.assertEqual(modification.stub_functions("def a():\n    return 1\n", "def a():\n    return 1\n\ndef b():\n    pass\n\ndef c():\n    '''doc'''\n    raise NotImplementedError\n"), ["b", "c"])
        self.assertEqual(modification.stub_functions("def a():\n    pass\n", "def a():\n    pass\n"), [], "an old stub is not the change's")
        self.assertEqual(modification.removed_test_lines("x\nself.assertEqual(a, 1)\ny\n", "x\nself.assertTrue(a)\ny\n"), ["self.assertEqual(a, 1)"])
        self.assertEqual(modification.removed_test_lines("x\n", "x\nnew test\n"), [])


if __name__ == "__main__":
    unittest.main()
