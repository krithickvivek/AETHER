# Playwright verification plan: Mission 2 React workflow

Status: **plan only. Nothing here has been implemented or run.** The Mission 2 workflow is verified so far by Vitest
(80 tests, mocked API), API tests over HTTP (real app and jobs, scripted model) and real-socket provider tests. No real
browser has exercised it.

## Constraints

* Your own dev servers (API on 8765, Vite on 5173) are not stopped, restarted or written to.
* `frontend/playwright.config.ts` deliberately refuses to attach to servers already on 8765 and 5173
  (`reuseExistingServer: false`), so the current config cannot run while yours are up.
* No model is downloaded and no real Ollama is used: a **fake Ollama** serves scripted answers.
* All data goes to a temporary folder, never `~/AETHER-projects` or `.aether/`.

## How to run next to your servers (needs a small, reviewable change first)

1. Ports: Vite already reads `AETHER_UI_PORT` and the API takes `--port`. The API's `--dev` flag only accepts the origin
   `localhost:5173` (`DEV_PORT`), so a second Vite port would be refused (403). Change: let `--dev-origin-port N` (or
   `AETHER_DEV_PORT`) set the accepted origin; default unchanged. Add a test for it in `tests/test_api_security.py`.
2. `playwright.config.ts`: read `AETHER_E2E_API_PORT` (default 8765) and `AETHER_E2E_UI_PORT` (default 5173), pass them to
   the API (`--port`), Vite (`AETHER_UI_PORT`, `AETHER_API_TARGET` if needed) and `baseURL`. Defaults keep today's behaviour;
   the isolated run uses e.g. 18765 and 15173 and checks both are free before starting (fail, never attach).
3. Fake Ollama: `frontend/e2e/fake-ollama.mjs`, a Node `http` server on a free port, started by the config, serving
   `/api/tags`, `/api/ps` and a streamed `/api/chat` (NDJSON). It chooses its answer from the prompt: architecture JSON when
   the request has `format: "json"`, otherwise a code file keyed by the requested path. Switches for failure cases are
   set through a control endpoint (`POST /__mode`: `ok`, `broken_syntax`, `slow`, `down`). The API is started with
   `AETHER_OLLAMA_URL=http://127.0.0.1:<port>` and `AETHER_SKIP_RAM_CHECK=1`.

If you would rather stop your servers for the run, steps 1 and 2 are unnecessary: the current config works as is after the
fake-Ollama part (3), with the API started with the two environment variables above.

## Specs (new file `frontend/e2e/generation.spec.ts`)

| # | Scenario | Asserts in the real browser |
|---|---|---|
| 1 | Default build method | *Tested template* is pre-selected; a calculator run reaches Approvals with no Architecture panel; fake Ollama received no `/api/chat` call |
| 2 | Submit and review architecture | Choose *Design and generate*, submit an expense-tracker requirement; Planning shows the Architecture panel (summary, file table, decisions); Approvals shows the same; **no file exists yet** (Files page empty) |
| 3 | Approve and generate | Choose *Generate with local AI*, approve; Execution shows per-file progress text ("Writing … of N"), then *Passed* validation with files-checked count; Files lists the files and opens `README.md` |
| 4 | Reject | Reject a generated plan: run is cancelled, no files, fake Ollama saw no code request |
| 5 | Validation failure, no template | Mode `broken_syntax` with a requirement no template fits: Execution shows the Developer error, *Failed* validation with reasons and rejected attempts, Files page empty |
| 6 | Fallback | Mode `broken_syntax` with a calculator requirement and *Generate* chosen: banner *Generation failed, so a tested template was built instead*, Files show `calculator.py` |
| 7 | Model not ready | Mode `down`: Planning shows *The code model is not ready* with the reason, still lets the plan be created (design falls back to rule-based, shown in the Architecture panel); Settings shows *Code model not ready* |
| 8 | Busy slot | Mode `slow`; two approvals: the second shows *The local AI is busy.* and records nothing |
| 9 | Refresh and second tab | Reload Execution mid-generation: progress resumes from the API; a second tab on Approvals sees the decision and cannot decide again |
| 10 | Settings models table | Both roles listed; `qwen2.5-coder:3b` shown as *candidate (not default)*, not downloaded, Qwen Research License; no 7B anywhere |
| 11 | Phone width | Architecture table and strategy buttons do not overflow at 375 px (reuse `responsive.spec.ts` helper) |

Existing specs (`workflow.spec.ts`, `responsive.spec.ts`) must still pass unchanged: they are the proof that the template
path was not disturbed.

## Done criteria

All new and existing specs pass in one run; `git status` shows no change under the repository from the run; the user's
servers were never touched (the run starts only on its own free ports, or after you stop yours); results are recorded with
exact counts in the next report.

## Feasibility assessment (read-only investigation; nothing implemented)

Findings, from reading the configuration and checking which ports are in use (no process was touched):

* Your servers: API on `127.0.0.1:8765` (PID 32988), Vite on `[::1]:5173` (PID 9096), your real Ollama on `127.0.0.1:11434`.
  The ports proposed for the isolated run (**18765** API, **15173** UI, **11555** fake Ollama) are free.
* `SecuritySettings` already has a `dev_port` field (`aether_api/security.py:39`); only the command line does not expose it.
  So the API change is one argument (`--dev-port`) passed through, plus a test. The default stays 5173.
* Vite already reads `AETHER_UI_PORT` and `AETHER_API_TARGET` (`vite.config.ts`), so the UI side needs no code change.
* Three places hard-code the default ports and must read an environment variable instead (defaults unchanged):
  `playwright.config.ts` (`baseURL`, API `--port`, health URL) and `e2e/helpers.ts` (`apiPost` sends
  `Origin: http://localhost:5173`).
* The fake Ollama must not use 11434. The API reaches it through `AETHER_OLLAMA_URL` (honoured by the code role; the
  rule-based planner used in the tests never contacts Ollama). `AETHER_SKIP_RAM_CHECK=1` for the test API only.
* Data: the config already uses `%TEMP%\aether-e2e-data`; your servers use the default folders, so no overlap.
  `global-setup.ts` only ever deletes that one temporary folder.
* The browser is the installed Chrome (`channel: 'chrome'`, present), a separate profile; it cannot affect your sessions.
* Playwright terminates only the processes it started itself.

### A risk the plan must avoid: two Vite dev servers sharing one cache

Two `vite` dev servers from the same folder share `node_modules/.vite`. A second server that re-optimises dependencies
can make **your** running server reload or hit stale chunks. So the isolated run must **not** start a second dev server.
Safest approach: build the UI once to a separate temporary folder (`vite build --outDir <tmp>`; not `frontend/dist`) and
serve it with **`vite preview`** on port 15173 (its proxy to the API is already configured in `vite.config.ts`). A preview
server has no dependency cache and no HMR, and it tests the production bundle, which is what is actually shipped.

### Required changes (to be made only after your approval)

| File | Change | Default behaviour |
|---|---|---|
| `aether_api/__main__.py` | add `--dev-port N`, passed to `SecuritySettings(dev_port=N)` | unchanged (5173) |
| `tests/test_api_security.py` | a test that `--dev-port` changes the accepted origin and 5173 is then refused | n/a |
| `frontend/playwright.config.ts` | read `AETHER_E2E_API_PORT`, `AETHER_E2E_UI_PORT`, `AETHER_E2E_OLLAMA_PORT`; start API with `--dev --dev-port`, the fake Ollama, a one-off build, and `vite preview`; keep `reuseExistingServer: false`, so a busy port fails the run instead of attaching | unchanged (8765/5173, dev server) |
| `frontend/e2e/helpers.ts` | derive the Origin from the configured UI port | unchanged |
| `frontend/e2e/fake-ollama.mjs` (new) | scripted Ollama with a control endpoint for failure modes | n/a |
| `frontend/e2e/generation.spec.ts` (new) | the 11 scenarios above | n/a |
| `frontend/package.json` | script `e2e:isolated` that sets the three variables | n/a |

Safeguards in the run itself: a pre-flight that refuses to start if any of the three ports is in use, a check that the
data folder is under the system temp directory, and an assertion at the end that your PIDs 32988 and 9096 are still
listening. Honest limit: the fake Ollama proves the browser workflow and the API contract, not the quality of any real
model output.

## Results of the isolated run (2026-12-05)

Implemented as approved: `aether_api --dev-port`, `frontend/playwright.config.ts` (isolated mode), `frontend/e2e/run-isolated.mjs`
(`npm run e2e:isolated`), `frontend/e2e/fake-ollama.mjs`, `frontend/e2e/generation.spec.ts`. Ports 18765 (API), 15173 (UI,
production build served by `vite preview`), 11555 (fake Ollama); data in `%TEMP%\aether-e2e-data`.

**Final result: 18 passed, 0 failed, 1 skipped** (the skipped one is `screenshots.spec.ts` "capture the demo flow", which is
skipped by its own condition and was not part of this work). Your servers (API 8765 PID 32988, Vite 5173 PID 9096, Ollama
11434 PID 28612) were listening before and after every run with the same PIDs; nothing of yours was stopped or restarted.
Scenarios covered of the 11 planned: 1, 2, 3, 4, 6 (fallback), 7 (model not ready), 10 (settings). **Not covered:** 5
(validation failure with no template), 8 (busy slot), 9 (refresh and second tab during generation), 11 (phone width for the
new controls). They remain planned.

### Failures found and what they were (all investigated)

1. **Incident: a test reached the real servers.** In the first isolated run, `workflow.spec.ts` ("two tabs") created its
   own browser context with a hard-coded `baseURL: 'http://localhost:5173'`. In isolated mode that address is *your* Vite
   server, so the test created a run in **your real history** ("Build a command-line calculator that also supports square
   roots.", history entry `e00aeceae47349dd95e5f4c190e64f0f`) and generated its calculator files in your real projects
   folder. No server was stopped or modified, but test data was written into your data. **Not deleted** (only you should
   decide); it is harmless to leave or you can delete that run from the History page. Fixed: the spec now uses the
   configured `baseURL`, `screenshots.spec.ts` no longer hard-codes the origin, and a search confirms no spec contains a
   fixed port. The later runs left your history unchanged (4 entries before and after).
2. The expected architecture source is `ollama:<model>`, not `model` (spec assumption wrong; fixed).
3. Three new specs navigated to `/approvals` (the first waiting run, not the new one) and one needed to select *Generate with
   local AI* because a template fits a calculator; the code-model notice appears only after choosing *Design and generate*
   (spec mistakes; fixed by opening `/approvals/<run id>` and choosing explicitly).
