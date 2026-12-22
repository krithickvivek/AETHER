# AETHER Product Gap Analysis (Mission 2.6–2.9, inspection phase)

> **Superseded in part (2026-12-15):** the owner's decisions (user posting is core, project groups, folder ingestion, revised mission order) replace the "defer user posting" and phase order recommendations below. See `AETHER_MISSION_2_9_ROADMAP.md` (v2) and `AETHER_PROJECT_ARCHITECTURE.md`.

Read-only inspection of HEAD `6101fec` plus uncommitted Mission 3 work. Every "reuse / modify / new" label refers to a real file. Companion documents: `AETHER_AGENT_CAPABILITY_MATRIX.md`, `AETHER_TASK_UNDERSTANDING_AUDIT.md`, `AETHER_MISSION_2_9_ROADMAP.md`.

## 0. Architecture facts that constrain every proposal

- **Single source of truth for agent activity:** each run's `ProjectContext` (`aether/context.py`): `events` (agent, action, status, detail, time) and `notes["agent_messages"]` (structured messages, capped at 400, `aether/messages.py`). Presenters (`aether_api/presenters.py`, `aether/directory.py::run_states`) derive everything the UI shows. Nothing is invented for display.
- **No push channel.** The frontend polls `GET /api/v1/runs/{id}` (1.5 s while live, 10 s when waiting for approval). There is no SSE/WebSocket.
- **Messages are per run.** There is no cross-run conversation store, no "room" entity, and the only human input into a run is approve/reject (+ override/demonstration choices). Users cannot post free text to an agent.
- **Agents are a fixed vocabulary** (Manager, Planner, Architect, Developer, Reviewer, Tester, Documentation + services Context, Memory, Safety), one Lucide icon each (`frontend/src/features/shared/agentMeta.tsx`).
- **Frontend**: React/Vite/TS, TanStack Query, react-router, **no graph/canvas library** (dependencies: react, react-router-dom, @tanstack/react-query, lucide-react). Routes: dashboard, agents, orchestrator, planning, approvals, execution, files, history, settings.

## 1. Agent visibility

| Wanted | Today | Gap | Source of truth | Plan |
|---|---|---|---|---|
| Distinct identities/roles | Icon + name; role text in `AGENT_CATALOG` (served by `/agents`) | No avatar/colour identity; role shown only on Agents page | `AGENT_CATALOG` | **Modify** `agentMeta.tsx` (identity = icon + stable accent token + role line); reuse everywhere via `AgentTag` |
| Real-time activity | States: idle, queued, working, waiting, completed, failed, skipped, unavailable (`run_states`) | Polling only; no "reviewing" distinct from "working"; no elapsed time | Events + task records | **Reuse** states; **modify** `run_states` to add `since` (time of the pending delegation) and `activity` (the real delegated task title). "Reviewing" is *the Reviewer working*, so label by agent+task, don't invent a state |
| Current task / progress | `task` string for pending delegation; generation emits per-file progress through the job | Progress exists only for model generation (file i of n) | `progress` callback in `AdaptiveDeveloperAgent`, job events | **Reuse**; surface it on the agent card; show "no progress data" otherwise (never a fake bar) |
| Communication visibility | `CommunicationWorkspace`, Direct filter, conversations model | Per-run only | messages | **Reuse** |
| Latest contribution | `AgentInspector` lists raised issues | No "last output" summary | last event detail + produced payload | **Modify** `AgentInspector`: last event, last message sent/received, artifacts (files, findings) |
| Execution history | Trace/Events tab | Per run; no per-agent cross-run history | `history` store | **Modify** (small): agent-filtered history from existing run records; **new** only if cross-run query needed |
| Failed state clarity | failed / unavailable / skipped with detail | Good; keep | – | Reuse |

Risk: "real-time" is 1.5 s polling. Honest label: *near-real-time (polling)*. SSE would be a new backend capability and is optional.

## 2. Full-screen Orchestration Studio

Today: `AgentGraph.tsx` is a fixed horizontal row with arcs above/below (hand-offs, Manager delegations, direct messages). No zoom/pan/fit, not full-screen, not a layout engine.

| Need | Plan |
|---|---|
| Full-screen route | **New** route `studio/:runId?` in `App.tsx`; **new** `features/studio/` page. Reuse `useRun`, `agent_states`, `handoffs`, `messages`. |
| Large interactive graph | **New** SVG canvas component with its own pan/zoom/fit (pointer events + transform). No new dependency is required; a dependency (e.g. a graph library) is a decision for the user. |
| Nodes/edges | Nodes = agents in the run (`in_run`). Edges = **only** recorded relations already used by `AgentGraph`: hand-offs, Manager delegations, direct messages. Reuse the same derivations (extract from `AgentGraph.tsx` into a shared module: **modify** for reuse, behaviour unchanged). |
| Message-flow indicator | Highlight edge for the newest message / open conversation; animate only while a task is open (existing rule). |
| Inspection, failure visibility | **Reuse** `AgentInspector`, `Status`, `nodeView`. |
| Responsive | Studio falls back to the existing graph list below a width threshold; tested at mobile width like Settings. |

No decorative connections: edge list is generated from data; a test asserts edge count equals recorded relations.

## 3. Agent Rooms (group chat)

Today there are conversations (request/response chains) per run with categories and direct/mediated distinction, but **no rooms, no user posting, no cross-run view**.

Design that stays honest and reuses the bus:
- A **room is a filtered view over real messages**, not new storage: General (all), Planning (Planner/Architect/Manager planning tasks), Development (Developer), Review (Reviewer correction loop), Testing (Tester), System (Manager/Safety/notices/escalations). The classification is a pure function of sender, recipient and kind (**new**, `features/shared/rooms.ts`, mirrored/validated by a backend test if exposed). Nothing is fabricated: empty rooms say so.
- Reuse: `conversations.ts`, `CommunicationWorkspace.tsx`, `MessageFeed`, URL state (`?conv=`, `?task=`, `?agent=`). Add: search (text/sender/kind/run), filter chips, traceability line (run id, task id, message id, event index; all already in the message).
- Identity/avatars: from section 1.
- **User messages:** today none exist. Showing the human distinctly is free (`User` sender already used for approvals/clarifications). *Posting* free text would be a **new** write endpoint, a new message kind, a recipient that handles it (the Manager has no behaviour for free text), and entry in `WRITE_ROUTES`/contract tests. **Recommend deferring** until Task Understanding (2.9) can act on a user's reply; otherwise it would be a chat box that does nothing, which the rules forbid.
- Cross-run rooms (a persistent "General" across runs): would need a new store. Not recommended; keep rooms per run, with the run switcher already present.

## 4. Agent capability audit
See the matrix. Headline: 10 real agents, 3 can use a model, only 3 project templates, no existing-code ingestion, sandbox execution unverified here, 6 planned ML agents not built.

## 5. General-purpose task understanding (highest priority)
See the audit. Headline: 10 of 11 sample prompts get a generic build plan and no executable path; failure is deferred until after approval; there is no intent concept and no way to review/explain/debug existing code.

## 6. Prioritised gaps

| # | Gap | Impact | Effort | Risk |
|---|---|---|---|---|
| 1 | Task understanding + capability check at Checkpoint A | Highest: fixes the core "fails on ordinary prompts" problem honestly | High | Medium (touches planner, manager, decisions, UI) |
| 2 | Existing-project ingestion (read-only) | Unlocks review/explain/fix | Medium–High | **Security-sensitive** (needs user decision) |
| 3 | Agent identity + richer inspector/activity | High visibility value, low risk | Low–Med | Low |
| 4 | Agent Rooms as derived views + search/trace | Medium–High | Medium | Low (no new storage) |
| 5 | Orchestration Studio | Visual payoff | Medium | Low–Med (canvas interaction, a11y, perf) |
| 6 | Verified real sandbox, capable model | Needed for credible "tests passed" and generation | Environment-bound | n/a here (no Docker; only `llama3.2:1b`) |

## 7. Out of scope / explicitly not done in this phase
No code changed, no visual redesign started, no agents added, no Git operations, nothing fabricated.
