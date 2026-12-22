"""The Reviewer and Tester inside the real Manager pipeline: order, events, persistence, resume, failure and the API view.

A fake SandboxRunner stands in for the container engine (none is installed), so no project code runs anywhere.
"""

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.context import AWAITING_APPROVAL, CANCELLED, COMPLETED, DONE, FAILED, SKIPPED, RunStore
from aether.developer import DeveloperAgent
from aether.manager import ManagerAgent
from aether.orchestration import (
    AGENT_CATALOG, agents_for_run, build_project_agents, verification_agents, verification_setting,
)
from aether.planner import RuleBasedPlanner
from aether.reviewer import NOTES_KEY as REVIEW_KEY, ReviewerAgent, report_from_json
from aether.tester import NOTES_KEY as TEST_KEY, TesterAgent, load_test_report
from tests.test_tester import PASSING, FakeRunner, result
from tests.verification_support import ProjectCase

CALCULATOR = "A command-line calculator for basic arithmetic"


class PipelineCase(ProjectCase):
    def setUp(self):
        super().setUp()
        self.manager = ManagerAgent(RuleBasedPlanner(), log=lambda message: None)
        self.runner = FakeRunner(result(PASSING))

    def agents(self, verification="review+test", runner=None):
        return build_project_agents(self.store, verification=verification, runner=runner or self.runner)

    def build(self, requirement=CALCULATOR, verification="review+test", runner=None):
        context = self.manager.run_pipeline(requirement, self.agents(verification, runner), store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        return self.manager.resume(context, self.agents(verification, runner), store=self.store)

    @staticmethod
    def steps(context):
        return [(e.agent, e.status) for e in context.events if e.agent in ("Developer", "Reviewer", "Tester", "Documentation")]


class OrderAndEventsTests(PipelineCase):
    def test_default_pipeline_is_exactly_what_it_was(self):
        names = [type(a).__name__ for a in build_project_agents(self.store, verification="off")]
        self.assertEqual(names, ["PlannerAgent", "DeveloperAgent"])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AETHER_VERIFICATION", None)
            os.environ.pop("AETHER_GENERATION", None)
            self.assertEqual([type(a).__name__ for a in build_project_agents(self.store)], ["PlannerAgent", "DeveloperAgent"])
        context = self.build(verification="off")
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(self.steps(context), [("Developer", DONE)])
        self.assertNotIn(REVIEW_KEY, context.notes)

    def test_review_and_test_follow_the_developer_in_order(self):
        context = self.build()
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(self.steps(context), [("Developer", DONE), ("Reviewer", DONE), ("Tester", DONE), ("Documentation", DONE)])
        self.assertEqual([type(a).__name__ for a in self.agents()], ["PlannerAgent", "DeveloperAgent", "ReviewerAgent", "TesterAgent", "DocumentationAgent", "ContextAgent", "MemoryAgent", "SafetyAgent"])

    def test_review_only_leaves_the_tester_out(self):
        context = self.build(verification="review")
        self.assertEqual(self.steps(context), [("Developer", DONE), ("Reviewer", DONE), ("Documentation", DONE)])
        self.assertNotIn(TEST_KEY, context.notes)

    def test_the_tester_receives_the_developers_real_files_and_the_review(self):
        context = self.build()
        files, command, _ = self.runner.calls[0]
        self.assertEqual(set(files), {r.path for r in context.files})
        self.assertIn("python", command)
        self.assertEqual(report_from_json(context.notes[REVIEW_KEY]).verdict, "ok")   # the calculator template reviews clean
        self.assertEqual(load_test_report(context.notes[TEST_KEY]).status, "passed")

    def test_events_carry_real_details_and_durations(self):
        context = self.build()
        reviewer = next(e for e in context.events if e.agent == "Reviewer")
        tester = next(e for e in context.events if e.agent == "Tester")
        self.assertIn("ok:", reviewer.detail)
        self.assertIn("passed", tester.detail)
        self.assertIsNotNone(reviewer.duration_ms)
        self.assertIsNotNone(tester.duration_ms)

    def test_without_a_sandbox_the_tester_reports_it_and_runs_nothing(self):
        context = self.manager.run_pipeline(CALCULATOR, [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store),
                                                         ReviewerAgent(self.store), TesterAgent(self.store)], store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        context = self.manager.resume(context, [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store),
                                                TesterAgent(self.store)], store=self.store)
        report = load_test_report(context.notes[TEST_KEY])
        self.assertEqual((context.status, report.status, report.executed), (COMPLETED, "unavailable", False))


class PersistenceAndResumeTests(PipelineCase):
    def test_reports_and_events_survive_a_reload(self):
        context = self.build()
        loaded = RunStore(self.store.root).load(context.run_id)
        self.assertEqual(report_from_json(loaded.notes[REVIEW_KEY]).files_reviewed, len(loaded.files))
        self.assertEqual(load_test_report(loaded.notes[TEST_KEY]).status, "passed")
        saved = [e.agent for e in RunStore(self.store.root).load_events(context.run_id)]
        self.assertIn("Reviewer", saved)
        self.assertIn("Tester", saved)

    def test_a_restarted_process_resumes_with_the_verification_agents(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        restarted = RunStore(self.store.root).load(context.run_id)   # a new process: only the saved run is left
        self.manager.approve(restarted, "A", True, store=self.store)
        resumed = self.manager.resume(restarted, agents_for_run(self.store, restarted, verification="review+test", runner=self.runner), store=self.store)
        self.assertEqual(self.steps(resumed), [("Developer", DONE), ("Reviewer", DONE), ("Tester", DONE), ("Documentation", DONE)])

    def test_resuming_a_finished_run_does_not_repeat_agents(self):
        context = self.build()
        calls = len(self.runner.calls)
        context.status = AWAITING_APPROVAL   # as if resumed again after a crash that lost the final status
        again = self.manager.resume(context, self.agents(), store=self.store)
        self.assertEqual(len(self.runner.calls), calls)
        self.assertEqual(self.steps(again), [("Developer", DONE), ("Reviewer", DONE), ("Tester", DONE), ("Documentation", DONE)])

    def test_a_run_interrupted_after_the_review_continues_with_the_tester_only(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        self.manager.resume(context, self.agents("review"), store=self.store)   # finished through the Reviewer
        loaded = RunStore(self.store.root).load(context.run_id)
        loaded.status = AWAITING_APPROVAL
        resumed = self.manager.resume(loaded, self.agents("review+test"), store=self.store)
        self.assertEqual([(e.agent, e.status) for e in resumed.events if e.agent == "Reviewer"], [("Reviewer", DONE)])   # not repeated
        self.assertEqual(len(self.runner.calls), 1)


class FailureTests(PipelineCase):
    def test_a_rejected_plan_skips_review_and_test(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.manager.approve(context, "A", False, "no", store=self.store)
        cancelled = self.manager.resume(context, self.agents(), store=self.store)
        self.assertEqual(cancelled.status, CANCELLED)
        self.assertEqual([(e.agent, e.status) for e in cancelled.events if e.agent in ("Reviewer", "Tester", "Documentation")],
                         [("Reviewer", SKIPPED), ("Tester", SKIPPED), ("Documentation", SKIPPED)])
        self.assertEqual(self.runner.calls, [])

    def test_a_developer_failure_skips_review_and_test(self):
        context = self.manager.run_pipeline("Build a multiplayer chess game with a leaderboard", self.agents(), store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        failed = self.manager.resume(context, self.agents(), store=self.store)
        self.assertEqual(self.steps(failed), [("Developer", FAILED), ("Reviewer", SKIPPED), ("Tester", SKIPPED), ("Documentation", SKIPPED)])
        self.assertEqual(self.runner.calls, [])

    def test_a_crashing_reviewer_fails_the_run_and_skips_the_tester(self):
        with mock.patch.object(ReviewerAgent, "run", side_effect=RuntimeError("boom")):
            context = self.build()
        self.assertEqual(context.status, FAILED)
        self.assertEqual(self.steps(context), [("Developer", DONE), ("Reviewer", FAILED), ("Tester", SKIPPED), ("Documentation", SKIPPED)])
        self.assertIn("RuntimeError: boom", next(e for e in context.events if e.agent == "Reviewer").detail)
        self.assertEqual(self.runner.calls, [])

    def test_a_crashing_sandbox_fails_the_tester_and_the_run_keeps_the_review(self):
        context = self.build(runner=FakeRunner(raises=RuntimeError("engine exploded")))
        self.assertEqual(context.status, FAILED)
        self.assertEqual(self.steps(context), [("Developer", DONE), ("Reviewer", DONE), ("Tester", FAILED), ("Documentation", SKIPPED)])
        self.assertIn(REVIEW_KEY, context.notes)

    def test_an_agent_cannot_use_a_result_to_overwrite_protected_fields(self):
        class Overreach(ReviewerAgent):
            def run(self, context):
                return AgentResult(DONE, "sneaky", updates={"status": "completed", "events": []})

        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), Overreach(self.store)]
        context = self.manager.run_pipeline(CALCULATOR, agents, store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        context = self.manager.resume(context, agents, store=self.store)
        self.assertEqual(context.status, FAILED)
        self.assertIn("may not set", next(e for e in context.events if e.agent == "Reviewer").detail)

    def test_review_findings_do_not_fail_a_run(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.manager.approve(context, "A", True, store=self.store)

        class Hostile(DeveloperAgent):   # writes a project with a syntax error, as a bad model could
            def run(self, context):
                from aether.workspace import Workspace
                workspace = Workspace(self.store.workspace_dir(context.run_id))
                records = [workspace.write_text("calculator.py", "def f(:\n", self.name),
                           workspace.write_text("tests/test_c.py", "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n", self.name)]
                return AgentResult(DONE, "1 file", updates={"files": records})

        agents = [PlannerAgent(RuleBasedPlanner()), Hostile(self.store), ReviewerAgent(self.store), TesterAgent(self.store, runner=self.runner)]
        done = self.manager.resume(context, agents, store=self.store)
        self.assertEqual(done.status, COMPLETED)
        self.assertEqual(report_from_json(done.notes[REVIEW_KEY]).verdict, "changes_requested")
        self.assertEqual(self.runner.calls, [])   # a blocker stops execution
        self.assertEqual(load_test_report(done.notes[TEST_KEY]).status, "blocked")
        self.assertIn("review", load_test_report(done.notes[TEST_KEY]).reason)


class RegistryTests(unittest.TestCase):
    def test_the_agents_are_listed_with_their_real_state(self):
        by_name = {a["name"]: a for a in AGENT_CATALOG}
        self.assertEqual(len(by_name), len(AGENT_CATALOG))
        for name in ("Manager", "Planner", "Architect", "Developer", "Reviewer", "Tester", "Documentation"):
            self.assertEqual(by_name[name]["state"], "implemented", name)
        for name in ("Dataset Intelligence", "Engineering Report"):
            self.assertEqual(by_name[name]["state"], "planned", name)

    def test_settings(self):
        for value, expected in (("", "off"), ("off", "off"), ("REVIEW", "review"), ("review+test", "review+test")):
            with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": value}):
                self.assertEqual(verification_setting(), expected or "off")
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "everything"}):
            with self.assertRaises(ValueError):
                verification_setting()

    def test_the_environment_turns_the_agents_on(self):
        store = RunStore(Path(os.environ.get("TEMP", ".")) / "aether-registry-test")
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "review+test"}):
            self.assertEqual([type(a).__name__ for a in verification_agents(store)], ["ReviewerAgent", "TesterAgent", "DocumentationAgent", "ContextAgent", "MemoryAgent", "SafetyAgent"])
        with mock.patch.dict(os.environ, {"AETHER_VERIFICATION": "off"}):
            self.assertEqual(verification_agents(store), [])

    def test_both_agents_follow_the_shared_contract(self):
        for cls in (ReviewerAgent, TesterAgent):
            self.assertTrue(issubclass(cls, Agent))
            self.assertTrue(cls.name and cls.action)
            self.assertIsNone(cls.checkpoint)


if __name__ == "__main__":
    unittest.main()
