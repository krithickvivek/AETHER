# AETHER 2.0 Mission 2: hardening, integration and baseline evaluation

Branch `feature/aether-extended-work` (local only; nothing pushed or merged). Date 2026-12-05.

## 1. What Mission 2 delivered (implemented and tested)
Per-role model registry (planner / code; `qwen2.5-coder:3b` registered as *candidate only*, not downloaded, not default; 7B absent);
hardened Ollama provider (streaming, explicit `num_ctx`, output limits, timeouts, missing-model and RAM preflight, prompt-size guard);
signature-only prior-file context; the general-purpose pipeline in the web API and React app (architecture review, approve/reject,
generate, progress, validation, file review, template fallback, validate-before-write and approval checkpoints preserved);
a repeatable evaluation harness; licences in `docs/MODEL_LICENSES.md`.

## 2. Baseline evaluation of `llama3.2:1b` (the only model evaluated; nothing was downloaded)
Same code path, same four fixed requirements (SHA `40b8f9718a0d292c`), same settings. Both runs: context 4096, output limit 1500,
total timeout 300 s / idle 240 s, `keep_alive` 5m, 600 s time budget, 2 attempts per file, 1 repair round, 2 architect attempts,
temperature 0.2, CPU only (i5-1235U, 15.68 GB).

**Verdict for both runs: does NOT meet the approval criteria. 0 of 4 requirements completed in each run. `llama3.2:1b` is not usable for
this task on this hardware; `qwen2.5-coder:3b` has not been run.** Static validation only; generated code was never executed.

| Requirement | Run A seconds | Run B seconds | Run A failure | Run B failure |
|---|---|---|---|---|
| expense_tracker | 938.5 | **941.0 (CONTAMINATED, see below)** | time budget (README.md) | time budget (tests/test_core.py); architecture fell back to rule-based (`db.sqlite3` rejected) |
| student_attendance | 878.9 | 701.9 | time budget (architecture fell back: `db.sqlite3` rejected) | truncated answer (controllers.py, twice) |
| inventory_cli | 766.2 | 801.1 | truncated answer (tests/test_inventory_manager.py) | time budget (tests/test_inventory_manager.py) |
| notes_api | 756.7 | 709.8 | time budget (app/models.py) | time budget (tests/test_api_endpoints.py) |
| Completed | 0/4 | 0/4 | | |

Failure categories: Run A time_budget 3, truncated 1 (**derived afterwards from the failure text**: Run A predates the
categoriser). Run B (recorded by the harness): time_budget 3, truncated 1. Tokens/s: A 6.5-7.4, B 6.8-7.3 (about 7).

**Run A** is the cleaner measurement: 3.13 GB free at start and nothing else running. It records only completion, file counts,
first-attempt acceptance, rejected attempts, seconds and tokens/s; it lacks first-token time, RAM minimum, valid-file and
consistency rates (the instrumentation was added after it started). Rejected attempts A: 0, 2, 2, 2.

**Run B** has the full instrumentation and the reproducibility record (revision `188ed8f`, Ollama 0.40.21, Python 3.11.9, prompt
hashes) but is **not a clean benchmark** and must not be read as one:
* **CPU contamination:** my full backend test suite (about 7 minutes, from 14:33) ran while `expense_tracker` was generating, so
  its 941.0 s and its token rate are contaminated.
* **Memory pressure:** Run B started with only **0.33 GB free** of 15.68 GB (Run A: 3.13 GB); the lowest free RAM seen was 0.13 GB
  (`expense_tracker`) and 0.36 GB (`notes_api`). This affects all four B timings, not only the first. I did not control the
  machine's other load. Both facts are kept in the saved report, not removed.
* The other three B requirements did not overlap with my tests, but ran under that memory pressure.

Run B metrics (requested nine): (1) 0/4 completed. (2) generation failed for all four. (3) first token median 3.4 / 3.2 / 2.9 /
3.4 s (max 11.1-17.3 s); about 7.1 tokens/s overall. (4) generation seconds 749.2 / 598.3 / 738.6 / 621.4 (architect time extra:
191.9 / 103.6 / 62.4 / 88.4 s). (5) valid-file rate 5/6, 3/5, 4/6, 6/7 = 18/24 = 75%. (6) consistency validation never reached
(0 of 4 got all files). (7) template fallback: not triggered; no template fits any of the four requirements. (8) lowest free RAM
0.13 / 1.77 / 1.62 / 0.36 GB. (9) no timeout of the model and no context-window failure; failures were the 600 s time budget (3)
and truncated answers (1).

Rejected-attempt reasons. Run B: expense_tracker: test_core.py cut off; student_attendance: controllers.py cut off (x2);
inventory_cli: inventory_manager.py and tests/test_inventory_manager.py cut off; notes_api: tests/test_models.py "Python syntax
error on line 1". Run A recorded only the *number* of rejected attempts (0, 2, 2, 2), not the per-attempt reasons; the only A reason on record
is each requirement's final failure text (table above).

**Interpretation.** At about 7 tokens/second a 600 s budget yields roughly 4,000 tokens, i.e. 0-2 files; most requirements need
7-14 files. The failures are dominated by throughput and truncation, not by a single logic bug. Two runs are too few to say the
model is "consistently" anything; they agree on the outcome (0/4) and differ on the cause per requirement, which is normal
sampling variation. Nothing here supports raising the budget or choosing a different model without a decision from you.

Artifacts (kept, not edited): `docs/model-evaluations/runA-llama3.2_1b-20261205-090045.{json,md}`,
`runB-llama3.2_1b-20261205-095402.{json,md}`.

## 3. Playwright
Isolated run (ports 18765/15173/11555, temporary data, fake Ollama): **18 passed, 0 failed, 1 skipped (optional screenshot capture)**.
Your servers kept the same PIDs throughout. One incident (a test reaching your real servers because of a hard-coded address, which
wrote one test run into your real history) is described in `docs/PLAYWRIGHT_MISSION_2_PLAN.md`; fixed, not deleted.

## 4. Known limits
Throughput-bound generation; a real browser run of scenarios 5, 8, 9, 11 is still planned; quality of generated code beyond static
checks is unmeasured.
