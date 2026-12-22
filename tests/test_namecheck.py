"""Undefined-name detection (Mission 2.9.2). The checker uses the standard library's `symtable` (the compiler's own scope resolution), not text matching.
The first test is the defect a real model produced: `quantity` read inside apply_discount, where it is not a parameter, a local or a module name."""

import unittest
from pathlib import Path

from aether.namecheck import find_undefined

ROOT = Path(__file__).resolve().parents[1]


def names(source):
    return [(u.name, u.line, u.scope) for u in find_undefined(source).undefined]


class UndefinedNameTests(unittest.TestCase):
    def test_the_quantity_defect_from_the_real_model_run(self):
        source = ('def apply_discount(total, percent):\n    """Reduce a total by a percentage (0-100)."""\n    if quantity >= 10:\n'
                  '        return total - total * percent / 100\n    return total\n')
        self.assertEqual(names(source), [("quantity", 3, "apply_discount")])

    def test_several_undefined_names_each_with_its_line_and_scope(self):
        self.assertEqual(names("def f():\n    return foo + bar\n\ndef g():\n    return baz\n"), [("bar", 2, "f"), ("foo", 2, "f"), ("baz", 5, "g")])

    def test_the_name_in_a_test_file_written_outside_its_class(self):
        source = "import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n    self.assertEqual(2, 2)\n"
        self.assertEqual(names(source), [("self", 6, "T")])

    def test_comprehensions_lambdas_defaults_decorators_and_class_bodies(self):
        self.assertEqual(names("def f(xs):\n    return [x + q for x in xs]\n"), [("q", 2, "f")])
        self.assertEqual(names("g = lambda a: a + w\n"), [("w", 1, "<module>")])
        self.assertEqual(names("@deco\ndef f(a=DEFAULT):\n    return a\n"), [("deco", 1, "<module>"), ("DEFAULT", 2, "<module>")])
        self.assertEqual(names("class C:\n    y = zz\n"), [("zz", 2, "C")])

    def test_everything_legitimate_is_not_reported(self):
        source = '''
import os
import os.path as osp
from collections import defaultdict as dd
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from elsewhere import Later

LIMIT = 10
counter = 0

def uses_many(a, b=LIMIT, *rest, key=None, **extra):
    total = sum(x for x in rest if x > LIMIT)
    squares = {i: i * i for i in range(a)}
    try:
        value = int(b)
    except (ValueError, TypeError) as error:
        print(error)
        value = 0
    with open(os.devnull) as handle:
        data = handle.read()
    if (n := len(data)) > 3:
        total += n
    match value:
        case [first, *others]:
            total += first
        case _:
            pass
    return total, squares, osp.sep, dd(list), __name__, __file__, key, extra, len, isinstance, NotImplemented, Ellipsis

def make_counter():
    count = 0
    def bump():
        nonlocal count
        count += 1
        return count
    return bump

def set_global():
    global counter
    counter += 1
    return counter

def later_defined():
    return defined_further_down()

def defined_further_down():
    return 1

class Base:
    registry = {}
    def method(self):
        return __class__, self.registry, __qualname__ if False else None

class Child(Base, metaclass=type):
    value = LIMIT
    def method(self):
        return super().method(), Child
'''
        report = find_undefined(source)
        self.assertEqual(report.undefined, ())
        self.assertEqual((report.undecidable, report.syntax_error), ("", ""))

    def test_a_name_defined_by_a_global_statement_in_another_function_is_defined(self):
        self.assertEqual(names("def init():\n    global CONFIG\n    CONFIG = {}\n\ndef use():\n    return CONFIG\n"), [])

    def test_annotations_that_are_never_evaluated_are_not_reads(self):
        self.assertEqual(names("from __future__ import annotations\n\ndef f(a: Missing) -> Other:\n    return a\n"), [])
        self.assertEqual(names("def f(a: 'Missing') -> 'Other':\n    return a\n"), [])
        self.assertEqual(names("def f(a: Missing):\n    return a\n"), [("Missing", 1, "<module>")], "an evaluated annotation IS a read at definition time")

    def test_a_probe_guarded_by_except_nameerror_is_deliberate(self):
        self.assertEqual(names("try:\n    unicode\nexcept NameError:\n    unicode = str\n"), [])
        self.assertEqual(names("try:\n    risky = widget\nexcept ImportError:\n    risky = None\n"), [("widget", 2, "<module>")])

    def test_what_cannot_be_decided_is_said_and_never_guessed(self):
        for source, word in (("from os import *\ndef f():\n    return nothing\n", "import *"), ("def __getattr__(name):\n    return 1\ndef f():\n    return foo\n", "__getattr__"),
                             ("exec('x = 1')\nprint(x)\n", "exec"), ("globals()['x'] = 1\nprint(x)\n", "globals")):
            with self.subTest(word):
                report = find_undefined(source)
                self.assertEqual(report.undefined, ())
                self.assertIn(word, report.undecidable)
        self.assertEqual(find_undefined("def f(o):\n    return vars(o), globals().get('x')\n").undecidable, "", "reading vars(obj) or globals() is harmless")

    def test_python_that_does_not_compile_reports_the_syntax_error_only(self):
        report = find_undefined("def f(:\n")
        self.assertEqual(report.undefined, ())
        self.assertIn("line 1", report.syntax_error)

    def test_no_false_positives_on_the_projects_own_code(self):
        """171 real files (the backend, the API, the UI helpers, the tests and the scripts) must all analyse cleanly: a checker that cries wolf is switched off."""
        folders = ("aether", "aether_api", "aether_ui", "tests", "scripts")
        files = [p for folder in folders if (ROOT / folder).is_dir() for p in sorted((ROOT / folder).rglob("*.py"))] + [ROOT / "app.py"]
        self.assertGreater(len(files), 100)
        findings = []
        for path in files:
            report = find_undefined(path.read_text(encoding="utf-8"), str(path))
            self.assertEqual(report.syntax_error, "", path)
            findings += [f"{path.relative_to(ROOT)}:{u.line} {u.name} in {u.scope}" for u in report.undefined]
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
