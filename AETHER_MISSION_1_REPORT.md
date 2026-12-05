# AETHER 2.0, Mission 1 report: general-purpose engineering foundation (2026-12-05)

Branch `feature/aether-2-mission-1` (created from `feature/aether-overnight-mission-3` at `56c756b`). Nothing pushed or merged.

**One-paragraph truth:** this mission built and tested the *foundation* for general-purpose development (provider layer,
Architect, validated generation, strategy choice, retry), proved the existing template workflow is unchanged, and
audited the rest honestly. **AETHER cannot yet generate arbitrary applications end to end in practice**: the generative
path works with a capable model (proved with a fake model through the real Manager, store and workspace), but the only
allowed real model (`llama3.2:1b`) fails to write valid code, so it fails safely. The web app and API do not use the new path yet.

## 1. Initial repository state
Clean tree on `feature/aether-overnight-mission-3`, HEAD `56c756b`. Baseline re-run before any claim: see section 8.
Two of the owner's own dev servers (API on 8765, Vite on 5173) were running during the mission; I did not touch them.

## 2. Architecture findings
Full detail in `docs/AETHER_2_ARCHITECTURE_AUDIT.md`. Key: the Developer is template-only; orchestration is sequential
with checkpoints, failure isolation, resume and persistence but no retry/parallelism; no code-execution isolation exists
or is possible on this machine (no Docker); the persisted run schema is versioned, so new data went into `notes`.

## 3. Changes implemented, with the evidence for each
| Capability | Implementation | Test that proves it |
|---|---|---|
| Local-only, allow-listed model provider; failures never leak internals | `aether/llm.py` `OllamaProvider` | `test_aether2_architect_llm.OllamaProviderTests` (4) |
| Path validation reusable without touching disk (traversal, absolute, drive, NUL, bad type) | `aether/workspace.py` `check_relative_path` (Workspace behaviour unchanged) | `test_workspace` (9, existing, still pass), `SpecValidationTests.test_unsafe_or_invalid_files_are_refused` |
| Architect: strict, machine-readable architecture; unsafe model output never accepted | `aether/architect.py` `spec_from_dict`, `LLMArchitect`, `RuleBasedArchitect`, `FallbackArchitect` | `SpecValidationTests`, `RuleBasedArchitectTests` (all 16 feature combinations), `LLMArchitectTests` |
| Architect as an agent, stored with the run, survives save/load, tampering ignored | `ArchitectAgent`, `architecture_from_context` | `ArchitectAgentTests` (4) |
| Generated files are checked: syntax, JSON, size, forbidden calls (even via `import os as o` / `from os import system`), forbidden modules | `aether/codegen.py` `check_file` | `ExtractAndCheckTests` (4) |
| Generated files must fit together: local imports resolve, imported names exist, no invented packages | `check_consistency` | `ConsistencyTests` (3) |
| Retry with the reason; repair round; time budget; provider failure | `GenerativeDeveloper.generate` | `GenerationTests` (6) |
| All-or-nothing: a failed generation writes **nothing** | `AdaptiveDeveloperAgent.run` | `GeneratedProjectFlow.test_generation_failure_fails_the_run_and_leaves_no_partial_project` |
| Full path Requirement -> Planner -> Architect -> Checkpoint A -> approve -> files on disk, with recorded checksums, saved and reloaded | `build_project_agents` + real `ManagerAgent` and `RunStore` | `GeneratedProjectFlow.test_requirement_without_a_template_...` |
| Rejection after the architecture writes nothing and asks the model for no code | Manager checkpoint (unchanged) | `test_rejection_after_the_architecture_...` |
| Template still preferred; output **byte-identical** to the default pipeline; model writes no code | `AdaptiveDeveloperAgent._strategy` | `StrategyChoice.test_a_fitting_template_is_used_and_is_byte_identical_...` |
| With generation off, the pipeline is exactly today's and unsupported requirements fail as before | `build_project_agents(mode="off")` | `StrategyChoice` (2 more tests) |
| Retry wrapper: later success, exhausted retries, crash = failed attempt, failed attempts logged | `aether/orchestration.py` `RetryingAgent` | `RetryingAgentTests` (3) |

## 4. New and modified files
New: `aether/llm.py`, `architect.py`, `codegen.py`, `orchestration.py`; `tests/aether2_support.py`, `test_aether2_architect_llm.py`,
`test_aether2_codegen.py`, `test_aether2_pipeline.py`; `docs/AETHER_2_ARCHITECTURE_AUDIT.md`, `docs/AETHER_2_AGENT_CONTRACTS.md`; this report.
Modified: `aether/developer.py` (added `AdaptiveDeveloperAgent`; `DeveloperAgent` untouched), `aether/workspace.py` (extracted `check_relative_path`), `README.md`, `AETHER_DEVELOPMENT_LOG.txt`.
No frontend, API, schema or OpenAPI change.

## 5. Agent capabilities added
Architect (Foundation, opt-in). Developer gained a second, generative strategy (Foundation, opt-in). The other nine agents are
**not implemented**; their contracts and prerequisites are in `docs/AETHER_2_AGENT_CONTRACTS.md`. The matrix is in the audit.

## 6. Developer architecture
`AdaptiveDeveloperAgent` chooses per run: **template** if a tested template fits or the user overrode at Checkpoint A (delegates to the
unchanged `DeveloperAgent`); **generated** if no template fits, a validated architecture is in the run's notes and a provider is
configured; otherwise it fails exactly as before. The choice is recorded in `notes["developer_strategy"]` and in the event detail.
Generation: per-file prompt (requirement, architecture, file list, already-written files) -> `check_file` -> retry with the
reason -> `check_consistency` with one repair round -> write everything through `Workspace`, or nothing.

## 7. Security measures
Model output is untrusted and validated before use. File paths go through the same validator as templates and are checked
when the architecture is accepted, again at write time. Architecture limited to 15 files, 300-char fields, plain package names
only (no URLs or pip options); **AETHER installs nothing**. Provider is localhost-only with one allowed model. Forbidden
constructs in generated code are rejected. **Generated code is never executed, imported or compiled on this computer.** A container
sandbox (needed to run generated tests) is not built because Docker is unavailable; I did not substitute host execution.

## 8. Tests executed (exact)
| Command | Result |
|---|---|
| `python -m unittest discover -s tests` | **Ran 960 tests in 194 s, OK** (917 baseline + 43 new) |
| `python -m unittest discover -s tests -p "test_aether2_*.py"` | Ran 43 tests, OK |
| `cd frontend; npm test` | 9 files, 66 tests passed (jsdom) |
| `npx tsc -b`, `npm run lint` | clean |
| `npx playwright test` | **NOT re-run**: the owner's dev servers occupy ports 8765/5173 and the e2e config refuses to attach to them by design. The last passing run (11/11) was before this mission. Frontend, API and schema were not modified; the one shared-code change (`workspace.py`) is covered by the 960 backend tests, which include real-HTTP template runs. |
Real model (not a unit test): `llama3.2:1b` through the full pipeline for "Build an expense tracker to record my daily spending."
Planning + Architect: 123 s. The model produced an architecture that passed validation but listed **26 files** while the prompt asked for 3 to 15, so I
added a hard limit of 15 (test added). Generation: after 386 s it failed with `controllers.py could not be generated acceptably: Python syntax
error on line 1`; **0 files were written**, run status `failed`, reason shown. That was before the 15-file cap, so it was not re-run.

## 9. Known limitations
- Generation quality is bounded by the model: `llama3.2:1b` cannot write valid Python for this task. No claim of working general generation is made.
- The allow-list permits only `llama3.2:1b`; a code-capable model needs an owner decision and a download (not done: it needs network and disk).
- Generated projects are **not executed**, so "files are valid and consistent" is proven, "the project works" is not.
- Web app/API do not offer the generated path (the checkpoint still blocks requirements without a fitting template); the architecture is not shown in the UI.
- Architect supports Python projects only. Consistency checks cover imports, not behaviour.
- No parallel or dependency-aware execution.

## 10. Deferred work
UI/API surfacing; sandbox runner and Tester; Reviewer; Documentation; the four ML agents, Verification and Engineering Report; dependency graph; model allow-list change.

## 11. Git
Branch `feature/aether-2-mission-1`. Commits: `31aca3a` (foundation, tests, design docs, README); the report and log are in the commit that follows it (`git log` shows it). Not pushed.

## 12. Recommended next mission
1. Owner decision: allow one code-capable local model (for example a Qwen coder or DeepSeek coder size that fits your RAM) and pull it; then re-run the real-model evaluation.
2. Show the architecture and the proposed file list at the approval checkpoint (API + UI) and let `AETHER_GENERATION` apply to the web app.
3. Reviewer agent, then a Docker-based sandbox and Tester.
