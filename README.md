# AETHER

**AI-Enabled Team for Hierarchical Engineering and Reasoning**: a multi-agent software engineering assistant, developed as a B.Tech final-year project.

You describe the software you want in plain language. A team of specialised agents analyses the request, plans the work and designs the project. You approve the plan at a checkpoint, and only then are files written. Optional stages review the result, run its tests and report what was actually verified. AETHER can also work on an existing Python project that you import: it changes an isolated copy, checks the change, and promotes it only when you decide to.

Everything runs on your own computer. No cloud service, account or API key is used; the optional language models run locally through [Ollama](https://ollama.com).

## 1. Problem statement

Turning an idea such as "a to-do website where users can log in" into working software always starts the same way: understand the request, break it into phases, decide what to build, then check the result. Large language models can write code, but their output is hard to trust. It is not reproducible, it is rarely checked, and the user often cannot see what was decided or why.

## 2. Objectives

- Split software development between small, specialised agents (Manager, Planner, Architect, Developer, Reviewer, Tester, Documentation and supporting services) that communicate through recorded, structured messages.
- Keep a person in control: nothing is written before the plan is approved, and nothing changes an imported project until the person promotes the change.
- Record what really happened (events, messages, approvals, fallbacks and failures) instead of showing an optimistic summary.
- Treat model output as untrusted: validate it before anything is written, and fall back to deterministic behaviour when a model fails.
- Run entirely on one computer, with no accounts, API keys or paid services.

## 3. Overview and key capabilities

| Capability | Description | Default |
|---|---|---|
| Requirement analysis | The Manager cleans up the request, detects features (login, data storage, web pages, API) and decides what kind of task it is | Always on |
| Planning | A phased plan (requirements, design, setup, implementation, testing, documentation). A rule-based planner is the default; an optional local-model planner falls back to it on any failure | Rule-based |
| Checkpoint A | The run pauses for the person to approve or reject the plan. A run can be decided only once, even from two windows | Always on |
| Template generation | Three tested project templates: command-line calculator, to-do web app (login, SQLite) and library management REST API | On |
| Architecture and code generation | For requests no template fits, the Architect designs the project (stack, modules, entities, endpoints, files and a typed data model) and a local code model writes the files. Every file is checked before anything is written. The design is also checked against the stated requirements, and any gaps are shown at Checkpoint A | Off (`AETHER_GENERATION=ollama`) |
| Review | A read-only static review: syntax, unsafe calls, secrets, SQL injection risk, undefined names, plan coverage, plus a database specialist that checks SQL schemas, keys, indexes and migrations | Off (Settings page or `AETHER_VERIFICATION`) |
| Testing | The Tester finds the project's tests and runs them only in a container (Docker/Podman) or, if the owner opts in, in a restricted local process | Off |
| Debugging | When tests of a model-written change fail, the Debugger reads the tracebacks and locates the cause before the single correction attempt | Engineering runs |
| Engineering on imported projects | Import a local Python project as a read-only snapshot, request a change, review and test it on an isolated copy, then promote it (with backups and rollback) | On request |
| Projects and rooms | Runs are grouped into projects, with a conversation split into rooms (#general, #planning, #development, #review, #testing, #system) | Always on |
| Observability | Activity log, agent messages, an orchestration studio graph and evidence of model requests kept per run | Always on |

## 4. System architecture and workflow

```
                 ┌──────────────────────── recorded in the run's activity log and message bus ───────────────────────┐
Requirement ──► Manager ──► Planner ──► [Architect] ──► Checkpoint A ──► Developer ──► [Reviewer] ──► [Tester] ──► [Documentation]
                  │                                     (you approve)                     │  ▲            │
                  │                                                                       └──┘ one bounded revision
                  └── supporting services, answering only when asked: Context, Memory, Safety, Debugger
```

Stages in brackets are optional and depend on the settings.

1. **Manager** (`aether/manager.py`) understands the requirement (`aether/understanding.py`, `aether/capabilities.py`), matches or creates a project, schedules the agents in dependency order and applies their results. Agents never change the shared context directly.
2. **Planner** (`aether/planner.py`, `aether/ollama_planner.py`) produces the plan. `FallbackPlanner` uses the rule-based planner whenever the model fails.
3. **Architect** (`aether/architect.py`, `aether/data_model.py`, `aether/coverage.py`) produces a validated design. The data model is requested separately and validated strictly.
4. **Checkpoint A** pauses the run. Rejecting it ends the run with no files.
5. **Developer** (`aether/developer.py`, `aether/codegen.py`, `aether/modification.py`) writes files only through `aether/workspace.py` (path, type and size rules), from a template or from validated model output.
6. **Reviewer**, **Tester** and **Documentation** (`aether/reviewer.py`, `aether/database_review.py`, `aether/tester.py`, `aether/sandbox.py`, `aether/documentation.py`) verify the result and report what was and was not verified. A blocking review finding goes back to the Developer once (`MAX_REVISIONS = 1`).

Each run is saved as `context.json` with an `events.jsonl` activity log in its own folder. The FastAPI backend (`aether_api/`) exposes the core over HTTP, and the React interface (`frontend/`) uses only that API.

## 5. Technologies and dependencies

| Area | Technology |
|---|---|
| Language | Python 3.10 or newer (developed and tested with 3.11) |
| Core library and command line | Python standard library only |
| Web API | FastAPI, Pydantic, Starlette, Uvicorn; httpx for the API tests (`requirements-api.txt`) |
| Web interface | React 19, TypeScript, Vite 8, TanStack Query, React Router (`frontend/package.json`) |
| Legacy web interface | Streamlit 1.57 or newer (`requirements.txt`) |
| Local language models (optional) | Ollama with `llama3.2:1b` (default); `qwen2.5-coder:3b` is a registered, opt-in code-model candidate |
| Test execution for generated/imported projects (optional) | Docker or Podman container, or the opt-in restricted local process |
| Testing | Python `unittest`, Streamlit `AppTest`, Vitest with Testing Library, ESLint, Playwright |
| Data | JSON files on the local disk; SQLite in the generated to-do and library projects |

## 6. Project folder structure

```
AETHER/
├── aether/                 Core library: agents, orchestration, safety rules, persistence (no UI)
│   └── templates/          The three tested project templates (*.tmpl), each with its README template and tests
├── aether_api/             FastAPI backend over the core (localhost only)
│   └── routers/            health, config, agents, settings, projects, runs, engineering, files, history, jobs
├── aether_ui/              Helpers for the legacy Streamlit interface
├── frontend/               React interface (src/), Playwright tests (e2e/), OpenAPI document and generated types
├── benchmarks/engineering/ Eight engineering benchmark tasks and the real-model runner
├── docs/                   Design documents, demo guide, model licences, model evaluations, screenshots
├── scripts/                dev.ps1 (starts the API and UI together), eval_models.py
├── tests/                  Backend test suite (unittest), fixtures in tests/data, evaluation scripts in tests/evaluation
├── app.py                  Legacy Streamlit interface
├── main.py                 Command-line planner
├── requirements.txt        Streamlit (legacy interface)
├── requirements-api.txt    FastAPI, Uvicorn, httpx (web API and its tests)
├── AETHER_PROJECT_ARCHITECTURE.md      Detailed architecture and design decisions
├── AETHER_AGENT_CAPABILITY_MATRIX.md   What each agent does, its tests and known limits
├── AETHER_DEVELOPMENT_LOG.txt          Development log
└── LICENSE                 MIT License
```

## 7. Installation and setup (Windows)

Prerequisites:

- [Python 3.11](https://www.python.org/downloads/) (3.10 or newer works), with "Add python.exe to PATH" selected.
- [Node.js](https://nodejs.org) 20.19 or newer (for the React interface).
- [Git](https://git-scm.com/download/win).
- Optional: [Ollama](https://ollama.com) for the local-model features, and Docker Desktop or Podman for container test execution.

In PowerShell:

```powershell
git clone https://github.com/krithickvivek/AETHER.git
cd AETHER
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-api.txt
cd frontend
npm install
cd ..
```

If PowerShell refuses to run the activation script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use `.\.venv\Scripts\activate.bat` from Command Prompt.

Optional local model (about 1.3 GB download):

```powershell
winget install --id Ollama.Ollama --exact
ollama pull llama3.2:1b
```

AETHER never downloads models itself. Before using a model it checks that Ollama is running, that the model is downloaded and that enough memory is free.

## 8. Running the application

### Web interface and API together (recommended)

From the project folder, with the virtual environment active:

```powershell
.\scripts\dev.ps1
```

Then open http://localhost:5173/. The script starts the API (`python -m aether_api --dev`, port 8765) and the Vite development server (port 5173), waits until both answer and keeps running; **Ctrl+C** stops what it started. If PowerShell blocks the script, use `powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1`. Options: `-Check`, `-Stop`, `-ReadOnly`, `-ApiPort`, `-UiPort`.

Pages: Dashboard, Planning, Approvals, Execution, Orchestrator, Studio, Agents, Projects, Files, History and Settings. A walkthrough is in [docs/demo-guide.md](docs/demo-guide.md).

### API and frontend separately

```powershell
# terminal 1: the API, on http://127.0.0.1:8765/api/v1/health
python -m aether_api --dev

# terminal 2: the React interface, on http://localhost:5173/
cd frontend
npm run dev
```

- The API listens only on `127.0.0.1` and refuses requests whose `Host` or `Origin` is not localhost. `--dev` also accepts the Vite server's origin.
- `python -m aether_api --read-only` refuses every write.
- `python -m aether_api --dump-openapi > frontend/openapi.json`, then `npm run types` in `frontend/`, regenerates the TypeScript API types after an API change.
- The OpenAPI document is served at `/api/v1/openapi.json`. The interactive `/docs` page is disabled because it loads scripts from a CDN.

### Command-line planner

```powershell
python main.py "Build a to-do website where users can log in and save tasks"
```

This prints the plan only; generating files needs the approval checkpoint in a web interface.

### Legacy Streamlit interface

```powershell
python -m streamlit run app.py
```

This opens http://localhost:8501. It uses the same data as the API.

### Configuration

All settings are optional environment variables. The verification mode can also be changed on the Settings page.

| Variable | Default | Purpose |
|---|---|---|
| `AETHER_PLANNER` | `rule` | `ollama` uses the local-model planner (with rule-based fallback) |
| `AETHER_GENERATION` | `off` | `ollama` enables the Architect and model-written code |
| `AETHER_VERIFICATION` | `off` | `review` or `review+test` adds the Reviewer, Documentation and (with tests) the Tester |
| `AETHER_SANDBOX` | not set | `docker` or `podman` to run tests in a container |
| `AETHER_ENGINEERING_TESTS` | not set | `restricted-process` lets engineering runs execute a project's `unittest` tests in a guarded local process (process-level hardening, not a security boundary) |
| `AETHER_CODE_MODEL` | `llama3.2:1b` | A model registered for the code role in `aether/model_registry.py` |
| `AETHER_MODEL_DEADLINE` | `900` | Overall time limit, in seconds, for a run's model stage |
| `AETHER_RUNS_DIR` | `~/AETHER-projects` | Where runs, projects and generated files are stored (must be outside the AETHER folder) |
| `AETHER_HISTORY_FILE` | `.aether/history.json` | Where run history is stored |

Run data is stored outside the repository (`~/AETHER-projects`) and in `.aether/`, which is excluded from Git.

## 9. Testing

Backend (from the project folder, with both requirement files installed):

```powershell
python -m unittest discover -s tests
```

- Tests use temporary folders for runs, history and settings, so they never touch real data.
- Language models are replaced by scripted test doubles, so Ollama is not needed.
- Tests that need Docker/Podman, or a real model, are skipped or reported as not run.
- The API tests (`test_api_*.py`) fail, rather than skip, if `requirements-api.txt` is not installed. `test_g1_integration.py` also starts real API servers on free local ports.
- A single module: `python -m unittest discover -s tests -p test_reviewer.py -v` (run modules through discovery: some import helpers from the `tests` folder).

Frontend (from `frontend/`):

```powershell
npx tsc -b        # type check
npm run lint      # ESLint
npm test          # Vitest component tests (mocked API, no browser)
npm run build     # production build
```

End-to-end browser tests (Playwright, real API and Vite server, temporary data): `npm run e2e:isolated` runs them on separate ports beside any servers you already have running, using a fake Ollama. `npm run e2e` uses the default ports, which must be free.

Engineering benchmark: `tests/test_benchmark_suite.py` validates the eight tasks with no model as part of the normal suite. `python -m benchmarks.engineering.run_real` measures a real model and needs `AETHER_BENCH_REAL=1` (see [benchmarks/engineering/README.md](benchmarks/engineering/README.md)).

## 10. Current limitations

- **Small local models.** With the default `llama3.2:1b` on a CPU-only machine, model-written projects and changes usually fail validation and fall back or stop. The design and validation pipeline is tested with scripted models, but real code-generation quality is limited by the model.
- **Keyword-based understanding.** Feature detection and requirement coverage use fixed rules and English sentence patterns, not full language understanding.
- **Three templates.** The reliable, template-based path covers a calculator, a to-do web app and a library REST API only.
- **Test execution is not isolated by default.** Container execution was not verified on the development machine, which has no Docker or Podman. The restricted local process uses an audit hook and a Windows job object. That is hardening, not a secure sandbox.
- **Static review.** The Reviewer and the database specialist are rule-based and never execute code or SQL. They find patterns, not semantic errors.
- **Engineering scope.** Imported projects must be Python, up to 200 files and 5 MB. Changes cannot delete or rename files or modify dependencies.
- **Single user, single computer.** There are no user accounts. The API accepts only local connections, and background jobs are held in memory, so a running job is forgotten when the API restarts (the run itself is kept and can be resumed).
- **Windows-focused.** Development and testing were done on Windows 11. The Linux and macOS code paths exist but were not exercised.

## License

AETHER is released under the [MIT License](LICENSE). Copyright (c) 2026 Krithick Vivekananda.
