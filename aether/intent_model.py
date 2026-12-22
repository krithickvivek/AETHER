"""A local model's SECOND OPINION on what a request asks for. Advisory only.

The deterministic analyser (aether/understanding.py) reads a request first. This module asks a local language model (through the same
`LLMProvider` interface the Architect uses, so it is the registered local model, never a remote service) to classify the request when
the rules are unsure. Its answer is parsed strictly and treated as UNTRUSTED input:

  * the model may only choose from a fixed list of intents; anything else is discarded;
  * a model's reading is never what authorises execution: `combine` marks any reading it supplies as `source="model"`, and
    aether.capabilities.block_for never lets a model-sourced reading through to execution (it asks the user to confirm instead);
  * the capability check is a separate, deterministic step that does not look at model confidence at all;
  * every failure (not running, not downloaded, timeout, invalid JSON, wrong values) returns None, and the rules' reading stands.

Nothing is downloaded or installed here, and no model is chosen here: the provider is the one the caller passes in.
"""

import json
import threading
import time
from dataclasses import dataclass, field

from aether.llm import LLMProvider, ProviderError
from aether.understanding import (BUILD_NEW, DESIGN, EXPLAIN, EXTEND, FIX, INTENTS, OUT_OF_SCOPE, REVIEW, STATUS, UNCLEAR, OpenQuestion,
                                  TaskAnalysis)

MODEL_INTENTS = (BUILD_NEW, EXTEND, FIX, REVIEW, EXPLAIN, DESIGN, STATUS, UNCLEAR)   # not out_of_scope: see ask_software
MAX_REQUEST_CHARS = 1200      # the model sees at most this much of the request (the rest would not fit its small window)
MAX_REQUIREMENTS = 6

SYSTEM = (
    "You classify what a user is asking an AI software-engineering assistant to do. "
    "Reply with ONE JSON object only, no other text, with exactly these keys: "
    '"intent" (one of the labels below) and "requirements" (a list of at most 4 short strings: the things the user wants; empty if none).\n\n'
    "Labels:\n"
    "build_new: make a new program, app, service, script or library that does not exist yet.\n"
    "extend_existing: change, add to, speed up, restructure or remove something in a project that already exists.\n"
    "fix_defect: something that already exists is wrong, failing, crashing, slow, or behaving badly, and the user wants it fixed or diagnosed.\n"
    "review: inspect existing code, a design or tests and give an assessment, audit or opinion.\n"
    "explain: explain how code, a tool or a programming concept works.\n"
    "design_only: produce a design (data model, architecture, API contract, layout) with no implementation.\n"
    "status_question: ask about the progress, result or state of the work AETHER is doing right now (a run, a task, an agent).\n"
    "unclear: the action is missing or the request is too vague to act on."
)

SOFTWARE_SYSTEM = (
    "Decide whether a request is about software engineering: building, changing, fixing, reviewing, explaining or designing computer "
    "programs, websites, apps, scripts, databases, APIs or code, or asking about the state of such work. General knowledge, writing, "
    "advice, maths, translation, travel, cooking, shopping or chat are NOT software. "
    'Reply with JSON only: {"software": true} or {"software": false}.')

PROMPT = "Request:\n\"\"\"\n{request}\n\"\"\"\nProject already open: {context}\nJSON:"
DEADLINE_SECONDS = 45.0   # hard wall-clock limit for one opinion, whatever the provider does (a stalled stream is abandoned)


@dataclass
class ModelOpinion:
    intent: str
    requirements: list[str] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def software(self) -> bool:
        return self.intent != OUT_OF_SCOPE

    def to_dict(self) -> dict:
        return {"intent": self.intent, "requirements": self.requirements, "seconds": round(self.seconds, 2)}


def parse_opinion(text: str) -> ModelOpinion | None:
    """The opinion in the model's answer, or None if the answer is not exactly what was asked for. Never raises."""
    if not isinstance(text, str):
        return None
    try:
        start, end = text.index("{"), text.rindex("}") + 1
        data = json.loads(text[start:end])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    intent = data.get("intent")
    if not isinstance(intent, str) or intent.strip() not in MODEL_INTENTS:
        return None
    raw = data.get("requirements")
    requirements = [str(item).strip()[:160] for item in raw if isinstance(item, (str, int, float)) and str(item).strip()][:MAX_REQUIREMENTS] \
        if isinstance(raw, list) else []
    return ModelOpinion(intent.strip(), requirements)


def make_provider() -> LLMProvider:
    """The local model for this component: the registered planner model, as configured (AETHER_PLANNER_*). Only the keep-alive differs
    (5 minutes instead of unloading after every call, which would add a 10 to 30 second reload to every opinion). Raises ValueError if
    the planner model setting is invalid; nothing is contacted until the first call."""
    import dataclasses
    from aether.llm import OllamaProvider
    from aether.model_registry import PLANNER, configured_profile
    return OllamaProvider(role=PLANNER, profile=dataclasses.replace(configured_profile(PLANNER), keep_alive="5m"))


def ask_model(provider: LLMProvider, requirement: str, *, in_project: bool = False, timeout: float = DEADLINE_SECONDS) -> ModelOpinion | None:
    """One classification call. None on any failure, including a stalled model (the caller keeps the rules' reading)."""
    prompt = PROMPT.format(request=requirement.strip()[:MAX_REQUEST_CHARS],
                           context="yes (the user is working inside an existing project)" if in_project else "no")
    started = time.monotonic()
    opinion = parse_opinion(_run_with_deadline(provider, SYSTEM, prompt, 160, timeout))
    if opinion is not None:
        opinion.seconds = time.monotonic() - started
    return opinion


def _run_with_deadline(provider: LLMProvider, system: str, prompt: str, max_tokens: int, timeout: float) -> str | None:
    box: dict = {}

    def call() -> None:
        try:
            box["answer"] = provider.complete(system, prompt, max_tokens=max_tokens, json_mode=True, timeout=timeout)
        except (ProviderError, OSError, ValueError):
            box["answer"] = None

    worker = threading.Thread(target=call, daemon=True, name="intent-opinion")
    worker.start()
    worker.join(timeout)
    return None if worker.is_alive() else box.get("answer")   # a stalled model is abandoned; its thread ends at the provider's own timeout


def ask_software(provider: LLMProvider, requirement: str, *, timeout: float = DEADLINE_SECONDS) -> bool | None:
    """Is the request about software at all? The one question the installed 1B model answers reliably when it says no (it never called
    a non-software request software in the development probe), but it wrongly says no for about a quarter of software requests. So a
    'no' is only ever used where the rules also found no software evidence (see `combine`). None on any failure."""
    answer = _run_with_deadline(provider, SOFTWARE_SYSTEM, f'Request: """{requirement.strip()[:MAX_REQUEST_CHARS]}"""\nJSON:', 20, timeout)
    try:
        value = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])["software"] if isinstance(answer, str) else None
    except (ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, bool) else None


def get_opinion(provider: LLMProvider, requirement: str, *, in_project: bool = False) -> ModelOpinion | None:
    """The model's second opinion in two small questions: is it software at all (cheap, about 1 s) and, if so, which intent."""
    started = time.monotonic()
    software = ask_software(provider, requirement)
    if software is None:
        return None
    if not software:
        return ModelOpinion(OUT_OF_SCOPE, [], time.monotonic() - started)
    opinion = ask_model(provider, requirement, in_project=in_project)
    if opinion is not None:
        opinion.seconds = time.monotonic() - started
    return opinion


# --------------------------------------------------------------------------- combining (policy, deterministic)

RULES_SURE = 0.75   # at or above this the rules' reading stands without asking the model


def needs_opinion(analysis: TaskAnalysis) -> bool:
    """Ask the model only when the rules are unsure: no clear intent, or a weak reading. A sure rules reading is never second-guessed
    (so a sure reading costs nothing and cannot be overturned), and explicit rule evidence (a code trace, a path) is part of 'sure'."""
    return analysis.intent in (UNCLEAR, OUT_OF_SCOPE) or analysis.confidence < RULES_SURE


def combine(analysis: TaskAnalysis, opinion: ModelOpinion | None, *, has_project_context: bool = False) -> TaskAnalysis:
    """Merge a model opinion into the rules' analysis, by fixed policy. The result records where its intent came from.

    * No opinion, or rules already sure: unchanged (source "rules").
    * The model says the request is not about software: the request is out of scope, unless the rules found software evidence
      (a code path, a trace, pasted code, a project reference), which wins.
    * Rules unclear, model names an intent: that intent is adopted with confidence capped at 0.7 and `source="model"`.
      A model-sourced reading can ask for confirmation but can never be executed (see capabilities.block_for).
    * Rules weak but not unclear, model agrees: keep the rules' intent and add the agreement as evidence.
    * Rules weak, model disagrees: keep the rules' intent (they have named evidence) and record the disagreement; if the rules'
      reading is under 0.5 the intent becomes unclear so the user is asked, rather than guessing between two readings.
    """
    if opinion is None or not needs_opinion(analysis):
        return analysis
    note = f"second opinion (local model): {opinion.intent}"
    analysis.model_opinion = opinion.to_dict()
    software_evidence = analysis.has_code_context or has_project_context or analysis.software_signal
    if not opinion.software or opinion.intent == OUT_OF_SCOPE:
        if software_evidence:
            analysis.evidence.append(note + " (ignored: the request has code or a project in context)")
            return analysis
        analysis.intent, analysis.confidence, analysis.source = OUT_OF_SCOPE, 0.7, "model"
        analysis.evidence = [note]
        analysis.target = "unspecified"
        analysis.open_questions = []
        return analysis
    if analysis.intent == UNCLEAR:
        if opinion.intent == UNCLEAR:
            analysis.evidence.append(note)
            return analysis
        analysis.intent, analysis.confidence, analysis.source = opinion.intent, 0.7, "model"
        analysis.evidence = [note] + analysis.evidence[:2]
        analysis.requirements = analysis.requirements or [f"• {r}" for r in opinion.requirements]
        analysis.open_questions = [OpenQuestion(f"Is this what you want: {opinion.intent.replace('_', ' ')}"
                                                + (f" ({opinion.requirements[0]})" if opinion.requirements else "") + "?",
                                                "A local model suggested this reading; AETHER needs you to confirm it before acting.", "")]
        return analysis
    if opinion.intent == analysis.intent:
        analysis.evidence.append(note + " (agrees)")
        analysis.confidence = round(min(0.9, analysis.confidence + 0.1), 2)
        return analysis
    analysis.evidence.append(note + " (disagrees with the rules)")
    if analysis.confidence < 0.5:
        analysis.intent, analysis.confidence = UNCLEAR, 0.4
        analysis.open_questions = [OpenQuestion("Which do you mean: " + analysis.evidence[0].split(" (")[0] + ", or " +
                                                opinion.intent.replace("_", " ") + "?", "The rules and the model read this differently.", "")]
    return analysis


# --------------------------------------------------------------------------- the whole hybrid read

def configured_provider() -> LLMProvider | None:
    """The second-opinion model, only if the user turned it on: AETHER_UNDERSTANDING_MODEL=ollama. Off by default (a model call adds
    seconds to a request and the model is small), so nothing changes unless it is enabled. Never raises."""
    import os
    if os.environ.get("AETHER_UNDERSTANDING_MODEL", "off").strip().lower() != "ollama":
        return None
    try:
        return make_provider()
    except ValueError:
        return None


def understand_with_opinion(requirement: str, projects=None, *, context_project_id: str | None = None, force_new: bool = False,
                            provider: LLMProvider | None = None):
    """The rules' reading, then (only if the rules are unsure and a provider was given) the model's second opinion, combined by
    `combine`; the project match is recomputed if the intent changed. With provider None this is exactly `understand`."""
    from aether.understanding import ProjectDigest, Understanding, match_projects, understand   # noqa: F401
    result = understand(requirement, projects, context_project_id=context_project_id, force_new=force_new)
    if provider is None or not needs_opinion(result.analysis):
        return result
    in_project = bool(context_project_id) or result.match.decision == "continue"
    opinion = get_opinion(provider, requirement, in_project=in_project)
    before = result.analysis.intent
    analysis = combine(result.analysis, opinion, has_project_context=bool(context_project_id))
    if analysis.intent != before:
        match = match_projects(requirement, analysis, projects or [], context_project_id=context_project_id)
        analysis.follow_up = match
        result = Understanding(analysis, match)
    return result
