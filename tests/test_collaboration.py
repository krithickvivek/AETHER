"""Agent collaboration: messages, hand-offs, the bounded revision cycle, the Documentation agent and the directory.

Real Manager, RunStore, Planner, Developer, Reviewer and Documentation agents; a fake SandboxRunner for the Tester (no
container engine is installed). The test-only TamperAgent edits a workspace file on disk to simulate damage between the
Developer and the Reviewer, so the revision cycle is triggered by a real finding, not a canned message.
"""

import json
import os
import unittest
from unittest import mock

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.context import AWAITING_APPROVAL, COMPLETED, DONE, SKIPPED, ProjectContext
from aether.developer import DeveloperAgent
from aether.directory import availability, directory, run_states
from aether.documentation import DocumentationAgent, NOTES_KEY as DOC_KEY, render
from aether.manager import MAX_REVISIONS, ManagerAgent
from aether.messages import KINDS, MAX_MESSAGES, NOTES_KEY as MESSAGES_KEY, load_messages, send, tasks
from aether.planner import RuleBasedPlanner
from aether.reviewer import NOTES_KEY as REVIEW_KEY, ReviewerAgent, report_from_json
from aether.tester import TesterAgent
from aether.workspace import Workspace
from tests.test_tester import PASSING, FakeRunner, result
from tests.test_verification_pipeline import CALCULATOR, PipelineCase
from tests.verification_support import ProjectCase


class TamperAgent(Agent):
    """Test only: damages one generated file on disk, as a faulty edit between two agents would."""

    name, action = "Tamper", "Damage a file"

    def __init__(self, store, path="README.md"):
        self.store, self.path = store, path

    def run(self, context):
        target = Workspace(self.store.workspace_dir(context.run_id)).resolve(self.path)
        target.write_text(target.read_text(encoding="utf-8") + "\nedited by something else\n", encoding="utf-8")
        return AgentResult(DONE, "damaged")


class CollaborationCase(PipelineCase):
    def setUp(self):
        super().setUp()
        self.manager.direct_communication = False   # these tests cover the Manager-mediated flow; direct communication has its own tests

    def pipeline(self, *middle, tester=False):
        agents = [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), *middle, ReviewerAgent(self.store)]
        if tester:
            agents.append(TesterAgent(self.store, runner=self.runner))
        return [*agents, DocumentationAgent()]

    def run_agents(self, agents):
        context = self.manager.run_pipeline(CALCULATOR, agents, store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        return self.manager.resume(context, agents, store=self.store)

    def kinds(self, context):
        return [(m.sender, m.recipient, m.kind) for m in load_messages(context)]


class MessageTests(CollaborationCase):
    def test_a_full_run_records_each_delegation_and_response_in_order(self):
        context = self.build()
        flow = self.kinds(context)
        self.assertEqual(flow[0], ("Manager", "Planner", "delegation"))
        self.assertEqual(flow[1], ("Planner", "Manager", "response"))
        self.assertIn(("Manager", "User", "approval_request"), flow)
        self.assertIn(("User", "Manager", "approval"), flow)
        order = [m.recipient for m in load_messages(context) if m.kind == "delegation"]
        self.assertEqual(order, ["Planner", "Developer", "Reviewer", "Tester", "Documentation"])
        self.assertEqual([m.id for m in load_messages(context)], list(range(1, len(flow) + 1)))

    def test_every_delegation_has_exactly_one_response_with_the_same_task(self):
        context = self.build()
        for task in tasks(context):
            self.assertEqual(task["status"], "done", task)
            pair = [m for m in load_messages(context) if m.task_id == task["task_id"]]
            self.assertEqual([m.kind for m in pair], ["delegation", "response"])
            self.assertEqual(pair[0].recipient, pair[1].sender)

    def test_payloads_carry_the_real_data_that_changed_hands(self):
        context = self.build()
        by = {(m.kind, m.recipient if m.kind == "delegation" else m.sender): m for m in load_messages(context)}
        self.assertEqual(by[("response", "Planner")].payload["steps"], len(context.plan.steps))
        self.assertEqual(by[("delegation", "Developer")].payload["plan_steps"], len(context.plan.steps))
        self.assertEqual(by[("delegation", "Developer")].payload["approved_checkpoints"], ["A"])
        self.assertEqual(sorted(by[("response", "Developer")].payload["files"]), sorted(f.path for f in context.files))
        self.assertEqual(sorted(by[("delegation", "Reviewer")].payload["files"]), sorted(f.path for f in context.files))
        self.assertEqual(by[("response", "Reviewer")].payload["verdict"], "ok")
        self.assertEqual(by[("delegation", "Documentation")].payload["review_verdict"], "ok")
        self.assertEqual(by[("delegation", "Documentation")].payload["test_status"], "passed")

    def test_messages_persist_and_survive_a_reload(self):
        context = self.build()
        loaded = type(self.store)(self.store.root).load(context.run_id)
        self.assertEqual(self.kinds(loaded), self.kinds(context))
        self.assertTrue(json.loads(loaded.notes[MESSAGES_KEY]))

    def test_resume_does_not_repeat_finished_delegations(self):
        context = self.build()
        before = len([m for m in load_messages(context) if m.kind == "delegation"])
        context.status = AWAITING_APPROVAL
        again = self.manager.resume(context, self.agents(), store=self.store)
        self.assertEqual(len([m for m in load_messages(again) if m.kind == "delegation"]), before)

    def test_a_failed_agent_answers_with_a_failed_response_and_later_agents_get_notices(self):
        with mock.patch.object(ReviewerAgent, "run", side_effect=RuntimeError("boom")):
            context = self.build()
        flow = self.kinds(context)
        self.assertIn(("Reviewer", "Manager", "response"), flow)
        reviewer = [m for m in load_messages(context) if m.sender == "Reviewer"][0]
        self.assertEqual(reviewer.payload["status"], "failed")
        self.assertEqual([m.recipient for m in load_messages(context) if m.kind == "notice" and m.recipient != "Memory"], ["Tester", "Documentation"])
        self.assertEqual([t["status"] for t in tasks(context) if t["owner"] == "Reviewer"], ["failed"])

    def test_a_rejected_plan_records_the_rejection_and_notices(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.manager.approve(context, "A", False, "no thanks", store=self.store)
        cancelled = self.manager.resume(context, self.agents(), store=self.store)
        approval = next(m for m in load_messages(cancelled) if m.kind == "approval")
        self.assertEqual(approval.payload["decision"], "rejected")
        self.assertEqual(approval.payload["note"], "no thanks")
        self.assertGreaterEqual(len([m for m in load_messages(cancelled) if m.kind == "notice"]), 3)

    def test_the_approval_request_is_not_duplicated(self):
        context = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.assertEqual(len([m for m in load_messages(context) if m.kind == "approval_request"]), 1)

    def test_a_pending_task_is_visible_while_the_agent_works(self):
        seen = {}

        class Peek(DeveloperAgent):
            def run(inner, context):
                seen["tasks"] = [t for t in tasks(context) if t["status"] == "pending"]
                seen["states"] = {s["name"]: s["state"] for s in run_states(context)}
                return super().run(context)

        agents = [PlannerAgent(RuleBasedPlanner()), Peek(self.store)]
        self.run_agents(agents)
        self.assertEqual([t["owner"] for t in seen["tasks"]], ["Developer"])
        self.assertEqual(seen["states"]["Developer"], "working")

    def test_an_unanswered_delegation_is_interrupted_not_working_and_is_superseded_on_retry(self):
        context = ProjectContext.new("x")
        send(context, "Manager", "Developer", "delegation", "Generate project files", "t1")
        live = {s["name"]: s for s in run_states(context, live=True)}
        dead = {s["name"]: s for s in run_states(context, live=False)}
        self.assertEqual(live["Developer"]["state"], "working")
        self.assertEqual(dead["Developer"]["state"], "failed")
        self.assertIn("Interrupted", dead["Developer"]["detail"])
        send(context, "Manager", "Developer", "delegation", "Generate project files", "t2")   # asked again after a restart
        send(context, "Developer", "Manager", "response", "done", "t2", {"status": "done"})
        self.assertEqual([(t["task_id"], t["status"]) for t in tasks(context)], [("t1", "failed"), ("t2", "done")])

    def test_the_manager_state_follows_the_run_not_its_last_event(self):
        context = self.build()
        self.assertEqual({s["name"]: s["state"] for s in run_states(context)}["Manager"], "completed")
        waiting = self.manager.run_pipeline(CALCULATOR, self.agents(), store=self.store)
        self.assertEqual({s["name"]: s["state"] for s in run_states(waiting)}["Manager"], "waiting")
        self.assertEqual({s["name"]: s["state"] for s in run_states(waiting, live=True)}["Manager"], "working")
        self.manager.approve(waiting, "A", False, store=self.store)
        self.assertEqual({s["name"]: s["state"] for s in run_states(waiting)}["Manager"], "completed")

    def test_a_task_recorded_after_approval_keeps_the_run_resumable(self):
        """Recording a delegation must not turn an approved-but-unfinished run into a stuck "running" one."""
        seen = {}

        class Crash(DeveloperAgent):
            def run(inner, context):
                seen["saved"] = type(self.store)(self.store.root).load(context.run_id)
                raise RuntimeError("crash")

        context = self.manager.run_pipeline(CALCULATOR, [PlannerAgent(RuleBasedPlanner()), Crash(self.store)], store=self.store)
        self.manager.approve(context, "A", True, store=self.store)
        reloaded = type(self.store)(self.store.root).load(context.run_id)
        self.manager.resume(reloaded, [PlannerAgent(RuleBasedPlanner()), Crash(self.store)], store=self.store)
        self.assertEqual(seen["saved"].status, AWAITING_APPROVAL)
        self.assertEqual([t["status"] for t in tasks(seen["saved"]) if t["owner"] == "Developer"], ["pending"])

    def test_the_message_log_is_defensive(self):
        context = ProjectContext.new("x")
        for raw in ("", "not json", "{}", '[1, "a", {"kind": "nope"}]', '[{"id": "x"}]'):
            context.notes[MESSAGES_KEY] = raw
            self.assertEqual(load_messages(context), [])
        with self.assertRaises(ValueError):
            send(context, "A", "B", "gossip", "x")
        context.notes[MESSAGES_KEY] = "[]"
        send(context, "A", "B", "notice", "x" * 1000, payload={"big": "y" * 10000})
        message = load_messages(context)[0]
        self.assertLessEqual(len(message.summary), 300)
        self.assertIn("note", message.payload)
        self.assertEqual(set(KINDS) >= {message.kind}, True)

    def test_the_log_stops_at_its_limit_without_failing(self):
        context = ProjectContext.new("x")
        context.notes[MESSAGES_KEY] = json.dumps([{"id": i, "run_id": "r", "sender": "A", "recipient": "B", "kind": "notice", "task_id": "", "time": "t", "summary": "s", "payload": {}} for i in range(MAX_MESSAGES)])
        self.assertIsNone(send(context, "A", "B", "notice", "one too many"))
        self.assertEqual(len(load_messages(context)), MAX_MESSAGES)


class RevisionTests(CollaborationCase):
    def test_a_review_finding_starts_one_revision_and_a_re_review(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        self.assertEqual(context.status, COMPLETED)
        events = [(e.agent, e.action, e.status) for e in context.events]
        self.assertIn(("Developer", "Revise files after review", DONE), events)
        self.assertIn(("Reviewer", "Review revised files", DONE), events)
        flow = self.kinds(context)
        self.assertIn(("Manager", "Developer", "revision_request"), flow)
        self.assertIn(("Developer", "Manager", "revision_result"), flow)
        request = next(m for m in load_messages(context) if m.kind == "revision_request")
        self.assertEqual(request.payload["findings"][0]["rule"], "file-modified")
        self.assertEqual(report_from_json(context.notes[REVIEW_KEY]).verdict, "ok")   # the second review is clean
        self.assertEqual(context.notes["revision_count"], "1")
        self.assertEqual(context.notes["revised_files"], "README.md")

    def test_the_issue_the_revision_fixed_is_closed_and_one_it_did_not_fix_stays_open(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        issues = [m for m in load_messages(context) if m.kind == "issue"]
        self.assertEqual([(m.payload["rule"], m.status) for m in issues], [("file-modified", "resolved")])
        # a finding that the second review still reports is not closed
        from aether.messages import send, settle_issues
        send(context, "Reviewer", "Manager", "issue", "major other-rule in a.py: x", "t99", {"rule": "other-rule", "path": "a.py"}, status="open")
        self.assertEqual(settle_issues(context, "Reviewer", {("other-rule", "a.py")}), 0)
        self.assertEqual(settle_issues(context, "Tester", set()), 0)     # another agent's issues are never touched
        self.assertEqual(settle_issues(context, "Reviewer", set()), 1)

    def test_only_the_developer_changed_files_and_the_record_matches_disk(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        workspace = Workspace(self.store.workspace_dir(context.run_id))
        import hashlib
        for record in context.files:
            self.assertEqual(hashlib.sha256(workspace.resolve(record.path).read_bytes()).hexdigest(), record.sha256, record.path)
        self.assertNotIn("edited by something else", workspace.read_text("README.md"))

    def test_a_clean_review_starts_no_revision(self):
        context = self.run_agents(self.pipeline())
        self.assertNotIn("revision_count", context.notes)
        self.assertNotIn("revision_request", [m.kind for m in load_messages(context)])

    def test_revision_is_bounded(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        TamperAgent(self.store).run(context)   # damaged again after the one allowed cycle
        reviewer = ReviewerAgent(self.store)
        context.notes.update(reviewer.run(context).notes)
        before = len(load_messages(context))
        self.manager._revision_cycle(context, reviewer, self.pipeline(), self.store)
        added = load_messages(context)[before:]
        self.assertEqual([m.kind for m in added], ["decision"])
        self.assertIn("limit", added[0].summary)
        self.assertEqual(MAX_REVISIONS, 1)
        self.assertEqual(context.notes["revision_count"], "1")

    def test_findings_the_developer_cannot_fix_are_declined_and_stay_open(self):
        class Hostile(DeveloperAgent):
            def run(self, context):
                workspace = Workspace(self.store.workspace_dir(context.run_id))
                return AgentResult(DONE, "1 file", updates={"files": [workspace.write_text("calculator.py", "def f(:\n", self.name)]})

        agents = [PlannerAgent(RuleBasedPlanner()), Hostile(self.store), ReviewerAgent(self.store), DocumentationAgent()]
        context = self.run_agents(agents)
        self.assertEqual(context.status, COMPLETED)   # a declined revision does not fail the run
        revision = next(e for e in context.events if e.action == "Revise files after review")
        self.assertEqual(revision.status, SKIPPED)
        self.assertIn("Not revised", revision.detail)
        self.assertEqual(next(m for m in load_messages(context) if m.kind == "revision_result").payload["status"], "declined")
        self.assertEqual(report_from_json(context.notes[REVIEW_KEY]).verdict, "changes_requested")

    def test_a_crashing_revision_is_contained(self):
        with mock.patch.object(DeveloperAgent, "revise", side_effect=RuntimeError("revise broke")):
            context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        self.assertEqual(context.status, COMPLETED)
        self.assertIn("revise broke", next(e for e in context.events if e.action == "Revise files after review").detail)

    def test_the_reviewer_never_writes(self):
        context = self.run_agents(self.pipeline(TamperAgent(self.store)))
        authors = {r.author for r in context.files}
        self.assertEqual(authors, {"Developer"})


class DocumentationTests(CollaborationCase):
    def test_it_documents_only_what_was_recorded(self):
        context = self.build()
        text = context.notes[DOC_KEY]
        self.assertTrue(text.startswith("# Engineering report"))
        for section in ("## Request", "## Plan", "## Implementation", "## Review", "## Testing", "## Known limits"):
            self.assertIn(section, text)
        for record in context.files:
            self.assertIn(record.path, text)
        self.assertEqual(json.loads(context.notes["documentation_sections"])[0], "Request")

    def test_without_a_sandbox_it_does_not_claim_the_tests_ran(self):
        context = self.run_agents([PlannerAgent(RuleBasedPlanner()), DeveloperAgent(self.store), ReviewerAgent(self.store),
                                   TesterAgent(self.store), DocumentationAgent()])
        text = context.notes[DOC_KEY]
        self.assertIn("No test was executed", text)
        self.assertIn("unverified", text)
        self.assertNotIn("passed**", text)

    def test_it_fails_when_there_is_nothing_to_document(self):
        context = self.run_agents(self.pipeline())
        context.files.clear()
        self.assertEqual(DocumentationAgent().run(context).status, "failed")

    def test_it_writes_no_project_file(self):
        context = self.build()
        self.assertNotIn("documentation", " ".join(f.path for f in context.files).lower())
        self.assertEqual({r.author for r in context.files}, {"Developer"})

    def test_render_is_bounded_and_survives_a_bare_context(self):
        text, titles = render(ProjectContext.new("only a request"))
        self.assertIn("Request", titles)
        self.assertIn("Reviewer did not run", text)


class DirectoryTests(ProjectCase):
    def env(self, **values):
        base = {"AETHER_VERIFICATION": "off", "AETHER_GENERATION": "off", "AETHER_SANDBOX": "off"}
        return mock.patch.dict(os.environ, {**base, **values})

    def test_every_agent_has_an_identity(self):
        names = [a["name"] for a in directory()]
        self.assertEqual(names[:11], ["Manager", "Planner", "Architect", "Developer", "Reviewer", "Tester", "Documentation", "Context", "Memory", "Safety", "Debugger"])
        for agent in directory()[:11]:
            self.assertTrue(agent["responsibilities"] and agent["inputs"] and agent["outputs"], agent["name"])
            self.assertEqual(agent["state"], "implemented")
            self.assertEqual(agent["domain"], "software")
        for agent in directory()[11:]:
            self.assertEqual((agent["state"], agent["availability"]), ("planned", "planned"))
            self.assertEqual(agent["domain"], "machine learning")
            self.assertEqual(agent["responsibilities"], [])   # roadmap names only: no invented capabilities

    def test_dependencies_name_real_agents(self):
        names = {a["name"] for a in directory()}
        for agent in directory():
            self.assertTrue(set(agent["depends_on"]) <= names, agent["name"])

    def test_availability_follows_configuration(self):
        with self.env():
            self.assertEqual(availability("Reviewer")[0], "disabled")
            self.assertEqual(availability("Tester")[0], "disabled")
            self.assertEqual(availability("Manager")[0], "available")
            self.assertEqual(availability("Experimentation")[0], "planned")
        with self.env(AETHER_VERIFICATION="review"):
            self.assertEqual(availability("Reviewer")[0], "available")
            self.assertEqual(availability("Tester")[0], "disabled")
        with self.env(AETHER_VERIFICATION="review+test"):
            state, reason = availability("Tester")
            self.assertEqual(state, "unavailable")   # no sandbox configured: fails closed
            self.assertIn("AETHER_SANDBOX", reason)

    def test_an_invalid_setting_does_not_crash_the_directory(self):
        with self.env(AETHER_VERIFICATION="everything", AETHER_SANDBOX="vm"):
            self.assertEqual(availability("Reviewer")[0], "disabled")
            self.assertTrue(directory())

    def test_run_states_come_from_events(self):
        context = self.make_run({"a.py": "x = 1\n"})
        states = {s["name"]: s for s in run_states(context)}
        self.assertEqual(states["Reviewer"]["state"], "idle")
        context.record("Reviewer", "Review generated files", DONE, "ok")
        context.record("Tester", "Run project tests in the sandbox", DONE, "unavailable: x")
        context.notes["test_report"] = json.dumps({"schema": 1, "status": "unavailable", "reason": "no sandbox", "tests": []})
        states = {s["name"]: s for s in run_states(context)}
        self.assertEqual(states["Reviewer"]["state"], "completed")
        self.assertEqual((states["Tester"]["state"], states["Tester"]["detail"]), ("unavailable", "no sandbox"))


if __name__ == "__main__":
    unittest.main()
