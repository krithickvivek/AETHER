# AETHER Task Understanding Audit (Mission 2.6–2.9, inspection phase)

Status: read-only inspection. No application code was changed. Date: 2026-12-15, HEAD `6101fec` plus the uncommitted Mission 3 work.

## 1. How a request is understood today

| Stage | Where | What it actually does |
|---|---|---|
| Clean-up | `ManagerAgent.understand` (`aether/manager.py`) | Collapses whitespace; rejects an empty string. Nothing else. |
| "Intent" | `aether/feature_detection.py` | **There is no intent classification.** `detect_features` matches whole-word keywords in four families: `authentication`, `database`, `web_ui`, `api`. A requirement with none of those words gets `features = []`. |
| Planning | `aether/planner.py` `RuleBasedPlanner` | Eight fixed base steps for every request ("Implement the core functionality described in the requirement"), plus 3–4 fixed steps per detected feature. The text of the request never shapes a step. |
| Planning (optional) | `aether/ollama_planner.py`, `AETHER_PLANNER=ollama` | A local model writes the steps, validated by tier and quality checks. Needs Ollama; the only installed model is `llama3.2:1b`. |
| Agent selection | `aether/orchestration.py` `build_project_agents` / `agents_for_run` | Static list chosen by two settings, not by the task: Planner → [Architect if `AETHER_GENERATION=ollama`] → Developer → [Reviewer → Tester → Documentation if verification is on]. |
| Execution strategy | `aether/templates/__init__.py` `choose_template`; `AdaptiveDeveloperAgent` | Three templates (calculator, to-do web app, library REST API). A template is chosen only if the request contains a *project-type word* (e.g. "to-do", "calculator", "library"). Otherwise: generation by model if enabled, else the Developer fails. |
| Clarification | `DeveloperAgent.run` raises a `clarification_request` message to the User | Only when no template fits, and only after the plan was approved at Checkpoint A. |
| Existing code | none | `grep` for existing-project / repo-path / codebase handling in `aether/` and `aether_api/` finds nothing. Runs only ever write into their own `workspace/` (`aether/workspace.py`). |

## 2. Measured behaviour (real calls, default settings: generation off, verification off)

A scratch script (scratchpad `audit_probe.py`, temporary store, nothing persisted in the project) ran each prompt through `detect_features`, `choose_template` and the real `start_project` workflow.

| Prompt | Features detected | Template | Plan produced |
|---|---|---|---|
| Build an expense tracker. | none | no_match | generic 8 steps |
| Create a student attendance management application. | none | no_match | generic 8 steps |
| Debug a Python application. | none | no_match | generic 8 steps (a *build* plan) |
| Improve an API. | api | no_match | 11 steps, all "create" phrasing |
| Design a database schema. | database | no_match | 12 steps (builds a CRUD app) |
| Review a codebase. | none | no_match | generic 8 steps |
| Explain an existing project. | none | no_match | generic 8 steps |
| Create a REST API. | api | no_match | 11 steps |
| Build a to-do website where users can log in and save their tasks | auth, database, web_ui | **todo_web** | 18 steps |
| Fix the failing tests in my Flask project at C:/work/shop | none | no_match | generic 8 steps |
| asdf | none | no_match | generic 8 steps |

Every run reached `awaiting_approval` with `ok=True`. So:

1. **The system never says "I did not understand".** Nonsense ("asdf") and a debugging request both get a confident, generic build plan.
2. **Failure is deferred.** With generation off, an unrecognised request is only refused *after* the user approves the plan: the Developer returns "Unsupported requirement: no template fits it" (`aether/developer.py`). The user is asked to approve a plan that cannot be executed.
3. **10 of 11 prompts have no executable path** in the default configuration. Only the one that names a template's project type runs.
4. **Non-build intents are not representable.** Debug, review, explain, improve and design-only requests are all planned as "build a new project", because the pipeline has one verb. There is also no way to point a run at existing code.

## 3. The generation path does not close the gap yet

With `AETHER_GENERATION=ollama` the Architect and a model-driven Developer exist (`aether/architect.py`, `aether/codegen.py`; strict validation: AST parse, forbidden calls, import consistency, all-or-nothing write). The committed evaluation (`docs/model-evaluations/runB-llama3.2_1b-*.md`) on four general prompts (expense tracker, student attendance, inventory CLI, notes API) with `llama3.2:1b`: **0 of 4 completed**, time budget or truncation each time, ~700–940 s per attempt. The code says so itself: the 1b model "is not a capable code generator". A stronger code model is registered only as a candidate (`qwen2.5-coder:3b`), not installed here. So the machinery is sound and honest, but the capability on this machine is not there. That must be reported to users as a limitation, not hidden.

## 4. Root causes (ranked)

1. **No task-understanding layer.** Intent, requirements and scope are never extracted; the only structured signal is a four-family keyword match.
2. **Planner ignores content.** The rule planner cannot express a non-build task and cannot reflect the request's words.
3. **Capability is checked too late.** Feasibility is decided by the Developer after approval, not before the plan is shown.
4. **Single verb, single sandbox.** No read-only "analyse existing code" path; the Workspace only writes new files into a run folder (allowed suffixes `.py .md .txt .html .css .json .sql`, ≤ 50 files, ≤ 100 KB each).
5. **Agent list is configuration-driven**, not task-driven.
6. **Clarification is a dead end.** `clarification_request` is recorded and shown, but nothing turns the answer into a re-plan (the user must rephrase and start a new run).

## 5. Proposed design: a Task Understanding layer (maps to existing architecture)

Principle: a deterministic, offline-first layer that produces a *structured, inspectable* `TaskAnalysis`, optionally refined by a model when one is available, and that **states what AETHER can and cannot do before asking for approval**. No prompt-specific cases.

```
request ──▶ Understand ──▶ TaskAnalysis ──▶ Capability check ──▶ Plan (typed) ──▶ Checkpoint A ──▶ existing agents
            (new)          intent, goals,    (new, honest)        (modify          (reuse)          (reuse)
                           requirements,                           Planner)
                           assumptions,
                           open questions,
                           context refs
```

**TaskAnalysis (new dataclass, stored in `context.notes`, shown at Checkpoint A):**
- `intent`: one of a small closed set derived from the verbs/objects of the request, not from example phrases: `build_new`, `modify_existing`, `fix_defect`, `review`, `explain`, `design_only` (schema/API/architecture), `unknown`.
- `artifact`: what it concerns (web app, CLI, API, database, library, data/ML, unspecified), from generic noun vocab plus the existing four feature families.
- `requirements`: extracted clauses (verbs + objects), `assumptions` (each stated, each reversible), `open_questions`.
- `context_refs`: files/paths the user supplied or attached (see section 6).
- `confidence` and `basis` (which signals fired), so the UI can show *why*.

**Capability check (new, `aether/capabilities.py`):** maps `(intent, artifact)` to the execution routes that really exist now: `template`, `generate` (needs Ollama and a capable model: report readiness via the existing `OllamaProvider.ready()`), `analyse_existing` (new, read-only), `design_document` (new, text output), or `none`. If `none`, the run still produces a **useful result**: an explanation of the limitation and a concrete next step (e.g. "enable generation / install a code model", "attach the project folder for review"). This happens at Checkpoint A, not after approval.

**Clarification only when necessary:** ask only if an open question changes the route (e.g. `modify_existing` with no project attached). Otherwise proceed on stated assumptions. Reuse the existing `clarification_request` kind and message plumbing; add the missing step that accepts the answer and re-runs analysis (modify: `aether_api/decisions.py`).

**Dynamic agent selection (modify `agents_for_run` / `build_project_agents`):** the agent list becomes a function of `TaskAnalysis.route` plus the existing settings. Examples that use only agents that exist: `review` → Context → Reviewer → Documentation; `explain` → Context → Documentation; `design_only` → Planner → Architect → Documentation; `build_new` unchanged. No new agent is required for any of these.

**Plan (modify `Planner`):** keep `RuleBasedPlanner` for `build_new`; add typed step templates per intent so that a review plan is not a build plan. The Ollama planner remains optional and validated.

**Verify and report (reuse):** Reviewer/Tester/Documentation already verify and report honestly; the new routes feed them real artifacts. The final report states what was and was not done.

## 6. Safety prerequisite for "use repository context"

Reading an existing project needs a deliberate, bounded design: an explicit user-chosen folder or upload, read-only, size/file-count limits like `Workspace`, copied into the run folder (never mutated in place), filtered by the same suffix allow-list, and passed through the existing `SafetyAgent`. **Decision needed from the user** (section 5 of the roadmap): path-on-disk vs upload, and any allow-listed root. Nothing should read arbitrary paths from a request string.

## 7. Verification plan for the future implementation

- Table-driven tests over *categories* of requests (intent × artifact), not the example prompts; at least one hold-out set of phrasings never used while developing.
- Property tests: no request yields a plan the capability check would refuse; every refusal carries a next step.
- Regression: existing `test_planner`, `test_feature_detection`, `test_template_fit`, `test_templates`, `test_execution_path`, `test_api_create_run` stay green; default behaviour for template requests is unchanged.
- UI: Checkpoint A shows intent, assumptions, route and limitation; e2e covers an unsupported request ending in a useful explanation.

## 8. What stays unverified / not claimed

- No new capability was built or measured in this phase.
- Quality of any model-assisted understanding is unmeasured; only `llama3.2:1b` is installed, and the repo's own evaluation shows it is weak for generation. The deterministic layer must stand on its own.
