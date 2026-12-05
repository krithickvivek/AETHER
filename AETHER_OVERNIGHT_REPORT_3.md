# AETHER overnight report 3 (2026-12-05)

Mission: real-browser validation, AI planner evaluation, reliability and demo readiness.
Nothing was pushed. Earlier reports are unchanged.

## A. Initial repository state
- Working tree clean. HEAD was `aa31671` (merge of PR #1) on `feature/aether-overnight-mission-3`, which already existed; the mission text names `feature/aether-overnight-completion` (it still exists, merged). I worked on the mission-3 branch and created no new branch.
- Playwright was not installed. Chrome (`C:\Program Files\Google\Chrome`) and Ollama with `llama3.2:1b` were present. `.aether/history.json` is the owner's real history; its modified time (2026-11-17 14:04:45) was identical before and after all testing.

## B. Playwright installation
`npm install -D @playwright/test` in `frontend/` was permitted and succeeded (3 packages, 0 vulnerabilities). No browser was downloaded.

## C. Browser setup
`frontend/playwright.config.ts` uses `channel: 'chrome'`, one worker, and starts its own API (`python -m aether_api --dev`) and Vite server with `AETHER_RUNS_DIR` and `AETHER_HISTORY_FILE` pointing at `%TEMP%\aether-e2e-data` (wiped by `e2e/global-setup.ts`, which refuses paths outside the temp dir). `reuseExistingServer` is false so the tests can never attach to the owner's servers. After testing, no server was left listening (only TIME_WAIT sockets).

## D. Real browser workflow (real Chrome, real API, no mocks)
All pass: dashboard + all 8 pages reachable; create plan -> plan shown -> checkpoint lists the 4 files -> approve with a note -> Execution shows "The Developer generated N files" -> API confirms `completed`, note stored, files exist -> Files tree and file content -> Orchestrator -> History; rejection path (nothing built, status `cancelled`, 0 files, later approve/reject both 409); clear history with the DELETE confirmation (history empty, runs not touched). Each of these also asserts no console errors, page errors, failed requests (browser-cancelled polls on navigation are ignored) or HTTP 5xx. Duplicate "approved" notices: none (checked).

## E. Refresh and concurrent tabs
- Refresh on dashboard, after plan generation, on the checkpoint, immediately after approval (lands on a correctly "completed, decision recorded" page) and after completion: state restored correctly.
- Two tabs on one checkpoint: tab A approves; tab B (stale) approves -> refused, run keeps exactly 1 approval and stays `completed`; reject afterwards -> 409, files unchanged. Tab B shows either the refusal banner or, if its refetch is faster, the read-only "decided" view (both accepted by the test).
- Three simultaneous API approvals: exactly one 202, the rest 409.
- NOT tested: refresh in the middle of the Developer job (it finishes in about a second with templates, so the window is too short to hit deterministically).

## F. Ollama evaluation (real `llama3.2:1b`, ready status confirmed, idle machine)
| Requirement | Time | Result |
|---|---|---|
| Student attendance management system | 35 s | fallback to rule-based: "6 of 13 steps were vague, unusable or repeated" |
| Expense tracker with authentication | 75 s | fallback: "answer was cut off at 900 tokens (probably repeating itself)" |
| REST API for a library management platform | 50 s | fallback: "Moderate project (api): too few implementation steps (1, need 2)" |
| Task management application | 70 s | **AI plan accepted**, 9 steps |

Observations on the one accepted plan: valid structure and phase order (Requirements, Design, Setup, Implementation, Testing, Documentation); steps are readable and actionable in tone, but generic. Weaknesses: steps 3 and 4 are near-duplicates (UI design twice); only one Implementation step covering everything; it invents "user authentication" which was not requested; no technology choice, no explicit dependencies; granularity is coarse. I give no numeric score. Conclusion: the 1B model passes the validator 1 time in 4 here; the validator and fallback work as designed and always record why; the rule-based planner remains the right demo default. A first run during heavy CPU use (backend suite) left one job unfinished after 10 minutes; that was my harness giving up, and the same prompt completed in 35 s on an idle machine. Developer compatibility: the Developer chooses a template from the requirement and detected features; it does not consume plan step text, so any validated plan is compatible. I did not approve an Ollama-made plan end-to-end.

## G. Agent workflow findings
Manager -> Planner -> checkpoint -> Developer is consistent in the browser and API: status, approvals, and files agree. Malformed model output (empty, whitespace, null, prose, list, missing/wrong `steps`, fenced JSON, non-string fields, 5000 vague steps) always ends in `PlannerError`, never a crash; now a regression test. Provider timeout, Developer failure and partial writes were already covered by the existing 916 backend tests (I did not re-derive them).

## H. Reliability and security
Verified over HTTP from the browser context: unknown/invalid run ids and `../` file paths give 400/404/422 with no traceback or filesystem path in the body; empty requirement -> 422; POST without an allowed Origin -> 403 (the API's origin check; my first test tripped it); repeated approval executes once; rejected runs stay file-less; the owner's real data was not touched. Not performed: no secret scan beyond the response-body checks above; no shell execution was introduced.

## I. Bugs fixed (found only by the real browser)
1. Double-click on Generate plan sent two POSTs and created two runs (the jsdom test passed because React had not yet re-rendered the disabled button). Fixed with a synchronous ref guard in `PlanningPage.tsx`; verified 1 POST, 1 run.
2. Phone layout: Planning page overflowed 88 px (inline `gridTemplateColumns` beat the responsive rule) and History 424 px (single-column `.stack` grid track auto-sized by a wide table). Fixed in CSS; both inline styles moved to classes. All 8 pages now have no horizontal overflow at 390 px and 820 px.
3. Docs: Vitest picked up the Playwright specs (3 phantom "failed files"); `e2e/` now excluded.

## J/K. Tests executed (exact)
| Command | Kind | Result |
|---|---|---|
| `python -m unittest discover -s tests` | backend unit + API + real-HTTP integration | Ran 917 tests, OK (209 s) |
| `npm test` (frontend) | Vitest on **jsdom** with mocked API | 9 files, 66 tests passed |
| `npx tsc -b` | type check | clean |
| `npm run lint` | ESLint | clean |
| `npm run build` | production build | OK |
| `npx playwright test` | **real Chrome browser, real API (end-to-end)** | 11 passed, 1 skipped (screenshots, opt-in); run 3 times consecutively after the final edits, 11/11 each |
Honesty notes: one earlier full run failed once on the sidebar-navigation test (heading not visible in 10 s) and did not reproduce in 5 later runs; cause unknown. The two-tabs test was adjusted (see E) after it exposed a timing variation, not a defect.

## L. Commits (local only)
- `74e6fd2` Add Playwright real-browser tests; fix double-submit race and phone layout overflow
- a second commit with docs, the malformed-output test, the report and the log (see final Git state).

## M. Blocked operations
None. Playwright installation was permitted.

## N. Remaining limitations
- Reviewer, Tester and Documentation agents are still unbuilt. I deliberately did not start the optional Tester: it was conditional on all else being finished and the time is better spent on the demo; recommended only after the owner chooses.
- Real-browser tests use the rule-based planner only (the AI planner is slow and non-deterministic).
- Mid-job refresh, Firefox/Safari, and keyboard/screen-reader accessibility were not tested.
- Screenshots are desktop (1440 px) only.

## O. Final Git state
Branch `feature/aether-overnight-mission-3`, not pushed. See `git log` for the two mission commits.

## P. Next priorities
1. Rehearse the demo once from `docs/demo-guide.md` section 6.
2. Decide whether to spend remaining days on a small Tester agent or on improving the AI planner prompt (e.g. fewer, concrete steps) to raise the acceptance rate above 1 in 4.
3. Investigate the one unexplained intermittent e2e failure if it recurs.
4. Add a mid-job refresh test using a deliberately slow Developer fixture.
