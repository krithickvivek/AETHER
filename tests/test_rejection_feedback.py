"""Rejection feedback names the real mistake: an echoed format placeholder, a block that changes nothing, a whole-file rewrite of an existing file.

The replays use the code model's recorded answers from the diagnostic benchmark rerun (bench_results_diagnostic_rerun.json, qwen2.5-coder:3b):
  T02, propose round 1: its first two blocks, verbatim (the rest of the recorded excerpt is cut by the excerpt limit).
  T04, revise after review round 1: the whole recorded answer (three blocks).
Each replay first switches the new checks off and asserts that the EXACT recorded messages come back, which shows the inputs are faithful, and then asserts
the new messages. T02 runs against the real T02 starter files (read only). The T04 correction ran against a working copy that was not kept (the change was
reverted afterwards), so that copy is reconstructed; the reconstruction is accepted only because the old code reproduces both recorded messages on it.
"""

import unittest
from pathlib import Path
from unittest import mock

try:
    from test_engineering_model import ModelCase, block
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.test_engineering_model import ModelCase, block

from aether import modification
from aether.modification import PLACEHOLDER_LINES, SYSTEM_PROMPT, Edit, apply_edits, parse_proposal

ROOT = Path(__file__).resolve().parents[1]
T02 = ROOT / "benchmarks" / "engineering" / "tasks" / "T02_multi_file_feature" / "project"
PLACEHOLDER = "lines copied EXACTLY from the file as shown, enough to appear only once"

T02_RECORDED = '''FILE: inventory/report.py
<<<<<<< SEARCH
    lines copied EXACTLY from the file as shown, enough to appear only once
=======
    lines copied EXACTLY from the file as shown, enough to appear only once
>>>>>>> REPLACE

FILE: inventory/store.py
<<<<<<< SEARCH
=======
class Store:
    def __init__(self):
        self.items = {}

    def add(self, name, quantity, reorder_level=0):
        if name in self.items:
            self.items[name].quantity += quantity
        else:
            self.items[name] = Item(name, quantity, reorder_level)

    def remove(self, name, quantity):
        item = self.items[name]
        if quantity > item.quantity:
            raise ValueError("not enough stock")
        item.quantity -= quantity

    def low_stock(self):
        return [item.name for item in self.items.values() if item.quantity <= item.reorder_level]
>>>>>>> REPLACE
'''
T02_OLD = ["inventory/report.py: the SEARCH text does not match the file.",
           "inventory/store.py already exists; changing it needs SEARCH text that matches part of it (a whole-file rewrite is not accepted)."]

T04_RECORDED = '''FILE: orders/pricing.py
<<<<<<< SEARCH
    return tax_for(subtotal)
=======
    return tax_for(subtotal)
>>>>>>> REPLACE

FILE: orders/pricing.py
<<<<<<< SEARCH
    return wholesale_total(subtotal) + subtotal * 0.1
=======
    return wholesale_total(subtotal) + subtotal * 0.1
>>>>>>> REPLACE

FILE: tests/test_pricing.py
<<<<<<< SEARCH
    self.assertEqual(tax_for(100), 20.0)
=======
    self.assertEqual(tax_for(100), 20.0)
>>>>>>> REPLACE
'''
T04_COPY = {   # reconstructed working copy after T04's first (accepted) proposal; see the module docstring
    "orders/pricing.py": '"""Order totals."""\n\n\ndef tax_for(subtotal):\n    return round(subtotal * 0.2, 2)\n\n\ndef retail_total(subtotal):\n'
                         '    return tax_for(subtotal)\n\n\ndef wholesale_total(subtotal):\n    return tax_for(subtotal) + subtotal * 0.1\n',
    "tests/test_pricing.py": 'import unittest\n\nfrom orders.pricing import retail_total, tax_for, wholesale_total\n\n\nclass TotalTests(unittest.TestCase):\n'
                             '    def test_tax(self):\n        self.assertEqual(tax_for(100), 20.0)\n',
}
T04_OLD = ["orders/pricing.py: the SEARCH text appears 2 times; include more surrounding lines so it appears once.",
           "orders/pricing.py: the SEARCH text does not match the file (closest line in the file: 'return tax_for(subtotal) + subtotal * 0.1')."]


def old_rules():
    """The checks added here switched off: what the parser did before."""
    return mock.patch.multiple(modification, _placeholder=lambda edit: None, _noop=lambda edit: False)


def t02_files():
    return {p.relative_to(T02).as_posix(): p.read_text(encoding="utf-8") for p in sorted(T02.rglob("*.py")) if "__pycache__" not in p.parts}


class RecordedAnswerReplayTests(unittest.TestCase):
    def apply(self, answer, files):
        proposal = parse_proposal(answer)
        self.assertEqual(proposal.problems, [], "the recorded answer is well formed")
        return apply_edits(dict(files), proposal.edits, set(files))

    def test_t02_the_echoed_placeholder_and_the_whole_file_rewrite_are_named(self):
        files = t02_files()
        with old_rules():
            before = self.apply(T02_RECORDED, files)
        self.assertEqual(before.problems[0], T02_OLD[0], "faithful: the recorded message for the placeholder block")
        self.assertTrue(before.problems[1].startswith(T02_OLD[1]), "and the recorded refusal of the rewrite (its added guidance is not switched off)")
        after = self.apply(T02_RECORDED, files)
        self.assertEqual(after.texts, {}, "still nothing applied")
        self.assertEqual(len(after.problems), 2)
        placeholder, rewrite = after.problems
        self.assertIn("inventory/report.py", placeholder)
        self.assertIn(repr(PLACEHOLDER), placeholder)
        self.assertIn("placeholder from the answer format in the instructions", placeholder)
        self.assertIn("Copy the lines you want to change from inventory/report.py", placeholder)
        self.assertNotIn("does not match", placeholder)
        self.assertTrue(rewrite.startswith(T02_OLD[1]), "the restriction and its old wording stay")
        self.assertIn("An empty SEARCH only creates a NEW file", rewrite)
        self.assertIn("exactly as shown in inventory/store.py", rewrite)

    def test_t04_an_answer_of_no_op_blocks_is_rejected_as_changing_nothing(self):
        with old_rules():
            before = self.apply(T04_RECORDED, T04_COPY)
        self.assertEqual(before.problems, T04_OLD, "faithful: the reconstruction reproduces both recorded messages exactly")
        after = self.apply(T04_RECORDED, T04_COPY)
        self.assertEqual(after.texts, {})
        self.assertEqual(after.noop_blocks, ["orders/pricing.py", "orders/pricing.py", "tests/test_pricing.py"])
        self.assertEqual(len(after.problems), 1)
        self.assertIn("Every block's SEARCH and REPLACE are identical (3 block(s), in orders/pricing.py, tests/test_pricing.py), so nothing would change", after.problems[0])
        self.assertNotIn("appears 2 times", after.problems[0], "no longer asked to sharpen a block that does nothing")


class PlaceholderTests(unittest.TestCase):
    BASE = {"a.py": "x = 1\n", "README.md": "# Title\n"}

    def test_the_placeholders_are_the_ones_in_the_instructions(self):
        for line in PLACEHOLDER_LINES:
            self.assertIn("\n" + line + "\n", SYSTEM_PROMPT, line)

    def test_only_an_exact_whole_line_counts(self):
        inside = apply_edits(dict(self.BASE), [Edit("a.py", "x = 1", "x = 2  # the new lines that replace them are below")], set(self.BASE))
        self.assertEqual(inside.problems, [], "the words inside a longer line are not a placeholder")
        self.assertEqual(inside.texts["a.py"], "x = 2  # the new lines that replace them are below\n")
        near = apply_edits(dict(self.BASE), [Edit("a.py", "x = 1", "# the new lines that replace them.")], set(self.BASE))
        self.assertEqual(near.problems, [], "a different line is not a placeholder")
        indented = apply_edits(dict(self.BASE), [Edit("a.py", "x = 1", "    the new lines that replace them")], set(self.BASE))
        self.assertEqual(len(indented.problems), 1)
        self.assertIn("the REPLACE part contains the line 'the new lines that replace them'", indented.problems[0])

    def test_a_placeholder_replacement_is_refused_even_where_it_would_apply(self):
        for path, search in (("README.md", "# Title"), ("notes.md", "")):
            applied = apply_edits(dict(self.BASE), [Edit(path, search, "the whole new file")], set(self.BASE))
            self.assertEqual(applied.texts, {}, path)
            self.assertIn("Put the actual new code in REPLACE", applied.problems[0])


class NoOpTests(unittest.TestCase):
    BASE = {"a.py": "x = 1\ny = 2\ny = 2\n"}

    def test_a_no_op_beside_a_valid_edit_is_skipped_and_recorded(self):
        applied = apply_edits(dict(self.BASE), [Edit("a.py", "y = 2", "y = 2"), Edit("a.py", "x = 1", "x = 3")], set(self.BASE))
        self.assertEqual(applied.problems, [], "the no-op would have been 'appears 2 times'; it is skipped instead")
        self.assertEqual(applied.texts["a.py"], "x = 3\ny = 2\ny = 2\n")
        self.assertEqual(applied.noop_blocks, ["a.py"])

    def test_only_identical_text_is_a_no_op(self):
        trailing = apply_edits({"a.py": "x = 1\n"}, [Edit("a.py", "x = 1", "x = 1   ")], {"a.py"})
        self.assertEqual(trailing.noop_blocks, [])
        crlf = apply_edits({"a.py": "x = 1\r\n"}, [Edit("a.py", "x = 1\r\n", "x = 1\n")], {"a.py"})
        self.assertEqual(crlf.noop_blocks, ["a.py"], "only the line endings differ")

    def test_the_existing_refusals_still_come_first(self):
        files = {"requirements.txt": "x\n", "a.py": "x = 1\n"}
        forbidden = apply_edits(dict(files), [Edit("requirements.txt", "x", "x")], set(files))
        self.assertIn("dependency, build or CI file", forbidden.problems[0])
        missing = apply_edits(dict(files), [Edit("b.py", "x", "x")], set(files))
        self.assertIn("does not exist in the project", missing.problems[0])
        rewrite = apply_edits(dict(files), [Edit("a.py", "", "x = 2\n")], set(files))
        self.assertEqual(rewrite.texts, {}, "a whole-file rewrite is still refused")
        self.assertIn("a whole-file rewrite is not accepted", rewrite.problems[0])
        created = apply_edits(dict(files), [Edit("tests/test_new.py", "", "import unittest\n")], set(files))
        self.assertEqual(created.problems, [])
        self.assertEqual(created.created, {"tests/test_new.py"}, "creating a new file still works")


class FeedbackInTheRunTests(ModelCase):
    """The same rules in a real run: what the model is told, what is recorded, and that the repair limit is unchanged."""

    FIX = block("shop/pricing.py", "    return total - total * percent / 100", "    return round(total - total * percent / 100, 2)")
    NOOP = block("shop/pricing.py", "    return unit_price * quantity", "    return unit_price * quantity")
    ADDS_A_TEST = block("tests/test_rounding.py", "", "import unittest\n\nfrom shop.pricing import apply_discount\n\n\nclass RoundingTests(unittest.TestCase):\n"
                        "    def test_cents(self):\n        self.assertEqual(apply_discount(19.99, 15), 16.99)\n")
    REQUEST = "Fix the bug: apply_discount must round its result to cents (19.99 with 15% should give 16.99)"

    def test_an_accepted_answer_keeps_its_skipped_no_op_on_record(self):
        self.install(self.NOOP + self.FIX + self.ADDS_A_TEST)
        view = self.engineering(self.finished(self.REQUEST)["run_id"])
        self.assertEqual(len(self.model.prompts), 1)
        self.assertEqual(view["implementation"], "complete")
        self.assertIn("+    return round(total - total * percent / 100, 2)", view["diff"])
        record = modification_record(self, view)
        self.assertEqual(record["attempts"][0]["outcome"], "accepted")
        self.assertEqual(record["attempts"][0]["noop_blocks"], ["shop/pricing.py"])

    def test_an_all_no_op_answer_gets_the_one_repair_with_the_real_reason(self):
        self.install(self.NOOP, self.FIX + self.ADDS_A_TEST)
        view = self.engineering(self.finished(self.REQUEST)["run_id"])
        self.assertEqual(len(self.model.prompts), 2)
        self.assertIn("Every block's SEARCH and REPLACE are identical", self.model.prompts[1])
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["rejected", "accepted"])
        self.assertEqual(view["implementation"], "complete")

    def test_a_repeated_placeholder_is_refused_after_the_same_two_attempts_as_before(self):
        echo = block("shop/pricing.py", "    " + PLACEHOLDER, "    " + PLACEHOLDER)
        self.install(echo, echo, self.FIX)
        run = self.finished(self.REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(len(self.model.prompts), 2, "the repair limit is unchanged: the third answer is never asked for")
        self.assertIn("placeholder from the answer format", self.model.prompts[1])
        self.assertEqual([a["outcome"] for a in view["attempts"]], ["rejected", "rejected"])
        self.assertEqual(view["changes"], [])
        self.assertEqual(view["implementation"], "refused")
        self.assertFalse(view["promotion"]["allowed"])
        self.assertFalse(self.workspace.exists())


def modification_record(case, view):
    from aether.engineering import load_record
    return load_record(case.runs, case.project_id, view["run_id"])


if __name__ == "__main__":
    unittest.main()
