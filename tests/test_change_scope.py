"""P4, change-scope enforcement: edits an earlier attempt of the code model made, and the test-driven correction left in place, are checked for need.

After a test-driven correction leaves the tests without a regression, the Tester puts every such leftover source file back to its pre-run version, all
together, in a separate comparison copy (a file map the test runner writes into its own temporary folder), runs the same allow-listed command once more,
and compares the per-test outcomes. Equal outcomes become a MAJOR `unneeded-change` review finding, which blocks promotion. Nothing is ever reverted.

The integration scenarios run the real pipeline (parser, copy, review, the project's own tests in the restricted local runner, the Manager's cycles, the
promotion gate); only the language model is scripted (`ScriptedModel`). The unit tests at the end drive the check itself with a fake runner, to reach the
edge cases (a run that cannot be made, a timeout, a refactor) deterministically.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from test_engineering_model import BULK_ANSWER, BULK_REQUEST, CART, ORDERS, ModelCase, block, tree_hash
    from test_tester import FakeRunner, result as fake_result
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.test_engineering_model import BULK_ANSWER, BULK_REQUEST, CART, ORDERS, ModelCase, block, tree_hash
    from tests.test_tester import FakeRunner, result as fake_result

from aether import engineering
from aether.context import RunStore
from aether.engineering import (
    SCOPE_KEY, TEST_CORRECTION_ACTION, UNNEEDED_RULE, EngineeringReviewer, EngineeringTester, FolderReader, leftover_candidates, load_record, promotion_gate,
    scope_evidence,
)
from aether.sandbox import RestrictedProcessRunner, SandboxUnavailable
from aether.tester import TestCaseResult, TestReport

# Like T05, the files the unrequested edits land in are among the files the model is shown (an edit to an existing file it was not shown is refused outright).
REQUEST = ("The test test_discount_is_rounded_to_cents is failing: apply_discount must round to cents. The cart total in shop/cart.py and place_order in shop/orders.py "
           "use it. Fix the code.")
EXCLUSION_REQUEST = "The test test_discount_is_rounded_to_cents is failing: apply_discount must round to cents. The Cart total in shop/cart.py uses it (see tests/test_cart.py). Fix the code."
INEFFECTIVE = block("shop/pricing.py", "    return total - total * percent / 100", "    return round(total - total * percent / 100, 3)")   # valid, but 16.9915 -> 16.991/16.992, not 16.99
FIX = block("shop/pricing.py", "    return round(total - total * percent / 100, 3)", "    return round(total - total * percent / 100, 2)")   # the test-driven correction
CART_ROUNDING = block("shop/cart.py", "        return sum(line_total(price, qty) for _, price, qty in self.lines)",
                      "        return round(sum(line_total(price, qty) for _, price, qty in self.lines), 1)")   # T05-like: an unrequested rounding no test notices
ORDERS_MESSAGE = block("shop/orders.py", '        raise ValueError("empty cart")', '        raise ValueError("the cart is empty")')   # unrequested; the tests only check the type
EDITED_CART_LINE = "round(sum(line_total(price, qty) for _, price, qty in self.lines), 1)"
FIXED_PRICING_LINE = "round(total - total * percent / 100, 2)"


class ScopeCase(ModelCase):
    FAILING_ROUNDING_TEST = True

    def record(self, run_id):
        return load_record(self.runs, self.project_id, run_id)

    def copy(self, run_id) -> Path:
        return self.runs / "projects" / self.project_id / "engineering" / run_id / "copy"

    def rules(self, view):
        return [(f["severity"], f["rule"], f["path"]) for f in view["review"]["findings"]]


class LeftoverEditTests(ScopeCase):
    """1, 6, 7: a T05-shaped run. The first attempt makes an unrequested edit in shop/cart.py and an ineffective fix in shop/pricing.py; the correction fixes
    pricing.py only, so the cart.py edit is carried along. It is flagged, the flag blocks promotion, and the file is never reverted."""

    def setUp(self):
        super().setUp()
        self.install(INEFFECTIVE + CART_ROUNDING, FIX)
        self.run_ = self.finished(REQUEST)
        self.run_id = self.run_["run_id"]
        self.view = self.engineering(self.run_id)

    def test_the_leftover_edit_is_a_major_finding_in_the_final_review(self):
        self.assertEqual(len(self.model.prompts), 2, "the proposal and the one test-driven correction; the scope check asks the model nothing")
        self.assertEqual(self.view["tests"]["state"], "passed", self.view["tests"])
        self.assertTrue(any("test_discount_is_rounded_to_cents" in t for t in self.view["tests"]["fixed"]))
        self.assertIn(("major", UNNEEDED_RULE, "shop/cart.py"), self.rules(self.view))
        self.assertNotIn(("major", UNNEEDED_RULE, "shop/pricing.py"), self.rules(self.view), "the file the correction changed is not a candidate")
        self.assertEqual(self.view["review"]["state"], "changes_requested")
        finding = next(f for f in self.view["review"]["findings"] if f["rule"] == UNNEEDED_RULE)
        self.assertIn("evidence, not proof", finding["message"])
        self.assertIn("has not reverted", finding["recommendation"])
        scope = self.record(self.run_id)[SCOPE_KEY]
        self.assertEqual(scope["state"], "unneeded")
        self.assertEqual(scope["candidates"], ["shop/cart.py"])
        self.assertEqual(scope["differences"], [])
        self.assertGreaterEqual(scope["compared"], 6, "every test of the project was compared, by outcome")
        actions = [e["action"] for e in self.get(f"/runs/{self.run_id}").json()["events"]]
        self.assertEqual(actions.count("Final review after the change-scope check"), 1)
        issues = [m for m in self.messages(self.run_id) if m["kind"] == "issue" and m["sender"] == "Reviewer" and m["payload"].get("rule") == UNNEEDED_RULE]
        self.assertTrue(issues, "the blocking finding is raised like any other review issue")

    def test_nothing_is_reverted_or_removed(self):
        record = self.record(self.run_id)
        row = next(r for r in record["changes"] if r["path"] == "shop/cart.py")
        self.assertFalse(row["reverted"])
        on_disk = (self.copy(self.run_id) / "shop" / "cart.py").read_bytes()
        self.assertIn(EDITED_CART_LINE, on_disk.decode("utf-8"), "the proposed edit is still in the working copy")
        self.assertEqual(engineering._sha(on_disk), row["after_sha256"], "byte for byte what the Developer recorded")
        self.assertIn(EDITED_CART_LINE, self.view["diff"], "and still shown in the diff for the person to read")
        self.assertFalse(any("cart.py" in c and "reverted" in c for c in self.view["corrections"]), self.view["corrections"])

    def test_the_finding_blocks_promotion_even_with_an_acknowledgement(self):
        self.assertFalse(self.view["promotion"]["allowed"])
        self.assertEqual(self.view["promotion"]["blocked_reason"], "The review has blocking findings.")
        for extra in ({}, {"acknowledge_unverified": True}):
            refused = self.decide(self.run_id, **extra)
            self.assertEqual(refused.status_code, 409, refused.text)
            self.assertEqual(refused.json()["error"]["code"], "promotion_not_allowed")
        self.assertFalse(self.workspace.exists(), "nothing reached the project workspace")
        self.assertEqual(tree_hash(self.project), self.original_hash, "nor the original folder")
        rejected = self.decide(self.run_id, decision="reject", note="not wanted")
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertFalse(self.workspace.exists())

    def test_the_finding_remains_after_a_later_review(self):
        store = RunStore(self.runs)
        context = store.load(self.run_id)
        result = EngineeringReviewer(store).run(context)
        self.assertEqual(result.status, "done", result.detail)
        record = self.record(self.run_id)
        self.assertIn(UNNEEDED_RULE, [f["rule"] for f in record["review"]["findings"] if f["severity"] == "major"])
        self.assertFalse(promotion_gate(record)["allowed"])

    def test_the_gate_blocks_from_the_evidence_even_without_the_finding(self):
        record = self.record(self.run_id)
        record["review"]["findings"] = [f for f in record["review"]["findings"] if f["rule"] != UNNEEDED_RULE]   # as if a review had not seen the evidence
        gate = promotion_gate(record)
        self.assertFalse(gate["allowed"])
        self.assertIn("shop/cart.py", gate["reason"])


class MultipleCandidateTests(ScopeCase):
    """3, 5: two leftover files are restored together in ONE comparison run, in a file map the runner copies into its own folder; the working copy is only read."""

    def test_all_candidates_are_restored_together_in_one_isolated_run(self):
        calls = []
        real = RestrictedProcessRunner.run

        def spy(runner, files, command, limits=engineering.SandboxLimits()):
            entry = {"files": dict(files), "copy_cart": None}
            copy = next(iter(sorted((self.runs / "projects" / self.project_id / "engineering").glob("*/copy"))), None)
            if copy is not None and (copy / "shop" / "cart.py").is_file():
                entry["copy_cart"] = (copy / "shop" / "cart.py").read_text(encoding="utf-8")
                entry["copy_hash"] = tree_hash(copy)
            calls.append(entry)
            files["shop/cart.py"] = b"raise SystemExit('a runner that scribbles on what it was given')\n"   # must not reach the working copy
            return real(runner, entry["files"], command, limits)

        self.install(INEFFECTIVE + CART_ROUNDING + ORDERS_MESSAGE, FIX)
        with mock.patch.object(RestrictedProcessRunner, "run", spy):
            run_id = self.finished(REQUEST)["run_id"]
        view = self.engineering(run_id)
        self.assertIn(("major", UNNEEDED_RULE, "shop/cart.py"), self.rules(view))
        self.assertIn(("major", UNNEEDED_RULE, "shop/orders.py"), self.rules(view))
        self.assertEqual(self.record(run_id)[SCOPE_KEY]["candidates"], ["shop/cart.py", "shop/orders.py"])

        def fixed(entry):
            return FIXED_PRICING_LINE in entry["files"]["shop/pricing.py"].decode("utf-8")
        comparisons = [c for c in calls if fixed(c) and (c["files"]["shop/cart.py"] == CART.encode() or c["files"]["shop/orders.py"] == ORDERS.encode())]
        self.assertEqual(len(comparisons), 1, "exactly one extra run")
        only = comparisons[0]
        self.assertEqual(only["files"]["shop/cart.py"], CART.encode(), "cart.py restored to its pre-run version")
        self.assertEqual(only["files"]["shop/orders.py"], ORDERS.encode(), "and orders.py with it, in the same run")
        self.assertIn(FIXED_PRICING_LINE, only["files"]["shop/pricing.py"].decode("utf-8"), "the corrected file is kept as it is")
        self.assertIn(EDITED_CART_LINE, only["copy_cart"], "while the comparison ran, the working copy still held the edit")
        copy = self.copy(run_id)
        self.assertEqual(tree_hash(copy), only["copy_hash"], "and the comparison changed nothing in it")
        record = self.record(run_id)
        for row in record["changes"]:
            self.assertEqual(engineering._sha((copy / row["path"]).read_bytes()), row["after_sha256"], row["path"])
        engineering._verify_copy(self.runs, record)   # the promotion's own integrity check still passes: the copy is what was reviewed


class LegitimateMultiFileTests(ScopeCase):
    """2, 7: a feature in two source files. The first attempt's pricing.py is wrong, the correction fixes it, and cart.py (left alone by the correction) is needed:
    restoring it changes test outcomes, so there is no finding and promotion still needs, and only needs, the person's explicit decision."""

    FAILING_ROUNDING_TEST = False

    def test_a_needed_leftover_file_is_kept_without_a_finding(self):
        self.install(BULK_ANSWER.replace("BULK_THRESHOLD = 10", "BULK_THRESHOLD = 1"), block("shop/pricing.py", "BULK_THRESHOLD = 1", "BULK_THRESHOLD = 10"))
        run = self.finished(BULK_REQUEST)
        run_id = run["run_id"]
        view = self.engineering(run_id)
        self.assertTrue(any(TEST_CORRECTION_ACTION in c for c in view["corrections"]), "precondition: a test-driven correction happened")
        self.assertEqual(view["tests"]["state"], "passed", view["tests"])
        scope = self.record(run_id)[SCOPE_KEY]
        self.assertEqual(scope["candidates"], ["shop/cart.py"])
        self.assertEqual(scope["state"], "needed", scope)
        self.assertTrue(any("test_ten_units_get_ten_percent_off" in d["test"] for d in scope["differences"]), scope["differences"])
        self.assertNotIn(UNNEEDED_RULE, [f["rule"] for f in view["review"]["findings"]])
        actions = [e["action"] for e in self.get(f"/runs/{run_id}").json()["events"]]
        self.assertNotIn("Final review after the change-scope check", actions, "no finding to add, so no extra review")
        self.assertTrue(view["promotion"]["allowed"])
        self.assertFalse(view["promotion"]["needs_acknowledgement"])
        self.assertFalse(self.workspace.exists(), "completing the run is not an approval")
        promoted = self.decide(run_id)
        self.assertEqual(promoted.status_code, 200, promoted.text)
        self.assertIn("bulk_line_total", (self.workspace / "shop" / "cart.py").read_text(encoding="utf-8"))
        self.assertEqual(tree_hash(self.project), self.original_hash)


class ExclusionTests(ScopeCase):
    """4: a file the change created and an edited test file are never candidates, so no comparison is made and nothing is flagged."""

    def test_created_files_and_test_files_are_not_candidates(self):
        created = block("shop/cents.py", "", '"""Money is kept to whole cents."""\nCENTS = 2\n')
        test_edit = block("tests/test_cart.py", "        self.assertEqual(cart.total(), 16.0)",
                          "        self.assertEqual(cart.total(), 16.0)\n\n    def test_an_empty_cart_totals_nothing(self):\n        self.assertEqual(Cart().total(), 0)")
        self.install(INEFFECTIVE + created + test_edit, FIX)
        run_id = self.finished(EXCLUSION_REQUEST)["run_id"]
        view = self.engineering(run_id)
        record = self.record(run_id)
        self.assertEqual(sorted(r["path"] for r in record["changes"] if not r["reverted"]), ["shop/cents.py", "shop/pricing.py", "tests/test_cart.py"])
        self.assertTrue(any(TEST_CORRECTION_ACTION in c for c in view["corrections"]), "precondition: a test-driven correction happened")
        self.assertEqual(leftover_candidates(record), [])
        self.assertNotIn(SCOPE_KEY, record, "nothing to compare, so no check was recorded")
        self.assertNotIn(UNNEEDED_RULE, [f["rule"] for f in view["review"]["findings"]])
        self.assertEqual(view["tests"]["state"], "passed")
        self.assertTrue(view["promotion"]["allowed"])


# ---------------------------------------------------------------------------------------------- the check itself, with a fake runner

TEST_IDS = ("tests.test_a.ATests.test_one", "tests.test_a.ATests.test_two")


def output(outcomes: dict[str, str]) -> str:
    lines = [f"{i.split('.')[-1]} ({i}) ... {o}" for i, o in outcomes.items()]
    failed = sum(1 for o in outcomes.values() if o != "ok")
    return "\n".join(lines) + f"\n\n{'-' * 70}\nRan {len(outcomes)} tests in 0.01s\n\n" + (f"FAILED (failures={failed})\n" if failed else "OK\n")


class ScopeCheckUnitTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.snapshot, self.copy = self.folder / "snapshot", self.folder / "copy"
        before = {"pkg/a.py": "A = 1\n", "pkg/b.py": "B = 1\n", "tests/test_a.py": "import unittest\n", "README.md": "# r\n"}
        after = {"pkg/a.py": "A = 2\n", "pkg/b.py": "B = 2\n", "tests/test_a.py": "import unittest\n# more\n", "README.md": "# r2\n", "pkg/new.py": "N = 1\n"}
        for root, files in ((self.snapshot, before), (self.copy, after)):
            for path, text in files.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_bytes(text.encode("utf-8"))
        sha = lambda p: engineering._sha((self.copy / p).read_bytes())
        self.record = {
            "source": "model", "requirement": "Fix the bug in pkg/b.py", "baseline_failing": [],
            "changes": [{"path": p, "kind": k, "reverted": False, "after_sha256": sha(p), "edits": []}
                        for p, k in (("pkg/a.py", "modify"), ("pkg/b.py", "modify"), ("tests/test_a.py", "modify"), ("README.md", "modify"), ("pkg/new.py", "created"))],
            "corrections": [{"path": "pkg/b.py", "action": TEST_CORRECTION_ACTION, "because": ["test-still-failing"]}],
        }
        self.after = self.report("passed", {i: "passed" for i in TEST_IDS})
        self.comparison = {"baseline_executed": True, "regressions": []}

    @staticmethod
    def report(status, outcomes):
        return TestReport(status, "", framework="unittest", command=["python", "-m", "unittest", "discover", "-s", "tests", "-v"],
                          tests=[TestCaseResult(i, o) for i, o in outcomes.items()], sandbox={"engine": "fake"})

    def check(self, runner, record=None, comparison=None):
        tester = EngineeringTester(RunStore(self.folder / "runs"), runner=runner)
        before = tree_hash(self.copy)
        scope = tester._scope_check(record or self.record, FolderReader(self.snapshot), self.copy, self.after, comparison or self.comparison)
        self.assertEqual(tree_hash(self.copy), before, "the working copy is never written")
        return scope

    def test_only_python_source_files_from_earlier_attempts_are_candidates(self):
        self.assertEqual(leftover_candidates(self.record), ["pkg/a.py"])   # not the corrected file, the test file, the created file or a non-Python file
        review_only = {**self.record, "corrections": [{**self.record["corrections"][0], "action": "revised by the code model after the review"}]}
        self.assertEqual(leftover_candidates(review_only), [], "a review correction is not a test-driven correction")
        self.assertEqual(leftover_candidates({**self.record, "source": "recipes"}), [])
        reverted = json.loads(json.dumps(self.record))
        reverted["changes"][0]["reverted"] = True
        self.assertEqual(leftover_candidates(reverted), [])

    def test_equal_outcomes_mean_unneeded_after_one_run_with_the_pre_run_versions(self):
        runner = FakeRunner(fake_result(output({i: "ok" for i in TEST_IDS})))
        scope = self.check(runner)
        self.assertEqual(scope["state"], "unneeded")
        self.assertEqual(len(runner.calls), 1)
        files, command, _limits = runner.calls[0]
        self.assertEqual(files["pkg/a.py"], b"A = 1\n", "the candidate is restored")
        self.assertEqual(files["pkg/b.py"], b"B = 2\n", "the corrected file is not")
        self.assertEqual(files["pkg/new.py"], b"N = 1\n", "a created file stays")
        self.assertEqual(command, ("python", "-m", "unittest", "discover", "-s", "tests", "-v"), "the same allow-listed command")
        self.assertEqual(scope["compared"], 2)

    def test_a_changed_outcome_means_needed_and_only_outcomes_are_compared(self):
        changed = self.check(FakeRunner(fake_result(output({TEST_IDS[0]: "ok", TEST_IDS[1]: "FAIL"}), code=1)))
        self.assertEqual(changed["state"], "needed")
        self.assertEqual(changed["differences"], [{"test": TEST_IDS[1], "with_edits": "passed", "restored": "failed"}])
        noisy = fake_result(output({i: "ok" for i in TEST_IDS}) + "\nsome different log text the edit printed\n", stdout="other stdout")
        self.assertEqual(self.check(FakeRunner(noisy))["state"], "unneeded", "different output text with the same outcomes is not a difference")

    def test_a_run_that_cannot_be_made_is_inconclusive_and_a_hang_is_a_difference(self):
        self.assertEqual(self.check(FakeRunner(raises=SandboxUnavailable("no sandbox")))["state"], "inconclusive")
        self.assertEqual(self.check(FakeRunner(fake_result("", code=None, status="timeout")))["state"], "needed")
        self.assertEqual(self.check(FakeRunner(fake_result("", code=1, status="error")))["state"], "inconclusive")

    def test_no_check_without_a_correction_after_a_regression_or_for_a_refactor(self):
        runner = FakeRunner(fake_result(output({i: "ok" for i in TEST_IDS})))
        self.assertIsNone(self.check(runner, record={**self.record, "corrections": []}))
        self.assertIsNone(self.check(runner, comparison={"baseline_executed": True, "regressions": [TEST_IDS[0]]}))
        refactor = self.check(runner, record={**self.record, "requirement": "Refactor pkg/b.py into smaller functions without changing behaviour"})
        self.assertEqual(refactor["state"], "skipped")
        self.assertEqual(runner.calls, [], "none of these ran anything")

    def test_evidence_applies_only_while_the_files_are_exactly_as_checked(self):
        scope = self.check(FakeRunner(fake_result(output({i: "ok" for i in TEST_IDS}))))
        record = {**self.record, SCOPE_KEY: scope, "promotion": {"state": "not_requested"},
                  "review": {"verdict": "ok", "findings": []}, "tests": None}
        self.assertIs(scope_evidence(record), scope)
        self.assertFalse(promotion_gate(record)["allowed"], "blocked from the evidence")
        stale = json.loads(json.dumps(record))
        stale["changes"][0]["after_sha256"] = "0" * 64   # the file was revised after the check
        self.assertIsNone(scope_evidence(stale))
        self.assertTrue(promotion_gate(stale)["allowed"], "stale evidence is not applied (the remaining gate rules decide: here, with an acknowledgement)")
        self.assertTrue(promotion_gate(stale)["needs_acknowledgement"])


if __name__ == "__main__":
    unittest.main()
