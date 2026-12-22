"""Data shared between agents.

Agents talk to each other only through these simple objects, so any agent
(rule-based today, AI-powered later) can be swapped without changing the others.
"""

from dataclasses import dataclass, field


@dataclass
class TaskBrief:
    """What the Manager hands to the Planner."""

    requirement: str
    features: list[str] = field(default_factory=list)
    # What the Manager understood (aether/understanding.py). Defaults describe a plain build request, which is what every brief
    # saved before Mission 2.6 was, so older runs load and behave exactly as before.
    # compare=False: two briefs are the same brief when requirement and features agree, as before; the understanding rides along.
    intent: str = field(default="build_new", compare=False)
    intent_confidence: float = field(default=1.0, compare=False)
    requirements: list[str] = field(default_factory=list, compare=False)   # the clauses and listed items, as extracted
    project_id: str | None = field(default=None, compare=False)            # the project this task belongs to, when known at planning time
    capability: dict = field(default_factory=dict, compare=False)          # the capability assessment made at planning time (a snapshot)


@dataclass
class PlanStep:
    """One step of a development plan."""

    phase: str
    description: str


@dataclass
class Plan:
    """What the Planner hands back to the Manager."""

    requirement: str
    planner_name: str
    steps: list[PlanStep] = field(default_factory=list)
