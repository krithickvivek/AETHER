"""Building blocks that extend the Manager's pipeline without changing it.

The Manager already provides: a sequence of agents sharing one ProjectContext, an event for everything that happens,
failure isolation (a failed agent skips the rest), human approval checkpoints, cancellation on rejection, resume of a
paused run, and persistence after every step. What it did not provide, and this module adds:

  RetryingAgent         run an agent again when it fails or crashes, recording each failed attempt as an event.
  build_project_agents  the agent list for a run, chosen by configuration. Default (AETHER_GENERATION unset or "off")
                        is exactly today's list, Planner then Developer, so nothing changes unless it is switched on.
  verification          AETHER_VERIFICATION = off (default) | review | review+test appends the Reviewer (read-only static
                        review) and then the Tester (runs the project's tests, only inside the sandbox of aether/sandbox.py)
                        after the Developer. With it off the list is exactly what it was before.
  AGENT_CATALOG         every agent AETHER has, its role, where it sits and whether it exists, so the agents can be listed.

Not provided yet (designed in docs/AETHER_2_AGENT_CONTRACTS.md): agents that declare dependencies and run in parallel.
"""

import os
import time

from aether.agents import Agent, AgentResult, Attempt, PlannerAgent
from aether.architect import ArchitectAgent, DataModelDesigner, FallbackArchitect, LLMArchitect, RuleBasedArchitect, architecture_from_context
from aether.context import FAILED, ProjectContext, RunStore
from aether.documentation import DocumentationAgent
from aether.developer import AdaptiveDeveloperAgent, DeveloperAgent
from aether.llm import LLMProvider, OllamaProvider
from aether.planner import Planner, RuleBasedPlanner
from aether.context_agent import ContextAgent
from aether.demonstration import CORRECTION_LOOP, DEMO_KEY, DemonstrationAgent
from aether.memory import MEMORY_FILE, MemoryAgent, MemoryStore
from aether.reviewer import ReviewerAgent
from aether.safety import SafetyAgent
from aether.sandbox import SandboxRunner
from aether.tester import TesterAgent

GENERATION_CHOICES = ("off", "ollama")
VERIFICATION_CHOICES = ("off", "review", "review+test")

# What AETHER's agents are. "implemented" means it exists and runs in the pipeline when enabled; the planned ones are
# listed so the roadmap is visible in one place, and nothing pretends they exist.
AGENT_CATALOG = (
    {"name": "Manager", "domain": "software", "state": "implemented", "role": "Coordinates the other agents and keeps one shared picture of the project.",
     "responsibilities": ["Understand the request and detect its features", "Delegate each task to the right agent, in order", "Pause at human approval checkpoints",
                          "Read the Reviewer's findings and start one bounded revision with the Developer", "Record every delegation, response and decision"],
     "inputs": ["The user's request", "Every agent's result"], "outputs": ["Delegations", "The run record (events, messages, approvals)"], "depends_on": [], "enabled_by": "always on"},
    {"name": "Planner", "domain": "software", "state": "implemented", "role": "Turns the requirement into a development plan.",
     "responsibilities": ["Decompose the requirement into phases and steps", "Tie steps to the detected features"],
     "inputs": ["Requirement", "Detected features"], "outputs": ["Development plan (phases, steps)"], "depends_on": ["Manager"], "enabled_by": "always on"},
    {"name": "Architect", "domain": "software", "state": "implemented", "role": "Designs the project's structure before any code is written.",
     "responsibilities": ["Choose the application type, stack and modules", "Define the data model, interfaces and file layout", "Record design decisions and the packages needed"],
     "inputs": ["Requirement", "Plan"], "outputs": ["Architecture specification"], "depends_on": ["Planner"], "enabled_by": "AETHER_GENERATION=ollama"},
    {"name": "Developer", "domain": "software", "state": "implemented", "role": "Writes the project files from the approved plan (and architecture).",
     "responsibilities": ["Generate the project files only after the plan is approved", "Stay inside the run's workspace", "Correct reviewed files it can restore without guessing"],
     "inputs": ["Approved plan", "Architecture", "Review findings (as revision tasks)"], "outputs": ["Project files"], "depends_on": ["Planner", "Architect"], "enabled_by": "always on"},
    {"name": "Reviewer", "domain": "software", "state": "implemented", "role": "Static, read-only review of the generated files.",
     "responsibilities": ["Check syntax, unsafe calls, imports and cross-file consistency", "Check files against the plan and architecture",
                          "Database specialist: check SQL schemas, migrations and models for keys, foreign keys, indexes, duplicate or conflicting definitions "
                          "and migration order, marking each finding confirmed, warning or suggestion (SQL is read, never run; no database is opened)",
                          "Report findings with severity, location and a recommendation", "Never modify a file"],
     "inputs": ["Generated files", "Plan", "Architecture", "SQL schema files, migrations and database models, when the project has them"],
     "outputs": ["Review report (verdict and findings)", "Database summary (tables, columns, keys, indexes, migration order) or 'no database files'"], "depends_on": ["Developer"], "enabled_by": "AETHER_VERIFICATION=review or review+test"},
    {"name": "Tester", "domain": "software", "state": "implemented", "role": "Runs the project's own tests, only inside an isolated sandbox.",
     "responsibilities": ["Discover tests and build a test plan", "Run them only in a Docker or Podman sandbox with no network", "Report passed, failed, skipped and not-run honestly", "Fail closed when no sandbox is usable"],
     "inputs": ["Generated files", "Review report"], "outputs": ["Test report"], "depends_on": ["Developer", "Reviewer"], "enabled_by": "AETHER_VERIFICATION=review+test and AETHER_SANDBOX"},
    {"name": "Documentation", "domain": "software", "state": "implemented", "role": "Writes the engineering report from what was actually built and verified.",
     "responsibilities": ["Describe the plan, architecture and files", "Include the review findings and test status", "State what was not verified"],
     "inputs": ["Plan", "Architecture", "Files", "Review report", "Test report"], "outputs": ["Engineering report"], "depends_on": ["Developer", "Reviewer", "Tester"], "enabled_by": "AETHER_VERIFICATION=review or review+test"},
    {"name": "Context", "domain": "software", "state": "implemented", "role": "Prepares the task-specific context other agents ask for.",
     "responsibilities": ["Answer direct context requests from agents", "Select the files and plan steps that matter for the task", "Ask the Memory agent for relevant stored knowledge", "Say what is missing instead of guessing"],
     "inputs": ["A direct info_request", "The shared project context"], "outputs": ["A context package with references"], "depends_on": [], "enabled_by": "AETHER_VERIFICATION=review or review+test (answers only when asked)"},
    {"name": "Memory", "domain": "software", "state": "implemented", "role": "Keeps approved, referenced project knowledge across runs, apart from execution history.",
     "responsibilities": ["Store only outcomes that completed, were reviewed without blocking findings and did not fail tests", "Keep provenance (run, approval basis) with every entry", "Retrieve relevant knowledge for authorised agents", "Never store unverified or failed outcomes"],
     "inputs": ["A direct retrieve request", "A finished, approved run (from the Manager)"], "outputs": ["Referenced memories", "memory.json"], "depends_on": [], "enabled_by": "AETHER_VERIFICATION=review or review+test (answers only when asked)"},
    {"name": "Safety", "domain": "software", "state": "implemented", "role": "Evaluates proposed actions before they happen: allow, block or escalate.",
     "responsibilities": ["Check paths, commands and file content with the existing workspace, review and sandbox rules", "Hold each role to its permissions", "Raise structured findings to the requester", "Escalate blocks to a person; never execute anything"],
     "inputs": ["A direct safety_check", "The files and command involved"], "outputs": ["A decision with findings", "Escalations"], "depends_on": [], "enabled_by": "AETHER_VERIFICATION=review or review+test (answers only when asked)"},
    {"name": "Debugger", "domain": "software", "state": "implemented", "role": "Finds where and why a test failed, before anyone corrects it.",
     "responsibilities": ["Read each failing test's recorded traceback and map it to the project's files", "Locate the fault: the exception, the deepest project frame, the compared values",
                          "Follow the calls on a failed assertion's line to the project functions behind the value", "Say whether each location is code the change edited",
                          "Hand the diagnosis to the Developer's correction; never run, change or fix anything"],
     "inputs": ["The failing tests (from the Tester, via the Manager)", "The recorded test report", "The run's working copy and its snapshot"],
     "outputs": ["A diagnosis per failing test (location, suspects, relation to the change)"], "depends_on": ["Tester"],
     "enabled_by": "engineering runs with AI generation and an engineering test runner (called only when the tests of a change the code model wrote fail)"},
    {"name": "Dataset Intelligence", "domain": "machine learning", "state": "planned", "role": "Understand the data.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
    {"name": "ML Planning", "domain": "machine learning", "state": "planned", "role": "Plan the modelling approach.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
    {"name": "Experimentation", "domain": "machine learning", "state": "planned", "role": "Run experiments.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
    {"name": "Model Evaluation", "domain": "machine learning", "state": "planned", "role": "Evaluate models.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
    {"name": "Verification", "domain": "machine learning", "state": "planned", "role": "Verify results.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
    {"name": "Engineering Report", "domain": "machine learning", "state": "planned", "role": "Report the work.", "responsibilities": [], "inputs": [], "outputs": [], "depends_on": [], "enabled_by": "not built"},
)


class RetryingAgent(Agent):
    """Wraps an agent and re-runs it up to `attempts` times in total. It looks like the inner agent to the Manager
    (same name, action, checkpoint and preview), so approvals and the activity log are unchanged."""

    def __init__(self, inner: Agent, attempts: int = 2, delay: float = 0.0):
        if attempts < 1:
            raise ValueError("attempts must be at least 1.")
        self.inner, self.attempts, self.delay = inner, attempts, delay
        self.name, self.action = inner.name, inner.action
        self.checkpoint = getattr(inner, "checkpoint", None)
        self.checkpoint_title = getattr(inner, "checkpoint_title", "")
        self.depends_on = getattr(inner, "depends_on", None)

    @property
    def handoff_label(self) -> str:
        return self.inner.handoff_label

    def preview(self, context: ProjectContext) -> str:
        return self.inner.preview(context)

    def run(self, context: ProjectContext) -> AgentResult:
        failed: list[Attempt] = []
        result = AgentResult(FAILED, "The agent did not run.")
        for number in range(1, self.attempts + 1):
            try:
                result = self.inner.run(context)
            except Exception as error:   # a crash is a failed attempt, not the end of the run
                result = AgentResult(FAILED, f"{type(error).__name__}: {error}")
            if result.status != FAILED:
                break
            if number < self.attempts:
                failed.append(Attempt(f"{self.action} (attempt {number} of {self.attempts})", FAILED, result.detail))
                if self.delay:
                    time.sleep(self.delay)
        result.attempts = failed + result.attempts
        return result


def generation_setting() -> str:
    value = os.environ.get("AETHER_GENERATION", "off").strip().lower()
    if value not in GENERATION_CHOICES:
        raise ValueError(f"AETHER_GENERATION must be one of {', '.join(GENERATION_CHOICES)}, not {value!r}.")
    return value


def verification_setting() -> str:
    """The effective verification mode: AETHER_VERIFICATION if set, else the saved setting, else off (aether.runtime_settings)."""
    from aether.runtime_settings import effective_verification
    return effective_verification()[0]


def verification_agents(store: RunStore, mode: str | None = None, runner: SandboxRunner | None = None) -> list[Agent]:
    """The agents that come after the Developer: none, or the Reviewer, the Tester (review+test) and the Documentation agent."""
    mode = mode or verification_setting()
    if mode == "off":
        return []
    agents: list[Agent] = [ReviewerAgent(store)]
    if mode == "review+test":
        agents.append(TesterAgent(store, runner=runner))
    agents.append(DocumentationAgent())   # last: it documents what the others established
    # Service agents answer other agents' direct requests; the Manager does not schedule them (they are not in the plan).
    agents += [ContextAgent(), MemoryAgent(MemoryStore(store.root / MEMORY_FILE)), SafetyAgent(store)]
    return agents


def architect_agent(provider: LLMProvider, store: RunStore | None = None) -> ArchitectAgent:
    """The Architect that asks the model and falls back to the rule-based skeleton (the reason is recorded)."""
    return ArchitectAgent(FallbackArchitect(LLMArchitect(provider), RuleBasedArchitect()), data_modeler=DataModelDesigner(provider),
                         evidence_store=store)   # the model's raw answers are kept in the run's folder (aether/model_evidence.py)


def build_project_agents(store: RunStore, planner: Planner | None = None, mode: str | None = None,
                         provider: LLMProvider | None = None, progress=None, verification: str | None = None,
                         runner: SandboxRunner | None = None) -> list[Agent]:
    """Planner -> [Architect] -> Developer -> [Reviewer -> [Tester] -> Documentation]. With generation and verification off this is
    today's pipeline, unchanged."""
    mode = mode or generation_setting()
    planner_agent = PlannerAgent(planner or RuleBasedPlanner())
    after = verification_agents(store, verification, runner)
    if mode == "off" and provider is None:
        return [planner_agent, DeveloperAgent(store), *after]
    provider = provider or OllamaProvider()
    return [planner_agent, architect_agent(provider, store), AdaptiveDeveloperAgent(store, provider=provider, progress=progress), *after]


def agents_for_run(store: RunStore, context: ProjectContext, provider: LLMProvider | None = None, progress=None,
                   verification: str | None = None, runner: SandboxRunner | None = None) -> list[Agent]:
    """The agents to RESUME a run with. A run that has a validated architecture was created with generation on, so its
    Developer can generate; every other run resumes with exactly today's list. Agents that already finished are skipped
    by the Manager, so the Planner and Architect are listed only to keep the pipeline's order."""
    from aether.engineering import engineering_agents, is_engineering_run   # local: engineering imports the Reviewer and Tester modules
    if is_engineering_run(context):   # a change to an imported project's snapshot: its own Developer, Reviewer and Tester, never the template pipeline
        return engineering_agents(store, runner, provider=provider)
    after = verification_agents(store, verification, runner)
    if architecture_from_context(context) is None:
        # A labelled demonstration (aether/demonstration.py) puts one visible, purposeful fault between Developer and Reviewer.
        demo = [DemonstrationAgent(store)] if after and context.notes.get(DEMO_KEY) == CORRECTION_LOOP else []
        return [PlannerAgent(RuleBasedPlanner()), DeveloperAgent(store), *demo, *after]
    try:
        provider = provider or OllamaProvider()
    except ValueError:   # a bad AETHER_CODE_* setting: templates still work, generation is simply not offered
        return [PlannerAgent(RuleBasedPlanner()), ArchitectAgent(RuleBasedArchitect()),
                AdaptiveDeveloperAgent(store, progress=progress), *after]
    return [PlannerAgent(RuleBasedPlanner()), architect_agent(provider, store),
            AdaptiveDeveloperAgent(store, provider=provider, progress=progress), *after]
