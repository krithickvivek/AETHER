"""Direct agent-to-agent collaboration (Mission 2): the bus, the Memory, Context and Safety agents, and the four workflows.

Real: the bus, the message store, the Manager's scheduling, the Developer/Reviewer/Tester/Documentation agents, the Memory file on
disk, the Safety rules (they reuse the Reviewer's), threads and timeouts. Simulated: the container sandbox (FakeRunner) and the
language model (not used: the Developer here writes tested templates). Nothing generated is executed on this machine.
"""

import json
import threading
import time
import unittest
from pathlib import Path

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.bus import (POLICY, AgentBus, BudgetExceeded, BusClosed, CycleError, NotAuthorized, Reply)
from aether.context import AWAITING_APPROVAL, COMPLETED, DONE, ProjectContext
from aether.context_agent import ContextAgent
from aether.developer import DeveloperAgent
from aether.documentation import DocumentationAgent
from aether.manager import _UPDATABLE, ManagerAgent
from aether.memory import MEMORY_FILE, MemoryAgent, MemoryStore, consider
from aether.messages import is_direct, load_messages, settle_orphans, trace
from aether.orchestration import build_project_agents
from aether.planner import RuleBasedPlanner
from aether.reviewer import ReviewerAgent
from aether.safety import SafetyAgent
from aether.tester import TesterAgent, load_test_report
from aether.workspace import Workspace
from tests.test_collaboration import TamperAgent
from tests.test_tester import PASSING, FakeRunner, result
from tests.test_verification_pipeline import CALCULATOR, PipelineCase


# ------------------------------------------------------------------------------------------------ the bus itself

class Echo:
    """A test service: answers, and remembers how many times it was asked."""

    def __init__(self, name, reply=None, delay=0.0):
        self.name, self.calls, self.reply, self.delay = name, 0, reply, delay

    def handle(self, request):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return self.reply or Reply(DONE, f"{self.name} answered", {"echo": request.message.summary})


class BusCase(unittest.TestCase):
    def setUp(self):
        self.context = ProjectContext.new("a thing")
        self.saves = 0

    def bus(self, owner="Developer", services=None, **kw):
        services = services if services is not None else {"Context": Echo("Context"), "Safety": Echo("Safety"), "Memory": Echo("Memory"), "Reviewer": Echo("Reviewer")}
        return AgentBus(self.context, owner, "t1", services, save=self.count, updatable=_UPDATABLE, **kw)

    def count(self):
        self.saves += 1

    def messages(self):
        return load_messages(self.context)


class AuthorizationTests(BusCase):
    def test_a_pair_that_is_not_in_the_policy_cannot_talk_and_nothing_is_delivered(self):
        bus = self.bus("Tester")
        with self.assertRaises(NotAuthorized):
            bus.request("Context", "info_request", "give me context")
        kinds = [(m.sender, m.recipient, m.kind, m.status) for m in self.messages()]
        self.assertEqual(kinds, [("Manager", "Tester", "notice", "rejected")])
        self.assertEqual(bus.services["Context"].calls, 0)
        self.assertTrue(any(e.status == "skipped" and "Refused" in e.action for e in self.context.events))

    def test_the_right_pair_with_the_wrong_kind_is_refused(self):
        with self.assertRaises(NotAuthorized):
            self.bus("Developer").notify("Context", "safety_check", "x")

    def test_an_agent_that_is_not_in_the_run_cannot_be_reached(self):
        with self.assertRaises(NotAuthorized):
            self.bus("Developer", services={}).request("Context", "info_request", "x")

    def test_only_the_task_owner_sends_and_a_closed_bus_sends_nothing(self):
        bus = self.bus()
        bus.close()
        with self.assertRaises(BusClosed):
            bus.request("Context", "info_request", "late")
        self.assertEqual(self.messages(), [])

    def test_policy_never_lets_anyone_talk_to_the_manager_or_a_person_directly(self):
        for sender, table in POLICY.items():
            self.assertNotIn("Manager", table)
            self.assertNotIn("User", table)
            self.assertNotIn(sender, table, "an agent cannot message itself")


class RequestResponseTests(BusCase):
    def test_a_request_is_answered_and_the_answer_points_back_at_it(self):
        reply = self.bus().request("Context", "info_request", "what do I need?", {"want": ["plan"]}, refs={"messages": [1]})
        self.assertEqual(reply.status, DONE)
        asked, answered = self.messages()
        self.assertEqual((asked.sender, asked.recipient, asked.kind, asked.status), ("Developer", "Context", "info_request", "done"))
        self.assertEqual((answered.sender, answered.recipient, answered.kind, answered.parent), ("Context", "Developer", "info_response", asked.id))
        self.assertEqual((reply.request_id, reply.response_id), (asked.id, answered.id))
        self.assertEqual(asked.refs, {"messages": [1]})
        self.assertTrue(all(is_direct(m) for m in (asked, answered)))
        self.assertEqual(self.context.events[-1].agent, "Context")   # the answering agent's own event

    def test_the_same_question_in_the_same_task_is_answered_once(self):
        bus = self.bus()
        first = bus.request("Context", "info_request", "same question")
        second = bus.request("Context", "info_request", "same question")
        self.assertEqual(bus.services["Context"].calls, 1)
        self.assertEqual((second.request_id, second.response_id), (first.request_id, first.response_id))
        self.assertEqual(len(self.messages()), 2)

    def test_a_failing_handler_is_a_failed_answer_not_a_crashed_run(self):
        class Boom:
            name = "Context"

            def handle(self, request):
                raise RuntimeError("kaboom")

        reply = self.bus(services={"Context": Boom()}).request("Context", "info_request", "x")
        self.assertEqual(reply.status, "failed")
        self.assertIn("kaboom", reply.summary)
        self.assertEqual(self.messages()[0].status, "failed")

    def test_a_handler_may_only_change_what_agents_may_change(self):
        bad = Reply(DONE, "x", updates={"status": "completed"})
        reply = self.bus(services={"Context": Echo("Context", bad)}).request("Context", "info_request", "x")
        self.assertEqual(reply.status, "failed")
        self.assertNotEqual(self.context.status, "completed")

    def test_updates_are_applied_by_the_bus_not_the_handler(self):
        good = Reply(DONE, "x", updates={"project_type": "demo"}, notes={"k": "v"})
        self.bus(services={"Context": Echo("Context", good)}).request("Context", "info_request", "x")
        self.assertEqual((self.context.project_type, self.context.notes["k"]), ("demo", "v"))


class SafeguardTests(BusCase):
    def test_an_agent_cannot_ask_one_that_is_already_waiting_for_it(self):
        outcome = {}

        class AsksBack:
            name = "Context"

            def handle(inner, request):
                try:
                    request.bus.request("Developer", "info_request", "loop")
                except Exception as error:   # the bus refuses a cycle; the policy has no such pair either
                    outcome["error"] = type(error).__name__
                return Reply(DONE, "done")

        POLICY["Context"]["Developer"] = {"info_request"}
        self.addCleanup(lambda: POLICY["Context"].pop("Developer", None))
        self.bus(services={"Context": AsksBack(), "Developer": Echo("Developer")}).request("Context", "info_request", "start")
        self.assertEqual(outcome["error"], CycleError.__name__)
        self.assertTrue(any("cycle" in m.summary for m in self.messages() if m.kind == "notice"))

    def test_a_task_cannot_send_more_than_its_budget(self):
        bus = self.bus()
        with self.assertRaises(BudgetExceeded):
            for i in range(100):
                bus.request("Context", "info_request", f"question {i}")
        self.assertLessEqual(len([m for m in self.messages() if m.kind == "info_request"]), 24)

    def test_the_depth_of_an_exchange_is_limited(self):
        bus = self.bus(depth=3)
        with self.assertRaises(CycleError):
            bus.request("Context", "info_request", "too deep")


class TimeoutTests(BusCase):
    def test_a_slow_agent_times_out_and_its_late_answer_changes_nothing(self):
        late = Echo("Context", Reply(DONE, "late", updates={"project_type": "late"}), delay=0.6)
        started = time.perf_counter()
        reply = self.bus(services={"Context": late}).request("Context", "info_request", "slow", timeout=0.1)
        self.assertLess(time.perf_counter() - started, 0.5)
        self.assertEqual(reply.status, "failed")
        self.assertIn("did not answer", reply.summary)
        time.sleep(0.8)   # the handler finishes later: its updates must not have been applied
        self.assertIsNone(self.context.project_type)
        self.assertEqual(self.messages()[0].status, "failed")
        self.assertEqual(self.messages()[1].payload["status"], "timeout")

    def test_the_late_handler_can_no_longer_send_messages(self):
        seen = {}

        class Slow:
            name = "Context"

            def handle(inner, request):
                time.sleep(0.4)
                try:
                    request.bus.request("Memory", "info_request", "too late")
                except BusClosed:
                    seen["closed"] = True
                return Reply(DONE, "late")

        self.bus(services={"Context": Slow(), "Memory": Echo("Memory")}).request("Context", "info_request", "x", timeout=0.1)
        time.sleep(0.7)
        self.assertTrue(seen.get("closed"))


class RecoveryTests(BusCase):
    def test_a_request_left_unanswered_by_a_crash_is_closed_as_failed_on_resume(self):
        from aether.messages import send
        asked = send(self.context, "Developer", "Context", "info_request", "was in flight", "t1", status="sent")
        review = send(self.context, "Developer", "Reviewer", "review_request", "waiting for its reader", "t1", status="sent")
        answered = send(self.context, "Developer", "Safety", "safety_check", "was answered", "t1", status="sent")
        send(self.context, "Safety", "Developer", "safety_decision", "ok", "t1", status="done", parent=answered.id)
        self.assertEqual(settle_orphans(self.context), 1)   # only the request nobody answered
        by_id = {m.id: m.status for m in self.messages()}
        self.assertEqual(by_id[asked.id], "failed")
        self.assertEqual(by_id[answered.id], "sent")         # answered requests are left as they are
        self.assertEqual(by_id[review.id], "sent")           # a one-way message is still waiting for its reader
        self.assertEqual(settle_orphans(self.context), 0)    # idempotent


# ------------------------------------------------------------------------------------------------ memory

class MemoryTests(PipelineCase):
    def memory(self):
        return MemoryStore(self.store.root / MEMORY_FILE)

    def test_an_approved_run_is_stored_with_its_provenance_and_only_once(self):
        context = self.build()
        entries = self.memory().load()
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry.provenance["run_id"], context.run_id)
        self.assertEqual(entry.provenance["approved_on"]["review"], "ok")
        self.assertEqual(entry.kind, "project-outcome")
        self.assertFalse(consider(self.memory(), context).stored)   # the same run never stores twice
        self.assertEqual(len(self.memory().load()), 1)

    def test_equivalent_knowledge_from_another_run_is_not_stored_twice(self):
        first = self.build()
        second = self.build()
        entries = self.memory().load()
        self.assertEqual([e.provenance["run_id"] for e in entries], [first.run_id])
        refusal = [e for e in second.events if e.agent == "Memory"][-1]
        self.assertIn(f"already stored (from run {first.run_id})", refusal.detail)

    def test_execution_history_is_not_persistent_memory(self):
        context = self.build()
        raw = (self.store.root / MEMORY_FILE).read_text(encoding="utf-8")
        for event in context.events:
            self.assertNotIn(event.action, raw)
        self.assertNotIn("delegation", raw)
        self.assertTrue((self.store.run_dir(context.run_id) / "events.jsonl").is_file())   # history lives with the run

    def test_unverified_outcomes_are_refused_with_a_reason(self):
        failed = self.build(requirement="Build an unusual xyzzy application that no template fits at all")
        self.assertFalse(consider(self.memory(), failed).stored)
        unreviewed = self.build(verification="off")
        verdict = consider(self.memory(), unreviewed)
        self.assertFalse(verdict.stored)
        self.assertIn("not reviewed", verdict.reason)
        self.assertEqual(self.memory().load(), [])

    def test_a_run_with_failing_tests_is_not_remembered(self):
        from tests.test_tester import REAL_OUTPUT
        context = self.build(runner=FakeRunner(result(REAL_OUTPUT, code=1)))
        self.assertEqual(load_test_report(context.notes["test_report"]).status, "failed")
        self.assertEqual(self.memory().load(), [])
        refusal = [e for e in context.events if e.agent == "Memory"][-1]
        self.assertEqual(refusal.status, "skipped")
        self.assertIn("tests", refusal.detail)

    def test_a_damaged_memory_file_holds_nothing_and_does_not_break_a_run(self):
        (self.store.root / MEMORY_FILE).write_text("{not json", encoding="utf-8")
        context = self.build()
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(len(self.memory().load()), 1)   # rewritten cleanly by the next approved run

    def test_memory_only_answers_retrieval_and_never_returns_the_askers_own_run(self):
        first = self.build()
        context = ProjectContext.new(CALCULATOR)
        reply = Echo("x")
        bus = AgentBus(context, "Context", "t1", {"Memory": MemoryAgent(self.memory())}, updatable=_UPDATABLE)
        found = bus.request("Memory", "info_request", "calculator", {"op": "retrieve", "query": "calculator", "features": []})
        self.assertEqual([m["provenance"]["run_id"] for m in found.payload["memories"]], [first.run_id])
        own = ProjectContext.new(CALCULATOR)
        own.run_id = first.run_id
        none = AgentBus(own, "Context", "t1", {"Memory": MemoryAgent(self.memory())}, updatable=_UPDATABLE).request(
            "Memory", "info_request", "calculator", {"op": "retrieve", "query": "calculator"})
        self.assertEqual(none.payload["memories"], [])
        declined = bus.request("Memory", "info_request", "store this", {"op": "store", "text": "x"})
        self.assertEqual(declined.status, "declined")
        self.assertEqual(len(self.memory().load()), 1)


# ------------------------------------------------------------------------------------------------ the workflows

class WorkflowCase(PipelineCase):
    def setUp(self):
        super().setUp()
        self.manager.direct_communication = True

    def services(self):
        return [ContextAgent(), MemoryAgent(MemoryStore(self.store.root / MEMORY_FILE)), SafetyAgent(self.store)]

    def pipeline(self, *middle, tester=False, reviewer=True):
        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), *middle]
        if reviewer:
            agents.append(ReviewerAgent(self.store))
        if tester:
            agents.append(TesterAgent(self.store, runner=self.runner))
        return [*agents, DocumentationAgent(), *self.services()]

    def run_agents(self, agents):
        context = self.manager.run_pipeline(CALCULATOR, agents, store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        return self.manager.resume(context, agents, store=self.store)

    @staticmethod
    def flow(context, *kinds):
        return [(m.sender, m.recipient, m.kind) for m in load_messages(context) if not kinds or m.kind in kinds]


class DeveloperReviewerLoopTests(WorkflowCase):
    """Workflow A: Manager delegates, Developer completes, Reviewer reads it directly and sends feedback straight back."""

    def test_the_reviewer_sends_feedback_to_the_developer_and_re_evaluates_without_the_manager(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        messages = load_messages(context)
        flow = self.flow(context)
        self.assertIn(("Developer", "Reviewer", "review_request"), flow)
        self.assertIn(("Reviewer", "Developer", "correction_request"), flow)
        self.assertIn(("Developer", "Reviewer", "correction_result"), flow)
        self.assertNotIn(("Manager", "Developer", "revision_request"), flow)   # the Manager did not relay the feedback
        request = next(m for m in messages if m.kind == "correction_request")
        answer = next(m for m in messages if m.kind == "correction_result")
        self.assertEqual(answer.parent, request.id)
        self.assertEqual((request.status, answer.status), ("done", "done"))
        self.assertEqual(request.payload["findings"][0]["rule"], "file-modified")
        self.assertEqual(context.notes["revision_count"], "1")
        self.assertIn("corrected and re-reviewed", next(e for e in context.events if e.agent == "Reviewer").detail)
        self.assertEqual(json.loads(context.notes["review_report"])["verdict"], "ok")   # re-evaluated after the correction
        self.assertEqual(context.status, COMPLETED)
        # The Manager gets the outcome and keeps visibility without having carried a single one of these messages.
        self.assertTrue(any(e.agent == "Manager" and "Supervised Reviewer" in e.action for e in context.events))
        reviewer_response = next(m for m in messages if m.kind == "response" and m.sender == "Reviewer")
        self.assertEqual(reviewer_response.recipient, "Manager")

    def test_the_trace_shows_the_reviewers_direct_exchange_inside_its_task(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        step = next(s for s in trace(context)["steps"] if s["agent"] == "Reviewer")
        direct = {m.id: m for m in load_messages(context)}
        kinds = [direct[i].kind for i in step["direct"]]
        self.assertIn("correction_request", kinds)
        self.assertIn("correction_result", kinds)

    def test_when_the_developer_cannot_correct_it_the_finding_stays_open_for_a_person(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store, path="calculator.py") if False else TamperAgent(self.store)))
        # a second damage after the one allowed correction is not corrected again
        TamperAgent(self.store).run(context)
        reviewed = ReviewerAgent(self.store)
        again = reviewed.run(context)
        self.assertIn("file-modified", again.notes["review_report"])
        self.assertEqual(context.notes["revision_count"], "1")


class ContextMemoryTests(WorkflowCase):
    """Workflow B: an agent asks Context, Context asks Memory, Memory answers with references, Context answers, the agent continues."""

    def test_context_asks_memory_and_the_requester_gets_referenced_knowledge(self):
        first = self.run_agents(self.pipeline())
        self.assertEqual(len(MemoryStore(self.store.root / MEMORY_FILE).load()), 1)
        second = self.run_agents(self.pipeline())
        messages = load_messages(second)
        chain = [(m.sender, m.recipient, m.kind) for m in messages if m.kind in ("info_request", "info_response")]
        self.assertEqual(chain, [("Developer", "Context", "info_request"), ("Context", "Memory", "info_request"),
                                 ("Memory", "Context", "info_response"), ("Context", "Developer", "info_response")])
        by = {(m.sender, m.recipient): m for m in messages if m.kind in ("info_request", "info_response")}
        ask_context = by[("Developer", "Context")]
        ask_memory = by[("Context", "Memory")]
        memory_answer = by[("Memory", "Context")]
        context_answer = by[("Context", "Developer")]
        self.assertEqual(ask_memory.parent, ask_context.id)            # correlation: Memory was asked on behalf of that request
        self.assertEqual(memory_answer.parent, ask_memory.id)
        self.assertEqual(context_answer.parent, ask_context.id)
        self.assertEqual(memory_answer.payload["memories"][0]["provenance"]["run_id"], first.run_id)
        self.assertEqual(context_answer.refs["messages"], [ask_memory.id, memory_answer.id])   # Context's answer points at what it relied on
        package = json.loads(second.notes["context_package"])
        self.assertEqual(package["memories"][0]["run"], first.run_id)
        self.assertEqual(package["response"], context_answer.id)
        self.assertIn("informed by 1 stored memory", next(e for e in second.events if e.agent == "Developer" and e.action == "Generate project files").detail)

    def test_with_nothing_stored_the_package_says_so_and_the_developer_continues(self):
        context = self.run_agents(self.pipeline())
        answer = next(m for m in load_messages(context) if m.sender == "Context" and m.kind == "info_response")
        self.assertEqual(answer.payload["package"]["missing"], [])
        self.assertEqual(answer.payload["package"].get("memories"), [])
        self.assertIn("0 memories", answer.summary)
        self.assertEqual(context.status, COMPLETED)

    def test_context_reports_what_is_missing_instead_of_guessing(self):
        bus = AgentBus(ProjectContext.new("x"), "Developer", "t1", {"Context": ContextAgent()}, updatable=_UPDATABLE)
        package = bus.request("Context", "info_request", "everything", {"want": ["plan", "architecture", "files", "findings", "memory"]}).payload["package"]
        self.assertEqual(set(package["missing"]) >= {"plan", "architecture", "files", "review"}, True)
        self.assertTrue(any(m.startswith("memory") for m in package["missing"]))

    def test_context_selects_the_files_that_match_the_task(self):
        context = self.run_agents(self.pipeline())
        bus = AgentBus(context, "Developer", "t9", {"Context": ContextAgent()}, updatable=_UPDATABLE)
        package = bus.request("Context", "info_request", "readme please", {"task": "README", "want": ["files"]}).payload["package"]
        self.assertEqual([f["path"] for f in package["files"]], ["README.md"])
        self.assertEqual(package["files_selected_by"], "matching the task")


class UnsafeEdit(Agent):
    """Test only: appends an unsafe call to a source file on disk, as a faulty edit would. The file is never executed."""

    name, action = "Tamper", "Add an unsafe call"

    def __init__(self, store):
        self.store = store

    def run(self, context):
        path = next(f.path for f in context.files if f.path.endswith(".py") and "test" not in f.path)
        target = Workspace(self.store.workspace_dir(context.run_id)).resolve(path)
        target.write_text(target.read_text(encoding="utf-8") + '\nimport os\nos.system("echo hi")\n', encoding="utf-8")
        return AgentResult(DONE, "edited")


class SafetyInterventionTests(WorkflowCase):
    """Workflow C: an agent proposes an action, Safety evaluates it, a structured finding is raised, the action is blocked, a person decides."""

    def test_safety_blocks_the_tester_before_anything_runs_and_a_person_is_asked(self):
        context = self.run_agents(self.pipeline(UnsafeEdit(self.store), tester=True, reviewer=False))
        self.assertEqual(self.runner.calls, [])                        # nothing reached the sandbox
        report = load_test_report(context.notes["test_report"])
        self.assertEqual(report.status, "blocked")
        self.assertIn("Safety did not allow", report.reason)
        messages = load_messages(context)
        check = next(m for m in messages if m.kind == "safety_check" and m.sender == "Tester")
        decision = next(m for m in messages if m.kind == "safety_decision" and m.parent == check.id)
        finding = next(m for m in messages if m.kind == "safety_finding")
        escalation = next(m for m in messages if m.kind == "escalation" and m.sender == "Safety")
        self.assertEqual((check.sender, check.recipient), ("Tester", "Safety"))
        self.assertEqual(decision.parent, check.id)
        self.assertEqual(decision.payload["decision"], "block")
        self.assertEqual((finding.recipient, finding.payload["rule"], finding.payload["severity"]), ("Tester", "forbidden-call", "blocker"))
        self.assertEqual((escalation.recipient, escalation.status), ("User", "open"))
        waiting = next(m for m in messages if m.kind == "decision" and m.sender == "Manager" and m.parent == escalation.id)
        self.assertEqual((waiting.recipient, waiting.status), ("User", "open"))   # the Manager puts the decision to the person
        self.assertTrue(any(e.agent == "Safety" and e.action == "Check Tester's run_tests" for e in context.events))

    def test_a_blocked_run_is_not_remembered(self):
        self.run_agents(self.pipeline(UnsafeEdit(self.store), tester=True, reviewer=False))
        self.assertEqual(MemoryStore(self.store.root / MEMORY_FILE).load(), [])

    def test_safety_allows_clean_work_and_says_so(self):
        context = self.run_agents(self.pipeline(tester=True))
        decisions = [m.payload["decision"] for m in load_messages(context) if m.kind == "safety_decision"]
        self.assertEqual(decisions, ["allow", "allow"])   # the Developer's files, then the Tester's run
        self.assertEqual(len(self.runner.calls), 1)

    def test_roles_are_held_to_their_permissions(self):
        for who, action in (("Reviewer", "write_files"), ("Tester", "write_files"), ("Documentation", "run_tests"), ("Developer", "delete")):
            bus = AgentBus(ProjectContext.new("x"), who, "t1", {"Safety": SafetyAgent(self.store)}, updatable=_UPDATABLE)
            # the policy lets only some roles ask; ask as the Developer to exercise the permission check itself
            POLICY.setdefault(who, {})["Safety"] = {"safety_check"}
            self.addCleanup(lambda w=who: POLICY.get(w, {}).pop("Safety", None) if w not in ("Developer", "Tester") else None)
            reply = bus.request("Safety", "safety_check", f"{who} wants to {action}", {"action": action})
            self.assertEqual(reply.payload["decision"], "block", (who, action))
            self.assertEqual(reply.payload["findings"][0]["rule"], "permission-boundary")

    def test_only_the_developer_may_probe_the_unchanged_project_and_with_the_same_command_rules(self):
        """probe_tests (the Developer runs the project's own tests on the unchanged snapshot to show the model real failures) is allowed with the sandbox's commands only."""
        command = ["python", "-m", "unittest", "discover", "-s", "tests", "-v"]

        def ask(who, action, **payload):
            POLICY.setdefault(who, {})["Safety"] = {"safety_check"}
            self.addCleanup(lambda w=who: POLICY.get(w, {}).pop("Safety", None) if w not in ("Developer", "Tester") else None)
            bus = AgentBus(ProjectContext.new("x"), who, "t1", {"Safety": SafetyAgent(self.store)}, updatable=_UPDATABLE)
            return bus.request("Safety", "safety_check", f"{who} {action} {json.dumps(payload, sort_keys=True)}", {"action": action, **payload}).payload
        self.assertEqual(ask("Developer", "probe_tests", command=command)["decision"], "allow")
        self.assertEqual(ask("Developer", "probe_tests", command=["rm", "-rf", "/"])["findings"][0]["rule"], "command-not-allowed")
        self.assertEqual(ask("Developer", "probe_tests", command=command, network=True)["decision"], "block")
        for who in ("Reviewer", "Documentation"):
            self.assertEqual(ask(who, "probe_tests", command=command)["findings"][0]["rule"], "permission-boundary", who)
        self.assertEqual(ask("Developer", "run_tests", command=command)["findings"][0]["rule"], "permission-boundary", "the Developer still may not run the Tester's action")

    def test_unsafe_paths_commands_and_destructive_requests_are_blocked(self):
        def ask(**payload):
            bus = AgentBus(ProjectContext.new("x"), "Tester", "t1", {"Safety": SafetyAgent(self.store)}, updatable=_UPDATABLE)
            return bus.request("Safety", "safety_check", "x" + json.dumps(payload, sort_keys=True), {"action": "run_tests", **payload}).payload
        self.assertEqual(ask(command=["python", "-m", "unittest", "discover", "-s", "tests", "-v"])["decision"], "allow")
        self.assertEqual(ask(command=["rm", "-rf", "/"])["findings"][0]["rule"], "command-not-allowed")
        self.assertEqual(ask(command=["python", "-m", "unittest", "discover", "-s", "tests", "-v"], paths=["../outside.py"])["findings"][0]["rule"], "unsafe-path")
        self.assertEqual(ask(command=["python", "-m", "unittest", "discover", "-s", "tests", "-v"], network=True)["decision"], "block")

    def test_major_findings_escalate_to_a_person_instead_of_blocking(self):
        text = {"app.py": 'import requests\nrequests.get("http://x", verify=False)\n'}
        bus = AgentBus(ProjectContext.new("x"), "Developer", "t1", {"Safety": SafetyAgent(self.store)}, updatable=_UPDATABLE)
        reply = bus.request("Safety", "safety_check", "write it", {"action": "write_files", "paths": ["app.py"]}, attachments={"texts": text})
        self.assertEqual(reply.payload["decision"], "escalate")
        self.assertEqual(reply.payload["findings"][0]["rule"], "tls-verification-off")
        self.assertTrue(any(m.kind == "escalation" and m.recipient == "User" for m in load_messages(bus.context)))

    def test_safety_reuses_the_reviewers_rules_rather_than_having_its_own_copy(self):
        import aether.safety as safety
        from aether.reviewer import review_files
        self.assertIs(safety.review_files, review_files)
        self.assertIs(safety.ALLOWED_COMMANDS, __import__("aether.sandbox", fromlist=["x"]).ALLOWED_COMMANDS)

    def test_without_a_safety_agent_the_other_agents_still_work(self):
        agents = [a for a in self.pipeline(tester=True) if not isinstance(a, SafetyAgent)]
        context = self.run_agents(agents)
        self.assertEqual(context.status, COMPLETED)
        self.assertEqual(len(self.runner.calls), 1)


class ThreeAgentTaskTests(WorkflowCase):
    """Workflow D: one task in which at least three agents exchange information, and the Manager relays none of it."""

    def test_the_developers_task_involves_four_agents_talking_to_each_other(self):
        context = self.run_agents(self.pipeline())
        task = next(m.task_id for m in load_messages(context) if m.kind == "delegation" and m.recipient == "Developer")
        inside = [m for m in load_messages(context) if m.task_id == task]
        direct = [m for m in inside if is_direct(m)]
        agents = {a for m in direct for a in (m.sender, m.recipient)}
        self.assertGreaterEqual(len(agents), 3)
        self.assertEqual(agents, {"Developer", "Context", "Memory", "Safety", "Reviewer"})
        self.assertFalse([m for m in direct if "Manager" in (m.sender, m.recipient)])
        # The Manager's own messages in that task are only the delegation and the response; everything else went directly.
        manager_side = [m.kind for m in inside if not is_direct(m)]
        self.assertEqual(manager_side, ["delegation", "response"])
        self.assertGreaterEqual(len(direct), 6)

    def test_direct_messages_carry_the_same_ids_and_store_as_every_other_message(self):
        context = self.run_agents(self.pipeline())
        ids = [m.id for m in load_messages(context)]
        self.assertEqual(ids, list(range(1, len(ids) + 1)))
        self.assertEqual(len(json.loads(context.notes["agent_messages"])), len(ids))   # one store, not a second messaging system

    def test_the_manager_can_switch_direct_communication_off(self):
        self.manager.direct_communication = False
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        self.assertFalse([m for m in load_messages(context) if is_direct(m)])
        self.assertIn(("Manager", "Developer", "revision_request"), self.flow(context))   # the Manager-mediated cycle still works


class CrashRecoveryTests(WorkflowCase):
    def test_a_run_killed_in_the_middle_of_a_direct_request_resumes_and_settles_it(self):
        class Kill(MemoryAgent):
            armed = True

            def handle(self, request):
                if Kill.armed:
                    raise KeyboardInterrupt   # not an Exception: simulates the process being killed, nothing is caught
                return super().handle(request)

        def agents():
            return [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store), DocumentationAgent(), ContextAgent(),
                    Kill(MemoryStore(self.store.root / MEMORY_FILE)), SafetyAgent(self.store)]

        context = self.manager.run_pipeline(CALCULATOR, agents(), store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        with self.assertRaises(KeyboardInterrupt):
            self.manager.resume(context, agents(), store=self.store)
        saved = type(self.store)(self.store.root).load(context.run_id)
        self.assertEqual(saved.status, AWAITING_APPROVAL)                       # still resumable
        pending = [m for m in load_messages(saved) if m.kind == "info_request" and m.recipient == "Memory"]
        self.assertEqual([m.status for m in pending], ["sent"])                  # the request was on disk when the process died
        Kill.armed = False
        resumed = self.manager.resume(saved, agents(), store=self.store)
        self.assertEqual(resumed.status, COMPLETED)
        statuses = {m.id: m.status for m in load_messages(resumed)}
        self.assertEqual(statuses[pending[0].id], "failed")                     # closed as failed, not left "sent" for ever
        self.assertTrue(any(m.kind == "info_request" and m.recipient == "Memory" and m.status == "done" for m in load_messages(resumed)))


class DirectoryTests(PipelineCase):
    def test_the_new_agents_are_listed_only_because_they_exist(self):
        from aether.directory import directory
        names = {e["name"]: e for e in directory()}
        for name in ("Memory", "Context", "Safety"):
            self.assertEqual(names[name]["state"], "implemented")
        self.assertFalse([n for n in ("Memory", "Context", "Safety") if names[n]["state"] != "implemented"])


if __name__ == "__main__":
    unittest.main()
