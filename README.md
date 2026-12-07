# AETHER

**AI-Enabled Team for Hierarchical Engineering and Reasoning**: a multi-agent software engineering assistant, built as a final-year project.

You describe the software you want. A **Manager** agent analyses the requirement, a **Planner** turns it into a phased development plan, you **review and approve** that plan at a checkpoint, and only then does a **Developer** agent write a tested project template into its own folder.

Everything runs on your computer. No API keys, paid services or cloud models are used.

## Problem and motivation

Turning an idea such as "a to-do website where users can log in" into working software starts with the same steps every time: understand what is asked, break it into phases, and decide what to build. Large language models can write code, but their output is hard to trust: it is not reproducible, it is rarely checked, and the person using it often cannot see what was decided or why.

AETHER explores a more controlled alternative. Work is split between small, specialised agents, every decision is recorded, a human approves the plan before anything is written, and the code that is produced comes from templates that were written and tested in advance rather than from a model.

## Objectives

- Show a multi-agent workflow (Manager, Planner, Developer) that turns a plain-language requirement into a phased plan.
- Keep a human in control through an explicit approval checkpoint before any file is created.
- Record what really happened (events, approvals, fallbacks, failures) instead of presenting an optimistic summary.
- Run entirely on one computer, with no accounts, API keys or paid services.
- Keep the core usable without a user interface, so the same logic serves the command line, the web interface and the web API.

## Architecture and workflow

```
Requirement ──► Manager ──► Planner ──► Plan ──► Checkpoint A (you approve or reject) ──► Developer ──► Project files
                  │            │                                                             │
                  └────────────┴──────────── every step is recorded in the run's activity log ┘
```

1. **Manager** cleans up the requirement, detects the features it mentions (login, data storage, web pages, API) from keywords, and builds a `TaskBrief`.
2. **Planner** turns the brief into a phased plan. The rule-based planner is the default; the optional local AI planner falls back to it automatically if anything goes wrong.
3. **Checkpoint A** pauses the run. Nothing is written until you approve; rejecting ends the run with no files.
4. **Developer** chooses a template conservatively, copies it into a separate run folder and records a SHA-256 checksum for each file.

Agents never change the shared context directly: they return results, and the Manager applies and records them. Each run is saved as `context.json` plus an `events.jsonl` activity log.

## Technologies used

| Area | Technology |
|---|---|
| Language | Python 3.10 or newer (developed with 3.11) |
| Core library, command line, generated projects | Python standard library only |
| Web interface | [Streamlit](https://streamlit.io) 1.57 or newer |
| Web API | [FastAPI](https://fastapi.tiangolo.com) with Pydantic and Starlette, served by [Uvicorn](https://www.uvicorn.org); [httpx](https://www.python-httpx.org) for the API tests |
| Experimental local AI planner | [Ollama](https://ollama.com) with the `llama3.2:1b` model (optional) |
| Tests | Python `unittest`, Streamlit `AppTest` |
| Generated project data | SQLite, in the to-do and library templates only |

## Status at a glance

| Agent | Status | How it works today |
|---|---|---|
| Manager | Implemented | Rule-based. Cleans up the requirement, detects features by keyword (login, data storage, web pages, API), coordinates the other agents and records every step |
| Planner | Implemented | Rule-based by default. An optional, experimental planner uses a small local AI model (see below) |
| Architect | Implemented, experimental | Designs the file layout and modules for a requirement no template fits (local model, with a rule-based fallback); you review the design before approving |
| Developer | Implemented | By default copies one of three tested project templates after you approve the plan. Optionally (experimental) a local code model writes every file; each file is validated before anything is written, and a tested template is the fallback. Generated code is never run |
| Reviewer | Planned (design only) | `docs/MISSION_3_DESIGN.md` |
| Tester | Planned (design only) | Needs an isolated execution environment first; `docs/MISSION_3_DESIGN.md` |
| Documentation | Not built yet | The generated project's README is produced by the Developer |

### Capability status

| Capability | Status | Evidence |
|---|---|---|
| Rule-based planning, approval checkpoints, saved runs, history | Implemented | Automated tests |
| Three tested project templates | Implemented | Automated tests (static checks; the generated code is not run) |
| FastAPI web API with background jobs, security checks | Implemented | Automated tests, real-server tests |
| React web interface | Implemented | 80 component tests; Playwright specs exist (see the testing section for what was run) |
| Local-AI planner (Ollama) | Experimental | Mock-model tests; small model, limited quality |
| Architect + local-AI code generation with validation and template fallback | Experimental | Scripted-model tests end to end; with the real baseline model (`llama3.2:1b`) the evaluation did **not** complete any of the four test requirements on this hardware (`AETHER_MISSION_2_REPORT.md`) |
| `qwen2.5-coder:3b` as code model | Candidate, not downloaded, not evaluated | `docs/MODEL_LICENSES.md` |
| Reviewer and Tester agents, sandboxed execution, repair loop | Planned | `docs/MISSION_3_DESIGN.md` |
| Machine-learning and hybrid engineering modes | Planned (proposal) | `docs/THREE_MODE_ARCHITECTURE.md` |

## Features

- **Requirement → plan.** A phased plan (Requirements, Design, Setup, Implementation, Testing, Documentation). With the rule-based planner, each step is tagged with the rule that added it.
- **Checkpoint A (human approval).** The run pauses before any file is written. You see the template that would be used, how well it fits, and which file carries out which plan step, then approve or reject. A run can be decided only once: if it was already decided in another browser window or program, the web interface shows a warning and the run's current state instead of deciding it a second time.
- **Conservative template selection.** A template is chosen only when the requirement names its project type (for example "to-do", "library" or "calculator") and the template supports at least as many of the requested features as it lacks. Ambiguous requirements and poor fits are not built automatically. You can still force a template through an explicit, acknowledged override, which is recorded in the activity log.
- **Generated project files.** Written to a separate folder outside AETHER, each with a SHA-256 checksum and the plan steps it covers. The file viewer warns if a file changed on disk afterwards.
- **Honest activity log.** Every status shown comes from what really happened in the run, including approvals, fallbacks and failures.
- **Run history.** The last 25 successful runs, saved on this computer and reopened without re-running anything.
- **Download the plan** as Markdown.
- **Web interface** (Streamlit) with dark and light themes, a workflow progress indicator and a layout that works on phones; plus a **command-line** planner.

### Project templates

| Template | What it is | Supports |
|---|---|---|
| Command-line calculator | Python CLI: add, subtract, multiply and divide, from arguments or an interactive prompt | Core only |
| To-do web app | Python standard-library web server with SQLite: register and log in (salted PBKDF2 password hashes), then add, complete and delete your own tasks | Login, data storage, web pages |
| Library management REST API | Python standard-library JSON API with SQLite: books, members and loans, with validation and availability checks | Data storage, API |

Templates use only Python's standard library, so a generated project runs without installing anything. Each one includes its own `unittest` suite and a README, and its servers listen on `127.0.0.1:8000` only.

## Requirements

- Python **3.10 or newer** (developed with 3.11)
- Web interface: Streamlit 1.57 or newer (installed from `requirements.txt`)
- Command line: nothing beyond Python

## Setup

```bash
git clone https://github.com/krithickvivek/AETHER.git AETHER
cd AETHER
python -m venv .venv
```

Activate the virtual environment (`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on macOS and Linux), then:

```bash
python -m pip install -r requirements.txt
```

## Run the web app

```bash
python -m streamlit run app.py
```

Your browser opens at http://localhost:8501. Press `Ctrl+C` in the terminal to stop.

- **Workspace:** pick an example or describe your own software, then select **Generate plan**. Review the plan at **Checkpoint A**, then **Approve and generate files** or **Reject plan**. Generated files appear in the same place, with a file viewer. *Under the hood* shows the agent activity log, the Manager → Planner handoff and the exact `TaskBrief`.
- **History:** reopen or clear saved runs.
- **About:** what the prototype does and does not do.

The app follows your computer's light or dark setting. You can switch in the app menu (⋮ → Settings), and the choice is remembered in your browser.

## Run the command-line planner

```bash
python main.py "Build a to-do website where users can log in and save tasks"
```

Or run `python main.py` and type the requirement when asked. The command line prints the plan only; generating files needs the web app's approval checkpoint.

## Web API

AETHER also has a small web API (FastAPI) that serves the React interface (next section) and shows saved runs, history and generated files. Apart from three `POST` endpoints (start planning, approve, reject) and `DELETE /history` it is **read-only**. The Streamlit app does not depend on it, and both can be used on the same data at the same time (see "Using the web app and the API together" below).

```bash
python -m pip install -r requirements-api.txt    # FastAPI, Uvicorn and httpx (httpx is used by the tests)
python -m aether_api                              # then open http://127.0.0.1:8765/api/v1/health
```

- It listens only on `127.0.0.1`, port 8765 (`--port` changes the port; there is no option to change the address). Requests whose `Host` or `Origin` is not localhost are refused, and there is no CORS.
- `python -m aether_api --dev` also accepts the Vite development server (`localhost:5173`), for the React interface.
- `python -m aether_api --dump-openapi` prints the OpenAPI document (used later to generate TypeScript types).
- `python -m aether_api --read-only` (or `AETHER_API_READ_ONLY=1`) refuses every write: each `POST` then answers `405 writes_disabled` and nothing is created. `GET /health` reports `writes_enabled`.
- It reads and writes the same data as the Streamlit app (`AETHER_RUNS_DIR`, `AETHER_HISTORY_FILE`).
- Endpoints under `/api/v1`, all `GET` except the first four: `POST runs`, `POST runs/{run_id}/approve`, `POST runs/{run_id}/reject`, `DELETE history`, `health`, `config`, `planners/ollama/status`, `history`, `history/{entry_id}`, `runs/{run_id}`, `runs/{run_id}/checkpoint`, `runs/{run_id}/files`, `runs/{run_id}/files/content?path=...`, `runs/{run_id}/plan.md` and `jobs/{job_id}`.
- `POST /runs` takes `{"requirement": "...", "planner": "rule" | "ollama"}` (`planner` is optional; the requirement is 1 to 2000 characters after trimming) as `application/json` of at most 16 KiB, with an allowed `Origin` header (for example `-H "Origin: http://localhost:8765"` with curl). It starts the Manager and Planner on a background job and answers `202` with `job_id`, `status_url`, and `run_id` as soon as the run has been saved (before planning finishes; `null` if that takes longer than about two seconds, in which case `GET /jobs/{job_id}` shows it later). The run stops at Checkpoint A: nothing is approved and no project files are written. At most two jobs run at once (`429 too_many_jobs`) and one with the local AI planner (`429 planner_busy`). An optional `Idempotency-Key` header makes a repeated request return the same job.
- `POST /runs/{run_id}/approve` (body, all optional: `{"note": "...", "override": "<template key>", "acknowledged": true}`; `override` needs `acknowledged: true` and is only for a run whose template did not fit on its own) records the approval and starts the Developer on a background job, answering `202` with the run, the job (`job.status_url` to poll) and `instance_id`. The run is locked from the moment the decision is checked until the Developer has finished, so a second window, the Streamlit app or another API call cannot decide it meanwhile. The answer waits at most five seconds for the approval to be saved; on a very slow disk it can come back before that, with the run still showing no approval (`approval_pending_resume: false`) and `active_job` set, and `GET /jobs/{job_id}` then tells how it ended. If the server stops before the Developer finishes, the run shows `approval_pending_resume: true` and approving again resumes it (the approval is never recorded twice). It accepts an optional `Idempotency-Key` header.
- `POST /runs/{run_id}/reject` (body, optional: `{"note": "..."}`) records the rejection and cancels the run at once (`200` with the run); nothing is generated and no job is used. A run that was already decided answers `409 not_waiting_for_approval` with the existing decision, and its first decision and note are kept.
- Both decisions answer `409 run_busy` while another operation holds the run (a job, or another window deciding) and `404`/`422 run_unreadable` for an unknown or damaged run. Approve also answers `422 no_template_fits` when no template clearly fits and no acknowledged override is given, and `429 too_many_jobs` or `503 shutting_down` when the server cannot take another job; nothing is recorded in those cases. `GET /runs/{run_id}` now also shows `active_job`, `approval_pending_resume` and `stale`.
- `jobs/{job_id}` reports the status of a background job from an in-memory job registry. Jobs are not kept across a server restart (`404 job_not_found`).
- `DELETE /history` empties the list of saved plans, exactly like the History page's "Delete all", under the history lock. It answers `204` with no body (`503 history_busy` or `503 storage_unavailable` if it cannot). Runs and generated projects are not touched. It needs an allowed `Origin` header and no body; with `--read-only` it answers `405 writes_disabled`.
- The OpenAPI description is served at `/api/v1/openapi.json` while the API is running. FastAPI's `/docs` page is switched off on purpose, because it loads scripts from a CDN and this API stays offline.
- Errors always look like `{"error": {"code": "...", "message": "...", "details": ...}}`. Paths in responses are short `~/...` forms, never absolute.
- Tests: `python -m unittest discover -s tests -p "test_api_*.py" -v`. They need the packages above and **fail (they never skip)** if those are missing.

## React interface (frontend/)

A second web interface (React, Vite, TypeScript, TanStack Query) talks to the web API only; it never touches the files itself. Streamlit stays supported. Needs Node 20.19 or newer (Vite 8; developed on Node 24).

```bash
cd frontend
npm install                  # once
```

**Start everything with one command** (Windows PowerShell 5.1 or newer, from the project folder):

```powershell
.\scripts\dev.ps1            # then open http://localhost:5173/
```

It starts the API (`python -m aether_api --dev`) and the Vite dev server, waits until both answer, checks that the dashboard reaches the backend through the Vite proxy, prints the URLs and keeps running; **Ctrl+C** stops what it started.
- **Reuse, never duplicate:** a service that already answers on its port is reused. A port held by something that is not AETHER (or an AETHER API started without `--dev`) is reported and nothing is started.
- **Ownership:** it records every process it starts (with its start time) in `.aether/dev-<api port>-<ui port>.json` and ends only those process trees. It never stops a service you started yourself.
- **Options:** `-Check` (report only, starts nothing), `-Stop` (end processes a crashed earlier run left behind), `-ReadOnly`, `-Streamlit` (also start the legacy interface on 8501), `-ApiPort`, `-UiPort`, `-StartupTimeoutSec`. Logs: `.aether/logs/`.
- **Exit codes:** 0 stopped normally, 1 a service failed, 2 could not start (missing tool, busy port, already supervised), 3 not ready in time. It installs nothing; if Python packages or `frontend/node_modules` are missing it tells you which command to run.
- If PowerShell blocks the script: `powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1`.
- The manual way still works: terminal 1 `python -m aether_api --dev`, terminal 2 `cd frontend; npm run dev`. Recent Vite versions refuse a second dev server for the same project (they report the first one's PID), so do not mix the manual way with a second copy.

- The browser only talks to the Vite server. Vite forwards every `/api` request to the API (default `http://127.0.0.1:8765`; set `AETHER_API_TARGET` to change it, `AETHER_UI_PORT` to change port 5173). Because the API checks the `Origin` header, start it with `--dev`; without it the page shows a message telling you so.
- Without hot reload: `npm run build` then `npm run preview` (same port and proxy). The API itself does not serve the built files.
- Checks: `npm test` (Vitest + Testing Library on jsdom with a mocked API, so no browser and no running API), `npm run lint`, and `npm run build` (this also type-checks). `npm run types` regenerates `src/api/schema.d.ts` from `openapi.json`; refresh that file with `python -m aether_api --dump-openapi > frontend/openapi.json` after changing the API (a test in `tests/` fails if they drift).
- `npm run e2e` runs the Playwright tests (11 tests in real Google Chrome against a real API and the Vite server, using throw-away data in `%TEMP%\aether-e2e-data`; no mocked responses). Stop your own dev servers on ports 8765 and 5173 first. `AETHER_SCREENSHOTS=1 npm run e2e -- screenshots` regenerates `docs/screenshots/`. See `docs/demo-guide.md` section 6.
- Pages: Dashboard, Planning (new requirement), Approvals (approve, reject, override), Execution, Orchestrator (agent activity), Files, History, Settings. A step-by-step walkthrough is in `docs/demo-guide.md`.

The interface has a Light, Dark (true black) and System theme, chosen in Settings, built on shared semantic colour tokens and a hybrid status system: see `docs/UI_DESIGN_SYSTEM.md` and the screenshots in `docs/screenshots/aether-2-refinement/` (earlier baseline: `docs/screenshots/themes/`).

## Using the web app and the API together

Both can run at the same time on the same data (the same `AETHER_RUNS_DIR` and `AETHER_HISTORY_FILE`); to start both on this computer, open two terminals in the project folder (with the virtual environment active):

```bash
python -m streamlit run app.py        # terminal 1: http://localhost:8501
python -m aether_api                  # terminal 2: http://127.0.0.1:8765/api/v1/health  (add --read-only to refuse writes)
```

**What is guaranteed** (this is the release gate G1, covered by `tests/test_g1_integration.py`): a plan can be decided only once, whichever of the web app or the API decides it. The decision takes a per-run file lock, reloads the run from disk and checks it again under the lock, so two windows, the web app and the API, or two API calls cannot both approve, both reject, or approve and reject the same run. A stale browser window shows a warning and the run's current state instead of overwriting a newer decision. The lock is held until the Developer has finished writing the files, is released if the program dies, and different runs never wait for each other. Reading is never blocked.

**Limits:** run only one API server at a time (its job limits and job list live in that process); the locks are advisory, so they only protect programs that use AETHER's own code (editing the files by hand is not protected); it was tested on Windows only (the Linux/macOS lock path is the same code but has not been run); and, as everywhere in AETHER, it is meant for one person on one computer.

## Where data is stored

| What | Where | Notes |
|---|---|---|
| Run history | `.aether/history.json` in the project folder | Ignored by git. Clear it on the History page, or delete the file. Saving is atomic and locked, so several programs can use it at once; the empty `history.json.lock` beside it is only a lock file and is safe to delete when AETHER is not running |
| Runs and generated projects | `~/AETHER-projects/<run id>/` (`context.json`, `events.jsonl`, `workspace/`) | Always outside AETHER's own folder; AETHER refuses to store runs inside it |

To run a generated project, open its `workspace` folder and follow its README, for example `python calculator.py 12 + 30` or `python server.py`, and `python -m unittest discover -v` for its tests.

## Configuration

All settings are optional environment variables.

| Variable | Default | Purpose |
|---|---|---|
| `AETHER_PLANNER` | `rule` | `rule` for the rule-based planner, `ollama` for the experimental local AI planner. In the web app this sets the default choice |
| `AETHER_RUNS_DIR` | `~/AETHER-projects` | Where runs and generated projects are saved (must be outside the AETHER folder) |
| `AETHER_HISTORY_FILE` | `.aether/history.json` | Where run history is saved (the tests use a temporary file) |

`.streamlit/config.toml` keeps the server on `localhost`, turns off Streamlit's usage statistics and defines the two themes.

## Experimental local AI planner (off by default)

AETHER can ask a small language model running **on your computer** to write the plan, using [Ollama](https://ollama.com) with the `llama3.2:1b` model. AETHER refuses any Ollama address other than `localhost`, and any other model.

**One-time setup** (Windows example):

```bash
winget install --id Ollama.Ollama --exact
ollama pull llama3.2:1b
```

**Turn it on:** in the web app, choose **Local AI: llama3.2:1b (experimental)** under *Planner*. On the command line, set `AETHER_PLANNER=ollama` (PowerShell: `$env:AETHER_PLANNER = "ollama"`).

**What to expect**

- A plan usually takes one to a few minutes and briefly uses about 2 GB of RAM. The model is unloaded straight after each plan.
- Every AI plan is checked against the size of the project: only known phases; no vague, repeated or reworded steps; a sensible balance between phases; and an Implementation step that actually builds each detected feature. The model's answer is capped at 900 tokens, so a repetitive answer is rejected quickly.
- **Automatic fallback:** if Ollama is not running, the model is missing, the answer takes longer than 5 minutes, is cut off, or fails the checks, AETHER uses the rule-based planner instead and shows the reason.
- AI-written steps are labelled *Local AI*. A small model can produce plans that pass the checks but are still incomplete or wrong, so review them before relying on them.

## AETHER 2.0: general-purpose generation (experimental, off by default)

Templates stay the default and the reliable path. In addition, a requirement that no template fits can be **designed by an
Architect and generated by a local code model**, through the same web app and API, with the same approval checkpoint.

**In the web app**

1. *Planning*: under **How should the project be built?** choose **Design and generate with local AI (experimental)**.
   (The default, *Tested template*, is exactly the old behaviour and never contacts a model for code.)
2. *Approvals*: review the Architect's design (stack, modules, data, endpoints, the full file list with purposes,
   decisions). Choose **Tested template** or **Generate with local AI**, then approve or reject. Nothing is written before you approve.
3. *Execution*: per-file progress while the model writes ("Writing app/core.py (2 of 6)"), then the validation result:
   files checked, cross-file imports, rejected attempts and why, model, speed.
4. *Files*: browse the generated files, including the generated `README.md` (the project's documentation).

**Safety properties (unchanged and tested):** every file is checked (syntax, forbidden calls, imports that must resolve)
and **nothing is written unless the whole project passes** (validate-before-write); the plan is approved by a person before
anything is generated; approval is recorded once and a crashed approval resumes rather than approving twice; generated code
is **never run** on this computer; the model is local only (`localhost`) and only registered models can be used.

**Fallback.** If generation fails and a tested template clearly fits, that template is built instead and the run says so
(*Generation failed, so a tested template was built instead*, with the reasons). If no template fits, the run fails and
no files are written.

**Models.** Each role has its own registry (`aether/model_registry.py`): `planner` and `code`. `llama3.2:1b` is the baseline
for both. `qwen2.5-coder:3b` is registered as a **candidate for the code role only**: it is *not* downloaded, *not* the
default, and becomes eligible only after it passes the evaluation criteria (below) and the registry is edited. Qwen2.5-Coder
7B is deliberately not registered. Licenses and terms: `docs/MODEL_LICENSES.md`. The **Settings** page lists the registered
models, whether each is downloaded, free memory and whether the code model is ready.

| Variable | Default | Purpose |
|---|---|---|
| `AETHER_CODE_MODEL` | the role's baseline | A model registered for the code role (for example `qwen2.5-coder:3b` after you have pulled it). Anything else is refused |
| `AETHER_CODE_NUM_CTX`, `_MAX_OUTPUT`, `_TIMEOUT`, `_IDLE_TIMEOUT` | from the registry | Context window (1024 to 32768), answer limit, whole-answer and silence timeouts. Range-checked; the planner has the same with `AETHER_PLANNER_*` |
| `AETHER_OLLAMA_URL` | `http://localhost:11434` | Used by the code role only (the planner keeps its fixed address). Must stay on this computer |
| `AETHER_SKIP_RAM_CHECK` | off | `1` disables the free-memory check (not recommended) |

**Resource guards.** Before a model is used AETHER checks that Ollama is running, that the model is downloaded (the error
says `ollama pull <model>`; AETHER never downloads anything), and that enough memory is free (Windows `GlobalMemoryStatusEx`
through `ctypes`, no extra package; skipped when Ollama already holds the model). Each prompt is kept inside the model's
context window (relevant files in full, other files as signatures only) and refused, not truncated, if it cannot fit.

**Evaluating a model.** `python scripts/eval_models.py --model <tag>` runs four fixed requirements through the real
Architect and generator and writes JSON and Markdown to `docs/model-evaluations/`: completion, whether the model (not the
fallback) produced the architecture, first-attempt acceptance, retries, time and tokens/s, judged against explicit
criteria (`aether/evaluation.py`). A model that is not downloaded is recorded as *not run*; a run stopped by lack of memory
is *inconclusive*, never a failure of the model. "Complete" means static validation passed, not that the code works.

**Honest status.** The mechanism is tested end to end with a scripted model (backend, API over HTTP, React). With the real
baseline model the results are in `AETHER_MISSION_2_REPORT.md`; `llama3.2:1b` is not a capable code generator, and
`qwen2.5-coder:3b` has not been run. Design notes: `docs/AETHER_2_ARCHITECTURE_AUDIT.md`, `docs/AETHER_2_AGENT_CONTRACTS.md`.

## Run the tests

```bash
python -m unittest discover -s tests -v
```

The suite has 1057 tests (many in `test_api_*.py` for the web API, and `test_g1_integration.py`, which also starts real API servers on free local ports; both need `requirements-api.txt`) and takes about nine minutes on the development machine (last full run: 521 seconds, all passing).

- The React interface has its own suite (`cd frontend && npm test`, 80 tests, run without a browser; see the React section), plus real-browser Playwright tests. `npm run e2e` uses the default ports (8765, 5173) and refuses to start if they are busy. **`npm run e2e:isolated`** runs them beside your own servers on other ports (API 18765, UI 15173, fake Ollama 11555) with temporary data and no real model; last run: 18 passed, 1 skipped (the optional screenshot capture), 0 failed. Details and one incident are in `docs/PLAYWRIGHT_MISSION_2_PLAN.md`.
- The web interface is tested without a browser using Streamlit's `AppTest`. Those tests are skipped if Streamlit is not installed.
- Tests use temporary folders for history, runs and generated files, so they never touch your real data.
- Network access is blocked, and the AI planner is tested with mock model answers, so Ollama is never needed.
- Templates are checked statically: they compile, their imports resolve, they contain no dangerous modules, SQL is parameterised and servers bind to localhost only. AETHER never runs generated code.

## Project layout

```
app.py                      Web interface (Streamlit): pages, layout and navigation
main.py                     Command-line entry point (planning only)
requirements.txt            Dependency for the web interface (streamlit)
requirements-api.txt        Dependencies for the web API and its tests (fastapi, uvicorn, httpx)
.streamlit/config.toml      Local-only server, no usage statistics, dark and light themes
LICENSE                     MIT License
AETHER_DEVELOPMENT_LOG.txt  Status of the latest development task

aether/                     Core library (no UI)
  models.py                 Shared data: TaskBrief, PlanStep, Plan
  manager.py                ManagerAgent: pipeline, checkpoints, approve and resume
  feature_detection.py      Keyword rules that decide which features a requirement or plan step mentions
  schema.py                 Schema versions for saved data, with tolerant, validated loading
  agents.py                 Agent interface (AgentResult) and PlannerAgent
  planner.py                Planner interface and RuleBasedPlanner with its step rules
  ollama_planner.py         Experimental OllamaPlanner (local llama3.2:1b) and its output checks
  fallback.py               FallbackPlanner: tries one planner, uses another if it fails, records why
  config.py                 Chooses the planner from AETHER_PLANNER
  context.py                ProjectContext, activity log (AgentEvent), approvals and RunStore
  developer.py              DeveloperAgent: Checkpoint A preview and template generation
  workspace.py              Workspace: the only safe way to write project files (path checks, size limits)
  fileio.py                 Atomic file writes, retrying reads and a cross-process lock (used by history and RunStore)
  runlock.py                Per-run lock (one writer at a time per run) that can be handed from one thread to another; the web interface takes it when you approve or reject a plan
  templates/                The three project templates (*.tmpl) and the template-fit rules

aether_ui/                  Web interface helpers
  workflow.py               Runs the pipeline for the UI; progress indicator state
  history.py                Run history in .aether/history.json
  theme.py                  Styling and small HTML components

aether_api/                 Web API (FastAPI) over the same core: no agent logic; write endpoints POST /runs, approve, reject and DELETE /history
  app.py                    create_app(): routers, security middleware, error handlers
  security.py               Host allow-list and Origin checks (localhost only, no CORS), the read-only gate, Content-Type and 16 KiB body limits for writes
  repository.py             Reads runs, history and files through RunStore / history / Workspace
  presenters.py, schemas.py Response models (the API contract) and the mapping from core objects
  jobs.py                   In-memory registry of background jobs (standard library only)
  observed_store.py         A RunStore that reports when a new run is first saved (how POST /runs learns the run id early)
  planning.py               The background job behind POST /runs: the existing Manager and Planner on an observed store
  decisions.py              Approve (a background job that holds the run lock) and reject, with the run's job state
  routers/                  health, config, history, runs, files, jobs
docs/                       Planning documents (react-frontend-plan.md, phase-3-api-write-architecture.md)

tests/                      Unit and interface tests (built-in unittest); test_api_*.py cover the web API; test_g1_integration.py is the end-to-end and web-app-versus-API concurrency gate (it starts real API server processes on free local ports)
```

## Limitations

- **Feature detection is keyword-based.** The Manager recognises login, data storage, web pages and APIs from fixed keywords; it does not understand requirements the way a person would.
- **Only three project types by template.** A template is copied as it is; only its README mentions your requirement. Other software can be generated by the experimental local code model, but with `llama3.2:1b` on this machine (CPU only, about 7 tokens/second) that route has not produced a complete project in the evaluation.
- **Reviewer and Tester agents are not built.** Generated code is not reviewed, run or tested by AETHER. The static validation (syntax, forbidden calls, imports) is a safety net, not a security boundary; running generated code safely needs an isolated environment that does not exist yet (`docs/MISSION_3_DESIGN.md`).
- **Jobs are held in memory.** After an API restart a running job is forgotten; the run is kept on disk and can be approved again to resume.
- **One local-AI job at a time.** A second planning or generation request while one runs is refused with a "busy" message.
- **The AI planner is experimental** and uses a very small model. The rule-based planner is the default.
- **Designed for one person on one computer.** There are no user accounts, history is shared by everyone using the same installation, generated files are only shown in the browser (there is no download), and the server only accepts connections from this computer. It is not ready to be hosted publicly as it is.

## Future improvements

These are planned or possible next steps, not features that exist today.

- Mission 3: Reviewer and Tester agents, an isolated execution environment, a controlled repair loop (`docs/MISSION_3_DESIGN.md`). Requires the owner's decision on the isolation technology.
- Decide whether a stronger code model (the candidate `qwen2.5-coder:3b`) should be evaluated; nothing is downloaded without that decision.
- Machine-learning and hybrid modes on the same agents (`docs/THREE_MODE_ARCHITECTURE.md`).
- Quality of the generated code, beyond the static checks, has to be measured once code can be run safely.

Already done, listed here because older notes say otherwise: the write API with background jobs (`docs/phase-3-api-write-architecture.md`) and the React interface (`docs/react-frontend-plan.md`).

## Extending AETHER

- **Detect a new feature:** add keywords to `FEATURE_KEYWORDS` in `aether/feature_detection.py`, and steps with the same feature name to `FEATURE_STEPS` in `aether/planner.py`.
- **Add a planner:** subclass `Planner`, implement `create_plan(brief) -> Plan`, add it to `build_planner()` in `aether/config.py`, and wrap it in `FallbackPlanner` to keep the rule-based safety net. The Manager and the data models do not change.
- **Add an agent:** subclass `Agent` in `aether/agents.py` and return an `AgentResult`. Agents never change the shared context directly; the Manager applies their results and records them.

## License and contributions

AETHER is released under the [MIT License](LICENSE). Copyright (c) 2026 Krithick Vivekananda.

It is a student project and is not currently seeking outside contributions. Questions and bug reports are welcome as GitHub issues on the repository. If you fork it, please keep the license notice.
