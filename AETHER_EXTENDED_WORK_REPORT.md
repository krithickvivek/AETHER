# AETHER extended work report (2026-12-05)

Branch `feature/aether-extended-work`, local commits only. Nothing pushed or merged, no model downloaded, nothing installed,
the model allow-list unchanged, your servers (API 8765 PID 32988, Vite 5173 PID 9096, Ollama 11434 PID 28612) never stopped.
Mission 3 and the UI redesign were not started.

## 1. Work completed
* Phase 1: Run A and Run B finished (all four requirements each, all failed); isolated Playwright executed; Mission 2 report.
* Phase 2: read-only audit and hostile-input probing: `docs/ENGINEERING_AUDIT.md`.
* Phase 3: 28 new failure/concurrency/security tests; three real defects fixed.
* Phase 4: Mission 3 design: `docs/MISSION_3_DESIGN.md` (with isolation comparison; design only).
* Phase 5: three-mode proposal: `docs/THREE_MODE_ARCHITECTURE.md` (proposal only).
* Phase 6: README capability table (implemented / experimental / planned), limitations and roadmap corrected, testing section.

## 2. Files changed
Code: `aether/workspace.py`, `aether/codegen.py`, `aether/model_registry.py`, `aether_api/__main__.py`.
Tests: `tests/test_aether2_robustness.py` (new), `tests/test_api_security.py`.
Browser tests: `frontend/playwright.config.ts`, `frontend/package.json`, `frontend/e2e/{helpers,workflow.spec,screenshots.spec}.ts`,
`frontend/e2e/{generation.spec.ts,fake-ollama.mjs,run-isolated.mjs}` (new).
Docs: README, `docs/{ENGINEERING_AUDIT,MISSION_3_DESIGN,THREE_MODE_ARCHITECTURE,PLAYWRIGHT_MISSION_2_PLAN}.md`, `AETHER_MISSION_2_REPORT.md`,
this report, `AETHER_DEVELOPMENT_LOG.txt`. Evaluation artifacts: `docs/model-evaluations/runA-*`, `runB-*` (preserved).

## 3. Tests added and results (all executed)
* Backend, complete: **1057 tests, OK** (521 s), run after the final code change.
* Frontend: **80 tests passed**; `tsc -b` clean; `eslint` clean; production build succeeded.
* Playwright (isolated): **18 passed, 0 failed, 1 skipped** (optional screenshot capture) after fixing five problems (section 5).
* New tests (28 in `test_aether2_robustness.py`, 1 in `test_api_security.py`): interrupted generation and recovery; API restart
  (waiting, killed, finished runs); duplicate and simultaneous approvals; idempotency keys; 13 malformed or hostile architectures;
  half-written and unterminated files; context overflow; Ollama down; model missing; template fallback after a consistency failure;
  unsafe imports; hostile paths; link/junction escape; six simultaneous submissions; `--dev-port`.

## 4. Mission 2 evaluation
See `AETHER_MISSION_2_REPORT.md`. Both runs 0/4 complete. Run A is the cleaner baseline; **Run B is explicitly contaminated** (my
test suite overlapped `expense_tracker`, and the machine had only 0.33 GB free at its start). Both kept. `qwen2.5-coder:3b` not run.

## 5. Playwright
18 passed / 1 skipped. Failures found along the way and their causes: (a) **a spec with a hard-coded `localhost:5173` reached your real
servers and wrote one test run into your real history and projects folder** (entry `e00aeceae47349dd95e5f4c190e64f0f`, requirement
"Build a command-line calculator that also supports square roots."); fixed, not deleted, your decision; (b) expected architecture
source string wrong in my spec; (c) three specs opened the wrong run; (d) one needed to choose the AI strategy explicitly; (e) one
asserted a notice before the choice that shows it. Not yet covered in a browser: planned scenarios 5, 8, 9, 11.

## 6. Architectural findings
Details in `docs/ENGINEERING_AUDIT.md`. Sound: validate-before-write, approval gating, restart recovery, template fallback, model
unavailable handling. Open: a killed worker shows `internal_error` and the run waits for the 15-minute staleness rule; jobs are in
memory only; one local-AI slot serialises everything; strategy state lives in free-form notes keys; two near-duplicate "can the
model run" checks; the model route does not complete real projects with this model on this hardware.

## 7. Security findings
* Fixed: Windows device names, invisible/bidirectional characters, over-long or deep paths, `.git` folders were accepted as paths;
  `importlib`, `builtins`, `pickle`, `marshal`, `compile()` were not on the generated-code denylist; lowering the context could leave
  no room for prompts.
* **Regression check (rules temporarily disabled, files restored byte-for-byte each time):** 21 rules checked. Caught by tests: all
  generated-code module and call rules, and the path rules for suffix, absolute, device names, invisible characters, length/depth,
  `.git`, colon/trailing dot (after adding isolating tests) and resolved-path containment (after adding a junction test). **One
  gap by design:** removing the `..` check alone is not caught, because the trailing-dot rule and the containment check also refuse
  `..` paths (three overlapping layers); removing the layers together was not separately tested beyond the junction test.
  `os.system` is covered by older tests, not the new ones. The static denylist is **not a security boundary**: `socket`, `urllib`,
  `open('C:/...')`, `os.environ` pass it. This is safe today only because AETHER never executes generated code.
* The incident in section 5 (a test writing into real data) was a test-configuration fault, now guarded by using the configured base URL.

## 8. Mission 3 design
`docs/MISSION_3_DESIGN.md`: Reviewer, Tester, sandbox runner, repair loop, budgets, approval checkpoints B and C, acceptance criteria.
Isolation check on this machine (read-only, nothing installed): Windows 11 Home, hypervisor present, WSL 2 installed with **no
distribution**, no Docker/Podman; Windows Sandbox and Hyper-V VMs unavailable on Home. Recommendation: rootless Podman in a WSL2
distribution (Docker as the alternative). **Needs your decision before anything is installed.**

## 9. Three-mode proposal
`docs/THREE_MODE_ARCHITECTURE.md`: one pipeline with a mode setting; Manager, Planner, Architect core, Developer, Reviewer, Tester,
provider layer and evaluation shared; Data and Experiment agents ML-only; Hybrid = ordered composition. Proposal only.

## 10. Remaining risks and limitations
0/4 with the baseline model (throughput-bound); Run B contaminated; Run A less instrumented; browser coverage incomplete (4 of 11
planned scenarios); the real-data test run from the incident remains; OneDrive sync of the project folder may lock files (untested);
the `..` check is covered only through overlapping layers.

## 11. Recommended next steps (your decisions)
1. Decide whether to delete the stray test run from your History/projects.
2. Decide on the isolation technology (Podman/WSL2 recommended) before any Mission 3 work.
3. Decide whether to evaluate `qwen2.5-coder:3b` (needs a download, about 1.9 GB, and a clean machine: close other programs first).
4. Optionally re-run Run B cleanly (nothing else running, memory freed) so there is an uncontaminated instrumented baseline.
5. Then: finish the four missing browser scenarios; fix the dead-worker detection (audit finding 5).
