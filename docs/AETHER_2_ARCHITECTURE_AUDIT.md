# AETHER 2.0 architecture audit

Audited 2026-12-05 on branch `feature/aether-2-mission-1`, from commit `56c756b` (clean tree). Method: read the code and
traced each execution path; "implemented" below means the path runs and a test exercises it, not that a class exists.

## 1. How a run really executes

```
POST /api/v1/runs  ->  aether_api/planning.py  ->  aether_ui.workflow.start_project()
   Manager.run_pipeline(requirement, [PlannerAgent, DeveloperAgent], store)
     Manager.understand()            keyword feature detection (authentication, database, web_ui, api)
     PlannerAgent -> Planner         RuleBasedPlanner, or FallbackPlanner(OllamaPlanner -> RuleBasedPlanner)
     DeveloperAgent has checkpoint "A": the Manager records a WAITING event and sets AWAITING_APPROVAL
POST /runs/{id}/approve -> aether_api/decisions.py -> Manager.approve() then Manager.resume(project_agents(store))
     DeveloperAgent.run()            choose_template() -> template.render() -> Workspace.write_text() per file
```

Every step is saved by `RunStore` (context.json + events.jsonl, atomic writes, per-run file lock) and shown by the React
UI through the API. State lives in `ProjectContext` (`aether/context.py`, versioned schema in `aether/schema.py`).

## 2. Findings

### Existing capabilities (verified by running them)
- Manager -> Planner -> approval -> Developer over real HTTP and in a real browser (11 Playwright tests, Mission 3).
- Failure isolation (a failed agent skips the rest), rejection cancels, resume of an approved-but-unfinished run, no
  double execution (per-run lock, 409 on a second decision), persistence after every step, history, read-only mode.
- Path safety: `Workspace` refuses absolute paths, `..`, symlink escapes, unknown file types, oversized files and more than 50 files.
- The Ollama planner is localhost-only, one allowed model, strictly validated, with fallback and a recorded reason.

### Incomplete or limited
- **The Developer cannot write code.** It picks one of three tested templates by keyword (`aether/templates`), or fails
  with "Unsupported requirement". Plan step text is only used to compute which file "covers" which step.
- The Planner's plan is advisory: nothing downstream consumes its steps beyond coverage mapping.
- Only the three template requirements can be approved in the UI; anything else is blocked at the checkpoint (`no_template_fits`).
- Orchestration is strictly sequential. There is no retry, no dependency graph, no parallel execution.
- `AgentResult.updates` is applied even when the agent FAILED (intended: the template Developer reports partly written files).

### Technical debt / duplication
- `aether_ui/theme.py` hardcodes `AVAILABLE_AGENTS = ["Manager", "Planner", "Developer"]`; the React Orchestrator hardcodes four stages.
- `ProjectContext.notes` is `dict[str, str]`: the only place to attach new structured data without a schema bump.
- Two front ends (Streamlit and React) share the core; the Streamlit path is legacy.

### Security and reliability risks
- **No isolation exists for running generated code, and none is available on this machine (no Docker).** Today this is
  safe only because AETHER never runs generated code. Any feature that would run it needs a container-grade sandbox.
- Model output is untrusted. Today the only model output is plan text (rendered as text, never executed).
- Generated dependencies would need an allow-list or explicit approval before anything installs them. AETHER installs nothing.

## 3. Agent implementation matrix

Legend: **Implemented** = runs end to end and is tested. **Foundation** = real code and tests exist, but it is not yet
reachable from the UI or is opt-in. **Not implemented** = no code. Agents 4 to 13 were not in the original college
proposal's three-agent core except where noted; items 12 and 13 are roadmap additions beyond the proposal.

| # | Agent | Status after Mission 1 | Evidence |
|---|---|---|---|
| 1 | Manager | Implemented | `aether/manager.py`, ~900 older tests |
| 2 | Planner | Implemented (rule-based; Ollama experimental, ~1 in 4 AI plans pass validation) | `aether/planner.py`, `ollama_planner.py` |
| 3 | Developer | Implemented for 3 templates; **generative path Foundation** | `aether/developer.py`, `aether/codegen.py` |
| 4 | Architect | **Foundation**: rule-based + LLM, validated, stored with the run, opt-in pipeline | `aether/architect.py`, `tests/test_aether2_architect_llm.py` |
| 5 | Reviewer | Not implemented (contract designed) | `docs/AETHER_2_AGENT_CONTRACTS.md` |
| 6 | Tester | Not implemented (contract designed; needs a sandbox first) | same |
| 7 | Documentation | Not implemented (contract designed) | same |
| 8 | Dataset Intelligence | Not implemented (contract designed) | same |
| 9 | ML Planning | Not implemented (contract designed) | same |
| 10 | Experimentation | Not implemented (contract designed; needs a sandbox) | same |
| 11 | Model Evaluation | Not implemented (contract designed) | same |
| 12 | Verification (roadmap addition) | Not implemented (contract designed) | same |
| 13 | Engineering Report (roadmap addition) | Not implemented (contract designed) | same |

## 4. Safest implementation sequence (and what Mission 1 did)

1. Extract path validation so a model-made file list can be checked without touching the disk. **Done** (`check_relative_path`).
2. Provider interface, local-only. **Done** (`aether/llm.py`).
3. Architect with strict validation, stored in `notes` (no schema change). **Done.**
4. Generation pipeline: per-file check, consistency check, all-or-nothing write. **Done.**
5. Developer strategy choice that leaves the template path byte-identical. **Done**, proven by a test that compares file hashes.
6. Retry wrapper and an opt-in pipeline builder (default unchanged). **Done.**
7. Surface the architecture and the generated strategy in the API and UI checkpoint. **Deferred** (needs UI work and an OpenAPI change).
8. Sandboxed execution of generated tests. **Deferred** (needs Docker or equivalent, which is not installed here).
9. Dependency-aware / parallel execution, remaining agents. **Deferred.**
