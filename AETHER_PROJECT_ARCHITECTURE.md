# AETHER Project Groups, Rooms and Ingestion: Architecture Recommendation

Status: design only; nothing implemented. Date 2026-12-15. Based on the code at HEAD `6101fec` + uncommitted Mission 3. Companion: `AETHER_MISSION_2_9_ROADMAP.md` (revised).

## 1. Decisions incorporated

Local-folder ingestion (read-only, validated); hand-built SVG graph; keep 1.5 s polling; user posting is core; code-model licence verified before install and no non-commercial default; mission order 2.6 understanding → 2.7 projects/rooms → 2.8 Studio → 2.9 agent capability; automatic persistent project groups with `#general` + specialist rooms as filtered views of real records.

## 2. What exists and what it implies

| Today | Consequence |
|---|---|
| The unit of persistence is the **run**: `<runs>/<run_id>/{context.json, events.jsonl, workspace/}` (`aether/context.py` `RunStore`). History is per run (`aether_ui/history`). | A "project" does not exist. A run is currently both the project *and* the execution. |
| `ProjectContext` has `run_id, requirement, status, brief, plan, files, approvals, events, notes`. Schema v1, tolerant loader: unknown fields are preserved, **newer versions are refused** (`aether/schema.py`). | Adding fields is safe for new code. Old code refusing a v2 record is the main rollback risk (section 9). |
| Messages live in `notes["agent_messages"]` (cap 400) per run; bus (`aether/bus.py`) delivers direct agent requests within a run. | A project conversation must be a *merge view* over many runs plus a place for user messages that arrive when no run is active. |
| Only the User actions are approve/reject/override/demonstration. `User` already appears as sender/recipient (approvals, clarifications). | User posting is a new write path, a new message kind, and a consumer for it (the Manager). |
| Agents are batch steps; only Context, Memory, Safety implement `handle(request)`. | "Agents respond like team members" needs conversational handlers added deliberately (Mission 2.9), grounded in records. |
| Locking: per-run OS lock (`aether/runlock.py`), history lock leaf, lock order documented. | A project lock must be added to the documented order. |
| Jobs registry (`aether_api/jobs.py`) keyed by run, one active job per run (`RunBusy`). | A project may have several tasks; admission rules must say whether tasks in one project run concurrently (recommend: one active task per project). |
| `Workspace` allows only `.py .md .txt .html .css .json .sql`, ≤ 50 files, ≤ 100 KB (write-side rules for *generated* files). | Imported projects need a separate read-side store; do not loosen the write rules. |

## 3. Core model: Project → Tasks (runs)

**Project** = persistent workspace and conversation. **Task** = one execution; its identifier **is the existing `run_id`** (the "execution ID"). No rename, so every existing URL, API field, history entry and test keeps working.

```
<runs-root>/
  projects/<project_id>/
    project.json        # identity, name, origin, members, task index, schema_version
    conversation.jsonl  # project-level messages (user posts, Manager routing, replies); append-only
    source/             # read-only snapshot of an imported folder (+ index.json)  [only for imports]
    workspace/          # accepted project files (promoted from tasks)             [new]
  <run_id>/             # unchanged: context.json, events.jsonl, workspace/ (task working copy)
```

Run folders stay where they are (no mass move). A run gets one new optional field `project_id` (and `task_title`, `sequence`). Old runs without it are **ungrouped** and keep working.

### 3.1 Workspace semantics (the key distinction)
- **Project workspace** = the accepted state, persists across tasks.
- **Task workspace** (existing `run/workspace/`) = the staged working copy for one execution. At task start it is seeded from the project workspace (copy, not link); agents run unchanged against `store.workspace_dir(run_id)` (Developer, Reviewer, Tester, Documentation need no change).
- On completion the Manager *proposes* promotion; the user approves (a checkpoint, reusing the approval machinery); only then are files copied to the project workspace. A failed/cancelled task never alters the project workspace.
- **Imported folders:** the original folder is never written. `source/` is a read-only snapshot. Changes are produced as staged files + a diff in the task workspace. Applying a change back to the user's original folder is out of scope for 2.6–2.7 and, when added, needs its own explicit per-change approval and a dedicated endpoint.

### 3.2 Project record (`project.json`, new, schema v1 of kind `project`)
`project_id` (12 hex like runs), `name`, `name_source` (`user | inferred | generic`), `slug`, `created_at`, `updated_at`, `origin` (`new | imported`), `import` (source label, file count, bytes, excluded counts, index hash; **not** the absolute path in API output), `members` (agent name, joined_at, reason, task id), `tasks` (ordered `run_id`s, derived and verifiable from run records, so a damaged index can be rebuilt), `status` (active | archived).

### 3.3 Naming (deterministic, offline)
1. User-provided name wins: patterns such as "called/named X", "project X", quoted or title-cased names; preserved verbatim, trimmed to ≤ 4 words only for the *display slug*, never altered silently (if longer than 4 words, ask or keep the first 4 and show the full text in the description).
2. Otherwise infer 2–4 words from the request's head noun phrase (artifact + domain words), stripped of verbs, filler and stop-words, Title-Cased ("Expense Tracker", "Student Attendance App").
3. Too vague (no usable noun phrase): generic title by intent ("Code Review", "Project Explanation", "New Project"). Uniqueness by numeric suffix ("Expense Tracker 2"); rename endpoint available.
No example prompts appear as special cases; tests use category tables + hold-out phrasings.

### 3.4 Follow-up routing (no duplicates)
Authoritative signals, in order: (1) the user is inside a project in the UI → task belongs to it; (2) explicit mention of an existing project name; (3) reference/continuation language plus similarity to exactly one existing active project; (4) otherwise a **new project**. When (3) is borderline (two candidates or low similarity) the UI asks once with a default; AETHER never merges silently. The decision and its basis are recorded in the task's analysis (shown to the user).

### 3.5 Dynamic membership
Membership is *recorded fact*: an agent is added when it is first delegated work, asked a question, or posts in the project, with the reason and task id. `#general` shows all members; specialist rooms list the members relevant to them. The Task Analysis (2.6) predicts which agents a task will need; those appear as "invited" (state `queued`) and become members only when they act.

## 4. Conversation and rooms

### 4.1 Sources of truth (reuse, no duplicate store)
- Agent-to-agent and Manager messages: stay in each run's `notes["agent_messages"]` (unchanged, the existing bus).
- User messages and Manager routing records that are not tied to a live run: `projects/<id>/conversation.jsonl` (new). Fields mirror `Message` (`id`, `sender`, `recipient`, `kind`, `summary`, `payload`, `status`, `parent`, `refs`) plus `project_id`, `room`, `run_id | null`, `seq`.
- **Project conversation = merge view**: run messages (all tasks) + project messages, ordered by time then `(run_id, id)`; each item carries `run_id`, `task_id`, `message_id`, `event` for traceability. Deduplication by `refs` when a project message mirrors a run message.

### 4.2 Rooms are filters (pure function of recorded fields)
| Room | Includes |
|---|---|
| `#general` | everything in the project, user posts, escalations, approvals |
| `#planning` | Planner, Architect, task-analysis/clarification traffic, plan approvals |
| `#development` | Developer messages, delegations to it, generation progress notices |
| `#review` | Reviewer findings, correction_request/result, revision traffic |
| `#testing` | Tester reports, sandbox availability notices |
| `#system` | Manager, Safety, Memory, Context notices, job/lock/failure notices |
The classifier is one function (frontend `rooms.ts`, with a backend equivalent only if the API filters server-side; a shared test fixture keeps them in sync). A message may appear in several rooms (e.g. an escalation in `#general` and `#system`); it is stored once.

### 4.3 User participation, routed through the real Manager
`POST /projects/{id}/messages {room, text, to?}` appends a `User` message (kind `user_message`, new), then **the Manager classifies and routes it; the post returns 202** and replies appear later by polling.
| Message is… | Manager action (all recorded) |
|---|---|
| An answer to an open `clarification_request`/`escalation` | Delivered to that run (`parent` set); the run's re-analysis/continuation is triggered through the existing decision path. |
| A question about the project, a finding, a file, a decision | Direct `info_request` over the bus to the addressed agent (room default: `#review` → Reviewer, `#testing` → Tester, `#planning` → Planner/Architect, `#development` → Developer; `@Name` overrides). Reply is that agent's own `info_response`. |
| A new instruction | New task in this project via task understanding (2.6), with the usual Checkpoint A. |
| Something no agent can handle | The Manager records an honest `notice` ("The Tester cannot answer that yet because …") with a next step. Never a fabricated reply. |
Agents that do not yet implement `handle` cannot answer; that is shown, and is exactly the work of Mission 2.9. Replies are labelled with their basis: **record-grounded** (deterministic from the run's reports) or **model-written** (model name shown). Any free-text user content is treated as data and passes through the Safety agent before it can cause a write.

### 4.4 Concurrency and ordering
`seq` is allocated under a **project lock** (same `fileio.acquire_lock` mechanism). Lock order becomes: project lock → run lock → history lock → registry mutexes. A task start takes the project lock only to allocate its sequence and seed the working copy; it releases before long work. One active task per project (admission error `ProjectBusy`, mirroring `RunBusy`); user chat is always allowed while a task runs.

### 4.5 Events and polling (unchanged transport)
Keep 1.5 s polling. Add a cursor so polls are cheap: `GET /projects/{id}/conversation?room=&after=<cursor>&q=` returns new items only; cursor = opaque `(seq, run_id, message_id)` tuple. Existing `GET /runs/{id}` is unchanged and keeps carrying run messages. No push infrastructure.

## 5. Existing-project ingestion

**Flow:** `POST /projects/import {path, name?}` (write route; Origin-checked; enumerated in `WRITE_ROUTES`; contract-tested) → validate → build snapshot + index → create project with `origin=imported` → no execution of any project file, ever.

**Validation (all before reading content):**
- Path comes only from the user's explicit action (never from a prompt string or page content). Resolve with `Path.resolve(strict=True)`; must be a directory.
- Refuse: drive/filesystem roots, the user's home directory itself, AETHER's own source and runs folder (reuse `SOURCE_ROOT` rule), system directories, anything inside the AETHER runs root (no recursion).
- **Project-root validation:** at least one recognised marker (`.git`, `pyproject.toml`, `setup.py`, `requirements.txt`, `package.json`, `go.mod`, `pom.xml`, `Cargo.toml`, `*.sln`, `Makefile`, …) or ≥ N source files; otherwise the user is told what was found and asked to pick the project root.
- **Symlinks/junctions/path traversal:** walk with `os.scandir(follow_symlinks=False)`; skip symlinks and Windows reparse points (`st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`, since junctions are not symlinks); every file's resolved path must stay inside the root; skip device/special files, OneDrive cloud-only placeholders (recall attributes) and reserved names (reuse `workspace._check_names`).
- **Default exclusions:** `.git`, `node_modules`, `.venv/venv/env`, `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.tox`, `dist`, `build`, `target`, `.next`, `.idea`, `.vscode`, coverage dirs; plus secret-like files by name (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `credentials*`) which are **listed as excluded, never read**. The list is configurable (runtime settings, like verification) and shows what was excluded and why.
- **Limits (configurable, defaults proposed):** max files 2 000, per-file 256 KB, total 25 MB, max depth 12, max path length. Exceeding a limit stops with a precise message (counts), never a silent truncation; user may narrow the folder or raise a limit in Settings.
- **Binary/text:** NUL-byte/decoding probe; binaries are indexed by name/size only, content not stored.

**Snapshot and index:** text files copied byte-for-byte into `projects/<id>/source/` (read-only by convention + a manifest of sha256, so tampering is detectable); `index.json`: tree, sizes, languages by suffix, entry points and dependency manifests parsed **statically** (`ast`/`json`/`tomllib`, no imports, no `setup.py` execution), test-file locations. Nothing is executed or imported.

**Agent access:** the Context agent serves excerpts from `source/` + the index (extend `context_agent.py`); Reviewer gains a mode that reviews `source/` files; Safety guards every read request from agents (path must be in the manifest). **Modification:** only staged in task workspaces; applying to the original folder is not part of 2.6/2.7.

## 6. Data model changes (summary)

| Item | Change | Compatible? |
|---|---|---|
| `project.json` (new kind `project`) | New file + loader through `aether/schema.py` | Additive |
| `ProjectContext` | optional `project_id`, `task_title`, `sequence`; schema v1→v2 migration (adds defaults) | Old runs load; **old code refuses v2** (see 9) |
| `Message.kind` | add `user_message` (and `room` hint in payload, not a field) | Additive in `KINDS` and `schemas.MessageView.kind` Literal; frontend union must be extended |
| `notes["analysis"]` | TaskAnalysis JSON from 2.6 | Additive |
| `settings.json` (`aether/runtime_settings.py`) | add ingestion limits/exclusions | Additive |
| History (`aether_ui/history`) | optional `project_id` per entry | Additive |
| Jobs | `kind` values for `import`, `message_route`; admission `ProjectBusy` | Additive |

## 7. API changes (all new unless stated)

| Endpoint | Purpose | Notes |
|---|---|---|
| `GET /projects`, `GET /projects/{id}` | list/detail (name, members, tasks, status) | read |
| `PATCH /projects/{id}` | rename/archive | write route |
| `POST /projects/import` | ingest a folder | write route, 202 + job |
| `POST /runs` **(modify)** | optional `project_id`; server decides new-vs-follow-up and returns `project_id` | existing clients unchanged (field optional) |
| `GET /projects/{id}/conversation` | merged feed, `room`, `q`, `after` | read |
| `POST /projects/{id}/messages` | user message → Manager routing | write route, 202 |
| `GET /projects/{id}/rooms` | rooms with counts/last activity | derived |
| `GET /runs/{id}` **(modify)** | adds `project_id`, `task_title`, `sequence` | additive |
Each write route is added to `WRITE_ROUTES` and `EXPECTED_ENDPOINTS` (contract tests), OpenAPI regenerated, `schema.d.ts` regenerated.

## 8. Frontend changes

- **Reuse:** `conversations.ts` (grouping/state), `CommunicationWorkspace`, `MessageFeed`, `AgentInspector`, `AgentGraph` data derivations, `useRun` polling.
- **Modify:** `AppShell` nav (project switcher), dashboard/history (group by project), `ApprovalsPage`/`PlanningPage` (task within a project, analysis display), `agentMeta` identities.
- **New:** `features/projects/` (list, create/import dialog, project page), `features/rooms/` (room list, feed, composer, search/filter, thread), `features/studio/` (2.8), `api/` hooks for projects/conversation, types.
- Composer: posting is optimistic **only for the user's own message marked "sending"**; agent replies appear solely when the backend returns them.

## 9. Migration risks and mitigations

| Risk | Mitigation |
|---|---|
| Schema v2 refused by older code (rollback breaks new runs) | Prefer **no bump**: store `project_id` as an *unknown top-level field* the current loader already preserves, or in `notes`; read it through one accessor. Decide in implementation spike; default = accessor over `notes["project_id"]` first, promote to a field later. |
| Legacy runs have no project | Leave ungrouped; list under "Earlier runs"; user can *adopt* a run into a project (explicit, write). Never auto-rewrite old records. |
| Duplicate/wrong follow-up grouping | Ordered signals, ask when ambiguous, record basis, allow "move task" (explicit). |
| Index drift between `project.json` and run records | Index is derived and rebuildable from run records; a repair check on load. |
| Two writers on a project (API + Streamlit) | Project lock with the documented order; Streamlit app unchanged (does not know projects). |
| Disk growth (per-task working copies) | Cap and prune failed/cancelled task working copies on explicit user action only; never delete automatically. |
| Message cap (400/run) vs long conversations | Project store is separate and unbounded-with-rotation; rooms read merged view. |
| User text reaching agents/LLMs (injection) | Treated as data; routed through Safety; no action beyond the Manager's fixed routing table; quoted, never executed. |
| Ingestion on Windows (junctions, OneDrive placeholders, long paths, case) | Explicit tests listed in roadmap; reparse-point and recall-attribute checks. |
| Performance of merged feed | Cursor paging; per-project cached index; polling interval unchanged. |
| Frontend type drift | Regenerate OpenAPI/types; extend `MessageView.kind` union once. |

## 10. Dependencies between missions

`Project core (P0)` → needed by 2.6 ingestion and follow-up detection, 2.7 rooms, 2.8 Studio (project-wide view), 2.9 conversational agents. Recommend building P0 as the **first slice of 2.6** (data model, naming, API read paths, no rooms UI) so ingestion and task routing have a home. This is a deliberate adjustment to the stated order; please confirm.

## 11. Final decisions applied (2026-12-15)

- **P0 scope** (first slice of 2.6): `aether/projects.py` (record, store, naming), `project_id`/`task_title`/`sequence` kept in a run's `notes` behind accessors (no schema bump), `POST /runs` accepts an optional `project_id` and always returns the project it joined, `GET /projects` and `GET /projects/{id}`, legacy runs stay ungrouped. Nothing else from sections 4 and 8 is built until 2.7.
- **Ingestion** gains a two-step flow: `POST /projects/import/preview` (scan only, writes nothing, returns included/excluded counts, per-reason exclusions, limit violations and a summary), then `POST /projects/import` with the accepted summary token to keep the snapshot. Limits and exclusions are settings (`runtime_settings.py`). Nothing is truncated: exceeding a limit returns the violation, never a partial snapshot.
- **Concurrency:** admission is by route: *mutating* tasks (build, modify, fix) hold the project's single write slot; *read-only* tasks (review, explain, design-only) and all conversation do not. A second mutating task is refused with a clear queued/blocked reason in P0 (a real queue is a 2.7 item; refusal is the safe minimum and is reported honestly).

## 12. P0 as built (Mission 2.6, 2026-12-15)

- `aether/projects.py`: `Project` record (`<runs>/projects/<id>/project.json`, schema kind `project`, tolerant loader), `ProjectStore` (atomic writes, per-project lock, `plan_assignment` writes nothing, `commit` creates/updates, `rebuild_tasks` repairs the index from run notes), naming (`name_project`: user-given name preserved, otherwise inferred 2-4 words by general rules, otherwise a generic title; duplicates become "Name 2"), accessors over run notes (`project_id`, `task_title`, `task_sequence`). **No schema bump**: a run keeps `schema_version` 1; an older AETHER still loads runs that have the notes.
- `POST /runs` accepts an optional `project_id` (a follow-up). Without it a new project is created automatically. The response adds `project_id`, `project_name`, `project_created`, `task_sequence` (additive). Nothing is written until the run's first save (`ObservedRunStore.before_first_save`), so a refused request leaves no project; an idempotent replay creates nothing.
- `GET /projects`, `GET /projects/{id}`: read only; the list reports `ungrouped_runs` (legacy runs); a damaged project is a 422 on its own page and skipped by the list; unreadable task runs are listed, never dropped. `RunView` gains `project_id`, `task_sequence`, `task_title`.
- **One executing task per project:** approving (the step that modifies files) is refused with `409 project_busy` while another task of the same project has an approve job running. Planning, reading and conversation are never blocked; ungrouped runs and other projects are unaffected. A real queue is deferred to 2.7 (refusal is the honest minimum).
- Frontend: types, client and hooks for the two read endpoints only (`useProjects`, `useProject`). No UI yet (2.7).
- Not built (by design, later): follow-up *detection* from prompt text (2.6 task understanding), rooms, conversation store, ingestion, membership.


---

## 13. Checkpoint A as built: task understanding and capability analysis (Mission 2.6)

**What it is.** `aether/understanding.py` reads a request grammatically and returns a `TaskAnalysis`. `aether/capabilities.py` then says
whether AETHER has a real route to do it. Both are deterministic, offline, execute nothing, and return their evidence. It is **not a
language model**: it separates the intents below well on ordinary software requests and reports low confidence (intent `unclear`)
rather than guessing on anything else.

**How a request is read** (not keyword templates): split into sentences/bullets/list items, then per clause: mood (question, request,
imperative, problem report), predicate (lemma by morphology, semantic verb class, phrasal verbs such as "look over" or "put together",
action nouns such as "give it a security audit"), object noun phrase and its *reference* (new thing vs existing thing: "a", "my",
"the existing", a path, a trace, pasted code), and context (a project in context turns "add a login page" from a new build into a change).
Every intent gets points from named evidence; a weak or tied best reading becomes `unclear`.

| Intent | Meaning |
|---|---|
| `build_new` | make something that does not exist |
| `extend_existing` | change or add to something that exists |
| `fix_defect` | debug / repair |
| `review` | inspect, audit existing work |
| `explain` | explain existing code or a concept |
| `design_only` | a design (schema, architecture), not code |
| `status_question` | about this project's progress or results |
| `unclear` | no clear action; a question is raised |

**Follow-up detection** (`match_projects`): TF-IDF cosine over word stems between the request and each project's own history (name,
description, last 5 task requirements), plus a project-name mention, the project in context, continuation cues ("also", "now"), and
feature overlap. Decisions: **continue** (strong evidence), **new**, **ask**. Build requests never ask: they continue a project only on a
strong name match or a near-duplicate, otherwise start a new project. Requests about *existing* work continue a clear match, continue the
only project when the reference is definite, and **ask** when several projects fit. An explicit `project_id` is honoured; `new_project: true`
always starts a new one.

**Capability routes** (`template`, `generate`, `inspect`, `design`), each with `available` and a reason. `executable` is true only when a route is
available. `inspect` needs existing-project ingestion (Checkpoint B), so debug/review/explain/change are honestly *not executable yet*.
A request naming another language gets a caveat (AETHER's builders write Python). The assessment is recomputed at read time from the stored
analysis and the current configuration.

**Where it runs.** `POST /runs` -> `start_planning`: build digests, `understand(...)`, then (ask -> 409 `project_choice_required`, nothing
created) / continue / new -> `plan_assignment` -> `PlanningJob`. The analysis JSON is stored in run notes `analysis` at the first save with the
project association (no schema bump; old runs simply have none). `IntentPlanner` wraps the chosen planner so a confident non-build request gets a
plan of its real workflow (reproduce, find cause, fix, test) instead of the eight-step build plan; build and doubtful readings are unchanged.
`RunView.analysis` carries the result to the UI.

**Approval guard.** `decisions._check_approvable` refuses with 422 `no_executable_route` only when the stored reading is a *confident* (>= 0.6)
non-build intent with no executable route. Build and `unclear` requests, doubtful readings and runs without an analysis keep the earlier template
guard exactly, so a misreading cannot block a flow that worked before. `Actions.can_approve` mirrors it.

**API additions** (no new endpoints): `CreateRunRequest.new_project`; `RunView.analysis`; error `project_choice_required` (409, with
candidates) and `no_executable_route` (422).

**Frontend.** `UnderstandingPanel` (intent, confidence, evidence, route/limitation/next steps, assumptions, questions, routes considered) on the
Planning and Approvals pages; the Composer shows a project chooser on `project_choice_required`.

**Measured accuracy** (labelled sets in `tests/data/intent_cases.py`): development 30/30, hold-out 28/28, two blind sets 28/28 and 20/20 after
fixes. **These are author-written**: the rules and the sets share an author, and each blind set was used to fix general defects afterwards
(first-look failures were 10/28 and 6/20). Treat the numbers as a regression guard, not as accuracy on other people's prompts.

**Known limits.** No model second opinion (a local 1B model was not used: it would add latency and failure modes for little gain). Vocabulary is
bounded; long or domain-heavy prose will often be `unclear`. Only English. Non-build intents cannot be executed until Checkpoint B.


### 13.1 Checkpoint A, review round 2 (supersedes the statements above where they differ)

1. **Manager integration.** `ManagerAgent.understand` now analyses every requirement itself (or takes the project-aware analysis the API
   hands in), assesses capability, and returns a `TaskBrief` that carries `intent`, `intent_confidence`, `requirements`, `project_id` and a
   `capability` snapshot (all defaulted, so old saved briefs load unchanged). The analysis is stored in run notes `analysis` by the Manager, for
   every entry point (API and Streamlit). The Manager's event and log say how the request was understood. The plan follows the brief:
   `IntentPlanner` (wrapped in `start_project`) reads `brief.intent`. `ManagerAgent.approve(approved=True)` enforces the capability guard itself
   (`ApprovalBlocked`), so no front end can bypass it.
2. **Approval and capability safety.** `aether.capabilities.block_for(context)` is the single guard. Build requests go to the template /
   generation guard as before (including the explicit override). Any other intent needs an executable route. `unclear` is a **clarification**
   (API: `POST /runs` answers 422 `clarification_needed` with questions and creates nothing; approval answers 422 `clarification_needed`), and an
   unsupported request is an **explanation** (422 `no_executable_route` with limitation and next steps). An override cannot get either through.
   A run with no stored analysis is historical and keeps its old behaviour; a damaged analysis note is treated as historical, never as a crash.
   The earlier confidence threshold for refusing was removed: a doubtful reading is `unclear` and is asked about, not built.
3. **Project matching.** Text similarity alone never continues a project. A request about existing work continues a project only with a second,
   independent signal: the project is named, the request says it continues earlier work ("also", "now"), the project is in context, or it is the
   only project and the reference is definite. Several plausible projects: **ask** (409 `project_choice_required`). A request to *build* something
   is a new project even when it resembles an existing one (a repeated prompt is a new project, as before; the evidence says why); it continues
   only when it also says it continues earlier work and matches clearly. `new_project: true` always forces a new project, repeated prompts included.
4. **Independent evaluation.** `tests/evaluation/` (not a unit test. Round 2 was run by a script that has since been removed; its 57 prompts are now development data in tests/data/dev_round2.py. The authoritative evaluation is `python tests/evaluation/run_heldout.py --mode rules|hybrid`, see tests/evaluation/README.md and §13.2): 57 unseen intent prompts
   (multi-part, vague, existing-project changes, debugging, explanation, review, design, status, unrelated questions) and 16 project-matching cases.
   Written once, run once, **not tuned against**. Result recorded in `tests/evaluation/RESULTS_2026-12-15.txt`: **intent 38/57 (67%)**, project
   matching 11/16. The regression sets in `tests/data/intent_cases.py` (which were tuned) pass, and only guard against regressions.
   The independent number is the honest one: the analyser is considerably weaker on unfamiliar phrasing. Its failures are mostly bug reports and
   reviews phrased without a verb it knows (read as explain/build), and some non-software requests read as a build. The guards above make these
   safe rather than correct: a misread bug report is never built (explain/unsupported are refused), and a misread build request still needs a
   template or generation route.

### 13.2 Round 3: hybrid understanding (2026-12-16)

The user rejected 67% independent intent accuracy and asked for a hybrid: deterministic rules for explicit intent, project context and safety;
a local model as a second opinion for unfamiliar or ambiguous prompts; capability validation as a separate, authoritative step.

**Architecture.**
1. `aether/understanding.py` (rules). New structural signals rather than per-prompt rules: symptom/error tokens and failure contrasts
   ("works but", "since the last deploy", status codes) mark a defect without a known verb; review phrases and quality questions ("is this safe?")
   mark a review; state-of-work questions (when a project is open) mark a status question; a pronoun-only object ("make it better") is vague;
   a general **out_of_scope** intent when the request names a non-software deliverable (poem, recipe, trip, arithmetic, a factual question) and
   has no software evidence at all. `TaskAnalysis.software_signal` records whether any software evidence was found.
2. `aether/intent_model.py` (second opinion, opt-in). `needs_opinion` is true only when the rules say unclear/out_of_scope or are below 0.75.
   `get_opinion` asks two small questions of the registered planner model (`llama3.2:1b`; nothing downloaded, default model unchanged, only
   keep_alive raised to 5 min for this call): "is this software?" then, if yes, "which intent?". Each call runs under a hard 45 s wall-clock deadline;
   any failure, stall or unparsable answer is "no opinion". `combine` is deterministic policy: a "not software" answer is honoured only when the
   rules found no software evidence (a project in context, code, a path or software words always win); an unclear reading may adopt the model's intent
   at confidence 0.7 with a confirmation question; agreement adds 0.1; disagreement keeps the rules unless they are very weak (then unclear).
3. `aether/capabilities.py` stays the single authority. A reading whose `source` is "model" is never executable (`assess` returns not-executable,
   `block_for` returns kind "clarification"), however confident; out_of_scope is refused with an honest explanation. `ManagerAgent.approve` and the
   API approval guard both enforce it, so model confidence alone can never authorise execution.
4. API: `POST /runs` raises 422 `out_of_scope` (nothing created) or 422 `clarification_needed` (including every model-sourced reading). The provider is
   off unless `AETHER_UNDERSTANDING_MODEL=ollama` is set (or a test sets `app.state.understanding_provider`); `ManagerAgent(second_opinion=...)` is the
   standalone path. `AnalysisView` gained `source` and `model_opinion`; the UI labels a model reading and shows an out-of-scope message.
Existing P0 guarantees (one executing task per project, project association, back-compat of stored runs) are untouched; the full suites below confirm.

**Results** (`tests/evaluation/RESULTS_round3_2026-12-16.txt`; set written before any of this code, run once per mode, never tuned against):
rules-only **74/102 = 73%**, hybrid **74/102 = 73%**, project matching 17/20. Per category (rules / hybrid): build 92/100, out_of_scope 94/100,
status 89/89, explain 83/83, review 70/80, fix 69/69, design 40/40, extend 45/45, unclear 45/18. The model helped build, review and out_of_scope
a little and **hurt unclear** (vague prompts judged "not software", 4 refused as out_of_scope). It was right on 18 of the 26 readings it supplied.
Model alone (dev data): intent 31/57 = 54%; "is this software?" 70/89 with no false "software" on non-software prompts but 23% false "not software"
on software prompts. Latency: median 1.3 s warm, 15-30 s if the model reloads, occasional multi-minute Ollama stalls (bounded by the deadline).

**Honest reading.** Rules improved from 67% (old set, since tuned) to 73% on a fresh set; the 1B model is a weak second opinion that is useful
mainly for "is this not software?" and cannot be trusted for intent. Both the analyser and the set are by the same author and small. The remaining
weak spots are extend-vs-new for feature requests without a verb ("The settings page needs a toggle"), feature questions ("Could the app remember...?"),
design-only requests that contain a question, and vague prompts that look like commands ("test", "Hi there, are you ready?").

**Decision after review (2026-12-16).** Rules-only is the default because the hybrid did not improve held-out accuracy (74/102 both); model assistance
is retained as **experimental**, off unless `AETHER_UNDERSTANDING_MODEL=ollama`. Category comparison: hybrid helps build (+1), out_of_scope (+1), review (+1);
hurts unclear (-3); no difference elsewhere.
**Timeout review.** The 336-636 s single model calls were not reproduced (40 real calls, max 13.8 s). A reproducible gap was found and fixed: a stream
dribbling bytes without a newline was never cut off by the socket timeout (123 s vs a 4 s limit); `aether/llm.py` now has a watchdog that shuts the
socket at the total deadline (tests/test_llm_deadline.py). The request-level 45 s per-question deadline in `intent_model` always protected callers.
**Guards.** A model-sourced reading is refused at approval in the Manager (`ManagerAgent.approve`) and in the API (`decisions._check_approvable`, and
`actions.can_approve` mirrors it), tested with a stored model-sourced run of a template-buildable request at confidence 0.99.
## 14. Checkpoint B as built: existing-project ingestion (Mission 2.6)

**What it is.** A two-step, read-only way to bring a local folder into AETHER as an *imported* project: **preview** (scan only, writes
nothing, returns counts, exclusions with reasons, limit violations, a summary and a single-use token) then **accept** (copies the included
files into a snapshot, summarises *the stored copy*, records the project). The user must see and accept the snapshot; there is no
auto-import. Code: `aether/ingestion.py` (validation, scan, snapshot store, tokens), `aether/inspection.py` (static summary + secret
detection), `aether/projects.py` (`snapshot_ids`, `current_snapshot`, `import_info`, `commit_import`), `aether_api/ingest_view.py`,
`aether_api/routers/projects.py`, `frontend/src/features/projects/ProjectsPage.tsx`.

**API (all under /api/v1).** `POST /projects/import/preview` and `POST /projects/import` (both in `WRITE_ROUTES`: Origin-checked, JSON, 16 KB
body, 405 in `--read-only`; the preview is write-protected too because it reads the local disk on a web request's behalf);
`GET /projects/{id}/snapshots`, `GET /projects/{id}/snapshots/{sid}` (manifest, summary, integrity re-hash). `ProjectSummary` gained
`current_snapshot_id`, `snapshot_count` (additive).

**Guarantees and how each is enforced**
- *Explicit selection:* the user types/pastes an absolute path. Relative, UNC, device, NUL/control-character, >1024-char paths are refused.
  Refused locations: a drive root, the home folder or any parent of it, AETHER's source folder or anything containing/inside it, the runs
  folder (so snapshots can never be re-imported), system folders. A link/junction given as the folder is refused.
- *Read-only, never modifies the original:* no write API is used on the source tree (a test installs a write guard on open/os.open/remove/
  rename/utime/chmod/... for the whole flow and also compares a byte/mtime fingerprint before and after).
- *Never executes project code, never installs:* only `json`, `tomllib`, `configparser`, `ast.parse` and bounded regexes read text;
  `setup.py` is parsed with `ast`, never run. A test forbids `subprocess.Popen`, `os.system`, sockets and `urlopen` during the flow and checks that
  setup.py/conftest.py/`__init__.py` marker files are never created. `test_sandbox.NoHostExecutionTests` statically forbids process-starting tokens in `aether/`.
- *Symlinks and junctions are not followed:* detection uses `st_mode` symlink OR a Windows reparse point with the name-surrogate bit
  (junctions report `is_symlink()==False`; measured). Files are opened with `O_NOFOLLOW` where available, must be regular files after `fstat`,
  and their real path must stay inside the folder (second line of defence). Cloud-only placeholders (OneDrive recall attributes) are never opened.
- *Limits (configurable):* defaults 2,000 files / 256 KB per file / 25 MB total; env `AETHER_INGEST_MAX_FILES|_FILE_KB|_TOTAL_MB|_EXCLUDE`; per-request
  overrides inside hard ceilings (10,000 / 2 MB / 200 MB). Invalid values fall back to the defaults, never to "unlimited". Also max depth 12, 60,000 entries,
  90 s scan time. **Nothing is silently truncated:** an oversize *file* is excluded and listed; exceeding the file-count/total/entry/time limit is a violation
  that blocks the import (no partial snapshot).
- *Exclusions with reasons:* dependency/build/cache folders (node_modules, .git, venvs, dist, ...) skipped by name; credential-like names
  (.env*, keys/certs, id_*, .npmrc, tfstate, secrets.json, ...; `.env.example` is allowed) are never opened; binary/non-UTF-8, unsafe Windows names
  (CON/NUL, ':', trailing dot/space, control/invisible chars), over-long paths, special files. Counts and reasons are in the preview and the manifest.
- *Secrets:* any file whose content matches a secret shape (private-key block, AWS/GitHub/Slack/Google/Stripe/`sk-`/JWT tokens, URL credentials,
  secret-named assignments with a real value) is excluded and **never stored**; the matched kind/value is never recorded. Summary text is also redacted and passed
  through `scrub` (home folder, user name). All regexes are bounded (256 KB hostile inputs measured under 0.1 s). Errors use fixed messages, never a path or raw exception.
- *Traceable snapshot:* id `s` + 11 hex; `manifest.json` (every included file with size, SHA-256, line count; exclusions with counts; limits; manifest hash;
  source label + source-path *hash*, never the absolute path), `summary.json`, files copied byte-for-byte and made read-only. Built in a temp folder and
  renamed into place; any failure removes it. `SnapshotReader` serves only manifest-listed files and re-hashes on every read (`SnapshotTampered`);
  `verify()` also reports missing and unlisted files. The summary is computed from the stored copy with the same function used for the preview.
- *Acceptance:* the token is single-use, 30-minute, bound to the folder + limits + manifest hash. A folder that changed after the preview gives 409 `import_changed`;
  an unknown/used/expired token is 422 `preview_required`. One ingestion at a time (`ingestion_busy`, 409).
- *Honesty:* the summary says where each finding came from, its confidence, and a list of uncertainties (partial analysis because of exclusions, skipped
  folders, unrecognised file types by extension, damaged manifests, heuristic secret check, limits applied). `complete` is false whenever anything was left out.

**Capability decision.** Ingestion exists, but *no agent reads a snapshot yet*. `Environment.agents_read_snapshots` is False and nothing sets it, so review/
debug/explain/extend requests on an imported project are still **not executable** and the message says so (ingestion is available; agents that work on a snapshot
are planned for Mission 2.7). This preserves Manager `approve` and `_check_approvable` enforcement and keeps "model-sourced readings never execute".
Imported projects take follow-up requests (`POST /runs` with `project_id`); `import_info.keywords` feed the follow-up matcher.

**Compatibility.** Projects that were never imported serialise exactly as before (the new fields are omitted when empty); an older AETHER ignores them.
No change to run/approval/execution paths, the default model, or the runs-root default.

**Known limits.** Static summary only (no import graph, no call graph, no runtime facts); languages by extension; framework detection by dependency name;
the secret scan is heuristic; entry-point detection reads at most 400 Python files; symlink creation could not be exercised on this machine (privilege 1314) so
symlink handling is covered by faked `stat` results and the real junction test; the UI takes a typed path (no native folder picker in a browser); one snapshot
version per accept (no incremental diff between snapshots yet); imported projects are not yet usable by any agent (Mission 2.7).

### 14.1 Checkpoint B remediation: content inspection and snapshots as the source of analysis

**Content inspection (`aether/codeinspect.py`).** Names and manifests were not enough, so `inspection.summarise` now also calls
`codeinspect.analyse_code(reader)`. The reader is the snapshot's (or, for the preview, the in-memory copy of the same bytes); the function is never given a
folder path, so it cannot read the original folder. It never runs, imports or installs anything: Python is parsed with `ast.parse`, JavaScript/TypeScript, Go and Java
with bounded line regexes, everything else is reported as "recognised, content not analysed". The result is stored in the snapshot's `summary.json` under `code`
(the preview computes the same function, so the stored summary equals the previewed one). Each result carries `findings`, `modules` (role, docstring, classes,
imports resolved to files of the snapshot, imported-by), `components` and `relationships` (folder-level import edges), `routes` (FastAPI/Flask/Starlette decorators with
router prefixes, Express/Fastify, Next.js file routes only when `next` is a dependency, Django urls, Go net/http and gin/echo/chi, Spring mappings), `entry_points`,
`frameworks` (confirmed from imports, compared with the manifests), `env_vars` (NAMES only: never values or defaults), `config_files` (`.env.example` key names,
compose service names, Dockerfile FROM/EXPOSE/CMD), `patterns`, `uncertainty`, `not_inspected`, `unreadable` and `bounded`.
Every item has `basis` (`observed`: read directly in a file; `inferred`: a conclusion, with a confidence) and `evidence` (`{path, line}` in the manifest). A pattern,
finding or inferred purpose with no evidence is never emitted. A layered-architecture claim needs route modules that really import modules in layer-named folders.
Secrets: a file whose content looks like a secret is not inspected at all; every string is `redact`ed or withheld; a final sweep removes anything secret-shaped.
Bounds: the existing per-file size limit, 40,000 lines, a 20 s budget (`bounded` is set and said). The purpose gains `basis`: README/manifest/docstring text is observed;
a purpose synthesised from routes or a command line is inferred, low confidence, and says so.

**Snapshots as the source of analysis (`aether/snapshot_context.py`).** When a request with an existing-code intent (explain, review, fix, extend) is made on a project
that has a current snapshot, `start_planning` takes a `SnapshotPin(project_id, snapshot_id, manifest_hash)` **from the project's own record** (a request can never name
a snapshot) and passes it through `PlanningJob` and `start_project` to `ManagerAgent(snapshot=...)`. The Manager stores it in the run notes (`snapshot`), names project and
snapshot ids in its own event, and uses it for the capability assessment. Runs without a pin (projects not imported, build requests) behave exactly as before.
Capability: EXPLAIN with a pin is **answerable** (new route `snapshot_report`: deterministic, read-only, no model, no agent, nothing run); `block_for` returns a new block kind
`answered`, so Manager `approve` and the API's `_check_approvable` can never push such a run into the build pipeline. REVIEW/FIX/EXTEND with a pin stay not executable
(`agents_read_snapshots` is still False), and the limitation names the snapshot and Mission 2.7. Without a pin the earlier message is unchanged.
`GET /runs/{id}/snapshot-context` (read-only) returns run, project, snapshot and manifest ids, the files most relevant to the request (deterministic keyword match over
paths, symbol names and docstrings), for an answerable run the answer (project-level, or about the best-matching component) with observed/inferred items and evidence,
the limitations, and the integrity result. Isolation checks, each tested: the pin's project must be the run's project; the snapshot must be in that project's list;
`SnapshotStore.load_manifest` now refuses a manifest naming another project (a copied snapshot folder); the manifest hash must equal the pinned one; every stored file is
re-hashed first. Any failure is a 422 and nothing is answered. `ingestion.scan` is never called on this path and the original folder is never opened (tested with
mocks that fail on any scan, open or directory listing under it).
Understanding fix found on the way: "Find a bug in this project" was read as a build request; seeking a defect (find/spot/locate/hunt/catch/identify/detect/track + a defect
word, or "look for" + a defect word) is now a fix request (`find a library for dates` is still a build). The held-out file was not touched.

**Limits.** Python is analysed deeply; JavaScript/TypeScript, Go and Java shallowly (regex: imports, routes, env names, entry points); other languages not at all.
Route tables miss routers mounted dynamically (the analysis says when `include_router`/`register_blueprint` is present); path aliases (`@/`) are not resolved; the
architectural pattern list is short and conservative; relevance for a component question is keyword-based (no embeddings, no model). Snapshots accepted before this
change have no `code` section (the UI says so); a new run's context is still built from their files. Review, bug-finding and changing code remain unavailable until agents
that work on a snapshot exist (Mission 2.7).

### 14.2 Final Checkpoint B validation: read-only review of a snapshot

Review and bug-finding requests about an imported project are now **answered** (not executed), read-only, from the run's pinned snapshot. The ingestion and snapshot architecture is unchanged.

- `aether/review_scope.py` reads the wording: `explain` and `review` are answerable; a search for problems ("find a bug", "identify potential issues", "find suspicious patterns", "possible problems in the authentication module") is a review; anything that asks to *change* code (fix, repair, patch, refactor, implement, modify, apply) or any extension is never read-only and is refused whole, not half done.
- `aether/reviewcheck.py` runs fixed rules over the snapshot's files through the snapshot reader: Python via `ast`, JavaScript/TypeScript and Go by bounded line patterns. Nothing is imported, run or compiled, and no model is used. A file that looks like it holds a secret is not scanned, and findings never quote source.
- Every finding separates a **confirmed observation** (the construct is present at `path:line`) from a **potential issue** (an inference, confidence low or medium, never high, with what would confirm it). `confirmed` is always false: static pattern matching cannot establish a bug. A review with no matches says "no rule matched", never "no bugs".
- Unsupported analysis is reported: languages with no rules, unparsable or secret-skipped files, and the rule coverage limits. A named component ("the authentication module") restricts the review to matching files (by name, stem, defined names or docstring), and says so when nothing matches.
- Extensions ("add a weight field", "implement rate limiting", "extend the tracking feature") are recognised as `extend_existing` (the planner now keeps the named project in context, and `implement`/`integrate` with a project in context is a change, not a stand-alone build), keep the project and snapshot IDs, and are refused naming the missing capability: an agent that plans a change, edits a copy of the code and checks the result (Mission 2.7). The request is restated; nothing is fabricated.
- Guards: the capability's block kind `answered` still stops approval (422); the pin still comes only from the project's own record; the snapshot-context endpoint's isolation and integrity checks are unchanged.
- API: `ContextAnswer.kind` gains `review`; `ContextItem.label` (confirmed observation / potential issue / not analysed); `SnapshotContext.mode`; `Capability.analysis_kind`.

## 15. Missions 2.7, 2.8 and 2.9 as built (16 December 2026)

### 15.1 Persistent project workspaces and agent rooms (Mission 2.7)

A project (`projects/<id>/project.json`) is the persistent workspace; a **run** is one execution (a task) inside it. Follow-ups continue the project they match, an ambiguous match asks, and an explicit new-project request creates a separate one (unchanged from 2.6). The new part is the project's **conversation**.

- `aether/conversation.py` is a read-only feed over what already exists (each run's agent messages and events) plus one append-only file of the person's own messages and the Manager's replies (`projects/<id>/conversation.jsonl`, written under a lock). It reads only the project's own `task_ids` and double-checks each run's project stamp, so one project's messages cannot appear in another's.
- Six rooms (#general, #planning, #development, #review, #testing, #system) are **filters** over that feed, decided by sender, recipient and kind. Each message lives in one specific room plus #general. A room with nothing recorded is shown empty; nothing is simulated.
- `GET /projects/{id}/conversation` (room, paging, optional run events) and `POST /projects/{id}/messages`. Posting records the person's message, then routes it through the real Manager: a status question is answered from stored run records; anything else goes through the same `start_planning` path as `POST /runs` (so project matching, clarification and refusals are the same). A refusal is recorded as a refused reply, never as an agent's work. Posting never bypasses `project_busy`: one *modifying* execution per project is still enforced at approval.
- Frontend: `ProjectRooms` on the project page (room tabs with counts, agent identity, kind, status, time, links to the run and to the Studio, composer, honest empty and error states).

### 15.2 The Orchestration Studio (Mission 2.8)

`/studio/:runId` is a full-screen route outside the app shell. It is derived entirely from the run view the Orchestrator already reads (`agent_states`, `handoffs`, `messages`, `events`, `approvals`, `GET /runs/{id}/trace`); there is no second state store and no invented number.

- `studioModel.ts` builds the graph: one node per agent that is in the run, its recorded state (queued, running, waiting, completed, failed, blocked, skipped), dependency edges from the recorded plan and handoffs, and approval checkpoints as their own nodes. Retries appear only where an event records "(attempt n of m)". There are no percentages.
- The SVG graph is hand-built (keyboard operable, `aria-pressed`). The inspector shows the selected agent's assigned tasks, outputs, messages and events, with links to the project's rooms and the run's files. The list of the project's executions switches between runs; the page refreshes every 1.5 s while a job is live and says so.

### 15.3 Software engineering on an imported project (Mission 2.9)

What AETHER can really do today, and nothing more: **fix the issues its own static review reports**, deterministically, on an isolated copy. Three recipes (`aether/changes.py`): replace a bare `except:` with `except Exception:`, replace a mutable default argument with `None` plus an `if x is None:` initialiser, and replace `yaml.load(x)` that has no `Loader` with `yaml.safe_load(x)`. They are found with `ast`, applied as exact line/column edits, and discarded for any file that would no longer parse. Any other change (a new feature, "add a power operator") is still refused honestly with `no_executable_route`; no model is used and none was added.

Lifecycle and where each step happens (`aether/engineering.py`, all through the normal Manager, messages and approvals):

1. **Understand.** The Manager pins the run to the project's accepted snapshot; the capability route is `engineer` only for an imported project and a request the recipes can do.
2. **Plan.** The Planner decomposes the request; `GET /runs/{id}/engineering` returns the real plan (files and exact edits, and the diff that would result) computed read-only from the snapshot, before anything is copied.
3. **Approve (Checkpoint A).** Approval means "change a copy"; it does not promote anything.
4. **Change.** The Developer copies the snapshot to `projects/<id>/engineering/<run>/copy/` and applies the recipes there. The imported folder is never opened after the snapshot was accepted, and no project code is run by the Developer.
5. **Review.** The Reviewer re-derives everything from files: the snapshot still verifies; the copy differs from the snapshot only in the recorded files; each changed file parses; the rule hits before and after show the targeted finding removed and nothing new; the diff touches only the recorded lines. A blocking finding goes back to the Developer through the Manager's one revision cycle, and the Developer reverts that file.
6. **Test.** The Tester runs the project's own tests on the **unchanged snapshot and on the copy** and compares them test by test: regressions, fixes and failures that already existed. A test is reported passed only if it ran and passed. Without a runner the tests are reported **not run**.
7. **Report.** `build_report` keeps four facts apart: implemented, tested, reviewed, promoted, plus the unresolved items. Nothing is claimed that the record does not back.
8. **Promote (the user's decision).** `POST /runs/{id}/engineering/promotion` copies the reviewed files into `projects/<id>/workspace/` (seeded from the snapshot on first use) with a backup of every replaced file. The backend refuses when the run has not finished, the review has blocking findings, a test regressed (an acknowledgement cannot override that), the copy no longer matches what was reviewed, a workspace file was changed since the snapshot (conflict), or another task of the project is executing. With no passing test result it also requires `acknowledge_unverified`. `POST .../rollback` restores the backups and refuses to overwrite a newer edit. Both decisions are written to the run's own events and messages, so the Orchestrator, the rooms and the Studio show them.

Test execution and its honest limit: a container engine (`AETHER_SANDBOX=docker|podman`, unchanged) is preferred when configured and proven; none is installed on the development machine. Otherwise the owner may opt in with `AETHER_ENGINEERING_TESTS=restricted-process`, which runs only the two allow-listed `unittest` commands in a **separate process on this computer**, in a temporary copy, with a scrubbed environment, a time limit and an output cap. That is **not** container isolation: network, memory and the rest of the file system are not restricted, and every report that used it says so. `AETHER_SANDBOX=local` is still refused. Without either, the Tester reports `unavailable`.

Known limits: only the three recipes; a regression found by the Tester blocks promotion but is not automatically corrected (only a Reviewer finding triggers the correction cycle); later engineering tasks start from the accepted snapshot, so two tasks that change the same file conflict at promotion and the second is refused; behaviour is verified only by the project's own tests.


## 16. Post-mission audit and the general `modify` route (Mission 2.9 expansion, 16 December 2026)

**Audit findings (from reading the code and from real probes).** Messages posted in a project room start a real planning run, and the rooms, the run record and the Studio read the same stored messages and events (tests: `MessageToExecutionTests`). A failed Developer leaves the Reviewer and Tester "skipped" and the Studio shows that. Gaps found and fixed: (1) the restricted test runner had no network, file-system or memory limits; (2) a promotion of a newly created file crashed; (3) a later task started from the original snapshot, so it undid an earlier promoted task and conflicted at promotion; it now starts from the project workspace and freezes that start (`base/`) for review and tests; (4) the Reviewer only understood the three recipes; (5) a test regression only blocked promotion.

**Runner guard (`aether/sandbox.py`).** The child process installs a Python audit hook that refuses network calls, process creation, native-code loading, and reads, writes and listings outside the temporary copy; on Windows a job object caps memory and process count. This is process-level hardening. It is **not** a security boundary (compiled code can bypass an audit hook) and **not** container isolation, and every result says so. No Docker/Podman exists on this machine. The POSIX limit path is written but untested here. Tests: `tests/test_sandbox_guard.py`.

**The `modify` route (`aether/modification.py`, `EngineeringDeveloper`).** For an imported project and a request no recipe fits, when `AETHER_GENERATION=ollama`: pick the relevant files from the snapshot or workspace, ask the code model for SEARCH/REPLACE edit blocks, parse them, apply them to an isolated copy, and validate (safe relative paths; dependency, CI, build, binary and secret files refused; file and line limits; syntax; added secrets; imports of names that do not exist). Rejected answers go back to the model once with the exact reasons. Then the independent Reviewer re-derives its findings from the files on disk (syntax, stubs, weakened tests, new risky patterns, broken references, scope, size, missing tests); a blocker or major finding triggers one Manager-driven revision; the Tester runs the project's own tests before and after, and a new failure triggers one test-driven correction. Promotion, rollback and the acknowledgement rules are the existing ones; created files are removed on rollback; a half-failed promotion restores the workspace. The three recipes are unchanged.

**Model dependency.** The default CODE model is `llama3.2:1b`. A real attempt on a tiny rounding fix (227 s, CPU) failed: the answer was malformed and then cut off, so AETHER refused honestly and changed nothing. The safe path is the registered candidate `qwen2.5-coder:3b`, which has not been installed and needs the owner's approval; the default was not changed. Without `AETHER_GENERATION=ollama` the route is reported as unavailable with that exact reason.

**Acceptance tests (`tests/test_engineering_model.py`, 32 tests).** A scripted model double stands in for the language model and records every prompt; everything else (copy, validation, review, real test runs in the restricted runner, promotion, rollback) is real. Scenarios: a three-file feature with a new test; a bug fix shown by a failing then passing test; a regression named and bounded correction; a review finding corrected; refusals (dependency file, nothing relevant, no model, path escape, secret, syntax, non-matching search); explicit approval; rollback conflict with a newer edit; a second task building on the first. The scripted double shows the machinery is sound, not that a real model writes good code.

**Still unsupported.** Languages other than Python (no syntax or test run); projects over 200 files or 5 MB; deleting or renaming files; dependency changes; container isolation; verified POSIX limits; two simultaneous tasks on one file (the second is refused at promotion).


## 17. Mission 2.9.1: real-model validation and generation reliability (16 December 2026)

**Why `llama3.2:1b` fails (measured against the real model, not assumed).** Reproduced outside the pipeline with the exact production prompt. Context: ruled out (about 730 tokens against a 4096 window). Timeouts: ruled out (calls took 16-88 s against 300 s). Truncation: not the first failure (calls ended with `done=stop`); it occurred on the retry round. Parser: not at fault (the model really omitted the `=======` divider or the `FILE:` line, and at a larger limit invented unrelated files). Prompt: a worked example changed the failure mode but not the outcome. Result: 0 of 8 valid edits before the changes and 0 of 4 after the improved instructions. The cause is model capability. The parser was deliberately NOT made more permissive.

**Confirmed integration defects, fixed.** (1) A truncated answer was discarded (`ProviderTruncated` now keeps `partial`, for diagnostics only; it is never parsed or applied). (2) The prompt was never sized to the model's budget (`fit_prompt` gives up the previous answer, then the file list, then file length, then the last file; if nothing fits nothing is sent and the reason is shown). (3) A long malformed answer was fed back on retry (malformed answers are no longer fed back; a rejected but well-formed answer is fed back at most `MAX_PREVIOUS` = 1200 characters). (4) Invented or unshown file paths are named explicitly. Attempts now carry an outcome of accepted, rejected, malformed, truncated or model_error, and a bounded diagnostic excerpt (head and tail, at most about 1600 characters, withheld entirely if it looks like a secret). The instructions gained a worked example and explicit marker rules. Path, syntax, secret and import validation are unchanged, and an answer with any bad block applies none of its blocks.

**Known gaps, not fixed.** A user cannot cancel a model call in flight (only the per-call timeout applies); the model stage has no overall deadline (up to six calls at the per-call timeout); a model-server error message is replaced by a generic one.

**Candidates (not installed).** `qwen2.5-coder:3b` (about 1.9 GB download, Q4_K_M, instruct; Qwen Research licence) is the recommended next candidate; the Apache-2.0 7B (about 4.7 GB) is stronger but needs about 6 GB free memory and is slow on this CPU. Neither is evidence of reliable edit-block output until it is run through the same harness.


**Mission 2.9.1 validation of `qwen2.5-coder:3b` (approved, opt-in, Qwen Research Licence: non-commercial use only).** Same task, same production prompt, seeds 1-8, temperature 0.2, parser and validation unchanged, no prompt tuning: **8 of 8 answers were valid edit blocks** and the project's tests passed on all 8 results (latency 8-38 s once loaded, 223 s for the first call including the model load; about 5 tokens/s; 669 prompt tokens, 44-195 output tokens). Through the full pipeline: a one-line bug fix with a failing test completed (the test failure triggered one correction, the final copy passed all 7 tests, the failing test is reported as fixed, promotion allowed, 99 s). The three-file bulk-discount feature **failed**: the model edited the wrong function using an undefined name (`quantity`) and wrote a syntactically invalid test; the Tester caught it as a new failure, one correction did not fix it, promotion was blocked. The Reviewer did not flag the undefined name, which is a gap in static review (no undefined-name check). One easy task passing 8 of 8 is not evidence of general capability. Remaining limits: no in-flight cancellation, no overall deadline for the model stage (up to six calls), no container isolation (the runner is a process guard).


## 18. Mission 2.9.2: reviewer reliability and execution control (16 December 2026)

**Undefined names (`aether/namecheck.py`).** None of pyflakes, ruff, pylint, flake8 or mypy is installed, and AETHER's runtime is deliberately standard-library only, so the
check is built on the compiler's own scope analysis: `symtable` decides, for every function, class and comprehension, whether a name is a parameter, a local, a closure
name, a module name or a global; `ast` supplies line numbers. A name that is read but resolves to none of those, and is not a built-in or module dunder, is undefined.
There is no text matching. A file is reported **undecidable** (never guessed) when it uses `from x import *`, a module `__getattr__`, `exec`, `vars()`/`globals()`
writes, or edits `builtins`; reads guarded by `except NameError` are deliberate and skipped; annotations are reads at definition time unless `from __future__ import
annotations` or a string. The Reviewer rule `undefined-name` (major) fires only for names the change made undefined (compared per (name, scope) with the snapshot's
version), reports file, line and name, and so triggers the Manager's revision cycle; an undecidable file gets a minor `names-not-checked`. The checker analyses all 172
Python files of the repository (backend, API, UI helpers, tests, scripts) with zero findings (`tests/test_namecheck.py` keeps that true).

**Overall deadline.** `record["stage_started"]` is written when the model stage starts. Every call is allowed `min(per-call limit, time left)`, where the limit is
`AETHER_MODEL_DEADLINE` seconds (default 900, bounds 30 to 7200, an invalid value is refused loudly) and covers the proposal, every retry and every correction. No new
attempt starts after it; a call cut at the limit, and an answer that arrives after it, are recorded as attempt outcome `deadline` and are never parsed or applied.

**Cancellation (`aether/runcontrol.py`).** One `threading.Event` per run, installed as the current flag by the Manager for everything beneath it. `POST
/api/v1/runs/{run_id}/cancel` (202; 409 `not_running`; 404 unknown; Origin-protected like every write) sets it. The Ollama transport was moved from `urllib` to
`http.client` so a watcher thread can shut the socket down at once, including while the model is silent reading the prompt; it raises `ProviderCancelled`, whose partial
output is discarded. The Manager checks the flag before each agent and before the revision and test-correction cycles; the Developer checks before asking and before
applying, removes the working copy, clears changes, review and tests, records outcome `cancelled`, and the run ends `cancelled` with the agents that had not run recorded
as skipped (never as done). The Engineering panel shows **Stop this run** while a run is live.

**Verified against the real server.** With the default `llama3.2:1b` a long generation was cancelled 25 s in; the call returned `ProviderCancelled` immediately and
Ollama's own log shows the chat request ended at that moment (`POST /api/chat 200 24.73s`, `srv stop: cancel task`, slot released after 193 of up to 1500 tokens). An
immediate follow-up request was answered in 0.6 s.

**Limits, stated plainly.** Cancellation and the deadline govern model calls and the steps between agents; they do not interrupt a test run already executing in the
restricted process (the existing per-run test timeout still applies). A provider that cannot be interrupted (a test double) is cancelled cooperatively: its answer is
dropped, not its call. If a run is already finishing it may still complete. The process runner is still not a secure sandbox and there is still no container boundary.
The name check covers Python only and finds undefined names, not wrong ones.

**Real-model results (`qwen2.5-coder:3b`, opt-in, nothing promoted).** Both tasks failed to produce a promotable change; the safeguards behaved correctly.
(1) The earlier three-file bulk-discount task: qwen again put an undefined `quantity` in `apply_discount` and added a test outside its class; the new rule caught both; two
corrections returned no-op blocks that did not match the file; both files were reverted; result: no change, promotion blocked (77 s, 3 calls). The earlier Reviewer
missed this defect. (2) A new task, shipping fee for orders under 50 across `pricing`/`orders`/tests: first answer had undefined-name defects in the test file (caught,
reverted); the revised code and test then failed the existing test and the correction edited an existing assertion (`test-weakened`, major); tests failed, promotion
blocked (106 s, 4 calls). These two runs do not show general software-engineering capability, and Mission 2.9 is not claimed complete.


## 19. Overnight engineering sprint (17 December 2026)

**Stop-button browser test.** `frontend/e2e/cancel.spec.ts` (isolated mode only). A second AETHER API with `AETHER_GENERATION=ollama` runs on its own ports and data folder
(`playwright.config.ts`), so the other specs are untouched. The fake Ollama gained `hold` (sends a fragment, then waits for the client to hang up and counts started/inflight/aborted)
and `edit` (one valid edit block). Test 1 starts a run through the Planning and Approvals pages, waits (polling, no fixed sleeps) until the model request is open, clicks Stop, and checks: the
fake model saw the disconnect, the run is `cancelled`, the page says so, no change/diff/test run exists, a forced promotion is refused, the original folder's hash is identical, a second Stop
is 409. Test 2 shows the next run completes, its tests really run and promotion still needs a person. This proves provider cancellation for a provider that can be interrupted; a provider
that cannot (a test double) is only cancelled cooperatively, as before.

**Defects found by the audit and fixed (each reproduced first, each with regression tests).**
1. A run that ended `failed` because an agent crashed was presented in the engineering view as a plan ("the model has not been asked yet") or as promotable. The promotion endpoint was
   already refusing it (`run_not_finished`); the view contradicted it. `build_view` now reports phase `failed` with the reason, no promotion offered. A deliberately refused change keeps its
   own `refused` phase. (`tests/test_failed_run_view.py`)
2. Stop was ignored while the project's tests were running; the run could end `completed`. `bounded_process` now ends the test process when the run is cancelled (no exit code, so it can
   never look like a failing test run), the Tester discards the result and the copy, the Manager ends the run `cancelled`, and the view never offers a cancelled run for promotion.
   (`tests/test_cancel_during_tests.py`)
3. `theme.spec.ts` read the status chips before the list had loaded (failed 2 of 3 full runs). It now waits for the first chip; the assertions are unchanged.

**Engineering benchmark.** `benchmarks/engineering/` (README there). Eight tasks, one per requested category, each with a starting project, `expected.json`, hidden acceptance tests,
a reference answer and (T06, T07, T08) seeded defective answers. `tests/test_benchmark_suite.py` proves, with no model, that the tasks are sound and that the pipeline stops what it should.
`python -m benchmarks.engineering.run_real` (needs `AETHER_BENCH_REAL=1`) scores a real model with the same tasks. No real-model baseline exists yet.

**Measured limits (kept visible, not fixed).** A change special-cased to the request's example passes syntax, name, review and the project's own tests; only acceptance tests catch it. A bug
fix that leaves the project's already-failing test failing is not blocked outright: promotion is possible only with the explicit acknowledgement. (This reflects the implementation at the time of the sprint; section 20.1 supersedes it for relevant pre-existing failures, which are now handed back for one correction.) The edit-format parser rejects a bold
`**FILE: path**` line, a bare path line and a `### path` header, and cuts a block at a body line of 5-9 equals signs (RST/Markdown underlines). They were left alone because relaxing
the parser was not part of the brief.


## 20. Engineering reliability follow-ups: P1, P2, P3 and two timing/test fixes (17-18 December 2026)

These came from the first real-model benchmark (`bench_results.json`, 0 of 5 passed) and its audit. Each is a small, isolated change. No benchmark task definition, no
held-out evaluation file, no default model setting and no safety rule was weakened; the process runner is still not a secure sandbox and there is still no container boundary.

**20.1 P1: a relevant pre-existing failing test is handed back once (`aether/engineering.py`, `EngineeringTester.failures`).** Before P1 a bug fix that left the project's
already-failing test failing was not corrected at all (the "measured limit" in section 19). Now, when the baseline run executed, tests failed before the change, nothing was
fixed and the failure is still there, those rows are returned to the Manager tagged `"kind": STILL_FAILING` (rule `test-still-failing`), but **only for tests the request is
about**: the test's own name occurs in the request, or its module file is one of `record["context_files"]` (the files shown to the model). An old failure elsewhere is never
"corrected". The rows go through the existing test-correction cycle, which is unchanged and still bounded: `MAX_TEST_REVISIONS = 1`, so at most one extra model call, still inside
the overall stage limit. The revision prompt (`_revise_model`) says "THE TEST(S) THIS REQUEST IS ABOUT STILL FAIL AFTER YOUR CHANGE (they failed before it too...)" instead of
the regression wording, and the Manager's reason text says the tests "failed before the change and still fail after it". At most 6 rows are returned. The verdict is not
changed by this: the Tester's report still decides, and a change that leaves them failing still needs the explicit acknowledgement to be promoted.

**20.2 P2: the model is shown the real failing tests of the unchanged project (`EngineeringDeveloper._baseline_failures`, `aether/modification.py`).** Before the first model
call the Developer runs the project's tests once on the **unchanged snapshot** (never on a changed copy), with the same allow-listed command and the same runner as the Tester.
It returns the failing tests with their real output, or `[]` when nothing can be shown: no tests, a pytest project (needs a dependency), problems in discovery, Safety not
allowing it, no usable runner, a cancelled run, or a run that does not finish. It can only add text to the prompt; it changes no file and no verdict. `record["baseline_failing"]`
keeps the test ids the model was shown. In the prompt, `failing_tests_section` renders at most `MAX_FAILING_SHOWN = 3` tests, each message cut to its last
`MAX_FAILURE_CHARS = 600` characters; `build_prompt(..., evidence="")` is byte-identical to the earlier prompt when there is no evidence, so a project whose tests pass gets
exactly the old prompt. `fit_prompt` drops the evidence before it drops any file when the context window is short. Safety: the new action `probe_tests` is allowed for the
Developer only (`aether/safety.py`, `PERMISSIONS["Developer"]`) and is treated like `run_tests` for the command allow-list, so the same commands are allowed and the same
ones are refused; the check is recorded as an event.

**20.3 P3: new features and bug fixes are expected to come with a test (`modification.test_expectation`, Reviewer rule `no-test-added`).** The classifier returns one of
`required`, `exempt:refactor`, `exempt:test-diagnosis` or `advisory`, in this order: (1) **test diagnosis**: the name of a test that failed in the baseline occurs in the
request, or the request is about failing tests ("failing tests", "why do the tests fail"); (2) **pure refactor**: a refactoring word (refactor, rename, extract, simplify,
docstring, comment, type hints and similar) and no word asking for new or changed behaviour once refactor words and "behaviour must not change" phrases are removed; (3) any
test already failing in the baseline (the existing test is the evidence); (4) otherwise `required` if the request contains a feature or bug word (add, implement, fix, bug,
should, must, make, returns, raises ...), else `advisory`. A request that mixes a refactor with new behaviour is therefore **not** exempt. In the Reviewer, when the project has
tests and the change adds or updates none: `required` gives severity **major** (`no-test-added`, "adds or fixes behaviour ... adds or updates no test"), which triggers the one
existing review-guided correction asking the model to add a test; every other class keeps the earlier **minor** finding. A model that still adds no test after that correction keeps the
open major finding, which blocks promotion; there is no second correction. A project with no tests at all is not affected. The classifier is word-based and offline; it
can misclassify an unusual request, and the exemptions are the only way out, so they are deliberately conservative.
Benchmark consequence (definitions untouched): the T06 reference answer adds no test, so under P3 the review holds it. `tests/test_benchmark_suite.py` therefore expects
`blocked_by_review` with `no-test-added` for such tasks; the owner may add `tests/test_slug_punctuation.py` to the T06 reference if a promotable reference is wanted.

**20.4 Baseline-probe timing and the model-stage deadline (`EngineeringDeveloper._run_model`, `_baseline_failures`).** The stage clock (`record["stage_started"]`, section 18) is
written when the record is created, so before this fix the baseline probe ran inside it. Measured: 0.4-1.0 s in a 3 s deadline test; in real use up to the sandbox's 60 s wall
limit, which is the whole 30 s minimum of `AETHER_MODEL_DEADLINE` and 6.7 percent of the 900 s default, enough to end the stage before the model got a single attempt. Now:
(a) the probe has its **own bound**, a tenth of the stage limit, at least 1 s and at most 60 s (`SandboxLimits(wall_seconds=...)`; an invalid `AETHER_MODEL_DEADLINE` raises
`ValueError` there, which means no probe, and the model stage then refuses it loudly as before); (b) the time the probe took is added to `stage_started`, so the limit counts only
the model's own time, and is recorded as `record["baseline_seconds"]`. Unchanged: the limit, its bounds (30 to 7200 s, default 900), the per-call cap, "no new attempt after the
limit", the discarding of late answers, and the Safety check. Consequence: a run can now take up to the limit plus at most a tenth of it (60 s at the most) in wall time. Tests:
`OverallDeadlineTests` in `tests/test_run_control.py` (a 3.3 s probe under a 3 s limit still lets the model be asked; the limit stays strict for the model's own time after a slow
probe; the probe's wall limit is 1, 30, 60 and 60 s for limits of 3, 300, 900 and 7200 s).

**20.5 API tests drain background jobs before the temporary folder is removed (`tests/api_support.py`).** An intermittent `WinError 145` (directory not empty) in
`test_api_import.CompatibilityTests.test_ordinary_projects_report_no_snapshot` had this cause: the test starts a run and returns without waiting, and the API's `aether-job-*`
daemon thread (`aether_api/jobs.py`) was still writing run files and `history.json.lock` into the test's temporary folder when `TemporaryDirectory.cleanup` removed it. It was
not a leaked process or file handle (no child processes in any run). Reproduced as 6 errors in 60 runs (`WinError 32` in the stress loop, `WinError 145` in the full suite), a job
thread alive at cleanup in 13 of 60. `ApiTestCase.drain_jobs`, registered last in `setUp` so it runs first at cleanup, joins every live `aether-job-*` thread (60 s) before the
folder is removed and raises if a job does not finish; 0 errors in 120 runs afterwards. Only test code changed; the API is unchanged. Tests that wait for their job threads run
slightly slower (about 0.8 s each in the stress loop).

**Verification and limits.** After P1+P2 the full backend suite passed (1791 tests, 8 skipped by design). After P3 it ran 1796 tests with one error, the cleanup race above,
and the module passed alone. After the follow-ups the focused regression set passed (846 tests, 8 skipped); a full-suite rerun after the follow-ups was not made. The diagnostic
real-model benchmark rerun has not been run: the memory guard (3.5 GB free needed for `qwen2.5-coder:3b`) was not met and was not bypassed, and when it runs it is a diagnostic,
not an independent performance evaluation. P4 (cross-file call and arity checks in the Reviewer) and P5 (recovery and existing-test edits) are not started and depend on that
evidence. Still true: the checks are static and word-based in places, the model may still write a test that does not exercise the change, and an answer special-cased to the
request's example can pass everything except hidden acceptance tests.

## 21. P4 as built: change-scope enforcement for edits left over from a failed attempt (19 December 2026)

Approved by the owner on 19 December 2026 as "P4: Change-Scope Enforcement", with a **blocking review finding** and **no automatic reversion**. (In section 20, "P4" still
names the earlier, never-started proposal for cross-file call and arity checks; this section is the owner's later P4.) It comes from the diagnostic benchmark's T05 record: the
first, ineffective attempt also changed `ledger/accounts.py`, the test-driven correction touched only `ledger/amounts.py`, and the leftover edit was carried along, reviewed only
as an ordinary shown file, and became promotable.

**What is checked (`aether/engineering.py`, `leftover_candidates`, `EngineeringTester._scope_check`).** Only a change the code model wrote, and only after a test-driven
correction (`record["corrections"]` entries with `TEST_CORRECTION_ACTION`). Candidates are the live, modified (not created) `.py` files that are not test files and that the
correction did not touch. The check runs in the Tester's run after the correction, and only when both runs executed and there is no regression (otherwise the gate already
blocks on the tests). A request classified `exempt:refactor` (section 20.3) is recorded as `skipped`, because a refactor is meant to leave outcomes unchanged.

**How (the comparison workspace).** The final working copy is read into a new in-memory file map, all candidates are replaced together by their pre-run bytes (from the run's
starting point: the snapshot, or the workspace after an earlier promotion), and that map is handed to the same runner with the same allow-listed command, after the same Safety
`run_tests` check. The runner writes it into its own new temporary folder (`aether-test-*`) and deletes that afterwards; the working copy is only read. A digest of the working
copy taken before the run is compared after it. Exactly one extra test run is made. The per-test outcomes (`normalized_outcomes`: id to passed, failed, error or skipped; no
messages, timings or output) and the run status are compared with the final run.

**Result (`record["scope_check"]`).** `unneeded`: same status and identical outcomes. `needed`: any outcome or the status differs, including a comparison run that timed out or
was killed. `inconclusive`: the run could not be made (no runner, a sandbox refusal, Safety not allowing it, no test result, or the working copy changed during the run).
`skipped`: refactor. The record keeps the candidates, the SHA-256 of every live file at check time, the command, the number of tests compared and up to 10 differing tests.
A later revision of the change removes the record; `scope_evidence` applies it only while every live file still has the recorded hash.

**Enforcement.** `unneeded` makes the Reviewer (`_examine_model`, step 7) add one **major** `unneeded-change` finding per candidate file. It says this is evidence, not proof,
and that AETHER did not revert or remove the edit. `inconclusive` adds one minor `scope-check-inconclusive` finding. The Manager (`_test_correction_cycle`, `_final_review`)
runs the Reviewer once more after the Tester's rerun when the result is `unneeded` or `inconclusive` ("Final review after the change-scope check"). That review is review only:
no revision follows, so the leftover edit is never sent back to the model and never reverted. The existing gate rule ("The review has blocking findings.") blocks
promotion, with or without `acknowledge_unverified`. Defence in depth: `promotion_gate` also refuses when current `unneeded` evidence is on record, even if a review lacks the
finding. Unchanged: the human plan approval, the explicit promotion decision, rejection, the backup and rollback, `_verify_copy`, the snapshot check and every earlier rule.

**Known limits and false-positive risks.** Equal outcomes do not prove an edit is useless: a correct edit that no test exercises (a docstring, a message text, a defensive
check, a performance change) is blocked, and the person can only reject the run and ask again, or add a test. Restoring all candidates together can hide an unneeded file
behind a needed one (a false negative), which is the price of one extra run. An unrelated edit in a first proposal that passes without any test-driven correction is not
covered (the per-file necessity check in the item 2 proposal would be needed). Non-Python files are not candidates. A flaky test can make an unneeded edit look needed (no
finding); it cannot create a finding unless the two runs agree. Tests: `tests/test_change_scope.py` (14).

## 22. The Debugger agent: diagnosis between the failing tests and the correction (20 December 2026)

**Why this agent.** Every software agent in `AGENT_CATALOG` was implemented; the six planned entries are the machine-learning agents, which are out of scope for now.
The capability matrix had deferred a Debugging agent because two prerequisites were missing: ingestion of existing code, and a real test runner. Both exist now in
engineering runs. Before this change, a failed test reached the Developer's correction as a test id and the last 600 characters of its output. The only analysis was
`compare_runs` matching the changed files' names against that text.

**What it is.** `aether/debugger.py`, `DebuggerAgent` (name "Debugger", `service = True`, `depends_on = ("Tester",)`), listed in `engineering_agents`. It is not a
pipeline step: the Manager calls `diagnose(context, failures)`, the same way it calls the Developer's `revise_after_tests`. For each failing test (at most six) it does
four things:
- parses the last traceback block (`parse_traceback`: frames, exception, message; the caret lines of Python 3.11 are ignored),
- maps the frames to project paths (`map_frames`: matched by the end of the path, keeping only frames under the same folder as the test's own frame, so that a library
  `unittest/case.py` is not taken for a project `case.py`),
- classifies the failure: `assertion`, `error`, `test_error`, `import`, `syntax` or `unlocated`. An `error` is located at the deepest frame in project source code.
  For a failed `assertEqual` it reads the values compared and the expressions they came from, and takes the side written as a literal as the expected value.
  `SourceIndex.follow` then follows the calls in the actual-value expression through the project's own functions, by name, at most `CALL_DEPTH = 2` deep,
- relates each location and suspect to the change (`changed_lines` from a `difflib` comparison with the snapshot).

Confidence is `located` (raised in project code), `traced` (reached by following calls: a suspect, not a proof) or `unlocated` (no usable traceback: no location is
claimed).

**Where its output goes.** The diagnosis is written to the engineering record's `diagnosis` field and the run's notes (`diagnosis`). It carries the SHA-256 of the test
report it describes, and `current_diagnosis` returns it only while that report is the one on record, so it is never shown against a later test run. The API view
gains `diagnosis` (a list; empty when there is none or it is stale), and the frontend's engineering panel shows it with its excerpt. Read-only: it reads the
working copy without following links out of it and runs nothing. `PERMISSIONS["Debugger"]` is an empty set, and no bus `POLICY` entry lets an agent message it.

**Manager integration (`_test_correction_cycle`, `_diagnose`).** After the Tester reports failures, the Manager delegates "Diagnose the test failures" to the Debugger
and records an event and a response like any delegation. It attaches each diagnosis to its failure in the revision request. When the correction runs, the tests run
again, and some still fail, it delegates "Diagnose the failures that remain after the revision". A Debugger that fails or crashes is recorded as failed, and the
correction goes ahead exactly as before. The run is never failed by it.

**Developer integration (`revise_after_tests`, `_revise_model`).** The correction prompt gains one "Debugger's diagnosis:" line per failure. The diagnosis may point
at a project source file that the model was not shown, because the plan shows at most `CONTEXT_SOURCES` source files. When it does, up to two such files are added
to the files shown, so the model can correct a cause there. Test files are never added. Every other check on the answer is unchanged: format, paths, the
dependency and CI file refusal, the whole-file rule, the review, the rerun of the tests, the change-scope check, the promotion gate and the human decision.

**Limits.**
- Python `unittest` tracebacks only.
- It works from the 600-character failure tail the Tester keeps, so a long traceback loses its outer frames.
- Following calls is by name (an ambiguous name yields several suspects), with no data-flow analysis.
- It never runs code to confirm a hypothesis.
- It is reached only in engineering runs whose change the code model wrote. Recipe changes and template runs do not hand failures back.

Tests: `tests/test_debugger.py` (21).

## 23. The Reviewer's database specialist (21 December 2026)

**What it is.** `aether/database_review.py` is a read-only capability of the Reviewer, not a new agent. The agent catalogue still lists 17 agents; the Reviewer's entry now names the specialist in its responsibilities, inputs and outputs. It has no permissions of its own, sends no messages, and is called with texts the Reviewer has already read through the existing bounded readers: the run workspace for generated projects, or the snapshot reader plus the working copy for engineering runs.

**What it reads.**
- `.sql` files. Migration folders (`migrations/`, `migrate/`, `versions/`, ...) and Flyway names (`V2__x.sql`) are applied in version order; `up.sql`/`down.sql` pairs are understood; down migrations are listed but not applied.
- SQL in Python string literals (the `CREATE TABLE` a sqlite3 program runs, and its INSERT/UPDATE/SELECT/DELETE). Docstrings, f-string pieces and `+` operands are not read as SQL.
- SQLAlchemy models (`__tablename__`, `Column`, `mapped_column`, `Mapped[...]`) and Django models with `Meta.db_table`.

**How.** It uses its own tokenizer, which handles comments, quoted names, strings, `$$` bodies and trigger bodies, plus a parser for the DDL subset (CREATE/ALTER/DROP TABLE, CREATE/DROP INDEX). Operations are applied in order to an in-memory picture of the schema. Every other statement is kept as text it does not interpret. No SQL is executed, no database is opened, and no project code is imported.

**Findings and certainty.**
- **confirmed**: the text itself shows the defect, for example:
  - a duplicate table, a duplicate column or two primary keys;
  - a key, index or foreign key on a column or table that does not exist;
  - a foreign key to columns that are neither primary nor unique;
  - a migration using a table only a later migration creates;
  - duplicate migration versions;
  - ALTERs SQLite refuses;
  - unbalanced parentheses or unclosed quotes;
  - an INSERT or UPDATE writing an unknown column.
- **warning**: depends on what the files do not show, for example:
  - no primary key, or an unindexed foreign key;
  - conflicting definitions in two files;
  - schema/migration drift;
  - a model column the SQL lacks, or a query on an unknown table;
  - mixed dialects.
- **suggestion**: worth improving, for example a redundant index, or a UNIQUE NOT NULL key that could be the primary key.

Statements inside Python strings are often guarded (try/except upgrades), so what would fail there is a warning, never confirmed. Tables in another schema (for example `auth.users`) are not claimed.

**Integration.** `review_files` appends the findings to the Reviewer's findings: confirmed becomes `major`, and warning or suggestion becomes `minor`, with the message prefixed `Confirmed:`, `Warning:` or `Suggestion:`. `Finding.certainty` holds the label. `ReviewReport.database` holds the summary (tables, columns, keys, indexes, migration order, models), or state `"none"` with the message that no database files were found. So a confirmed defect makes the verdict `changes_requested`, as any major finding does.

In engineering runs, `EngineeringReviewer._database` runs only when a changed file is SQL, or is Python holding SQL or models. It reviews the snapshot's database files before and after the change, and reports only findings the change introduced, suffixed "(introduced by this change)"; findings already in the project are counted, not blamed on the change. A confirmed one is blocking, so the existing review-guided correction and promotion gates act on it unchanged. `.sql` files remain non-editable in engineering runs (an existing safety rule, unchanged), so there the specialist checks Python edits against the snapshot's SQL.

The API's `ReviewView` gains `database` and `ReviewFinding.certainty`. The Review panel shows a one-line database summary or "no database files".

**Tests.** `tests/test_database_review.py` has 49 tests:
- unit tests per rule;
- false-positive cases (MySQL/PostgreSQL schemas, columns named `key`, `EXTRACT(... FROM ...)`, CTEs, docstrings, f-string fragments, the built-in templates);
- the Reviewer agent made read-only, with `sqlite3.connect` patched to fail;
- the API view;
- real engineering runs through the API.


## 24. The Architect's data model and its check by the database specialist (21 December 2026)

The Architect can now design the database, and the Reviewer's database specialist checks the schema the project actually contains against that design. No agent, pipeline stage or message was added: the design travels in the run notes the Architect already writes and the Reviewer already reads.

### What the Architect produces

`aether/data_model.py` defines a typed structure: `DataModel(tables, relationships)`, `DataTable(name, entity, fields, primary_key, unique, indexes)`, `DataField(name, type, required, unique, references)` and `Relationship(from_table, to_table, cardinality, field, via)`. `model_from_dict` validates untrusted input and raises `DataModelError` with one plain reason. It checks the following:

- names are identifiers;
- types come from a fixed set (integer, text, real, decimal, boolean, date, datetime, blob, uuid, json), with common synonyms normalised;
- every table has a primary key, and its fields exist;
- every reference points at the primary key or a unique field of a table in the model;
- one-to-one and one-to-many relationships name the foreign key that carries them, and a one-to-one needs that key to be unique;
- a many-to-many relationship names a join table that references both sides;
- sizes stay within fixed limits.

`ArchitectureSpec.data_model` is optional. The rules for when it is set:

- **Only when needed.** The LLM Architect asks for it only when the brief's detected features include "database". If a model sends one for a project that does not need a database, the `ArchitectAgent` drops it and says so in `data_model_note`.
- **Invalid models.** An invalid data model raises `DataModelRejected`, which carries the rest of the validated design. The Architect asks once more, giving the reason. If the model is still invalid, the design is kept without it and the reason is recorded. The Architect does not fall back to the rule-based skeleton for a bad data model alone.
- **Rule-based Architect.** It never invents a data model.

### Binding and staleness

When a model is produced, the Architect writes the note `data_model_binding`. It holds the run id, a SHA-256 of the requirement, a SHA-256 of the plan's steps, and the model's own fingerprint. An empty binding clears any older one.

`data_model_status(context, stored, model)` returns one of these statuses:

| Status | Meaning |
|---|---|
| `current` | Every value in the binding still matches. |
| `stale` | The binding is missing, or the run, requirement or plan has changed, or the model was edited after it was made. |
| `invalid` | The stored model no longer validates. The rest of the architecture still loads. |
| `absent` | The request needs a database, but no model is available. |
| `not_required` | The request does not need a database. |

Only a `current` model is ever compared.

### Where it is used

- **Checkpoint A.** The API's `ArchitectureView.data_model` shows the tables, fields, keys, indexes and relationships, with the status. A stale or invalid model is shown with a warning, not hidden. The Studio's Architecture panel renders it.
- **Developer.** The per-file generation prompt includes the model, one line per table, as "the approved database design".
- **Reviewer.** `review_files` calls `database_review.check_against_model` when the status is `current`. The results go into the same review report as the specialist's own findings, with the same certainty labels and the same severity mapping (confirmed is major; warning and suggestion are minor). `report.database["data_model"]` records the status, the reason and the counts. A stale or invalid model adds a "not checked" line and no finding. An absent model adds nothing.

### The comparison (rules `dm-*`)

The comparison reads the specialist's final parsed schema. That schema is now kept on `DatabaseReview.tables` and `DatabaseReview.indexes`, which are not serialised.

| Certainty | What is reported |
|---|---|
| **Confirmed** | The schema contradicts the design:<br>• a missing table or column;<br>• an incompatible type (for example text stored as INTEGER);<br>• a wrong primary key;<br>• a foreign key that is missing or points elsewhere;<br>• a relationship the schema does not carry (a join table without both references, or a one-to-one whose key is not unique);<br>• a required field that allows NULL;<br>• a missing UNIQUE;<br>• a design with no schema at all. |
| **Warning** | The schema adds to or loosens the design:<br>• unexpected tables, columns or foreign keys;<br>• a loose type (for example an integer stored as REAL);<br>• an optional field declared NOT NULL;<br>• a one-to-many whose key is unique;<br>• a designed index with no index starting with its columns;<br>• a schema defined only through ORM models, which are not compared. |
| **Suggestion** | The schema is stricter than designed (an extra UNIQUE). |

SQLite affinity is respected: boolean may be stored as INTEGER, and date or datetime as TEXT. Each cause is reported once. A missing foreign key or missing UNIQUE is not reported again as the relationship it breaks.

### Safety

The check is read-only, like the rest of the specialist:

- no SQL is executed;
- no database connection is opened;
- it reads only the texts the Reviewer already holds.

Engineering runs have no Architect, so they are unaffected. Workspace isolation, Checkpoint A, promotion, permissions, benchmarks, the held-out set and model settings are unchanged.

### Tests

`tests/test_data_model.py` has 27 tests. They cover:

- validation, with 14 invalid structures;
- a matching schema;
- missing tables and columns;
- unexpected tables and columns;
- type mismatches;
- keys and references;
- relationship cardinality;
- missing constraints and indexes;
- a stricter schema;
- no schema at all;
- current, absent, not-required, stale (5 causes) and invalid statuses;
- `review_files` with matching, mismatching, stale and absent models, including the unchanged database-only review;
- the Architect: the prompt, binding, retry then omission, not forcing a model, the rule-based Architect, and the Developer prompt;
- two pipeline tests with the real Manager, agents and RunStore and only the language model faked.

The frontend has 2 new vitest tests: the Architecture panel's data model, and the model line in the database summary.

### Limits

- The model's quality depends on the local model.
- Normalisation is not judged.
- Only the schema the files define is compared, never a live database.
- Composite foreign keys in the design are not expressible; references are single-field.
- ORM-only projects are not compared field by field.
- The read-only snapshot Q&A review does not use the data model.


## 25. A separate request for the data model (21 December 2026)

The real-model validation on 21 December 2026 showed that `llama3.2:1b` recognised the database requirement but, when asked for the data model inside the architecture answer, put the data model's typed fields into `entities` (whose fields are plain names). Both answers were rejected, and neither contained a `data_model` section. Those two recorded answers are now regression fixtures (`tests/data/architect_llama3.2-1b_2026-12-21.json`, unedited).

### What changed

- **The architecture request no longer mentions the data model.** `build_prompt` asks only for the architecture. If a model still returns a `data_model` key there, `LLMArchitect` drops it: only the separate request below can make a data model.
- **`DataModelDesigner` (in `aether/architect.py`)** makes one focused request, inside the existing Architect step. There is no new agent, stage or message.
  - It runs only when the request has the `database` feature; otherwise no request is made and the status is `not_required`.
  - The prompt holds the requirement, the chosen architecture (summary, modules, decisions), the entities named so far (or "take them from the requirement" when the rule-based fallback named none), the data-model JSON shape (`data_model.RESPONSE_SHAPE`, the same shape as before) and short rules for keys and relationships.
  - The answer must be the data model alone. The only envelope accepted is an object whose single key is `data_model`. Anything else, including an architecture-shaped answer, is rejected.
  - Validation is `data_model.model_from_dict`, unchanged. Nothing is repaired.
- **At most one retry.** The second request quotes the exact validation error, the first 2,000 characters of the rejected answer, and the expected shape, and asks to correct only the data model. The architecture is not requested again. A cut-off answer counts as an attempt. An unreachable model or a memory-guard refusal is not retried. The limit of two requests cannot be raised by the caller.
- **Outcome.** The notes key `data_model_generation` records the status (`generated`, `generated_after_retry`, `unavailable`, `not_required`), the number of requests, the reason each rejected answer was rejected, and the model asked.
  - When unavailable, the architecture is kept, the data model is None and the binding is empty. The Reviewer therefore sees an absent model, which is not a defect.
  - Each rejected answer is also recorded as a failed attempt in the run's events.
- **Checkpoint A.** The Architecture panel says how the data model came about: validated on the first attempt; validated after one retry (with the first rejection reason); not required; or, as a warning, unavailable with the exact reason and the note that no partial model is used.
- **Unchanged:** the typed schema, the binding and stale detection, the Reviewer's comparison, the Developer prompt, the rule-based Architect (no data model, no request), Checkpoint A, promotion, workspace isolation, permissions and model defaults.

### Real-model result

The same student course request, `llama3.2:1b`, isolated store, run `18d1f3cbe8c5`, stopped at Checkpoint A and not approved:

- The architecture request was rejected again, this time for naming `app/db.sqlite3` (a file type the Workspace refuses), so the rule-based design is shown.
- The separate data-model request was made twice. Both answers failed validation: "Table students is defined twice", then "students.id references table core, which the data model does not define".
- The data model is therefore unavailable, and Checkpoint A says so with the reason. The model no longer mixes the data model into `entities`, but its standalone data models are not yet valid.

### Tests

`tests/test_data_model.py` now has 42 tests (27 before):

- the architecture prompt never asks for the data model, and a data model inside an architecture answer is never used;
- the rule-based Architect makes no request and no model;
- a valid separate answer is validated, stored and bound;
- the single-key envelope is accepted and nothing else is;
- entity-style fields are rejected;
- a malformed or missing answer is asked for once more, with the exact error, the shape and "correct only the data model", without the architecture request;
- two failures leave the architecture and no model;
- the retry limit cannot be raised;
- a cut-off answer counts as an attempt;
- an unreachable model is not asked again;
- a project without a database makes no extra request;
- stale detection after a plan change;
- a damaged generation record is ignored;
- five regression tests on the recorded 21 December answers.

`test_aether2_robustness` now counts architecture requests separately from data-model requests. The frontend has 2 more tests for the panel's four statuses.

### Limits

- The small default model still fails the data-model validation for this request; this change makes the failure contained and visible, not rarer.
- Each data-model request takes minutes on this hardware.
- The pipeline does not store raw model answers, so a failure's full answer is seen only by a separate read-only replay.


## 26. Evidence of the Architect's model requests (21 December 2026)

Until now the raw answers of the Architect's two model requests (the architecture and the separate data model) were discarded once validated, so diagnosing a failed generation needed a second, slow replay against the model. They are now kept with the run.

### Storage

- **Where:** `<runs folder>/<run id>/model_evidence.json`, next to `context.json` and outside `workspace/`. It belongs to one run, is never part of the generated project, and is never promoted.
- **Who writes it:** `ArchitectAgent`, after each design, through `aether/model_evidence.write_evidence`, with the same atomic write the run's own files use. `build_project_agents`, `agents_for_run` and the API's planning job give the Architect the run store.
- **Failures:** a write problem never fails the run. It is reported in the run note `model_evidence`, which is one line: how many requests were made and where they are, or why they were not saved.
- **Who reads it:** nothing in the API reads it, and no route serves it. The API reads only `context.json`, `events.jsonl` and the workspace files the run lists; `/runs/{id}/files/content` refuses `model_evidence.json` and `../model_evidence.json`.
- **Inspection:** on this computer only, with `python -m aether.model_evidence <run id> [--raw] [--runs-dir PATH]`. It prints one line per attempt and what each request came to. Raw answers are printed only with `--raw`.

### What each record holds (`ModelCall`)

- the model (provider name), the request (`architecture` or `data_model`), the attempt and the maximum attempts;
- start and finish times (UTC, milliseconds);
- the outcome: `accepted`; `rejected` (the model answered and AETHER refused it); or `failed` (no usable answer);
- `failure_stage`, which tells a model failure from a refusal:
  - model failures: `model_unreachable` (Ollama down or the model not downloaded), `memory_guard`, `model_error`, `truncated` (the partial answer is kept), `cancelled`;
  - refusals: `parse` (not JSON) or `validation`;
- the exact rejection reason;
- `retried`: whether another attempt of the same request followed. The reader also says whether a retry corrected the problem;
- the raw answer, with its full length and SHA-256.

The prompt itself is not stored, only its length and SHA-256: the requirement it contains is already in the run.

To tell an unreachable model and the memory guard apart without reading messages, `OllamaProvider` now raises two subclasses of `ProviderError`: `ProviderUnavailable` and `ProviderMemoryRefused`. Every caller still handles them as `ProviderError`. The guard itself and its threshold are unchanged.

### Protections

- Every stored text is redacted:
  - `inspection.redact` covers private keys, cloud, GitHub, Slack and payment tokens, `sk-` keys, JWTs, credentials in URLs and long values assigned to password, secret or token names;
  - the values of environment variables whose names mention a key, token, secret, password, credential or auth are replaced;
  - the home folder becomes `~`.
- Size limits: an answer is cut to 16,000 characters (its full length and hash are kept), a reason to 1,000 characters, and the file to the newest 20 records, with the number dropped recorded.
- A file whose `run_id` does not match its folder is refused, and a run id that is not letters and digits cannot be used.

### Behaviour

What the Architect decides is unchanged: the same answers produce the same architecture, data-model status, notes and fallback, with or without storage. Retry limits are unchanged (architecture 2, data model 2). The user-facing status is unchanged; the UI and API schema did not change.

### Tests

`tests/test_model_evidence.py` has 28 tests:

- a successful first attempt;
- the prompt is not stored;
- a rejected first attempt and a correcting retry;
- both attempts failing;
- a rejected architecture, using the recorded 21 December answers;
- an architecture failure without a fallback;
- a cut-off answer;
- no database, so only one request;
- the rule-based Architect records nothing;
- with the real `OllamaProvider` and nothing sent to a model: an unreachable model, a missing model, and a memory-guard refusal that still refuses;
- run isolation, a copied file refused, a run id that cannot escape, a write problem that does not fail the run, and in-memory only without storage;
- answer, reason and file limits, and unknown outcomes refused;
- redaction of tokens, keys, assigned passwords, secret environment values and the home folder, including in the stored file;
- unchanged decisions and retry limits;
- the local reader, and a damaged file;
- through the real API: the evidence is on disk, and no GET route, nor the file-content route, returns it.

### Limits

- Redaction is pattern-based, so it cannot catch every secret.
- Only the Architect's two requests are recorded; the Developer's file requests, the engineering path and the planner are not.
- Evidence is not shown in the UI; it is read on this computer with the command above.
- No real-model run was made for this change: the capture is provider-independent, and the real `OllamaProvider`'s failure paths are tested without a model.

## 27. Requirement coverage of the Architect's design (21 December 2026)

Run `0237b0853a51` (llama3.2:1b) showed a valid architecture that still left out two things the request stated: the enrolment date and any link between instructors and courses. Validation checked the design's shape, not whether it matched the request. `aether/coverage.py` now checks that, inside the existing Architect workflow (no new agent).

### Requirements from the original request

- **Source:** `extract_requirements(request, features)` reads the ORIGINAL request text (`context.requirement`), never the plan or a model's paraphrase. It is deterministic and only takes what is stated explicitly.
- **What it finds:**
  - entities: a plural list after "with", "manage", "track"..., or one plural after "saves", "stores"...;
  - fields: "each X should record / has A, B and C";
  - relationships: "Xs can <verb> multiple Ys", "Xs have many Ys", "each X belongs to a Y";
  - capabilities: other "Xs can ..." clauses;
  - interface: command-line, website or REST API;
  - technology constraints: "standard library only" or "no external dependencies", "do not use Flask", "using SQLite".
- **Ambiguity:** reported, never guessed. A database request that names no data gives an `unclear` requirement. A relationship that does not say whether the other side can have more than one is noted, unless a linking table settles it.

### Coverage

`check_coverage(requirements, spec, data_model)` gives each requirement one status, plus the element that satisfies it (e.g. `entity Enrolment.status`, `entity Enrolment links both`, `data-model table enrolments.enrolled_on`) and a reason when it is not covered:
- `covered`;
- `partial`: a similar field name, a relationship stored the wrong way round, or a list field with no key;
- `missing`;
- `unclear`.

How it matches:
- Names match exactly first, then by last word ("Enrolment" for "course enrolments"); singular, plural and enrol/enroll forms are normalised.
- A capability is never called missing, because names cannot show what a design does; it is covered, partial or unclear.
- Dependency rules: under "standard library only", any listed dependency, or a known third-party package in the stack or decisions, is flagged. Nothing is replaced automatically.

### Correction (retry limit unchanged)

- **Prompt:** the architecture prompt lists the stated requirements ("the design must cover every one").
- **Correction:** when a VALID answer misses a critical requirement (entity, field, relationship, interface or constraint) and an attempt is left, `LLMArchitect` spends it on a focused correction. The prompt quotes the previous design (up to 3,000 characters), names exactly the missing requirements and their gaps (not the ambiguity notes), and asks for the complete corrected JSON. The limit stays at 2 attempts.
- **Choosing the design:** the design that misses fewer critical requirements is kept; on a tie, the corrected one. A valid design is never discarded because the correction was cut off, invalid, worse, or the model became unreachable.
- **Nothing is invented:** AETHER never adds anything to a design itself. The rule-based architect still names no entities, so its gaps are reported, and it is never asked for a correction.
- **Evidence:** the evidence stage `coverage` records a valid but incomplete answer: `rejected` when a correction was asked for, `accepted` when it was kept though incomplete. `python -m aether.model_evidence` says which attempt was kept and whether the correction helped.

### Final check and Checkpoint A

- After the data model, `ArchitectAgent` checks the final design (architecture and, when there is one, the data model) and stores the report in the run note `requirement_coverage`. The agent's summary adds "requirements: N of M covered, K missing"; a correction appears as a failed attempt naming what was missing.
- The API adds `ArchitectureView.requirement_coverage`: complete, counts per status, checked against, the correction, and the items. A missing or damaged note gives `null`, never "complete".
- The Architecture panel:
  - a complete design shows one line;
  - an incomplete one shows a warning ("The design is valid but incomplete: N of M stated requirements are missing or only partly covered") listing each gap and its reason;
  - unclear requirements get their own line;
  - the full table (requirement, status, covered by) is behind a details toggle.

### Regression evidence (actual captured answer)

`tests/data/architect_llama3.2-1b_run0237b0853a51_evidence.json` is a byte-identical copy of the run's `model_evidence.json`; the test checks its SHA-256. On the recorded architecture answer, 6 of 8 requirements are covered (four entities, enrolment status, and students-courses through Enrolment's two keys). **Enrolment: date** and **Instructors can teach multiple courses** are reported missing, and the correction names exactly those two. A corrected answer is made by the test from the recorded one, and is labelled as such.

### Tests

- `tests/test_requirement_coverage.py` (43): the recorded run; extraction; complete design; missing and partial fields and relationships; standard-library, avoided and required technologies; wrong interface; ambiguity; a non-database project; the data model covering what the architecture left out; correction behaviour (limit kept, failed, worse or unreachable correction keeps the valid design, one attempt, an ordinary retry first); the rule-based architect; the Database Reviewer comparison; the API view.
- `ArchitecturePanel.test.tsx` gains 3 tests.
- Two existing test fixtures were aligned (no checks removed):
  - `test_data_model`'s rule-based detail string now includes coverage;
  - `test_model_evidence`'s default request now names the expense data its scripted architecture designs.
- Mutations caught: correction off (7 failures), every field counted as covered (9), the standard-library rule ignored (1).

### Limits

- Extraction is pattern-based English. Requirements phrased differently are not found; they are not wrongly reported, only absent.
- Matching is by names, so a design can name a field and still implement it wrongly; behaviour is checked later by the Tester and Reviewer.
- AETHER's own "standard library only" rule for generated projects is not a user requirement, so Flask in run `0237b0853a51` is not flagged for that request.
- No real-model run was made for this change.
