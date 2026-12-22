# AETHER demonstration guide

A short, honest script for showing AETHER. Everything below exists in the code and is covered by tests: the React pages by jsdom tests with a mocked API, the API
workflow by real-HTTP tests, and the whole flow below by Playwright tests that drive real Chrome against the real API
(`cd frontend` then `npm run e2e`; see section 6). Run the walk-through once yourself before presenting.

## 1. Start the services

Open three terminals in the project folder (virtual environment active, `pip install -r requirements.txt -r requirements-api.txt` done, `npm install` done once in `frontend/`).

| Terminal | Command | Address |
|---|---|---|
| 1 API | `python -m aether_api --dev` | http://127.0.0.1:8765/api/v1/health |
| 2 React | `cd frontend` then `npm run dev` | http://localhost:5173 |
| 3 Streamlit (optional) | `python -m streamlit run app.py` | http://localhost:8501 |

`--dev` is required: the API refuses the Vite origin without it. Streamlit and the API can run together on the same data.
For a quiet demo that cannot change anything, start the API with `--read-only` (the pages then say so and disable writes).

To keep demo data apart from your real runs, set before starting the API (PowerShell):
`$env:AETHER_RUNS_DIR = "$HOME\AETHER-demo"; $env:AETHER_HISTORY_FILE = "$HOME\AETHER-demo\history.json"`.

## 2. Choose the planner (optional)

Default is the rule-based planner: instant, offline, repeatable. Use this for the demo.
The local AI planner is experimental: install [Ollama](https://ollama.com), run `ollama pull llama3.2:1b`, keep Ollama running, and choose
**Local AI: llama3.2:1b (experimental)** on the Planning page. A plan takes one to a few minutes; if the model is unavailable or its
answer fails the checks, AETHER falls back to the rule-based plan and shows why. Set `AETHER_PLANNER=ollama` to make it the default.

## 3. Walk-through

1. **Dashboard** (`/`): run counts, recent runs, system status (API version and mode, runs folder, default planner).
2. **Planning**: click an example (for example *CLI calculator*) or type a requirement (1 to 2000 characters), keep *Rule-based*, press **Generate plan**.
   The job runs in the background; the page then shows the structured plan (phases and steps). Nothing is built yet.
3. **Approvals**: **Review and decide** opens the checkpoint: the template the Developer would use, how well it fits the requirement, and the files it would write.
   - **Approve and generate files** (optionally with a note) starts the Developer.
   - **Reject** asks for confirmation, records the decision and cancels the run; nothing is generated.
   - A plan that was already decided (here or in Streamlit) is shown read-only; a second decision is refused.
4. **Execution**: follows the Developer job live until the run is *completed* (or shows the failure).
5. **Orchestrator**: the four stages (Manager, Planner, Approval, Developer) and the real event log for the run.
6. **Files**: the generated project tree and each file's content. AETHER never runs the generated code; to try it, open the run's `workspace` folder and follow its README.
7. **History**: saved plans with status filter; open one to see its plan and links. **Clear history** needs you to type `DELETE`; it empties the list only, runs and generated files stay on disk.

## 4. Things worth showing if asked

- Reject a second requirement to show that nothing is written.
- Stop the API during the demo: pages show "API offline" with a Retry instead of breaking. Restart it and press Retry.
- Open the same run in Streamlit and in React: whichever decides first wins; the other refuses to overwrite it (release gate G1).

## 5. Known limits to state up front

- With the default settings the Developer copies one of three tested templates (command-line calculator, to-do web site, library API). Model-written code needs `AETHER_GENERATION=ollama` and, with the default `llama3.2:1b`, usually fails validation.
- The Reviewer, Tester and Documentation agents run only when verification is turned on (Settings page or `AETHER_VERIFICATION`). The Tester runs tests only in a container or the opt-in restricted process; otherwise it reports them as not run.
- The local AI planner is small (1B parameters) and experimental.
- Real-browser tests use the rule-based planner only. The local AI planner is tested separately with scripted model answers (`tests/test_ollama_planner.py`).

## 6. Repeatable rehearsal and screenshots

Example requirement that always works with the rule-based planner (8 steps, Command-line calculator template, 4 files):

> Build a command-line calculator in Python that adds, subtracts, multiplies and divides two numbers.

Expected: the plan stops at **Awaiting approval**; the checkpoint lists `calculator.py`, `tests/__init__.py`,
`tests/test_calculator.py` and `README.md`; after approval the Execution page shows *The Developer generated 4 files* and
the Files page shows the tree. Rejecting instead shows *Plan rejected. Nothing was built.* and no files.

Real screenshots of exactly this flow are in `docs/screenshots/` (captured from the running app, not mocked):
`01-dashboard`, `02-plan`, `03-approval-checkpoint`, `04-execution-completed`, `05-files`, `06-orchestrator`, `07-history`.
Regenerate them with `cd frontend; $env:AETHER_SCREENSHOTS=1; npm run e2e -- screenshots`.

Browser tests (`cd frontend; npm run e2e`) start their own API and Vite server and write only to a temporary folder
(`%TEMP%ether-e2e-data`), never to your real runs or history. They refuse to start if something already listens on
ports 8765 or 5173, so stop your own dev servers first. They use the installed Google Chrome (no browser download).
