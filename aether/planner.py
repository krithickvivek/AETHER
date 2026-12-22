"""Planner agents: turn a TaskBrief into an ordered development Plan."""

from abc import ABC, abstractmethod

from aether.models import Plan, PlanStep, TaskBrief

# Every plan is ordered by these phases.
PHASES = ["Requirements", "Design", "Setup", "Implementation", "Testing", "Documentation"]

# Steps that appear in every plan, whatever the requirement.
BASE_STEPS = [
    ("Requirements", "Clarify the goal, target users, and scope of the requirement"),
    ("Requirements", "List the functional and non-functional requirements"),
    ("Design", "Choose the technology stack"),
    ("Design", "Design the overall architecture and main modules"),
    ("Setup", "Create the project structure and set up version control (git)"),
    ("Implementation", "Implement the core functionality described in the requirement"),
    ("Testing", "Write and run unit tests for the core functionality"),
    ("Documentation", "Write a README with setup and usage instructions"),
]

# Extra steps added when the Manager detects a feature (see feature_detection.FEATURE_KEYWORDS).
FEATURE_STEPS = {
    "authentication": [
        ("Design", "Design user accounts and roles"),
        ("Implementation", "Implement registration, login, and logout with hashed passwords"),
        ("Testing", "Test login with valid and invalid credentials"),
    ],
    "database": [
        ("Design", "Design the data model (entities, fields, relationships)"),
        ("Setup", "Set up the database and its connection settings"),
        ("Implementation", "Implement create, read, update, and delete (CRUD) operations"),
        ("Testing", "Test that data is saved and loaded correctly"),
    ],
    "web_ui": [
        ("Design", "Sketch the main pages and the user flow"),
        ("Implementation", "Build the web pages and connect them to the backend"),
        ("Testing", "Check the pages in a browser, including on a small screen"),
    ],
    "api": [
        ("Design", "Define the API endpoints and their request/response formats"),
        ("Implementation", "Implement the API endpoints with input validation"),
        ("Testing", "Test each API endpoint, including error responses"),
    ],
}


class Planner(ABC):
    """The interface every planner must follow.

    The Manager only depends on this class, so a future AI-powered planner
    can replace RuleBasedPlanner by implementing the same create_plan method.
    """

    name = "Planner"

    @abstractmethod
    def create_plan(self, brief: TaskBrief) -> Plan:
        """Return a development plan for the given brief."""


# What a request that is not "build something new" would involve, as a plan of the real workflow. These are honest descriptions of
# the work, not promises: whether AETHER can do them is the capability check's job (aether/capabilities.py), shown beside the plan.
INTENT_STEPS = {
    "extend_existing": [("Requirements", "Pin down exactly what should change, and what must keep working"),
                        ("Design", "Read the existing code and find where the change belongs"),
                        ("Implementation", "Make the change in the existing files, without rewriting unrelated code"),
                        ("Testing", "Run the existing tests and add tests for the change"),
                        ("Documentation", "Update the documentation for what changed")],
    "fix_defect": [("Requirements", "Reproduce the problem and write down what should happen instead"),
                   ("Design", "Read the code on the failing path and find the cause"),
                   ("Implementation", "Fix the cause, not the symptom"),
                   ("Testing", "Add a test that fails before the fix and passes after it, then run the suite")],
    "review": [("Requirements", "Agree what to look for (correctness, security, structure, tests)"),
               ("Design", "Read the code and map its parts"),
               ("Testing", "Run the existing tests and static checks"),
               ("Documentation", "Report the findings, ranked, with the file and line for each")],
    "explain": [("Requirements", "Identify which part of the code or concept is to be explained"),
                ("Design", "Read the relevant code"),
                ("Documentation", "Write the explanation, citing the files and functions it describes")],
    "design_only": [("Requirements", "List what the design has to support"),
                    ("Design", "Draft the design (entities, relationships, interfaces)"),
                    ("Documentation", "Write the design down with the decisions and alternatives considered")],
}


class IntentPlanner(Planner):
    """Wraps a planner so a request that is not 'build something new' gets a plan for what was asked, not an eight-step build plan.
    A build request, an unclear one or one the analysis is unsure about passes straight to the wrapped planner, unchanged."""

    def __init__(self, inner: Planner, threshold: float = 0.6):
        self.inner, self.threshold = inner, threshold
        self.name = inner.name

    def __getattr__(self, name):   # everything else (for example fallback_reason) is the wrapped planner's
        return getattr(self.inner, name)

    def create_plan(self, brief: TaskBrief) -> Plan:
        """The intent comes from the brief the Manager built, so the plan follows what the Manager understood."""
        steps = INTENT_STEPS.get(brief.intent)
        if not steps or brief.intent_confidence < self.threshold:
            return self.inner.create_plan(brief)
        return Plan(requirement=brief.requirement, planner_name=self.name, steps=[PlanStep(phase, text) for phase, text in steps])


class RuleBasedPlanner(Planner):
    """Builds a plan from fixed rules: base steps plus steps for each detected feature."""

    name = "RuleBasedPlanner"

    def create_plan(self, brief: TaskBrief) -> Plan:
        raw_steps = list(BASE_STEPS)
        for feature in brief.features:
            raw_steps.extend(FEATURE_STEPS.get(feature, []))

        # sorted() is stable, so steps keep their original order within a phase.
        raw_steps.sort(key=lambda step: PHASES.index(step[0]))

        steps = [PlanStep(phase=phase, description=text) for phase, text in raw_steps]
        return Plan(requirement=brief.requirement, planner_name=self.name, steps=steps)
