"""Shared fixtures for the AETHER 2.0 tests: a deterministic fake model that answers from the PROMPT it receives, so the
prompts the agents build are exercised too. It is a test double for the language model only; everything else in the
tests (Manager, RunStore, Workspace, validators) is the real code."""

import json
import re

from aether.llm import LLMProvider

EXPENSE_FILES = {
    "app/__init__.py": "",
    "app/core.py": (
        "class ExpenseTracker:\n"
        "    def __init__(self):\n        self.items = []\n\n"
        "    def add(self, description, amount):\n"
        "        if amount <= 0:\n            raise ValueError('amount must be positive')\n"
        "        self.items.append((description, amount))\n\n"
        "    def total(self):\n        return sum(amount for _, amount in self.items)\n"
    ),
    "main.py": (
        "from app.core import ExpenseTracker\n\n"
        "def main():\n    tracker = ExpenseTracker()\n    tracker.add('coffee', 3)\n    print(tracker.total())\n\n"
        "if __name__ == '__main__':\n    main()\n"
    ),
    "tests/__init__.py": "",
    "tests/test_core.py": (
        "import unittest\nfrom app.core import ExpenseTracker\n\n"
        "class TrackerTests(unittest.TestCase):\n"
        "    def test_total(self):\n        t = ExpenseTracker()\n        t.add('a', 2)\n        t.add('b', 3)\n"
        "        self.assertEqual(t.total(), 5)\n\n"
        "    def test_rejects_non_positive(self):\n        with self.assertRaises(ValueError):\n"
        "            ExpenseTracker().add('x', 0)\n\nif __name__ == '__main__':\n    unittest.main()\n"
    ),
    "README.md": "# Expense tracker\n\nRun `python main.py`. Tests: `python -m unittest discover`.\n",
}


def architecture_json(file_map=EXPENSE_FILES, **overrides) -> str:
    data = {
        "app_type": "cli_app", "summary": "A small expense tracker with a core module and tests.", "language": "Python",
        "stack": ["Python 3", "unittest"], "modules": ["app.core"],
        "entities": [{"name": "Expense", "fields": ["description", "amount"]}], "endpoints": [],
        "files": [{"path": p, "purpose": f"Purpose of {p}"} for p in file_map], "dependencies": [],
        "decisions": [{"topic": "Storage", "choice": "In memory", "reason": "Keeps the example small"}],
    }
    data.update(overrides)
    return json.dumps(data)


class FakeModel(LLMProvider):
    """Answers the Architect's JSON request with `architecture` and each file request with that file's content.
    `mutate(path, attempt_number, content)` lets a test corrupt chosen answers."""

    name = "fake-model"

    def __init__(self, files=None, architecture=None, mutate=None, data_model=None):
        self.files = EXPENSE_FILES if files is None else files
        self.architecture = architecture if architecture is not None else architecture_json(self.files)
        self.data_model = data_model   # the answer to the Architect's separate data-model request (None: answer it like any JSON request)
        self.mutate = mutate
        self.calls = []
        self.requests_per_file = {}

    def complete(self, system, prompt, *, max_tokens=2000, json_mode=False, timeout=120):
        self.calls.append(prompt)
        if json_mode:
            if self.data_model is not None and "Design the database for this project" in prompt:
                return json.dumps(self.data_model)
            return self.architecture
        match = re.search(r"Write the file '([^']+)'", prompt)
        path = match.group(1)
        number = self.requests_per_file[path] = self.requests_per_file.get(path, 0) + 1
        content = self.files[path]
        if self.mutate:
            content = self.mutate(path, number, content)
        return f"Here you go:\n```python\n{content}```\n"
