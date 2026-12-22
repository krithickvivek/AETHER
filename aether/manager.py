"""Manager agent: understands a requirement and coordinates the workflow."""

import json
import time
from dataclasses import fields
from typing import Callable

from aether.agents import Agent, AgentResult, PlannerAgent
from aether.context import (
    APPROVED, AWAITING_APPROVAL, CANCELLED, COMPLETED, DONE, FAILED, REJECTED, RUNNING, SKIPPED, WAITING,
    Approval, ProjectContext, RunStore, now,
)
from aether.feature_detection import FEATURE_KEYWORDS, detect_features  # noqa: F401 (re-exported)
from aether.bus import AgentBus
from aether import runcontrol
from aether.messages import (handoff_payload, is_direct, load_messages, next_task_id, produced_payload, record_plan, send, settle_interrupted, settle_issues,
                              settle_orphans, settle_task, upstream_refs)
from aether.capabilities import ApprovalBlocked, NOTE_ANALYSIS, assess, block_for, environment_from_config
from aether.snapshot_context import NOTE_SNAPSHOT
from aether.intent_model import combine, get_opinion, needs_opinion
from aether.models import Plan, TaskBrief
from aether.planner import Planner
from aether.understanding import TaskAnalysis, analyse
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json

# ProjectContext fields an agent may set through AgentResult.updates.
_UPDATABLE = {f.name for f in fields(ProjectContext)} - {
    "run_id", "requirement", "created_at", "status", "events", "approvals"}

MAX_REVISIONS = 1   # review-driven revision cycles per run: the Manager never loops on its own
MAX_TEST_REVISIONS = 1   # and one more, separately, after a test failure (a change the code model wrote; aether/engineering.py)
SCOPE_KEY = "scope_check"   # the Tester's change-scope check after a test-driven correction (aether/engineering.py, P4)
SCOPE_REVIEWED = ("unneeded", "inconclusive")   # results that add a finding, so the Reviewer looks again
DIAGNOSIS_KEY = "diagnosis"   # the Debugger's diagnosis of failing tests (aether/debugger.py)


class ManagerAgent:
    """Receives a requirement, builds a brief, and hands planning off to a Planner."""

    def __init__(self, planner: Planner, log: Callable[[str], None] = print, analysis: TaskAnalysis | None = None,
                 second_opinion=None, snapshot=None):
        self.planner = planner
        self.log = log
        # A caller that knows more (the API knows the user's projects) hands in its analysis; otherwise the Manager reads the
        # requirement itself. Either way every run is understood and assessed before anything can be approved.
        self.analysis = analysis
        self.second_opinion = second_opinion   # an LLMProvider, or None (rules only); only used when no analysis was handed in
        # The accepted snapshot this run is about (a SnapshotPin taken from the project's own record), or None. It is pinned to the run so that run,
        # project and snapshot ids stay together, and it is the only source of existing-code context: nothing is ever read from the original folder.
        self.snapshot = snapshot

    def understand(self, requirement: str) -> TaskBrief:
        """Clean up the requirement, work out what is being asked (intent, requirements, project context) and which features it
        needs, and assess whether AETHER has a route to do it. The brief carries all of it to the Planner."""
        cleaned = " ".join(requirement.split())
        if not cleaned:
            raise ValueError("The requirement is empty. Please describe the software you want.")
        features = detect_features(cleaned)
        analysis = self.analysis
        if analysis is None:
            analysis = analyse(cleaned)
            if self.second_opinion is not None and needs_opinion(analysis):
                analysis = combine(analysis, get_opinion(self.second_opinion, cleaned))
        self.analysis = analysis
        capability = assess(analysis, cleaned, environment_from_config(has_ingested_project=self.snapshot is not None,
                                                                       snapshot_id=None if self.snapshot is None else self.snapshot.snapshot_id))
        return TaskBrief(requirement=cleaned, features=features, intent=analysis.intent, intent_confidence=analysis.confidence,
                         requirements=list(analysis.requirements), project_id=analysis.follow_up.project_id,
                         capability={"executable": capability.executable, "route": capability.route, "answerable": capability.answerable,
                                     "limitation": capability.limitation, "next_steps": list(capability.next_steps)})

    def run(self, requirement: str) -> Plan:
        """Plan only: a thin compatibility wrapper over run_pipeline() (the one execution path).

        Runs the pipeline with just this Manager's planner and returns the plan. It behaves as it always
        did: an unusable requirement raises ValueError, an exception from the planner is raised unchanged,
        and the log shows the same four messages."""
        agent = _PlanOnlyAgent(self.planner)
        # The pipeline's own "[Manager] Planner: done (...)" line is replaced by the plan-only summary below.
        pipeline_log, self.log = self.log, lambda message: (
            None if message.startswith(f"[Manager] {agent.name}: ") else pipeline_log(message))
        try:
            context = self.run_pipeline(requirement, [agent])
        finally:
            self.log = pipeline_log
        if context.plan is None:
            if agent.error is not None:
                raise agent.error
            failure = next((e for e in context.events if e.status == FAILED), None)
            raise ValueError(failure.detail if failure else "The Manager could not produce a plan.")
        self.log(f"[Manager] Received a plan with {len(context.plan.steps)} steps from {context.plan.planner_name}.")
        return context.plan

    def run_pipeline(self, requirement: str, agents: list[Agent], store: RunStore | None = None) -> ProjectContext:
        """Run a requirement through a sequence of agents, sharing one ProjectContext.

        Each agent's result is recorded as it really happened. If an agent fails or crashes,
        the later agents are recorded as skipped. Before an agent that has a checkpoint, the run
        pauses (status AWAITING_APPROVAL) until approve() and resume() are called.
        With a store, the context is saved after every step.
        """
        context = ProjectContext.new(requirement)
        try:
            context.brief = self.understand(requirement)
        except ValueError as exc:
            context.record("Manager", "Understand requirement", FAILED, str(exc))
            return self._finish(context, agents, store, failed=True)

        count = len(context.brief.features)
        brief = context.brief
        context.notes[NOTE_ANALYSIS] = json.dumps(self.analysis.to_dict(), separators=(",", ":"))
        route = brief.capability.get("route")
        if self.snapshot is not None:
            context.notes[NOTE_SNAPSHOT] = self.snapshot.to_note()
        context.record("Manager", "Understand requirement", DONE,
                       f"{count} feature{'s' if count != 1 else ''} detected; understood as {brief.intent} "
                       f"({round(brief.intent_confidence * 100)}% sure); "
                       + (f"route: {route}" if brief.capability.get("executable") else "answerable from the project snapshot" if brief.capability.get("answerable")
                          else "no executable route yet")
                       + (f"; project {self.snapshot.project_id}, snapshot {self.snapshot.snapshot_id}" if self.snapshot is not None else ""))
        self.log(f"[Manager] Requirement received: {context.brief.requirement}")
        self.log(f"[Manager] Detected features: {', '.join(context.brief.features) or 'none (core steps only)'}")
        self._save(context, store)
        return self._run_agents(context, agents, store)

    def approve(self, context: ProjectContext, checkpoint: str, approved: bool, note: str = "",
                store: RunStore | None = None, choice: str = "") -> ProjectContext:
        """Record the user's decision at a checkpoint. Rejecting cancels the run.

        `choice` records an option the user explicitly picked with the approval (for example a
        template override), so the agent after the checkpoint acts on a recorded human decision.
        """
        if context.status != AWAITING_APPROVAL:
            raise ValueError("This run is not waiting for approval.")
        if approved:
            block = block_for(context)   # the capability guard: unclear or unsupported requests are never approved into execution
            if block is not None:
                raise ApprovalBlocked(block)
        decision = APPROVED if approved else REJECTED
        choice = choice if approved else ""
        context.approvals.append(Approval(checkpoint, decision, now(), note, choice))
        if approved:
            detail = f"Approved with an explicit override: {choice}" if choice else "Approved"
        else:
            detail = f"Rejected{': ' + note if note else ''}"
        context.record("User", f"Checkpoint {checkpoint}", DONE if approved else FAILED, detail)
        send(context, "User", "Manager", "approval", f"Checkpoint {checkpoint}: {decision}", payload={"checkpoint": checkpoint, "decision": decision, "note": note, "choice": choice}, status=decision, event=len(context.events) - 1)
        self.log(f"[Manager] Checkpoint {checkpoint}: {decision} by the user.")
        if not approved:
            context.status = CANCELLED
        self._save(context, store)
        return context

    def resume(self, context: ProjectContext, agents: list[Agent], store: RunStore | None = None) -> ProjectContext:
        """Continue a paused run with the same agent list. Agents that already finished are not re-run."""
        if context.status == CANCELLED:
            done = self._done_agents(context)
            for agent in (a for a in agents if not getattr(a, "service", False)):
                if (agent.name, agent.action) not in done and not self._skipped(context, agent):
                    context.record(agent.name, agent.action, SKIPPED, "Not run: the plan was rejected")
                    send(context, "Manager", agent.name, "notice", f"{agent.name} not run: the plan was rejected", status="skipped", event=len(context.events) - 1)
            self._save(context, store)
            return context
        if context.status != AWAITING_APPROVAL:
            raise ValueError("Only a run that is waiting for approval can be resumed.")
        context.status = RUNNING
        return self._run_agents(context, agents, store)

    @staticmethod
    def _needs(agent: Agent, agents: list[Agent]) -> list[str]:
        """The names this agent waits for: its declared dependencies that are in this run, or, when it declares none
        (depends_on is None), every agent listed before it, which is a plain sequence."""
        present = {a.name for a in agents}
        if agent.depends_on is None:
            before = agents[:agents.index(agent)]
            return list(dict.fromkeys(a.name for a in before))
        return [name for name in agent.depends_on if name in present and name != agent.name]

    def _run_agents(self, context: ProjectContext, agents: list[Agent], store: RunStore | None) -> ProjectContext:
        """Run the agents with this run's cancel flag installed for everything beneath (see aether.runcontrol), and drop the flag when the work ends."""
        with runcontrol.scope(context.run_id):
            try:
                return self._run_agents_inner(context, agents, store)
            finally:
                runcontrol.forget(context.run_id)

    def _cancel_run(self, context: ProjectContext, pending: list[Agent], store: RunStore | None) -> ProjectContext:
        """The person stopped the run: nothing further starts. Every agent that had not run is recorded as skipped, and the run is cancelled (never completed, never failed)."""
        context.record("Manager", "Cancelled by the user", DONE, "The run was cancelled; no further agent was started and nothing more was applied.")
        for agent in pending:
            context.record(agent.name, agent.action, SKIPPED, "Not run: the run was cancelled by the user")
            send(context, "Manager", agent.name, "notice", f"{agent.name} not run: the run was cancelled by the user", status="skipped", event=len(context.events) - 1)
        context.status = CANCELLED
        self.log("[Manager] The run was cancelled by the user.")
        self._save(context, store)
        return context

    def _run_agents_inner(self, context: ProjectContext, agents: list[Agent], store: RunStore | None) -> ProjectContext:
        """Run the agents in dependency order: an agent starts when everything it needs is done, in list order among the
        ready ones. If something it needs failed or was skipped, it is skipped too (and says why); agents that do not
        depend on the failure still run. A checkpoint is a barrier: nothing listed after an unapproved checkpoint starts."""
        services = {getattr(a, "name"): getattr(a, "inner", a) for a in agents if getattr(a, "service", False) or hasattr(getattr(a, "inner", a), "handle") or getattr(getattr(a, "inner", a), "receives_direct", False)}
        agents = [a for a in agents if not getattr(a, "service", False)]
        self.services = services
        settle_orphans(context)   # a direct request interrupted by a crash is closed as failed before anything new starts
        record_plan(context, [{"name": a.name, "action": a.action, "depends_on": self._needs(a, agents)} for a in agents])
        done = self._done_agents(context)
        outcome = {a.name: DONE for a in agents if (a.name, a.action) in done}
        pending = [a for a in agents if (a.name, a.action) not in done]
        failed = False
        while pending:
            if runcontrol.is_cancelled(context.run_id):
                return self._cancel_run(context, pending, store)
            barrier = next((i for i, a in enumerate(pending) if getattr(a, "checkpoint", None)
                            and not self._approved(context, a.checkpoint)), None)
            candidates = pending if barrier is None else pending[:barrier + 1]
            agent = None
            for candidate in candidates:
                needs = self._needs(candidate, agents)
                broken = [n for n in needs if outcome.get(n) in (FAILED, SKIPPED)]
                if broken:
                    context.record(candidate.name, candidate.action, SKIPPED, f"Not reached: {', '.join(broken)} did not complete")
                    send(context, "Manager", candidate.name, "notice", f"{candidate.name} not run: {', '.join(broken)} did not complete",
                         status="skipped", event=len(context.events) - 1)
                    outcome[candidate.name] = SKIPPED
                    pending.remove(candidate)
                    agent = False
                    break
                if all(outcome.get(n) == DONE for n in needs):
                    agent = candidate
                    break
            if agent is False:
                continue
            if agent is None:   # nothing can start: a dependency cycle or a dependency that never ran
                for candidate in pending:
                    context.record(candidate.name, candidate.action, SKIPPED, "Not reached: its dependencies could not be satisfied")
                    send(context, "Manager", candidate.name, "notice", f"{candidate.name} not run: its dependencies could not be satisfied",
                         status="skipped", event=len(context.events) - 1)
                failed = True
                break

            checkpoint = getattr(agent, "checkpoint", None)
            if checkpoint and not self._approved(context, checkpoint):
                title = getattr(agent, "checkpoint_title", "Approval needed")
                context.record("Manager", f"Checkpoint {checkpoint}: {title}", WAITING, agent.preview(context))
                last = load_messages(context)[-1:]
                if not (last and last[0].kind == "approval_request" and last[0].payload.get("checkpoint") == checkpoint):
                    send(context, "Manager", "User", "approval_request", f"Checkpoint {checkpoint}: {title}", payload={"checkpoint": checkpoint, "before": agent.name, "preview": agent.preview(context)[:500]},
                         status="waiting", event=len(context.events) - 1)
                context.status = AWAITING_APPROVAL
                self.log(f"[Manager] Waiting for your approval at checkpoint {checkpoint} before {agent.name}.")
                self._save(context, store)
                return context

            self.log(f"[Manager] Handing off to {agent.handoff_label}...")
            settle_interrupted(context, agent.name)   # a request left unanswered by a crash is closed as failed before it is asked again
            task = next_task_id(context)
            needs = self._needs(agent, agents)
            reason = f"{', '.join(needs)} finished" if needs else "No dependencies: it can start immediately"
            asked = send(context, "Manager", agent.name, "delegation", agent.action, task, {**handoff_payload(agent.name, context), "reason": reason},
                         status="sent", refs=upstream_refs(context, needs))
            self._save_delegation(context, store)
            start = time.perf_counter()
            pending.remove(agent)
            bus = self._open_bus(context, agent, task, asked, store)
            try:
                result = agent.run(context)
            except Exception as exc:
                self._close_bus(context, agent, bus, task)
                context.record(agent.name, agent.action, FAILED, f"{type(exc).__name__}: {exc}", _elapsed(start))
                send(context, agent.name, "Manager", "response", f"{agent.action}: failed", task, {"status": FAILED, "detail": f"{type(exc).__name__}: {exc}"[:300]},
                     status="failed", event=len(context.events) - 1, parent=asked.id if asked else None)
                settle_task(context, task, "failed")
                outcome[agent.name], failed = FAILED, True
                self._save(context, store)
                continue

            self._close_bus(context, agent, bus, task)
            for attempt in result.attempts:
                context.record(agent.name, attempt.action, attempt.status, attempt.detail)
            forbidden = sorted(set(result.updates) - _UPDATABLE)
            if forbidden:
                context.record(agent.name, agent.action, FAILED,
                               f"Tried to change {', '.join(forbidden)}, which agents may not set.", _elapsed(start))
                send(context, agent.name, "Manager", "response", f"{agent.action}: rejected", task, {"status": FAILED, "detail": f"Tried to change {', '.join(forbidden)}"},
                     status="failed", event=len(context.events) - 1, parent=asked.id if asked else None)
                settle_task(context, task, "failed")
                outcome[agent.name], failed = FAILED, True
                self._save(context, store)
                continue
            for key, value in result.updates.items():
                setattr(context, key, value)
            context.notes.update(result.notes)
            context.record(agent.name, agent.action, result.status, result.detail, _elapsed(start))
            answer = send(context, agent.name, "Manager", "response", f"{agent.action}: {result.status}", task, produced_payload(agent.name, context, result.status, result.detail),
                          status=result.status, event=len(context.events) - 1, parent=asked.id if asked else None)
            settle_task(context, task, result.status)
            for item in result.raised[:10]:
                kind = item.get("kind") if item.get("kind") in ("issue", "clarification_request") else "issue"
                send(context, agent.name, "User" if kind == "clarification_request" else "Manager", kind, str(item.get("summary", ""))[:300], task,
                     item.get("payload") if isinstance(item.get("payload"), dict) else {}, status="open", event=len(context.events) - 1,
                     parent=answer.id if answer else None)
            self.log(f"[Manager] {agent.name}: {result.status} ({result.detail}).")
            self._save(context, store)
            outcome[agent.name] = result.status
            if result.status == FAILED:
                failed = True
                continue
            if agent.name == "Reviewer":
                self._revision_cycle(context, agent, agents, store)
            elif agent.name == "Tester":
                self._test_correction_cycle(context, agent, agents, store)

        if failed and runcontrol.is_cancelled(context.run_id):   # an agent stopped because the person pressed Stop: that is a cancelled run, not a failed one
            return self._cancel_run(context, [], store)
        return self._finish(context, [], store, failed=failed)

    services: dict = {}
    direct_communication = True   # False: agents get no bus, every exchange goes through the Manager (the revision cycle below)

    def _open_bus(self, context: ProjectContext, agent: Agent, task: str, asked, store: RunStore | None) -> AgentBus | None:
        """Give the agent its channel for this task only. Without services there is nothing to talk to, and no bus."""
        if not self.services or not self.direct_communication:
            return None
        bus = AgentBus(context, agent.name, task, self.services, save=lambda: self._save_delegation(context, store), updatable=_UPDATABLE,
                       parent_id=asked.id if asked else None)
        for target in (agent, getattr(agent, "inner", None)):
            if target is not None:
                target.bus = bus
        return bus

    def _close_bus(self, context: ProjectContext, agent: Agent, bus: AgentBus | None, task: str) -> None:
        """End the agent's channel, then supervise: the Manager did not relay these messages, but it sees what happened. Anything a
        service raised to a person (a safety block) and that is still open becomes a decision waiting for that person, on record."""
        if bus is None:
            return
        bus.close()
        for target in (agent, getattr(agent, "inner", None)):
            if target is not None:
                target.bus = None
        mine = [m for m in load_messages(context) if m.task_id == task and is_direct(m)]
        if not mine:
            return
        exchanged = sorted({f"{m.sender} -> {m.recipient}" for m in mine})
        context.record("Manager", f"Supervised {agent.name}'s direct exchange", DONE, f"{len(mine)} message(s) between agents, not relayed: {', '.join(exchanged)}"[:300])
        for m in (m for m in load_messages(context) if m.task_id == task):
            if m.kind == "escalation" and m.status == "open" and m.sender in self.services and m.recipient == "User":
                send(context, "Manager", "User", "decision", f"Waiting for your decision: {m.summary}"[:300], task, {"escalation": m.id}, status="open", parent=m.id)

    def _save_delegation(self, context: ProjectContext, store: RunStore | None) -> None:
        """Put the task on record before the agent starts, so a live view can show it working.

        After a human approval the run rests as "approved, not finished" (AWAITING_APPROVAL with the approval on record)
        until the work is done: that is what lets a crash or a shutdown be resumed without a second approval. This save
        keeps that resting state, so recording a delegation can never turn an interrupted run into a stuck "running" one."""
        status = context.status
        if any(a.decision == APPROVED for a in context.approvals):
            context.status = AWAITING_APPROVAL
        try:
            self._save(context, store)
        finally:
            context.status = status

    def _revision_cycle(self, context: ProjectContext, reviewer: Agent, agents: list[Agent], store: RunStore | None) -> None:
        """After a review with blocking or major findings: hand them to the Developer as concrete tasks, once.

        Bounded (MAX_REVISIONS per run). The Reviewer stays read-only; only the Developer changes files, and only what its
        revise() can correct without guessing. The result is reviewed again. Declined or failed revisions leave the findings
        open and are recorded, and never fail the run."""
        report = report_from_json(context.notes.get(REVIEW_KEY))
        findings = [f for f in (report.findings if report else []) if f.severity in ("blocker", "major")]
        if not findings or runcontrol.is_cancelled(context.run_id):
            return
        developer = next((getattr(a, "inner", a) for a in agents if hasattr(getattr(a, "inner", a), "revise")), None)
        used = int(context.notes.get("revision_count") or 0)
        if developer is None or used >= MAX_REVISIONS:
            why = "no Developer is available to revise" if developer is None else f"the limit of {MAX_REVISIONS} revision cycle(s) is used"
            send(context, "Manager", "User", "decision", f"Not revising: {why}; {len(findings)} finding(s) stay open", payload={"open_findings": len(findings)}, status="open")
            return
        context.notes["revision_count"] = str(used + 1)
        task = next_task_id(context)
        open_issues = [m for m in load_messages(context) if m.kind == "issue" and m.sender == reviewer.name and m.status == "open"]
        rows = [{"severity": f.severity, "rule": f.rule, "path": f.path, "line": f.line, "message": f.message, "recommendation": f.recommendation} for f in findings[:20]]
        request = send(context, "Manager", "Developer", "revision_request", f"Revision {used + 1}: {len(findings)} finding(s) from the review", task,
                       {"findings": rows, "reason": f"{reviewer.name} reported {len(findings)} blocking or major finding(s)"}, status="sent",
                       parent=open_issues[0].id if open_issues else None, refs={"messages": [m.id for m in open_issues]})
        start = time.perf_counter()
        action = "Revise files after review"
        try:
            result = developer.revise(context, rows)
        except Exception as exc:
            result = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
        if result.status != DONE or set(result.updates) - _UPDATABLE:
            context.record("Developer", action, SKIPPED, f"Not revised: {result.detail}", _elapsed(start))
            send(context, "Developer", "Manager", "revision_result", "Declined", task, {"status": "declined", "detail": result.detail[:300]}, status="declined", event=len(context.events) - 1,
                 parent=request.id if request else None)
            settle_task(context, task, "declined")
            self._save(context, store)
            return
        for key, value in result.updates.items():
            setattr(context, key, value)
        context.notes.update(result.notes)
        context.record("Developer", action, DONE, result.detail, _elapsed(start))
        revised = send(context, "Developer", "Manager", "revision_result", "Revised", task, {"status": "done", "detail": result.detail[:300], "files": result.notes.get("revised_files", "")}, status="done",
                       event=len(context.events) - 1, parent=request.id if request else None)
        settle_task(context, task, "done")
        self._save(context, store)
        review_task = next_task_id(context)
        again_asked = send(context, "Manager", reviewer.name, "delegation", "Review revised files", review_task,
                           {**handoff_payload(reviewer.name, context), "reason": "Developer returned a revision"}, status="sent",
                           parent=revised.id if revised else None, refs={"messages": [revised.id] if revised else []})
        start = time.perf_counter()
        try:
            again = reviewer.run(context)
        except Exception as exc:
            again = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
        if again.status == DONE and not (set(again.updates) - _UPDATABLE):
            context.notes.update(again.notes)
            fresh = report_from_json(context.notes.get(REVIEW_KEY))
            remaining = {(f.rule, f.path) for f in (fresh.findings if fresh else []) if f.severity in ("blocker", "major")}
            settle_issues(context, reviewer.name, remaining)   # only what the new review no longer finds is closed
        context.record(reviewer.name, "Review revised files", again.status, again.detail, _elapsed(start))
        send(context, reviewer.name, "Manager", "response", f"Review revised files: {again.status}", review_task, produced_payload(reviewer.name, context, again.status, again.detail),
             status=again.status, event=len(context.events) - 1, parent=again_asked.id if again_asked else None)
        settle_task(context, review_task, again.status)
        self._save(context, store)

    def _test_correction_cycle(self, context: ProjectContext, tester: Agent, agents: list[Agent], store: RunStore | None) -> None:
        """After the tests broke something in a change the code model wrote: hand the failing tests (and their output) to the Developer, once, then review
        and test the revision again. Bounded (MAX_TEST_REVISIONS per run). The Tester stays read-only. A refused or failed correction leaves the failure on
        record and the promotion gate keeps the change from being promoted; it never fails the run."""
        inner = getattr(tester, "inner", tester)
        failures = inner.failures(context) if hasattr(inner, "failures") else []
        if not failures or runcontrol.is_cancelled(context.run_id):
            return
        diagnosed = self._diagnose(context, failures, "Diagnose the test failures", store)
        if diagnosed and not runcontrol.is_cancelled(context.run_id):
            failures = [{**f, "diagnosis": diagnosed[f["test"]]} if f["test"] in diagnosed else f for f in failures]
        developer = next((getattr(a, "inner", a) for a in agents if hasattr(getattr(a, "inner", a), "revise_after_tests")), None)
        reviewer = next((a for a in agents if a.name == "Reviewer"), None)
        used = int(context.notes.get("test_revision_count") or 0)
        if developer is None or reviewer is None or used >= MAX_TEST_REVISIONS:
            why = "no Developer is available to revise" if developer is None or reviewer is None else f"the limit of {MAX_TEST_REVISIONS} test-driven revision(s) is used"
            send(context, "Manager", "User", "decision", f"Not revising after the test failure: {why}; {len(failures)} failing test(s) stay open", payload={"open_failures": len(failures)}, status="open")
            return
        context.notes["test_revision_count"] = str(used + 1)
        task = next_task_id(context)
        open_issues = [m for m in load_messages(context) if m.kind == "issue" and m.sender == tester.name and m.status == "open"]
        request = send(context, "Manager", "Developer", "revision_request", f"Revision after tests: {len(failures)} failing test(s)", task,
                       {"failures": [{"test": f["test"], "failure": f["failure"][:300], **({"diagnosis": f["diagnosis"]["summary"][:300]} if f.get("diagnosis") else {})}
                                     for f in failures[:6]], "reason": (f"{tester.name} found that the test(s) the request is about failed before the change and still fail after it" if any(f.get("kind") == "still_failing" for f in failures)
                                                                   else f"{tester.name} found that test(s) the change added fail" + (", and tests that passed before the change fail after it" if any(f.get("kind") != "new_failing" for f in failures) else "")
                                                                   if any(f.get("kind") == "new_failing" for f in failures)
                                                                   else f"{tester.name} found tests that passed before the change and fail after it")},
                       status="sent", parent=open_issues[0].id if open_issues else None, refs={"messages": [m.id for m in open_issues]})
        start = time.perf_counter()
        action = "Revise files after test failure"
        try:
            result = developer.revise_after_tests(context, failures)
        except Exception as exc:
            result = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
        if result.status != DONE or set(result.updates) - _UPDATABLE:
            context.record("Developer", action, SKIPPED, f"Not revised: {result.detail}", _elapsed(start))
            send(context, "Developer", "Manager", "revision_result", "Declined", task, {"status": "declined", "detail": result.detail[:300]}, status="declined",
                 event=len(context.events) - 1, parent=request.id if request else None)
            settle_task(context, task, "declined")
            self._save(context, store)
            return
        context.notes.update(result.notes)
        context.record("Developer", action, DONE, result.detail, _elapsed(start))
        revised = send(context, "Developer", "Manager", "revision_result", "Revised", task, {"status": "done", "detail": result.detail[:300], "files": result.notes.get("revised_files", "")},
                       status="done", event=len(context.events) - 1, parent=request.id if request else None)
        settle_task(context, task, "done")
        self._save(context, store)
        parent = revised
        for again_agent, label in ((reviewer, "Review revised files"), (tester, "Re-run the tests after the revision")):
            again_task = next_task_id(context)
            asked = send(context, "Manager", again_agent.name, "delegation", label, again_task, {**handoff_payload(again_agent.name, context), "reason": "Developer returned a revision after the test failure"},
                         status="sent", parent=parent.id if parent else None, refs={"messages": [parent.id] if parent else []})
            begin = time.perf_counter()
            bus = self._open_bus(context, again_agent, again_task, asked, store)   # the same Safety check as the first run: a rerun is not a way around it
            try:
                outcome = again_agent.run(context)
            except Exception as exc:
                outcome = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
            self._close_bus(context, again_agent, bus, again_task)
            if outcome.status == DONE and not (set(outcome.updates) - _UPDATABLE):
                context.notes.update(outcome.notes)
            context.record(again_agent.name, label, outcome.status, outcome.detail, _elapsed(begin))
            parent = send(context, again_agent.name, "Manager", "response", f"{label}: {outcome.status}", again_task, produced_payload(again_agent.name, context, outcome.status, outcome.detail),
                          status=outcome.status, event=len(context.events) - 1, parent=asked.id if asked else None)
            settle_task(context, again_task, outcome.status)
            self._save(context, store)
            if outcome.status != DONE:
                break
        else:
            remaining = inner.failures(context) if hasattr(inner, "failures") else []
            if remaining and not runcontrol.is_cancelled(context.run_id):   # the correction did not fix everything: the record says where the failures are now
                self._diagnose(context, remaining, "Diagnose the failures that remain after the revision", store, parent)
            if outcome.notes.get(SCOPE_KEY) in SCOPE_REVIEWED and not runcontrol.is_cancelled(context.run_id):
                self._final_review(context, reviewer, parent, store)

    def _diagnose(self, context: ProjectContext, failures: list[dict], label: str, store: RunStore | None, parent=None) -> dict[str, dict]:
        """Ask the Debugger (aether/debugger.py) where and why the failing tests fail, before anyone corrects them. Read-only: it runs nothing and changes no
        project file. Its diagnosis is recorded and handed to the Developer with the failures; when it cannot diagnose (or is not in the run) the correction
        goes ahead exactly as it would without it, and the run is never failed by it. Returns the diagnosis of each test it diagnosed, by test id."""
        debugger = self.services.get("Debugger")
        if debugger is None or not hasattr(debugger, "diagnose"):
            return {}
        task = next_task_id(context)
        asked = send(context, "Manager", "Debugger", "delegation", label, task,
                     {"failing_tests": [f.get("test", "") for f in failures[:6]], "reason": f"{len(failures)} failing test(s) after the change"},
                     status="sent", parent=parent.id if parent else None, refs={"messages": [parent.id] if parent else []})
        self._save_delegation(context, store)
        begin = time.perf_counter()
        try:
            result = debugger.diagnose(context, failures)
        except Exception as exc:
            result = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
        allowed = result.status == DONE and not (set(result.updates) - _UPDATABLE)
        if allowed:
            context.notes.update(result.notes)
        context.record("Debugger", label, result.status if allowed else FAILED, result.detail, _elapsed(begin))
        items = []
        if allowed:
            try:
                items = json.loads(result.notes.get(DIAGNOSIS_KEY) or "{}").get("items") or []
            except (TypeError, ValueError, AttributeError):
                items = []
        payload = {"status": result.status if allowed else FAILED, "detail": result.detail[:300],
                   "diagnoses": [{"test": i.get("test"), "category": i.get("category"), "confidence": i.get("confidence"), "summary": str(i.get("summary", ""))[:300]}
                                 for i in items[:6] if isinstance(i, dict)]}
        send(context, "Debugger", "Manager", "response", f"{label}: {payload['status']}", task, payload, status=payload["status"],
             event=len(context.events) - 1, parent=asked.id if asked else None)
        settle_task(context, task, payload["status"])
        self._save(context, store)
        return {i["test"]: i for i in items if isinstance(i, dict) and isinstance(i.get("test"), str) and i.get("summary")}

    def _final_review(self, context: ProjectContext, reviewer: Agent, parent, store: RunStore | None) -> None:
        """After the Tester's change-scope check (P4) found edits from an earlier attempt that the tests do not need, or could not tell: the Reviewer reviews once more, so
        the final review carries that evidence as a finding. Review only: no revision follows, nothing is reverted, and the promotion gate and the person decide."""
        task = next_task_id(context)
        label = "Final review after the change-scope check"
        asked = send(context, "Manager", reviewer.name, "delegation", label, task, {**handoff_payload(reviewer.name, context), "reason": "the Tester recorded a change-scope check"},
                     status="sent", parent=parent.id if parent else None, refs={"messages": [parent.id] if parent else []})
        begin = time.perf_counter()
        bus = self._open_bus(context, reviewer, task, asked, store)
        try:
            outcome = reviewer.run(context)
        except Exception as exc:
            outcome = AgentResult(FAILED, f"{type(exc).__name__}: {exc}")
        self._close_bus(context, reviewer, bus, task)
        if outcome.status == DONE and not (set(outcome.updates) - _UPDATABLE):
            context.notes.update(outcome.notes)
        context.record(reviewer.name, label, outcome.status, outcome.detail, _elapsed(begin))
        answer = send(context, reviewer.name, "Manager", "response", f"{label}: {outcome.status}", task, produced_payload(reviewer.name, context, outcome.status, outcome.detail),
                      status=outcome.status, event=len(context.events) - 1, parent=asked.id if asked else None)
        for item in outcome.raised[:10]:   # the new blocking finding is raised like any other review issue
            send(context, reviewer.name, "Manager", "issue", str(item.get("summary", ""))[:300], task, item.get("payload") if isinstance(item.get("payload"), dict) else {},
                 status="open", event=len(context.events) - 1, parent=answer.id if answer else None)
        settle_task(context, task, outcome.status)
        self._save(context, store)

    def _finish(self, context: ProjectContext, remaining: list[Agent], store: RunStore | None,
                failed: bool) -> ProjectContext:
        for agent in remaining:
            context.record(agent.name, agent.action, SKIPPED, "Not reached: an earlier step failed")
            send(context, "Manager", agent.name, "notice", f"{agent.name} not run: an earlier step failed")
        self._escalate(context)
        context.status = FAILED if failed else COMPLETED
        self._remember(context)
        self._save(context, store)
        return context

    def _remember(self, context: ProjectContext) -> None:
        """Offer the finished run's outcome to the Memory agent's store. Only the Manager decides this, and the store accepts only
        approved knowledge (completed, reviewed without blocking findings, tests not failing); a refusal is recorded with its reason."""
        memory = self.services.get("Memory")
        if memory is None:
            return
        from aether.memory import consider
        verdict = consider(memory.store, context)
        context.record("Memory", "Store approved knowledge", DONE if verdict.stored else SKIPPED, verdict.reason)
        send(context, "Manager", "Memory", "notice", f"{'Stored' if verdict.stored else 'Not stored'}: {verdict.reason.removeprefix('Stored: ')}"[:300], payload={"memory": verdict.entry.id if verdict.entry else None},
             status="done" if verdict.stored else "declined", event=len(context.events) - 1)

    @staticmethod
    def _escalate(context: ProjectContext) -> None:
        """What agents could not settle goes to a person, on record: blocking review findings that are still open, and tests that
        ran and failed. A run is never presented as cleanly finished while either is outstanding. Repeats are not duplicated."""
        report = report_from_json(context.notes.get(REVIEW_KEY))
        left = [f for f in (report.findings if report else []) if f.severity in ("blocker", "major")]
        if left:
            reviewed = next((m for m in reversed(load_messages(context)) if m.kind == "response" and m.sender == "Reviewer"), None)
            send(context, "Manager", "User", "escalation", f"{len(left)} blocking or major review finding(s) remain open: a person must decide before this project is used",
                 payload={"findings": [{"severity": f.severity, "rule": f.rule, "path": f.path} for f in left[:10]]}, status="open", parent=reviewed.id if reviewed else None)
        try:
            tests = json.loads(context.notes.get("test_report") or "null")
        except ValueError:
            tests = None
        if isinstance(tests, dict) and tests.get("status") == "failed":
            tested = next((m for m in reversed(load_messages(context)) if m.kind == "response" and m.sender == "Tester"), None)
            send(context, "Manager", "User", "escalation", f"The project's own tests failed: {str(tests.get('reason', ''))[:160]}",
                 payload={"test_status": "failed"}, status="open", parent=tested.id if tested else None)

    @staticmethod
    def _done_agents(context: ProjectContext) -> set[tuple[str, str]]:
        return {(e.agent, e.action) for e in context.events if e.status == DONE}

    @staticmethod
    def _skipped(context: ProjectContext, agent: Agent) -> bool:
        return any(e.agent == agent.name and e.action == agent.action and e.status == SKIPPED for e in context.events)

    @staticmethod
    def _approved(context: ProjectContext, checkpoint: str) -> bool:
        return any(a.checkpoint == checkpoint and a.decision == APPROVED for a in context.approvals)

    @staticmethod
    def _save(context: ProjectContext, store: RunStore | None) -> None:
        if store is not None:
            store.save(context)


class _PlanOnlyAgent(PlannerAgent):
    """The planner step used by ManagerAgent.run(): remembers an exception so run() can raise it unchanged."""

    def __init__(self, planner: Planner):
        super().__init__(planner)
        self.error: Exception | None = None

    def run(self, context: ProjectContext) -> AgentResult:
        try:
            return super().run(context)
        except Exception as exc:
            self.error = exc
            raise


def _elapsed(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
