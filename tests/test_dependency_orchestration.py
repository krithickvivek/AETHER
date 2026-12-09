"""Dependency-aware orchestration: agents start when what they need is done, failures only block what depends on them,
agents can raise issues and clarification requests, and every message links to its event and status.

Real Manager and RunStore; small test agents declare their own dependencies so the scheduling rules are checked directly.
"""

import json
import unittest

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.context import AWAITING_APPROVAL, COMPLETED, DONE, FAILED, SKIPPED, ProjectContext
from aether.developer import DeveloperAgent
from aether.manager import ManagerAgent
from aether.messages import PLAN_KEY, handoffs, load_messages, plan_entries, send
from aether.directory import run_states
from aether.planner import RuleBasedPlanner
from aether.reviewer import ReviewerAgent
from aether.documentation import DocumentationAgent
from tests.verification_support import ProjectCase

CALC = "A command-line calculator for basic arithmetic"


def agent(name, deps, status=DONE, raises=None, fail=False, log=None):
    class Probe(Agent):
        action = f"{name} work"

        def run(self, context):
            if log is not None:
                log.append(name)
            if fail:
                raise RuntimeError(f"{name} broke")
            return AgentResult(status, f"{name} did it", raised=raises or [])

    Probe.name = name
    Probe.depends_on = deps
    return Probe()


class SchedulerCase(ProjectCase):
    def setUp(self):
        super().setUp()
        self.manager = ManagerAgent(RuleBasedPlanner(), log=lambda message: None)

    def run_all(self, agents):
        return self.manager.run_pipeline(CALC, agents, store=self.store)

    def events(self, context):
        return [(e.agent, e.status) for e in context.events if e.agent not in ("Manager", "User")]


class SchedulingTests(SchedulerCase):
    def test_an_agent_starts_when_its_dependencies_are_done_not_by_list_position(self):
        order = []
        agents = [agent("Late", ("Early",), log=order), agent("Early", (), log=order), agent("Alone", (), log=order)]
        context = self.run_all(agents)
        self.assertEqual(order, ["Early", "Late", "Alone"])   # Late waited for Early; list order decides among the ready ones
        self.assertEqual(context.status, COMPLETED)

    def test_a_failure_blocks_only_what_depends_on_it(self):
        log = []
        agents = [agent("A", (), fail=True, log=log), agent("B", ("A",), log=log), agent("C", (), log=log), agent("D", ("C",), log=log)]
        context = self.run_all(agents)
        self.assertEqual(self.events(context), [("A", FAILED), ("B", SKIPPED), ("C", DONE), ("D", DONE)])
        self.assertEqual(log, ["A", "C", "D"])
        self.assertEqual(context.status, FAILED)   # still not reported as success
        skipped = next(e for e in context.events if e.agent == "B")
        self.assertIn("A did not complete", skipped.detail)
        notice = next(m for m in load_messages(context) if m.kind == "notice")
        self.assertEqual((notice.recipient, notice.status), ("B", "skipped"))

    def test_skips_propagate_to_everything_downstream(self):
        context = self.run_all([agent("A", (), fail=True), agent("B", ("A",)), agent("C", ("B",))])
        self.assertEqual(self.events(context), [("A", FAILED), ("B", SKIPPED), ("C", SKIPPED)])

    def test_undeclared_dependencies_mean_a_plain_sequence(self):
        context = self.run_all([agent("A", None, fail=True), agent("B", None), agent("C", None)])
        self.assertEqual(self.events(context), [("A", FAILED), ("B", SKIPPED), ("C", SKIPPED)])

    def test_dependencies_on_agents_not_in_the_run_are_ignored(self):
        context = self.run_all([agent("A", ("Ghost",))])
        self.assertEqual(self.events(context), [("A", DONE)])
        self.assertEqual(plan_entries(context)[0]["depends_on"], [])

    def test_a_dependency_cycle_is_reported_not_looped(self):
        context = self.run_all([agent("A", ("B",)), agent("B", ("A",))])
        self.assertEqual(self.events(context), [("A", SKIPPED), ("B", SKIPPED)])
        self.assertEqual(context.status, FAILED)

    def test_the_plan_is_recorded_with_its_dependencies(self):
        context = self.run_all([agent("A", ()), agent("B", ("A",))])
        self.assertEqual(plan_entries(context), [{"name": "A", "action": "A work", "depends_on": []}, {"name": "B", "action": "B work", "depends_on": ["A"]}])
        context.notes[PLAN_KEY] = "garbage"
        self.assertEqual(plan_entries(context), [])

    def test_an_unapproved_checkpoint_is_a_barrier(self):
        log = []
        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), agent("Independent", (), log=log)]
        context = self.run_all(agents)
        self.assertEqual(context.status, AWAITING_APPROVAL)
        self.assertEqual(log, [])   # nothing after the checkpoint starts before the human approves
        self.manager.approve(context, "A", True, store=self.store)
        self.manager.resume(context, agents, store=self.store)
        self.assertEqual(log, ["Independent"])


class RaisedItemTests(SchedulerCase):
    def test_issues_and_clarifications_are_recorded_as_messages_linked_to_the_event(self):
        raised = [{"kind": "issue", "summary": "a thing is wrong", "payload": {"where": "x.py"}}, {"kind": "clarification_request", "summary": "which database?"}]
        context = self.run_all([agent("A", (), raises=raised)])
        issue = next(m for m in load_messages(context) if m.kind == "issue")
        clarification = next(m for m in load_messages(context) if m.kind == "clarification_request")
        self.assertEqual((issue.sender, issue.recipient, issue.status, issue.payload), ("A", "Manager", "open", {"where": "x.py"}))
        self.assertEqual((clarification.recipient, clarification.status), ("User", "open"))
        self.assertEqual(context.events[issue.event].agent, "A")
        self.assertEqual(context.status, COMPLETED)   # raising an issue does not by itself fail a run

    def test_odd_raised_items_are_contained(self):
        odd = [{"kind": "weird", "summary": f"s{n}", "payload": "not a dict"} for n in range(16)]
        context = self.run_all([agent("A", (), raises=odd)])
        kinds = [m.kind for m in load_messages(context) if m.kind not in ("delegation", "response")]
        self.assertEqual(len(kinds), 10)   # at most ten per result
        self.assertEqual(set(kinds), {"issue"})
        same = self.run_all([agent("A", (), raises=[{"kind": "issue", "summary": "same"}] * 5)])
        self.assertEqual(len([m for m in load_messages(same) if m.kind == "issue"]), 1)   # identical items are recorded once

    def test_the_reviewer_raises_blocking_findings_and_the_tester_raises_unavailability(self):
        from aether.tester import TesterAgent
        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store), TesterAgent(self.store), DocumentationAgent()]
        context = self.run_all(agents)
        self.manager.approve(context, "A", True, store=self.store)
        context = self.manager.resume(context, agents, store=self.store)
        issues = [m for m in load_messages(context) if m.kind == "issue"]
        self.assertEqual([m.sender for m in issues], ["Tester"])   # the calculator template reviews clean
        self.assertIn("unavailable", issues[0].summary)
        self.assertIn("AETHER_SANDBOX", issues[0].payload["reason"])

    def test_the_developer_asks_for_clarification_when_no_template_fits(self):
        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store)]
        context = self.manager.run_pipeline("Build a multiplayer chess game with a leaderboard", agents, store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        context = self.manager.resume(context, agents, store=self.store)
        question = next(m for m in load_messages(context) if m.kind == "clarification_request")
        self.assertEqual((question.sender, question.recipient), ("Developer", "User"))
        self.assertTrue(question.payload["supported"])


class MessageRecordTests(SchedulerCase):
    def test_every_response_links_to_its_event_and_carries_a_status(self):
        context = self.run_all([agent("A", ()), agent("B", ("A",), fail=True)])
        for message in load_messages(context):
            if message.kind == "response":
                event = context.events[message.event]
                self.assertEqual((event.agent, event.status), (message.sender, message.status))
            if message.kind == "delegation":   # processed: the request ends in how its task ended, and points at its answer
                answer = next(m for m in load_messages(context) if m.kind == "response" and m.task_id == message.task_id)
                self.assertEqual((message.status, answer.parent), (answer.status, message.id))
        self.assertEqual([m.status for m in load_messages(context) if m.kind == "response"], ["done", "failed"])

    def test_old_message_records_without_status_still_load(self):
        context = ProjectContext.new("x")
        context.notes["agent_messages"] = json.dumps([{"id": 1, "run_id": "r", "sender": "A", "recipient": "B", "kind": "notice", "task_id": "", "time": "t", "summary": "s", "payload": {}}])
        message = load_messages(context)[0]
        self.assertEqual((message.status, message.event), ("", None))
        send(context, "A", "B", "notice", "later", status="skipped", event=3)
        self.assertEqual(load_messages(context)[1].event, 3)


class HandoffTests(SchedulerCase):
    def test_handoffs_reflect_recorded_delegations_after_results(self):
        context = self.run_all([agent("A", ()), agent("B", ("A",)), agent("C", ("B",), fail=True), agent("D", ("C",))])
        by = {(h["source"], h["target"]): h for h in handoffs(context)}
        self.assertEqual(by[("A", "B")]["status"], "handed_off")
        self.assertEqual(by[("B", "C")]["status"], "handed_off")
        self.assertEqual(by[("C", "D")]["status"], "blocked")
        self.assertTrue(by[("A", "B")]["task_id"].startswith("t"))

    def test_waiting_while_the_source_has_not_finished(self):
        context = ProjectContext.new("x")
        context.notes[PLAN_KEY] = json.dumps([{"name": "A", "action": "a", "depends_on": []}, {"name": "B", "action": "b", "depends_on": ["A"]}])
        self.assertEqual([h["status"] for h in handoffs(context)], ["waiting"])

    def test_queued_state_for_planned_agents_that_have_not_started(self):
        context = ProjectContext.new("x")
        context.notes[PLAN_KEY] = json.dumps([{"name": "Reviewer", "action": "r", "depends_on": ["Developer"]}, {"name": "Developer", "action": "d", "depends_on": []}])
        states = {s["name"]: s for s in run_states(context, live=True)}
        self.assertEqual((states["Reviewer"]["state"], states["Reviewer"]["depends_on"]), ("queued", ["Developer"]))
        self.assertEqual(states["Tester"]["state"], "idle")
        self.assertFalse(states["Tester"]["in_run"])   # not planned for this run: not involved
        self.assertTrue(states["Reviewer"]["in_run"])


if __name__ == "__main__":
    unittest.main()
