# AETHER 3.0: the agent ecosystem

## Status (honest)
| Agent | Maturity | Notes |
|---|---|---|
| Manager | Implemented | Delegates, records messages, runs one bounded review-driven revision. |
| Planner | Implemented | |
| Architect | Implemented | Runs only when `AETHER_GENERATION=ollama`. |
| Developer | Implemented | Also restores template files the Reviewer flags (`revise`). |
| Reviewer | Implemented | Deterministic, read-only static analysis. |
| Tester | Implemented, **execution unverified** | Runs tests only in a Docker/Podman sandbox. None is installed on the development machine, so the container runner has only been tested against a fake engine. Without one it fails closed ("unavailable"). Do not treat real execution as proven. |
| Documentation | Implemented | Deterministic Markdown report from recorded facts; kept in the run's notes, writes no project file. |
| Dataset Intelligence, ML Planning, Experimentation, Model Evaluation, Verification, Engineering Report | Roadmap only | Listed in the catalogue with no capabilities. Nothing is built; adding one later means adding a catalogue entry and an `Agent` subclass. |

Maturity (built or not) is separate from availability (can it run now: available / disabled / unavailable) and from run state
(idle / working / waiting / completed / failed / skipped / unavailable).

## Pipeline
Manager -> Planner -> (Architect) -> Checkpoint A (human approval) -> Developer -> Reviewer -> (revision) -> Tester -> Documentation.
`AETHER_VERIFICATION` = `off` (default, pipeline exactly as before) | `review` (Reviewer, Documentation) | `review+test` (adds Tester).
Human Review as a separate stage is not built.

## Communication (`aether/messages.py`)
One source of truth: messages live in `ProjectContext.notes["agent_messages"]`, saved with the events in `context.json`.
A message has an id, run id, sender, recipient, kind, task id, time, a one-line summary and a small structured payload. The Manager
writes them at the moment something really happens:
- `delegation` (Manager -> agent, payload = what the agent receives from the shared context: plan size, file paths, review verdict ...)
- `response` (agent -> Manager, payload = what it produced: step count, files, review counts, test status ...)
- `approval_request` / `approval` (Manager <-> human at Checkpoint A), `decision` (e.g. revision limit reached),
  `revision_request` / `revision_result` (review findings handed to the Developer), `notice` (agent not run, with the reason).
A task id pairs a delegation with its response; an unanswered task is "working" only while a job is live, otherwise "interrupted"
(and superseded if asked again). Failed agents answer with a failed response and later agents get notices. Resume skips finished
agents, so nothing is delegated twice. Limits: 400 messages per run, 3000 characters per payload.

## Revision (bounded)
After the Reviewer, blocker/major findings go to the Developer once (`MAX_REVISIONS = 1`). The Developer restores template files that
are missing or modified (`file-missing`, `file-modified`); anything else (model-written code, design problems) is declined with a reason
and stays open. A successful revision is re-reviewed. Declined or failed revisions never fail the run. The Reviewer never writes files.

## Reviewer, Tester, sandbox
See `aether/reviewer.py`, `aether/tester.py`, `aether/sandbox.py`. Container runner: no network, read-only root, all capabilities dropped,
no-new-privileges, non-root user, memory/CPU/pids/time/output limits, no host mounts or environment, tar snapshot on stdin, startup
self-test. Configure `AETHER_SANDBOX=docker|podman` and `AETHER_SANDBOX_IMAGE`. Setting it is the owner's pre-approval; the interactive
Checkpoint B of `MISSION_3_DESIGN.md` is not implemented.

## API
`GET /api/v1/agents` (directory, availability, sandbox, latest real review/test results) and, on `GET /runs/{id}`: `messages`, `tasks`,
`agent_states`, `documentation`, `revisions`, `review`, `tests`. Live updates use the existing polling of the run while it is live
(about 1.5 s); no new stream was added.

## Frontend
Agents (`/agents/:name`): directory grouped by domain, detail with responsibilities/inputs/outputs/dependencies, Reviewer latest findings,
Tester sandbox and latest report. Orchestrator: agent team (state per agent, task received), project context (request, phase, responsible
agent, tasks, approvals, open issues), the original four-stage workflow, the communication feed (payloads inspectable) and the event log.
Execution: review, tests, engineering report and communication. History links to the Orchestrator for any run.

## Remaining work
1. Install Docker or rootless Podman (needs owner approval), build the sandbox image, run the container runner for real and fix what that shows.
2. Checkpoint B, a Human Review stage.
3. Model-assisted revision for generated projects; a revision loop beyond one cycle needs a design decision.
4. Server-sent events if polling proves too slow; ML agents (design the catalogue entries first).

## Dependency-aware collaboration (latest)

- Each agent declares `depends_on`. The Manager starts the first agent whose dependencies are all done; a failed or skipped dependency skips its dependents and the run ends FAILED. An unapproved checkpoint is a barrier. Resume skips agents with a DONE event.
- Messages carry sender, recipient, task id, kind, time, summary, payload, status and the index of the event they belong to. Agents can raise `issue` and `clarification_request` messages (Reviewer findings, Tester not run, Developer with no fitting template).
- `agent_plan` records the plan the Manager held at start or resume; `handoffs` (handed_off / waiting / blocked) are derived from plan + messages and never invented. Runs saved before this have no plan: handoffs is empty.
- Orchestrator: Project panel, interactive Agent team graph (7 agents, real states incl. queued, unavailable, not involved, switched off), agent inspector, Activity (Messages / Events, optionally per agent), Outputs. "Switched off" reflects current configuration for agents that were not in the run.
- `GET /api/v1/agents?run=<id>` adds participation in that run and each agent's latest recorded activity.
- Not verified: real container execution (no Docker/Podman here), so the Tester reports "unavailable".

- Issues raised by the Reviewer are marked `resolved` (message status) when a revision's re-review no longer reports the same rule and path; otherwise they stay `open`.
- Verification status: the container sandbox has still never run against a real engine (Docker Desktop was not installed when checked on 2026-12-09).

## Communication trace (latest)

- Messages carry `parent` (what they answer or follow from) and `refs` (message ids and event indexes the recipient may build on; references only). Requests move from `sent` to their outcome; an interrupted request is closed as `failed` when re-asked.
- `escalation` messages go to the User when blocking review findings stay open or the project's own tests fail. Identical outcome messages are recorded once.
- `GET /api/v1/runs/{id}/trace` returns the ordered task steps (reason, inputs, cause, answer, raised) and the decisions; the Orchestrator's Trace tab renders it. All routing is through the Manager.

## Autonomous agent-to-agent collaboration (Mission 2)

**Direct communication (`aether/bus.py`).** While an agent works on a task the Manager gives it an `AgentBus`. Through it the agent
can `request()` (ask another agent and wait), `notify()` (one-way, e.g. a review request) and read its `inbox()`. Everything goes
through `aether.messages.send` into the same store as the Manager's messages: same ids, `parent` correlation, `refs`, statuses and
duplicate protection. A message between two agents is recognised from sender and recipient (`messages.is_direct`), so it cannot
disagree with them. Eight new kinds: info_request/info_response, review_request, correction_request/correction_result,
safety_check/safety_decision/safety_finding.

Enforced on every message: a `POLICY` table of who may send what to whom (an unlisted pair is refused and the refusal is recorded as a
Manager notice and an event); both agents must be in the run; the bus closes when the task ends; no cycles (an agent cannot ask one
already waiting for it) and at most 3 levels deep; at most 24 messages per task; a timeout (a late handler's bus is closed and its
answer discarded); the same question twice in a task returns the first answer; handlers never mutate the shared context (the bus
applies `updates`/`notes`, only fields agents may set). A crashing handler is a failed answer, not a failed run. A request is saved
before it is worked on, so a crash leaves it recorded; on the next start `settle_orphans` closes it as `failed`.

**Manager supervision.** The Manager still decomposes, schedules, delegates, runs Checkpoint A, decides on revision limits and escalation,
and consolidates. It does not relay direct messages. After each task it records "Supervised X's direct exchange" (counts, pairs), puts any
open escalation raised by a service to the person as a `decision`, and offers the finished run to Memory. `ManagerAgent.direct_communication
= False` removes all buses and restores the Manager-mediated revision cycle (still the fallback when the Developer declines a correction).

**New agents (service agents: the Manager does not schedule them; they answer requests and appear in a run only when they acted).**
Enabled whenever `AETHER_VERIFICATION` is `review` or `review+test`.
- *Memory* (`aether/memory.py`): `memory.json` beside the runs. Stores only the outcome of a run that completed, was reviewed with no
  blocker/major finding, had no failing tests and no Safety intervention; each entry keeps provenance (run id, what it was approved on).
  Refusals are recorded with their reason. Execution history (events, messages) stays in the run folder and is never copied into memory.
  Retrieval is keyword overlap, excludes the asking run, and cannot be asked to store.
- *Context* (`aether/context_agent.py`): answers `info_request` with a package (plan steps, architecture summary, the files that match the
  task or all, open findings, relevant memories obtained by asking Memory directly, and a `missing` list). Its answer references the
  messages it relied on.
- *Safety* (`aether/safety.py`): evaluates `safety_check` (run_tests, write_files, apply_correction). It reuses, not copies, the
  workspace path rules, the Reviewer's `review_files` rules and the sandbox `ALLOWED_COMMANDS`, and adds per-role permissions. Decision
  allow / escalate (major findings) / block (blocking findings, command not allowed, unsafe path, forbidden action); findings go to the
  requester as `safety_finding`, and block/escalate raises an `escalation` to the person. Callers fail closed when Safety is in the run.

**Workflows (all exercised in `tests/test_agent_collaboration.py`).** A: Developer asks the Reviewer to review (`review_request`),
Reviewer finds a restorable defect, sends `correction_request` straight to the Developer (who asks Safety first), re-reviews the result,
then returns one response to the Manager. B: Developer -> Context -> Memory -> Context -> Developer with referenced memories. C: Tester
asks Safety before running tests; an unsafe file is blocked, nothing reaches the sandbox, the person is asked. D: the Developer's task
holds direct messages among Developer, Context, Memory, Safety and Reviewer and the Manager relays none.

**UI (existing design kept).** The Orchestrator graph adds Context/Memory/Safety only in a run where they acted and draws a thin line per
direct pair; the Activity area has a Direct tab (who asked whom, why, answered or not, safety decision, escalation); the message feed marks
direct messages; the Trace shows direct-exchange counts per task. Only stored messages are shown.

**Limits.** Calls are nested and sequential: no concurrency was added because the agents' work is not independent. Only template projects
can be corrected automatically. Memory retrieval is keyword-based, and the template Developer's output does not change with memories (they
are recorded and referenced, and shown in its event). Safety's rules are the Reviewer's deterministic checks, not a model. The container
sandbox has still never run on a real engine (no Docker/Podman here).

## Orchestrator communication workspace (Mission 2.5)

**What it is.** The Orchestrator reads as: Run overview, Agent team, Agent details (when an agent is picked), **Agent communication** (the
large chat workspace), Execution details (Messages / Direct / Trace / Events, all retained) and Outputs. No second messaging system and no
new backend endpoint: everything is the run's stored `messages` (and `/runs/{id}/trace`) that Mission 2 already serves.

**Data flow.** `GET /runs/{id}` returns `messages` (id, sender, recipient, kind, status, parent, task_id, payload, refs, `direct`). The page
polls it every 1.5 s only while the run is live (`runIsLive`), so a new message appears when the backend has stored it; ids are the keys, so
none renders twice, and the list is sorted by id. A finished run is not polled. History is the same record: opening a completed or older run
loads its own messages, and a refresh shows them again because nothing is held in the browser.

**Conversations** (`features/shared/conversations.ts`). A request kind (task, information/correction/review request, safety check) opens a
conversation; any other message joins the conversation its `parent` points into; a message with no stored parent is never merged (the
approval request and the human decision are therefore two entries). A direct request made during a task records the task delegation it grew
out of ("Started during #5"). State: answered / waiting / failed / delivered (a one-way review request). An unanswered request is "waiting"
only while the run is live; in a finished run it is "No answer / failed", i.e. interrupted. Categories (request, response, review feedback,
notification, escalation, blocked, decision) come from kind, status and a Safety decision of `block`.

**Workspace behaviour.** Filters: All / Direct / Manager / Escalations & blocked, plus agent and task selectors; the open conversation and
filters are kept in the address (`?chat=&task=&conv=&agent=`). Message cards expand to the payload, references, task and event; `↳ replies
to #n` and `→ #n` jump to related messages; "Task tN" opens that task in Trace, and a Trace step has "Show this task's conversation". On a live
run the view follows the newest message unless the reader scrolled up, then a "new messages" button appears. The graph highlights the selected
agent's direct partners (and dims others); Agent details lists direct versus Manager-routed message counts and partners.

**Direct count discrepancy (fixed).** Three places counted differently: the Direct tab counted only request-type direct messages (5 on the
reference run), the Trace and agent details counted every direct message in a task (7 for the Developer task), and the Message feed
badged all of them (9). Nothing was missing; the definitions disagreed. There is now one definition (`isDirectMessage`: the backend's
`direct` flag), used by the tab, the workspace filter, Agent details and the Trace, which also lists the message ids. The Direct tab still groups
request/answer pairs; its number counts messages.

**Limits.** Updates are polling (1.5 s), not server push; there is no streaming endpoint. A run approved from another browser tab is picked
up on the next refetch (window focus or navigation), not instantly. Conversation grouping stops at the evidence the backend stores (parent
links and task ids). Template runs finish in about a second, so the live view is best observed with a slower (generated) build.

## Verification setting and the correction-loop demonstration (Mission 3)

**Verification is a setting.** `aether/runtime_settings.py` keeps one JSON file, `settings.json`, beside the history file
(`AETHER_SETTINGS_FILE` overrides the path). Precedence: `AETHER_VERIFICATION` (when set and not empty) > the saved value > `off`.
The environment variable *pins* the value: the interface shows it locked and `PUT` answers `409 setting_pinned`; a saved value is kept and
applies again once the variable is unset and the API restarted. An unknown or damaged saved value is ignored and reported, never guessed.
API: `GET /api/v1/settings/verification` (value, source, pinned, choices, sandbox status) and `PUT` (same path, `{"value": "off|review|review+test"}`,
a write route: needs an allowed Origin, refused in read-only mode). Settings page: a "Verification" panel. The mode is read when a build starts
(and again when an approved run resumes); a change never alters an agent that is already running. The run does not record the mode as a field;
the agents that took part are visible in its events and agent states. `review+test` can be saved without a sandbox; the panel states that the
Tester would then report tests as found but not run (this is never presented as a passed test).

**Correction-loop demonstration.** In normal runs nothing damages a file between the Developer and the Reviewer, so the loop (Reviewer
`correction_request` -> Developer, after a Safety check, restores the template file -> `correction_result` -> re-review) rarely appears. At
approval the owner can tick "Demonstrate the correction loop" (`demonstration: "correction_loop"` in the approve body). Then a visibly named
`Demonstration` step (aether/demonstration.py) appends one comment line to the run's own `workspace/README.md` between Developer and Reviewer.
Everything after that is the real Reviewer, Developer, Safety agent and bus; no message is written by the demonstration. The run carries
`notes.demonstration = correction_loop`, the Orchestrator shows a "Demonstration run" banner, and the Manager delegation to "Demonstration" is
in the conversation list. Refused with `422 demonstration_unavailable` (nothing recorded) when verification is off or the project is
model-generated (the Developer only restores template files). Real container execution is unrelated and unchanged.
