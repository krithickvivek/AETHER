"""The Debugger agent (aether/debugger.py): it locates why a test failed from the recorded output, hands that to the Developer's one correction, and
never runs, changes or fixes anything itself.

Unit tests use tracebacks in the exact form unittest prints them (from a temporary copy, with Windows paths where it matters). The integration tests run
real engineering runs through the API with the restricted test runner and a scripted code model, as tests/test_engineering_model.py does.
"""

import json
import unittest
from pathlib import Path

try:
    from test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ModelCase, block, tree_hash
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.test_engineering_model import ADDS_A_TEST, ROUNDING_FIX, ModelCase, block, tree_hash

from aether.context import DONE, FAILED, ProjectContext, RunStore
try:
    from test_ingestion import write
except ImportError:
    from tests.test_ingestion import write
from aether.debugger import (
    DebuggerAgent, SourceIndex, called_names, changed_lines, comparison_of, current_diagnosis, diagnose_failure, hints_for_developer, map_frames,
    parse_traceback,
)
from aether.engineering import load_record
from aether.orchestration import AGENT_CATALOG
from aether.safety import PERMISSIONS

PRICING = '''"""Price arithmetic for the shop."""


def line_total(unit_price, quantity):
    """Price of one cart line."""
    return unit_price


def apply_discount(total, percent):
    """Reduce a total by a percentage (0-100)."""
    return total - total * percent / 100
'''
PRICING_BEFORE = PRICING.replace("    return unit_price\n", "    return unit_price * quantity\n")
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
TEST_CART = '''import unittest

from shop.cart import Cart


class CartTests(unittest.TestCase):
    def test_total_adds_the_lines(self):
        cart = Cart()
        cart.add("pen", 2.0, 3)
        cart.add("book", 10.0)
        self.assertEqual(cart.total(), 16.0)
'''
TEXTS = {"shop/__init__.py": "", "shop/pricing.py": PRICING, "shop/cart.py": CART, "tests/__init__.py": "", "tests/test_cart.py": TEST_CART,
         "case.py": "def helper():\n    return 1\n"}
TMP = r"C:\Users\someone\AppData\Local\Temp\aether-tests-x1y2\copy"
CHANGES = {"shop/pricing.py": changed_lines(PRICING_BEFORE, PRICING)}

ASSERTION = f'''Traceback (most recent call last):
  File "{TMP}\\tests\\test_cart.py", line 11, in test_total_adds_the_lines
    self.assertEqual(cart.total(), 16.0)
AssertionError: 12.0 != 16.0
'''
RAISED = f'''Traceback (most recent call last):
  File "{TMP}\\tests\\test_cart.py", line 11, in test_total_adds_the_lines
    self.assertEqual(cart.total(), 16.0)
                     ^^^^^^^^^^^^
  File "{TMP}\\shop\\cart.py", line 13, in total
    return sum(line_total(price, qty) for _, price, qty in self.lines)
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "{TMP}\\shop\\cart.py", line 13, in <genexpr>
    return sum(line_total(price, qty) for _, price, qty in self.lines)
               ^^^^^^^^^^^^^^^^^^^^^
  File "{TMP}\\shop\\pricing.py", line 6, in line_total
    return unit_price
TypeError: unsupported operand type(s) for +: 'int' and 'str'
'''


def diagnose(failure, kind="regression", texts=TEXTS, changes=CHANGES):
    return diagnose_failure("tests.test_cart.CartTests.test_total_adds_the_lines", kind, failure, texts, changes)


class TracebackTests(unittest.TestCase):
    def test_frames_and_the_exception_are_read_from_the_last_traceback(self):
        chained = ("Traceback (most recent call last):\n  File \"/tmp/x/shop/cart.py\", line 3, in f\n    g()\nKeyError: 'a'\n\n"
                   "During handling of the above exception, another exception occurred:\n\n" + RAISED.replace("\n", "\r\n"))
        frames, exc_type, message = parse_traceback(chained)
        self.assertEqual([f["function"] for f in frames], ["test_total_adds_the_lines", "total", "<genexpr>", "line_total"])
        self.assertEqual(frames[-1]["code"], "return unit_price", "the source line, not the caret line under it")
        self.assertEqual(exc_type, "TypeError")
        self.assertIn("unsupported operand", message)

    def test_a_traceback_cut_at_the_front_still_gives_what_remains(self):
        cut = RAISED[RAISED.index('cart.py", line 13, in <genexpr>') - 30:]
        frames, exc_type, _ = parse_traceback(cut)
        self.assertEqual(exc_type, "TypeError")
        self.assertEqual(frames[-1]["line"], 6)

    def test_temporary_paths_are_mapped_and_a_library_file_with_a_project_name_is_not_taken_for_project_code(self):
        frames, _, _ = parse_traceback(RAISED.replace(f'{TMP}\\shop\\cart.py", line 13, in <genexpr>',
                                                      'C:\\Python311\\Lib\\unittest\\case.py", line 13, in <genexpr>'))
        mapped = map_frames(frames, sorted(TEXTS))
        self.assertEqual([f["path"] for f in mapped], ["tests/test_cart.py", "shop/cart.py", "shop/pricing.py"], "case.py exists in the project, but this frame is the library's")

    def test_the_compared_values_and_their_expressions(self):
        found = comparison_of("AssertionError", "12.0 != 16.0", "self.assertEqual(cart.total(), 16.0)")
        self.assertEqual((found["left"], found["right"], found["left_expression"], found["expected_side"]), ("12.0", "16.0", "cart.total()", "right"))
        neither = comparison_of("AssertionError", "3 != 4", "self.assertEqual(a(), b())")
        self.assertEqual(neither["expected_side"], "", "no literal on either side: neither is called expected")
        self.assertIsNone(comparison_of("AssertionError", "False is not true", "self.assertTrue(x)"))
        self.assertIsNone(comparison_of("TypeError", "1 != 2", "f()"))

    def test_called_names(self):
        self.assertEqual(called_names("self.assertEqual(cart.total(), len(items))"), ["total"], "assert helpers and builtins are not suspects")
        self.assertEqual(called_names("with self.assertRaises(ValueError): place_order(Cart())"), ["place_order", "Cart"])
        self.assertEqual(called_names("with self.assertRaises(ValueError):"), [], "a line that does not parse is read by pattern")

    def test_changed_lines(self):
        self.assertEqual(changed_lines("a\nb\nc\n", "a\nB\nc\n"), {2})
        self.assertEqual(changed_lines("a\nc\n", "a\nb\nc\n"), {2})
        self.assertEqual(changed_lines("a\nb\nc\n", "a\nc\n"), {1, 2}, "a removal marks the lines on both sides of the gap")
        self.assertEqual(changed_lines("", "x\ny\n"), {1, 2})


class DiagnosisTests(unittest.TestCase):
    def test_a_failed_assertion_is_traced_through_the_calls_to_the_line_the_change_edited(self):
        d = diagnose(ASSERTION)
        self.assertEqual((d.category, d.confidence, d.exception), ("assertion", "traced", "AssertionError"))
        self.assertEqual(d.location["path"], "tests/test_cart.py")
        self.assertEqual(d.location["line"], 11)
        self.assertEqual(d.comparison["left_expression"], "cart.total()")
        lead = d.suspects[0]
        self.assertEqual((lead.path, lead.function, lead.change, lead.depth), ("shop/pricing.py", "line_total", "changed_lines", 1))
        self.assertEqual(lead.via, "total -> line_total")
        self.assertIn("Cart.total", [s.function for s in d.suspects])
        self.assertIn("`cart.total()` gave 12.0 where the test expects 16.0", d.summary)
        self.assertIn("line_total (shop/pricing.py lines 4-6), which this change edited", d.summary)
        self.assertIn("a suspect, not a proof", d.summary)

    def test_an_error_raised_in_source_code_is_located_at_the_deepest_project_frame(self):
        d = diagnose(RAISED)
        self.assertEqual((d.category, d.confidence), ("error", "located"))
        self.assertEqual(d.location, {"path": "shop/pricing.py", "line": 6, "function": "line_total", "code": "return unit_price", "change": "changed_line"})
        self.assertIn(">    6 |     return unit_price", d.excerpt)
        self.assertIn("raised in line_total at shop/pricing.py:6, a line this change edited", d.summary)
        self.assertEqual([f["path"] for f in d.frames], ["tests/test_cart.py", "shop/cart.py", "shop/cart.py", "shop/pricing.py"])

    def test_a_failure_in_code_the_change_did_not_touch_says_so(self):
        d = diagnose(ASSERTION, kind="still_failing", changes={"shop/cart.py": {2}})
        self.assertEqual(d.kind, "still_failing")
        by_function = {s.function: s.change for s in d.suspects}
        self.assertEqual(by_function["line_total"], "unchanged")
        self.assertEqual(by_function["Cart.total"], "changed_file", "in a changed file, but not on the lines the change wrote")
        self.assertIn("this change did not touch", diagnose(ASSERTION, changes={}).summary)

    def test_import_and_syntax_errors(self):
        broken = {**TEXTS, "shop/pricing.py": "def line_total(:\n"}
        syntax = f'''Traceback (most recent call last):
  File "{TMP}\\tests\\test_cart.py", line 3, in <module>
    from shop.cart import Cart
  File "{TMP}\\shop\\pricing.py", line 1
    def line_total(:
                   ^
SyntaxError: invalid syntax
'''
        d = diagnose(syntax, texts=broken)
        self.assertEqual((d.category, d.confidence, d.location["path"], d.location["line"]), ("syntax", "located", "shop/pricing.py", 1))
        missing = f'''Traceback (most recent call last):
  File "{TMP}\\tests\\test_cart.py", line 3, in <module>
    from shop.cart import Cart
ImportError: cannot import name 'Cart' from 'shop.cart' ({TMP}\\shop\\cart.py)
'''
        d = diagnose(missing)
        self.assertEqual((d.category, d.location["path"]), ("import", "tests/test_cart.py"))
        self.assertEqual(d.suspects[0].path, "shop/cart.py")
        self.assertIn("The module it names is shop/cart.py", d.summary)

    def test_without_a_traceback_nothing_is_claimed(self):
        for output in ("", "AssertionError", "Ran 3 tests in 0.01s\nFAILED (failures=1)"):
            d = diagnose(output)
            self.assertEqual((d.category, d.confidence, d.location, d.suspects), ("unlocated", "unlocated", None, []), output)
            self.assertIn("no location is claimed", d.summary)

    def test_an_error_in_the_test_itself(self):
        d = diagnose(f'''Traceback (most recent call last):
  File "{TMP}\\tests\\test_cart.py", line 11, in test_total_adds_the_lines
    self.assertEqual(cart.total(), 16.0)
NameError: name 'cart' is not defined
''')
        self.assertEqual(d.category, "test_error")
        self.assertEqual(d.location["change"], "unchanged_file")

    def test_hints_for_the_developer_name_only_source_files_and_only_the_failures_being_corrected(self):
        items = [{**json.loads(json.dumps(DebuggerAgentTests.as_item(diagnose(RAISED))))},
                 {"test": "other", "summary": "elsewhere", "category": "error", "location": {"path": "shop/orders.py"}, "suspects": []}]
        lines, files = hints_for_developer(json.dumps({"items": items}), [{"test": "tests.test_cart.CartTests.test_total_adds_the_lines"}])
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Debugger's diagnosis: "))
        self.assertEqual(files, ["shop/pricing.py"])
        self.assertEqual(hints_for_developer("not json", []), ([], []))
        test_only = {"test": "t", "summary": "s", "category": "test_error", "location": {"path": "tests/test_cart.py"}, "suspects": []}
        self.assertEqual(hints_for_developer(json.dumps({"items": [test_only]}), [{"test": "t"}])[1], [], "a test file is never offered for editing")

    def test_the_index_skips_code_that_does_not_parse(self):
        index = SourceIndex({"a.py": "def f(:\n", "b.py": "def g():\n    return f()\n"})
        self.assertEqual(index.unparsed, ["a.py"])
        self.assertEqual([s.function for s in index.follow(["g"])], ["g"])


class DebuggerAgentTests(unittest.TestCase):
    @staticmethod
    def as_item(d):
        from aether.debugger import _as_dict
        return _as_dict(d)

    def test_invalid_input_is_refused_with_a_reason(self):
        agent = DebuggerAgent(None)
        context = ProjectContext(run_id="r1", requirement="x", created_at="2026-12-20T00:00:00")
        for failures, reason in ((None, "must be a list"), ("tests.x", "must be a list"), ([{"failure": "x"}], "must name its test"), ([{"test": "  "}], "must name its test"),
                                 ([], "no failing tests"), ([{"test": "t.x"}], "no engineering working copy")):
            result = agent.diagnose(context, failures)
            self.assertEqual(result.status, FAILED, failures)
            self.assertIn(reason, result.detail)
            self.assertEqual(result.notes, {})

    def test_it_is_catalogued_read_only_and_not_scheduled(self):
        entry = next(a for a in AGENT_CATALOG if a["name"] == "Debugger")
        self.assertEqual((entry["state"], entry["domain"], entry["depends_on"]), ("implemented", "software", ["Tester"]))
        self.assertEqual(PERMISSIONS["Debugger"], set(), "the Debugger may not write, run or apply anything")
        self.assertTrue(DebuggerAgent.service, "the Manager calls it when tests fail; it is not a pipeline step")
        self.assertIsNone(current_diagnosis({"diagnosis": {"report_sha256": "x"}, "tests": {"after": {"status": "failed"}}}), "a diagnosis of another test report is stale")


class DebuggerInTheRunTests(ModelCase):
    """Real engineering runs: the restricted runner executes the project's tests; only the code model's answers are scripted."""

    BREAKS_TOTALS = block("shop/pricing.py", "    return unit_price * quantity", "    return unit_price")   # ignores the quantity
    REQUEST = "Fix the cart total so a cart line is priced from the unit price"

    def events(self, run_id):
        return self.get(f"/runs/{run_id}").json()["events"]

    def test_the_failure_is_diagnosed_before_the_correction_and_the_developer_is_told(self):
        fix = block("shop/pricing.py", "    return unit_price", "    return round(unit_price * quantity, 2)")
        self.install(self.BREAKS_TOTALS + ADDS_A_TEST, fix)
        run = self.finished(self.REQUEST)
        events = [(e["agent"], e["action"], e["status"]) for e in self.events(run["run_id"])]
        diagnosed = events.index(("Debugger", "Diagnose the test failures", "done"))
        revised = next(i for i, e in enumerate(events) if e[1] == "Revise files after test failure")
        self.assertLess(diagnosed, revised, "the Debugger runs before the Developer's correction")
        self.assertIn("Debugger's diagnosis:", self.model.prompts[1])
        self.assertIn("line_total (shop/pricing.py lines", self.model.prompts[1])
        self.assertIn("which this change edited", self.model.prompts[1])
        request = next(m for m in self.messages(run["run_id"]) if m["kind"] == "revision_request")
        self.assertTrue(all("diagnosis" in f for f in request["payload"]["failures"]), request["payload"])
        answer = next(m for m in self.messages(run["run_id"]) if m["sender"] == "Debugger" and m["kind"] == "response")
        self.assertEqual(answer["status"], "done")
        self.assertTrue(answer["payload"]["diagnoses"])
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "passed")
        self.assertEqual(view["diagnosis"], [], "the tests ran again and passed: the old diagnosis is not shown for them")
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertIsNotNone(record.get("diagnosis"), "the diagnosis stays on record")
        self.assertIsNone(current_diagnosis(record))

    def test_a_failure_that_stays_is_shown_with_its_diagnosis_and_promotion_stays_blocked(self):
        self.install(self.BREAKS_TOTALS + ADDS_A_TEST, "I cannot do that.", "I cannot do that.")
        run = self.finished(self.REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "failed")
        self.assertFalse(view["promotion"]["allowed"], "a diagnosis never changes what may be promoted")
        self.assertTrue(view["diagnosis"])
        by_test = {d["test"]: d for d in view["diagnosis"]}
        cart = next(d for t, d in by_test.items() if "test_total_adds_the_lines" in t)
        self.assertEqual(cart["category"], "assertion")
        self.assertEqual(cart["suspects"][0]["function"], "line_total")
        self.assertEqual(cart["suspects"][0]["change"], "changed_lines")
        self.assertEqual(self.decide(run["run_id"], acknowledge_unverified=True).status_code, 409)
        self.assertFalse(self.workspace.exists())

    def test_the_debugger_changes_no_file(self):
        self.install(self.BREAKS_TOTALS + ADDS_A_TEST, "I cannot do that.", "I cannot do that.")
        run = self.finished(self.REQUEST)
        copy = self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy"
        before = tree_hash(copy)
        record_before = load_record(self.runs, self.project_id, run["run_id"])
        result = DebuggerAgent(RunStore(self.runs)).run(RunStore(self.runs).load(run["run_id"]))
        self.assertEqual(result.status, DONE, result.detail)
        self.assertEqual(tree_hash(copy), before, "the working copy is unchanged")
        after = load_record(self.runs, self.project_id, run["run_id"])
        self.assertEqual({k: v for k, v in after.items() if k != "diagnosis"}, {k: v for k, v in record_before.items() if k != "diagnosis"},
                         "only the diagnosis field of the record is written")
        self.assertEqual(tree_hash(self.project), self.original_hash, "the user's project folder is untouched")


class SuspectOutsideTheShownFilesTests(ModelCase):
    """A project with more source files than the model is shown: the failure surfaces in one it was not shown (shop/checkout.py)."""

    EXTRA = {
        "shop/checkout.py": '"""Checkout."""\nfrom shop.pricing import apply_discount\n\nSHIPPING = 5\n\n\ndef checkout_total(cart, percent):\n'
                            '    return apply_discount(cart.total(), percent) + SHIPPING\n',
        "tests/test_checkout.py": 'import unittest\n\nfrom shop.cart import Cart\nfrom shop.checkout import checkout_total\n\n\nclass CheckoutTests(unittest.TestCase):\n'
                                  '    def test_shipping_is_added_after_the_discount(self):\n        cart = Cart()\n        cart.add("pen", 10.0, 2)\n'
                                  '        self.assertEqual(checkout_total(cart, 50), 15.0)\n',
        "shop/discount_codes.py": '"""Discount codes."""\n\nDISCOUNT_CODES = {"TEN": 10}\n\n\ndef discount_for_code(code):\n    return DISCOUNT_CODES.get(code, 0)\n',
        "shop/amount_text.py": '"""Amounts as text."""\n\n\ndef amount_as_text(amount):\n    return f"{amount:.2f}"\n',
        "shop/text_labels.py": '"""Text labels."""\n\n\ndef discount_label(percent):\n    return f"{percent}% discount"\n',
    }

    def setUp(self):
        super().setUp()
        for path, text in self.EXTRA.items():
            write(self.project, path, text)
        token = self.preview(path=self.project).json()["preview_token"]
        imported = self.accept(token, path=self.project).json()
        self.project_id, self.snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]

    def test_the_file_the_failure_was_located_in_is_shown_for_the_correction(self):
        as_text = block("shop/pricing.py", "    return total - total * percent / 100", '    return f"{total - total * percent / 100:.2f}"')
        undo = block("shop/pricing.py", '    return f"{total - total * percent / 100:.2f}"', "    return total - total * percent / 100")
        self.install(as_text + ADDS_A_TEST, undo)
        run = self.finished("Make apply_discount in shop/pricing.py return the discounted amount as text")
        self.assertNotIn("----- shop/checkout.py -----", self.model.prompts[0], "precondition: the model was not shown shop/checkout.py for its proposal")
        self.assertEqual(len(self.model.prompts), 2)
        self.assertIn("TypeError", self.model.prompts[1])
        self.assertIn("raised in checkout_total at shop/checkout.py:8, code this change did not touch", self.model.prompts[1])
        self.assertIn("----- shop/checkout.py -----", self.model.prompts[1], "the Debugger located the failure there, so the correction may see and edit it")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "passed", "the correction (undoing the change) passes; every check still ran on it")


class DebuggerOnAnOldFailureTests(ModelCase):
    """The request is about a test that already failed (as in StillFailingTargetTests): the change leaves it failing, the one correction does too."""

    FAILING_ROUNDING_TEST = True

    def test_failures_that_remain_after_the_correction_are_diagnosed_again(self):
        harmless = block("shop/pricing.py", '    """Price of one cart line."""', '    """Price of a single cart line."""')
        again = block("shop/pricing.py", '    """Price of a single cart line."""', '    """Price of one line of a cart."""')
        self.install(harmless, again)
        run = self.finished("The test test_discount_is_rounded_to_cents is failing: apply_discount must round to cents. Fix the code.")
        actions = [(e["agent"], e["action"]) for e in self.get(f"/runs/{run['run_id']}").json()["events"]]
        self.assertIn(("Debugger", "Diagnose the test failures"), actions)
        self.assertIn(("Debugger", "Diagnose the failures that remain after the revision"), actions)
        self.assertIn("apply_discount (shop/pricing.py lines", self.model.prompts[1])
        self.assertIn("in a file this change edited, but not in the lines it edited", self.model.prompts[1], "the change did not touch the failing code: the model is told")
        view = self.engineering(run["run_id"])
        self.assertEqual(view["tests"]["state"], "failed")
        rounding = next(d for d in view["diagnosis"] if "rounded_to_cents" in d["test"])
        self.assertEqual((rounding["category"], rounding["confidence"]), ("assertion", "traced"))
        self.assertEqual(rounding["suspects"][0]["function"], "apply_discount")
        self.assertEqual(rounding["suspects"][0]["change"], "changed_file")


if __name__ == "__main__":
    unittest.main()
