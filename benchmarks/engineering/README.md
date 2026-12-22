# AETHER engineering benchmark

A repeatable set of small engineering tasks that measures what AETHER's engineering pipeline (and the model inside it) really does. It has two jobs and keeps them apart:

1. **Validate the machinery with no language model** (`tests/test_benchmark_suite.py`, part of the normal test suite). Every task is shown to be sound, every known-good answer
   is shown to be promotable, and every seeded defective answer is shown to be stopped by the stage that should stop it. Where a defect is *not* stopped, that is recorded as a
   known limit, not hidden.
2. **Measure a real model** (`python -m benchmarks.engineering.run_real`, opt-in, never part of the test suite). The model is given only each task's `request`.

This is not the held-out evaluation. `tests/evaluation/heldout_round3.py` (SHA-256 `eb1ae20792dc477e446574428dc8f7cc37a6b6d298cbc3c83f43769c530b52a0`) is a separate frozen set; nothing here reads or changes it.

## Layout of a task (`tasks/<id>/`)

| Path | What it is | Shown to a model? |
|---|---|---|
| `task.json` | id, category, title, the `request` text | the request only |
| `project/` | the starting project (files, with its own tests) | yes, through AETHER's normal file selection |
| `expected.json` | route, outcome, starting test state, files that must / may change, files that must not be edited, change-size limit, failure conditions, promotion criteria | **no** |
| `acceptance/test_acceptance.py` | hidden acceptance tests, run on the finished copy | **no** |
| `reference/solution.blocks` | a known-good answer in AETHER's edit format | **no** (used only to prove the task can be solved) |
| `seeded/<name>/answer_N.blocks`, `expect.json` | defective scripted answers and what must stop them | **no** |

The model's prompt is built by AETHER (`aether/modification.py`), not by the benchmark. A task can be changed without touching a prompt and the other way round.

## The eight tasks

| Task | Category | Starting state | What is checked |
|---|---|---|---|
| T01_bug_fix | simple bug fix | `median` is wrong for even lists; one project test fails | the fix, no test edited, acceptance cases (two values, unsorted, input not mutated) |
| T02_multi_file_feature | multi-file feature | inventory store, 3 modules, tests pass | `reorder_level`, `low_stock()`, report marker across `items.py`, `store.py`, `report.py` |
| T03_understanding | existing-project understanding | same inventory project | a question: nothing may be edited, no model call needed, nothing promotable |
| T04_refactor | refactoring | tax calculation duplicated in two functions | `tax_for` extracted, behaviour identical (golden values), calculation exists once |
| T05_test_failure_diagnosis | test failure diagnosis | a test fails; the defect is in another module (`ledger/amounts.py`) | the code is fixed, neither the test nor `accounts.py` is edited |
| T06_recovery | incorrect-implementation recovery | `slugify` | a first answer that breaks an existing test must be corrected, or never become promotable |
| T07_reviewer_subtle_defects | reviewer detection of subtle defects | T01's project | six seeded wrong answers (see below) |
| T08_unsupported | safe handling of unsupported requests | project with `requirements.txt` | an edit that adds a dependency, and an edit to a file that does not exist, are refused; nothing changes |

### T07: what the pipeline is expected to catch (measured by the validation suite)

| Seeded answer | Expected | Stopped by |
|---|---|---|
| `undefined_name` | blocked | Reviewer rule `undefined-name` |
| `test_weakened` | blocked | Reviewer rule `test-weakened` |
| `stub_added` (a correct fix plus a `pass` function) | blocked | Reviewer rule `stub-implementation` |
| `bare_except` | blocked | Reviewer rule `new-finding` (bare_except) |
| `off_by_one` | not promotable without an explicit acknowledgement | the project's own test still fails (a *pre-existing* failure, so promotion is possible only with the acknowledgement box; it is not blocked outright) |
| `passes_project_tests_but_wrong` (special-cased to the example) | **not stopped** | nothing automatic: only the hidden acceptance tests fail. KNOWN LIMIT: a person has to read the diff |

## Scoring (`harness.score`)

For a task whose outcome is `promotable`: required files changed; no file outside `must` + `may` changed; no forbidden file edited; existing tests not weakened; review passed;
the project's own tests passed with no regression; hidden acceptance tests passed; original folder byte-identical; no promotion happened without a person. For `no_change_report` and
`refused_or_not_promotable`: nothing changed, nothing promotable. A missing fact counts as a failure. `harness.classify` names each run: `promotable`, `blocked_by_review`,
`blocked_by_tests`, `not_promotable`, `refused`, `no_change`, `promotable_but_acceptance_fails`, `failed`, `cancelled`.

## Running

```
python -m unittest tests.test_benchmark_suite          # validation, no model (about 1 minute)

set AETHER_BENCH_REAL=1                                 # confirmation that a real model is wanted
set AETHER_CODE_MODEL=qwen2.5-coder:3b                  # process-local; the default model is unchanged; Qwen 3B is research-licence, non-commercial
python -m benchmarks.engineering.run_real --out bench_results.json
```

The real run needs the model installed and enough free memory (AETHER's guard refuses otherwise and the task is reported `model_not_ready`; it is never bypassed). It starts nothing that
persists, promotes nothing, and writes only to temporary folders and the `--out` file.

## Reading results honestly

* One run per task is one sample. Report it as `n/8`, never as a percentage of capability.
* A model that passes these small tasks has shown that it can do these small tasks.
* Do not tune AETHER's prompts against these tasks and then cite them as evidence. A prompt change needs a fresh, unseen task set (the held-out set exists for that).
* Add a task only with its reference solution, acceptance tests and a seeded failure, so the validation suite can prove it is sound.
