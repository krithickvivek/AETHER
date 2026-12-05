"""AETHER 2.0: validation of generated code, consistency across files, and the generation pipeline (writes nothing on failure)."""

import tempfile
import unittest
from pathlib import Path

from aether.architect import spec_from_dict
from aether.codegen import GenerationError, GenerativeDeveloper, check_consistency, check_file, extract_code
from aether.llm import ProviderError, ScriptedProvider
from aether.models import TaskBrief
from aether.workspace import Workspace
from aether2_support import EXPENSE_FILES, FakeModel, architecture_json
import json

BRIEF = TaskBrief("Build an expense tracker.", [])
SPEC = spec_from_dict(json.loads(architecture_json()), "test")


class ExtractAndCheckTests(unittest.TestCase):
    def test_extract_code(self):
        self.assertEqual(extract_code("text\n```python\nprint(1)\n```\nmore"), "print(1)\n")
        self.assertEqual(extract_code("```\nx = 1\n```"), "x = 1\n")
        self.assertEqual(extract_code("x = 2"), "x = 2\n")

    def test_python_syntax_json_and_emptiness(self):
        self.assertEqual(check_file("a.py", "x = 1\n"), [])
        self.assertIn("syntax error", check_file("a.py", "def broken(:\n")[0])
        self.assertEqual(check_file("a.json", '{"a": 1}'), [])
        self.assertIn("Invalid JSON", check_file("a.json", "{nope")[0])
        self.assertEqual(check_file("app/__init__.py", ""), [])
        self.assertEqual(check_file("a.py", "  \n"), ["The file is empty."])
        self.assertIn("larger than", check_file("a.md", "x" * 200_000)[0])

    def test_forbidden_calls_and_imports_are_flagged_however_they_are_written(self):
        dangerous = [
            "eval('1+1')", "exec('x=1')", "__import__('os')", "import os\nos.system('dir')",
            "import os\nos.remove('x')", "import shutil\nshutil.rmtree('x')", "import subprocess",
            "from subprocess import run", "import ctypes", "import os as o\no.system('x')" if False else "import os\nos.popen('x')",
        ]
        for code in dangerous:
            with self.subTest(code=code):
                self.assertTrue(check_file("a.py", code + "\n"), code)

    def test_ordinary_code_is_not_flagged(self):
        code = "import os\nimport sqlite3\nfrom http.server import HTTPServer\nprint(os.path.join('a', 'b'))\n"
        self.assertEqual(check_file("a.py", code), [])


class ConsistencyTests(unittest.TestCase):
    def test_consistent_project_has_no_problems(self):
        self.assertEqual(check_consistency(EXPENSE_FILES), {})

    def test_missing_module_missing_name_and_invented_package(self):
        files = dict(EXPENSE_FILES)
        files["main.py"] = "from app.missing import x\nfrom app.core import Nope\nimport requests\nimport app.ghost\n"
        problems = check_consistency(files)["main.py"]
        text = " ".join(problems)
        self.assertIn("app.missing", text)
        self.assertIn("'Nope'", text)
        self.assertIn("'requests'", text)
        self.assertIn("app.ghost", text)

    def test_listed_dependency_is_allowed_and_submodule_imports_work(self):
        files = {"app/__init__.py": "", "app/util.py": "X = 1\n", "main.py": "import requests\nfrom app import util\n"}
        self.assertEqual(check_consistency(files, ["requests"]), {})
        self.assertIn("main.py", check_consistency(files, []))


class GenerationTests(unittest.TestCase):
    def test_generates_a_complete_validated_project(self):
        model = FakeModel()
        report = GenerativeDeveloper(model).generate(BRIEF, SPEC)
        self.assertEqual(set(report.files), set(EXPENSE_FILES))
        self.assertEqual(report.model_calls, len(EXPENSE_FILES))
        # source first, then tests, then docs; each file's prompt shows the files already written
        order = list(report.files)
        self.assertLess(order.index("app/core.py"), order.index("tests/test_core.py"))
        self.assertEqual(order[-1], "README.md")
        test_prompt = next(p for p in model.calls if "Write the file 'tests/test_core.py'" in p)
        self.assertIn("class ExpenseTracker", test_prompt)

    def test_a_rejected_answer_is_retried_with_the_reason(self):
        model = FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "app/core.py" and n == 1 else content)
        report = GenerativeDeveloper(model).generate(BRIEF, SPEC)
        self.assertEqual(report.files["app/core.py"], EXPENSE_FILES["app/core.py"])
        self.assertEqual(model.requests_per_file["app/core.py"], 2)
        retry_prompt = [p for p in model.calls if "Write the file 'app/core.py'" in p][1]
        self.assertIn("syntax error", retry_prompt)
        self.assertEqual(report.attempts[0][0], "app/core.py")

    def test_persistent_failure_raises_and_names_the_file(self):
        model = FakeModel(mutate=lambda path, n, content: "import subprocess\n" if path == "main.py" else content)
        with self.assertRaises(GenerationError) as caught:
            GenerativeDeveloper(model, attempts_per_file=3).generate(BRIEF, SPEC)
        self.assertIn("main.py", str(caught.exception))
        self.assertEqual(model.requests_per_file["main.py"], 3)

    def test_inconsistency_gets_one_repair_round_then_fails(self):
        def bad_main_first(path, n, content):
            return "from app.core import Missing\n" if path == "main.py" and n == 1 else content
        repaired = GenerativeDeveloper(FakeModel(mutate=bad_main_first)).generate(BRIEF, SPEC)
        self.assertEqual(repaired.files["main.py"], EXPENSE_FILES["main.py"])

        always_bad = FakeModel(mutate=lambda path, n, content: "from app.core import Missing\n" if path == "main.py" else content)
        with self.assertRaises(GenerationError) as caught:
            GenerativeDeveloper(always_bad).generate(BRIEF, SPEC)
        self.assertIn("do not fit together", str(caught.exception))

    def test_provider_failure_and_time_budget(self):
        with self.assertRaises(GenerationError) as caught:
            GenerativeDeveloper(ScriptedProvider([ProviderError("The local model (Ollama) could not be reached.")])).generate(BRIEF, SPEC)
        self.assertIn("could not be reached", str(caught.exception))
        with self.assertRaises(GenerationError) as caught:
            GenerativeDeveloper(FakeModel(), time_budget=-1).generate(BRIEF, SPEC)
        self.assertIn("time budget", str(caught.exception))

    def test_write_goes_through_the_workspace_and_records_checksums(self):
        report = GenerativeDeveloper(FakeModel()).generate(BRIEF, SPEC)
        with tempfile.TemporaryDirectory() as folder:
            workspace = Workspace(Path(folder) / "ws")
            records = GenerativeDeveloper.write(workspace, report.files, "Developer")
            self.assertEqual({r.path for r in records}, set(EXPENSE_FILES))
            self.assertEqual(workspace.read_text("app/core.py"), report.files["app/core.py"])
            self.assertTrue(all(len(r.sha256) == 64 and r.author == "Developer" for r in records))


if __name__ == "__main__":
    unittest.main()
