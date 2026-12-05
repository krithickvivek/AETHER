"""AETHER 2.0 integration: the REAL Manager, RunStore, Workspace and agents, with only the language model faked.

Covers the whole path Requirement -> Planner -> Architect -> Checkpoint A -> approve -> Developer -> files on disk, the
strategy choice (template vs generated), failure and rejection (nothing written), retry, and persistence/resume."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from aether.agents import Agent, AgentResult
from aether.architect import architecture_from_context
from aether.context import AWAITING_APPROVAL, CANCELLED, COMPLETED, DONE, FAILED, RunStore
from aether.manager import ManagerAgent
from aether.orchestration import RetryingAgent, build_project_agents
from aether.planner import RuleBasedPlanner
from aether2_support import EXPENSE_FILES, FakeModel

EXPENSE = "Build an expense tracker to record my daily spending."
CALCULATOR = "Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers."


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name))
        self.manager = ManagerAgent(RuleBasedPlanner(), log=lambda message: None)

    def start(self, requirement, model=None, mode="ollama"):
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode=mode, provider=model)
        return self.manager.run_pipeline(requirement, agents, store=self.store), agents

    def workspace(self, context):
        return self.store.workspace_dir(context.run_id)

    def file_hashes(self, context):
        root = self.workspace(context)
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}


class GeneratedProjectFlow(PipelineCase):
    def test_requirement_without_a_template_is_planned_architected_approved_and_generated(self):
        model = FakeModel()
        context, agents = self.start(EXPENSE, model)

        # Stops at the checkpoint with the architecture already on record and NOTHING written.
        self.assertEqual(context.status, AWAITING_APPROVAL)
        spec = architecture_from_context(context)
        self.assertEqual(spec.source, "fake-model")
        self.assertEqual(self.file_hashes(context), {})
        self.assertEqual([c for c in model.calls if "Write the file" in c], [])
        names = [(e.agent, e.status) for e in context.events]
        self.assertIn(("Architect", DONE), names)
        waiting = [e for e in context.events if e.status == "waiting"][0]
        self.assertIn("Generated from the cli app architecture: 6 files planned", waiting.detail)

        self.manager.approve(context, "A", True, "go", self.store)
        context = self.manager.resume(context, agents, self.store)

        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(context.project_type, "generated")
        self.assertEqual(context.notes["developer_strategy"], "generated")
        self.assertEqual({f.path for f in context.files}, set(EXPENSE_FILES))
        for record in context.files:     # every recorded file is really on disk with the recorded checksum
            data = (self.workspace(context) / record.path).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), record.sha256)
            self.assertEqual(len(data), record.size)

        # Persistence: the saved run reloads with the same files, notes and architecture.
        loaded = self.store.load(context.run_id)
        self.assertEqual([f.path for f in loaded.files], [f.path for f in context.files])
        self.assertEqual(architecture_from_context(loaded).to_dict(), spec.to_dict())

    def test_rejection_after_the_architecture_writes_nothing_and_asks_the_model_for_no_code(self):
        model = FakeModel()
        context, agents = self.start(EXPENSE, model)
        self.manager.approve(context, "A", False, "no", self.store)
        context = self.manager.resume(context, agents, self.store)
        self.assertEqual(context.status, CANCELLED)
        self.assertEqual(self.file_hashes(context), {})
        self.assertEqual([c for c in model.calls if "Write the file" in c], [])

    def test_generation_failure_fails_the_run_and_leaves_no_partial_project(self):
        model = FakeModel(mutate=lambda path, n, content: "def broken(:\n" if path == "tests/test_core.py" else content)
        context, agents = self.start(EXPENSE, model)
        self.manager.approve(context, "A", True, "", self.store)
        context = self.manager.resume(context, agents, self.store)
        self.assertEqual(context.status, "failed")
        developer = [e for e in context.events if e.agent == "Developer" and e.status == FAILED][-1]
        self.assertIn("no files were written", developer.detail)
        self.assertIn("tests/test_core.py", developer.detail)
        self.assertEqual(self.file_hashes(context), {})          # app/core.py was generated and valid, yet not written
        self.assertEqual(context.files, [])
        self.assertIn("tests/test_core.py", context.notes["developer_problems"])

    def test_retries_are_visible_in_the_activity_log(self):
        model = FakeModel(mutate=lambda path, n, content: "import subprocess\n" if path == "app/core.py" and n == 1 else content)
        context, agents = self.start(EXPENSE, model)
        self.manager.approve(context, "A", True, "", self.store)
        context = self.manager.resume(context, agents, self.store)
        self.assertEqual(context.status, COMPLETED)
        retried = [e for e in context.events if e.action == "Write app/core.py"]
        self.assertEqual(len(retried), 1)
        self.assertIn("Forbidden import", retried[0].detail)

    def test_unreachable_model_falls_back_to_the_rule_architect_and_generation_then_fails_cleanly(self):
        from aether.llm import ProviderError, ScriptedProvider
        model = ScriptedProvider([ProviderError("The local model (Ollama) could not be reached.")])
        context, agents = self.start(EXPENSE, model)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        self.assertEqual(architecture_from_context(context).source, "rule-based")
        self.assertIn("architect_fallback", context.notes)
        self.manager.approve(context, "A", True, "", self.store)
        context = self.manager.resume(context, agents, self.store)
        self.assertEqual(context.status, "failed")
        self.assertEqual(self.file_hashes(context), {})


class StrategyChoice(PipelineCase):
    def test_a_fitting_template_is_used_and_is_byte_identical_to_the_default_pipeline(self):
        model = FakeModel()
        generated_on, agents_on = self.start(CALCULATOR, model)
        self.manager.approve(generated_on, "A", True, "", self.store)
        generated_on = self.manager.resume(generated_on, agents_on, self.store)

        default_agents = build_project_agents(self.store, RuleBasedPlanner(), mode="off")
        default = self.manager.run_pipeline(CALCULATOR, default_agents, store=self.store)
        self.manager.approve(default, "A", True, "", self.store)
        default = self.manager.resume(default, default_agents, self.store)

        self.assertEqual(generated_on.project_type, "calculator")
        self.assertEqual(generated_on.notes["developer_strategy"], "template")
        self.assertEqual(self.file_hashes(generated_on), self.file_hashes(default))
        self.assertEqual([c for c in model.calls if "Write the file" in c], [])   # the model wrote no code

    def test_with_generation_off_the_pipeline_is_todays_and_unsupported_requirements_fail_as_before(self):
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode="off")
        self.assertEqual([a.name for a in agents], ["Planner", "Developer"])
        context = self.manager.run_pipeline(EXPENSE, agents, store=self.store)
        self.manager.approve(context, "A", True, "", self.store)
        context = self.manager.resume(context, agents, self.store)
        self.assertEqual(context.status, "failed")
        failure = [e for e in context.events if e.agent == "Developer" and e.status == FAILED][-1]
        self.assertIn("Unsupported requirement: no template fits it", failure.detail)

    def test_generation_on_adds_exactly_the_architect_agent(self):
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode="ollama", provider=FakeModel())
        self.assertEqual([a.name for a in agents], ["Planner", "Architect", "Developer"])
        self.assertEqual(agents[-1].checkpoint, "A")


class Flaky(Agent):
    name, action = "Flaky", "Do work"

    def __init__(self, failures, crash=False):
        self.failures, self.crash, self.runs = failures, crash, 0

    def run(self, context):
        self.runs += 1
        if self.runs <= self.failures:
            if self.crash:
                raise RuntimeError("boom")
            return AgentResult(FAILED, f"failure {self.runs}", updates={"project_type": "partial"})
        return AgentResult(DONE, "worked", updates={"project_type": "final"})


class RetryingAgentTests(PipelineCase):
    def run_with(self, agent):
        return self.manager.run_pipeline(EXPENSE, [RetryingAgent(agent, attempts=3)], store=self.store)

    def test_succeeds_on_a_later_attempt_and_records_the_failed_ones(self):
        agent = Flaky(failures=2)
        context = self.run_with(agent)
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(agent.runs, 3)
        self.assertEqual(context.project_type, "final")        # state from a failed attempt did not leak
        failed = [e for e in context.events if e.agent == "Flaky" and e.status == FAILED]
        self.assertEqual([e.action for e in failed], ["Do work (attempt 1 of 3)", "Do work (attempt 2 of 3)"])

    def test_exhausted_retries_fail_the_run_and_a_crash_counts_as_a_failure(self):
        for crash in (False, True):
            with self.subTest(crash=crash):
                agent = Flaky(failures=99, crash=crash)
                context = self.run_with(agent)
                self.assertEqual(context.status, "failed")
                self.assertEqual(agent.runs, 3)
                # Same as an unwrapped agent: the Manager keeps what the FINAL failed attempt reported (the template
                # Developer reports partly written files this way). A crash reports nothing, so nothing is kept.
                self.assertEqual(context.project_type, None if crash else "partial")

    def test_wrapper_looks_like_the_inner_agent_and_validates_attempts(self):
        inner = build_project_agents(self.store, mode="off")[-1]
        wrapped = RetryingAgent(inner)
        self.assertEqual((wrapped.name, wrapped.action, wrapped.checkpoint), (inner.name, inner.action, "A"))
        with self.assertRaises(ValueError):
            RetryingAgent(inner, attempts=0)


if __name__ == "__main__":
    unittest.main()
