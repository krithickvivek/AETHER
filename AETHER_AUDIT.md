# AETHER audit

Audit date: 2026-12-17. Audit only: no code or existing document was changed. This is the only file created.
Working tree audited: branch `feature/aether-ui-redesign`, HEAD `6101fec` plus uncommitted work (section 8).

## How to read this document

Every statement carries one of these labels, because the project has a history of results that were claimed more strongly than they were shown.

| Label | Meaning |
|---|---|
| **VERIFIED NOW** | Re-checked by me while writing this audit (read from the files, or computed from them). |
| **RUN 2026-12-17** | A test or check I executed earlier on 2026-12-17 on this working tree. Not re-run for this audit; the code has not changed since. |
| **RECORDED** | Taken from the project's own logs and reports (`AETHER_DEVELOPMENT_LOG.txt`, `AETHER_PROJECT_ARCHITECTURE.md`, `docs/`). Not re-run now. |
| **PLANNED** | Not built. |

I did **not** run any Git command (your standing instruction). Revision data was read straight from the `.git` files.
Raw test output was not kept in the repository for any run, including 2026-12-17 (the backend output sits in a temporary scratch folder that a reboot may clear).

---

## 1. What is implemented, experimental, and planned

### Implemented (built and covered by automated tests)

| Area | What exists | Status basis |
|---|---|---|
| Core pipeline | Manager, Planner (rules), Developer (3 templates: command-line calculator, to-do web app with login and SQLite, library REST API), Reviewer, Tester, Documentation. Dependency-aware scheduling, human approval checkpoint, bounded revision, resume after a crash. | RECORDED + tests |
| Messaging | 19 typed message kinds (`aether/messages.py` `KINDS`), parent links, references, statuses, duplicate protection, escalations. | VERIFIED NOW (count) |
| Direct agent-to-agent bus | `aether/bus.py`: policy table, no cycles, depth 3, 24 messages per task, timeouts. Service agents Context, Memory, Safety. | RECORDED + tests |
| Task understanding | Rule-based intent and capability analysis, project matching. Optional model second opinion is off by default. | RECORDED (section 6.4) |
| Existing-project ingestion | Read-only snapshot of a local folder, an isolated working copy, the original is never opened again after the snapshot. | RECORDED + tests |
| Engineering route, recipes | Three deterministic fixes: bare `except:`, mutable default argument, `yaml.load` without a loader. | RECORDED + tests |
| Engineering route, `modify` | A code model proposes SEARCH/REPLACE edits for an imported project; strict parser, validation, independent Reviewer, project tests before and after, one correction cycle. Needs `AETHER_GENERATION=ollama`. | RECORDED + tests (the model quality is the limit, section 6) |
| Promotion and rollback | A second human decision copies reviewed changes into the project workspace with backups; many refusal conditions (section 3). | RECORDED + tests |
| Reviewer rules | Includes `undefined-name` (`aether/namecheck.py`, standard library only), `test-weakened`, `stub-implementation`, scope and size checks. | RECORDED + tests |
| Execution control | Overall model deadline (`AETHER_MODEL_DEADLINE`, default 900 s), cancellation (`POST /runs/{id}/cancel`, Stop button), Stop also ends a running test process. | RECORDED + Playwright |
| API | 33 operations on 31 paths: 22 GET, 9 POST, 1 PUT, 1 DELETE. Localhost only, Host/Origin checks, 16 KiB body limit, read-only mode. | VERIFIED NOW (`frontend/openapi.json`) |
| React interface | 11 routes: Dashboard, Agents, Orchestrator, Planning, Approvals, Execution, Projects, Files, History, Settings, plus the full-screen Studio. | VERIFIED NOW (`frontend/src/app/App.tsx`) |
| Streamlit interface | Legacy, still present (`app.py`, `aether_ui/`). | VERIFIED NOW (files exist) |
| Engineering benchmark | `benchmarks/engineering/`, 8 tasks, hidden acceptance tests, harness, validated without a model. | RUN 2026-12-17 |

### Experimental (works, but not reliable or not proven)

| Area | Why experimental |
|---|---|
| Model-generated projects (Architect + Developer generation) | With `llama3.2:1b`: 0 of 4 requirements completed in each of two evaluation runs. When generation fails, the Developer falls back to a template if one fits. |
| `modify` route with a real model | `llama3.2:1b` produced 0 of 8 valid edits. `qwen2.5-coder:3b` (opt-in) produced 8 of 8 valid edit blocks on one easy task, but 2 of 3 realistic pipeline tasks produced no promotable change (section 6.3). |
| Restricted-process test runner | Runs the project's own tests in a separate process on this computer (`AETHER_ENGINEERING_TESTS=restricted-process`). It is process hardening, **not** a security boundary and **not** container isolation. |
| Model assistance in task understanding | `AETHER_UNDERSTANDING_MODEL=ollama`: net effect on the held-out set was zero (74/102 both modes). Off by default. |
| Memory agent retrieval | Keyword overlap only; the template Developer's output does not change with memories. |
| Windows-only concurrency testing; POSIX resource limits | Written, not tested on POSIX. |

### Planned, not built

| Item | Notes |
|---|---|
| Six machine-learning agents: Dataset Intelligence, ML Planning, Experimentation, Model Evaluation, Verification, Engineering Report | VERIFIED NOW: they exist only as catalogue entries (`AGENT_CATALOG`, domain "machine learning", state `planned`, empty responsibilities/inputs/outputs, `enabled_by: not built`). No code, no tests, no UI beyond the catalogue listing. No MLOps agent exists even as a catalogue entry (the word does not occur in the code; it appears in 5 documents only as a roadmap term). |
| Container-isolated test execution verified on a real engine | The container runner exists and passes its tests against a *fake* engine. VERIFIED NOW: no `docker` or `podman` on this machine. |
| Human review checkpoint after verification ("Checkpoint B" of `MISSION_3_DESIGN.md`) | Not built. (The promotion decision is a different, built checkpoint.) |
| Parallel execution of independent agents | Not built; all agents run one at a time. |
| Revision loop beyond one cycle; model-assisted correction of generated projects | Not built. |
| Server push (SSE/WebSocket) | Not built; the UI polls every 1.5 s while a run is live. |
| Deleting or renaming files, dependency changes, non-Python languages, projects over 200 files or 5 MB in the engineering route | Refused by design. |

---

## 2. Agents

Source: `AGENT_CATALOG` in `aether/orchestration.py` (executed during this audit: 16 entries, 10 implemented, 6 planned) and the agent modules.

| Agent | Responsibility | Depends on | Model use | Enabled by | Status |
|---|---|---|---|---|---|
| Manager | Schedules agents, runs the approval checkpoint, one bounded revision, escalation, records every message. | none | none | always | Implemented |
| Planner | Turns the requirement into a phased plan. | Manager | optional (`AETHER_PLANNER=ollama`) | always | Implemented; model planning experimental |
| Architect | Produces a validated architecture (type, stack, modules, file list). | Planner | yes, with rule fallback | `AETHER_GENERATION=ollama` | Implemented; experimental |
| Developer | Writes files after approval: template copy, model generation, restore of damaged template files; for imported projects applies recipes or model edits to an isolated copy. | Planner, Architect | optional | always | Template path implemented; model paths experimental |
| Reviewer | Static, read-only review. Never writes files. | Developer | none | `AETHER_VERIFICATION` = `review` or `review+test` | Implemented |
| Tester | Discovers and runs the project's tests. Container runner (never run on a real engine) or the opt-in restricted-process runner. Fails closed ("unavailable") with neither. | Developer, Reviewer | none | `review+test` | Implemented; container execution **unverified** |
| Documentation | Markdown report from recorded facts; writes no project file. | Developer, Reviewer, Tester | none | `review` or `review+test` | Implemented |
| Context (service) | Answers `info_request` with a task package; says what is missing. | none | none | answers only when asked | Implemented |
| Memory (service) | Stores only outcomes that completed, had no blocker/major finding, no failing tests. Keyword retrieval. | none | none | answers only when asked | Implemented |
| Safety (service) | Allow / block / escalate a proposed action using existing path, review and sandbox rules. Never executes anything. | none | none | answers only when asked | Implemented |
| Dataset Intelligence, ML Planning, Experimentation, Model Evaluation, Verification, Engineering Report | Names and one-line roles only. | none | none | "not built" | **Planned** |

Only three agents can use a language model (Planner, Architect, Developer). The paper describes seven agents; the catalogue now has ten implemented (section 9).

---

## 3. Architecture and workflow

### Components

* `aether/`: core library (about 14,200 lines of Python at top level), standard library only.
* `aether_api/`: FastAPI service under `/api/v1` (about 5,150 lines). `aether_ui/` and `app.py`: Streamlit.
* `frontend/`: React 19, Vite, TypeScript, TanStack Query (about 10,000 lines including CSS and tests, excluding generated API types).
* Optional: Ollama on this computer (`llama3.2:1b` default; `qwen2.5-coder:3b` opt-in), container runner (never exercised on a real engine).
* Runs are stored under `~/AETHER-projects/<run_id>/` (`context.json`, `events.jsonl`).

### Workflow with the human approval checkpoint

1. **Understand.** The Manager analyses the request, matches or creates a project, decides a route (`build_new`, `analyse`, `engineer` with recipes, `modify` with a model, or refusal).
2. **Plan.** The Planner produces a plan; for imported projects `GET /runs/{id}/engineering` shows the exact files, edits and diff that would result, computed read-only.
3. **Checkpoint A: the person approves or rejects.** The run is `awaiting_approval`. **No project file is written and no model call that changes anything is made before approval.** A rejection ends the run with no files. Approval means "change a copy", never "change my project". A second decision on the same run is refused (409).
4. **Develop.** Template copy, or model generation, or (imported projects) edits applied to an isolated copy of the snapshot.
5. **Review.** The Reviewer re-derives its findings from the files on disk. A blocker or major finding goes back to the Developer once (`MAX_REVISIONS = 1`); only template files can be restored automatically.
6. **Test.** The Tester runs the project's tests. For imported projects it runs them on the unchanged snapshot and on the copy and compares test by test. A new failure triggers one correction.
7. **Report.** Documentation and `build_report` keep apart: implemented, tested, reviewed, promoted, unresolved.
8. **Checkpoint P: promotion (imported projects only), the person's second decision.** `POST /runs/{id}/engineering/promotion` copies reviewed files into `projects/<id>/workspace/` with backups. Refused when: the run is not finished or was cancelled/failed, the review has blocking findings, a test regressed (no acknowledgement can override this), the copy no longer matches what was reviewed, a workspace file changed since the snapshot, or another task of the project is executing. With no passing test it also requires `acknowledge_unverified`. `POST .../rollback` restores the backups and refuses to overwrite a newer edit.

Control signals: Stop (`POST /runs/{id}/cancel`) ends a model call (the socket is shut down), a running test process, and the run (`cancelled`, nothing promotable). One overall deadline covers all model calls of a task.

---

## 4. Test results with dates

All four suites were executed on **2026-12-17** on the current working tree, each run separately. The numbers below are my own recorded results of that session. They were not re-run for this audit.

| Suite | Tool | Result (RUN 2026-12-17) |
|---|---|---|
| Backend | Python 3.11, `unittest discover -s tests -p "test*.py"` | **1776 tests, OK, 6 skipped, 0 failures** (759.9 s). The 6 skips are benchmark tests that do not apply to a task, by design. |
| Frontend components | Vitest | **26 files, 280 tests passed.** |
| Browser | Playwright (`npm run e2e:isolated`, Chrome, isolated ports, scripted stand-in for Ollama) | **70 passed, 14 skipped, 0 failed** (3.7 min). The 14 skipped are screenshot-gated tests. |
| Static: types | `npx tsc -b` | Clean. |
| Static: lint | `npx eslint src e2e playwright.config.ts` | Clean. |
| Held-out set integrity | SHA-256 of `tests/evaluation/heldout_round3.py` | `eb1ae20792dc477e446574428dc8f7cc37a6b6d298cbc3c83f43769c530b52a0`, identical to the frozen value (VERIFIED NOW). |

Two earlier full Playwright runs the same day failed once each in `theme.spec.ts:134` (reads the status chips before the list loaded: a test race). After the test was made to wait, the full run was clean. Those two failing outputs were not preserved as files.

### History of the backend suite (RECORDED, from the development log)

| Date | Backend | Vitest | Playwright (passed / skipped) | Context |
|---|---|---|---|---|
| 2026-12-09 | 1222 OK (456 s) | 193 | 61 / 14 | Master verification mission (the numbers the paper uses) |
| 2026-12-09 | 1245, then 1289 OK | 197, 202, 215 | 61 / 14 (one failure in `theme.spec.ts`, cause not identified at the time) | Communication trace, direct agent collaboration |
| 2026-12-16 | 1702 OK | 276 | 68 / 14 | Post-mission audit, `modify` route |
| 2026-12-16 | 1713 OK | 276 | not run | Generation reliability |
| 2026-12-16 | 1748 OK | 279 | 68 / 14 | Reviewer reliability, cancellation |
| **2026-12-17** | **1776 OK (6 skipped)** | **280** | **70 / 14** | This sprint |

What the tests do **not** show: the container runner has only been tested against a fake engine; the scripted-model tests show the machinery is sound, not that a real model writes good code; Playwright uses a scripted Ollama stand-in, not a real model.

---

## 5. Real end-to-end runs

### 5.1 Saved run records in `~/AETHER-projects` (VERIFIED NOW, read from `context.json`)

Nine run folders exist. Run IDs and outcomes of the ones that matter:

| Run ID | Date | Requirement | Route | Outcome |
|---|---|---|---|---|
| `8356558e53c3` | 2026-12-09 | Library REST API (books and members) | Rule plan, template | **completed.** 10 files, 13 messages, Reviewer ok (0 blocker, 0 major, 5 minor), Tester `unavailable` (24 tests found, not run: no sandbox configured), Documentation done. |
| `00680ba36f72` | 2026-12-09 | Expense tracker CLI | Rule plan, model design (15 files) | **failed.** 11 messages. Developer failed twice (time budget), no files written, Reviewer, Tester, Documentation skipped. |
| `cdf09a3e49ec` | 2026-12-09 | Command-line calculator | Template with direct collaboration | **completed.** 23 messages, Memory, Context, Safety agents acted, Reviewer ok (0/0/1 minor), Tester `unavailable`. |
| `02699664a256` | 2026-12-09 | To-do CLI | Template with direct collaboration | **completed.** 13 files, 23 messages, Reviewer ok (0/0/6 minor), Tester `unavailable`. |
| `8979409c0804` | 2026-12-09 | To-do CLI (model design) | `llama3.2:1b` architecture (7 files), generation failed three times (output cut off), **template used as fallback** | **completed, but not clean.** 33 messages. Reviewer: `changes_requested`, 0 blocker, **6 major** (all `architecture-file-missing`), 6 minor. The revision was declined ("none of these findings can be corrected automatically"). Tester `unavailable` (25 tests not run). Memory refused to store the outcome. |
| `5e94a56f42f4`, `c677677d836a`, `9a69f9a89f98` | 2026-11-17 and 2026-12-08 | To-do web application | Template | completed, 13 files each, no message record (earlier version). |
| `b6cd0f7db3ec` | 2026-12-08 | Reading-list app | n/a | cancelled, no files. |

Paper alignment: the paper's Table IV uses `8356558e53c3` and `00680ba36f72`; the stored records match its message counts (13 and 11), outcomes, file counts and the 24 discovered tests.

### 5.2 Runs on imported projects (engineering route)

The runs below used temporary data folders created for the experiment, so **no run ID is stored in `~/AETHER-projects`**. The figures come from the development log and the architecture document (RECORDED).

| Date | Model | Task | Result |
|---|---|---|---|
| 2026-12-16 | `llama3.2:1b` | A tiny rounding fix | Failed: malformed, then truncated answer; 227 s; AETHER refused; nothing changed. |
| 2026-12-16 | `qwen2.5-coder:3b` | One-line bug fix with a failing test | **Completed and promotable.** One correction, final copy passed all 7 tests, 99 s. |
| 2026-12-16 | `qwen2.5-coder:3b` | Three-file bulk-discount feature | **Failed.** Edited the wrong function with an undefined name and wrote an invalid test; the Tester caught it; promotion blocked. (The Reviewer of that time missed the undefined name: the rule was added afterwards.) |
| 2026-12-16 | `qwen2.5-coder:3b` | Bulk-discount rerun with the new `undefined-name` rule | **Failed safely.** Rule caught the undefined `quantity` and a test outside its class; two corrections were no-ops; both files reverted; no change; 77 s, 3 calls. |
| 2026-12-16 | `qwen2.5-coder:3b` | New task: shipping fee under 50 across three files | **Failed.** Undefined names caught; later code and test failed the existing test; the correction edited an existing assertion (`test-weakened`, major); promotion blocked; 106 s, 4 calls. |
| 2026-12-16 | `llama3.2:1b` (real server) | Long generation cancelled after 25 s | Cancellation worked: request ended, Ollama log shows the task cancelled after 193 tokens, next request answered in 0.6 s. |

Nothing was promoted in any of these runs. The real model has produced **one** promotable change in the recorded experiments.

---

## 6. Local model evaluation

Hardware (RECORDED in the paper and the log): i5-1235U (10 cores / 12 threads), 15.7 GB RAM (free memory swung between about 0.1 and 4.6 GB during the work), MX550 2 GB (3 of 17 layers offloaded for `llama3.2:1b`), no Docker/Podman. AETHER's memory guard needs about 3.5 GB free before it starts the 3B model.

### 6.1 Project generation, `llama3.2:1b` (stored reports in `docs/model-evaluations/`)

Settings: 4096-token context, 1500-token output limit, 600 s budget per requirement, two attempts per file, one repair round, temperature 0.2. The pass criteria were at least 75% completion, at least 75% model-made designs, median first-attempt acceptance at least 70%, median time at most 1200 s.

| Requirement | Run A seconds (free RAM at start 3.13 GB) | Run B seconds (0.33 GB free at start, test suite running alongside) | Failure |
|---|---|---|---|
| Expense tracker | 938.5 | 941.0 | time budget / time budget |
| Student attendance | 878.9 | 701.9 | time budget (design rejected: `db.sqlite3`) / truncated |
| Inventory CLI | 766.2 | 801.1 | truncated / time budget |
| Notes REST API | 756.7 | 709.8 | time budget / time budget |

**Result: 0 of 4 completed in both runs.** Run B: 24 file outputs, 18 valid (75%), 6.8 to 7.3 tokens/s, lowest free RAM 0.13 GB. Verdict recorded by the harness: "does NOT meet the approval criteria". Run B was contaminated (low memory, test suite running); Run A predates some instrumentation.

### 6.2 Edit-block format, `llama3.2:1b` (`modify` route)

0 of 8 valid edits before and 0 of 4 after clearer instructions. Cause traced to model capability (context, timeout, parser and prompt were ruled out); the parser was deliberately not loosened.

### 6.3 `qwen2.5-coder:3b` (pulled 2026-12-16 with the owner's approval; 1.9 GB, Q4_K_M; opt-in only)

* Same task and prompt, seeds 1 to 8, temperature 0.2, no parser or prompt changes: **8 of 8 valid edit blocks, project tests passed on 8 of 8.** Latency 8 to 38 s once loaded, 223 s for the first call (model load), about 5 tokens/s, 669 prompt tokens, 44 to 195 output tokens.
* Pipeline tasks: **1 of 3 promotable** (the one-line fix); the two multi-file features failed (section 5.2).
* One easy task passing 8 of 8 is not evidence of general capability. Nothing was tuned after seeing results.
* Licence: Qwen Research Licence, **non-commercial / research and evaluation only** (read from the licence shipped with the model). The 3B is the one Qwen2.5-Coder size that is not Apache 2.0.
* Not installed and not approved: `qwen2.5-coder:7b` (Apache 2.0, about 4.7 GB). Estimated speed 3 to 6 tokens/s: an estimate, never measured here.

### 6.4 Task understanding (rules vs rules + `llama3.2:1b`)

Held-out set (102 intent and 20 project-matching prompts, written by the same author as the analyser, run once per mode, never tuned against): rules only 74/102 (73%), hybrid 74/102 (73%), project matching 17/20. The earlier round-2 figure of 38/57 (67%) is on a set that is now development data. These numbers are indicative only. Model alone on development data: 31/57 (54%), median 3.3 s.

### 6.5 Benchmark (`benchmarks/engineering/`)

Eight tasks (simple bug fix, multi-file feature, project understanding, refactor, test-failure diagnosis, incorrect-implementation recovery, Reviewer subtle defects, unsupported requests). The validation suite (20 tests, no model) shows each task is solvable and which seeded wrong answers the pipeline stops. **No real-model baseline exists**: the run on 2026-12-17 was not started because free memory (2.7 to 2.9 GB) was below the 3.5 GB guard, and the guard was not bypassed.

---

## 7. Known limitations, defects found and how they were fixed

### 7.1 Defects found and fixed (RECORDED; those marked * also reproduced and fixed on 2026-12-17)

| Defect | Fix |
|---|---|
| Workspace allowed Windows device names, invisible/bidirectional characters, very long paths, `.git`; restricted-call list lacked `importlib`, `builtins`, `pickle`, `marshal`, `compile()`; small context could leave no room for a prompt | Fixed with a dedicated test each, before the paper's evaluation. |
| A Reviewer issue stayed open after the revision fixed it | `settle_issues`; test added. |
| Orchestrator: clicking the auto-followed agent deselected it | Fixed in the graph/page; test added. |
| Backend test flake (`run_busy`): the run is saved as completed slightly before its lock is released | Test synchronisation fixed; no product change. |
| Three different definitions of "direct message" (5, 7 and 9 for the same run) | One definition (the backend `direct` flag). |
| An unanswered request survived a crash as "sent" | `settle_interrupted` / `settle_orphans`. |
| Unrestricted project test runner | Audit-hook guard plus Windows job object (still **not** a security boundary). |
| Promotion of a newly created file crashed; later tasks started from the old snapshot; Reviewer understood only the three recipes; a test regression only blocked | All fixed with tests. |
| A truncated model answer was discarded; prompt not sized to the model; long malformed answers were fed back on retry | Truncation kept for diagnostics only (never applied); `fit_prompt`; malformed answers not fed back. |
| No undefined-name check (the 3B model's main failure) | `aether/namecheck.py` and Reviewer rule `undefined-name`; zero findings on the repository's 172 files. |
| No way to stop a model call; no overall model deadline | `runcontrol.py`, cancel endpoint, Stop button, `AETHER_MODEL_DEADLINE`. |
| * A run that failed (agent crash) was shown as "a plan" or as promotable although the server refused promotion | New view phase `failed` with the reason; refused runs keep their own phase. 4 tests. |
| * Stop was ignored while the project's tests ran; the run ended `completed` | The test process is killed, the result and copy discarded, the run ends `cancelled`; a cancelled run is never offered for promotion. 4 tests; the old behaviour was reproduced first. |
| * `theme.spec.ts` race (failed 2 of 3 full runs) | The test waits for the first status chip; assertions unchanged. |

### 7.2 Known limitations and unverified items

1. **No container boundary.** The container runner has never run on a real engine (the self-test has never passed on real hardware). The restricted-process runner is not a sandbox.
2. **A change special-cased to the request's own example passes every automatic check**; only hidden acceptance tests catch it. A person has to read the diff.
3. **Promotion is possible with an acknowledgement when the targeted failing test still fails** (as long as nothing regressed).
4. **Edit parser strictness** (deliberate, not relaxed): rejects `**FILE: path**`, a bare path line and a `### path` header; a SEARCH/REPLACE body containing a line of 5 to 9 `=` characters (RST/Markdown underline) is cut at that line.
5. The name check is Python only and finds undefined names, not wrong ones. The Reviewer is rule-based: no semantic judgement.
6. Revision is one cycle; only template files are corrected automatically.
7. Feature detection and task understanding are keyword and rule based; a held-out accuracy of 73% means roughly one prompt in four is misread (a wrong reading cannot start work on its own: it produces a question or a refusal).
8. Agents run one at a time; jobs are held in memory; one user, one computer; concurrency tested on Windows only; POSIX limits untested.
9. Memory retrieval is keyword overlap.
10. **Real-model capability is narrow and thin:** one promotable real-model change in the recorded experiments; no benchmark baseline yet.
11. A run's saved `context.json` can grow large (the message record of run `8979409c0804` is 21 KB of JSON inside the notes); not measured as a problem.
12. Raw test output is not retained for any suite.

---

## 8. Revision and uncommitted changes

**VERIFIED NOW (read from `.git`, no Git command run):**

| Item | Value |
|---|---|
| Branch | `feature/aether-ui-redesign` |
| HEAD | `6101fec5fc78687214be1af3246f02973806f4e1` |
| Subject | "Build agent collaboration and Orchestrator communication experience" |
| Commit time | 2026-12-09 21:16:07 +0530 |
| `main` | `aa3167192efc59d5530a0ea8bd90755ae81d18d0` |
| Other local branches | `feature/aether-2-mission-1` (`c4ecd36`), `-mission-2` (`188ed8f`), `aether-extended-work` (`6cae5af`), `aether-overnight-completion` (`e790c4e`), `aether-overnight-mission-3` (`56c756b`) |
| `.git/index` last written | 2026-12-09 21:16, the same minute as HEAD |

**Uncommitted changes: yes, a large amount.** I cannot give the exact `git status` without running Git. Evidence:

* The status snapshot given to me at the start of the session listed about 49 modified tracked files and a long list of untracked ones (the snapshot itself was truncated).
* Without Git I compared file modification times to the HEAD commit time (excluding `node_modules`, `.git`, caches and build output): **236 files were modified after the HEAD commit**: `benchmarks` 97, `frontend` 41, `tests` 40, `aether` 27, `aether_api` 18, project root 7, `docs` 2, `aether_ui` 1, plus 3 tool-settings files. This is a lower-confidence method than `git status` (an untouched file that was rewritten counts; the count is not the number of differing files).
* Nothing has been committed since 2026-12-09. Everything from Missions 2.6 to 2.9.2 (task understanding, ingestion, projects, rooms, Studio, the engineering route, `modify`, cancellation, undefined-name check), the 2026-12-17 sprint and the benchmark exists **only in the working tree**.

Consequence: every result in this audit after 2026-12-09 refers to a state that no commit captures, and a lost folder would lose eight days of work. Committing (your action) is the single most useful thing for reproducibility. The IEEE paper already says that its evaluated state has no matching commit.

---

## 9. IEEE paper: statements that may now be inaccurate or outdated

Paper audited (read only, not modified): `AETHER_IEEE_Clean_Review (1).docx`, the newest paper file in Downloads (2026-12-16 23:36). Older copies (Final, Refined, Mentor Review and others) were not compared; they may differ.

The paper states clearly that it describes the version of 2026-12-09, and several of its limitations already point to later work. The items below are the ones that are wrong or misleading **if read as a description of the system today**, or that a reviewer who looks at the repository could challenge.

### 9.1 Outdated claims

| Paper statement | Current state |
|---|---|
| "a Manager agent and six specialised agents"; "seven-agent" throughout (abstract, I, III-A, V, VI) | The catalogue has **10 implemented agents** (adds Context, Memory, Safety). The paper's conclusion acknowledges them as later work, but the abstract, Fig. 1 and Table I do not. |
| III-B: "Agents do not directly modify the shared context or communicate with one another." III-D: "all communication ... is handled through the Manager." Introduction: "only the Manager delegates work" | Since Mission 2, agents communicate directly through a policy-restricted bus (`aether/bus.py`). III-D is scoped "in the evaluated version"; III-B and Section II-A are present tense and now wrong. |
| III-D: "ten message types" | `KINDS` now has **19**. |
| Introduction and III-E/Fig. 2: "generated code is never executed on the host computer"; V-D: static checks are "acceptable only because generated code is never executed on the host" | With `AETHER_ENGINEERING_TESTS=restricted-process` an imported project's tests, including model-written code, **do run in a separate process on the host** (audit hook and job object, not a sandbox). The default remains "unavailable", but the absolute claim no longer holds. This is the most important correction. |
| V-D: "AETHER has not yet performed functional testing on any generated project" | Project tests have really been executed (restricted-process runner) in the engineering route, e.g. a promotable one-line fix whose copy passed 7 of 7 tests. Generated-from-template projects still have not been tested in a container, so a narrower statement is accurate. |
| IV-C, VI: "Qwen2.5-Coder 3B ... has not yet been evaluated"; future work "will be evaluated" | Pulled 2026-12-16 and evaluated: 8/8 valid edit blocks on one task, 1 of 3 realistic pipeline tasks promotable. Licence is non-commercial research. |
| IV-E: "The API provides 17 endpoints, with four ... data-modifying operations" | **33 operations: 22 GET and 11 writes** (9 POST, 1 PUT, 1 DELETE). Includes cancel, import, promotion, rollback, messages, verification setting. |
| IV-E: "The React interface has nine pages" | **11 routes** (including the full-screen Studio). |
| Table II code sizes (core 5,295; API 3,296; Streamlit 1,569; backend tests 16,672 lines) | Current counts, not strictly comparable (the paper's method is not stated): `aether/*.py` 14,212, `aether_api` 5,150, `aether_ui` 1,008, `tests/*.py` 24,166 (82 test files), frontend source about 10,082 including CSS and tests. |
| Table III: backend 1,222, Vitest 193, Playwright 61/14 | Current: **1,776 (6 skipped), 280, 70/14.** The paper's own note says the figures belong to 2026-12-09. |
| III-E / V-B: only one human checkpoint (approval before files) | A **second human decision** exists for imported projects: promotion (with rollback). The paper never mentions it. |
| Scope statements (Introduction, III-A): AETHER generates projects | AETHER now also reads existing projects, answers questions, applies recipes and (with a model) modifies them in an isolated copy, with Stop, deadline and an independent Reviewer. None of this is in the paper. |
| IV-D: the Reviewer's list of checks | Missing `undefined-name`, `test-weakened`, stub detection against a snapshot, scope and size checks of the engineering Reviewer. |
| VI: "The Manager, Planner, template-based Developer, Reviewer and Documentation agents have been implemented and tested through an actual execution." | Still true and now stronger. Note: Tester and container remain unverified. |
| V-C model table is described as the model evaluation | Still accurate for the generation task, but it is now only one of three evaluations (generation 0/4, edit blocks 0/8 for 1B and 8/8 for 3B, task understanding 73%). |

### 9.2 Statements that remain accurate (re-checked)

* Saved runs `8356558e53c3` and `00680ba36f72`: message counts, outcomes, Reviewer result (0/0/5), 24 tests found and not run, 15-file design, skipped agents: **match the stored records**.
* Model Run A and Run B second counts, free-memory notes, 0 of 4 completion: match `docs/model-evaluations/`.
* The Tester has never run in a real container; no Docker or Podman on the machine (re-checked now).
* ML agents are roadmap entries only; none is built.
* The revision statement: "no commit corresponds exactly to the evaluated version" and "later committed ... in revision 6101fec" is consistent with `.git` (HEAD `6101fec`, 2026-12-09 21:16).
* Human approval before any file is written; one revision cycle; sequential execution; localhost-only API with a 16 KiB body limit.

### 9.3 Claims I could not confirm

* "28 robustness tests", the 24-discovered-tests wording beyond the stored record, and the 12-step rule plan of the failed run: not re-derived.
* The reference list (DOIs and venues): not checked.
* "Concurrency was tested on Windows only" and "a maximum of two concurrent jobs": not re-verified.

---

## 10. Summary

| Question | Short answer |
|---|---|
| What works with evidence? | The orchestration, approval, messaging, review, cancellation, promotion and rollback machinery (1776 backend, 280 frontend, 70 browser tests, all passing on 2026-12-17), and template-based project generation in real runs. |
| What does not yet have evidence? | Container test execution; a real model that completes realistic multi-file changes (1 of 3 promotable with the best available local model); the benchmark with a real model. |
| What is only planned? | The six ML agents (names only) and everything listed in section 1, "Planned". |
| Biggest risks | Nothing committed since 2026-12-09; the paper's "never executed on the host" claim; paper counts (agents, endpoints, pages, tests, message types) outdated. |
| Most useful next action | Commit the working tree (you do this), then correct the paper's host-execution claim and counts, then run the benchmark baseline with free RAM above 3.5 GB. |
