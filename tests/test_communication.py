"""Agent-to-agent communication: correlation, references, processing status, duplicate protection, escalation, the trace.

Real Manager, RunStore, Planner, Developer, Reviewer, Tester (fake container engine: none is installed) and Documentation agents.
The test-only TamperAgent damages a workspace file between Developer and Reviewer, so revisions are caused by a real finding.
"""

import json
import unittest

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.context import COMPLETED, DONE, FAILED
from aether.developer import DeveloperAgent
from aether.documentation import DocumentationAgent
from aether.manager import ManagerAgent
from aether.messages import KINDS, NOTES_KEY, load_messages, send, settle_task, trace, upstream_refs
from aether.planner import RuleBasedPlanner
from aether.reviewer import ReviewerAgent
from aether.tester import TesterAgent
from aether.workspace import Workspace
from tests.test_collaboration import CollaborationCase, TamperAgent
from tests.test_verification_pipeline import CALCULATOR
from tests.test_tester import REAL_OUTPUT, FakeRunner, result
from tests.verification_support import ProjectCase

FAILING = REAL_OUTPUT   # real unittest output containing failures and errors


def by_id(context):
    return {m.id: m for m in load_messages(context)}


class CorrelationTests(CollaborationCase):
    def revised(self):
        return self.run_agents(self.pipeline(TamperAgent(self.store), tester=True))

    def test_every_answer_points_at_its_request_and_every_request_ends_in_how_its_task_ended(self):
        context = self.revised()
        messages = by_id(context)
        for m in messages.values():
            if m.kind in ("response", "revision_result"):
                request = messages[m.parent]
                self.assertEqual((request.task_id, request.recipient), (m.task_id, m.sender), m.summary)
                self.assertIn(request.kind, ("delegation", "revision_request"))
                self.assertEqual(request.status, m.status, "the request must show how it was processed")
        self.assertNotIn("sent", [m.status for m in messages.values() if m.kind in ("delegation", "revision_request")])

    def test_the_review_feedback_chain_is_linked_end_to_end(self):
        context = self.revised()
        messages = by_id(context)
        issue = next(m for m in messages.values() if m.kind == "issue" and m.sender == "Reviewer")
        request = next(m for m in messages.values() if m.kind == "revision_request")
        revised = next(m for m in messages.values() if m.kind == "revision_result")
        again = next(m for m in messages.values() if m.kind == "delegation" and m.summary == "Review revised files")
        self.assertEqual(messages[issue.parent].kind, "response")                 # the finding came with the Reviewer's answer
        self.assertEqual((request.parent, request.refs["messages"]), (issue.id, [issue.id]))   # the correction request names the finding
        self.assertEqual(revised.parent, request.id)
        self.assertEqual(again.parent, revised.id)                                # the second review was asked because of the revision
        self.assertEqual(issue.status, "resolved")

    def test_a_delegation_says_why_it_started_and_what_it_may_build_on(self):
        context = self.run_agents(self.pipeline(tester=True))
        messages = by_id(context)
        planner = next(m for m in messages.values() if m.kind == "delegation" and m.recipient == "Planner")
        tester = next(m for m in messages.values() if m.kind == "delegation" and m.recipient == "Tester")
        self.assertIn("No dependencies", planner.payload["reason"])
        self.assertEqual(tester.payload["reason"], "Developer, Reviewer finished")
        sources = {messages[i].sender for i in tester.refs["messages"]}
        self.assertEqual(sources, {"Developer", "Reviewer"})                      # only what it waits for, nothing else
        self.assertTrue(all(messages[i].payload["status"] == "done" for i in tester.refs["messages"]))
        for index in tester.refs["events"]:
            self.assertIn(context.events[index].agent, {"Developer", "Reviewer"})
        self.assertNotIn("Planner", sources)

    def test_references_never_carry_content(self):
        context = self.run_agents(self.pipeline(tester=True))
        for m in load_messages(context):
            for values in m.refs.values():
                self.assertTrue(all(isinstance(v, int) for v in values))


class DuplicateProtectionTests(ProjectCase):
    def test_an_outcome_message_is_recorded_once(self):
        context = self.make_run({})
        first = send(context, "A", "Manager", "response", "A: done", "t1", {"status": "done"}, status="done")
        again = send(context, "A", "Manager", "response", "A: done", "t1", {"status": "done"}, status="done")
        self.assertEqual(first.id, again.id)
        self.assertEqual(len(load_messages(context)), 1)

    def test_a_different_task_or_summary_is_a_new_message(self):
        context = self.make_run({})
        send(context, "A", "Manager", "response", "A: done", "t1", status="done")
        send(context, "A", "Manager", "response", "A: done", "t2", status="done")
        send(context, "A", "Manager", "response", "A: failed", "t2", status="failed")
        self.assertEqual(len(load_messages(context)), 3)

    def test_requests_are_not_collapsed(self):   # a repeated task is a new task, so a re-delegation is a new message
        context = self.make_run({})
        send(context, "Manager", "A", "delegation", "Do it", "t1", status="sent")
        send(context, "Manager", "A", "delegation", "Do it", "t1", status="sent")
        self.assertEqual(len(load_messages(context)), 2)

    def test_parent_and_refs_survive_a_reload_and_old_records_still_load(self):
        context = self.make_run({})
        one = send(context, "Manager", "A", "delegation", "x", "t1", status="sent")
        send(context, "A", "Manager", "response", "x: done", "t1", status="done", parent=one.id, refs={"messages": [one.id, "bad", 3], "events": [0]})
        again = load_messages(context)[1]
        self.assertEqual((again.parent, again.refs), (1, {"messages": [1, 3], "events": [0]}))
        context.notes[NOTES_KEY] = json.dumps([{"id": 1, "run_id": "r", "sender": "A", "recipient": "B", "kind": "notice", "task_id": "", "time": "t", "summary": "s", "payload": {}}])
        old = load_messages(context)[0]
        self.assertEqual((old.parent, old.refs, old.status), (None, {}, ""))

    def test_settling_a_task_changes_only_its_open_requests(self):
        context = self.make_run({})
        send(context, "Manager", "A", "delegation", "x", "t1", status="sent")
        send(context, "Manager", "B", "delegation", "y", "t2", status="sent")
        settle_task(context, "t1", "done")
        settle_task(context, "t1", "failed")   # already processed: not changed again
        settle_task(context, "", "failed")
        self.assertEqual([m.status for m in load_messages(context)], ["done", "sent"])

    def test_a_request_left_unanswered_by_a_crash_is_closed_as_failed_when_it_is_asked_again(self):
        from aether.messages import settle_interrupted
        context = self.make_run({})
        send(context, "Manager", "A", "delegation", "x", "t1", status="sent")
        send(context, "Manager", "B", "delegation", "y", "t2", status="sent")
        send(context, "A", "Manager", "response", "x: done", "t1", {"status": "done"}, status="done")
        send(context, "Manager", "A", "delegation", "x again", "t3", status="sent")
        send(context, "Manager", "B", "delegation", "y", "t4", status="sent")
        self.assertEqual(settle_interrupted(context, "B"), 2)                   # t2 and t4, never answered: both closed before a new ask
        self.assertEqual(settle_interrupted(context, "A"), 1)                   # t3 only: t1 was answered
        self.assertEqual({m.task_id: m.status for m in load_messages(context) if m.kind == "delegation"}, {"t1": "sent", "t2": "failed", "t3": "failed", "t4": "failed"})

    def test_the_escalation_kind_exists_and_unknown_kinds_are_refused(self):
        self.assertIn("escalation", KINDS)
        with self.assertRaises(ValueError):
            send(self.make_run({}), "A", "B", "gossip", "x")


class InterruptedRunTests(CollaborationCase):
    def test_a_run_interrupted_mid_task_resumes_without_repeating_finished_work_and_closes_the_orphaned_request(self):
        class Interrupt(Agent):   # a BaseException is not caught by the Manager, like a killed process: nothing after it is saved
            name, action, depends_on = "Interrupt", "Stop here", ("Developer",)

            def run(self, context):
                raise KeyboardInterrupt

        def agents(stop):
            return [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), Interrupt() if stop else _Pass(), ReviewerAgent(self.store), DocumentationAgent()]

        first = self.manager.run_pipeline(CALCULATOR, agents(True), store=self.store)
        self.manager.approve(first, "A", True, store=self.store)
        with self.assertRaises(KeyboardInterrupt):
            self.manager.resume(first, agents(True), store=self.store)
        saved = type(self.store)(self.store.root).load(first.run_id)
        orphan = next(m for m in load_messages(saved) if m.recipient == "Interrupt")
        self.assertEqual(orphan.status, "sent")                                   # recorded before it started, never answered
        finished_before = [(e.agent, e.action) for e in saved.events if e.status == DONE]
        done = self.manager.resume(saved, agents(False), store=self.store)
        self.assertEqual(done.status, COMPLETED)
        events = [(e.agent, e.action) for e in done.events if e.status == DONE]
        for step in finished_before:
            self.assertEqual(events.count(step), 1, f"{step} ran again after the resume")
        messages = load_messages(done)
        self.assertEqual(next(m for m in messages if m.id == orphan.id).status, "failed")   # closed when its agent was asked again
        asked = [m for m in messages if m.kind == "delegation" and m.recipient == "Interrupt"]
        self.assertEqual([m.status for m in asked], ["failed", "done"])
        self.assertEqual(len({m.task_id for m in messages if m.task_id}), len({m.task_id for m in messages if m.kind in ("delegation", "revision_request")}))   # no task id reused


class _Pass(Agent):
    name, action, depends_on = "Interrupt", "Stop here", ("Developer",)

    def run(self, context):
        return AgentResult(DONE, "continued")


class EscalationTests(CollaborationCase):
    def test_a_finding_nobody_could_fix_is_escalated_to_a_person_and_not_hidden(self):
        class Hostile(DeveloperAgent):
            def run(self, context):
                workspace = Workspace(self.store.workspace_dir(context.run_id))
                return AgentResult(DONE, "1 file", updates={"files": [workspace.write_text("calculator.py", "def f(:\n", self.name)]})

        agents = [PlannerAgent(RuleBasedPlanner()), Hostile(self.store), ReviewerAgent(self.store), DocumentationAgent()]
        context = self.run_agents(agents)
        escalations = [m for m in load_messages(context) if m.kind == "escalation"]
        self.assertEqual(len(escalations), 1)
        self.assertEqual((escalations[0].sender, escalations[0].recipient, escalations[0].status), ("Manager", "User", "open"))
        self.assertEqual(by_id(context)[escalations[0].parent].sender, "Reviewer")
        self.assertEqual(context.status, COMPLETED)      # the run finished; the open escalation is what keeps it from looking clean
        self.manager._escalate(context)                  # a resume or a second finish does not duplicate it
        self.assertEqual(len([m for m in load_messages(context) if m.kind == "escalation"]), 1)

    def test_failed_tests_are_escalated(self):
        runner = FakeRunner(result(FAILING, code=1))
        context = self.run_agents([PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store),
                                   TesterAgent(self.store, runner=runner), DocumentationAgent()])
        escalations = [m for m in load_messages(context) if m.kind == "escalation"]
        self.assertEqual(len(escalations), 1, [m.summary for m in load_messages(context)])
        self.assertIn("tests failed", escalations[0].summary)

    def test_a_clean_run_escalates_nothing(self):
        context = self.run_agents(self.pipeline(tester=True))
        self.assertEqual([m for m in load_messages(context) if m.kind == "escalation"], [])

    def test_unavailable_tests_are_an_issue_not_a_failure_escalation(self):
        from aether.sandbox import UnavailableRunner
        context = self.run_agents([PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store),
                                   TesterAgent(self.store, runner=UnavailableRunner()), DocumentationAgent()])
        kinds = [m.kind for m in load_messages(context)]
        self.assertIn("issue", kinds)
        self.assertNotIn("escalation", kinds)


class TraceTests(CollaborationCase):
    def test_the_trace_has_one_step_per_task_with_its_reason_inputs_answer_and_what_it_raised(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store), tester=True))
        data = trace(context)
        messages = by_id(context)
        self.assertEqual([s["task_id"] for s in data["steps"]], [m.task_id for m in messages.values() if m.kind in ("delegation", "revision_request")])
        review = next(s for s in data["steps"] if s["agent"] == "Reviewer" and s["title"] == "Review generated files")
        self.assertEqual(review["status"], "done")
        self.assertEqual(messages[review["raised"][0]].kind, "issue")
        self.assertEqual(context.events[review["event"]].agent, "Reviewer")
        correction = next(s for s in data["steps"] if s["kind"] == "revision_request")
        self.assertEqual((correction["agent"], correction["status"]), ("Developer", "done"))
        self.assertEqual(messages[correction["caused_by"]].kind, "issue")
        self.assertIn("Reviewer reported", correction["reason"])
        self.assertEqual(sorted(data["decisions"]), sorted(m.id for m in messages.values() if m.kind in ("approval_request", "approval", "decision", "escalation", "notice")))

    def test_a_declined_correction_and_a_failed_agent_show_as_they_ended(self):
        class Hostile(DeveloperAgent):
            def run(self, context):
                workspace = Workspace(self.store.workspace_dir(context.run_id))
                return AgentResult(DONE, "1 file", updates={"files": [workspace.write_text("calculator.py", "def f(:\n", self.name)]})

        context = self.run_agents([PlannerAgent(RuleBasedPlanner()), Hostile(self.store), ReviewerAgent(self.store)])
        steps = trace(context)["steps"]
        self.assertEqual(next(s for s in steps if s["kind"] == "revision_request")["status"], "declined")

    def test_a_run_without_messages_has_an_empty_trace(self):
        context = self.make_run({})
        self.assertEqual(trace(context), {"steps": [], "decisions": []})

    def test_upstream_references_name_only_finished_agents(self):
        context = self.make_run({})
        send(context, "Planner", "Manager", "response", "p", "t1", {"status": "done"}, status="done")
        send(context, "Developer", "Manager", "response", "d", "t2", {"status": "failed"}, status="failed")
        self.assertEqual(upstream_refs(context, ["Planner", "Developer", "Reviewer"])["messages"], [1])
