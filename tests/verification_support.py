"""Shared set-up for the Reviewer and Tester tests: a run whose workspace holds exactly the files a test names.

Nothing here runs project code. Files are written through the real Workspace so records and checksums are genuine.
"""

import tempfile
import unittest
from pathlib import Path

from aether.context import ProjectContext, RunStore
from aether.models import Plan, PlanStep, TaskBrief
from aether.workspace import Workspace


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name))

    def make_run(self, files: dict[str, str], requirement: str = "A small tool", features=(), steps: int = 0) -> ProjectContext:
        context = ProjectContext.new(requirement)
        context.brief = TaskBrief(requirement, list(features))
        if steps:
            context.plan = Plan(requirement, "test", [PlanStep("Build", f"step {n}") for n in range(1, steps + 1)])
        if files:
            workspace = Workspace(self.store.workspace_dir(context.run_id))
            context.files = [workspace.write_text(path, text, author="Developer") for path, text in files.items()]
        return context

    def snapshot(self, context: ProjectContext) -> dict[str, bytes]:
        root = self.store.workspace_dir(context.run_id)
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}


CLEAN = {
    "app.py": '"""A tiny app."""\n\n\ndef add(a, b):\n    """Add two numbers."""\n    return a + b\n',
    "tests/test_app.py": "import unittest\n\nfrom app import add\n\n\nclass AddTests(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n",
    "README.md": "# Tiny\n",
}
