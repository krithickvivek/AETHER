# AETHER engineering audit (read-only review, extended work session)

Scope: the code on branch `feature/aether-extended-work`. Method: reading the code, probing the safety checks with hostile
inputs, and running new failure-scenario tests (`tests/test_aether2_robustness.py`). Nothing was refactored for style.
Severity: **H** can lose work or weaken a safety boundary; **M** wrong or confusing behaviour in a realistic case; **L** cleanup.

## What is sound (verified by test or by probe)

* **Validate before write.** `GenerativeDeveloper` keeps every file in memory and checks each one (syntax, forbidden calls,
  cross-file imports) before the Developer writes anything; a crash mid-generation left zero files on disk
  (`Interrupted.test_a_crash_...`).
* **Approval gating.** The Manager records a checkpoint and stops; approving twice is refused (`409 not_waiting_for_approval`)
  and records one approval; two simultaneous approvals produce one job (`DuplicateRequests`).
* **Restart recovery.** Run state lives on disk. After a simulated API restart a run waiting for approval, a run whose
  generation was killed, and a finished run all read back identically, and a killed run can be approved again and finishes.
* **Template fallback.** Triggered by unavailable model, rejected files and by files that each pass but do not fit together.
* **Model unavailable.** Ollama down and model missing both degrade planning to the rule-based design and fail generation
  with an actionable message; the template path is unaffected.
* **Workspace paths.** Absolute, drive, UNC, `..`, NUL, ADS (`:`), trailing dot/space, disallowed suffixes and a directory
  junction pointing outside the project are all refused (junction verified on this Windows machine).

## Findings

| # | Sev | Finding | Status |
|---|---|---|---|
| 1 | H | Windows device names (`con.py`, `nul.txt`, `aux/x.py`), invisible/bidirectional characters (`a\u202eb.py`), over-long paths and `.git` folders were accepted by `check_relative_path`. A device name does not create a file, so a project would fail halfway through writing, after earlier files were saved. | **Fixed** (`aether/workspace.py`, tests) |
| 2 | M | The generated-code denylist did not cover `importlib`, `builtins`, `pickle`, `marshal` or `compile()`, which reach what the list forbids by another route. | **Fixed** (denylist extended; documented as defence in depth, not a boundary) |
| 3 | M | `AETHER_CODE_NUM_CTX=1024` left `max_output_tokens` 1500, i.e. more output than context, so every prompt would be refused. | **Fixed** (output capped to half the window) |
| 4 | H (for Mission 3) | The static check is a denylist and cannot be a security boundary: `socket`, `urllib`, `requests`, `http.client`, `open('C:/...')`, `os.environ`, `sys.modules[...]`, `multiprocessing` and `shutil` writes pass it. Today this is safe only because **generated code is never executed by AETHER**. | Open: Mission 3 must run code only in an isolated environment (see `MISSION_3_DESIGN.md`); do not widen the denylist further and call it security. |
| 5 | M | A job killed by a non-`Exception` surfaces as `internal_error`, not a specific "worker lost" code, and the run stays `running` until the 15-minute staleness rule marks it stale. The run is recoverable (verified), but the user waits. | Open, low cost: detect a dead worker thread and mark the run failed/resumable immediately. |
| 6 | M | Jobs are in memory only. After a restart `GET /jobs/{id}` is 404 and the front end must fall back to the run. The 404 carries the instance id, so this is detectable, but the UI behaviour after restart is untested end-to-end (Playwright scenario pending, see plan). | Open |
| 7 | M | One local-AI slot (`planner_busy`) serialises every model call, so one user's 10-15 minute generation blocks everyone else's planning. Correct for 8 GB-class hardware; a queue with position feedback would be better than an immediate 429. | Open (design decision) |
| 8 | M | Measured throughput (about 7 tokens/s) with `llama3.2:1b` means the 600 s budget covers 0-2 files; the model route does not currently complete real projects on this machine. The system degrades safely but the "generated" path is not yet useful with this model. | Open (model decision, see evaluation) |
| 9 | L | Strategy state is carried in free-form `context.notes` keys (`strategy_requested`, `developer_strategy`, `developer_validation` as JSON text). Works and is tested; a typed field would be cleaner and avoid JSON-in-string. | Open, cosmetic; change with a schema version bump |
| 10 | L | `Manager._run_agents` catches only `Exception`, so a `BaseException` escapes to the job layer. That is reasonable, and it is how finding 5 arises. | Documented |
| 11 | L | Two near-duplicate paths decide "can the model run": `OllamaProvider.preflight` and `planning.GenerationUnavailable`/`/models`. They agree today (tested) but are separate code. | Open, low priority |
| 12 | L | Context management is prompt-budget guarding plus signature-only prior files; there is no summarisation or retrieval. Sufficient for 4-10 file projects; will not scale to large ones. | Known limit |

## Duplicated or unnecessary complexity

Little worth changing. The template and generated routes share the Developer interface on purpose. The one real duplication
(finding 11) is small. No component was rewritten.

## Test gaps closed in this session (25 tests, `tests/test_aether2_robustness.py`)

Interrupted generation + recovery; restart during/after a run; duplicate and simultaneous approvals; idempotency-key replay
and reuse; 13 kinds of malformed or hostile architecture; truncated architecture retry; half-written file retry;
context overflow (fake and real provider); Ollama down; model missing; template fallback after a consistency failure;
unsafe imports and hostile paths; six concurrent submissions and side-by-side runs.

## Still untested (honest list)

Real-browser behaviour (Playwright not yet run); behaviour with a real Ollama under memory pressure beyond the evaluation
runs; many-hour soak; Windows file-lock behaviour with antivirus or OneDrive sync on the data folder (the project lives
under OneDrive, which can lock files during sync).
