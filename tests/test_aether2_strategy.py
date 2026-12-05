"""AETHER 2.0 Mission 2: strategy choice at approval, fallback to a template after failed generation, the structured
validation record, and the agent list used to resume a run. Real Manager, RunStore and Workspace; only the model is faked."""

import json
import tempfile
import unittest
from pathlib import Path

from aether.architect import architecture_from_context
from aether.context import AWAITING_APPROVAL, COMPLETED, DONE, FAILED, RunStore
from aether.developer import STRATEGY_REQUESTED_KEY, VALIDATION_KEY
from aether.manager import ManagerAgent
from aether.orchestration import agents_for_run, build_project_agents
from aether.planner import RuleBasedPlanner
from aether2_support import EXPENSE_FILES, FakeModel

CALCULATOR = "Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers."
EXPENSE = "Build an expense tracker to record my daily spending."


class StrategyCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name))
        self.manager = ManagerAgent(RuleBasedPlanner(), log=lambda message: None)

    def planned(self, requirement, model, requested=None):
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode="ollama", provider=model)
        context = self.manager.run_pipeline(requirement, agents, store=self.store)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        if requested:
            context.notes[STRATEGY_REQUESTED_KEY] = requested   # what the API records when the user chooses
        return context, agents

    def finish(self, context, agents):
        self.manager.approve(context, "A", True, "", self.store)
        return self.manager.resume(context, agents, self.store)

    def written(self, context):
        root = self.store.workspace_dir(context.run_id)
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if root.exists() else []

    def code_calls(self, model):
        return [c for c in model.calls if "Write the file" in c]


class RequestedStrategy(StrategyCase):
    def test_user_can_choose_generation_even_when_a_template_fits(self):
        model = FakeModel()
        context, agents = self.planned(CALCULATOR, model, requested="generated")
        # The checkpoint is reached before the user chooses, so with a fitting template it describes the template.
        self.assertIn("Command-line calculator", [e for e in context.events if e.status == "waiting"][0].detail)
        context = self.finish(context, agents)
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual((context.project_type, context.notes["developer_strategy"]), ("generated", "generated"))
        self.assertEqual(self.written(context), sorted(EXPENSE_FILES))
        validation = json.loads(context.notes[VALIDATION_KEY])
        self.assertEqual((validation["status"], validation["consistency"], validation["files_checked"]), ("passed", "passed", len(EXPENSE_FILES)))

    def test_user_can_choose_the_template_even_though_an_architecture_exists(self):
        model = FakeModel()
        context, agents = self.planned(CALCULATOR, model, requested="template")
        context = self.finish(context, agents)
        self.assertEqual((context.project_type, context.notes["developer_strategy"]), ("calculator", "template"))
        self.assertEqual(self.code_calls(model), [])

    def test_without_a_request_a_fitting_template_wins_and_otherwise_generation_runs(self):
        model = FakeModel()
        context, agents = self.planned(CALCULATOR, model)
        self.assertEqual(self.finish(context, agents).project_type, "calculator")
        context, agents = self.planned(EXPENSE, model)
        self.assertEqual(self.finish(context, agents).project_type, "generated")


class FallbackAfterFailedGeneration(StrategyCase):
    def broken(self):
        return FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "app/core.py" else content)

    def test_a_fitting_template_is_built_when_generation_fails_and_it_is_recorded(self):
        model = self.broken()
        context, agents = self.planned(CALCULATOR, model, requested="generated")
        context = self.finish(context, agents)
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(context.project_type, "calculator")
        self.assertEqual(context.notes["developer_strategy"], "template (fallback after failed generation)")
        self.assertNotIn("app/core.py", self.written(context))            # nothing from the failed generation survived
        self.assertIn("calculator.py", self.written(context))
        validation = json.loads(context.notes[VALIDATION_KEY])
        self.assertEqual(validation["status"], "failed")
        self.assertTrue(any("app/core.py" in p for p in validation["problems"]))
        failures = [e for e in context.events if e.agent == "Developer" and e.status == FAILED]
        self.assertTrue(any("tested template was built instead" in e.detail for e in failures))
        done = [e for e in context.events if e.agent == "Developer" and e.status == DONE][-1]
        self.assertIn("template used because generation failed", done.detail)

    def test_with_no_fitting_template_the_run_fails_and_writes_nothing(self):
        context, agents = self.planned(EXPENSE, self.broken(), requested="generated")
        context = self.finish(context, agents)
        self.assertEqual(context.status, "failed")
        self.assertEqual(self.written(context), [])
        self.assertEqual(json.loads(context.notes[VALIDATION_KEY])["status"], "failed")


class ResumeAgents(StrategyCase):
    def test_runs_without_an_architecture_resume_with_todays_agents(self):
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode="off")
        context = self.manager.run_pipeline(CALCULATOR, agents, store=self.store)
        self.assertIsNone(architecture_from_context(context))
        self.assertEqual([a.name for a in agents_for_run(self.store, context)], ["Planner", "Developer"])

    def test_runs_with_an_architecture_resume_with_the_generating_developer_and_report_progress(self):
        events = []
        context, _ = self.planned(EXPENSE, FakeModel())
        agents = agents_for_run(self.store, context, provider=FakeModel(), progress=events.append)
        self.assertEqual([a.name for a in agents], ["Planner", "Architect", "Developer"])
        context = self.finish(context, agents)
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual([e["number"] for e in events if e["stage"] == "file"], list(range(1, len(EXPENSE_FILES) + 1)))
        # the Architect was not run a second time
        self.assertEqual(len([e for e in context.events if e.agent == "Architect" and e.status == DONE]), 1)


if __name__ == "__main__":
    unittest.main()
