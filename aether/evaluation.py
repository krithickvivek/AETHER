"""A repeatable evaluation of a code model: the same requirements every time, measured results, explicit pass criteria.

For each fixed requirement it runs the real pipeline pieces (rule-based plan -> LLMArchitect -> GenerativeDeveloper) against
the given provider, and records what was measured: did the model produce an acceptable architecture, how many files were
accepted on the first attempt, rejected attempts, model calls, tokens per second, and wall-clock time. It never fabricates
a number: a value that was not measured is None.

What it proves and what it does not: a "complete" project here means every file passed AETHER's static checks (syntax,
forbidden calls, imports that resolve across files). Generated code is NOT executed (there is no sandbox), so this says the
model can produce a coherent, parseable project, not that the project works.

A model may become an approved default only if `judge()` passes AND the owner records the decision in the registry.
"""

import json
import statistics
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from aether import sysmem
from aether.architect import ArchitectureError, LLMArchitect, RuleBasedArchitect
from aether.codegen import GenerationError, GenerativeDeveloper
from aether.feature_detection import detect_features
from aether.llm import LLMProvider
from aether.models import TaskBrief
from aether.planner import RuleBasedPlanner

# The fixed evaluation set. Changing a text changes what is being measured: add a new id instead, never edit in place.
REQUIREMENTS: tuple[tuple[str, str], ...] = (
    ("expense_tracker", "Build an expense tracker to record my daily spending and show the total for each category."),
    ("student_attendance", "Build a student attendance system that records who was present each day and reports attendance percentages."),
    ("inventory_cli", "Build a command-line inventory manager that adds items, removes items and lists stock levels, saved to a file."),
    ("notes_api", "Build a small REST API to create, list, update and delete notes, stored in a SQLite database."),
)

# Approval criteria. All must hold. They are deliberately modest: they ask whether the model is useful at all for this job.
CRITERIA = {
    "min_complete_rate": 0.75,           # at least 3 of 4 requirements give a complete, validated project
    "min_model_architect_rate": 0.75,    # the model itself (not the rule-based fallback) produced the architecture
    "min_first_attempt_accept": 0.70,    # median share of files accepted without a retry, over the requirements
    "max_median_seconds": 1200.0,        # median wall-clock time per requirement (20 minutes)
}


@dataclass
class RunMetrics:
    requirement_id: str
    complete: bool = False
    failure: str | None = None
    architect_by_model: bool = False
    architect_failure: str | None = None
    files_planned: int = 0
    files_generated: int = 0
    first_attempt_accept: float = 0.0     # share of planned files accepted without any rejected attempt
    rejected_attempts: int = 0
    model_calls: int = 0
    seconds: float = 0.0
    blocked: str | None = None            # set when the machine, not the model, stopped the run (memory, Ollama stopped)
    output_tokens: int | None = None
    tokens_per_second: float | None = None


@dataclass
class Evaluation:
    model: str
    status: str                            # "completed", "inconclusive" (the machine blocked a run) or "not_run"
    reason: str | None = None              # why it was not run
    started: str = ""
    profile: dict = field(default_factory=dict)
    machine: dict = field(default_factory=dict)
    runs: list[RunMetrics] = field(default_factory=list)
    verdict: dict = field(default_factory=dict)
    note: str = ("Static validation only: generated code was not executed. 'complete' means every file passed AETHER's "
                 "syntax, forbidden-call and cross-file import checks.")


def _metrics(provider: LLMProvider) -> dict:
    return dict(getattr(provider, "metrics", None) or {})


def run_one(provider: LLMProvider, requirement_id: str, text: str, time_budget: float = 1500) -> RunMetrics:
    result = RunMetrics(requirement_id)
    start = time.monotonic()
    before = _metrics(provider)
    brief = TaskBrief(" ".join(text.split()), detect_features(text))
    plan = RuleBasedPlanner().create_plan(brief)
    try:
        spec = LLMArchitect(provider, attempts=2).design(brief, plan)
        result.architect_by_model = True
    except ArchitectureError as error:
        result.architect_failure = str(error)[:300]
        spec = RuleBasedArchitect().design(brief, plan)   # continue so generation is still measured on a valid architecture
    result.files_planned = len(spec.files)
    try:
        report = GenerativeDeveloper(provider, time_budget=time_budget).generate(brief, spec)
        result.complete = True
        result.files_generated = len(report.files)
        rejected_files = {path for path, _ in report.attempts}
        result.rejected_attempts = len(report.attempts)
        result.model_calls = report.model_calls
        result.first_attempt_accept = round(1 - len(rejected_files & set(report.files)) / max(1, len(report.files)), 3)
    except GenerationError as error:
        result.failure = str(error)[:300]
        result.rejected_attempts = len(error.attempts)
    result.seconds = round(time.monotonic() - start, 1)
    if not (result.complete and result.architect_by_model):
        ready, reason = provider.ready()
        if not ready:
            result.blocked = reason   # the failure may be the machine's, so it must not be counted against the model
    after = _metrics(provider)
    if after:
        result.output_tokens = after.get("output_tokens", 0) - before.get("output_tokens", 0)
        seconds = after.get("eval_seconds", 0.0) - before.get("eval_seconds", 0.0)
        result.tokens_per_second = round(result.output_tokens / seconds, 1) if seconds > 0 else None
        if not result.model_calls:
            result.model_calls = after.get("calls", 0) - before.get("calls", 0)
    return result


def judge(runs: list[RunMetrics], criteria: dict = CRITERIA) -> dict:
    """The verdict against CRITERIA, with every measured value and every failed criterion named."""
    if not runs:
        return {"passed": False, "failed": ["no runs were measured"], "measured": {}}
    n = len(runs)
    blocked = [r for r in runs if r.blocked]
    if blocked:
        return {"passed": False, "inconclusive": True, "measured": {},
                "failed": [f"inconclusive: {len(blocked)} of {n} runs were blocked by the machine, not decided by the model "
                           f"({blocked[0].blocked}) Free some memory and run the evaluation again."]}
    measured = {
        "complete_rate": round(sum(r.complete for r in runs) / n, 3),
        "model_architect_rate": round(sum(r.architect_by_model for r in runs) / n, 3),
        "median_first_attempt_accept": round(statistics.median(r.first_attempt_accept for r in runs), 3),
        "median_seconds": round(statistics.median(r.seconds for r in runs), 1),
    }
    failed = []
    if measured["complete_rate"] < criteria["min_complete_rate"]:
        failed.append(f"complete_rate {measured['complete_rate']} < {criteria['min_complete_rate']}")
    if measured["model_architect_rate"] < criteria["min_model_architect_rate"]:
        failed.append(f"model_architect_rate {measured['model_architect_rate']} < {criteria['min_model_architect_rate']}")
    if measured["median_first_attempt_accept"] < criteria["min_first_attempt_accept"]:
        failed.append(f"median_first_attempt_accept {measured['median_first_attempt_accept']} < {criteria['min_first_attempt_accept']}")
    if measured["median_seconds"] > criteria["max_median_seconds"]:
        failed.append(f"median_seconds {measured['median_seconds']} > {criteria['max_median_seconds']}")
    return {"passed": not failed, "failed": failed, "measured": measured, "criteria": dict(criteria)}


def evaluate(provider: LLMProvider, only: list[str] | None = None, on_result=None, time_budget: float = 1500) -> Evaluation:
    """Run the evaluation. A model that cannot be used is recorded as not_run with the reason, never as a failure."""
    profile = getattr(provider, "profile", None)
    memory = sysmem.memory_gb()
    evaluation = Evaluation(
        model=getattr(provider, "model", provider.name), status="completed", started=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        profile=asdict(profile) if profile else {},
        machine={"free_ram_gb": None if memory is None else round(memory[0], 2), "total_ram_gb": None if memory is None else round(memory[1], 2)})
    ready, reason = provider.ready()
    if not ready:
        evaluation.status, evaluation.reason = "not_run", reason
        evaluation.verdict = {"passed": False, "failed": [f"not run: {reason}"], "measured": {}}
        return evaluation
    selected = [(i, t) for i, t in REQUIREMENTS if not only or i in only]
    for requirement_id, text in selected:
        result = run_one(provider, requirement_id, text, time_budget)
        evaluation.runs.append(result)
        if on_result:
            on_result(result)
    evaluation.verdict = judge(evaluation.runs)
    if evaluation.verdict.get("inconclusive"):
        evaluation.status = "inconclusive"
    return evaluation


def to_markdown(evaluation: Evaluation) -> str:
    lines = [f"# Model evaluation: {evaluation.model}", "",
             f"Run: {evaluation.started} UTC. Status: **{evaluation.status}**.", ""]
    if evaluation.reason:
        lines += [f"Not run: {evaluation.reason}", ""]
    machine = evaluation.machine
    lines += [f"Machine at start: {machine.get('free_ram_gb')} GB free of {machine.get('total_ram_gb')} GB.",
              f"Profile: context {evaluation.profile.get('num_ctx')} tokens, output limit {evaluation.profile.get('max_output_tokens')}, "
              f"status {evaluation.profile.get('status')}.", ""]
    if evaluation.runs:
        lines += ["| Requirement | Complete | Architect by model | Files | First-attempt accepted | Rejected attempts | Seconds | Tokens/s |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in evaluation.runs:
            lines.append(f"| {r.requirement_id} | {'yes' if r.complete else 'no'} | {'yes' if r.architect_by_model else 'no'} | "
                         f"{r.files_generated}/{r.files_planned} | {r.first_attempt_accept:.0%} | {r.rejected_attempts} | "
                         f"{r.seconds} | {r.tokens_per_second if r.tokens_per_second is not None else 'n/a'} |")
        lines.append("")
        for r in evaluation.runs:
            if r.failure or r.architect_failure:
                lines.append(f"- {r.requirement_id}: " + "; ".join(x for x in (r.architect_failure and f"architect: {r.architect_failure}",
                                                                           r.failure and f"generation: {r.failure}") if x))
        lines.append("")
    verdict = evaluation.verdict
    heading = ("INCONCLUSIVE (a resource limit stopped a run)" if verdict.get("inconclusive")
               else "meets the approval criteria" if verdict.get("passed") else "does NOT meet the approval criteria")
    lines += [f"## Verdict: {heading}", "",
              f"Measured: `{json.dumps(verdict.get('measured', {}))}`", f"Criteria: `{json.dumps(CRITERIA)}`"]
    for item in verdict.get("failed", []):
        lines.append(f"- not met: {item}")
    lines += ["", evaluation.note, "", "Passing is necessary, not sufficient: the owner must also record the approval in the registry."]
    return "\n".join(lines) + "\n"


def write_report(evaluation: Evaluation, folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    stem = f"{evaluation.model.replace(':', '_').replace('/', '_')}-{stamp}"
    json_path, md_path = folder / f"{stem}.json", folder / f"{stem}.md"
    json_path.write_text(json.dumps(asdict(evaluation), indent=2), encoding="utf-8")
    md_path.write_text(to_markdown(evaluation), encoding="utf-8")
    return json_path, md_path
