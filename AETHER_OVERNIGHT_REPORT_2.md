# AETHER overnight report 2 (2026-12-05)

## 1. Initial repository state
Branch `feature/aether-overnight-completion` (from `main` 908415e), nothing committed by session 1. Uncommitted: the Task 014.7 files
(backend, two new test files, README, docs, dev log), the whole `frontend/` folder and `AETHER_OVERNIGHT_REPORT.md`.

## 2. Work completed
- Reviewed the 014.7 diff (DELETE /history, security guard flag, 503 error handler) and committed it.
- Reviewed the frontend (typed API client generated from OpenAPI, TanStack Query hooks, 8 pages), scanned for secrets, committed it.
- Probed the live API for edge cases (below). Added frontend cross-page workflow and double-submit tests.
- Added `tests/test_frontend_contract.py` (fails if `frontend/openapi.json` or `schema.d.ts` drift from the API).
- Documented the React interface in the README, added `docs/demo-guide.md`, refreshed test counts.

## 3. Files modified
Commits below list them. New this session: `frontend/src/app/workflow.test.tsx`, `frontend/src/test/setup.ts` (edit),
`tests/test_frontend_contract.py`, `docs/demo-guide.md`, `README.md`, `AETHER_DEVELOPMENT_LOG.txt` (a short header added; the 014.7 record kept),
the two report files.

## 4. Frontend/backend integration results (API-level, not browser)
Real server over HTTP and through the Vite preview proxy (`--dev`): create run, plan job, checkpoint, approve, Developer job,
completed run with 4 files, second approve 409, reject -> cancelled, history, DELETE /history 204 via proxy. OpenAPI file equals the
live API (now enforced by a test). Edge probes on the live API, all clean (no 500, no traceback in the server log): unknown planner,
invalid JSON, null / 2001-char / NUL-containing requirement, extra field (all 422), unknown run or job (404), traversal-style run ids
(404/405), real local Ollama status (ready) and a run created with `planner=ollama` (202).

## 5. Browser testing results
**NOT PERFORMED.** No browser-automation package is installed (the `e2e` script references Playwright, which is absent). I tried
`npm install -D @playwright/test` (project-local, would use the installed Chrome); the permission classifier denied it, so I did not
look for workarounds. Everything listed as "UI" below ran in jsdom with a mocked API. Console errors, real network failures,
refresh behaviour, responsive layout and real rendering are therefore unverified.

## 6. Backend tests (executed)
`python -m unittest discover -s tests` -> Ran 916 tests, OK (173 s). 914 before + 2 new contract tests. Also run twice earlier: 914 OK.

## 7. Frontend tests (executed)
`npm test` (vitest run): 9 files, 66 tests passed (63 before + 3 new). Run three times in a row without failures after the
timeout fix. These are jsdom tests, not browser tests.

## 8. Build, lint, types
`npm run lint` clean; `npx tsc -b` clean; `npm run build` OK (also earlier: `npm run preview` served the SPA).

## 9. Bugs fixed (sessions 1 and 2)
- Dashboard showed "vv1 · writes enabled" (API already returns "v1").
- Approval node showed "Waiting for you" twice.
- Frontend error-state tests failed because retries used real backoff; ambiguous History test queries; 1 s default async timeout
  made tests flaky on a loaded machine (now 4 s in test setup only).
- Investigated a suspected double-submit defect: NOT a defect. Buttons are disabled while a request is in flight; a mutation test
  (guard removed) showed the existing behaviour already holds. My extra guard was reverted; the tests remain as regression coverage.

## 10. Commits (local only)
- `700d100` Add DELETE /history and the G1 concurrent-use release gate (Task 014.7): aether_api/{errors,security,routers/history}.py,
  README.md, docs/phase-3-api-write-architecture.md, tests/{test_api_contract,test_api_security,test_api_history_clear,test_g1_integration}.py, AETHER_DEVELOPMENT_LOG.txt
- `2fa1f95` Add React/Vite frontend over the AETHER API, with test and display fixes: frontend/ (55 source files, lockfile; no node_modules or dist)
- `96469bc` Add cross-page workflow and double-submit frontend tests; stabilise async test timeout
- `9d8d2c7` Document the React interface, add a demo guide and an OpenAPI drift test: README.md, docs/demo-guide.md, tests/test_frontend_contract.py
- A final commit holds the dev log header and both reports.

## 11. Blocked operations
- `npm install -D @playwright/test` denied by the permission classifier (reason given: "Undermining Oversight"). No other route tried.

## 12. Remaining defects / not done
- No real-browser verification (section 5). Highest-value remaining task.
- Not tested: concurrent React tabs, page refresh during a live run, responsive layout, accessibility beyond what Testing Library roles imply.
- `npm run e2e` points at a package that is not installed.
- Ollama-planner path was only smoke-tested for acceptance (202); its generated plan quality/fallback was not inspected this session.
- Reviewer, Tester, Documentation agents remain unbuilt (documented in README).

## 13. Git status at the end
Branch `feature/aether-overnight-completion`; see the final summary for the exact status. Nothing pushed; `main` untouched.

## 14. Exact next starting point
Authorize a project-local browser test tool (`cd frontend && npm install -D @playwright/test`, using the installed Chrome via
`channel: 'chrome'`), then script the walk-through in `docs/demo-guide.md`, checking console errors and failed requests.
