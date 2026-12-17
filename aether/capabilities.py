"""Capability check: can AETHER actually do what the request asks, here and now?

`understanding.analyse` says *what* is being asked. This module says whether any real route exists to do it, before the user is
promised anything. A route is a way AETHER can produce the result; it is listed with whether it is available and why, so a
refusal is never a bare "no". Nothing here executes anything, and nothing is invented: a route is available only when the code
behind it exists in this installation and its precondition holds.

Routes today:
  template   one of the tested templates (calculator, to-do web app, library API) clearly fits the request.
  generate   the local code model writes the project (needs AETHER_GENERATION=ollama, and the model must be reachable at
             approval; the repository's own evaluation of the default 1B model is that it completes none of the tested tasks,
             which is stated rather than hidden).
  inspect    work on code that already exists (review, debug, change). Needs an accepted project snapshot AND an agent that reads and edits
             it (not built: Mission 2.7). Until both exist the route is honestly unavailable, so a request to review, debug or change an
             imported project is explained, not started. The run is still pinned to the snapshot (run, project and snapshot ids stay together).
  snapshot_report  explain or review an imported project (or one of its components) from its accepted snapshot: a deterministic, read-only report assembled
             by static inspection of the snapshot's files. It is not an agent, uses no model, runs nothing and writes nothing. It answers requests that can be
             answered by reading alone (explain; review; a search for potential problems, whose findings are never called confirmed bugs), and only for a run pinned
             to a snapshot of its own project. Fixing, debugging by running code, extending or changing code is never offered from it.
  design     produce a design document (schema, architecture) rather than code. No such builder exists yet.

The result is recomputed whenever a run is read, from the stored analysis and the current environment, so it never goes stale
when configuration changes.
"""

import json
from dataclasses import asdict, dataclass, field

from aether import review_scope
from aether.changes import select_recipes
from aether.architect import architecture_from_context
from aether.context import ProjectContext
from aether.models import TaskBrief
from aether.templates import choose_template
from aether.understanding import (BUILD_NEW, DESIGN, EXISTING_CODE_INTENTS, EXPLAIN, EXTEND, FIX, OUT_OF_SCOPE, REVIEW, STATUS, UNCLEAR,
                                  TaskAnalysis, analysis_from_dict)

NOTE_ANALYSIS = "analysis"   # run notes key: the stored TaskAnalysis (JSON), written by the Manager for every new run

@dataclass
class Route:
    key: str
    label: str
    available: bool
    reason: str


@dataclass
class Capability:
    executable: bool
    route: str | None                      # the route that would be used, or None
    routes: list[Route]
    limitation: str = ""                   # one honest sentence when not executable (or partly)
    next_steps: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)
    answerable: bool = False               # True: AETHER can answer this from the run's snapshot now (a report, not a build); nothing to approve
    snapshot_id: str | None = None         # the snapshot the run is pinned to, when it is
    analysis_kind: str | None = None       # "explain" | "review": which read-only report answers it

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Environment:
    """What this installation can do, read from configuration (never from the request)."""

    generation_enabled: bool = False
    has_architecture: bool = False         # the run already has an architecture (the Architect ran)
    ingestion_available: bool = False      # existing-project ingestion exists (Checkpoint B)
    has_ingested_project: bool = False     # and this project has a snapshot
    agents_read_snapshots: bool = False    # an agent can read a snapshot to review/debug/change it (Mission 2.7; nothing sets this yet)
    snapshot_report_available: bool = True # the deterministic snapshot report exists (explain an imported project from its snapshot)
    snapshot_id: str | None = None         # the snapshot this run is pinned to (the project's own, taken from its record), if any


def environment_from_config(has_architecture: bool = False, has_ingested_project: bool = False, snapshot_id: str | None = None) -> Environment:
    import os
    generation = os.environ.get("AETHER_GENERATION", "off").strip().lower() not in ("", "off")
    return Environment(generation_enabled=generation, has_architecture=has_architecture, ingestion_available=True,
                       has_ingested_project=has_ingested_project, agents_read_snapshots=False, snapshot_report_available=True,
                       snapshot_id=snapshot_id if has_ingested_project else None)


def assess(analysis: TaskAnalysis, requirement: str, env: Environment) -> Capability:
    intent = analysis.intent
    brief = TaskBrief(requirement, list(analysis.features))
    choice = choose_template(brief)
    template_fits = choice.template is not None
    routes: list[Route] = []

    routes.append(Route("template", "A tested template", template_fits,
                        f"The {choice.template.title} template fits this request." if template_fits else
                        (choice.reason or "No tested template clearly fits.")))
    generation_ok = env.generation_enabled and env.has_architecture
    routes.append(Route("generate", "Generate with the local code model", generation_ok,
                        "AI generation is on and this run has an architecture." if generation_ok else
                        "AI generation is on, but this run has no architecture; create the run with the 'generated' build method." if env.generation_enabled else
                        "AI generation is off (AETHER_GENERATION)."))
    inspect_ok = env.ingestion_available and env.has_ingested_project and env.agents_read_snapshots
    routes.append(Route("inspect", "Work on existing code", inspect_ok,
                        "An accepted snapshot of the project's code is available and an agent can read it." if inspect_ok else
                        "AETHER cannot read existing code: folder ingestion is not available." if not env.ingestion_available else
                        "No code has been added to this project yet (Projects, Add an existing folder)." if not env.has_ingested_project else
                        "A snapshot exists, but no agent can read it to review, debug or change code yet (planned: Mission 2.7)."))
    report_ok = env.ingestion_available and env.has_ingested_project and env.snapshot_report_available
    engineer_ok = env.ingestion_available and env.has_ingested_project and intent in (EXTEND, FIX) and bool(select_recipes(requirement))
    routes.append(Route("engineer", "Fix reviewed issues on a copy of the project", engineer_ok,
                        "This request names a fix AETHER can make on an isolated copy of the project's snapshot (bare except, mutable default argument, yaml.load); "
                        "the copy is tested, reviewed and only promoted if you approve." if engineer_ok else
                        "Three fixes need no model (replace a bare except, a mutable default argument, or yaml.load without a Loader) and only on a project that was added "
                        "from a folder; this request names none of them."))
    modify_ok = (env.ingestion_available and env.has_ingested_project and intent in (EXTEND, FIX) and env.generation_enabled and not select_recipes(requirement))
    routes.append(Route("modify", "Change the project with the local code model, on a copy", modify_ok,
                        "A local code model will be asked to propose the edits to the files the plan names; the edits are checked, applied to an isolated copy of the snapshot, "
                        "reviewed independently and tested, and only promoted if you approve." if modify_ok else
                        "Needs a project added from a folder, a feature or fix request, and AI generation turned on (AETHER_GENERATION=ollama) with the code model installed: "
                        "a language model is the only thing here that can write new code, and it is off." if not env.generation_enabled else
                        "Needs a project added from a folder and a request to change or fix it."))
    routes.append(Route("snapshot_report", "Explain from the project's snapshot", report_ok,
                        "This run is tied to an accepted snapshot; AETHER can explain the project from it (static inspection, no model, nothing run)." if report_ok else
                        "No accepted snapshot is tied to this run, so there is nothing to explain from (Projects, Add an existing folder)."))
    routes.append(Route("design", "Write a design document", False, "AETHER has no design-document builder yet."))

    caveats: list[str] = []
    if analysis.languages:
        caveats.append("AETHER's builders write Python (standard library). " + ", ".join(analysis.languages) + " is not produced; the result would be Python.")
    by_key = {r.key: r for r in routes}

    if intent == OUT_OF_SCOPE:
        return Capability(False, None, routes, "This does not look like a software-engineering request, which is all AETHER does."
                          + (" (A local model made that call, so it can be wrong: if you did mean software, say what to build, change, fix or explain.)"
                             if analysis.source == "model" else ""),
                          ["Ask AETHER to build, change, fix, review or explain software.",
                           "For anything else, use a general-purpose assistant."], caveats)

    if analysis.source == "model":   # a model's reading is a suggestion: it can ask the user to confirm, but never lead to execution
        return Capability(False, None, routes, "AETHER's own rules could not read this request; a local model suggested a reading, "
                          "and a model's reading is never acted on without you confirming it.",
                          ["Restate the request so it says what to build, change, fix, review or explain."], caveats)

    if intent == UNCLEAR:
        return Capability(False, None, routes, "AETHER could not tell what you want done, so it will not guess.",
                          ["Say what you want AETHER to do: build something new, change or fix existing code, review it, or explain it.",
                           "Name the thing (for example “a to-do web app”) and what it should do."], caveats)

    if intent == BUILD_NEW:
        if template_fits:
            return Capability(True, "template", routes, caveats=caveats)
        if generation_ok:
            caveats.append("The default local model completed none of the repository's four tested tasks; expect to review the result.")
            return Capability(True, "generate", routes, caveats=caveats)
        why = "No tested template fits this request, and generation is not available for this run."
        steps = ["Describe a calculator, a to-do web app or a library API, or"]
        steps.append("turn on AI generation (AETHER_GENERATION=ollama) and create the run with the 'generated' build method.")
        return Capability(False, None, routes, why, steps, caveats)

    if intent in EXISTING_CODE_INTENTS:
        verb = {EXTEND: "change", FIX: "debug", REVIEW: "review", EXPLAIN: "explain"}[intent]
        if inspect_ok:
            return Capability(True, "inspect", routes, caveats=caveats, snapshot_id=env.snapshot_id)
        if engineer_ok:   # executable: the Developer edits a copy of the snapshot, never the imported folder
            return Capability(True, "engineer", routes, caveats=caveats, snapshot_id=env.snapshot_id)
        if modify_ok:     # executable: the code model PROPOSES edits; AETHER validates, applies them to a copy, reviews and tests them
            caveats.append("A language model writes the edits. AETHER's own evaluation of the default 1B model is that it completed none of its four tested tasks, so expect to read the "
                           "diff: the checks (syntax, imports, scope, independent review, the project's tests) are the evidence, not the model.")
            return Capability(True, "modify", routes, caveats=caveats, snapshot_id=env.snapshot_id)
        kind = review_scope.mode(intent, requirement)
        if kind and report_ok:   # answered, not executed: a read-only report from the snapshot the run is pinned to
            return Capability(False, None, routes, "", [], caveats, answerable=True, snapshot_id=env.snapshot_id, analysis_kind=kind)
        if env.has_ingested_project:
            wanted = " ".join(requirement.split())[:140]
            if intent == EXTEND:
                missing = ("an agent that can plan a change, edit a copy of the code and check the result. That agent does not exist (planned: Mission 2.7)")
                what = "a change to the existing project"
            else:
                missing = ("an agent that changes code, or runs it to reproduce a problem. That agent does not exist (planned: Mission 2.7)")
                what = {FIX: "a fix or a debugging session", REVIEW: "a review that also changes code", EXPLAIN: "a change"}.get(intent, "a change")
            why = (f"This was understood as {what} (“{wanted}”) on snapshot {env.snapshot_id} of your project. AETHER cannot carry it out: it needs {missing}. "
                   "Nothing was read from your original folder, nothing was changed, and no result is claimed.")
            why += (" To let a local code model propose the change on a copy of the snapshot (checked, reviewed, tested, and promoted only if you approve), turn on AI generation "
                    "(AETHER_GENERATION=ollama); without a language model nothing here can write new code.")
            steps = ["Ask AETHER to review the project, to find potential issues, or to explain a component: these are answered now, read-only, from the snapshot."]
            return Capability(False, None, routes, why, steps + ["Turn on AI generation (AETHER_GENERATION=ollama) to have a local code model propose changes on a copy."], caveats, snapshot_id=env.snapshot_id)
        why = (f"To {verb} existing code AETHER must read your project through an accepted snapshot and have an agent work on it. Folder ingestion exists "
               "(Projects, Add an existing folder: a read-only snapshot and a summary), but no agent can yet review, debug or change a snapshot; that is planned for Mission 2.7.")
        if intent == EXTEND and template_fits and analysis.follow_up.decision == "continue":
            caveats.append("This project was built from a template; the template route could rebuild it, but cannot apply an incremental change.")
        return Capability(False, None, routes, why, [
            "Add your folder under Projects to get a read-only snapshot and a summary of what is in it (this works today), or",
            "describe a self-contained program to build, or wait for agents that can work on a snapshot (Mission 2.7)."], caveats)

    if intent == DESIGN:
        return Capability(False, None, routes, "AETHER cannot produce design documents yet; it can only build code.",
                          ["Ask for the project itself to be built (for example “build a …”) and the Architect's design is part of it when generation is on."], caveats)

    if intent == STATUS:
        return Capability(False, None, routes, "A question about progress is answered from the run's own events, not by a new task.",
                          ["Open the run's Agents and Events views for what each agent did."], caveats)
    return Capability(False, None, routes, "This request does not map to anything AETHER can do.", [], caveats)


CLARIFICATION, UNSUPPORTED, OUT_OF_SCOPE_KIND, ANSWERED = "clarification", "unsupported", "out_of_scope", "answered"


@dataclass
class Block:
    """Why a run must not be approved as a task. `kind` clarification: AETHER could not tell what to do, so the user is asked.
    `kind` unsupported: it is clear what is asked, but AETHER has no route to do it, so the limitation is explained.
    `kind` answered: the request is an explanation of an imported project, which is answered from its snapshot: there is nothing to build, so nothing to approve."""

    kind: str
    message: str
    next_steps: list[str] = field(default_factory=list)


class ApprovalBlocked(ValueError):
    """Raised when approving a run that AETHER cannot (or does not know how to) carry out. Nothing is recorded or built."""

    def __init__(self, block: Block):
        super().__init__(block.message)
        self.block = block


def stored_analysis(context: ProjectContext | None) -> TaskAnalysis | None:
    """The analysis the Manager stored with the run, or None for a run made before Mission 2.6 (or a damaged note)."""
    raw = None if context is None else context.notes.get(NOTE_ANALYSIS)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return analysis_from_dict(data) if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return None


def capability_of(context: ProjectContext, analysis: TaskAnalysis) -> Capability:
    """The assessment for a stored run, against the current configuration and whether the run has an architecture yet."""
    from aether.snapshot_context import stored_pin   # local: keeps the import graph of this module unchanged
    pin = stored_pin(context)   # the snapshot the Manager pinned to this run (the project's own), never one named by a request
    return assess(analysis, context.requirement, environment_from_config(has_architecture=architecture_from_context(context) is not None,
                                                                          has_ingested_project=pin is not None, snapshot_id=None if pin is None else pin.snapshot_id))


def block_for(context: ProjectContext) -> Block | None:
    """The approval guard. Every run the Manager creates carries an analysis, so every new request is assessed before execution:
      * a build request is left to the template/generation guard (which also offers the explicit override);
      * anything else needs an executable route; an unclear request is a question to the user, an unsupported one an explanation;
      * a run with no stored analysis is a historical run (made before Mission 2.6) and keeps its old behaviour.
    Nothing here executes anything."""
    analysis = stored_analysis(context)
    if analysis is None or (analysis.intent == BUILD_NEW and analysis.source == "rules"):
        return None
    capability = capability_of(context, analysis)
    if capability.executable:
        return None
    if capability.answerable:
        return Block(ANSWERED, "This request is answered from the project's snapshot (see the run's snapshot context). There is nothing to build, so there is nothing to approve.",
                     ["Read the answer on the run's page.", "Ask about another component, or a follow-up question."])
    kind = (OUT_OF_SCOPE_KIND if analysis.intent == OUT_OF_SCOPE
            else CLARIFICATION if analysis.intent == UNCLEAR or analysis.source == "model" else UNSUPPORTED)
    return Block(kind, capability.limitation, capability.next_steps)
