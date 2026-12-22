# AETHER Missions 2.6–2.9: Revised Roadmap (v2)

Supersedes the first roadmap. Planning only; nothing is implemented. Architecture detail (data model, API, events, migration risks) is in `AETHER_PROJECT_ARCHITECTURE.md`.

## 1. Product decisions now fixed

| # | Decision | Effect |
|---|---|---|
| 1 | Existing projects come from an **explicitly selected local folder**, read-only, validated, limited, symlink-safe, with default exclusions; nothing executed; no modification without explicit approval | Ingestion design in architecture section 5 |
| 2 | **Hand-built SVG** graph, no library | Studio (2.8) |
| 3 | **Keep 1.5 s polling** | Cursor-based conversation polling only |
| 4 | **User posting is core**, routed through the real Manager; never fabricate | Architecture section 4.3 |
| 5 | **Verify licence before installing a model; no non-commercial default** | Section 5 below |
| 6 | **Automatic persistent project groups**, tasks inside them, rooms as filtered views | Architecture sections 3–4 |

## 2. Revised mission order and one recommended adjustment

| Mission | Scope |
|---|---|
| **2.6** General task understanding and execution | Task understanding + capability check, read-only ingestion, model licence evaluation. **Recommended first slice "P0: Project core"** (see below) |
| **2.7** Automatic project workspaces and Agent Rooms | Project UI, follow-up routing, rooms, user posting, dynamic membership |
| **2.8** Full-screen Orchestration Studio | Hand-built SVG canvas on project/task data |
| **2.9** Agent capability improvements and verification | Conversational, record-grounded agent handlers; agent identity/inspector; verified sandbox; model adoption if justified |

**Adjustment needing your confirmation:** ingestion, follow-up detection and "a task belongs to a project" all need the Project entity, which your order places in 2.7. I recommend building only the *data model, naming, read APIs and migration* of the project (P0) at the start of 2.6, and leaving all project/room UI to 2.7. Without P0, 2.6 would have to store imports per run and then migrate them, which is the riskier path.

## 3. Dependency graph

```
P0 Project core ──▶ 2.6 understanding + ingestion ──▶ 2.7 projects UI + rooms + user posting ──▶ 2.8 Studio
        │                         │                                │
        │                         └─ capability check ─────────────┴──▶ 2.9 conversational agents
        └─ lock order, schema, jobs admission
```
External dependencies: none new for code (standard library + existing stack). Optional runtime: Ollama (present), a code model (section 5), Docker/Podman (absent here; the sandbox stays unverified).

## 4. Phase plans (Reuse / Modify / New)

### P0: Project core (first slice of 2.6)
| Step | Change | Kind |
|---|---|---|
| P0.1 | `aether/projects.py`: `Project` record, `ProjectStore` (create/load/list/rename, atomic writes, project lock), schema kind `project` through `aether/schema.py` | **New** (reuses `fileio`, `schema`, lock pattern) |
| P0.2 | Naming (user-given / inferred 2–4 words / generic) | **New**, in `aether/projects.py` |
| P0.3 | `project_id` on runs via accessor over `notes` (no schema bump by default); `task_title`, `sequence` | **Modify** `ProjectContext` helpers, `RunView` additive fields |
| P0.4 | Task→project assignment at `POST /runs` (optional `project_id`; server returns it); one-active-task-per-project admission | **Modify** `runs.py`, `jobs.py`, `decisions.py` |
| P0.5 | Read endpoints `GET /projects`, `/projects/{id}`; legacy runs remain "ungrouped" | **New** router |
| P0.6 | Tests: naming categories + hold-out, lock order, legacy-load, v1 records unchanged, contract (`EXPECTED_ENDPOINTS`, `WRITE_ROUTES`) | **New** |

### Mission 2.6: Task understanding and execution
| Step | Change | Files | Kind |
|---|---|---|---|
| 6.1 | `TaskAnalysis` + deterministic analyser (intent, artifact, requirements, assumptions, open questions, confidence, basis, follow-up decision) | `aether/understanding.py` | **New** |
| 6.2 | Capability check → real routes (`template`, `generate`, `analyse_existing`, `design_document`, `explain`, none) with limitation + next step shown **before** approval | `aether/capabilities.py` | **New** |
| 6.3 | Manager records analysis as its first step; typed plans per intent | `manager.py`, `planner.py` | **Modify** |
| 6.4 | Task-driven agent list | `orchestration.py` | **Modify** |
| 6.5 | Clarification answers re-run analysis (only when the answer changes the route) | `decisions.py`, `runs.py`, `security.py` | **Modify** |
| 6.6 | Ingestion: validator, scanner, snapshot, index, limits/exclusions in Settings | `aether/ingest.py`, `runtime_settings.py`, `aether_api/routers/projects.py` (`POST /projects/import`) | **New** |
| 6.7 | Context agent serves excerpts/index; Reviewer reviews `source/`; Safety guards reads | `context_agent.py`, `reviewer.py`, `safety.py` | **Modify** |
| 6.8 | Review / explain / design-only routes end-to-end with existing agents | existing | **Reuse** |
| 6.9 | Checkpoint A shows intent, assumptions, route, limitation, follow-up decision | `ApprovalsPage.tsx`, `PlanningPage.tsx` | **Modify** |
| 6.10 | Ingestion tests: traversal, symlink, **junction/reparse point**, OneDrive placeholder, oversize, binary, secret-named files, exclusions, root validation, "nothing executed" (a fixture with a malicious `setup.py`/`conftest.py` proving it is never run), original folder unchanged (hash before/after) | `tests/test_ingest.py` | **New** |

Acceptance: all categories of request end with an executable route or an explicit limitation + next step before approval; template behaviour unchanged; original folder byte-identical after ingestion; no example prompt hard-coded (test scans source).

### Mission 2.7: Project workspaces and Agent Rooms
| Step | Change | Kind |
|---|---|---|
| 7.1 | Project switcher, project list/detail pages, import dialog, history grouped by project | **New** + **Modify** `AppShell`, `HistoryPage`, `DashboardPage` |
| 7.2 | Follow-up routing UI (default = current project; ask only when ambiguous) | **Modify** prompt entry |
| 7.3 | Task working copy seeded from project workspace; promotion at an approval checkpoint | **Modify** `Developer` entry path only (agents unchanged), `decisions.py` |
| 7.4 | `projects/{id}/conversation.jsonl` store + merged feed API with cursor, room filter and search | **New** |
| 7.5 | Rooms UI (`#general`, `#planning`, `#development`, `#review`, `#testing`, `#system`), threads via `parent`, user/agent/system styling, traceability line (project, task/execution ID, message ID, event) | **New** UI on `conversations.ts`, `CommunicationWorkspace` |
| 7.6 | `POST /projects/{id}/messages` + Manager routing table; new kind `user_message`; honest "cannot answer yet" notices | **New**/**Modify** `manager.py`, `messages.py`, `schemas.py`, `security.py` |
| 7.7 | Dynamic membership records (join time, reason, task) | **New** |
| 7.8 | Tests: routing table, no fabricated replies (a posted message with no capable agent yields only a Manager notice), merged-feed ordering/dedup, concurrency of two posters, Playwright round trip with a real backend | **New** |

### Mission 2.8: Orchestration Studio
Hand-built SVG canvas (pan/zoom/fit, keyboard operable), full-screen route, node selection → inspector, edges **only** from recorded relations (hand-offs, delegations, direct messages), message-flow highlight for newest/open tasks, failure overlay, project-wide view across tasks, responsive fallback to the existing graph. First extract the edge derivations from `AgentGraph.tsx` into a shared module with tests (**Modify**), then **New** canvas.

### Mission 2.9: Agent capability and verification
1. **Conversational handlers**, deterministic and record-grounded first: Reviewer explains a finding, Tester explains its report and why tests were not run, Developer lists files and plan coverage, Architect explains its recorded `decisions`, Planner explains steps, Manager summarises state. Each reply cites message/event IDs. (**Modify** agents to implement `handle`.)
2. Optional model-written replies, only when a model is ready, labelled with the model name.
3. Agent identity (icon + accent + role), inspector with latest contribution and artifacts, activity `since`/task, generation progress (6.x data) (**Modify** `agentMeta`, `run_states`, `AgentInspector`).
4. Corrections coordinated through the existing correction loop, extended only where a deterministic fix exists.
5. Verification: if Docker/Podman becomes available, run the sandbox end to end and record it; otherwise it stays documented as unverified.
6. Specialist agents: still none added; revisit Database/Debugging per the capability matrix once ingestion and a real runner exist.

## 5. Code model: licence verification and alternatives (no install yet)

Rule: nothing is installed, and no model with non-commercial terms becomes the default. Findings so far come from public pages (not the licence files). **Before any download I will fetch and read the exact LICENSE/model card of the specific tag, and record the text and date in `docs/MODEL_LICENSES.md`**; the Ollama tag's licence can differ from the upstream repo, so I will check both.

| Candidate | Licence (as found) | Commercial use | Fit for this machine (≈15.7 GB RAM, evaluation saw as little as 0.13 GB free) | Verdict |
|---|---|---|---|---|
| `llama3.2:1b` (installed) | Llama 3.2 Community License | Yes, with conditions (attribution, AUP, 700M-MAU clause) | Runs | Keep as fallback; evaluation shows 0/4 generation |
| Qwen2.5-Coder **3B** (registered candidate) | **Qwen Research License** per the Qwen model table | **No / research only** | Medium | **Must not be default.** Evaluation-only, and only if you accept research terms |
| Qwen2.5-Coder **1.5B** | Apache 2.0 per the Qwen blog table (HF card for 1.5B not confirmed in my search) | Yes | Light | Verify card; likely too weak for whole-project generation but good for small files |
| Qwen2.5-Coder **7B** (Instruct) | Apache 2.0 per the Qwen blog and HF card metadata | Yes | ≈5 GB at 4-bit; tight alongside other apps | **Leading candidate**; the repo had deferred it only as "out of Mission 2 scope" |
| IBM Granite Code 3B/8B | Apache 2.0 per IBM sources (original 2024 release; newer Granite releases and the Ollama packaging not confirmed) | Yes | 3B light, 8B tight | Alternative; confirm exact tag |
| StarCoder2 | BigCode OpenRAIL-M (not verified in this pass) | Allowed with use restrictions | – | Not evaluated; restrictions need review |
| DeepSeek-Coder, Codestral etc. | not checked | – | – | Out unless needed; Codestral's licence is known to restrict production use (to be confirmed) |

Trade-offs: permissive licence and capability both matter, but RAM is the binding constraint on this machine; the existing evaluation harness (`aether/evaluation.py`, `docs/model-evaluations/`) is the way to compare candidates on the same prompts. Proposed procedure: read licence → register profile with `status=CANDIDATE` (existing `model_registry.py`) → you approve the download (size stated) → run the evaluation harness → promote to default only if Apache-2.0/MIT-class **and** measurably better, else keep deterministic routes and honest limitation messages. Task understanding (2.6) must work without any model.

## 6. Verification plan (every mission)
Backend `unittest` (full), `vitest`, `tsc -b`, `eslint`, targeted and isolated Playwright, plus a real-browser check against a real backend run; honest report of failures; dev log appended; no Git operations by me.

## 7. Key risks (see architecture §9 for the full table)
Schema/rollback compatibility (mitigated by `notes`-based `project_id`), wrong follow-up grouping (ask when ambiguous), ingestion safety on Windows (explicit junction/placeholder tests), agents that cannot yet converse (honest notices until 2.9), model capability on this hardware.

## 8. Open items for you
1. Confirm the **P0-first adjustment** (project data model at the start of 2.6, UI in 2.7).
2. Confirm proposed ingestion defaults (2 000 files / 256 KB per file / 25 MB total, configurable) and that **applying changes back to the original folder is out of scope** until you ask.
3. Confirm one **active task per project** (chat stays available meanwhile).
4. Approve reading licence texts and, later, a specific download (name and size will be stated first).

## 9. Final owner decisions (2026-12-15) — these override anything above that differs

1. **P0 Project core is approved as the first slice of 2.6**, kept minimal: persistent project record and identity, automatic creation and 2–4-word naming, `project_id` association with executions, basic read APIs, backward compatibility with existing runs. No project workspace UI and no rooms until 2.7.
2. **Ingestion defaults approved:** 2,000 files, 256 KB per file, 25 MB total, all configurable. Required: show included and excluded counts, explain every exclusion, show a **snapshot summary the user accepts before the snapshot is kept**, never truncate silently, report limit violations clearly and let the user adjust selection or limits. Writing back to the original folder stays out of scope.
3. **One active *mutating* execution per project.** Conversation (questions, status, talking to the Manager) stays available while a task runs. A second task that would modify the same project workspace is **queued or refused until the first finishes**; read-only tasks (review, explain) are not blocked. Admission decides by the task's route (mutating vs read-only), not by a blanket lock.
4. **Model research approved for documentation only.** Recorded in `docs/MODEL_LICENSES.md`. No download, install or default change without separate approval.
