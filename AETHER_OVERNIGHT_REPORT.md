# AETHER overnight report (2026-12-05)

## A. Executive summary
The repository was already in good shape: Task 014.7 (DELETE /history and the G1 gate) is implemented in the working tree, the
backend suite passes in full, and the Manager -> Planner -> Approval -> Developer workflow works end to end over real HTTP.
The real gaps were in the React frontend (untracked, never committed): 6 failing frontend tests and one visible UI bug.
All are fixed. No architecture changes. Stability: backend 914/914, frontend 63/63, types and lint clean, build succeeds.

## B. Initial repository state
- Branch `main`, HEAD `908415e` (Implement API approval and rejection workflow). Remote: `origin/main` only.
- Uncommitted, NOT mine (the owner's Task 014.7 work): modified `AETHER_DEVELOPMENT_LOG.txt`, `README.md`,
  `aether_api/errors.py`, `aether_api/routers/history.py`, `aether_api/security.py`, `docs/phase-3-api-write-architecture.md`,
  `tests/test_api_contract.py`, `tests/test_api_security.py`; untracked `frontend/`, `tests/test_api_history_clear.py`,
  `tests/test_g1_integration.py`.
- Architecture confirmed from source: `aether/` core (Manager, Planner, Developer, Workspace, RunStore), `aether_ui/` glue,
  Streamlit `app.py` (kept), FastAPI `aether_api/` (v1, read + write routes, jobs, run locks), React/Vite/TanStack Query
  `frontend/` talking to the API through a Vite proxy. The API does not serve the SPA itself (by design; Vite proxies `/api`).
- Created branch `feature/aether-overnight-completion` from HEAD with `git switch -c` (working tree preserved).

## C. Implementation completed (all in `frontend/`)
1. `src/test/utils.tsx`: test QueryClient now sets `retryDelay: 0`. Why: the hooks deliberately retry 5xx/network errors twice
   with backoff (about 3 s), which exceeded testing-library's 1 s `findBy` timeout, so error-state tests failed. Production
   retry behaviour is unchanged.
2. `src/features/dashboard/DashboardPage.tsx`: BUG FIX. The API returns `api_version: "v1"` and the page prefixed another
   `v`, showing "vv1 · writes enabled" in System status.
3. `src/features/orchestrator/OrchestratorPage.tsx`: the Approval node showed "Waiting for you" twice (status and detail);
   the detail line is now hidden when it repeats the status.
4. `src/features/history/HistoryPage.test.tsx`: two ambiguous queries made precise (a "Files" link also exists in the nav; the
   "not deleted" sentence is split by a `<strong>`). Assertions kept equivalent, not weakened.

## D. Test results (run on this machine)
- `python -m unittest discover -s tests` -> Ran 914 tests, OK (316 s). (`-t .` fails: tests/ is not a package; do not use it.)
- Frontend, in `frontend/`: `npx tsc -b` clean; `npx eslint .` clean; `npx vitest run` before: 6 failed / 57 passed
  (12 failed when run concurrently with the Python suite: timing-sensitive, run it alone); after: 8 files, 63/63 passed;
  `npm run build` OK.
- OpenAPI: `python -m aether_api --dump-openapi` equals `frontend/openapi.json` (no type drift).
- Live smoke test (throwaway runs folder via AETHER_RUNS_DIR/AETHER_HISTORY_FILE), real server on a free port:
  create run (202) -> plan job succeeded -> checkpoint -> invalid body 422 -> approve 202 -> Developer job succeeded ->
  second approve 409 -> run `completed` with 4 files -> path traversal 422 -> empty requirement 422 -> reject -> `cancelled`
  -> history 2 entries; server log clean.
- Live frontend path: `python -m aether_api --dev` + `npm run preview` (port 5173): SPA served, POST /runs 202 and
  DELETE /history 204 through the Vite proxy.
- Not run: Playwright e2e (the `e2e` script exists but no config or tests are present; no browser-driven UI test was done);
  Ollama planner (service not exercised).

## E. Commits
None. The only changes I made are edits inside `frontend/`, which is entirely untracked and belongs to the owner's pending
work; committing it (or the 014.7 files) would stage changes that are not mine, which the mission forbids. Branch
`feature/aether-overnight-completion` exists at `908415e` with everything uncommitted on top. Nothing pushed.

## F. Blockers / notes
- No permission blockers. Commits were skipped for the reason in E.
- I did NOT overwrite `AETHER_DEVELOPMENT_LOG.txt` (the standing rule says to replace it each task). It currently holds the
  uncommitted, unreviewed Task 014.7 record, and overwriting would destroy it irrecoverably. Commit it first, then refresh it.
- Frontend tests are timing-sensitive on a loaded machine (1 s default `findBy` timeout).

## G. Remaining work (recommended order)
1. Owner review, then commit 014.7 (backend + tests + docs) and `frontend/` (plus the fixes above) in separate commits.
2. Browser-level check of the real UI (create, approve, reject, files, history clear) or add a small Playwright smoke.
3. Optional: serve `frontend/dist` from the API for one-command demos (docs currently say Vite proxies).
4. Update README test counts (914 backend, 63 frontend) and add the frontend commands if absent.

## H. Final repository state
Branch `feature/aether-overnight-completion`; working tree has the same uncommitted files as at the start plus my four
frontend edits and this report; nothing committed; nothing pushed.

## I. Next session: first task
Review and commit the 014.7 work and `frontend/` on this branch (`git add` the backend files, then `frontend/` separately),
then run `python -m unittest discover -s tests` and, in `frontend/`, `npx vitest run` to confirm the baseline above.
