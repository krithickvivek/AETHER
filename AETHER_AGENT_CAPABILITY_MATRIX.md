# AETHER Agent Capability Matrix (Mission 2.6–2.9, inspection phase)

Sources: `aether/orchestration.py` `AGENT_CATALOG`, the agent modules, and `tests/`. Test counts are the number of `def test_` in the most relevant files (a rough indicator, not coverage). Nothing here was changed; no code was executed against a real container.

## 1. Matrix (agents that exist)

| Agent | Module | Real responsibilities | Tools it actually uses | Inputs → outputs | LLM | In workflow | Tests (main files) | Known limitations |
|---|---|---|---|---|---|---|---|---|
| **Manager** | `manager.py`, `bus.py`, `messages.py` | Run pipeline in dependency order; checkpoints; one bounded revision (`MAX_REVISIONS = 1`); records every delegation/response/approval | Message bus, `ProjectContext`/`RunStore` | Requirement, agent results → events, messages, approvals | None | Always | `test_collaboration` (32), `test_dependency_orchestration` (17), `test_communication` (20), `test_pipeline` | "Understanding" is `detect_features` keyword match only; agent list is static; no re-planning |
| **Planner** | `planner.py`, `ollama_planner.py` | Turn brief into phased plan | Rule tables; optional Ollama | Brief → `Plan` | Optional (`AETHER_PLANNER=ollama`, `llama3.2:1b`) | Always | `test_planner` (8), `test_ollama_planner` (43), `test_planner_malformed_output` | Rule plan is the same 8 steps for any request; cannot express debug/review/explain; LLM plan quality weak on a 1b model |
| **Architect** | `architect.py` | Produce a validated `ArchitectureSpec` (type, stack, modules, entities, endpoints, file list, decisions) | LLM with one retry; rule fallback | Brief, plan → spec | Yes (fallback to rule) | Only when `AETHER_GENERATION=ollama` | `test_aether2_architect_llm` (16) + 1 more | Rule fallback names no entities by design; spec quality tracks the model; not scheduled by default |
| **Developer** | `developer.py`, `codegen.py`, `templates/` | Write files into the run workspace after approval; template or model generation; restore files for review-driven correction | Workspace (path/type/size rules), `ast` checks, Safety guard | Approved plan (+spec) → files | Optional (generation) | Always | `test_developer` (11), `_failures` (6), `test_template_smoke` (39), `test_aether2_codegen` (13), `test_templates` (15) | 3 templates only; generation 0/4 on the repo's own `llama3.2:1b` evaluation; corrects only rules `file-missing`/`file-modified`; cannot edit existing projects; file-type allow-list and 50-file cap |
| **Reviewer** | `reviewer.py` | Static, read-only review: syntax, unsafe calls/imports, secrets, SQL injection risk, swallowed exceptions, plan/architecture coverage | `ast`, pattern rules | Files, plan, spec → verdict + findings | None | `verification` ≥ `review` | `test_reviewer` (26) | Python/HTML/JSON-centric static rules; no data-flow analysis; findings are rule-based, not semantic |
| **Tester** | `tester.py`, `sandbox.py` | Discover tests; run only inside Docker/Podman with no network; report passed/failed/skipped/not-run | Container runtime | Files → `TestReport` | None | `verification = review+test` | `test_tester` (29), `test_sandbox` (25) | **Never executed on a real container in this environment** (no Docker/Podman). Default off; reports "found but not run". Real execution is unverified here |
| **Documentation** | `documentation.py` | Engineering report from what was built/verified, including what was *not* verified | Context data only | Plan, spec, files, review, tests → report | None | `verification` ≥ `review` | covered in 5 test files (e.g. `test_verification_pipeline` 21) | A summariser of recorded facts; no prose generation, no API docs, no README rewriting |
| **Context** (service) | `context_agent.py` | Assemble task-specific context on request; says what is missing | Memory agent, run record | `info_request` → package with refs | None | Answers only when asked | `test_agent_collaboration` (43, shared) | Selects by simple relevance rules; no semantic retrieval; no repository indexing |
| **Memory** (service) | `memory.py` | Store only approved, reviewed, non-failing outcomes with provenance; retrieve | `memory.json` | Direct retrieve / finished run → memories | None | Answers only when asked | same | Keyword retrieval; scope is project outcomes, not code knowledge |
| **Safety** (service) | `safety.py` | Allow/block/escalate proposed actions using workspace, review, sandbox rules; never executes | Existing rule modules | `safety_check` → decision | None | Answers only when asked | same | Rule-based; guards only what agents ask it about |
| **Demonstration** (Mission 3) | `demonstration.py` | Labelled, opt-in fault injected to show the correction loop | Workspace | Run → marker comment | None | Opt-in, template runs, verification on | `test_demonstration` (4) | Demo only; not a product agent |

Planned in the catalog and **not built**: Dataset Intelligence, ML Planning, Experimentation, Model Evaluation, Verification, Engineering Report (the machine-learning domain). They must not be shown as capabilities.

## 2. Cross-cutting observations

1. **Only three agents can use a model** (Planner, Architect, Developer), and only on the generation path. Everything else is deterministic, which is a strength (auditable) and a limit (no semantic judgement).
2. **Execution is template-bound by default.** The agents are real; the *breadth of tasks they can finish* is three templates.
3. **Agents are not task-selected.** The set is chosen by two settings (generation, verification), not by what was asked.
4. **No agent can read existing code.** Reviewer and Tester only look at files the Developer wrote in the run.
5. **Honest reporting is a consistent strength**: unavailable/not-run states exist for the Tester and are surfaced in the UI.

## 3. Do additional specialist agents add value?

Criterion: a new agent is justified only if it has a distinct input, output, and verifiable behaviour that no existing agent or mode can provide.

| Proposed | Verdict | Reasoning |
|---|---|---|
| **Architect** (additional) | **No new agent.** One exists. | Gap is that it is off by default and only runs on the generation path. Fix by routing (run it for `design_only`/`build_new` when a model is ready), not by adding another. |
| **Database** | **Not now.** | No data-modelling capability to give it beyond the Architect's `entities` and the `database` feature. Becomes justified only if a deterministic schema validator exists (parse `schema.sql`/DDL, check keys/indexes/normalisation) with tests. Start as a Reviewer rule-set and an Architect output; split out later if it earns it. |
| **Debugging** | **Not now; premise missing.** | Needs existing-code ingestion and a runner (real sandbox). Without them it would be a Reviewer plus a prompt. Revisit after `analyse_existing` and a verified sandbox exist; likely a *mode* of Developer+Tester (reproduce → fix → re-run), not a new identity. |
| **Documentation** (additional) | **No.** One exists. | Extend the existing one (API docs, README refresh) once there is content to document. |
| **Task Understanding / Intake** | **Not an agent.** | This is a deterministic layer in front of the Manager (see audit). Making it an agent would add messages without adding capability. Optionally surface it as the Manager's first recorded step. |

Net recommendation: **add zero agents in 2.6–2.9.** Add capabilities to existing agents and a routing layer; reconsider Database and Debugging when their prerequisites are real and tested.

## 4. Missing specialist capabilities (ordered by value)

1. Read-only ingestion of an existing project (enables review, explain, fix, improve).
2. A real, verified sandbox run of tests (Docker/Podman) — currently unverified on this machine.
3. A capable code model installed and evaluated (registry candidate `qwen2.5-coder:3b`; licence note: research/non-commercial).
4. Task-driven agent selection.
5. Semantic code understanding (symbol index) for Context.
