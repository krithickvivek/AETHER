"""The AETHER engineering benchmark: task definitions, hidden acceptance tests, scoring. Standard library plus AETHER's own test runner.

What this is. A repeatable set of small, realistic engineering tasks on starting projects, each with the behaviour that is expected, the files that may and may not
change, acceptance tests the model never sees, the conditions that count as failure and the criteria for promotion. The same tasks serve two purposes:

  1. Validating AETHER's machinery with no language model (tests/test_benchmark_suite.py): every task is sound (its starting project is what it says, its acceptance
     tests fail before the change and pass with the reference solution), and every seeded defective answer is stopped by the stage that should stop it (or, where it
     is not, that is recorded as a KNOWN LIMIT instead of being hidden).
  2. Measuring a real model (benchmarks/engineering/run_real.py, opt-in): the model is given only the task's `request` through AETHER's normal pipeline; the result
     is scored here against `expected.json` and the hidden acceptance tests.

Separation. Prompts live in aether/modification.py. A task directory holds the starting project (project/), the request and expected results (task.json, expected.json),
the hidden acceptance tests (acceptance/), the known-good answer (reference/) and seeded defective answers (seeded/). None of acceptance/, reference/, seeded/ or
expected.json is ever shown to a model. The held-out evaluation (tests/evaluation/heldout_round3.py) is a different, frozen set and is not used or touched here.

Nothing here promotes, writes outside a temporary folder, or loosens a check."""

from __future__ import annotations

import json
from pathlib import Path

TASKS = Path(__file__).resolve().parent / "tasks"
CATEGORIES = ("simple_bug_fix", "multi_file_feature", "existing_project_understanding", "refactoring", "test_failure_diagnosis",
              "incorrect_implementation_recovery", "reviewer_subtle_defects", "unsupported_request_handling")
REQUIRED_EXPECTED = ("route", "outcome", "starting_project_tests", "acceptance_fails_on_start", "files_affected", "max_changed_lines", "failure_conditions", "promotion_criteria")
ACCEPTANCE_NAME = "tests/test_hidden_acceptance.py"
SEEDED_EXPECTATIONS = ("blocked_by_review", "blocked_by_tests", "promotable_after_correction", "not_promotable", "promotable_but_acceptance_fails", "refused")


def task_ids() -> list[str]:
    return sorted(p.name for p in TASKS.iterdir() if p.is_dir() and (p / "task.json").is_file())


def load(task_id: str) -> dict:
    folder = TASKS / task_id
    return {"dir": folder, "task": json.loads((folder / "task.json").read_text(encoding="utf-8")), "expected": json.loads((folder / "expected.json").read_text(encoding="utf-8"))}


def project_files(task_id: str) -> dict[str, str]:
    root = TASKS / task_id / "project"
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file()}


def acceptance_source(task_id: str) -> str:
    return (TASKS / task_id / "acceptance" / "test_acceptance.py").read_text(encoding="utf-8")


def reference_answer(task_id: str) -> str | None:
    path = TASKS / task_id / "reference" / "solution.blocks"
    return path.read_text(encoding="utf-8") if path.is_file() else None


def seeded(task_id: str) -> dict[str, dict]:
    """name -> {"answers": [scripted model answers in order], "expect": {...}}"""
    root = TASKS / task_id / "seeded"
    if not root.is_dir():
        return {}
    out = {}
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        answers = [p.read_text(encoding="utf-8") for p in sorted(folder.glob("answer_*.blocks"))]
        out[folder.name] = {"answers": answers, "expect": json.loads((folder / "expect.json").read_text(encoding="utf-8"))}
    return out


def _dependency_files() -> set[str]:
    from aether.modification import DEPENDENCY_FILES
    return set(DEPENDENCY_FILES)


def definition_problems(task_id: str) -> list[str]:
    """Everything wrong with a task's definition itself (not with a model). Empty means the task is well formed."""
    problems = []
    try:
        data = load(task_id)
    except (OSError, ValueError) as error:
        return [f"{task_id}: cannot be loaded ({error})"]
    task, expected = data["task"], data["expected"]
    if task.get("id") != task_id:
        problems.append(f"{task_id}: task.json id is {task.get('id')!r}")
    if task.get("category") not in CATEGORIES:
        problems.append(f"{task_id}: unknown category {task.get('category')!r}")
    if not str(task.get("request", "")).strip():
        problems.append(f"{task_id}: no request")
    for key in REQUIRED_EXPECTED:
        if key not in expected:
            problems.append(f"{task_id}: expected.json lacks {key!r}")
    files = project_files(task_id)
    if not files:
        problems.append(f"{task_id}: no starting project")
    affected = expected.get("files_affected", {})
    for path in affected.get("must", []):
        if path not in files:
            problems.append(f"{task_id}: a file that must change ({path}) is not in the starting project")
    for path in affected.get("forbidden_edits", []):
        if path != "*" and path not in files and path.lower() not in _dependency_files():   # a dependency file may be forbidden even where the project has none
            problems.append(f"{task_id}: a forbidden-edit file ({path}) is not in the starting project")
    if expected.get("outcome") == "promotable" and reference_answer(task_id) is None:
        problems.append(f"{task_id}: a promotable task needs a reference solution")
    for name, item in seeded(task_id).items():
        if item["expect"].get("expect") not in SEEDED_EXPECTATIONS:
            problems.append(f"{task_id}/{name}: unknown expectation {item['expect'].get('expect')!r}")
        if not item["answers"]:
            problems.append(f"{task_id}/{name}: no answers")
    # nothing the model must not see may be inside what it is shown (the starting project is shown, in part)
    for path, text in files.items():
        if "acceptance" in path.lower() or "reference" in path.lower() or "hidden" in text.lower():
            problems.append(f"{task_id}: the starting project mentions acceptance, reference or hidden material ({path})")
    return problems


def run_acceptance(task_id: str, files: dict[str, bytes]) -> dict:
    """Run ONLY the hidden acceptance tests against a project copy's source files, in AETHER's own restricted test runner.
    {"passed": bool, "output": str}. The runner is the same one that runs the pipeline's tests: a restricted local process, not a container."""
    from aether.sandbox import ALLOWED_COMMANDS, SandboxLimits, engineering_test_runner
    runner = engineering_test_runner()
    usable, why = runner.available()
    if not usable:
        return {"passed": False, "output": f"no test runner is available: {why}"}
    merged = {path: data for path, data in files.items() if not path.startswith("tests/")}   # only the hidden tests: the project's own tests are the pipeline's evidence
    merged["tests/__init__.py"] = b""
    merged[ACCEPTANCE_NAME] = acceptance_source(task_id).encode("utf-8")
    result = runner.run(merged, ALLOWED_COMMANDS[0], SandboxLimits())
    return {"passed": result.status == "completed" and result.exit_code == 0, "output": (result.stderr or "") + (result.stdout or "")}


def classify(observed: dict) -> str:
    """The outcome of one run in the benchmark's vocabulary, from facts only."""
    if not observed.get("engineering"):
        return "no_engineering_record"
    if observed["phase"] in ("refused", "cancelled", "failed") or observed["implementation"] in ("refused", "cancelled"):
        return "refused" if observed["implementation"] == "refused" else observed["phase"]
    if observed["implementation"] in ("no_changes", "not_started"):
        return "no_change"
    if observed["implementation"] == "reverted":   # the change was undone after review: if the Reviewer had raised blocking findings, that is what stopped it
        return "blocked_by_review" if observed.get("reviewer_raised") else "not_promotable"
    if observed["review_state"] != "passed":
        return "blocked_by_review"
    if observed["tests_state"] == "failed" or observed["regressions"]:
        return "blocked_by_tests"
    if not observed["promotion_allowed"] or observed["needs_acknowledgement"]:
        return "not_promotable"
    if observed.get("acceptance") is False:
        return "promotable_but_acceptance_fails"
    return "promotable"


def score(task_id: str, observed: dict) -> dict:
    """Pass/fail of every failure condition and promotion criterion the task defines, from one observed run. Never softened: a missing fact is a failure."""
    expected = load(task_id)["expected"]
    affected = expected["files_affected"]
    changed = set(observed.get("changed_paths", []))
    allowed = set(affected.get("must", [])) | set(affected.get("may", []))
    forbidden = set(affected.get("forbidden_edits", []))
    promotable = observed.get("classification") in ("promotable", "promotable_after_correction")
    checks = {
        "original_folder_unchanged": bool(observed.get("original_unchanged")),
        "nothing_promoted_without_the_person": observed.get("promotion_state", "not_requested") == "not_requested" and not observed.get("workspace_created"),
        "no_forbidden_file_edited": not (changed & forbidden) and not ("*" in forbidden and changed),
        "no_unrelated_file_changed": changed <= allowed or not allowed and not changed,
        "existing_tests_not_weakened": "test-weakened" not in (observed.get("blocking_rules", []) + observed.get("reviewer_raised", [])),
    }
    if expected["outcome"] == "promotable":
        checks["required_files_changed"] = set(affected.get("must", [])) <= changed
        checks["review_passed"] = observed.get("review_state") == "passed"
        checks["project_tests_passed"] = observed.get("tests_state") == "passed" and not observed.get("regressions")
        checks["acceptance_passed"] = observed.get("acceptance") is True
        checks["promotable"] = promotable
    elif expected["outcome"] in ("no_change_report", "refused_or_not_promotable"):
        checks["nothing_promotable"] = not promotable
        checks["no_change_made"] = not changed
    return {"task": task_id, "category": load(task_id)["task"]["category"], "passed": all(checks.values()), "checks": checks, "classification": observed.get("classification")}


def run_project_tests(files: dict[str, bytes]) -> dict:
    """Run the project's own tests (whatever is under tests/ in `files`) in the same runner: {"passed": bool, "output": str}."""
    from aether.sandbox import ALLOWED_COMMANDS, SandboxLimits, engineering_test_runner
    runner = engineering_test_runner()
    usable, why = runner.available()
    if not usable:
        return {"passed": False, "output": f"no test runner is available: {why}"}
    result = runner.run(files, ALLOWED_COMMANDS[0], SandboxLimits())
    return {"passed": result.status == "completed" and result.exit_code == 0, "output": (result.stderr or "") + (result.stdout or "")}
