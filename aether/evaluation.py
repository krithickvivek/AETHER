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

import hashlib
import json
import os
import platform
import statistics
import subprocess
import urllib.request
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from aether import sysmem
from aether.architect import ArchitectureError, LLMArchitect, RuleBasedArchitect
from aether.codegen import GenerationError, GenerativeDeveloper
from aether.templates import choose_template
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
    failure_category: str | None = None   # timeout | context_window | time_budget | truncated | consistency | validation | model_error | resource
    architect_seconds: float = 0.0
    generation_seconds: float = 0.0       # time inside the file generator only
    first_token_median_s: float | None = None   # request sent -> first answer text, over the model calls of this requirement
    first_token_max_s: float | None = None
    model_outputs: int = 0                # file answers the model gave during generation (accepted or not)
    valid_outputs: int = 0
    valid_file_rate: float | None = None  # valid_outputs / model_outputs
    consistency: str = "not_reached"      # passed | failed | not_reached (the cross-file check)
    rejected_reasons: list[str] = field(default_factory=list)
    template_fits: bool = False           # a tested template clearly fits this requirement
    template_fallback_would_trigger: bool = False   # failed generation AND a template fits: the product would build it instead
    ram_min_free_gb: float | None = None  # lowest free memory sampled while this requirement ran
    ram_start_free_gb: float | None = None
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
    summary: dict = field(default_factory=dict)
    reproducibility: dict = field(default_factory=dict)
    note: str = ("Static validation only: generated code was not executed. 'complete' means every file passed AETHER's "
                 "syntax, forbidden-call and cross-file import checks.")


def _metrics(provider: LLMProvider) -> dict:
    return {k: list(v) if isinstance(v, list) else v for k, v in (getattr(provider, "metrics", None) or {}).items()}


class RamSampler:
    """Samples free physical memory in the background; keeps the lowest value seen. Unknown readings are ignored."""

    def __init__(self, interval: float = 2.0, reader=sysmem.free_ram_gb):
        self.interval, self.reader = interval, reader
        self.first: float | None = None
        self.lowest: float | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _sample(self) -> None:
        value = self.reader()
        if value is not None:
            self.first = value if self.first is None else self.first
            self.lowest = value if self.lowest is None else min(self.lowest, value)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval)

    def __enter__(self):
        self._sample()
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        self._sample()


def categorize(message: str) -> str:
    text = message.lower()
    if "did not answer within" in text:
        return "timeout"
    if "context" in text and "token" in text:
        return "context_window"
    if "time budget" in text:
        return "time_budget"
    if "cut off" in text:
        return "truncated"
    if "do not fit together" in text:
        return "consistency"
    if "memory" in text or "not downloaded" in text or "could not be reached" in text:
        return "resource"
    if "the model failed" in text:
        return "model_error"
    return "validation"


def run_one(provider: LLMProvider, requirement_id: str, text: str, time_budget: float = 1500) -> RunMetrics:
    with RamSampler() as ram:
        result = _run_one(provider, requirement_id, text, time_budget)
    result.ram_start_free_gb = None if ram.first is None else round(ram.first, 2)
    result.ram_min_free_gb = None if ram.lowest is None else round(ram.lowest, 2)
    return result


def _run_one(provider: LLMProvider, requirement_id: str, text: str, time_budget: float = 1500) -> RunMetrics:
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
    result.architect_seconds = round(time.monotonic() - start, 1)
    result.files_planned = len(spec.files)
    result.template_fits = choose_template(brief).template is not None
    generation_started = time.monotonic()
    report = None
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
        result.failure_category = categorize(str(error))
        result.rejected_attempts = len(error.attempts)
        result.rejected_reasons = [f"{path}: {why}"[:200] for path, why in error.attempts[:20]]
        report = error.report
        result.template_fallback_would_trigger = result.template_fits
    result.generation_seconds = round(time.monotonic() - generation_started, 1)
    if report is not None:
        result.model_outputs, result.valid_outputs, result.consistency = report.outputs, report.valid_outputs, report.consistency
        result.valid_file_rate = round(report.valid_outputs / report.outputs, 3) if report.outputs else None
        if result.complete:
            result.rejected_reasons = [f"{path}: {why}"[:200] for path, why in report.attempts[:20]]
    result.seconds = round(time.monotonic() - start, 1)
    if not (result.complete and result.architect_by_model):
        ready, reason = provider.ready()
        if not ready:
            result.blocked = reason   # the failure may be the machine's, so it must not be counted against the model
    after = _metrics(provider)
    firsts = after.get("first_token_seconds", [])[len(before.get("first_token_seconds", [])):] if after else []
    if firsts:
        result.first_token_median_s = round(statistics.median(firsts), 1)
        result.first_token_max_s = round(max(firsts), 1)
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


def reproducibility(provider: LLMProvider, time_budget: float) -> dict:
    """Everything needed to repeat this run: code revision, model and limits, generator settings, prompt hashes, environment."""
    from aether import architect, codegen

    def git(*args):
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=10).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""

    def digest(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    version = None
    base = getattr(provider, "base_url", None)
    if base:
        try:
            with urllib.request.urlopen(f"{base}/api/version", timeout=3) as response:
                version = json.loads(response.read()).get("version")
        except (OSError, ValueError):
            pass
    developer = codegen.GenerativeDeveloper(provider, time_budget=time_budget)
    return {
        "git_revision": git("rev-parse", "HEAD"), "git_dirty": bool(git("status", "--porcelain", "--", "aether", "scripts")),
        "python": platform.python_version(), "os": platform.platform(), "ollama_version": version,
        "environment": {k: v for k, v in os.environ.items() if k.startswith("AETHER_")},
        "requirements_sha256": digest(json.dumps(REQUIREMENTS)),
        "criteria": dict(CRITERIA),
        "generator": {"attempts_per_file": developer.attempts_per_file, "repair_rounds": developer.repair_rounds,
                      "time_budget_s": time_budget, "file_timeout_s": developer.file_timeout, "architect_attempts": 2,
                      "architect_max_tokens": 1500, "temperature": 0.2, "prompt_budget_tokens": provider.prompt_budget_tokens()},
        "prompt_sha256": {"codegen_system": digest(codegen.SYSTEM_PROMPT), "architect_system": digest(architect.SYSTEM_PROMPT)},
    }


def summarize(runs: list[RunMetrics]) -> dict:
    """Totals across the requirements, for the report. Every value is measured or None."""
    if not runs:
        return {}
    outputs, valid = sum(r.model_outputs for r in runs), sum(r.valid_outputs for r in runs)
    reached = [r for r in runs if r.consistency != "not_reached"]
    tokens, seconds = sum(r.output_tokens or 0 for r in runs), sum(r.generation_seconds for r in runs)
    firsts = [r.first_token_median_s for r in runs if r.first_token_median_s is not None]
    rams = [r.ram_min_free_gb for r in runs if r.ram_min_free_gb is not None]
    return {
        "requirements": len(runs), "completed": sum(r.complete for r in runs),
        "model_architect": sum(r.architect_by_model for r in runs),
        "valid_file_rate": round(valid / outputs, 3) if outputs else None, "model_outputs": outputs, "valid_outputs": valid,
        "consistency_reached": len(reached), "consistency_passed": sum(r.consistency == "passed" for r in runs),
        "consistency_pass_rate_of_reached": round(sum(r.consistency == "passed" for r in runs) / len(reached), 3) if reached else None,
        "template_fits": sum(r.template_fits for r in runs),
        "template_fallback_would_trigger": sum(r.template_fallback_would_trigger for r in runs),
        "first_token_median_of_medians_s": round(statistics.median(firsts), 1) if firsts else None,
        "generation_tokens_per_second": round(sum(r.output_tokens or 0 for r in runs) / sum(
            (r.output_tokens or 0) / r.tokens_per_second for r in runs if r.tokens_per_second and r.output_tokens), 1)
        if any(r.tokens_per_second and r.output_tokens for r in runs) else None,
        "total_generation_seconds": round(seconds, 1), "total_output_tokens": tokens,
        "ram_lowest_free_gb": min(rams) if rams else None,
        "failure_categories": {c: sum(1 for r in runs if r.failure_category == c) for c in sorted({r.failure_category for r in runs if r.failure_category})},
    }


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
    evaluation.reproducibility = reproducibility(provider, time_budget)
    selected = [(i, t) for i, t in REQUIREMENTS if not only or i in only]
    for requirement_id, text in selected:
        result = run_one(provider, requirement_id, text, time_budget)
        evaluation.runs.append(result)
        if on_result:
            on_result(result)
    evaluation.verdict = judge(evaluation.runs)
    evaluation.summary = summarize(evaluation.runs)
    if evaluation.verdict.get("inconclusive"):
        evaluation.status = "inconclusive"
    return evaluation


def to_markdown(evaluation: Evaluation) -> str:
    lines = [f"# Model evaluation: {evaluation.model}", "",
             f"Run: {evaluation.started} UTC. Status: **{evaluation.status}**.", ""]
    if evaluation.reason:
        lines += [f"Not run: {evaluation.reason}", ""]
    machine = evaluation.machine
    repro = evaluation.reproducibility
    if repro:
        lines += [f"Reproducibility: revision `{repro.get('git_revision', '')[:10]}`{' (uncommitted changes)' if repro.get('git_dirty') else ''}, "
                  f"Ollama {repro.get('ollama_version')}, Python {repro.get('python')}, environment `{json.dumps(repro.get('environment'))}`, "
                  f"generator `{json.dumps(repro.get('generator'))}`, prompts `{json.dumps(repro.get('prompt_sha256'))}`, "
                  f"requirements `{repro.get('requirements_sha256')}`.", ""]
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
        lines += ["| Requirement | Architect s | Generation s | First token median/max s | Valid-file rate | Consistency | Failure category | Template fits | Fallback would trigger | Lowest free RAM GB |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for r in evaluation.runs:
            first = "n/a" if r.first_token_median_s is None else f"{r.first_token_median_s}/{r.first_token_max_s}"
            rate = "n/a" if r.valid_file_rate is None else f"{r.valid_outputs}/{r.model_outputs} ({r.valid_file_rate:.0%})"
            lines.append(f"| {r.requirement_id} | {r.architect_seconds} | {r.generation_seconds} | {first} | {rate} | {r.consistency} | "
                         f"{r.failure_category or '-'} | {'yes' if r.template_fits else 'no'} | {'yes' if r.template_fallback_would_trigger else 'no'} | {r.ram_min_free_gb} |")
        lines += ["", f"Totals: `{json.dumps(evaluation.summary)}`", ""]
        for r in evaluation.runs:
            if r.rejected_reasons:
                lines.append(f"- {r.requirement_id} rejected attempts: " + " | ".join(r.rejected_reasons[:6]))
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
