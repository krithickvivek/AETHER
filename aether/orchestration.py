"""Building blocks that extend the Manager's pipeline without changing it.

The Manager already provides: a sequence of agents sharing one ProjectContext, an event for everything that happens,
failure isolation (a failed agent skips the rest), human approval checkpoints, cancellation on rejection, resume of a
paused run, and persistence after every step. What it did not provide, and this module adds:

  RetryingAgent         run an agent again when it fails or crashes, recording each failed attempt as an event.
  build_project_agents  the agent list for a run, chosen by configuration. Default (AETHER_GENERATION unset or "off")
                        is exactly today's list, Planner then Developer, so nothing changes unless it is switched on.

Not provided yet (designed in docs/AETHER_2_AGENT_CONTRACTS.md): agents that declare dependencies and run in parallel.
"""

import os
import time

from aether.agents import Agent, AgentResult, Attempt, PlannerAgent
from aether.architect import ArchitectAgent, FallbackArchitect, LLMArchitect, RuleBasedArchitect
from aether.context import FAILED, ProjectContext, RunStore
from aether.developer import AdaptiveDeveloperAgent, DeveloperAgent
from aether.llm import LLMProvider, OllamaProvider
from aether.planner import Planner, RuleBasedPlanner

GENERATION_CHOICES = ("off", "ollama")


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


def build_project_agents(store: RunStore, planner: Planner | None = None, mode: str | None = None,
                         provider: LLMProvider | None = None) -> list[Agent]:
    """Planner -> [Architect] -> Developer. With generation off this is today's pipeline, unchanged."""
    mode = mode or generation_setting()
    planner_agent = PlannerAgent(planner or RuleBasedPlanner())
    if mode == "off" and provider is None:
        return [planner_agent, DeveloperAgent(store)]
    provider = provider or OllamaProvider()
    architect = ArchitectAgent(FallbackArchitect(LLMArchitect(provider), RuleBasedArchitect()))
    return [planner_agent, architect, AdaptiveDeveloperAgent(store, provider=provider)]
